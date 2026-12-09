"""Durable intent inspection; no automatic unlocking, fee bump or replacement."""
from audit import require
from ops.workflow import domain_id

def inspect_intents(o,j):
    d=domain_id(o.d);out=[]
    for receipt,tid,commitment in j.db.execute('SELECT receipt,txid,commitment FROM intents WHERE domain=? ORDER BY receipt',(d,)):
        from policy import decode_v1_receipt
        from ops.observer import data
        a=o.account(receipt);require(a is not None,'journal receipt missing; manual incident review');r,epoch,settled,payout=decode_v1_receipt(o.d.program,o.d.mint,receipt,a['owner'],data(a,o.d.program));
        if settled:
            require(payout==tid,'on-chain settlement differs from local intent');state='SETTLED'
        else:
            # Unavailable or unknown tx is never interpreted as safe to replace.
            try:v=o.b('getrawtransaction',tid,True)
            except Exception:v=None
            if v is not None and v.get('confirmations',0)>=o.s.confirmations:
                o.settlement_plan(tid);state='CONFIRMED_AWAITING_SETTLEMENT'
            elif v is not None:state='KNOWN_NOT_CONFIRMED'
            else:state='UNKNOWN_NEVER_REPLACE_AUTOMATICALLY'
        out.append({'receipt':receipt,'txid':tid,'state':state,'commitment':commitment})
    o.finish();return out
