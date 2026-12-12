// BET web app. Static page: talks only to the user's wallet, a Solana RPC, and two Bitcoin explorers.
import {Buffer} from 'buffer';
globalThis.Buffer = globalThis.Buffer || Buffer;
import {Connection, PublicKey, Transaction} from '@solana/web3.js';
import {MIN_SATS, RECEIPT_SIZE, fee, monetaryOk, NETWORKS, parseConfig, parseRedeemReceipt, depositPda, redeemPda, ata, burnInstruction, buildDepositPsbt, checkSignedDeposit, addressScript, destinationOk, hex, base58} from '../core.mjs';

const $ = id => document.getElementById(id);
const fmtBtc = s => (Number(s) / 1e8).toFixed(8).replace(/0+$/, '').replace(/\.$/, '') + ' BTC';
const fmtInt = n => Number(n).toLocaleString('en-US');
const store = {get: k => { try { return JSON.parse(localStorage.getItem(k) || '[]'); } catch { return []; } }, set: (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} }};

// Before launch there is no config.json: show "opening soon" and stop (no errors, no wallet prompts).
const CFG = await fetch('config.json', {cache: 'no-store'}).then(r => r.ok ? r.json() : null).catch(() => null);
if (!CFG) {
  document.querySelector('.tag').insertAdjacentHTML('afterend', '<section class="card"><h2>Opening soon</h2><p class="sub">The BET app opens here once the official mint and pool are live. The official mint address is published on the <a href="../">BET website</a> first. Follow <a href="https://x.com/BitcoinEnforced">@BitcoinEnforced</a>.</p></section>');
  for (const id of ['proof']) document.getElementById(id).classList.add('hidden');
  document.getElementById('connect').disabled = true; document.getElementById('connect').closest('section').classList.add('hidden');
  await new Promise(() => {});
}
if (CFG.mint) { document.getElementById('trade').classList.remove('hidden'); document.getElementById('t-mint').textContent = CFG.mint; document.getElementById('t-link').href = `https://jup.ag/swap/SOL-${CFG.mint}`; }
const NET = NETWORKS[CFG.network];
const C = new Connection(CFG.solanaRpc, 'confirmed');
const PROGRAM = new PublicKey(CFG.program), MINT = new PublicKey(CFG.mint), CONFIG = new PublicKey(CFG.config);
const MIN_CONF = 6;
let sol = null, btcAcct = null, cfgState = null, feeRateNow = 2;

async function ex(path, i = 0) { const r = await fetch(CFG.explorers[i] + path); if (r.status === 404) return null; if (!r.ok) throw Error(`explorer ${r.status}`); return path.endsWith('/height') ? Number(await r.text()) : r.json(); }
async function tip(i = 0) { return ex('/blocks/tip/height', i); }
async function utxos(addr, i = 0) { return (await ex(`/address/${addr}/utxo`, i)) || []; }
async function rate() {
  const a = await ex('/v1/fees/recommended').catch(() => null); if (a?.halfHourFee) return Math.max(2, a.halfHourFee);
  const b = await ex('/fee-estimates').catch(() => null); return Math.max(2, Math.ceil(b?.['3'] || 2));
}

// ---------- proof of reserve ----------
async function proof() {
  $('p-addr').textContent = CFG.vaultAddress;
  try {
    const [cfgAcct, mintAcct] = await C.getMultipleAccountsInfo([CONFIG, MINT], 'finalized');
    cfgState = parseConfig(new Uint8Array(cfgAcct.data));
    const supply = Buffer.from(mintAcct.data).readBigUInt64LE(36);
    // Mature coins, plus change of BET payouts (every input is the vault) that is not mature yet.
    const vs = addressScript(CFG.vaultAddress, NET);
    const views = await Promise.all([0, 1].map(async i => { const [t, u] = [await tip(i), await utxos(CFG.vaultAddress, i)]; let sum = 0;
      for (const x of u) { if (x.status?.confirmed && t - x.status.block_height + 1 >= MIN_CONF) { sum += x.value; continue; } const tx = await ex(`/tx/${x.txid}`, i).catch(() => null); if (tx?.vin?.length && tx.vin.every(v => v.prevout?.scriptpubkey === vs)) sum += x.value; }
      return sum; }));
    const agree = views[0] === views[1];
    $('p-vault').textContent = fmtBtc(Math.min(...views));
    $('p-supply').textContent = fmtInt(supply) + ' BET';
    const vault = BigInt(Math.min(...views)), backed = vault >= supply && vault + cfgState.pending >= cfgState.reserve;
    $('p-state').innerHTML = !agree ? '<span class="warn">explorers differ</span>' : backed ? '<span class="ok">fully backed ✓</span>' : '<span class="bad">check reserve</span>';
    if (cfgState.mode !== 1) $('p-state').innerHTML += ' <span class="warn">(paused)</span>';
  } catch (e) { $('p-state').textContent = 'unavailable'; console.error(e); }
}

