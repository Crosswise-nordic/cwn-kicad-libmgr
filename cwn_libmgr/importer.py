"""Import KiCad parts from ZIP files (SamacSys / Ultra Librarian / SnapEDA /
Würth single-part downloads, or whole library ZIPs).

* A ZIP holding a whole library (several symbol files or a big footprint
  folder) is unpacked as its own library folder.
* A ZIP holding one or a few parts is merged into a library you pick:
    <folder>/<name>.kicad_sym   symbols are added (same name -> replaced)
    <folder>/<name>.pretty      footprints
    <folder>/<name>.3dshapes    3D models, linked from the footprint via ${CWN_PARTS}
  and each symbol's Footprint field is pointed at the imported footprint.
Old KiCad 5 files are converted with kicad-cli first.
"""

import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from . import paths
from .catalog import MODEL_EXTS, PARTS_VAR, nickname

NO_WINDOW = 0x08000000


# ── tiny s-expression helpers ────────────────────────────────────────────────

def _match_paren(text: str, i: int) -> int:
    """Index of the ')' closing the '(' at i."""
    depth, in_str, n = 0, False, len(text)
    while i < n:
        c = text[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError("unbalanced parentheses")


def children(text: str):
    """Top-level child lists of the root list, as (start, end) spans."""
    root = text.index("(")
    end = _match_paren(text, root)
    i = text.index("(", root + 1) if "(" in text[root + 1:end] else end
    spans = []
    while i < end:
        if text[i] == "(":
            j = _match_paren(text, i)
            spans.append((i, j + 1))
            i = j + 1
        else:
            i += 1
    return spans


def split_symbol_lib(text: str):
    """-> (header_items[str], symbols{name: block})"""
    header, symbols = [], {}
    for s, e in children(text):
        block = text[s:e]
        m = re.match(r'\(symbol\s+"((?:[^"\\]|\\.)*)"', block)
        if m:
            symbols[m.group(1)] = block
        else:
            header.append(block)
    return header, symbols


def lib_version(text: str) -> int:
    m = re.search(r"\(version\s+(\d+)\)", text)
    return int(m.group(1)) if m else 0


def join_symbol_lib(header: list, symbols: dict) -> str:
    out = ["(kicad_symbol_lib"]
    out += ["\t" + h for h in header]
    out += ["\t" + b for b in symbols.values()]
    out.append(")")
    return "\n".join(out) + "\n"


# ── kicad-cli ────────────────────────────────────────────────────────────────

def cli(version: str, *args) -> bool:
    exe = paths.kicad_cli(version)
    if not exe.exists():
        return False
    r = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True, creationflags=NO_WINDOW)
    return r.returncode == 0


def upgrade_sym(version: str, src: Path, dst: Path) -> Path:
    return dst if cli(version, "sym", "upgrade", "--force", "-o", dst, src) and dst.exists() else src


# ── inspect ──────────────────────────────────────────────────────────────────

def inspect_zip(zip_path: Path) -> dict:
    with zipfile.ZipFile(zip_path) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
    syms = [n for n in names if n.lower().endswith(".kicad_sym")]
    legacy = [n for n in names if n.lower().endswith(".lib")]
    mods = [n for n in names if n.lower().endswith(".kicad_mod")]
    models = [n for n in names if os.path.splitext(n)[1].lower() in MODEL_EXTS]
    per_dir = {}
    for m in mods:
        per_dir[m.rsplit("/", 1)[0] if "/" in m else ""] = per_dir.get(m.rsplit("/", 1)[0] if "/" in m else "", 0) + 1
    big_fp_dir = max(per_dir.values(), default=0) >= 15
    kind = "library" if (len(syms) >= 3 or big_fp_dir) else "parts"
    return {"kind": kind, "symbols": syms, "legacy": legacy, "footprints": mods, "models": models}


# ── import ───────────────────────────────────────────────────────────────────

