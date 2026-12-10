"""Per-PC extras: Start menu / desktop shortcut and (when not installed through
KiCad's Plugin and Content Manager) the PCB-editor toolbar button."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import APP_NAME, paths

NO_WINDOW = 0x08000000
ENTRY = paths.MANAGER_DIR / "run_libmgr.pyw"
ICON_ICO = paths.ASSETS / "icon.ico"
ICON_TOOLBAR = paths.ASSETS / "icon_24.png"
MANUAL_PLUGIN = "cwn_library_manager"


def pythonw(version: str) -> Path:
    p = paths.kicad_bin(version) / "pythonw.exe"
    return p if p.exists() else Path(sys.executable).with_name("pythonw.exe")


def _ps(cmd: str) -> bool:
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    return r.returncode == 0


def _start_menu_lnk() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{APP_NAME}.lnk"


def create_shortcuts(version: str, desktop=True, start_menu=True, log=print):
    targets = [_start_menu_lnk()] if start_menu else []
    if desktop:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                           capture_output=True, text=True, creationflags=NO_WINDOW)
        if r.stdout.strip():
            targets.append(Path(r.stdout.strip()) / f"{APP_NAME}.lnk")
    q = lambda s: str(s).replace("'", "''")
    for lnk in targets:
        ok = _ps(
            f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{q(lnk)}');"
            f"$s.TargetPath='{q(pythonw(version))}';"
            f"$s.Arguments='\"{q(ENTRY)}\"';"
            f"$s.WorkingDirectory='{q(paths.MANAGER_DIR)}';"
            f"$s.Description='Install and update CrossWise KiCad libraries';"
            f"$s.IconLocation='{q(ICON_ICO)}';"
            "$s.Save()")
        log(f"    {'Created' if ok else 'Could not create'} shortcut {lnk}", "muted" if ok else "warn")


def install_kicad_plugin(version: str, log=print) -> Path:
    """Toolbar button for a copy that runs from SharePoint (not from PCM).
    A tiny loader that starts the SharePoint copy, so it always runs the latest code."""
    d = paths.kicad_plugin_dir(version) / MANUAL_PLUGIN
    d.mkdir(parents=True, exist_ok=True)
    src = (paths.MANAGER_DIR / "plugin" / "__init__.py").read_text(encoding="utf-8")
    src = src.replace('HERE = os.path.dirname(os.path.abspath(__file__))', f"HERE = {str(paths.MANAGER_DIR)!r}")
    (d / "__init__.py").write_text(src, encoding="utf-8")
    log(f"    KiCad toolbar button installed ({d})", "muted")
    return d


def remove_manual_plugin(version: str, log=print):
    d = paths.kicad_plugin_dir(version) / MANUAL_PLUGIN
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
        log("    Removed the old toolbar-button copy (the KiCad package provides it now)", "muted")


def plugin_installed(version: str) -> bool:
    if paths.PCM_INSTALL:
        return True
    return (paths.kicad_plugin_dir(version) / MANUAL_PLUGIN / "__init__.py").exists()


def shortcut_installed() -> bool:
    return _start_menu_lnk().exists()
