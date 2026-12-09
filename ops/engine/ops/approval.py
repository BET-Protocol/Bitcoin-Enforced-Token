"""Compile one exact legacy Solana instruction after independent policy verification.
Only unsigned issuance/settlement and emergency pause. No secret access or broadcast.
The external signer must rebuild the proposal against its own Observer and compare
all bytes before authorizing any signature. This is not a deployed signing service.
"""
from struct import pack
from audit import *
from bitcoin_wire import compact
from ops.workflow import fingerprint
SYSTEM='11111111111111111111111111111111'

def short(n):
    require(type(n)is int and 0<=n<=65535,'shortvec range');b=bytearray()
    while True:
        v=n&127;n>>=7;b.append(v|(128 if n else 0))
        if not n:return bytes(b)

def message(program,payer,blockhash,keys,payload):
    m={payer:(True,True)}
    for k,s,w in [*keys,(program,False,False)]:
        pub(k);old=m.get(k,(False,False));m[k]=(s or old[0],w or old[1])
    order=[payer]+sorted((k for k in m if k!=payer),key=lambda k:-(2*int(m[k][0])+int(m[k][1])))
    ns=sum(m[k][0] for k in order);rs=sum(m[k][0] and not m[k][1] for k in order);ru=sum(not m[k][0] and not m[k][1] for k in order)
    b=bytes([ns,rs,ru])+short(len(order))+b''.join(pub(k) for k in order)+pub(blockhash)+b'\x01'+bytes([order.index(program)])+short(len(keys))+bytes(order.index(k) for k,_,_ in keys)+short(len(payload))+payload
    require(len(short(ns))+64*ns+len(b)<=1232,'packet exceeds limit');return b,order[:ns]

def build(o,plan,payer,signers,blockhash,last_valid_height):
    c=o.c;d=o.d;pub(payer);pub(blockhash);require(type(last_valid_height)is int and last_valid_height>0,'blockheight');require(payer not in c.signers,'separate fee payer required');require(len(signers)==len(set(signers)) and set(signers)<=set(c.signers),'unexpected attestor');signers=tuple(sorted(signers));require(len(signers)==(1 if plan['action']=='pause' else 2),'exact quorum')
    meta=lambda k,s=False,w=False:(k,s,w);sig=[meta(k,True) for k in signers];u=lambda n:pack('<Q',n)
    if plan['action']=='issue':
        require(plan['revision']==c.revision and plan['epoch']==c.epoch and plan['mint']==d.mint and plan['program']==d.program,'stale/wrong plan');point=(plan['txid'],plan['vout']);outpoint(point);dep=o.deposit_pda(point);require(dep==plan['deposit_pda'],'receipt derivation');ks=[meta(payer,True,True),meta(d.mint,False,True),meta(plan['token_account'],False,True),meta(o.cfg,False,True),meta(dep,False,True),meta(TOKEN),meta(SYSTEM),*sig];payload=b'\x01'+u(c.revision)+bytes.fromhex(point[0])+pack('<I',point[1])+pub(plan['holder'])+u(plan['gross'])+u(plan['observed'])
    elif plan['action']=='settle':
        require(plan['revision']==c.revision and plan['epoch']==c.epoch and plan['mint']==d.mint and plan['program']==d.program,'stale/wrong plan');outpoint((plan['txid'],0));paid=pda(d.program,b'paid',pub(d.mint),bytes.fromhex(plan['txid']));require(paid==plan['paid_pda'],'payout PDA derivation');ks=[meta(payer,True,True),meta(d.mint),meta(o.cfg,False,True),meta(plan['receipt'],False,True),meta(paid,False,True),meta(SYSTEM),*sig];payload=b'\x03'+u(c.revision)+bytes.fromhex(plan['txid'])+u(plan['observed'])
    elif plan['action']=='pause':
        require(c.mode==1 and plan['revision']==c.revision,'not active/stale pause');ks=[meta(d.mint),meta(o.cfg,False,True),*sig];payload=b'\x04'
    else:raise ValueError('unsupported action')
    require(o.sol('isBlockhashValid',blockhash,{'commitment':'finalized','minContextSlot':o.slot})['value'] is True,'expired blockhash');require(o.sol('getBlockHeight',{'commitment':'finalized','minContextSlot':o.slot})<=last_valid_height,'expired height')
    b,order=message(d.program,payer,blockhash,ks,payload);o.finish();return {'message_hex':b.hex(),'required_signers':order,'message_sha256':sha256(b).hexdigest(),'last_valid_block_height':last_valid_height,'blockhash':blockhash,'action':plan['action'],'revision':c.revision,'plan_fingerprint':fingerprint({k:v for k,v in plan.items() if k not in ('btc_tip','bitcoin_tip','solana_slot')}),'broadcast_allowed':False}
