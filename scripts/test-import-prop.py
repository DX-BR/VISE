#!/usr/bin/env python3
"""Unit tests for scripts/stream-prop/import_prop.py and gltf.py (synthetic models and pools, no game files)."""

from __future__ import annotations

import base64
import contextlib
import importlib.util
import io
import json
import pathlib
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "stream-prop"))

import collision  # noqa: E402
import gltf  # noqa: E402
import import_prop  # noqa: E402
import installed_props  # noqa: E402
import map_types  # noqa: E402
import rsc8  # noqa: E402
from mesh import Mesh, _cross, _dot, _sub  # noqa: E402

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

_spec = importlib.util.spec_from_file_location("stream_prop_tests", REPO_ROOT / "scripts" / "test-stream-prop.py")
stream_prop_tests = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stream_prop_tests)

# one triangle in glTF axes facing +z (the front), counter-clockwise
TRI = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]


class Builder:
    """A small glTF document with its binary buffer."""

    def __init__(self):
        self.bin = bytearray()
        self.doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
                    "meshes": [{"primitives": []}], "accessors": [], "bufferViews": [], "materials": [],
                    "textures": [], "images": []}

    def view(self, data, **extra):
        self.bin += bytes(-len(self.bin) % 4)
        self.doc["bufferViews"].append({"buffer": 0, "byteOffset": len(self.bin), "byteLength": len(data), **extra})
        self.bin += data
        return len(self.doc["bufferViews"]) - 1

    def accessor(self, rows, kind="f", **extra):
        rows = [r if isinstance(r, tuple) else (r,) for r in rows]
        code = {"f": 5126, "H": 5123, "I": 5125, "B": 5121}[kind]
        data = b"".join(struct.pack(f"<{len(r)}{kind}", *r) for r in rows)
        shape = {1: "SCALAR", 2: "VEC2", 3: "VEC3"}[len(rows[0])]
        self.doc["accessors"].append({"bufferView": self.view(data), "componentType": code, "count": len(rows),
                                      "type": shape, **extra})
        return len(self.doc["accessors"]) - 1

    def prim(self, pos=TRI, nrm=None, uv=None, ids=None, **extra):
        att = {"POSITION": self.accessor(pos)}
        if nrm:
            att["NORMAL"] = self.accessor(nrm)
        if uv:
            att["TEXCOORD_0"] = self.accessor(uv)
        p = {"attributes": att, **extra}
        if ids:
            p["indices"] = self.accessor(ids, "H")
        self.doc["meshes"][0]["primitives"].append(p)
        return p

    def material(self, name, colour=None, image=None, **extra):
        pbr = {}
        if colour:
            pbr["baseColorFactor"] = list(colour) + [1]
        if image is not None:
            self.doc["images"].append({"bufferView": self.view(image), "mimeType": "image/png"})
            self.doc["textures"].append({"source": len(self.doc["images"]) - 1})
            pbr["baseColorTexture"] = {"index": len(self.doc["textures"]) - 1}
        self.doc["materials"].append({"name": name, "pbrMetallicRoughness": pbr, **extra})
        return len(self.doc["materials"]) - 1

    def glb(self):
        doc = {k: v for k, v in self.doc.items() if v != []}
        body = bytes(self.bin) + bytes(-len(self.bin) % 4)
        doc["buffers"] = [{"byteLength": len(body)}]
        text = json.dumps(doc).encode()
        text += b" " * (-len(text) % 4)
        return (b"glTF" + struct.pack("<II", 2, 28 + len(text) + len(body)) + struct.pack("<II", len(text), 0x4E4F534A)
                + text + struct.pack("<II", len(body), 0x004E4942) + body)


