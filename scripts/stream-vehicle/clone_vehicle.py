#!/usr/bin/env python3
"""Adds a new vehicle to GTA VI 1.0.2.1: a copy of a stock one under its own name.

    py -I clone_vehicle.py add forklift my_lift --game <GTA VI folder> --extractor vicerpf.exe --mods <runner>/mods
    py -I clone_vehicle.py list --mods <runner>/mods
    py -I clone_vehicle.py remove my_lift --game <GTA VI folder> --extractor vicerpf.exe --mods <runner>/mods

The stock vehicle stays as it is. The copy has its own model files, so it can be
changed without touching the original; it drives with the donor's handling.

The needed files are read from your own game with vicerpf, and nothing in the
game folder is written. In <mods>/stream the tool writes the vehicle's files to
addon/, and to override/ the start-up manifest and the parts catalogues, which
it makes again from the stock ones for all added vehicles each time.
Close the game first: it reads all of this at start-up only.
"""
import argparse
import json
import os
import pathlib
import re
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'stream-prop'))
sys.path.insert(0, HERE)
import rsc8  # noqa: E402
import vehicle_meta as vm  # noqa: E402
from rhash import joaat, mm3_64  # noqa: E402

META = 'packs.rpf/323df7ea46ec4c21.rpf'
MANIFEST_HASH = 0xFBDBCF412C1E487F
# The manifest's own name is unknown. The game finds it by its 32-bit hash, 86623016, which this name shares.
MANIFEST_FILE = 'vehicle_manifest_zenxm7u'
ZFT_FLAGS, ZMT_FLAGS = (6, 2), (0, 3)
INDEX = 'vise_vehicles.json'


class Game:
    """The stock files, read with vicerpf from the user's own copy."""

    def __init__(self, folder, extractor):
        self.folder, self.extractor = os.path.abspath(folder), os.path.abspath(extractor)
        for name in ('packs.rpf', 'levels.rpf'):
            if not os.path.isfile(os.path.join(self.folder, name)):
                raise SystemExit(f'{name} not found in {folder}')
        if not os.path.isfile(self.extractor):
            raise SystemExit(f'{extractor} not found')

    def _run(self, *args):
        try:
            done = subprocess.run([self.extractor, *args], cwd=self.folder, capture_output=True, check=False)
        except OSError as e:
            raise SystemExit(f'could not start {self.extractor}: {e}') from None
        return done.stdout if done.returncode == 0 else None

    def cat(self, path):
        data = self._run('cat', path)
        if not data:
            raise SystemExit(f'could not read {path} from the game')
        return data

    def meta(self, name):
        return self.cat(f'{META}/{mm3_64(name):016x}.zmt')

    def manifest(self):
        return self.cat(f'{META}/{MANIFEST_HASH:016x}.zmt')

    @staticmethod
    def archive(category):
        return f'levels.rpf/{mm3_64("levels/americas/vehicles/" + category):016x}.rpf'

    def catalog(self, category):
        return self.cat(f'{self.archive(category)}/{mm3_64(category):016x}.zmt')

    def fragments(self, donor):
        """(vehicle archive, {suffix: (data, system size)})"""
        want = {f'{mm3_64(donor + s):016x}': s for s in vm.FRAGMENTS}
        names = sorted({m.decode() for m in re.findall(rb'vehicles_[a-z_\-]+', self.manifest())})
        for category in names:
            listing = self._run('ls', '--json', self.archive(category))
            rows = [json.loads(line) for line in (listing or b'').splitlines()]
            hits = {want[r['hash']]: r for r in rows if r.get('type') == 'zft' and r['hash'] in want}
            if len(hits) == 3:
                return category, {s: (self.cat(r['path']), r['virtual']) for s, r in hits.items()}
        raise SystemExit(f'the three fragments of {donor} are not in one vehicle archive: choose another donor')


def info_file(name):
    return f'vv_{joaat(name):08x}'


def vehicle_files(name):
    return [f'{name}{s}.zft' for s in vm.FRAGMENTS] + [f'{name}_{p}.zmt' for p in vm.INFO_FILES] + [f'{info_file(name)}.zmt']


def build_vehicle(game, donor, name):
    """(vehicle archive of the donor, {file name: contents})"""
    master, common = game.meta('lights_and_vehicleinfo'), game.meta('common_vehicle')
    stock = vm.definitions(vm.Info(master))
    if donor not in stock:
        raise SystemExit(f'{donor} is not a vehicle of the game')
    if name in stock:
        raise SystemExit(f'{name} is a vehicle of the game: choose another name')
    category, fragments = game.fragments(donor)
    out = {}
    for suffix, (data, size) in fragments.items():
        system = vm.clone_fragment(data[:size], donor, name, suffix)
        out[f'{name}{suffix}.zft'] = rsc8.resource(system, data[size:], *ZFT_FLAGS)
    source = game.meta(f'{donor}/vehicleinfo')
    for part in vm.INFO_FILES:
        if struct.pack('<I', joaat(f'{donor}/{part}')) in source:
            out[f'{name}_{part}.zmt'] = rsc8.resource(vm.clone_part(game.meta(f'{donor}/{part}'), donor, name), b'', *ZMT_FLAGS)
    out[f'{info_file(name)}.zmt'] = rsc8.resource(vm.clone_info(source, donor, name, (master, common)), b'', *ZMT_FLAGS)
    return category, out


