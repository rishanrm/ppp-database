#!/usr/bin/env python3
"""Preserve the curated 2020 snapshot and append official 2021 PPP loans."""
import argparse
import csv
import gzip
import hashlib
import json
import re
import sqlite3
import sys
import uuid
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ingest import LEGACY, EXTRA, SOURCE, REQUIRED, date, digest, load_manifest, read_csv

FIELDS = LEGACY + EXTRA + ('recordid',)
TIMELINE = 'https://legacy.sba.gov/article/2021/jan/08/sba-treasury-announce-ppp-re-opening-issue-new-guidance'


def money(value):
    try:
        number = Decimal(value.strip().replace(',', '').replace('$', ''))
        if not number.is_finite() or number < 0 or number != number.quantize(Decimal('0.01')):
            raise ValueError('invalid amount or fractional cents')
        return format(number, '.2f')
    except InvalidOperation:
        raise ValueError('invalid amount or fractional cents')


def rawhash(row):
    return hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).digest()


def progress(phase, file, count):
    print(json.dumps({'phase': phase, 'file': file, 'rows': count}), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--baseline', required=True, type=Path)
    p.add_argument('--baseline-manifest', type=Path)
    p.add_argument('--ledger', required=True, type=Path)
    p.add_argument('--manifest', required=True, type=Path)
    p.add_argument('--source-dir', required=True, type=Path)
    p.add_argument('--output-dir', required=True, type=Path)
    p.add_argument('--subset', action='store_true', help='always incomplete; synthetic checks only')
    p.add_argument('--compress-output', action='store_true', help='write the canonical CSV as gzip')
    args = p.parse_args()
    entries = load_manifest(args.manifest, args.subset)
    if not args.subset and not args.baseline_manifest:
        raise ValueError('full mode requires --baseline-manifest')
    receipt = None
    if args.baseline_manifest:
        receipt = json.loads(args.baseline_manifest.read_text(encoding='utf-8'))
        public_snapshot_id = receipt.get('public_snapshot_id')
        try:
            parsed_id = uuid.UUID(hex=public_snapshot_id) if isinstance(public_snapshot_id, str) else None
        except (ValueError, AttributeError):
            parsed_id = None
        if parsed_id is None or parsed_id.version != 4 or parsed_id.hex != public_snapshot_id:
            raise ValueError('invalid public snapshot ID in baseline receipt')
        if (not isinstance(receipt.get('row_count'), int) or isinstance(receipt.get('row_count'), bool)
            or receipt['row_count'] <= 0 or not isinstance(receipt.get('headers'), list)
            or not isinstance(receipt.get('sha256'), str) or not re.fullmatch(r'[0-9a-f]{64}', receipt['sha256'])
            or any(not isinstance(receipt.get(k), str) or not receipt[k].strip() for k in ('exported_from', 'exported_at'))):
            raise ValueError('invalid baseline receipt')
    if receipt is None:
        public_snapshot_id = uuid.uuid4().hex
    inputs = [args.baseline, args.ledger, args.manifest] + ([args.baseline_manifest] if args.baseline_manifest else []) + [args.source_dir / e['name'] for e in entries]
    out = args.output_dir.resolve()
    if out.exists() or any(out == x.resolve() or out in x.resolve().parents for x in inputs):
        raise ValueError('output directory must be new and must not contain any input')
    hashes = {str(path.resolve()): digest(path) for path in inputs}
    baseline_sha = hashes[str(args.baseline.resolve())]
    if receipt and receipt['sha256'] != baseline_sha:
        raise ValueError('baseline hash differs from receipt')
    for entry in entries:
        if hashes[str((args.source_dir / entry['name']).resolve())] != entry['sha256']:
            raise ValueError('source hash mismatch: ' + entry['name'])
    out.mkdir(parents=True)
    db = sqlite3.connect(out / 'staging.sqlite3')
    db.executescript('''CREATE TABLE loans(loan TEXT PRIMARY KEY, raw BLOB, file INTEGER, rownum INTEGER, year TEXT) WITHOUT ROWID;
        CREATE TABLE conflicts(loan TEXT PRIMARY KEY);''')
    counts, coverage = Counter(), {}
    with gzip.open(out / 'audit.jsonl.gz', 'wt', encoding='utf-8') as audit, gzip.open(out / 'review.jsonl.gz', 'wt', encoding='utf-8') as review:
        def emit(stream, obj):
            stream.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + '\n')
        def issue(kind, **details):
            counts[kind] += 1
            emit(review, {'kind': kind, **details})
        def change(file, row, loan, field, old, new, reason, evidence=None):
            emit(audit, {'sourcefile': file, 'sourcerow': row, 'loannumber': loan, 'field': field,
                         'old': old, 'new': new, 'reason': reason,
                         'evidence': evidence or {'file': file, 'row': row}})
        for fileid, entry in enumerate(entries):
            name, encoding = entry['name'], entry['encoding']
            change(name, None, None, None, 'original bytes', encoding, 'strict decoding declared by source manifest',
                   {'file': name, 'sha256': entry['sha256'], 'encoding': encoding})
            f, reader, headers = read_csv(args.source_dir / name, REQUIRED, encoding)
            local = 0
            with f:
                for n, row in enumerate(reader, 2):
                    local += 1
                    counts['source_rows'] += 1
                    if local % 100000 == 0:
                        progress('index', name, local)
                        db.commit()
                    if None in row or any(row[k] is None for k in REQUIRED):
                        issue('invalid_source', file=name, row=n, reason='malformed CSV row')
                        continue
                    loan = row['LoanNumber'].strip()
                    if not loan:
                        issue('invalid_source', file=name, row=n, reason='missing LoanNumber')
                        continue
                    year = None
                    try:
                        year = date(row['DateApproved'].strip())[:4]
                        if year not in ('2020', '2021'):
                            raise ValueError('unknown approval year')
                        if row['ProcessingMethod'].strip() not in ('PPP', 'PPS'):
                            raise ValueError('unknown ProcessingMethod')
                        try:
                            money(row['InitialApprovalAmount'])
                        except ValueError as exc:
                            if year != '2020':
                                raise
                            issue('archived_2020_amount_review', file=name, row=n, loan=loan,
                                  reason=str(exc),
                                  disposition='raw 2020 amount is not imported; curated baseline is preserved')
                    except ValueError as exc:
                        year = None
                        issue('invalid_source', file=name, row=n, loan=loan, reason=str(exc))
                    if year == '2020':
                        counts['archived_2020_rows'] += 1
                    raw = rawhash(row)
                    prior = db.execute('SELECT raw,file,rownum FROM loans WHERE loan=?', (loan,)).fetchone()
                    if prior:
                        if prior[0] == raw:
                            issue('duplicate_loan', loan=loan, file=name, row=n, first_file=entries[prior[1]]['name'], first_row=prior[2], reason='identical full source row excluded')
                        else:
                            db.execute('INSERT OR IGNORE INTO conflicts VALUES (?)', (loan,))
                            issue('conflicting_loan', loan=loan, file=name, row=n, first_file=entries[prior[1]]['name'], first_row=prior[2], reason='same LoanNumber has different source fields')
                    else:
                        db.execute('INSERT INTO loans VALUES (?,?,?,?,?)', (loan, raw, fileid, n, year))
            if not args.subset and not local:
                issue('empty_source', file=name, reason='full mode requires nonempty sources')
            coverage[name] = {'sha256': entry['sha256'], 'encoding': encoding, 'rows': local, 'headers': headers}
            db.commit()
            progress('indexed', name, local)
        suffix = '.gz' if args.compress_output else ''
        partial = out / ('canonical.incomplete.csv' + suffix)
        output_file = gzip.open(partial, 'wt', encoding='utf-8', newline='') if args.compress_output else partial.open('w', encoding='utf-8', newline='')
        with output_file as output:
            writer = csv.DictWriter(output, fieldnames=FIELDS, extrasaction='ignore')
            writer.writeheader()
            f, reader, headers = read_csv(args.baseline, set(LEGACY))
            if len(headers) != len(LEGACY) or set(headers) != set(LEGACY):
                f.close()
                raise ValueError('baseline must contain exactly 16 legacy columns')
            if receipt and receipt['headers'] != headers:
                f.close()
                raise ValueError('baseline headers differ from receipt')
            with f:
                for n, row in enumerate(reader, 2):
                    counts['baseline_rows'] += 1
                    if counts['baseline_rows'] % 100000 == 0:
                        progress('baseline', args.baseline.name, counts['baseline_rows'])
                    try:
                        if None in row or any(row[k] is None for k in LEGACY):
                            raise ValueError('malformed baseline row')
                        if date(row['dateapproved'].strip())[:4] != '2020':
                            raise ValueError('baseline approval date is not in 2020')
                    except ValueError as exc:
                        issue('invalid_baseline', file=args.baseline.name, row=n, reason=str(exc))
                    metadata = {'loannumber': '', 'drawtype': 'First draw', 'fundingyear': '2020',
                                'sourcefile': args.baseline.name, 'sourcerow': n,
                                'recordid': f'legacy:{public_snapshot_id}:{n}'}
                    row.update(metadata)
                    for field, value in metadata.items():
                        change(args.baseline.name, n, None, field, None, value,
                               'curated 2020 baseline; local record ID is not an SBA LoanNumber',
                               {'public_snapshot_id': public_snapshot_id, 'baseline_row': n, 'program_timeline': TIMELINE})
                    writer.writerow(row)
            if not args.subset and not counts['baseline_rows']:
                issue('empty_baseline', file=args.baseline.name, reason='full mode requires nonempty baseline')
            if receipt and counts['baseline_rows'] != receipt['row_count']:
                issue('baseline_count_mismatch', expected=receipt['row_count'], actual=counts['baseline_rows'])
            progress('baseline_complete', args.baseline.name, counts['baseline_rows'])
            for fileid, entry in enumerate(entries):
                name = entry['name']
                f, reader, _ = read_csv(args.source_dir / name, REQUIRED, entry['encoding'])
                local = 0
                with f:
                    for n, source in enumerate(reader, 2):
                        local += 1
                        if local % 100000 == 0:
                            progress('emit', name, local)
                        if None in source or not source.get('LoanNumber'):
                            continue
                        loan = source['LoanNumber'].strip()
                        record = db.execute('SELECT raw FROM loans WHERE loan=? AND file=? AND rownum=? AND year=? AND loan NOT IN (SELECT loan FROM conflicts)', (loan, fileid, n, '2021')).fetchone()
                        if not record:
                            continue
                        if rawhash(source) != record[0]:
                            raise ValueError(f'{name} row {n} changed during processing')
                        raw = dict(zip(LEGACY, (source[k] for k in SOURCE)))
                        race, ethnicity = source['Race'], source['Ethnicity']
                        parts = [v.strip() for v in (race, ethnicity) if v.strip()]
                        raw['raceethnicity'] = ' / '.join(parts)
                        clean = {}
                        for field, old in raw.items():
                            if field == 'loanamount':
                                new = money(old)
                            elif field == 'dateapproved':
                                new = date(old.strip())
                            else:
                                new = old.strip()
                            clean[field] = new
                            if old != new and field != 'raceethnicity':
                                change(name, n, loan, field, old, new, 'trim whitespace and normalize date or exact decimal representation')
                        change(name, n, loan, 'raceethnicity', {'Race': race, 'Ethnicity': ethnicity}, clean['raceethnicity'], 'combine nonempty trimmed source components')
                        for field, pattern in (('state', r'[A-Z]{2}'), ('zip', r'\d{5}(?:-\d{4}|\d{4})?'), ('cd', r'(?:[A-Z]{2}-)?\d{1,2}')):
                            if not re.fullmatch(pattern, clean[field]):
                                issue('geography_review', file=name, row=n, loan=loan, field=field, value=clean[field], reason='missing or malformed value retained without correction')
                        cd_state = re.fullmatch(r'([A-Z]{2})-\d{1,2}', clean['cd'])
                        if cd_state and re.fullmatch(r'[A-Z]{2}', clean['state']) and cd_state.group(1) != clean['state']:
                            issue('geography_review', file=name, row=n, loan=loan, field='cd', value=clean['cd'], reason='district state prefix differs from borrower state; retained without correction')
                        if source['LoanNumber'] != loan:
                            change(name, n, loan, 'loannumber', source['LoanNumber'], loan, 'trim source LoanNumber whitespace')
                        metadata = {'loannumber': loan, 'drawtype': {'PPP': 'First draw', 'PPS': 'Second draw'}[source['ProcessingMethod'].strip()],
                                    'fundingyear': '2021', 'sourcefile': name, 'sourcerow': n, 'recordid': 'sba:' + loan}
                        clean.update(metadata)
                        for field, value in metadata.items():
                            change(name, n, loan, field, None, value, 'verified SBA source identity and processing method')
                        writer.writerow(clean)
                        counts['new_loans'] += 1
                progress('emitted', name, local)
        db.commit()
        blockers = sum(counts[k] for k in ('invalid_source', 'conflicting_loan', 'empty_source', 'invalid_baseline', 'empty_baseline', 'baseline_count_mismatch'))
        complete = not args.subset and not blockers
        for key in ('baseline_rows', 'new_loans', 'source_rows', 'archived_2020_rows'):
            counts.setdefault(key, 0)
        report = {'status': 'complete' if complete else 'incomplete', 'coverage_mode': 'curated_2020_plus_official_2021',
                  'scope': 'Preserved curated 2020 cohort plus official 2021 loans; not a refresh of 2020 SBA data.',
                  'subset': args.subset, 'blockers': blockers, 'counts': dict(counts), 'coverage': coverage,
                  'input_sha256': hashes, 'baseline_receipt': receipt,
                  'geography_review': 'Missing or malformed values are flagged. Geographic ZIP/CD consistency is not inferred or verified.',
                  'ledger_role': 'Read-only summary-state ledger, never applied to searchable state.'}
    db.close()
    changed = [str(path.resolve()) for path in inputs if digest(path) != hashes[str(path.resolve())]]
    if changed:
        report['status'] = 'incomplete'
        report['changed_inputs'] = changed
        report['blockers'] += len(changed)
        complete = False
    if complete:
        partial.rename(out / ('canonical.csv' + suffix))
    result = out / (('canonical.csv' if complete else 'canonical.incomplete.csv') + suffix)
    report['output_sha256'] = {path.name: digest(path) for path in (result, out / 'audit.jsonl.gz', out / 'review.jsonl.gz')}
    (out / 'report.json').write_text(json.dumps(report, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(json.dumps({'status': report['status'], 'blockers': report['blockers'], 'output': str(out)}), flush=True)
    return 0 if complete else 2


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, UnicodeError, sqlite3.Error) as exc:
        print(f'extension failed: {exc}', file=sys.stderr)
        sys.exit(1)
