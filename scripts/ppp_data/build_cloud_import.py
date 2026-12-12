#!/usr/bin/env python3
"""Convert a verified stage package to a streaming Cloud SQL import artifact."""
import argparse
import csv
import gzip
import json
import os
import re
import sys
from pathlib import Path

import build_stage
from ingest import digest


FILES = ('loans.csv', 'manual_summary_states.csv', 'normalization.jsonl.gz',
         'manual_preservation.jsonl.gz', 'load.sql')


def escape(value):
    if '\x00' in value:
        raise ValueError('NUL in COPY input')
    if value == r'\N':
        return value
    return (value.replace('\\', '\\\\').replace('\t', r'\t')
            .replace('\r', r'\r').replace('\n', r'\n'))


def verified(path, info):
    if not isinstance(info, dict) or not re.fullmatch(r'[0-9a-f]{64}', str(info.get('sha256', ''))):
        raise ValueError('invalid package file hash')
    if path.is_symlink() or not path.is_file() or path.stat().st_size != info.get('bytes') or digest(path) != info['sha256']:
        raise ValueError(f'package file integrity mismatch: {path.name}')


def build(package, output):
    package, output = Path(package).resolve(), Path(output).resolve()
    receipt = Path(str(output) + '.receipt.json')
    incomplete = Path(str(output) + '.incomplete')
    incomplete_receipt = Path(str(receipt) + '.incomplete')
    if not str(output).endswith('.sql.gz') or any(p.exists() for p in (output, receipt, incomplete, incomplete_receipt)) or output == package or package in output.parents:
        raise ValueError('output must be a fresh .sql.gz outside the package')
    manifest_path = package / 'package.json'
    manifest_hash = digest(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if manifest.get('status') != 'complete' or manifest.get('subset') is not False:
        raise ValueError('complete stage package required')
    counts = (manifest.get('rows'), manifest.get('manual_corrections'))
    if any(not isinstance(n, int) or isinstance(n, bool) or n < 0 for n in counts) or counts[0] == 0:
        raise ValueError('invalid package row counts')
    files = manifest.get('files', {})
    if set(files) != set(FILES):
        raise ValueError('unexpected package files')
    for name in FILES:
        verified(package / name, files[name])
    # Generated SQL is modest in size, except for its precomputed options metadata.
    with (package / 'load.sql').open(encoding='utf-8', newline='') as src:
        if src.readline() != '\\set ON_ERROR_STOP on\n' or src.readline() != 'BEGIN;\n' or src.readline() != 'SET LOCAL standard_conforming_strings = on;\n':
            raise ValueError('invalid SQL prologue')
        line = src.readline()
        match = re.fullmatch(r'CREATE SCHEMA "([a-z_][a-z0-9_]{0,62})";\n', line)
        if not match or match[1] in ('public', 'information_schema') or match[1].startswith('pg_'):
            raise ValueError('invalid stage schema')
        schema = '"' + match[1] + '"'
        columns = ', '.join(f'"{f}" ' + ('numeric' if f in ('loanamount', 'jobsreported') else 'text') + (' PRIMARY KEY' if f == 'recordid' else '') for f in build_stage.FIELDS)
        def expect(expected):
            if src.readline() != expected:
                raise ValueError('unexpected stage SQL')
        expect(f'CREATE TABLE {schema}.loans ({columns});\n')
        def copy_line(table, filename):
            return f"\\copy {schema}.{table} FROM {build_stage.sql_literal(str(package / filename))} WITH (FORMAT csv, HEADER true, NULL '\\N')\n"
        expect(copy_line('loans', 'loans.csv'))
        indexes = (f'CREATE UNIQUE INDEX loans_loannumber_idx ON {schema}.loans (loannumber) WHERE loannumber IS NOT NULL;\n',
                   f'CREATE INDEX loans_state_amount_idx ON {schema}.loans (state, loanamount DESC NULLS LAST);\n',
                   f'CREATE INDEX loans_draw_year_idx ON {schema}.loans (drawtype, fundingyear);\n',
                   f'CREATE INDEX loans_amount_idx ON {schema}.loans (loanamount DESC NULLS LAST);\n',
                   f'CREATE TABLE {schema}.manual_summary_states (recordid text PRIMARY KEY REFERENCES {schema}.loans(recordid), state text NOT NULL);\n')
        for item in indexes:
            expect(item)
        expect(copy_line('manual_summary_states', 'manual_summary_states.csv'))
        expect(f'CREATE VIEW {schema}."ppp_data_all_merged" AS SELECT * FROM {schema}.loans;\n')
        expect(f'CREATE VIEW {schema}."ppp_data_all_unstated" AS SELECT * FROM {schema}.loans;\n')
        view_lines = []
        line = src.readline()
        pattern = re.compile(rf'CREATE VIEW {re.escape(schema)}\."ppp_data_all_([a-z]{{2}})" AS SELECT \* FROM {re.escape(schema)}\.loans WHERE state = \'([A-Z]{{2}})\';\n')
        codes = set()
        while m := pattern.fullmatch(line):
            if m[1].upper() != m[2] or m[2] in codes:
                raise ValueError('invalid state view')
            codes.add(m[2])
            view_lines.append(line)
            line = src.readline()
        if not build_stage.CODES.issubset(codes):
            raise ValueError('missing state views')
        if line != f'CREATE TABLE {schema}.dataset_metadata (id integer PRIMARY KEY CHECK (id = 1), options jsonb NOT NULL, release_manifest jsonb NOT NULL);\n':
            raise ValueError('invalid metadata table')
        metadata_line = src.readline()
        literal = r"'(?:[^']|'')*'"
        pattern = rf'INSERT INTO {re.escape(schema)}\.dataset_metadata VALUES \(1, ({literal})::jsonb, ({literal})::jsonb\);\n'
        m = re.fullmatch(pattern, metadata_line)
        if not m:
            raise ValueError('invalid metadata insert')
        options, embedded = (json.loads(value[1:-1].replace("''", "'")) for value in m.groups())
        if not isinstance(options, dict) or set(options) != set(build_stage.OPTIONS) or any(not isinstance(v, list) for v in options.values()):
            raise ValueError('invalid dataset options')
        expected_embedded = dict(manifest)
        expected_embedded['files'] = {k: v for k, v in files.items() if k != 'load.sql'}
        if embedded != expected_embedded:
            raise ValueError('embedded manifest differs from package')
        summary = build_stage.summary_sql(schema)
        lookup_stats = build_stage.lookup_stats_sql(schema)
        if src.read() not in (summary, lookup_stats + summary):
            raise ValueError('unexpected summary SQL')
    csv.field_size_limit(sys.maxsize)
    try:
        # Incomplete artifacts are retained for inspection if conversion fails.
        with incomplete.open('xb') as raw:
            with gzip.GzipFile(fileobj=raw, mode='wb') as compressed:
                def write(text):
                    compressed.write(text.encode('utf-8'))
                write('\\set ON_ERROR_STOP on\nBEGIN;\nSET LOCAL standard_conforming_strings = on;\n' + line_for_schema(schema, columns))
                def copy(table, filename, headers, expected_count):
                    write(f'COPY {schema}.{table} FROM stdin;\n')
                    count = 0
                    with (package / filename).open(encoding='utf-8', newline='') as f:
                        reader = csv.reader(f, strict=True)
                        if next(reader, None) != list(headers):
                            raise ValueError('invalid COPY CSV headers')
                        for row in reader:
                            if len(row) != len(headers):
                                raise ValueError('malformed COPY CSV row')
                            write('\t'.join(escape(cell) for cell in row) + '\n')
                            count += 1
                    if count != expected_count:
                        raise ValueError('COPY row count mismatch')
                    write('\\.\n')
                copy('loans', 'loans.csv', build_stage.FIELDS, counts[0])
                write(''.join(indexes))
                copy('manual_summary_states', 'manual_summary_states.csv', ('recordid', 'state'), counts[1])
                write(f'CREATE VIEW {schema}."ppp_data_all_merged" AS SELECT * FROM {schema}.loans;\n')
                write(f'CREATE VIEW {schema}."ppp_data_all_unstated" AS SELECT * FROM {schema}.loans;\n')
                write(''.join(view_lines) + line + metadata_line + lookup_stats + summary)
        for name in FILES:
            verified(package / name, files[name])
        if digest(manifest_path) != manifest_hash:
            raise ValueError('package manifest changed during conversion')
        result = {'sha256': digest(incomplete), 'bytes': incomplete.stat().st_size,
                  'rows': counts[0], 'manual_corrections': counts[1], 'package_sha256': manifest_hash}
        with incomplete_receipt.open('x', encoding='utf-8') as f:
            json.dump(result, f, indent=2, sort_keys=True)
            f.write('\n')
        # Hard-link publication is exclusive: never replace an existing artifact.
        os.link(incomplete_receipt, receipt)
        os.link(incomplete, output)
        incomplete_receipt.unlink()
        incomplete.unlink()
    except Exception:
        raise


def line_for_schema(schema, columns):
    return f'CREATE SCHEMA {schema};\nCREATE TABLE {schema}.loans ({columns});\n'


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--package-dir', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    build(args.package_dir, args.output)


if __name__ == '__main__':
    main()
