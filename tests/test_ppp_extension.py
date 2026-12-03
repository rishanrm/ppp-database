import csv
import gzip
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/ppp_data/extend_2021.py'
sys.path.insert(0, str(SCRIPT.parent))
from ingest import LEGACY, SOURCE  # noqa: E402
from prepare_baseline import prepare  # noqa: E402


class ExtensionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.snapshot_id = uuid.uuid4().hex
        self.baseline = dict(zip(LEGACY, ['100.00', '  Curated  ', '1 Main', 'Town', 'NY', '01234', '42',
                                           'Corporation', '', '', '', '', '3', '2020-04-13', 'Bank', '01']))
        self.source = dict(zip(SOURCE, ['200', 'Business', '2 Main', 'Town', 'CA', '90210', '42', 'Corp',
                                        'Asian', '', '', '', '2', '2021-02-01', 'Bank', '01']))
        self.source.update(LoanNumber='001', ProcessingMethod='PPS', Ethnicity='Hispanic or Latino')
        self.sources = [dict(self.source, LoanNumber=f'{n:03}') for n in range(13)]
        (self.root / 'ledger.csv').write_bytes(b'state,change\nCA,manual\n')

    def write_csv(self, name, headers, rows):
        with (self.root / name).open('w', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            writer.writerows(rows)

    def run_extension(self, compressed=False, compressed_baseline=False, prepared=False):
        baseline_path = self.root / ('baseline.csv.gz' if compressed_baseline else 'baseline.csv')
        if prepared:
            body = io.StringIO(newline='')
            csv.DictWriter(body, fieldnames=LEGACY).writerow(self.baseline)
            archive = gzip.compress(body.getvalue().encode('utf-8'))
            (self.root / 'raw.gz').write_bytes(archive)
            original_receipt = {'headers': list(LEGACY), 'row_count': 1, 'exported_from': 'synthetic database',
                                'exported_at': '2026-12-01T00:00:00Z',
                                'original_archive_sha256': hashlib.sha256(archive).hexdigest()}
            (self.root / 'original-receipt.json').write_text(json.dumps(original_receipt))
            prepare(self.root / 'raw.gz', self.root / 'original-receipt.json', baseline_path, self.root / 'baseline-receipt.json')
            self.snapshot_id = json.loads((self.root / 'baseline-receipt.json').read_text())['public_snapshot_id']
        elif compressed_baseline:
            header = io.StringIO(newline='')
            csv.DictWriter(header, fieldnames=LEGACY).writeheader()
            body = io.StringIO(newline='')
            csv.DictWriter(body, fieldnames=LEGACY).writerow(self.baseline)
            baseline_path.write_bytes(gzip.compress(header.getvalue().encode('utf-8')) + gzip.compress(body.getvalue().encode('utf-8')))
        else:
            self.write_csv('baseline.csv', LEGACY, [self.baseline])
        baseline_bytes = baseline_path.read_bytes()
        sha = hashlib.sha256(baseline_bytes).hexdigest()
        if not prepared:
            receipt = {'sha256': sha, 'row_count': 1, 'headers': list(LEGACY),
                       'exported_from': 'synthetic database', 'exported_at': '2026-12-01T00:00:00Z',
                       'public_snapshot_id': self.snapshot_id}
            (self.root / 'baseline-receipt.json').write_text(json.dumps(receipt))
        names = ['public_150k_plus_240930.csv'] + [f'public_up_to_150k_{n}_240930.csv' for n in range(1, 13)]
        entries = []
        for name, source in zip(names, self.sources):
            self.write_csv(name, list(self.source), [source])
            entries.append({'name': name, 'sha256': hashlib.sha256((self.root / name).read_bytes()).hexdigest()})
        (self.root / 'manifest.json').write_text(json.dumps({'files': entries}))
        result = subprocess.run([sys.executable, str(SCRIPT), '--baseline', str(baseline_path),
                                 '--baseline-manifest', str(self.root / 'baseline-receipt.json'),
                                 '--ledger', str(self.root / 'ledger.csv'), '--manifest', str(self.root / 'manifest.json'),
                                 '--source-dir', str(self.root), '--output-dir', str(self.root / 'out')]
                                + (['--compress-output'] if compressed else []), capture_output=True, text=True)
        return result, sha

    def test_complete_preserves_baseline_and_appends_2021(self):
        self.sources[0]['DateApproved'] = '2020-05-01'
        result, sha = self.run_extension()
        self.assertEqual(result.returncode, 0, result.stderr)
        with (self.root / 'out/canonical.csv').open(newline='') as f:
            reader = csv.DictReader(f)
            rows = list(reader)
            self.assertEqual(len(reader.fieldnames), 22)
        self.assertEqual({k: rows[0][k] for k in LEGACY}, self.baseline)
        self.assertEqual(rows[0]['loannumber'], '')
        self.assertEqual(rows[0]['recordid'], f'legacy:{self.snapshot_id}:2')
        self.assertEqual(rows[0]['drawtype'], 'First draw')
        self.assertEqual(len(rows), 13)
        self.assertTrue(all(r['recordid'].startswith('sba:') and r['drawtype'] == 'Second draw' for r in rows[1:]))
        report = json.loads((self.root / 'out/report.json').read_text())
        self.assertEqual(report['counts']['archived_2020_rows'], 1)
        self.assertEqual(report['counts']['new_loans'], 12)
        self.assertEqual((self.root / 'ledger.csv').read_bytes(), b'state,change\nCA,manual\n')
        with gzip.open(self.root / 'out/audit.jsonl.gz', 'rt') as f:
            audit = [json.loads(line) for line in f]
        self.assertTrue(any(x['field'] == 'recordid' and x['new'] == f'legacy:{self.snapshot_id}:2' and x['loannumber'] is None for x in audit))

    def test_prepared_receipt_uses_opaque_snapshot_in_public_outputs(self):
        result, private_sha = self.run_extension(compressed_baseline=True, prepared=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads((self.root / 'baseline-receipt.json').read_text())
        self.assertEqual(receipt['sha256'], private_sha)
        self.assertEqual(uuid.UUID(hex=receipt['public_snapshot_id']).version, 4)
        with (self.root / 'out/canonical.csv').open(encoding='utf-8', newline='') as f:
            canonical = f.read()
        with gzip.open(self.root / 'out/audit.jsonl.gz', 'rt', encoding='utf-8') as f:
            audit = f.read()
        self.assertIn(f'legacy:{receipt["public_snapshot_id"]}:2', canonical)
        self.assertIn(receipt['public_snapshot_id'], audit)
        for private_hash in (private_sha, receipt['original_archive_sha256'], receipt['source_receipt_sha256']):
            self.assertNotIn(private_hash, canonical)
            self.assertNotIn(private_hash, audit)

    def test_complete_compressed_preserves_baseline_and_hash(self):
        result, _ = self.run_extension(compressed=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        canonical = self.root / 'out/canonical.csv.gz'
        with gzip.open(canonical, 'rt', encoding='utf-8', newline='') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual({k: rows[0][k] for k in LEGACY}, self.baseline)
        self.assertEqual(len(rows), 14)
        report = json.loads((self.root / 'out/report.json').read_text())
        self.assertEqual(report['output_sha256']['canonical.csv.gz'], hashlib.sha256(canonical.read_bytes()).hexdigest())
        self.assertFalse((self.root / 'out/canonical.csv').exists())

    def test_complete_concatenated_gzip_baseline(self):
        result, sha = self.run_extension(compressed=True, compressed_baseline=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        with gzip.open(self.root / 'out/canonical.csv.gz', 'rt', encoding='utf-8', newline='') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual({k: rows[0][k] for k in LEGACY}, self.baseline)
        self.assertEqual(rows[0]['recordid'], f'legacy:{self.snapshot_id}:2')
        self.assertEqual(rows[0]['sourcefile'], 'baseline.csv.gz')
        report = json.loads((self.root / 'out/report.json').read_text())
        self.assertEqual(report['baseline_receipt']['sha256'], sha)
        self.assertEqual(report['input_sha256'][str((self.root / 'baseline.csv.gz').resolve())], sha)
        self.assertEqual(report['counts']['baseline_rows'], 1)
        self.assertFalse((self.root / 'baseline.csv').exists())

    def test_baseline_2021_blocks(self):
        self.baseline['dateapproved'] = '2021-01-01'
        result, _ = self.run_extension()
        self.assertEqual(result.returncode, 2)
        self.assertFalse((self.root / 'out/canonical.csv').exists())

    def test_cross_year_id_conflict_blocks(self):
        self.sources[1]['LoanNumber'] = self.sources[0]['LoanNumber']
        self.sources[1]['DateApproved'] = '2020-05-01'
        result, _ = self.run_extension()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads((self.root / 'out/report.json').read_text())['counts']['conflicting_loan'], 1)

    def test_optional_zip_retained_and_flagged(self):
        self.sources[0]['BorrowerZip'] = 'bad zip'
        self.sources[0]['BorrowerName'] = ''
        self.sources[0]['Race'] = ''
        self.sources[0]['Ethnicity'] = ''
        result, _ = self.run_extension()
        self.assertEqual(result.returncode, 0, result.stderr)
        with (self.root / 'out/canonical.csv').open(newline='') as f:
            row = next(r for r in csv.DictReader(f) if r['loannumber'] == '000')
        self.assertEqual((row['zip'], row['businessname'], row['raceethnicity']), ('bad zip', '', ''))
        self.assertGreater(json.loads((self.root / 'out/report.json').read_text())['counts']['geography_review'], 0)

    def test_unknown_method_and_fractional_cents_block(self):
        self.sources[0]['ProcessingMethod'] = 'unknown'
        self.sources[1]['InitialApprovalAmount'] = '3.141'
        result, _ = self.run_extension()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads((self.root / 'out/report.json').read_text())['counts']['invalid_source'], 2)


if __name__ == '__main__':
    unittest.main()
