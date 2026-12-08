"""Store a Kafka batch and its fraud decisions in one SQLite transaction."""

from contextlib import closing
import sqlite3

FEATURES = (
    "distance_from_home",
    "distance_from_last_transaction",
    "ratio_to_median_purchase_price",
    "repeat_retailer",
    "used_chip",
    "used_pin_number",
    "online_order",
)


def initialize(database_path):
    with closing(sqlite3.connect(database_path)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY,
                distance_from_home REAL,
                distance_from_last_transaction REAL,
                ratio_to_median_purchase_price REAL,
                repeat_retailer INTEGER,
                used_chip INTEGER,
                used_pin_number INTEGER,
                online_order INTEGER,
                risk_score REAL,
                timestamp TEXT
            );
            CREATE TABLE IF NOT EXISTS processed_batches (
                topic TEXT NOT NULL,
                partition_id INTEGER NOT NULL,
                offset_id INTEGER NOT NULL,
                PRIMARY KEY (topic, partition_id, offset_id)
            );
            CREATE TABLE IF NOT EXISTS quarantined_transactions (
                transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id),
                reason TEXT NOT NULL
            );
        """)


def persist_batch(database_path, coordinates, transactions):
    with closing(sqlite3.connect(database_path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        receipt = db.execute(
            "INSERT INTO processed_batches VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
            coordinates,
        )
        if receipt.rowcount == 0:
            return []

        saved = []
        for transaction in transactions:
            columns = (*FEATURES, "risk_score", "timestamp")
            row = db.execute(
                f"INSERT INTO transactions ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' for _ in columns)})",
                tuple(transaction[column] for column in columns),
            )
            transaction_id = row.lastrowid
            quarantined = transaction["risk_score"] == 1
            if quarantined:
                db.execute(
                    "INSERT INTO quarantined_transactions VALUES (?, ?)",
                    (transaction_id, "xgboost_fraud_prediction"),
                )
            saved.append({**transaction, "id": transaction_id, "quarantined": quarantined})
        return saved


def list_quarantined(database_path, limit, before_id):
    with closing(sqlite3.connect(database_path)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """
            SELECT t.id, t.timestamp, t.risk_score, q.reason
            FROM quarantined_transactions AS q
            JOIN transactions AS t ON t.id = q.transaction_id
            WHERE q.transaction_id < ?
            ORDER BY q.transaction_id DESC
            LIMIT ?
            """,
            (before_id, limit),
        )
        return [dict(row) for row in rows]
