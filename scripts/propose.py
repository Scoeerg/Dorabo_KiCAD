#!/usr/bin/env python3
"""Measure a series' 3D models and propose the geometry for data/series.yaml.

For each series given (e.g. DB125A-3.81, or DB103-5.0-S for a variant), finds
which way the model's pins point, where they are, and the body's extent, and
prints pins, body and model placement in the data file's format. What it cannot
know comes from the datasheet: hole diameter, pole range and summary.

The proposal follows the library's convention only as far as geometry allows:
pins towards the back of the body. Options for when that is not enough:

  --flip        turn the part by 180 degrees (wire entry ended up at the back)
  --down +z     say which way the pins point in the model, when the tool
                cannot tell or picks the wrong face (+x -x +y -y +z -z)
  --tilt 45     the model is modelled turned about the axis the poles are
                lined up along (tried automatically: 0, 45, 30 and 60 degrees)

Usage: propose.py [--flip] [--down DIR] [--tilt DEG] [--json] <series> ...
"""

import argparse
import itertools
import json
import math
import re
import sys

from check_models import rotated, step_vertices
from generate import ROOT, family_of, split_key

TIP_DEPTH = 1.5    # mm; pins of one part may differ this much in length
MAX_LINK = 1.8     # mm; tip vertices closer than this (or 0.45 pitch) belong to one pin
COLUMN_PAD = 0.3   # mm added around a pin's tip to follow it up to the body
ROW_TOL = 0.3      # mm; pins this close across the pitch axis share a row
PITCH_TOL = 0.06   # mm; allowed error in pin spacing
SAME = 0.02        # mm; measurements this close count as equal
MIN_PIN = 1.5      # mm; shortest pin worth calling one


class Unmeasurable(Exception):
    pass


def model_files(key):
    """Pole count -> model path for one series or variant."""
    series, suffix = split_key(key)
    folder = ROOT / "3dmodels" / f"Dorabo_{family_of(key)}.3dshapes"
    pattern = re.compile(re.escape(series) + r"-(\d\d)P" + re.escape(suffix) + r"\.stpz$")
    found = {int(m.group(1)): p for p in folder.glob("*.stpz") if (m := pattern.match(p.name))}
    if not found:
        raise Unmeasurable("no 3D models")
    return found


