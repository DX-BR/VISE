"""Reads a glTF 2.0 model (.glb, .gltf) as game-ready meshes, one per material.

Used by import_prop.py. Node transforms are applied and the axes turned from
glTF's (+y up, +z front) to the game's (+z up, +y front). Units are metres in
both. Only the standard library is needed; images stay as their encoded bytes.
What a static prop cannot show is left out and named in Model.notes.
"""
import base64
import binascii
import json
import math
import os
import struct
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mesh import Mesh, _cross, _dot, _sub  # noqa: E402

COMPONENTS = {5120: ('b', 1, 127), 5121: ('B', 1, 255), 5122: ('h', 2, 32767), 5123: ('H', 2, 65535),
              5125: ('I', 4, None), 5126: ('f', 4, None)}
WIDTHS = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4}
# Required extensions that this reader handles, or that change only the shading.
HARMLESS = {'KHR_texture_transform', 'KHR_mesh_quantization', 'EXT_texture_webp', 'KHR_materials_unlit',
            'KHR_materials_specular', 'KHR_materials_ior', 'KHR_materials_clearcoat', 'KHR_materials_sheen',
            'KHR_materials_transmission', 'KHR_materials_volume', 'KHR_materials_emissive_strength',
            'KHR_materials_iridescence', 'KHR_materials_anisotropy', 'KHR_lights_punctual'}
IDENTITY = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
MAX_DEPTH = 256


class Material:
    def __init__(self, name, colour=(1.0, 1.0, 1.0), image=None):
        self.name = name
        self.colour = colour  # linear RGB, multiplied with the image
        self.image = image  # encoded PNG, JPEG or WebP bytes, or None
        self.mesh = Mesh()


class Model:
    def __init__(self, materials, notes):
        self.materials = materials  # the ones with triangles, in file order
        self.notes = notes


def _matmul(a, b):
    """a * b for column-major 4x4 matrices."""
    return tuple(sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4))


def _node_matrix(node):
    if 'matrix' in node:
        m = node['matrix']
        if len(m) != 16:
            raise SystemExit('a node matrix does not have 16 numbers')
        return tuple(float(x) for x in m)
    tx, ty, tz = node.get('translation', (0, 0, 0))
    x, y, z, w = node.get('rotation', (0, 0, 0, 1))
    sx, sy, sz = node.get('scale', (1, 1, 1))
    return ((1 - 2 * (y * y + z * z)) * sx, 2 * (x * y + z * w) * sx, 2 * (x * z - y * w) * sx, 0,
            2 * (x * y - z * w) * sy, (1 - 2 * (x * x + z * z)) * sy, 2 * (y * z + x * w) * sy, 0,
            2 * (x * z + y * w) * sz, 2 * (y * z - x * w) * sz, (1 - 2 * (x * x + y * y)) * sz, 0,
            tx, ty, tz, 1)


def _to_game(v):
    """glTF (+y up, +z front, +x left) to the game's axes (+z up, +y front, +x right)."""
    return (-v[0], v[2], v[1])


