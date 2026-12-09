"""Restricted reference parser and fixed-difficulty header proof verifier. Not consensus software."""
from dataclasses import dataclass
from hashlib import sha256
from struct import unpack, pack

MAX_MONEY = 21_000_000 * 100_000_000

def require(condition, message):
    if not condition:
        raise ValueError(message)

def h256(b):
    return sha256(sha256(b).digest()).digest()

def compact(n):
    require(0 <= n <= 0xffffffffffffffff, 'compact range')
    if n < 253: return bytes([n])
    if n <= 0xffff: return b'\xfd' + pack('<H', n)
    if n <= 0xffffffff: return b'\xfe' + pack('<I', n)
    return b'\xff' + pack('<Q', n)

class Reader:
    def __init__(self, b): self.b, self.pos = b, 0
    def take(self, n):
        require(0 <= n <= len(self.b)-self.pos, 'truncated transaction')
        v = self.b[self.pos:self.pos+n]; self.pos += n; return v
    def var(self):
        f = self.take(1)[0]
        if f < 253: return f
        n = int.from_bytes(self.take({253:2,254:4,255:8}[f]), 'little')
        require(n >= {253:253,254:65536,255:4294967296}[f], 'noncanonical compact size')
        return n
    def blob(self): return self.take(self.var())

@dataclass(frozen=True)
class Tx:
    txid: bytes  # internal byte order, reverse for display
    inputs: tuple
    outputs: tuple
    coinbase: bool

def parse_tx(raw):
    require(10 <= len(raw) <= 4_000_000, 'transaction size')
    r = Reader(raw); version = r.take(4); segwit = raw[4:6] == b'\x00\x01'
    if segwit: r.take(2)
    start = r.pos; ni = r.var(); require(0 < ni <= 100_000, 'input count')
    ins = []
    for _ in range(ni):
        prev = r.take(32); idx = int.from_bytes(r.take(4), 'little'); r.blob(); r.take(4); ins.append((prev, idx))
    no = r.var(); require(0 < no <= 100_000, 'output count'); outs = []
    for _ in range(no):
        val = int.from_bytes(r.take(8), 'little'); script = r.blob(); require(val <= MAX_MONEY, 'output value'); outs.append((val, script))
    require(sum(v for v, _ in outs) <= MAX_MONEY, 'transaction value')
    base = raw[start:r.pos]
    if segwit:
        witness = False
        for _ in ins:
            count = r.var(); require(count <= 100_000, 'witness count'); witness |= count > 0
            for _ in range(count): r.blob()
        require(witness, 'superfluous witness')
    lock = r.take(4); require(r.pos == len(raw), 'trailing bytes')
    coinbase = ins == [(bytes(32), 0xffffffff)]
    require(coinbase or all(x != (bytes(32), 0xffffffff) for x in ins), 'null prevout')
    require(len(set(ins)) == len(ins), 'duplicate input')
    return Tx(h256(version + base + lock), tuple(ins), tuple(outs), coinbase)

def target(bits):
    exponent, mantissa = bits >> 24, bits & 0x007fffff
    require(mantissa > 0 and not bits & 0x00800000, 'invalid compact target')
    t = mantissa << (8*(exponent-3)) if exponent >= 3 else mantissa >> (8*(3-exponent))
    require(0 < t < 2**256, 'target overflow'); return t

def verify_header(raw, bits):
    require(len(raw) == 80, 'header length')
    require(unpack('<I', raw[72:76])[0] == bits, 'unexpected fixed difficulty')
    digest = h256(raw); require(int.from_bytes(digest,'little') <= target(bits), 'invalid PoW'); return digest

class FixedRelay:
    """One anchored linear fixed-difficulty branch; explicit trusted branch selection.
    No retargets, cumulative-work fork choice, MTP or full-block validation.
    Only for deterministic experiments; never use for production/mainnet custody.
    """
    def __init__(self, anchor, bits, expected_hash):
        require(verify_header(anchor, bits) == expected_hash, 'wrong anchor'); self.bits = bits; self.headers = [anchor]
    def append(self, raw):
        verify_header(raw, self.bits); require(raw[4:36] == h256(self.headers[-1]), 'wrong previous block'); self.headers.append(raw)
    def verify(self, txid, height, index, total, siblings, confirmations):
        require(0 <= height < len(self.headers), 'unknown block')
        require(len(self.headers)-height >= confirmations, 'insufficient confirmations')
        root = merkle_root_from_proof(txid,index,total,siblings)
        require(root == self.headers[height][36:68], 'invalid Merkle proof')

def merkle_root_from_proof(leaf, index, total, siblings):
    require(len(leaf)==32 and 0 <= index < total <= 4_000_000, 'invalid proof position')
    node = leaf; pos = 0
    while total > 1:
        require(pos < len(siblings) and len(siblings[pos]) == 32, 'invalid proof length')
        other = siblings[pos]; pos += 1
        if index % 2 == 0 and index+1 == total:
            require(other == node, 'invalid odd duplicate')
        else:
            require(other != node, 'ambiguous duplicate branch')
        node = h256(other+node if index%2 else node+other)
        index //= 2; total = (total+1)//2
    require(pos == len(siblings), 'extra proof nodes'); return node

def merkle_branch(leaves, index):
    require(0 <= index < len(leaves), 'index'); nodes=list(leaves); path=[]
    while len(nodes)>1:
        if len(nodes)%2: nodes.append(nodes[-1])
        path.append(nodes[index^1]); nodes=[h256(nodes[i]+nodes[i+1]) for i in range(0,len(nodes),2)]; index//=2
    return nodes[0], path
