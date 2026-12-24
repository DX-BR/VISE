# Custom vehicles

`scripts/stream-vehicle/clone_vehicle.py` adds a new vehicle to GTA VI `1.0.2.1`: a copy of a stock one (the *donor*) under its own name. The donor stays in the game unchanged. The copy has its own model files and spawns by name, from the menu or a script.

It needs Python 3.9 or newer, the `vise-vfs` plugin, and `vicerpf` to read your own copy of the game. The tool never writes to the game folder, and VISE ships no game files. Do not share the files it makes: they contain the donor's model.

For a vehicle made from a GLB, see [Vehicle Forge add-ons](vehicle-addons.md).

## Add a vehicle

1. Close the game. It reads the vehicle lists at start-up only.
2. Run:

   ```text
   py -I scripts/stream-vehicle/clone_vehicle.py add forklift my_lift --game "D:\Games\GTA VI" --extractor C:\tools\vicerpf.exe --mods C:\runner\mods
   ```

3. Start the game and spawn `my_lift`.

The name takes 2 to 40 characters of `a-z`, `0-9` and `_`. It can be longer than the donor's name. Repeat the command to add more vehicles.

## List and remove

```text
py -I scripts/stream-vehicle/clone_vehicle.py list --mods C:\runner\mods
py -I scripts/stream-vehicle/clone_vehicle.py remove my_lift --game "D:\Games\GTA VI" --extractor C:\tools\vicerpf.exe --mods C:\runner\mods
```

Close the game before removing. `--game` and `--extractor` can be left out for the last added vehicle. Do not keep an added vehicle as your own in a save: what the game does with a saved vehicle that no longer exists is not known.

## What it writes

| File in `mods/` | Contents |
| :-- | :-- |
| `stream/addon/<name>.zft`, `_mid.zft`, `_hi.zft` | the model, with the new name inside |
| `stream/addon/<name>_vehicleinfostr.zmt`, `_handlinginfo.zmt`, `_hullinfo.zmt` | the donor's info files for the new model (a donor can lack one) |
| `stream/addon/vv_<hash>.zmt` | the vehicle's definition and its linked records, each with a new key |
| `stream/override/vehicle_manifest_zenxm7u.zmt` | the stock list of vehicle info files plus the added ones |
| `stream/override/vehicles_<class>.zmt` | the stock parts catalogue of the donor's archive plus the added models |
| `vise_vehicles.json` | what this tool installed |

The two override files are made again from the stock ones on every run. The tool stops when one of them, or a file with the new vehicle's name, came from somewhere else.

A vehicle that is missing from the manifest is an unknown model. One that is missing from the parts catalogue, or that names a handling entry the game does not have, crashes the game when it spawns.

## Limits

- The copy drives with the donor's handling entry. A change to that entry changes both.
- `elegy`, `animus` and `lowline` cannot be donors: they have a record that is tied to their handling entry. The other 324 stock vehicles pass the tool's offline checks. A copy of `forklift` was driven in the game; the others were not tried one by one.
- How many vehicles can be added is not known.
- The new model looks like the donor until you replace its `.zft` files.