class _File:
    def __init__(self, path):
        self.dir = os.path.dirname(os.path.abspath(path))
        with open(path, 'rb') as f:
            data = f.read()
        self.bin = None
        if data[:4] == b'glTF':
            data = self._chunks(path, data)
        try:
            self.doc = json.loads(data.decode('utf-8-sig'))
        except ValueError as e:
            raise SystemExit(f'{path}: not a glTF 2.0 file ({e})') from None
        if not isinstance(self.doc, dict) or str(self.doc.get('asset', {}).get('version', '')).split('.')[0] != '2':
            raise SystemExit(f'{path}: only glTF 2.0 is supported')
        self.buffers = {}

    def _chunks(self, path, data):
        if len(data) < 20:
            raise SystemExit(f'{path}: the GLB file is cut short')
        version, length = struct.unpack_from('<II', data, 4)
        if version != 2:
            raise SystemExit(f'{path}: only glTF 2.0 is supported (this GLB is version {version})')
        if length > len(data):
            raise SystemExit(f'{path}: the GLB file is cut short ({len(data)} of {length} bytes)')
        at, text = 12, None
        while at + 8 <= length:
            size, kind = struct.unpack_from('<II', data, at)
            if at + 8 + size > length:
                raise SystemExit(f'{path}: a GLB chunk runs past the end of the file')
            chunk = data[at + 8:at + 8 + size]
            if kind == 0x4E4F534A and text is None:
                text = chunk
            elif kind == 0x004E4942 and self.bin is None:
                self.bin = chunk
            at += 8 + size
        if text is None:
            raise SystemExit(f'{path}: the GLB file has no JSON chunk')
        return text

    def uri(self, uri):
        if uri.startswith('data:'):
            head, _, body = uri.partition(',')
            try:
                return base64.b64decode(body, validate=True) if head.endswith(';base64') else urllib.parse.unquote_to_bytes(body)
            except binascii.Error as e:
                raise SystemExit(f'an embedded file is not valid base64 ({e})') from None
        rel = urllib.parse.unquote(uri)
        path = os.path.realpath(os.path.join(self.dir, rel))
        if '://' in uri or os.path.isabs(rel) or not path.startswith(os.path.join(os.path.realpath(self.dir), '')):
            raise SystemExit(f'the model refers to {uri}: only files beside it are read')
        try:
            with open(path, 'rb') as f:
                return f.read()
        except OSError:
            raise SystemExit(f'the model needs {rel}, which is not beside it') from None

    def buffer(self, i):
        if i not in self.buffers:
            b = self.doc['buffers'][i]
            data = self.uri(b['uri']) if 'uri' in b else self.bin if i == 0 else None
            if data is None or len(data) < b['byteLength']:
                raise SystemExit(f'buffer {i} is missing or cut short')
            self.buffers[i] = data
        return self.buffers[i]

    def view(self, i):
        v = self.doc['bufferViews'][i]
        if 'EXT_meshopt_compression' in v.get('extensions', {}):
            raise SystemExit('the model uses meshopt compression: export it again without compression')
        data, at, size = self.buffer(v['buffer']), v.get('byteOffset', 0), v['byteLength']
        if at < 0 or size < 0 or at + size > len(data):
            raise SystemExit(f'buffer view {i} runs past its buffer')
        return data[at:at + size], v.get('byteStride')

    def _unpack(self, view, offset, count, kind, width):
        char, size, _ = COMPONENTS[kind]
        data, stride = self.view(view)
        stride = stride or size * width
        if count and (offset < 0 or stride < size * width or offset + stride * (count - 1) + size * width > len(data)):
            raise SystemExit('an accessor runs past its buffer view')
        s = struct.Struct(f'<{width}{char}')
        return [s.unpack_from(data, offset + k * stride) for k in range(count)]

    def accessor(self, i, want):
        a = self.doc['accessors'][i]
        kind, count = a['componentType'], a['count']
        if a['type'] != want or kind not in COMPONENTS:
            raise SystemExit(f'accessor {i} is {a["type"]}, expected {want}')
        width = WIDTHS[want]
        out = (self._unpack(a['bufferView'], a.get('byteOffset', 0), count, kind, width)
               if 'bufferView' in a else [(0,) * width] * count)
        if 'sparse' in a:
            s = a['sparse']
            at = self._unpack(s['indices']['bufferView'], s['indices'].get('byteOffset', 0), s['count'],
                              s['indices']['componentType'], 1)
            new = self._unpack(s['values']['bufferView'], s['values'].get('byteOffset', 0), s['count'], kind, width)
            for (k,), v in zip(at, new):
                if k >= count:
                    raise SystemExit(f'accessor {i} replaces element {k} of {count}')
                out[k] = v
        top = COMPONENTS[kind][2]
        if a.get('normalized') and top:
            out = [tuple(max(c / top, -1.0) for c in v) for v in out]
        if kind == 5126 and not all(math.isfinite(c) for v in out for c in v):
            raise SystemExit(f'accessor {i} holds numbers that are not finite')
        return out


