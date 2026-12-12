// Simulate-twice, then send and wait for finalization. Same rules as launch.mjs.
import {TransactionMessage, VersionedTransaction, ComputeBudgetProgram} from '@solana/web3.js';
export function makeSender(C, log, priority = Number(process.env.BET_CU_PRICE || 20000)) {
  async function buildTx(ixs, signers, feePayer) {
    const {blockhash, lastValidBlockHeight} = await C.getLatestBlockhash('finalized');
    const make = cu => {
      const all = [ComputeBudgetProgram.setComputeUnitLimit({units: cu}), ComputeBudgetProgram.setComputeUnitPrice({microLamports: priority}), ...ixs];
      const tx = new VersionedTransaction(new TransactionMessage({payerKey: feePayer.publicKey, recentBlockhash: blockhash, instructions: all}).compileToV0Message());
      tx.sign(signers); return tx;
    };
    const sim = await C.simulateTransaction(make(1_400_000), {sigVerify: true, commitment: 'confirmed'});
    if (sim.value.err) throw Object.assign(Error('simulation failed: ' + JSON.stringify(sim.value.err)), {logs: sim.value.logs});
    const tx = make(Math.min(1_400_000, Math.ceil(sim.value.unitsConsumed * 1.25) + 5000));
    const sim2 = await C.simulateTransaction(tx, {sigVerify: true, commitment: 'confirmed'});
    if (sim2.value.err) throw Object.assign(Error('final simulation failed: ' + JSON.stringify(sim2.value.err)), {logs: sim2.value.logs});
    return {tx, lastValidBlockHeight};
  }
  async function sendFinal({tx}, label) {
    const raw = tx.serialize();
    const sig = await C.sendRawTransaction(raw, {skipPreflight: false, preflightCommitment: 'confirmed', maxRetries: 5});
    log({event: 'sent', label, signature: sig});
    for (let i = 0; i < 180; i++) {
      const s = (await C.getSignatureStatuses([sig], {searchTransactionHistory: true})).value[0];
      if (s?.err) { log({event: 'failed', label, signature: sig, err: s.err}); throw Error(`${label} failed on-chain: ${JSON.stringify(s.err)}`); }
      if (s?.confirmationStatus === 'finalized') { log({event: 'finalized', label, signature: sig}); return sig; }
      if (i % 5 === 4 && s == null) await C.sendRawTransaction(raw, {skipPreflight: true}).catch(() => {});
      await new Promise(r => setTimeout(r, 2000));
    }
    throw Error(`${label} not finalized in time; check ${sig}`);
  }
  return {buildTx, sendFinal, run: async (ixs, signers, feePayer, label) => sendFinal(await buildTx(ixs, signers, feePayer), label)};
}
