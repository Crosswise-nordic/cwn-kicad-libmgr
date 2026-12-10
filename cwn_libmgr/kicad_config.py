"""Read/write KiCad's global library tables and path variables.

Entries this program owns are tagged with "[CWN]" at the start of their
description, so a sync can add, update and remove exactly those and never
touches anything you added by hand.
"""

import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from . import paths

TAG = "[CWN]"

_FIELD_RE = re.compile(r'\((name|type|uri|options|descr)\s+(?:"((?:[^"\\]|\\.)*)"|([^\s()]+))\s*\)')


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _unq(s: str) -> str:
    return re.sub(r"\\(.)", r"\1", s)


def _lib_blocks(text: str):
    """Yield the raw text of each top-level (lib ...) block."""
    i = 0
    while True:
        i = text.find("(lib ", i)
        if i < 0:
            return
        depth, j, in_str = 0, i, False
        while j < len(text):
            c = text[j]
            if in_str:
                if c == "\\":
                    j += 1
                elif c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        yield text[i:j + 1]
        i = j + 1


def read_lib_table(path: Path) -> list:
    if not path.exists():
        return []
    entries = []
    for raw in _lib_blocks(path.read_text(encoding="utf-8")):
        e = {"raw": raw}
        for m in _FIELD_RE.finditer(raw):
            e[m.group(1)] = _unq(m.group(2)) if m.group(2) is not None else m.group(3)
        if "name" in e:
            entries.append(e)
    return entries


def _format_entry(e: dict) -> str:
    return (f'\t(lib (name {_q(e["name"])}) (type {_q(e.get("type", "KiCad"))}) '
            f'(uri {_q(e["uri"])}) (options {_q(e.get("options", ""))}) (descr {_q(e.get("descr", ""))}))')


def backup(path: Path, stamp: str = None) -> None:
    if not path.exists():
        return
    stamp = stamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = paths.BACKUP_DIR / stamp
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest / path.name)


def sync_lib_table(path: Path, kind: str, desired: list, log=print) -> dict:
    """Make the [CWN] entries of a global table equal `desired`.

    desired: list of {"name", "uri", "descr"} (descr without the tag).
    kind: "fp" or "sym".  Returns counts.
    """
    existing = read_lib_table(path)
    unmanaged = [e for e in existing if not e.get("descr", "").startswith(TAG)]
    managed = {e["name"]: e for e in existing if e.get("descr", "").startswith(TAG)}
    taken = {e["name"] for e in unmanaged}

    result = {"added": 0, "updated": 0, "removed": 0, "skipped": 0}
    new_managed = []
    for d in desired:
        if d["name"] in taken:
            # A hand-made entry already uses this nickname; leave it alone.
            result["skipped"] += 1
            log(f"    ! '{d['name']}' already exists as your own entry, not changed", "warn")
            continue
        e = {"name": d["name"], "type": "KiCad", "uri": d["uri"], "options": "",
             "descr": f"{TAG} {d.get('descr', '')}".rstrip()}
        old = managed.pop(d["name"], None)
        if old is None:
            result["added"] += 1
        elif old.get("uri") != e["uri"] or old.get("descr") != e["descr"]:
            result["updated"] += 1
        new_managed.append(e)
    result["removed"] = len(managed)
    for name in managed:
        log(f"    - {name} (no longer in the catalog)", "muted")

    if not any(result[k] for k in ("added", "updated", "removed")) and path.exists():
        return result

    header = "fp_lib_table" if kind == "fp" else "sym_lib_table"
    lines = [f"({header}", "\t(version 7)"]
    lines += ["\t" + e["raw"].strip() for e in unmanaged]
    lines +=[_format_entry(e) for e in sorted(new_managed, key=lambda x: x["name"].lower())]
    lines.append(")")
    path.parent.mkdir(parents=True, exist_ok=True)
    backup(path)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return result


def ensure_kicad_default_tables(version: str, log=print):
    """A brand-new KiCad install has no global tables until its first-run wizard.
    Create them pointing at KiCad's own standard libraries, like the wizard does."""
    cfg = paths.kicad_cfg_dir(version)
    tmpl = paths.kicad_bin(version).parent / "share" / "kicad" / "template"
    for kind, name in (("fp", "fp-lib-table"), ("sym", "sym-lib-table")):
        p = cfg / name
        if p.exists():
            continue
        cfg.mkdir(parents=True, exist_ok=True)
        header = "fp_lib_table" if kind == "fp" else "sym_lib_table"
        std = tmpl / name
        body = ""
        if std.exists():
            body = (f'\t(lib (name "KiCad") (type "Table") (uri {_q(paths.to_kicad_path(std))}) '
                    f'(options "") (descr "KiCad standard libraries"))\n')
        p.write_text(f"({header}\n\t(version 7)\n{body})\n", encoding="utf-8")
        log(f"  Created {name} with KiCad's standard libraries", "muted")


# ── path variables ───────────────────────────────────────────────────────────

def read_env_vars(version: str) -> dict:
    p = paths.kicad_cfg_dir(version) / "kicad_common.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return dict((data.get("environment") or {}).get("vars") or {})
    except Exception:
        return {}


def read_user_env(names) -> dict:
    """Values from the Windows user environment (HKCU\\Environment)."""
    out = {}
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            for n in names:
                try:
                    out[n] = winreg.QueryValueEx(k, n)[0]
                except FileNotFoundError:
                    pass
    except Exception:
        pass
    return out


def effective_env_vars(version: str, names=()) -> dict:
    """What KiCad will see: its own variables, overridden by the Windows environment.

    KiCad drops variables from kicad_common.json when it closes if they are also set in
    Windows, so the file alone doesn't tell whether the PC is set up.
    """
    vals = read_env_vars(version)
    vals.update(read_user_env(set(names) | set(vals)))
    return vals


def set_env_vars(version: str, values: dict, remove: list = (), log=print) -> int:
    """Write path variables into kicad_common.json AND the Windows user environment.

    KiCad rewrites kicad_common.json when it closes, so a value written there
    while KiCad is open can be lost; the user environment copy survives that and
    KiCad shows it as a fixed (read-only) path in Configure Paths.
    """
    changed = 0
    p = paths.kicad_cfg_dir(version) / "kicad_common.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:
        data = {}
    env = data.setdefault("environment", {})
    vars_ = env.get("vars") or {}
    for k in remove:
        if k in vars_:
            del vars_[k]
            changed += 1
    for k, v in values.items():
        v = paths.to_kicad_path(v)
        if vars_.get(k) != v:
            vars_[k] = v
            changed += 1
            log(f"    {k} = {v}")
    env["vars"] = vars_
    if changed:
        p.parent.mkdir(parents=True, exist_ok=True)
        backup(p)
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _set_user_env(values, remove)
    return changed


def _set_user_env(values: dict, remove=()):
    try:
        import winreg
        import ctypes
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                            winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            for name in remove:
                try:
                    winreg.DeleteValue(k, name)
                except FileNotFoundError:
                    pass
            for name, val in values.items():
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, str(Path(val)))
        # Tell Explorer so programs started from now on see the new values.
        HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x1A, 0x2
        ctypes.windll.user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0,
                                                 "Environment", SMTO_ABORTIFHUNG, 2000, None)
    except Exception:
        pass


def kicad_is_running() -> bool:
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True,
                             creationflags=0x08000000).stdout.lower()
        return any(f'"{n}"' in out for n in ("kicad.exe", "pcbnew.exe", "eeschema.exe"))
    except Exception:
        return False
