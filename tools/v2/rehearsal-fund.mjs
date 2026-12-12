// Rehearsal only (local validator): give a wallet local cbBTC (we hold the local clone's mint authority).
// usage: node v2/rehearsal-fund.mjs <owner-pubkey> <sats>
import {readFileSync} from 'node:fs';
import {Connection, Keypair, PublicKey, Transaction, sendAndConfirmTransaction} from '@solana/web3.js';
import {getAssociatedTokenAddressSync, createAssociatedTokenAccountIdempotentInstruction, createMintToInstruction} from '@solana/spl-token';
const ep = JSON.parse(readFileSync('/home/deploy/BET/solo-launch/rehearsal/run/endpoints.json', 'utf8'));
if (!/127\.0\.0\.1/.test(ep.rpc)) throw Error('rehearsal-fund only runs against the local validator');
const C = new Connection(ep.rpc, 'confirmed');
const auth = Keypair.fromSecretKey(Uint8Array.from(JSON.parse(readFileSync('/home/deploy/BET/solo-launch/rehearsal/run/cbbtc-authority.json', 'utf8'))));
const CB = new PublicKey('cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij'), owner = new PublicKey(process.argv[2]), sats = BigInt(process.argv[3]);
const sig = await C.requestAirdrop(auth.publicKey, 1e9); await C.confirmTransaction(sig, 'confirmed');
const ata = getAssociatedTokenAddressSync(CB, owner);
await sendAndConfirmTransaction(C, new Transaction().add(createAssociatedTokenAccountIdempotentInstruction(auth.publicKey, ata, owner, CB), createMintToInstruction(CB, ata, auth.publicKey, sats)), [auth], {commitment: 'finalized'});
console.log(JSON.stringify({funded: owner.toBase58(), cbBtcSats: sats.toString()}));
