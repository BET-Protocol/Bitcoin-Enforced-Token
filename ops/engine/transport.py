#!/usr/bin/env python3
"""Operator-local encrypted file handoff; no network listener, automatic signing or broadcast.
Authenticated enrollment files must be independently pinned before exchange.
"""
import argparse,hashlib,json,os,re,sys
from pathlib import Path
from production import private_dir,read_private,load_json,write_once,once_json,validate_enrollment,validate_challenge,locked
from ops.pqc import canonical,pubid,seal,MAX
from ops.inbox import Inbox
from audit import require

def peer(root,path):
    local=load_json(root/'public-enrollment.json');c=validate_challenge(local['payload']['challenge']);me=validate_enrollment(local,c);p=validate_enrollment(load_json(path),c);require(p['role']!=me['role'],'same role');keys=private_dir(root/'keys');require(pubid(keys/'kem','kem',True)==me['kem_fingerprint'] and pubid(keys/'sig','sig',True)==me['signature_fingerprint'],'local identity mismatch');peers=private_dir(root/'peers');pin=peers/(p['role']+'.json');require(pin.exists() and json.loads(read_private(pin))==p,'peer not pinned; authenticate enrollment first');return me,p

def pin(root,path,fingerprint):
    local=load_json(root/'public-enrollment.json');c=validate_challenge(local['payload']['challenge']);me=validate_enrollment(local,c);p=validate_enrollment(load_json(path),c);require(p['role']!=me['role'],'same role');require(hashlib.sha256(canonical(p)).hexdigest()==fingerprint,'out-of-band fingerprint mismatch');peers=private_dir(root/'peers');once_json(peers/(p['role']+'.json'),p);return {'peer':p['role'],'pinned':True,'independent_control_not_proven':True}
def ctx(me,p,kind,proposal,receive=False):
    require(kind in ('issue','settle','pause','payout','reply','coordination') and re.fullmatch('[0-9a-f]{64}',proposal) is not None,'invalid message context');src,dst=(p,me) if receive else (me,p);return '/'.join(('BET-V1',me['challenge']['challenge'],kind,proposal,src['role'],dst['role']))
def peerfiles(root,p):
    d=private_dir(root/'peer-public');out=[]
    for kind,field in [('kem','kem_public_pem'),('sig','signature_public_pem')]:
        f=d/(p['role']+'.'+kind+'.pem');b=p[field].encode('ascii')
        if f.exists():require(read_private(f)==b,'peer key changed')
        else:write_once(f,b)
        out.append(f)
    return out

def main():
    os.umask(0o077);a=argparse.ArgumentParser(description=__doc__);a.add_argument('--root',type=Path,required=True);sub=a.add_subparsers(dest='cmd',required=True)
    s=sub.add_parser('fingerprint');s.add_argument('enrollment',type=Path)
    s=sub.add_parser('pin');s.add_argument('enrollment',type=Path);s.add_argument('fingerprint')
    for cmd in ('seal','receive','read','ack'):
        s=sub.add_parser(cmd);s.add_argument('--peer',type=Path,required=True);s.add_argument('--kind',required=True);s.add_argument('--proposal',required=True)
        if cmd in ('seal','receive'):s.add_argument('file',type=Path)
        else:s.add_argument('message_id')
        if cmd=='ack':s.add_argument('review_result',type=Path)
    a=a.parse_args();root=private_dir(a.root)
    if a.cmd=='fingerprint':
        local=load_json(root/'public-enrollment.json');p=validate_enrollment(load_json(a.enrollment),validate_challenge(local['payload']['challenge']));print(hashlib.sha256(canonical(p)).hexdigest());return
    with locked(root/'.transport.lock'):
        if a.cmd=='pin':r=pin(root,a.enrollment,a.fingerprint)
        else:
            me,p=peer(root,a.peer);kem,sig=peerfiles(root,p);context=ctx(me,p,a.kind,a.proposal,a.cmd!='seal');keys=root/'keys';d=private_dir(root/'messages');out=private_dir(d/'outbox');review=private_dir(d/'review')
            if a.cmd=='seal':
                with open(a.file,'rb') as f:plain=f.read(MAX+1)
                require(len(plain)<=MAX,'payload too large');e=seal(plain,context,kem,keys/'sig');mid=e['header']['id'];path=out/(mid+'.json');write_once(path,canonical(e)+b'\n');r={'encrypted_file':str(path),'message_id':mid,'sent':False}
            else:
                with Inbox(d/'inbox.db') as ib:
                    if a.cmd=='receive':mid,status=ib.receive(load_json(a.file,3*MAX),context,keys/'kem',sig);r={'message_id':mid,'status':status,'ack_is_not_chain_confirmation':True}
                    else:
                        require(re.fullmatch('[0-9a-f]{64}',a.message_id) is not None,'invalid message ID');mid=a.message_id;plain=ib.read(mid,context,keys/'kem',sig)
                        if a.cmd=='read':
                            path=review/(mid+'.payload');
                            if path.exists():require(read_private(path)==plain,'review payload mismatch')
                            else:write_once(path,plain)
                            r={'private_review_file':str(path),'automatic_signing':False}
                        else:
                            with open(a.review_result,'rb') as f:result=f.read(MAX+1)
                            require(len(result)<=MAX,'review result too large');ib.acknowledge(mid,context,plain,hashlib.sha256(result).hexdigest());r={'message_id':mid,'acknowledged':True,'chain_confirmation':False}
    print(json.dumps(r,sort_keys=True))
if __name__=='__main__':
    try:main()
    except Exception as e:print('BET_TRANSPORT_BLOCKED',type(e).__name__,str(e) if type(e) is ValueError else 'inspect private configuration',file=sys.stderr);sys.exit(1)
