# Integrated production-architecture laboratory acceptance

`tools/run_production_lab.py` reuses the accepted Bitcoin Core regtest and
Solana localnet laboratory under `/home/deploy/BET/BET-V1-launch-gate`. It
imports the installed coordinator `Store` from
`/usr/local/lib/bet-coordinator/coordinator.py` and records transitions only
after the corresponding chain evidence is finalized.

Observed during the consolidated run:

- the preserved normal-delay binary was loaded; SHA256
  `906b5b0f2c1145afecff8c94172e3e58675fc6d06dbcf87a07a52b1334d00a37`;
- a registered 1,000,000-sat regtest deposit reached finalized Solana
  issuance and the coordinator operation completed;
- a real atomic 300,000-unit burn produced a pending receipt;
- two independently rebuilt payout proposals matched, restart recovery
  preserved the unknown payout lock, and native Bitcoin Core PSBT processing
  accepted two vault shares plus one operating-wallet share only after exact
  input/output/fee/proposal validation;
- the real regtest payout was broadcast and finalized, followed by finalized
  Solana settlement; coordinator transitions reached `completed`;
- a second 200,000-sat deposit reached issuance before the deliberate Bitcoin
  reorganization test.

The replacement-chain run used bounded RPC calls and the accepted mechanism:
fork height 119, old tip 125, replacement tip 126, with a coinbase-only branch
excluding the orphaned deposit. The coordinator then observed 700,000 mature
reserve against 900,000 recorded supply, produced a 200,000 deficit, and the
authorized disposable lab pause reached controller mode 0. PQC message
exchange still requires the isolated OpenSSL 3.5 runtime; system OpenSSL 3.0
was not used or modified.

No mainnet RPC, production wallet, real funds, or unrelated service was used.
