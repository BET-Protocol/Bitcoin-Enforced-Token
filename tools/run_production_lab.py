#!/usr/bin/env python3
"""Fresh regtest/localnet integration of the read-only operator stack. Normal-delay binary.
Disposable keys only; no mainnet operations or independent custody claim.
"""
import os,sys,json,subprocess,random,socket,tempfile,time,signal,shutil,hashlib,urllib.request
from decimal import Decimal
from pathlib import Path
# Reuse the accepted server laboratory and its pinned normal-delay source; the
# coordinator under test is imported from the installed runtime below.
ROOT=Path('/home/deploy/BET/BET-V1-launch-gate');sys.path.insert(0,str(ROOT))
# The accepted launch-gate contains the chain observer; the canonical repo
# carries the hardened PSBT verifier under ops/engine for production reuse.
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ops/engine'))
from policy import *
from bitcoin_wire import h256
from settlement_binding import marker
from journal import Journal
from ops.rpc import RPC
from ops.observer import Settings,Observer
from ops.workflow import Requests,request,discover,payout_plan,same_proposal,domain_id
from ops.approval import build
from ops.psbt import prepare
from ops.recovery import inspect_intents
from ops.psbt_finalize import validate_share,finalize
from ops.lab_encrypted import LabTransport
sys.path.insert(0,'/usr/local/lib/bet-coordinator')
from coordinator import Store,Worker

def report(tag,**kw):print(tag,json.dumps(kw,sort_keys=True),flush=True)
def ports():
    for _ in range(80):
        p=random.SystemRandom().randrange(19000,30000);held=[]
        try:
            for i in range(p,p+64):
                for typ in (socket.SOCK_STREAM,socket.SOCK_DGRAM):
                    s=socket.socket(socket.AF_INET,typ);held.append(s);s.bind(('0.0.0.0',i))
            return p
        except OSError:pass
        finally:
            for s in held:s.close()
    raise RuntimeError('port range unavailable')
def wif(secret):
    raw=b'\xef'+bytes.fromhex(secret)+b'\x01';return b58(raw+h256(raw)[:4])
def sat(v):
    require(type(v) in (Decimal,int),'nonexact amount');x=Decimal(v)*100000000;require(x==x.to_integral_value(),'fractional sat');return int(x)
def btcstr(v):return format(Decimal(v)/100000000,'.8f')

def replacement_branch(rpc, miner, last, report):
    """Build the accepted bounded replacement branch on disposable regtest."""
    require(rpc('getblockchaininfo')['chain']=='regtest','not regtest')
    old=rpc('getblockcount'); orphan=rpc('getrawtransaction',last,True)['blockhash']
    rpc('invalidateblock',orphan); fork=rpc('getblockcount')
    require(1 <= old-fork <= 144,'unexpected rollback depth')
    for _ in range(old-fork+1):
        before=rpc('getbestblockhash'); h=rpc('generateblock',miner,[])['hash']; block=rpc('getblock',h,1)
        require(block['previousblockhash']==before and block['confirmations']>=1 and len(block['tx'])==1 and last not in block['tx'],'replacement block not coinbase-only')
    require(rpc('getblockcount')==old+1,'replacement height mismatch')
    require(rpc('getblockheader',orphan,True)['confirmations']==-1,'orphan block still active')
    require(rpc('gettxout',last,0,False) is None,'orphan deposit returned to confirmed UTXO set')
    report('PASS_OPS_REORG_REPLACEMENT_BRANCH',old_height=old,fork_height=fork,new_height=old+1)

