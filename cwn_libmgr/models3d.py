"""3D model path checking and repair.

Footprints point at their 3D model with (model "<path>").  Paths come in many
flavours: ${SOME_VAR}/..., absolute paths from somebody's old PC, or KiCad
built-ins like ${KICAD8_3RD_PARTY}/....  For each library we:

  1. keep references that already resolve,
  2. for custom variables (e.g. ${WE_3DMODEL_DIR}) work out which folder they
     must point at and set that variable - no file edits needed,
  3. rewrite everything else to ${CWN_PARTS}/<folder>/<file> when the model
     file exists somewhere in the parts folder (matched by file name),
  4. report what is still missing.
"""

import os
import re
import zipfile
from datetime import datetime
from pathlib import Path

from . import paths
from .catalog import MODEL_EXTS, PARTS_VAR, walk

MODEL_RE = re.compile(r'\(model\s+(?:"((?:[^"\\]|\\.)*)"|([^\s()"]+))')
VAR_RE = re.compile(r"^\$\{([A-Za-z0-9_]+)\}[/\\]?(.*)$")
BUILTIN_3D = re.compile(r"^KICAD\d*_3DMODEL_DIR$")
BUILTIN_OTHER = re.compile(r"^(KIPRJMOD|KICAD\d*_3RD_PARTY|KICAD_USER_.*)$")


def _unescape(s: str) -> str:
    return s.replace("\\\\", "\\").replace('\\"', '"')


def _escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


class ModelIndex:
    """All 3D files under the parts root, by lower-case file name and stem."""

    def __init__(self, parts_root: Path):
        self.root = parts_root
        self.by_name, self.by_stem = {}, {}
        self.rel_lower = {}     # lower posix rel path -> real Path
        for d, _dirs, files in walk(parts_root):
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                if ext in MODEL_EXTS:
                    p = d / f
                    self.by_name.setdefault(f.lower(), []).append(p)
                    self.by_stem.setdefault(os.path.splitext(f)[0].lower(), []).append(p)
                    self.rel_lower[p.relative_to(parts_root).as_posix().lower()] = p

    def find(self, filename: str, prefer: Path = None):
        name = filename.replace("\\", "/").rsplit("/", 1)[-1]
        cands = self.by_name.get(name.lower())
        if not cands:
            # same model in another format (.wrl referenced but only .step shipped, etc.)
            cands = [p for p in self.by_stem.get(os.path.splitext(name)[0].lower(), [])
                     if p.suffix.lower() in (".step", ".stp", ".wrl")]
        if not cands:
            return None
        if prefer:
            local = [p for p in cands if prefer in p.parents]
            if local:
                cands = local
        # prefer STEP over WRL
        cands = sorted(cands, key=lambda p: (p.suffix.lower() not in (".step", ".stp"), len(str(p))))
        return cands[0]

    def resolve_suffix(self, rest: str, within: Path):
        """Folders D (inside `within`) such that D/rest is a known model file."""
        rest_l = rest.replace("\\", "/").strip("/").lower()
        out = []
        for name in (rest_l.rsplit("/", 1)[-1],):
            for p in self.by_name.get(name, []):
                if within not in p.parents:
                    continue
                pl = p.as_posix().lower()
                if pl.endswith("/" + rest_l):
                    out.append(Path(p.as_posix()[: len(pl) - len(rest_l) - 1]))
        return out


def footprint_files(folder: Path):
    for d, _dirs, files in walk(folder):
        for f in files:
            if f.lower().endswith(".kicad_mod"):
                yield d / f


def read_refs(fp: Path):
    try:
        text = fp.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, []
    refs = []
    for m in MODEL_RE.finditer(text):
        raw = m.group(1) if m.group(1) is not None else m.group(2)
        refs.append((raw, _unescape(raw), m.group(1) is not None))
    return text, refs