class Case(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = pathlib.Path(d.name)

    def save(self, builder, name="m.glb"):
        path = self.dir / name
        path.write_bytes(builder if isinstance(builder, bytes) else builder.glb())
        return str(path)

    def read(self, builder):
        return gltf.read(self.save(builder))

    def fails(self, text, call, *args):
        with self.assertRaises(SystemExit) as e:
            call(*args)
        self.assertIn(text, str(e.exception))


def facing(mesh, t=0):
    a, b, c = (mesh.pos[v] for v in mesh.tris[t])
    return _cross(_sub(b, a), _sub(c, a))


class GltfTests(Case):
    def test_axes_and_facing(self):
        b = Builder()
        b.prim([(1, 2, 3), (2, 2, 3), (1, 3, 3)], nrm=[(0, 0, 1)] * 3)
        m = self.read(b).materials[0].mesh
        self.assertEqual(m.pos[0], (-1.0, 3.0, 2.0))  # up is z, the front is +y
        self.assertEqual(m.nrm[0], (0.0, 1.0, 0.0))
        self.assertGreater(facing(m)[1], 0)

    def test_node_tree_and_mirrored_scale(self):
        b = Builder()
        b.prim(nrm=[(0, 0, 1)] * 3)
        b.doc["nodes"] = [{"translation": [0, 0, 5], "children": [1]}, {"mesh": 0, "scale": [-2, 1, 1]}]
        m = self.read(b).materials[0].mesh
        self.assertEqual(sorted(m.pos), [(0.0, 5.0, 0.0), (0.0, 5.0, 1.0), (2.0, 5.0, 0.0)])
        self.assertGreater(facing(m)[1], 0)  # still faces the front
        self.assertAlmostEqual(m.nrm[0][1], 1.0)

    def test_rotation(self):
        b = Builder()
        b.prim(nrm=[(0, 0, 1)] * 3)
        b.doc["nodes"] = [{"mesh": 0, "rotation": [0, 0.5 ** 0.5, 0, 0.5 ** 0.5]}]  # front turned to glTF +x
        m = self.read(b).materials[0].mesh
        for got, want in zip(m.nrm[0], (-1, 0, 0)):
            self.assertAlmostEqual(got, want)
        self.assertLess(facing(m)[0], 0)

    def test_strip_fan_and_missing_normals(self):
        square = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0)]
        for mode, pos in ((5, square), (6, [square[0], square[1], square[3], square[2]])):
            b = Builder()
            b.prim(pos, mode=mode)
            m = self.read(b).materials[0].mesh
            self.assertEqual(len(m.tris), 2)
            for t in range(2):
                self.assertGreater(facing(m, t)[1], 0)
                self.assertEqual(m.nrm[m.tris[t][0]], (0.0, 1.0, 0.0))

    def test_interleaved_sparse_and_normalized(self):
        b = Builder()
        data = b"".join(struct.pack("<3f2H", *p, 65535, 0) for p in TRI)
        v = b.view(data, byteStride=16)
        b.doc["accessors"] = [
            {"bufferView": v, "componentType": 5126, "count": 3, "type": "VEC3",
             "sparse": {"count": 1, "indices": {"bufferView": b.view(b"\1"), "componentType": 5121},
                        "values": {"bufferView": b.view(struct.pack("<3f", 9, 0, 0))}}},
            {"bufferView": v, "byteOffset": 12, "componentType": 5123, "normalized": True, "count": 3, "type": "VEC2"}]
        mat = b.material("a", image=b"x")
        b.doc["meshes"][0]["primitives"] = [{"attributes": {"POSITION": 0, "TEXCOORD_0": 1}, "material": mat}]
        m = self.read(b).materials[0].mesh
        self.assertIn((-9.0, 0.0, 0.0), m.pos)
        self.assertEqual(m.uv[0], (1.0, 0.0))

    def test_texture_transform(self):
        b = Builder()
        mat = b.material("a", image=b"x")
        ref = b.doc["materials"][mat]["pbrMetallicRoughness"]["baseColorTexture"]
        ref["extensions"] = {"KHR_texture_transform": {"offset": [0.5, 0], "scale": [2, 1]}}
        b.prim(uv=[(0.25, 0.5)] * 3, material=mat)
        self.assertEqual(self.read(b).materials[0].mesh.uv[0], (1.0, 0.5))

    def test_gltf_with_embedded_and_neighbour_files(self):
        b = Builder()
        b.prim()
        doc = {k: v for k, v in b.doc.items() if v != []}
        raw = bytes(b.bin)
        for uri in ("data:application/octet-stream;base64," + base64.b64encode(raw).decode(), "my%20mesh.bin"):
            (self.dir / "my mesh.bin").write_bytes(raw)
            doc["buffers"] = [{"byteLength": len(raw), "uri": uri}]
            self.assertEqual(len(gltf.read(self.save(json.dumps(doc).encode(), "m.gltf")).materials[0].mesh.tris), 1)
        for uri in ("../x.bin", "/etc/passwd", "https://example.com/x.bin"):
            doc["buffers"] = [{"byteLength": len(raw), "uri": uri}]
            self.fails("only files beside it", gltf.read, self.save(json.dumps(doc).encode(), "m.gltf"))

    def test_what_is_left_out_is_named(self):
        b = Builder()
        mat = b.material("glass", (1, 1, 1), alphaMode="BLEND", doubleSided=True)
        p = b.prim(material=mat)
        p["attributes"]["COLOR_0"] = 0
        b.doc["animations"] = [{}]
        notes = " ".join(self.read(b).notes)
        for word in ("transparency", "double-sided", "vertex colours", "animations"):
            self.assertIn(word, notes)

    def test_files_that_cannot_be_read_stop(self):
        b = Builder()
        b.prim(ids=[0, 1, 7])
        self.fails("vertex 7 of 3", self.read, b)
        b = Builder()
        b.prim(extensions={"KHR_draco_mesh_compression": {}})
        self.fails("Draco", self.read, b)
        b = Builder()
        b.prim()
        b.doc["extensionsRequired"] = ["EXT_new"]
        self.fails("EXT_new", self.read, b)
        b = Builder()
        b.prim()
        self.fails("cut short", gltf.read, self.save(b.glb()[:-20]))
        b.doc["nodes"] = [{"children": [0]}]
        self.fails("loops", self.read, b)
        b = Builder()
        b.prim(material=4)
        self.fails("damaged", self.read, b)
        b = Builder()
        b.prim([(0, 0, 0)] * 3)
        self.fails("no triangles", self.read, b)
        self.fails("not a glTF", gltf.read, self.save(b"hello"))


