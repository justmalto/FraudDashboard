# combined_service.py
import json
import os
from pathlib import Path
import threading
from time import sleep
from multiprocessing import get_context
import asyncio
import pandas as pd
import joblib

from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from kafka import KafkaProducer, KafkaConsumer, TopicPartition
from kafka.structs import OffsetAndMetadata
from sqlalchemy import create_engine
from contextlib import asynccontextmanager
from decisions import FEATURES, initialize, list_quarantined, persist_batch

# -----------------------------
# DATABASE SETUP
# -----------------------------
DATABASE_PATH = Path(os.environ.get("FRAUD_DB_PATH", "ccfraud.db")).resolve()
DATABASE_URL = f"sqlite:///{DATABASE_PATH}"
KAFKA_BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
TRANSACTION_TOPIC = os.environ.get("FRAUD_TRANSACTION_TOPIC", "transaction-topic")
CONSUMER_GROUP = os.environ.get("FRAUD_CONSUMER_GROUP", "fraud-decisions-v1")
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
MODEL_DIRECTORY = Path(__file__).resolve().parent
multiprocessing = get_context("spawn")

MAX_BYTES = 100 * 1024 * 1024

# -----------------------------
# GLOBAL STATE
# -----------------------------
generator_thread = None
gen_model = None
producer = None
stop_event_generator = threading.Event()
status_generator = "idle"

message_queue = None
alert_connections = []
analytics_connections = []

# -----------------------------
# GENERATOR FUNCTION
# -----------------------------
def generate(batch_size=20, sub_batch_size=10, max_bytes=MAX_BYTES, sleep_time=1):
    global status_generator
    sent_bytes = 0
    status_generator = "processing"

    while not stop_event_generator.is_set():
        df = gen_model.sample(batch_size)
        records = df.to_dict(orient="records")

        for i in range(0, batch_size, sub_batch_size):
            sub_batch = records[i:i+sub_batch_size]
            data = json.dumps(sub_batch).encode("utf-8")
            size = len(data)

            if sent_bytes + size > max_bytes:
                stop_event_generator.set()
                break

            producer.send(TRANSACTION_TOPIC, sub_batch)
            sent_bytes += size

        producer.flush()

        # Responsive sleep
        for _ in range(int(sleep_time * 10)):
            if stop_event_generator.is_set():
                break
            sleep(0.01)

    status_generator = "stopped"

# -----------------------------
# PREDICTOR FUNCTION
# -----------------------------
def predictor_worker(queue):
    xgb_model = joblib.load(MODEL_DIRECTORY / "xgboost.pkl")
    consumer = KafkaConsumer(
        TRANSACTION_TOPIC,
        bootstrap_servers=KAFKA_BOOTSTRAP,
        value_deserializer=lambda v: json.loads(v.decode("utf-8")),
        group_id=CONSUMER_GROUP,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
    )
    try:
        for message in consumer:
            df = pd.DataFrame(message.value).loc[:, list(FEATURES)]
            df["risk_score"] = xgb_model.predict(df)
            df["timestamp"] = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")
            saved = persist_batch(
                DATABASE_PATH,
                (message.topic, message.partition, message.offset),
                df.to_dict(orient="records"),
            )
            partition = TopicPartition(message.topic, message.partition)
            consumer.commit({partition: OffsetAndMetadata(message.offset + 1, "", -1)})
            for transaction in saved:
                queue.put(transaction)
    finally:
        consumer.close()


# -----------------------------
# ANALYTICS FUNCTION
# -----------------------------
def compute_histogram(df, column, bins=5):
    df["bin"] = pd.cut(df[column], bins=bins)
    grouped = df.groupby(["bin", "risk_score"]).size().unstack(fill_value=0)
    if 0 not in grouped.columns:
        grouped[0] = 0
    if 1 not in grouped.columns:
        grouped[1] = 0
    hist_data = []
    for bin_idx, row in grouped.iterrows():
        hist_data.append({
            "bin": str(bin_idx),
            "safe": int(row[0]),
            "fraud": int(row[1])
        })
    return hist_data

