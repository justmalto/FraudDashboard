
# 🧠 Credit Card Fraud Dashboard Pipeline

**(CTGAN + XGBoost + FastAPI + Kafka + React)**

---

## 🚀 Overview

This project implements a **complete end-to-end fraud detection system** that integrates **synthetic data generation**, **machine learning classification**, and **real-time streaming**.

It combines:

* **CTGAN** for generating synthetic credit-card transaction data
* **XGBoost** for detecting fraudulent activity
* **FastAPI** for exposing generation and prediction endpoints
* **Kafka (Bitnami Docker)** for distributed message streaming
* **SQLite** for lightweight persistence
* **React + WebSockets + Chart.js** for real-time visualization

---

## 🧩 System Architecture

![System Architecture](https://github.com/user-attachments/assets/30d9e29e-a5a0-41c7-8db3-d132b28108c8)


## 🧰 Technologies Used

| Category                  | Tool                              |
| ------------------------- | --------------------------------- |
| **ML / AI**               | XGBoost, CTGAN, SMOTE          |
| **Experiment Tracking**   | MLflow                            |
| **Backend Framework**     | FastAPI                           |
| **Streaming / Messaging** | **Apache Kafka (Bitnami Docker)** |
| **Database**              | SQLite                            |
| **Frontend**              | React, WebSockets, Chart.js       |
| **Containerization**      | Docker                            |

---

## Run the demo

Use Python 3.12, a local Kafka broker reachable at `localhost:9092`, and Node 22.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
cd backend
uvicorn wholebackend:app
```

From another terminal in the repository root, start React.

```bash
cd frontend
npm ci
npm run dev
```

Click **Start** in the dashboard to generate synthetic transactions. The FastAPI
service publishes CTGAN batches to Kafka, scores them with XGBoost, persists the
decisions in SQLite, and broadcasts live alerts and aggregate charts over WebSockets.
Run one API worker for this local demo.

## Quarantine and restart behavior

A fraud-class prediction creates a quarantine record alongside the transaction.
Fetch recent records with `GET /quarantine?limit=20`. Pass the last returned ID as
`before_id` to fetch the next page. Quarantine represents a simulated decision
record and carries the reason `xgboost_fraud_prediction`.

The consumer records each batch using its Kafka topic, partition, and offset.
SQLite commits the receipt, scored transactions, and quarantine rows together.
The consumer advances the Kafka offset only after that commit. If it restarts
between the two commits, reprocessing the same Kafka record leaves the saved rows
intact. Republishing the same payload at a new offset creates a new batch.
WebSocket delivery is best-effort. Historical rows already in SQLite are retained
with no automatic quarantine backfill.

Use a fresh database and consumer group for a fresh topic or broker. Receipts
identify records within a topic's existing lifetime. On initial use against an
existing topic, the new consumer group starts at the earliest retained offsets.

## Run the benchmarks

From `backend/`, benchmark the SQLite write path first. This mode creates a
temporary database, generates transactions with seeded features and simulated
class labels, and calls the same persistence function as the live consumer.

```bash
python benchmark.py --mode storage --samples 300 --batch-size 20 --concurrency 1
```

For an end-to-end stream run, start the backend with a new test topic, consumer group,
and database using `FRAUD_TRANSACTION_TOPIC`, `FRAUD_CONSUMER_GROUP`, and
`FRAUD_DB_PATH`. Use the same topic and database in the benchmark shell, leave the
CTGAN generator idle, and close the dashboard so WebSocket analytics does not affect
the baseline. Compare a matrix of batch sizes and in-flight batches.

```bash
for batch_size in 1 20 100; do
  for concurrency in 1 4 20; do
    python benchmark.py --mode stream --samples 500 --warmup 50 \
      --batch-size "$batch_size" --concurrency "$concurrency"
  done
done
```

For HTTP latency, run against the live service after seeding the quarantine table.
Each virtual client makes one request at a time and reads the full response.

```bash
python benchmark.py --mode http --samples 500 --warmup 50 --concurrency 20 \
  --url 'http://localhost:8000/quarantine?limit=50' --max-p95-ms 200
```

All modes report successful sample throughput, p50/p95/p99, and failure counts
as JSON. The process exits nonzero if any sample fails or if a supplied
`--max-p95-ms` or `--min-transactions-per-second` threshold fails. Stream and
storage latency cover the full batch, including local synthetic input generation.
Stream mode measures the time until a Kafka batch's durable SQLite receipt is
visible, including a 5 ms polling interval. It bypasses CTGAN, HTTP, and WebSocket
delivery. The HTTP example measures one read endpoint over new connections. A
storage result measures only the local write path, with no broker or classifier.

Repeat configurations and retain raw JSON, host details, topic partition count,
broker settings, and database size. Choose a configuration with zero errors and
acceptable p95 before optimizing for throughput. To check sustained capacity,
increase the sample count and report the actual test duration and total processed.
A rate of 1 million transactions in 24 hours averages about 11.6 transactions per
second. Use a 24-hour run to substantiate an actual daily total.

Run correctness checks with `python -m unittest discover -s tests -v`.

## Benchmark XGBoost inference and fraud detection quality

From `backend/`, time the shipped model's class prediction using prebuilt
synthetic DataFrames. Start with one caller and one model thread to make results
comparable across batch sizes. The timer starts at the predict call and excludes
Kafka, persistence, API requests, DataFrame creation, and model loading.

```bash
for batch_size in 1 20 100; do
  python benchmark_model.py inference --samples 1000 --warmup 100 \
    --batch-size "$batch_size" --concurrency 1 --model-threads 1
done
```

For model quality, use a labeled test set that was held out before preprocessing,
SMOTE, training, and threshold selection. Prefer a later time period if timestamps
are available and preserve the fraud prevalence of the population you want to
evaluate. Supply the seven model feature columns and a binary label column
(`fraud` by default). The evaluator records hashes of the model and input file.

```bash
python benchmark_model.py quality /path/to/untouched-holdout.csv --label-column fraud
```

Compare **average precision** with the test set's fraud prevalence, the
constant-score baseline. Inspect **precision, recall, false-positive rate, and
alert rate** at the classifier's deployed decision rule. The confusion matrix
shows how many fraudulent transactions were missed and how many legitimate
transactions would be quarantined. ROC AUC and Brier score provide additional
ranking and probability-quality context. Use the same holdout to compare any
stronger baseline trained on the same training split. A synthetic smoke test or
an unknown training split cannot substantiate a fraud-detection quality claim.

## Recorded benchmark results

These local measurements use synthetic feature vectors. Each figure is the
median of three runs. See the raw [live backend](benchmarks/live-backend.json),
[XGBoost inference](benchmarks/inference.json), and
[SQLite write-path](benchmarks/storage.json) measurements.

| Workload | Transactions per batch | Transactions/sec | Batch p95 |
| --- | ---: | ---: | ---: |
| XGBoost inference, one caller and one model thread | 1 | 672 | 1.86 ms |
| XGBoost inference, one caller and one model thread | 100 | 49,859 | 2.52 ms |
| SQLite write path, one writer | 100 | 19,788 | 7.48 ms |

The live run used a single Kafka broker and partition, one Uvicorn worker, and
local SQLite. With 100 transactions per batch and four in-flight batches, it
processed **3,155 transactions/sec at 158 ms p95** from submission to visible
SQLite receipt. At 20 in-flight batches, throughput was **3,048 transactions/sec
at 749 ms p95**. The four-batch configuration was the better operating point
among the settings tested.

Separate `GET /quarantine?limit=50` trials with 20 concurrent clients measured
**162 ms median p95**. All three trials met the 200 ms target and every request
succeeded. Across the streaming trials and warmups, SQLite recorded 238,590
transactions and 39,720 quarantine decisions. The quarantine count matched
the count of fraud predictions.

The bundled pickles emitted compatibility warnings under the benchmark runtime.
The XGBoost artifact loaded and produced predictions. Re-exporting the model from
its original training environment in XGBoost's native format would make future
reproduction more reliable. Fraud-detection quality remains unmeasured until an
untouched labeled holdout is available.

## 🧠 Model Training Summary

* Dataset imbalance: **91.8 % non-fraud, 8.2 % fraud**
* Oversampling: **SMOTE** applied for balance
* Model: **XGBoost** (best performer during MLflow experiments)
* Synthetic data source: **CTGAN** trained on original dataset
* Tracked using **MLflow** for reproducibility

---

## 🧩 Future Improvements

* Replace SQLite → PostgreSQL for scalability
* Add **Docker Compose** for one-command startup
* Deploy backend + Kafka on **Kubernetes**
* Introduce **incremental learning** for streaming adaptation
* Integrate **Grafana / Prometheus** for system monitoring

---

## 🧑‍💻 Author

**Omkar Kar**
Machine Learning Engineer / Data Scientist
📧 [omkarkar006@gmail.com](mailto:omkarkar006@gmail.com)
🌐 [GitHub Profile](https://github.com/justmalto)

---
