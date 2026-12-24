"""The GTA VI 1.0.2.1 files that make a model a vehicle, and how to give a copy of one its own identity.

A vehicle is known to the game through four things, and one that is missing
from any of them does not spawn, or crashes the game while it is built:

    vehicle info    its definition and about a hundred linked records (typed metadata)
    manifest        the list of vehicle info files the game loads at start-up (PSIN)
    parts catalogue one list per vehicle archive that names a model's fragments (PSIN)
    handling        the central physics list; a copy keeps its donor's entry
"""
import struct
from types import SimpleNamespace

from rhash import joaat, mm3_64

DEFINITION = 0xE59AA857
# Links between records are plain 32-bit keys, and every record has its own at +8. These
# fields hold other names that can equal a key: the vehicle's entry in the central handling
# list, its label and its special behaviour, and the asset name of a part.
SIZES = {DEFINITION: 1152, 0x51019114: 144, 0xFC1C7000: 240, 0xBE692119: 96}
FIXED = {(DEFINITION, 172), (DEFINITION, 176), (DEFINITION, 340), (0x51019114, 20), (0xFC1C7000, 16), (0xBE692119, 48)}
INFO_FILES = ('vehicleinfostr', 'handlinginfo', 'hullinfo')
FRAGMENTS = ('_hi', '_mid', '')

CATALOG_ROOT, CATALOG_MODEL, CATALOG_BODY, CATALOG_LODS = 0x70A06C31, 0x06B510A2, 0x35113883, 0xA73568B2
REFS, HASHES = 7, 0x4F
MANIFEST_ROOT, MANIFEST_NAMES = 0x3021E8C0, 0x44


def u32(data, at):
    return struct.unpack_from('<I', data, at)[0]


def u64(data, at):
    return struct.unpack_from('<Q', data, at)[0]


# ---- typed metadata in a resource (.zmt) -------------------------------------

class Info:
    """The blocks and records of a decoded typed-metadata resource (without the 16-byte RSC8 header)."""

    def __init__(self, data):
        self.data = data
        try:
            table, count = u64(data, 56) & 0x0FFFFFFF, struct.unpack_from('<H', data, 76)[0]
            self.table = table
            self.blocks = [(k, n, p & 0x0FFFFFFF) for k, n, p in struct.iter_unpack('<IIQ', data[table:table + 16 * count])]
            root = self.at(u32(data, 32))
            n, refs = struct.unpack_from('<IQ', data, root + 44)
            self.refs = struct.unpack_from(f'<{n}Q', data, self.at(refs))
        except (struct.error, IndexError):
            raise ValueError('not a decoded 1.0.2.1 metadata file') from None

    def at(self, ref):
        return self.blocks[(ref & 0xFFF) - 1][2] + (ref >> 20)

    def kind(self, ref):
        return self.blocks[(ref & 0xFFF) - 1][0]

    def records(self):
        for ref in self.refs:
            yield self.kind(ref), self.at(ref)

    def text(self, at):
        at = self.at(u64(self.data, at))
        return self.data[at:self.data.index(b'\0', at)].decode('ascii')


def definitions(info):
    """{model name in lower case: offset of its definition}"""
    return {info.text(at + 8).lower(): at for kind, at in info.records() if kind == DEFINITION}


def _swap64(data, old, new):
    old, new = struct.pack('<Q', old), struct.pack('<Q', new)
    out, at = bytearray(data), data.find(old)
    while at >= 0:
        if at % 4 == 0:
            out[at:at + 8] = new
        at = data.find(old, at + 1)
    return out


def _private_key(name, key, used, stock):
    for attempt in range(256):
        value = joaat(f'{name}_{key:08x}' + (f'_{attempt}' if attempt else ''))
        packed = struct.pack('<I', value)
        if value and value not in used and not any(packed in s for s in stock):
            return value
    raise ValueError(f'no free key for {name}')


def clone_info(data, donor, name, stock=()):
    """The donor's vehicle info as `name`: its own model, its own record keys, its own info files.

    The game merges the records of all vehicles into one table by key, so a copy
    with the donor's keys clashes with it. `stock` is the game's metadata that no
    new key may occur in. The handling entry stays the donor's.
    """
    info = Info(data)
    found = [at for kind, at in info.records() if kind == DEFINITION]
    if len(found) != 1 or info.text(found[0] + 8).lower() != donor:
        raise ValueError(f'not the vehicle info of {donor}')
    keys, handling = {}, u32(data, found[0] + 172)
    for kind, at in info.records():
        if kind != DEFINITION:
            key = u32(data, at + 8)
            if key in (0, handling):
                raise ValueError('it has a record tied to its handling entry: choose another donor')
            if key not in keys:
                keys[key] = _private_key(name, key, set(keys.values()), (data, *stock))
    out = _swap64(data, mm3_64(donor), mm3_64(name))
    for kind, size, start in info.blocks:
        stride = SIZES.get(kind)
        for at in range(start, start + size - size % 4, 4):
            key = u32(data, at)
            if key in keys and (stride is None or (kind, (at - start) % stride) not in FIXED):
                struct.pack_into('<I', out, at, keys[key])
    for part in INFO_FILES:
        old, new = struct.pack('<I', joaat(f'{donor}/{part}')), struct.pack('<I', joaat(f'{name}_{part}'))
        out = out.replace(old, new)
    return _rename(out, info, found[0] + 8, name)


