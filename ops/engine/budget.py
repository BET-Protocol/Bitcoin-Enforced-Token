"""Candidate account-rent estimate after non-lab compilation. Never sends transactions."""
import argparse,json,urllib.request
from pathlib import Path
from audit import require

def items(n):
    require(type(n) is int and n>0,'invalid binary size')
    return [('program',36),('programdata minimum (loader v3)',n+45),('config',413),('SPL mint',82),('holder token account',165),('deposit receipt',92),('redemption receipt',196),('payout replay record',72)]
def estimate(n,rent,source):
    rows=[{'account':k,'bytes':z,'lamports':rent(z)} for k,z in items(n)]
    require(all(type(r['lamports']) is int and r['lamports']>=0 for r in rows),'invalid rent result')
    v=sum(x['lamports'] for x in rows)
    return dict(source=source,program_bytes=n,account_rent_lamports=v,indicated_budget_lamports=50_000_000,shortfall_lamports=max(0,v-50_000_000),rows=rows,excludes=['deployment buffer and peak balance','signature/priority fees','independent signers and full nodes','upgrade multisig','metadata accounts','Meteora market and liquidity','real BTC collateral and operating treasury','additional receipt accounts'],mainnet_authorized=False)
def rpc(method,params):
    req=urllib.request.Request('https://api.mainnet-beta.solana.com',data=json.dumps(dict(jsonrpc='2.0',id=1,method=method,params=params)).encode(),headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=8) as f:r=json.load(f)
    require(not r.get('error') and r['id']==1,'RPC error');return r['result']
def main():
    p=argparse.ArgumentParser();p.add_argument('--binary',type=Path,required=True);p.add_argument('--offline',action='store_true');a=p.parse_args();n=a.binary.stat().st_size
    source='illustrative prior measured rate: 5080 lamports per byte including 128 overhead; not live quote'
    rate=lambda size:(size+128)*5080
    if not a.offline:
        try:
            require(rpc('getGenesisHash',[]).startswith('5eykt4Us'),'wrong network');r=estimate(n,lambda size:rpc('getMinimumBalanceForRentExemption',[size,{'commitment':'finalized'}]),'Solana mainnet read-only RPC')
        except Exception as e:
            print('RENT_RPC_UNAVAILABLE',type(e).__name__);r=estimate(n,rate,source)
    else:r=estimate(n,rate,source)
    print('BUDGET_REPORT',json.dumps(r,sort_keys=True))
if __name__=='__main__':main()
