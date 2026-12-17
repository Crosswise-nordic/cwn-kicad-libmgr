"""Start the CrossWise Library Manager.

  pythonw run_libmgr.pyw              open the window
  python  run_libmgr.pyw --sync       set up / sync this PC without a window
  python  run_libmgr.pyw --update     update GitHub libraries, then sync
  python  run_libmgr.pyw --check      list GitHub libraries with updates
  python  run_libmgr.pyw --check-parts  part data check of our own libraries
                                        (exit code 1 when something needs attention)

Use the Python that comes with KiCad (C:\\Program Files\\KiCad\\<ver>\\bin).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _cli(args):
    from cwn_libmgr import paths
    from cwn_libmgr.engine import Engine

    s = paths.load_settings()
    vers = paths.installed_kicad_versions()
    ver = s.get("kicad_version") or (vers[0] if vers else "10.0")
    log_file = paths.USER_DIR / "last_run.log"
    paths.USER_DIR.mkdir(parents=True, exist_ok=True)
    fh = open(log_file, "w", encoding="utf-8")

    def log(msg, level=""):
        line = f"[{level}] {msg}" if level in ("err", "warn") else msg
        fh.write(line + "\n")
        fh.flush()
        try:
            print(line)
        except Exception:
            pass

    eng = Engine(paths.default_parts_root(), ver, log)
    opts = s.get("options", {})
    kw = {k: opts.get(k, True) for k in ("fix_models", "templates")}
    if "--check-parts" in args:
        from cwn_libmgr import parts
        rows = parts.scan(eng.root, ver)
        for r in rows:
            log(f"{r['lib']}  {r['kind']} {r['name']}  [{r['status'] or 'no status'}]",
                "warn" if r["problems"] else "")
            for p in r["problems"]:
                log(f"    - {p}")
        log(parts.summary(rows))
        fh.close()
        return 1 if any(r["problems"] for r in rows) else 0
    if "--check" in args:
        for lib_id, r in eng.check_updates().items():
            log(f"{lib_id}: " + (r.get("error") or ("update available" if r["update"] else "up to date")))
    elif "--update" in args:
        eng.update(then_sync=False)
        eng.sync_pc(**kw)
    else:
        eng.sync_pc(**kw)
    fh.close()
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if any(a in args for a in ("--sync", "--update", "--check", "--check-parts")):
        sys.exit(_cli(args))
    else:
        from cwn_libmgr.gui import main
        main(from_kicad="--from-kicad" in args)
