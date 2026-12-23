#!/usr/bin/env python3
"""Produce an offline, new-schema PostgreSQL load package from a complete ingest."""
import argparse
import csv
import gzip
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ingest import LEGACY, EXTRA, digest, fingerprint, normalize

STRICT_FIELDS = LEGACY + EXTRA
FIELDS = STRICT_FIELDS + ('recordid',)
OPTIONS = ('state', 'naicscode', 'businesstype', 'raceethnicity', 'gender', 'veteran',
           'nonprofit', 'dateapproved', 'cd', 'drawtype', 'fundingyear')
CODES = set('AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC AS GU MP PR VI'.split())


def number(value, nullable=False, allow_negative=False):
    if nullable and value == '':
        return None
    try:
        text = value.strip()
        sign = '-?' if allow_negative else ''
        if not re.fullmatch(sign + r'\$?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?', text):
            raise ValueError('invalid numeric value')
        cleaned = text.replace('$', '').replace(',', '')
        d = Decimal(cleaned)
        if not d.is_finite():
            raise ValueError('invalid numeric value')
        return format(d, 'f')
    except (InvalidOperation, ValueError):
        raise ValueError('invalid numeric value')


def ledger_text(value):
    return ' '.join(value.split()).casefold()


def curated_ledger_key(row):
    zipcode = row['zip'].strip()
    if re.fullmatch(r'[0-9]{3,4}', zipcode):
        zipcode = zipcode.zfill(5)
    values = (row['businessname'], row['lender'], normalize('loanamount', row['loanamount']),
              normalize('dateapproved', row['dateapproved']), zipcode)
    if not all(value.strip() for value in values):
        raise ValueError('missing curated ledger identity field')
    return tuple(map(ledger_text, values))


def load_ledger(path, match_key):
    entries = {}
    with path.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        names = reader.fieldnames or []
        mapped = {n.strip().casefold(): n for n in names}
        if len(mapped) != len(names) or not set(LEGACY).union({'updated state'}).issubset(mapped):
            raise ValueError('ledger headers invalid')
        for line, row in enumerate(reader, 2):
            if None in row or any(v is None for v in row.values()):
                raise ValueError('malformed ledger row')
            state = row[mapped['updated state']].strip()
            if not state:
                continue
            if not re.fullmatch(r'[A-Z]{2}', state):
                raise ValueError('invalid ledger state')
            fp = match_key({k: row[mapped[k]] for k in LEGACY})
            if fp in entries:
                raise ValueError('ambiguous ledger fingerprint')
            entries[fp] = {'state': state, 'ledger_row': line, 'matches': [],
                           'address': ledger_text(row[mapped['address']])}
    return entries


def sql_literal(value):
    return "'" + value.replace("'", "''") + "'"


def lookup_stats_sql(schema):
    return f'''CREATE TABLE {schema}.lookup_stats AS
SELECT state, drawtype, fundingyear, COUNT(*) AS loan_count,
       SUM(loanamount) AS loan_amount_sum, SUM(jobsreported) AS jobs_reported_sum
FROM {schema}.loans
GROUP BY state, drawtype, fundingyear;
'''


