#!/usr/bin/env bash
# Local test of the BET Block Burn Engine against the held v2 rehearsal chain (rehearse-v2.sh with HOLD_END=1).
# Bitcoin blocks are simulated through $BLOCK_FEED. Nothing here touches mainnet.
set -uo pipefail
ROOT=/home/deploy/BET/solo-launch; V2=$ROOT/v2; RUN=$ROOT/rehearsal/run
export BET_NET=rehearsal BLOCK_FEED=$RUN/btc-blocks.txt
S(){ solana -u http://127.0.0.1:18899 "$@"; }
E(){ (cd "$ROOT" && node v2/block-burn.mjs "$@"); }
F(){ (cd "$ROOT" && node v2/floor.mjs "$@"); }
FAILS=0; pass(){ echo "PASS_$1 ${2:-}"; }; fail(){ echo "FAIL_$1 ${2:-}"; FAILS=$((FAILS+1)); }
ev(){ grep -c "\"event\":\"$1\"" "$V2/journal-rehearsal-engine.jsonl" 2>/dev/null || echo 0; }
supply(){ spl-token supply i4oE1DgCZ9sxmgCKAF58ovVSafbpJ8bdjuaUbMriBET -u http://127.0.0.1:18899 | tr -d ' '; }
H=979000; block(){ H=$((H+1)); echo "$H $(printf '%064x' $H)" >> "$BLOCK_FEED"; }

[ "$(S cluster-version 2>/dev/null)" ] || { echo "no local chain on 18899"; exit 2; }
rm -f "$V2/engine-state-rehearsal.json" "$V2/journal-rehearsal-engine.jsonl" "$V2/ENGINE_STOP" "$BLOCK_FEED"
rm -f "$V2/rehearsal-engine.json"; solana-keygen new --no-bip39-passphrase -s -o "$V2/rehearsal-engine.json" >/dev/null
ENG=$(solana-keygen pubkey "$V2/rehearsal-engine.json"); echo "engine wallet (local test key) $ENG"
S account MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr >/dev/null 2>&1 && pass MEMO_PROGRAM_PRESENT || fail MEMO_PROGRAM_PRESENT
FLOOR0=$(F status | jq -r .guaranteedFloorSat); PRICE0=$(F status | jq -r .priceSat); SUP0=$(supply)
echo "start: supply $SUP0  floor $FLOOR0  price $PRICE0"

echo "== T1 engine has no SOL -> skips, sends nothing"
block; E run --once >/dev/null 2>&1; [ "$(ev skipped)" = 1 ] && [ "$(supply)" = "$SUP0" ] && pass T1_NO_SOL_SKIP || fail T1_NO_SOL_SKIP
S airdrop 0.05 "$ENG" --commitment confirmed >/dev/null

echo "== T2 engine has SOL but no cbBTC -> skips"
block; E run --once >/dev/null 2>&1; [ "$(ev skipped)" = 2 ] && [ "$(supply)" = "$SUP0" ] && pass T2_NO_CBBTC_SKIP || fail T2_NO_CBBTC_SKIP
(cd "$ROOT" && node v2/rehearsal-fund.mjs "$ENG" 20000) >/dev/null

echo "== T3 run as a service; 5 new Bitcoin blocks -> exactly 5 buy+burn transactions"
E run --poll=2 > "$RUN/engine-run.log" 2>&1 & EPID=$!
for i in 1 2 3 4 5; do block; sleep 7; done; sleep 5
BURNS=$(ev block-burn); [ "$BURNS" = 5 ] && pass T3_FIVE_BLOCKS_FIVE_BURNS || fail T3_FIVE_BLOCKS_FIVE_BURNS "got $BURNS"
HEIGHTS=$(grep '"block-burn"' "$V2/journal-rehearsal-engine.jsonl" | jq -r .height | sort -u | wc -l); [ "$HEIGHTS" = 5 ] && pass T3_ONE_BURN_PER_BLOCK || fail T3_ONE_BURN_PER_BLOCK
SUMRAW=$(grep '"block-burn"' "$V2/journal-rehearsal-engine.jsonl" | jq -s 'map(.burnedRaw|tonumber)|add')
DROP=$(python3 -c "print(round((float('$SUP0')-float('$(supply)'))*1e6))"); [ "$DROP" = "$SUMRAW" ] && pass T3_SUPPLY_DROP_EQUALS_BURNS "$SUMRAW raw" || fail T3_SUPPLY_DROP_EQUALS_BURNS "drop $DROP vs journal $SUMRAW"
SPENT=$(grep '"block-burn"' "$V2/journal-rehearsal-engine.jsonl" | jq -r .spentSats | sort -u | tr '\n' ' '); echo "sats per block: $SPENT (20000 sats / $((979776-979003)) blocks left ~ 25)"
MEMOS=$(curl -s http://127.0.0.1:18899 -H 'content-type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"getSignaturesForAddress","params":["'$ENG'",{"limit":20}]}' | jq -r '.result[].memo // empty' | grep -c "BET Block Burn | Bitcoin block 97900")
[ "$MEMOS" -ge 5 ] && pass T3_MEMO_HAS_BITCOIN_BLOCK "$MEMOS memos readable via getSignaturesForAddress" || fail T3_MEMO_HAS_BITCOIN_BLOCK "$MEMOS"

echo "== T4 no new Bitcoin block for 12s -> no new burns"
sleep 12; [ "$(ev block-burn)" = 5 ] && pass T4_NO_BLOCK_NO_BURN || fail T4_NO_BLOCK_NO_BURN

echo "== T5 kill switch"
touch "$V2/ENGINE_STOP"; sleep 6; kill -0 $EPID 2>/dev/null && { fail T5_KILL_SWITCH; kill $EPID; } || pass T5_KILL_SWITCH "engine exited"
rm -f "$V2/ENGINE_STOP"

echo "== T6 restart on the same Bitcoin block -> does not burn it twice"
E run --once >/dev/null 2>&1; [ "$(ev block-burn)" = 5 ] && pass T6_RESTART_NO_DOUBLE_BURN || fail T6_RESTART_NO_DOUBLE_BURN

echo "== T7 per-block cap"
block; E run --once --max-sats=15 >/dev/null 2>&1; L=$(grep '"block-burn"' "$V2/journal-rehearsal-engine.jsonl" | tail -1 | jq -r .spentSats); [ "$L" = 15 ] && pass T7_MAX_SATS_CAP || fail T7_MAX_SATS_CAP "spent $L"

echo "== T8 stop line"
NOW=$(python3 -c "import math;print(math.ceil(float('$(supply)')))")
block; S0=$(supply); E run --once --stop-supply=$NOW >/dev/null 2>&1; [ "$(supply)" = "$S0" ] && [ "$(ev stopped)" -ge 1 ] && pass T8_STOP_LINE_HOLDS || fail T8_STOP_LINE_HOLDS
E run --once --stop-supply=100 >/dev/null 2>&1 && fail T8_STOP_LINE_CANNOT_BE_LOWERED || pass T8_STOP_LINE_CANNOT_BE_LOWERED

echo "== T9 engine has no sell path"
grep -q "inputTokenMint: MINT" "$V2/block-burn.mjs" && fail T9_NO_SELL_PATH || pass T9_NO_SELL_PATH "only cbBTC -> BET swaps exist"

echo "== T10 budget runs out -> skips, never overspends"
block; DUST_BEFORE=$(E status | jq -r .cbBtcSats); E run --once --min-sats=999999 --max-sats=999999 >/dev/null 2>&1
[ "$(E status | jq -r .cbBtcSats)" = "$DUST_BEFORE" ] && pass T10_NEVER_OVERSPENDS || fail T10_NEVER_OVERSPENDS

echo "== T11 effect on the pool"
FLOOR1=$(F status | jq -r .guaranteedFloorSat); PRICE1=$(F status | jq -r .priceSat)
python3 -c "import sys;sys.exit(0 if float('$FLOOR1')>float('$FLOOR0') else 1)" && pass T11_FLOOR_ROSE "$FLOOR0 -> $FLOOR1" || fail T11_FLOOR_ROSE
python3 -c "import sys;sys.exit(0 if float('$PRICE1')>=float('$PRICE0') else 1)" && pass T11_PRICE_NOT_LOWER "$PRICE0 -> $PRICE1" || fail T11_PRICE_NOT_LOWER
F status | jq -e '.checks|to_entries|map(.value)|all' >/dev/null && pass T11_ALL_POOL_CHECKS_TRUE || fail T11_ALL_POOL_CHECKS_TRUE
DUST=$(E status | jq -r .betDustRaw); LASTB=$(grep '"block-burn"' "$V2/journal-rehearsal-engine.jsonl" | tail -1 | jq -r .burnedRaw)
python3 -c "import sys;sys.exit(0 if int('$DUST')*100<=int('$LASTB') else 1)" && pass T11_DUST_UNDER_1PCT "$DUST raw left" || fail T11_DUST_UNDER_1PCT "$DUST vs $LASTB"
SOLUSED=$(python3 -c "print(round(0.05-$(E status | jq -r .sol),6))"); echo "engine SOL used for ${BURNS}+1 burns: $SOLUSED"

echo; [ $FAILS = 0 ] && echo "ENGINE_TEST_ALL_PASS" || echo "ENGINE_TEST_FAILURES=$FAILS"
