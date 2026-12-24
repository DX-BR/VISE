#!/usr/bin/env python3
"""Turns a GLB or glTF model into a GTA VI 1.0.2.1 prop with one command.

    py -I import_prop.py chair.glb --name my_chair --game <GTA VI folder> \\
        --donor <donor folder> --mods <runner>/mods

writes everything the prop needs, and nothing if any part of it fails:

    <mods>/stream/addon/my_chair.zdr    the model        (vise-vfs)
    <mods>/stream/addon/my_chair.ztyp   its archetype, with the model's own bounds
    <mods>/textures/my_chair.dgtex      its colours      (vise-textures)
    <mods>/textures/vise_import_*.dgtex plain gloss and relief, shared by all imports

Scripts and the menu's Object Spawner then know the prop by its name. Beside a
runner's scripts folder it also refreshes the list of the Installed Props page
(installed_props.py).

--donor is a folder (searched through) with two stock files extracted from your
own game with OpenRAGE, see docs/custom-props.md: the drawable
Prop_Am_Camera_Action_01a and the archetype file am_electronics.

All materials share one texture, so a model with several gets an atlas. The
collision is one box around the model. Needs Pillow (py -m pip install pillow).
"""
import argparse
import io
import math
import os
import pathlib
import re
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'stream-texture'))
sys.path.insert(0, HERE)
import collision  # noqa: E402
import dgtex  # noqa: E402
import drawable_write  # noqa: E402
import gltf  # noqa: E402
import installed_props  # noqa: E402
import map_types  # noqa: E402
import rsc8  # noqa: E402
import ttpf  # noqa: E402
import zdr_slots  # noqa: E402
from mesh import Mesh  # noqa: E402
from rhash import mm3_64  # noqa: E402
from stream_prop import DEFAULT_DR_FLAGS, DEFAULT_MODEL, DEFAULT_TYP_FLAGS  # noqa: E402

DONOR_DR = {'prop_am_camera_action_01a', '450f449e3d93f610'}  # by name, or by hash as some extractors write it
DONOR_TYP = {'am_electronics'}
DR_EXT = {'.#dr', '.dr', '.ydr', '.zdr'}
TYP_EXT = {'.#typ', '.typ', '.ytyp', '.ztyp'}
LOD_DIST = [8.0, 16.0, 32.0, 9998.0]

POOL_1 = 'data/ttdb/props/ttdb_props_1_3.ttpf'
POOL_2 = 'data/ttdb/props/ttdb_props_2_3.ttpf'
# Stock textures whose size and format the new ones take: those of the donor's
# body shader, all 256 x 256. The game reads only the largest levels of a loose
# model's texture, so a larger one is not sharper and turns grey sooner.
COLOUR = ('DiffuseTex', POOL_1, 0xE4311782DAE8CAB1)
# Plain textures in place of the donor's own, whose camera pattern would show.
PLAIN = (('vise_import_gloss', 'SpecularTex', POOL_2, 0xFB9893DAE764618E, (0, 65, 255)),
         ('vise_import_relief', 'BumpTex', POOL_1, 0x4F0E7BD68C5AD561, (128, 128, 255)))

GUTTER = 4  # pixels around an atlas cell, so that neighbours do not bleed in
MAX_REPEAT = 8
MAX_VERTICES = 0xFFFF


# ---- the donor --------------------------------------------------------------

def find_donor(folder, stems, exts, what):
    hits = [p for p in sorted(pathlib.Path(folder).rglob('*'))
            if p.suffix.lower() in exts and p.stem.lower() in stems and p.is_file()]
    if not hits:
        raise SystemExit(f'no {what} in {folder}: extract it from your game first (docs/custom-props.md, "Get a donor")')
    return hits[0]


def read_donor(path, flags):
    """(decoded resource, its flags): the decoded resource alone, or with the header of a loose file."""
    data = path.read_bytes()
    if data[:4] == struct.pack('<I', rsc8.MAGIC):
        flags = struct.unpack_from('<2I', data, 8)
        data = data[rsc8.HEADER_SIZE:]
    size = (flags[0] & rsc8.SYSTEM_SIZE_MASK) + (flags[1] & rsc8.GRAPHICS_SIZE_MASK)
    if len(data) != size:
        raise SystemExit(f'{path} is not the expected 1.0.2.1 file: {len(data)} bytes, not {size} (or it is still compressed)')
    return data, flags


# ---- colours ----------------------------------------------------------------

