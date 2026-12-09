#!/usr/bin/env python3
"""BET production staging. Never deploys, signs chain transactions or broadcasts.
Key creation is local; independent role enrollment must occur on separate hosts.
"""
import argparse, base64, contextlib, datetime, fcntl, hashlib, json, os, re, stat, sys, tempfile, subprocess, shutil
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric import ed25519, ec
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption
from audit import require, pub, b58, pda, TOKEN, fee, amount
from journal import Journal
from ops.workflow import Requests, request
from ops.inbox import Inbox
from ops.pqc import canonical, run, pubid, seal, MAX
from monitor import atomic_status
from tools.preflight_release import rpc, funding, get, REGISTRY, GENESIS
HASH='906b5b0f2c1145afecff8c94172e3c58675fc6d06dbcf87a07a52b1334d00a37'
BTC='000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f'
ATA='ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL'
ROLES=('recipient','payer','program','mint')
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat()
def private_dir(p):
    p=Path(p);p.mkdir(mode=0o700,exist_ok=True);s=p.lstat();require(stat.S_ISDIR(s.st_mode) and s.st_uid==os.getuid() and not s.st_mode&0o077,'directory is not private');return p
def read_private(p):
    p=Path(p);s=p.lstat();require(stat.S_ISREG(s.st_mode) and s.st_uid==os.getuid() and not s.st_mode&0o077 and s.st_nlink==1,'file is not private');return p.read_bytes()
def write_once(p,b):
    p=Path(p);private_dir(p.parent);fd,t=tempfile.mkstemp(prefix='.new-',dir=p.parent)
    try:
        with os.fdopen(fd,'wb') as f:f.write(b);f.flush();os.fsync(f.fileno())
        os.link(t,p) # refuses overwrite even on concurrent execution
        d=os.open(p.parent,os.O_DIRECTORY);os.fsync(d);os.close(d)
    finally:os.unlink(t)
def once_json(p,obj):
    if p.exists():require(json.loads(read_private(p))==obj,'existing record differs; do not replace')
    else:write_once(p,canonical(obj)+b'\n')
@contextlib.contextmanager
def locked(p):
    fd=os.open(p,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        s=os.fstat(fd);require(stat.S_ISREG(s.st_mode) and s.st_uid==os.getuid() and not s.st_mode&0o077,'unsafe lock');fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);yield
    finally:os.close(fd)
def keyfile(p):
    if not p.exists():
        k=ed25519.Ed25519PrivateKey.generate();seed=k.private_bytes(Encoding.Raw,PrivateFormat.Raw,NoEncryption());pk=k.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw);write_once(p,canonical(list(seed+pk))+b'\n')
    x=json.loads(read_private(p));require(type(x)is list and len(x)==64 and all(type(v)is int and 0<=v<256 for v in x),'invalid Solana keypair');b=bytes(x);k=ed25519.Ed25519PrivateKey.from_private_bytes(b[:32]);require(k.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)==b[32:],'keypair mismatch');return k,b58(b[32:])
def associated(owner,mint):return pda(ATA,pub(owner),pub(TOKEN),pub(mint))
def initialize(root):
    root=private_dir(root)
    with locked(root/'.prepare.lock'):
        keys=private_dir(root/'keys');state=private_dir(root/'state');private_dir(root/'enrollment');private_dir(root/'transport');private_dir(root/'reports');private_dir(root/'tmp')
        if (state/'private-launch-plan.json').exists():require(all((keys/(r+'.json')).is_file() for r in ROLES),'existing identity key missing; restore backup, never replace')
        ids={r:keyfile(keys/(r+'.json'))[1] for r in ROLES};require(len(set(ids.values()))==4,'wallet role collision')
        plan={'schema':1,'network':'solana-mainnet','recipient':ids['recipient'],'payer':ids['payer'],'candidate_program':ids['program'],'candidate_mint':ids['mint'],'candidate_config':pda(ids['program'],b'config',pub(ids['mint'])),'candidate_recipient_ata':associated(ids['recipient'],ids['mint']),'program_sha256':HASH,'initial_supply':0,'mainnet_authorized':False,'identity_published':False}
        once_json(state/'private-launch-plan.json',plan)
        once_json(state/'wallets.json',{'recipient_wallet':ids['recipient'],'deployment_payer':ids['payer'],'initial_bet_supply':0,'recipient_is_not_mint_authority':True,'not_a_request_to_fund':True})
        for cls,name in [(Requests,'requests.db'),(Journal,'intents.db'),(Inbox,'inbox.db')]:x=cls(state/name);x.close()
        if not (state/'ceremony-challenge.json').exists():write_once(state/'ceremony-challenge.json',canonical({'challenge':os.urandom(32).hex(),'candidate_mint':ids['mint'],'candidate_program':ids['program'],'program_sha256':HASH,'network':'solana-mainnet'})+b'\n')
        return json.loads(read_private(state/'wallets.json'))