def _rename(out, info, field, name):
    """Points the string reference at `field` to `name`; a longer one goes into a longer copy of its block."""
    ref, text = u64(info.data, field), name.encode() + b'\0'
    index, offset = (ref & 0xFFF) - 1, ref >> 20
    kind, size, start = info.blocks[index]
    old = len(info.text(field)) + 1
    if len(text) <= old:
        out[start + offset:start + offset + old] = text.ljust(old, b'\0')
        return bytes(out)
    out += bytes(-len(out) % 16)
    struct.pack_into('<IIQ', out, info.table + 16 * index, kind, size + len(text), 0x50000000 + len(out))
    struct.pack_into('<Q', out, field, size << 20 | (ref & 0xFFFFF))
    out += out[start:start + size] + text
    return bytes(out + bytes(-len(out) % 16))


def clone_part(data, donor, name):
    """An info file of the donor (strings, handling, hull) under the new model's hash."""
    return bytes(_swap64(data, mm3_64(donor), mm3_64(name)))


def clone_fragment(system, donor, name, suffix):
    """The system section of a fragment with its two names changed."""
    out, lower = bytearray(system), bytes(system).lower()
    for tail in ('', '.#ft'):
        old, new = f'{donor}{suffix}{tail}'.encode() + b'\0', f'{name}{suffix}{tail}'.encode() + b'\0'
        # A name is what a pointer leads to: the bytes before it can be any data.
        found = [(at, [p for p in _all(system, struct.pack('<Q', 0x50000000 + at)) if p % 8 == 0]) for at in _all(lower, old)]
        found = [(at, pointers) for at, pointers in found if pointers]
        if not found:
            raise ValueError(f'the name {donor}{suffix}{tail} is not in the fragment')
        for at, pointers in found:
            if len(new) <= len(old):
                out[at:at + len(old)] = new.ljust(len(old), b'\0')
                continue
            for p in pointers:
                struct.pack_into('<Q', out, p, 0x50000000 + len(out))
            out += new + bytes(-len(new) % 16)
    return bytes(out)


def _all(data, needle):
    at = data.find(needle)
    while at >= 0:
        yield at
        at = data.find(needle, at + 1)


# ---- PSIN files (manifest and catalogue) --------------------------------------

def checksum(data):
    """The one in the CHKS chunk, over the whole file with the chunk's own length and checksum as zeros."""
    tail, h = len(data) - 20, 0x3FAC7125
    for i, c in enumerate(data):
        if not tail + 8 <= i < tail + 16:
            h += c - 256 if c > 127 else c
        h = (h * 1025) & 0xFFFFFFFF
        h ^= h >> 6
    h = (h * 9) & 0xFFFFFFFF
    h ^= h >> 11
    return (h * 32769) & 0xFFFFFFFF


class Psin:
    def __init__(self, data):
        if data[:4] != b'PSIN' or data[-20:-16] != b'CHKS' or checksum(data) != struct.unpack('>I', data[-8:-4])[0]:
            raise ValueError('not a complete PSIN file')
        end, = struct.unpack_from('>I', data, 4)
        rows, at = [], 8
        while data[at + 8:at + 16] == b'\xaa' * 8:
            rows.append(struct.unpack_from('<II', data, at))
            at += 16
        start = end - sum((n + 15) & ~15 for _, n in rows)
        if not at <= start <= end <= len(data):
            raise ValueError('unexpected PSIN layout')
        self.head, self.tail = data[:start], data[end:]
        self.kinds, self.blocks, self.pads = [k for k, _ in rows], [], []
        for _, n in rows:
            stop = start + n
            start += (n + 15) & ~15
            self.blocks.append(bytearray(data[start - ((n + 15) & ~15):stop]))
            self.pads.append(data[stop:start])

    def index(self, kind):
        """The reference index (from 1) of the only block of that type."""
        if self.kinds.count(kind) != 1:
            raise ValueError(f'expected one block of type 0x{kind:X}')
        return self.kinds.index(kind) + 1

    def read(self, ref, size):
        at = ref >> 20
        row = self.blocks[(ref & 0xFFFFF) - 1][at:at + size]
        if len(row) != size:
            raise ValueError('reference past the end of a block')
        return row

    def append(self, index, row):
        block = self.blocks[index - 1]
        ref = len(block) << 20 | index
        block += row
        if len(block) > 0x100000:
            raise ValueError('a block of the file is full')
        return ref

    def bytes(self):
        out = bytearray(self.head)
        for i, (block, pad) in enumerate(zip(self.blocks, self.pads)):
            struct.pack_into('<I', out, 12 + 16 * i, len(block))
            n = -len(block) % 16
            out += block + (pad if len(pad) == n else bytes(n))
        struct.pack_into('>I', out, 4, len(out))
        out += self.tail
        struct.pack_into('>I', out, len(out) - 12, len(out))
        struct.pack_into('>I', out, len(out) - 8, checksum(out))
        return bytes(out)


