# Changelog

## 2026-12-08T17:06:13+05:30

- Persist simulated quarantine decisions and Kafka batch receipts atomically in SQLite, with manual offset commits and paginated quarantine reads.
- Document the runnable pipeline and add a reproducible Kafka-to-SQLite benchmark.
- Verified SQLite rollback, reprocessing, and pagination with local tests. Kafka and model integration require a live environment.

## 2026-12-08T17:13:38+05:30

- Added separate stream, HTTP, and temporary SQLite benchmarks with concurrency, warmup, latency percentiles, error counts, and optional pass/fail targets.
- Shared the SQLite schema between the app and benchmark. Tested local storage and benchmark statistics. Live Kafka and HTTP figures are pending.

## 2026-12-08T17:28:05+05:30

- Added timed inference for the shipped XGBoost artifact and a labeled holdout evaluator with fraud ranking, decision, and calibration metrics.
- Start the Kafka worker in a fresh process and load its model there. The first live benchmark exposed a processing stall with the previous fork-based worker.
- Completed local live Kafka and FastAPI benchmarks and nine timed XGBoost trials. Retained raw measurements and verified stored batch and quarantine totals. Labeled holdout evaluation remains pending.
