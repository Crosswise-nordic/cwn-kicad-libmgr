"""Download and update libraries from GitHub without needing Git.

The state of a GitHub library is kept in <folder>/.cwn_manifest.json:
the commit it was synced to, plus the git blob hash of every file we wrote.
An update fetches the repo's file tree (one API call), compares hashes and
downloads only files that changed - or the whole repo ZIP if a lot changed.
Files that were removed upstream are deleted; files you added yourself are
never touched.
"""

import hashlib
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from . import VERSION, paths
from .catalog import MODEL_EXTS

API = "https://api.github.com"
UA = f"CrossWise-LibraryManager/{VERSION}"
KEEP_EXTS = {".kicad_mod", ".kicad_sym", ".kicad_wks", ".kicad_dru", ".md", ".pdf", ".txt"} | MODEL_EXTS
SKIP_TOP = {".github", "docs", "scripts", "resources", "tests", "test", ".git"}
ZIP_THRESHOLD_FILES = 400


class Cancelled(Exception):
    pass


# ── HTTP (certifi first; KiCad's Python has no usable default CA store) ──────

def _ssl_ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


_CTX = _ssl_ctx()


def _open(url: str, accept: str = "application/vnd.github+json", timeout=60):
    headers = {"User-Agent": UA, "Accept": accept}
    tok = paths.load_settings().get("github_token")
    if tok and "github.com" in url:
        headers["Authorization"] = f"Bearer {tok}"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), context=_CTX, timeout=timeout)


def _curl(url: str, dest: Path = None, accept: str = "application/vnd.github+json"):
    cmd = ["curl.exe", "-sSfL", "-A", UA, "-H", f"Accept: {accept}", url]
    if dest:
        cmd += ["-o", str(dest)]
    r = subprocess.run(cmd, capture_output=True, creationflags=0x08000000)
    if r.returncode != 0:
        raise OSError(r.stderr.decode(errors="replace").strip() or f"curl failed ({r.returncode})")
    return r.stdout


def get_json(url: str):
    try:
        with _open(url) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise OSError("GitHub API rate limit reached - try again in an hour "
                          "(or add a github_token in settings.json)") from e
        if e.code == 404:
            raise OSError(f"Not found on GitHub: {url}") from e
        raise
    except urllib.error.URLError:
        return json.loads(_curl(url))


