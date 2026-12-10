"""The shared library catalog (cwn_libraries.json in the parts root) and folder scanning.

Every library is one folder directly inside the parts root.  The catalog says
where each folder comes from (GitHub repo or local/ZIP imports) and whether it
is enabled.  Library-table URIs are written as ${CWN_PARTS}/<folder>/..., so
they work on every PC no matter where SharePoint is synced.
"""

import json
import os
import re
from datetime import datetime
from pathlib import Path

from . import paths

PARTS_VAR = "CWN_PARTS"
MODEL_EXTS = {".step", ".stp", ".wrl", ".wrz", ".stpz", ".igs", ".iges"}
SKIP_DIRS = {".git", ".github", "__pycache__", ".vscode", "node_modules", "_trash", "docs"}

PRESETS = [
    {"id": "wurth", "name": "Würth Elektronik", "folder": "Wuerth elektronik",
     "source": {"type": "github", "repo": "WurthElektronik/KiCad-Library"}},
    {"id": "espressif", "name": "Espressif (ESP32 modules)", "folder": "Espressif",
     "source": {"type": "github", "repo": "espressif/kicad-libraries"}},
    {"id": "seeed-opl", "name": "Seeed Studio OPL", "folder": "Seeed OPL",
     "source": {"type": "github", "repo": "Seeed-Studio/OPL_Kicad_Library"}},
    {"id": "jlcpcb", "name": "JLCPCB basic/extended parts", "folder": "JLCPCB",
     "source": {"type": "github", "repo": "CDFER/JLCPCB-Kicad-Library"}},
    {"id": "sparkfun", "name": "SparkFun", "folder": "SparkFun",
     "source": {"type": "github", "repo": "sparkfun/SparkFun-KiCad-Libraries"}},
    {"id": "digikey", "name": "Digi-Key", "folder": "DigiKey",
     "source": {"type": "github", "repo": "Digi-Key/digikey-kicad-library"}},
]


# ── catalog file ─────────────────────────────────────────────────────────────

def catalog_path(parts_root: Path) -> Path:
    return parts_root / paths.CATALOG_NAME


def load_catalog(parts_root: Path) -> dict:
    p = catalog_path(parts_root)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data.setdefault("libraries", [])
            return data
        except Exception:
            pass
    return seed_catalog(parts_root)


def save_catalog(parts_root: Path, cat: dict):
    cat["updated"] = datetime.now().isoformat(timespec="seconds")
    p = catalog_path(parts_root)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cat, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "lib"


def seed_catalog(parts_root: Path) -> dict:
    """First run: one entry per existing folder, GitHub source where we recognise it."""
    libs = []
    known = {p["folder"].lower(): p for p in PRESETS}
    if parts_root.is_dir():
        for d in sorted(parts_root.iterdir()):
            if not d.is_dir() or d.name.startswith((".", "_")) or d.name in SKIP_DIRS \
                    or d.name.lower() in ("test", "tmp", "temp", "old"):
                continue   # scratch folders: the Clean up page lists them instead
            preset = known.get(d.name.lower())
            if preset:
                libs.append(dict(preset, enabled=True))
            else:
                libs.append({"id": slug(d.name), "name": d.name, "folder": d.name,
                             "source": {"type": "local"}, "enabled": True})
    have = {l["folder"].lower() for l in libs}
    if "espressif" not in have:
        libs.append(dict(PRESETS[1], enabled=True))
    return {"version": 1, "libraries": libs}


def find_lib(cat: dict, lib_id: str):
    return next((l for l in cat["libraries"] if l["id"] == lib_id), None)


def unique_id(cat: dict, base: str) -> str:
    ids = {l["id"] for l in cat["libraries"]}
    i, cand = 2, base
    while cand in ids:
        cand = f"{base}-{i}"
        i += 1
    return cand


# ── scanning ─────────────────────────────────────────────────────────────────

def walk(root: Path):
    """os.walk that skips junk folders and nested git clones (those are duplicates
    the clean-up page reports). Never opens files, so OneDrive on-demand files
    are not downloaded."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.startswith(".")
                       and not os.path.isdir(os.path.join(dirpath, d, ".git"))]
        yield Path(dirpath), dirnames, filenames


def scan_library(folder: Path) -> dict:
    """Footprint libs (dirs holding .kicad_mod), symbol files, 3D files."""
    fp_dirs, syms, models = [], [], []
    if folder.is_dir():
        for d, _dirs, files in walk(folder):
            if any(f.lower().endswith(".kicad_mod") for f in files):
                fp_dirs.append(d)
            for f in files:
                fl = f.lower()
                if fl.endswith(".kicad_sym"):
                    syms.append(d / f)
                elif os.path.splitext(fl)[1] in MODEL_EXTS:
                    models.append(d / f)
    return {"fp_dirs": sorted(fp_dirs), "symbols": sorted(syms), "models": models}


_GENERIC = {"footprints", "footprint", "symbols", "symbol", "library", "lib", "libs", "parts", "kicad"}


def _clean(s: str) -> str:
    s = re.sub(r"[\s:/\\]+", "_", s.strip())
    return re.sub(r"_+", "_", s).strip("_")


def nickname(lib: dict, item: Path) -> str:
    stem = item.stem if item.suffix.lower() in (".pretty", ".kicad_sym") else item.name
    base = _clean(stem)
    generic = base.lower() in _GENERIC or re.fullmatch(r"[\d_\-]+", base) is not None
    prefix = lib.get("prefix", "")
    if generic:
        base = _clean(lib["folder"]) + "_" + base
    return prefix + base


def desired_entries(parts_root: Path, cat: dict, kind: str, scans: dict = None, log=print) -> list:
    """Table rows for all enabled libraries. kind 'fp' or 'sym'."""
    rows, seen = [], {}
    for lib in cat["libraries"]:
        if not lib.get("enabled", True):
            continue
        folder = parts_root / lib["folder"]
        sc = (scans or {}).get(lib["id"]) or scan_library(folder)
        items = sc["fp_dirs"] if kind == "fp" else sc["symbols"]
        for it in items:
            nick = nickname(lib, it)
            if nick in seen:
                alt = f"{nick}_{_clean(lib['folder'])}"
                log(f"    ! nickname '{nick}' used twice ({seen[nick]} and {lib['name']}); "
                    f"using '{alt}'", "warn")
                nick = alt
            seen[nick] = lib["name"]
            rel = it.relative_to(parts_root).as_posix()
            rows.append({"name": nick, "uri": "${%s}/%s" % (PARTS_VAR, rel), "descr": lib["name"]})
    return rows
