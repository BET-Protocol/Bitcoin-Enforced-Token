// BET v2 — fixed-supply, floor-backed BET on Solana.
//
// Design (owner-approved 2026-12-12):
//   * New SPL mint (6 decimals, vanity address ending "BET"), freeze authority none.
//   * The whole supply is minted once, then the mint authority is revoked for ever.
//   * The whole supply goes one-sided into a Meteora DAMM v2 BET/cbBTC pool whose price range starts at
//     exactly 1 sat per BET (the floor) and ends at --top sat. Every BET that leaves the pool is paid for in
//     cbBTC that stays in the pool, so all circulating BET can always be sold back down to the floor.
//   * That position is PERMANENTLY locked (it holds only BET + buyers' cbBTC). Trading fees (cbBTC only)
//     stay claimable by the owner.
//   * Optional BET/SOL side pool funded by the owner — UNLOCKED, withdrawable at any time.
//
// Every network-changing command needs --send. Mainnet also needs --confirm=<command>.
// usage: BET_NET=rehearsal|mainnet node v2/floor.mjs <cmd> [opts]
//   plan                                  print parameters, curve table, addresses (no network writes)
//   create   [--send]                     mint + metadata + full supply + revoke mint authority
//   pool     [--send]                     one-sided floor pool + burn rounding dust + permanent lock
//   swap     --wallet <file> --side buy|sell --amount <raw> [--send]   (buy: cbBTC sats in; sell: BET raw in)
//   solpool  --sol <SOL> --bet <BET> [--send]  owner's unlocked BET/SOL pool (recipient wallet)
//   withdraw-sol [--percent 100] [--send]  take the BET/SOL position back
//   claim    [--send]                     claim trading fees from the locked floor position (cbBTC)
//   status                                full on-chain verification of every claim we publish
import {readFileSync, writeFileSync, existsSync, appendFileSync} from 'node:fs';
import assert from 'node:assert/strict';
import BN from 'bn.js';
import {PublicKey, Keypair, SystemProgram, TransactionInstruction, TransactionMessage, VersionedTransaction, ComputeBudgetProgram, LAMPORTS_PER_SOL} from '@solana/web3.js';
import {createInitializeMint2Instruction, getAssociatedTokenAddressSync, createAssociatedTokenAccountIdempotentInstruction, createMintToInstruction, createSetAuthorityInstruction, AuthorityType, createBurnInstruction, getMint, NATIVE_MINT, TOKEN_PROGRAM_ID} from '@solana/spl-token';
import {CpAmm, getBaseFeeParams, BaseFeeMode, CollectFeeMode, ActivationType, deriveCustomizablePoolAddress, derivePositionAddress, derivePositionNftAccount, getLiquidityDeltaFromAmountA, getLiquidityDeltaFromAmountB, getAmountAFromLiquidityDelta, getAmountBFromLiquidityDelta, getPriceFromSqrtPrice, Rounding} from '@meteora-ag/cp-amm-sdk';
import {net, conn, loadKeys, MPL, CBBTC_MINT} from '../lib.mjs';

const ROOT = '/home/deploy/BET/solo-launch/v2';
const N = net(), C = conn(N);
const args = process.argv.slice(2), cmd = args[0];
const opt = k => { const i = args.findIndex(a => a === `--${k}` || a.startsWith(`--${k}=`)); if (i < 0) return undefined; const a = args[i]; return a.includes('=') ? a.split('=').slice(1).join('=') : args[i + 1]; };
const SEND = args.includes('--send');
if (SEND && N.name === 'mainnet') assert.equal(opt('confirm'), cmd, `mainnet send needs --confirm=${cmd}`);
const JOURNAL = `${ROOT}/journal-${N.name}.jsonl`;
const log = o => appendFileSync(JOURNAL, JSON.stringify({t: new Date().toISOString(), net: N.name, cmd, ...o}) + '\n', {mode: 0o600});
const out = o => console.log(JSON.stringify(o, (k, v) => typeof v === 'bigint' ? v.toString() : BN.isBN(v) ? v.toString() : v, 1));
const pk = s => new PublicKey(s);
const sol = l => (Number(l) / LAMPORTS_PER_SOL).toFixed(9);
const kpFile = f => Keypair.fromSecretKey(Uint8Array.from(JSON.parse(readFileSync(f, 'utf8'))));

// ---- fixed parameters (published; change only before `create`) ----
const P = {
  name: 'Bitcoin Enforced Token', symbol: 'BET', decimals: 6,
  supply: 21_000_000n,            // whole BET
  floorSat: 1n, topSat: 100n,     // pool price range in sats per BET
  feeBps: 25,                     // trading fee, collected in cbBTC only
  burnShare: 50,                  // % of claimed fees spent on buyback & burn
  burnStopSupply: 10_500_000n,    // burns stop for good at 50% burned (floor ≈ 3.31 sat)
  uri: 'https://bet-protocol.github.io/Bitcoin-Enforced-Token/bet.json',
};
const UNIT = 10n ** BigInt(P.decimals), SUPPLY_RAW = P.supply * UNIT;
const MINT_KP = kpFile(`${ROOT}/keys/mint.json`);
const MINT = MINT_KP.publicKey;
assert(MINT.toBase58().endsWith('BET'), 'mint key is not the vanity key');
const CBBTC = pk(CBBTC_MINT);
const K = loadKeys();
const PAYER = K.sol.payer, OWNER = K.sol.recipient, ADMIN = K.sol.admin;
const POOL = deriveCustomizablePoolAddress(MINT, CBBTC);
const SOLPOOL = deriveCustomizablePoolAddress(MINT, NATIVE_MINT);
const METADATA = PublicKey.findProgramAddressSync([Buffer.from('metadata'), pk(MPL).toBuffer(), MINT.toBuffer()], pk(MPL))[0];
const MODE = CollectFeeMode.OnlyB;

