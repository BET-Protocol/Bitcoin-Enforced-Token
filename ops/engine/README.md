# BET V1 engine source

This directory mirrors the non-secret server engine used by the installed
workspace: strict Bitcoin/Solana observation, policy decoding, durable journal
and recovery checks, unsigned issuance and payout planning, PSBT validation,
PQC envelopes, and the coordinator/API workers.

The engine is intentionally not a custody wallet. No private key, RPC cookie,
operator enrollment, production configuration, or signing/broadcast authority
is included here. The existing planners require independent operators to
reconstruct their own Observer state before any external signature is accepted.

`governance.py` provides the offline approval, threshold and revocation
verifier. It cannot authorize financial activation: verified results retain
`financial_activation: false` and `mainnet_authorized: false`.

The coordinator implementation is single-sourced under `ops/coordinator/`;
`ops/engine/coordinator.py` is only a compatibility shim. The integrated
laboratory runner and its evidence are documented in
[`PRODUCTION-LAB-ACCEPTANCE.md`](../../PRODUCTION-LAB-ACCEPTANCE.md).
