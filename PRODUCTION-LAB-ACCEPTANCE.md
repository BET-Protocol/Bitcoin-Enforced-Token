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
  preserved the unknown payout lock, and the accepted raw threshold-signing
  path produced the real payout; PSBT-native detached signature combination
  remains unclaimed;
- the real regtest payout was broadcast and finalized, followed by finalized
  Solana settlement; coordinator transitions reached `completed`;
- a second 200,000-sat deposit reached issuance before the deliberate Bitcoin
  reorganization test.

The laboratory runner stalled while waiting for Bitcoin txindex recovery after
the deliberate reorganization and was stopped without touching production
services. The pre-existing accepted lab evidence documents the reorg detection
and on-chain pause path, but this consolidated run does not claim a completed
coordinator-mediated reorg pause. PQC message exchange also requires the
existing OpenSSL 3.5 runtime on the operator host; the system OpenSSL 3.0
runtime is not used or modified.

No mainnet RPC, production wallet, real funds, or unrelated service was used.
