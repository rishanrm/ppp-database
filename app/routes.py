import json
import os
import re

from contextlib import closing
from flask import abort, current_app, jsonify, render_template, request, Blueprint, url_for, flash, redirect, send_file, send_from_directory

from get_data import Data
from database import DatabaseConnection, dataset_schema
from forms import ContactForm
from locations import STATE_NAMES
from send_email import Email

main = Blueprint('main', __name__)
RECONCILIATION_ARTIFACTS = ('audit.jsonl.gz', 'review.jsonl.gz',
                            'manual_preservation.jsonl.gz', 'normalization.jsonl.gz')

def reconciliation_public_base():
    base = os.environ.get('PPP_RECONCILIATION_PUBLIC_BASE')
    if base is None:
        return None
    if not re.fullmatch(r'https://storage\.googleapis\.com/[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]/(?:[A-Za-z0-9_-][A-Za-z0-9._-]*/)+', base):
        raise ValueError('Invalid reconciliation public base')
    return base

@main.route("/", methods=['GET', 'POST'])
def index():
    return render_template('index.html')

@main.route("/all-data")
def all_data():
    requested_state = request.args.get('state', '').strip().upper()
    region = request.headers.get('X-Appengine-Region', '').upper()
    initial_state = 'AK'
    if requested_state in STATE_NAMES:
        initial_state = requested_state
    elif request.headers.get('X-Appengine-Country') == 'US' and region in STATE_NAMES:
        initial_state = region
    return render_template('all-data.html', initial_state=initial_state,
                           dataset_active=dataset_schema() is not None)

@main.route("/summary-stats")
def summary_stats():
    schema = dataset_schema()
    if schema:
        rows = dataset_summary_rows()
    else:
        with open(os.path.join(current_app.static_folder, 'data', 'summary_data.json'), encoding='utf-8') as source:
            rows = json.load(source)
    return render_template('summary-stats.html', summary_rows=rows,
                           states=sorted(STATE_NAMES.items(), key=lambda item: item[1]),
                           dataset_active=schema is not None)

@main.route("/data-notes")
def data_notes():
    release = None
    if dataset_schema() is not None:
        db = DatabaseConnection(current_app.config['DB_NAME_ROOT_ALL_DATA'], 'dataset_metadata', all_data=True)
        try:
            release = db.fetch_dataset_manifest()
        finally:
            db.my_cursor.close()
            db.my_connection.close()
    directory = os.environ.get('PPP_RECONCILIATION_DIR')
    base = reconciliation_public_base() if release else None
    available = [name for name in RECONCILIATION_ARTIFACTS if release and
                 (base or (directory and os.path.isfile(os.path.join(directory, name))))]
    return render_template("data-notes.html", data="", dataset_release=release, reconciliation_files=available)

@main.route('/data-notes/reconciliation/<artifact>')
def reconciliation_download(artifact):
    if dataset_schema() is None or artifact not in RECONCILIATION_ARTIFACTS:
        abort(404)
    base = reconciliation_public_base()
    if base is not None:
        return redirect(base + artifact, code=302)
    directory = os.environ.get('PPP_RECONCILIATION_DIR')
    if not directory:
        abort(404)
    return send_from_directory(directory, artifact, as_attachment=True)

@main.route("/data-notes-download")
def data_notes_download():
    path = "./static/data/ppp_data_state_changes.csv"
    return send_file(path, as_attachment=True)

@main.route("/all-data-test")
@main.route("/data-under-150k")
@main.route("/data-150k-and-up")
def legacy_lookup_redirect():
    return redirect(url_for('main.all_data'), code=301)

@main.route("/about")
def about():
    return render_template('about.html')

@main.route("/contact", methods=["GET", "POST"])
def contact():
    form = ContactForm()
    if form.validate_on_submit():
        Email.send_email(form)
        flash("Your message has been sent!", "success")
        return redirect(url_for('main.index'))
    return render_template('contact.html', title='Contact', form=form)

@main.route("/privacy")
def privacy():
    return render_template('privacy.html')

@main.route("/terms")
def terms():
    return render_template('terms.html')

@main.route('/data/')
def data():
    return Data.get_data(request)

@main.route('/data/summary_data.json')
def summary_data():
    if dataset_schema() is None:
        return send_from_directory(current_app.static_folder, 'data/summary_data.json')
    return jsonify(dataset_summary_rows())


def dataset_summary_rows():
    with closing(DatabaseConnection(current_app.config['DB_NAME_ROOT_ALL_DATA'], 'summary_stats', all_data=True)) as db:
        return db.fetch_dataset_summary()

@main.route('/data/column_options.json')
def column_options():
    if dataset_schema() is None:
        return send_from_directory(current_app.static_folder, 'data/column_options.json')
    with open(os.path.join(current_app.static_folder, 'data', 'column_options.json')) as file:
        labels = json.load(file)
    db = DatabaseConnection(current_app.config['DB_NAME_ROOT_ALL_DATA'], 'dataset_metadata', all_data=True)
    try:
        stored_options = db.fetch_dataset_options()
        options = {}
        for field, distinct_values in stored_options.items():
            values = (str(value) for value in distinct_values if value is not None)
            options[field] = {value: labels.get(field, {}).get(value, value) for value in values}
        return options
    finally:
        db.close()

@main.route('/header_options/')
def header_options():
    try:
        return send_file('static\data\column_options.json')
    except Exception as e:
        return str(e)

@main.route('/robots.txt')
@main.route('/sitemap.xml')
def static_from_root():
    return send_from_directory(current_app.static_folder, request.path[1:])

@main.app_errorhandler(403)
def page_forbidden(e):
    return render_template('errors/403.html'), 403

@main.app_errorhandler(404)
def page_not_found(e):
    return render_template('errors/404.html'), 404

@main.app_errorhandler(500)
def internal_server_error(e):
    return render_template('errors/500.html'), 500

@main.app_errorhandler(503)
def service_unavailable(e):
    return render_template('errors/503.html'), 503
