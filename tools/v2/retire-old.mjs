// Retire the old 0-decimal BET (75L4XY…emsc) without losing funds.
// Order (never leaves unbacked BET in circulation):
//   1. withdraw-all  : claim fees, remove ALL liquidity and CLOSE the position in both old pools (rent comes back)
//   2. burn-all      : burn every old BET held by the recipient; refuses if anyone else holds old BET (mainnet)
//   3. BTC           : node recover-btc.mjs --to <owner BTC address> --keys 1,2 --broadcast --confirm=sweep   (existing, rehearsed)
// Every network-changing command needs --send; mainnet also needs --confirm=<command>.
// usage: BET_NET=rehearsal|mainnet node v2/retire-old.mjs status|withdraw-all|burn-all [--send]
import assert from 'node:assert/strict';
import {appendFileSync} from 'node:fs';
import BN from 'bn.js';
import {PublicKey, TransactionMessage, VersionedTransaction, ComputeBudgetProgram, LAMPORTS_PER_SOL} from '@solana/web3.js';
import {getAssociatedTokenAddressSync, createBurnInstruction, createCloseAccountInstruction, getMint, NATIVE_MINT, TOKEN_PROGRAM_ID} from '@solana/spl-token';
import {CpAmm, deriveCustomizablePoolAddress} from '@meteora-ag/cp-amm-sdk';
import {net, conn, loadKeys, identities, CBBTC_MINT} from '../lib.mjs';

const N = net(), C = conn(N);
const args = process.argv.slice(2), cmd = args[0];
const opt = k => { const i = args.findIndex(a => a === `--${k}` || a.startsWith(`--${k}=`)); if (i < 0) return undefined; const a = args[i]; return a.includes('=') ? a.split('=').slice(1).join('=') : args[i + 1]; };
const SEND = args.includes('--send');
if (SEND && N.name === 'mainnet') assert.equal(opt('confirm'), cmd, `mainnet send needs --confirm=${cmd}`);
const out = o => console.log(JSON.stringify(o, (k, v) => typeof v === 'bigint' ? v.toString() : v, 1));
const log = o => appendFileSync(`/home/deploy/BET/solo-launch/v2/journal-${N.name}.jsonl`, JSON.stringify({t: new Date().toISOString(), net: N.name, cmd, ...o}) + '\n', {mode: 0o600});
const K = loadKeys(), ID = identities(K, N.btc);
const OLD = new PublicKey(ID.mint), CBBTC = new PublicKey(CBBTC_MINT), OWNER = K.sol.recipient;
const POOLS = {cbbtc: deriveCustomizablePoolAddress(OLD, CBBTC), sol: deriveCustomizablePoolAddress(OLD, NATIVE_MINT)};
const ata = m => getAssociatedTokenAddressSync(m, OWNER.publicKey);
const tokenBal = async a => { const i = await C.getAccountInfo(a, 'finalized'); return i ? i.data.readBigUInt64LE(64) : 0n; };
const sol = l => (Number(l) / LAMPORTS_PER_SOL).toFixed(9);

async function send(ixs, label) {
  const {blockhash} = await C.getLatestBlockhash('finalized');
  const make = cu => { const m = new TransactionMessage({payerKey: OWNER.publicKey, recentBlockhash: blockhash, instructions: [ComputeBudgetProgram.setComputeUnitLimit({units: cu}), ComputeBudgetProgram.setComputeUnitPrice({microLamports: 20000}), ...ixs]}).compileToV0Message(); const t = new VersionedTransaction(m); t.sign([OWNER]); return t; };
  const sim = await C.simulateTransaction(make(1_400_000), {sigVerify: true, commitment: 'confirmed'});
  if (sim.value.err) { console.error((sim.value.logs || []).join('\n')); throw Error(`${label} simulation failed: ${JSON.stringify(sim.value.err)}`); }
  if (!SEND) return {label, simulated: 'ok', units: sim.value.unitsConsumed};
  const raw = make(Math.ceil(sim.value.unitsConsumed * 1.25) + 5000).serialize();
  const sig = await C.sendRawTransaction(raw, {maxRetries: 5}); log({event: 'sent', label, signature: sig}); console.error(`sent ${label}: ${sig}`);
  for (let i = 0; i < 180; i++) {
    const s = (await C.getSignatureStatuses([sig], {searchTransactionHistory: true})).value[0];
    if (s?.err) throw Error(`${label} failed on-chain ${JSON.stringify(s.err)} (${sig})`);
    if (s?.confirmationStatus === 'finalized') { log({event: 'finalized', label, signature: sig}); return {label, signature: sig}; }
    if (i % 5 === 4 && s == null) await C.sendRawTransaction(raw, {skipPreflight: true}).catch(() => {});
    await new Promise(r => setTimeout(r, 2000));
  }
  throw Error(`${label} not finalized; check ${sig} before retrying`);
}

