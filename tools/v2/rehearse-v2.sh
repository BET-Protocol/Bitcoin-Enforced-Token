#!/usr/bin/env bash
# BET v2 rehearsal: fixed-supply floor-backed BET on a local validator with cloned mainnet Metaplex + Meteora DAMM v2 + cbBTC.
# Uses the REAL v2 identities (vanity mint, payer, owner) but only on the local network.
set -euo pipefail
umask 077
V2=$(cd "$(dirname "$0")" && pwd); ROOT=$(dirname "$V2"); RUN="$ROOT/rehearsal/run"
export PATH="/root/.local/share/solana/install/active_release/bin:$PATH"
SOLRPC=18899; PIDS=()
cleanup(){ for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done; for p in "${PIDS[@]}"; do wait "$p" 2>/dev/null || true; done; }
trap cleanup EXIT
for p in $SOLRPC $((SOLRPC+1)) 19900; do ! ss -ltn | grep -q ":$p " || { echo "port $p busy"; exit 2; }; done
rm -rf "$RUN"; mkdir -p "$RUN/ledger"
LOG="$RUN/rehearsal-v2.log"; exec > >(tee "$LOG") 2>&1
step(){ echo; echo "=== $* ==="; }
expect_fail(){ local what="$1"; shift; if "$@" >"$RUN/neg.out" 2>&1; then echo "FAIL_NEGATIVE $what unexpectedly succeeded"; cat "$RUN/neg.out"; exit 1; else echo "PASS_NEGATIVE $what: $(grep -m1 -iE 'error|failed|assert' "$RUN/neg.out" | cut -c1-160)"; fi; }
F(){ (cd "$ROOT" && BET_NET=rehearsal node v2/floor.mjs "$@"); }
S(){ solana -u http://127.0.0.1:$SOLRPC "$@"; }
J(){ jq -r "$1" "$RUN/last.json"; }
FJ(){ F "$@" | tee "$RUN/last.json"; }

step "start solana-test-validator (cloned mainnet Metaplex + Meteora DAMM v2 + cbBTC mint)"
RENTFEAT=rntCigrTppP5JdZz7K8TyN9sMzLdAcXp8SejYpVpX6D
(cd "$ROOT" && node rehearsal/cbbtc-clone.mjs "$RUN/cbbtc-mint.json" "$RUN/cbbtc-authority.json")
printf '{"pubkey":"%s","account":{"lamports":1000000,"data":["AAAAAAAAAAAA","base64"],"owner":"Feature111111111111111111111111111111111111","executable":false,"rentEpoch":0,"space":9}}\n' $RENTFEAT > "$RUN/rent-feature.json"
nice -n 10 solana-test-validator --ledger "$RUN/ledger" --rpc-port $SOLRPC --faucet-port 19900 --dynamic-port-range 18900-18950 --gossip-port 18960 \
  --url https://api.mainnet-beta.solana.com --clone-feature-set --deactivate-feature $RENTFEAT --account $RENTFEAT "$RUN/rent-feature.json" --account cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij "$RUN/cbbtc-mint.json" \
  --slots-per-epoch 64 --clone-upgradeable-program metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s \
  --clone-upgradeable-program cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG --reset --quiet & PIDS+=($!)
for i in $(seq 120); do S cluster-version >/dev/null 2>&1 && break; sleep 1; done
printf '{"rpc":"http://127.0.0.1:%s","explorers":[]}\n' $SOLRPC > "$RUN/endpoints.json"
# wait for mainnet rent parity (feature activates after one epoch)
rentof(){ curl -s "$1" -H 'content-type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"getMinimumBalanceForRentExemption","params":[165]}' | jq -r .result; }
MAINRENT=$(rentof https://api.mainnet-beta.solana.com); [[ "$MAINRENT" =~ ^[0-9]+$ ]] || MAINRENT=$(rentof https://solana-rpc.publicnode.com)
for i in $(seq 150); do [ "$(rentof http://127.0.0.1:$SOLRPC)" = "$MAINRENT" ] && break; sleep 1; done
[ "$(rentof http://127.0.0.1:$SOLRPC)" = "$MAINRENT" ] && echo "PASS_MAINNET_RENT_PARITY token_account_rent=$MAINRENT" || { echo "FAIL rent parity"; exit 1; }
PAYER=4GQpYCJdBwqsYxcgZdJXLm2smeuwbpnF36Wvk4CYYLnZ; OWNER=TbAdsLU6HhP6qHqkjXR9vhNohPLejaHrv7yxdcZpBFU
S airdrop 0.2 $PAYER --commitment finalized >/dev/null; S airdrop 0.3 $OWNER --commitment finalized >/dev/null
echo "payer $(S balance $PAYER)  owner $(S balance $OWNER)"
rm -f "$V2"/state-rehearsal-*.json "$V2/journal-rehearsal.jsonl"

step "plan";                   F plan
expect_fail "pool before create" F pool
step "create (dry run)";       F create
P0=$(S balance $PAYER --lamports | cut -d' ' -f1)
step "create";                 FJ create --send
P1=$(S balance $PAYER --lamports | cut -d' ' -f1); echo "COST_CREATE lamports=$((P0-P1))"
expect_fail "create twice" F create --send
expect_fail "mint more BET after create" F try-mint
[ -n "${HOLD:-}" ] && { echo HOLDING; sleep 1800; exit 0; }
expect_fail "pool with no cbBTC in owner wallet" F pool
(cd "$ROOT" && node v2/rehearsal-fund.mjs $OWNER 10)
step "pool (dry run)";         F pool
step "pool + permanent lock";  FJ pool --send
P2=$(S balance $PAYER --lamports | cut -d' ' -f1); echo "COST_POOL lamports=$((P1-P2))"
[ "$(J .verify.checks.fixedSupply)" = true ] && [ "$(J .verify.checks.metadataCorrect)" = true ] && [ "$(J .verify.checks.floorBacked)" = true ] && [ "$(J .verify.lockedPct)" = 100 ] \
  && [ "$(J .verify.circulatingBet)" = 0 ] && [ "$(J .verify.poolCbBtcSats)" = 1 ] && [ "$(J .verify.metadata.tokenStandard)" = Fungible ] && echo "PASS_LAUNCH_STATE supply fixed, metadata Fungible, 100% locked, 0 circulating" || { echo FAIL launch state; exit 1; }
expect_fail "pool twice" F pool --send
expect_fail "withdraw from the permanently locked floor position" F try-unlock

step "buyer: buys with cbBTC, price rises, sells back"
B="$RUN/buyer.json"; solana-keygen new --no-bip39-passphrase -s -o "$B" >/dev/null; BUYER=$(solana-keygen pubkey "$B")
S airdrop 0.1 $BUYER --commitment finalized >/dev/null; (cd "$ROOT" && node v2/rehearsal-fund.mjs $BUYER 2000000)
FJ swap --wallet "$B" --side buy --amount 1000000 --send; GOT1=$(J .received); echo "PASS_BUY 0.01 BTC -> $GOT1 raw BET, price $(J .priceAfterSat) sat"
FJ swap --wallet "$B" --side buy --amount 1000000 --send; GOT2=$(J .received)
[ "$GOT2" -lt "$GOT1" ] && echo "PASS_PRICE_RISES second 0.01 BTC buys fewer BET ($GOT2 < $GOT1)" || { echo FAIL price did not rise; exit 1; }
FJ status; [ "$(J .checks.floorBacked)" = true ] && echo "PASS_FLOOR_BACKED circulating $(J .circulatingBet) raw, pool cbBTC $(J .poolCbBtcSats)" || { echo FAIL floor; exit 1; }
F swap --wallet "$B" --side sell --amount $((GOT1+GOT2)) --send | tee "$RUN/last.json"; BACK=$(J .received)
echo "buyer paid 2000000 sats, got back $BACK sats on selling everything (fees 0.25% each way)"
[ "$BACK" -ge 1989000 ] && [ "$BACK" -le 2000000 ] && echo "PASS_SELL_BACK roundtrip loss $((2000000-BACK)) sats (fees only)" || { echo FAIL sell back $BACK; exit 1; }
FJ status; [ "$(J .circulatingBet)" = 0 ] && [ "$(J .checks.priceAtOrAboveFloor)" = true ] && echo "PASS_BACK_TO_FLOOR price $(J .priceSat) sat, 0 circulating" || { echo FAIL; exit 1; }

step "stress: big buyer pushes price to ~2 sat, everyone can still exit"
B2="$RUN/whale.json"; solana-keygen new --no-bip39-passphrase -s -o "$B2" >/dev/null; WH=$(solana-keygen pubkey "$B2")
S airdrop 0.1 $WH --commitment finalized >/dev/null; (cd "$ROOT" && node v2/rehearsal-fund.mjs $WH 10000000)
FJ swap --wallet "$B2" --side buy --amount 9700000 --send; WGOT=$(J .received); echo "whale price now $(J .priceAfterSat) sat"
FJ status; [ "$(J .checks.floorBacked)" = true ] && echo "PASS_FLOOR_BACKED_AT_2SAT price $(J .priceSat)" || { echo FAIL; exit 1; }
FJ swap --wallet "$B2" --side sell --amount $WGOT --send; echo "PASS_WHALE_EXIT got back $(J .received) of 9700000 sats"
FJ status; [ "$(J .circulatingBet)" = 0 ] && echo "PASS_WHALE_BACK_TO_FLOOR price $(J .priceSat)" || { echo FAIL; exit 1; }

step "buyback & burn: 50% of trading fees buys BET from the pool and burns it"
FJ status; F0=$(J .guaranteedFloorSat); S0=$(J .supply)
FJ buyback-burn --share 50 --send
[ "$(python3 -c "print($(J .burnedBet) > 0 and $(J .guaranteedFloorAfter) > $(J .guaranteedFloorBefore) and $(J .keptSats) > 0)")" = True ] \
  && echo "PASS_BUYBACK_BURN burned $(J .burnedBet) BET for $(J .spentSats) sats (kept $(J .keptSats) sats); floor $(J .guaranteedFloorBefore) -> $(J .guaranteedFloorAfter) sat" || { echo FAIL burn; exit 1; }
FJ status; [ "$(J '.checks | to_entries | map(.value) | all')" = true ] && [ "$(J .supply)" -lt "$S0" ] && echo "PASS_AFTER_BURN supply $(J .supply) raw (was $S0), all checks true" || { echo FAIL after burn; exit 1; }
GF=$(J .guaranteedFloorSat)
expect_fail "buyback with no new fees" bash -c "cd '$ROOT' && BET_NET=rehearsal node v2/floor.mjs buyback-burn --share 50 --send | jq -e '.burnedBet > 0'"
step "after the burn, a full sell-off stops at the raised floor, not at 1 sat"
B3="$RUN/b3.json"; solana-keygen new --no-bip39-passphrase -s -o "$B3" >/dev/null; B3P=$(solana-keygen pubkey "$B3")
S airdrop 0.1 $B3P --commitment finalized >/dev/null; (cd "$ROOT" && node v2/rehearsal-fund.mjs $B3P 1000000)
FJ swap --wallet "$B3" --side buy --amount 1000000 --send; G3=$(J .received)
FJ swap --wallet "$B3" --side sell --amount $G3 --send
FJ status; [ "$(J .circulatingBet)" = 0 ] && [ "$(python3 -c "print($(J .priceSat) >= $GF*(1-1e-9) and $(J .priceSat) > 1.0000001)")" = True ] \
  && echo "PASS_RAISED_FLOOR everything sold back; price rests at $(J .priceSat) sat = guaranteed floor $GF (above 1 sat)" || { echo "FAIL raised floor price $(J .priceSat) floor $GF"; exit 1; }

step "owner: migration money — buys BET with own cbBTC, opens UNLOCKED BET/SOL pool, takes it all back"
(cd "$ROOT" && node v2/rehearsal-fund.mjs $OWNER 72834)
O0=$(F status | jq -r .balances.ownerCbBtc)
FJ swap --side buy --amount 72834 --send; OBET=$(J .received); echo "owner bought $OBET raw BET for 72834 sats"
SOLINBTC=0.0015
F solpool --sol 0.15 --bet $(python3 -c "print($OBET/1e6)") --sol-in-btc $SOLINBTC
FJ solpool --sol 0.15 --bet $(python3 -c "print($OBET/1e6)") --sol-in-btc $SOLINBTC --send; echo "PASS_SOLPOOL $(J .bet) raw BET + $(J .sol) SOL, unlocked"
expect_fail "second BET/SOL pool" F solpool --sol 0.1 --bet 1 --sol-in-btc $SOLINBTC --send
FJ withdraw-sol --percent 100 --send; echo "PASS_SOLPOOL_WITHDRAW received $(J .receivedBet) raw BET, SOL change $(J .solChange)"
OB=$(F status | jq -r .balances.ownerBet)
FJ swap --side sell --amount $OB --send; OBACK=$(J .received)
echo "owner put in 72834 sats, got back $OBACK sats after BET/SOL pool round trip"
[ "$OBACK" -ge 72400 ] && echo "PASS_OWNER_MONEY_RETURNED loss $((72834-OBACK)) sats (swap fees)" || { echo FAIL owner money; exit 1; }

step "final verification"
FJ status; [ "$(J '.checks | to_entries | map(.value) | all')" = true ] && echo "PASS_FINAL all checks true" || { echo FAIL final; exit 1; }
echo; echo "PAYER_TOTAL_SPENT lamports=$((P0-$(S balance $PAYER --lamports | cut -d' ' -f1)))"
echo "REHEARSAL_V2_DONE"
[ -n "${HOLD_END:-}" ] && { echo HOLDING_END; sleep 1800; }
exit 0