def summary_sql(s):
    return f'''CREATE TABLE {s}.summary_stats AS
WITH grouped AS (
 SELECT COALESCE(m.state,l.state) AS state, COUNT(*) AS n, COALESCE(SUM(l.jobsreported),0) AS jobs,
 SUM(l.loanamount) AS amount,
 COUNT(*) FILTER (WHERE l.jobsreported > 0 AND COALESCE(m.state,l.state) <> 'AE') AS eligible,
 SUM(l.jobsreported) FILTER (WHERE l.jobsreported > 0 AND COALESCE(m.state,l.state) <> 'AE') AS eligible_jobs,
 SUM(l.loanamount) FILTER (WHERE l.jobsreported > 0 AND COALESCE(m.state,l.state) <> 'AE') AS eligible_amount,
 COUNT(*) FILTER (WHERE l.jobsreported IS NULL OR l.jobsreported = 0) AS nojobs,
 COALESCE(SUM(l.loanamount) FILTER (WHERE l.jobsreported IS NULL OR l.jobsreported = 0),0) AS nojobs_amount
 FROM {s}.loans l LEFT JOIN {s}.manual_summary_states m ON l.recordid=m.recordid GROUP BY COALESCE(m.state,l.state)
)
SELECT state, to_char(n,'FM999,999,999,999,999,990') AS loancount,
 trim(trailing '.' from to_char(jobs,'FM999,999,999,999,999,990.999999')) AS totaljobs,
 '$'||to_char(amount,'FM999,999,999,999,999,990.00') AS totalloanamount,
 '$'||to_char(amount/n,'FM999,999,999,999,999,990.00') AS avgloansize,
 ROUND(eligible_jobs/NULLIF(eligible,0),1) AS jobsperloan,
 CASE WHEN eligible_jobs IS NOT NULL THEN '$'||to_char(eligible_amount/NULLIF(eligible_jobs,0),'FM999,999,999,999,999,990.00') END AS dollarsperjob,
 to_char(nojobs,'FM999,999,999,999,999,990') AS loancountnojobs,
 '$'||to_char(nojobs_amount,'FM999,999,999,999,999,990.00') AS totalloansnojobs,
 CASE WHEN nojobs > 0 THEN '$'||to_char(nojobs_amount/nojobs,'FM999,999,999,999,999,990.00') END AS avgloansizenojobs FROM grouped;
COMMIT;
'''

