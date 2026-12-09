"""One independently obtained state observation; never accepts caller-supplied chain balances.
Trusted full-node observations, NOT cross-chain consensus proofs. A caller must control
and validate both nodes, provision an authenticated configuration and validate governance.
"""
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from struct import pack
import base64
from audit import *
from policy import Config,Parent,decode_config,decode_v1_receipt,verified_deposit,verified_payout,cover
from settlement_binding import Domain
from bitcoin_wire import parse_tx
LOADER='BPFLoaderUpgradeab1e11111111111111111111111'
MAIN_BTC='000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f'
FINAL={'commitment':'finalized','encoding':'base64'}

def sats(v):
    require(type(v) in (Decimal,int,str),'nonexact BTC value');d=Decimal(v)*100_000_000;require(d.is_finite() and d==d.to_integral_value(),'fractional satoshi');return amount(int(d),True)

def data(a,owner=None,exe=False):
    require(isinstance(a,dict) and a.get('executable') is exe and (owner is None or a.get('owner')==owner),'account owner/executable mismatch');b=a['data'];require(isinstance(b,list) and len(b)==2 and b[1]=='base64','account encoding');return base64.b64decode(b[0],validate=True)

@dataclass(frozen=True)
class Settings:
    domain:Domain; program_bytes:int; upgrade_authority:str; btc_chain:str; epoch:int; retired:tuple; confirmations:int=6
    def __post_init__(self):
        require(self.btc_chain in ('regtest','signet','test','testnet4','main'),'Bitcoin chain');require(type(self.confirmations)is int and 6<=self.confirmations<=144,'confirmations policy')
        require(type(self.program_bytes)is int and 0<self.program_bytes<2_000_000,'program size');pub(self.upgrade_authority)
        require(type(self.epoch)is int and self.epoch>=1 and len(self.retired)==self.epoch-1 and len(set(self.retired))==len(self.retired),'vault history incomplete')
        require(all(len(s)==34 and s[:2]==b'\0\x20' for s in self.retired),'retired vault script')
        if self.btc_chain=='main':require(self.domain.bitcoin_genesis==MAIN_BTC,'mainnet Bitcoin genesis')

