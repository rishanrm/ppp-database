# Preservation-first PPP reconciliation

`ingest.py` constructs a new CSV from a required authoritative export of the **entire existing searchable dataset**, plus locally supplied SBA FOIA originals. It never writes to the database, input files, or manual state-change ledger. The ledger is hashed for provenance; its summary-state corrections are not applied to searchable state. Existing baseline values are copied as-is. Obtain and verify the complete baseline independently before any production migration. A sample or a partial export is not a baseline.

Download the 13 files listed by the [SBA PPP FOIA dataset](https://data.sba.gov/dataset/ppp-foia) separately and retain them unchanged. Create a JSON manifest with their actual lowercase SHA-256 hashes (do not use example hashes):

```json
{"files": [{"name": "public_150k_plus_240930.csv", "sha256": "<64 lowercase hex characters>"}]}
```

Each entry may also specify `"encoding": "cp1252"` (or another Python codec); the default is `utf-8-sig`. Source decoding is strict, with no replacement characters; determine and validate the encoding against the complete original file independently. The chosen decoding and file hash are recorded in coverage and the audit.

A full manifest contains that entry and `public_up_to_150k_1_240930.csv` through `public_up_to_150k_12_240930.csv`. Run:

Full mode also requires a separate receipt for the complete baseline export, for example:

```json
{"sha256":"<64 lowercase hex characters>", "row_count":123, "headers":["loanamount", "businessname", "address", "city", "state", "zip", "naicscode", "businesstype", "raceethnicity", "gender", "veteran", "nonprofit", "jobsreported", "dateapproved", "lender", "cd"], "exported_from":"<actual database and export route>", "exported_at":"<actual export timestamp>"}
```

The receipt pins the export hash, count, exact headers, origin and timestamp; it cannot independently prove the origin or completeness claimed by its author. Baseline input must contain exactly the 16 legacy columns: preserve and handle any additional columns separately before export. Full mode rejects an empty baseline or any empty source file.

```sh
python3 scripts/ppp_data/ingest.py --baseline /path/complete-baseline.csv --baseline-manifest /path/baseline-receipt.json --ledger app/static/data/ppp_data_state_changes.csv --manifest /path/manifest.json --source-dir /path/originals --output-dir /path/new-output
```

Output directory must not already exist. Allow substantial disk space for the SQLite index, output CSV, compressed audit and review streams, SQLite journal and other filesystem overhead. The index holds 32-byte identity and full-row hashes plus row references rather than source records; the immutable baseline and sources are reread to generate output. This reduces expected disk use, but no full-corpus peak has been measured and available space must be checked before running. Keep the 13 originals: `sourcefile` and `sourcerow` identify a logical CSV record (header is row 1), and preserve all fields including current approval amount. `loanamount` uses initial approval amount only for newly added loans. For new loans, `raceethnicity` combines trimmed SBA `Race` and `Ethnicity` as `Race / Ethnicity`, retaining each nonempty component; the audit retains both source values. Empty or unusual borrower states are preserved and reported as nonblocking anomalies. `fundingyear` is the year of `DateApproved`; draw is mapped only from PPP/PPS `ProcessingMethod`. SHA-256 verifies the supplied file bytes against the manifest, but does not establish their provenance; independently authenticate the download and manifest.

Baseline identity uses exact normalized name, street, city, ZIP, initial amount, approval date and lender; state is deliberately excluded. Only a one-to-one match receives source identity. Duplicate fingerprints, unmatched baseline rows, invalid identities, unknown draw codes and conflicting repeated LoanNumbers block completion and require human review. Identical repeated LoanNumbers are excluded with evidence; two distinct LoanNumbers remain distinct loans. `review.jsonl.gz` records exclusions and blockers. `audit.jsonl.gz` records field-level normalization and added metadata with loan number, original values, reasons and source evidence. `report.json` includes counts, hashes and per-file headers and coverage. A file named `canonical.csv` and exit 0 mean these checks passed, not that an operator has approved or published the dataset. Exit 2 yields `canonical.incomplete.csv`, which is **not publishable**; exit 1 indicates input or processing failure. An interrupted run may leave a partial directory; inspect and remove it only after preserving needed evidence, then use a new directory.

For synthetic tests only, `--subset` accepts any uniquely named local source CSVs with valid hashes and always returns incomplete (exit 2). Incomplete output may contain baseline rows labeled `Unverified legacy`, and omits quarantined or ambiguous source identities. Never substitute it for a complete dataset.

## Offline PostgreSQL staging package

After a full ingest completes, `build_stage.py` accepts its `report.json` and the same pinned manual correction ledger. It verifies both the canonical CSV and ledger hashes, requires a complete non-subset report, and writes a **new** directory. It produces `loans.csv`, `manual_summary_states.csv`, `load.sql`, `normalization.jsonl.gz` and `manual_preservation.jsonl.gz` compressed audit logs, and `package.json` with hashes and exact generated file sizes. It never connects to a database or changes inputs. Estimate at least another canonical CSV-sized file, plus audits and SQL; the final package manifest records actual sizes after generation. An interrupted or rejected run may leave a partial output directory; retain evidence and choose a fresh directory.

```sh
python3 scripts/ppp_data/build_stage.py --report /path/full-ingest/report.json --ledger app/static/data/ppp_data_state_changes.csv --schema ppp_stage_2026 --output-dir /path/new-stage-package
```

The package contains an offline psql script for PostgreSQL 12 or newer. It creates a new schema transactionally; existing schema names fail, and it does not modify `public`. The script uses absolute paths for its two CSV files, so keep the package at the generated location. Running it requires a separate authorized operator and an appropriate database; generation does not load, deploy, or verify a live database. Preserve the immutable SBA originals for the `sourcefile` and `sourcerow` lineage.

For a strict reconciliation, ledger matches use the ingest fingerprint and must each identify exactly one canonical loan. For a curated 2020 extension, staging matches the historical ledger only against the curated cohort using borrower name, lender, amount, approval date, and ZIP. It pads three- or four-digit ZIPs for this comparison and resolves a shared key only with one exact normalized street address. Missing or ambiguous matches stop staging. Corrections affect summary grouping only. Both merged and unstated views contain all loans, and state views filter exact state codes. Numeric transport normalization is recorded in the audit. Empty jobs become SQL NULL, and signed jobs counts from the curated baseline retain their values. Summary averages for jobs exclude AE and loans without positive reported jobs, following the existing data notes. `package.json` records the input hashes and generated sizes without exposing input paths.

## Curated 2020 plus official 2021 extension

`extend_2021.py` is a separate cohort-preserving workflow. It copies every baseline legacy cell unchanged, assigns each baseline row `legacy:<public snapshot ID>:<logical row>`, leaves its SBA loan number blank, and adds only valid official 2021 loans under `sba:<LoanNumber>`. Raw 2020 source rows are profiled, not imported or used to correct the baseline. This produces 22 columns: the legacy 16, `loannumber`, `drawtype`, `fundingyear`, `sourcefile`, `sourcerow`, and `recordid`. The result describes the curated 2020 cohort plus official 2021, not a refresh to SBA's current 2020 snapshot.

Use the same hashed 13-file source manifest and immutable inputs described above. For this workflow the prepared private baseline receipt must include `public_snapshot_id`, a random UUIDv4 hex value generated by `prepare_baseline.py`. Reuse that same receipt for a snapshot so its public row IDs remain stable:

```sh
python3 scripts/ppp_data/extend_2021.py --baseline /path/complete-2020-baseline.csv --baseline-manifest /path/baseline-receipt.json --ledger app/static/data/ppp_data_state_changes.csv --manifest /path/manifest.json --source-dir /path/originals --output-dir /path/new-output
```

The baseline receipt must represent the full curated database export. The prepared receipt privately maps its opaque public snapshot ID to baseline checksums; neither that receipt nor the extension `report.json` (which contains private input paths, hashes and the receipt) is a publishable file. Public legacy record IDs and audit evidence use the opaque ID, never the private baseline checksum. Existing prepared receipts lacking the ID require a newly prepared receipt before a full extension run. Every baseline approval date must be in 2020. Unknown source year or draw, malformed amount, conflicting IDs, empty full inputs, and receipt or integrity errors block complete output. Identical repeated LoanNumbers are logged and excluded. ZIP, state and congressional district are kept as supplied, with missing or malformed values flagged; cross-geography consistency is not verified. The SBA program timeline supporting the baseline draw classification is in the [January 2021 reopening announcement](https://legacy.sba.gov/article/2021/jan/08/sba-treasury-announce-ppp-re-opening-issue-new-guidance). Audit and review JSONL files are compressed; output and input SHA-256 hashes are in `report.json`. `--subset` always yields incomplete status. The SQLite index stores IDs and 32-byte row hashes, not full records. Actual peak disk usage is unmeasured; retain room for the canonical CSV, compressed audit, SQLite index, journal, and overhead.

The generator also accepts a complete `extend_2021.py` cohort report and its 22-column canonical CSV. In that mode the 2020 cohort remains the curated baseline and 2021 comes from the SBA 240930 snapshot; the release metadata discloses both vintages. `recordid` is the staged primary key, and manual summary corrections refer to it. Legacy rows with no verified SBA LoanNumber retain SQL NULL; SBA LoanNumbers are unique where present. For the original 21-column strict reconciliation, stage record IDs are derived as `sba:<loannumber>`.

When `extend_2021.py` is run with `--compress-output`, its report identifies `canonical.csv.gz`; pass that report to the same staging command above. The generator verifies the compressed file hash and streams it directly without writing a decompressed canonical copy. It requires the report to identify exactly one of `canonical.csv` and `canonical.csv.gz`. The staged typed `loans.csv` remains uncompressed for psql, and the normalization and manual-preservation audit outputs are gzip-compressed. Compressed canonical size does not bound staged CSV or peak disk use.

## Bounded execution

`run_bounded.py` runs only the extension or staging phase under an explicitly owned work directory. It includes the baseline, outputs, temporary SQLite files and logs in aggregate accounting, preserves partials on a stop, and requires a successful extension watchdog receipt before staging. It checks disk usage/free space once per second and stops 256 MiB before the specified ceiling. This is a polled safety margin, not a filesystem quota. Admission and a fresh shared disk forecast remain prerequisites; a successful source check does not grant capacity. Stage acceptance requires its successful watchdog receipt as well as the package hashes.

### Offline Cloud SQL import candidate

A complete generated stage package can be converted without connecting to a database:

```sh
python3 scripts/ppp_data/build_cloud_import.py --package-dir /path/stage-package --output /path/new-import.sql.gz
```

The converter verifies package hashes and sizes, generated schema and SQL structure, and both CSV row counts; it streams the CSV records as escaped PostgreSQL COPY text inside one compressed SQL file. It writes an adjacent `.receipt.json` with the artifact hash, size and row counts. Both output paths must be new and outside the stage directory. It rechecks input integrity before declaring success, and does not create an uncompressed copy. While conversion is in progress, the artifact has an `.incomplete` suffix; failed partial artifacts are retained under that name. The accepted filename is created only after the row and hash checks and receipt preparation succeed. The stage package must stay at its original location because its generated COPY paths are verified. This artifact is preparation only: it is not uploaded, imported, deployed or validated against a live database by this command.

If conversion stops after the final receipt is created but before the final SQL file is published, the receipt alone does not indicate a completed artifact. Keep the `.incomplete` files for inspection and use a new output name for a retry.

[Cloud SQL supports compressed SQL imports](https://docs.cloud.google.com/sql/docs/postgres/import-export/import-export-sql), but this generated artifact has not yet been validated with a managed Cloud SQL import.

### Lookup performance on a staged schema

New loads precompute exact row counts, loan amounts, and jobs by original state, draw, and year. The lookup reads those groups for compatible requests and scans matching loans once to calculate the filtered count and footer for other requests. The metrics use the loan records' original state. The summary-state corrections continue to apply to summary stats only.

For a separate performance test, generate the optional keyword index SQL for an already loaded stage schema:

```sh
python3 scripts/ppp_data/build_lookup_index.py --schema ppp_stage_candidate > lookup-index.sql
```

An authorized operator applies the generated SQL after verifying that PostgreSQL's [`pg_trgm` extension](https://www.postgresql.org/docs/17/pgtrgm.html) is already available, confirming capacity for the index build and checking the target schema. The command only writes SQL. The app uses a valid staged index as a text prefilter and still checks the original per-field matches. Older stage schemas and search terms with fewer than four consecutive ASCII letters keep the original matching path. Measure full-data build space, query latency, and exact response parity on the target tier before opening live traffic.
