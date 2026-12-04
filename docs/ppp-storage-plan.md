# PPP storage and execution checkpoint — 2026-12-02

The original 13 SBA files remain immutable (5,220,066,338 bytes). The private current-database export contains 5,156,851 rows, all validated as 2020, with the legacy 16 fields. It must not be replaced with the newer 2020 SBA raw data.

A new disposable subset copied the first 1,000 records from each of the 13 originals and used the 1,178-row historical state ledger as a baseline proxy. This is not the current complete baseline. The real extension ran in subset mode, intentionally incomplete, with zero blockers. Outputs measured: canonical CSV 2,071,461 bytes, compressed audit 649,867 bytes, SQLite index 1,064,960 bytes, compressed review 11,432 bytes. Samples are nonrandom.

Scaling measured cohort bytes to the known populations projects plain canonical + typed CSV + audit + index at 8,278,735,610 bytes. Compressing the retained subset canonical by cohort projects canonical gzip at 644,169,311 bytes and all four generated classes at 5,671,108,530 bytes. These are projections, not a measured full-corpus peak. Baseline transfer/decode, review, compressed numeric-normalization logs, SQLite journals, filesystem overhead and concurrent allocations are additional.

The source now supports `extend_2021.py --compress-output`, direct gzip canonical input in `build_stage.py`, and compressed stage audits. No intermediate decompressed canonical is needed. The baseline archive is 225,855,760 bytes, observed from authenticated Cloud Shell object metadata.

The proposed combined owned-work budget is 9 GiB. The polled watchdog stops 256 MiB early, checks shared free space every second, preserves partial files, and terminates only its owned child process. It is not an OS filesystem quota. New full processing requires fresh disk accounting/admission; ignoring task-specific memory reservations does not remove disk forecasts. No full run was started at this checkpoint.

Full execution must keep original database relations and source archives unchanged, require a complete hash/count receipt, validate every baseline date, log every normalization, and require a successful watchdog receipt before staging. New schema only; no public-schema overwrite. Actual results must replace projections when available.


The baseline reader now supports gzip directly, including concatenated members. A tiny gzip member containing the CSV header can precede the unchanged original headerless gzip member. This preserves the export bytes while avoiding any uncompressed baseline file; the receipt must pin the headered archive and separately record the original archive hash. This reduces the proposed baseline storage allowance to 256 MiB plus transfer/transform temporary overhead. Full-run disk use remains to be measured.


The admitted baseline transfer completed once: 225,855,760 archive bytes, checksum valid against the private receipt, zero partial downloads. Original and transformed receipts remain private and ignored. The next proposed phase is extension only, under a 4 GiB combined owned-root ceiling (stop 256 MiB early), including both compressed baseline copies. Staging, SQL-dump conversion, upload and database import remain separate phases sized from the actual accepted extension output and fresh shared forecasts. No uncompressed baseline is needed.
