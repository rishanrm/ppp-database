#!/usr/bin/env python3
"""Add a CSV-header gzip member without altering the approved snapshot member."""
import argparse
import csv
import gzip
import hashlib
import io
import json
import uuid
from pathlib import Path

from ingest import LEGACY, digest


def prepare(archive, source_receipt, output, output_receipt):
    archive, source_receipt, output, output_receipt = map(Path, (archive, source_receipt, output, output_receipt))
    if output.exists() or output_receipt.exists():
        raise ValueError('new output paths required; preserve existing files')
    receipt_bytes = source_receipt.read_bytes()
    receipt_hash = hashlib.sha256(receipt_bytes).hexdigest()
    receipt = json.loads(receipt_bytes)
    if tuple(receipt.get('headers', ())) != LEGACY or not isinstance(receipt.get('row_count'), int) or receipt['row_count'] <= 0:
        raise ValueError('complete baseline receipt required')
    if not all(receipt.get(k) for k in ('original_archive_sha256', 'exported_from', 'exported_at')):
        raise ValueError('baseline provenance missing')
    if archive.stat().st_size > 256 * 1024**2:
        raise ValueError('baseline archive exceeds admitted transfer size')
    text = io.StringIO(newline='')
    csv.writer(text).writerow(LEGACY)
    header = gzip.compress(text.getvalue().encode('utf-8'), mtime=0)
    temporary = output.with_name(output.name + '.incomplete')
    original_hash, combined_hash = hashlib.sha256(), hashlib.sha256()
    with temporary.open('xb') as dst, archive.open('rb') as src:
        dst.write(header)
        combined_hash.update(header)
        for chunk in iter(lambda: src.read(1024 * 1024), b''):
            original_hash.update(chunk)
            combined_hash.update(chunk)
            dst.write(chunk)
    if original_hash.hexdigest() != receipt['original_archive_sha256']:
        raise ValueError('approved archive checksum mismatch; incomplete output preserved')
    if digest(archive) != receipt['original_archive_sha256'] or digest(source_receipt) != receipt_hash:
        raise ValueError('archive changed during preparation')
    prepared = {k: receipt[k] for k in ('headers', 'row_count', 'exported_from', 'exported_at')}
    prepared.update(public_snapshot_id=uuid.uuid4().hex, sha256=combined_hash.hexdigest(), original_archive_sha256=original_hash.hexdigest(),
                    source_receipt_sha256=receipt_hash, header_gzip_member_bytes=len(header),
                    transport='CSV header member followed by byte-identical approved snapshot gzip member')
    temporary.rename(output)
    with output_receipt.open('x') as dst:
        json.dump(prepared, dst, indent=2)
        dst.write('\n')
    print(json.dumps({'archive_checksum_valid': True, 'prepared_bytes': output.stat().st_size,
                      'data_decompressed': False}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('archive', 'source-receipt', 'output', 'output-receipt'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    prepare(args.archive, args.source_receipt, args.output, args.output_receipt)