def srgb(linear):
    c = min(max(linear, 0.0), 1.0)
    return c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def material_image(material):
    """The material's picture in RGB with its colour factor applied, or None for a plain colour."""
    from PIL import Image
    if material.image is None:
        return None
    try:
        img = Image.open(io.BytesIO(material.image))
        img = img.convert('RGB')
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise SystemExit(f'{material.name}: its picture cannot be read ({e})') from None
    if any(c < 0.999 for c in material.colour):
        def table(factor):
            for v in range(256):
                x = v / 255
                x = x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4
                yield round(srgb(x * factor) * 255)
        img = img.point([v for c in material.colour for v in table(c)])
    return img


def plain_colour(material):
    return tuple(round(srgb(c) * 255) for c in material.colour)


def _span(values):
    lo, hi = math.floor(min(values) + 1e-4), math.ceil(max(values) - 1e-4)
    return lo, max(1, hi - lo)


def colours(materials, size, notes):
    """One picture of `size` for all materials, and one mesh with texture coordinates in it."""
    from PIL import Image
    images = [material_image(m) for m in materials]
    mesh = Mesh()
    if len(materials) == 1 and images[0] is not None:
        return images[0].resize(size, Image.LANCZOS), mesh.extend(materials[0].mesh)
    pictures = [(m, i) for m, i in zip(materials, images) if i is not None]
    plain = [m for m, i in zip(materials, images) if i is None]
    cells = len(pictures) + bool(plain)
    across = math.ceil(math.sqrt(cells))
    down = math.ceil(cells / across)
    w, h = size[0] // across, size[1] // down
    if min(w, h) < 4 * GUTTER:
        raise SystemExit(f'{len(pictures)} textured materials do not fit one texture: join some of them first')
    if len(pictures) > 1:
        notes.append(f'{len(pictures)} textures share one {size[0]} x {size[1]} texture, about {w} x {h} for each')
    sheet = Image.new('RGB', size)
    for k, (m, img) in enumerate(pictures):
        x, y = k % across * w, k // across * h
        (u0, nu), (v0, nv) = (_span([uv[c] for uv in m.mesh.uv]) for c in (0, 1))
        if max(nu, nv) > MAX_REPEAT:
            raise SystemExit(f'{m.name}: its texture repeats {max(nu, nv)} times, at most {MAX_REPEAT} fit a model '
                             'with several materials: bake it to one texture')
        if max(nu, nv) > 1:
            notes.append(f'{m.name}: its texture repeats {nu} x {nv} times inside its share, so it loses detail')
        iw, ih = w - 2 * GUTTER, h - 2 * GUTTER
        inner = Image.new('RGB', (iw, ih))
        edges = lambda n, whole: [round(j * whole / n) for j in range(n + 1)]
        ex, ey = edges(nu, iw), edges(nv, ih)
        for i in range(nu):
            for j in range(nv):
                box = (max(1, ex[i + 1] - ex[i]), max(1, ey[j + 1] - ey[j]))
                inner.paste(img.resize(box, Image.LANCZOS), (ex[i], ey[j]))
        # the gutter carries the edge pixels outwards
        for dx, dy, part in ((0, 0, inner.crop((0, 0, 1, 1)).resize((GUTTER, GUTTER))),
                             (GUTTER + iw, 0, inner.crop((iw - 1, 0, iw, 1)).resize((GUTTER, GUTTER))),
                             (0, GUTTER + ih, inner.crop((0, ih - 1, 1, ih)).resize((GUTTER, GUTTER))),
                             (GUTTER + iw, GUTTER + ih, inner.crop((iw - 1, ih - 1, iw, ih)).resize((GUTTER, GUTTER))),
                             (GUTTER, 0, inner.crop((0, 0, iw, 1)).resize((iw, GUTTER))),
                             (GUTTER, GUTTER + ih, inner.crop((0, ih - 1, iw, ih)).resize((iw, GUTTER))),
                             (0, GUTTER, inner.crop((0, 0, 1, ih)).resize((GUTTER, ih))),
                             (GUTTER + iw, GUTTER, inner.crop((iw - 1, 0, iw, ih)).resize((GUTTER, ih))),
                             (GUTTER, GUTTER, inner)):
            sheet.paste(part, (x + dx, y + dy))
        part = Mesh().extend(m.mesh)
        part.uv = [((x + GUTTER + (u - u0) / nu * iw) / size[0], (y + GUTTER + (v - v0) / nv * ih) / size[1])
                   for u, v in m.mesh.uv]
        mesh.extend(part)
    if plain:
        k = len(pictures)
        x, y = k % across * w, k // across * h
        side = math.ceil(math.sqrt(len(plain)))
        pw, ph = w // side, h // side
        if min(pw, ph) < GUTTER:
            raise SystemExit(f'{len(plain)} plain colours do not fit one texture: join some of them first')
        for j, m in enumerate(plain):
            px, py = x + j % side * pw, y + j // side * ph
            sheet.paste(plain_colour(m), (px, py, px + pw, py + ph))
            part = Mesh().extend(m.mesh)
            part.uv = [((px + pw / 2) / size[0], (py + ph / 2) / size[1])] * len(part.pos)
            mesh.extend(part)
    return sheet, mesh


