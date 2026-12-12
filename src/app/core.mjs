// BET app core — shared by the web page (browser) and the server watcher (node).
// Pure logic only: no keys, no network calls. Mirrors the BET V1.1 controller rules exactly.
import * as btc from '@scure/btc-signer';
import {hex, base58} from '@scure/base';
import {PublicKey, TransactionInstruction, SystemProgram} from '@solana/web3.js';

export const TOKEN_PROGRAM = new PublicKey('TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA');
export const ATA_PROGRAM = new PublicKey('ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL');
export const NETWORKS = {mainnet: btc.NETWORK, regtest: {bech32: 'bcrt', pubKeyHash: 0x6f, scriptHash: 0xc4, wif: 0xef}};
const enc = s => new TextEncoder().encode(s);
export const DEPOSIT_TAG = enc('BET1'); // OP_RETURN payload: "BET1" + 32-byte Solana wallet address
export const DUST = 546n;

// ---- controller monetary rules (program/src/lib.rs fee + monetary) ----
export const fee = v => (BigInt(v) * 30n + 9999n) / 10000n;
export const MIN_SATS = 5000n; // program MIN_GROSS
export const monetaryOk = v => { v = BigInt(v); return v >= MIN_SATS && v <= 2_100_000_000_000_000n && v - fee(v) >= 330n; };
export const RECEIPT_SIZE = 200;

// ---- byte helpers ----
export const u64le = v => { const b = new Uint8Array(8); new DataView(b.buffer).setBigUint64(0, BigInt(v), true); return b; };
const rd64 = (d, o) => new DataView(d.buffer, d.byteOffset).getBigUint64(o, true);
const concat = (...a) => { const o = new Uint8Array(a.reduce((s, x) => s + x.length, 0)); let i = 0; for (const x of a) { o.set(x, i); i += x.length; } return o; };
const eq = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);

// ---- tags ----
export function depositTagScript(holderBase58) {
  const k = new PublicKey(holderBase58);
  if (!PublicKey.isOnCurve(k.toBytes())) throw Error('deposit wallet must be a normal wallet address');
  return btc.Script.encode(['RETURN', concat(DEPOSIT_TAG, k.toBytes())]);
}
// Strict: exactly one OP_RETURN output, exactly "BET1"+32 bytes, wallet on the ed25519 curve.
export function parseDepositTag(outputScriptsHex) {
  const opr = outputScriptsHex.filter(s => s.startsWith('6a'));
  if (opr.length === 0) return {error: 'no BET tag (plain transfer)'};
  if (opr.length > 1) return {error: 'more than one OP_RETURN output'};
  const want = '6a24' + hex.encode(DEPOSIT_TAG);
  if (!opr[0].startsWith(want) || opr[0].length !== 4 + 72) return {error: 'OP_RETURN is not a BET deposit tag'};
  const key = hex.decode(opr[0].slice(12));
  if (!PublicKey.isOnCurve(key)) return {error: 'tagged address is not a normal wallet'};
  return {holder: new PublicKey(key).toBase58()};
}

// ---- Solana addresses ----
const P = x => x instanceof PublicKey ? x : new PublicKey(x);
export const ata = (owner, mint) => PublicKey.findProgramAddressSync([P(owner).toBytes(), TOKEN_PROGRAM.toBytes(), P(mint).toBytes()], ATA_PROGRAM)[0];
export const configPda = (program, mint) => PublicKey.findProgramAddressSync([enc('config'), P(mint).toBytes()], P(program))[0];
export const depositPda = (program, mint, txid, vout) => { const v = new Uint8Array(4); new DataView(v.buffer).setUint32(0, vout, true); return PublicKey.findProgramAddressSync([enc('deposit'), P(mint).toBytes(), hex.decode(txid), v], P(program))[0]; };
export const redeemPda = (program, mint, holder, nonce) => PublicKey.findProgramAddressSync([enc('redeem'), P(mint).toBytes(), P(holder).toBytes(), nonce], P(program))[0];