def clusters(points, link):
    """Bounding boxes of 2D points that chain together within link of each other."""
    points = sorted(points)
    parent = list(range(len(points)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, (px, _) in enumerate(points):
        for j in range(i + 1, len(points)):
            if points[j][0] - px > link:
                break
            if math.dist(points[i], points[j]) <= link + 1e-6:
                parent[find(j)] = find(i)
    by_root = {}
    for i, p in enumerate(points):
        by_root.setdefault(find(i), []).append(p)
    boxes = []
    for pts in by_root.values():
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        boxes.append((min(xs), min(ys), max(xs), max(ys)))
    return boxes


def periodic(boxes, poles, pitch):
    """The boxes that repeat once per pole: same size, same position across the
    pitch axis, one pitch apart along it."""
    keep = []
    for b in boxes:
        if max(b[2] - b[0], b[3] - b[1]) < 0.3:
            continue
        twins = [o for o in boxes
                 if abs(o[1] + o[3] - b[1] - b[3]) < 0.4 and abs((o[3] - o[1]) - (b[3] - b[1])) < 0.25
                 and abs((o[2] - o[0]) - (b[2] - b[0])) < 0.25]
        mid = lambda o: (o[0] + o[2]) / 2
        steps = {round((mid(o) - mid(b)) / pitch) for o in twins
                 if abs((mid(o) - mid(b)) / pitch - round((mid(o) - mid(b)) / pitch)) < 0.03}
        if len(steps) == poles and max(steps) - min(steps) == poles - 1:
            keep.append(b)
    return keep


def find_pins(verts, pitch_axis, axis, sign, poles, pitch):
    """Pins at the far end of one direction as (seat height, tip height, pin
    tip boxes), or None if that end does not look like pins."""
    other = 3 - pitch_axis - axis
    tip = max(sign * v[axis] for v in verts)
    tips = [(v[pitch_axis], v[other]) for v in verts if sign * v[axis] > tip - TIP_DEPTH]
    if len(tips) > 4000:
        return None
    boxes = periodic(clusters(tips, min(MAX_LINK, 0.45 * pitch)), poles, pitch)
    if not boxes:
        return None

    def in_column(v):
        return any(b[0] - COLUMN_PAD <= v[pitch_axis] <= b[2] + COLUMN_PAD and
                   b[1] - COLUMN_PAD <= v[other] <= b[3] + COLUMN_PAD for b in boxes)

    # The seat is the lowest point that is not part of a pin.
    seat = max(sign * v[axis] for v in verts if not in_column(v))
    if tip - seat < MIN_PIN:
        return None
    return seat, tip, boxes


def find_down(verts, pitch_axis, poles, pitch):
    """The direction the pins point in, as (axis, sign)."""
    found = []
    for axis, sign in itertools.product([a for a in range(3) if a != pitch_axis], (1, -1)):
        pins = find_pins(verts, pitch_axis, axis, sign, poles, pitch)
        if pins:
            found.append((axis, sign, pins[1] - pins[0], len(pins[2])))
    if len(found) == 1:
        return found[0][:2]
    names = ", ".join(f"{'+-'[s < 0]}{'xyz'[a]} ({n} pins, {length:.2f}mm long)" for a, s, length, n in found)
    raise Unmeasurable(f"pins could point {names}; pass --down" if found else
                       "no face of the model looks like pins; try --down")


def measure_model(verts, pitch_axis, axis, sign, direction, poles, pitch):
    """Pins, body edges and model offset for one model. direction is +1 or -1:
    which way along the pitch axis is the footprint's +X; None picks the one
    that puts the pins towards the back."""
    other = 3 - pitch_axis - axis
    found = find_pins(verts, pitch_axis, axis, sign, poles, pitch)
    if not found:
        raise Unmeasurable(f"the {poles}-pole model's pins were not found")
    seat, tip, boxes = found

    # Footprint 3D frame: Z up out of the board, X along the pins, Y to the back.
    z3 = tuple(-sign if a == axis else 0 for a in range(3))

    def layout(direction):
        x3 = tuple(direction if a == pitch_axis else 0 for a in range(3))
        y3 = (z3[1] * x3[2] - z3[2] * x3[1], z3[2] * x3[0] - z3[0] * x3[2], z3[0] * x3[1] - z3[1] * x3[0])
        dot = lambda v, a: sum(p * q for p, q in zip(v, a))
        to_fp = lambda v: (dot(v, x3), -dot(v, y3))   # the footprint's Y points down
        centres, sizes = [], []
        for b in boxes:
            col = [v for v in verts if sign * v[axis] > seat + 0.1 and
                   b[0] - COLUMN_PAD <= v[pitch_axis] <= b[2] + COLUMN_PAD and
                   b[1] - COLUMN_PAD <= v[other] <= b[3] + COLUMN_PAD]
            lo = [min(v[a] for v in col) for a in range(3)]
            hi = [max(v[a] for v in col) for a in range(3)]
            centres.append(to_fp([(l + h) / 2 for l, h in zip(lo, hi)]))
            sizes.append(tuple(sorted((hi[pitch_axis] - lo[pitch_axis], hi[other] - lo[other]))))
        body = [to_fp(v) for v in verts if sign * v[axis] <= seat + 0.02]
        xs, ys = [p[0] for p in body], [p[1] for p in body]
        return centres, sizes, (min(xs), min(ys), max(xs), max(ys)), (x3, y3, z3)

    if direction is None:
        centres, _, box, _ = layout(1)
        mean_y = sum(c[1] for c in centres) / len(centres)
        direction = 1 if mean_y <= (box[1] + box[3]) / 2 + 1e-6 else -1
    centres, sizes, box, frame = layout(direction)

    # Rows from front (largest Y) to back. Within a row, the first pins up to
    # one pitch are the first pole's; the rest must repeat them.
    rows = []
    for c in sorted(centres, key=lambda c: (-c[1], c[0])):
        if rows and abs(rows[-1][0][1] - c[1]) <= ROW_TOL:
            rows[-1].append(c)
        else:
            rows.append([c])
    first_pole = []
    for row in rows:
        row.sort()
        per_pole, rest = divmod(len(row), poles)
        if rest or any(abs(row[i + per_pole][0] - row[i][0] - pitch) > PITCH_TOL
                       for i in range(len(row) - per_pole)):
            raise Unmeasurable(f"the {poles}-pole model's pins do not repeat once per pole")
        first_pole += row[:per_pole]
    ox, oy = first_pole[0]
    return {
        "direction": direction,
        "frame": frame,
        "pins": [(x - ox, y - oy) for x, y in first_pole],
        "body": {"left": ox - box[0], "right": box[2] - ox - (poles - 1) * pitch,
                 "back": oy - box[1], "front": box[3] - oy},
        # Pad 1 to the origin; the 3D frame's Y is the footprint's -Y.
        "offset": (-ox, oy, seat),
        "pin": max(sizes),
        "pin_length": tip - seat,
        "height": seat - min(sign * v[axis] for v in verts),
    }


def turn(v, axis, degrees):
    """Rotate a vector about a coordinate axis."""
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    a, b = [i for i in range(3) if i != axis]
    out = list(v)
    out[a], out[b] = v[a] * c - v[b] * s, v[a] * s + v[b] * c
    return tuple(out)


def kicad_rotation(transform):
    """The KiCad model rotation equal to transform, a function on vectors.

    KiCad applies Rz(-rz) Ry(-ry) Rx(-rx), so this is a ZYX Euler split.
    """
    cols = [transform(u) for u in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
    m = [[cols[c][r] for c in range(3)] for r in range(3)]
    if abs(m[2][0]) > 1 - 1e-9:
        b = -math.copysign(math.pi / 2, m[2][0])
        a, c = math.atan2(-m[1][2], m[1][1]), 0.0
    else:
        b = -math.asin(m[2][0])
        a, c = math.atan2(m[2][1], m[2][2]), math.atan2(m[1][0], m[0][0])
    rot = [round(-math.degrees(v), 3) + 0.0 for v in (a, b, c)]
    rot = [180.0 if v == -180.0 else v for v in rot]
    assert all(math.dist(rotated(u, rot), transform(u)) < 1e-4 for u in ((1, 0, 0), (0, 1, 0), (0, 0, 1)))
    return [int(v) if v == int(v) else v for v in rot]


def r3(v):
    return round(v, 3) + 0.0


def measure(key, flip=False, down=None, tilt=None):
    series, _ = split_key(key)
    pitch = float(series.rsplit("-", 1)[1])
    files = model_files(key)
    counts = sorted(files)
    verts = {n: step_vertices(files[n]) for n in counts}
    small, big = counts[0], counts[-1]

    # The pitch axis is the one the model grows along with the pole count.
    span = lambda n, a: max(v[a] for v in verts[n]) - min(v[a] for v in verts[n])
    growth = [span(big, a) - span(small, a) for a in range(3)]
    pitch_axis = max(range(3), key=lambda a: abs(growth[a]))
    if len(counts) > 1 and abs(growth[pitch_axis] / ((big - small) * pitch) - 1) > 0.15:
        raise Unmeasurable(f"models grow {growth[pitch_axis] / (big - small):.3f}mm per pole, not {pitch:g}")

    # Some models are drawn turned about the pitch axis; try the usual angles.
    raw, problem = verts, None
    for angle in ([tilt] if tilt is not None else [0, 45, 30, 60]):
        verts = {n: [turn(v, pitch_axis, angle) for v in raw[n]] for n in counts} if angle else raw
        try:
            if down:
                axis, sign = "xyz".index(down[1]), 1 if down[0] == "+" else -1
                if axis == pitch_axis:
                    raise Unmeasurable(f"{down} is the axis the poles are lined up along")
            else:
                axis, sign = find_down(verts[small], pitch_axis, small, pitch)
            measure_model(verts[small], pitch_axis, axis, sign, None, small, pitch)
            break
        except Unmeasurable as e:
            if "could point" in str(e):   # a real choice; a turn would only hide it
                raise
            problem = problem or e
    else:
        raise problem
    first = measure_model(verts[small], pitch_axis, axis, sign, None, small, pitch)
    direction = -first["direction"] if flip else first["direction"]
    # A model that does not measure like the rest (the vendor's files are not
    # all what their name says) is left out and reported.
    per, bad, notes = {}, [], []
    for n in counts:
        try:
            per[n] = measure_model(verts[n], pitch_axis, axis, sign, direction, n, pitch)
        except Unmeasurable as e:
            bad.append(n)
            notes.append(str(e))
    counts = [n for n in counts if n not in bad]
    small, big = counts[0], counts[-1]
    first = per[small]

    for n in counts:
        if len(per[n]["pins"]) != len(first["pins"]) or \
                any(math.dist(a, b) > SAME for a, b in zip(per[n]["pins"], first["pins"])):
            notes.append(f"pins differ on the {n}-pole model")
    body = {}
    for edge in ("left", "right", "back", "front"):
        values = [per[n]["body"][edge] for n in counts]
        body[edge] = r3(max(values))
        if max(values) - min(values) > SAME:
            notes.append(f"body {edge} varies {min(values):.2f}..{max(values):.2f} across pole counts")

    # Offset: one value, a line through the pole count, or a table.
    offsets = {n: per[n]["offset"] for n in counts}
    x3, y3, z3 = first["frame"]
    dot = lambda v, a: sum(p * q for p, q in zip(v, a))
    model = {"rotate": kicad_rotation(
        lambda v: (lambda t: (dot(t, x3), dot(t, y3), dot(t, z3)))(turn(v, pitch_axis, angle)))}
    step = [(offsets[big][i] - offsets[small][i]) / (big - small) if big > small else 0 for i in range(3)]
    base = [offsets[small][i] - small * step[i] for i in range(3)]
    if all(math.dist(offsets[n], [base[i] + n * step[i] for i in range(3)]) < SAME for n in counts):
        if max(map(abs, step)) < 1e-4:
            model["offset"] = [r3(v) for v in offsets[small]]
        else:
            model["offset"] = [r3(v) for v in base]
            model["offset_per_pole"] = [r3(v) for v in step]
    else:
        model["offsets"] = {n: [r3(v) for v in offsets[n]] for n in counts}

    return {
        "key": key,
        "pitch": pitch,
        "models": counts,
        "bad_models": bad,
        "pins": [[r3(x), r3(y)] for x, y in first["pins"]],
        "body": body,
        "model": model,
        "pin": [r3(v) for v in first["pin"]],
        "pin_length": r3(first["pin_length"]),
        "height": r3(first["height"]),
        "down": f"{'+-'[sign < 0]}{'xyz'[axis]}" + (f" after a {angle} degree turn" if angle else ""),
        "notes": notes,
    }


def as_yaml(m):
    out = [f"{m['key']}:", f"  pitch: {m['pitch']:g}", "  pins:"]
    out += [f"    - [{x:g}, {y:g}]" for x, y in m["pins"]]
    out += ["  body:"] + [f"    {k}: {v:g}" for k, v in m["body"].items()]
    out += ["  model:"]
    for k, v in m["model"].items():
        if k == "offsets":
            out += ["    offsets:"] + [f"      {n}: {o}" for n, o in v.items()]
        else:
            out.append(f"    {k}: {v}")
    out.append(f"  # pins point {m['down']} in the model; pin {m['pin'][0]:g} x {m['pin'][1]:g},"
               f" {m['pin_length']:g} long; body {m['height']:g} high")
    out += [f"  # CHECK: {n}" for n in m["notes"]]
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("series", nargs="+")
    parser.add_argument("--flip", action="store_true", help="turn the part by 180 degrees")
    parser.add_argument("--down", choices=["+x", "-x", "+y", "-y", "+z", "-z"],
                        help="which way the pins point in the model")
    parser.add_argument("--tilt", type=float, help="degrees the model is turned about the pitch axis")
    parser.add_argument("--json", action="store_true", help="print JSON instead of YAML")
    args = parser.parse_args()

    results, failed = [], 0
    for key in args.series:
        try:
            results.append(measure(key, args.flip, args.down, args.tilt))
        except (Unmeasurable, ValueError) as e:
            failed += 1
            results.append({"key": key, "error": str(e)})
    if args.json:
        json.dump(results, sys.stdout, indent=1)
    else:
        for m in results:
            print(f"# {m['key']}: {m['error']}" if "error" in m else as_yaml(m))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
