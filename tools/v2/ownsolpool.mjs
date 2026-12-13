// Project-owned BET/SOL pool on a public Meteora DAMM v2 config (0.25% flat fee, fees in SOL, unlocked).
// Price is set equal to the official BET/cbBTC pool price converted at the live SOL->cbBTC rate. Dry run unless --send.
import { Connection, Keypair, PublicKey, Transaction, ComputeBudgetProgram } from '@solana/web3.js';
import { CpAmm, derivePoolAddress, getPriceFromSqrtPrice } from '@meteora-ag/cp-amm-sdk';
import { TOKEN_PROGRAM_ID, NATIVE_MINT, getAssociatedTokenAddressSync } from '@solana/spl-token';
import BN from 'bn.js'; import fs from 'node:fs';
const SEND = process.argv.includes('--send'), opt = k => (process.argv.find(a => a.startsWith(`--${k}=`)) || '').split('=')[1];
const C = new Connection('https://api.mainnet-beta.solana.com', 'confirmed');
const OWNER = Keypair.fromSecretKey(Uint8Array.from(JSON.parse(fs.readFileSync('/home/deploy/BET/production-v1/keys/recipient.json'))));
if (OWNER.publicKey.toBase58() !== 'TbAdsLU6HhP6qHqkjXR9vhNohPLejaHrv7yxdcZpBFU') throw Error('wrong key');
const BET = new PublicKey('i4oE1DgCZ9sxmgCKAF58ovVSafbpJ8bdjuaUbMriBET'), CBBTC = new PublicKey('cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij');
const FLOOR_POOL = new PublicKey('66j9aKN3JhhfWPxNDZaFugL6Q1CxVdYz1cDantS9BL4D'), CONFIG = new PublicKey('EQbqYxecZuJsVt6g5QbKTWpNWa3QyWQE5NWz5AZBAiNv');
const amm = new CpAmm(C);
const POOL = derivePoolAddress(CONFIG, BET, NATIVE_MINT);
if (await C.getAccountInfo(POOL)) throw Error('pool already exists: ' + POOL.toBase58());
const cfg = await amm.fetchConfigState(CONFIG);
// 1) official price (sats per BET) and live SOL->cbBTC rate
const fp = await amm.fetchPoolState(FLOOR_POOL);
const satPerBet = Number(getPriceFromSqrtPrice(fp.sqrtPrice, 6, 8)) * 1e8;
const q = await (await fetch('https://lite-api.jup.ag/swap/v1/quote?inputMint=So11111111111111111111111111111111111111112&outputMint=' + CBBTC + '&amount=1000000000&slippageBps=50')).json();
const satsPerSol = Number(q.outAmount); if (!(satsPerSol > 1000)) throw Error('bad SOL rate');
// 2) amounts at that price
const solLamports = BigInt(Math.round(Number(opt('sol')) * 1e9)); if (!(solLamports > 0n)) throw Error('--sol required');
const betRaw = BigInt(Math.round(Number(solLamports) / 1e9 * satsPerSol / satPerBet * 1e6));
const prep = amm.preparePoolCreationParams({tokenAAmount: new BN(betRaw.toString()), tokenBAmount: new BN(solLamports.toString()), minSqrtPrice: cfg.sqrtMinPrice, maxSqrtPrice: cfg.sqrtMaxPrice});
const poolSatPerBet = Number(getPriceFromSqrtPrice(prep.initSqrtPrice, 6, 9)) * satsPerSol;
const nftFile = '/home/deploy/BET/solo-launch/state-mainnet-own-solpool-position-nft.json';
if (!fs.existsSync(nftFile)) fs.writeFileSync(nftFile, JSON.stringify(Array.from(Keypair.generate().secretKey)), {mode: 0o600, flag: 'wx'});
const nft = Keypair.fromSecretKey(Uint8Array.from(JSON.parse(fs.readFileSync(nftFile))));
const tx = await amm.createPool({creator: OWNER.publicKey, payer: OWNER.publicKey, config: CONFIG, positionNft: nft.publicKey, tokenAMint: BET, tokenBMint: NATIVE_MINT,
  initSqrtPrice: prep.initSqrtPrice, liquidityDelta: prep.liquidityDelta, tokenAAmount: new BN(betRaw.toString()), tokenBAmount: new BN(solLamports.toString()), activationPoint: null,
  tokenAProgram: TOKEN_PROGRAM_ID, tokenBProgram: TOKEN_PROGRAM_ID, isLockLiquidity: false});
const t = new Transaction().add(ComputeBudgetProgram.setComputeUnitLimit({units: 400000}), ...tx.instructions.filter(i => !i.programId.equals(ComputeBudgetProgram.programId)));
t.feePayer = OWNER.publicKey; t.recentBlockhash = (await C.getLatestBlockhash('finalized')).blockhash; t.sign(OWNER, nft);
const bal0 = await C.getBalance(OWNER.publicKey);
const sim = await C.simulateTransaction(t);
const info = {pool: POOL.toBase58(), config: CONFIG.toBase58(), positionNft: nft.publicKey.toBase58(), officialSatPerBet: satPerBet, satsPerSol, bet: Number(betRaw) / 1e6, sol: Number(solLamports) / 1e9, newPoolSatPerBet: poolSatPerBet, walletSol: bal0 / 1e9, simErr: sim.value.err, simLogsTail: (sim.value.logs || []).slice(-3)};
console.log(JSON.stringify(info, null, 1));
if (sim.value.err) process.exit(1);
if (!SEND) process.exit(0);
const sig = await C.sendRawTransaction(t.serialize(), {maxRetries: 5}); console.log('sent', sig);
for (let i = 0; i < 90; i++) { const st = (await C.getSignatureStatuses([sig])).value[0]; if (st?.err) throw Error('failed ' + JSON.stringify(st.err)); if (st?.confirmationStatus === 'finalized') break; await new Promise(r => setTimeout(r, 2000)); }
const bal1 = await C.getBalance(OWNER.publicKey);
console.log(JSON.stringify({signature: sig, pool: POOL.toBase58(), solSpentTotal: (bal0 - bal1) / 1e9, rentAndFees: (bal0 - bal1) / 1e9 - Number(solLamports) / 1e9, walletSolLeft: bal1 / 1e9}));