def _uv_of(info):
    """(texture coordinate set, function on a coordinate) of a texture reference."""
    t = info.get('extensions', {}).get('KHR_texture_transform')
    if not t:
        return info.get('texCoord', 0), lambda uv: uv
    (ox, oy), (sx, sy), r = t.get('offset', (0, 0)), t.get('scale', (1, 1)), t.get('rotation', 0)
    c, s = math.cos(r), math.sin(r)
    return (t.get('texCoord', info.get('texCoord', 0)),
            lambda uv: (c * uv[0] * sx + s * uv[1] * sy + ox, -s * uv[0] * sx + c * uv[1] * sy + oy))


def _triangles(ids, mode):
    if mode == 4:
        return [(ids[k], ids[k + 1], ids[k + 2]) for k in range(0, len(ids) - 2, 3)]
    if mode == 5:
        return [(ids[k], ids[k + 1 + k % 2], ids[k + 2 - k % 2]) for k in range(len(ids) - 2)]
    return [(ids[0], ids[k], ids[k + 1]) for k in range(1, len(ids) - 1)]


class _Reader:
    def __init__(self, path):
        self.f = _File(path)
        self.doc = self.f.doc
        self.notes = []
        self.materials = {}

    def note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    def material(self, i):
        if i in self.materials:
            return self.materials[i]
        if i is None:
            made = Material('(no material)'), None, 0, lambda uv: uv
        else:
            m = self.doc['materials'][i]
            name = m.get('name') or f'material {i}'
            pbr = m.get('pbrMetallicRoughness', {})
            if 'KHR_materials_pbrSpecularGlossiness' in m.get('extensions', {}) and not pbr:
                self.note(f'{name}: the old specular-glossiness colours are not read, it is drawn white')
            info = pbr.get('baseColorTexture')
            image, tex_set, turn = None, 0, lambda uv: uv
            if info is not None:
                tex_set, turn = _uv_of(info)
                image = self.image(info['index'], name)
            made = Material(name, tuple(pbr.get('baseColorFactor', (1, 1, 1, 1))[:3]), image), info, tex_set, turn
            if m.get('alphaMode', 'OPAQUE') != 'OPAQUE':
                self.note(f'{name}: transparency is not supported, it is drawn solid')
            if m.get('doubleSided'):
                self.note(f'{name}: marked double-sided, but only the front of each face is drawn (--double-sided draws both)')
            if 'normalTexture' in m or 'metallicRoughnessTexture' in pbr or 'emissiveTexture' in m:
                self.note(f'{name}: only the base colour is imported (no normal, roughness, metal or glow maps)')
        self.materials[i] = made
        return made

    def image(self, texture, name):
        t = self.doc['textures'][texture]
        src = t.get('source', t.get('extensions', {}).get('EXT_texture_webp', {}).get('source'))
        if src is None:
            raise SystemExit(f'{name}: its texture is in a format that is not supported (such as KTX2): use PNG or JPEG')
        img = self.doc['images'][src]
        return self.f.view(img['bufferView'])[0] if 'bufferView' in img else self.f.uri(img['uri'])

    def primitive(self, p, world):
        mode = p.get('mode', 4)
        if mode not in (4, 5, 6):
            self.note('points and lines are left out')
            return
        if 'KHR_draco_mesh_compression' in p.get('extensions', {}):
            raise SystemExit('the model uses Draco compression: export it again without compression')
        att = p['attributes']
        if 'POSITION' not in att:
            return
        if 'targets' in p:
            self.note('shape keys are left out: the model is imported in its base shape')
        if 'COLOR_0' in att:
            self.note('vertex colours are left out: bake them into the texture to keep them')
        material, info, tex_set, turn = self.material(p.get('material'))
        pos = self.f.accessor(att['POSITION'], 'VEC3')
        n = len(pos)
        nrm = self.f.accessor(att['NORMAL'], 'VEC3') if 'NORMAL' in att else None
        uv = None
        if info is not None:
            if f'TEXCOORD_{tex_set}' not in att:
                raise SystemExit(f'{material.name}: has a texture but the mesh has no texture coordinates for it')
            uv = [turn(c) for c in self.f.accessor(att[f'TEXCOORD_{tex_set}'], 'VEC2')]
        if (nrm is not None and len(nrm) != n) or (uv is not None and len(uv) != n):
            raise SystemExit('a mesh has a different number of positions, normals and texture coordinates')
        ids = [i for i, in self.f.accessor(p['indices'], 'SCALAR')] if 'indices' in p else list(range(n))
        if ids and max(ids) >= n:
            raise SystemExit(f'a face refers to vertex {max(ids)} of {n}')
        w = world
        col = (w[0:3], w[4:7], w[8:11])
        # normals turn with the cofactors of the 3x3 part, which hold for uneven and mirrored scales
        cof = (_cross(col[1], col[2]), _cross(col[2], col[0]), _cross(col[0], col[1]))
        det = _dot(col[0], cof[0])
        flip = -1 if det < 0 else 1
        pos = [_to_game([col[0][k] * x + col[1][k] * y + col[2][k] * z + w[12 + k] for k in range(3)]) for x, y, z in pos]
        if nrm is not None:
            nrm = [_to_game([flip * (cof[0][k] * x + cof[1][k] * y + cof[2][k] * z) for k in range(3)]) for x, y, z in nrm]
        mesh, seen = material.mesh, {}
        for a, b, c in _triangles(ids, mode):
            if det < 0:
                b, c = c, b
            face = _cross(_sub(pos[b], pos[a]), _sub(pos[c], pos[a]))
            if _dot(face, face) == 0:
                continue  # no area: draws nothing
            out = []
            for v in (a, b, c):
                here = uv[v] if uv is not None else (0.5, 0.5)
                if nrm is None or _dot(nrm[v], nrm[v]) == 0:
                    out.append(mesh.vert(pos[v], face, here))
                    continue
                if v not in seen:
                    seen[v] = mesh.vert(pos[v], nrm[v], here)
                out.append(seen[v])
            mesh.tris.append(tuple(out))

    def node(self, i, parent, depth, seen):
        if depth > MAX_DEPTH or i in seen:
            raise SystemExit('the node tree of the model loops or is too deep')
        seen.add(i)
        node = self.doc['nodes'][i]
        world = _matmul(parent, _node_matrix(node))
        if 'mesh' in node:
            if 'skin' in node:
                self.note('the skeleton is left out: the model is imported in its rest pose')
            for p in self.doc['meshes'][node['mesh']]['primitives']:
                self.primitive(p, world)
        for child in node.get('children', ()):
            self.node(child, world, depth + 1, seen)


def read(path):
    """The default scene of a .glb or .gltf file as a Model."""
    r = _Reader(path)
    doc = r.doc
    unknown = sorted(set(doc.get('extensionsRequired', ())) - HARMLESS)
    if unknown:
        raise SystemExit(f'{path}: needs {", ".join(unknown)}, which is not supported: export it again without that')
    if doc.get('animations'):
        r.note('animations are left out: the prop does not move by itself')
    try:
        nodes = doc.get('nodes', [])
        if doc.get('scenes'):
            roots = doc['scenes'][doc.get('scene', 0)].get('nodes', [])
        else:
            children = {c for n in nodes for c in n.get('children', ())}
            roots = [i for i in range(len(nodes)) if i not in children]
        seen = set()
        for i in roots:
            r.node(i, IDENTITY, 0, seen)
    except (KeyError, IndexError, TypeError, ValueError, struct.error) as e:
        raise SystemExit(f'{path}: the file is damaged ({type(e).__name__}: {e})') from None
    materials = [m for m, *_ in r.materials.values() if m.mesh.tris]
    if not materials:
        raise SystemExit(f'{path}: there are no triangles to import')
    return Model(materials, r.notes)
