#!/usr/bin/env python3
"""Independent operator message daemon.

This daemon is deployable on an operator-owned host. It authenticates pinned
PQC envelopes, durably records replay state and writes private review payloads.
It never signs a blockchain transaction automatically; a separate local signer
must validate the proposal against its own Observer and produce an explicit
approval result before the coordinator can progress.
"""
from __future__ import annotations
import argparse, json, os, re, signal, time
from pathlib import Path
from production import private_dir, read_private, load_json
from transport import peer, peerfiles, ctx
from ops.inbox import Inbox
from ops.pqc import canonical, MAX
from audit import require

CONTEXT = re.compile(r"^BET-V1/([0-9a-f]{64})/(issue|settle|pause|payout|reply|coordination)/([0-9a-f]{64})/([a-z0-9]+)/(operator[123])$")

class Daemon:
    def __init__(self, root: Path, peer_file: Path, interval: float):
        self.root, self.peer_file, self.interval, self.stop = private_dir(root), peer_file, interval, False
        self.me, self.remote = peer(root, peer_file); self.kem, self.sig = peerfiles(root, self.remote)
        self.incoming = private_dir(root / "messages" / "incoming")
        self.review = private_dir(root / "messages" / "review")
        self.archive = private_dir(root / "messages" / "archive")
        self.inbox = Inbox(root / "messages" / "inbox.db")

    def close(self): self.inbox.close()

    def once(self):
        count = 0
        for path in sorted(self.incoming.glob("*.json")):
            try:
                e = load_json(path, 3 * MAX); h = e.get("header", {}); m = CONTEXT.fullmatch(h.get("context", ""))
                require(m is not None and m.group(1) == self.me["challenge"]["challenge"] and m.group(4) == self.remote["role"] and m.group(5) == self.me["role"], "wrong operator context")
                context = ctx(self.me, self.remote, m.group(2), m.group(3), True)
                mid, status = self.inbox.receive(e, context, self.root / "keys" / "kem", self.sig)
                if status == "STORED":
                    plain = self.inbox.read(mid, context, self.root / "keys" / "kem", self.sig)
                    out = self.review / (mid + ".payload")
                    if out.exists(): require(read_private(out) == plain, "review payload changed")
                    else:
                        fd = os.open(out, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                        with os.fdopen(fd, "wb") as f: f.write(plain); f.flush(); os.fsync(f.fileno())
                os.replace(path, self.archive / path.name); count += 1
            except Exception:
                # Leave malformed/untrusted files for incident inspection; do
                # not delete or acknowledge them.
                continue
        return count

    def run(self):
        while not self.stop:
            self.once(); time.sleep(self.interval)

def main():
    p = argparse.ArgumentParser(); p.add_argument("--root", type=Path, required=True); p.add_argument("--peer", type=Path, required=True); p.add_argument("--interval", type=float, default=2.0); a = p.parse_args(); d = Daemon(a.root, a.peer, a.interval)
    signal.signal(signal.SIGTERM, lambda *_: setattr(d, "stop", True)); signal.signal(signal.SIGINT, lambda *_: setattr(d, "stop", True))
    try: d.run()
    finally: d.close()

if __name__ == "__main__": main()
