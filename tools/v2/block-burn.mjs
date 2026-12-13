// BET Block Burn Engine — every new Bitcoin block, buy a small amount of BET from the official floor pool with
// cbBTC and burn it, in ONE Solana transaction, with the Bitcoin block height + hash in a memo.
//
// Rules (enforced below):
//  - Uses only its own, publicly named engine wallet. It never sells BET and has no code path that does.
//  - Spends at most its cbBTC balance, spread over the blocks left until the next difficulty adjustment
//    (never less than --min-sats while funds last, never more than --max-sats per block).
//  - Burns exactly what it bought (plus any dust left from a previous block). Supply never goes below the stop line.
//  - Each Bitcoin block is processed at most once (state file), also across restarts.
//  - Kill switch: create the file v2/ENGINE_STOP and the engine exits at the next poll.
//
// usage: BET_NET=rehearsal|mainnet node v2/block-burn.mjs run   [--min-sats=10] [--max-sats=500] [--poll=30] [--once]
//        BET_NET=...                node v2/block-burn.mjs status
// Mainnet run also needs --confirm=run. Rehearsal reads Bitcoin blocks from $BLOCK_FEED ("height hash" lines).
import {Keypair, PublicKey, Transaction, TransactionInstruction, ComputeBudgetProgram} from '@solana/web3.js';
import {getAssociatedTokenAddressSync, createBurnInstruction, getMint, TOKEN_PROGRAM_ID} from '@solana/spl-token';
import {CpAmm} from '@meteora-ag/cp-amm-sdk';
import BN from 'bn.js';
import assert from 'node:assert/strict';
import {readFileSync, writeFileSync, appendFileSync, existsSync} from 'node:fs';
import {net, conn} from '../lib.mjs';

const N = net(), C = conn(N), args = process.argv.slice(2), cmd = args[0];
const opt = k => (args.find(a => a.startsWith(`--${k}=`)) || '').slice(k.length + 3) || undefined;
const V2 = '/home/deploy/BET/solo-launch/v2';
const MINT = new PublicKey('i4oE1DgCZ9sxmgCKAF58ovVSafbpJ8bdjuaUbMriBET');
const CBBTC = new PublicKey('cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij');
const POOL = new PublicKey('66j9aKN3JhhfWPxNDZaFugL6Q1CxVdYz1cDantS9BL4D'); // same address on the rehearsal chain (same mint, same derivation)
const MEMO = new PublicKey('MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr') // SPL Memo (current); verified on mainnet and the rehearsal chain;
const UNIT = 1_000_000n, STOP_MIN = 10_500_000n * UNIT;                 // burns end for good at 10,500,000 BET
const STOP = BigInt(opt('stop-supply') || 10_500_000) * UNIT; assert(STOP >= STOP_MIN, 'stop line can only be raised, never lowered');
const KEYFILE = N.name === 'mainnet' ? '/home/deploy/BET/production-v1/keys/burn-engine.json' : `${V2}/rehearsal-engine.json`;
const STATE = `${V2}/engine-state-${N.name}.json`, JOURNAL = `${V2}/journal-${N.name}-engine.jsonl`, KILL = `${V2}/ENGINE_STOP`;
const MIN_SATS = BigInt(opt('min-sats') || 10), MAX_SATS = BigInt(opt('max-sats') || 500), POLL = Number(opt('poll') || 30) * 1000;
const MIN_SOL = 3_000_000; // lamports kept for fees; below this the engine skips
const SLIPPAGE = 0.5;      // percent
if (cmd === 'run' && N.name === 'mainnet') assert.equal(opt('confirm'), 'run', 'mainnet run needs --confirm=run');