export function parseConfig(d) {
  if (d.length !== 413 || new TextDecoder().decode(d.subarray(0, 8)) !== 'BETCFG10') throw Error('not a BET config account');
  return {mint: new PublicKey(d.subarray(8, 40)).toBase58(), vaultHash: hex.encode(d.subarray(72, 104)), treasury: hex.encode(d.subarray(104, 126)), operating: hex.encode(d.subarray(126, 148)),
    epoch: rd64(d, 244), reserve: rd64(d, 252), pending: rd64(d, 260), revision: rd64(d, 268), mode: d[276]};
}
export function parseRedeemReceipt(d) {
  if (d.length !== RECEIPT_SIZE || new TextDecoder().decode(d.subarray(0, 8)) !== 'BETRED01') throw Error('not a BET redemption receipt');
  const l = d[112];
  return {mint: new PublicKey(d.subarray(8, 40)).toBase58(), holder: new PublicKey(d.subarray(40, 72)).toBase58(), nonce: hex.encode(d.subarray(72, 104)),
    gross: rd64(d, 104), destination: hex.encode(d.subarray(113, 113 + l)), fee: rd64(d, 147), epoch: rd64(d, 155), paid: d[163] === 1, payoutTxid: d[163] === 1 ? hex.encode(d.subarray(164, 196)) : null,
    payoutVout: d[163] === 1 ? new DataView(d.buffer, d.byteOffset).getUint32(196, true) : null};
}

// Mirror of the program's destination/role_ok check.
export function destinationOk(scriptHex, cfg) {
  const s = hex.decode(scriptHex);
  const p2wpkh = s.length === 22 && s[0] === 0 && s[1] === 20;
  const w32 = s.length === 34 && (s[0] === 0 || s[0] === 81) && s[1] === 32;
  if (!(p2wpkh || w32) || s.slice(2).every(x => x === 0)) return false;
  if (scriptHex === cfg.treasury || scriptHex === cfg.operating) return false;
  if (s[0] === 0 && s.length === 34 && hex.encode(s.slice(2)) === cfg.vaultHash) return false;
  return true;
}
export const addressScript = (address, network) => hex.encode(btc.OutScript.encode(btc.Address(network).decode(address)));

// User burns BET; the holder pays the fee and the receipt rent and signs. Nonce = 32 random bytes.
// The revision field is ignored by V1.1 (burns never race each other or the watcher).
export function burnInstruction({program, mint, holder, revision, nonce, gross, destinationScript}) {
  const cfg = configPda(program, mint), red = redeemPda(program, mint, holder, nonce), dest = hex.decode(destinationScript);
  if (nonce.length !== 32 || nonce.every(x => x === 0)) throw Error('bad nonce');
  if (!monetaryOk(gross)) throw Error(`minimum redemption is ${MIN_SATS} BET`);
  return new TransactionInstruction({programId: P(program), keys: [
    {pubkey: P(holder), isSigner: true, isWritable: true}, {pubkey: P(holder), isSigner: true, isWritable: false},
    {pubkey: P(mint), isSigner: false, isWritable: true}, {pubkey: ata(holder, mint), isSigner: false, isWritable: true},
    {pubkey: cfg, isSigner: false, isWritable: true}, {pubkey: red, isSigner: false, isWritable: true},
    {pubkey: TOKEN_PROGRAM, isSigner: false, isWritable: false}, {pubkey: SystemProgram.programId, isSigner: false, isWritable: false}],
    data: concat(new Uint8Array([2]), u64le(revision), nonce, u64le(gross), new Uint8Array([dest.length]), dest)});
}