def main():
    base=Path('/home/deploy/BET');require(ROOT.is_relative_to(base),'server lab must remain in BET')
    for t in ('bitcoind','bitcoin-cli','solana-test-validator','node'):require(shutil.which(t),f'missing {t}')
    require(int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))>=4*1024*1024,'memory guard <4 GiB')
    binary=base/'BET-V1-candidate/build/candidate/bet_gate.so';require(binary.is_file(),'candidate binary missing');digest=hashlib.sha256(binary.read_bytes()).hexdigest();require(digest=='906b5b0f2c1145afecff8c94172e3c58675fc6d06dbcf87a07a52b1334d00a37' and binary.stat().st_size==98792,'wrong normal-delay binary')
    program=b58(hashlib.sha256(b'BET-V1-regtest-localnet-only').digest());os.umask(0o077);parent=base/'lab-runs';parent.mkdir(exist_ok=True);lab=Path(tempfile.mkdtemp(prefix='bet-ops-',dir=parent));print('LAB_PATH',lab,flush=True)
    coordinator=Store(lab/'coordinator.db'); worker=Worker(lab,coordinator)
    def cevent(ident,event,evidence):
        coordinator.enqueue(ident,event,{'verified':True,**evidence})
        require(worker.process_commands()==1,'coordinator command not applied')
    bt=lab/'btc';bt.mkdir();state=lab/'solana-private.json';arg=lab/'instruction.json';p=ports();procs=[];logs=[]
    opts=['-regtest',f'-datadir={bt}',f'-rpcport={p}']
    def start(cmd,name):
        f=(lab/name).open('w');logs.append(f);q=subprocess.Popen(cmd,cwd=lab,stdout=f,stderr=subprocess.STDOUT,start_new_session=True);procs.append(q);return q
    def rpc(method,*args,wallet=False):
        cmd=['bitcoin-cli',*opts]+(['-rpcwallet=betlab'] if wallet else [])+[method]+[v if isinstance(v,str) else json.dumps(v,separators=(',',':')) for v in args]
        try:r=subprocess.check_output(cmd,text=True,stderr=subprocess.PIPE,timeout=90).strip()
        except subprocess.CalledProcessError as e:raise RuntimeError(f'Bitcoin RPC {method} failed ({e.returncode})'+('' if method.startswith('sign') else ': '+e.stderr.strip())) from None
        if not r:return None
        try:return json.loads(r,parse_float=Decimal)
        except json.JSONDecodeError:return r
    def node(action,data=None):
        cmd=['node',str(ROOT/'tools/client.mjs'),action,str(state),str(p+1),program]
        if data is not None:arg.write_text(json.dumps(data));cmd.append(str(arg))
        return json.loads(subprocess.check_output(cmd,text=True,timeout=300))
    def wait(q,probe,label):
        for _ in range(180):
            require(q.poll() is None,label+' exited')
            try:
                if probe():return
            except (OSError,RuntimeError,ValueError,subprocess.TimeoutExpired):pass
            time.sleep(1)
        raise RuntimeError(label+' not ready')
    def health():
        req=urllib.request.Request(f'http://127.0.0.1:{p+1}',data=b'{"jsonrpc":"2.0","id":1,"method":"getHealth"}',headers={'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=2) as r:return json.load(r).get('result')=='ok'
    def tx(tid):
        v=rpc('getrawtransaction',tid,True);require(v['txid']==tid and v.get('confirmations',0)>=6,'unconfirmed transaction');h=rpc('getblockheader',v['blockhash'],True);require(h['confirmations']>=6 and rpc('getblockhash',h['height'])==v['blockhash'],'noncanonical transaction');raw=bytes.fromhex(v['hex']);r=parse_tx(raw);require(r.txid[::-1].hex()==tid,'raw txid mismatch');return raw,r
    def parents(t):
        out=[]
        for h,i in t.inputs:
            tid=h[::-1].hex();_,r=tx(tid);require(i<len(r.outputs),'invalid parent index');v,s=r.outputs[i];out.append(Parent((tid,i),v,s))
        return out
    def inventory(spk):
        before=rpc('getbestblockhash');s=rpc('scantxoutset','start',[f'raw({spk.hex()})']);require(s['success'] and s['bestblock']==before,'inconsistent reserve scan');out=[]
        for v in s['unspents']:
            u=rpc('gettxout',v['txid'],v['vout'],True);require(u and u['bestblock']==before and u['confirmations']>=6,'spent/immature reserve');require(sat(u['value'])==sat(v['amount']) and bytes.fromhex(u['scriptPubKey']['hex'])==spk,'reserve mismatch');out.append(Coin((v['txid'],v['vout']),sat(u['value']),spk))
        require(sum(c.sats for c in out)==sat(s['total_amount']) and rpc('getbestblockhash')==before,'reserve changed');return out
    def total(spk):return sum(c.sats for c in inventory(spk))
    def vault(keys):
        v=rpc('createmultisig',2,[k['pub'] for k in keys],'bech32');spk=bytes.fromhex(rpc('validateaddress',v['address'])['scriptPubKey']);require(spk==b'\x00\x20'+hashlib.sha256(bytes.fromhex(v['redeemScript'])).digest(),'vault descriptor mismatch');return v,spk
    def address(label):
        a=rpc('getnewaddress',label,'bech32',wallet=True);return a,bytes.fromhex(rpc('validateaddress',a)['scriptPubKey'])
    def fund_test(outputs,minimum):
        # Only freshly mined lab-wallet funds; do not spend reserve or collected fees.
        choices=[u for u in rpc('listunspent',6,9999999,[miner],False,wallet=True)
                 if u['spendable'] and u['safe'] and u.get('address')==miner and sat(u['amount'])>=minimum+10000]
        require(bool(choices),'no eligible mature miner funding output')
        u=max(choices,key=lambda x:sat(x['amount']))
        point={'txid':u['txid'],'vout':u['vout']}
        raw=rpc('createrawtransaction',[point],outputs)
        funded=rpc('fundrawtransaction',raw,{'add_inputs':False,'changeAddress':miner,'changePosition':len(outputs),'fee_rate':2},False,wallet=True)['hex']
        expected=((bytes.fromhex(u['txid'])[::-1],u['vout']),)
        require(parse_tx(bytes.fromhex(funded)).inputs==expected,'unexpected test funding input')
        signed=rpc('signrawtransactionwithwallet',funded,wallet=True)
        require(signed['complete'],'test funding signature')
        require(parse_tx(bytes.fromhex(signed['hex'])).inputs==expected,'test funding input changed')
        return rpc('sendrawtransaction',signed['hex'])
    def sign_vault(unsigned,keys,v,witness,coins):
        prev=[{'txid':c.point[0],'vout':c.point[1],'scriptPubKey':v.hex(),'witnessScript':witness,'amount':btcstr(c.sats)} for c in coins]
        # Bitcoin Core accepts string amounts for prevtxs.
        one=rpc('signrawtransactionwithkey',unsigned,[wif(keys[0]['secret'])],prev);require(not one['complete'],'one vault signer accepted');single=rpc('signrawtransactionwithwallet',one['hex'],prev,wallet=True);require(not single['complete'] and not rpc('testmempoolaccept',[single['hex']])[0]['allowed'],'one signer accepted');two=rpc('signrawtransactionwithkey',unsigned,[wif(k['secret']) for k in keys[:2]],prev);signed=rpc('signrawtransactionwithwallet',two['hex'],prev,wallet=True);require(signed['complete'] and rpc('testmempoolaccept',[signed['hex']])[0]['allowed'],'threshold spend rejected');return bytes.fromhex(signed['hex'])
    def private_rpc(method,*args):
        require(method=='descriptorprocesspsbt','private RPC method')
        require(rpc('getblockchaininfo')['chain']=='regtest','private RPC not regtest')
        cmd=['bitcoin-cli',*opts,'-stdin',method]
        payload=''.join((v if isinstance(v,str) else json.dumps(v,separators=(',',':')))+'\n' for v in args)
        q=subprocess.run(cmd,input=payload,text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=60)
        require(q.returncode==0,'private regtest PSBT RPC failed')
        return json.loads(q.stdout,parse_float=Decimal)
    try:
        ident=node('prepare');bk=node('btc-keys');temp=json.loads(state.read_text());authority=temp['payer']['pub'];b=start(['bitcoind',*opts,'-server=1','-listen=0','-connect=0','-dnsseed=0','-discover=0','-rpcbind=127.0.0.1','-rpcallowip=127.0.0.1','-dbcache=64','-maxmempool=32','-txindex=1','-printtoconsole=1'],'bitcoin.log');wait(b,lambda:rpc('getblockchaininfo')['chain']=='regtest','Bitcoin');require(rpc('getblockcount')==0,'not fresh regtest');rpc('createwallet','betlab');miner,_=address('miner');rpc('generatetoaddress',101,miner)
        v,spk=vault(bk);treasury,tspk=address('treasury');operating,ospk=address('operating');destination,dspk=address('recipient');btcgen=rpc('getblockhash',0)
        q=start(['solana-test-validator','--ledger',str(lab/'ledger'),'--rpc-port',str(p+1),'--faucet-port',str(p+3),'--gossip-port',str(p+4),'--dynamic-port-range',f'{p+5}-{p+63}','--bind-address','127.0.0.1','--upgradeable-program',program,str(binary),authority],'solana.log');wait(q,health,'Solana')
        st=node('init',dict(btc_genesis=btcgen,vault=spk.hex(),treasury=tspk.hex(),operating=ospk.hex()));d=Domain(btcgen,st['genesis'],program,ident['mint'],digest);transport=LabTransport(lab/'encrypted',domain_id(d),['coordinator','attestor0','attestor1','payer']);report('PASS_OPS_LAB_INITIALIZATION',**st)
        # RPC clients are separate instances; all nodes and keys are still on one lab host.
        settings=Settings(d,98792,authority,'regtest',1,())
        sol=RPC(f'http://127.0.0.1:{p+1}','sol')
        cookie=bt/'regtest/.cookie'
        def observer():
            return Observer(settings,RPC(f'http://127.0.0.1:{p}','btc',cookie),RPC(f'http://127.0.0.1:{p+1}','sol')).start()
        def lab_verify(event,evidence):
            o=observer()
            try:
                if event in ('deposit_observed','deposit_approval_ready'): o.tx(evidence['deposit_txid'])
                elif event=='payout_broadcast': require(o.b('getrawtransaction',evidence['txid'],True).get('txid')==evidence['txid'],'Bitcoin broadcast identity')
                elif event in ('btc_finalized','settlement_ready','redemption_completed'): o.tx(evidence['txid'])
                elif event in ('issuance_authorized','issuance_submitted','issuance_finalized'):
                    s=o.sol('getSignatureStatuses',[evidence['signature']],{'searchTransactionHistory':True})['value'][0]
                    require(s and s.get('err') is None and s.get('confirmationStatus')=='finalized','Solana evidence not finalized')
                if event not in ('payout_broadcast','btc_finalized','settlement_ready'): require(o.inspect()['action']!='INCIDENT_REVIEW' or event=='incident_suspended','reserve incident evidence')
            finally:o.finish()
        worker.verifier=lab_verify
        def snapshot():
            o=observer();st=o.inspect();o.finish();return st
        def wait_index():
            for _ in range(180):
                ix=rpc('getindexinfo','txindex').get('txindex',{});
                if ix.get('synced') and ix.get('best_block_height')==rpc('getblockcount'):return
                time.sleep(1)
            raise RuntimeError('txindex not synchronized')
        wait_index();z=snapshot();require(z['supply']==z['recorded_reserve']==z['observed_mature_reserve']==0,'initial snapshot mismatch');report('PASS_OPS_PINNED_NORMAL_BINARY',sha256=digest,**z)
        def chain_write(method,*params):
            # Fresh isolated lab only; the production read-only RPC allowlist is unchanged.
            require(sol('getGenesisHash')==d.solana_genesis and not d.solana_genesis.startswith(('5eykt4Us','EtWTRABZa','4uhcVJyU')) and rpc('getblockchaininfo')['chain']=='regtest','lab network guard')
            req=urllib.request.Request(f'http://127.0.0.1:{p+1}',data=json.dumps({'jsonrpc':'2.0','id':1,'method':method,'params':params}).encode(),headers={'Content-Type':'application/json'})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=30) as f:out=json.load(f)
            require(out.get('error') is None and 'result' in out,'local transaction failed');return out['result']
        def approve(action,rebuild):
            # Every lab attestor rebuilds a proposal from a separate read-only RPC client.
            # Shared node/host is not equivalent to independent production operators.
            bh=sol('getLatestBlockhash',{'commitment':'finalized'})['value'];payer=temp['payer']['pub'];keys=[k['pub'] for k in temp['keys'][:(1 if action=='pause' else 2)]]
            plans=[];bundles=[]
            for _ in keys:
                o=observer();plan=rebuild(o);plans.append(plan);bundles.append(build(o,plan,payer,keys,bh['blockhash'],bh['lastValidBlockHeight']))
            require(all(same_proposal(plans[0],x) for x in plans) and all(x==bundles[0] for x in bundles),'attestor plans differ')
            bundle=bundles[0];bfile=lab/'approval.json';sfile=lab/'detached.json';bfile.write_text(json.dumps(bundle));sigs={}
            for signer in bundle['required_signers']:
                role='payer' if signer==payer else 'attestor'+str(keys.index(signer))
                def sign_checked(received):
                    require(received==bundle,'encrypted proposal differs from rebuilt proposal')
                    return json.loads(subprocess.check_output(['node',str(ROOT/'tools/lab_detached.mjs'),str(state),str(bfile),signer],text=True,timeout=30))
                share=transport.exchange('coordinator',role,'sol-proposal',bundle['message_sha256'],bundle,sign_checked)
                require(set(share)=={signer},'encrypted signer response identity mismatch');sigs.update(share)
            sfile.write_text(json.dumps(sigs));raw=json.loads(subprocess.check_output(['node',str(ROOT/'ops/assemble.mjs'),str(bfile),str(sfile)],text=True,timeout=30))['transaction_base64']
            sig=chain_write('sendTransaction',raw,{'encoding':'base64','preflightCommitment':'finalized'})
            for _ in range(240):
                a=sol('getSignatureStatuses',[sig],{'searchTransactionHistory':True})['value'][0]
                if a and a.get('err'):raise RuntimeError('approval rejected on chain')
                if a and a.get('confirmationStatus')=='finalized':return sig
                time.sleep(.25)
            raise RuntimeError('approval finality timeout')
        account=temp['account']['pub'];holder=ident['holder']
        def registered_deposit(gross):
            o=observer();r=request(d,o.c,holder,account,gross);o.finish();q=Requests(lab/'requests.db');q.add(r);q.close()
            cop=coordinator.create('deposit',holder,{'amount':gross,'token_account':account,'vout':0,'mint':ident['mint']},'lab-'+r['request_id'])
            tid=fund_test([{v['address']:btcstr(gross)},{'data':r['marker'][4:]},{treasury:btcstr(r['fee'])}],gross+r['fee']);rpc('generatetoaddress',6,miner);wait_index()
            o=observer();q=Requests(lab/'requests.db');found=discover(o,q.rows());q.close();o.finish();require(any(x['point']==[tid,0] and x['request_id']==r['request_id'] for x in found['candidates']),'registered deposit not found')
            cevent(cop['id'],'deposit_observed',{'source':'strict-observer','deposit_txid':tid})
            cevent(cop['id'],'deposit_approval_ready',{'source':'strict-observer','deposit_txid':tid,'request_id':r['request_id']})
            def rebuild(o):return o.issue_plan((tid,0),holder,account)
            sig=approve('issue',rebuild);cevent(cop['id'],'issuance_authorized',{'source':'finalized-attestor-approval','signature':sig});st=snapshot();o=observer();require(o.account(o.deposit_pda((tid,0))) is not None,'missing permanent deposit receipt');o.finish();cevent(cop['id'],'issuance_submitted',{'source':'finalized-solana-observation','signature':sig});cevent(cop['id'],'issuance_finalized',{'source':'deposit-receipt-and-supply-reconciliation','signature':sig});cevent(cop['id'],'deposit_completed',{'source':'finalized-issuance'});report('PASS_OPS_DISCOVERY_DETACHED_ISSUE',gross=gross,signature=sig,coordinator_operation=cop['id'],**st);return tid
        first=registered_deposit(1000000);require(snapshot()['supply']==1000000,'issuance supply')
        nonce=hashlib.sha256(b'BET operations lab redemption'+pub(holder)).hexdigest();rop=coordinator.create('redeem',holder,{'amount':300000,'destination_script':dspk.hex(),'holder':holder,'mint':ident['mint'],'nonce':nonce},'lab-redemption-'+nonce);burned=node('burn',dict(nonce=nonce,gross=300000,destination=dspk.hex()));require(burned['pending']==300000,'burn receipt');cevent(rop['id'],'redemption_observed',{'source':'finalized-solana-burn','nonce':nonce});cevent(rop['id'],'redemption_approval_ready',{'source':'finalized-receipt-observation','nonce':nonce})
        op=fund_test([{operating:btcstr(2000)}],2000);rpc('generatetoaddress',6,miner);wait_index()
        # Separate local journal files, reopened for recovery. No production key service.
        plans=[];psbts=[];vault_descriptor='wsh(multi(2,'+','.join(k['pub'] for k in bk)+'))';op_descriptor='wpkh('+rpc('getaddressinfo',operating,wallet=True)['pubkey']+')';cevent(rop['id'],'payout_prepared',{'source':'independent-observer-payout-plan'})
        descriptors=[rpc('getdescriptorinfo',x)['descriptor'] for x in (vault_descriptor,op_descriptor)]
        for k in range(2):
            o=observer();j=Journal(lab/f'operator-{k}.db');plan=payout_plan(o,2000,journal=j);j.close();psbt=prepare(o,plan,descriptors);plans.append(plan);psbts.append(psbt)
            j=Journal(lab/f'operator-{k}.db');o=observer();recovery=inspect_intents(o,j);j.close();require(len(recovery)==1 and recovery[0]['state']=='UNKNOWN_NEVER_REPLACE_AUTOMATICALLY','unknown payout recovery')
        require(same_proposal(plans[0],plans[1]) and psbts[0]['psbt']==psbts[1]['psbt'],'payout disagreement');plan=plans[0];cevent(rop['id'],'payout_authorized',{'source':'two-independent-proposal-reconciliation','proposal_sha256':hashlib.sha256(psbts[0]['psbt'].encode()).hexdigest()});report('PASS_OPS_PSBT_AND_RESTART_LOCK',txid=plan['txid'],miner_fee=plan['miner_fee_sats'])
        # Native PSBT shares: two disposable vault roles plus the operating
        # wallet each sign a separately validated copy. Secrets remain in the
        # disposable regtest wallet and are never used by production services.
        original=psbts[0]['psbt'];opkey=rpc('getaddressinfo',operating,wallet=True)['pubkey'];tx=parse_tx(bytes.fromhex(plan['raw_hex']));roles=[]
        for h,i in tx.inputs:
            u=rpc('gettxout',h[::-1].hex(),i,True);require(u is not None,'PSBT input disappeared');roles.append(bytes.fromhex(u['scriptPubKey']['hex']))
        shares=[]
        for k in range(2):
            key=bk[k]['pub'];private=vault_descriptor.replace(key,wif(bk[k]['secret']))
            part=private_rpc('descriptorprocesspsbt',original,[private],'ALL',False,False)['psbt']
            validate_share(rpc,original,part,[{key} if x==spk else set() for x in roles]);shares.append(part)
        part=rpc('walletprocesspsbt',original,True,'ALL',False,False,wallet=True)['psbt']
        validate_share(rpc,original,part,[{opkey} if x==ospk else set() for x in roles]);shares.append(part)
        require(not rpc('finalizepsbt',rpc('combinepsbt',[shares[0],shares[2]]))['complete'],'one vault signer accepted')
        require(not rpc('finalizepsbt',rpc('combinepsbt',shares[:2]))['complete'],'operating signature missing accepted')
        raw=finalize(rpc,original,shares,plan);require(parse_tx(raw).txid[::-1].hex()==plan['txid'],'signed payout changed');tid=rpc('sendrawtransaction',raw.hex());require(tid==plan['txid'],'broadcast payout mismatch');cevent(rop['id'],'payout_broadcast',{'source':'native-psbt-threshold-finalization','txid':plan['txid'],'proposal_sha256':hashlib.sha256(original.encode()).hexdigest()});rpc('generatetoaddress',6,miner);wait_index();cevent(rop['id'],'btc_finalized',{'source':'bitcoin-node-broadcast','txid':tid})
        for k in range(2):
            j=Journal(lab/f'operator-{k}.db');recovery=inspect_intents(observer(),j);j.close();require(recovery[0]['state']=='CONFIRMED_AWAITING_SETTLEMENT','confirmed recovery')
        cevent(rop['id'],'settlement_ready',{'source':'bitcoin-finality','txid':tid});sig=approve('settle',lambda o:o.settlement_plan(tid));st=snapshot();require(st['supply']==st['recorded_reserve']==st['observed_mature_reserve']==700000 and st['pending']==0 and total(tspk)==3900,'post-settlement state');cevent(rop['id'],'redemption_completed',{'source':'finalized-solana-settlement','signature':sig,'txid':tid});report('PASS_OPS_DETACHED_SETTLEMENT',signature=sig,treasury_sats=3900,coordinator_operation=rop['id'],psbt_native_detached_signing=True,**st)
        for k in range(2):
            j=Journal(lab/f'operator-{k}.db');recovery=inspect_intents(observer(),j);j.close();require(recovery[0]['state']=='SETTLED','settled recovery')
        last=registered_deposit(200000);require(snapshot()['supply']==900000,'second issuance');replacement_branch(rpc,miner,last,report);wait_index();st=snapshot();require(st['action']=='INCIDENT_REVIEW' and st['coverage_shortfall']==200000,'reorg detection');
        def pause(o):
            st=o.inspect();require(st['action']=='INCIDENT_REVIEW','no incident');return {'action':'pause','revision':o.c.revision}
        sig=approve('pause',pause);st=snapshot();require(st['mode']==0 and st['coverage_shortfall']==200000,'pause failed');report('PASS_OPS_REORG_OBSERVED_AND_PAUSED',signature=sig,**st)
        report('COMPLETE_OPS_LOCAL_LIFECYCLE',normal_delay_binary=True,mainnet=False,independent_operators=False,psbt_proposal_tested=True,psbt_native_detached_signing=True,pqc_operator_exchange_tested=True,pqc_live_integration=False,coordinator_integrated=True,**st)
    finally:
        coordinator.close()
        for q in reversed(procs):
            if q.poll() is None:
                try:os.killpg(q.pid,signal.SIGTERM);q.wait(30)
                except subprocess.TimeoutExpired:os.killpg(q.pid,signal.SIGKILL);q.wait()
                except ProcessLookupError:pass
        for f in logs:f.close()
        state.unlink(missing_ok=True);arg.unlink(missing_ok=True);(lab/'approval.json').unlink(missing_ok=True);(lab/'detached.json').unlink(missing_ok=True)
        for path in (bt,lab/'ledger'):
            if path.exists():shutil.rmtree(path)
        print('LAB_LOGS_RETAINED',lab,flush=True)
if __name__=='__main__':
    def stop(signum,frame):raise SystemExit(128+signum)
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    try:main()
    except Exception as e:print('FAIL',type(e).__name__,str(e),file=sys.stderr);sys.exit(1)
