import {REGISTRY, GENESIS, CBBTC, validateRelease, readFloor, request, rpc} from "./floor.mjs?v=20261213a";
const $ = id => document.getElementById(id), put = (id, v) => { $(id).textContent = v; };
const fmt = (v, d = 0) => Number(v).toLocaleString("en-US", {maximumFractionDigits: d, minimumFractionDigits: d});
const usd = (v, d = 2) => new Intl.NumberFormat("en-US", {style: "currency", currency: "USD", maximumFractionDigits: d, minimumFractionDigits: Math.min(2, d)}).format(v);
const ok = (id, good, yes, no) => { put(id, good ? yes : no); $(id).className = "value " + (good ? "good" : "bad"); };
let busy = false, mint = null, btcUsd = null, nextBurnBlock = null, burnsDone = null;
function showBurnCount() { if (burnsDone === null) return; put("burn-count", burnsDone ? fmt(burnsDone) : "None yet"); put("burn-count-src", burnsDone ? "each one a public Solana transaction" : (nextBurnBlock ? "first scheduled burn at Bitcoin block " + fmt(nextBurnBlock) : "the first one runs at the next difficulty adjustment")); }
const TILES = ["gfloor", "burned", "price", "price-usd", "circulating", "pool-btc", "locked", "backed", "supply", "authority", "volume", "btc-price"];

