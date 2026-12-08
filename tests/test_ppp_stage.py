import csv
import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts/ppp_data'))
from ingest import LEGACY, EXTRA, digest
from build_stage import build, number


class StageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.loan = dict(zip(LEGACY, ['1,000.00', 'Acme', '1 Main', 'Town', 'AK', '01234',
                                     '42', 'Corp', '', '', '', '', '3', '5/1/2020', 'Bank', '01']))
        self.loan.update(dict(zip(EXTRA, ['001', 'First draw', '2020', 'source.csv', '2'])))
        self.ledger = self.root / 'ledger.csv'
        self.canonical = self.root / 'canonical.csv'
        self.report = self.root / 'report.json'
        self.write_csv(self.ledger, [x.title() for x in LEGACY] + ['UPDATED STATE'],
                       [[self.loan[x] for x in LEGACY] + ['CA']])
        self.write_canonical([self.loan])
        self.write_report()

    def write_csv(self, path, headers, rows):
        with path.open('w', encoding='utf-8', newline='') as f:
            w = csv.writer(f)
            w.writerow(headers)
            w.writerows(rows)

    def write_canonical(self, rows):
        self.write_csv(self.canonical, LEGACY + EXTRA, [[row[x] for x in LEGACY + EXTRA] for row in rows])

    def write_report(self, **updates):
        report = {'status': 'complete', 'subset': False, 'blockers': 0,
                  'output_sha256': {'canonical.csv': digest(self.canonical)},
                  'input_sha256': {str(self.ledger.resolve()): digest(self.ledger)},
                  'counts': {'baseline_rows': 1, 'new_loans': 0}}
        report.update(updates)
        self.report.write_text(json.dumps(report))

    def run_build(self, schema='stage', output='package'):
        build(self.report, self.ledger, schema, self.root / output)

    def test_numeric_format_validation(self):
        self.assertEqual(number(' $1,234.50 '), '1234.50')
        for invalid in ('1,2', '$$100', '1$00', '-1'):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                number(invalid)

    def test_reject_incomplete_subset_hashes_and_public(self):
        for change in ({'status': 'incomplete'}, {'subset': True}, {'blockers': 1},
                       {'output_sha256': {'canonical.csv': 'bad'}}, {'input_sha256': {}}):
            self.write_report(**change)
            with self.assertRaises(ValueError):
                self.run_build()
        self.write_report()
        for schema in ('public', 'pg_catalog', 'bad-name'):
            with self.assertRaises(ValueError):
                self.run_build(schema=schema)

    def test_override_does_not_change_searchable_state(self):
        self.run_build()
        out = self.root / 'package'
        with (out / 'loans.csv').open(newline='') as f:
            row = next(csv.DictReader(f))
        self.assertEqual(row['state'], 'AK')
        self.assertEqual(row['dateapproved'], '5/1/2020')
        self.assertEqual(row['loanamount'], '1000.00')
        with (out / 'manual_summary_states.csv').open(newline='') as f:
            self.assertEqual(next(csv.DictReader(f)), {'recordid': 'sba:001', 'state': 'CA'})
        sql = (out / 'load.sql').read_text()
        self.assertIn('BEGIN;\nSET LOCAL standard_conforming_strings = on;\n', sql)
        self.assertIn('ppp_data_all_unstated" AS SELECT * FROM "stage".loans', sql)
        self.assertIn("WHERE state = 'AK'", sql)
        self.assertIn('COALESCE(m.state,l.state)', sql)
        self.assertIn('CREATE INDEX loans_state_amount_idx', sql)
        self.assertIn('CREATE INDEX loans_draw_year_idx', sql)
        self.assertIn('CREATE INDEX loans_amount_idx', sql)
        manifest = json.loads((out / 'package.json').read_text())
        self.assertEqual(manifest['ledger_sha256'], digest(self.ledger))
        self.assertEqual((manifest['status'], manifest['subset'], manifest['source_snapshot']), ('complete', False, '240930'))
        with gzip.open(out / 'normalization.jsonl.gz', 'rt', encoding='utf-8') as f:
            normalization = json.loads(next(f))
        self.assertEqual(normalization['evidence'], {'sourcefile': 'source.csv', 'sourcerow': '2'})
        with gzip.open(out / 'manual_preservation.jsonl.gz', 'rt', encoding='utf-8') as f:
            manual = json.load(f)
        self.assertEqual(manual['evidence'], {'ledgerfile': 'ledger.csv', 'ledgerrow': 2, 'ledger_sha256': digest(self.ledger)})
        with self.assertRaises(ValueError):
            self.run_build()

    def test_cohort_preserves_legacy_without_sba_number(self):
        legacy = dict(self.loan, loannumber='', recordid='legacy:baseline:2', jobsreported='-1')
        self.write_csv(self.canonical, LEGACY + EXTRA + ('recordid',),
                       [[legacy[k] for k in LEGACY + EXTRA + ('recordid',)]])
        self.write_report(coverage_mode='curated_2020_plus_official_2021')
        self.run_build()
        out = self.root / 'package'
        with (out / 'loans.csv').open(newline='') as f:
            row = next(csv.DictReader(f))
        self.assertEqual(row['recordid'], 'legacy:baseline:2')
        self.assertEqual(row['loannumber'], r'\N')
        self.assertEqual(row['state'], 'AK')
        self.assertEqual(row['jobsreported'], '-1')
        with gzip.open(out / 'normalization.jsonl.gz', 'rt') as f:
            audit = [json.loads(line) for line in f]
        self.assertTrue(any(entry['field'] == 'jobsreported' and entry['new'] == '-1' for entry in audit))
        with (out / 'manual_summary_states.csv').open(newline='') as f:
            self.assertEqual(next(csv.DictReader(f)), {'recordid': 'legacy:baseline:2', 'state': 'CA'})
        sql = (out / 'load.sql').read_text()
        self.assertIn('"recordid" text PRIMARY KEY', sql)
        self.assertIn('WHERE loannumber IS NOT NULL', sql)
        self.assertIn('ON l.recordid=m.recordid', sql)
        manifest = json.loads((out / 'package.json').read_text())
        self.assertEqual(manifest['cohort_mode'], 'curated_2020_plus_official_2021')
        self.assertEqual(manifest['vintages']['2020'], 'curated baseline')

    def test_gzip_canonical_preserves_legacy_without_sba_number(self):
        legacy = dict(self.loan, loannumber='', recordid='legacy:baseline:2')
        self.write_csv(self.canonical, LEGACY + EXTRA + ('recordid',),
                       [[legacy[k] for k in LEGACY + EXTRA + ('recordid',)]])
        compressed = self.root / 'canonical.csv.gz'
        with self.canonical.open('rb') as src, gzip.open(compressed, 'wb') as dst:
            dst.write(src.read())
        self.write_report(coverage_mode='curated_2020_plus_official_2021',
                          output_sha256={'canonical.csv.gz': digest(compressed)})
        self.run_build()
        with (self.root / 'package' / 'loans.csv').open(newline='') as f:
            row = next(csv.DictReader(f))
        self.assertEqual((row['recordid'], row['loannumber'], row['state']),
                         ('legacy:baseline:2', r'\N', 'AK'))
        with (self.root / 'package' / 'manual_summary_states.csv').open(newline='') as f:
            self.assertEqual(next(csv.DictReader(f)), {'recordid': 'legacy:baseline:2', 'state': 'CA'})

    def test_curated_ledger_pads_zip_and_resolves_duplicate_by_address(self):
        matching = dict(self.loan, loannumber='', recordid='legacy:baseline:2', city='Other Town')
        other = dict(matching, recordid='legacy:baseline:3', address='2 Main')
        fields = LEGACY + EXTRA + ('recordid',)
        self.write_csv(self.canonical, fields, [[row[k] for k in fields] for row in (matching, other)])
        for address, output in (('1 Main', 'matched'), ('', 'ambiguous')):
            ledger = dict(self.loan, zip='1234', address=address)
            self.write_csv(self.ledger, [x.title() for x in LEGACY] + ['UPDATED STATE'],
                           [[ledger[k] for k in LEGACY] + ['CA']])
            self.write_report(coverage_mode='curated_2020_plus_official_2021',
                              counts={'baseline_rows': 2, 'new_loans': 0})
            if address:
                self.run_build(output=output)
                with (self.root / output / 'manual_summary_states.csv').open(newline='') as f:
                    self.assertEqual(list(csv.DictReader(f)), [{'recordid': 'legacy:baseline:2', 'state': 'CA'}])
            else:
                with self.assertRaisesRegex(ValueError, '2 canonical matches'):
                    self.run_build(output=output)

    def test_reject_row_count_mismatch(self):
        self.write_report(counts={'baseline_rows': 1, 'new_loans': 1})
        with self.assertRaisesRegex(ValueError, 'row count'):
            self.run_build()

    def test_missing_and_ambiguous_ledger_match_rejected(self):
        # A matching row count with a different fingerprint isolates missing-match handling.
        self.write_canonical([dict(self.loan, businessname='Different')])
        self.write_report()
        with self.assertRaisesRegex(ValueError, '0 canonical matches'):
            self.run_build(output='missing')
        self.write_canonical([self.loan, dict(self.loan, loannumber='002')])
        self.write_report(counts={'baseline_rows': 1, 'new_loans': 1})
        with self.assertRaisesRegex(ValueError, '2 canonical matches'):
            self.run_build(output='ambiguous')
