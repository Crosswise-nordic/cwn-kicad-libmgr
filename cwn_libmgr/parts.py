"""Part data: required symbol fields, Draft/Verified status and the "Library health" check.

Every CrossWise part should carry these symbol fields:
    Manufacturer, MPN, Datasheet, LCSC, Status
Status is "Draft" when a part has been imported but not yet checked, and "Verified"
once footprint and pinout have been checked against the datasheet (optionally with
Verified_By / Verified_Date).

The health check looks at our own libraries (CrossWise_Parts and the company library)
and reports missing/empty fields, Draft parts, Footprint fields that point nowhere, and
footprints without a 3D model or whose 3D file is missing.
"""

import os
import re
import tempfile
from datetime import date
from pathlib import Path

from . import kicad_config, paths
from .catalog import PARTS_VAR
from .importer import children, cli, join_symbol_lib, split_symbol_lib
from .models3d import MODEL_RE, VAR_RE, _unescape

FIELDS = ("Manufacturer", "MPN", "Datasheet", "LCSC", "Status")
DRAFT, VERIFIED = "Draft", "Verified"
OWN_PARTS_FOLDER = "CrossWise_Parts"

# Field names vendors use for the same thing (SamacSys, Ultra Librarian, SnapEDA, Würth, JLC ...)
ALIASES = {
    "Manufacturer": ("Manufacturer", "Manufacturer_Name", "Manufacturer Name", "MANUFACTURER", "MANUFACTURER_NAME",
                     "MF", "Mfr", "Mfr Name", "Mfr. Name", "Vendor"),
    "MPN": ("MPN", "Manufacturer_Part_Number", "Manufacturer Part Number", "MANUFACTURER_PART_NUMBER", "MP",
            "Mfr Part Number", "Mfr. Part #", "Mfr Part #", "PartNumber", "Part Number", "PN"),
    "LCSC": ("LCSC", "LCSC Part", "LCSC Part #", "LCSC Part Number", "LCSC_PART", "LCSC#", "JLCPCB Part #",
             "JLCPCB Part", "JLC"),
    "Datasheet": ("Datasheet", "DATASHEET", "Datasheet URL", "Datasheet-URL", "datasheet"),
}
EMPTY = {"", "~"}

_PROP_RE = re.compile(r'\(property\s+"((?:[^"\\]|\\.)*)"\s+"((?:[^"\\]|\\.)*)"')


