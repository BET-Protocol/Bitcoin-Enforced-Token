"""Funding and market preflight. No market creation, price guarantees or transaction writes."""
import argparse,json,urllib.request,urllib.parse,os
from decimal import Decimal
from audit import require,amount,fee,pub
from ops.rpc import NoRedirect
RENT=512658360
PREVIOUS_BUDGET=50000000
# Measured 2026-12-08/09 candidate, 98,792 bytes. NOT a fresh quote.
def plan(seed_bet,sol_budget=PREVIOUS_BUDGET,quote_liquidity_lamports=0,additional_deposit_receipts=0):
    amount(seed_bet,True);require(type(sol_budget)is int and sol_budget>=0 and type(quote_liquidity_lamports)is int and quote_liquidity_lamports>=0 and type(additional_deposit_receipts)is int and additional_deposit_receipts>=0,'funding inputs');f=fee(seed_bet) if seed_bet else 0;require(not seed_bet or f>=330,'seed below one-deposit provisional minimum');rent=RENT+1117600*additional_deposit_receipts
    return {'initial_backed_bet':seed_bet,'btc_reserve_sats':seed_bet,'btc_issuance_fee_sats':f,'btc_minimum_deposit_and_service_fee_sats':seed_bet+f,'btc_miner_fee_extra':True,'sol_candidate_rent_lamports_previous_measurement':rent,'sol_quote_liquidity_lamports':quote_liquidity_lamports,'sol_known_subtotal_lamports':rent+quote_liquidity_lamports,'sol_budget_lamports':sol_budget,'sol_known_shortfall_lamports':max(0,rent+quote_liquidity_lamports-sol_budget),'not_included':['peak deploy buffer','priority/signature fees','metadata rent','Meteora pool and position accounts','additional receipts and accounts','BTC operating fee treasury','independent signer and full node infrastructure','audit and regulatory review'],'pool_not_created':True,'jupiter_not_verified':True,'mainnet_release_authorized':False}
def lookup(mint,api_key=None,opener=None):
    pub(mint);require(any(pub(mint)),'zero mint');url='https://api.jup.ag/tokens/v2/search?'+urllib.parse.urlencode({'query':mint});h={'Accept':'application/json'}
    if api_key:h['x-api-key']=api_key
    q=urllib.request.Request(url,headers=h);o=opener or urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    with o.open(q,timeout=15) as f:raw=f.read(2_000_001)
    require(len(raw)<=2_000_000,'token response too large');r=json.loads(raw);require(isinstance(r,list),'unexpected Tokens API schema');matched=[x for x in r if x.get('id')==mint];require(len(matched)<=1,'ambiguous mint result');return {'exact_mint_found':bool(matched),'token':{k:matched[0].get(k) for k in ('id','name','symbol','decimals','isVerified','organicScore','liquidity')} if matched else None,'routing_verified':False,'mainnet_release_authorized':False}
def main():
    p=argparse.ArgumentParser();p.add_argument('--seed-bet',type=int,default=0);p.add_argument('--sol-budget-lamports',type=int,default=PREVIOUS_BUDGET);p.add_argument('--quote-liquidity-lamports',type=int,default=0);p.add_argument('--additional-deposit-receipts',type=int,default=0);a=p.parse_args();print(json.dumps(plan(a.seed_bet,a.sol_budget_lamports,a.quote_liquidity_lamports,a.additional_deposit_receipts),sort_keys=True))
if __name__=='__main__':main()