class ModelTests(unittest.TestCase):
    def mesh(self):
        m = Mesh()
        for p in ((1, 1, 1), (3, 1, 1), (1, 5, 7)):
            m.vert(p, (0, 0, 1), (0, 0))
        m.tris.append((0, 1, 2))
        return m

    def test_scale_and_origin(self):
        self.assertEqual(import_prop.fit(self.mesh(), 2, "keep").bounds(), ((2, 2, 2), (6, 10, 14)))
        self.assertEqual(import_prop.fit(self.mesh(), 1, "base").bounds(), ((-1, -2, 0), (1, 2, 6)))
        self.assertEqual(import_prop.fit(self.mesh(), 1, "centre").bounds(), ((-1, -2, -3), (1, 2, 3)))

    def test_both_sides(self):
        m = import_prop.both_sides(self.mesh())
        self.assertEqual(len(m.tris), 2)
        self.assertLess(_dot(facing(m, 0), facing(m, 1)), 0)
        self.assertEqual(m.nrm[3], (0, 0, -1))

    def test_too_many_vertices(self):
        m = self.mesh()
        m.pos = m.pos * 22000
        with self.assertRaisesRegex(SystemExit, "66000 vertices"):
            import_prop.drawable(b"", (0, 0), m)

    def test_bounds_go_to_the_named_archetype_only(self):
        fields = [("name", 120, 74), ("bbMin", 64, 50), ("bbMax", 76, 50), ("bsCentre", 88, 50), ("bsRadius", 100, 33)]
        donor = stream_prop_tests.synthetic_map_types(["prop_a", "prop_b"])
        real = map_types.Meta.field
        extra = {n: off for n, off, _ in fields}
        with patch.object(map_types.Meta, "field", lambda s, st, f: extra[f] if f in extra else real(s, st, f)):
            out = map_types.set_bounds(donor, "prop_b", (1, 2, 3), (4, 5, 6), (7, 8, 9), 10)
            m = map_types.Meta(out)
            at = m.where(map_types._find(m, map_types._archetypes(m)[1], "prop_b"))
            with self.assertRaises(SystemExit):
                map_types.set_bounds(donor, "prop_c", (0,) * 3, (0,) * 3, (0,) * 3, 0)
        self.assertEqual(struct.unpack_from("<10f", out, at + 64), tuple(range(1, 11)))
        self.assertEqual(out[:at + 64] + out[at + 104:], donor[:at + 64] + donor[at + 104:])


