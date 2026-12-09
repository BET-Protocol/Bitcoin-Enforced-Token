#!/usr/bin/env python3
import base64, sys
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric import ed25519
sys.path.insert(0, str(Path(__file__).parents[1] / 'ops' / 'engine'))
from governance import b58, canonical, digest, verify

keys = [ed25519.Ed25519PrivateKey.generate() for _ in range(3)]
ids = [{'id': str(i), 'public_key': b58(k.public_key().public_bytes_raw())} for i, k in enumerate(keys)]
proposal = {'release': 'lab', 'financial_activation': False, 'wallet': 'TbAdsLU6HhP6qHqkjXR9vhNohPLejaHrv7yxdcZpBFU'}
manifest = {'schema': 1, 'operators': ids, 'revoked_operators': [], 'proposal': proposal}
approvals = [{'operator': str(i), 'proposal_sha256': digest(proposal), 'signature': base64.b64encode(keys[i].sign(canonical(proposal))).decode()} for i in (0, 1)]
result = verify(manifest, approvals)
assert result['approved_by'] == ['0', '1'] and result['financial_activation'] is False
try: verify({**manifest, 'revoked_operators': ['1']}, approvals)
except ValueError: pass
else: raise AssertionError('revocation was accepted')
print('governance acceptance passed')
