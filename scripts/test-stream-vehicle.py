#!/usr/bin/env python3
"""Unit tests for scripts/stream-vehicle (synthetic metadata, no game files)."""

from __future__ import annotations

import contextlib
import io
import pathlib
import struct
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "stream-vehicle"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "stream-prop"))

import clone_vehicle  # noqa: E402
import vehicle_meta as vm  # noqa: E402
from rhash import joaat, mm3_64  # noqa: E402

OTHER = 0x12345678  # a record type with nothing special


def resource(blocks: list[tuple[int, bytes]]) -> bytes:
    """A typed-metadata resource: header, block table, blocks. Block 1 is the root."""
    table = 80
    at = (table + 16 * len(blocks) + 15) & ~15
    head, body = bytearray(table), b""
    struct.pack_into("<I", head, 32, 1)
    struct.pack_into("<Q", head, 56, 0x50000000 + table)
    struct.pack_into("<H", head, 76, len(blocks))
    rows = b""
    for kind, data in blocks:
        rows += struct.pack("<IIQ", kind, len(data), 0x50000000 + at + len(body))
        body += data + bytes(-len(data) % 16)
    return bytes(head) + rows.ljust(at - table, b"\0") + body


def vehicle_info(name: str, *, tied: bool = False) -> bytes:
    definition = bytearray(1152)
    struct.pack_into("<Q", definition, 8, 5)  # the name, in block 5
    struct.pack_into("<Q", definition, 16, mm3_64(name))
    struct.pack_into("<I", definition, 112, 0xAAAA0001)  # link to the first record
    struct.pack_into("<I", definition, 172, joaat(name))
    struct.pack_into("<I", definition, 340, 0xAAAA0002)  # a label that happens to equal a key
    for i, part in enumerate(vm.INFO_FILES):
        struct.pack_into("<I", definition, 600 + 4 * i, joaat(f"{name}/{part}"))
    records = b""
    for key, link in ((0xAAAA0001, 0xAAAA0002), (joaat(name) if tied else 0xAAAA0002, 7)):
        records += struct.pack("<QIIII", 0, key, 0, link, 0)
    refs = struct.pack("<3Q", 3, 4, 24 << 20 | 4)
    root = bytes(44) + struct.pack("<IQ", 3, 2)
    return resource([(1, root), (7, refs), (vm.DEFINITION, bytes(definition)), (OTHER, records), (0x10, name.encode() + b"\0")])


def psin(blocks: list[tuple[int, bytes]]) -> bytes:
    out = bytearray(b"PSIN" + bytes(4))
    for kind, data in blocks:
        out += struct.pack("<II", kind, len(data)) + b"\xaa" * 8
    out += b"p" * (-len(out) % 16)
    for _, data in blocks:
        out += data + b"p" * (-len(data) % 16)
    struct.pack_into(">I", out, 4, len(out))
    out += b"LSCHschema--" + b"CHKS" + bytes(16)
    struct.pack_into(">II", out, len(out) - 12, len(out), 0)
    struct.pack_into(">I", out, len(out) - 8, vm.checksum(out))
    return bytes(out)


def catalog(*models: str) -> bytes:
    refs, heads, bodies, lods, hashes = b"", b"", b"", b"", b""
    for i, model in enumerate(models):
        refs += struct.pack("<2Q", 56 * i << 20 | 3, 176 * i << 20 | 4)
        heads += struct.pack("<QQ", 0, mm3_64(model)).ljust(56, b"\1")
        bodies += struct.pack("<QQQQ", 0, mm3_64(model), 0, 24 * i << 20 | 5).ljust(176, b"\2")
        lods += struct.pack("<QIIQ", 0, 3, 3, 24 * i << 20 | 6)
        hashes += struct.pack("<3Q", *(mm3_64(model + s) for s in vm.FRAGMENTS))
    root = bytes(40) + struct.pack("<IIQ", 2 * len(models), 2 * len(models), 2)
    return psin([(vm.CATALOG_ROOT, root), (vm.REFS, refs), (vm.CATALOG_MODEL, heads), (vm.CATALOG_BODY, bodies),
                 (vm.CATALOG_LODS, lods), (vm.HASHES, hashes)])


