"""V1 signer-side policy. Trusts independently operated full nodes, not a Bitcoin spend condition.
No private keys, no signing or broadcast; helpers must be called before external signatures.
"""
from dataclasses import dataclass
from struct import pack
from hashlib import sha256
from audit import *
from settlement_binding import Domain,check_raw_payout,marker
from bitcoin_wire import parse_tx

@dataclass(frozen=True)
class Config:
    mint:str; btc_genesis:str; vault:bytes; treasury:bytes; operating:bytes
    signers:tuple; epoch:int; reserve:int; pending:int; revision:int; mode:int
    next_vault:bytes|None=None; next_signers:tuple=(); activation_slot:int=0

def distinct_keys(keys):
    require(len(keys)==3 and len(set(keys))==3 and all(any(pub(k)) for k in keys),'invalid quorum')

def decode_config(program,mint,key,owner,raw):
    require(owner==program and key==pda(program,b'config',pub(mint)),'config authority')
    require(len(raw)==413 and raw[:8]==b'BETCFG10' and raw[8:40]==pub(mint),'config layout')
    u=lambda a,b:int.from_bytes(raw[a:b],'little')
    keys=tuple(b58(raw[i:i+32]) for i in range(148,244,32));distinct_keys(keys)
    vault=b'\0\x20'+raw[72:104];treasury=raw[104:126];operating=raw[126:148]
    require(any(raw[40:72]) and any(raw[72:104]) and treasury[:2]==operating[:2]==b'\0\x14' and any(treasury[2:]) and any(operating[2:]) and treasury!=operating,'invalid roles')
    epoch,reserve,pending,revision,mode=u(244,252),u(252,260),u(260,268),u(268,276),raw[276]
    require(epoch>0 and mode in (0,1,2) and 0<=pending<=reserve<=MAX,'state bounds')
    nv=None;nk=();at=0
    if mode==2:
        nv=b'\0\x20'+raw[277:309];nk=tuple(b58(raw[i:i+32]) for i in range(309,405,32));distinct_keys(nk);at=u(405,413)
        require(any(nv[2:]) and nv!=vault and at>0 and pending==0,'migration state')
    else:require(not any(raw[277:]),'unexpected proposal bytes')
    return Config(mint,raw[40:72].hex(),vault,treasury,operating,keys,epoch,reserve,pending,revision,mode,nv,nk,at)

def decode_v1_receipt(program,mint,key,owner,raw):
    require(len(raw)==196,'V1 receipt length');r=decode_receipt(program,mint,key,owner,raw[:155]);epoch=int.from_bytes(raw[155:163],'little');status=raw[163];payout=raw[164:196]
    require(epoch>0 and status in (0,1) and bool(any(payout))==bool(status),'receipt state')
    return r,epoch,status,payout.hex() if status else None

def deposit_marker(d,epoch,holder,vout):
    require(type(epoch) is int and 0<epoch<2**64 and type(vout) is int and 0<=vout<2**32,'deposit index/epoch')
    require(any(pub(holder)),'zero holder')
    data=b'BET-DEPOSIT-V1\0'+bytes.fromhex(d.bitcoin_genesis)+pub(d.solana_genesis)+pub(d.program)+pub(d.mint)+pack('<QI',epoch,vout)+pub(holder)
    return b'\x6a\x24BET3'+sha256(data).digest()

def verified_deposit(d,c,holder,vout,raw,prevouts,unspent,retired_vaults=()):
    """Expected to receive confirmed raw bytes, exact parents and current UTXO data from each signer's own Core.
    A deposit cannot be a vault transfer. History of retired vaults must be complete.
    """
    require(d.mint==c.mint and d.bitcoin_genesis==c.btc_genesis and c.mode==1 and c.pending==0,'deposit state/domain')
    require(type(raw) is bytes and len(raw)!=64,'ambiguous raw transaction')
    tx=parse_tx(raw);require(not tx.coinbase,'coinbase deposit');tid=tx.txid[::-1].hex()
    require(type(vout) is int and 0<=vout<len(tx.outputs),'deposit output index')
    points=tuple((h[::-1].hex(),i) for h,i in tx.inputs)
    require(tuple(p.point for p in prevouts)==points,'deposit prevout order')
    # Coin supports a narrow script set; raw previous outputs can be supplied as
    # (point, sats, spk) records using Parent below for general scripts.
    protected={c.vault,c.treasury,c.operating,*retired_vaults}
    require(not any(p.spk in protected for p in prevouts),'internal reserve/treasury transfer')
    gross,spk=tx.outputs[vout];amount(gross);require(spk==c.vault and fee(gross)>=330 and gross-fee(gross)>=330,'deposit amount or vault')
    require(sum(s==c.vault for _,s in tx.outputs)==1,'multiple reserve outputs')
    require([v for v,s in tx.outputs if s==c.treasury]==[fee(gross)],'wrong issuance fee')
    m=deposit_marker(d,c.epoch,holder,vout)
    require([(v,s) for v,s in tx.outputs if s.startswith(b'\x6a\x24BET3')]==[(0,m)],'wrong or repeated deposit binding')
    require(unspent==Coin((tid,vout),gross,c.vault),'unspent reserve mismatch')
    require(sum(p.sats for p in prevouts)>=sum(v for v,_ in tx.outputs),'inputs insufficient')
    return {'txid':tid,'vout':vout,'holder':holder,'gross':gross,'fee':fee(gross),'epoch':c.epoch,'revision':c.revision}

@dataclass(frozen=True)
class Parent:
    point:tuple; sats:int; spk:bytes
    def __post_init__(self):
        outpoint(self.point);amount(self.sats,True);require(type(self.spk) is bytes and len(self.spk)<=10000,'parent script')

def cover(c,supply,reserves,*,expected=None):
    amount(supply,True);expected=c.reserve if expected is None else amount(expected,True)
    require(len({v.point for v in reserves})==len(reserves) and all(v.spk==c.vault for v in reserves),'reserve inventory invalid')
    observed=sum(v.sats for v in reserves);amount(observed,True)
    require(supply+c.pending<=expected<=observed,'reserve shortfall');return observed

def verified_payout(d,c,r,epoch,status,raw,prevouts):
    require(c.mode in (0,1) and epoch==c.epoch and status==0 and c.pending==r.gross,'not the outstanding redemption')
    require(d.mint==c.mint and d.bitcoin_genesis==c.btc_genesis,'payout domain mismatch')
    result=check_raw_payout(d,r,raw,prevouts,c.vault,c.treasury,c.operating)
    require(0<result['miner_fee_sats']<=100_000,'miner fee outside provisional policy')
    return result