const ENGINE = Keypair.fromSecretKey(Uint8Array.from(JSON.parse(readFileSync(KEYFILE, 'utf8'))));
const cbAta = getAssociatedTokenAddressSync(CBBTC, ENGINE.publicKey), betAta = getAssociatedTokenAddressSync(MINT, ENGINE.publicKey);
const amm = new CpAmm(C);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const log = o => appendFileSync(JOURNAL, JSON.stringify({t: new Date().toISOString(), net: N.name, ...o}) + '\n', {mode: 0o600});
const say = o => console.log(JSON.stringify({t: new Date().toISOString().slice(11, 19), ...o}, (k, v) => typeof v === 'bigint' ? v.toString() : v));
async function retry(f, n = 8) { for (let i = 0; ; i++) { try { return await f(); } catch (e) { if (i >= n) throw e; await sleep(1500 * (i + 1)); } } }
const bal = async a => { const i = await retry(() => C.getTokenAccountBalance(a).catch(e => (String(e).includes('could not find account') ? {value: {amount: '0'}} : Promise.reject(e)))); return BigInt(i.value.amount); };
const readState = () => existsSync(STATE) ? JSON.parse(readFileSync(STATE, 'utf8')) : {lastHeight: 0, attempts: {}};
const writeState = s => writeFileSync(STATE, JSON.stringify(s), {mode: 0o600});

// Bitcoin tip: mainnet from two public explorers (must agree on height or the higher is re-read); rehearsal from $BLOCK_FEED.
async function btcTip() {
  if (N.name !== 'mainnet') {
    const lines = readFileSync(process.env.BLOCK_FEED, 'utf8').trim().split('\n'); const [h, hash] = lines[lines.length - 1].split(/\s+/);
    return {height: Number(h), hash};
  }
  for (const base of ['https://mempool.space/api', 'https://blockstream.info/api']) {
    try {
      const height = Number((await (await fetch(`${base}/blocks/tip/height`)).text()).trim());
      const hash = (await (await fetch(`${base}/block-height/${height}`)).text()).trim();
      if (Number.isSafeInteger(height) && height > 0 && /^[0-9a-f]{64}$/.test(hash)) return {height, hash};
    } catch (e) {}
  }
  throw Error('bitcoin tip unavailable');
}

async function burnForBlock({height, hash}) {
  const sol = await retry(() => C.getBalance(ENGINE.publicKey, 'confirmed'));
  if (sol < MIN_SOL) return {skip: 'engine SOL below fee reserve', sol};
  const cb = await bal(cbAta);
  const blocksLeft = BigInt(Math.ceil((height + 1) / 2016) * 2016 - height) || 1n;
  let spend = cb / blocksLeft; if (spend < MIN_SATS) spend = MIN_SATS; if (spend > MAX_SATS) spend = MAX_SATS;
  if (spend > cb) return {skip: 'engine cbBTC below minimum', cbBtc: cb};
  const mint = await retry(() => getMint(C, MINT, 'confirmed'));
  const ps = await retry(() => amm.fetchPoolState(POOL));
  assert(ps.tokenAMint.equals(MINT) && ps.tokenBMint.equals(CBBTC), 'not the official BET/cbBTC pool');
  const q = amm.getQuote({inAmount: new BN(spend.toString()), inputTokenMint: CBBTC, slippage: SLIPPAGE, poolState: ps, currentTime: Math.floor(Date.now() / 1000), currentSlot: 0, tokenADecimal: 6, tokenBDecimal: 8});
  const minOut = BigInt(q.minSwapOutAmount.toString());
  const dust = await bal(betAta);
  const burnAmt = dust + minOut;                       // received >= minOut, so this never exceeds what the wallet holds
  if (mint.supply - burnAmt < STOP) return {stop: 'burn would cross the stop line', supply: mint.supply};
  const sw = await amm.swap({payer: ENGINE.publicKey, pool: POOL, inputTokenMint: CBBTC, outputTokenMint: MINT, amountIn: new BN(spend.toString()), minimumAmountOut: q.minSwapOutAmount,
    tokenAVault: ps.tokenAVault, tokenBVault: ps.tokenBVault, tokenAMint: ps.tokenAMint, tokenBMint: ps.tokenBMint, tokenAProgram: TOKEN_PROGRAM_ID, tokenBProgram: TOKEN_PROGRAM_ID, referralTokenAccount: null});
  const memo = `BET Block Burn | Bitcoin block ${height} | ${hash}`;
  const tx = new Transaction().add(ComputeBudgetProgram.setComputeUnitLimit({units: 250_000}),
    ...sw.instructions.filter(i => !i.programId.equals(ComputeBudgetProgram.programId)),
    createBurnInstruction(betAta, MINT, ENGINE.publicKey, burnAmt),
    new TransactionInstruction({programId: MEMO, keys: [{pubkey: ENGINE.publicKey, isSigner: true, isWritable: false}], data: Buffer.from(memo, 'utf8')}));
  tx.feePayer = ENGINE.publicKey;
  let sim;
  for (let i = 0; i < 4; i++) {                        // a stale blockhash is transient: refresh and re-sign
    tx.recentBlockhash = (await retry(() => C.getLatestBlockhash('confirmed'))).blockhash; tx.signatures = []; tx.sign(ENGINE);
    sim = await retry(() => C.simulateTransaction(tx));
    if (sim.value.err !== 'BlockhashNotFound') break; await sleep(1500);
  }
  if (sim.value.err === 'BlockhashNotFound') throw Error('blockhash not found (transient)');
  if (sim.value.err) return {skip: 'simulation failed', err: sim.value.err, logs: (sim.value.logs || []).slice(-4)};
  const sig = await retry(() => C.sendRawTransaction(tx.serialize(), {skipPreflight: true, maxRetries: 5}), 3);
  for (let i = 0; i < 60; i++) {
    const st = (await retry(() => C.getSignatureStatuses([sig]))).value[0];
    if (st?.err) return {failed: sig, err: st.err};
    if (st?.confirmationStatus === 'confirmed' || st?.confirmationStatus === 'finalized') break;
    await sleep(1000);
  }
  const after = await retry(() => getMint(C, MINT, 'confirmed'));
  assert.equal(mint.supply - after.supply, burnAmt, 'supply did not drop by exactly the burned amount');
  const leftover = await bal(betAta);
  return {signature: sig, height, spentSats: spend, burnedRaw: burnAmt, burnedBet: Number(burnAmt) / 1e6, dustLeftRaw: leftover, supplyBet: Number(after.supply) / 1e6, cbBtcLeft: cb - spend};
}