def btc_key(s):
    require(type(s)is str and re.fullmatch(r'0[23][0-9a-f]{64}',s) is not None,'invalid compressed Bitcoin public key');ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256K1(),bytes.fromhex(s));return s
def public_key(s):require(any(pub(s)),'zero public key');return s
def p2wpkh(k):return '0014'+hashlib.new('ripemd160',hashlib.sha256(bytes.fromhex(btc_key(k))).digest()).hexdigest()
def vault_descriptor(keys):
    keys=sorted(btc_key(k) for k in keys);require(len(keys)==3 and len(set(keys))==3,'need three distinct BTC keys');w=b'\x52'+b''.join(b'\x21'+bytes.fromhex(k) for k in keys)+b'\x53\xae';return 'wsh(sortedmulti(2,'+','.join(keys)+'))','0020'+hashlib.sha256(w).hexdigest()
def load_json(p,limit=2*1024*1024):
    with open(p,'rb') as f:b=f.read(limit+1)
    require(len(b)<=limit,'file exceeds limit');return json.loads(b)
def validate_challenge(c):
    require(set(c)=={'challenge','candidate_mint','candidate_program','program_sha256','network'} and c['network']=='solana-mainnet' and c['program_sha256']==HASH and re.fullmatch('[0-9a-f]{64}',c['challenge']) and c['candidate_mint']!=c['candidate_program'],'invalid ceremony challenge');public_key(c['candidate_mint']);public_key(c['candidate_program']);return c

def operator_init(root,role,btc,challenge):
    require(role in ('operator1','operator2','operator3'),'invalid role');btc_key(btc);c=validate_challenge(load_json(challenge));root=private_dir(root)
    with locked(root/'.operator.lock'):
        keys=private_dir(root/'keys');
        if (root/'public-enrollment.json').exists():require(all((keys/n).is_file() for n in ('attestor.json','kem','sig','kem.pub','sig.pub')),'existing operator key missing; restore backup')
        k,attestor=keyfile(keys/'attestor.json')
        for name,alg in [('kem','ML-KEM-768'),('sig','ML-DSA-65')]:
            path=keys/name
            if not path.exists():write_once(path,run('genpkey','-algorithm',alg))
            read_private(path);pk=run('pkey','-in',path,'-pubout');once=keys/(name+'.pub')
            if once.exists():require(read_private(once)==pk,'PQC key mismatch')
            else:write_once(once,pk)
        payload={'schema':1,'role':role,'challenge':c,'bitcoin_public_key':btc,'solana_attestor':attestor,'kem_public_pem':read_private(keys/'kem.pub').decode('ascii'),'signature_public_pem':read_private(keys/'sig.pub').decode('ascii'),'kem_fingerprint':pubid(keys/'kem.pub','kem'),'signature_fingerprint':pubid(keys/'sig.pub','sig')}
        result={'payload':payload,'attestor_proof':k.sign(canonical(payload)).hex()};once_json(root/'public-enrollment.json',result);return {'role':role,'public_enrollment':str(root/'public-enrollment.json'),'independence_verified':False,'btc_key_control_verified':False}
