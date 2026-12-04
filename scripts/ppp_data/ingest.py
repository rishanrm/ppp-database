#!/usr/bin/env python3
"""Reconcile an authoritative curated baseline with immutable SBA PPP CSVs."""
import argparse
import csv
import codecs
import datetime as dt
import hashlib
import gzip
import json
import re
import sqlite3
import sys
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

LEGACY = ('loanamount', 'businessname', 'address', 'city', 'state', 'zip',
          'naicscode', 'businesstype', 'raceethnicity', 'gender', 'veteran',
          'nonprofit', 'jobsreported', 'dateapproved', 'lender', 'cd')
EXTRA = ('loannumber', 'drawtype', 'fundingyear', 'sourcefile', 'sourcerow')
SOURCE = ('InitialApprovalAmount', 'BorrowerName', 'BorrowerAddress', 'BorrowerCity',
          'BorrowerState', 'BorrowerZip', 'NAICSCode', 'BusinessType',
          'Race', 'Gender', 'Veteran', 'NonProfit', 'JobsReported',
          'DateApproved', 'OriginatingLender', 'CD')
EXPECTED = {'public_150k_plus_240930.csv'} | {
    f'public_up_to_150k_{n}_240930.csv' for n in range(1, 13)}
REQUIRED = set(SOURCE) | {'LoanNumber', 'ProcessingMethod', 'Ethnicity'}
IDENTITY = ('businessname', 'address', 'city', 'zip', 'loanamount', 'dateapproved', 'lender')


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def amount(s):
    try:
        d = Decimal(s.replace(',', '').replace('$', ''))
        if not d.is_finite() or d < 0:
            raise ValueError('invalid amount')
        cents = d.quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        raise ValueError('invalid amount')
    if cents != d:
        raise ValueError('amount has fractional cents; no rounding applied')
    return format(cents, 'f')


def race_ethnicity(row):
    return ' / '.join(value.strip() for value in (row['Race'], row['Ethnicity']) if value.strip())


def date(s):
    for fmt in ('%m/%d/%Y', '%Y-%m-%d', '%m/%d/%y'):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError('invalid date')


def normalize(field, value):
    v = value.strip()
    if field == 'loanamount':
        return amount(v)
    if field == 'dateapproved':
        return date(v)
    return v


