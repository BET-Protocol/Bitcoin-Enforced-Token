<p align="center">
  <img src="assets/bet-logo.svg" alt="BET project logo" width="156">
</p>
<h1 align="center">Bitcoin Enforced Token</h1>
<p align="center"><strong>Bitcoin value. Solana utility. Verifiable by design.</strong></p>
<p align="center">BET · Bitcoin–Solana monetary protocol research</p>

---

> **Development status: experimental, pre-mainnet.** No official mainnet BET mint, public deposits, trading pool or live fee collection exists. Do not send funds to any purported BET contract or reserve address.

## The vision

BET is a research project building a transferable Solana token with an explicit connection to native Bitcoin reserves. The objective is to make each issued unit correspond to one satoshi of verifiable Bitcoin backing, with direct native-BTC redemption rather than requiring an exchange to complete the monetary cycle.

**Target denomination: 1 BET = 1 satoshi.** This is a reserve and redemption design target, not a guarantee of market price.

## Monetary design

| Property | Intended design |
| --- | --- |
| Symbol | BET |
| Network | Solana SPL token |
| Reserve asset | Native BTC |
| Decimals | 0 |
| Initial supply | Zero |
| Issuance | Only against eligible, verified BTC deposits |
| Redemption | Burn with a destination-bound receipt; native BTC payout |
| First issuance milestone | 1 billion BET, requiring 10 BTC of backing |
| Trading | Proposed Meteora market and Jupiter routing, subject to readiness |
| Operating fees | Proposed 0.30% issuance and redemption; trading fees separately configured |

Reserve assets are intended to remain separate from operating revenue. Trading prices may diverge from redemption value; liquidity and fee revenue are not guaranteed.

## What has been demonstrated

In the consolidated Bitcoin regtest / Solana localnet experiment:

- Verified Bitcoin transaction inclusion and proof of work inside a Solana program.
- Program-controlled SPL minting with duplicate deposit and invalid proof rejection.
- Historical Bitcoin mainnet difficulty arithmetic executed on Solana localnet.
- Persistent canonical relay account and cumulative-work storage in a bounded experimental implementation.
- Destination-bound atomic BET burn receipts.
- Native test-BTC payouts and separate service-fee outputs.

| Test cycle | Result |
| --- | ---: |
| Test reserve deposited | 1,000,000 sats |
| Experimental BET issued | 1,000,000 BET |
| BET burned | 300,000 BET |
| Test BTC payout | 299,100 sats |
| Test service fees | 3,900 sats |
| Remaining reserve / supply | 700,000 sats / 700,000 BET |

All amounts above are test assets, not real funds. This is not an independent security audit.

## V1 migration-ready checkpoint

The full V1 laboratory lifecycle subsequently passed, including on-chain redemption settlement and same-mint reserve migration. A separate normal-delay operator integration gate also passed, including replacement-chain incident suspension. See [V1 laboratory acceptance and release gates](V1-STATUS.md). The initial architecture relies on threshold custody; Bitcoin-enforced withdrawal remains future research.

## How to get BET — after launch only

Verify the official mint and current service status using the [release registry](release.json). Intended access: register a Solana receiving wallet and a verified native BTC deposit request; after confirmations and threshold approval receive BET. Once a real trading pool and routing are available, verify the official mint before swapping on Meteora or Jupiter. To redeem, submit a destination-bound burn request, not a plain token burn. Proposed issuance and redemption fees are 0.30%; final fees and minimums will be published before launch.

Draft wallet metadata: [metadata.json](metadata.json). Logo: [PNG](assets/bet-logo.png) and [SVG](assets/bet-logo.svg).

## Post-quantum security direction

The operator-message protection prototype using ML-KEM-768, ML-DSA-65 and AES-256-GCM passed all ten tests on the development server on 2026-12-09. See [post-quantum security status](PQC-STATUS.md). Production operator integration and review remain pending. This does not make the underlying Bitcoin or Solana signature rules quantum-safe. Native-chain security remains a separate future research and migration requirement.

## Security before launch

The current experimental Bitcoin vault uses threshold custody. A signing quorum can authorize BTC spending without a BET burn; Bitcoin-side withdrawal enforcement is **not solved**. Independent operator infrastructure, validated node reserve authentication, durable settlement operations, upgrade governance, production fee enforcement, external security review and live market integration remain V1 release blockers. Stronger Bitcoin-enforced custody is V2 research.

No public funds should be accepted until these requirements are resolved and the deployment is independently reviewed.

## Server coordinator source

The installed durable prelaunch coordinator and loopback API are documented in
[PRODUCTION-COORDINATOR.md](PRODUCTION-COORDINATOR.md), with non-secret source
under [`ops/coordinator/`](ops/coordinator/) and systemd templates under
[`deploy/systemd/`](deploy/systemd/). These components publish status and
preserve request state but deliberately reject financial-service requests until
the release registry and independent production gates authorize activation.

## Roadmap

- [x] Native Bitcoin deposit and redemption pilot
- [x] Solana Bitcoin inclusion-proof pilot
- [x] Historical difficulty and persistent relay experiments
- [x] Destination-bound burn and fee-separation pilot
- [ ] Publish reproducible source and verification instructions
- [ ] Complete production relay and authenticated reserve accounting
- [ ] Complete Bitcoin-side withdrawal enforcement
- [ ] Integrate and review production monetary and fee logic
- [ ] Publish official mint and reserve information
- [ ] Activate trading only after launch gates pass

## Official information

Project website and live dashboard: https://bet-protocol.github.io/Bitcoin-Enforced-Token/.

[Official mint registry](release.json) · [Mint publication procedure](RELEASE.md). The registry is published promptly after finalized identity verification; operational services require separate authorization.

This repository is the project information channel. The official mainnet mint is published in the release registry immediately following finalized creation and verification. Identity publication does not enable deposit, redemption or trading services. There is no token sale, airdrop, deposit campaign or official trading pair at this stage.

BET is an independent research project; it is not affiliated with Bitcoin Core, the Solana Foundation, Meteora or Jupiter. The logo represents the project's verification objective, not a certification or audit.
