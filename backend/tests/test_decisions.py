import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from decisions import FEATURES, initialize, list_quarantined, persist_batch


class DecisionStorageTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "transactions.db"
        initialize(self.path)
        self.key = ("transactions", 0, 0)
        self.safe = dict.fromkeys(FEATURES, 0)
        self.safe.update(risk_score=0, timestamp="2026-01-01 00:00:00")
        self.fraud = {**self.safe, "risk_score": 1}

    def test_replay_does_not_duplicate_transactions_or_quarantine(self):
        saved = persist_batch(self.path, self.key, [self.safe, self.fraud])
        self.assertEqual([txn["quarantined"] for txn in saved], [False, True])
        self.assertEqual(persist_batch(self.path, self.key, [self.safe, self.fraud]), [])
        self.assertEqual(len(list_quarantined(self.path, 20, 100)), 1)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM transactions").fetchone(), (2,))

    def test_partial_batch_is_rolled_back_and_can_retry(self):
        invalid = {**self.safe}
        del invalid["timestamp"]
        with self.assertRaises(KeyError):
            persist_batch(self.path, self.key, [self.fraud, invalid])
        self.assertEqual(list_quarantined(self.path, 20, 100), [])
        with sqlite3.connect(self.path) as db:
            for table in ("transactions", "processed_batches"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone(), (0,))
        self.assertEqual(len(persist_batch(self.path, self.key, [self.fraud])), 1)

    def test_quarantine_cursor_is_exclusive(self):
        persist_batch(self.path, self.key, [self.fraud, self.fraud])
        first_page = list_quarantined(self.path, 1, 100)
        next_page = list_quarantined(self.path, 1, first_page[0]["id"])
        self.assertEqual(first_page[0]["id"], 2)
        self.assertEqual(next_page[0]["id"], 1)