async function balances() {
  return {sol: sol(await C.getBalance(OWNER.publicKey, 'finalized')), oldBet: await tokenBal(ata(OLD)), cbBtcSats: await tokenBal(ata(CBBTC)), wsol: await tokenBal(ata(NATIVE_MINT))};
}
async function status() {
  const amm = new CpAmm(C), mi = await getMint(C, OLD, 'finalized'), pools = {};
  for (const [k, p] of Object.entries(POOLS)) {
    const info = await C.getAccountInfo(p, 'finalized'); if (!info) { pools[k] = null; continue; }
    const ps = await amm.fetchPoolState(p), pos = await amm.getUserPositionByPool(p, OWNER.publicKey);
    pools[k] = {pool: p.toBase58(), vaultBet: await tokenBal(ps.tokenAVault), vaultQuote: await tokenBal(ps.tokenBVault), ownerPositions: pos.length, ownerLiquidity: pos.map(x => x.positionState.unlockedLiquidity.toString())};
  }
  const own = await tokenBal(ata(OLD)), inPools = Object.values(pools).reduce((s, p) => s + (p ? p.vaultBet : 0n), 0n);
  out({oldMint: OLD.toBase58(), supply: mi.supply, ownerHolds: own, inPools, heldByOthers: mi.supply - own - inPools, pools, owner: OWNER.publicKey.toBase58(), balances: await balances()});
}

// Claim fees, remove all liquidity, close the position (returns position + NFT rent), for each old pool.
async function withdrawAll() {
  const amm = new CpAmm(C), before = await balances(), res = [];
  for (const [k, p] of Object.entries(POOLS)) {
    if (!(await C.getAccountInfo(p, 'finalized'))) { res.push({pool: k, skipped: 'no pool'}); continue; }
    const ps = await amm.fetchPoolState(p);
    for (const pos of await amm.getUserPositionByPool(p, OWNER.publicKey)) {
      assert(pos.positionState.permanentLockedLiquidity.isZero(), `${k} position is permanently locked`);
      const common = {owner: OWNER.publicKey, position: pos.position, positionNftAccount: pos.positionNftAccount, poolState: ps, positionState: pos.positionState,
        tokenAAmountThreshold: new BN(0), tokenBAmountThreshold: new BN(0), vestings: [], currentPoint: new BN(Math.floor(Date.now() / 1000))};
      // removeAllLiquidityAndClosePosition also claims the position's pending fees
      const t = await amm.removeAllLiquidityAndClosePosition(common);
      const ixs = t.instructions.filter(i => !i.programId.equals(ComputeBudgetProgram.programId));
      res.push(await send(ixs, `withdraw-close-${k}`));
    }
  }
  // SOL comes back as wrapped SOL in some SDK paths: unwrap it so the owner holds plain SOL
  const wsol = ata(NATIVE_MINT);
  if (SEND && await C.getAccountInfo(wsol, 'finalized')) res.push(await send([createCloseAccountInstruction(wsol, OWNER.publicKey, OWNER.publicKey)], 'unwrap-wsol'));
  out({res, before, after: SEND ? await balances() : 'dry run'});
}

// Burn every old BET the owner holds. Mainnet: refuses unless the owner holds the entire supply (nobody else affected).
async function burnAll() {
  const mi = await getMint(C, OLD, 'finalized'), own = await tokenBal(ata(OLD));
  assert(own > 0n, 'owner holds no old BET — run withdraw-all first');
  if (N.name === 'mainnet') assert.equal(own, mi.supply, `owner holds ${own} of ${mi.supply}: someone else holds old BET — stop and handle their redemption first`);
  const r = await send([createBurnInstruction(ata(OLD), OLD, OWNER.publicKey, own)], 'burn-old-bet');
  const after = SEND ? (await getMint(C, OLD, 'finalized')).supply : 'dry run';
  if (SEND && N.name === 'mainnet') assert.equal(after, 0n, 'old supply not zero after burn');
  out({...r, burned: own, supplyBefore: mi.supply, supplyAfter: after, next: 'sweep the vault: node recover-btc.mjs --to <your BTC address> --keys 1,2 (dry run first)'});
}

const T = {status, 'withdraw-all': withdrawAll, 'burn-all': burnAll};
if (!T[cmd]) { console.error('usage: node v2/retire-old.mjs status|withdraw-all|burn-all [--send]'); process.exit(2); }
await T[cmd]();