def _catalog(psin):
    root = psin.blocks[psin.index(CATALOG_ROOT) - 1]
    size, count, refs = struct.unpack_from('<IIQ', root, 40)
    if size != count or refs >> 20 or psin.kinds[(refs & 0xFFFFF) - 1] != REFS:
        raise ValueError('unexpected catalogue root')
    return SimpleNamespace(root=root, count=count, refs=refs & 0xFFFFF,
                           items=struct.unpack(f'<{count}Q', psin.read(refs, 8 * count)))


def in_catalog(data, model):
    psin = Psin(data)
    c, key = _catalog(psin), struct.pack('<Q', mm3_64(model))
    kinds = [psin.kinds[(ref & 0xFFFFF) - 1] for ref in c.items if psin.read(ref, 16)[8:] == key]
    return CATALOG_MODEL in kinds and CATALOG_BODY in kinds


def add_to_catalog(data, donor, name):
    """The parts catalogue with `name` added: the donor's parts, with the new model's three fragments."""
    psin = Psin(data)
    c, old, new = _catalog(psin), mm3_64(donor), mm3_64(name)
    if len(psin.blocks[c.refs - 1]) != 8 * c.count:
        raise ValueError('unexpected catalogue list')
    rows = {}
    for ref in c.items:
        kind = psin.kinds[(ref & 0xFFFFF) - 1]
        key = u64(psin.read(ref, 16), 8)
        if key == new:
            raise ValueError(f'{name} is already in the catalogue')
        if key == old and kind in (CATALOG_MODEL, CATALOG_BODY):
            rows[kind] = ref
    if len(rows) != 2:
        raise ValueError(f'{donor} is not in the catalogue')
    model, body = psin.read(rows[CATALOG_MODEL], 56), psin.read(rows[CATALOG_BODY], 176)
    for row in (model, body):
        struct.pack_into('<Q', row, 8, new)
    lods = psin.read(u64(body, 24), 24)
    size, count, hashes = struct.unpack_from('<IIQ', lods, 8)
    if (size, count) != (3, 3) or psin.read(hashes, 24) != struct.pack('<3Q', *(mm3_64(donor + s) for s in FRAGMENTS)):
        raise ValueError(f'{donor} does not use the three usual fragments: choose another donor')
    struct.pack_into('<Q', lods, 16, psin.append(hashes & 0xFFFFF, struct.pack('<3Q', *(mm3_64(name + s) for s in FRAGMENTS))))
    struct.pack_into('<Q', body, 24, psin.append(u64(body, 24) & 0xFFFFF, lods))
    psin.append(c.refs, struct.pack('<2Q', psin.append(rows[CATALOG_MODEL] & 0xFFFFF, model),
                                    psin.append(rows[CATALOG_BODY] & 0xFFFFF, body)))
    struct.pack_into('<II', c.root, 40, c.count + 2, c.count + 2)
    return psin.bytes()


def add_to_manifest(data, files):
    """The start-up manifest with more vehicle info files (asset names of up to 15 letters)."""
    psin = Psin(data)
    root = psin.blocks[psin.index(MANIFEST_ROOT) - 1]
    size, count, refs = struct.unpack_from('<IIQ', root, 0x80)
    names = psin.index(MANIFEST_NAMES)
    if size != count or refs & 0xFFFFF != names or len(psin.blocks[names - 1]) != (refs >> 20) + 16 * count:
        raise ValueError('unexpected manifest layout')
    for name in files:
        if not 0 < len(name) <= 15:
            raise ValueError(f'{name}: a name in the manifest has up to 15 letters')
        psin.append(names, name.encode().ljust(15, b'\0') + bytes([0x80 | len(name)]))
    struct.pack_into('<II', root, 0x80, count + len(files), count + len(files))
    return psin.bytes()
