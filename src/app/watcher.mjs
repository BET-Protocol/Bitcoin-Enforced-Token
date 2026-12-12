// BET watcher — the only server-side automation. No inbound network service: it only reads
// Bitcoin (two explorers that must agree) and Solana, and sends transactions it has verified.
//   BET_NET=mainnet|rehearsal node app/watcher.mjs once|run|report|approve <receipt>|approve-deposit <txid:vout>
// Deposits: a mature (6 conf, both explorers) vault output whose transaction carries exactly one
//   OP_RETURN "BET1"+<Solana wallet> is minted 1:1 to that wallet. Anything else is HELD (never minted).
//   Any number of deposits mint while redemptions are open (controller V1.1).
// Redemptions: every open burn receipt is paid from the vault to the burner's own BTC address. Many
//   receipts share one Bitcoin transaction (a batch) so each pays only a share of the network fee.
//   A batch is written to disk BEFORE broadcast and is only ever re-sent, never rebuilt, so a crash
//   cannot pay twice. After 6 confirmations each receipt is settled against its own output (txid, vout).
// Coin rule: payouts spend only coins already minted, or change of our own payouts (every input of the
//   creating transaction is the vault, which only the vault keys can sign). Held coins are never spent.
import {readFileSync, writeFileSync, existsSync, mkdirSync, readdirSync, unlinkSync, appendFileSync, renameSync} from 'node:fs';
import assert from 'node:assert/strict';
import {PublicKey, TransactionInstruction} from '@solana/web3.js';
import {createAssociatedTokenAccountIdempotentInstruction} from '@solana/spl-token';
import {ROOT, net, conn, loadKeys, identities, observeVault, verifyDeposit, getJson, BTC_COSIGNERS, MIN_CONF} from '../lib.mjs';
import {builders} from '/home/deploy/BET/BET-V1.1/tools/client.mjs';
import {fee, monetaryOk, MIN_SATS, DUST, RECEIPT_SIZE, parseConfig, parseRedeemReceipt, parseDepositTag, depositPda, ata, destinationOk, hex, btc} from './core.mjs';
import {makeSender} from './send.mjs';

const N = net(), C = conn(N);
const POLICY = {...JSON.parse(readFileSync(new URL('./policy.json', import.meta.url), 'utf8'))[N.name], ...JSON.parse(process.env.BET_POLICY_OVERRIDE || '{}')};
const STATE = `${ROOT}/state-${N.name}`;
for (const d of ['', '/batches', '/batches/done', '/approvals']) mkdirSync(STATE + d, {recursive: true, mode: 0o700});
const JOURNAL = `${STATE}/watcher-journal.jsonl`, SEEN = `${STATE}/seen.json`;
const J = o => JSON.stringify(o, (k, v) => typeof v === 'bigint' ? v.toString() : v);
const log = o => { const r = {t: new Date().toISOString(), net: N.name, ...o}; appendFileSync(JOURNAL, J(r) + '\n', {mode: 0o600}); return r; };
const say = o => console.log(J(o));
const lim = k => POLICY[k] == null ? null : BigInt(POLICY[k]); // null = no limit

const K = loadKeys(), ID = identities(K, N.btc);
const PROGRAM = new PublicKey(ID.program), MINT = new PublicKey(ID.mint), CONFIG = new PublicKey(ID.config), PAYER = K.sol.payer;
const QUORUM = [K.sol['attestor-server'], K.sol['attestor-owner']];
const QPUB = QUORUM.map(k => ({pub: k.publicKey.toBase58()}));
const S = makeSender(C, log);
const toIx = i => new TransactionInstruction({programId: new PublicKey(i.program), keys: i.keys.map(k => ({pubkey: new PublicKey(k.pub), isSigner: k.s, isWritable: k.w})), data: Buffer.from(i.data)});
const B = holder => builders(ID.program, {payer: {pub: ID.payer}, mint: {pub: ID.mint}, holder: {pub: holder}, account: {pub: ata(holder, MINT).toBase58()}, keys: ID.attestors.map(pub => ({pub})), newkeys: []});
const VAULT_SCRIPT = ID.vault.script;
const VAULT_MS = (() => { const pubs = BTC_COSIGNERS.map(r => K.btc[r].acct.deriveChild(0).deriveChild(0).publicKey); return btc.p2ms(2, pubs.slice().sort((a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)))); })();
const VAULT_PRIV = BTC_COSIGNERS.slice(0, 2).map(r => K.btc[r].acct.deriveChild(0).deriveChild(0).privateKey);