// sqrt price (Q64.64) of `sat` sats per BET, in raw units: cbBTC raw (1 sat) per BET raw (10^-6 BET)
const Q128 = 1n << 128n;
const isqrt = n => { if (n < 2n) return n; let x = BigInt('0x' + Math.floor(Math.sqrt(Number(n))).toString(16)); while (x * x > n) x--; while ((x + 1n) * (x + 1n) <= n) x++; return x; };
const sqrtOfSat = sat => new BN(isqrt(Q128 * BigInt(sat) / UNIT).toString());
const sqrtCeilOfSat = sat => { const n = (Q128 * BigInt(sat) + UNIT - 1n) / UNIT, r = isqrt(n); return new BN((r * r === n ? r : r + 1n).toString()); };
const SQRT_FLOOR = sqrtCeilOfSat(P.floorSat), SQRT_TOP = sqrtOfSat(P.topSat); // floor rounded UP: never below 1 sat
const satPerBet = sqrt => Number(getPriceFromSqrtPrice(sqrt, P.decimals, 8).toString()) * 1e8; // price in sats per whole BET

async function buildTx(ixs, signers, feePayer = PAYER) {
  const {blockhash, lastValidBlockHeight} = await C.getLatestBlockhash('finalized');
  const make = cu => { const msg = new TransactionMessage({payerKey: feePayer.publicKey, recentBlockhash: blockhash, instructions: [ComputeBudgetProgram.setComputeUnitLimit({units: cu}), ComputeBudgetProgram.setComputeUnitPrice({microLamports: Number(process.env.BET_CU_PRICE || 20000)}), ...ixs]}).compileToV0Message(); const t = new VersionedTransaction(msg); t.sign(signers); return t; };
  const sim = await C.simulateTransaction(make(1_400_000), {sigVerify: true, commitment: 'confirmed'});
  if (sim.value.err) { console.error((sim.value.logs || []).join('\n')); throw Error('simulation failed: ' + JSON.stringify(sim.value.err)); }
  const tx = make(Math.min(1_400_000, Math.ceil(sim.value.unitsConsumed * 1.25) + 5000));
  const sim2 = await C.simulateTransaction(tx, {sigVerify: true, commitment: 'confirmed'});
  if (sim2.value.err) { console.error((sim2.value.logs || []).join('\n')); throw Error('final simulation failed: ' + JSON.stringify(sim2.value.err)); }
  return {tx, units: sim2.value.unitsConsumed, bytes: tx.serialize().length, lastValidBlockHeight};
}
async function sendFinal({tx}, label) {
  const raw = tx.serialize();
  const sig = await C.sendRawTransaction(raw, {skipPreflight: false, preflightCommitment: 'confirmed', maxRetries: 5});
  log({event: 'sent', label, signature: sig}); console.error(`sent ${label}: ${sig} — waiting for finalization`);
  for (let i = 0; i < 180; i++) {
    const s = (await C.getSignatureStatuses([sig], {searchTransactionHistory: true})).value[0];
    if (s?.err) { log({event: 'failed', label, signature: sig, err: s.err}); throw Error(`${label} failed on-chain: ${JSON.stringify(s.err)} (${sig})`); }
    if (s?.confirmationStatus === 'finalized') { log({event: 'finalized', label, signature: sig, slot: s.slot}); return sig; }
    if (i % 5 === 4 && s == null) await C.sendRawTransaction(raw, {skipPreflight: true}).catch(() => {});
    await new Promise(r => setTimeout(r, 2000));
  }
  throw Error(`${label} not finalized in time; check ${sig} before retrying`);
}
const tokenBal = async a => { const i = await C.getAccountInfo(a, 'finalized'); return i ? i.data.readBigUInt64LE(64) : 0n; };
const ownerAta = m => getAssociatedTokenAddressSync(m, OWNER.publicKey);

// Liquidity for the whole supply, one-sided at the floor.
function floorLiquidity() {
  const L = getLiquidityDeltaFromAmountA(new BN(SUPPLY_RAW.toString()), SQRT_FLOOR, SQRT_TOP, MODE);
  const needA = BigInt(getAmountAFromLiquidityDelta(SQRT_FLOOR, SQRT_TOP, L, Rounding.Up, MODE).toString());
  const needB = BigInt(getAmountBFromLiquidityDelta(SQRT_FLOOR, SQRT_FLOOR, L, Rounding.Up, MODE).toString());
  assert(needA <= SUPPLY_RAW && needA > SUPPLY_RAW - UNIT, `pool takes ${needA} of ${SUPPLY_RAW}`);
  assert.equal(needB, 0n, 'floor pool must need no cbBTC');
  return {L, needA, dust: SUPPLY_RAW - needA};
}

