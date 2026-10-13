#!/usr/bin/env python3
"""Check every 3D model against the footprint data in data/series.yaml.

Reads the vertex coordinates straight out of each STEP file (it is plain text,
no CAD kernel needed), places them the way KiCad would with the series' model
offset and rotation, and checks that:

  - the model sits on the board (it has vertices at height 0),
  - everything below the board surface is a pin inside a pad's hole,
  - every pad has a pin in it,
  - the body stays inside the footprint's body outline.

Exit status is 1 if any model fails.
"""

import gzip
import math
import re
import sys

import yaml

from generate import DATA, ROOT, body_box, model_offset, model_path, pad_positions, part_name, parts

POINT_RE = re.compile(r"#(\d+)\s*=\s*CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(([^)]*)\)\s*\)")
VERTEX_RE = re.compile(r"VERTEX_POINT\s*\(\s*'[^']*'\s*,\s*#(\d+)\s*\)")

TOL = 0.05         # mm; slack for rounding in the vendor models
BODY_SLACK = 0.1   # mm the body may stick out of the outline


def step_vertices(path):
    """Vertex coordinates of a single-part STEP file, in the file's own frame."""
    text = gzip.open(path, "rt", errors="replace").read().replace("\n", "")
    if "NEXT_ASSEMBLY_USAGE_OCCURRENCE" in text:
        raise ValueError("assembly: parts are positioned by transforms this reader ignores")
    points = {m.group(1): tuple(float(v) for v in m.group(2).split(","))
              for m in POINT_RE.finditer(text)}
    return [points[i] for i in VERTEX_RE.findall(text) if len(points.get(i, ())) == 3]


def rotated(vertex, rotate):
    """Apply a KiCad model rotation: about X, then Y, then Z, each by the
    negative of the stored angle."""
    x, y, z = vertex
    for axis, angle in enumerate(rotate):
        c, s = math.cos(math.radians(-angle)), math.sin(math.radians(-angle))
        if axis == 0:
            y, z = y * c - z * s, y * s + z * c
        elif axis == 1:
            x, z = x * c + z * s, -x * s + z * c
        else:
            x, y = x * c - y * s, x * s + y * c
    return x, y, z


def placed(vertices, offset, rotate):
    """Vertices in footprint coordinates (X right, Y down, Z up from the board).

    KiCad's 3D Y axis points up, the footprint's points down.
    """
    out = []
    for v in vertices:
        x, y, z = rotated(v, rotate)
        out.append((x + offset[0], -(y + offset[1]), z + offset[2]))
    return out


def check(series, spec, poles):
    """Return a list of problems for one model (empty if it is fine)."""
    try:
        raw = step_vertices(ROOT / model_path(series, spec, poles))
    except ValueError as e:
        return [f"not checked ({e})"]
    verts = placed(raw, model_offset(spec, poles), spec["model"]["rotate"])
    pads = pad_positions(spec, poles)
    problems = []

    if not any(abs(z) < TOL for _, _, z in verts):
        problems.append("no vertex at board height, the model floats or sinks")

    below = [(x, y) for x, y, z in verts if z < -TOL]
    filled = set()
    stray = 0
    for x, y in below:
        hit = [i for i, (_, px, py) in enumerate(pads)
               if math.hypot(x - px, y - py) <= spec["hole"] / 2 + TOL]
        filled.update(hit)
        stray += not hit
    if stray:
        problems.append(f"{stray} vertices below the board are outside every hole")
    empty = [pads[i][0] for i in range(len(pads)) if i not in filled]
    if empty:
        problems.append(f"no pin in pad {', '.join(map(str, empty))}")

    x1, y1, x2, y2 = body_box(spec, poles)
    body = [(x, y) for x, y, z in verts if z > TOL]
    over = max((max(x1 - x, x - x2, y1 - y, y - y2) for x, y in body), default=0)
    if over > BODY_SLACK:
        problems.append(f"body sticks {over:.2f}mm out of the outline")
    return problems


def main():
    data = yaml.safe_load(DATA.read_text(encoding="utf-8"))
    checked = failed = 0
    for series, spec, poles in parts(data):
        if not model_path(series, spec, poles):
            continue
        checked += 1
        problems = check(series, spec, poles)
        failed += bool(problems)
        for p in problems:
            print(f"FAIL {part_name(series, spec, poles)}: {p}")
    print(f"{checked} models checked, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