def png(size, colour):
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "PNG")
    return out.getvalue()


@unittest.skipUnless(HAS_PIL, "Pillow is not installed")
class ColourTests(Case):
    def sample(self, sheet, uv):
        return sheet.getpixel((min(int(uv[0] * sheet.width), sheet.width - 1), min(int(uv[1] * sheet.height), sheet.height - 1)))

    def test_every_material_keeps_its_colour_in_the_atlas(self):
        b = Builder()
        uv = [(0.02, 0.02), (0.98, 0.02), (0.02, 0.98)]
        want = {"red": (255, 0, 0), "blue": (0, 0, 255), "green": (0, 255, 0), "white": (255, 255, 255)}
        for name in ("red", "blue"):
            b.prim(uv=uv, material=b.material(name, image=png((8, 8), want[name])))
        for name in ("green", "white"):
            b.prim(material=b.material(name, tuple(c / 255 for c in want[name])))
        model = self.read(b)
        sheet, mesh = import_prop.colours(model.materials, (256, 256), [])
        self.assertEqual(sheet.size, (256, 256))
        self.assertEqual(len(mesh.tris), 4)
        for i, name in enumerate(m.name for m in model.materials):
            for v in mesh.tris[i]:
                self.assertEqual(self.sample(sheet, mesh.uv[v]), want[name], name)

    def test_one_texture_keeps_its_coordinates(self):
        b = Builder()
        b.prim(uv=[(0, 0), (3, 0), (0, 3)], material=b.material("a", image=png((64, 32), (9, 9, 9))))
        sheet, mesh = import_prop.colours(self.read(b).materials, (256, 256), [])
        self.assertEqual(sheet.size, (256, 256))
        self.assertEqual(mesh.uv[1], (3.0, 0.0))

    def test_repeats_in_an_atlas(self):
        half = Image.new("RGB", (64, 64), (255, 0, 0))
        half.paste((0, 0, 255), (32, 0, 64, 64))
        out = io.BytesIO()
        half.save(out, "PNG")
        for far, ok in ((2, True), (9, False)):
            b = Builder()
            b.prim(uv=[(0.25, 0.5), (far - 0.75, 0.5), (0.25, 0.9)], material=b.material("a", image=out.getvalue()))
            b.prim(material=b.material("b", (1, 1, 1)))
            mats = self.read(b).materials
            if not ok:
                self.fails("repeats 9 times", import_prop.colours, mats, (256, 256), [])
                continue
            notes = []
            sheet, mesh = import_prop.colours(mats, (256, 256), notes)
            for v in mesh.tris[0]:
                self.assertEqual(self.sample(sheet, mesh.uv[v]), (255, 0, 0))
            self.assertIn("repeats 2 x 1", notes[0])

    def test_the_colour_factor_is_linear(self):
        b = Builder()
        b.prim(uv=[(0, 0)] * 3, material=b.material("a", (0.5, 1, 0), image=png((4, 4), (255, 255, 255))))
        sheet, _ = import_prop.colours(self.read(b).materials, (16, 16), [])
        self.assertEqual(sheet.getpixel((8, 8)), (188, 255, 0))

    def test_a_damaged_picture_stops(self):
        b = Builder()
        b.prim(uv=[(0, 0)] * 3, material=b.material("a", image=b"nope"))
        self.fails("cannot be read", import_prop.colours, self.read(b).materials, (16, 16), [])


