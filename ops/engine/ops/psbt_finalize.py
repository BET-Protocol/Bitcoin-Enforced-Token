"""Coordinator validation of external PSBT shares. No signing or broadcast.
Use only after independent approval and durable payout locks. The caller's Bitcoin
Core RPC must be trusted and synchronized. Final mempool acceptance is advisory.
"""
from audit import require
from bitcoin_wire import parse_tx
from ops.observer import sats

def validate_share(rpc,original,partial,allowed_by_input):
    a=rpc('decodepsbt',original);b=rpc('decodepsbt',partial)
    require(a['tx']==b['tx'] and sats(a['fee'])==sats(b['fee']),'PSBT transaction/fee changed')
    require(len(a['inputs'])==len(b['inputs'])==len(allowed_by_input),'PSBT input count')
    require(len(a['outputs'])==len(b['outputs']),'PSBT output count changed')
    count=0
    for x,y,allowed in zip(a['inputs'],b['inputs'],allowed_by_input):
        require(not any(k in y for k in ('final_scriptSig','final_scriptwitness')),'premature finalization')
        for k in ('witness_utxo','witness_script','redeem_script','non_witness_utxo'):
            # Updaters may add a non-witness transaction; existing information may not change.
            if k in x:require(x[k]==y.get(k),'PSBT input metadata changed')
        require(y.get('sighash','ALL')=='ALL','wrong sighash')
        sigs=y.get('partial_signatures',{});require(type(sigs)is dict and set(sigs)<=set(allowed),'unexpected signer')
        require(not x.get('partial_signatures'),'original PSBT already signed')
        for sig in sigs.values():
            s=bytes.fromhex(sig);require(9<=len(s)<=73 and s[0]==0x30 and s[-1]==1,'signature not DER SIGHASH_ALL')
        count+=len(sigs)
    require(count>0,'no signature in share');return count

def finalize(rpc,original,shares,plan):
    combined=rpc('combinepsbt',shares);d=rpc('decodepsbt',combined);base=rpc('decodepsbt',original)
    require(d['tx']==base['tx'] and d['tx']['txid']==plan['txid'] and sats(d['fee'])==plan['miner_fee_sats'],'combined PSBT changed')
    result=rpc('finalizepsbt',combined)
    require(result['complete'] is True,'insufficient PSBT signatures');raw=bytes.fromhex(result['hex']);a=parse_tx(raw);b=parse_tx(bytes.fromhex(plan['raw_hex']))
    require(a.txid==b.txid and a.txid[::-1].hex()==plan['txid'] and a.inputs==b.inputs and a.outputs==b.outputs,'final payout changed')
    verdict=rpc('testmempoolaccept',[raw.hex()]);require(len(verdict)==1 and verdict[0]['allowed'] is True and verdict[0]['txid']==plan['txid'],'final payout not accepted')
    return raw
