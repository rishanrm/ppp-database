import csv
import gzip
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/ppp_data/ingest.py'
sys.path.insert(0, str(SCRIPT.parent))
from ingest import LEGACY, SOURCE, amount, race_ethnicity  # noqa: E402


class IngestTests(unittest.TestCase):
    def test_fractional_cents_are_not_silently_rounded(self):
        with self.assertRaisesRegex(ValueError, 'no rounding'):
            amount('100.001')

    def test_empty_race_and_ethnicity_stay_empty(self):
        self.assertEqual(race_ethnicity({'Race': ' ', 'Ethnicity': ''}), '')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.legacy = dict(zip(LEGACY, ['100.00', 'Acme', '1 Main St', 'Town', 'CA', '01234',
                                        '42', 'Corporation', '', '', '', '', '3', '2021-02-01', 'Bank', '01']))
        self.source = dict(zip(SOURCE, [self.legacy[k] for k in LEGACY]))
        self.source.update(LoanNumber='001', ProcessingMethod='PPP', Ethnicity='Hispanic or Latino')
        (self.root / 'ledger.csv').write_bytes(b'state,change\nCA,manual\n')

    def csv(self, name, headers, rows):
        with (self.root / name).open('w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=headers)
            w.writeheader()
            w.writerows(rows)

    def run_ingest(self, baselines, sources, subset=True):
        self.csv('baseline.csv', LEGACY, baselines)
        self.csv('sample.csv', list(self.source), sources)
        data = (self.root / 'sample.csv').read_bytes()
        manifest = {'files': [{'name': 'sample.csv', 'sha256': hashlib.sha256(data).hexdigest()}]}
        (self.root / 'manifest.json').write_text(json.dumps(manifest))
        result = subprocess.run([sys.executable, str(SCRIPT), '--baseline', str(self.root / 'baseline.csv'),
                                 '--ledger', str(self.root / 'ledger.csv'), '--manifest', str(self.root / 'manifest.json'),
                                 '--source-dir', str(self.root), '--output-dir', str(self.root / 'out')]
                                + (['--subset'] if subset else []), capture_output=True, text=True)
        return result

    def test_preserves_baseline_and_source_lineage(self):
        baseline = dict(self.legacy, state='NY', businessname=' Acme ')
        new = dict(self.source, LoanNumber='002', BorrowerName='Other', InitialApprovalAmount=' 2 ')
        result = self.run_ingest([baseline], [self.source, new])
        self.assertEqual(result.returncode, 2, result.stderr)
        with (self.root / 'out/canonical.incomplete.csv').open(newline='') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[0]['state'], 'NY')
        self.assertEqual(rows[0]['businessname'], ' Acme ')
        self.assertEqual(rows[0]['loannumber'], '001')
        self.assertEqual(rows[0]['drawtype'], 'First draw')
        self.assertEqual(rows[1]['loanamount'], '2.00')
        self.assertEqual(rows[1]['zip'], '01234')
        with gzip.open(self.root / 'out/audit.jsonl.gz', 'rt') as f:
            audit = [json.loads(line) for line in f]
        self.assertTrue(any(x['field'] == 'loanamount' and x['old'] == ' 2 ' and x['new'] == '2.00' and x['loannumber'] == '002' for x in audit))
        with sqlite3.connect(self.root / 'out/staging.sqlite3') as db:
            self.assertEqual([r[1] for r in db.execute('PRAGMA table_info(baseline)')], ['id', 'fp', 'issue'])
            self.assertEqual([r[1] for r in db.execute('PRAGMA table_info(loans)')], ['loan', 'fp', 'raw', 'file', 'rownum', 'draw', 'year', 'issue'])
            fp, raw = db.execute('SELECT fp,raw FROM loans WHERE loan=?', ('001',)).fetchone()
            self.assertEqual((len(fp), len(raw)), (32, 32))
        self.assertEqual((self.root / 'ledger.csv').read_bytes(), b'state,change\nCA,manual\n')

    def test_ambiguous_baseline_and_conflicting_loan_block(self):
        conflict = dict(self.source, BorrowerName='Changed')
        result = self.run_ingest([self.legacy], [self.source, conflict])
        self.assertEqual(result.returncode, 2)
        report = json.loads((self.root / 'out/report.json').read_text())
        self.assertGreaterEqual(report['blockers'], 2)
        self.assertFalse((self.root / 'out/canonical.csv').exists())
        with (self.root / 'out/canonical.incomplete.csv').open(newline='') as f:
            self.assertEqual(next(csv.DictReader(f))['drawtype'], 'Unverified legacy')

    def test_declared_cp1252_is_strict_and_audited(self):
        self.csv('baseline.csv', LEGACY, [])
        source = dict(self.source, BorrowerName='Café')
        text = ','.join(source) + '\n' + ','.join(source.values()) + '\n'
        (self.root / 'sample.csv').write_bytes(text.encode('cp1252'))
        sha = hashlib.sha256((self.root / 'sample.csv').read_bytes()).hexdigest()
        (self.root / 'manifest.json').write_text(json.dumps({'files': [{'name': 'sample.csv', 'sha256': sha, 'encoding': 'cp1252'}]}))
        result = subprocess.run([sys.executable, str(SCRIPT), '--baseline', str(self.root / 'baseline.csv'),
                                 '--ledger', str(self.root / 'ledger.csv'), '--manifest', str(self.root / 'manifest.json'),
                                 '--source-dir', str(self.root), '--output-dir', str(self.root / 'out'), '--subset'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        report = json.loads((self.root / 'out/report.json').read_text())
        self.assertEqual(report['coverage']['sample.csv']['encoding'], 'cp1252')
        with gzip.open(self.root / 'out/audit.jsonl.gz', 'rt') as f:
            self.assertTrue(any(json.loads(line)['new'] == 'cp1252' for line in f))
        with (self.root / 'out/canonical.incomplete.csv').open(newline='') as f:
            self.assertEqual(next(csv.DictReader(f))['businessname'], 'Café')

    def full_run(self, baseline_rows, empty_source=False, receipt_count=None, extra_baseline=False):
        headers = list(LEGACY) + (['private_extra'] if extra_baseline else [])
        self.csv('baseline.csv', headers, baseline_rows)
        receipt = {'sha256': hashlib.sha256((self.root / 'baseline.csv').read_bytes()).hexdigest(),
                   'row_count': receipt_count if receipt_count is not None else max(1, len(baseline_rows)),
                   'headers': headers, 'exported_from': 'synthetic test database', 'exported_at': '2026-12-01T00:00:00Z'}
        (self.root / 'baseline-receipt.json').write_text(json.dumps(receipt))
        names = ['public_150k_plus_240930.csv'] + [f'public_up_to_150k_{i}_240930.csv' for i in range(1, 13)]
        entries = []
        for index, name in enumerate(names):
            self.csv(name, list(self.source), [] if empty_source and index == 0 else [self.source])
            entries.append({'name': name, 'sha256': hashlib.sha256((self.root / name).read_bytes()).hexdigest()})
        (self.root / 'manifest.json').write_text(json.dumps({'files': entries}))
        return subprocess.run([sys.executable, str(SCRIPT), '--baseline', str(self.root / 'baseline.csv'),
                               '--baseline-manifest', str(self.root / 'baseline-receipt.json'),
                               '--ledger', str(self.root / 'ledger.csv'), '--manifest', str(self.root / 'manifest.json'),
                               '--source-dir', str(self.root), '--output-dir', str(self.root / 'out')], capture_output=True, text=True)

    def test_full_empty_source_blocks(self):
        result = self.full_run([self.legacy], empty_source=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(json.loads((self.root / 'out/report.json').read_text())['counts']['empty_source'], 1)
        self.assertFalse((self.root / 'out/canonical.csv').exists())

    def test_full_empty_baseline_blocks(self):
        result = self.full_run([])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(json.loads((self.root / 'out/report.json').read_text())['counts']['empty_baseline'], 1)

    def test_full_snapshot_count_must_match(self):
        result = self.full_run([self.legacy], receipt_count=2)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(json.loads((self.root / 'out/report.json').read_text())['counts']['baseline_count_mismatch'], 1)

    def test_full_rejects_extra_baseline_columns(self):
        result = self.full_run([dict(self.legacy, private_extra='do not discard')], extra_baseline=True)
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.root / 'out/canonical.csv').exists())

    def test_full_complete_with_pinned_nonempty_inputs(self):
        result = self.full_run([self.legacy])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / 'out/canonical.csv').exists())

    def test_full_requires_official_manifest(self):
        result = self.run_ingest([self.legacy], [self.source], subset=False)
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.root / 'out').exists())

    def test_blank_state_retained_and_race_ethnicity_recorded(self):
        source = dict(self.source, BorrowerState='', Race='Asian', Ethnicity='Hispanic or Latino')
        result = self.run_ingest([], [source])
        self.assertEqual(result.returncode, 2, result.stderr)
        with (self.root / 'out/canonical.incomplete.csv').open(newline='') as f:
            row = next(csv.DictReader(f))
        self.assertEqual(row['state'], '')
        self.assertEqual(row['raceethnicity'], 'Asian / Hispanic or Latino')
        with gzip.open(self.root / 'out/audit.jsonl.gz', 'rt') as f:
            audit = [json.loads(line) for line in f]
        self.assertTrue(any(x['field'] == 'raceethnicity' and x['old'] == {'Race': 'Asian', 'Ethnicity': 'Hispanic or Latino'} for x in audit))
        report = json.loads((self.root / 'out/report.json').read_text())
        self.assertEqual(report['counts']['source_state_anomaly'], 1)
        self.assertEqual(report['blockers'], 0)

    def test_unknown_processing_method_quarantines(self):
        result = self.run_ingest([], [dict(self.source, ProcessingMethod='unknown')])
        self.assertEqual(result.returncode, 2)
        report = json.loads((self.root / 'out/report.json').read_text())
        self.assertEqual(report['counts']['invalid_source'], 1)


if __name__ == '__main__':
    unittest.main()