async function plan() {
  const {L, needA, dust} = floorLiquidity();
  const curve = [1.1, 2, 5, 10, 50].filter(m => m <= Number(P.topSat)).map(m => {
    const a = 1, b = Math.sqrt(Number(P.topSat)), Lf = Number(P.supply) / (1 / a - 1 / b);
    return {priceSat: m, cbBtcSatsPaidIn: Math.round(Lf * (Math.sqrt(m) - a)), shareSoldPct: +(100 * Lf * (1 / a - 1 / Math.sqrt(m)) / Number(P.supply)).toFixed(1)};
  });
  out({net: N.name, params: {...P, supply: P.supply.toString(), floorSat: P.floorSat.toString(), topSat: P.topSat.toString()}, mint: MINT.toBase58(), metadata: METADATA.toBase58(),
    floorPool: POOL.toBase58(), solPool: SOLPOOL.toBase58(), owner: OWNER.publicKey.toBase58(), payer: PAYER.publicKey.toBase58(), metadataUpdateAuthority: ADMIN.publicKey.toBase58(),
    sqrtFloor: SQRT_FLOOR.toString(), sqrtTop: SQRT_TOP.toString(), floorCheckSat: satPerBet(SQRT_FLOOR), topCheckSat: satPerBet(SQRT_TOP),
    liquidity: L.toString(), poolTakesRaw: needA, dustBurnedRaw: dust, curve});
}

async function create() {
  assert(!(await C.getAccountInfo(MINT, 'finalized')), 'mint already exists — never create it twice');
  const rent = await C.getMinimumBalanceForRentExemption(82, 'finalized');
  const str = s => { const b = Buffer.from(s, 'utf8'); const l = Buffer.alloc(4); l.writeUInt32LE(b.length); return Buffer.concat([l, b]); };
  const m = (p, s, w) => ({pubkey: p, isSigner: s, isWritable: w});
  const ata = ownerAta(MINT);
  const ixs = [
    SystemProgram.createAccount({fromPubkey: PAYER.publicKey, newAccountPubkey: MINT, lamports: rent, space: 82, programId: TOKEN_PROGRAM_ID}),
    createInitializeMint2Instruction(MINT, P.decimals, PAYER.publicKey, null),
    // Metaplex CreateMetadataAccountV3: no creators/collection/uses, mutable (update authority = admin) until the owner freezes it
    new TransactionInstruction({programId: pk(MPL), keys: [m(METADATA, false, true), m(MINT, false, false), m(PAYER.publicKey, true, false), m(PAYER.publicKey, true, true), m(ADMIN.publicKey, false, false), m(SystemProgram.programId, false, false), m(pk('SysvarRent111111111111111111111111111111111'), false, false)],
      data: Buffer.concat([Buffer.from([33]), str(P.name), str(P.symbol), str(P.uri), Buffer.from([0, 0, 0, 0, 0, 1, 0])])}),
    createAssociatedTokenAccountIdempotentInstruction(PAYER.publicKey, ata, OWNER.publicKey, MINT),
    createMintToInstruction(MINT, ata, PAYER.publicKey, SUPPLY_RAW),
    createSetAuthorityInstruction(MINT, PAYER.publicKey, AuthorityType.MintTokens, null),
  ];
  const b = await buildTx(ixs, [PAYER, MINT_KP]);
  const summary = {mint: MINT.toBase58(), decimals: P.decimals, supply: P.supply, freezeAuthority: null, mintAuthorityAfter: null, metadata: METADATA.toBase58(), uri: P.uri, heldBy: OWNER.publicKey.toBase58(), units: b.units, txBytes: b.bytes};
  if (!SEND) return out({dryRun: true, simulated: 'ok', ...summary});
  const before = await C.getBalance(PAYER.publicKey, 'finalized');
  const sig = await sendFinal(b, 'create');
  const mi = await getMint(C, MINT, 'finalized');
  assert(mi.mintAuthority === null && mi.freezeAuthority === null && mi.decimals === P.decimals && mi.supply === SUPPLY_RAW, 'mint state wrong after create');
  assert.equal(await tokenBal(ata), SUPPLY_RAW);
  out({signature: sig, ...summary, cost: sol(before - await C.getBalance(PAYER.publicKey, 'finalized'))});
}

