#!/usr/bin/env python3
"""Lists the add-on props in a mods folder for the in-game "Installed Props" page.

    py -I installed_props.py --mods <runner>/mods

import_prop.py does this after every import; run it yourself after copying a prop
in or deleting one by hand. It writes <runner>/scripts/lib/installed_props_list.luau,
which scripts/examples/installed_props.luau (copied to <runner>/scripts) shows in
the menu: scripts cannot look into folders.

A prop is a .zdr under mods/stream/**/addon/ whose archetype is in one of the
.ztyp files there. Numbered pieces of another prop (box_cone_0 .. box_cone_9
beside box) are left out unless --pieces is given.
"""
import argparse
import os
import pathlib
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import map_types  # noqa: E402
import rsc8  # noqa: E402
from rhash import joaat  # noqa: E402

LIST = pathlib.PurePath('scripts/lib/installed_props_list.luau')
NAME = re.compile(r'[a-z0-9_@.+-]{1,64}')
PIECE = re.compile(r'(.+)_[a-z]+_\d+')
HEAD = '''-- Written by scripts/stream-prop/installed_props.py: do not edit, it is replaced.
-- Name, then width, depth and height in metres.
return {
'''


def sizes(path):
    """{name hash: (width, depth, height)} of the archetypes in an uncompressed .ztyp."""
    data = path.read_bytes()
    if data[:4] != struct.pack('<I', rsc8.MAGIC):
        raise ValueError('not a loose RSC8 file')
    m = map_types.Meta(data[rsc8.HEADER_SIZE:])
    name, lo, hi = (m.field('CBaseArchetypeDef', f) for f in ('name', 'bbMin', 'bbMax'))
    found = {}
    for p in map_types._archetypes(m)[1]:
        at = m.where(p)
        a, b = (struct.unpack_from('<3f', m.s, at + f) for f in (lo, hi))
        found[m.u32(at + name)] = tuple(max(0.0, y - x) for x, y in zip(a, b))
    return found


def scan(mods, pieces=False):
    """([(name, size)] sorted by name, notes)."""
    files = [p for p in (pathlib.Path(mods) / 'stream').rglob('*')
             if p.is_file() and 'addon' in (part.lower() for part in p.relative_to(mods).parts[:-1])]
    known, notes = {}, []
    for p in sorted(files):
        if p.suffix.lower() == '.ztyp':
            try:
                known.update(sizes(p))
            except (OSError, ValueError, KeyError, struct.error, SystemExit) as e:
                notes.append(f'{p.name} cannot be read, its props are left out ({e})')
    names = {p.stem.lower() for p in files if p.suffix.lower() == '.zdr'}
    props = {n: known[joaat(n)] for n in names if joaat(n) in known and NAME.fullmatch(n)}
    if not pieces:
        props = {n: s for n, s in props.items() if not ((m := PIECE.fullmatch(n)) and m[1] in props)}
    return sorted(props.items()), notes


def write(mods, pieces=False):
    """Writes the list beside `mods`; returns (its path, how many props, notes)."""
    props, notes = scan(mods, pieces)
    path = pathlib.Path(mods).resolve().parent / LIST
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = ''.join('    {{ "{}", {:.2f}, {:.2f}, {:.2f} }},\n'.format(n, *s) for n, s in props)
    tmp = path.with_suffix('.tmp')
    try:
        tmp.write_text(HEAD + rows + '}\n', encoding='utf-8', newline='\n')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path, len(props), notes


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--mods', required=True, help='the mods folder: <runner>/mods')
    ap.add_argument('--pieces', action='store_true', help='list the numbered pieces of other props too')
    a = ap.parse_args(argv)
    if not (pathlib.Path(a.mods) / 'stream').is_dir():
        raise SystemExit(f'{a.mods} has no stream folder')
    path, count, notes = write(a.mods, a.pieces)
    print(f'{count} prop(s) listed in {path}')
    for n in notes:
        print(f'  note: {n}')


if __name__ == '__main__':
    main()
