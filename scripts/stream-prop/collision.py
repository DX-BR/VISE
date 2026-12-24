"""The collision inside a GTA VI 1.0.2.1 drawable: one box in place of the donor's.

A prop whose archetype names itself as its physics dictionary carries its
collision in its own drawable: the pointer at 0xC8 leads to a composite bound.

Composite bound (type 6)                    Any bound
  0x70 pointers to the children               0x10 type byte (3 is a box)
  0x78 current, 0x80 last child matrices      0x14 radius of the sphere around 0x40
  0x88 two u64 per child: what it is,         0x18 name of the child in the composite's table
       what it meets                          0x20 box max, 0x2C margin
  0x90 table from child names to indices      0x30 box min, 0x3C reference count
  0x98 room for children, 0x9A their count    0x40 middle, 0x4C material
  0xA0 tree of the children's boxes           0x50 centre of mass
                                              0x60 inertia for a mass of 1, 0x6C volume
Tree of boxes: 0x00 min, 0x10 max, 0x20 middle, 0x30 steps per metre, 0x40 metres
per step, 0x50 pointer to the nodes, 0x58 their count; a node is six i16 (min and
max in steps from the middle), an index and a leaf flag.

The default donor has two boxes, one that stops shots and one that stops people,
vehicles and objects, and fourteen small shapes for its details. set_box() gives
both boxes the model's size. The details stay in the lists, so that the table and
the tree keep their form, but meet nothing.
"""
import math
import struct

import rsc8

BASE = 0x50000000
BOUND_POINTER = 0xC8
BOX, COMPOSITE = 3, 6
SHOTS, SOLID = 0x2, 0x3C  # what the donor's two boxes are
MARGIN = 0.04  # at most, in metres
THINNEST = 0.01  # half of the thinnest side a box gets


def _box(s, at, half, middle):
    """The shape shared by a box and the composite around it: extents `half` about `middle`."""
    a, b, c = half
    struct.pack_into('<f', s, at + 0x14, math.hypot(a, b, c))
    struct.pack_into('<3f', s, at + 0x20, *(m + h for m, h in zip(middle, half)))
    struct.pack_into('<3f', s, at + 0x30, *(m - h for m, h in zip(middle, half)))
    struct.pack_into('<3f', s, at + 0x40, *middle)
    struct.pack_into('<3f', s, at + 0x50, *middle)
    struct.pack_into('<4f', s, at + 0x60, (b * b + c * c) / 3, (a * a + c * c) / 3, (a * a + b * b) / 3, 8 * a * b * c)


def set_box(resource: bytes, lo, hi, solid: bool = True) -> bytes:
    """`resource` (a loose .zdr made from the default donor) with a box from `lo` to `hi`;
    not `solid`: the box meets nothing."""
    s = bytearray(resource)

    def at(offset):
        """Where the pointer at `offset` leads."""
        p = struct.unpack_from('<Q', s, offset)[0]
        if not BASE <= p < BASE + len(s) - rsc8.HEADER_SIZE:
            raise ValueError('a pointer leads out of the file')
        return p - BASE + rsc8.HEADER_SIZE

    try:
        root = at(rsc8.HEADER_SIZE + BOUND_POINTER)
        count = struct.unpack_from('<H', s, root + 0x9A)[0]
        if s[root + 0x10] != COMPOSITE or not count:
            raise ValueError('its bound is not a composite')
        children = at(root + 0x70)
        children = [at(children + 8 * i) for i in range(count)]
        flags, tree = at(root + 0x88), at(root + 0xA0)
        kinds = [struct.unpack_from('<Q', s, flags + 16 * i)[0] for i in range(count)]
        boxes = [i for i in range(count) if s[children[i] + 0x10] == BOX and kinds[i] in (SHOTS, SOLID)]
        if sorted(kinds[i] for i in boxes) != [SHOTS, SOLID]:
            raise ValueError('it lacks the two boxes for shots and for solid things')
        nodes, node_count = at(tree + 0x50), struct.unpack_from('<I', s, tree + 0x58)[0]
        if node_count != 2 * count - 1:
            raise ValueError('its tree does not fit its children')
        matrices = {at(root + 0x78), at(root + 0x80)}

        half = [max((b - a) / 2, THINNEST) for a, b in zip(lo, hi)]
        middle = [(a + b) / 2 for a, b in zip(lo, hi)]
        _box(s, root, half, middle)
        for i in range(count):
            for m in matrices:
                if i in boxes:
                    struct.pack_into('<12f', s, m + 64 * i, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0)
                struct.pack_into('<3f', s, m + 64 * i + 0x30, *middle)
            if i in boxes:
                _box(s, children[i], half, (0.0, 0.0, 0.0))
                struct.pack_into('<f', s, children[i] + 0x2C, min(min(half) / 4, MARGIN))
            if i not in boxes or not solid:
                struct.pack_into('<2Q', s, flags + 16 * i, 0, 0)

        # Every node covers the whole box: with one shape there is nothing to sort out.
        struct.pack_into('<3f', s, tree, *(m - h for m, h in zip(middle, half)))
        struct.pack_into('<3f', s, tree + 0x10, *(m + h for m, h in zip(middle, half)))
        struct.pack_into('<3f', s, tree + 0x20, *middle)
        struct.pack_into('<3f', s, tree + 0x30, *(32767 / h for h in half))
        struct.pack_into('<3f', s, tree + 0x40, *(h / 32767 for h in half))
        for n in range(node_count):
            struct.pack_into('<6h', s, nodes + 16 * n, *(-32767,) * 3, *(32767,) * 3)
    except (struct.error, IndexError, ValueError) as e:
        raise SystemExit(f'the donor\'s collision is not the expected one: {e}') from None
    return bytes(s)