async function pool() {
  const mi = await getMint(C, MINT, 'finalized');
  assert(mi.mintAuthority === null && mi.supply === SUPPLY_RAW, 'run create first');
  assert(!(await C.getAccountInfo(POOL, 'finalized')), `floor pool already exists: ${POOL.toBase58()}`);
  const ata = ownerAta(MINT);
  assert.equal(await tokenBal(ata), SUPPLY_RAW, 'owner must hold the whole supply');
  // The pool program rounds the cbBTC side up to 1 sat even at the floor; that sat stays in the locked position as extra backing.
  assert(await tokenBal(ownerAta(CBBTC)) >= 1n, 'owner needs at least 1 sat of cbBTC for pool creation rounding');
  const {L, needA, dust} = floorLiquidity();
  const nftFile = `${ROOT}/state-${N.name}-floor-position-nft.json`;
  if (!existsSync(nftFile)) writeFileSync(nftFile, JSON.stringify(Array.from(Keypair.generate().secretKey)), {mode: 0o600, flag: 'wx'});
  const nft = kpFile(nftFile);
  const amm = new CpAmm(C);
  const baseFee = getBaseFeeParams({baseFeeMode: BaseFeeMode.FeeTimeSchedulerLinear, feeTimeSchedulerParam: {startingFeeBps: P.feeBps, endingFeeBps: P.feeBps, numberOfPeriod: 0, totalDuration: 0}});
  const {tx: sdkTx, pool: p, position} = await amm.createCustomPool({payer: OWNER.publicKey, creator: OWNER.publicKey, positionNft: nft.publicKey,
    tokenAMint: MINT, tokenBMint: CBBTC, tokenAAmount: new BN(needA.toString()), tokenBAmount: new BN(0),
    sqrtMinPrice: SQRT_FLOOR, sqrtMaxPrice: SQRT_TOP, liquidityDelta: L, initSqrtPrice: SQRT_FLOOR,
    poolFees: {baseFee, compoundingFeeBps: 0, padding: 0, dynamicFee: null}, hasAlphaVault: false, activationType: ActivationType.Timestamp,
    collectFeeMode: MODE, activationPoint: null, tokenAProgram: TOKEN_PROGRAM_ID, tokenBProgram: TOKEN_PROGRAM_ID, isLockLiquidity: false});
  assert(p.equals(POOL) && position.equals(derivePositionAddress(nft.publicKey)));
  const lockTx = await amm.permanentLockPosition({owner: OWNER.publicKey, position, positionNftAccount: derivePositionNftAccount(nft.publicKey), pool: POOL, unlockedLiquidity: L});
  const noCb = t => t.instructions.filter(i => !i.programId.equals(ComputeBudgetProgram.programId));
  const fund = SystemProgram.transfer({fromPubkey: PAYER.publicKey, toPubkey: OWNER.publicKey, lamports: BigInt(Math.round(Number(opt('rent-sol') || 0.03) * 1e9))});
  const burn = dust > 0n ? [createBurnInstruction(ata, MINT, OWNER.publicKey, dust)] : [];
  // one atomic transaction: the pool can never exist unlocked, and no unbacked BET can stay outside it
  const b = await buildTx([fund, ...noCb(sdkTx), ...burn, ...noCb(lockTx)], [PAYER, OWNER, nft]);
  const summary = {pool: POOL.toBase58(), pair: 'BET/cbBTC', position: position.toBase58(), positionNft: nft.publicKey.toBase58(), betIntoPool: needA, cbBtcIntoPool: '1 sat (program rounding, locked as extra backing)', dustBurned: dust,
    floorSat: satPerBet(SQRT_FLOOR), topSat: satPerBet(SQRT_TOP), feeBps: P.feeBps, feesIn: 'cbBTC only', permanentLock: true, units: b.units, txBytes: b.bytes};
  if (!SEND) return out({dryRun: true, simulated: 'ok', ...summary});
  const sig = await sendFinal(b, 'pool');
  out({signature: sig, ...summary, verify: await verify()});
}

