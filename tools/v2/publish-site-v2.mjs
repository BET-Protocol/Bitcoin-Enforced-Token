// Build the website registry (release.json) for BET v2 from finalized on-chain state + the launch journal.
// usage: BET_NET=mainnet node v2/publish-site-v2.mjs live [--out <file>] [--push]
//   default --out: /home/deploy/BET/site-v2/release.json. --push commits & pushes the site worktree (mainnet only).
import {readFileSync, writeFileSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import assert from 'node:assert/strict';
import {Keypair, PublicKey} from '@solana/web3.js';
import {getMint} from '@solana/spl-token';
import {CpAmm, deriveCustomizablePoolAddress} from '@meteora-ag/cp-amm-sdk';
import {net, conn, MPL, CBBTC_MINT} from '../lib.mjs';
const N = net(), C = conn(N), args = process.argv.slice(2);
const opt = k => { const i = args.indexOf(`--${k}`); return i >= 0 ? args[i + 1] : undefined; };
const SITE = '/home/deploy/BET/site-v2', OUT = opt('out') || `${SITE}/release.json`;
assert.equal(args[0], 'live', 'usage: publish-site-v2.mjs live');
const MINT = Keypair.fromSecretKey(Uint8Array.from(JSON.parse(readFileSync('/home/deploy/BET/solo-launch/v2/keys/mint.json', 'utf8')))).publicKey;
const POOL = deriveCustomizablePoolAddress(MINT, new PublicKey(CBBTC_MINT));
const journal = readFileSync(`/home/deploy/BET/solo-launch/v2/journal-${N.name}.jsonl`, 'utf8').trim().split('\n').map(l => JSON.parse(l));
const sigOf = label => { const e = journal.filter(j => j.event === 'finalized' && j.label === label).pop(); assert(e, `no finalized ${label} in journal`); return e.signature; };
const mi = await getMint(C, MINT, 'finalized');
assert(mi.mintAuthority === null && mi.freezeAuthority === null && mi.decimals === 6 && mi.supply <= 21_000_000_000_000n && mi.supply > 0n, 'mint state wrong');
const amm = new CpAmm(C), ps = await amm.fetchPoolState(POOL);
assert(!ps.permanentLockLiquidity.isZero(), 'floor pool not locked');
const [pos] = await amm.getUserPositionByPool(POOL, new PublicKey('TbAdsLU6HhP6qHqkjXR9vhNohPLejaHrv7yxdcZpBFU'));
assert(pos && pos.positionState.unlockedLiquidity.isZero(), 'owner position missing or partly unlocked');
const r = JSON.parse(readFileSync(`${SITE}/release.json`, 'utf8'));
r.stage = 'live';
r.token = {mint: MINT.toBase58(), metadata: PublicKey.findProgramAddressSync([Buffer.from('metadata'), new PublicKey(MPL).toBuffer(), MINT.toBuffer()], new PublicKey(MPL))[0].toBase58(), creationSignature: sigOf('create')};
r.floorPool = {pool: POOL.toBase58(), position: pos.position.toBase58(), lockedLiquidity: pos.positionState.permanentLockedLiquidity.toString(), lockSignature: sigOf('pool')};
r.solPool ??= null;
r.burns = journal.filter(j => j.event === 'burn').map(j => ({bet: (Number(j.raw) / 1e6).toFixed(6), cbBtcSats: j.cbBtcSpent, signature: j.burnSignature, time: j.t}));
writeFileSync(OUT, JSON.stringify(r, null, 1) + '\n');
console.log(JSON.stringify({written: OUT, token: r.token, floorPool: r.floorPool}, null, 1));
if (args.includes('--push')) {
  assert.equal(N.name, 'mainnet', '--push is mainnet only');
  const git = (...a) => execFileSync('git', ['-C', SITE, ...a], {stdio: 'inherit'});
  git('add', '-A'); git('commit', '-m', `Publish BET live: ${MINT.toBase58()}`); git('push', 'origin', 'HEAD:main');
}
