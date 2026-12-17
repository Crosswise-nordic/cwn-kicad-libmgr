"""Clean-up report for the parts folder: duplicates, nested git clones, leftovers."""

import os
import re
from pathlib import Path

from .catalog import SKIP_DIRS

JUNK_RE = re.compile(r"(\.bak$|\.backup_\d+|-bak$|^_autosave-|^fp-info-cache$|^~.*\.lck$|\.cwn_tmp$|\.part$)", re.I)


def _dir_size(d: Path):
    total, n = 0, 0
    for dp, _dn, fn in os.walk(d):
        for f in fn:
            try:
                total += os.stat(os.path.join(dp, f)).st_size
                n += 1
            except OSError:
                pass
    return total, n


def _is_project(d: Path) -> bool:
    """A KiCad project folder - never reported or removed."""
    try:
        return any(e.name.lower().endswith(".kicad_pro") for e in os.scandir(d))
    except OSError:
        return False


def scan(parts_root: Path, catalog: dict) -> list:
    """Findings: {"kind", "path", "detail", "size", "default"} - default=True means
    'safe to remove, pre-ticked'.

    Only looks inside parts_root. .git folders themselves are never reported, and
    folders holding a KiCad project (*.kicad_pro) are skipped entirely, so a project
    repository that ends up under the parts folder is left alone.
    """
    out = []
    lib_folders = {l["folder"].lower() for l in catalog["libraries"]}
    parts_root = Path(parts_root)

    for dp, dirnames, filenames in os.walk(parts_root):
        d = Path(dp)
        if d != parts_root and _is_project(d):
            dirnames.clear()
            continue
        # nested git clones (not the library folder itself)
        for name in list(dirnames):
            sub = d / name
            if name == ".git":
                dirnames.remove(name)
                continue
            if _is_project(sub):
                dirnames.remove(name)
                continue
            if (sub / ".git").is_dir() and sub.parent != parts_root:
                size, n = _dir_size(sub)
                out.append({"kind": "Nested git clone", "path": sub, "size": size, "default": True,
                            "detail": f"{n} files - a second copy inside another library; "
                                      f"the library itself is kept up to date from GitHub instead"})
                dirnames.remove(name)
            elif name in SKIP_DIRS:
                dirnames.remove(name)
        for f in filenames:
            if JUNK_RE.search(f):
                p = d / f
                out.append({"kind": "Leftover file", "path": p, "size": p.stat().st_size,
                            "default": True, "detail": "backup / temp file"})

    # duplicate footprint folders: same file names + sizes in two places
    sigs = {}
    for dp, dirnames, filenames in os.walk(parts_root):
        dirnames[:] = [n for n in dirnames if n != ".git" and not (Path(dp) / n / ".git").is_dir()
                       and not _is_project(Path(dp) / n)]
        mods = sorted(f for f in filenames if f.lower().endswith(".kicad_mod"))
        if len(mods) < 2:
            continue
        sig = tuple((f, os.stat(os.path.join(dp, f)).st_size) for f in mods)
        sigs.setdefault(sig, []).append(Path(dp))
    for sig, dirs in sigs.items():
        if len(dirs) > 1:
            dirs = sorted(dirs, key=lambda p: (len(p.parts), str(p)))
            for extra in dirs[1:]:
                out.append({"kind": "Duplicate footprints", "path": extra, "size": _dir_size(extra)[0],
                            "default": False, "detail": f"same {len(sig)} footprints as {dirs[0].relative_to(parts_root)}"})

    # folders not in the catalog
    for d in sorted(parts_root.iterdir()) if parts_root.is_dir() else []:
        if d.is_dir() and _is_project(d):
            continue
        if d.is_dir() and not d.name.startswith((".", "_")) and d.name.lower() not in lib_folders:
            out.append({"kind": "Not in catalog", "path": d, "size": _dir_size(d)[0], "default": False,
                        "detail": "folder is not registered as a library (add it on the Libraries page, or remove it)"})
        elif d.is_dir() and d.name.lower() in lib_folders and not any(os.scandir(d)):
            out.append({"kind": "Empty library folder", "path": d, "size": 0, "default": False,
                        "detail": "contains nothing"})
    return out


def recycle(paths_: list, parts_root: Path) -> None:
    """Send files/folders to the Recycle Bin (OneDrive also keeps them in the
    SharePoint recycle bin for 93 days). Refuses anything outside parts_root, the
    parts folder itself, .git folders and KiCad project folders."""
    root = Path(parts_root).resolve()
    for p in paths_:
        rp = Path(p).resolve()
        if root not in rp.parents:
            raise ValueError(f"Refusing to remove {p}: it is not inside the parts folder {root}")
        if rp.name.lower() == ".git" or (rp.is_dir() and _is_project(rp)):
            raise ValueError(f"Refusing to remove {p}: it is a .git folder or a KiCad project")
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    FO_DELETE, FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_SILENT, FOF_NOERRORUI = 3, 0x40, 0x10, 0x4, 0x400
    FOF_WANTNUKEWARNING = 0x4000   # ask before deleting permanently (item too big for the bin)
    src = "\0".join(str(Path(p).resolve()) for p in paths_) + "\0\0"
    op = SHFILEOPSTRUCTW(None, FO_DELETE, src, None,
                         FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_WANTNUKEWARNING | FOF_SILENT | FOF_NOERRORUI,
                         False, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0:
        raise OSError(f"Moving to the Recycle Bin failed (code {rc})")


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