async function verify() {
  const amm = new CpAmm(C);
  const mi = await getMint(C, MINT, 'finalized');
  const ps = await amm.fetchPoolState(POOL);
  const [vA, vB] = [await tokenBal(ps.tokenAVault), await tokenBal(ps.tokenBVault)];
  const positions = await amm.getUserPositionByPool(POOL, OWNER.publicKey).catch(() => []);
  const locked = BigInt(ps.permanentLockLiquidity.toString()), total = BigInt(ps.liquidity.toString());
  const circulating = mi.supply - vA; // includes BET held by other pools/wallets
  // Guaranteed floor: the price at which the locked liquidity alone would hold the whole remaining supply.
  // Burns shrink the supply, so this rises with every burn and can never fall. s_f = L*s_max / (L + supply*s_max)
  const Lk = BigInt(ps.permanentLockLiquidity.toString()), sMax = BigInt(ps.sqrtMaxPrice.toString());
  const sFloor = Lk > 0n ? Lk * sMax / (Lk + mi.supply * sMax) : 0n;
  // cbBTC the locked liquidity alone owes to bring the price back to the floor, and the BET it would absorb
  const Llocked = ps.permanentLockLiquidity;
  const lockedOwesB = BigInt(getAmountBFromLiquidityDelta(SQRT_FLOOR, ps.sqrtPrice, Llocked, Rounding.Down, MODE).toString());
  const lockedAbsorbsA = BigInt(getAmountAFromLiquidityDelta(SQRT_FLOOR, ps.sqrtPrice, Llocked, Rounding.Down, MODE).toString());
  const md = (await C.getAccountInfo(METADATA, 'finalized')).data;
  let o = 65; const rs = () => { const n = md.readUInt32LE(o); o += 4; const v = md.subarray(o, o + n).toString('utf8').replace(/\0/g, ''); o += n; return v; };
  const mdName = rs(), mdSymbol = rs(), mdUri = rs(); o += 2; if (md[o++]) o += 4 + md.readUInt32LE(o) * 34; const mdPrimary = md[o++], mdMutable = md[o++]; if (md[o++]) o++; const tokenStandard = md[o++] ? md[o] : null;
  const r = {
    metadata: {account: METADATA.toBase58(), name: mdName, symbol: mdSymbol, uri: mdUri, mutable: !!mdMutable, updateAuthority: new PublicKey(md.subarray(1, 33)).toBase58(), tokenStandard: ['NonFungible', 'FungibleAsset', 'Fungible'][tokenStandard] ?? tokenStandard},
    mint: MINT.toBase58(), supply: mi.supply, decimals: mi.decimals, mintAuthority: mi.mintAuthority?.toBase58() ?? null, freezeAuthority: mi.freezeAuthority?.toBase58() ?? null,
    burned: SUPPLY_RAW - mi.supply, guaranteedFloorSat: Lk > 0n ? satPerBet(new BN(sFloor.toString())) : null,
    pool: POOL.toBase58(), priceSat: satPerBet(ps.sqrtPrice), floorSat: satPerBet(ps.sqrtMinPrice), topSat: satPerBet(ps.sqrtMaxPrice),
    poolBet: vA, poolCbBtcSats: vB, circulatingBet: circulating, liquidityTotal: total, liquidityPermanentlyLocked: locked, lockedPct: total ? Number(locked * 10000n / total) / 100 : 0,
    lockedCanBuyBackBet: lockedAbsorbsA, lockedHoldsCbBtcForBuyback: lockedOwesB,
    ownerPositions: positions.map(p => ({position: p.position.toBase58(), unlocked: p.positionState.unlockedLiquidity.toString(), permanentLocked: p.positionState.permanentLockedLiquidity.toString()})),
  };
  r.checks = {
    fixedSupply: r.mintAuthority === null && r.freezeAuthority === null && mi.supply <= SUPPLY_RAW, // only burns can change it, downward
    metadataCorrect: mdName === P.name && mdSymbol === P.symbol && mdUri === P.uri && r.metadata.tokenStandard === 'Fungible' && r.metadata.updateAuthority === ADMIN.publicKey.toBase58(),
    floorIsOneSat: Math.abs(r.floorSat - Number(P.floorSat)) < 1e-6,
    priceAtOrAboveFloor: ps.sqrtPrice.gte(ps.sqrtMinPrice),
    allLiquidityLocked: locked === total || N.name !== 'mainnet' && locked > 0n,
    // every BET outside the pool can be sold back into the locked liquidity, and the pool holds the cbBTC for it
    floorBacked: circulating <= lockedAbsorbsA + UNIT && vB >= lockedOwesB,
  };
  return r;
}
async function status() {
  const r = await verify();
  const sp = await C.getAccountInfo(SOLPOOL, 'finalized');
  if (sp) { const amm = new CpAmm(C); const s = await amm.fetchPoolState(SOLPOOL); r.solPool = {pool: SOLPOOL.toBase58(), bet: await tokenBal(s.tokenAVault), lamports: await tokenBal(s.tokenBVault), lockedLiquidity: s.permanentLockLiquidity.toString()}; }
  r.balances = {payerSol: sol(await C.getBalance(PAYER.publicKey, 'finalized')), ownerSol: sol(await C.getBalance(OWNER.publicKey, 'finalized')), ownerBet: await tokenBal(ownerAta(MINT)), ownerCbBtc: await tokenBal(ownerAta(CBBTC))};
  out(r);
  if (!Object.values(r.checks).every(Boolean)) { console.error('CHECK FAILED', r.checks); process.exit(1); }
}

// Swap against the floor pool. --wallet: keypair file (default: owner). buy = cbBTC sats in, sell = BET raw in.
async function swap() {
  const w = opt('wallet') ? kpFile(opt('wallet')) : OWNER;
  const side = opt('side'); assert(side === 'buy' || side === 'sell', '--side buy|sell');
  const amount = BigInt(opt('amount')); assert(amount > 0n);
  const amm = new CpAmm(C), ps = await amm.fetchPoolState(POOL);
  const [inM, outM] = side === 'buy' ? [CBBTC, MINT] : [MINT, CBBTC];
  const q = amm.getQuote({inAmount: new BN(amount.toString()), inputTokenMint: inM, slippage: Number(opt('slippage') || 1), poolState: ps, currentTime: Math.floor(Date.now() / 1000), currentSlot: 0, tokenADecimal: P.decimals, tokenBDecimal: 8});
  const t = await amm.swap({payer: w.publicKey, pool: POOL, inputTokenMint: inM, outputTokenMint: outM, amountIn: new BN(amount.toString()), minimumAmountOut: q.minSwapOutAmount,
    tokenAVault: ps.tokenAVault, tokenBVault: ps.tokenBVault, tokenAMint: ps.tokenAMint, tokenBMint: ps.tokenBMint, tokenAProgram: TOKEN_PROGRAM_ID, tokenBProgram: TOKEN_PROGRAM_ID, referralTokenAccount: null});
  const b = await buildTx(t.instructions.filter(i => !i.programId.equals(ComputeBudgetProgram.programId)), [w], w);
  const outAta = getAssociatedTokenAddressSync(outM, w.publicKey);
  const res = {wallet: w.publicKey.toBase58(), side, in: amount, quotedOut: BigInt(q.swapOutAmount.toString()), minOut: BigInt(q.minSwapOutAmount.toString()), priceBeforeSat: satPerBet(ps.sqrtPrice)};
  if (!SEND) return out({dryRun: true, simulated: 'ok', ...res});
  const before = await tokenBal(outAta);
  const sig = await sendFinal(b, `swap-${side}`);
  const after = await amm.fetchPoolState(POOL);
  out({signature: sig, ...res, received: (await tokenBal(outAta)) - before, priceAfterSat: satPerBet(after.sqrtPrice)});
}