async function network() {
  try { const h = Number((await request("https://mempool.space/api/blocks/tip/height", {}, "text")).trim()); if (Number.isSafeInteger(h) && h > 0) { const next = Math.ceil((h + 1) / 2016) * 2016, left = next - h; put("next-burn", "in " + fmt(left) + " blocks"); put("next-burn-src", "Bitcoin block " + fmt(next) + " · about " + fmt(left * 10 / 60 / 24, 1) + " days"); nextBurnBlock = next; showBurnCount(); } } catch (e) {}
  try { const p = await request("https://mempool.space/api/v1/prices"); if (Number.isFinite(p.USD) && p.USD > 0) { btcUsd = p.USD; put("btc-price", usd(p.USD, 0)); put("sat-usd", usd(p.USD / 1e8, 6)); } } catch (e) {}
}
async function protocol() {
  let r;
  try { r = validateRelease(await request(REGISTRY + "?v=" + Date.now())); } catch (e) { put("state", "Registry unreachable"); put("state-msg", "The official registry could not be read. Do not trust any address until this page verifies it."); return; }
  put("retired", r.retired.mint);
  const burns = Array.isArray(r.burns) ? r.burns : [];
  burnsDone = burns.length; showBurnCount();
  $("burn-list").replaceChildren(...burns.slice().reverse().slice(0, 10).map(b => { const li = document.createElement("li"); const a = document.createElement("a"); a.href = "https://solscan.io/tx/" + b.signature; a.target = "_blank"; a.rel = "noopener noreferrer"; a.textContent = fmt(Number(b.bet), 2) + " BET burned"; const t = document.createElement("span"); t.textContent = new Date(b.time).toLocaleDateString() + " · " + fmt(Number(b.cbBtcSats)) + " sats of fees"; li.append(a, t); return li; }));
  if (!r.token) { put("state", "Launching"); put("state-msg", "The new BET mint address appears here the moment it is created. Only trust the address shown here and on @BitcoinEnforced."); put("mint", "Published here at launch"); return; }
  mint = r.token.mint; put("mint", mint); put("pool", r.floorPool.pool);
  $("copy").disabled = false; $("explorer").href = "https://solscan.io/token/" + mint; $("explorer").hidden = false;
  $("buy").href = "app/"; $("pool-link").href = "https://www.meteora.ag/dammv2/" + r.floorPool.pool; $("pool-link").hidden = false;
  let s;
  try { if (await rpc("getGenesisHash") !== GENESIS) throw Error("network"); s = await readFloor(r); }
  catch (e) { put("state", "On-chain check unavailable"); put("state-msg", "The address is shown for inspection only; the live Solana check did not complete. Refresh before you trade."); return; }
  const c = s.checks, all = Object.values(c).every(Boolean);
  put("state", all ? "Live · verified on Solana" : "Check failed");
  put("state-msg", all ? "Fixed supply, no mint or freeze authority, floor pool permanently locked, and every BET in circulation backed by cbBTC in the pool — checked just now in your browser." : "One of the on-chain checks failed. Do not trade until it passes: " + Object.entries(c).filter(([, v]) => !v).map(([k]) => k).join(", "));
  $("state").className = all ? "status" : "status bad";
  const bet = v => Number(v) / Number(s.unit);
  put("price", fmt(s.priceSat, 4) + " sat");
  put("gfloor", fmt(s.guaranteedFloorSat, 4) + " sat");
  put("burned", fmt(bet(s.burned), 2) + " BET");
  if (btcUsd) put("price-usd", usd(s.priceSat * btcUsd / 1e8, 8));
  put("circulating", fmt(bet(s.circulating), 2) + " BET");
  put("pool-btc", fmt(Number(s.pool.cbBtc) / 1e8, 8) + " BTC");
  ok("locked", c.locked, "Permanent ✓", "Not locked ✗");
  ok("backed", c.backed && c.floor, "≥ 1 sat each ✓", "Not verified ✗");
  ok("supply", c.fixedSupply, fmt(bet(s.mint.supply), 2) + " · no minting ✓", "Not fixed ✗");
  ok("authority", s.mint.mintAuthority === null && s.mint.freezeAuthority === null, "None ✓", "Present ✗");
  put("slot", "Solana finalized slot " + fmt(s.slot));
  try { const xs = await request("https://api.dexscreener.com/token-pairs/v1/solana/" + mint); const v = xs.reduce((t, p) => t + (p.volume?.h24 || 0), 0); put("volume", usd(v)); } catch (e) {}
}
const ENGINE = "AubJUKjae2jjCGQJDzsZQbaFmTzTFADwR1aNc3caz5fB";
async function engineFeed() {
  try {
    const sigs = await rpc("getSignaturesForAddress", [ENGINE, {limit: 200}]);
    const burns = sigs.filter(s => !s.err && /BET Block Burn \| Bitcoin block (\d+)/.test(s.memo || "")).map(s => ({sig: s.signature, time: s.blockTime, height: Number(/Bitcoin block (\d+)/.exec(s.memo)[1])}));
    const day = Date.now() / 1000 - 86400;
    put("engine-24h", fmt(burns.filter(b => b.time >= day).length));
    if (burns.length) { put("engine-last", "#" + fmt(burns[0].height)); put("engine-last-src", new Date(burns[0].time * 1000).toLocaleString()); }
    else { put("engine-last", "—"); put("engine-last-src", "waiting for the next Bitcoin block"); }
    $("engine-list").replaceChildren(...burns.slice(0, 8).map(b => { const li = document.createElement("li"); const a = document.createElement("a"); a.href = "https://solscan.io/tx/" + b.sig; a.target = "_blank"; a.rel = "noopener noreferrer"; a.textContent = "Bitcoin block " + fmt(b.height) + " · BET bought and burned"; const t = document.createElement("span"); t.textContent = new Date(b.time * 1000).toLocaleTimeString(); li.append(a, t); return li; }));
  } catch (e) { put("engine-24h", "—"); }
}
async function refresh() {
  if (busy) return; busy = true; $("refresh").disabled = true; for (const id of TILES) { if (id !== "btc-price") { put(id, "—"); $(id).className = "value"; } }
  try { await network(); await protocol(); await engineFeed(); put("updated", "Updated " + new Date().toLocaleTimeString()); } finally { busy = false; $("refresh").disabled = false; }
}
$("refresh").onclick = refresh;
$("copy").onclick = async () => { if (!mint) return; try { await navigator.clipboard.writeText(mint); put("copy", "Copied"); } catch (e) { put("copy", "Select to copy"); } setTimeout(() => put("copy", "Copy"), 2000); };
refresh(); setInterval(() => { if (!document.hidden) refresh(); }, 60000);

$("ca-copy").onclick = async () => { try { await navigator.clipboard.writeText($("ca-hero").textContent.trim()); put("ca-copy", "Copied"); } catch (e) { put("ca-copy", "Select to copy"); } setTimeout(() => put("ca-copy", "Copy address"), 2000); };