async function genesisCheck() { if (N.name === 'mainnet') assert.equal(await C.getGenesisHash(), '5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d'); }
async function config() { return parseConfig((await C.getAccountInfo(CONFIG, 'finalized')).data); }
async function supply() { const d = (await C.getAccountInfo(MINT, 'finalized')).data; return d.readBigUInt64LE(36); }
async function exists(keys) { const out = []; for (let i = 0; i < keys.length; i += 100) out.push(...(await C.getMultipleAccountsInfo(keys.slice(i, i + 100), 'finalized')).map(a => !!a)); return out; }

// ---------- Bitcoin reads (both explorers must agree) ----------
async function txBoth(txid) {
  const v = await Promise.all(N.explorers.map(e => getJson(`${e}/tx/${txid}`)));
  assert(v[0] && v[1], `transaction ${txid} missing on an explorer`);
  const shape = t => t.vout.map(o => `${o.scriptpubkey}:${o.value}`).join('|') + '<' + t.vin.map(i => `${i.txid}:${i.vout}:${i.prevout?.scriptpubkey}`).join('|');
  assert.equal(shape(v[0]), shape(v[1]), `explorers disagree on ${txid}`);
  return v;
}
async function confirmations(txid) {
  const r = await Promise.all(N.explorers.map(async e => {
    const t = await getJson(`${e}/tx/${txid}`); if (!t?.status?.confirmed) return 0;
    const blk = await getJson(`${e}/block/${t.status.block_hash}/status`); if (!blk?.in_best_chain) return 0;
    return (await getJson(`${e}/blocks/tip/height`)) - t.status.block_height + 1;
  }));
  return Math.min(...r);
}
async function broadcast(rawHex) {
  return Promise.all(N.explorers.map(async e => { try { const r = await fetch(`${e}/tx`, {method: 'POST', body: rawHex, signal: AbortSignal.timeout(20000)}); return {e, ok: r.ok, body: (await r.text()).slice(0, 200)}; } catch (x) { return {e, ok: false, body: x.message}; } }));
}
async function feeRate() {
  const rates = [];
  for (const e of N.explorers) {
    const a = await getJson(`${e}/v1/fees/recommended`).catch(() => null); if (a?.halfHourFee) { rates.push(a.halfHourFee); continue; }
    const b = await getJson(`${e}/fee-estimates`).catch(() => null); if (b?.['3']) rates.push(b['3']);
  }
  assert(rates.length, 'no fee estimate available');
  return Math.min(POLICY.maxFeeRate, Math.max(POLICY.minFeeRate, Math.ceil(Math.max(...rates))));
}

// ---------- payout batches (local, durable) ----------
const loadBatches = () => readdirSync(`${STATE}/batches`).filter(f => f.endsWith('.json')).map(f => JSON.parse(readFileSync(`${STATE}/batches/${f}`, 'utf8')));
const doneBatches = () => readdirSync(`${STATE}/batches/done`).filter(f => f.endsWith('.json')).map(f => JSON.parse(readFileSync(`${STATE}/batches/done/${f}`, 'utf8')));

// Vault as the attestors see it: mature coins (both explorers) plus change of our own payout batches
// that is not yet mature. A batch's inputs leave the explorers' coin list as soon as it is in the
// mempool and its change appears there; counting that change keeps the observation exact.
async function vaultView(batches = loadBatches()) {
  const v = await observeVault(ID.vault.address, N);
  const mature = new Set(v.coins.map(c => `${c.txid}:${c.vout}`));
  const own = [];
  for (const b of batches) {
    if (b.changeVout == null || mature.has(`${b.txid}:${b.changeVout}`)) continue;
    const seen = await Promise.all(N.explorers.map(async e => { const t = await getJson(`${e}/tx/${b.txid}`).catch(() => null); const s = await getJson(`${e}/tx/${b.txid}/outspend/${b.changeVout}`).catch(() => null); return !!t && !!s && !s.spent; }));
    if (seen.every(Boolean)) own.push({txid: b.txid, vout: b.changeVout, value: Number(b.change), conf: await confirmations(b.txid).catch(() => 0), own: true});
  }
  return {tip: v.tip, coins: v.coins, own, observed: v.observed + own.reduce((s, c) => s + c.value, 0)};
}