def manifest(*names: str) -> bytes:
    rows = b"".join(n.encode().ljust(15, b"\0") + bytes([0x80 | len(n)]) for n in names)
    return psin([(vm.MANIFEST_ROOT, bytes(0x80) + struct.pack("<IIQ", len(names), len(names), 2)), (vm.MANIFEST_NAMES, rows)])


def fragment(name: str) -> bytes:
    """Two pointers to names; the first name follows data that reads as letters."""
    out = bytearray(0x40) + b"abcdefghijklmnop"
    for at, text in ((0, name), (8, f"{name}.#ft")):
        struct.pack_into("<Q", out, at, 0x50000000 + len(out))
        out += text.encode() + b"\0"
        out += bytes(-len(out) % 16)
    return bytes(out)


def pointed(data: bytes, at: int) -> bytes:
    start = struct.unpack_from("<Q", data, at)[0] - 0x50000000
    return data[start : data.index(b"\0", start)]


class InfoTests(unittest.TestCase):
    def test_copy_has_its_own_identity(self) -> None:
        source = vehicle_info("truck")
        for name in ("lift", "a_longer_name_than_truck"):
            with self.subTest(name=name):
                out = vm.clone_info(source, "truck", name)
                info = vm.Info(out)
                self.assertEqual(list(vm.definitions(info)), [name])
                at = vm.definitions(info)[name]
                keys = [vm.u32(out, p + 8) for kind, p in info.records() if kind == OTHER]
                self.assertEqual(len(set(keys)), 2)
                self.assertFalse(set(keys) & {0xAAAA0001, 0xAAAA0002})
                self.assertEqual(vm.u32(out, at + 112), keys[0])
                first = next(p for kind, p in info.records() if kind == OTHER)
                self.assertEqual(vm.u32(out, first + 16), keys[1])
                self.assertEqual(vm.u64(out, at + 16), mm3_64(name))
                self.assertEqual(vm.u32(out, at + 172), joaat("truck"))
                self.assertEqual(vm.u32(out, at + 340), 0xAAAA0002)
                self.assertEqual([vm.u32(out, at + 600 + 4 * i) for i in range(3)], [joaat(f"{name}_{p}") for p in vm.INFO_FILES])

    def test_keys_of_the_game_are_not_reused(self) -> None:
        source = vehicle_info("truck")
        info = vm.Info(vm.clone_info(source, "truck", "lift"))
        first = vm.u32(info.data, next(p for kind, p in info.records() if kind == OTHER) + 8)
        info = vm.Info(vm.clone_info(source, "truck", "lift", (struct.pack("<I", first),)))
        self.assertNotIn(first, [vm.u32(info.data, p + 8) for kind, p in info.records() if kind == OTHER])

    def test_unusable_donors_are_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "handling entry"):
            vm.clone_info(vehicle_info("truck", tied=True), "truck", "lift")
        with self.assertRaisesRegex(ValueError, "not the vehicle info"):
            vm.clone_info(vehicle_info("truck"), "coupe", "lift")
        with self.assertRaises(ValueError):
            vm.Info(b"\0" * 40)

    def test_fragment_names(self) -> None:
        for name in ("lift", "a_longer_name_than_truck"):
            out = vm.clone_fragment(fragment("truck_hi"), "truck", name, "_hi")
            self.assertEqual(pointed(out, 0), f"{name}_hi".encode())
            self.assertEqual(pointed(out, 8), f"{name}_hi.#ft".encode())
        with self.assertRaisesRegex(ValueError, "not in the fragment"):
            vm.clone_fragment(fragment("coupe"), "truck", "lift", "")


class PsinTests(unittest.TestCase):
    def test_round_trip_and_damage(self) -> None:
        data = catalog("truck", "coupe")
        self.assertEqual(vm.Psin(data).bytes(), data)
        with self.assertRaises(ValueError):
            vm.Psin(data[:60] + b"\xff" + data[61:])

    def test_catalog(self) -> None:
        data = vm.add_to_catalog(vm.add_to_catalog(catalog("truck", "coupe"), "coupe", "lift"), "truck", "crane")
        for model in ("truck", "coupe", "lift", "crane"):
            self.assertTrue(vm.in_catalog(data, model))
        self.assertIn(struct.pack("<3Q", *(mm3_64(n) for n in ("lift_hi", "lift_mid", "lift"))), data)
        self.assertEqual(vm.Psin(data).tail[:12], b"LSCHschema--")
        for donor, name in (("bus", "lift2"), ("truck", "lift")):
            with self.assertRaises(ValueError):
                vm.add_to_catalog(data, donor, name)

    def test_manifest(self) -> None:
        stock = manifest("one_vinfo")
        self.assertEqual(vm.add_to_manifest(stock, ["vv_00000001", "vv_00000002"]), manifest("one_vinfo", "vv_00000001", "vv_00000002"))
        with self.assertRaises(ValueError):
            vm.add_to_manifest(stock, ["a_name_of_16_xyz"])


