"""Experimental authenticated durable file inbox. No network listener or signing.
Store authenticated ciphertext, never plaintext or private keys. Acknowledgement is
explicit and is not a blockchain confirmation. Consumers must rebuild and revalidate
proposals and use chain-specific journals before any irreversible operation.
"""
import os,stat,sqlite3,tempfile,json,hashlib
from pathlib import Path
from ops.pqc import canonical,open_envelope,need,MAX

class Inbox:
    def __init__(self,path):
        self.path=Path(path);p=self.path
        need(p.parent.is_dir() and not p.parent.is_symlink() and not p.is_symlink(),'unsafe inbox path')
        need(p.parent.stat().st_uid==os.getuid() and stat.S_IMODE(p.parent.stat().st_mode)&0o077==0,'inbox directory must be private')
        try:
            fd=os.open(p,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600);os.close(fd)
        except FileExistsError:pass
        s=p.lstat();need(stat.S_ISREG(s.st_mode) and s.st_uid==os.getuid() and stat.S_IMODE(s.st_mode)&0o077==0,'inbox file must be private')
        self.db=sqlite3.connect(p,timeout=10,isolation_level=None)
        self.db.execute('PRAGMA journal_mode=WAL');self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('CREATE TABLE IF NOT EXISTS inbox (id TEXT PRIMARY KEY, envelope BLOB NOT NULL, digest TEXT NOT NULL, context TEXT NOT NULL, ack TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS replies (id TEXT PRIMARY KEY, ciphertext BLOB NOT NULL)')
    def close(self):self.db.close()
    def __enter__(self):return self
    def __exit__(self,*args):self.close()
    def _auth(self,e,ctx,recipient,sender):
        # The existing envelope verifier uses a temporary replay DB. Durable replay
        # and storage are committed together in the application DB, not that DB.
        with tempfile.TemporaryDirectory(dir=self.path.parent,prefix='verify-') as tmp:
            return open_envelope(e,ctx,recipient,sender,Path(tmp)/'seen.db')
    def receive(self,e,ctx,recipient,sender):
        raw=canonical(e);need(len(raw)<=2*MAX,'envelope too large')
        plain=self._auth(e,ctx,recipient,sender);mid=e['header']['id'];digest=hashlib.sha256(plain).hexdigest()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            old=self.db.execute('SELECT envelope,digest,context,ack FROM inbox WHERE id=?',(mid,)).fetchone()
            if old is None:
                self.db.execute('INSERT INTO inbox VALUES (?,?,?,?,NULL)',(mid,raw,digest,ctx));status='STORED'
            else:
                need(old[:3]==(raw,digest,ctx),'message identity conflict');status='ACKNOWLEDGED' if old[3] is not None else 'DUPLICATE_PENDING'
            self.db.execute('COMMIT');return mid,status
        except BaseException:
            self.db.execute('ROLLBACK');raise
    def pending(self):return [x[0] for x in self.db.execute('SELECT id FROM inbox WHERE ack IS NULL ORDER BY id')]
    def read(self,mid,ctx,recipient,sender):
        row=self.db.execute('SELECT envelope,digest,context,ack FROM inbox WHERE id=?',(mid,)).fetchone()
        need(row is not None and row[2]==ctx and row[3] is None,'message not pending in this context')
        e=json.loads(row[0]);need(e['header']['id']==mid,'stored identity changed');plain=self._auth(e,ctx,recipient,sender)
        need(hashlib.sha256(plain).hexdigest()==row[1],'stored message changed');return plain
    def acknowledge(self,mid,ctx,plain,result_digest,reply=None):
        need(type(result_digest)is str and len(result_digest)==64 and bytes.fromhex(result_digest).hex()==result_digest,'result digest')
        digest=hashlib.sha256(plain).hexdigest();raw=canonical(reply) if reply is not None else None
        need(raw is None or len(raw)<=2*MAX,'reply size');self.db.execute('BEGIN IMMEDIATE')
        try:
            row=self.db.execute('SELECT digest,context,ack FROM inbox WHERE id=?',(mid,)).fetchone()
            need(row is not None and row[:2]==(digest,ctx),'ack identity mismatch');need(row[2] in (None,result_digest),'conflicting acknowledgement')
            old=self.db.execute('SELECT ciphertext FROM replies WHERE id=?',(mid,)).fetchone()
            if row[2] is not None:need((old[0] if old else None)==raw,'conflicting stored reply')
            elif raw is not None:self.db.execute('INSERT INTO replies VALUES (?,?)',(mid,raw))
            self.db.execute('UPDATE inbox SET ack=? WHERE id=?',(result_digest,mid));self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK');raise

    def reply(self,mid):
        row=self.db.execute('SELECT replies.ciphertext,inbox.ack FROM replies JOIN inbox USING(id) WHERE id=?',(mid,)).fetchone()
        need(row is not None and row[1] is not None,'no committed reply');return json.loads(row[0])