// Classify every mature vault coin: minted (deposit receipt exists), change (all inputs are the vault),
// tagged deposit, or held.
async function classify(view) {
  const minted = await exists(view.coins.map(c => depositPda(PROGRAM, MINT, c.txid, c.vout)));
  const out = [];
  for (const [i, c] of view.coins.entries()) {
    if (minted[i]) { out.push({...c, kind: 'minted'}); continue; }
    const [t] = await txBoth(c.txid);
    if (t.vin.length && t.vin.every(x => x.prevout?.scriptpubkey === VAULT_SCRIPT)) { out.push({...c, kind: 'change'}); continue; }
    const tag = parseDepositTag(t.vout.map(o => o.scriptpubkey));
    out.push(tag.holder ? {...c, kind: 'deposit', holder: tag.holder} : {...c, kind: 'held', reason: tag.error});
  }
  return out;
}

// Send instructions in small groups; each instruction that checks the revision gets rev, rev+1, ...
async function sendGroups(items, ixsFor, label, per) {
  const sigs = [];
  for (let i = 0; i < items.length;) {
    let n = Math.min(per, items.length - i), sig;
    for (;;) {
      const rev = Number((await config()).revision);
      const ixs = items.slice(i, i + n).flatMap((it, k) => ixsFor(it, rev + k));
      try { sig = await S.run(ixs, [PAYER, ...QUORUM], PAYER, `${label} x${n}`); break; }
      catch (e) { if (n > 1 && /too large|overrun|encoding|exceeds|1232|RangeError/i.test(e.message + e.name)) { n = Math.max(1, n >> 1); continue; } throw e; }
    }
    sigs.push({items: items.slice(i, i + n), signature: sig}); i += n;
  }
  return sigs;
}

// ---------- Bitcoin -> BET ----------
async function mintDeposits(cfg, coins, report) {
  if (cfg.mode !== 1) { report.deposits = 'controller paused'; return; }
  const payerSol = (await C.getBalance(PAYER.publicKey, 'finalized')) / 1e9;
  let sup = await supply();
  const todo = [];
  for (const c of coins.filter(c => c.kind === 'deposit')) {
    const id = `${c.txid}:${c.vout}`, v = BigInt(c.value);
    const approved = existsSync(`${STATE}/approvals/deposit-${c.txid}-${c.vout}`);
    let why = null;
    if (!monetaryOk(v)) why = `below minimum ${MIN_SATS} sats`;
    else if (lim('maxDepositSats') !== null && v > lim('maxDepositSats') && !approved) why = `above limit ${POLICY.maxDepositSats} sats (approve-deposit to allow)`;
    else if (lim('maxSupplySats') !== null && sup + v > lim('maxSupplySats') && !approved) why = `total limit ${POLICY.maxSupplySats} sats reached`;
    else if (payerSol < POLICY.minPayerSol) why = `payer SOL low (${payerSol}) — top up the payer`;
    else if (todo.length >= POLICY.maxMintsPerRun) why = 'next run';
    if (why) { report.held.push({id, value: c.value, holder: c.holder, reason: why}); continue; }
    const dep = await verifyDeposit(c.txid, c.vout, VAULT_SCRIPT, N); // both explorers, 6 conf, best chain, unspent
    assert.equal(dep.gross, c.value);
    todo.push({...c, gross: dep.gross, id}); sup += v;
  }
  if (!todo.length) return;
  const observed = (await vaultView()).observed;
  const sent = await sendGroups(todo, (c, rev) => {
    const holder = new PublicKey(c.holder);
    return [createAssociatedTokenAccountIdempotentInstruction(PAYER.publicKey, ata(holder, MINT), holder, MINT),
      toIx(B(c.holder).issue(rev, {txid: c.txid, vout: c.vout, gross: c.gross, observed}, QPUB))];
  }, 'mint', POLICY.mintsPerTx || 3);
  for (const g of sent) for (const c of g.items) { log({event: 'minted', deposit: c.id, holder: c.holder, amount: c.gross, signature: g.signature}); report.minted.push({id: c.id, holder: c.holder, amount: c.gross, signature: g.signature}); }
}

// ---------- BET -> Bitcoin ----------
async function openReceipts() {
  const accts = await C.getProgramAccounts(PROGRAM, {commitment: 'finalized', filters: [{dataSize: RECEIPT_SIZE}, {memcmp: {offset: 8, bytes: MINT.toBase58()}}]});
  return accts.map(a => ({address: a.pubkey.toBase58(), ...parseRedeemReceipt(a.account.data)})).filter(r => !r.paid);
}