// Owner's BET/SOL pool (unlocked). Range 0.5x..4x around the current floor-pool price converted to SOL.
async function solpool() {
  assert(!(await C.getAccountInfo(SOLPOOL, 'finalized')), `BET/SOL pool already exists: ${SOLPOOL.toBase58()}`);
  const solUse = BigInt(Math.round(Number(opt('sol')) * 1e9)), betUse = BigInt(Math.round(Number(opt('bet')) * Number(UNIT)));
  assert(solUse > 0n && betUse > 0n, '--sol and --bet required');
  const solInBtc = Number(opt('sol-in-btc')); assert(solInBtc > 0 && solInBtc < 0.1, '--sol-in-btc <BTC per SOL> required (checked against two exchanges by the operator)');
  const amm = new CpAmm(C), fp = await amm.fetchPoolState(POOL);
  const sat = satPerBet(fp.sqrtPrice); // current BET price in sats
  const lamportsPerRaw = sat * 1e-8 / solInBtc * 1e9 / Number(UNIT);
  const S = 10n ** 12n, sq = f => new BN(isqrt(Q128 * BigInt(Math.round(lamportsPerRaw * f * 1e12)) / S).toString());
  const sqrtP = sq(1), sqrtLo = sq(Number(opt('low') || 0.5)), sqrtHi = sq(Number(opt('high') || 4));
  const La = getLiquidityDeltaFromAmountA(new BN(betUse.toString()), sqrtP, sqrtHi, CollectFeeMode.BothToken), Lb = getLiquidityDeltaFromAmountB(new BN(solUse.toString()), sqrtLo, sqrtP, CollectFeeMode.BothToken);
  const L = BN.min(La, Lb);
  const needA = getAmountAFromLiquidityDelta(sqrtP, sqrtHi, L, Rounding.Up, CollectFeeMode.BothToken), needB = getAmountBFromLiquidityDelta(sqrtLo, sqrtP, L, Rounding.Up, CollectFeeMode.BothToken);
  assert(BigInt(needA.toString()) <= await tokenBal(ownerAta(MINT)), 'owner lacks BET');
  assert(BigInt(needB.toString()) + 30_000_000n <= BigInt(await C.getBalance(OWNER.publicKey, 'finalized')), 'owner lacks SOL (needs pool SOL + 0.03 rent)');
  const nftFile = `${ROOT}/state-${N.name}-solpool-position-nft.json`;
  if (!existsSync(nftFile)) writeFileSync(nftFile, JSON.stringify(Array.from(Keypair.generate().secretKey)), {mode: 0o600, flag: 'wx'});
  const nft = kpFile(nftFile);
  const baseFee = getBaseFeeParams({baseFeeMode: BaseFeeMode.FeeTimeSchedulerLinear, feeTimeSchedulerParam: {startingFeeBps: 30, endingFeeBps: 30, numberOfPeriod: 0, totalDuration: 0}});
  const {tx, pool: p} = await amm.createCustomPool({payer: OWNER.publicKey, creator: OWNER.publicKey, positionNft: nft.publicKey, tokenAMint: MINT, tokenBMint: NATIVE_MINT, tokenAAmount: needA, tokenBAmount: needB,
    sqrtMinPrice: sqrtLo, sqrtMaxPrice: sqrtHi, liquidityDelta: L, initSqrtPrice: sqrtP, poolFees: {baseFee, compoundingFeeBps: 0, padding: 0, dynamicFee: null}, hasAlphaVault: false,
    activationType: ActivationType.Timestamp, collectFeeMode: CollectFeeMode.BothToken, activationPoint: null, tokenAProgram: TOKEN_PROGRAM_ID, tokenBProgram: TOKEN_PROGRAM_ID, isLockLiquidity: false});
  assert(p.equals(SOLPOOL));
  const b = await buildTx(tx.instructions.filter(i => !i.programId.equals(ComputeBudgetProgram.programId)), [OWNER, nft], OWNER);
  const res = {pool: SOLPOOL.toBase58(), bet: needA.toString(), sol: sol(BigInt(needB.toString())), betPriceSat: sat, locked: false};
  if (!SEND) return out({dryRun: true, simulated: 'ok', ...res});
  out({signature: await sendFinal(b, 'solpool'), ...res});
}
async function withdrawSol() {
  const pct = BigInt(opt('percent') || 100); assert(pct > 0n && pct <= 100n);
  const amm = new CpAmm(C), ps = await amm.fetchPoolState(SOLPOOL);
  const [pos] = await amm.getUserPositionByPool(SOLPOOL, OWNER.publicKey); assert(pos, 'no BET/SOL position');
  const common = {owner: OWNER.publicKey, position: pos.position, positionNftAccount: pos.positionNftAccount, poolState: ps, positionState: pos.positionState, tokenAAmountThreshold: new BN(0), tokenBAmountThreshold: new BN(0), vestings: [], currentPoint: new BN(Math.floor(Date.now() / 1000))};
  const t = pct === 100n ? await amm.removeAllLiquidityAndClosePosition(common)
    : await amm.removeLiquidity({...common, liquidityDelta: pos.positionState.unlockedLiquidity.mul(new BN(pct.toString())).div(new BN(100)), tokenAMint: ps.tokenAMint, tokenBMint: ps.tokenBMint, tokenAVault: ps.tokenAVault, tokenBVault: ps.tokenBVault, tokenAProgram: TOKEN_PROGRAM_ID, tokenBProgram: TOKEN_PROGRAM_ID});
  const b = await buildTx(t.instructions.filter(i => !i.programId.equals(ComputeBudgetProgram.programId)), [OWNER], OWNER);
  if (!SEND) return out({dryRun: true, simulated: 'ok', percent: pct});
  const [s0, b0] = [await C.getBalance(OWNER.publicKey, 'finalized'), await tokenBal(ownerAta(MINT))];
  const sig = await sendFinal(b, 'withdraw-sol');
  out({signature: sig, percent: pct, receivedBet: (await tokenBal(ownerAta(MINT))) - b0, solChange: sol(BigInt(await C.getBalance(OWNER.publicKey, 'finalized')) - BigInt(s0))});
}
async function claim() {
  const amm = new CpAmm(C), ps = await amm.fetchPoolState(POOL);
  const [pos] = await amm.getUserPositionByPool(POOL, OWNER.publicKey); assert(pos, 'no floor position');
  const t = await amm.claimPositionFee({owner: OWNER.publicKey, position: pos.position, pool: POOL, positionNftAccount: pos.positionNftAccount, tokenAMint: ps.tokenAMint, tokenBMint: ps.tokenBMint, tokenAVault: ps.tokenAVault, tokenBVault: ps.tokenBVault, tokenAProgram: TOKEN_PROGRAM_ID, tokenBProgram: TOKEN_PROGRAM_ID, receiver: OWNER.publicKey, feePayer: OWNER.publicKey});
  const b = await buildTx(t.instructions.filter(i => !i.programId.equals(ComputeBudgetProgram.programId)), [OWNER], OWNER);
  if (!SEND) return out({dryRun: true, simulated: 'ok'});
  const c0 = await tokenBal(ownerAta(CBBTC));
  const sig = await sendFinal(b, 'claim');
  out({signature: sig, cbBtcFeesClaimedSats: (await tokenBal(ownerAta(CBBTC))) - c0});
}