// ---------- wallet ----------
function provider() { return window.phantom?.solana?.isPhantom ? {sol: window.phantom.solana, btc: window.phantom.bitcoin?.isPhantom === false ? null : window.phantom.bitcoin} : null; }
const friendly = e => (e?.code === 4001 || /reject|cancel|denied/i.test(e?.message || '')) ? 'You cancelled in the wallet — nothing was sent.' : (e?.message || String(e));
async function connect() {
  const p = provider();
  if (!p) { location.href = `https://phantom.com/ul/browse/${encodeURIComponent(location.href)}?ref=${encodeURIComponent(location.origin)}`; return; }
  const r = await p.sol.connect();
  sol = new PublicKey((r?.publicKey || p.sol.publicKey).toString());
  if (p.btc) {
    const accts = await p.btc.requestAccounts();
    const usable = (accts || []).filter(a => a.addressType === 'p2wpkh' || a.addressType === 'p2tr');
    btcAcct = usable.filter(a => a.purpose === 'payment').sort((a, b) => (a.addressType === 'p2wpkh' ? -1 : 1))[0] || usable[0] || null;
  }
  $('connect').textContent = 'Connected'; $('connect').disabled = true;
  $('w-status').innerHTML = `Solana <span class="mono">${sol.toBase58().slice(0, 4)}…${sol.toBase58().slice(-4)}</span>` + (btcAcct ? ` · Bitcoin <span class="mono">${btcAcct.address.slice(0, 6)}…${btcAcct.address.slice(-4)}</span>` : ' · <span class="warn">turn on Bitcoin in Phantom settings to deposit</span>');
  $('w-bal').classList.remove('hidden'); $('actions').classList.remove('hidden'); $('activity').classList.remove('hidden');
  if (btcAcct) $('out-dest').value = btcAcct.address;
  feeRateNow = await rate().catch(() => 2);
  await refresh();
}
async function balances() {
  const bet = await C.getTokenAccountBalance(ata(sol, MINT), 'confirmed').then(r => BigInt(r.value.amount)).catch(() => 0n);
  $('w-bet').textContent = fmtInt(bet) + ' BET';
  if (btcAcct) { const u = await utxos(btcAcct.address).catch(() => []); $('w-btc').textContent = fmtBtc(u.filter(x => x.status?.confirmed).reduce((s, x) => s + x.value, 0)); }
  else $('w-btc').textContent = '—';
  return bet;
}