// One transaction pays every receipt in `rs` (one output each, in order) plus change back to the vault.
// Each receipt gets gross - 0.3% fee - an equal share of the network fee; nothing more than the burned
// amounts can leave the vault. Receipts that would fall below dust at today's fee rate wait.
export function buildBatch(rs, spendable, rate) {
  const coins = [...spendable].sort((a, b) => b.value - a.value);
  let list = [...rs];
  const sign = (chosen, pays, change) => {
    const tx = new btc.Transaction({allowUnknownOutputs: true});
    for (const c of chosen) tx.addInput({txid: c.txid, index: c.vout, witnessUtxo: {script: hex.decode(VAULT_SCRIPT), amount: BigInt(c.value)}, witnessScript: VAULT_MS.script});
    list.forEach((r, i) => tx.addOutput({script: hex.decode(r.destination), amount: pays[i]}));
    if (change > 0n) tx.addOutput({script: hex.decode(VAULT_SCRIPT), amount: change});
    for (let i = 0; i < chosen.length; i++) for (const k of VAULT_PRIV) tx.signIdx(k, i);
    tx.finalize(); return tx;
  };
  const waiting = [];
  while (list.length) {
    const owed = list.map(r => r.gross - fee(r.gross)), totalOwed = owed.reduce((s, x) => s + x, 0n), totalGross = list.reduce((s, r) => s + r.gross, 0n);
    let built = null;
    for (let n = 1; n <= coins.length && !built; n++) {
      const chosen = coins.slice(0, n), sum = chosen.reduce((s, c) => s + BigInt(c.value), 0n);
      if (sum < totalOwed) continue;
      const est = sign(chosen, owed, sum - totalOwed >= DUST ? sum - totalOwed : 0n);
      const netFee = BigInt(Math.ceil(est.vsize * rate)) + 2n, share = (netFee + BigInt(list.length) - 1n) / BigInt(list.length);
      const pays = owed.map(o => o - share);
      if (pays.some(p => p < DUST)) { built = {tooSmall: true}; break; }
      let change = sum - pays.reduce((s, p) => s + p, 0n) - share * BigInt(list.length);
      if (change > 0n && change < DUST) change = 0n; // dust goes to miners; still bounded below
      const leaving = sum - change;
      if (leaving > totalGross) continue; // would remove more than was burned: use another coin
      const tx = sign(chosen, pays, change);
      built = {tx, chosen, pays, change, leaving, minerFee: leaving - pays.reduce((s, p) => s + p, 0n)};
    }
    if (!built) throw Error('vault has no spendable (already-minted) coins large enough for these redemptions');
    if (built.tooSmall) { // the smallest receipt waits for lower fees; try the rest
      const i = list.reduce((m, r, k) => r.gross < list[m].gross ? k : m, 0);
      waiting.push(list[i]); list = list.filter((_, k) => k !== i); continue;
    }
    // Independent re-check of the signed transaction.
    const {tx} = built, outs = Array.from({length: tx.outputsLength}, (_, i) => tx.getOutput(i));
    assert.equal(outs.length, list.length + (built.change > 0n ? 1 : 0));
    list.forEach((r, i) => { assert.equal(hex.encode(outs[i].script), r.destination); assert.equal(outs[i].amount, built.pays[i]); assert(built.pays[i] <= r.gross - fee(r.gross)); });
    if (built.change > 0n) { assert.equal(hex.encode(outs[list.length].script), VAULT_SCRIPT); assert.equal(outs[list.length].amount, built.change); }
    assert(built.leaving <= list.reduce((s, r) => s + r.gross, 0n), 'batch would remove more BTC than was burned');
    assert(built.minerFee >= BigInt(Math.ceil(tx.vsize * rate)), 'network fee below target');
    return {list, waiting, txid: tx.id, hex: tx.hex, pays: built.pays, change: built.change, changeVout: built.change > 0n ? list.length : null, leaving: built.leaving, minerFee: built.minerFee, inputs: built.chosen.map(c => `${c.txid}:${c.vout}`), feeRate: rate, vsize: tx.vsize};
  }
  return {list: [], waiting};
}