def validate_enrollment(x,c):
    require(type(x)is dict and set(x)=={'payload','attestor_proof'},'enrollment schema');p=x['payload'];require(set(p)=={'schema','role','challenge','bitcoin_public_key','solana_attestor','kem_public_pem','signature_public_pem','kem_fingerprint','signature_fingerprint'} and p['schema']==1 and p['role'] in ('operator1','operator2','operator3') and p['challenge']==c,'enrollment binding');btc_key(p['bitcoin_public_key']);public_key(p['solana_attestor']);ed25519.Ed25519PublicKey.from_public_bytes(pub(p['solana_attestor'])).verify(bytes.fromhex(x['attestor_proof']),canonical(p))
    with tempfile.TemporaryDirectory() as t:
        for field,kind,fp in [('kem_public_pem','kem','kem_fingerprint'),('signature_public_pem','sig','signature_fingerprint')]:
            pem=p[field];require(type(pem)is str and len(pem)<10000 and pem.startswith('-----BEGIN PUBLIC KEY-----\n') and pem.strip().endswith('-----END PUBLIC KEY-----') and pem.count('-----BEGIN ')==1,'only public PEM allowed');q=Path(t)/kind;q.write_text(pem);require(pubid(q,kind)==p[fp],'PQC fingerprint mismatch')
    return p

def ceremony(root,files,treasury,operating,upgrade,metadata):
    c=validate_challenge(json.loads(read_private(root/'state/ceremony-challenge.json')));plan=json.loads(read_private(root/'state/private-launch-plan.json'));require(c['candidate_mint']==plan['candidate_mint'] and c['candidate_program']==plan['candidate_program'],'plan mismatch');ps=[validate_enrollment(load_json(p),c) for p in files];require(len(ps)==3 and {p['role'] for p in ps}=={'operator1','operator2','operator3'},'three roles required');ps.sort(key=lambda p:p['role'])
    for field in ('bitcoin_public_key','solana_attestor','kem_fingerprint','signature_fingerprint'):require(len({p[field] for p in ps})==3,'duplicate operator key')
    bks=[p['bitcoin_public_key'] for p in ps];require(len(set(bks+[btc_key(treasury),btc_key(operating)]))==5,'BTC role collision');sol=[p['solana_attestor'] for p in ps]+[public_key(upgrade),public_key(metadata)]+[plan[k] for k in ('recipient','payer','candidate_program','candidate_mint','candidate_config')];require(len(set(sol))==len(sol),'Solana role collision')
    desc,spk=vault_descriptor(bks);r={'schema':1,'challenge':c,'operators':ps,'vault':spk,'vault_descriptor':desc,'treasury':p2wpkh(treasury),'operating':p2wpkh(operating),'operating_descriptor':'wpkh('+operating+')','upgrade_authority':upgrade,'metadata_authority':metadata,'independence_verified':False,'btc_key_control_verified':False,'governance_verified':False,'mainnet_authorized':False};once_json(root/'state/ceremony-proposal.json',r);return {'public_keys_validated':True,'role_count':3,'independence_verified':False,'mainnet_authorized':False}

def funding_report(root,seed=1000000,quote=0,call=rpc,registry_get=get):
    plan=json.loads(read_private(root/'state/private-launch-plan.json'));report={'timestamp_utc':now(),'payer':plan['payer'],'recipient':plan['recipient'],'seed_bet_example':seed,'mainnet_authorized':False,'complete_launch_cost':False,'funding_authorized':False}
    try:
        require(call('getGenesisHash',[])==GENESIS,'wrong network');balance=call('getBalance',[plan['payer'],{'commitment':'finalized'}])['value'];require(type(balance)is int and balance>=0,'invalid balance');rent=lambda n:call('getMinimumBalanceForRentExemption',[n,{'commitment':'finalized'}]);r=funding(rent,seed,balance,quote);md=rent(607);require(type(md)is int and md>=0,'invalid metadata rent');r['rows'].append({'account':'metadata rent allowance (607 bytes, local simulation)','bytes':607,'lamports':md});r['conservative_known_cash_envelope_lamports']+=md;r['known_cash_gap_lamports']=max(0,r['conservative_known_cash_envelope_lamports']-balance);r['source']='live public mainnet RPC; metadata size from accepted simulation; published fee schedule previously verified'
        rows=r.get('rows',[]); temporary=sum(x.get('lamports',0) for x in rows if x.get('account')=='temporary loader buffer (conservative extra cash envelope)')
        r['funding_categories']={'permanent_known_account_rent_lamports':sum(x.get('lamports',0) for x in rows)-temporary,'temporary_recoverable_deployment_lamports':temporary,'deployment_transaction_fees_lamports':None,'metadata_and_protocol_fees_lamports':sum(x.get('lamports',0) for x in rows if x.get('account') in ('Metaplex published Create protocol fee (2026-09-29 schedule)','metadata rent allowance (607 bytes, local simulation)')),'governance_accounts_lamports':None,'operator_infrastructure_lamports':None,'bitcoin_node_infrastructure_lamports':None,'initial_bitcoin_reserve_sats':seed,'bitcoin_miner_fee_treasury_sats':None,'meteora_and_quote_liquidity_lamports':quote,'ongoing_monthly_costs':None,'security_and_compliance_costs':None}
        report.update(r);report['payer_balance_lamports']=balance
    except Exception as e:report['rpc_state']='UNAVAILABLE';report['error_type']=type(e).__name__
    try:
        reg=registry_get(REGISTRY);require(reg.get('schema')==1 and reg.get('network')=='solana-mainnet','registry schema');ident=reg.get('identity');report['registry_status']='EMPTY' if ident is None else ('MATCHES_CANDIDATE' if ident.get('mint')==plan['candidate_mint'] and ident.get('program')==plan['candidate_program'] else 'CONFLICT');report['services']=reg.get('services')
    except Exception as e:report['registry_status']='UNAVAILABLE'
    atomic_status(root/'reports/funding.json',report);return report

