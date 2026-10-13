#!/usr/bin/env python3
"""Generate the footprint and symbol libraries from data/series.yaml.

Writes footprints/Dorabo.pretty/<part>.kicad_mod and
symbols/Dorabo_TerminalBlock.kicad_sym. Both are rewritten from scratch, so
never edit them by hand; change the data and run this again.
"""

import argparse
import math
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "series.yaml"
FOOTPRINTS = ROOT / "footprints" / "Dorabo.pretty"
SYMBOLS = ROOT / "symbols" / "Dorabo_TerminalBlock.kicad_sym"

FP_LIB = "Dorabo"              # nickname the footprint library is added under
PATH_VAR = "${DORABO_KICAD}"   # KiCad path variable pointing at this repo

FAB_WIDTH, SILK_WIDTH, CRTYD_WIDTH = 0.1, 0.12, 0.05
SILK_GAP = 0.11    # silkscreen outline outside the body
CRTYD_GAP = 0.5    # courtyard outside the body
SILK_CLEARANCE = 0.2   # gap left between silkscreen and a pad
PAD_GAP = 0.5      # copper left between neighbouring pads when sizing them

FONT = "(effects (font (size 1 1) (thickness 0.15)))"
SYM_FONT = "(effects (font (size 1.27 1.27)))"
GRID = 2.54

# "DB103-5.0-S" -> series and pitch "DB103-5.0", variant suffix "-S"
KEY_RE = re.compile(r"^(DB\d+[A-Z]*-[\d.]+)(-.+)?$")


def num(v):
    """Format a length without float noise or trailing zeros."""
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def xy(x, y):
    return f"{num(x)} {num(y)}"


def split_key(key):
    series, suffix = KEY_RE.match(key).groups()
    return series, suffix or ""


def part_name(key, spec, poles):
    series, suffix = split_key(key)
    return f"{series}-{poles:02d}P{suffix}"


def family_of(key):
    return re.match(r"DB\d+", key).group(0)


def parts(data):
    """Every (key, spec, poles) in the data file."""
    for key in sorted(data):
        spec = data[key]
        first, last = spec["poles"]
        for poles in range(first, last + 1, spec.get("pole_step", 1)):
            yield key, spec, poles


def per_pole(spec):
    """True if all pins of a pole share one pad number (one terminal on
    several pins), false if every pin is a terminal of its own."""
    return spec.get("numbering") == "pole"


def pad_positions(spec, poles):
    """List of (pad number, x, y). Pins are numbered one "pins" entry after
    the other, or by pole when numbering is "pole"."""
    pads = []
    for i, (x0, y0) in enumerate(spec["pins"]):
        for k in range(poles):
            number = k + 1 if per_pole(spec) else i * poles + k + 1
            pads.append((number, x0 + k * spec["pitch"], y0))
    return pads


def pad_size(spec):
    """Copper diameter: the data's value, or as large as the neighbours allow."""
    if "pad" in spec:
        return spec["pad"]
    pts = [(x, y) for _, x, y in pad_positions(spec, 2)]
    nearest = min(math.dist(a, b) for i, a in enumerate(pts) for b in pts[i + 1:])
    wanted = max(spec["hole"] + 0.9, spec["hole"] * 1.5)
    return math.floor(min(wanted, nearest - PAD_GAP) * 20 + 1e-6) / 20


def body_box(spec, poles):
    b = spec["body"]
    return (-b["left"], -b["back"], (poles - 1) * spec["pitch"] + b["right"], b["front"])


def description(key, spec, poles):
    levels = 1 if per_pole(spec) else len(spec["pins"])
    return (f"Dorabo {split_key(key)[0]}, {spec['summary']}, {levels}x{poles:02d} poles,"
            f" pitch {num(spec['pitch'])}mm")


def keywords(key, spec):
    return f"terminal block Dorabo {key.split('-')[0]} pitch {num(spec['pitch'])}mm"


def model_path(key, spec, poles):
    """Path of the 3D model relative to the repo, or None if there is none or
    the data says not to use it."""
    model = spec.get("model")
    if not model or poles in model.get("skip", []):
        return None
    rel = Path("3dmodels") / f"Dorabo_{family_of(key)}.3dshapes" / f"{part_name(key, spec, poles)}.stpz"
    return rel if (ROOT / rel).exists() else None