async function redemptions(cfg, coins, view, report) {
  const open = await openReceipts();
  assert.equal(open.reduce((s, r) => s + r.gross, 0n), cfg.pending, 'open receipts do not add up to the controller pending total');
  const openSet = new Map(open.map(r => [r.address, r]));
  const batches = loadBatches(), inBatch = new Set(batches.flatMap(b => b.receipts.map(r => r.receipt)));
  report.payouts = []; report.waiting = [];

  // 1) Existing batches: re-send if an explorer lost it; settle each receipt after 6 confirmations.
  for (const b of batches) {
    const conf = await confirmations(b.txid).catch(() => 0);
    if (conf === 0) {
      const known = await Promise.all(N.explorers.map(e => getJson(`${e}/tx/${b.txid}`).catch(() => null)));
      if (known.some(k => !k)) log({event: 'payout-broadcast', batch: b.txid, result: await broadcast(b.hex)});
      report.payouts.push({txid: b.txid, receipts: b.receipts.length, status: 'broadcast, waiting for confirmation'}); continue;
    }
    if (conf < MIN_CONF) { report.payouts.push({txid: b.txid, receipts: b.receipts.length, status: `${conf}/${MIN_CONF} confirmations`}); continue; }
    const unpaid = b.receipts.filter(r => openSet.has(r.receipt));
    if (unpaid.length) {
      const observed = (await vaultView()).observed;
      const sent = await sendGroups(unpaid, (r, rev) => [toIx(B(r.holder).settle(rev, {nonce: r.nonce, txid: b.txid, vout: r.vout, observed}, QPUB))], 'settle', POLICY.settlesPerTx || 6);
      for (const g of sent) for (const r of g.items) log({event: 'settled', receipt: r.receipt, payoutTxid: b.txid, vout: r.vout, signature: g.signature});
    }
    const still = (await openReceipts()).filter(r => b.receipts.some(x => x.receipt === r.address));
    if (!still.length) { renameSync(`${STATE}/batches/${b.txid}.json`, `${STATE}/batches/done/${b.txid}.json`); log({event: 'batch-settled', batch: b.txid}); }
    report.payouts.push({txid: b.txid, receipts: b.receipts.length, status: still.length ? 'settling' : 'settled'});
  }

  // 2) New receipts: pay them together in one new batch.
  const seen = existsSync(SEEN) ? JSON.parse(readFileSync(SEEN, 'utf8')) : {};
  const fresh = open.filter(r => !inBatch.has(r.address));
  for (const r of fresh) seen[r.address] ??= Date.now();
  for (const k of Object.keys(seen)) if (!openSet.has(k) || inBatch.has(k)) delete seen[k];
  writeFileSync(SEEN, JSON.stringify(seen), {mode: 0o600});
  if (!fresh.length) return;
  if (cfg.mode !== 1) { for (const r of fresh) report.waiting.push({receipt: r.address, gross: r.gross, status: 'paused: no new payouts'}); return; }
  const dayAgo = Date.now() - 864e5;
  let autoUsed = [...batches, ...doneBatches()].filter(b => Date.parse(b.created) > dayAgo).flatMap(b => b.receipts).filter(r => r.auto).reduce((s, r) => s + BigInt(r.gross), 0n);
  const eligible = [];
  for (const r of fresh.sort((a, b) => seen[a.address] - seen[b.address])) {
    if (r.epoch !== cfg.epoch || !destinationOk(r.destination, cfg)) { report.waiting.push({receipt: r.address, status: 'needs operator review (epoch/destination)'}); continue; }
    const approved = existsSync(`${STATE}/approvals/${r.address}`);
    const auto = POLICY.autoPay && (lim('maxAutoPaySats') === null || r.gross <= lim('maxAutoPaySats')) && (lim('maxAutoPayDaySats') === null || autoUsed + r.gross <= lim('maxAutoPayDaySats'));
    if (!approved && !auto) { report.waiting.push({receipt: r.address, gross: r.gross, status: 'awaiting approval', approve: `node app/watcher.mjs approve ${r.address}`}); continue; }
    if (!approved) autoUsed += r.gross;
    eligible.push({...r, auto: !approved});
  }
  if (!eligible.length) return;
  const oldest = (Date.now() - seen[eligible[0].address]) / 1000;
  if (oldest < POLICY.batchWaitSeconds && eligible.length < POLICY.maxBatch) { for (const r of eligible) report.waiting.push({receipt: r.address, gross: r.gross, status: 'collecting into next payout'}); return; }
  const take = eligible.slice(0, POLICY.maxBatch);
  const busy = new Set(batches.flatMap(b => b.inputs));
  const spendable = [...coins.filter(c => c.kind === 'minted' || c.kind === 'change'), ...view.own.filter(c => c.conf >= 1)].filter(c => !busy.has(`${c.txid}:${c.vout}`));
  const p = buildBatch(take, spendable, await feeRate());
  for (const r of p.waiting) report.waiting.push({receipt: r.address, gross: r.gross, status: 'too small for the current Bitcoin network fee; waiting for lower fees'});
  if (!p.list.length) return;
  const batch = {txid: p.txid, hex: p.hex, created: new Date().toISOString(), feeRate: p.feeRate, vsize: p.vsize, minerFee: p.minerFee.toString(), leaving: p.leaving.toString(),
    change: p.change.toString(), changeVout: p.changeVout, inputs: p.inputs,
    receipts: p.list.map((r, i) => ({receipt: r.address, holder: r.holder, nonce: r.nonce, gross: r.gross.toString(), fee: fee(r.gross).toString(), destination: r.destination, vout: i, pay: p.pays[i].toString(), auto: r.auto}))};
  writeFileSync(`${STATE}/batches/${p.txid}.json`, J(batch), {mode: 0o600, flag: 'wx'}); // durable BEFORE broadcast
  log({event: 'payout-written', batch: p.txid, receipts: batch.receipts.length, minerFee: p.minerFee});
  log({event: 'payout-broadcast', batch: p.txid, result: await broadcast(p.hex)});
  report.payouts.push({txid: p.txid, receipts: batch.receipts.length, status: 'broadcast'});
}