def pool_file(path, records):
    """A texture pool with a directory only. `records`: {key: DXGI format}."""
    keys = sorted(records)
    head = b"RDS5" + struct.pack("<IQ", 3, 1 << 32) + bytes(24)
    data = head.ljust(256, b"\0") + b"ETPF" + struct.pack("<III", 634, len(keys), 16)
    for k in keys:  # 256 x 256, 7 mips, 2D, tile mode 4
        data += struct.pack("<4I", 255 | 255 << 14 | 6 << 28, 1 | records[k] << 3 | 1 << 21 | 4 << 23, 0, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data + struct.pack(f"<{len(keys)}Q", *keys))


class CollisionTests(Case):
    """A drawable with only what the collision needs: a composite of four children, two of them the boxes."""

    ROOT, LIST, FLAGS, MATRICES, TREE, NODES, CHILD = 0x100, 0x200, 0x240, 0x300, 0x400, 0x480, 0x600
    KINDS = (0x2, 0x3C, 0x3E, 0x1000000000)

    def donor(self, kinds=KINDS):
        s = bytearray(0xA00)
        pointer = lambda at, to: struct.pack_into("<Q", s, at, collision.BASE + to)
        pointer(0xC8, self.ROOT)
        s[self.ROOT + 0x10] = 6
        for at, to in ((0x70, self.LIST), (0x78, self.MATRICES), (0x80, self.MATRICES), (0x88, self.FLAGS), (0xA0, self.TREE)):
            pointer(self.ROOT + at, to)
        struct.pack_into("<2H", s, self.ROOT + 0x98, 4, 4)
        for i, kind in enumerate(kinds):
            pointer(self.LIST + 8 * i, self.CHILD + 0x100 * i)
            s[self.CHILD + 0x100 * i + 0x10] = 3 if i < 2 else 13
            struct.pack_into("<2Q", s, self.FLAGS + 16 * i, kind, 0x77)
            struct.pack_into("<I", s, self.CHILD + 0x100 * i + 0x4C, 0x1000437C)
        pointer(self.TREE + 0x50, self.NODES)
        struct.pack_into("<2I", s, self.TREE + 0x58, 7, 9)
        return bytes(rsc8.HEADER_SIZE) + bytes(s)

    def floats(self, data, at, count=3):
        return [round(v, 4) for v in struct.unpack_from(f"<{count}f", data, rsc8.HEADER_SIZE + at)]

    def flags(self, data):
        return [struct.unpack_from("<2Q", data, rsc8.HEADER_SIZE + self.FLAGS + 16 * i) for i in range(4)]

    def test_both_boxes_take_the_size_and_the_details_meet_nothing(self):
        out = collision.set_box(self.donor(), (-1, 0, 0), (1, 1, 4))
        self.assertEqual(len(out), len(self.donor()))
        self.assertEqual((self.floats(out, self.ROOT + 0x20), self.floats(out, self.ROOT + 0x30)), ([1, 1, 4], [-1, 0, 0]))
        for i in range(2):
            child = self.CHILD + 0x100 * i
            self.assertEqual(self.floats(out, child + 0x20, 4), [1, 0.5, 2, 0.04])
            self.assertEqual(self.floats(out, child + 0x30), [-1, -0.5, -2])
            self.assertEqual(self.floats(out, child + 0x60, 4), [1.4167, 1.6667, 0.4167, 8])
            self.assertEqual(self.floats(out, self.MATRICES + 64 * i, 15), [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0.5, 2])
            self.assertEqual(struct.unpack_from("<I", out, rsc8.HEADER_SIZE + child + 0x4C)[0], 0x1000437C)
        self.assertEqual(self.flags(out), [(0x2, 0x77), (0x3C, 0x77), (0, 0), (0, 0)])

    def test_every_node_of_the_tree_reaches_the_whole_box(self):
        out = collision.set_box(self.donor(), (-1, 0, 0), (1, 1, 4))
        middle, step = self.floats(out, self.TREE + 0x20), struct.unpack_from("<3f", out, rsc8.HEADER_SIZE + self.TREE + 0x40)
        for n in range(7):
            node = struct.unpack_from("<6h", out, rsc8.HEADER_SIZE + self.NODES + 16 * n)
            reach = [round(middle[k % 3] + node[k] * step[k % 3], 4) for k in range(6)]
            self.assertEqual(reach, [-1, 0, 0, 1, 1, 4])

    def test_flat_models_get_some_thickness(self):
        out = collision.set_box(self.donor(), (0, 0, 0), (1, 1, 0))
        self.assertEqual(self.floats(out, self.CHILD + 0x20), [0.5, 0.5, collision.THINNEST])

    def test_no_collision(self):
        out = collision.set_box(self.donor(), (0, 0, 0), (1, 1, 1), solid=False)
        self.assertEqual(self.flags(out), [(0, 0)] * 4)

    def test_another_donor_stops(self):
        self.fails("lacks the two boxes", collision.set_box, self.donor((0x2, 0x2, 0, 0)), (0,) * 3, (1,) * 3)
        self.fails("not the expected one", collision.set_box, bytes(0x400), (0,) * 3, (1,) * 3)
        self.fails("not the expected one", collision.set_box, b"short", (0,) * 3, (1,) * 3)