class Pools:
    """Texture pools of the game (only their directories are read)."""

    def __init__(self, game):
        self.game, self.read = pathlib.Path(game), {}

    def texture(self, name, rel, template, picture):
        """(final name, function that writes the .dgtex): `picture(size)` gives the image."""
        if rel not in self.read:
            path = self.game / rel
            if not path.is_file():
                raise SystemExit(f'{path} not found: --game is the folder with data, common.rpf and levels.rpf')
            try:
                self.read[rel] = ttpf.read_pool_directory(path)
            except (OSError, ValueError) as e:
                raise SystemExit(str(e)) from None
        pool = self.read[rel]
        if template not in pool['index_of']:
            raise SystemExit(f'{rel} has no texture {template:016X}: is this game version 1.0.2.1?')
        record = pool['records'][pool['index_of'][template]]
        info = ttpf.descriptor_fields(record)
        size, tile = (info['width'], info['height']), ttpf.tile_for_mode(info['mode'])
        png = io.BytesIO()
        picture(size).save(png, 'PNG')
        png.seek(0)
        pool_rel = rel.replace('/', '\\')
        try:
            final, key, _ = dgtex.allocate_add_name(name, pool, pool_rel)
            *_, raw, layout = ttpf.encode_png(png, info['format'], info['mips'], tile)
        except ValueError as e:
            raise SystemExit(f'{name}: {e}') from None
        pieces = ttpf.template_pieces(pool, record, len(raw)) or ttpf.level_pieces(layout)
        return final, lambda path: dgtex.write_dgtex(path, action=dgtex.ADD, key=key, record=record, align=tile,
                                                     pool_rel=pool_rel, data=raw, pieces=pieces)


# ---- the model --------------------------------------------------------------

def fit(mesh, scale, origin):
    """Scales the mesh and moves its origin: `keep`, `base` (middle of its underside) or `centre`."""
    mesh.pos = [(x * scale, y * scale, z * scale) for x, y, z in mesh.pos]
    if origin != 'keep':
        lo, hi = mesh.bounds()
        mesh.moved(-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2] if origin == 'base' else -(lo[2] + hi[2]) / 2)
    return mesh


def both_sides(mesh):
    back = Mesh()
    back.pos, back.uv = list(mesh.pos), list(mesh.uv)
    back.nrm = [(-x, -y, -z) for x, y, z in mesh.nrm]
    back.tris = [(a, c, b) for a, b, c in mesh.tris]
    return mesh.extend(back)


def drawable(donor, flags, mesh):
    if len(mesh.pos) > MAX_VERTICES:
        raise SystemExit(f'the model has {len(mesh.pos)} vertices, at most {MAX_VERTICES} fit: reduce it first '
                         '(Decimate in Blender)')
    try:
        return drawable_write.transplant(donor, flags[0], flags[1], [[(0, mesh)]], 0, LOD_DIST)
    except SystemExit as e:
        raise SystemExit(f'{e} (the model has {len(mesh.pos)} vertices and {len(mesh.tris)} triangles)') from None


def publish(files):
    """Writes [(path, function that writes to a path)]: all are made beside their places before any is moved in."""
    made = []
    try:
        for path, make in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix='.import-', suffix='.tmp', dir=path.parent)
            os.close(fd)
            made.append((pathlib.Path(tmp), path))
            make(pathlib.Path(tmp))
        for tmp, path in made:
            os.replace(tmp, path)
    except OSError as e:
        raise SystemExit(f'could not write the prop: {e} (is the game running?)') from None
    finally:
        for tmp, _ in made:
            tmp.unlink(missing_ok=True)


