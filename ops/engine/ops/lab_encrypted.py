"""Disposable local encrypted handoff harness. Not an independent operator service."""
import hashlib,json,os
from pathlib import Path
from ops.pqc import canonical,run,seal,need
from ops.inbox import Inbox

class LabTransport:
    def __init__(self,root,domain,participants):
        self.root=Path(root);self.root.mkdir(mode=0o700);self.domain=domain;self.count=0
        for role in participants:
            need(role.isalnum(),'role name');p=self.root/role;p.mkdir(mode=0o700)
            for name,alg in [('kem','ML-KEM-768'),('sig','ML-DSA-65')]:
                run('genpkey','-algorithm',alg,'-out',p/name);run('pkey','-in',p/name,'-pubout','-out',p/(name+'.pub'))
    def exchange(self,source,dest,kind,proposal,payload,handler):
        a=self.root/source;b=self.root/dest;ctx=self.domain+'/'+kind+'/'+proposal+'/'+source+'/'+dest
        body=canonical(payload);e=seal(body,ctx,b/'kem.pub',a/'sig');path=b/'inbox.db'
        with Inbox(path) as ib:
            mid,status=ib.receive(e,ctx,b/'kem',a/'sig.pub');need(status=='STORED','new message not stored')
        # Simulated process restart: DB is closed, opened, ciphertext authenticated again.
        with Inbox(path) as ib:
            need(mid in ib.pending(),'lost durable inbox message');plain=ib.read(mid,ctx,b/'kem',a/'sig.pub');need(plain==body,'message changed');need(ib.receive(e,ctx,b/'kem',a/'sig.pub')[1]=='DUPLICATE_PENDING','duplicate not recognized')
            result=handler(json.loads(plain));out=canonical(result)
            reply_ctx=ctx+'/reply';reply=seal(out,reply_ctx,a/'kem.pub',b/'sig')
            ib.acknowledge(mid,ctx,plain,hashlib.sha256(out).hexdigest(),reply)
        with Inbox(path) as ib:
            need(ib.receive(e,ctx,b/'kem',a/'sig.pub')[1]=='ACKNOWLEDGED' and mid not in ib.pending(),'ack lost')
            recovered=ib.reply(mid)
        # Reply ciphertext was committed in the same SQLite transaction as ACK.
        with Inbox(a/'inbox.db') as ib:
            rid,st=ib.receive(recovered,reply_ctx,a/'kem',b/'sig.pub');need(st=='STORED','reply not stored')
        with Inbox(a/'inbox.db') as ib:
            response=ib.read(rid,reply_ctx,a/'kem',b/'sig.pub');need(response==out,'recovered response changed');ib.acknowledge(rid,reply_ctx,response,hashlib.sha256(response).hexdigest())
        self.count+=2;return json.loads(response)
