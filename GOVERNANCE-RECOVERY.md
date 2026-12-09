# Governance and recovery controls

`ops/engine/governance.py` is the portable, offline verifier for release
proposals. It binds approvals to a canonical proposal hash, rejects revoked or
duplicate operators, verifies Ed25519 signatures, and requires a distinct
operator threshold. A valid result still reports `financial_activation: false`
and `mainnet_authorized: false`; authorization is a separate human-controlled
release decision.

The coordinator persists operation state, audit events, and outbox entries in
one SQLite transaction. On restart, the outbox is replayable and operation
state is reconciled from durable records. Recovery must preserve the existing
BET receiving wallet and never replace keys or infer authorization from a
partially written record. Operator revocation is represented by adding the
operator identifier to `revoked_operators` in a newly approved manifest; old
approvals cannot authorize the new manifest because its proposal hash changes.

Financial recovery remains gated until independent operators, node endpoints,
reserve authentication, external review, and explicit deployment authorization
are all present.
