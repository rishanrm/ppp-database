#!/usr/bin/env python3
"""Run one PPP preparation phase within an owned-directory disk/time budget."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time


def usage(root):
    def fail(error):
        raise error
    logical = allocated = 0
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        if any((Path(directory) / name).is_symlink() for name in dirs + files):
            raise ValueError('owned directory must not contain symlinks')
        for name in files:
            item = (Path(directory) / name).stat()
            logical += item.st_size
            allocated += item.st_blocks * 512
    return max(logical, allocated)


def run(args):
    if any(p.is_symlink() for p in (args.work_dir, *args.work_dir.parents)):
        raise ValueError('owned directory cannot traverse symlinks')
    root = args.work_dir.resolve()
    if not root.is_dir():
        raise ValueError('explicit existing owned work directory required')
    output = root / args.phase
    for input_path in (args.ledger, args.manifest, args.source_dir):
        if input_path is not None and input_path.resolve().is_relative_to(output):
            raise ValueError('inputs cannot be inside phase output')
    if os.path.lexists(output):
        raise ValueError('phase output already exists; preserve it and choose a new work directory')
    if args.phase == 'stage':
        receipt = json.loads((root / 'extend-watchdog.json').read_text())
        if receipt.get('exit_code') != 0 or receipt.get('stop_reason') is not None:
            raise ValueError('successful extension watchdog receipt required')
    script = Path(__file__).with_name('extend_2021.py' if args.phase == 'extend' else 'build_stage.py')
    command = [sys.executable, str(script)]
    if args.phase == 'extend':
        command += ['--baseline', str(root / 'baseline.csv.gz'), '--baseline-manifest', str(root / 'baseline-headered-receipt.json'),
                    '--ledger', str(args.ledger.resolve()), '--manifest', str(args.manifest.resolve()),
                    '--source-dir', str(args.source_dir.resolve()), '--compress-output']
    else:
        command += ['--report', str(root / 'extend' / 'report.json'), '--ledger', str(args.ledger.resolve()),
                    '--schema', args.schema]
    command += ['--output-dir', str(output)]
    scratch = root / 'scratch'
    scratch.mkdir(exist_ok=True)
    reason = None
    peak = usage(root)
    if peak >= args.max_bytes - 268435456 or shutil.disk_usage(root).free <= args.min_free_bytes:
        raise ValueError('disk preflight refused')
    started = time.monotonic()
    # Every log, journal and CSV remains inside the measured owned directory.
    with (root / (args.phase + '.log')).open('x') as log:
        child = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                 env=dict(os.environ, TMPDIR=str(scratch), SQLITE_TMPDIR=str(scratch)))
        try:
            while child.poll() is None:
                peak = max(peak, usage(root))
                if peak >= args.max_bytes - 268435456:
                    reason = 'owned_directory_limit'
                elif shutil.disk_usage(root).free <= args.min_free_bytes:
                    reason = 'shared_free_space_floor'
                elif time.monotonic() - started >= args.seconds:
                    reason = 'phase_timeout'
                if reason:
                    break
                time.sleep(1)
        except BaseException:
            reason = 'watchdog_interrupted'
            raise
        finally:
            if child.poll() is None:
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait()
            try:
                peak = max(peak, usage(root))
                if peak >= args.max_bytes - 268435456:
                    reason = reason or 'owned_directory_limit'
                if shutil.disk_usage(root).free <= args.min_free_bytes:
                    reason = reason or 'shared_free_space_floor'
            except (OSError, ValueError):
                reason = 'final_disk_measurement_failed'
            result = {'phase': args.phase, 'exit_code': child.returncode, 'stop_reason': reason,
                      'peak_owned_bytes': peak, 'seconds': round(time.monotonic() - started, 2),
                      'partial_outputs_preserved': True}
            (root / (args.phase + '-watchdog.json')).write_text(json.dumps(result, indent=2) + '\n')
            print(json.dumps(result), flush=True)
    return child.returncode if child.returncode and child.returncode > 0 else (2 if reason or child.returncode else 0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', choices=('extend', 'stage'), required=True)
    parser.add_argument('--work-dir', type=Path, required=True)
    parser.add_argument('--ledger', type=Path, required=True)
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--source-dir', type=Path)
    parser.add_argument('--schema', default='ppp_stage_20261202')
    parser.add_argument('--max-bytes', type=int, required=True)
    parser.add_argument('--min-free-bytes', type=int, required=True)
    parser.add_argument('--seconds', type=int, required=True)
    options = parser.parse_args()
    if min(options.max_bytes, options.min_free_bytes, options.seconds) <= 0:
        parser.error('positive limits required')
    if options.phase == 'extend' and (options.manifest is None or options.source_dir is None):
        parser.error('extension requires source directory and manifest')
    sys.exit(run(options))
