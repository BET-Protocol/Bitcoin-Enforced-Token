# BET master handover

Updated: 2026-12-09

## Current verified state

- Canonical repository: `BET-Protocol/Bitcoin-Enforced-Token`.
- Public repository HEAD is `ec7046d` (`Validate workflow commands against finalized chain evidence`).
- Public `release.json` is still `stage: mainnet-preparation` with `identity: null` and all deposit, redemption, trading and Jupiter services false.
- Official mint: **does not exist / not published**.
- Mainnet controller: **not deployed**.
- Real BTC backing: **none verified**.
- Trading: **not active**.
- Mainnet spending: **not authorized**.
- Permanent recipient wallet remains `TbAdsLU6HhP6qHqkjXR9vhNohPLejaHrv7yxdcZpBFU`.

## Implemented in this handover

1. Added `production-v1/app/coordinator.py`, a durable SQLite coordinator with FULL-sync/WAL storage, operation idempotency, immutable event history, explicit safe states, challenge storage, health records, restart-safe public status, and no automatic replay of ambiguous chain state.
2. Added `production-v1/app/api.py`, a loopback-only API exposing health, status and request lookup. Deposit and redemption endpoints return an explicit prelaunch `503`; no mint, burn, payout, signing or broadcast path is present.
3. Added dedicated systemd units under `production-v1/systemd/` with `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, memory/task limits, a dedicated `betcoord` account, and disabled-by-default installation.
4. Installed the units as `/etc/systemd/system/bet-coordinator.service` and `bet-api.service`.
5. Started both services in safe prelaunch mode. They are loopback-only, active, and not enabled at boot.
6. Preserved the protected `production-v1/state` and `production-v1/reports` ownership/mode checks. Runtime state is isolated at `/var/lib/bet-coordinator`; immutable service copies are at `/usr/local/lib/bet-coordinator`.
7. Integrated the existing observer, workflow, approval, PSBT, PQC, transport and inbox modules into the public `ops/engine/` source tree. The persistent worker now records reserve, deposit, redemption, operator-transport and outbox stages and invokes read-only workflow discovery when a private observer configuration is supplied.
8. Added wallet-authenticated sessions, challenge replay protection, request ownership checks, rate limiting, strict input validation and an explicit financial-service gate to the API.
9. Added an independently deployable operator daemon template using the existing PQC envelope runtime. It durably deduplicates authenticated messages and never signs automatically.
10. Added an offline governance verifier for threshold approvals, canonical proposal binding and operator revocation, plus a disposable end-to-end acceptance test covering deposit and redemption state graphs.

## Verification performed

- Python compilation passed for coordinator and API.
- Coordinator ran under `betcoord` and wrote `/var/lib/bet-coordinator/state/coordinator.db` and `reports/coordinator-status.json`.
- `/healthz` returned `{"ok":true,"mode":"prelaunch"}`.
- `/v1/status` reported `financial_services_enabled: false` and all broadcast/minting flags false.
- Deposit and redemption POSTs returned HTTP 503 with an explicit disabled-service response.
- Existing `betctl status` still passes its protected-workspace checks.
- Both systemd units are active, not enabled, and resource constrained.
- Disposable acceptance passed for idempotency/challenge atomicity, deposit and redemption state progression, governance threshold/revocation, Python compilation and the existing seven dashboard tests.
- The live coordinator reports workers `reserve-observer`, `deposit-processor`, `redemption-processor`, `operator-transport`, and `outbox-reconciler`; chain workers remain blocked because no private production observer configuration was installed.

## Existing accepted artifacts preserved

- Accepted V1 executable: `/home/deploy/BET/BET-V1-candidate/build/candidate/bet_gate.so`.
- Accepted executable SHA256: `906b5b0f2c1145afecff8c94172e3c58675fc6d06dbcf87a07a52b1334d00a37`.
- Existing production identities and key files were not regenerated.
- Existing laboratory evidence and unrelated services were not modified.

## Funding snapshot

The refreshed server report at `production-v1/reports/funding.json` records a zero-lamport payer balance and a conservative known cash envelope of `1,029,093,720` lamports (`1.029093720 SOL`). This is not a complete launch budget. It excludes exact current deployment/signature fees, governance, independent infrastructure, review, compliance, BTC operating treasury, pool accounts/liquidity, and ongoing costs. The prior example of `1,000,000` backed BET and `1,000,000` reserve sats is not an authorization or a real balance.

The categorized report distinguishes known permanent account rent (`526,392,160`
lamports), temporary recoverable deployment envelope (`502,701,560` lamports),
and metadata/protocol allowance (`13,733,800` lamports, a subset rather than an
additional charge). Unknown external categories remain explicitly null.

## Genuine external dependencies

- Authenticated GitHub write access and Pages deployment verification.
- Three independent operators, each with separate custody, node, recovery and administrative control.
- Independent security review and remediation of critical/high findings.
- Governance authorization for release, upgrade/metadata authorities, custody and emergency actions.
- Funded and validated Bitcoin/Solana production nodes and offline recovery.
- Legal/compliance review for intended jurisdictions.
- Explicit authorization and funding for any irreversible mainnet transaction, BTC reserve, operating treasury, or liquidity.
- Current Meteora pool parameters and funded pool creation; current Jupiter route verification after a real pool exists.

No external dependency above is represented as completed.

## Consolidated publication record

The canonical repository contains the non-secret engine, coordinator/API,
operator-daemon template, governance verifier, funding categorization, and
acceptance tests. GitHub authentication was verified from this environment as
`AnthonyRex` with repository `ADMIN` permission. The Pages deployment for
`1c71880` was queued after the push; its completion must be checked before
claiming the public site is updated.

Financial activation remains deliberately disabled. No wallet was regenerated,
no cryptocurrency was spent, and no unrelated production service was restarted.

## Independent review follow-up

The coordinator is schema 4 and the installed runtime was
verified byte-for-byte against the published coordinator/API sources. The
outbox now uses distinct sequence identities with claim/lease, acknowledgment,
retry and crash-recovery fields; immutable original request payloads preserve
idempotency after mutable planning metadata changes; financial state changes
require verified evidence; and redemption matching carries holder, mint, nonce,
epoch and finalized transaction identity when supplied.

The integrated laboratory runner now imports the installed coordinator and
records observer-validated chain-evidence transitions. The verified rerun reached finalized
issuance, atomic burn, native PSBT signing with two vault shares and one
operating-wallet share, Bitcoin payout, finalized Solana settlement, and
replacement-chain incident pause. It observed fork height 119, old tip 125,
replacement tip 126, 700,000 mature reserve against 900,000 recorded supply,
and controller mode 0. Command execution, state transition, audit, outbox and
acknowledgment commit atomically. Disposable same-host roles are not
independent production custody; public wallet/API deployment, live production
operator custody, mainnet deployment, Meteora and Jupiter activation remain
gated.
