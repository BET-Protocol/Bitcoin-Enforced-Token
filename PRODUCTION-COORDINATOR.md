# BET V1 production coordinator

The repository contains the reviewed prelaunch coordinator and loopback API
used by the server installation. It is intentionally safe-by-default:

- SQLite WAL/FULL-sync state, idempotency keys and append-only audit events;
- wallet challenge issuance and Ed25519 authentication primitives;
- explicit operation states and restart-safe status publication;
- bounded request bodies and loopback-only API exposure;
- transactional state-transition graph, audit events and a durable outbox;
- reserve-observer, deposit, redemption, operator-transport and reconciliation
  worker stages with explicit blocked/incident health states;
- wallet sessions with expiry, replay-protected challenges, idempotency and
  owner-scoped request lookup;
- no private keys, minting, signing, Bitcoin broadcast, Solana broadcast or
  automatic replay of ambiguous transactions.

The current service is prelaunch-only. `/v1/deposits` and
`/v1/redemptions` return `503 service_disabled` until the official release
registry, independent custody, governance, external review and activation
gates are complete. The system must not be treated as a public financial
service before those gates are independently satisfied.

## Installation

The server installation uses the templates in `deploy/systemd/`, a dedicated
`betcoord` service account, `/usr/local/lib/bet-coordinator` for immutable
service code and `/var/lib/bet-coordinator` for durable runtime state. The
units bind the API to `127.0.0.1:8787`, use systemd resource limits, and are
disabled at boot until an operator explicitly authorizes service activation.

The existing production workspace remains protected separately; no wallet or
launch identity is read by this coordinator runtime.

Independent operator hosts can run `ops/coordinator/operator_daemon.py` with
the example systemd unit. It verifies pinned ML-KEM/ML-DSA envelopes and
durably archives review payloads. Blockchain signing remains a separate local
operator action requiring independent Observer reconstruction and explicit
approval; the daemon never signs automatically.

## Public release state

The authoritative public `release.json` remains the source of mint and service
activation status. An empty `identity` means no official mint exists. A
published identity does not, by itself, authorize deposits, redemption or
trading.
