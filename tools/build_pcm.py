"""Build the KiCad Plugin and Content Manager (PCM) package and repository files.

    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/build_pcm.py

Writes into pcm/:
  cwn-library-manager-<version>.zip   the package KiCad downloads
  packages.json                       package list (with sha256/size of the zip)
  repository.json                     the URL you add in KiCad's PCM
Commit and push pcm/ to GitHub. Every PC that has added
  https://raw.githubusercontent.com/<GITHUB_REPO>/main/pcm/repository.json
under PCM -> Manage... then sees the new version as an update.
"""
import hashlib
import json
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from cwn_libmgr import VERSION  # noqa: E402

GITHUB_REPO = "Crosswise-nordic/cwn-kicad-libmgr"
BRANCH = "main"
RAW = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{BRANCH}/pcm"
SCHEMA = "https://go.kicad.org/pcm/schemas/v1"
IDENTIFIER = "com.crosswisenordic.library-manager"
KICAD_MIN = "9.0"

AUTHOR = {"name": "CrossWise Nordic", "contact": {"web": "https://www.crosswisenordic.com"}}


def metadata() -> dict:
    return {
        "$schema": SCHEMA,
        "name": "CrossWise Library Manager",
        "description": "Installs and updates CrossWise Nordic footprint, symbol and 3D libraries.",
        "description_full": (
            "Registers every library in the shared CrossWise KiCAD_parts folder, downloads and updates "
            "vendor libraries from GitHub (Würth Elektronik, Espressif and more) without Git, repairs "
            "3D model links, imports part ZIPs from SamacSys, Ultra Librarian and SnapEDA, and sets up "
            "the CrossWise project templates. Adds a toolbar button to the PCB editor."),
        "identifier": IDENTIFIER,
        "type": "plugin",
        "author": AUTHOR,
        "maintainer": AUTHOR,
        "license": "MIT",
        "resources": {"homepage": f"https://github.com/{GITHUB_REPO}"},
        "tags": ["library", "libraries", "models-3d", "crosswise"],
        "versions": [{"version": VERSION, "status": "stable", "kicad_version": KICAD_MIN}],
    }


def build_zip(dest: Path) -> int:
    """PCM layout: plugins/ (installed as the plugin folder), resources/icon.png, metadata.json."""
    files = [(ROOT / "plugin" / "__init__.py", "plugins/__init__.py"),
             (ROOT / "run_libmgr.pyw", "plugins/run_libmgr.pyw"),
             (ROOT / "cwn_libmgr" / "assets" / "icon_64.png", "resources/icon.png")]
    for p in sorted((ROOT / "cwn_libmgr").rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            files.append((p, "plugins/" + p.relative_to(ROOT).as_posix()))
    install_size = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        meta = metadata()
        meta["versions"] = [{k: v for k, v in meta["versions"][0].items()}]
        z.writestr("metadata.json", json.dumps(meta, indent=2, ensure_ascii=False))
        for src, arc in files:
            z.write(src, arc)
            install_size += src.stat().st_size
    return install_size


def main():
    out = ROOT / "pcm"
    out.mkdir(exist_ok=True)
    for old in out.glob("cwn-library-manager-*.zip"):
        old.unlink()
    zname = f"cwn-library-manager-{VERSION}.zip"
    zpath = out / zname
    install_size = build_zip(zpath)
    data = zpath.read_bytes()

    pkg = metadata()
    pkg.pop("$schema")
    pkg["versions"][0].update({
        "download_sha256": hashlib.sha256(data).hexdigest(),
        "download_size": len(data),
        "download_url": f"{RAW}/{zname}",
        "install_size": install_size,
    })
    packages = {"packages": [pkg]}
    pj = json.dumps(packages, indent=2, ensure_ascii=False).encode("utf-8")
    (out / "packages.json").write_bytes(pj)

    now = int(time.time())
    repo = {
        "$schema": SCHEMA + "#/definitions/Repository",
        "name": "CrossWise Nordic KiCad repository",
        "maintainer": AUTHOR,
        "packages": {
            "url": f"{RAW}/packages.json",
            "sha256": hashlib.sha256(pj).hexdigest(),
            "update_timestamp": now,
            "update_time_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now)),
        },
    }
    (out / "repository.json").write_text(json.dumps(repo, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Built {zname} ({len(data) / 1024:.0f} KB)")
    print(f"Repository URL for KiCad: {RAW}/repository.json")
    if GITHUB_REPO.startswith("OWNER/"):
        print("NOTE: set GITHUB_REPO at the top of tools/build_pcm.py before publishing.")


if __name__ == "__main__":
    main()
