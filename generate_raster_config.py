"""
Generates the dashboard's raster layer config entirely from the PI's metadata
spreadsheet (Plan-EO_dashboard_raster_metadata.xlsx), and refuses to write it
unless every row checks out.

Usage:
  python3 generate_raster_config.py [path/to/metadata.xlsx] [--check] [--skip-remote-check]

  --check              validate only; don't write any files

Writes the same config to:
  app/src/lib/data/raster-layers-fallback.json  (bundled into the app)
  raster-data/raster-layers.json                (example copy used by the docs and docker-compose.prod.yml)

Production does NOT read either of these. It reads raster-layers.json from RC
storage (/standard/Plan-EO_Storage/04_Dashboard_data/02_Rasters, served as
data/cogs/), so after generating, upload the file there.

Checks (any failure stops the script before anything is written):
  - every required column is present
  - File_name, path and generated layer name are each unique
  - every row's raster loads from the live site (skip with --skip-remote-check)
  - every pathogen row's Pathogen / AGE_VAL / SYNDROME_VAL combination exists in
    the latest point data, with the same labels
Warnings (reported, not fatal):
  - a _Pr raster with no matching _SE row (the raster popup looks for one)
"""

import csv
import json
import os
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import openpyxl

REPO = os.path.dirname(os.path.abspath(__file__))
DEFAULT_EXCEL = os.path.join(REPO, "Plan-EO_dashboard_raster_metadata.xlsx")
OUTPUT_FILES = [
    os.path.join(REPO, "app/src/lib/data/raster-layers-fallback.json"),
    os.path.join(REPO, "raster-data/raster-layers.json"),
]
POINTS_DIR = os.path.join(REPO, "app/static/data/01_Points")
LIVE_RASTER_BASE = "https://plan-eo-dashboard.prod-ext-k8s.rc.virginia.edu/data/cogs/"

# Everything up to and including this prefix in `File location` is the RC storage
# folder that production serves as data/cogs/.
STORAGE_PREFIX = ["04_Dashboard_data", "02_Rasters"]

# Top-level raster folder -> config `type`
FOLDER_TYPES = {"01_Pathogens": "Pathogen", "02_Risk_factors": "Risk Factor"}

REQUIRED_COLUMNS = [
    "File_name", "File location", "Layer_Manager", "Panel_heading",
    "Panel_subheading_1", "Panel_subheading_2",
]
PATHOGEN_COLUMNS = ["Pathogen", "AGE_VAL", "AGE_LAB", "SYNDROME_VAL", "SYNDROME_LAB"]

# Spreadsheet column -> config field, copied as text when present.
TEXT_COLUMNS = {
    "Layer_Manager":      "layerManagerCategory",
    "Panel_heading":      "panelHeading",
    "Panel_subheading_1": "panelSubheading",
    "Panel_subheading_2": "panelSubheading2",
    "Layer_description":  "layerDescription",
    "Popup_Heading":      "popupHeading",
    "Popup_subheading":   "popupSubheading",
    "Indicator":          "indicator",
    "Duration":           "period",
    "Definition":         "definition",
    "Source":             "study",
    "Hyperlink":          "hyperlink",
    "Footnote":           "footnoteDetail",
}


def text(value):
    """Spreadsheet cell -> stripped string, or None for empty cells."""
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def strip_markup(label):
    """'^^^^Outpatient case' -> 'Outpatient case'; '__Shigella__' -> 'Shigella'."""
    return label.lstrip("^").replace("__", "").strip()


def load_rows(path):
    ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
    rows = [r for r in ws.iter_rows(values_only=True) if any(c is not None for c in r)]
    headers = [text(h) for h in rows[0]]
    expected = dict.fromkeys(REQUIRED_COLUMNS + PATHOGEN_COLUMNS + list(TEXT_COLUMNS))
    missing = [c for c in expected if c not in headers]
    if missing:
        sys.exit(f"ERROR: spreadsheet is missing column(s): {', '.join(missing)}")
    # Spreadsheet row numbers (header is row 1) for error messages
    return [(i + 2, dict(zip(headers, r))) for i, r in enumerate(rows[1:])]


def latest_point_combos():
    """(pathogen, AGE_VAL, SYNDROME_VAL) -> (AGE_LAB, SYNDROME_LAB) from the newest point-data CSV."""
    with open(os.path.join(POINTS_DIR, "manifest.json")) as f:
        latest = max(json.load(f)["files"], key=lambda e: e["date"])["fileName"]
    combos = {}
    with open(os.path.join(POINTS_DIR, latest), encoding="utf-8-sig") as f:
        for r in csv.DictReader(f, delimiter=";"):
            if r.get("Pathogen"):
                combos[(r["Pathogen"], r["AGE_VAL"], r["SYNDROME_VAL"])] = (r["AGE_LAB"], r["SYNDROME_LAB"])
    return latest, combos


