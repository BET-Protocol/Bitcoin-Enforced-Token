"""Strict BET payout binding reference, not a Bitcoin spending restriction.

No signer, proof oracle, consensus light client, Bitcoin script or broadcast.
The raw payout and its prevouts must be confirmed by a trusted full node;
receipt must be authenticated by the caller. A commitment is not proof of
successful execution, temporal order, or Bitcoin-enforced withdrawal.
"""
from dataclasses import dataclass
from hashlib import sha256
from struct import pack
from audit import Receipt, Coin, Payout, pub, pda, require, amount, script, fee, outpoint, payout_check, MAX
from bitcoin_wire import parse_tx
import re

@dataclass(frozen=True)
class Domain:
    bitcoin_genesis: str
    solana_genesis: str
    program: str
    mint: str
    # A proposed version identifier must pin the exact independently verified binary.
    program_sha256: str
    def __post_init__(self):
        for v in (self.bitcoin_genesis,self.program_sha256):
            require(isinstance(v,str) and re.fullmatch('[0-9a-f]{64}',v) is not None and int(v,16)!=0,'invalid domain hash')
        for v in (self.solana_genesis,self.program,self.mint):
            require(any(pub(v)),'zero domain key')


def commitment(d:Domain,r:Receipt):
    require(type(r.nonce) is bytes and len(r.nonce)==32 and any(r.nonce),'invalid nonce')
    require(r.key==pda(d.program,b'redeem',pub(d.mint),pub(r.holder),r.nonce),'receipt domain mismatch')
    amount(r.gross); require(r.service_fee==fee(r.gross) and r.service_fee>=330 and r.net>=330,'invalid fee')
    dest=script(r.destination)
    # Fixed-size fields except the length-prefixed exact script, all hashes in
    # displayed byte order. No JSON, ambiguous concatenation or supplied txid.
    message=(b'BET-PAYOUT-V2\0'+bytes.fromhex(d.bitcoin_genesis)+pub(d.solana_genesis)+pub(d.program)+pub(d.mint)+bytes.fromhex(d.program_sha256)+pub(r.key)+pub(r.holder)+r.nonce+pack('<QQB',r.gross,r.service_fee,len(dest))+dest)
    return sha256(message).digest()


def marker(d,r):
    return b'\x6a\x24BET2'+commitment(d,r)


def check_raw_payout(d,r,raw,prevouts,vault,treasury,operating):
    require(type(raw) is bytes and len(raw)!=64,'ambiguous or malformed raw tx')
    tx=parse_tx(raw); require(not tx.coinbase,'coinbase payout')
    tid=tx.txid[::-1].hex()
    points=tuple((h[::-1].hex(),i) for h,i in tx.inputs)
    require(len(prevouts)==len(points),'wrong prevout count')
    require(tuple(c.point for c in prevouts)==points,'prevout identity/order mismatch')
    expected=marker(d,r); indexes=[i for i,(v,s) in enumerate(tx.outputs) if s==expected and v==0]
    require(len(indexes)==1,'missing/duplicate receipt commitment')
    # Marker must be the final output: no index renumbering of spendable outputs.
    require(indexes[0]==len(tx.outputs)-1,'receipt commitment must be last')
    monetary=tuple(Coin((tid,i),v,s) for i,(v,s) in enumerate(tx.outputs[:-1]))
    miner=payout_check(r,Payout(tid,tuple(prevouts),monetary),vault,treasury,operating)
    return {'txid':tid,'receipt':r.key,'commitment':commitment(d,r).hex(),'miner_fee_sats':miner,'service_fee_sats':r.service_fee,'payout_sats':r.net,'reserve_debit_sats':r.gross,'bitcoin_enforcement_verified':False,'successful_solana_execution_proven':False}


def reconcile_bound(d,supply,receipts,settlements,reserves,vault,treasury,operating):
    """Reconcile new V2 settlements only. No legacy receipt attribution fallback."""
    amount(supply,True)
    require(len({script(vault),script(treasury),script(operating)})==3,'script role collision')
    rs={r.key:r for r in receipts}; require(len(rs)==len(receipts),'duplicate receipt')
    for r in receipts: commitment(d,r)
    paid=set(); seen=set(); spent=set(); service=0; miner=0
    for key,raw,prev in settlements:
        require(key in rs and key not in paid,'unknown or repeated receipt')
        result=check_raw_payout(d,rs[key],raw,prev,vault,treasury,operating)
        tid=result['txid']; points={c.point for c in prev}
        require(tid not in seen and not spent.intersection(points),'settlement or spent-input replay')
        paid.add(key);seen.add(tid);spent.update(points);service+=result['service_fee_sats'];miner+=result['miner_fee_sats']
    points={c.point for c in reserves}
    require(len(points)==len(reserves) and not points&spent,'duplicate/spent reserve')
    require(all(c.spk==vault for c in reserves),'nonvault reserve')
    reserve=sum(c.sats for c in reserves);pending=sum(r.gross for k,r in rs.items() if k not in paid);liabilities=supply+pending
    require(max(reserve,liabilities)<=MAX,'money cap')
    return {'observed_reserve_sats':reserve,'circulating_bet':supply,'pending_gross_sats':pending,'liabilities_sats':liabilities,'coverage_shortfall_sats':max(0,liabilities-reserve),'settled_receipts':len(paid),'audited_redemption_fees_sats':service,'audited_payout_miner_fees_sats':miner,'bitcoin_enforcement_verified':False,'mainnet_release_authorized':False}