class Observer:
    def __init__(self,settings,btc,sol):self.s=settings;self.d=settings.domain;self.b=btc;self.sol=sol;self.cfg=pda(self.d.program,b'config',pub(self.d.mint))
    def start(self):
        require(self.b('getblockhash',0)==self.d.bitcoin_genesis and self.sol('getGenesisHash')==self.d.solana_genesis,'network pin mismatch')
        bc=self.b('getblockchaininfo');require(bc['chain']==self.s.btc_chain and bc['initialblockdownload'] is False and bc['blocks']==bc['headers'] and not bc['pruned'],'Bitcoin node not fully synchronized / archival');require(self.b('getindexinfo','txindex').get('txindex',{}).get('synced') is True,'Bitcoin txindex unavailable');require(self.sol('getHealth')=='ok','Solana unhealthy')
        self.tip=bc['bestblockhash'];require(self.b('getbestblockhash')==self.tip,'Bitcoin tip changed')
        a=self.sol('getAccountInfo',self.d.program,FINAL);p=data(a['value'],LOADER,True);require(len(p)==36 and p[:4]==pack('<I',2),'unsupported program loader');self.pd=b58(p[4:36]);require(self.pd==pda(LOADER,pub(self.d.program)),'wrong programdata PDA')
        self.keys=[self.d.program,self.pd,self.cfg,self.d.mint];self.snap=self.sol('getMultipleAccounts',self.keys,{**FINAL,'minContextSlot':a['context']['slot']});self.slot=self.snap['context']['slot'];pa,pd,ca,ma=self.snap['value'];require(data(pa,LOADER,True)==p,'program changed');code=data(pd,LOADER);require(len(code)>=45+self.s.program_bytes and code[:4]==pack('<I',3) and code[12]==1 and code[13:45]==pub(self.s.upgrade_authority),'programdata/upgrade authority mismatch');require(sha256(code[45:45+self.s.program_bytes]).hexdigest()==self.d.program_sha256 and not any(code[45+self.s.program_bytes:]),'program binary hash/padding mismatch')
        self.c=decode_config(self.d.program,self.d.mint,self.cfg,ca['owner'],data(ca,self.d.program));self.supply=mint_supply(self.d.program,self.d.mint,ma['owner'],data(ma,TOKEN));require(self.c.epoch==self.s.epoch and self.c.btc_genesis==self.d.bitcoin_genesis and self.c.vault not in self.s.retired,'configuration / history mismatch');return self
    def finish(self):
        a=self.sol('getMultipleAccounts',self.keys,{**FINAL,'minContextSlot':self.slot});require(a['context']['slot']>=self.slot and a['value']==self.snap['value'],'Solana state changed; discard and retry');require(self.b('getbestblockhash')==self.tip,'Bitcoin tip changed; discard and retry')
    def account(self,key):
        pub(key);r=self.sol('getAccountInfo',key,{**FINAL,'minContextSlot':self.slot});require(r['context']['slot']>=self.slot,'stale account context');return r['value']
    def inventory(self,scripts):
        scripts=tuple(scripts);require(scripts and len(set(scripts))==len(scripts),'scan script roles');scan=self.b('scantxoutset','start',[f'raw({s.hex()})' for s in scripts]);require(scan['success'] is True and scan['bestblock']==self.tip,'inconsistent Bitcoin scan');out=[];immature=[];seen=set();total=0
        for x in scan['unspents']:
            point=(x['txid'],x['vout']);outpoint(point);require(point not in seen,'duplicate UTXO');seen.add(point);v=sats(x['amount']);spk=bytes.fromhex(x['scriptPubKey']);require(spk in scripts,'unexpected scan script');total+=v
            u=self.b('gettxout',*point,True);require(u is not None and u['bestblock']==self.tip and sats(u['value'])==v and bytes.fromhex(u['scriptPubKey']['hex'])==spk,'spent or changed UTXO; incident/retry');require(type(u['confirmations'])is int and u['confirmations']>0,'unconfirmed output')
            coin=Coin(point,v,spk);(out if u['confirmations']>=max(self.s.confirmations,100 if u.get('coinbase') else 0) else immature).append(coin)
        require(total==sats(scan['total_amount']),'scan sum mismatch');return sorted(out,key=lambda x:x.point),sorted(immature,key=lambda x:x.point)
    def tx(self,tid):
        outpoint((tid,0));v=self.b('getrawtransaction',tid,True);require(v['txid']==tid and v.get('confirmations',0)>=self.s.confirmations,'transaction not sufficiently confirmed');h=self.b('getblockheader',v['blockhash'],True);require(h['confirmations']>=self.s.confirmations and self.b('getblockhash',h['height'])==v['blockhash'],'transaction not canonical');raw=bytes.fromhex(v['hex']);t=parse_tx(raw);require(t.txid[::-1].hex()==tid,'raw transaction identity');return raw,t
    def parents(self,t):
        out=[]
        for h,i in t.inputs:
            tid=h[::-1].hex();_,p=self.tx(tid);require(i<len(p.outputs),'prevout index');v,s=p.outputs[i];out.append(Parent((tid,i),v,s))
        return out
    def receipts(self):
        r=self.sol('getProgramAccounts',self.d.program,{**FINAL,'withContext':True,'minContextSlot':self.slot,'filters':[{'dataSize':196},{'memcmp':{'offset':8,'bytes':self.d.mint}}]});require(r['context']['slot']>=self.slot,'receipt context stale');pending=[];seen=set()
        for x in r['value']:
            k=x['pubkey'];require(k not in seen,'duplicate receipt');seen.add(k);a=x['account'];receipt,ep,status,tid=decode_v1_receipt(self.d.program,self.d.mint,k,a['owner'],data(a,self.d.program));require(ep<=self.c.epoch,'future epoch receipt')
            if status==0:require(ep==self.c.epoch,'pending retired epoch');pending.append(receipt)
        require(len(pending)<=1 and sum(x.gross for x in pending)==self.c.pending,'pending inventory mismatch');return pending
    def deposit_pda(self,point):return pda(self.d.program,b'deposit',pub(self.d.mint),bytes.fromhex(point[0]),pack('<I',point[1]))
    def inspect(self):
        coins,immature=self.inventory((self.c.vault,*self.s.retired,self.c.operating));reserve=[x for x in coins if x.spk==self.c.vault];old=[x for x in (*coins,*immature) if x.spk in self.s.retired];pending=self.receipts();v=sum(x.sats for x in reserve);liabilities=self.supply+self.c.pending;return {'revision':self.c.revision,'epoch':self.c.epoch,'mode':self.c.mode,'supply':self.supply,'pending':self.c.pending,'recorded_reserve':self.c.reserve,'observed_mature_reserve':v,'coverage_shortfall':max(0,liabilities-v),'recorded_shortfall':max(0,self.c.reserve-v),'retired_outputs':[list(x.point) for x in old],'immature_outputs':[list(x.point) for x in immature if x.spk==self.c.vault],'pending_receipts':[x.key for x in pending],'btc_tip':self.tip,'solana_slot':self.slot,'action':'INCIDENT_REVIEW' if v<max(liabilities,self.c.reserve) or old else 'OBSERVE','mainnet_release_authorized':False}
    def issue_plan(self,point,holder,token_account):
        outpoint(point);pub(holder);a=self.account(token_account);t=data(a,TOKEN);require(len(t)==165 and t[:32]==pub(self.d.mint) and t[32:64]==pub(holder) and t[108]==1,'wrong recipient token account');require(self.account(self.deposit_pda(point)) is None,'deposit replay');coins,immature=self.inventory((self.c.vault,*self.s.retired));require(not any(x.spk in self.s.retired for x in (*coins,*immature)),'late retired-vault deposit');res=[x for x in coins if x.spk==self.c.vault];matching=[x for x in res if x.point==point];require(len(matching)==1,'deposit not confirmed/unspent');raw,tx=self.tx(point[0]);p=verified_deposit(self.d,self.c,holder,point[1],raw,self.parents(tx),matching[0],self.s.retired);p['observed']=cover(self.c,self.supply+p['gross'],res,expected=self.c.reserve+p['gross']);return {**p,'action':'issue','token_account':token_account,'deposit_pda':self.deposit_pda(point),'program':self.d.program,'mint':self.d.mint,'btc_tip':self.tip,'solana_slot':self.slot}
    def settlement_plan(self,tid):
        pending=self.receipts();require(len(pending)==1,'no outstanding redemption');r=pending[0];raw,t=self.tx(tid);parents=[Coin(x.point,x.sats,x.spk) for x in self.parents(t)];res=verified_payout(self.d,self.c,r,self.c.epoch,0,raw,parents);paid=pda(self.d.program,b'paid',pub(self.d.mint),bytes.fromhex(tid));require(self.account(paid) is None,'payout replay');coins,immature=self.inventory((self.c.vault,*self.s.retired));require(not any(x.spk in self.s.retired for x in (*coins,*immature)),'late retired-vault deposit');obs=sum(x.sats for x in coins if x.spk==self.c.vault);require(self.supply<=self.c.reserve-r.gross<=obs,'post-payout reserve shortfall');return {**res,'action':'settle','revision':self.c.revision,'epoch':self.c.epoch,'observed':obs,'program':self.d.program,'mint':self.d.mint,'paid_pda':paid,'btc_tip':self.tip,'solana_slot':self.slot}
