import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "ops" / "coordinator"))
from coordinator import Store  # noqa: E402


class CoordinatorStoreTest(unittest.TestCase):
    def test_idempotency_and_audit_state(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "state" / "coordinator.db")
            try:
                payload = {"amount": 1000, "destination": "bc1qexample"}
                first = store.create("redeem", "wallet", payload, "request-1")
                second = store.create("redeem", "wallet", payload, "request-1")
                self.assertEqual(first["id"], second["id"])
                self.assertEqual(first["state"], "registered")
                store.transition(first["id"], "awaiting_approval")
                self.assertEqual(store.get(first["id"])["state"], "awaiting_approval")
                events = store.db.execute(
                    "SELECT event FROM events WHERE operation_id=? ORDER BY id",
                    (first["id"],),
                ).fetchall()
                self.assertEqual([row[0] for row in events], ["registered", "state_changed"])
                self.assertFalse(store.snapshot()["financial_services_enabled"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
