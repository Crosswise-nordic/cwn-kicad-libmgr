"""New KiCad project from a CrossWise template, ready for Git.

Copies the template folder (like KiCad's "New project from template"), renames the
template's files to the project name and writes a KiCad .gitignore. Projects belong
in a Git repository outside OneDrive/SharePoint: OneDrive and Git both change files
in the folder and get in each other's way.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

from . import paths

GITIGNORE = """# KiCad
*-backups/
*-bak
*.bak
_autosave-*
\\#auto_saved_files\\#
~*.lck
.history/
fp-info-cache
*.kicad_prl
production/
gerbers/
"""

SKIP = {"meta", ".git", "__pycache__"}
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,80}$")


def templates(parts_root: Path = None) -> dict:
    """{name: folder} of the CrossWise templates (folders with a .kicad_pro)."""
    d = paths.kit_dir(parts_root) / "templates"
    out = {}
    if d.is_dir():
        for t in sorted(d.iterdir()):
            if t.is_dir() and t.name != "default" and any(t.glob("*.kicad_pro")):
                out[t.name] = t
    return out


def default_location() -> Path:
    s = paths.load_settings().get("projects_dir")
    return Path(s) if s else Path.home() / "KiCad projects"


def in_onedrive(p: Path) -> bool:
    p = Path(p).resolve()
    roots = [Path(m) for m in paths._onedrive_mounts()]
    share = paths.find_share_root()
    if share:
        roots.append(share)
    return any(r == p or r in p.parents for r in roots) or "onedrive" in str(p).lower()


def git_exe():
    for c in (shutil.which("git"), r"C:\Program Files\Git\cmd\git.exe"):
        if c and Path(c).exists():
            return c
    return None


def create(template: Path, name: str, location: Path, git_init: bool = True, log=print) -> Path:
    if not NAME_RE.match(name):
        raise ValueError("Use letters, digits, space, '_', '-' or '.' in the project name.")
    template = Path(template)
    dest = Path(location) / name
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(f"{dest} already exists and is not empty.")
    old = next(template.glob("*.kicad_pro")).stem
    dest.mkdir(parents=True, exist_ok=True)

    for src in template.rglob("*"):
        rel = src.relative_to(template)
        if rel.parts[0] in SKIP or src.is_dir():
            continue
        parts = list(rel.parts)
        stem, dot, ext = parts[-1].partition(".")
        if stem == old:                       # Template.kicad_pcb -> Name.kicad_pcb (as KiCad does)
            parts[-1] = name + dot + ext
        target = dest.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)

    pro = dest / f"{name}.kicad_pro"
    try:
        data = json.loads(pro.read_text(encoding="utf-8"))
        data.setdefault("meta", {})["filename"] = pro.name
        pro.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass

    gi = dest / ".gitignore"
    extra = []
    if gi.exists():                           # keep template-specific lines we don't already have
        have = set(GITIGNORE.splitlines())
        extra = [l for l in gi.read_text(encoding="utf-8").splitlines() if l.strip() and l not in have]
    gi.write_text(GITIGNORE + ("\n".join(extra) + "\n" if extra else ""), encoding="utf-8", newline="\n")
    log(f"  Created {dest} from template {template.name}", "ok")

    if git_init:
        git = git_exe()
        if git:
            r = subprocess.run([git, "init", "-b", "main", str(dest)], capture_output=True, text=True,
                               creationflags=0x08000000)
            log("  Git repository initialised (no commit yet)" if r.returncode == 0
                else f"  git init failed: {r.stderr.strip()}", "ok" if r.returncode == 0 else "warn")
        else:
            log("  Git not found - install Git for Windows, then run 'git init' in the folder", "warn")
    s = paths.load_settings()
    s["projects_dir"] = str(location)
    paths.save_settings(s)
    return dest
