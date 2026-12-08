# Official mint publication

The public identity registry is [release.json](release.json). It is intentionally empty until a real, finalized mainnet mint exists. The website reads this registry from the canonical raw GitHub branch on every refresh, independently of the Pages rebuild. GitHub/CDN propagation can still delay visibility.

After approved mainnet deployment and successful initialization of the paused zero-supply V1 controller, use a clean main checkout of this repository and create a local JSON file containing the actual public fields `mint`, `program`, `config`, `upgradeAuthority`, and `creationSignature`. Do not include private keys or RPC credentials. Run:

```sh
node tools/publish-mint.mjs /path/to/identity.json --publish
```

The helper checks mainnet genesis, finalized mint/controller ownership and layout, the pinned 98,792-byte V1 candidate program SHA-256, upgrade authority, zero supply and paused state, and successful finalized transaction inclusion for the supplied mint. It refuses to replace an existing identity. It then commits and pushes only release.json to the official repository. Existing Git credentials must have authorized write access. The transaction check requires a successful finalized parsed original SPL Token initializeMint or initializeMint2 instruction for the exact mint with zero decimals; the deployed program and controller initialization provenance must also be independently reviewed by the release operator.

This tool has not been run against an actual BET mainnet deployment. It does not deploy programs, create a token, sign chain transactions, authorize deposits or create a market. If the final reviewed executable differs from the pinned candidate, update and review the pin before using it. Use a trusted RPC for production release verification; the example uses rate-limited public RPC and may fail closed.

## Live dashboard

The browser requests public Bitcoin price and block height from mempool.space, and Solana finalized slot from the public mainnet RPC. Once identity is published, it checks the SPL mint, V1 config and exact program binary, reads supply and recorded reserve, and observes confirmed UTXOs of the current vault via a public explorer. Observed coverage is exploratory, not proof of reserves: public explorer responses may be incomplete, may include immature coinbase outputs, and are not a locally validated full-node scan. Independent operator verification and complete retired-vault inventory remain necessary. No direct deposit address is provided.

Only a separately published Meteora pool is read from DEX Screener; it must match the exact official BET base mint. Market price is separate from the BTC-derived reference denomination. Services are disabled by default. Release authorization requires separate reviewed governance and service activation, not just editing this manifest.

Run local source checks with Node 22+: `node --test tests/dashboard.test.mjs` and `node --check assets/dashboard.mjs`. Browser network access depends on API CORS, rate limits and availability.