// ---------- bitcoin -> BET ----------
const inSats = () => { const v = $('in-amt').value.trim(); if (!/^\d*\.?\d{0,8}$/.test(v) || !v) return null; return BigInt(Math.round(Number(v) * 1e8)); };
function quoteIn() {
  const s = inSats(); const q = $('in-quote');
  $('in-go').disabled = true;
  if (s === null) { q.textContent = `Minimum ${fmtBtc(MIN_SATS)}.`; return; }
  if (!monetaryOk(s)) { q.innerHTML = `<span class="warn">Minimum is ${fmtBtc(MIN_SATS)}.</span>`; return; }
  if (CFG.maxDepositSats && s > BigInt(CFG.maxDepositSats)) { q.innerHTML = `<span class="warn">Limit is ${fmtBtc(CFG.maxDepositSats)} per deposit.</span>`; return; }
  if (!btcAcct) { q.innerHTML = '<span class="warn">Connect a Phantom wallet with Bitcoin turned on.</span>'; return; }
  q.innerHTML = `You send <b>${fmtBtc(s)}</b> + Bitcoin network fee (about ${feeRateNow} sat/vB).<br>You receive <b>${fmtInt(s)} BET</b> in this wallet after 6 confirmations.`;
  $('in-go').disabled = cfgState?.mode !== 1;
  if (cfgState?.mode !== 1) q.innerHTML += '<br><span class="warn">Deposits are paused right now.</span>';
}
async function deposit() {
  const s = inSats(); $('in-go').disabled = true; const q = $('in-quote');
  try {
    const u = (await utxos(btcAcct.address)).filter(x => x.status?.confirmed);
    const built = buildDepositPsbt({utxos: u, from: btcAcct, amount: s, feeRate: feeRateNow, vaultAddress: CFG.vaultAddress, holder: sol.toBase58(), network: NET});
    q.textContent = 'Approve the transaction in Phantom…';
    // SegWit signs SIGHASH_ALL (1); Taproot uses the default (0, omitted).
    const spec = {address: btcAcct.address, signingIndexes: built.signingIndexes, ...(btcAcct.addressType === 'p2wpkh' ? {sigHash: 1} : {})};
    const signed = await window.phantom.bitcoin.signPSBT(built.psbt, {inputsToSign: [spec]});
    const fin = checkSignedDeposit(signed, {vaultAddress: CFG.vaultAddress, amount: s, holder: sol.toBase58(), network: NET, unsignedPsbt: built.psbt});
    const sent = await Promise.all(CFG.explorers.map(e => fetch(e + '/tx', {method: 'POST', body: fin.hex}).then(r => r.ok).catch(() => false)));
    if (!sent.some(Boolean)) throw Error('could not broadcast — nothing was sent');
    const list = store.get('bet-deposits'); list.unshift({txid: fin.txid, vout: fin.vout, amount: s.toString(), t: Date.now(), wallet: sol.toBase58()}); store.set('bet-deposits', list);
    q.innerHTML = `<span class="ok">Sent.</span> BET will arrive after 6 confirmations. <span class="mono">${fin.txid}</span>`;
    $('in-amt').value = ''; await refresh();
  } catch (e) { q.innerHTML = `<span class="bad">${friendly(e)}</span>`; $('in-go').disabled = false; }
}

// ---------- BET -> bitcoin ----------
function destScript() { try { return addressScript($('out-dest').value.trim(), NET); } catch { return null; } }
async function quoteOut() {
  const q = $('out-quote'); $('out-go').disabled = true;
  const v = /^\d+$/.test($('out-amt').value.trim()) ? BigInt($('out-amt').value.trim()) : null;
  if (v === null) { q.textContent = `Minimum ${fmtInt(MIN_SATS)} BET.`; return; }
  if (!monetaryOk(v)) { q.innerHTML = `<span class="warn">Minimum is ${fmtInt(MIN_SATS)} BET.</span>`; return; }
  const d = destScript(); if (!d || !destinationOk(d, cfgState)) { q.innerHTML = '<span class="warn">Enter a valid Bitcoin address (bc1q… or bc1p…).</span>'; return; }
  // Payouts are batched: everyone paid in the same Bitcoin transaction shares its network fee.
  // Worst case (paid alone): one vault input, your output and change ≈ 190 vB.
  const netFee = BigInt(Math.ceil(190 * feeRateNow));
  if (v - fee(v) - netFee < 546n) { q.innerHTML = `<span class="warn">At today's Bitcoin network fee, redeem at least ${fmtInt(fee(v) + netFee + 546n + 100n)} BET (or wait for lower fees).</span>`; return; }
  q.innerHTML = `Fee ${fmtInt(fee(v))} BET (0.3%) + your share of the Bitcoin network fee (at most ${fmtInt(netFee)} sats, less when others redeem at the same time).<br>You receive at least <b>${fmtBtc(v - fee(v) - netFee)}</b> at your own address, usually sent within about 10 minutes.`;
  if (cfgState.mode !== 1) { q.innerHTML += '<br><span class="warn">Redemptions are paused right now.</span>'; return; }
  $('out-go').disabled = false;
}
async function redeem() {
  const v = BigInt($('out-amt').value.trim()), q = $('out-quote'); $('out-go').disabled = true;
  try {
    const cfgAcct = await C.getAccountInfo(CONFIG, 'finalized'); cfgState = parseConfig(new Uint8Array(cfgAcct.data));
    if (cfgState.mode !== 1) throw Error('Redemptions are paused right now. Try again soon.');
    const nonce = crypto.getRandomValues(new Uint8Array(32));
    const ix = burnInstruction({program: PROGRAM, mint: MINT, holder: sol, revision: cfgState.revision, nonce, gross: v, destinationScript: destScript()});
    const tx = new Transaction({feePayer: sol, ...(await C.getLatestBlockhash('confirmed'))}).add(ix);
    q.textContent = 'Approve in Phantom…';
    const {signature} = await window.phantom.solana.signAndSendTransaction(tx);
    const receipt = redeemPda(PROGRAM, MINT, sol, nonce).toBase58();
    const list = store.get('bet-redeems'); list.unshift({receipt, amount: v.toString(), signature, t: Date.now(), wallet: sol.toBase58()}); store.set('bet-redeems', list);
    q.innerHTML = `<span class="ok">BET burned.</span> Your bitcoin is on its way.`;
    $('out-amt').value = ''; await refresh();
  } catch (e) { q.innerHTML = `<span class="bad">${friendly(e)}</span>`; $('out-go').disabled = false; }
}

