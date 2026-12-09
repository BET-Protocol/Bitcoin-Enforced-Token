"""BET independent read-only reconciliation reference. NOT a Bitcoin spend gate.
All chain observations must come from separately trusted, synchronized full-node RPCs.
No private keys, signing, transaction broadcast or launch authorization.
"""
from dataclasses import dataclass
from hashlib import sha256
import re
MAX=2_100_000_000_000_000
MIN=330
ALPH='123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'
TOKEN='TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA'
P=2**255-19
D=(-121665*pow(121666,P-2,P))%P

def require(ok,reason):
    if not ok: raise ValueError(reason)

def amount(v,zero=False):
    require(type(v) is int and (0 if zero else 1)<=v<=MAX,'amount out of range'); return v

def fee(v):return (amount(v)*30+9999)//10000

def pub(s):
    require(isinstance(s,str) and 1<=len(s)<=44 and all(c in ALPH for c in s),'invalid public key')
    n=0
    for c in s:n=n*58+ALPH.index(c)
    out=b'\0'*(len(s)-len(s.lstrip('1')))+n.to_bytes((n.bit_length()+7)//8,'big')
    require(len(out)==32,'public key length');return out

def b58(b):
    n=int.from_bytes(b,'big');s=''
    while n:n,i=divmod(n,58);s=ALPH[i]+s
    return '1'*(len(b)-len(b.lstrip(b'\0')))+s

def oncurve(b):
    y=int.from_bytes(b,'little')&((1<<255)-1)
    # Compressed Edwards-Y decompression reduces field elements modulo p.
    yy=y*y%P;den=(D*yy+1)%P
    if not den:return False
    x2=(yy-1)*pow(den,P-2,P)%P
    return x2==0 or pow(x2,(P-1)//2,P)==1

def pda(program,*seeds):
    require(len(seeds)<=15 and all(len(s)<=32 for s in seeds),'seed limits')
    for bump in range(255,-1,-1):
        b=sha256(b''.join(seeds)+bytes([bump])+pub(program)+b'ProgramDerivedAddress').digest()
        if not oncurve(b):return b58(b)
    raise ValueError('no PDA')

def script(s):
    require(type(s) is bytes and ((len(s)==22 and s[:2]==b'\x00\x14') or (len(s)==34 and s[:2] in (b'\x00\x20',b'\x51\x20'))),'unsupported destination script');return s

def outpoint(v):
    require(type(v) is tuple and len(v)==2 and isinstance(v[0],str) and re.fullmatch('[0-9a-f]{64}',v[0]) and type(v[1]) is int and 0<=v[1]<2**32,'invalid outpoint');return v

@dataclass(frozen=True)
class Receipt:
    key:str; holder:str; nonce:bytes; gross:int; destination:bytes; service_fee:int
    @property
    def net(self):return self.gross-self.service_fee

def decode_receipt(program,mint,key,owner,data):
    require(owner==program and len(data)==155 and data[:8]==b'BETRED01','invalid receipt owner/layout')
    require(data[8:40]==pub(mint),'wrong receipt mint')
    holder=b58(data[40:72]);nonce=data[72:104];require(nonce!=bytes(32),'zero nonce')
    require(key==pda(program,b'redeem',pub(mint),pub(holder),nonce),'receipt PDA mismatch')
    gross=amount(int.from_bytes(data[104:112],'little'));n=data[112]
    require(n in (22,34) and not any(data[113+n:147]),'invalid script padding')
    dest=script(data[113:113+n]);f=int.from_bytes(data[147:155],'little')
    require(f==fee(gross) and f>=MIN and gross-f>=MIN,'wrong or too-small fee')
    return Receipt(key,holder,nonce,gross,dest,f)

def mint_supply(program,mint,owner,data):
    require(owner==TOKEN and len(data)==82,'wrong mint owner/layout')
    cfg=pda(program,b'config',pub(mint))
    require(data[:4]==b'\1\0\0\0' and data[4:36]==pub(cfg) and data[44:46]==b'\0\1' and data[46:50]==bytes(4),'unexpected mint authority/decimals/freeze')
    return amount(int.from_bytes(data[36:44],'little'),True)

@dataclass(frozen=True)
class Coin:
    point:tuple; sats:int; spk:bytes
    def __post_init__(self):outpoint(self.point);amount(self.sats);script(self.spk)

@dataclass(frozen=True)
class Payout:
    txid:str; inputs:tuple; outputs:tuple

def payout_check(r,tx,vault,treasury,operating):
    """Checks a SINGLE receipt payout, after full-node confirmed tx/input validation.
    No assertion that Bitcoin requires this policy. All scripts must be disjoint.
    Inputs and outputs are Coin objects carrying exact prevout and output values.
    """
    scripts={script(x) for x in (vault,treasury,operating,r.destination)}
    require(len(scripts)==4,'script role collision')
    require(re.fullmatch('[0-9a-f]{64}',tx.txid) is not None,'invalid payout txid')
    require(tx.inputs and tx.outputs,'empty payout')
    require(len({c.point for c in tx.inputs})==len(tx.inputs),'duplicate input')
    require(all(c.point==(tx.txid,i) for i,c in enumerate(tx.outputs)),'output indexing')
    require(all(c.spk in (vault,operating) for c in tx.inputs),'unknown payout input')
    require(all(c.spk in scripts for c in tx.outputs),'unknown payout output')
    def total(coins,spk):return sum(c.sats for c in coins if c.spk==spk)
    require(sum(c.sats for c in tx.inputs)<=MAX and sum(c.sats for c in tx.outputs)<=MAX,'transaction total exceeds cap')
    def exact(spk,n):
        xs=[c for c in tx.outputs if c.spk==spk];require(len(xs)==1 and xs[0].sats==n,'wrong payout/fee output')
    exact(r.destination,r.net);exact(treasury,r.service_fee)
    require(total(tx.inputs,vault)-total(tx.outputs,vault)==r.gross,'wrong reserve debit')
    miner=total(tx.inputs,operating)-total(tx.outputs,operating)
    require(miner>=0 and sum(c.sats for c in tx.inputs)-sum(c.sats for c in tx.outputs)==miner,'miner fee not separately funded')
    return miner

def reconcile(supply,receipts,settlements,reserves,vault,treasury,operating):
    """Conservative coverage of supplied verified-unspent reserve subset.
    Completeness of receipt inventory and chain observations is external.
    Rejects payout/input replay. Does not authorize payouts or prove finality.
    """
    amount(supply,True); require(len({script(x) for x in (vault,treasury,operating)})==3,'role collision')
    rs={r.key:r for r in receipts};require(len(rs)==len(receipts),'duplicate receipt')
    paid=set();txids=set();spent=set();network_fees=0;service_fees=0
    for key,tx in settlements:
        require(key in rs and key not in paid and tx.txid not in txids,'settlement replay or unknown receipt')
        require(not spent.intersection(c.point for c in tx.inputs),'spent input replay')
        network_fees+=payout_check(rs[key],tx,vault,treasury,operating);service_fees+=rs[key].service_fee
        paid.add(key);txids.add(tx.txid);spent.update(c.point for c in tx.inputs)
    points={c.point for c in reserves};require(len(points)==len(reserves) and not points&spent,'duplicate/spent reserve')
    require(all(c.spk==vault for c in reserves),'nonvault reserve')
    reserve=sum(c.sats for c in reserves);pending=sum(r.gross for k,r in rs.items() if k not in paid);liabilities=supply+pending
    require(max(reserve,liabilities)<=MAX,'money cap')
    return {'observed_reserve_sats':reserve,'circulating_bet':supply,'pending_gross_sats':pending,'liabilities_sats':liabilities,'coverage_shortfall_sats':max(0,liabilities-reserve),'observed_coverage_sufficient':reserve>=liabilities,'audited_redemption_fees_sats':service_fees,'audited_payout_miner_fees_sats':network_fees,'settled_receipts':len(paid),'pending_receipts':len(rs)-len(paid),'bitcoin_enforcement_verified':False,'mainnet_release_authorized':False}