async def broadcast_loop():
    while True:
        # ALERTS
        while not message_queue.empty():
            txn = message_queue.get()
            payload = {"transaction": txn}
            for ws in list(alert_connections):
                try:
                    await ws.send_json(payload)
                except WebSocketDisconnect:
                    alert_connections.remove(ws)

        # ANALYTICS
        if not analytics_connections:
            await asyncio.sleep(0.1)
            continue
        df = pd.read_sql(
            "SELECT distance_from_home, distance_from_last_transaction, ratio_to_median_purchase_price, risk_score FROM transactions",
            engine
        )
        if not df.empty:
            payload = {
                "fraud_count": int((df["risk_score"] == 1).sum()),
                "safe_count": int((df["risk_score"] == 0).sum()),
                "distance_from_home_hist": compute_histogram(df, "distance_from_home"),
                "distance_from_last_transaction_hist": compute_histogram(df, "distance_from_last_transaction"),
                "purchase_ratio_hist": compute_histogram(df, "ratio_to_median_purchase_price")
            }
            for ws in list(analytics_connections):
                try:
                    await ws.send_json(payload)
                except WebSocketDisconnect:
                    analytics_connections.remove(ws)
        await asyncio.sleep(0.1)

# -----------------------------
# FASTAPI APP
# -----------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    from ctgan import CTGAN

    global gen_model, producer, message_queue
    initialize(DATABASE_PATH)
    gen_model = CTGAN.load(MODEL_DIRECTORY / "ctgan_model.pkl")
    producer = KafkaProducer(
        bootstrap_servers=KAFKA_BOOTSTRAP,
        value_serializer=lambda value: json.dumps(value).encode("utf-8"),
    )
    message_queue = multiprocessing.Queue()
    p = multiprocessing.Process(target=predictor_worker, args=(message_queue,), daemon=True)
    p.start()

    # Start broadcast loop
    loop = asyncio.get_event_loop()
    broadcast_task = loop.create_task(broadcast_loop())
    try:
        yield
    finally:
        broadcast_task.cancel()
        stop_event_generator.set()
        p.terminate()
        p.join()
        await asyncio.gather(broadcast_task, return_exceptions=True)
        producer.close(timeout=1)
        message_queue.close()

app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"]
)

# -----------------------------
# GENERATOR ENDPOINTS
# -----------------------------
@app.post("/start")
def start_generator():
    global generator_thread, stop_event_generator, status_generator
    if status_generator == "processing":
        return {"status": "already running"}
    stop_event_generator.clear()
    generator_thread = threading.Thread(target=generate, daemon=True)
    generator_thread.start()
    return {"status": "started"}

@app.post("/stop")
def stop_generator():
    global stop_event_generator, status_generator
    stop_event_generator.set()
    status_generator = "stopped"
    return {"status": "stopping"}

@app.get("/status")
def get_status():
    return {"status": status_generator}

@app.get("/quarantine")
def get_quarantine(
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int = Query(default=2**63 - 1, ge=1, le=2**63 - 1),
):
    return {"items": list_quarantined(DATABASE_PATH, limit, before_id)}


# -----------------------------
# WEBSOCKET ENDPOINTS
# -----------------------------
@app.websocket("/ws/alerts")
async def alerts_ws(websocket: WebSocket):
    await websocket.accept()
    alert_connections.append(websocket)
    try:
        while True:
            await asyncio.sleep(0.1)
    except WebSocketDisconnect:
        alert_connections.remove(websocket)

@app.websocket("/ws/analytics")
async def analytics_ws(websocket: WebSocket):
    await websocket.accept()
    analytics_connections.append(websocket)
    try:
        while True:
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        analytics_connections.remove(websocket)