// Buyback & burn: claim the locked position's trading fees (cbBTC), spend --share % of them (default 50) buying BET
// from the floor pool, and burn exactly the BET received. The other share stays with the owner as income.
// Each burn permanently raises the guaranteed floor (see verify). Journal records every burn.
async function buybackBurn() {
  const share = BigInt(opt('share') || P.burnShare); assert(share > 0n && share <= 100n, '--share 1..100');
  const stopRaw = P.burnStopSupply * UNIT;
  assert((await getMint(C, MINT, 'finalized')).supply > stopRaw, `burns have ended: supply is at the ${P.burnStopSupply} BET stop line`);
  const minSats = BigInt(opt('min-sats') || 1000);
  const amm = new CpAmm(C), cbAta = ownerAta(CBBTC), betAta = ownerAta(MINT);
  const [pos] = await amm.getUserPositionByPool(POOL, OWNER.publicKey); assert(pos, 'no floor position');
  let ps = await amm.fetchPoolState(POOL);
  const before = await verify();
  // --claimed-sats=N: the owner already claimed N sats of fees by hand (e.g. in the Meteora UI); skip the claim and burn share% of N.
  const preClaimed = opt('claimed-sats') ? BigInt(opt('claimed-sats')) : null;
  let claimSig, claimed;
  if (preClaimed !== null) {
    assert(preClaimed > 0n, '--claimed-sats must be > 0');
    assert((await tokenBal(cbAta)) >= preClaimed * share / 100n, 'owner cbBTC balance is below the burn share');
    claimSig = 'manual-claim'; claimed = preClaimed;
  } else {
  // 1) claim fees
  const ct = await amm.claimPositionFee({owner: OWNER.publicKey, position: pos.position, pool: POOL, positionNftAccount: pos.positionNftAccount, tokenAMint: ps.tokenAMint, tokenBMint: ps.tokenBMint, tokenAVault: ps.tokenAVault, tokenBVault: ps.tokenBVault, tokenAProgram: TOKEN_PROGRAM_ID, tokenBProgram: TOKEN_PROGRAM_ID, receiver: OWNER.publicKey, feePayer: OWNER.publicKey});
  const cb = await buildTx(ct.instructions.filter(i => !i.programId.equals(ComputeBudgetProgram.programId)), [OWNER], OWNER);
  if (!SEND) return out({dryRun: true, simulated: 'claim ok', share: Number(share), note: 'swap + burn are simulated after the claim lands'});
  const c0 = await tokenBal(cbAta);
  claimSig = await sendFinal(cb, 'claim-for-burn');
  claimed = (await tokenBal(cbAta)) - c0;
  }
  const spend = claimed * share / 100n;
  if (spend < minSats) return out({claimSignature: claimSig, claimedSats: claimed, spentSats: 0n, note: `share ${spend} sats below --min-sats ${minSats}; kept for next time`});
  // 2) buy BET with the burn share
  ps = await amm.fetchPoolState(POOL);
  const q = amm.getQuote({inAmount: new BN(spend.toString()), inputTokenMint: CBBTC, slippage: 1, poolState: ps, currentTime: Math.floor(Date.now() / 1000), currentSlot: 0, tokenADecimal: P.decimals, tokenBDecimal: 8});
  const st = await amm.swap({payer: OWNER.publicKey, pool: POOL, inputTokenMint: CBBTC, outputTokenMint: MINT, amountIn: new BN(spend.toString()), minimumAmountOut: q.minSwapOutAmount,
    tokenAVault: ps.tokenAVault, tokenBVault: ps.tokenBVault, tokenAMint: ps.tokenAMint, tokenBMint: ps.tokenBMint, tokenAProgram: TOKEN_PROGRAM_ID, tokenBProgram: TOKEN_PROGRAM_ID, referralTokenAccount: null});
  if (!SEND) return out({dryRun: true, claimedSats: claimed, spendSats: spend, quote: Object.fromEntries(Object.entries(q).map(([k,v]) => [k, v?.toString?.() ?? v]))});
  const b0 = await tokenBal(betAta);
  const swapSig = await sendFinal(await buildTx(st.instructions.filter(i => !i.programId.equals(ComputeBudgetProgram.programId)), [OWNER], OWNER), 'buyback');
  let bought = (await tokenBal(betAta)) - b0; assert(bought > 0n, 'buyback received no BET');
  const supplyNow = (await getMint(C, MINT, 'finalized')).supply;
  if (supplyNow - bought < stopRaw) bought = supplyNow - stopRaw; // never burn below the stop line; any remainder stays with the owner
  // 3) burn exactly what was bought
  const burnSig = await sendFinal(await buildTx([createBurnInstruction(betAta, MINT, OWNER.publicKey, bought)], [OWNER], OWNER), 'burn');
  log({event: 'burn', raw: bought.toString(), cbBtcSpent: spend.toString(), claimSignature: claimSig, buybackSignature: swapSig, burnSignature: burnSig});
  const after = await verify();
  assert(after.guaranteedFloorSat > before.guaranteedFloorSat, 'floor did not rise');
  out({claimSignature: claimSig, buybackSignature: swapSig, burnSignature: burnSig, claimedSats: claimed, spentSats: spend, keptSats: claimed - spend,
    burnedBet: Number(bought) / Number(UNIT), totalBurnedBet: Number(after.burned) / Number(UNIT), supplyBet: Number(after.supply) / Number(UNIT),
    guaranteedFloorBefore: before.guaranteedFloorSat, guaranteedFloorAfter: after.guaranteedFloorSat, priceSat: after.priceSat, checks: after.checks});
}