def model_offset(spec, poles):
    """Model offset for one pole count: a table, a line through the pole
    count, or one value for all."""
    model = spec["model"]
    if "offsets" in model:
        return model["offsets"][poles]
    step = model.get("offset_per_pole", [0, 0, 0])
    return [o + poles * s for o, s in zip(model["offset"], step)]


def rect(box, grow, width, layer):
    x1, y1, x2, y2 = box
    return (f'  (fp_rect (start {xy(x1 - grow, y1 - grow)}) (end {xy(x2 + grow, y2 + grow)})'
            f' (stroke (width {width}) (type solid)) (fill none) (layer "{layer}"))')


def triangle(tip_x, tip_y, size, width, layer):
    """Filled triangle below (tip_x, tip_y), pointing up at it."""
    pts = " ".join(f"(xy {xy(*p)})" for p in
                   [(tip_x, tip_y), (tip_x - size / 2, tip_y + size), (tip_x + size / 2, tip_y + size)])
    return (f'  (fp_poly (pts {pts}) (stroke (width {width}) (type solid))'
            f' (fill solid) (layer "{layer}"))')


def silk_outline(box, pads, pad):
    """The body outline on silkscreen, as lines with gaps where it would run
    over a pad (pins at the very edge of the body)."""
    x1, y1, x2, y2 = (box[0] - SILK_GAP, box[1] - SILK_GAP, box[2] + SILK_GAP, box[3] + SILK_GAP)
    reach = pad / 2 + SILK_WIDTH / 2 + SILK_CLEARANCE
    lines = []
    # Each edge as (fixed coordinate, start, end, horizontal?).
    for fixed, lo, hi, horizontal in ((y1, x1, x2, True), (y2, x1, x2, True),
                                      (x1, y1, y2, False), (x2, y1, y2, False)):
        gaps = []
        for _, px, py in pads:
            along, across = (px, py - fixed) if horizontal else (py, px - fixed)
            if abs(across) < reach:
                half = math.sqrt(reach ** 2 - across ** 2)
                gaps.append((along - half, along + half))
        pos = lo
        for g1, g2 in sorted(gaps) + [(hi, hi)]:
            if g1 - pos > 0.2:
                a, b = (pos, fixed), (min(g1, hi), fixed)
                if not horizontal:
                    a, b = a[::-1], b[::-1]
                lines.append(f'  (fp_line (start {xy(*a)}) (end {xy(*b)})'
                             f' (stroke (width {SILK_WIDTH}) (type solid)) (layer "F.SilkS"))')
            pos = max(pos, g2)
    return lines


def footprint(key, spec, poles):
    name = part_name(key, spec, poles)
    pads = pad_positions(spec, poles)
    pad = pad_size(spec)
    box = body_box(spec, poles)
    x1, y1, x2, y2 = box
    cx = (x1 + x2) / 2
    descr = description(key, spec, poles)
    datasheet = f"{PATH_VAR}/{spec['datasheet']}"

    lines = [
        f'(footprint "{name}"',
        '  (version 20240108)',
        '  (generator "dorabo_generate")',
        '  (generator_version "1")',
        '  (layer "F.Cu")',
        f'  (descr "{descr}")',
        f'  (tags "{keywords(key, spec)}")',
        f'  (property "Reference" "REF**" (at {xy(cx, y1 - CRTYD_GAP - 1)} 0) (layer "F.SilkS") {FONT})',
        f'  (property "Value" "{name}" (at {xy(cx, y2 + CRTYD_GAP + 1)} 0) (layer "F.Fab") {FONT})',
        f'  (property "Datasheet" "{datasheet}" (at 0 0 0) (layer "F.Fab") (hide yes) {FONT})',
        f'  (property "Description" "{descr}" (at 0 0 0) (layer "F.Fab") (hide yes) {FONT})',
        '  (attr through_hole)',
        rect(box, 0, FAB_WIDTH, "F.Fab"),
        *silk_outline(box, pads, pad),
        rect(box, CRTYD_GAP, CRTYD_WIDTH, "F.CrtYd"),
        # Pin 1 markers: inside the front edge on fab, outside it on silkscreen.
        triangle(0, y2 - 1, 1, FAB_WIDTH, "F.Fab"),
        triangle(0, y2 + SILK_GAP + 0.3, 0.8, SILK_WIDTH, "F.SilkS"),
        f'  (fp_text user "${{REFERENCE}}" (at {xy(cx, (y1 + y2) / 2)} 0) (layer "F.Fab") {FONT})',
    ]
    for n, x, y in pads:
        shape = "rect" if (x, y) == (0, 0) else "circle"
        lines.append(f'  (pad "{n}" thru_hole {shape} (at {xy(x, y)}) (size {num(pad)} {num(pad)})'
                     f' (drill {num(spec["hole"])}) (layers "*.Cu" "*.Mask"))')
    model = model_path(key, spec, poles)
    if model:
        lines += [
            # Relative to the .pretty folder, so it works wherever the repo is.
            f'  (model "../../{model.as_posix()}"',
            f'    (offset (xyz {" ".join(num(v) for v in model_offset(spec, poles))}))',
            '    (scale (xyz 1 1 1))',
            f'    (rotate (xyz {" ".join(num(v) for v in spec["model"]["rotate"])}))',
            '  )',
        ]
    lines.append(')')
    return name, "\n".join(lines) + "\n"


