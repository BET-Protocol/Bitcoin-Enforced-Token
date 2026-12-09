#!/usr/bin/env python3
"""Operator preflight CLI. Read-only chain access; never signs, broadcasts or deploys."""
import argparse,json,sys
from pathlib import Path
from audit import require
from settlement_binding import Domain
from journal import Journal
from ops.rpc import RPC
from ops.observer import Settings,Observer
from ops.workflow import Requests,request,discover,payout_plan
from ops.approval import build
from ops.psbt import prepare
from ops.recovery import inspect_intents

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',required=True,type=Path);p.add_argument('--store',type=Path,required=True);p.add_argument('--journal',type=Path);sub=p.add_subparsers(dest='action',required=True);sub.add_parser('status');sub.add_parser('recovery');r=sub.add_parser('register');r.add_argument('holder');r.add_argument('token_account');r.add_argument('gross',type=int);r.add_argument('--vout',type=int,default=0);sub.add_parser('discover');i=sub.add_parser('issue-plan');i.add_argument('txid');i.add_argument('vout',type=int);i.add_argument('holder');i.add_argument('token_account');u=sub.add_parser('payout-plan');u.add_argument('miner_fee',type=int);t=sub.add_parser('settlement-plan');t.add_argument('txid');ap=sub.add_parser('approval');ap.add_argument('proposal',type=Path);ps=sub.add_parser('payout-psbt');ps.add_argument('miner_fee',type=int);ps.add_argument('descriptors',type=Path);a=p.parse_args();c=json.loads(a.config.read_text());d=Domain(**c['domain']);s=Settings(d,c['program_bytes'],c['upgrade_authority'],c['btc_chain'],c['epoch'],tuple(bytes.fromhex(x) for x in c['retired_vaults']),c.get('confirmations',6));b=RPC(c['bitcoin_rpc'],'btc',c['bitcoin_cookie']);sol=RPC(c['solana_rpc'],'sol');o=Observer(s,b,sol).start();q=Requests(a.store);j=None
    try:
        if a.action=='status':result=o.inspect()
        elif a.action=='recovery':
            require(a.journal is not None,'durable intent journal required');j=Journal(a.journal);result=inspect_intents(o,j)
        elif a.action=='register':result=request(d,o.c,a.holder,a.token_account,a.gross,a.vout);o.finish();q.add(result)
        elif a.action=='discover':result=discover(o,q.rows())
        elif a.action=='issue-plan':result=o.issue_plan((a.txid,a.vout),a.holder,a.token_account)
        elif a.action=='payout-plan':
            require(a.journal is not None,'durable intent journal required');j=Journal(a.journal);result=payout_plan(o,a.miner_fee,journal=j)
        elif a.action=='settlement-plan':result=o.settlement_plan(a.txid)
        elif a.action=='approval':
            r=json.loads(a.proposal.read_text());action=r['action']
            if action=='issue':plan=o.issue_plan((r['txid'],r['vout']),r['holder'],r['token_account'])
            elif action=='settle':plan=o.settlement_plan(r['txid'])
            elif action=='pause':
                status=o.inspect();require(status['action']=='INCIDENT_REVIEW','no detected incident');plan={'action':'pause','revision':o.c.revision}
            else:raise ValueError('unsupported approval')
            result=build(o,plan,r['payer'],r['signers'],r['blockhash'],r['last_valid_block_height'])
        elif a.action=='payout-psbt':
            require(a.journal is not None,'durable intent journal required');j=Journal(a.journal);plan=payout_plan(o,a.miner_fee,journal=j);result=prepare(o,plan,json.loads(a.descriptors.read_text()))
        if a.action not in ('register','payout-plan'):o.finish()
        print(json.dumps({'result':result,'read_only':True,'mainnet_release_authorized':False},sort_keys=True))
    finally:
        q.close()
        if j:j.close()
if __name__=='__main__':
    try:main()
    except Exception as e:
        # Avoid echoing RPC credentials, request URLs or full remote payloads.
        print('BET_OPERATOR_BLOCKED',type(e).__name__,str(e) if type(e) is ValueError else 'inspect local node and configuration',file=sys.stderr);sys.exit(1)
