#!/usr/bin/env python3
"""Durable BET V1 coordinator.

This process is deliberately safe-by-default.  It owns request state, retries,
audit events and public status, but it never signs, mints, burns, broadcasts,
or treats an ambiguous chain observation as success.  Chain-specific workers
may be attached after independent custody and release authorization exist.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import sqlite3
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

APP = "BET-V1-coordinator"
SCHEMA = 1
TERMINAL = {"completed", "rejected", "cancelled"}
SAFE_STATES = {
    "registered", "awaiting_deposit", "observing", "awaiting_approval",
    "awaiting_chain", "ambiguous_chain_state", "suspended", *TERMINAL,
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False)


def private_path(path: Path) -> None:
    st = path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
        raise RuntimeError(f"unsafe private path: {path}")


class Store:
    """Single-writer durable store.  SQLite WAL + FULL sync protects restart state."""

    def __init__(self, path: Path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            path.touch(mode=0o600)
        private_path(path)
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None,
                                  check_same_thread=False)
        self.lock = threading.RLock()
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
        INSERT INTO schema_version(version) SELECT 1 WHERE NOT EXISTS
          (SELECT 1 FROM schema_version);
        CREATE TABLE IF NOT EXISTS operations (
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL,
          wallet TEXT NOT NULL, destination TEXT, amount INTEGER,
          idempotency_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL,
          chain_txid TEXT, chain_signature TEXT, attempts INTEGER NOT NULL DEFAULT 0,
          next_retry_at TEXT, last_error TEXT, created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT,
          event TEXT NOT NULL, detail TEXT NOT NULL, at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS challenges (
          challenge TEXT PRIMARY KEY, wallet TEXT NOT NULL, expires_at REAL NOT NULL,
          used_at TEXT
        );
        CREATE TABLE IF NOT EXISTS health (
          component TEXT PRIMARY KEY, state TEXT NOT NULL, detail TEXT NOT NULL,
          observed_at TEXT NOT NULL
        );
        """)

    def close(self) -> None:
        self.db.close()

    def event(self, operation_id: str | None, event: str, detail: Any) -> None:
        with self.lock:
            self.db.execute("INSERT INTO events(operation_id,event,detail,at) VALUES(?,?,?,?)",
                            (operation_id, event, canonical(detail), now()))

    def challenge(self, wallet: str, ttl: int = 300) -> dict[str, Any]:
        with self.lock:
            value = secrets.token_hex(32)
            expiry = time.time() + ttl
            self.db.execute("INSERT INTO challenges VALUES(?,?,?,NULL)",
                            (value, wallet, expiry))
            return {"challenge": value, "wallet": wallet, "expires_at": expiry}

    def use_challenge(self, challenge: str, wallet: str) -> bool:
        with self.lock:
            row = self.db.execute("SELECT wallet,expires_at,used_at FROM challenges WHERE challenge=?",
                                  (challenge,)).fetchone()
            if row is None or row[0] != wallet or row[1] < time.time() or row[2] is not None:
                return False
            self.db.execute("UPDATE challenges SET used_at=? WHERE challenge=? AND used_at IS NULL",
                            (now(), challenge))
            return True

    def create(self, kind: str, wallet: str, payload: dict[str, Any], idem: str) -> dict[str, Any]:
        if kind not in ("deposit", "redeem"):
            raise ValueError("unsupported operation")
        if not idem or len(idem) > 200:
            raise ValueError("invalid idempotency key")
        row = self.db.execute("SELECT * FROM operations WHERE idempotency_key=?", (idem,)).fetchone()
        if row is not None:
            if row["wallet"] != wallet or row["kind"] != kind or row["payload"] != canonical(payload):
                raise ValueError("idempotency key collision")
            return dict(row)
        ident = secrets.token_hex(16)
        ts = now()
        self.db.execute("INSERT INTO operations(id,kind,state,wallet,destination,amount,idempotency_key,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (ident, kind, "registered", wallet, payload.get("destination"),
                         payload.get("amount"), idem, canonical(payload), ts, ts))
        self.event(ident, "registered", {"kind": kind, "prelaunch": True})
        return dict(self.db.execute("SELECT * FROM operations WHERE id=?", (ident,)).fetchone())

    def get(self, ident: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM operations WHERE id=?", (ident,)).fetchone()
            return dict(row) if row else None

    def transition(self, ident: str, state: str, detail: Any = None) -> None:
        if state not in SAFE_STATES:
            raise ValueError("invalid operation state")
        row = self.get(ident)
        if row is None:
            raise ValueError("unknown operation")
        if row["state"] in TERMINAL and row["state"] != state:
            raise ValueError("terminal operation cannot transition")
        self.db.execute("UPDATE operations SET state=?,updated_at=?,last_error=? WHERE id=?",
                        (state, now(), canonical(detail) if state == "ambiguous_chain_state" else None, ident))
        self.event(ident, "state_changed", {"state": state, "detail": detail})

    def health(self, component: str, state: str, detail: Any) -> None:
        with self.lock:
            self.db.execute("INSERT INTO health VALUES(?,?,?,?) ON CONFLICT(component) DO UPDATE SET state=excluded.state, detail=excluded.detail, observed_at=excluded.observed_at",
                            (component, state, canonical(detail), now()))

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            ops = self.db.execute("SELECT state,COUNT(*) n FROM operations GROUP BY state").fetchall()
            return {
                "schema": SCHEMA, "service": APP, "timestamp": now(),
                "mode": "prelaunch", "financial_services_enabled": False,
                "operations": {r["state"]: r["n"] for r in ops},
                "health": [dict(r) for r in self.db.execute("SELECT * FROM health ORDER BY component")],
                "security": {"minting": False, "bitcoin_broadcast": False,
                              "solana_broadcast": False, "automatic_retries": False},
            }


class Coordinator:
    def __init__(self, root: Path, interval: float = 15.0):
        self.root, self.interval = root, interval
        self.store = Store(root / "state" / "coordinator.db")
        self.status_path = root / "reports" / "coordinator-status.json"
        self.stop = False

    def tick(self) -> None:
        self.store.health("coordinator", "ok", {"mode": "prelaunch", "workers": []})
        self.store.health("chain-observers", "disabled", {"reason": "production network configuration not authorized"})
        self.store.health("operators", "blocked", {"reason": "three independently controlled enrollments required"})
        self.store.health("custody", "blocked", {"reason": "external custody and security review required"})
        self.status_path.parent.mkdir(mode=0o700, exist_ok=True)
        tmp = self.status_path.with_name("." + self.status_path.name + ".tmp")
        tmp.write_text(canonical(self.store.snapshot()) + "\n")
        os.chmod(tmp, 0o640)
        os.replace(tmp, self.status_path)

    def run(self) -> None:
        self.store.event(None, "started", {"mode": "prelaunch"})
        while not self.stop:
            try:
                self.tick()
            except Exception as exc:
                self.store.health("coordinator", "error", {"type": type(exc).__name__})
            time.sleep(self.interval)
        self.store.event(None, "stopped", {})
        self.store.close()


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--interval", type=float, default=15.0)
    args = p.parse_args()
    c = Coordinator(args.root, args.interval)
    signal.signal(signal.SIGTERM, lambda *_: setattr(c, "stop", True))
    signal.signal(signal.SIGINT, lambda *_: setattr(c, "stop", True))
    c.run()


if __name__ == "__main__":
    main()