def _q(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _unq(s: str) -> str:
    return re.sub(r"\\(.)", r"\1", s)


# ── symbol fields ────────────────────────────────────────────────────────────

def props(block: str) -> dict:
    """{name: (value, start, end)} for the symbol's own properties (not its sub-units)."""
    out = {}
    for s, e in children(block):
        m = _PROP_RE.match(block, s)
        if m:
            out[_unq(m.group(1))] = (_unq(m.group(2)), s, e)
    return out


def values(block: str) -> dict:
    return {k: v[0] for k, v in props(block).items()}


def _new_property(block: str, name: str, value: str) -> str:
    """A hidden property formatted like the symbol's other hidden ones."""
    ps = props(block)
    template = None
    for pref in ("Datasheet", "Description", "Footprint"):
        if pref in ps and re.search(r"\(hide\s+yes\)|\bhide\b", block[ps[pref][1]:ps[pref][2]]):
            template = block[ps[pref][1]:ps[pref][2]]
            break
    if template is None:
        return (f'(property "{_q(name)}" "{_q(value)}"\n\t\t\t(at 0 0 0)\n'
                f'\t\t\t(effects (font (size 1.27 1.27)) (hide yes))\n\t\t)')
    m = _PROP_RE.match(template)
    new = f'(property "{_q(name)}" "{_q(value)}"' + template[m.end():]
    ids = [int(x) for x in re.findall(r"\(id\s+(\d+)\)", block)]
    if ids:                       # pre-KiCad 8 files number their fields
        new = re.sub(r"\(id\s+\d+\)", f"(id {max(ids) + 1})", new, count=1)
    return new


def set_props(block: str, new_values: dict) -> str:
    """Set (or add) properties on one symbol block."""
    for name, value in new_values.items():
        ps = props(block)
        if name in ps:
            _v, s, e = ps[name]
            m = _PROP_RE.match(block, s)
            block = block[:m.start(2)] + _q(value) + block[m.end(2):]
        else:
            last_end = max(e for _v, _s, e in ps.values()) if ps else None
            if last_end is None:
                ins = block.index("\n") if "\n" in block else len(block) - 1
                indent = "\n\t\t"
            else:
                ins = last_end
                line_start = block.rfind("\n", 0, max(s for _v, s, _e in ps.values())) + 1
                indent = "\n" + re.match(r"[ \t]*", block[line_start:]).group(0)
            block = block[:ins] + indent + _new_property(block, name, value) + block[ins:]
    return block


def normalise_import(block: str) -> str:
    """Give an imported symbol our fields: copy what the vendor supplied, Status = Draft."""
    cur = values(block)
    add = {}
    for field in ("Manufacturer", "MPN", "Datasheet", "LCSC"):
        if cur.get(field, "") not in EMPTY:
            continue
        val = next((cur[a] for a in ALIASES[field] if cur.get(a, "") not in EMPTY), "")
        if field == "Datasheet" and field in cur and not val:
            continue                       # keep KiCad's own "~"
        add[field] = val
    add["Status"] = DRAFT
    return set_props(block, add)


# ── reading / writing libraries ─────────────────────────────────────────────

def symbol_files(folder: Path):
    for d, dirs, files in os.walk(folder):
        dirs[:] = [x for x in dirs if x != ".git" and not x.endswith("-backups")]
        for f in files:
            if f.lower().endswith(".kicad_sym"):
                yield Path(d) / f


def update_symbols(sym_file: Path, changes: dict, kicad_version: str, log=print) -> int:
    """changes: {symbol_name: {field: value}}. Backs up, checks with kicad-cli, writes."""
    text = sym_file.read_text(encoding="utf-8")
    header, symbols = split_symbol_lib(text)
    n = 0
    for name, vals in changes.items():
        if name in symbols:
            symbols[name] = set_props(symbols[name], vals)
            n += 1
    if not n:
        return 0
    merged = join_symbol_lib(header, symbols)
    if paths.kicad_cli(kicad_version).exists():
        with tempfile.TemporaryDirectory(prefix="cwn_parts_") as td:
            chk = Path(td) / "check.kicad_sym"
            chk.write_text(merged, encoding="utf-8")
            if not cli(kicad_version, "sym", "upgrade", "--force", "-o", Path(td) / "out.kicad_sym", chk):
                raise ValueError(f"KiCad could not read {sym_file.name} after the change - nothing was written.")
    kicad_config.backup(sym_file)
    tmp = sym_file.with_suffix(".cwn_tmp")
    tmp.write_text(merged, encoding="utf-8", newline="\n")
    os.replace(tmp, sym_file)
    log(f"  Updated {n} symbol(s) in {sym_file.name} (backup in {paths.BACKUP_DIR})", "ok")
    return n


def verify(sym_file: Path, names: list, kicad_version: str, fields: dict = None, by: str = "", log=print) -> int:
    """Mark symbols Verified. fields: extra values to set (e.g. MPN typed in the dialog)."""
    vals = {k: v for k, v in (fields or {}).items() if k in FIELDS}
    vals["Status"] = VERIFIED
    if by:
        vals["Verified_By"] = by
        vals["Verified_Date"] = date.today().isoformat()
    return update_symbols(sym_file, {n: dict(vals) for n in names}, kicad_version, log)


# ── resolving footprints and 3D files like KiCad does ───────────────────────

class Resolver:
    def __init__(self, kicad_version: str, parts_root: Path):
        major = kicad_version.split(".")[0]
        share = paths.kicad_bin(kicad_version).parent / "share" / "kicad"
        self.vars = {}
        for n in range(6, int(major) + 1):
            self.vars[f"KICAD{n}_FOOTPRINT_DIR"] = str(share / "footprints")
            self.vars[f"KICAD{n}_SYMBOL_DIR"] = str(share / "symbols")
            self.vars[f"KICAD{n}_3DMODEL_DIR"] = str(share / "3dmodels")
            self.vars[f"KICAD{n}_TEMPLATE_DIR"] = str(share / "template")
        self.vars.update(paths.load_settings().get("model_vars", {}))
        self.vars.update(kicad_config.effective_env_vars(kicad_version, [PARTS_VAR, "CROSSWISE_LIB"]))
        self.vars[PARTS_VAR] = str(parts_root)      # check the folder the manager is pointed at
        self.vars.setdefault("CROSSWISE_LIB", str(paths.kit_dir(parts_root) / "library"))
        self.fp_libs = {}
        self.local_libs = {}        # .pretty folders in the checked libraries, by folder name
        self._load_table(paths.kicad_cfg_dir(kicad_version) / "fp-lib-table", 0)

    def expand(self, s: str):
        """None when a variable is unknown (e.g. ${KIPRJMOD} outside a project)."""
        unknown = []

        def rep(m):
            v = self.vars.get(m.group(1))
            if v is None:
                unknown.append(m.group(1))
                return m.group(0)
            return v.replace("\\", "/")
        out = re.sub(r"\$\{([A-Za-z0-9_]+)\}", rep, s)
        return None if unknown else Path(out)

    def _load_table(self, path: Path, depth: int):
        if depth > 3:
            return
        for e in kicad_config.read_lib_table(path):
            uri = self.expand(e.get("uri", ""))
            if uri is None:
                continue
            if e.get("type", "").lower() == "table":
                self._load_table(uri, depth + 1)
            else:
                self.fp_libs.setdefault(e["name"], uri)

    def footprint(self, ref: str):
        """-> (Path or None, problem or None)"""
        if not ref or ref in EMPTY:
            return None, "no footprint"
        if ":" not in ref:
            return None, f"footprint '{ref}' has no library name"
        nick, name = ref.split(":", 1)
        lib = self.fp_libs.get(nick)
        if lib is None:
            local = self.local_libs.get(nick)
            if local is not None and (local / f"{name}.kicad_mod").exists():
                return local / f"{name}.kicad_mod", \
                    f"footprint library '{nick}' is not in KiCad yet - click Set up and sync this PC"
            return None, f"footprint library '{nick}' is not in KiCad's table"
        f = lib / f"{name}.kicad_mod"
        return (f, None) if f.exists() else (None, f"footprint '{ref}' not found")

    def model_problems(self, fp_file: Path) -> list:
        try:
            text = fp_file.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            return [f"can't read footprint ({e})"]
        refs = [_unescape(m.group(1) if m.group(1) is not None else m.group(2)) for m in MODEL_RE.finditer(text)]
        if not refs:
            # logos, test points etc. aren't real components and need no 3D body
            attr = re.search(r"\(attr\b[^)]*\)", text)
            if (attr and re.search(r"\b(board_only|exclude_from_bom)\b", attr.group(0))) or "(pad " not in text:
                return []
            return ["footprint has no 3D model"]
        out = []
        for r in refs:
            if r.startswith("kicad-embed://") or r.startswith("${KIPRJMOD}"):
                continue
            p = self.expand(r)
            if p is None:
                m = VAR_RE.match(r)
                out.append(f"3D path uses unknown variable ${{{m.group(1) if m else '?'}}}: {r}")
            elif not p.is_absolute():
                out.append(f"3D path is relative: {r}")
            elif not p.exists():
                out.append(f"3D file missing: {r}")
        return out


# ── the health check ─────────────────────────────────────────────────────────

def default_targets(parts_root: Path) -> list:
    """(label, folder) of our own libraries."""
    out = []
    own = parts_root / OWN_PARTS_FOLDER
    if own.is_dir():
        out.append((OWN_PARTS_FOLDER, own))
    company = paths.kit_dir(parts_root) / "library"
    if company.is_dir():
        out.append(("CrossWise (company library)", company))
    return out


def scan(parts_root: Path, kicad_version: str, targets: list = None, progress=None) -> list:
    """Rows: {"lib", "kind", "name", "file", "status", "problems", "fields"} for parts with problems
    or not yet Verified."""
    targets = targets if targets is not None else default_targets(parts_root)
    res = Resolver(kicad_version, parts_root)
    rows, seen_fp = [], set()
    for _label, folder in targets:
        for pretty in Path(folder).rglob("*.pretty"):
            res.local_libs.setdefault(pretty.stem, pretty)
    for label, folder in targets:
        for sf in symbol_files(folder):
            try:
                _h, symbols = split_symbol_lib(sf.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError) as e:
                rows.append({"lib": label, "kind": "file", "name": sf.name, "file": sf, "status": "",
                             "problems": [f"can't read ({e})"], "fields": {}})
                continue
            for name, block in symbols.items():
                v = values(block)
                if v.get("Reference", "").startswith("#"):
                    continue                        # power / flag symbols
                problems = []
                status = v.get("Status", "").strip()
                for f in FIELDS:
                    if f not in v:
                        problems.append(f"{f} field missing")
                    elif v[f].strip() in EMPTY:
                        problems.append(f"{f} empty")
                ds = v.get("Datasheet", "").strip()
                if ds not in EMPTY and (" " in ds or not re.match(r"(https?://|file:|[A-Za-z]:[\\/]|\$\{)", ds)):
                    problems.append(f"Datasheet doesn't look like a link: {ds}")
                if status.lower() == DRAFT.lower():
                    problems.insert(0, "Draft - not verified yet")
                fp_file, fp_problem = res.footprint(v.get("Footprint", ""))
                if fp_problem:
                    problems.append(fp_problem)
                if fp_file:
                    seen_fp.add(fp_file.resolve())
                    problems += res.model_problems(fp_file)
                if problems or status.lower() != VERIFIED.lower():
                    rows.append({"lib": label, "kind": "symbol", "name": name, "file": sf, "status": status,
                                 "problems": problems, "fields": v})
        # footprints that no symbol above uses
        for d, dirs, files in os.walk(folder):
            dirs[:] = [x for x in dirs if x != ".git" and not x.endswith("-backups")]
            for f in files:
                if not f.lower().endswith(".kicad_mod"):
                    continue
                fp = Path(d) / f
                if fp.resolve() in seen_fp:
                    continue
                problems = res.model_problems(fp)
                if problems:
                    rows.append({"lib": label, "kind": "footprint", "name": fp.stem, "file": fp, "status": "",
                                 "problems": problems, "fields": {}})
    return rows


def summary(rows: list) -> str:
    syms = [r for r in rows if r["kind"] == "symbol"]
    drafts = sum(1 for r in syms if r["status"].lower() == DRAFT.lower())
    bad = sum(1 for r in rows if r["problems"])
    return (f"{bad} part(s) with problems, {drafts} Draft part(s), "
            f"{sum(1 for r in rows if r['kind'] == 'footprint')} footprint(s) with 3D problems")
