"""Repair 3D model paths inside existing boards (.kicad_pcb).

A board keeps its own copy of every footprint, including the 3D model path that was
valid on the PC where the part was placed. Fixing the libraries doesn't reach those
copies, so boards from an older PC or KiCad version show parts without 3D bodies.

For every (model "...") in a board:
  - paths that already resolve on this PC with a portable variable are left alone,
  - old variable names become the current ones (${WE_3DMODELS_DIR} -> ${WE_3DMODEL_DIR},
    ${KICAD9_3DMODEL_DIR} -> ${KICAD10_3DMODEL_DIR}),
  - absolute paths from another PC are pointed at the same file in the parts folder
    (${CWN_PARTS}/...), in KiCad's own 3D library, or inside the project (${KIPRJMOD}/...),
  - whatever can't be found is reported and left unchanged.

Boards that are open in KiCad (a ~<name>.kicad_pcb.lck file exists) are skipped,
because KiCad would overwrite the fix when the board is saved.
"""

import os
import re
from pathlib import Path

from . import paths
from .catalog import PARTS_VAR
from .models3d import BUILTIN_3D, VAR_RE, read_refs

ALIASES = {"WE_3DMODELS_DIR": "WE_3DMODEL_DIR"}
SKIP_DIR_NAMES = {".git", ".history", "__pycache__", "node_modules", ".venv", "$recycle.bin"}
SHARE_SPLIT = re.compile(r"[\\/][^\\/]*- Dokumenter[\\/]", re.I)


def board_files(folder: Path, skip=()):
    """All .kicad_pcb files below folder. Only lists folders (no OneDrive downloads)."""
    skip = {Path(s) for s in skip}
    for d, dirs, files in os.walk(folder):
        dp = Path(d)
        dirs[:] = [x for x in dirs
                   if x.lower() not in SKIP_DIR_NAMES and not x.lower().endswith("-backups")
                   and dp / x not in skip]
        for f in files:
            if f.lower().endswith(".kicad_pcb"):
                yield dp / f


def is_open(pcb: Path) -> bool:
    return (pcb.parent / f"~{pcb.name}.lck").exists()


class BoardFixer:
    def __init__(self, parts_root: Path, index, kicad_version: str, model_vars: dict, share_root=None):
        self.root = Path(parts_root)
        self.index = index
        self.share_3d = paths.kicad_share_3d(kicad_version)
        self.cur_var = "KICAD%s_3DMODEL_DIR" % kicad_version.split(".")[0]
        self.vars = {k: Path(v) for k, v in model_vars.items()}
        self.vars[PARTS_VAR] = self.root
        self.share_root = Path(share_root) if share_root else None

    # ── single reference ────────────────────────────────────────────────────

    def _builtin(self, rest: str):
        """rest inside KiCad's 3D library, allowing .wrl <-> .step."""
        stem, ext = os.path.splitext(rest)
        for cand in [rest] + [stem + e for e in (".step", ".wrl", ".stp") if e != ext.lower()]:
            if (self.share_3d / cand).exists():
                return cand
        return None

    def _rel_to_project(self, target: Path, pcb: Path):
        try:
            rel = os.path.relpath(target, pcb.parent)
        except ValueError:          # different drive
            return None
        return "${KIPRJMOD}/" + rel.replace("\\", "/")

    def resolve(self, path: str, pcb: Path):
        """-> ("ok", None) | ("fix", new_path) | ("missing", None)"""
        if path.startswith("kicad-embed://"):
            return "ok", None
        m = VAR_RE.match(path)
        if m:
            var, rest = m.group(1), m.group(2)
            if var in ALIASES and ALIASES[var] in self.vars:
                new = ALIASES[var]
                if (self.vars[new] / rest).exists():
                    return "fix", "${%s}/%s" % (new, rest)
            elif BUILTIN_3D.match(var):
                hit = self._builtin(rest)
                if hit:
                    return ("ok", None) if (hit == rest and var == self.cur_var) else \
                        ("fix", "${%s}/%s" % (self.cur_var, hit))
            elif var == "KIPRJMOD":
                if (pcb.parent / rest).exists():
                    return "ok", None
            elif var in self.vars and (self.vars[var] / rest).exists():
                return "ok", None
        else:
            p = Path(path)
            if not p.is_absolute():
                if (pcb.parent / p).exists():
                    return "ok", None
            elif p.exists():
                # works on this PC; make it portable when it lives in a shared place
                for base, var in ((self.root, PARTS_VAR), (self.share_3d, self.cur_var)):
                    if base in p.parents:
                        return "fix", "${%s}/%s" % (var, p.relative_to(base).as_posix())
                return "ok", None

        # Not found as written: look the file up by name / known locations.
        tail = path.replace("\\", "/")
        if ".3dshapes/" in tail:
            short = "/".join(tail.split("/")[-2:])
            hit = self._builtin(short)
            if hit:
                return "fix", "${%s}/%s" % (self.cur_var, hit)
        hit = self.index.find(path)
        if hit:
            return "fix", "${%s}/%s" % (PARTS_VAR, hit.relative_to(self.root).as_posix())
        # the same SharePoint file under the old site/PC name, e.g.
        # C:\Users\marcl\CrossWise Nordic\Kommunikationswebsted - Dokumenter\ROD_Project\...
        if self.share_root and not m:
            parts = SHARE_SPLIT.split(path, maxsplit=1)
            if len(parts) == 2:
                cand = self.share_root / parts[1].replace("\\", "/")
                if cand.exists():
                    new = self._rel_to_project(cand, pcb)
                    if new:
                        return "fix", new
        return "missing", None

    # ── a whole board ───────────────────────────────────────────────────────

    def analyse(self, pcb: Path) -> dict:
        plan = {"ok": 0, "rewrites": {}, "missing": [], "files": 1}
        _text, refs = read_refs(pcb)
        for raw, path, _quoted in refs:
            state, new = self.resolve(path, pcb)
            if state == "ok":
                plan["ok"] += 1
            elif state == "fix":
                plan["rewrites"].setdefault(pcb, []).append((raw, new))
            else:
                plan["missing"].append((pcb, path))
        return plan
