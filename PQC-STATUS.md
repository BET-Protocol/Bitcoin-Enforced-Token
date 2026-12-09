# Post-quantum security direction

BET distinguishes off-chain privacy and authentication from Bitcoin and Solana consensus security.

An experimental operator-message envelope has been tested locally using OpenSSL 3.5.5: ML-KEM-768 key encapsulation, ML-DSA-65 message signatures, HKDF-SHA-256 and AES-256-GCM authenticated encryption. Ten local tests passed, including wrong-key and context rejection, tampering, downgrade rejection and replay rejection. Only temporary test keys were used.

## Server verification — 2026-12-09

The project operator reported successful execution of the dedicated PQC gate: 10/10 tests passed, no skips, exit status 0. The isolated command-line OpenSSL runtime is 3.5.10; Python cryptography 51.0.1 uses its bundled OpenSSL 4.1.1. This verifies the existing experimental envelope on the development server, not a live multi-operator network or independently audited production service.

This is a prototype, not an audited production encryption protocol or a live service. It is not yet integrated into independently hosted operator communications. Production requires reviewed protocol integration, pinned identity keys, secure storage, lifecycle and revocation, and recovery tests.

ML-KEM is specified in [NIST FIPS 203](https://csrc.nist.gov/pubs/fips/203/final); ML-DSA is specified in [NIST FIPS 204](https://csrc.nist.gov/pubs/fips/204/final). Use of these algorithms does not imply FIPS module validation.

Native BTC spends and Solana SPL transactions still depend on their native consensus signature rules. BET V1 has threshold custody, not quantum-resistant Bitcoin custody. The project cannot claim quantum-proof token transfers, reserves or redemption. Any stronger native-chain protection must be independently demonstrated, and reserve migration would require its own validated security construction.

**Launch status:** pre-mainnet. No official mint or deposit service is available.