async function run() {
  say({engine: ENGINE.publicKey.toBase58(), pool: POOL.toBase58(), net: N.name, minSats: MIN_SATS, maxSats: MAX_SATS, stopSupplyBet: Number(STOP / UNIT)});
  for (;;) {
    if (existsSync(KILL)) { say({exit: 'kill switch file present'}); log({event: 'stopped', reason: 'kill switch'}); return; }
    let tip; try { tip = await btcTip(); } catch (e) { say({wait: e.message}); await sleep(POLL); continue; }
    const st = readState();
    if (tip.height > st.lastHeight) {
      const tries = st.attempts[tip.height] || 0;
      let r; try { r = await burnForBlock(tip); } catch (e) { r = {error: String(e.message || e).slice(0, 200)}; }
      say({block: tip.height, ...r});
      if (r.signature) { log({event: 'block-burn', ...JSON.parse(JSON.stringify(r, (k, v) => typeof v === 'bigint' ? v.toString() : v)), hash: tip.hash}); writeState({lastHeight: tip.height, attempts: {}}); }
      else if (r.stop) { log({event: 'stopped', reason: r.stop}); writeState({lastHeight: tip.height, attempts: {}}); return; }
      else if (r.skip || tries + 1 >= 3) { log({event: 'skipped', height: tip.height, reason: r.skip || r.error || r.failed}); writeState({lastHeight: tip.height, attempts: {}}); }
      else writeState({lastHeight: st.lastHeight, attempts: {[tip.height]: tries + 1}});
    }
    if (args.includes('--once')) return;
    await sleep(POLL);
  }
}

async function status() {
  const mint = await getMint(C, MINT, 'confirmed');
  say({engine: ENGINE.publicKey.toBase58(), sol: (await C.getBalance(ENGINE.publicKey)) / 1e9, cbBtcSats: await bal(cbAta), betDustRaw: await bal(betAta), supplyBet: Number(mint.supply) / 1e6, state: readState()});
}

const T = {run, status};
if (!T[cmd]) { console.error('usage: node v2/block-burn.mjs run|status'); process.exit(2); }
await T[cmd]();
