#!/usr/bin/env python3
"""Durable BET V1 coordinator and worker runtime.

The coordinator is the single writer for customer workflow state. It can run
in prelaunch mode indefinitely and records every blocked stage. When an
authorized private observer configuration is installed, the observer worker
uses the existing strict Bitcoin/Solana engine and unsigned workflow planners.
This module never invents chain facts and never retries an ambiguous broadcast.
"""
from __future__ import annotations
import argparse, hashlib, json, os, secrets, signal, sqlite3, stat, threading, time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

APP = "BET-V1-coordinator"
SCHEMA = 2
TERMINAL = {"completed", "rejected", "cancelled"}
GRAPH = {
    "registered": {"awaiting_deposit", "awaiting_burn", "rejected", "suspended"},
    "awaiting_deposit": {"observing", "suspended", "rejected"},
    "observing": {"awaiting_approval", "suspended", "ambiguous_chain_state"},
    "awaiting_burn": {"observing", "suspended", "rejected"},
    "awaiting_approval": {"issuing", "payout_prepared", "suspended", "rejected"},
    "issuing": {"awaiting_chain", "issued", "ambiguous_chain_state", "suspended"},
    "awaiting_chain": {"issued", "ambiguous_chain_state", "suspended"},
    "payout_prepared": {"awaiting_signatures", "suspended", "rejected"},
    "awaiting_signatures": {"broadcasting", "suspended", "rejected"},
    "broadcasting": {"awaiting_btc_finality", "ambiguous_chain_state", "suspended"},
    "awaiting_btc_finality": {"awaiting_solana_settlement", "suspended", "ambiguous_chain_state"},
    "awaiting_solana_settlement": {"completed", "ambiguous_chain_state", "suspended"},
    "issued": {"completed", "ambiguous_chain_state", "suspended"},
    "ambiguous_chain_state": {"observing", "suspended", "rejected"},
    "suspended": {"observing", "rejected"},
    "rejected": set(), "cancelled": set(), "completed": set(),
}

def now() -> str:
    return datetime.now(timezone.utc).isoformat()

def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)

def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()

def private_path(path: Path) -> None:
    st = path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
        raise RuntimeError(f"unsafe private path: {path}")