class InstalledPropsTests(Case):
    def setUp(self):
        super().setUp()
        self.mods = self.dir / "mods"
        self.addon = self.mods / "stream" / "pack" / "addon"
        self.addon.mkdir(parents=True)

    def prop(self, *names, typ):
        (self.addon / f"{typ}.ztyp").write_bytes(rsc8.resource(stream_prop_tests.synthetic_map_types(names), b"", 0, 0))
        for n in names:
            (self.addon / f"{n}.zdr").write_bytes(b"")

    def scan(self, **options):
        fields = map_types.Meta.field
        bounds = {"bbMin": 64, "bbMax": 80}  # not in the synthetic file: zeroes there
        with patch.object(map_types.Meta, "field", lambda m, s, f: bounds.get(f) or fields(m, s, f)):
            props, notes = installed_props.scan(self.mods, **options)
        return [n for n, _ in props], notes

    def test_props_with_an_archetype_are_listed(self):
        self.prop("box", "box_cone_0", "box_cone_1", "lamp_post_2", typ="pack")
        self.prop("chair", typ="chair")
        (self.addon / "no_archetype.zdr").write_bytes(b"")
        (self.mods / "stream" / "stock_override.zdr").write_bytes(b"")
        self.assertEqual(self.scan(), (["box", "chair", "lamp_post_2"], []))
        self.assertEqual(self.scan(pieces=True)[0], ["box", "box_cone_0", "box_cone_1", "chair", "lamp_post_2"])

    def test_a_damaged_archetype_file_is_named(self):
        self.prop("chair", typ="chair")
        (self.addon / "bad.ztyp").write_bytes(b"bad")
        names, notes = self.scan()
        self.assertEqual(names, ["chair"])
        self.assertIn("bad.ztyp", notes[0])

    def test_the_list_file(self):
        with patch.object(installed_props, "scan", lambda *a: ([("chair", (0.5, 1, 1.256))], [])):
            path, count, _ = installed_props.write(self.mods)
        self.assertEqual((path, count), (self.dir.resolve() / "scripts/lib/installed_props_list.luau", 1))
        self.assertIn('return {\n    { "chair", 0.50, 1.00, 1.26 },\n}\n', path.read_text())
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])


