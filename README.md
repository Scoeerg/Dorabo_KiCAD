# Dorabo_KiCAD
KiCAD Library for Dorabo parts available for PCBA

## Layout

```
symbols/Dorabo_TerminalBlock.kicad_sym    symbol library (generated)
footprints/Dorabo.pretty/                 footprint library (generated)
3dmodels/Dorabo_<family>.3dshapes/        3D models, one folder per family
docs/<family>/                            vendor datasheets (PDF)
data/series.yaml                          footprint dimensions per series, from the datasheets
scripts/propose.py                        measures a series' 3D models and proposes its data entry
scripts/generate.py                       writes the symbols and footprints from the data
scripts/check_models.py                   checks each 3D model against the footprint data
scripts/organize.py                       sorted the vendor dump into this layout
```

A family is the `DB` number without its letter suffix: `DB125`, `DB125A`, `DB125B` and `DB125H` are all in `DB125`.

## Using it in a project

Add two entries to the project library tables: `symbols/Dorabo_TerminalBlock.kicad_sym`, and `footprints/Dorabo.pretty` with the nickname `Dorabo`.

Every symbol comes with its footprint assigned. Footprints find their 3D model by a path relative to `Dorabo.pretty`, so keep `footprints/` and `3dmodels/` side by side.

Optional: the symbols' datasheet links use a path variable, `DORABO_KICAD`, pointing at this folder (Preferences > Configure Paths). Without it everything works except opening a datasheet from the schematic.

## Adding a series

Symbols and footprints are generated; do not edit them by hand.

1. Run `python3 scripts/propose.py <series>` (for example `DB128V-5.0-S`). It measures the series' 3D models and prints the pin positions, body outline and model placement.
2. Paste that into `data/series.yaml` and add what only the datasheet knows: hole diameter, pole range and summary. The comment at the top of the file explains each field.
3. Run `python3 scripts/generate.py`, then `python3 scripts/check_models.py`.

The check places each 3D model the way KiCad will and fails if a pin misses its hole or the body leaves the outline. If the wire entry ends up at the back, run `propose.py --flip`; if the tool cannot tell which way the pins point, tell it with `--down`.

## What is in the library

107 series, 2,421 parts. Each part has a symbol and a footprint; 1,624 also have a 3D model (the vendor supplies models up to 16 poles for most series, the datasheets list up to 24).

Conventions: pad 1 is the footprint origin and the leftmost pin seen from the wire-entry side, which faces down (+Y). Parts with several pins per pole use one pad number per pole, except the two-level series (`DB125A/B`, `DB128A/B`), where the front row is pads 1 to N and the back row N+1 to 2N.

### To verify by hand

`data/series.yaml` marks every assumption with a `NOTE` line. The ones that affect the footprint:

- **Hole diameter read uncertainly:** `DB300R-3.81`, `DB300V-3.81`, `DB340R-3.81` (set to 1.1 mm).
- **Datasheet contradicts itself:** `DB129S-5.08` (table 1.80, drawing 1.60; table used) and `DB301R-3.96` (table 1.00, drawing 1.20; drawing used).
- **Values taken from a sibling series** because the datasheet is missing or has another page layout: `DB124R-3.81`, `DB127R-5.0`, `DB128L-5.08`, `DB129VG-5.0`, `DB130R-5.0`, `DB130V-5.0`, `DB136H-10.16`, `DB136H-12.7`.
- **Orientation not obvious from the model** (wire entry may be on top): `DB105V`, `DB128T-5.0`, `DB166-5.0`, `DB300V-3.81`, `DB302-5.0`.
- **Vendor models that do not match their name** and are not used: `DB130V-5.08-16P` and `DB301R-3.96-16P-S` (15 poles in the file), `DB128R-5.08-03P-S` (pins 5.0 apart).

### Not included

- `DB128R-7.5`, `DB128R-7.62`: the vendor models have the first pin 1.27 mm out of place.
- `DB127A-5.08`: the model files count pins (`pin04` to `pin32`), two per pole; they were filed as `04P` to `32P` and need renaming before they can be used.
- `DB137M-15.0`: has mounting flanges with two extra 5.5 mm holes.
- `DB930A/B-6.35`, `DB930A/B-9.52`, `DB332-5.0`, `DB128V-5.0-10P-GN-Custom`: the models are assemblies, which the measuring script cannot read.
- `DB331K-5.0`, `DB331W-5.0`: cable-side plugs with no PCB pins.
- `DB300-5.0`: same part as `DB300V-5.0` under an older file name.

## 3D model names

`<Series>-<pitch>-<NN>P[-S|-P].stpz`, for example `DB125A-3.81-04P.stpz` or `DB103-5.0-12P-S.stpz`.

- `NN` is the pole count, zero-padded.
- `-S` (slotted screw) and `-P` (Phillips screw) are kept where the vendor file name had them.
- `.stpz` is a gzip-compressed STEP file, which KiCad opens directly. `gunzip -S z` or any gzip tool gives back the vendor's original bytes.

Datasheets keep the vendor ordering code as their name, e.g. `DB125A-3.81-XXP-C-S.pdf`.

## Not filed yet

`organize.py` leaves anything it cannot place without guessing in `Dorabo_files/` (ignored by git) and marks it `review` in the manifest:

- `DB129V-5.08` and `DB129V-7.62` flat (平板) models: a second model set for the same series and pitch.
- `DB930-6.35` iron-frame (铁框款) models: the file names do not say whether they are `DB930A` or `DB930B`.
- `DB129VG-5.0-XXP-C-S.pdf`, `DB130V-5.0-XXP-C-S.pdf`, `DB130V-5.0-XXP-C-P.pdf`: two different files with the same name each.
- `db125h-35-15.stp` (no `p` in the name) and `DB302-5.0-2P 3P塑胶件.stp` (a plastic part, not a terminal block).
