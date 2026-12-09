"""Disposable coordinator acceptance; no chain RPC, keys or funds are used."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "ops" / "coordinator"))
from coordinator import Store  # noqa: E402


class DurableWorkflowAcceptance(unittest.TestCase):
    def test_issue_and_redemption_recovery_paths(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "state" / "coordinator.db")
            try:
                issue = store.create("deposit", "disposable-recipient", {"amount": 100000, "token_account": "disposable-ata"}, "issue-1")
                evidence = {"verified": True, "source": "disposable-acceptance"}
                for state in ("observing", "awaiting_approval", "issuing", "awaiting_chain", "issued", "completed"):
                    store.transition(issue["id"], state, evidence, expected=store.get(issue["id"])["state"])
                redeem = store.create("redeem", "disposable-recipient", {"amount": 30000, "destination_script": "0014" + "11" * 20}, "redeem-1")
                for state in ("observing", "awaiting_approval", "payout_prepared", "awaiting_signatures", "broadcasting", "awaiting_btc_finality", "awaiting_solana_settlement", "completed"):
                    store.transition(redeem["id"], state, evidence, expected=store.get(redeem["id"])["state"])
                self.assertEqual(store.get(issue["id"])["state"], "completed")
                self.assertEqual(store.get(redeem["id"])["state"], "completed")
                self.assertGreaterEqual(store.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 16)
                self.assertGreaterEqual(store.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0], 2)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