async function once() {
  await genesisCheck();
  const report = {t: new Date().toISOString(), net: N.name, minted: [], held: []};
  let view = await vaultView();
  const coins = await classify(view);
  await redemptions(await config(), coins, view, report);
  await mintDeposits(await config(), coins, report);
  for (const c of coins.filter(c => c.kind === 'held')) report.held.push({id: `${c.txid}:${c.vout}`, value: c.value, reason: c.reason});
  const [cf, sup] = [await config(), await supply()];
  view = await vaultView();
  report.backing = {supply: sup, reserve: cf.reserve, pending: cf.pending, vaultObserved: view.observed, mode: cf.mode};
  report.backing.fullyBacked = cf.reserve >= sup + cf.pending && BigInt(view.observed) >= cf.reserve - cf.pending;
  writeFileSync(`${STATE}/watcher-status.json`, J(report), {mode: 0o600});
  return report;
}

function withLock(fn) {
  const lock = `${STATE}/watcher.lock`;
  if (existsSync(lock)) { const pid = Number(readFileSync(lock, 'utf8')); try { process.kill(pid, 0); throw Error(`watcher already running (pid ${pid})`); } catch (e) { if (e.code !== 'ESRCH') throw e; unlinkSync(lock); } }
  writeFileSync(lock, String(process.pid), {flag: 'wx'});
  const release = () => { try { unlinkSync(lock); } catch {} };
  process.on('exit', release); process.on('SIGINT', () => process.exit(130)); process.on('SIGTERM', () => process.exit(143));
  return fn().finally(release);
}

const [cmd, arg] = process.argv.slice(2);
const main = {
  once: () => withLock(async () => say(await once())),
  run: () => withLock(async () => { for (;;) { try { const r = await once(); say({t: r.t, minted: r.minted.length, held: r.held.length, payouts: r.payouts?.map(p => p.status), waiting: r.waiting?.length, backed: r.backing.fullyBacked}); } catch (e) { log({event: 'error', message: e.message}); console.error('ERROR', e.message); } await new Promise(s => setTimeout(s, Number(process.env.BET_WATCH_SECONDS || 60) * 1000)); } }),
  report: async () => say(existsSync(`${STATE}/watcher-status.json`) ? JSON.parse(readFileSync(`${STATE}/watcher-status.json`, 'utf8')) : {}),
  approve: async () => { const open = await openReceipts(); assert(open.some(r => r.address === arg), 'no such open redemption'); writeFileSync(`${STATE}/approvals/${arg}`, new Date().toISOString(), {mode: 0o600}); log({event: 'approved', receipt: arg}); say({approved: arg}); },
  'approve-deposit': async () => { const [t, v] = (arg || '').split(':'); assert(/^[0-9a-f]{64}$/.test(t) && /^\d+$/.test(v), 'use txid:vout'); writeFileSync(`${STATE}/approvals/deposit-${t}-${v}`, new Date().toISOString(), {mode: 0o600}); log({event: 'approved-deposit', deposit: arg}); say({approvedDeposit: arg}); },
}[cmd];
if (!main) { console.error('usage: node app/watcher.mjs once|run|report|approve <receipt>|approve-deposit <txid:vout>'); process.exit(2); }
main().catch(e => { log({event: 'error', message: e.message}); console.error('ERROR:', e.message); if (e.logs) console.error(e.logs.join('\n')); process.exit(1); });
