"""Strict read-only RPC client for independently controlled node endpoints.
No proxy, redirect, signing or broadcast. Cookie and URLs are local config only.
"""
import base64,json,urllib.request,urllib.parse
from decimal import Decimal
from pathlib import Path
from audit import require
BTC={'getblockchaininfo','getblockhash','getbestblockhash','getblockheader','getrawtransaction','gettxout','scantxoutset','getindexinfo','getblock','getmempoolinfo','getnetworkinfo','converttopsbt','decodepsbt','utxoupdatepsbt'}
SOL={'getGenesisHash','getHealth','getSlot','getAccountInfo','getMultipleAccounts','getProgramAccounts','getLatestBlockhash','getBlockHeight','getMinimumBalanceForRentExemption','getSignatureStatuses','isBlockhashValid'}
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise ValueError('RPC redirect forbidden')
class RPC:
    def __init__(self,url,kind,cookie=None):
        u=urllib.parse.urlsplit(url);require(u.scheme=='http' and u.hostname in ('127.0.0.1','::1') and u.port and not u.username and not u.password and not u.query and not u.fragment,'use authenticated loopback node or SSH tunnel')
        require(kind in ('btc','sol'),'RPC kind');self.url=url;self.kind=kind;self.cookie=Path(cookie) if cookie else None
        require(kind!='btc' or self.cookie is not None,'Bitcoin RPC cookie required')
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def __call__(self,method,*params):
        require(method in (BTC if self.kind=='btc' else SOL),'RPC method forbidden')
        if method=='scantxoutset':require(params and params[0]=='start','only read-only UTXO scan allowed')
        headers={'Content-Type':'application/json'}
        if self.cookie:
            c=self.cookie.read_text().strip();require(c.startswith('__cookie__:') and '\n' not in c,'invalid RPC cookie');headers['Authorization']='Basic '+base64.b64encode(c.encode()).decode()
        q=urllib.request.Request(self.url,data=json.dumps({'jsonrpc':'2.0','id':'bet-observer','method':method,'params':params}).encode(),headers=headers)
        with self.opener.open(q,timeout=180 if method=='scantxoutset' else 30) as f:raw=f.read(64*1024*1024+1)
        require(len(raw)<=64*1024*1024,'RPC response limit');r=json.loads(raw,parse_float=Decimal);require(r.get('id')=='bet-observer' and r.get('error') is None and 'result'in r,'RPC rejected or unavailable: '+method);return r['result']