// ---------- activity (from the chains, not from us) ----------
async function activity() {
  const items = [], t0 = await tip().catch(() => 0);
  for (const d of store.get('bet-deposits').filter(d => d.wallet === sol.toBase58()).slice(0, 10)) {
    const minted = !!(await C.getAccountInfo(depositPda(PROGRAM, MINT, d.txid, d.vout), 'confirmed'));
    let status;
    if (minted) status = '<span class="ok">BET delivered ✓</span>';
    else { const tx = await ex(`/tx/${d.txid}`).catch(() => null); const c = tx?.status?.confirmed ? t0 - tx.status.block_height + 1 : 0; status = `<span class="warn">${Math.min(c, MIN_CONF)}/${MIN_CONF} confirmations</span>`; }
    items.push(`<li>Bitcoin → BET · ${fmtInt(d.amount)} BET · ${status}<br><span class="mono small">${d.txid}</span></li>`);
  }
  const mine = await C.getProgramAccounts(PROGRAM, {commitment: 'confirmed', filters: [{dataSize: RECEIPT_SIZE}, {memcmp: {offset: 40, bytes: sol.toBase58()}}]}).catch(() => null);
  const receipts = mine ? mine.map(a => ({address: a.pubkey.toBase58(), ...parseRedeemReceipt(new Uint8Array(a.account.data))})) :
    (await Promise.all(store.get('bet-redeems').filter(r => r.wallet === sol.toBase58()).map(async r => { const a = await C.getAccountInfo(new PublicKey(r.receipt), 'confirmed'); return a ? {address: r.receipt, ...parseRedeemReceipt(new Uint8Array(a.data))} : null; }))).filter(Boolean);
  for (const r of receipts.slice(0, 10)) {
    const status = r.paid ? `<span class="ok">bitcoin paid ✓</span><br><span class="mono small">${r.payoutTxid}:${r.payoutVout}</span>` : '<span class="warn">bitcoin payment in progress</span>';
    items.push(`<li>BET → Bitcoin · ${fmtInt(r.gross)} BET · ${status}</li>`);
  }
  $('act').innerHTML = items.join('') || '<li class="small">Nothing yet.</li>';
}

async function refresh() { await proof(); if (sol) { await balances(); quoteIn(); await quoteOut(); await activity(); } }

$('connect').onclick = () => connect().catch(e => { $('w-status').innerHTML = `<span class="bad">${e.message}</span>`; });
$('in-amt').oninput = quoteIn; $('in-go').onclick = deposit;
$('out-amt').oninput = quoteOut; $('out-dest').oninput = quoteOut; $('out-go').onclick = redeem;
for (const [t, show, hide] of [['tab-in', 'pane-in', 'pane-out'], ['tab-out', 'pane-out', 'pane-in']]) $(t).onclick = () => { $(show).classList.remove('hidden'); $(hide).classList.add('hidden'); $('tab-in').setAttribute('aria-selected', t === 'tab-in'); $('tab-out').setAttribute('aria-selected', t === 'tab-out'); };
window.betRefresh = refresh;
await proof();
setInterval(() => refresh().catch(console.error), 30000);