def remote_status(path):
    req = urllib.request.Request(LIVE_RASTER_BASE + path, headers={"Range": "bytes=0-0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:  # network failure, timeout, ...
        return f"error ({e.__class__.__name__})"


def build_layer(row_num, row, errors):
    file_name = text(row["File_name"])
    location = text(row["File location"])
    if not file_name or not location:
        errors.append(f"row {row_num}: File_name and File location are required")
        return None

    parts = location.replace("/", "\\").split("\\")
    if parts[: len(STORAGE_PREFIX)] != STORAGE_PREFIX:
        prefix = "\\".join(STORAGE_PREFIX)
        errors.append(f"row {row_num} ({file_name}): File location must start with {prefix}, got {location!r}")
        return None
    folders = parts[len(STORAGE_PREFIX):]
    layer_type = FOLDER_TYPES.get(folders[0] if folders else "")
    if not layer_type:
        errors.append(f"row {row_num} ({file_name}): unknown top folder {folders[:1]}; "
                      f"expected one of {', '.join(FOLDER_TYPES)}")
        return None

    layer = {"name": None, "path": "/".join(folders + [file_name + ".tif"]), "type": layer_type}

    if layer_type == "Pathogen":
        values = {c: text(row[c]) for c in PATHOGEN_COLUMNS}
        empty = [c for c, v in values.items() if not v]
        if empty:
            errors.append(f"row {row_num} ({file_name}): pathogen row is missing {', '.join(empty)}")
            return None
        layer.update({
            "pathogen": values["Pathogen"],
            "ageGroupVal": values["AGE_VAL"],
            "syndromeVal": values["SYNDROME_VAL"],
            "ageGroup": strip_markup(values["AGE_LAB"]),
            "syndrome": strip_markup(values["SYNDROME_LAB"]),
            # Raw labels, only for checking against the point data; removed before writing.
            "_labels": (values["AGE_LAB"], values["SYNDROME_LAB"]),
        })

    for column, field in TEXT_COLUMNS.items():
        value = text(row[column])
        if value is not None:
            layer[field] = value

    kind = "Standard Error" if file_name.endswith("_SE") else "Prevalence" if layer_type == "Pathogen" else "Coverage"
    if layer_type == "Pathogen":
        label_parts = [strip_markup(layer["pathogen"]), layer["ageGroup"], layer["syndrome"]]
    else:
        label_parts = [layer.get("panelSubheading"), layer.get("panelSubheading2")]
    layer["name"] = " – ".join([p for p in label_parts if p] + [kind])
    return layer


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    skip_remote = "--skip-remote-check" in sys.argv
    check_only = "--check" in sys.argv
    excel = args[0] if args else DEFAULT_EXCEL

    rows = load_rows(excel)
    print(f"Read {len(rows)} rows from {excel}")

    errors, warnings = [], []
    layers = [layer for n, row in rows if (layer := build_layer(n, row, errors))]

    for field in ("path", "name"):
        seen = {}
        for layer in layers:
            seen.setdefault(layer[field], []).append(layer["path"])
        for value, paths in seen.items():
            if len(paths) > 1:
                errors.append(f"duplicate {field} {value!r}: {', '.join(paths)}")

    points_file, combos = latest_point_combos()
    for layer in (l for l in layers if l["type"] == "Pathogen"):
        key = (layer["pathogen"], layer["ageGroupVal"], layer["syndromeVal"])
        labels = layer.pop("_labels")
        if key not in combos:
            errors.append(f"{layer['path']}: {key} has no studies in {points_file}")
        elif combos[key] != labels:
            errors.append(f"{layer['path']}: labels {labels} don't match {points_file}'s {combos[key]} "
                          f"for codes {key[1:]}")

    paths = {l["path"] for l in layers}
    for path in sorted(p for p in paths if p.endswith("_Pr.tif")):
        if path[: -len("_Pr.tif")] + "_SE.tif" not in paths:
            warnings.append(f"{path} has no matching _SE raster")

    if skip_remote:
        warnings.append("skipped checking that the rasters load from the live site")
    else:
        print(f"Checking {len(layers)} rasters on {LIVE_RASTER_BASE} ...")
        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = dict(zip([l["path"] for l in layers], pool.map(remote_status, [l["path"] for l in layers])))
        for path, status in sorted(statuses.items()):
            if status not in (200, 206):
                hint = {403: " (permissions: not readable by the web server)",
                        404: " (not found: check File location / File_name against storage)"}.get(status, "")
                errors.append(f"{path}: HTTP {status}{hint}")

    for w in warnings:
        print(f"WARNING: {w}")
    if errors:
        print(f"\n{len(errors)} error(s); nothing was written:")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)

    if check_only:
        print(f"\nAll checks passed for {len(layers)} layers (--check: nothing written).")
        return

    config = {"layers": layers}
    for out in OUTPUT_FILES:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print(f"Wrote {len(layers)} layers to {os.path.relpath(out, REPO)}")

    counts = {t: sum(l["type"] == t for l in layers) for t in FOLDER_TYPES.values()}
    print(f"  ({', '.join(f'{n} {t}' for t, n in counts.items())}; pathogens checked against {points_file})")
    print("\nREMINDER: production reads its own copy. Upload app/src/lib/data/raster-layers-fallback.json to\n"
          "  /standard/Plan-EO_Storage/04_Dashboard_data/02_Rasters/raster-layers.json\n"
          "on RC storage (keep a dated backup of the old one), then re-check the live site.")


if __name__ == "__main__":
    main()
