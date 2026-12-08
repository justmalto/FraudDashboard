"""Measure streaming, HTTP, or SQLite workloads independently."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import math
import os
from pathlib import Path
import platform
import random
import sqlite3
from tempfile import TemporaryDirectory
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

from decisions import FEATURES, initialize, persist_batch


POLL_INTERVAL = 0.005


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def positive_float(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be finite and greater than zero")
    return number


def synthetic_batch(size, sequence):
    random_values = random.Random(42 + sequence)
    rows = []
    for _ in range(size):
        values = (
            random_values.uniform(0, 100),
            random_values.uniform(0, 50),
            random_values.uniform(0, 8),
            *(random_values.randrange(2) for _ in range(4)),
        )
        rows.append(dict(zip(FEATURES, values)))
    return rows


def percentile(sorted_values, fraction):
    return sorted_values[math.ceil(len(sorted_values) * fraction) - 1]


def run_workload(operation, samples, warmup, concurrency):
    def measure(sequence):
        started = time.monotonic()
        try:
            operation(sequence)
        except Exception as exc:
            return None, type(exc).__name__
        return (time.monotonic() - started) * 1000, None

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        warmup_results = list(executor.map(measure, range(warmup)))
        started = time.monotonic()
        results = list(executor.map(measure, range(warmup, warmup + samples)))
        duration = time.monotonic() - started

    latencies = sorted(latency for latency, error in results if error is None)
    errors = {}
    for _, error in results:
        if error is not None:
            errors[error] = errors.get(error, 0) + 1

    return {
        "duration_seconds": duration,
        "samples": samples,
        "successful_samples": len(latencies),
        "warmup_samples": warmup,
        "warmup_failures": sum(error is not None for _, error in warmup_results),
        "failures_by_type": errors,
        "latency_ms": {
            name: percentile(latencies, fraction) if latencies else None
            for name, fraction in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99))
        },
        "successful_samples_per_second": len(latencies) / duration,
    }


def stream_operation(producer, database_path, topic, batch_size, timeout):
    def process(sequence):
        batch = synthetic_batch(batch_size, sequence)
        deadline = time.monotonic() + timeout
        metadata = producer.send(topic, batch).get(timeout=max(0, deadline - time.monotonic()))
        coordinates = (metadata.topic, metadata.partition, metadata.offset)
        with closing(sqlite3.connect(database_path.as_uri() + "?mode=ro", uri=True)) as db:
            while time.monotonic() < deadline:
                if db.execute(
                    "SELECT 1 FROM processed_batches WHERE topic = ? "
                    "AND partition_id = ? AND offset_id = ?", coordinates
                ).fetchone():
                    return
                time.sleep(POLL_INTERVAL)
        raise TimeoutError("SQLite receipt was not visible before the deadline")

    return process


def benchmark(args):
    def run(operation):
        return run_workload(operation, args.batches, args.warmup, args.concurrency)

    if args.mode == "http":
        def request(_sequence):
            with urlopen(args.url, timeout=args.timeout_seconds) as response:
                if response.status != 200:
                    raise ValueError("Expected HTTP 200")
                response.read()

        return run(request)

    if args.mode == "storage":
        with TemporaryDirectory() as directory:
            database_path = Path(directory) / "benchmark.db"
            initialize(database_path)

            def write(sequence):
                rows = synthetic_batch(args.batch_size, sequence)
                transactions = [
                    {**row, "risk_score": int(index % 10 == 0), "timestamp": "2026-01-01 00:00:00"}
                    for index, row in enumerate(rows)
                ]
                persist_batch(database_path, ("storage-benchmark", 0, sequence), transactions)

            return run(write)

    from kafka import KafkaProducer

    database_path = Path(args.database).resolve()
    if not database_path.is_file():
        raise FileNotFoundError(f"Start the service with this SQLite path first: {database_path}")
    producer = KafkaProducer(
        bootstrap_servers=args.bootstrap,
        acks="all",
        max_block_ms=int(args.timeout_seconds * 1000),
        value_serializer=lambda value: json.dumps(value).encode("utf-8"),
    )
    try:
        return run(stream_operation(
            producer, database_path, args.topic, args.batch_size, args.timeout_seconds
        ))
    finally:
        producer.close(timeout=args.timeout_seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("stream", "http", "storage"), default="stream")
    parser.add_argument("--batches", "--samples", type=positive_int, default=100)
    parser.add_argument("--batch-size", type=positive_int, default=20)
    parser.add_argument("--concurrency", type=positive_int, default=1)
    parser.add_argument("--warmup", type=int, default=10)
    parser.add_argument("--timeout-seconds", type=positive_float, default=15)
    parser.add_argument("--max-p95-ms", type=positive_float)
    parser.add_argument("--min-transactions-per-second", type=positive_float)
    parser.add_argument("--url", default="http://localhost:8000/quarantine?limit=50")
    parser.add_argument("--database", default=os.environ.get("FRAUD_DB_PATH", "ccfraud.db"))
    parser.add_argument("--topic", default=os.environ.get("FRAUD_TRANSACTION_TOPIC", "transaction-topic"))
    parser.add_argument("--bootstrap", default=os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092"))
    args = parser.parse_args()

    if args.warmup < 0:
        parser.error("--warmup must be non-negative")
    if args.mode == "http":
        if urlsplit(args.url).scheme not in ("http", "https"):
            parser.error("--url must use HTTP or HTTPS")
        if args.min_transactions_per_second is not None:
            parser.error("--min-transactions-per-second applies to stream and storage modes")

    try:
        result = benchmark(args)
    except (ImportError, OSError) as exc:
        parser.exit(1, f"Benchmark setup failed: {exc}\n")

    result.update(mode=args.mode, concurrency=args.concurrency, python=platform.python_version(),
                  system=platform.system(), machine=platform.machine())
    if args.mode == "http":
        result["url_path"] = urlsplit(args.url).path
    else:
        result["transactions_per_batch"] = args.batch_size
        result["transactions"] = result["successful_samples"] * args.batch_size
        result["transactions_per_second"] = result["successful_samples_per_second"] * args.batch_size
        result["seed_start"] = 42
        if args.mode == "stream":
            result["receipt_poll_interval_ms"] = POLL_INTERVAL * 1000

    p95 = result["latency_ms"]["p95"]
    passed = result["successful_samples"] == args.batches and result["warmup_failures"] == 0
    if args.max_p95_ms is not None:
        passed = passed and p95 is not None and p95 <= args.max_p95_ms
    if args.min_transactions_per_second is not None:
        passed = passed and result["transactions_per_second"] >= args.min_transactions_per_second
    result["thresholds"] = {
        "max_p95_ms": args.max_p95_ms,
        "min_transactions_per_second": args.min_transactions_per_second,
    }
    result["passed"] = passed
    print(json.dumps(result, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
