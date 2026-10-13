#!/usr/bin/env python3
"""Sort the vendor dump in Dorabo_files/ into the KiCad library layout.

    3dmodels/Dorabo_<family>.3dshapes/<SERIES>-<pitch>-<NN>P[-S|-P].stpz
    docs/datasheets/<family>/<ordering code>.pdf
    docs/drawings/<family>/<ordering code>.dwg

Every source file gets a row in scripts/manifest.csv with one of three statuses:
move (filed), review (left in place, needs a manual decision) or skip (CAD
by-products and identical duplicates, left in place). STEP files are gzip-compressed to .stpz and the
original is removed only after the compressed copy has been verified.

Usage: organize.py [--dry-run]
"""

import argparse
import csv
import gzip
import hashlib
import re
import shutil
from collections import Counter, defaultdict
from multiprocessing import Pool
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "Dorabo_files"
MANIFEST = ROOT / "scripts" / "manifest.csv"

STEP_EXTS = {".stp", ".step"}
JUNK_EXTS = {".prt", ".log", ".bak"}

FOLDER_RE = re.compile(r"^(DB\d+[A-Z]*)-(\d+(?:\.\d+)?)")
FAMILY_RE = re.compile(r"^(DB\d+)", re.IGNORECASE)
STEP_SERIES_RE = re.compile(r"^(db\d+[a-z]*)[-_]", re.IGNORECASE)
STEP_PINS_RE = re.compile(r"[-_](?:pin(\d+)|(\d+)p(.*))$", re.IGNORECASE)

# What follows the pin count in a vendor STEP name -> suffix in ours.
STEP_TAILS = {
    "": "",
    "_inst": "",
    "-s": "-S",
    "-p": "-P",
    " (一字)": "-S",
    " (十字)": "-P",
    "-gn退松": "-GN-Custom",
}

# Applied in order to PDF/DWG names.
DOC_TAGS = [
    ("规格书", ""),
    ("(一字)", "-S"),
    ("(十字)", "-P"),
    ("定制", "-Custom"),
    ("印字", "-Printed"),
    ("带线", "-Wired"),
    ("10倍", "-10x"),
    ("焊脚", "-SolderPin"),
    ("弹片", "-Spring"),
    ("主体", "-Body"),
    ("螺丝", "-Screw"),
]
PART_DRAWING_TAGS = ("焊脚", "弹片", "主体", "螺丝")


def parse_folder(name):
    """Return (series, pitch) from a top-level folder name, or None."""
    m = FOLDER_RE.match(name)
    if not m:
        return None
    series, pitch = m.groups()
    if "." not in pitch and len(pitch) >= 3:  # DB300R-381 -> 3.81
        pitch = pitch[0] + "." + pitch[1:]
    return series, pitch


def family_of(name):
    m = FAMILY_RE.match(name)
    return m.group(1).upper() if m else None


def plan_step(path, rel):
    """Return (destination, note) for a STEP file; destination None = review."""
    folder = parse_folder(rel.parts[0]) if len(rel.parts) > 1 else None
    if not folder:
        return None, "cannot derive series and pitch from folder"
    folder_series, pitch = folder
    family = family_of(folder_series)

    if "平板" in rel.parts[0]:
        return None, "flat (平板) variant: second model set for this series and pitch"
    if any("铁框款" in part for part in rel.parts):
        return None, "iron frame (铁框款) variant: no A/B marking in file name"

    stem = path.stem
    m = STEP_PINS_RE.search(stem)
    if not m:
        return None, "no pin count in file name"
    pins, tail = int(m.group(1) or m.group(2)), (m.group(3) or "").lower()
    if tail not in STEP_TAILS:
        return None, f"unrecognised suffix {m.group(3)!r}"

    m = STEP_SERIES_RE.match(stem)
    series = m.group(1).upper() if m else folder_series
    if family_of(series) != family:
        return None, f"file series {series} does not belong in folder {rel.parts[0]}"

    name = f"{series}-{pitch}-{pins:02d}P{STEP_TAILS[tail]}.stpz"
    return Path("3dmodels") / f"Dorabo_{family}.3dshapes" / name, ""


def clean_doc_stem(stem):
    for tag, repl in DOC_TAGS:
        stem = stem.replace(tag, repl)
    stem = re.sub(r"\(\d\)", "", stem)
    stem = re.sub(r"\s+", "-", stem.strip())
    stem = re.sub(r"-{2,}", "-", stem).strip("-")
    return re.sub(r"-([SP])-\1$", r"-\1", stem)  # "C-P (十字)" -> "C-P"