// Negative proofs: these must FAIL in simulation (exit non-zero). Nothing is ever sent.
async function tryMint() { await buildTx([createMintToInstruction(MINT, ownerAta(MINT), PAYER.publicKey, 1n)], [PAYER]); console.log('UNEXPECTED: minting more BET simulated OK'); }
async function tryUnlock() {
  const amm = new CpAmm(C), ps = await amm.fetchPoolState(POOL);
  const [pos] = await amm.getUserPositionByPool(POOL, OWNER.publicKey);
  const t = await amm.removeLiquidity({owner: OWNER.publicKey, position: pos.position, positionNftAccount: pos.positionNftAccount, poolState: ps, positionState: pos.positionState, liquidityDelta: new BN(1_000_000),
    tokenAAmountThreshold: new BN(0), tokenBAmountThreshold: new BN(0), vestings: [], currentPoint: new BN(Math.floor(Date.now() / 1000)), tokenAMint: ps.tokenAMint, tokenBMint: ps.tokenBMint, tokenAVault: ps.tokenAVault, tokenBVault: ps.tokenBVault, tokenAProgram: TOKEN_PROGRAM_ID, tokenBProgram: TOKEN_PROGRAM_ID});
  await buildTx(t.instructions.filter(i => !i.programId.equals(ComputeBudgetProgram.programId)), [OWNER], OWNER); console.log('UNEXPECTED: withdrawing from the locked floor position simulated OK');
}
const T = {'buyback-burn': buybackBurn, 'try-mint': tryMint, 'try-unlock': tryUnlock, plan, create, pool, swap, solpool, 'withdraw-sol': withdrawSol, claim, status};
if (!T[cmd]) { console.error('usage: node v2/floor.mjs plan|create|pool|swap|solpool|withdraw-sol|claim|status [--send]'); process.exit(2); }
await T[cmd]();