def fingerprint(row):
    vals = []
    for field in IDENTITY:
        v = normalize(field, row[field])
        if not v:
            raise ValueError('missing ' + field)
        if field == 'zip' and not re.fullmatch(r'\d{5}(?:-\d{4}|\d{4})?', v):
            raise ValueError('invalid zip')
        vals.append(' '.join(v.split()).casefold())
    return hashlib.sha256(json.dumps(vals, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).digest()


def read_csv(path, required, encoding='utf-8-sig'):
    f = (gzip.open(path, 'rt', encoding=encoding, errors='strict', newline='')
         if path.suffix == '.gz' else path.open('r', encoding=encoding, errors='strict', newline=''))
    try:
        reader = csv.DictReader(f)
        headers = reader.fieldnames
        if not headers or len(headers) != len(set(headers)) or not required.issubset(headers):
            raise ValueError(f'{path.name}: missing or duplicate headers; missing {sorted(required - set(headers or []))}')
        return f, reader, headers
    except Exception:
        f.close()
        raise


def load_manifest(path, subset):
    data = json.loads(path.read_text(encoding='utf-8'))
    entries = data['files']
    if not isinstance(entries, list) or not entries:
        raise ValueError('manifest files must be a nonempty list')
    names = [e['name'] for e in entries]
    if len(set(names)) != len(names) or any(Path(n).name != n for n in names):
        raise ValueError('manifest names must be unique basenames')
    if not subset and set(names) != EXPECTED:
        raise ValueError('full mode requires exactly the 13 official filenames')
    for entry in entries:
        if not re.fullmatch(r'[0-9a-f]{64}', entry['sha256']):
            raise ValueError('each manifest SHA-256 must be lowercase hexadecimal')
        entry['encoding'] = entry.get('encoding', 'utf-8-sig')
        try:
            codecs.lookup(entry['encoding'])
        except (LookupError, TypeError):
            raise ValueError(f"unknown source encoding for {entry['name']}")
    return sorted(entries, key=lambda e: e['name'])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--baseline', required=True, type=Path)
    p.add_argument('--baseline-manifest', type=Path, help='required in full mode: pinned baseline export receipt')
    p.add_argument('--ledger', required=True, type=Path, help='existing manual state-change ledger, read only')
    p.add_argument('--manifest', required=True, type=Path)
    p.add_argument('--source-dir', required=True, type=Path)
    p.add_argument('--output-dir', required=True, type=Path, help='new directory; never overwrite inputs')
    p.add_argument('--subset', action='store_true', help='synthetic/subset run; always incomplete')
    args = p.parse_args()
    entries = load_manifest(args.manifest, args.subset)
    if not args.subset and not args.baseline_manifest:
        raise ValueError('full mode requires --baseline-manifest')
    receipt = None
    if args.baseline_manifest:
        receipt = json.loads(args.baseline_manifest.read_text(encoding='utf-8'))
        if (not isinstance(receipt.get('row_count'), int) or isinstance(receipt.get('row_count'), bool)
                or receipt['row_count'] <= 0 or not isinstance(receipt.get('headers'), list)
                or not isinstance(receipt.get('sha256'), str)
                or not re.fullmatch(r'[0-9a-f]{64}', receipt['sha256'])
                or any(not isinstance(receipt.get(k), str) or not receipt[k].strip()
                       for k in ('exported_from', 'exported_at'))):
            raise ValueError('invalid baseline receipt: require sha256, positive row_count, headers, exported_from and exported_at')
    inputs = [args.baseline, args.ledger, args.manifest] + ([args.baseline_manifest] if args.baseline_manifest else []) + [args.source_dir / x['name'] for x in entries]
    out = args.output_dir.resolve()
    if out.exists() or any(out == x.resolve() or out in x.resolve().parents for x in inputs):
        raise ValueError('output directory must be new and must not contain any input')
    hashes = {str(x.resolve()): digest(x) for x in inputs}
    if receipt and hashes[str(args.baseline.resolve())] != receipt['sha256']:
        raise ValueError('baseline hash differs from receipt')
    for entry in entries:
        path = args.source_dir / entry['name']
        if hashes[str(path.resolve())] != entry['sha256']:
            raise ValueError(f"hash mismatch: {entry['name']}")
    out.mkdir(parents=True)
    db = sqlite3.connect(out / 'staging.sqlite3')
    db.executescript('''CREATE TABLE baseline(id INTEGER PRIMARY KEY, fp BLOB, issue TEXT);
        CREATE INDEX bfp ON baseline(fp);
        CREATE TABLE loans(loan TEXT PRIMARY KEY, fp BLOB, raw BLOB, file INTEGER, rownum INTEGER, draw TEXT, year TEXT, issue TEXT);
        CREATE INDEX lfp ON loans(fp);
        CREATE TABLE conflicts(loan TEXT PRIMARY KEY);
    ''')
    counts = Counter()
    coverage = {}
    with gzip.open(out / 'audit.jsonl.gz', 'wt', encoding='utf-8') as audit, gzip.open(out / 'review.jsonl.gz', 'wt', encoding='utf-8') as review:
        def emit(f, obj):
            f.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + '\n')
        def problem(kind, **kw):
            counts[kind] += 1
            emit(review, {'kind': kind, **kw})
        def change(file, row, field, old, new, reason, loan):
            if old != new:
                emit(audit, {'sourcefile': file, 'sourcerow': row, 'loannumber': loan, 'field': field,
                             'old': old, 'new': new, 'reason': reason,
                             'evidence': {'file': file, 'row': row}})
        f, reader, headers = read_csv(args.baseline, set(LEGACY))
        if len(headers) != len(LEGACY) or set(headers) != set(LEGACY):
            f.close()
            raise ValueError('baseline headers must contain exactly the 16 legacy columns; export extra fields separately')
        if receipt and headers != receipt['headers']:
            f.close()
            raise ValueError('baseline headers differ from receipt')
        with f:
            for n, row in enumerate(reader, 2):
                counts['baseline_rows'] += 1
                issue = None
                try:
                    if None in row or any(row[k] is None for k in LEGACY):
                        raise ValueError('malformed CSV row')
                    fp = fingerprint(row)
                except ValueError as e:
                    fp, issue = None, str(e)
                    problem('invalid_baseline', file=args.baseline.name, row=n, reason=issue)
                db.execute('INSERT INTO baseline VALUES (?,?,?)', (n, fp, issue))
        if not args.subset and not counts['baseline_rows']:
            problem('empty_baseline', file=args.baseline.name, reason='full mode requires at least one baseline row')
        if receipt and counts['baseline_rows'] != receipt['row_count']:
            problem('baseline_count_mismatch', file=args.baseline.name, expected=receipt['row_count'], actual=counts['baseline_rows'], reason='baseline export row count differs from receipt')
        for fileid, entry in enumerate(entries):
            name = entry['name']
            encoding = entry['encoding']
            emit(audit, {'sourcefile': name, 'sourcerow': None, 'field': None,
                         'old': 'original bytes', 'new': encoding,
                         'reason': 'strict decoding declared by source manifest; original bytes retained',
                         'evidence': {'file': name, 'sha256': entry['sha256'], 'encoding': encoding}})
            f, reader, headers = read_csv(args.source_dir / name, REQUIRED, encoding)
            local = Counter()
            with f:
                for n, row in enumerate(reader, 2):
                    local['rows'] += 1
                    counts['source_rows'] += 1
                    if None in row or any(row[k] is None for k in REQUIRED):
                        problem('invalid_source', file=name, row=n, reason='malformed CSV row')
                        continue
                    loan = row['LoanNumber'].strip()
                    if not loan:
                        problem('invalid_source', file=name, row=n, reason='missing LoanNumber')
                        continue
                    # Compare all source fields, not just the projected legacy fields.
                    raw = hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).digest()
                    existing = db.execute('SELECT raw,file,rownum FROM loans WHERE loan=?', (loan,)).fetchone()
                    if existing:
                        if existing[0] == raw:
                            problem('duplicate_loan', loan=loan, file=name, row=n,
                                    first_file=entries[existing[1]]['name'], first_row=existing[2], reason='identical full source row excluded')
                        else:
                            db.execute('INSERT OR IGNORE INTO conflicts VALUES (?)', (loan,))
                            problem('conflicting_loan', loan=loan, file=name, row=n,
                                    first_file=entries[existing[1]]['name'], first_row=existing[2], reason='same LoanNumber with different source fields')
                        continue
                    projected = dict(zip(LEGACY, (row[k] for k in SOURCE)))
                    projected['raceethnicity'] = race_ethnicity(row)
                    if not re.fullmatch(r'[A-Z]{2}', projected['state'].strip()):
                        problem('source_state_anomaly', file=name, row=n, loan=loan, value=projected['state'], reason='optional borrower state retained as supplied')
                    issue = None
                    try:
                        fp = fingerprint(projected)
                        draw = {'PPP': 'First draw', 'PPS': 'Second draw'}.get(row['ProcessingMethod'].strip())
                        if not draw:
                            raise ValueError('unverified ProcessingMethod')
                        year = date(projected['dateapproved'].strip())[:4]
                    except ValueError as e:
                        fp, draw, year, issue = None, None, None, str(e)
                        problem('invalid_source', file=name, row=n, loan=loan, reason=issue)
                    db.execute('INSERT INTO loans VALUES (?,?,?,?,?,?,?,?)',
                               (loan, fp, raw, fileid, n, draw, year, issue))
                    if local['rows'] % 10000 == 0:
                        db.commit()
            if not args.subset and not local['rows']:
                problem('empty_source', file=name, reason='full mode requires at least one source row per file')
            coverage[name] = {'sha256': entry['sha256'], 'encoding': encoding, 'rows': local['rows'], 'headers': headers}
            db.commit()
        # Baseline rows must match exactly one unique source loan and vice versa.
        partial = out / 'canonical.incomplete.csv'
        with partial.open('w', encoding='utf-8', newline='') as result:
            writer = csv.DictWriter(result, fieldnames=LEGACY + EXTRA, extrasaction='ignore')
            writer.writeheader()
            baseline_file, baseline_reader, _ = read_csv(args.baseline, set(LEGACY))
            with baseline_file:
                for bid, row in enumerate(baseline_reader, 2):
                    record = db.execute('SELECT fp,issue FROM baseline WHERE id=?', (bid,)).fetchone()
                    if record is None:
                        raise ValueError('baseline changed during processing')
                    fp, issue = record
                    candidates = db.execute('SELECT loan,file,rownum,draw,year FROM loans WHERE fp=? AND issue IS NULL AND loan NOT IN (SELECT loan FROM conflicts) LIMIT 2', (fp,)).fetchall() if fp else []
                    bcount = db.execute('SELECT COUNT(*) FROM baseline WHERE fp=?', (fp,)).fetchone()[0] if fp else 0
                    if len(candidates) != 1 or bcount != 1:
                        if not issue:
                            problem('unmatched_or_ambiguous_baseline', file=args.baseline.name, row=bid,
                                    reason=f'{bcount} baseline and {len(candidates)} source matches (source count capped at 2)')
                        row.update(dict.fromkeys(EXTRA, ''))
                        row['drawtype'] = 'Unverified legacy'
                    else:
                        loan, fileid, sn, draw, year = candidates[0]
                        file = entries[fileid]['name']
                        row.update(dict(zip(EXTRA, (loan, draw, year, file, sn))))
                        for field in EXTRA:
                            change(file, sn, field, None, row[field], f'unambiguous baseline match at {args.baseline.name} row {bid}', loan)
                        counts['baseline_matched'] += 1
                    writer.writerow(row)
            # Reread originals instead of retaining millions of projected rows in SQLite.
            for fileid, entry in enumerate(entries):
                file = entry['name']
                source_file, source_reader, _ = read_csv(args.source_dir / file, REQUIRED, entry['encoding'])
                with source_file:
                    for sn, source in enumerate(source_reader, 2):
                        if None in source or not source.get('LoanNumber'):
                            continue
                        loan = source['LoanNumber'].strip()
                        record = db.execute('SELECT fp,raw,draw,year FROM loans WHERE loan=? AND file=? AND rownum=? AND issue IS NULL AND loan NOT IN (SELECT loan FROM conflicts)', (loan, fileid, sn)).fetchone()
                        if not record:
                            continue
                        fp, raw, draw, year = record
                        current_raw = hashlib.sha256(json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).digest()
                        if current_raw != raw:
                            raise ValueError(f'{file} row {sn} changed during processing')
                        if db.execute('SELECT 1 FROM baseline WHERE fp=? LIMIT 1', (fp,)).fetchone():
                            continue
                        rawrow = dict(zip(LEGACY, (source[k] for k in SOURCE)))
                        rawrow['raceethnicity'] = race_ethnicity(source)
                        clean = {}
                        for field, old in rawrow.items():
                            clean[field] = normalize(field, old)
                            if field != 'raceethnicity':
                                change(file, sn, field, old, clean[field], 'trim whitespace and normalize amount/date', loan)
                        change(file, sn, 'raceethnicity', {'Race': source['Race'], 'Ethnicity': source['Ethnicity']}, clean['raceethnicity'],
                               'combine trimmed SBA Race and Ethnicity with a literal slash separator', loan)
                        clean.update(dict(zip(EXTRA, (loan, draw, year, file, sn))))
                        for field in EXTRA:
                            change(file, sn, field, None, clean[field], 'source identity and verified processing method', loan)
                        writer.writerow(clean)
                        counts['new_loans'] += 1
        db.commit()
        blockers = sum(counts[k] for k in ('invalid_baseline', 'invalid_source', 'conflicting_loan', 'unmatched_or_ambiguous_baseline', 'empty_baseline', 'empty_source', 'baseline_count_mismatch'))
        complete = not args.subset and not blockers
        report = {'status': 'complete' if complete else 'incomplete', 'subset': args.subset,
                  'blockers': blockers, 'counts': dict(counts), 'coverage': coverage,
                  'input_sha256': hashes, 'baseline_columns': list(LEGACY), 'baseline_receipt': receipt,
                  'source_lineage': 'Original immutable CSV file and logical CSV row number (header is row 1).',
                  'ledger_role': 'Preserved read-only; summary-state changes are not applied to searchable state.'}
    db.close()
    # Recheck byte integrity after processing before making a publishable filename.
    changed = [str(x.resolve()) for x in inputs if digest(x) != hashes[str(x.resolve())]]
    if changed:
        report['status'] = 'incomplete'
        report['changed_inputs'] = changed
        report['blockers'] += len(changed)
        complete = False
    if complete:
        partial.rename(out / 'canonical.csv')
    output_csv = out / ('canonical.csv' if complete else 'canonical.incomplete.csv')
    report['output_sha256'] = {x.name: digest(x) for x in (output_csv, out / 'audit.jsonl.gz', out / 'review.jsonl.gz')}
    (out / 'report.json').write_text(json.dumps(report, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(json.dumps({'status': report['status'], 'blockers': report['blockers'], 'output': str(out)}))
    return 0 if complete else 2


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, UnicodeError, json.JSONDecodeError, sqlite3.Error) as exc:
        print(f'ingest failed: {exc}', file=sys.stderr)
        sys.exit(1)