@unittest.skipUnless(HAS_PIL, "Pillow is not installed")
class CommandTests(Case):
    """The whole command, with the donor's drawable and archetype writers stubbed."""

    def setUp(self):
        super().setUp()
        self.game, self.donor, self.mods = self.dir / "game", self.dir / "donor", self.dir / "mods"
        pool_file(self.game / import_prop.POOL_1, {0xE4311782DAE8CAB1: 72, 0x4F0E7BD68C5AD561: 71, 0xFFF0 << 48: 71})
        pool_file(self.game / import_prop.POOL_2, {0xFB9893DAE764618E: 71, 0xFFF0 << 48: 71})
        (self.donor / "deep").mkdir(parents=True)
        (self.donor / "deep" / "Prop_Am_Camera_Action_01a.#dr").write_bytes(bytes(0x5DA0 + 0x11D70))
        typ = stream_prop_tests.synthetic_map_types([import_prop.DEFAULT_MODEL, "prop_stock"])
        (self.donor / "am_electronics.#typ").write_bytes(typ.ljust(0xB0000, b"\0"))
        b = Builder()
        b.prim(material=b.material("a", (1, 0, 0)))
        self.model = self.save(b)
        self.slots = None

        def slots(data, mapping):
            self.slots = mapping
            return data

        for target, name, new in ((import_prop, "drawable", lambda *a: b"drawable"),
                                  (import_prop.zdr_slots, "patch_slots", slots),
                                  (import_prop.collision, "set_box", self.box),
                                  (import_prop.map_types, "set_bounds", self.bounds)):
            p = patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)

    def bounds(self, system, model, lo, hi, centre, radius):
        self.got = (model, lo, hi, centre)
        return system

    def box(self, data, lo, hi, solid):
        self.got_box = (lo, hi, solid)
        return data

    def run_it(self, *extra, name="my_prop"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            import_prop.main([self.model, "--name", name, "--game", str(self.game), "--donor", str(self.donor),
                              "--mods", str(self.mods), *extra])
        return out.getvalue()

    def files(self):
        return sorted(p.relative_to(self.mods).as_posix() for p in self.mods.rglob("*") if p.is_file()) if self.mods.exists() else []

    def test_everything_is_written_and_linked(self):
        for _ in range(2):  # importing again replaces the files
            text = self.run_it("--scale", "2")
            self.assertEqual(self.files(), ["stream/addon/my_prop.zdr", "stream/addon/my_prop.ztyp", "textures/my_prop.dgtex",
                                            "textures/vise_import_gloss.dgtex", "textures/vise_import_relief.dgtex"])
        self.assertIn("my_prop", text)
        self.assertEqual(self.got, ("my_prop", (-2, 0, 0), (0, 0, 2), [-1, 0, 1]))
        self.assertEqual(self.got_box, ((-2, 0, 0), (0, 0, 2), True))
        self.run_it("--no-collision")
        self.assertFalse(self.got_box[2])
        self.assertFalse((self.dir / "scripts").exists())
        (self.dir / "scripts" / "lib").mkdir(parents=True)
        with patch.object(import_prop.installed_props, "write", return_value=("list", 3, [])) as write:
            self.assertIn("listed 3 prop(s)", self.run_it())
        write.assert_called_once_with(self.mods)
        added = {import_prop.dgtex.read_dgtex(p)["key"] for p in (self.mods / "textures").iterdir()}
        self.assertEqual({key for key, _ in self.slots.values()}, added)
        self.assertEqual(len(self.slots), 3)

    def test_nothing_is_written_when_a_part_fails(self):
        self.fails("--name takes", lambda: self.run_it(name="My Prop"))
        self.fails("is a model of the game", lambda: self.run_it(name="prop_stock"))
        self.fails("above 0", lambda: self.run_it("--scale", "0"))
        with patch.object(import_prop.dgtex, "write_dgtex", side_effect=OSError("disk full")):
            self.fails("disk full", self.run_it)
        (self.game / import_prop.POOL_2).unlink()
        self.fails("not found", self.run_it)
        (self.donor / "am_electronics.#typ").write_bytes(b"short")
        self.fails("not the expected", self.run_it)
        (self.donor / "am_electronics.#typ").unlink()
        self.fails("no am_electronics", self.run_it)
        self.assertEqual(self.files(), [])


if __name__ == "__main__":
    unittest.main()