def readiness(root):
    st=root/'state';plan=json.loads(read_private(st/'private-launch-plan.json'));r={'workspace_prepared':True,'wallets_created_locally':True,'recipient':plan['recipient'],'deployment_payer':plan['payer'],'candidate_identities_reserved_not_created_on_chain':True,'public_enrollment_complete':(st/'ceremony-proposal.json').is_file(),'independence_verified':False,'external_review_verified':False,'production_network_services_active':False,'mainnet_authorized':False,'real_btc_backing_verified':False,'market_active':False,'next':'Verify offline wallet backups; enroll independently controlled operators and node endpoints; complete external review and governance; confirm full funding.'};atomic_status(root/'reports/readiness.json',r);return r

def seed_request(root,config,gross):
    # A registered first issuance request may be created only for the exact published
    # mainnet mint, active controller, independently configured observer and new ATA.
    from settlement_binding import Domain
    from ops.observer import Settings,Observer,data
    from ops.rpc import RPC
    plan=json.loads(read_private(root/'state/private-launch-plan.json'));cer=json.loads(read_private(root/'state/ceremony-proposal.json'));reg=get(REGISTRY);i=reg.get('identity') or {};require(reg.get('schema')==1 and reg.get('network')=='solana-mainnet' and reg.get('stage') in ('identity-published','service-release'),'official identity not published');require(i.get('mint')==plan['candidate_mint'] and i.get('program')==plan['candidate_program'] and i.get('programSha256')==HASH and i.get('upgradeAuthority')==cer['upgrade_authority'],'official mint mismatch')
    c=load_json(config);d=Domain(**c['domain']);require((d.bitcoin_genesis,d.solana_genesis,d.program,d.mint,d.program_sha256)==(BTC,GENESIS,plan['candidate_program'],plan['candidate_mint'],HASH) and c['btc_chain']=='main' and c['program_bytes']==98792 and c['upgrade_authority']==cer['upgrade_authority'],'configuration mismatch')
    s=Settings(d,c['program_bytes'],c['upgrade_authority'],c['btc_chain'],c['epoch'],tuple(bytes.fromhex(x) for x in c['retired_vaults']),c.get('confirmations',6));o=Observer(s,RPC(c['bitcoin_rpc'],'btc',c['bitcoin_cookie']),RPC(c['solana_rpc'],'sol')).start();require(o.supply==0 and o.c.reserve==0 and o.c.epoch==1 and o.c.vault.hex()==cer['vault'] and o.c.treasury.hex()==cer['treasury'] and o.c.operating.hex()==cer['operating'] and tuple(o.c.signers)==tuple(x['solana_attestor'] for x in cer['operators']),'first issuance state mismatch')
    ata=plan['candidate_recipient_ata'];t=data(o.account(ata),TOKEN);require(len(t)==165 and t[:32]==pub(d.mint) and t[32:64]==pub(plan['recipient']) and t[108]==1,'new recipient ATA not initialized');r=request(d,o.c,plan['recipient'],ata,gross,0);o.finish();q=Requests(root/'state/requests.db')
    try:q.add(r)
    finally:q.close()
    return {'request':r,'unsigned_request_only':True,'requires_separate_private_pilot_authorization':True,'no_deposit_or_mint_performed':True}

