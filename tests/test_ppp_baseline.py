import csv
import gzip
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts/ppp_data'))
from prepare_baseline import prepare
from ingest import LEGACY


class BaselineTests(unittest.TestCase):
    def test_header_preserves_original_compressed_member_and_cells(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            values = ['100.00', '  Náme, with\nline  ', '1 Street', 'Town', 'NY', '01234', '42',
                      'Corp', '', '', '', '', '2', '2020-04-13', 'Bank', 'NY-01']
            text = io.StringIO(newline='')
            csv.writer(text).writerow(values)
            original = gzip.compress(text.getvalue().encode(), mtime=0)
            (root / 'raw.gz').write_bytes(original)
            receipt = {'headers': list(LEGACY), 'row_count': 1, 'exported_from': 'synthetic',
                       'exported_at': '2026-12-02T00:00:00Z', 'original_archive_sha256': hashlib.sha256(original).hexdigest()}
            (root / 'source.json').write_text(json.dumps(receipt))
            prepare(root / 'raw.gz', root / 'source.json', root / 'baseline.csv.gz', root / 'prepared.json')
            actual = json.loads((root / 'prepared.json').read_text())
            self.assertEqual((root / 'baseline.csv.gz').read_bytes()[actual['header_gzip_member_bytes']:], original)
            with gzip.open(root / 'baseline.csv.gz', 'rt', newline='') as stream:
                self.assertEqual(list(csv.reader(stream)), [list(LEGACY), values])
            self.assertEqual(actual['sha256'], hashlib.sha256((root / 'baseline.csv.gz').read_bytes()).hexdigest())

    def test_mismatch_never_accepts_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'raw.gz').write_bytes(gzip.compress(b'unchanged'))
            (root / 'source.json').write_text(json.dumps({'headers': list(LEGACY), 'row_count': 1,
                'exported_from': 'synthetic', 'exported_at': '2026-12-02', 'original_archive_sha256': '0' * 64}))
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                prepare(root / 'raw.gz', root / 'source.json', root / 'baseline.csv.gz', root / 'prepared.json')
            self.assertFalse((root / 'baseline.csv.gz').exists())
            self.assertFalse((root / 'prepared.json').exists())
