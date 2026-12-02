import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts/ppp_data'))
from run_bounded import run, usage


class BoundedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.args = argparse.Namespace(work_dir=self.root, phase='extend', ledger=self.root.parent / 'ledger.csv',
            manifest=self.root.parent / 'manifest.json', source_dir=self.root.parent / 'sources',
            schema='stage_test', max_bytes=1024**3, min_free_bytes=1024**3, seconds=10)

    def test_symlink_cannot_escape_accounting(self):
        (self.root / 'link').symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            usage(self.root)

    def test_refuses_shared_disk_floor_before_start(self):
        with patch('run_bounded.shutil.disk_usage') as disk, patch('run_bounded.subprocess.Popen') as start:
            disk.return_value.free = self.args.min_free_bytes
            with self.assertRaisesRegex(ValueError, 'disk preflight refused'):
                run(self.args)
            start.assert_not_called()

    def test_stage_requires_successful_watchdog(self):
        self.args.phase = 'stage'
        (self.root / 'extend-watchdog.json').write_text(json.dumps({'exit_code': 0, 'stop_reason': 'owned_directory_limit'}))
        with patch('run_bounded.subprocess.Popen') as start:
            with self.assertRaisesRegex(ValueError, 'successful extension'):
                run(self.args)
            start.assert_not_called()
