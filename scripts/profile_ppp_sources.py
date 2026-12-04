#!/usr/bin/env python3
"""Validate source encodings and count the immutable official PPP CSV records."""

import argparse
import codecs
from collections import Counter
import csv
import json
from pathlib import Path


def detect_encoding(path):
    candidates = {name: codecs.getincrementaldecoder(name)(errors="strict")
                  for name in ("utf-8-sig", "cp1252")}
    with path.open("rb") as source:
        while True:
            chunk = source.read(1024 * 1024)
            for name, decoder in list(candidates.items()):
                try:
                    decoder.decode(chunk, final=not chunk)
                except UnicodeDecodeError:
                    del candidates[name]
            if not chunk:
                break
    if not candidates:
        raise ValueError("No strictly valid supported source encoding: " + path.name)
    return next(iter(candidates))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    path = args.directory / "manifest.json"
    manifest = json.loads(path.read_text())
    if not manifest.get("complete_archive"):
        raise ValueError("The source archive must contain all thirteen completed files")
    totals = Counter()
    for entry in manifest["files"]:
        file = args.directory / entry["name"]
        encoding = detect_encoding(file)
        counts = Counter()
        draws = Counter()
        years = Counter()
        with file.open(encoding=encoding, newline="") as source:
            reader = csv.DictReader(source)
            for row in reader:
                counts["rows"] += 1
                if None in row or any(value is None for value in row.values()):
                    counts["malformed_rows"] += 1
                    continue
                draws[row["ProcessingMethod"]] += 1
                years[row["DateApproved"].strip()[-4:]] += 1
                if not row["BorrowerState"].strip():
                    counts["missing_borrower_state"] += 1
                if not row["LoanNumber"].strip():
                    counts["missing_loan_number"] += 1
        entry.update(encoding=encoding, row_count=counts["rows"], columns=reader.fieldnames,
                     source_anomalies=dict(counts), processing_methods=dict(draws),
                     funded_years=dict(years))
        totals.update(counts)
        print(entry["name"], encoding, counts["rows"], dict(draws), flush=True)
        temporary = path.with_suffix(".json.part")
        temporary.write_text(json.dumps(manifest, indent=2) + "\n")
        temporary.replace(path)
    manifest["profile_totals"] = dict(totals)
    manifest["loan_number_uniqueness_verified"] = False
    manifest["reconciled_or_imported"] = False
    temporary = path.with_suffix(".json.part")
    temporary.write_text(json.dumps(manifest, indent=2) + "\n")
    temporary.replace(path)
    print("Source coverage only:", dict(totals), flush=True)


if __name__ == "__main__":
    main()
