"""Read-only PSBT construction for external signers. No wallet signing/broadcast.
All signers must independently rebuild the exact unsigned payout, inspect UTXO
and witness script information and enforce current journal locks before signing.
"""
from audit import require
from bitcoin_wire import parse_tx

def prepare(o,plan,descriptors):
    require(plan['action']=='payout_unsigned' and plan['revision']==o.c.revision,'stale payout');raw=bytes.fromhex(plan['raw_hex']);tx=parse_tx(raw);require(tx.txid[::-1].hex()==plan['txid'],'unsigned payout identity');require(isinstance(descriptors,list) and len(descriptors)==2 and all(isinstance(x,str) and len(x)<1024 and 'prv' not in x.lower() for x in descriptors),'two reviewed public descriptors required')
    # The only RPC here is a local Core. Descriptors must never contain private keys.
    # Enforce raw public-only descriptor forms for this candidate.
    import re
    require(re.fullmatch(r'wsh\((?:sortedmulti|multi)\(2,(?:0[23][0-9a-f]{64},){2}0[23][0-9a-f]{64}\)\)(?:#[a-z0-9]{8})?',descriptors[0]) is not None,'vault descriptor must be raw 2-of-3 public keys');require(re.fullmatch(r'wpkh\(0[23][0-9a-f]{64}\)(?:#[a-z0-9]{8})?',descriptors[1]) is not None,'operating descriptor must be raw public key')
    from hashlib import sha256,new
    keys=re.findall(r'0[23][0-9a-f]{64}',descriptors[0]);require(len(keys)==len(set(keys))==3,'duplicate BTC signer');keys=sorted(keys) if 'sortedmulti' in descriptors[0] else keys
    witness=b'\x52'+b''.join(b'\x21'+bytes.fromhex(k) for k in keys)+b'\x53\xae';require(b'\0\x20'+sha256(witness).digest()==o.c.vault,'vault witness script mismatch');operating_key=bytes.fromhex(re.findall(r'0[23][0-9a-f]{64}',descriptors[1])[0]);require(b'\0\x14'+new('ripemd160',sha256(operating_key).digest()).digest()==o.c.operating,'operating descriptor mismatch')
    psbt=o.b('converttopsbt',raw.hex());psbt=o.b('utxoupdatepsbt',psbt,descriptors);v=o.b('decodepsbt',psbt);require(v['tx']['txid']==plan['txid'] and len(v['inputs'])==len(tx.inputs),'PSBT transaction mismatch');require(all('witness_utxo' in x for x in v['inputs']),'PSBT missing witness UTXO');require(v.get('fee') is not None,'PSBT fee missing');from ops.observer import sats;require(sats(v['fee'])==plan['miner_fee_sats'],'PSBT fee mismatch')
    for (h,i),entry in zip(tx.inputs,v['inputs']):
        u=o.b('gettxout',h[::-1].hex(),i,True);require(u and u['bestblock']==o.tip,'PSBT input not unspent');spk=bytes.fromhex(u['scriptPubKey']['hex']);w=entry['witness_utxo'];require(sats(w['amount'])==sats(u['value']) and bytes.fromhex(w['scriptPubKey']['hex'])==spk,'PSBT witness UTXO mismatch');require(not any(k in entry for k in ('partial_signatures','final_scriptSig','final_scriptwitness','sighash')),'unexpected PSBT signature or sighash');require(spk in (o.c.vault,o.c.operating),'PSBT input role')
        if spk==o.c.vault:require(bytes.fromhex(entry['witness_script']['hex'])==witness,'PSBT witness script mismatch')
    o.finish();return {'psbt':psbt,'txid':plan['txid'],'external_signatures_required':True,'broadcast_allowed':False}
