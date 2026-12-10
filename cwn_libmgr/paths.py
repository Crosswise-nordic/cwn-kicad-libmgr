"""Locations: KiCad installs, KiCad config, the shared parts folder, per-user settings."""

import json
import os
import re
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent            # .../cwn_libmgr
MANAGER_DIR = APP_DIR.parent                          # folder holding run_libmgr.pyw
ASSETS = APP_DIR / "assets"
# Installed through KiCad's Plugin and Content Manager (…/3rdparty/plugins/…)?
PCM_INSTALL = "3rdparty" in MANAGER_DIR.parts

SHARE_LIBRARY = "CrossWise Nordic - Dokumenter"   # the synced SharePoint document library
KIT_REL = Path("KiCAD_template") / "CrossWise_KiCad"
PARTS_REL = Path("KiCAD_parts")

USER_DIR = Path(os.environ.get("APPDATA", Path.home())) / "CrossWiseLibMgr"
SETTINGS_FILE = USER_DIR / "settings.json"
BACKUP_DIR = USER_DIR / "backups"

CATALOG_NAME = "cwn_libraries.json"   # lives in the parts root (shared)
MANIFEST_NAME = ".cwn_manifest.json"  # lives in each GitHub-managed library folder


# ── per-user settings ────────────────────────────────────────────────────────

def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_settings(s: dict):
    USER_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")


# ── shared folders ───────────────────────────────────────────────────────────

def _onedrive_mounts() -> list:
    """Folders OneDrive syncs SharePoint libraries into (from the registry)."""
    out = []
    try:
        import winreg
        base = r"Software\SyncEngines\Providers\OneDrive"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as k:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(k, sub) as sk:
                        out.append(Path(winreg.QueryValueEx(sk, "MountPoint")[0]))
                except OSError:
                    pass
    except OSError:
        pass
    return out


def find_share_root():
    """The synced 'CrossWise Nordic - Dokumenter' folder, wherever OneDrive put it."""
    # 1. running from the SharePoint copy itself
    for p in APP_DIR.parents:
        if (p / PARTS_REL).is_dir() and (p / KIT_REL).is_dir():
            return p
    # 2. OneDrive's own list of synced libraries
    for m in _onedrive_mounts():
        for cand in (m, m.parent / SHARE_LIBRARY):
            if (cand / PARTS_REL).is_dir():
                return cand
    # 3. the usual place: %USERPROFILE%\<tenant>\<library>
    home = Path.home()
    for cand in list(home.glob(f"*/{SHARE_LIBRARY}")) + list(home.glob("*/*Dokumenter")):
        if (cand / PARTS_REL).is_dir():
            return cand
    return None


def default_parts_root() -> Path:
    s = load_settings()
    if s.get("parts_root") and Path(s["parts_root"]).is_dir():
        return Path(s["parts_root"])
    share = find_share_root()
    return (share / PARTS_REL) if share else Path.home() / SHARE_LIBRARY / PARTS_REL


def kit_dir(parts_root: Path = None) -> Path:
    """The CrossWise_KiCad kit (templates, worksheet, company library): a sibling
    of the parts folder on SharePoint."""
    parts_root = Path(parts_root or default_parts_root())
    kit = parts_root.parent / KIT_REL
    if not kit.is_dir():
        share = find_share_root()
        if share and (share / KIT_REL).is_dir():
            kit = share / KIT_REL
    return kit


# ── KiCad ────────────────────────────────────────────────────────────────────

def _ver_key(v: str):
    return tuple(int(x) for x in re.findall(r"\d+", v)) or (0,)


def installed_kicad_versions() -> list:
    """Major.minor versions found in Program Files or %APPDATA%\\kicad, newest first."""
    found = set()
    for base in {os.environ.get("ProgramFiles", r"C:\Program Files"), r"C:\Program Files"}:
        root = Path(base) / "KiCad"
        if root.is_dir():
            for d in root.iterdir():
                if (d / "bin" / "kicad.exe").exists() and re.fullmatch(r"\d+\.\d+", d.name):
                    found.add(d.name)
    cfg = Path(os.environ.get("APPDATA", "")) / "kicad"
    if cfg.is_dir():
        for d in cfg.iterdir():
            if re.fullmatch(r"\d+\.\d+", d.name) and int(d.name.split(".")[0]) >= 7:
                found.add(d.name)
    return sorted(found, key=_ver_key, reverse=True)


def kicad_bin(version: str) -> Path:
    for base in {os.environ.get("ProgramFiles", r"C:\Program Files"), r"C:\Program Files"}:
        p = Path(base) / "KiCad" / version / "bin"
        if p.is_dir():
            return p
    return Path(r"C:\Program Files\KiCad") / version / "bin"


def kicad_cli(version: str) -> Path:
    return kicad_bin(version) / "kicad-cli.exe"


def kicad_share_3d(version: str) -> Path:
    return kicad_bin(version).parent / "share" / "kicad" / "3dmodels"


def kicad_cfg_dir(version: str) -> Path:
    return Path(os.environ.get("APPDATA", Path.home())) / "kicad" / version


def documents_dir() -> Path:
    """Real Documents folder (may be redirected to OneDrive)."""
    try:
        import ctypes
        from ctypes import wintypes
        FOLDERID_Documents = "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"

        class GUID(ctypes.Structure):
            _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]

        g = GUID()
        ctypes.oledll.ole32.CLSIDFromString(FOLDERID_Documents, ctypes.byref(g))
        p = ctypes.c_wchar_p()
        ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p))
        val = p.value
        ctypes.windll.ole32.CoTaskMemFree(p)
        if val:
            return Path(val)
    except Exception:
        pass
    return Path.home() / "Documents"


def kicad_plugin_dir(version: str) -> Path:
    return documents_dir() / "KiCad" / version / "scripting" / "plugins"


def to_kicad_path(p) -> str:
    return str(p).replace("\\", "/")
