//! BET V1.1 threshold-attested controller. No Bitcoin consensus enforcement.
//! V1.1: many concurrent redemptions (pending = running total), 5,000-sat minimum,
//! user burns need no revision, settle is per payout output (txid, vout) so payouts can be batched.
//! Trust: 2 of 3 distinct configured Solana attestors, separate Bitcoin vault,
//! and program upgrade governance. Never deploy before integrated review.
#![allow(unexpected_cfgs, deprecated)]
use solana_program::{account_info::AccountInfo,entrypoint,entrypoint::ProgramResult,
    instruction::{AccountMeta,Instruction},program::{invoke,invoke_signed},
    program_error::ProgramError,pubkey::Pubkey,rent::Rent,system_instruction,system_program,
    clock::Clock,sysvar::Sysvar};
entrypoint!(process);
const TOKEN:Pubkey=solana_program::pubkey!("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA");
const MAX:u64=2_100_000_000_000_000;
// A slot delay, not a wall-clock guarantee. Never use a test-shortened build on mainnet.
#[cfg(not(feature="lab-delay"))]
const DELAY:u64=216_000;
#[cfg(feature="lab-delay")]
const DELAY:u64=16;
// config layout (all integers LE):
// magic 0:8; mint 8:40; BTC genesis 40:72; vault P2WSH hash 72:104;
// treasury P2WPKH 104:126; operating P2WPKH 126:148; keys 148:244;
// epoch 244:252; recorded reserve 252:260; pending gross 260:268;
// revision 268:276; mode 276 (0 paused,1 active,2 migration proposed);
// next vault 277:309; next keys 309:405; activation slot 405:413.
// Actual config length is 413. Keep the layout constant across V1 updates.
const C:usize=413;
const RECEIPT:usize=200; // prefix 155 + epoch 8 + status 1 + payout txid 32 + payout vout 4
// Smallest deposit or redemption in sats (1 BET = 1 sat). Payout output must also clear dust.
const MIN_GROSS:u64=5_000;
fn ck(ok:bool,code:u32)->ProgramResult{if ok{Ok(())}else{Err(ProgramError::Custom(code))}}
fn n(x:&[u8])->u64{u64::from_le_bytes(x.try_into().unwrap())}
fn put(d:&mut[u8],o:usize,v:u64){d[o..o+8].copy_from_slice(&v.to_le_bytes());}
fn plus(a:u64,b:u64)->Result<u64,ProgramError>{a.checked_add(b).filter(|v|*v<=MAX).ok_or(ProgramError::Custom(5))}
fn fee(a:u64)->u64{(a*30+9999)/10000}
fn monetary(a:u64)->ProgramResult{ck(a>=MIN_GROSS&&a<=MAX&&a-fee(a)>=330,5)}
fn keys_ok(k:&[u8])->bool{k.len()==96&&k.chunks_exact(32).all(|x|x.iter().any(|b|*b!=0))&&k[..32]!=k[32..64]&&k[..32]!=k[64..96]&&k[32..64]!=k[64..96]}
fn quorum(k:&[u8],a:&[AccountInfo],min:usize)->ProgramResult{
    ck(keys_ok(k),6)?;
    let count=k.chunks_exact(32).filter(|key|a.iter().any(|x|x.is_signer&&x.key.as_ref()==*key)).count();ck(count>=min,6)
}
fn p2wpkh(s:&[u8])->bool{s.len()==22&&s[..2]==[0,20]&&s[2..].iter().any(|x|*x!=0)}
fn destination(s:&[u8])->bool{p2wpkh(s)||(s.len()==34&&(s[..2]==[0,32]||s[..2]==[81,32])&&s[2..].iter().any(|x|*x!=0))}
fn role_ok(d:&[u8],s:&[u8])->bool{destination(s)&&s!=&d[104..126]&&s!=&d[126..148]&&!(s.len()==34&&s[..2]==[0,32]&&s[2..]==d[72..104])}
fn alloc<'a>(payer:&AccountInfo<'a>,a:&AccountInfo<'a>,sys:&AccountInfo<'a>,program:&Pubkey,space:usize,seeds:&[&[u8]])->ProgramResult{
    ck(sys.key==&system_program::id()&&payer.is_signer&&payer.is_writable&&a.is_writable&&a.owner==&system_program::id()&&a.data_is_empty(),7)?;
    let need=Rent::get()?.minimum_balance(space).saturating_sub(a.lamports());
    if need>0{invoke(&system_instruction::transfer(payer.key,a.key,need),&[payer.clone(),a.clone(),sys.clone()])?;}
    invoke_signed(&system_instruction::allocate(a.key,space as u64),&[a.clone(),sys.clone()],&[seeds])?;
    invoke_signed(&system_instruction::assign(a.key,program),&[a.clone(),sys.clone()],&[seeds])
}
fn supply(m:&AccountInfo,c:&Pubkey)->Result<u64,ProgramError>{
    ck(m.owner==&TOKEN,8)?;let d=m.try_borrow_data()?;
    ck(d.len()==82&&d[..4]==[1,0,0,0]&&&d[4..36]==c.as_ref()&&d[44..46]==[0,1]&&d[46..50]==[0;4],8)?;
    let s=n(&d[36..44]);ck(s<=MAX,5)?;Ok(s)
}
fn cfg(program:&Pubkey,m:&AccountInfo,c:&AccountInfo)->Result<u8,ProgramError>{
    let (p,b)=Pubkey::find_program_address(&[b"config",m.key.as_ref()],program);
    ck(c.key==&p&&c.owner==program&&c.is_writable,9)?;let d=c.try_borrow_data()?;
    ck(d.len()==C&&&d[..8]==b"BETCFG10"&&&d[8..40]==m.key.as_ref(),9)?;Ok(b)
}
fn revise(d:&mut[u8])->ProgramResult{let next=n(&d[268..276]).checked_add(1).ok_or(ProgramError::Custom(5))?;put(d,268,next);Ok(())}
fn rev(d:&[u8],x:&[u8])->ProgramResult{ck(n(&d[268..276])==n(x),10)}
// supply + pending <= recorded reserve, and the observed vault covers everything except
// burns already being paid out (their BTC may have left the vault before settlement).
fn cover(s:u64,p:u64,r:u64,observed:u64)->ProgramResult{ck(plus(s,p)?<=r&&r-p<=observed&&observed<=MAX,11)}
fn token_account(t:&AccountInfo,m:&Pubkey,owner:&[u8])->Result<u64,ProgramError>{
    ck(t.owner==&TOKEN&&t.is_writable,8)?;let d=t.try_borrow_data()?;
    ck(d.len()==165&&&d[..32]==m.as_ref()&&&d[32..64]==owner&&d[108]==1,8)?;Ok(n(&d[64..72]))
}
fn receipt_check(program:&Pubkey,m:&Pubkey,r:&AccountInfo,d:&[u8])->ProgramResult{
    ck(r.owner==program&&r.is_writable&&d.len()==RECEIPT&&&d[..8]==b"BETRED01"&&&d[8..40]==m.as_ref(),12)?;
    let (p,_)=Pubkey::find_program_address(&[b"redeem",m.as_ref(),&d[40..72],&d[72..104]],program);ck(r.key==&p,12)
}
fn process(program:&Pubkey,a:&[AccountInfo],x:&[u8])->ProgramResult{
    match x.first().copied(){
        // Initialize official mint, authorized by the fresh mint key AND configured quorum.
        // Per-mint namespace: official mint identity is published separately. Starts paused.
        Some(0)=>{ck(x.len()==205&&a.len()>=4,1)?;
            let (payer,m,c,sys)=(&a[0],&a[1],&a[2],&a[3]);let (p,b)=Pubkey::find_program_address(&[b"config",m.key.as_ref()],program);
            ck(m.is_signer&&c.key==&p&&supply(m,c.key)?==0,8)?;
            ck(x[1..33].iter().any(|v|*v!=0)&&x[33..65].iter().any(|v|*v!=0)&&p2wpkh(&x[65..87])&&p2wpkh(&x[87..109])&&x[65..87]!=x[87..109],4)?;
            quorum(&x[109..205],&a[4..],2)?;alloc(payer,c,sys,program,C,&[b"config",m.key.as_ref(),&[b]])?;
            let mut d=c.try_borrow_mut_data()?;d[..8].copy_from_slice(b"BETCFG10");d[8..40].copy_from_slice(m.key.as_ref());d[40..244].copy_from_slice(&x[1..205]);put(&mut d,244,1);Ok(())
        },
        // Issue: expected revision, txid displayed order, vout, holder, gross, observed reserve.
        // Two attestors approve exact finalized deposit after independent full-node verification.
        Some(1)=>{ck(x.len()==93&&a.len()>=7,1)?;
            let(payer,m,t,c,r,token,sys)=(&a[0],&a[1],&a[2],&a[3],&a[4],&a[5],&a[6]);let b=cfg(program,m,c)?;
            ck(token.key==&TOKEN&&token.executable&&m.is_writable,8)?;let v=n(&x[77..85]);monetary(v)?;ck(x[9..41].iter().any(|v|*v!=0),4)?;token_account(t,m.key,&x[45..77])?;
            let next={let d=c.try_borrow_data()?;rev(&d,&x[1..9])?;quorum(&d[148..244],&a[7..],2)?;ck(d[276]==1,13)?;
                let reserve=plus(n(&d[252..260]),v)?;cover(plus(supply(m,c.key)?,v)?,n(&d[260..268]),reserve,n(&x[85..93]))?;reserve};
            let (p,rb)=Pubkey::find_program_address(&[b"deposit",m.key.as_ref(),&x[9..41],&x[41..45]],program);ck(r.key==&p,12)?;
            alloc(payer,r,sys,program,92,&[b"deposit",m.key.as_ref(),&x[9..41],&x[41..45],&[rb]])?;
            {let mut rd=r.try_borrow_mut_data()?;rd[..8].copy_from_slice(b"BETDEP10");rd[8..84].copy_from_slice(&x[9..85]);rd[84..92].copy_from_slice(&c.try_borrow_data()?[244..252]);}
            {let mut d=c.try_borrow_mut_data()?;put(&mut d,252,next);revise(&mut d)?;}
            let mut ix=vec![7];ix.extend_from_slice(&v.to_le_bytes());
            invoke_signed(&Instruction{program_id:TOKEN,accounts:vec![AccountMeta::new(*m.key,false),AccountMeta::new(*t.key,false),AccountMeta::new_readonly(*c.key,true)],data:ix},&[m.clone(),t.clone(),c.clone(),token.clone()],&[&[b"config",m.key.as_ref(),&[b]]])
        },
        // Burn: revision field (ignored in V1.1), nonce, gross, destination len and script.
        // Any number of redemptions may be open; each adds to pending. No revision bump.
        Some(2)=>{ck(x.len()>=50&&a.len()==8,1)?;
            let(payer,holder,m,t,c,r,token,sys)=(&a[0],&a[1],&a[2],&a[3],&a[4],&a[5],&a[6],&a[7]);cfg(program,m,c)?;
            ck(holder.is_signer&&m.is_writable&&token.key==&TOKEN&&token.executable,8)?;let nonce=&x[9..41];let v=n(&x[41..49]);monetary(v)?;let l=x[49]as usize;ck(x.len()==50+l&&nonce.iter().any(|v|*v!=0),4)?;let dest=&x[50..];
            ck(token_account(t,m.key,holder.key.as_ref())?>=v,5)?;let (epoch,pending)={let d=c.try_borrow_data()?;ck(d[276]==1&&role_ok(&d,dest),13)?;let s=supply(m,c.key)?;let p=n(&d[260..268]);ck(v<=s&&plus(s,p)?<=n(&d[252..260]),11)?;(n(&d[244..252]),plus(p,v)?)};
            let(p,b)=Pubkey::find_program_address(&[b"redeem",m.key.as_ref(),holder.key.as_ref(),nonce],program);ck(r.key==&p,12)?;
            alloc(payer,r,sys,program,RECEIPT,&[b"redeem",m.key.as_ref(),holder.key.as_ref(),nonce,&[b]])?;
            {let mut d=r.try_borrow_mut_data()?;d[..8].copy_from_slice(b"BETRED01");d[8..40].copy_from_slice(m.key.as_ref());d[40..72].copy_from_slice(holder.key.as_ref());d[72..104].copy_from_slice(nonce);put(&mut d,104,v);d[112]=l as u8;d[113..113+l].copy_from_slice(dest);put(&mut d,147,fee(v));put(&mut d,155,epoch);}
            {let mut d=c.try_borrow_mut_data()?;put(&mut d,260,pending);}
            let mut ix=vec![8];ix.extend_from_slice(&v.to_le_bytes());invoke(&Instruction{program_id:TOKEN,accounts:vec![AccountMeta::new(*t.key,false),AccountMeta::new(*m.key,false),AccountMeta::new_readonly(*holder.key,true)],data:ix},&[t.clone(),m.clone(),holder.clone(),token.clone()])
        },
        // Settle one receipt against one finalized payout output (txid, vout); a batch payout settles
        // each of its receipts separately. Data: revision, BTC txid, vout, observed reserve. Accounts:
        // mint, config, receipt, then quorum signers. Quorum attestation, not proof of Bitcoin consensus.
        Some(3)=>{ck(x.len()==53&&a.len()>=5,1)?;let(m,c,r)=(&a[0],&a[1],&a[2]);cfg(program,m,c)?;ck(x[9..41].iter().any(|b|*b!=0),4)?;
            let(v,epoch)={let d=r.try_borrow_data()?;receipt_check(program,m.key,r,&d)?;ck(d[163]==0,12)?;(n(&d[104..112]),n(&d[155..163]))};
            let(reserve,pending)={let d=c.try_borrow_data()?;rev(&d,&x[1..9])?;quorum(&d[148..244],&a[3..],2)?;let p=n(&d[260..268]);ck(d[276]!=2&&epoch==n(&d[244..252])&&v>0&&v<=p,13)?;
                let reserve=n(&d[252..260]).checked_sub(v).ok_or(ProgramError::Custom(11))?;cover(supply(m,c.key)?,p-v,reserve,n(&x[45..53]))?;(reserve,p-v)};
            {let mut d=r.try_borrow_mut_data()?;d[163]=1;d[164..196].copy_from_slice(&x[9..41]);d[196..200].copy_from_slice(&x[41..45]);}
            let mut d=c.try_borrow_mut_data()?;put(&mut d,252,reserve);put(&mut d,260,pending);revise(&mut d)
        },
        // Emergency pause: any one configured attestor. Cancels no pending claim.
        Some(4)=>{ck(x.len()==1&&a.len()>=3,1)?;let(m,c)=(&a[0],&a[1]);cfg(program,m,c)?;let mut d=c.try_borrow_mut_data()?;quorum(&d[148..244],&a[2..],1)?;ck(d[276]!=2,13)?;d[276]=0;revise(&mut d)},
        // Resume with new quorum-backed reserve observation; no unresolved redemption.
        Some(5)=>{ck(x.len()==17&&a.len()>=2,1)?;let(m,c)=(&a[0],&a[1]);cfg(program,m,c)?;let mut d=c.try_borrow_mut_data()?;rev(&d,&x[1..9])?;quorum(&d[148..244],&a[2..],2)?;ck(d[276]==0&&n(&d[260..268])==0,13)?;cover(supply(m,c.key)?,0,n(&d[252..260]),n(&x[9..17]))?;d[276]=1;revise(&mut d)},
        // Propose a new vault and attestor set while paused and fully settled.
        // New vault hash and 3 new keys, observed OLD reserve, expected revision.
        Some(6)=>{ck(x.len()==145&&a.len()>=4,1)?;let(m,c)=(&a[0],&a[1]);cfg(program,m,c)?;let mut d=c.try_borrow_mut_data()?;rev(&d,&x[1..9])?;quorum(&d[148..244],&a[2..],2)?;ck(d[276]==0&&n(&d[260..268])==0&&x[9..41]!=d[72..104]&&x[9..41].iter().any(|b|*b!=0)&&keys_ok(&x[41..137]),13)?;cover(supply(m,c.key)?,0,n(&d[252..260]),n(&x[137..145]))?;
            let at=Clock::get()?.slot.checked_add(DELAY).ok_or(ProgramError::Custom(5))?;d[277..405].copy_from_slice(&x[9..137]);put(&mut d,405,at);d[276]=2;revise(&mut d)},
        // Activate after slot delay, OLD+NEW quorum and new reserve coverage; remains paused.
        // Signers must verify old vault drained, new reserve confirmed, and no in-flight spends.
        Some(7)=>{ck(x.len()==25&&a.len()>=4,1)?;let(m,c)=(&a[0],&a[1]);cfg(program,m,c)?;let mut d=c.try_borrow_mut_data()?;rev(&d,&x[1..9])?;ck(d[276]==2&&n(&d[260..268])==0&&Clock::get()?.slot>=n(&d[405..413]),13)?;quorum(&d[148..244],&a[2..],2)?;quorum(&d[309..405],&a[2..],2)?;ck(n(&x[17..25])==0,11)?;cover(supply(m,c.key)?,0,n(&d[252..260]),n(&x[9..17]))?;
            let epoch=n(&d[244..252]).checked_add(1).ok_or(ProgramError::Custom(5))?;d.copy_within(277..309,72);d.copy_within(309..405,148);d[277..413].fill(0);put(&mut d,244,epoch);d[276]=0;revise(&mut d)},
        // Cancel proposal, any old attestor may stop migration. Remains paused. Never credits BTC.
        Some(8)=>{ck(x.len()==9&&a.len()>=3,1)?;let(m,c)=(&a[0],&a[1]);cfg(program,m,c)?;let mut d=c.try_borrow_mut_data()?;rev(&d,&x[1..9])?;ck(d[276]==2,13)?;quorum(&d[148..244],&a[2..],1)?;d[277..413].fill(0);d[276]=0;revise(&mut d)},
        _=>Err(ProgramError::InvalidInstructionData)
    }
}