class FakeGame:
    def __init__(self, *_args: object) -> None:
        pass

    def meta(self, name: str) -> bytes:
        if name in ("lights_and_vehicleinfo", "truck/vehicleinfo"):
            return vehicle_info("truck")
        return struct.pack("<2Q", 1, mm3_64("truck"))

    def manifest(self) -> bytes:
        return manifest("one_vinfo")

    def catalog(self, category: str) -> bytes:
        return catalog("truck")

    def fragments(self, donor: str) -> tuple[str, dict]:
        rows = {s: fragment(donor + s) for s in vm.FRAGMENTS}
        return "vehicles_test", {s: (data + b"gpu", len(data)) for s, data in rows.items()}


class NameTests(unittest.TestCase):
    def test_the_manifest_file_is_found_by_its_hash(self) -> None:
        self.assertEqual(joaat(clone_vehicle.MANIFEST_FILE), 0x86623016)


class CommandTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mods = pathlib.Path(tmp.name) / "mods"
        self.addCleanup(setattr, clone_vehicle, "Game", clone_vehicle.Game)
        clone_vehicle.Game = FakeGame

    def run_tool(self, *args: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            clone_vehicle.main([*args, "--mods", str(self.mods)])
        return out.getvalue()

    def files(self, folder: str) -> set[str]:
        return {p.name for p in (self.mods / "stream" / folder).iterdir()}

    def test_add_two_then_remove(self) -> None:
        game = ("--game", "g", "--extractor", "x")
        self.assertIn(f'0x{mm3_64("lift"):016X}', self.run_tool("add", "Truck", "lift", *game))
        self.run_tool("add", "truck", "crane", *game)
        self.assertEqual(self.files("addon"), {*clone_vehicle.vehicle_files("lift"), *clone_vehicle.vehicle_files("crane")})
        lists = {"vehicle_manifest_zenxm7u.zmt", "vehicles_test.zmt"}
        self.assertEqual(self.files("override"), lists)
        listed = (self.mods / "stream/override/vehicle_manifest_zenxm7u.zmt").read_bytes()
        self.assertEqual(listed, manifest("one_vinfo", clone_vehicle.info_file("lift"), clone_vehicle.info_file("crane")))
        self.assertIn("crane", self.run_tool("list"))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_tool("remove", "lift")  # the lists must be made again for the other one
        self.run_tool("remove", "lift", *game)
        self.assertEqual(self.files("addon"), set(clone_vehicle.vehicle_files("crane")))
        parts = (self.mods / "stream/override/vehicles_test.zmt").read_bytes()
        self.assertEqual((vm.in_catalog(parts, "lift"), vm.in_catalog(parts, "crane")), (False, True))
        self.run_tool("remove", "crane")
        self.assertEqual((self.files("addon"), self.files("override")), (set(), set()))

    def test_refusals_leave_nothing(self) -> None:
        game = ("--game", "g", "--extractor", "x")
        for donor, name in (("bus", "lift"), ("truck", "truck"), ("truck", "../lift"), ("truck", "Lift")):
            with self.subTest(donor=donor, name=name), self.assertRaises(SystemExit):
                self.run_tool("add", donor, name, *game)
        self.assertFalse(self.mods.exists())

    def test_files_of_others_are_kept(self) -> None:
        for path in ("addon/lift.zft", "override/vehicle_manifest_zenxm7u.zmt", "override/vehicles_test.zmt"):
            with self.subTest(path=path):
                other = self.mods / "stream" / path
                other.parent.mkdir(parents=True, exist_ok=True)
                other.write_bytes(b"other")
                with self.assertRaisesRegex(SystemExit, "not made by this tool"):
                    self.run_tool("add", "truck", "lift", "--game", "g", "--extractor", "x")
                self.assertEqual(other.read_bytes(), b"other")
                other.unlink()


if __name__ == "__main__":
    unittest.main()