def analyse(parts_root: Path, lib_folder: Path, index: ModelIndex, kicad_version: str,
            known_vars: dict, files=None) -> dict:
    """Work out what to do for one library. Nothing is written.

    known_vars: variables already decided (shared across libraries, updated here).
    Returns {"ok", "vars": {VAR: Path}, "rewrites": {fp: [(raw, new)]}, "missing": [(fp, path)]}
    """
    builtin_3d = paths.kicad_share_3d(kicad_version)
    cur_var = "KICAD%s_3DMODEL_DIR" % kicad_version.split(".")[0]
    plan ={"ok": 0, "vars": {}, "rewrites": {}, "missing": [], "files": 0}
    custom = {}   # var -> list of (fp, raw, rest)
    pending = []  # (fp, raw, path) needing a by-name lookup

    for fp in (files if files is not None else footprint_files(lib_folder)):
        plan["files"] += 1
        _text, refs = read_refs(fp)
        for raw, path, _quoted in refs:
            m = VAR_RE.match(path)
            if m:
                var, rest = m.group(1), m.group(2)
                if var == PARTS_VAR:
                    if (parts_root / rest).exists():
                        plan["ok"] += 1
                    else:
                        pending.append((fp, raw, path))
                elif BUILTIN_3D.match(var):
                    # KiCad's own 3D library. Use this KiCad version's variable, and
                    # the .step file when an old .wrl reference no longer ships.
                    hit = None
                    stem, ext = os.path.splitext(rest)
                    for cand in [rest] + [stem + e for e in (".step", ".wrl", ".stp") if e != ext.lower()]:
                        if (builtin_3d / cand).exists():
                            hit = cand
                            break
                    if hit == rest and var == cur_var:
                        plan["ok"] += 1
                    elif hit:
                        plan["rewrites"].setdefault(fp, []).append((raw, "${%s}/%s" % (cur_var, hit)))
                    else:
                        pending.append((fp, raw, path))
                elif var == "KIPRJMOD":
                    plan["ok"] += 1        # project-relative; can't check here
                elif BUILTIN_OTHER.match(var):
                    pending.append((fp, raw, path))
                else:
                    custom.setdefault(var, []).append((fp, raw, rest))
            else:
                p = Path(path)
                if p.is_absolute() and p.exists() and parts_root not in p.parents:
                    plan["ok"] += 1       # e.g. a model inside the KiCad install
                else:
                    pending.append((fp, raw, path))

    # custom variables: vote for the folder that makes most references resolve
    for var, items in custom.items():
        target = known_vars.get(var)
        if target is None:
            votes = {}
            for _fp, _raw, rest in items:
                for d in index.resolve_suffix(rest, lib_folder):
                    votes[d] = votes.get(d, 0) + 1
            if votes:
                best = max(votes, key=votes.get)
                if votes[best] >= max(1, len(items) // 3):
                    target = best
                    known_vars[var] = best
                    plan["vars"][var] = best
        for fp, raw, rest in items:
            if target is not None and (Path(target) / rest).exists():
                plan["ok"] += 1
            else:
                pending.append((fp, raw, "${%s}/%s" % (var, rest)))

    for fp, raw, path in pending:
        hit = index.find(path, prefer=lib_folder)
        if hit:
            new = "${%s}/%s" % (PARTS_VAR, hit.relative_to(parts_root).as_posix())
            plan["rewrites"].setdefault(fp, []).append((raw, new))
        else:
            plan["missing"].append((fp, path))
    return plan


def apply_rewrites(plan: dict, log=print, backup_zip: Path = None, what="footprint file(s)") -> int:
    """Edit footprint/board files. Originals go into a ZIP backup first."""
    if not plan["rewrites"]:
        return 0
    backup_zip = backup_zip or (paths.BACKUP_DIR / datetime.now().strftime("%Y%m%d_%H%M%S")
                                / "footprints_before_3d_fix.zip")
    backup_zip.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(backup_zip, "a", zipfile.ZIP_DEFLATED) as z:
        for fp, changes in plan["rewrites"].items():
            text = fp.read_text(encoding="utf-8", errors="replace")
            try:
                z.write(fp, arcname=str(fp).replace(":", ""))
            except Exception:
                pass
            new_text = text
            for raw, new in changes:
                new_text = re.sub(r'\(model\s+"?' + re.escape(raw) + r'"?',
                                  lambda _m, new=new: '(model "' + _escape(new) + '"', new_text, count=1)
            if new_text != text:
                tmp = fp.with_suffix(".cwn_tmp")
                tmp.write_text(new_text, encoding="utf-8", newline="\n")
                os.replace(tmp, fp)
                n += 1
    log(f"    Fixed 3D paths in {n} {what} (backup: {backup_zip})", "ok")
    return n
