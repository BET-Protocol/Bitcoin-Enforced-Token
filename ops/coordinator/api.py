#!/usr/bin/env python3
"""Loopback-only wallet-authenticated BET API.

Financial endpoints remain disabled unless an explicit private release gate is
installed. Public status contains aggregates only; request details require a
short-lived wallet session and ownership match.
"""
from __future__ import annotations
import argparse, base64, json, os, re, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from coordinator import Store

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

def b58(s: str) -> bytes:
    if not isinstance(s, str) or not s or any(c not in ALPHABET for c in s): raise ValueError("invalid base58")
    n = 0
    for c in s: n = n * 58 + ALPHABET.index(c)
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\0" * (len(s) - len(s.lstrip("1"))) + raw

def verify_wallet(wallet: str, challenge: str, signature: str) -> bool:
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        key = b58(wallet); sig = bytes.fromhex(signature) if re.fullmatch(r"[0-9a-fA-F]{128}", signature or "") else base64.b64decode(signature, validate=True)
        if len(key) != 32 or len(sig) != 64: return False
        Ed25519PublicKey.from_public_bytes(key).verify(sig, ("BET-V1/auth/" + challenge).encode()); return True
    except Exception: return False

class Handler(BaseHTTPRequestHandler):
    server_version = "BET-V1-prelaunch"
    hits = {}
    def rate_limit(self):
        stamp = time.time(); key = self.client_address[0]; recent = [x for x in self.hits.get(key, []) if x > stamp - 60]
        if len(recent) >= 60: raise ValueError("rate limit")
        recent.append(stamp); self.hits[key] = recent
    def send_json(self, status, value):
        raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode(); self.send_response(status); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(raw)
    def body(self):
        n = int(self.headers.get("Content-Length", "-1"));
        if n < 0 or n > 64 * 1024: raise ValueError("request too large")
        return json.loads(self.rfile.read(n))
    def session_wallet(self):
        value = self.headers.get("Authorization", "")
        if not value.startswith("Bearer "): return None
        return self.server.store.authenticate(value[7:])
    def do_GET(self):
        if self.path == "/healthz": self.send_json(200, {"ok": True, "mode": "prelaunch"}); return
        if self.path == "/v1/status": self.send_json(200, self.server.store.snapshot()); return
        m = re.fullmatch(r"/v1/requests/([0-9a-f]{32})", self.path)
        if m:
            wallet = self.session_wallet(); row = self.server.store.get(m.group(1), wallet) if wallet else None
            self.send_json(200 if row else 404, row or {"error": "not_found"}); return
        self.send_json(404, {"error": "not_found"})
    def do_POST(self):
        try:
            self.rate_limit()
            if self.path == "/v1/auth/challenge":
                x = self.body(); wallet = x.get("wallet");
                if not isinstance(wallet, str) or len(b58(wallet)) != 32: raise ValueError("invalid wallet")
                self.send_json(200, self.server.store.challenge(wallet)); return
            if self.path == "/v1/auth/verify":
                x = self.body(); wallet, challenge, signature = x.get("wallet"), x.get("challenge"), x.get("signature")
                if not all(isinstance(v, str) for v in (wallet, challenge, signature)) or not verify_wallet(wallet, challenge, signature): self.send_json(401, {"error": "authentication_failed"}); return
                if not self.server.store.consume_challenge(challenge, wallet): self.send_json(401, {"error": "challenge_expired_or_replayed"}); return
                self.send_json(200, {"authenticated": True, "token": self.server.store.create_session(wallet), "expires_in": 900}); return
            if self.path in ("/v1/deposits", "/v1/redemptions"):
                wallet = self.session_wallet()
                if not wallet: self.send_json(401, {"error": "authentication_required"}); return
                if os.environ.get("BET_FINANCIAL_API_ENABLED") != "1":
                    self.send_json(503, {"error": "service_disabled", "mode": "prelaunch", "message": "No deposits, burns, minting, payouts or broadcasts are accepted before release authorization."}); return
                x = self.body(); amount = x.get("amount"); idem = self.headers.get("Idempotency-Key")
                if type(amount) is not int or amount <= 0 or not isinstance(idem, str): raise ValueError("amount and idempotency key required")
                if self.path == "/v1/deposits":
                    if not isinstance(x.get("token_account"), str) or not isinstance(x.get("mint"), str) or not isinstance(x.get("epoch"), int): raise ValueError("token_account, official mint and custody epoch required")
                else:
                    script = x.get("destination_script")
                    if not isinstance(script, str) or not re.fullmatch(r"00(?:14[0-9a-fA-F]{40}|20[0-9a-fA-F]{64})", script): raise ValueError("destination_script required")
                    required = ("mint", "receipt_pda", "nonce", "epoch", "burn_txid")
                    if any(not isinstance(x.get(k), (str, int)) for k in required): raise ValueError("exact receipt, nonce, epoch and finalized burn identity required")
                    if not re.fullmatch(r"[0-9a-fA-F]{64}", str(x["burn_txid"])) or not re.fullmatch(r"[0-9a-fA-F]{64}", str(x["nonce"])): raise ValueError("invalid finalized transaction identity")
                    if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,64}", str(x["receipt_pda"])): raise ValueError("invalid receipt PDA")
                row = self.server.store.create("deposit" if self.path.endswith("deposits") else "redeem", wallet, x, idem)
                self.send_json(202, {"request_id": row["id"], "state": row["state"]}); return
            self.send_json(404, {"error": "not_found"})
        except Exception as exc: self.send_json(400, {"error": "invalid_request", "type": type(exc).__name__})
    def log_message(self, *_): pass

def main():
    p = argparse.ArgumentParser(); p.add_argument("--root", type=Path, required=True); p.add_argument("--host", default="127.0.0.1"); p.add_argument("--port", type=int, default=8787); a = p.parse_args(); store = Store(a.root / "state" / "coordinator.db"); http = ThreadingHTTPServer((a.host, a.port), Handler); http.store = store
    try: http.serve_forever()
    except KeyboardInterrupt: pass
    finally: http.server_close(); store.close()

if __name__ == "__main__": main()
