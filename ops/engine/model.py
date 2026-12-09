"""Independent transition model for the on-chain candidate. Not a chain execution."""
from dataclasses import dataclass,field
from audit import amount,fee,require,MAX
DELAY=216000
@dataclass
class Model:
    mint:str='same-mint';keys:tuple=('A','B','C');vault:str='old-vault';epoch:int=1
    mode:int=0;revision:int=0;reserve:int=0;supply:int=0;pending:int=0
    deposits:set=field(default_factory=set);receipts:dict=field(default_factory=dict);payouts:set=field(default_factory=set);proposal:tuple|None=None
    def auth(self,signers,minimum=2,keys=None):
        k=self.keys if keys is None else keys;require(len(k)==len(set(k))==3 and len(set(signers)&set(k))>=minimum,'quorum')
    def rev(self,r):require(r==self.revision,'stale revision')
    def coverage(self,supply,pending,reserve,observed):
        for a in (supply,pending,reserve,observed):amount(a,True)
        require(supply+pending<=reserve<=observed,'coverage')
    def step(self):self.revision+=1
    def resume(self,r,obs,sigs):
        self.rev(r);self.auth(sigs);require(self.mode==0 and self.pending==0,'not resumable');self.coverage(self.supply,0,self.reserve,obs);self.mode=1;self.step()
    def pause(self,sigs):
        self.auth(sigs,1);require(self.mode!=2,'cancel proposal first');self.mode=0;self.step()
    def issue(self,r,point,v,obs,sigs):
        self.rev(r);self.auth(sigs);amount(v);require(fee(v)>=330 and v-fee(v)>=330 and self.mode==1 and self.pending==0 and point not in self.deposits,'issue denied')
        self.coverage(self.supply+v,0,self.reserve+v,obs);self.reserve+=v;self.supply+=v;self.deposits.add(point);self.step()
    def burn(self,r,receipt,v,owner=True):
        self.rev(r);amount(v);require(owner and self.mode==1 and self.pending==0 and receipt not in self.receipts and fee(v)>=330 and v-fee(v)>=330 and v<=self.supply<=self.reserve,'burn denied');self.supply-=v;self.pending=v;self.receipts[receipt]=(self.epoch,v,None);self.step()
    def settle(self,r,receipt,txid,obs,sigs):
        self.rev(r);self.auth(sigs);require(receipt in self.receipts and txid not in self.payouts,'unknown/replayed payout');epoch,v,paid=self.receipts[receipt];require(self.mode!=2 and epoch==self.epoch and v==self.pending and v>0 and paid is None,'settlement denied');self.coverage(self.supply,0,self.reserve-v,obs);self.reserve-=v;self.pending=0;self.payouts.add(txid);self.receipts[receipt]=(epoch,v,txid);self.step()
    def propose(self,r,vault,keys,obs,slot,sigs):
        self.rev(r);self.auth(sigs);require(self.mode==0 and self.pending==0 and vault!=self.vault and len(keys)==len(set(keys))==3,'proposal denied');self.coverage(self.supply,0,self.reserve,obs);self.proposal=(vault,keys,slot+DELAY);self.mode=2;self.step()
    def activate(self,r,newobs,oldobs,slot,sigs):
        self.rev(r);require(self.mode==2 and self.proposal and self.pending==0,'no migration');vault,keys,at=self.proposal;self.auth(sigs);self.auth(sigs,keys=keys);require(slot>=at and oldobs==0,'migration not ready');self.coverage(self.supply,0,self.reserve,newobs);self.vault=vault;self.keys=keys;self.epoch+=1;self.mode=0;self.proposal=None;self.step()
    def cancel(self,r,sigs):
        self.rev(r);self.auth(sigs,1);require(self.mode==2,'no migration');self.proposal=None;self.mode=0;self.step()
