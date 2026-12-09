"""Durable signer-intent lock. One database per independent operator.
Never signs or broadcasts. Keep DB on durable storage; backup and single-writer process
ownership are deployment requirements. No automatic replacement or unlock: resolve stalled
payouts under incident procedure. Segwit-only inputs are required by V1 policy.
"""
import sqlite3,os,stat
from pathlib import Path
from audit import require,outpoint
from hashlib import sha256
from bitcoin_wire import parse_tx

class Journal:
    def __init__(self,path):
        self.path=Path(path)
        require(not self.path.is_symlink() and self.path.parent.is_dir(),'invalid journal path')
        if not self.path.exists():
            fd=os.open(self.path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600);os.close(fd)
        require(stat.S_IMODE(self.path.stat().st_mode)&0o077==0,'journal must be private')
        self.db=sqlite3.connect(self.path,timeout=10,isolation_level=None)
        self.db.execute('PRAGMA journal_mode=WAL');self.db.execute('PRAGMA synchronous=FULL');self.db.execute('PRAGMA foreign_keys=ON')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS intents(domain TEXT NOT NULL,receipt TEXT NOT NULL,txid TEXT NOT NULL,commitment TEXT NOT NULL,PRIMARY KEY(domain,receipt),UNIQUE(domain,txid));
        CREATE TABLE IF NOT EXISTS inputs(domain TEXT NOT NULL,txid TEXT NOT NULL,vout INTEGER NOT NULL,receipt TEXT NOT NULL,PRIMARY KEY(domain,txid,vout),FOREIGN KEY(domain,receipt) REFERENCES intents(domain,receipt));''')
    def close(self):self.db.close()
    def lock(self,domain,receipt,raw,verified):
        """Call only after independent signer validated the finalized receipt, raw unsigned
        tx and prevout/fee policy. `verified` is a policy result, not a proof of chain state.
        Domain must be fixed for lifetime of the reserve, NOT version or epoch dependent.
        """
        require(isinstance(domain,str) and 0<len(domain)<=256 and isinstance(receipt,str) and receipt==verified['receipt'],'domain/receipt mismatch')
        parsed=parse_tx(raw);tid=parsed.txid[::-1].hex();require(tid==verified['txid'] and not parsed.coinbase,'invalid intent transaction')
        commitment=verified['commitment'];require(isinstance(commitment,str) and len(commitment)==64 and len(bytes.fromhex(commitment))==32,'bad binding');points=tuple((h[::-1].hex(),i) for h,i in parsed.inputs)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row=self.db.execute('SELECT txid,commitment FROM intents WHERE domain=? AND receipt=?',(domain,receipt)).fetchone()
            if row is not None:
                require(row==(tid,commitment),'conflicting payout for receipt');self.db.execute('COMMIT');return False
            self.db.execute('INSERT INTO intents VALUES (?,?,?,?)',(domain,receipt,tid,commitment))
            for h,i in points:self.db.execute('INSERT INTO inputs VALUES (?,?,?,?)',(domain,h,i,receipt))
            self.db.execute('COMMIT');return True
        except BaseException:
            self.db.execute('ROLLBACK');raise
