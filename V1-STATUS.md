# BET V1 — Migration-ready research checkpoint

**Status: pre-mainnet. No official BET mint, Bitcoin deposit address, live redemption service or trading pool exists. Do not send funds.**

The V1 research architecture uses native Bitcoin reserves with disclosed two-of-three threshold authorization and a program-controlled, zero-decimal SPL mint. It is designed to permit future reserve migration without replacing the BET mint. Bitcoin-enforced withdrawal research remains a separate, unsolved requirement; threshold custody does not provide that guarantee.

## Integrated lab acceptance

The project operator reported a successful end-to-end Bitcoin regtest / Solana localnet acceptance run:

| Test | Result |
| --- | --- |
| Initial test reserve and issuance | 1,000,000 sats / BET |
| Atomic redemption | 300,000 BET burned |
| Native test BTC payout | 299,100 sats |
| Service fees after first redemption | 3,900 sats |
| Remaining reserve and supply | 700,000 sats / BET |
| Same-mint reserve migration | Passed |
| Additional issuance following migration | 200,000 BET |
| Supply and reserve before deliberate reorganization | 900,000 BET / sats |
| Reorganization deficit detection | 200,000 sats deficit; protocol paused |
| Integrated test exit status | 0 |

These are test assets and operator-reported results, not independently audited or live earnings. The shortened migration-delay lab build was used; it must not be deployed to mainnet. All signers in that lab ran on one computer. The pause does not freeze ordinary SPL transfers or restore missing reserves.

## Normal-delay operational acceptance — 2026-12-09

A subsequent operator-reported regtest/localnet run using the normal-delay candidate passed 66 Python tests, eight JavaScript tests, deposit discovery, detached Solana approval assembly, PSBT preparation, restart-safe payout locking, native test BTC payout and settlement, further issuance and replacement-chain incident suspension. Before the deliberate reorganization, supply and reserve were each 900,000 units/satoshis; after it the observed reserve was 700,000 satoshis and the controller was paused. Exit status 0. Actual external PSBT signing, independent operators and live encrypted communications were explicitly outside this acceptance. The separate server PQC gate subsequently passed all ten tests. See [PQC status](PQC-STATUS.md).

## Release conditions

Production requires independently controlled and validated node/signing infrastructure, secure upgrade governance, tested operator recovery and end-to-end production-client integration, external security review, actual reserve funding and separately funded liquidity and operations. The same-mint migration mechanism is a tested lab capability, not a guarantee that future Bitcoin-enforced custody is possible.

Meteora and Jupiter remain planned integrations, not live markets. The target denomination of one BET per satoshi is not a market-price guarantee.

Official addresses will be published here only after the applicable release gates are passed. The research site must retain its pre-mainnet warning until then.
