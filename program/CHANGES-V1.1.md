# BET V1.1 controller — changes from the accepted V1 candidate (2026-12-11)

Reason: practical use by many users at small amounts (owner request).

1. Concurrent redemptions: config `pending` (260..268) is now the running total of all open burns.
   Burn no longer requires pending == 0. Issue no longer requires pending == 0.
2. Burns are revision-free: the revision field in burn data is ignored and burn does not bump the
   revision, so user burns never race each other or the watcher's attestations.
3. Minimum: gross >= 5,000 sats and gross - fee >= 330 (was fee >= 330, i.e. 109,667 sats).
4. Coverage: supply + pending <= reserve AND reserve - pending <= observed (BTC of burns being paid
   may leave the vault before settlement). Resume/propose/activate still require pending == 0.
5. Settle is per payout output: data = revision, txid, vout(u32), observed (53 bytes); accounts =
   mint, config, receipt, quorum signers. Receipt is 200 bytes (+ payout vout at 196..200).
   The separate `paid` PDA is removed (no per-redemption rent for the operator); one payout
   transaction can now settle many receipts (batching). The watcher never reuses an output.

Unchanged: fee 0.3% rounded up, 2-of-3 attestor quorum, deposit receipt PDA (no double mint),
destination rules, pause, migration with 216,000-slot delay, config layout (413 bytes).
Superseded here: tools/run_lab.py legacy lab (not re-run); policy.py legacy attestor (not used by solo-launch).
Integration evidence: /home/deploy/BET/solo-launch/rehearsal (full launch + app rehearsal).