def download(url: str, dest: Path, progress=None, cancel=None):
    """Stream url to dest. progress(bytes_done, total_or_None)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    try:
        with _open(url, accept="*/*", timeout=120) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0) or None
            done = 0
            while True:
                if cancel and cancel.is_set():
                    raise Cancelled()
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except urllib.error.URLError:
        _curl(url, tmp, accept="*/*")
    os.replace(tmp, dest)


# ── repo helpers ─────────────────────────────────────────────────────────────

def parse_repo(text: str) -> str:
    """'https://github.com/Owner/Repo(.git)' or 'Owner/Repo' -> 'Owner/Repo'."""
    t = text.strip().rstrip("/")
    if t.endswith(".git"):
        t = t[:-4]
    if "github.com" in t:
        t = t.split("github.com", 1)[1].lstrip(":/")
    parts = [p for p in t.split("/") if p]
    if len(parts) < 2:
        raise ValueError("Expected a GitHub URL like https://github.com/Owner/Repo")
    return f"{parts[0]}/{parts[1]}"


def repo_info(repo: str) -> dict:
    return get_json(f"{API}/repos/{repo}")


def head_commit(repo: str, branch: str) -> dict:
    c = get_json(f"{API}/repos/{repo}/commits/{urllib.parse.quote(branch)}")
    return {"sha": c["sha"], "date": c["commit"]["committer"]["date"],
            "message": c["commit"]["message"].splitlines()[0]}


def wanted(path: str) -> bool:
    parts = path.split("/")
    if parts[0].lower() in SKIP_TOP or any(p.startswith(".") for p in parts):
        return False
    ext = os.path.splitext(path)[1].lower()
    if ext in KEEP_EXTS:
        # only keep docs at the top level, not README.md in every subfolder
        return ext not in (".md", ".pdf", ".txt") or len(parts) == 1
    return parts[-1].upper().startswith("LICENSE") and len(parts) == 1


def safe_target(folder: Path, rel: str) -> Path:
    t = (folder / rel).resolve()
    if folder.resolve() not in t.parents:
        raise ValueError(f"Refusing path outside library folder: {rel}")
    return t


def blob_sha(path: Path) -> str:
    h = hashlib.sha1()
    h.update(b"blob %d\0" % path.stat().st_size)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(folder: Path) -> dict:
    try:
        return json.loads((folder / paths.MANIFEST_NAME).read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_manifest(folder: Path, m: dict):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / paths.MANIFEST_NAME).write_text(json.dumps(m, indent=1), encoding="utf-8")


# ── check / sync ─────────────────────────────────────────────────────────────

def check(lib: dict, parts_root: Path) -> dict:
    """Cheap update check: one API call."""
    src = lib["source"]
    branch = src.get("branch") or repo_info(src["repo"])["default_branch"]
    head = head_commit(src["repo"], branch)
    man = load_manifest(parts_root / lib["folder"])
    return {"branch": branch, "head": head, "current": man.get("sha"),
            "synced": man.get("synced"), "update": man.get("sha") != head["sha"]}


def sync(lib: dict, parts_root: Path, log=print, progress=None, cancel=None, force=False) -> dict:
    """Bring a GitHub library folder up to date. Returns {"changed": [paths], "deleted": n, "sha"}."""
    cancel = cancel or threading.Event()
    src = lib["source"]
    repo = src["repo"]
    folder = parts_root / lib["folder"]
    branch = src.get("branch") or repo_info(repo)["default_branch"]
    src["branch"] = branch
    head = head_commit(repo, branch)
    man = load_manifest(folder)
    if man.get("sha") == head["sha"] and not force:
        log(f"  {lib['name']}: up to date ({head['sha'][:7]}, {head['date'][:10]})", "ok")
        return {"changed": [], "deleted": 0, "sha": head["sha"]}

    log(f"  {lib['name']}: reading file list of {repo}@{branch} ...")
    tree = get_json(f"{API}/repos/{repo}/git/trees/{head['sha']}?recursive=1")
    if tree.get("truncated"):
        log("  File list truncated by GitHub - downloading the whole repository", "warn")
    remote = {t["path"]: (t["sha"], t.get("size", 0)) for t in tree.get("tree", [])
              if t["type"] == "blob" and wanted(t["path"])}

    old = man.get("files", {})
    adopting = not old
    todo = []
    for rel, (sha, size) in remote.items():
        target = safe_target(folder, rel)
        if old.get(rel) == sha and target.exists():
            continue
        if adopting and target.exists():
            # First sync of a folder that already holds the library (e.g. copied
            # from the old PC): trust files of the same size. Small text files
            # are hashed to be sure; big STEP files are not opened (that would
            # make OneDrive download gigabytes).
            try:
                st = target.stat().st_size
            except OSError:
                st = -1
            if st == size and (size > 2_000_000 or blob_sha(target) == sha):
                continue
        todo.append(rel)
    removed = [rel for rel in old if rel not in remote]

    total_bytes = sum(remote[r][1] for r in todo)
    log(f"  {len(todo)} file(s) to download ({total_bytes / 1e6:.1f} MB), {len(removed)} to remove")

    if todo:
        all_bytes = sum(s for _sha, s in remote.values()) or 1
        whole_repo = len(todo) > ZIP_THRESHOLD_FILES and total_bytes > 0.6 * all_bytes
        if whole_repo or tree.get("truncated"):
            _sync_zip(repo, head["sha"], folder, set(todo) if not tree.get("truncated") else None,
                      log, progress, cancel)
        else:
            _sync_files(repo, head["sha"], folder, todo, remote, log, progress, cancel)

    deleted = 0
    for rel in removed:
        t = safe_target(folder, rel)
        if t.exists():
            t.unlink()
            deleted += 1
            _prune_empty(t.parent, folder)
    if deleted:
        log(f"  Removed {deleted} file(s) that were deleted upstream")

    save_manifest(folder, {"repo": repo, "branch": branch, "sha": head["sha"],
                           "commit_date": head["date"], "synced": datetime.now().isoformat(timespec="seconds"),
                           "files": {r: s for r, (s, _z) in remote.items()}})
    log(f"  {lib['name']}: now at {head['sha'][:7]} ({head['date'][:10]}) - {head['message'][:70]}", "ok")
    return {"changed": [folder / r for r in todo], "deleted": deleted, "sha": head["sha"]}


def _sync_files(repo, sha, folder, todo, remote, log, progress, cancel):
    done = [0]
    total = len(todo)
    lock = threading.Lock()

    def one(rel):
        if cancel.is_set():
            raise Cancelled()
        url = f"https://raw.githubusercontent.com/{repo}/{sha}/{urllib.parse.quote(rel)}"
        for attempt in range(4):
            try:
                download(url, safe_target(folder, rel), cancel=cancel)
                break
            except Cancelled:
                raise
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(2 * (attempt + 1) ** 2)   # GitHub throttling: back off and retry
        with lock:
            done[0] += 1
            if progress:
                progress(done[0], total)
            if done[0] % 250 == 0:
                log(f"    {done[0]} / {total} files", "muted")

    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(one, r) for r in todo]
        for f in as_completed(futs):
            f.result()


def _sync_zip(repo, sha, folder, only, log, progress, cancel):
    tmpdir = Path(tempfile.mkdtemp(prefix="cwn_libmgr_"))
    try:
        zpath = tmpdir / "repo.zip"
        log("  Downloading repository ZIP (this can take a while for big libraries) ...")
        last = [0]

        def prog(done, total):
            if progress:
                progress(done, total)
            if done - last[0] > 100e6:
                last[0] = done
                log(f"    {done / 1e6:.0f} MB" + (f" of {total / 1e6:.0f} MB" if total else ""), "muted")

        download(f"https://codeload.github.com/{repo}/zip/{sha}", zpath, prog, cancel)
        log("  Unpacking ...")
        n = 0
        with zipfile.ZipFile(zpath) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            for k, info in enumerate(infos):
                if cancel.is_set():
                    raise Cancelled()
                rel = info.filename.split("/", 1)[1] if "/" in info.filename else ""
                if not rel or not wanted(rel) or (only is not None and rel not in only):
                    continue
                target = safe_target(folder, rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(target.name + ".part")
                with z.open(info) as s, open(tmp, "wb") as d:
                    shutil.copyfileobj(s, d, 1 << 20)
                os.replace(tmp, target)
                n += 1
                if progress and k % 50 == 0:
                    progress(k, len(infos))
        log(f"  Wrote {n} file(s)")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _prune_empty(d: Path, stop: Path):
    while d != stop and stop in d.parents:
        try:
            d.rmdir()
        except OSError:
            return
        d = d.parent
