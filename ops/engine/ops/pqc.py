"""Experimental off-chain authenticated envelope. No blockchain signing or network I/O.
Requires trusted/pinned OpenSSL >=3.5 and cryptography AESGCM/HKDF. Keys are explicit
caller-supplied files; tests generate ephemeral keys only. Protocol not audited.
"""
import base64, hashlib, json, os, sqlite3, stat, subprocess, tempfile
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes

SUITE='BET-OPS-EXPERIMENT-1/ML-KEM-768/ML-DSA-65/HKDF-SHA256/AES-256-GCM'
MAX=1024*1024

def need(ok,why):
    if not ok: raise ValueError(why)
def canonical(x): return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii')
def b64(x): return base64.b64encode(x).decode('ascii')
def un64(x,n=None):
    need(isinstance(x,str) and len(x)<=2*MAX,'encoding size'); b=base64.b64decode(x,validate=True);need(b64(b)==x and (n is None or len(b)==n),'encoding length');return b
def run(*args):
    p=subprocess.run(['openssl',*map(str,args)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15,check=False)
    if p.returncode: raise ValueError('OpenSSL cryptographic operation failed')
    return p.stdout
def pubid(path,kind,private=False):
    args=['pkey','-in',path];args+=[] if private else ['-pubin'];args+=['-pubout','-outform','DER'];der=run(*args)
    # Exact algorithm OIDs in SubjectPublicKeyInfo, not a free-text key name.
    prefix={'kem':bytes.fromhex('300b0609608648016503040402'),'sig':bytes.fromhex('300b0609608648016503040312')}[kind]
    need(der[:1]==b'\x30' and der[1]==0x82 and der[4:4+len(prefix)]==prefix,'wrong public key algorithm');return hashlib.sha256(der).hexdigest()
def derive(s,header): return HKDF(algorithm=hashes.SHA256(),length=32,salt=hashlib.sha256(canonical(header)).digest(),info=b'BET-OPS-EXPERIMENT-1/envelope').derive(s)
def seal(payload,context,recipient_pub,sender_private):
    need(isinstance(payload,bytes) and len(payload)<=MAX,'payload size');need(isinstance(context,str) and 1<=len(context)<=512,'context')
    with tempfile.TemporaryDirectory(prefix='bet-pqc-') as td:
        t=Path(td);c=t/'ct';s=t/'secret';m=t/'message';g=t/'signature'
        run('pkeyutl','-encap','-inkey',recipient_pub,'-pubin','-out',c,'-secret',s)
        ct=c.read_bytes();secret=s.read_bytes();need(len(ct)==1088 and len(secret)==32,'KEM size')
        h={'suite':SUITE,'context':context,'recipient':pubid(recipient_pub,'kem'),'sender':pubid(sender_private,'sig',True),'id':os.urandom(32).hex(),'kem':b64(ct),'nonce':b64(os.urandom(12))}
        body={'header':h,'ciphertext':b64(AESGCM(derive(secret,h)).encrypt(un64(h['nonce'],12),payload,canonical(h)))}
        m.write_bytes(canonical(body));run('pkeyutl','-sign','-rawin','-inkey',sender_private,'-in',m,'-out',g);sig=g.read_bytes();need(len(sig)==3309,'signature size');return {**body,'signature':b64(sig)}
def open_envelope(envelope,context,recipient_private,sender_pub,replay_db):
    need(type(envelope)is dict and set(envelope)=={'header','ciphertext','signature'},'envelope schema');h=envelope['header'];need(type(h)is dict and set(h)=={'suite','context','recipient','sender','id','kem','nonce'},'header schema');need(h['suite']==SUITE and h['context']==context,'wrong context or suite');need(h['recipient']==pubid(recipient_private,'kem',True) and h['sender']==pubid(sender_pub,'sig'),'wrong pinned key');need(type(h['id'])is str and len(h['id'])==64 and bytes.fromhex(h['id']).hex()==h['id'],'message ID');ct=un64(h['kem'],1088);nonce=un64(h['nonce'],12);cipher=un64(envelope['ciphertext']);need(16<=len(cipher)<=MAX+16,'ciphertext size');sig=un64(envelope['signature'],3309)
    with tempfile.TemporaryDirectory(prefix='bet-pqc-') as td:
        t=Path(td);m=t/'message';g=t/'signature';c=t/'ct';s=t/'secret';m.write_bytes(canonical({'header':h,'ciphertext':envelope['ciphertext']}));g.write_bytes(sig);run('pkeyutl','-verify','-rawin','-pubin','-inkey',sender_pub,'-in',m,'-sigfile',g);c.write_bytes(ct);run('pkeyutl','-decap','-inkey',recipient_private,'-in',c,'-secret',s);secret=s.read_bytes();need(len(secret)==32,'KEM secret');plain=AESGCM(derive(secret,h)).decrypt(nonce,cipher,canonical(h))
    # Authenticate first; insert before returning. Duplicate delivery fails closed.
    # Production needs an atomic durable application inbox, not just this replay DB.
    path=Path(replay_db)
    need(path.parent.is_dir() and not path.is_symlink(),'unsafe replay database path')
    if not path.exists():
        try:
            fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600);os.close(fd)
        except FileExistsError: pass
    st=path.lstat();need(stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid() and st.st_mode&0o077==0,'replay database must be private')
    db=sqlite3.connect(str(path),timeout=5)
    try:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS seen (sender TEXT, recipient TEXT, id TEXT, PRIMARY KEY(sender,recipient,id))')
            try: db.execute('INSERT INTO seen VALUES (?,?,?)',(h['sender'],h['recipient'],h['id']))
            except sqlite3.IntegrityError: raise ValueError('envelope replay') from None
    finally: db.close()
    return plain