def mint_plan(root):
    # Read-only unsigned planning after public enrollment; no deployment or signing.
    plan=json.loads(read_private(root/'state/private-launch-plan.json'));cer=json.loads(read_private(root/'state/ceremony-proposal.json'));reg=get(REGISTRY);require(reg.get('schema')==1 and reg.get('network')=='solana-mainnet' and reg.get('identity') is None,'official registry not empty');require(rpc('getGenesisHash',[])==GENESIS,'wrong network')
    b=rpc('getLatestBlockhash',[{'commitment':'finalized'}])['value'];rent=rpc('getMinimumBalanceForRentExemption',[82,{'commitment':'finalized'}]);c={'program':plan['candidate_program'],'mint':plan['candidate_mint'],'payer':plan['payer'],'metadataAuthority':cer['metadata_authority'],'attestors':[x['solana_attestor'] for x in cer['operators']],'vault':cer['vault'],'treasury':cer['treasury'],'operating':cer['operating'],'blockhash':b['blockhash'],'mintRentLamports':rent}
    with tempfile.TemporaryDirectory(dir=root/'tmp') as t:
        q=Path(t)/'input.json';write_once(q,canonical(c));node=shutil.which('node');require(node is not None,'Node required');r=subprocess.run([node,str(Path(__file__).parent/'tools/mint-plan.mjs'),str(q)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30,check=True);v=json.loads(r.stdout)
    require(v['mint']==plan['candidate_mint'] and v['config']==plan['candidate_config'] and v['initial_supply']==0 and v['initial_mode']=='paused' and v['broadcast_allowed'] is False,'mint plan mismatch');v['last_valid_block_height']=b['lastValidBlockHeight'];v['recipient_ata_after_mint']=plan['candidate_recipient_ata'];v['mainnet_authorized']=False;v['review_required']=True;atomic_status(root/'reports/unsigned-mint-plan.json',v);return {'unsigned_plan_saved':True,'packet_bytes':v['packet_bytes'],'initial_supply':0,'mainnet_authorized':False,'expires_at_block_height':v['last_valid_block_height']}

def cli():
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,required=True);sub=p.add_subparsers(dest='action',required=True);sub.add_parser('init');sub.add_parser('status');sub.add_parser('mint-plan');f=sub.add_parser('funding');f.add_argument('--seed-bet',type=int,default=1000000);f.add_argument('--quote-lamports',type=int,default=0);e=sub.add_parser('operator-init');e.add_argument('--role',required=True);e.add_argument('--btc-public-key',required=True);e.add_argument('--challenge',type=Path,required=True);s=sub.add_parser('ceremony');s.add_argument('enrollments',nargs=3,type=Path);s.add_argument('--treasury-btc-key',required=True);s.add_argument('--operating-btc-key',required=True);s.add_argument('--upgrade-authority',required=True);s.add_argument('--metadata-authority',required=True);r=sub.add_parser('seed-request');r.add_argument('--config',type=Path,required=True);r.add_argument('--gross',type=int,required=True);a=p.parse_args()
    if a.action=='init':out=initialize(a.root)
    elif a.action=='operator-init':out=operator_init(a.root,a.role,a.btc_public_key,a.challenge)
    else:
        private_dir(a.root)
        if a.action=='status':out=readiness(a.root)
        elif a.action=='mint-plan':out=mint_plan(a.root)
        elif a.action=='funding':out=funding_report(a.root,a.seed_bet,a.quote_lamports)
        elif a.action=='ceremony':out=ceremony(a.root,a.enrollments,a.treasury_btc_key,a.operating_btc_key,a.upgrade_authority,a.metadata_authority)
        elif a.action=='seed-request':out=seed_request(a.root,a.config,a.gross)
    print(json.dumps(out,sort_keys=True))
if __name__=='__main__':
    try:cli()
    except Exception as e:print('BET_PRODUCTION_BLOCKED',type(e).__name__,str(e) if type(e) is ValueError else 'inspect local configuration',file=sys.stderr);sys.exit(1)