class Store:
    """Transactional SQLite state store shared by coordinator and API processes."""
    def __init__(self, path: Path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists(): path.touch(mode=0o600)
        private_path(path)
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS schema_version(version INTEGER NOT NULL);
        INSERT INTO schema_version(version) SELECT 2 WHERE NOT EXISTS(SELECT 1 FROM schema_version);
        CREATE TABLE IF NOT EXISTS operations(
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL,
          wallet TEXT NOT NULL, destination TEXT, amount INTEGER,
          idempotency_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL,
          chain_txid TEXT, chain_signature TEXT, attempts INTEGER NOT NULL DEFAULT 0,
          next_retry_at TEXT, last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events(
          id INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT, event TEXT NOT NULL,
          detail TEXT NOT NULL, at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS outbox(
          id INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT, topic TEXT NOT NULL,
          body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
          available_at REAL NOT NULL, created_at TEXT NOT NULL, UNIQUE(operation_id,topic)
        );
        CREATE TABLE IF NOT EXISTS challenges(
          challenge TEXT PRIMARY KEY, wallet TEXT NOT NULL, expires_at REAL NOT NULL, used_at TEXT
        );
        CREATE TABLE IF NOT EXISTS sessions(
          token_hash TEXT PRIMARY KEY, wallet TEXT NOT NULL, expires_at REAL NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS health(
          component TEXT PRIMARY KEY, state TEXT NOT NULL, detail TEXT NOT NULL, observed_at TEXT NOT NULL
        );
        """)
        self.db.execute("UPDATE schema_version SET version=2 WHERE version < 2")

    def close(self) -> None: self.db.close()
    def _begin(self): self.db.execute("BEGIN IMMEDIATE")
    def _event(self, operation_id: str | None, event: str, detail: Any) -> None:
        self.db.execute("INSERT INTO events(operation_id,event,detail,at) VALUES(?,?,?,?)", (operation_id, event, canonical(detail), now()))
    def _outbox(self, operation_id: str | None, topic: str, body: Any) -> None:
        self.db.execute("INSERT OR IGNORE INTO outbox(operation_id,topic,body,status,attempts,available_at,created_at) VALUES(?,?,?,'pending',0,?,?)", (operation_id, topic, canonical(body), time.time(), now()))

    def challenge(self, wallet: str, ttl: int = 300) -> dict[str, Any]:
        with self.lock:
            self._begin()
            try:
                value, expiry = secrets.token_hex(32), time.time() + ttl
                self.db.execute("INSERT INTO challenges VALUES(?,?,?,NULL)", (value, wallet, expiry)); self.db.commit()
                return {"challenge": value, "wallet": wallet, "expires_at": expiry}
            except BaseException: self.db.rollback(); raise

    def consume_challenge(self, challenge: str, wallet: str) -> bool:
        with self.lock:
            self._begin()
            try:
                row = self.db.execute("SELECT wallet,expires_at,used_at FROM challenges WHERE challenge=?", (challenge,)).fetchone()
                ok = row is not None and row[0] == wallet and row[1] >= time.time() and row[2] is None
                if ok:
                    cur = self.db.execute("UPDATE challenges SET used_at=? WHERE challenge=? AND used_at IS NULL", (now(), challenge)); ok = cur.rowcount == 1
                self.db.commit(); return ok
            except BaseException: self.db.rollback(); raise

    def create_session(self, wallet: str, ttl: int = 900) -> str:
        token, expiry = secrets.token_urlsafe(32), time.time() + ttl
        with self.lock: self.db.execute("INSERT INTO sessions VALUES(?,?,?,?)", (digest(token), wallet, expiry, now()))
        return token

    def authenticate(self, token: str, wallet: str | None = None) -> str | None:
        if not isinstance(token, str) or len(token) < 40: return None
        with self.lock:
            row = self.db.execute("SELECT wallet,expires_at FROM sessions WHERE token_hash=?", (digest(token),)).fetchone()
            if row is None or row[1] < time.time() or (wallet is not None and row[0] != wallet): return None
            return row[0]

    def create(self, kind: str, wallet: str, payload: dict[str, Any], idem: str) -> dict[str, Any]:
        if kind not in ("deposit", "redeem"): raise ValueError("unsupported operation")
        if not isinstance(idem, str) or not 1 <= len(idem) <= 200: raise ValueError("invalid idempotency key")
        body = canonical(payload)
        with self.lock:
            self._begin()
            try:
                old = self.db.execute("SELECT * FROM operations WHERE idempotency_key=?", (idem,)).fetchone()
                if old is not None:
                    if old["wallet"] != wallet or old["kind"] != kind or old["payload"] != body: raise ValueError("idempotency collision")
                    self.db.commit(); return dict(old)
                ident, ts = secrets.token_hex(16), now(); initial = "awaiting_deposit" if kind == "deposit" else "awaiting_burn"
                self.db.execute("INSERT INTO operations(id,kind,state,wallet,destination,amount,idempotency_key,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)", (ident, kind, "registered", wallet, payload.get("destination"), payload.get("amount"), idem, body, ts, ts))
                self._event(ident, "registered", {"kind": kind, "prelaunch": True}); self._outbox(ident, "workflow.registered", {"operation_id": ident, "kind": kind})
                self.db.execute("UPDATE operations SET state=?,updated_at=? WHERE id=?", (initial, now(), ident)); self._event(ident, "state_changed", {"state": initial}); self.db.commit()
                return dict(self.db.execute("SELECT * FROM operations WHERE id=?", (ident,)).fetchone())
            except BaseException: self.db.rollback(); raise

    def get(self, ident: str, wallet: str | None = None) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM operations WHERE id=?", (ident,)).fetchone()
            if row is None or (wallet is not None and row["wallet"] != wallet): return None
            return dict(row)

    def transition(self, ident: str, state: str, detail: Any = None, expected: str | None = None) -> None:
        with self.lock:
            self._begin()
            try:
                row = self.db.execute("SELECT state FROM operations WHERE id=?", (ident,)).fetchone()
                if row is None: raise ValueError("unknown operation")
                old = row[0]
                if expected is not None and old != expected: raise ValueError("concurrent state transition")
                if state not in GRAPH.get(old, set()): raise ValueError(f"transition {old}->{state} not permitted")
                err = canonical(detail) if state == "ambiguous_chain_state" else None
                cur = self.db.execute("UPDATE operations SET state=?,updated_at=?,last_error=?,attempts=attempts+1 WHERE id=? AND state=?", (state, now(), err, ident, old))
                if cur.rowcount != 1: raise ValueError("concurrent state transition")
                self._event(ident, "state_changed", {"from": old, "to": state, "detail": detail}); self._outbox(ident, "workflow.state_changed", {"from": old, "to": state}); self.db.commit()
            except BaseException: self.db.rollback(); raise

    def health(self, component: str, state: str, detail: Any) -> None:
        with self.lock: self.db.execute("INSERT INTO health VALUES(?,?,?,?) ON CONFLICT(component) DO UPDATE SET state=excluded.state,detail=excluded.detail,observed_at=excluded.observed_at", (component, state, canonical(detail), now()))

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            rows = self.db.execute("SELECT state,COUNT(*) n FROM operations GROUP BY state").fetchall()
            return {"schema": SCHEMA, "service": APP, "timestamp": now(), "mode": "prelaunch", "financial_services_enabled": False, "operations": {r["state"]: r["n"] for r in rows}, "health": [dict(r) for r in self.db.execute("SELECT * FROM health ORDER BY component")], "security": {"minting": False, "bitcoin_broadcast": False, "solana_broadcast": False, "automatic_retries": False}}

class Worker:
    """Durable worker stages. Observer planning is enabled only by private config."""
    def __init__(self, root: Path, store: Store): self.root, self.store, self.config = root, store, Path(os.environ.get("BET_WORKER_CONFIG", str(root / "worker-config.json")))

    def build_observer(self):
        if not self.config.exists(): return {"state": "blocked", "reason": "private observer configuration absent"}
        try:
            private_path(self.config); cfg = json.loads(self.config.read_text()); import sys; sys.path.insert(0, str(Path(__file__).parent))
            from ops.observer import Observer, Settings
            from ops.rpc import RPC
            from settlement_binding import Domain
            d = Domain(**cfg["domain"]); s = Settings(d, cfg["program_bytes"], cfg["upgrade_authority"], cfg["btc_chain"], cfg["epoch"], tuple(bytes.fromhex(x) for x in cfg["retired_vaults"]), cfg.get("confirmations", 6))
            o = Observer(s, RPC(cfg["bitcoin_rpc"], "btc", cfg["bitcoin_cookie"]), RPC(cfg["solana_rpc"], "sol")); o.start(); return o
        except Exception as exc: return {"state": "unavailable", "error": type(exc).__name__}

    def observer_state(self) -> dict[str, Any]:
        value = self.build_observer()
        if isinstance(value, dict): return value
        try:
            report = value.inspect(); return {"state": "incident" if report["action"] == "INCIDENT_REVIEW" else "ok", "observation": report, "observer": value}
        except Exception as exc: return {"state": "unavailable", "error": type(exc).__name__}

    def _attach_plan(self, ident: str, state: str, plan: dict[str, Any], expected: str) -> None:
        with self.store.lock:
            self.store._begin()
            try:
                row = self.store.db.execute("SELECT state,payload FROM operations WHERE id=?", (ident,)).fetchone()
                if row is None or row[0] != expected: raise ValueError("stale operation")
                body = json.loads(row[1]); body["plan"] = plan
                if state not in GRAPH[expected]: raise ValueError("invalid plan transition")
                cur = self.store.db.execute("UPDATE operations SET state=?,payload=?,updated_at=? WHERE id=? AND state=?", (state, canonical(body), now(), ident, expected))
                if cur.rowcount != 1: raise ValueError("concurrent plan transition")
                self.store._event(ident, "plan_attached", {"action": plan.get("action"), "state": state}); self.store._outbox(ident, "workflow.plan_ready", {"operation_id": ident, "action": plan.get("action")}); self.store.db.commit()
            except BaseException: self.store.db.rollback(); raise

    def process_chain_workflows(self, observer) -> None:
        from ops.workflow import discover, request as build_request
        rows = self.store.db.execute("SELECT * FROM operations WHERE state IN ('awaiting_deposit','awaiting_burn','observing') ORDER BY created_at").fetchall()
        requests = []; request_rows = {}
        for row in rows:
            if row["kind"] != "deposit": continue
            payload = json.loads(row["payload"]); built = build_request(observer.d, observer.c, row["wallet"], payload["token_account"], int(payload["amount"]), int(payload.get("vout", 0))); requests.append(built); request_rows[built["request_id"]] = row
            if row["state"] == "awaiting_deposit":
                try: self.store.transition(row["id"], "observing", {"worker": "deposit-processor"}, expected="awaiting_deposit")
                except ValueError: pass
        if requests:
            result = discover(observer, requests)
            for candidate in result["candidates"]:
                row = request_rows.get(candidate["request_id"])
                if row is None: continue
                payload = json.loads(row["payload"]); plan = observer.issue_plan(tuple(candidate["point"]), row["wallet"], payload["token_account"])
                self._attach_plan(row["id"], "awaiting_approval", plan, "observing")
        pending = observer.receipts()
        for row in rows:
            if row["kind"] != "redeem": continue
            if row["state"] == "awaiting_burn":
                try: self.store.transition(row["id"], "observing", {"worker": "redemption-processor"}, expected="awaiting_burn")
                except ValueError: pass
            payload = json.loads(row["payload"])
            destination = bytes.fromhex(payload["destination_script"]) if isinstance(payload.get("destination_script"), str) else None
            matches = [r for r in pending if r.gross == int(payload["amount"]) and (destination is None or r.destination == destination)]
            if len(matches) == 1 and row["state"] == "observing":
                plan = {"action": "burn_observed", "receipt": matches[0].key, "gross": matches[0].gross, "service_fee": matches[0].service_fee}
                self._attach_plan(row["id"], "awaiting_approval", plan, "observing")

    def tick(self) -> None:
        obs = self.observer_state(); self.store.health("reserve-observer", obs["state"], {k: v for k, v in obs.items() if k not in ("observation", "observer")}); self.store.health("chain-observers", obs["state"], {k: v for k, v in obs.items() if k not in ("observation", "observer")})
        self.store.health("deposit-processor", "blocked", {"reason": "chain execution and independent approval gate"})
        self.store.health("redemption-processor", "blocked", {"reason": "threshold signers and broadcast authorization gate"})
        self.store.health("operator-transport", "blocked", {"reason": "independent enrollment not complete"})
        self.store.health("outbox-reconciler", "ok", {"mode": "durable_recording_only"})
        if obs.get("state") == "ok" and obs.get("observer") is not None:
            try: self.process_chain_workflows(obs["observer"])
            except Exception as exc: self.store.health("workflow-planner", "error", {"type": type(exc).__name__})
        else:
            self.store.health("workflow-planner", "blocked", {"reason": "validated observer unavailable"})
        if obs["state"] == "incident":
            with self.store.lock: rows = self.store.db.execute("SELECT id,state FROM operations WHERE state NOT IN ('completed','rejected','cancelled','suspended')").fetchall()
            for row in rows:
                try: self.store.transition(row["id"], "suspended", {"reason": "reserve incident"}, expected=row["state"])
                except ValueError: pass

    def run(self, interval: float = 15.0) -> None:
        self.store.health("coordinator", "ok", {"mode": "prelaunch", "workers": ["reserve-observer", "deposit-processor", "redemption-processor", "operator-transport", "outbox-reconciler"]})
        while not getattr(self, "stop", False):
            try: self.tick()
            except Exception as exc: self.store.health("coordinator", "error", {"type": type(exc).__name__})
            time.sleep(interval)

def main() -> None:
    p = argparse.ArgumentParser(); p.add_argument("--root", type=Path, required=True); p.add_argument("--interval", type=float, default=15.0); a = p.parse_args(); store = Store(a.root / "state" / "coordinator.db"); worker = Worker(a.root, store)
    signal.signal(signal.SIGTERM, lambda *_: setattr(worker, "stop", True)); signal.signal(signal.SIGINT, lambda *_: setattr(worker, "stop", True))
    try: worker.run(a.interval)
    finally: store.close()

if __name__ == "__main__": main()
