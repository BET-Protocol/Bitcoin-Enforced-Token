import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "ops" / "coordinator"))
from coordinator import Store, Worker  # noqa: E402


class CoordinatorStoreTest(unittest.TestCase):
    def test_idempotency_and_audit_state(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "state" / "coordinator.db")
            try:
                payload = {"amount": 1000, "destination": "bc1qexample"}
                first = store.create("deposit", "wallet", payload, "request-1")
                second = store.create("deposit", "wallet", payload, "request-1")
                self.assertEqual(first["id"], second["id"])
                self.assertEqual(first["state"], "awaiting_deposit")
                evidence = {"verified": True, "source": "disposable-acceptance"}
                store.transition(first["id"], "observing", evidence, expected="awaiting_deposit")
                store.transition(first["id"], "awaiting_approval", evidence, expected="observing")
                self.assertEqual(store.get(first["id"])["state"], "awaiting_approval")
                events = store.db.execute(
                    "SELECT event FROM events WHERE operation_id=? ORDER BY id",
                    (first["id"],),
                ).fetchall()
                self.assertEqual([row[0] for row in events], ["registered", "state_changed", "state_changed", "state_changed"])
                self.assertFalse(store.snapshot()["financial_services_enabled"])
            finally:
                store.close()

    def test_durable_worker_command_execution_and_replay_safety(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = Store(root / "state" / "coordinator.db")
            try:
                row = store.create("deposit", "wallet", {"amount": 1000, "token_account": "ata"}, "worker-1")
                store.enqueue(row["id"], "deposit_observed", {"verified": True, "source": "validated-observer", "deposit_txid": "a" * 64})
                worker = Worker(root, store)
                self.assertEqual(worker.process_commands(), 1)
                self.assertEqual(store.get(row["id"])["state"], "observing")
                self.assertEqual(worker.process_commands(), 0)
                command = store.db.execute("SELECT status,attempts FROM commands").fetchone()
                self.assertEqual(tuple(command), ("applied", 1))
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