// ---- deposit PSBT built for the user's own wallet to sign (Phantom / any PSBT wallet) ----
const IN_VB = {p2wpkh: 68, p2tr: 58}, OUT_VB = {p2wpkh: 31, p2tr: 43, p2wsh: 43}, TAG_VB = 47, OVERHEAD_VB = 11;
export function buildDepositPsbt({utxos, from, amount, feeRate, vaultAddress, holder, network}) {
  amount = BigInt(amount);
  if (!monetaryOk(amount)) throw Error(`minimum deposit is ${MIN_SATS} sats`);
  const type = from.addressType;
  if (!IN_VB[type]) throw Error('use a native SegWit (bc1q) or Taproot (bc1p) Bitcoin address');
  const fromScript = btc.OutScript.encode(btc.Address(network).decode(from.address));
  const pick = [...utxos].sort((a, b) => b.value - a.value);
  const chosen = []; let total = 0n, feeSats = 0n, change = 0n;
  for (const u of pick) {
    chosen.push(u); total += BigInt(u.value);
    const withChange = BigInt(Math.ceil((OVERHEAD_VB + chosen.length * IN_VB[type] + OUT_VB.p2wsh + TAG_VB + OUT_VB[type]) * feeRate));
    const noChange = BigInt(Math.ceil((OVERHEAD_VB + chosen.length * IN_VB[type] + OUT_VB.p2wsh + TAG_VB) * feeRate));
    if (total >= amount + withChange + DUST) { feeSats = withChange; change = total - amount - withChange; break; }
    if (total >= amount + noChange) { feeSats = total - amount; change = 0n; break; }
  }
  if (!feeSats) throw Error('not enough confirmed bitcoin in this wallet for amount + network fee');
  const tx = new btc.Transaction({allowUnknownOutputs: true});
  for (const u of chosen) {
    const inp = {txid: u.txid, index: u.vout, witnessUtxo: {script: fromScript, amount: BigInt(u.value)}};
    if (type === 'p2tr') { const pk = hex.decode(from.publicKey); inp.tapInternalKey = pk.length === 33 ? pk.slice(1) : pk; }
    tx.addInput(inp);
  }
  tx.addOutputAddress(vaultAddress, amount, network);
  tx.addOutput({script: depositTagScript(holder), amount: 0n});
  if (change > 0n) tx.addOutputAddress(from.address, change, network);
  return {psbt: tx.toPSBT(), fee: feeSats, change, inputs: chosen.length, signingIndexes: chosen.map((_, i) => i)};
}
// Wallets return the signed PSBT as bytes, hex or base64, finalized or not (Phantom's docs differ),
// and some return the final raw transaction. Accept all of these and normalize to a final transaction.
export function toBytes(x) {
  if (x instanceof Uint8Array) return x;
  if (Array.isArray(x) || x instanceof ArrayBuffer) return new Uint8Array(x);
  if (x && typeof x === 'object') for (const k of ['psbt', 'signedPsbt', 'signedPsbtHex', 'signedPsbtBase64', 'hex', 'result']) if (x[k]) return toBytes(x[k]);
  if (typeof x === 'string') {
    const t = x.trim();
    if (/^([0-9a-f]{2})+$/i.test(t)) return hex.decode(t.toLowerCase());
    const b = atob(t); return Uint8Array.from(b, c => c.charCodeAt(0));
  }
  throw Error('wallet returned an unexpected signature format');
}
export function finalSignedTx(signed) {
  const b = toBytes(signed);
  const isPsbt = b.length > 5 && b[0] === 0x70 && b[1] === 0x73 && b[2] === 0x62 && b[3] === 0x74 && b[4] === 0xff;
  if (!isPsbt) return btc.Transaction.fromRaw(b, {allowUnknownOutputs: true});
  const tx = btc.Transaction.fromPSBT(b, {allowUnknownOutputs: true});
  for (let i = 0; i < tx.inputsLength; i++) { const inp = tx.getInput(i); if (!inp.finalScriptWitness && !inp.finalScriptSig) tx.finalizeIdx(i); }
  return tx;
}
// Check a signed deposit before broadcasting: inputs and outputs must still be exactly what the user approved.
export function checkSignedDeposit(signed, {vaultAddress, amount, holder, network, unsignedPsbt}) {
  const tx = finalSignedTx(signed);
  if (unsignedPsbt) {
    const u = btc.Transaction.fromPSBT(unsignedPsbt, {allowUnknownOutputs: true});
    const ins = t => Array.from({length: t.inputsLength}, (_, i) => { const x = t.getInput(i); return hex.encode(x.txid) + ':' + x.index; }).join();
    const outs = t => Array.from({length: t.outputsLength}, (_, i) => { const o = t.getOutput(i); return hex.encode(o.script) + ':' + o.amount; }).join();
    if (ins(u) !== ins(tx) || outs(u) !== outs(tx)) throw Error('the wallet changed the transaction — nothing was sent');
  }
  const vaultScript = addressScript(vaultAddress, network), tag = hex.encode(depositTagScript(holder));
  const outs = Array.from({length: tx.outputsLength}, (_, i) => tx.getOutput(i));
  const vaultOuts = outs.filter(o => hex.encode(o.script) === vaultScript);
  if (vaultOuts.length !== 1 || vaultOuts[0].amount !== BigInt(amount)) throw Error('signed transaction does not pay the vault the approved amount');
  if (outs.filter(o => hex.encode(o.script) === tag).length !== 1 || outs.filter(o => o.script[0] === 0x6a).length !== 1) throw Error('signed transaction lost its BET tag');
  return {txid: tx.id, hex: tx.hex, vout: outs.findIndex(o => hex.encode(o.script) === vaultScript)};
}

export {hex, base58, btc};