def plan_doc(path, rel):
    """Return (destination, note) for a PDF or DWG; destination None = review."""
    stem = clean_doc_stem(path.stem)
    if not stem.isascii():
        return None, "untranslated text in file name"

    ext = path.suffix.lower()
    part_drawing = any(tag in path.stem for tag in PART_DRAWING_TAGS)
    folder = parse_folder(rel.parts[0]) if len(rel.parts) > 1 else None
    folder_family = family_of(folder[0]) if folder else None

    # Part drawings are named after the part, so trust the folder for those.
    # Everything else is filed by its own name; some sit in the wrong folder.
    family = folder_family if part_drawing else family_of(stem) or folder_family
    if not family:
        return None, "cannot derive family"

    note = ""
    if folder and not part_drawing and not stem.upper().startswith("-".join(folder)):
        note = f"filed by name; was in {rel.parts[0]}"

    kind = "drawings" if ext == ".dwg" or part_drawing else "datasheets"
    return Path("docs") / kind / family / (stem + ext), note


def sha256(stream):
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1 << 20), b""):
        h.update(chunk)
    return h.digest()


def file_sha256(path):
    with path.open("rb") as f:
        return sha256(f)


def build_plan():
    rows = []
    for path in sorted(p for p in SOURCE.rglob("*") if p.is_file()):
        rel = path.relative_to(SOURCE)
        ext = path.suffix.lower()
        if ext in JUNK_EXTS:
            dest, note, status = None, "CAD by-product", "skip"
        elif ext in STEP_EXTS:
            dest, note = plan_step(path, rel)
            status = "move" if dest else "review"
        elif ext in {".pdf", ".dwg"}:
            dest, note = plan_doc(path, rel)
            status = "move" if dest else "review"
        else:
            dest, note, status = None, "unknown file type", "review"
        rows.append({"source": path, "destination": dest, "status": status, "note": note})

    # Several sources for one destination: file the first if they are all the
    # same file, otherwise file none of them.
    by_dest = defaultdict(list)
    for r in rows:
        if r["destination"]:
            by_dest[r["destination"]].append(r)
    for dest, group in by_dest.items():
        if len(group) == 1:
            continue
        identical = len({file_sha256(r["source"]) for r in group}) == 1
        for r in group[1:] if identical else group:
            if identical:
                kept = group[0]["source"].relative_to(SOURCE).as_posix()
                r["status"], r["note"] = "skip", f"identical copy of {kept}"
            else:
                r["status"], r["note"] = "review", f"collision on {dest}"
            r["destination"] = None

    # Left over from an earlier run whose destination is now taken.
    for r in rows:
        dest = r["destination"]
        if not dest or not (ROOT / dest).exists():
            continue
        if dest.suffix != ".stpz" and file_sha256(r["source"]) == file_sha256(ROOT / dest):
            r["status"], r["note"] = "skip", f"identical copy of {dest}"
        else:
            r["status"], r["note"] = "review", f"{dest} already exists"
        r["destination"] = None
    return rows


def write_manifest(rows):
    lines = [[
        r["source"].relative_to(ROOT).as_posix(),
        r["destination"].as_posix() if r["destination"] else "",
        r["status"],
        r["note"],
    ] for r in rows]
    # Keep the record of files an earlier run already moved away.
    if MANIFEST.exists():
        with MANIFEST.open(newline="", encoding="utf-8") as f:
            lines += [row for row in list(csv.reader(f))[1:]
                      if not (ROOT / row[0]).exists()]
    with MANIFEST.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["source", "destination", "status", "note"])
        w.writerows(sorted(lines))



def apply_row(job):
    """Move one file. Returns an error string, or None on success."""
    source, dest = job
    if dest.exists():
        return f"{dest}: already exists"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.suffix != ".stpz":
        shutil.move(source, dest)
        return None

    # mtime=0 and an empty name keep the output byte-reproducible.
    with source.open("rb") as src, dest.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
            shutil.copyfileobj(src, gz, 1 << 20)
    with source.open("rb") as src, gzip.open(dest, "rb") as gz:
        if sha256(src) != sha256(gz):
            dest.unlink()
            return f"{source}: compressed copy does not match, original kept"
    source.unlink()
    return None


def remove_empty_dirs():
    for d in sorted((p for p in SOURCE.rglob("*") if p.is_dir()), reverse=True):
        if not any(d.iterdir()):
            d.rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="write the manifest without touching any file")
    args = parser.parse_args()

    rows = build_plan()
    write_manifest(rows)
    counts = Counter(r["status"] for r in rows)
    print(f"{len(rows)} files: {counts['move']} to move, "
          f"{counts['review']} for review, {counts['skip']} skipped")
    print(f"manifest: {MANIFEST.relative_to(ROOT)}")
    if args.dry_run:
        return

    jobs = [(r["source"], ROOT / r["destination"]) for r in rows if r["status"] == "move"]
    with Pool() as pool:
        errors = [e for e in pool.imap_unordered(apply_row, jobs, chunksize=8) if e]
    remove_empty_dirs()
    for e in errors:
        print("ERROR", e)
    print(f"moved {len(jobs) - len(errors)} files, {len(errors)} errors")
    raise SystemExit(1 if errors else 0)


if __name__ == "__main__":
    main()