def run(a):
    if not re.fullmatch(r'[a-z0-9_]{1,48}', a.name):
        raise SystemExit('--name takes 1 to 48 of a-z, 0-9 and _')
    if not (a.scale > 0 and math.isfinite(a.scale)):
        raise SystemExit('--scale takes a number above 0')
    try:
        import PIL  # noqa: F401
    except ImportError:
        raise SystemExit('Pillow is needed for the textures: py -m pip install pillow') from None
    if not os.path.isfile(a.model):
        raise SystemExit(f'{a.model} not found')
    donor_dr, dr_flags = read_donor(find_donor(a.donor, DONOR_DR, DR_EXT, 'Prop_Am_Camera_Action_01a drawable'), DEFAULT_DR_FLAGS)
    donor_typ, typ_flags = read_donor(find_donor(a.donor, DONOR_TYP, TYP_EXT, 'am_electronics archetype file'), DEFAULT_TYP_FLAGS)
    stock = map_types.Meta(donor_typ)
    if map_types._find(stock, map_types._archetypes(stock)[1], a.name) is not None:
        raise SystemExit(f'{a.name} is a model of the game: choose another name')

    model = gltf.read(a.model)
    notes = [n for n in model.notes if not (a.double_sided and '--double-sided' in n)]
    pools, made = Pools(a.game), {}

    def picture(size):
        made['sheet'], made['mesh'] = colours(model.materials, size, notes)
        return made['sheet']

    slot, rel, template = COLOUR
    final, writer = pools.texture(a.name, rel, template, picture)
    slots, textures = {slot: final}, [(a.name, writer)]
    for name, slot, rel, template, colour in PLAIN:
        from PIL import Image
        slots[slot], writer = pools.texture(name, rel, template, lambda size, c=colour: Image.new('RGB', size, c))
        textures.append((name, writer))

    mesh = fit(made['mesh'], a.scale, a.origin)
    lo, hi = mesh.bounds()
    if a.double_sided:
        both_sides(mesh)
    size = [hi[k] - lo[k] for k in range(3)]
    if max(size) > 50 or max(size) < 0.02:
        notes.append('that is an unusual size for a prop: --scale 0.01 turns centimetres into metres')
    dr = drawable(donor_dr, dr_flags, mesh)
    dr = zdr_slots.patch_slots(dr, {zdr_slots.resolve_slot(s): (dgtex.mm3_64(t), dgtex.joaat(t)) for s, t in slots.items()})
    dr = collision.set_box(dr, lo, hi, solid=not a.no_collision)
    centre = [(lo[k] + hi[k]) / 2 for k in range(3)]
    radius = max(math.dist(p, centre) for p in mesh.pos)
    typ = map_types.make(donor_typ, DEFAULT_MODEL, a.name)
    typ = map_types.resource(map_types.set_bounds(typ, a.name, lo, hi, centre, radius), *typ_flags)

    mods = pathlib.Path(a.mods)
    addon = mods / 'stream' / 'addon'
    files = [(addon / f'{a.name}.zdr', lambda p: p.write_bytes(dr)), (addon / f'{a.name}.ztyp', lambda p: p.write_bytes(typ))]
    files += [(mods / 'textures' / f'{name}.dgtex', make) for name, make in textures]
    publish(files)

    print(f'{a.name}: {len(mesh.pos)} vertices, {len(mesh.tris)} triangles, {len(model.materials)} material(s), '
          f'{size[0]:.2f} x {size[1]:.2f} x {size[2]:.2f} m (wide, deep, high)')
    for path, _ in files:
        print(f'  wrote {path}')
    if (mods.resolve().parent / 'scripts' / 'lib').is_dir():
        try:
            path, count, more = installed_props.write(mods)
            print(f'  listed {count} prop(s) in {path}')
            notes += more
        except OSError as e:
            notes.append(f'the list for the Installed Props page was not updated: {e}')
    for n in notes:
        print(f'  note: {n}')
    print(f'Restart the game, then spawn "{a.name}" (0x{mm3_64(a.name):016X}) from the Object Spawner or a script.')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('model', help='the .glb or .gltf file')
    ap.add_argument('--name', required=True, help='the new model name: a-z, 0-9 and _')
    ap.add_argument('--game', required=True, help='the GTA VI folder (its texture pools are read, never written)')
    ap.add_argument('--donor', required=True, help='the folder with the two extracted donor files')
    ap.add_argument('--mods', required=True, help='the mods folder: <runner>/mods')
    ap.add_argument('--scale', type=float, default=1.0, help='multiply the size (0.01 for a model in centimetres)')
    ap.add_argument('--origin', choices=('keep', 'base', 'centre'), default='keep',
                    help='move the origin to the middle of the underside or of the model (default: keep it)')
    ap.add_argument('--double-sided', action='store_true', help='draw both sides of every face (twice the triangles)')
    ap.add_argument('--no-collision', action='store_true',
                    help='let everything pass through the prop (for one attached to a vehicle or a person)')
    run(ap.parse_args(argv))


if __name__ == '__main__':
    main()