def build_lists(game, vehicles):
    """The manifest and catalogues that hold all added vehicles."""
    if not vehicles:
        return {}
    out = {f'{MANIFEST_FILE}.zmt': vm.add_to_manifest(game.manifest(), [info_file(v['name']) for v in vehicles])}
    for category in sorted({v['archive'] for v in vehicles}):
        data = game.catalog(category)
        for v in vehicles:
            if v['archive'] == category:
                data = vm.add_to_catalog(data, v['donor'], v['name'])
        out[f'{category}.zmt'] = data
    return out


# ---- the mods folder ----------------------------------------------------------

def read_index(mods):
    path = pathlib.Path(mods) / INDEX
    if not path.is_file():
        return []
    try:
        rows = json.loads(path.read_text(encoding='utf-8'))['vehicles']
        if all(re.fullmatch(r'[a-z0-9_\-]{1,60}', v[k]) for v in rows for k in ('name', 'donor', 'archive')):
            return rows
    except (ValueError, KeyError, TypeError):
        pass
    raise SystemExit(f'{path} is damaged: nothing was changed')


def commit(files, delete):
    """Writes {path: bytes} beside their places, then moves all in and deletes the rest."""
    made = []
    try:
        for path, data in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix='.vehicle-', suffix='.tmp', dir=path.parent)
            made.append((pathlib.Path(tmp), path))
            with os.fdopen(fd, 'wb') as f:
                f.write(data)
        for tmp, path in made:
            os.replace(tmp, path)
        for path in delete:
            path.unlink(missing_ok=True)
    except OSError as e:
        raise SystemExit(f'could not write the vehicle: {e} (is the game running?)') from None
    finally:
        for tmp, _ in made:
            tmp.unlink(missing_ok=True)


def save(game, mods, before, after, files, gone=()):
    stream = pathlib.Path(mods) / 'stream'
    lists = build_lists(game, after)
    # The vehicle comes first in and last out, so that an interrupted run
    # never leaves a manifest that names a missing file.
    out = {stream / 'addon' / n: d for n, d in files.items()}
    out.update({stream / 'override' / n: d for n, d in lists.items()})
    out[pathlib.Path(mods) / INDEX] = (json.dumps({'vehicles': after}, indent=2) + '\n').encode()
    old = {f'{MANIFEST_FILE}.zmt'} | {f"{v['archive']}.zmt" for v in before}
    delete = [stream / 'override' / n for n in sorted(old - set(lists)) if before]
    delete += [stream / 'addon' / n for v in gone for n in vehicle_files(v['name'])]
    commit(out, delete)
    return [str(p) for p in out if p.name != INDEX]


def add(a):
    if not re.fullmatch(r'[a-z][a-z0-9_]{1,39}', a.name):
        raise SystemExit('the new name takes 2 to 40 of a-z, 0-9 and _, and starts with a letter')
    donor, before = a.donor.lower(), read_index(a.mods)
    if any(v['name'] == a.name for v in before):
        raise SystemExit(f'{a.name} is already installed: remove it first')
    stream = pathlib.Path(a.mods) / 'stream'
    taken = [n for n in vehicle_files(a.name) if (stream / 'addon' / n).exists()]
    if not before and (stream / 'override' / f'{MANIFEST_FILE}.zmt').exists():
        taken.append(f'override/{MANIFEST_FILE}.zmt')
    if taken:
        raise SystemExit(f'{taken[0]} in {stream} was not made by this tool: move it away first')
    game = Game(a.game, a.extractor)
    try:
        category, files = build_vehicle(game, donor, a.name)
        after = [*before, {'name': a.name, 'donor': donor, 'archive': category}]
        if category not in {v['archive'] for v in before} and (stream / 'override' / f'{category}.zmt').exists():
            raise SystemExit(f'override/{category}.zmt in {stream} was not made by this tool: move it away first')
        written = save(game, a.mods, before, after, files)
    except ValueError as e:
        raise SystemExit(f'{donor} cannot be copied: {e}') from None
    for path in written:
        print(f'  wrote {path}')
    print(f'Restart the game, then spawn "{a.name}" (0x{mm3_64(a.name):016X}) from the menu or a script.')


def remove(a):
    before = read_index(a.mods)
    gone = [v for v in before if v['name'] == a.name]
    if not gone:
        raise SystemExit(f'{a.name} is not installed by this tool')
    after = [v for v in before if v not in gone]
    try:
        save(Game(a.game, a.extractor) if after else None, a.mods, before, after, {}, gone)
    except ValueError as e:
        raise SystemExit(f'could not rebuild the vehicle lists: {e}') from None
    print(f'removed {a.name}; {len(after)} added vehicle(s) left')


def show(a):
    for v in read_index(a.mods):
        print(f"{v['name']}  (copy of {v['donor']}, 0x{mm3_64(v['name']):016X})")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='command', required=True)
    for command, run, text in (('add', add, 'add a copy of a stock vehicle'), ('remove', remove, 'take an added vehicle out'),
                               ('list', show, 'show the added vehicles')):
        p = sub.add_parser(command, help=text)
        p.set_defaults(run=run)
        if command == 'add':
            p.add_argument('donor', help='the stock vehicle to copy, for example forklift')
        if command != 'list':
            p.add_argument('name', help='the name of the added vehicle: a-z, 0-9 and _')
            p.add_argument('--game', required=command == 'add', help='the GTA VI folder (read, never written)')
            p.add_argument('--extractor', required=command == 'add', help='the vicerpf program')
        p.add_argument('--mods', required=True, help='the mods folder: <runner>/mods')
    a = ap.parse_args(argv)
    if a.command == 'remove' and len(read_index(a.mods)) > 1 and not (a.game and a.extractor):
        ap.error('--game and --extractor are needed while other added vehicles stay')
    a.run(a)


if __name__ == '__main__':
    main()
