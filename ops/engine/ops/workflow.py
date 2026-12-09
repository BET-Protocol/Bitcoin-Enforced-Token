"""Deterministic, unsigned V1 operation proposals. No real signatures or broadcast.
A registered request is a public preimage, not proof of ownership or deposit.
All approvals must be rebuilt from an independent Observer and compared byte-for-byte.
"""
from dataclasses import dataclass
from hashlib import sha256
from struct import pack
import json,sqlite3,os,stat
from pathlib import Path
from audit import *
from bitcoin_wire import compact,parse_tx
from policy import deposit_marker,verified_payout,cover
from settlement_binding import marker
from journal import Journal

def canonical(obj):return json.dumps(obj,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode()
def fingerprint(obj):return sha256(canonical(obj)).hexdigest()

def unsigned_tx(inputs,outputs):
    require(1<=len(inputs)<=100 and len({c.point for c in inputs})==len(inputs),'input policy');require(1<=len(outputs)<=100,'output policy')
    b=bytearray(pack('<I',2)+compact(len(inputs)))
    for c in inputs:b+=bytes.fromhex(c.point[0])[::-1]+pack('<I',c.point[1])+b'\0'+b'\xff'*4
    b+=compact(len(outputs))
    for v,s in outputs:amount(v,True);b+=pack('<Q',v)+compact(len(s))+s
    return bytes(b+b'\0'*4)

def domain_id(d):return ':'.join((d.bitcoin_genesis,d.solana_genesis,d.mint))

def request(d,c,holder,account,gross,vout=0):
    require(c.mode==1 and not c.pending,'deposit service unavailable');pub(account);amount(gross);require(fee(gross)>=330 and gross-fee(gross)>=330,'below minimum');m=deposit_marker(d,c.epoch,holder,vout)
    obj={'domain':domain_id(d),'program':d.program,'epoch':c.epoch,'holder':holder,'token_account':account,'gross':gross,'vout':vout,'vault':c.vault.hex(),'treasury':c.treasury.hex(),'marker':m.hex(),'fee':fee(gross)}
    return {**obj,'request_id':fingerprint(obj)}

class Requests:
    def __init__(self,path):
        p=Path(path);require(p.parent.is_dir() and not p.is_symlink(),'unsafe request store')
        if not p.exists():fd=os.open(p,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600);os.close(fd)
        require(stat.S_IMODE(p.stat().st_mode)&0o077==0,'request store must be private');self.db=sqlite3.connect(p,timeout=10,isolation_level=None);self.db.execute('PRAGMA journal_mode=WAL');self.db.execute('PRAGMA synchronous=FULL');self.db.execute('CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
    def add(self,r):
        x=dict(r);ident=x.pop('request_id');require(fingerprint(x)==ident,'request ID mismatch');body=canonical(r).decode();self.db.execute('INSERT OR IGNORE INTO requests VALUES (?,?)',(ident,body));require(self.db.execute('SELECT body FROM requests WHERE id=?',(ident,)).fetchone()==(body,),'request collision');return ident
    def rows(self):return [json.loads(r[0]) for r in self.db.execute('SELECT body FROM requests ORDER BY id')]
    def close(self):self.db.close()

def discover(o,requests):
    """Discover confirmed unspent candidates. Does not auto-credit unmatched deposits.
    Returns candidates, not validated issue plans; call issue_plan again for exact check.
    """
    c=o.c;coins,immature=o.inventory((c.vault,*o.s.retired));require(not any(x.spk in o.s.retired for x in (*coins,*immature)),'late retired-vault deposit')
    registered={}
    for r in requests:
        if r['domain']!=domain_id(o.d) or r['epoch']!=c.epoch:continue
        expected=request(o.d,c,r['holder'],r['token_account'],r['gross'],r['vout'])
        require(r==expected,'registered request altered')
        registered.setdefault((r['vout'],r['gross'],r['marker']),[]).append(r)
    results=[];unmatched=[]
    for coin in coins:
        if o.account(o.deposit_pda(coin.point)) is not None:continue
        raw,t=o.tx(coin.point[0]);matches=[]
        for v,s in t.outputs:
            if v==0:matches.extend(registered.get((coin.point[1],coin.sats,s.hex()),[]))
        if len(matches)==1:results.append({'point':list(coin.point),'request_id':matches[0]['request_id'],'holder':matches[0]['holder'],'token_account':matches[0]['token_account']})
        else:unmatched.append({'point':list(coin.point),'sats':coin.sats,'reason':'missing or ambiguous registered recipient; not credited'})
    return {'candidates':results,'unmatched':unmatched,'immature':[list(c.point) for c in immature],'revision':c.revision,'epoch':c.epoch}

def payout_plan(o,miner_fee,*,journal=None):
    require(type(miner_fee)is int and 1<=miner_fee<=100000,'provisional fee cap');c=o.c;rs=o.receipts();require(len(rs)==1,'no pending redemption');r=rs[0];require(c.mode in (0,1),'migration in progress');coins,immature=o.inventory((c.vault,c.operating,*o.s.retired));require(not any(x.spk in o.s.retired for x in (*coins,*immature)),'late retired deposit')
    reserves=[x for x in coins if x.spk==c.vault];cover(c,o.supply,reserves);op=[x for x in coins if x.spk==c.operating]
    chosen=[];v=0
    for x in sorted(reserves,key=lambda x:(-x.sats,x.point)):
        chosen.append(x);v+=x.sats
        if v==r.gross or v-r.gross>=330:break
    require(v==r.gross or v-r.gross>=330,'no nondust vault selection')
    # P2WPKH dust threshold here is deliberately conservative. Do not silently donate change.
    eligible=[x for x in op if x.sats==miner_fee or x.sats-miner_fee>=330];require(eligible,'no separate operating fee coin');f=min(eligible,key=lambda x:(x.sats,x.point));inputs=[*chosen,f];outs=[(r.net,r.destination),(r.service_fee,c.treasury)]
    if v-r.gross:outs.append((v-r.gross,c.vault))
    if f.sats-miner_fee:outs.append((f.sats-miner_fee,c.operating))
    outs.append((0,marker(o.d,r)));raw=unsigned_tx(inputs,outs);res=verified_payout(o.d,c,r,c.epoch,0,raw,inputs);require(res['miner_fee_sats']==miner_fee,'wrong fee')
    # A real signing operation requires external fee-rate estimation and PSBT review.
    # Reject unreviewed transaction size; no keys, signing or transmission here.
    require(len(raw)<=10000,'proposal too large');o.finish()
    if journal is not None:journal.lock(domain_id(o.d),r.key,raw,res)
    return {**res,'action':'payout_unsigned','epoch':c.epoch,'revision':c.revision,'raw_hex':raw.hex(),'inputs':[list(x.point) for x in inputs],'bitcoin_tip':o.tip,'solana_slot':o.slot,'requires_external_psbt_signers':True}

def same_proposal(a,b):
    """Semantic comparison ignores observation timestamps only. Not a signature or quorum."""
    ignore={'btc_tip','bitcoin_tip','solana_slot'}
    return fingerprint({k:v for k,v in a.items() if k not in ignore})==fingerprint({k:v for k,v in b.items() if k not in ignore})