def import_zip(zip_path: Path, parts_root: Path, lib: dict, kicad_version: str, log=print,
               as_library: bool = None) -> dict:
    info = inspect_zip(zip_path)
    kind = info["kind"] if as_library is None else ("library" if as_library else "parts")
    if not (info["symbols"] or info["legacy"] or info["footprints"] or info["models"]):
        raise ValueError("No KiCad files (.kicad_sym / .kicad_mod / 3D models) found in this ZIP.")
    folder = parts_root / lib["folder"]
    if kind == "library":
        return _import_library(zip_path, folder, log)
    return _import_parts(zip_path, parts_root, folder, lib, info, kicad_version, log)


def _extract(z: zipfile.ZipFile, name: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with z.open(name) as s, open(dest, "wb") as d:
        shutil.copyfileobj(s, d)
    return dest


def _import_library(zip_path: Path, folder: Path, log) -> dict:
    keep = {".kicad_sym", ".kicad_mod"} | MODEL_EXTS
    n = 0
    with zipfile.ZipFile(zip_path) as z:
        names = [i for i in z.namelist() if not i.endswith("/")]
        tops = {i.split("/", 1)[0] for i in names}
        strip = len(tops) == 1 and all("/" in i for i in names)
        for name in names:
            if os.path.splitext(name)[1].lower() not in keep:
                continue
            rel = name.split("/", 1)[1] if strip else name
            target = (folder / rel).resolve()
            if folder.resolve() not in target.parents:
                continue
            _extract(z, name, target)
            n += 1
    log(f"  Unpacked {n} file(s) into {folder.name}/", "ok")
    return {"kind": "library", "files": n}


def _safe_name(s: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "_", s).strip() or "part"


def _import_parts(zip_path, parts_root, folder, lib, info, kver, log) -> dict:
    base = re.sub(r"[^\w\-]+", "_", lib["folder"]).strip("_")
    pretty = folder / f"{base}.pretty"
    shapes = folder / f"{base}.3dshapes"
    sym_file = folder / f"{base}.kicad_sym"
    fp_nick = nickname(lib, pretty)
    result = {"kind": "parts", "symbols": [], "footprints": [], "models": []}

    with tempfile.TemporaryDirectory(prefix="cwn_import_") as td:
        td = Path(td)
        with zipfile.ZipFile(zip_path) as z:
            # 3D models
            model_map = {}
            for name in info["models"]:
                fn = _safe_name(name.rsplit("/", 1)[-1])
                _extract(z, name, shapes / fn)
                model_map[fn.lower()] = fn
                model_map.setdefault(os.path.splitext(fn)[0].lower(), fn)
                result["models"].append(fn)

            # footprints (upgraded to the current format by kicad-cli when possible)
            if info["footprints"]:
                src = td / "in.pretty"
                for name in info["footprints"]:
                    _extract(z, name, src / _safe_name(name.rsplit("/", 1)[-1]))
                out = td / "out.pretty"
                if cli(kver, "fp", "upgrade", "--force", "-o", out, src) and any(out.glob("*.kicad_mod")):
                    src = out
                pretty.mkdir(parents=True, exist_ok=True)
                for f in sorted(src.glob("*.kicad_mod")):
                    text = f.read_text(encoding="utf-8", errors="replace")
                    m = re.match(r'\s*\((?:footprint|module)\s+(?:"((?:[^"\\]|\\.)*)"|([^\s()]+))', text)
                    fname = (m.group(1) or m.group(2)) if m else f.stem
                    text = _link_model(text, fname, model_map, lib["folder"], base)
                    (pretty / f"{_safe_name(fname)}.kicad_mod").write_text(text, encoding="utf-8")
                    result["footprints"].append(fname)

            # symbols
            sym_srcs = [_extract(z, n, td / "sym" / f"{i}.kicad_sym") for i, n in enumerate(info["symbols"])]
            if not sym_srcs:
                for i, n in enumerate(info["legacy"]):
                    p = _extract(z, n, td / "legacy" / _safe_name(n.rsplit("/", 1)[-1]))
                    dcm = n[:-4] + ".dcm"
                    if dcm in z.namelist():
                        _extract(z, dcm, p.with_suffix(".dcm"))
                    conv = upgrade_sym(kver, p, td / "sym" / f"legacy{i}.kicad_sym")
                    if conv != p:
                        sym_srcs.append(conv)

        from .parts import normalise_import       # late import: parts imports this module
        incoming = {}
        newest = 0
        for s in sym_srcs:
            up = upgrade_sym(kver, s, s.with_name(s.stem + "_up.kicad_sym"))
            text = up.read_text(encoding="utf-8", errors="replace")
            newest = max(newest, lib_version(text))
            _h, syms = split_symbol_lib(text)
            for name, block in syms.items():
                # our fields (Manufacturer, MPN, Datasheet, LCSC) from the vendor's, Status = Draft
                incoming[name] = normalise_import(_link_footprint(block, result["footprints"], fp_nick))

        if incoming:
            if sym_file.exists():
                cur = sym_file.read_text(encoding="utf-8", errors="replace")
                if lib_version(cur) < newest:
                    cur = upgrade_sym(kver, sym_file, td / "target_up.kicad_sym").read_text(encoding="utf-8")
                header, symbols = split_symbol_lib(cur)
            else:
                header, symbols = [f"(version {newest or 20241209})", '(generator "cwn_libmgr")'], {}
            for name, block in incoming.items():
                if name in symbols:
                    log(f"    ~ symbol {name} replaced", "muted")
                symbols[name] = block
                result["symbols"].append(name)
            merged = join_symbol_lib(header, symbols)
            check = td / "check.kicad_sym"
            check.write_text(merged, encoding="utf-8")
            if paths.kicad_cli(kver).exists() and not cli(kver, "sym", "upgrade", "--force", "-o",
                                                          td / "check_out.kicad_sym", check):
                raise ValueError("KiCad could not read the merged symbol library - nothing was written.")
            if sym_file.exists():
                from .kicad_config import backup
                backup(sym_file)
            folder.mkdir(parents=True, exist_ok=True)
            sym_file.write_text(merged, encoding="utf-8")

    log(f"  Imported into {lib['folder']}: {len(result['symbols'])} symbol(s), "
        f"{len(result['footprints'])} footprint(s), {len(result['models'])} 3D model(s)", "ok")
    for n in result["symbols"]:
        log(f"    + symbol {n} (Status: Draft - check it against the datasheet, then mark it Verified)")
    for n in result["footprints"]:
        log(f"    + footprint {fp_nick}:{n}")
    return result


def _model_uri(folder_name: str, base: str, fn: str) -> str:
    return "${%s}/%s/%s.3dshapes/%s" % (PARTS_VAR, folder_name, base, fn)


def _link_model(text: str, fname: str, model_map: dict, folder_name: str, base: str) -> str:
    """Point (model ...) at the imported 3D file; add one if the footprint has none."""
    if not model_map:
        return text
    files = sorted(set(model_map.values()))

    def repl(m):
        old = (m.group(1) or m.group(2) or "").replace("\\\\", "\\")
        leaf = re.split(r"[/\\]", old)[-1]
        hit = model_map.get(leaf.lower()) or model_map.get(os.path.splitext(leaf)[0].lower())
        if not hit and len(files) == 1:
            hit = files[0]
        return f'(model "{_model_uri(folder_name, base, hit)}"' if hit else m.group(0)

    new, n = re.subn(r'\(model\s+(?:"((?:[^"\\]|\\.)*)"|([^\s()"]+))', repl, text)
    if n:
        return new
    hit = model_map.get(fname.lower()) or (files[0] if len(files) == 1 else None)
    if not hit:
        return text
    block = (f'\t(model "{_model_uri(folder_name, base, hit)}"\n'
             f"\t\t(offset (xyz 0 0 0))\n\t\t(scale (xyz 1 1 1))\n\t\t(rotate (xyz 0 0 0))\n\t)\n")
    end = text.rstrip().rfind(")")
    return text[:end] + block + text[end:]


def _link_footprint(block: str, footprints: list, fp_nick: str) -> str:
    m = re.search(r'\(property\s+"Footprint"\s+"((?:[^"\\]|\\.)*)"', block)
    if not m or not footprints:
        return block
    cur = m.group(1)
    leaf = cur.split(":", 1)[-1]
    target = next((f for f in footprints if f == leaf), None)
    if target is None and len(footprints) == 1:
        target = footprints[0]
    if target is None:
        return block
    new = f"{fp_nick}:{target}".replace('"', '\\"')
    return block[:m.start(1)] + new + block[m.end(1):]
