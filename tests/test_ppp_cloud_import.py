import gzip
import json
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts/ppp_data'))
from build_cloud_import import build
import test_ppp_stage as stage_tests


class CloudImportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = stage_tests.StageTests('test_override_does_not_change_searchable_state')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root

    def test_escaped_copy_and_receipt(self):
        loan = dict(self.fixture.loan, businesstype='line\n\\.\tCR\rback\\slash')
        self.fixture.write_canonical([loan])
        self.fixture.write_report()
        self.fixture.run_build()
        output = self.root / 'import.sql.gz'
        build(self.root / 'package', output)
        with gzip.open(output, 'rt', encoding='utf-8') as f:
            sql = f.read()
        self.assertIn('BEGIN;\nSET LOCAL standard_conforming_strings = on;\n', sql)
        self.assertIn('COPY "stage".loans FROM stdin;\n', sql)
        self.assertIn(r'line\n\\.\tCR\rback\\slash', sql)
        self.assertNotIn('line\n\\.\n', sql)
        self.assertEqual(sql.count('\n\\.\n'), 2)
        self.assertEqual(sql.count('CREATE TABLE "stage".lookup_stats AS'), 1)
        self.assertIn('GROUP BY state, drawtype, fundingyear;', sql)
        self.assertIn('COMMIT;\n', sql)
        receipt = json.loads(Path(str(output) + '.receipt.json').read_text())
        self.assertEqual(receipt['rows'], 1)
        self.assertEqual(receipt['bytes'], output.stat().st_size)

    def test_reject_modified_package(self):
        self.fixture.run_build()
        with (self.root / 'package' / 'loans.csv').open('a') as f:
            f.write('tamper\n')
        output = self.root / 'import.sql.gz'
        with self.assertRaisesRegex(ValueError, 'integrity mismatch'):
            build(self.root / 'package', output)
        self.assertFalse(output.exists())

    def test_failure_retains_incomplete_output(self):
        self.fixture.run_build()
        output = self.root / 'import.sql.gz'
        with patch('build_cloud_import.escape', side_effect=ValueError('conversion failure')):
            with self.assertRaisesRegex(ValueError, 'conversion failure'):
                build(self.root / 'package', output)
        self.assertFalse(output.exists())
        self.assertTrue(Path(str(output) + '.incomplete').exists())
        self.assertFalse(Path(str(output) + '.receipt.json').exists())
