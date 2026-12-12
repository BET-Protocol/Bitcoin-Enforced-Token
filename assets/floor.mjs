// BET v2 live verification. Everything is read in the browser from Solana (finalized) — no BET server.
export const GENESIS = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d";
export const TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA";
export const CPAMM = "cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG";
export const MPL = "metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s";
export const CBBTC = "cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij";
export const REGISTRY = "https://raw.githubusercontent.com/BET-Protocol/Bitcoin-Enforced-Token/main/release.json";
const RPCS = ["https://solana-rpc.publicnode.com", "https://solana.publicnode.com"];
const A = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
export function un58(s) { if (typeof s !== "string" || s.length < 32 || s.length > 88) throw Error("base58"); let n = 0n; for (const c of s) { const i = A.indexOf(c); if (i < 0) throw Error("base58"); n = n * 58n + BigInt(i); } const a = []; while (n) { a.unshift(Number(n & 255n)); n >>= 8n; } for (const c of s) { if (c !== "1") break; a.unshift(0); } return Uint8Array.from(a); }
export function b58(a) { let n = 0n; for (const x of a) n = (n << 8n) + BigInt(x); let s = ""; while (n) { s = A[Number(n % 58n)] + s; n /= 58n; } for (const x of a) { if (x) break; s = "1" + s; } return s; }
const pub = s => { const a = un58(s); if (a.length !== 32) throw Error("pubkey"); return s; };
export async function request(url, opts = {}, kind = "json") { const c = new AbortController(), t = setTimeout(() => c.abort(), 15000); try { const r = await fetch(url, {...opts, signal: c.signal, cache: "no-store"}); if (!r.ok) throw Error("HTTP " + r.status); return kind === "text" ? r.text() : r.json(); } finally { clearTimeout(t); } }
let seq = 0;
export async function rpc(method, params = []) { let last; for (const u of RPCS) { try { const j = await request(u, {method: "POST", headers: {"content-type": "application/json"}, body: JSON.stringify({jsonrpc: "2.0", id: ++seq, method, params})}); if (j.error) throw Error(j.error.message); return j.result; } catch (e) { last = e; } } throw last; }
const bytes = a => { if (!a || !Array.isArray(a.data) || a.data[1] !== "base64") throw Error("account"); return Uint8Array.from(atob(a.data[0]), c => c.charCodeAt(0)); };
const dv = d => new DataView(d.buffer, d.byteOffset, d.byteLength);
const u64 = (d, o) => dv(d).getBigUint64(o, true), u32 = (d, o) => dv(d).getUint32(o, true);
const u128 = (d, o) => u64(d, o) + (u64(d, o + 8) << 64n);
const key = (d, o) => b58(d.subarray(o, o + 32));

export function validateRelease(r) {
  if (!r || r.schema !== 2 || r.network !== "solana-mainnet" || !r.params) throw Error("registry schema");
  if (r.token === null) { if (r.stage !== "launching" || r.floorPool !== null) throw Error("registry stage"); return r; }
  for (const k of ["mint", "metadata"]) pub(r.token[k]); pub(r.floorPool.pool); pub(r.floorPool.position); if (!/^[1-9][0-9]*$/.test(r.floorPool.lockedLiquidity)) throw Error("registry liquidity");
  if (r.stage !== "live" || !r.token.mint.endsWith("BET")) throw Error("registry identity");
  if (r.solPool) pub(r.solPool.pool);
  return r;
}

// Reads mint, metadata, floor pool and its two vaults (finalized) and checks every published claim.
export async function readFloor(r) {
  const res = await rpc("getMultipleAccounts", [[r.token.mint, r.token.metadata, r.floorPool.pool], {encoding: "base64", commitment: "finalized"}]);
  const [ma, mda, pa] = res.value, slot = res.context.slot;
  if (ma?.owner !== TOKEN || pa?.owner !== CPAMM || mda?.owner !== MPL) throw Error("account owners");
  const m = bytes(ma), p = bytes(pa), md = bytes(mda);
  if (m.length !== 82) throw Error("mint size");
  const mint = {mintAuthority: u32(m, 0) ? key(m, 4) : null, supply: u64(m, 36), decimals: m[44], freezeAuthority: u32(m, 46) ? key(m, 50) : null};
  let o = 65; const str = () => { const n = u32(md, o); o += 4; const s = new TextDecoder().decode(md.subarray(o, o + n)).replace(/\0/g, ""); o += n; return s; };
  if (key(md, 33) !== r.token.mint) throw Error("metadata mint");
  const meta = {updateAuthority: key(md, 1), name: str(), symbol: str(), uri: str()};
  if (key(p, 168) !== r.token.mint || key(p, 200) !== CBBTC) throw Error("pool mints");
  const pool = {vaultA: key(p, 232), vaultB: key(p, 264), liquidity: u128(p, 360), sqrtMin: u128(p, 424), sqrtMax: u128(p, 440), sqrtP: u128(p, 456), locked: u128(p, 552)};
  const vr = await rpc("getMultipleAccounts", [[pool.vaultA, pool.vaultB], {encoding: "base64", commitment: "finalized"}]);
  const [va, vb] = vr.value.map(bytes);
  if (key(va, 0) !== r.token.mint || key(vb, 0) !== CBBTC) throw Error("vault mints");
  pool.bet = u64(va, 64); pool.cbBtc = u64(vb, 64);
  const unit = 10n ** BigInt(mint.decimals);
  const satPrice = s => Number(s * s * unit >> 64n) / 2 ** 64; // sats per whole BET
  const d = pool.sqrtP - pool.sqrtMin;
  const owesB = pool.locked * d >> 128n;                       // cbBTC the locked liquidity holds for buy-backs down to the floor
  const absorbsA = pool.locked * d / (pool.sqrtMin * pool.sqrtP); // BET the locked liquidity can buy back down to the floor
  const circulating = mint.supply - pool.bet;
  const maxSupply = BigInt(r.params.supply) * unit, burned = maxSupply - mint.supply;
  // Guaranteed floor: price at which the locked liquidity alone holds the whole remaining supply. Rises with every burn.
  const sF = pool.locked * pool.sqrtMax / (pool.locked + mint.supply * pool.sqrtMax);
  const checks = {
    fixedSupply: mint.mintAuthority === null && mint.supply <= maxSupply, // burns only ever lower it
    noFreeze: mint.freezeAuthority === null,
    decimals: mint.decimals === r.params.decimals,
    metadata: meta.name === r.params.name && meta.symbol === r.params.symbol && meta.uri === r.params.metadataUri,
    floor: Math.abs(satPrice(pool.sqrtMin) - r.params.floorSat) < 1e-9 && satPrice(pool.sqrtP) >= r.params.floorSat * (1 - 1e-12),
    locked: pool.locked >= BigInt(r.floorPool.lockedLiquidity), // others may add their own liquidity; ours can never leave
    backed: circulating <= absorbsA + 1000n && pool.cbBtc >= owesB,
  };
  return {slot, mint, meta, pool, unit, circulating, burned, guaranteedFloorSat: satPrice(sF), owesB, absorbsA, priceSat: satPrice(pool.sqrtP), floorSat: satPrice(pool.sqrtMin), topSat: satPrice(pool.sqrtMax), checks};
}