def sym_property(key, value, x, y, hide=False):
    hidden = " (hide yes)" if hide else ""
    return (f'    (property "{key}" "{value}" (at {xy(x, y)} 0)'
            f' (effects (font (size 1.27 1.27)){hidden}))')


def symbol(key, spec, poles):
    """One pin per pad number: a single column, or for parts with two
    terminals per pole the first on the left and the second on the right."""
    name = part_name(key, spec, poles)
    rows = 1 if per_pole(spec) else len(spec["pins"])
    if rows > 2:
        raise ValueError(f"{key}: symbols with {rows} terminals per pole are not supported")
    top = GRID * ((poles - 1) // 2)
    bottom = top - GRID * (poles - 1)
    half = GRID if rows == 2 else GRID / 2

    lines = [
        f'  (symbol "{name}"',
        '    (pin_names (offset 1.016) (hide yes))',
        '    (exclude_from_sim no)',
        '    (in_bom yes)',
        '    (on_board yes)',
        sym_property("Reference", "J", 0, top + GRID),
        sym_property("Value", name, 0, bottom - GRID),
        sym_property("Footprint", f"{FP_LIB}:{name}", 0, 0, hide=True),
        sym_property("Datasheet", f"{PATH_VAR}/{spec['datasheet']}", 0, 0, hide=True),
        sym_property("Description", description(key, spec, poles), 0, 0, hide=True),
        sym_property("ki_keywords", keywords(key, spec), 0, 0, hide=True),
        sym_property("ki_fp_filters", f"{name}*", 0, 0, hide=True),
        f'    (symbol "{name}_1_1"',
        f'      (rectangle (start {xy(-half, top + GRID / 2)}) (end {xy(half, bottom - GRID / 2)})'
        ' (stroke (width 0.254) (type default)) (fill (type background)))',
    ]
    for n in range(1, rows * poles + 1):
        row, k = divmod(n - 1, poles)
        x, angle = (-half - GRID, 0) if row == 0 else (half + GRID, 180)
        lines.append(f'      (pin passive line (at {xy(x, top - k * GRID)} {angle}) (length {num(GRID)})'
                     f' (name "Pin_{n}" {SYM_FONT}) (number "{n}" {SYM_FONT}))')
    lines += ['    )', '  )']
    return "\n".join(lines)


def main():
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    data = yaml.safe_load(DATA.read_text(encoding="utf-8"))

    FOOTPRINTS.mkdir(parents=True, exist_ok=True)
    for old in FOOTPRINTS.glob("*.kicad_mod"):
        old.unlink()

    symbols, with_model = [], 0
    for key, spec, poles in parts(data):
        name, text = footprint(key, spec, poles)
        (FOOTPRINTS / f"{name}.kicad_mod").write_text(text, encoding="utf-8")
        symbols.append(symbol(key, spec, poles))
        with_model += model_path(key, spec, poles) is not None

    SYMBOLS.write_text(
        '(kicad_symbol_lib\n  (version 20231120)\n  (generator "dorabo_generate")\n'
        '  (generator_version "1")\n' + "\n".join(symbols) + "\n)\n", encoding="utf-8")

    print(f"{len(symbols)} footprints and symbols, {with_model} with a 3D model")


if __name__ == "__main__":
    main()
