#!/usr/bin/env python3
"""Offline governance proposal and approval verification."""
import argparse, base64, hashlib, json, sys
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric import ed25519

ALPH = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'

def b58(x):
    n = int.from_bytes(x, 'big'); out = ''
    while n:
        n, r = divmod(n, 58); out = ALPH[r] + out
    return ALPH[0] * (len(x) - len(x.lstrip(b'\0'))) + (out or ALPH[0])

def unb58(s):
    if not isinstance(s, str) or not s: raise ValueError('invalid base58 key')
    n = 0
    for c in s:
        if c not in ALPH: raise ValueError('invalid base58 key')
        n = n * 58 + ALPH.index(c)
    raw = n.to_bytes((n.bit_length() + 7) // 8, 'big') if n else b''
    return b'\0' * (len(s) - len(s.lstrip('1'))) + raw

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()

def digest(proposal):
    return hashlib.sha256(canonical(proposal)).hexdigest()

def verify(manifest, approvals, required=2):
    if not isinstance(manifest, dict) or manifest.get('schema') != 1:
        raise ValueError('unsupported governance manifest')
    operators = manifest.get('operators'); revoked = set(manifest.get('revoked_operators', []))
    if not isinstance(operators, list) or len(operators) < required:
        raise ValueError('insufficient enrolled operators')
    keys = {x.get('id'): x.get('public_key') for x in operators}
    if any(not isinstance(k, str) or not isinstance(v, str) for k, v in keys.items()):
        raise ValueError('invalid operator manifest')
    proposal = manifest.get('proposal')
    if not isinstance(proposal, dict) or proposal.get('financial_activation') is not False:
        raise ValueError('proposal is not explicitly gated')
    target = digest(proposal); accepted = set()
    for approval in approvals:
        if not isinstance(approval, dict) or approval.get('proposal_sha256') != target:
            raise ValueError('approval proposal mismatch')
        operator = approval.get('operator')
        if operator in revoked or operator in accepted or operator not in keys:
            raise ValueError('revoked, duplicate, or unknown operator')
        sig = base64.b64decode(approval.get('signature', ''), validate=True)
        key = unb58(keys[operator])
        if len(key) != 32 or len(sig) != 64: raise ValueError('invalid approval encoding')
        ed25519.Ed25519PublicKey.from_public_bytes(key).verify(sig, canonical(proposal))
        accepted.add(operator)
    if len(accepted) < required: raise ValueError('approval threshold not met')
    return {'proposal_sha256': target, 'approved_by': sorted(accepted), 'threshold': required,
            'financial_activation': False, 'mainnet_authorized': False}

def cli():
    p = argparse.ArgumentParser(); p.add_argument('manifest', type=Path); p.add_argument('approvals', nargs='+', type=Path); p.add_argument('--threshold', type=int, default=2); a = p.parse_args()
    manifest = json.loads(a.manifest.read_text()); approvals = [json.loads(x.read_text()) for x in a.approvals]
    print(json.dumps(verify(manifest, approvals, a.threshold), sort_keys=True))

if __name__ == '__main__':
    try: cli()
    except Exception as e:
        print('GOVERNANCE_REJECTED', type(e).__name__, str(e), file=sys.stderr); sys.exit(1)
