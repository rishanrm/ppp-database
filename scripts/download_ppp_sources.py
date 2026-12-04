#!/usr/bin/env python3
"""Archive the thirteen official PPP CSVs without altering their bytes."""

import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import shutil
import urllib.request

BASE_URL = "https://data.sba.gov/sites/default/files/distribution/SBA-OCA-2022-07-001/"
FILES = ["public_150k_plus_240930.csv"] + [
    "public_up_to_150k_{}_240930.csv".format(i) for i in range(1, 13)
]


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def archive(name, directory, previous):
    target = directory / name
    url = BASE_URL + name
    if target.exists():
        known = previous.get(name)
        if not known or digest(target) != known["sha256"]:
            raise ValueError("Existing file has no matching archived hash: " + name)
        print("Verified cached " + name, flush=True)
        return known
    temporary = target.with_suffix(".csv.part")
    hasher = hashlib.sha256()
    size = 0
    with urllib.request.urlopen(url, timeout=120) as response:
        expected = int(response.headers["Content-Length"])
        with temporary.open("xb") as output:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                hasher.update(chunk)
                output.write(chunk)
                size += len(chunk)
    if size != expected:
        raise ValueError("Incomplete download: " + name)
    # Renaming a fully written file never replaces a prior authoritative archive.
    os.link(str(temporary), str(target))
    temporary.unlink()
    result = {"name": name, "url": url, "sha256": hasher.hexdigest(), "bytes": size}
    print("Archived {} ({} bytes)".format(name, size), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    manifest_path = args.directory / "manifest.json"
    old = json.loads(manifest_path.read_text()) if manifest_path.exists() else {"files": []}
    previous = {entry["name"]: entry for entry in old["files"]}
    missing_bytes = 0
    for name in FILES:
        if not (args.directory / name).exists():
            request = urllib.request.Request(BASE_URL + name, method="HEAD")
            with urllib.request.urlopen(request, timeout=30) as response:
                missing_bytes += int(response.headers["Content-Length"])
    if shutil.disk_usage(args.directory).free < missing_bytes + 1024 ** 3:
        raise SystemExit("Insufficient disk space for the archive and a 1 GiB margin")
    # Only downloads run concurrently; the manifest is written serially after each
    # completed file so an interrupted run can verify and reuse completed archives.
    results = dict(previous)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        pending = {pool.submit(archive, name, args.directory, previous): name for name in FILES}
        for future in concurrent.futures.as_completed(pending):
            result = future.result()
            results[result["name"]] = result
            document = {
                "source": "https://data.sba.gov/dataset/ppp-foia",
                "snapshot": "240930",
                "complete_archive": set(results) == set(FILES),
                "files": [results[name] for name in FILES if name in results],
            }
            temporary = manifest_path.with_suffix(".json.part")
            temporary.write_text(json.dumps(document, indent=2) + "\n")
            temporary.replace(manifest_path)
    print("All thirteen source files archived and hashed. This is not an import or reconciliation.", flush=True)


if __name__ == "__main__":
    main()
