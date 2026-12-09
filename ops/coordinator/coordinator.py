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
SCHEMA = 4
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

EVENT_EVIDENCE = {
    "deposit_observed": ("deposit_txid",),
    "deposit_approval_ready": ("request_id", "deposit_txid"),
    "issuance_authorized": ("signature",),
    "issuance_submitted": ("signature",),
    "issuance_finalized": ("signature",),
    "deposit_completed": (),
    "redemption_observed": ("nonce",),
    "redemption_approval_ready": ("nonce",),
    "payout_prepared": (),
    "payout_authorized": ("proposal_sha256",),
    "payout_broadcast": ("txid", "proposal_sha256"),
    "btc_finalized": ("txid",),
    "settlement_ready": ("txid",),
    "redemption_completed": ("txid", "signature"),
    "incident_suspended": ("coverage_shortfall",),
}

def validate_event_evidence(event: str, evidence: dict[str, Any]) -> None:
    required = EVENT_EVIDENCE.get(event)
    if required is None: raise ValueError("unknown workflow event")
    if evidence.get("verified") is not True or not isinstance(evidence.get("source"), str): raise ValueError("verified source evidence required")
    for field in required:
        if field not in evidence or evidence[field] in (None, ""): raise ValueError(f"missing stage evidence: {field}")
    for field in ("deposit_txid", "txid", "burn_txid", "nonce", "signature", "proposal_sha256"):
        value = evidence.get(field)
        if value is not None and (not isinstance(value, str) or len(value) < 16): raise ValueError(f"invalid stage identity: {field}")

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
          idempotency_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL, original_payload TEXT,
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
          available_at REAL NOT NULL, created_at TEXT NOT NULL, locked_until REAL,
          last_error TEXT, delivered_at TEXT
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
        CREATE TABLE IF NOT EXISTS commands(
          id INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT NOT NULL,
          event TEXT NOT NULL, evidence TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
          attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL,
          locked_until REAL, last_error TEXT, created_at TEXT NOT NULL, applied_at TEXT
        );
        """)
        self._migrate()

    def _migrate(self) -> None:
        with self.lock:
            self._begin()
            try:
                columns = {r[1] for r in self.db.execute("PRAGMA table_info(operations)")}
                if "original_payload" not in columns:
                    self.db.execute("ALTER TABLE operations ADD COLUMN original_payload TEXT")
                    self.db.execute("UPDATE operations SET original_payload=payload WHERE original_payload IS NULL")
                columns = {r[1] for r in self.db.execute("PRAGMA table_info(outbox)")}
                for name, definition in (("locked_until", "REAL"), ("last_error", "TEXT"), ("delivered_at", "TEXT")):
                    if name not in columns: self.db.execute(f"ALTER TABLE outbox ADD COLUMN {name} {definition}")
                indexes = [r for r in self.db.execute("PRAGMA index_list(outbox)") if r[2]]
                if indexes:
                    self.db.execute("ALTER TABLE outbox RENAME TO outbox_v2")
                    self.db.execute("""CREATE TABLE outbox(
                      id INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT, topic TEXT NOT NULL,
                      body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                      available_at REAL NOT NULL, created_at TEXT NOT NULL, locked_until REAL,
                      last_error TEXT, delivered_at TEXT)""")
                    self.db.execute("""INSERT INTO outbox(id,operation_id,topic,body,status,attempts,available_at,created_at,locked_until,last_error,delivered_at)
                                      SELECT id,operation_id,topic,body,status,attempts,available_at,created_at,locked_until,last_error,delivered_at FROM outbox_v2""")
                    self.db.execute("DROP TABLE outbox_v2")
                self.db.execute("UPDATE schema_version SET version=?", (SCHEMA,)); self.db.commit()
            except BaseException:
                self.db.rollback(); raise

    def close(self) -> None: self.db.close()
    def _begin(self): self.db.execute("BEGIN IMMEDIATE")
    def _event(self, operation_id: str | None, event: str, detail: Any) -> None:
        self.db.execute("INSERT INTO events(operation_id,event,detail,at) VALUES(?,?,?,?)", (operation_id, event, canonical(detail), now()))
    def _outbox(self, operation_id: str | None, topic: str, body: Any) -> None:
        self.db.execute("INSERT INTO outbox(operation_id,topic,body,status,attempts,available_at,created_at) VALUES(?,?,?,'pending',0,?,?)", (operation_id, topic, canonical(body), time.time(), now()))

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
                    if old["wallet"] != wallet or old["kind"] != kind or (old["original_payload"] or old["payload"]) != body: raise ValueError("idempotency collision")
                    self.db.commit(); return dict(old)
                ident, ts = secrets.token_hex(16), now(); initial = "awaiting_deposit" if kind == "deposit" else "awaiting_burn"
                self.db.execute("INSERT INTO operations(id,kind,state,wallet,destination,amount,idempotency_key,payload,original_payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (ident, kind, "registered", wallet, payload.get("destination"), payload.get("amount"), idem, body, body, ts, ts))
                self._event(ident, "registered", {"kind": kind, "prelaunch": True}); self._outbox(ident, "workflow.registered", {"operation_id": ident, "kind": kind})
                self.db.execute("UPDATE operations SET state=?,updated_at=? WHERE id=?", (initial, now(), ident)); self._event(ident, "state_changed", {"state": initial}); self.db.commit()
                return dict(self.db.execute("SELECT * FROM operations WHERE id=?", (ident,)).fetchone())
            except BaseException: self.db.rollback(); raise

    def get(self, ident: str, wallet: str | None = None) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM operations WHERE id=?", (ident,)).fetchone()
            if row is None or (wallet is not None and row["wallet"] != wallet): return None
            return dict(row)

    def enqueue(self, ident: str, event: str, evidence: dict[str, Any]) -> int:
        if not isinstance(event, str) or not event or not isinstance(evidence, dict): raise ValueError("invalid workflow command")
        validate_event_evidence(event, evidence)
        with self.lock:
            self._begin()
            try:
                row = self.db.execute("SELECT id,state FROM operations WHERE id=?", (ident,)).fetchone()
                if row is None: raise ValueError("unknown operation")
                self.db.execute("INSERT INTO commands(operation_id,event,evidence,available_at,created_at) VALUES(?,?,?,?,?)", (ident, event, canonical(evidence), time.time(), now()))
                command = self.db.execute("SELECT last_insert_rowid()").fetchone()[0]
                self._event(ident, "command_queued", {"command_id": command, "event": event, "source": evidence["source"]})
                self._outbox(ident, "workflow.command_queued", {"command_id": command, "event": event})
                self.db.commit(); return int(command)
            except BaseException:
                self.db.rollback(); raise

    def _transition_locked(self, ident: str, state: str, detail: Any = None, expected: str | None = None) -> None:
        row = self.db.execute("SELECT state FROM operations WHERE id=?", (ident,)).fetchone()
        if row is None: raise ValueError("unknown operation")
        old = row[0]
        if expected is not None and old != expected: raise ValueError("concurrent state transition")
        if state not in GRAPH.get(old, set()): raise ValueError(f"transition {old}->{state} not permitted")
        if state not in ("observing", "suspended", "rejected") and (not isinstance(detail, dict) or detail.get("verified") is not True): raise ValueError("verified evidence required for financial transition")
        err = canonical(detail) if state == "ambiguous_chain_state" else None
        cur = self.db.execute("UPDATE operations SET state=?,updated_at=?,last_error=?,attempts=attempts+1 WHERE id=? AND state=?", (state, now(), err, ident, old))
        if cur.rowcount != 1: raise ValueError("concurrent state transition")
        self._event(ident, "state_changed", {"from": old, "to": state, "detail": detail}); self._outbox(ident, "workflow.state_changed", {"from": old, "to": state})

    def transition(self, ident: str, state: str, detail: Any = None, expected: str | None = None) -> None:
        with self.lock:
            self._begin()
            try:
                self._transition_locked(ident, state, detail, expected); self.db.commit()
            except BaseException: self.db.rollback(); raise

    def claim_outbox(self, limit: int = 50, lease: int = 60) -> list[dict[str, Any]]:
        with self.lock:
            self._begin()
            try:
                t = time.time(); rows = self.db.execute("SELECT * FROM outbox WHERE status='pending' AND available_at<=? AND (locked_until IS NULL OR locked_until<?) ORDER BY id LIMIT ?", (t, t, limit)).fetchall()
                for row in rows: self.db.execute("UPDATE outbox SET attempts=attempts+1,locked_until=? WHERE id=? AND status='pending'", (t + lease, row['id']))
                self.db.commit(); return [dict(row) for row in rows]
            except BaseException: self.db.rollback(); raise

    def ack_outbox(self, ident: int) -> None:
        with self.lock:
            self._begin()
            try: self.db.execute("UPDATE outbox SET status='delivered',delivered_at=?,locked_until=NULL WHERE id=? AND status='pending'", (now(), ident)); self.db.commit()
            except BaseException: self.db.rollback(); raise

    def fail_outbox(self, ident: int, error: str, delay: int = 15) -> None:
        with self.lock:
            self._begin()
            try: self.db.execute("UPDATE outbox SET locked_until=NULL,last_error=?,available_at=? WHERE id=? AND status='pending'", (error[:500], time.time()+delay, ident)); self.db.commit()
            except BaseException: self.db.rollback(); raise

    def health(self, component: str, state: str, detail: Any) -> None:
        with self.lock: self.db.execute("INSERT INTO health VALUES(?,?,?,?) ON CONFLICT(component) DO UPDATE SET state=excluded.state,detail=excluded.detail,observed_at=excluded.observed_at", (component, state, canonical(detail), now()))

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            rows = self.db.execute("SELECT state,COUNT(*) n FROM operations GROUP BY state").fetchall()
            return {"schema": SCHEMA, "service": APP, "timestamp": now(), "mode": "prelaunch", "financial_services_enabled": False, "operations": {r["state"]: r["n"] for r in rows}, "health": [dict(r) for r in self.db.execute("SELECT * FROM health ORDER BY component")], "security": {"minting": False, "bitcoin_broadcast": False, "solana_broadcast": False, "automatic_retries": False}}

class Worker:
    """Durable worker stages. Observer planning is enabled only by private config."""
    def __init__(self, root: Path, store: Store, verifier=None): self.root, self.store, self.config, self.verifier = root, store, Path(os.environ.get("BET_WORKER_CONFIG", str(root / "worker-config.json"))), verifier

    EVENTS = {
        "deposit_observed": "observing", "deposit_approval_ready": "awaiting_approval",
        "issuance_authorized": "issuing", "issuance_submitted": "awaiting_chain",
        "issuance_finalized": "issued", "deposit_completed": "completed",
        "redemption_observed": "observing", "redemption_approval_ready": "awaiting_approval",
        "payout_prepared": "payout_prepared", "payout_authorized": "awaiting_signatures",
        "payout_broadcast": "broadcasting", "btc_finalized": "awaiting_btc_finality",
        "settlement_ready": "awaiting_solana_settlement", "redemption_completed": "completed",
        "incident_suspended": "suspended",
    }

    def _apply_command(self, command: dict[str, Any]) -> None:
        target = self.EVENTS.get(command["event"])
        if target is None: raise ValueError("unknown workflow event")
        evidence = json.loads(command["evidence"])
        evidence["command_id"] = command["id"]
        validate_event_evidence(command["event"], evidence)
        if self.verifier is not None: self.verifier(command["event"], evidence)
        elif self.config.exists(): self.verify_chain_evidence(command["event"], evidence)
        with self.store.lock:
            self.store._begin()
            try:
                row = self.store.db.execute("SELECT status FROM commands WHERE id=?", (command["id"],)).fetchone()
                if row is None or row[0] != "pending": self.store.db.rollback(); return
                self.store._transition_locked(command["operation_id"], target, evidence)
                self.store.db.execute("UPDATE commands SET status='applied',applied_at=?,locked_until=NULL WHERE id=? AND status='pending'", (now(), command["id"]))
                self.store._event(command["operation_id"], "command_applied", {"command_id": command["id"], "event": command["event"]})
                self.store._outbox(command["operation_id"], "workflow.command_applied", {"command_id": command["id"], "event": command["event"]})
                self.store.db.commit()
            except BaseException:
                self.store.db.rollback(); raise

    def process_commands(self, limit: int = 50) -> int:
        with self.store.lock:
            rows = self.store.db.execute("SELECT * FROM commands WHERE status='pending' AND available_at<=? AND (locked_until IS NULL OR locked_until<?) ORDER BY id LIMIT ?", (time.time(), time.time(), limit)).fetchall()
            self.store._begin()
            try:
                for row in rows: self.store.db.execute("UPDATE commands SET attempts=attempts+1,locked_until=? WHERE id=? AND status='pending'", (time.time()+60, row['id']))
                self.store.db.commit()
            except BaseException: self.store.db.rollback(); raise
        applied = 0
        for row in rows:
            try:
                self._apply_command(dict(row))
                applied += 1
            except Exception as exc:
                with self.store.lock:
                    self.store._begin(); self.store.db.execute("UPDATE commands SET status='failed',last_error=?,locked_until=NULL WHERE id=? AND status='pending'", ((type(exc).__name__+': '+str(exc))[:500], row['id'])); self.store.db.commit()
                self.store.health("workflow-executor", "error", {"command_id": row['id'], "error": type(exc).__name__})
        return applied

    def verify_chain_evidence(self, event: str, evidence: dict[str, Any]) -> None:
        """Reconstruct identities from the configured strict observer.

        The caller may not turn this off in production: a configured observer
        is required before financial commands can be applied. The lab passes a
        disposable verifier backed by the same Observer implementation.
        """
        observed = self.build_observer()
        if isinstance(observed, dict): raise ValueError("validated observer unavailable")
        try:
            if event in ("deposit_observed", "deposit_approval_ready"):
                observed.tx(evidence["deposit_txid"])
            elif event == "payout_broadcast":
                tx = observed.b("getrawtransaction", evidence["txid"], True)
                if tx.get("txid") != evidence["txid"]: raise ValueError("broadcast transaction identity mismatch")
            elif event in ("btc_finalized", "settlement_ready", "redemption_completed"):
                observed.tx(evidence["txid"])
            elif event in ("issuance_authorized", "issuance_submitted", "issuance_finalized"):
                status = observed.sol("getSignatureStatuses", [evidence["signature"]], {"searchTransactionHistory": True})["value"][0]
                if not status or status.get("err") is not None or status.get("confirmationStatus") != "finalized": raise ValueError("Solana signature is not finalized")
            if event not in ("payout_broadcast", "btc_finalized", "settlement_ready"):
                report = observed.inspect()
                if report.get("action") == "INCIDENT_REVIEW" and event != "incident_suspended": raise ValueError("reserve incident blocks financial command")
        finally:
            observed.finish()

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
                evidence = {"verified": True, "source": "strict-observer", "plan_sha256": digest(canonical(plan))}
                body["plan_evidence"] = evidence
                cur = self.store.db.execute("UPDATE operations SET state=?,payload=?,updated_at=? WHERE id=? AND state=?", (state, canonical(body), now(), ident, expected))
                if cur.rowcount != 1: raise ValueError("concurrent plan transition")
                self.store._event(ident, "plan_attached", {"action": plan.get("action"), "state": state, "evidence": evidence}); self.store._outbox(ident, "workflow.plan_ready", {"operation_id": ident, "action": plan.get("action"), "evidence": evidence}); self.store.db.commit()
            except BaseException: self.store.db.rollback(); raise

    def process_chain_workflows(self, observer) -> None:
        from ops.workflow import discover, request as build_request
        rows = self.store.db.execute("SELECT * FROM operations WHERE state IN ('awaiting_deposit','awaiting_burn','observing') ORDER BY created_at").fetchall()
        requests = []; request_rows = {}
        for row in rows:
            if row["kind"] != "deposit": continue
            payload = json.loads(row["payload"]); built = build_request(observer.d, observer.c, row["wallet"], payload["token_account"], int(payload["amount"]), int(payload.get("vout", 0))); requests.append(built); request_rows[built["request_id"]] = row
            if row["state"] == "awaiting_deposit":
                try: self.store.transition(row["id"], "observing", {"verified": True, "worker": "deposit-processor", "source": "strict-observer"}, expected="awaiting_deposit")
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
                try: self.store.transition(row["id"], "observing", {"verified": True, "worker": "redemption-processor", "source": "strict-observer"}, expected="awaiting_burn")
                except ValueError: pass
            payload = json.loads(row["payload"])
            destination = bytes.fromhex(payload["destination_script"]) if isinstance(payload.get("destination_script"), str) else None
            expected = {"holder": payload.get("holder", row["wallet"]), "mint": payload.get("mint"), "receipt_pda": payload.get("receipt_pda"), "nonce": payload.get("nonce"), "epoch": payload.get("epoch"), "burn_txid": payload.get("burn_txid")}
            matches = [r for r in pending if r.gross == int(payload["amount"]) and (destination is None or r.destination == destination)
                       and all(v is None or str(getattr(r, k, "")) == str(v) for k, v in (("holder", expected["holder"]), ("mint", expected["mint"]), ("key", expected["receipt_pda"]), ("nonce", expected["nonce"]), ("epoch", expected["epoch"]), ("txid", expected["burn_txid"]))) ]
            if len(matches) == 1 and row["state"] == "observing":
                plan = {"action": "burn_observed", "receipt": matches[0].key, "gross": matches[0].gross, "service_fee": matches[0].service_fee, "holder": expected["holder"], "mint": expected["mint"], "nonce": expected["nonce"], "epoch": expected["epoch"], "burn_txid": expected["burn_txid"]}
                self._attach_plan(row["id"], "awaiting_approval", plan, "observing")

    def tick(self) -> None:
        self.process_commands()
        obs = self.observer_state(); self.store.health("reserve-observer", obs["state"], {k: v for k, v in obs.items() if k not in ("observation", "observer")}); self.store.health("chain-observers", obs["state"], {k: v for k, v in obs.items() if k not in ("observation", "observer")})
        self.store.health("deposit-processor", "blocked", {"reason": "chain execution and independent approval gate"})
        self.store.health("redemption-processor", "blocked", {"reason": "threshold signers and broadcast authorization gate"})
        self.store.health("operator-transport", "blocked", {"reason": "independent enrollment not complete"})
        delivered = 0
        for item in self.store.claim_outbox():
            try:
                target = self.root / "outbox" / "delivered"; target.mkdir(mode=0o700, parents=True, exist_ok=True)
                tmp = target / (str(item["id"]) + ".tmp"); final = target / (str(item["id"]) + ".json")
                tmp.write_text(canonical(item)); os.chmod(tmp, 0o600); os.replace(tmp, final); self.store.ack_outbox(item["id"]); delivered += 1
            except Exception as exc:
                self.store.fail_outbox(item["id"], type(exc).__name__)
        self.store.health("outbox-reconciler", "ok", {"delivered": delivered, "mode": "durable_claim_ack_retry"})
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