def build(report_path, ledger_path, schema, output):
    if not re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', schema) or schema == 'public' or schema.startswith('pg_') or schema == 'information_schema':
        raise ValueError('schema must be a non-public lowercase PostgreSQL identifier')
    report_path, ledger_path, output = map(lambda p: Path(p).resolve(), (report_path, ledger_path, output))
    # psql's backslash command parser has its own escaping; disallow unsafe paths.
    if any(c in str(output) for c in "\\\n\r"):
        raise ValueError('output path cannot contain backslashes or newlines')
    report = json.loads(report_path.read_text(encoding='utf-8'))
    if report.get('status') != 'complete' or report.get('subset') is not False or report.get('blockers') != 0:
        raise ValueError('a complete full report without blockers is required')
    outputs = report.get('output_sha256', {})
    names = [name for name in ('canonical.csv', 'canonical.csv.gz') if name in outputs]
    if len(names) != 1:
        raise ValueError('report must identify exactly one canonical output')
    canonical = report_path.parent / names[0]
    if output.exists() or any(output == p or output in p.parents for p in (report_path, ledger_path, canonical)):
        raise ValueError('output must be a new directory outside inputs')
    expected = outputs[names[0]]
    ledger_hash = digest(ledger_path)
    if not expected or digest(canonical) != expected:
        raise ValueError('canonical hash mismatch')
    if report.get('input_sha256', {}).get(str(ledger_path)) != ledger_hash:
        raise ValueError('ledger hash mismatch')
    counts = report.get('counts', {})
    baseline, new = counts.get('baseline_rows'), counts.get('new_loans', 0)
    if any(not isinstance(n, int) or isinstance(n, bool) or n < 0 for n in (baseline, new)) or baseline == 0:
        raise ValueError('report row counts invalid')
    expected_rows = baseline + new
    mode = report.get('coverage_mode')
    match_curated = mode == 'curated_2020_plus_official_2021'
    match_key = curated_ledger_key if match_curated else fingerprint
    entries = load_ledger(ledger_path, match_key)
    ledger_names = {key[0] for key in entries} if match_curated else set()
    output.mkdir(parents=True)
    options = {k: set() for k in OPTIONS}
    codes = set(CODES)
    rows = 0
    canonical_reader = gzip.open(canonical, 'rt', encoding='utf-8-sig', newline='') if canonical.suffix == '.gz' else canonical.open(encoding='utf-8-sig', newline='')
    with canonical_reader as src, (output / 'loans.csv').open('w', encoding='utf-8', newline='') as dst, gzip.open(output / 'normalization.jsonl.gz', 'wt', encoding='utf-8') as audit:
        reader = csv.DictReader(src)
        if reader.fieldnames not in (list(STRICT_FIELDS), list(FIELDS)):
            raise ValueError('canonical headers invalid')
        cohort = reader.fieldnames == list(FIELDS)
        if (cohort and mode != 'curated_2020_plus_official_2021') or (not cohort and mode is not None):
            raise ValueError('report coverage mode does not match canonical columns')
        writer = csv.writer(dst, lineterminator='\n')
        writer.writerow(FIELDS)
        for line, row in enumerate(reader, 2):
            if None in row or any(v is None for v in row.values()) or any(v == r'\N' for v in row.values()):
                raise ValueError(f'malformed canonical row {line}')
            if not cohort:
                if not row['loannumber']:
                    raise ValueError(f'missing SBA loan number on strict row {line}')
                row['recordid'] = 'sba:' + row['loannumber']
            elif not row['recordid'] or (row['loannumber'] and row['recordid'] != 'sba:' + row['loannumber']) or (not row['loannumber'] and not row['recordid'].startswith('legacy:')):
                raise ValueError(f'invalid record identity on row {line}')
            original = dict(row)
            for field in ('loanamount', 'jobsreported'):
                old = row[field]
                is_jobs = field == 'jobsreported'
                try:
                    new = number(old, nullable=is_jobs,
                                 allow_negative=is_jobs and match_curated and not row['loannumber'])
                except ValueError as error:
                    raise ValueError(f'invalid {field} on canonical row {line}') from error
                if new != old and not (new is None and old == ''):
                    audit.write(json.dumps({'recordid': row['recordid'], 'loannumber': row['loannumber'] or None, 'field': field, 'old': old, 'new': new, 'reason': 'numeric PostgreSQL transport representation', 'evidence': {'sourcefile': row['sourcefile'], 'sourcerow': row['sourcerow']}}, ensure_ascii=False) + '\n')
                elif new and new.startswith('-'):
                    audit.write(json.dumps({'recordid': row['recordid'], 'loannumber': None, 'field': field, 'old': old, 'new': new, 'reason': 'preserve signed jobs-reported count from the curated baseline', 'evidence': {'sourcefile': row['sourcefile'], 'sourcerow': row['sourcerow']}}, ensure_ascii=False) + '\n')
                row[field] = new if new is not None else r'\N'
            # The historical ledger predates the official 2021 cohort.
            if not match_curated or (not row['loannumber'] and ledger_text(row['businessname']) in ledger_names):
                try:
                    fp = match_key(original)
                except ValueError:
                    fp = None
                if fp in entries:
                    entries[fp]['matches'].append((row['recordid'], row['loannumber'], row['state'],
                                                   ledger_text(row['address'])))
            for field in OPTIONS:
                options[field].add(row[field])
            if re.fullmatch(r'[A-Z]{2}', row['state']):
                codes.add(row['state'])
            if not row['loannumber']:
                row['loannumber'] = r'\N'
            writer.writerow([row[k] for k in FIELDS])
            rows += 1
    if rows != expected_rows:
        raise ValueError(f'canonical row count {rows} differs from report {expected_rows}')
    with (output / 'manual_summary_states.csv').open('w', encoding='utf-8', newline='') as dst, gzip.open(output / 'manual_preservation.jsonl.gz', 'wt', encoding='utf-8') as audit:
        writer = csv.writer(dst, lineterminator='\n')
        writer.writerow(('recordid', 'state'))
        for item in entries.values():
            matches = item['matches']
            reason = 'preserve manually curated summary-state correction'
            if match_curated and len(matches) > 1 and item['address']:
                address_matches = [match for match in matches if match[3] == item['address']]
                if len(address_matches) == 1:
                    matches = address_matches
                    reason += ' (matched by borrower, lender, amount, date, ZIP, and exact normalized street address)'
            if len(matches) != 1:
                raise ValueError(f"ledger row {item['ledger_row']} has {len(matches)} canonical matches")
            recordid, loan, state, _ = matches[0]
            writer.writerow((recordid, item['state']))
            audit.write(json.dumps({'recordid': recordid, 'loannumber': loan or None, 'original_state': state, 'summary_state': item['state'], 'reason': reason, 'evidence': {'ledgerfile': ledger_path.name, 'ledgerrow': item['ledger_row'], 'ledger_sha256': ledger_hash}}, ensure_ascii=False) + '\n')
    if digest(canonical) != expected or digest(ledger_path) != ledger_hash:
        raise ValueError('input changed during generation')
    files = ('loans.csv', 'manual_summary_states.csv', 'normalization.jsonl.gz', 'manual_preservation.jsonl.gz')
    manifest = {'status': 'complete', 'subset': False, 'source_snapshot': '240930',
                'cohort_mode': mode if cohort else 'full_sba_reconciliation',
                'vintages': ({'2020': 'curated baseline', '2021': 'SBA 240930'} if cohort
                             else {'2020': 'SBA 240930 reconciled with curated baseline', '2021': 'SBA 240930'}),
                'canonical_sha256': expected, 'ledger_sha256': ledger_hash, 'rows': rows,
                'manual_corrections': len(entries), 'source_lineage': ('Curated baseline snapshot and logical row for 2020; SBA CSV and logical row for 2021' if cohort else 'Immutable SBA CSV and logical source row'),
                'planning_estimate': {'canonical_input_bytes': canonical.stat().st_size,
                                      'note': 'Input may be compressed; this size does not bound the typed CSV, audits, SQL or peak space.'},
                'files': {name: {'sha256': digest(output / name), 'bytes': (output / name).stat().st_size} for name in files}}
    opt = {k: sorted(v) for k, v in options.items()}
    s = '"' + schema + '"'
    def copy(name, file):
        return f"\\copy {s}.{name} FROM {sql_literal(str(output / file))} WITH (FORMAT csv, HEADER true, NULL '\\N')\n"
    columns = ', '.join(f'"{f}" ' + ('numeric' if f in ('loanamount', 'jobsreported') else 'text') + (' PRIMARY KEY' if f == 'recordid' else '') for f in FIELDS)
    sql = "\\set ON_ERROR_STOP on\nBEGIN;\nSET LOCAL standard_conforming_strings = on;\n" + f'CREATE SCHEMA {s};\nCREATE TABLE {s}.loans ({columns});\n'
    sql += copy('loans', 'loans.csv')
    sql += f'CREATE UNIQUE INDEX loans_loannumber_idx ON {s}.loans (loannumber) WHERE loannumber IS NOT NULL;\n'
    sql += f'CREATE INDEX loans_state_amount_idx ON {s}.loans (state, loanamount DESC NULLS LAST);\n'
    sql += f'CREATE INDEX loans_draw_year_idx ON {s}.loans (drawtype, fundingyear);\n'
    sql += f'CREATE INDEX loans_amount_idx ON {s}.loans (loanamount DESC NULLS LAST);\n'
    sql += f'CREATE TABLE {s}.manual_summary_states (recordid text PRIMARY KEY REFERENCES {s}.loans(recordid), state text NOT NULL);\n'
    sql += copy('manual_summary_states', 'manual_summary_states.csv')
    for suffix in ('merged', 'unstated'):
        sql += f'CREATE VIEW {s}."ppp_data_all_{suffix}" AS SELECT * FROM {s}.loans;\n'
    for code in sorted(codes):
        sql += f"CREATE VIEW {s}.\"ppp_data_all_{code.lower()}\" AS SELECT * FROM {s}.loans WHERE state = '{code}';\n"
    sql += f'''CREATE TABLE {s}.dataset_metadata (id integer PRIMARY KEY CHECK (id = 1), options jsonb NOT NULL, release_manifest jsonb NOT NULL);
INSERT INTO {s}.dataset_metadata VALUES (1, {sql_literal(json.dumps(opt, ensure_ascii=False))}::jsonb, {sql_literal(json.dumps(manifest, ensure_ascii=False))}::jsonb);
'''
    sql += lookup_stats_sql(s) + summary_sql(s)
    (output / 'load.sql').write_text(sql, encoding='utf-8')
    manifest['files']['load.sql'] = {'sha256': digest(output / 'load.sql'), 'bytes': (output / 'load.sql').stat().st_size}
    (output / 'package.json').write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--report', type=Path, required=True)
    p.add_argument('--ledger', type=Path, required=True)
    p.add_argument('--schema', required=True)
    p.add_argument('--output-dir', type=Path, required=True)
    a = p.parse_args()
    build(a.report, a.ledger, a.schema, a.output_dir)


if __name__ == '__main__':
    main()
