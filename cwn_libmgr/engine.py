"""High-level operations used by both the GUI and the command line."""

import threading
from datetime import datetime
from pathlib import Path

from . import catalog, github, kicad_config, models3d, paths, setup_pc

COMPANY_LIB = "CrossWise"


def _noop(*_a, **_k):
    pass


class Engine:
    def __init__(self, parts_root: Path, kicad_version: str, log=print, progress=None, cancel=None):
        self.root = Path(parts_root)
        self.ver = kicad_version
        self.log = log
        self.progress = progress or _noop
        self.cancel = cancel or threading.Event()

    # ── catalog ──────────────────────────────────────────────────────────────

    def catalog(self) -> dict:
        return catalog.load_catalog(self.root)

    def save(self, cat):
        catalog.save_catalog(self.root, cat)

    # ── status for the UI ────────────────────────────────────────────────────

    def library_status(self, cat=None) -> list:
        cat = cat or self.catalog()
        rows = []
        for lib in cat["libraries"]:
            folder = self.root / lib["folder"]
            sc = catalog.scan_library(folder)
            man = github.load_manifest(folder) if lib["source"]["type"] == "github" else {}
            rows.append({"lib": lib, "exists": folder.is_dir(), "fp": len(sc["fp_dirs"]),
                         "sym": len(sc["symbols"]), "models": len(sc["models"]),
                         "synced": man.get("synced"), "sha": man.get("sha"),
                         "commit_date": man.get("commit_date")})
        return rows

    def pc_status(self) -> dict:
        vars_ = kicad_config.effective_env_vars(self.ver, [catalog.PARTS_VAR, "KICAD_USER_TEMPLATE_DIR"])
        fp = kicad_config.read_lib_table(paths.kicad_cfg_dir(self.ver) / "fp-lib-table")
        managed = [e for e in fp if e.get("descr", "").startswith(kicad_config.TAG)]
        return {"parts_var": vars_.get(catalog.PARTS_VAR), "templates": vars_.get("KICAD_USER_TEMPLATE_DIR"),
                "managed_fp": len(managed), "plugin": setup_pc.plugin_installed(self.ver),
                "shortcut": setup_pc.shortcut_installed()}

    # ── the main "set up / sync this PC" action ──────────────────────────────

    def sync_pc(self, fix_models=True, templates=True, plugin=False, shortcuts=False):
        log = self.log
        if not self.root.is_dir():
            raise FileNotFoundError(f"Parts folder not found: {self.root}\n"
                                    "Is SharePoint synced on this PC?")
        if kicad_config.kicad_is_running():
            log("KiCad is open - close and reopen it afterwards to see the changes.", "warn")
        cat = self.catalog()
        if not catalog.catalog_path(self.root).exists():
            self.save(cat)
            log(f"Created library catalog {catalog.catalog_path(self.root).name}", "muted")

        log(f"\n== Scanning libraries in {self.root} ==", "head")
        scans = {}
        for lib in cat["libraries"]:
            if lib.get("enabled", True):
                scans[lib["id"]] = catalog.scan_library(self.root / lib["folder"])
                s = scans[lib["id"]]
                state = "" if (self.root / lib["folder"]).is_dir() else "  (not downloaded yet)"
                log(f"  {lib['name']}: {len(s['fp_dirs'])} footprint libs, {len(s['symbols'])} symbol libs, "
                    f"{len(s['models'])} 3D models{state}")

        env = {catalog.PARTS_VAR: str(self.root)}
        if fix_models:
            env.update(self.fix_models(cat))

        kit = paths.kit_dir(self.root)
        if templates and (kit / "templates").is_dir():
            env["KICAD_USER_TEMPLATE_DIR"] = str(kit / "templates")
        if (kit / "library").is_dir():
            env["CROSSWISE_LIB"] = str(kit / "library")

        log("\n== KiCad path variables ==", "head")
        settings = paths.load_settings()
        stale = [v for v in settings.get("managed_vars", []) if v not in env]
        n = kicad_config.set_env_vars(self.ver, env, remove=stale, log=log)
        settings["managed_vars"] = sorted(env)
        paths.save_settings(settings)
        log(f"  {n} changed" if n else "  already correct", "ok")

        log("\n== KiCad library tables ==", "head")
        kicad_config.ensure_kicad_default_tables(self.ver, log)
        cfg = paths.kicad_cfg_dir(self.ver)
        for kind, table in (("fp", "fp-lib-table"), ("sym", "sym-lib-table")):
            rows = catalog.desired_entries(self.root, cat, kind, scans, log)
            if (kit / "library").is_dir():
                rel = "footprints/CrossWise.pretty" if kind == "fp" else "symbols/CrossWise.kicad_sym"
                if (kit / "library" / rel).exists():
                    rows.append({"name": COMPANY_LIB, "uri": "${CROSSWISE_LIB}/" + rel,
                                 "descr": "CrossWise Nordic company library"})
            r = kicad_config.sync_lib_table(cfg / table, kind, rows, log)
            log(f"  {'Footprint' if kind == 'fp' else 'Symbol'} libraries: {len(rows)} total, "
                f"{r['added']} added, {r['updated']} updated, {r['removed']} removed", "ok")

        if paths.PCM_INSTALL:
            setup_pc.remove_manual_plugin(self.ver, log)   # PCM provides the button
        elif plugin:
            setup_pc.install_kicad_plugin(self.ver, log)
        if shortcuts:
            setup_pc.create_shortcuts(self.ver, log=log)
        settings = paths.load_settings()
        settings.update(parts_root=str(self.root), kicad_version=self.ver)
        paths.save_settings(settings)
        log("\nDone. Restart KiCad to load the changes.", "ok")

    # ── 3D models ────────────────────────────────────────────────────────────

    def fix_models(self, cat=None, dry_run=False, only_files=None) -> dict:
        """Check every enabled library's 3D links; set variables / rewrite paths.
        Returns the path variables that must be set."""
        cat = cat or self.catalog()
        log = self.log
        log("\n== 3D models ==", "head")
        index = models3d.ModelIndex(self.root)
        known = {}
        env = {}
        total_missing = 0
        for lib in cat["libraries"]:
            if not lib.get("enabled", True) or self.cancel.is_set():
                continue
            folder = self.root / lib["folder"]
            if not folder.is_dir():
                continue
            files = None
            if only_files is not None:
                files = [f for f in only_files if folder in f.parents]
            plan = models3d.analyse(self.root, folder, index, self.ver, known, files)
            for var, d in plan["vars"].items():
                env[var] = str(d)
            nrw = sum(len(v) for v in plan["rewrites"].values())
            msg = f"  {lib['name']}: {plan['ok']} OK"
            if plan["vars"]:
                msg += ", via " + ", ".join(f"${{{v}}}" for v in plan["vars"])
            if nrw:
                msg += f", {nrw} path(s) {'to fix' if dry_run else 'fixed'}"
            if plan["missing"]:
                msg += f", {len(plan['missing'])} model file(s) missing"
            log(msg, "warn" if plan["missing"] else "")
            for fp, p in plan["missing"][:5]:
                log(f"      missing: {fp.name} -> {p}", "muted")
            if len(plan["missing"]) > 5:
                log(f"      ... and {len(plan['missing']) - 5} more", "muted")
            total_missing += len(plan["missing"])
            if not dry_run:
                models3d.apply_rewrites(plan, log)
        for var, d in known.items():
            env.setdefault(var, str(d))
        lib_vars = paths.load_settings().get("model_vars", {})
        env.update(self._legacy_vars({**lib_vars, **env}))
        if not dry_run:
            s = paths.load_settings()
            s["model_vars"] = {**lib_vars, **env}
            paths.save_settings(s)
        # keep vars found on an earlier run even if this run only looked at some files
        return {**lib_vars, **env}

    def fix_boards(self, folder, dry_run=False) -> dict:
        """Repair 3D model paths inside the boards below `folder` (see boards.py)."""
        from . import boards
        log = self.log
        folder = Path(folder)
        log(f"\n== 3D paths in boards under {folder} ==", "head")
        log("  Indexing 3D models in the parts folder ...", "muted")
        index = models3d.ModelIndex(self.root)
        model_vars = paths.load_settings().get("model_vars", {})
        fixer = boards.BoardFixer(self.root, index, self.ver, model_vars, paths.find_share_root())
        files = list(boards.board_files(folder, skip=[self.root]))
        log(f"  {len(files)} board(s) found", "muted")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = paths.BACKUP_DIR / stamp / "boards_before_3d_fix.zip"
        tot = {"boards": len(files), "changed": 0, "paths": 0, "missing": 0, "open": [], "backup": None}
        for i, pcb in enumerate(files):
            if self.cancel.is_set():
                break
            self.progress(i, len(files))
            name = pcb.relative_to(folder) if folder in pcb.parents else pcb
            if boards.is_open(pcb):
                tot["open"].append(pcb)
                log(f"  {name}: open in KiCad, skipped - close it and run again", "warn")
                continue
            plan = fixer.analyse(pcb)
            nfix = sum(len(v) for v in plan["rewrites"].values())
            if not nfix and not plan["missing"]:
                continue
            msg = f"  {name}: {plan['ok']} OK"
            if nfix:
                msg += f", {nfix} path(s) {'to fix' if dry_run else 'fixed'}"
            if plan["missing"]:
                msg += f", {len(plan['missing'])} model(s) not found"
            log(msg, "warn" if plan["missing"] else "")
            for _f, p in plan["missing"][:3]:
                log(f"      not found: {p}", "muted")
            if len(plan["missing"]) > 3:
                log(f"      ... and {len(plan['missing']) - 3} more", "muted")
            tot["paths"] += nfix
            tot["missing"] += len(plan["missing"])
            if nfix:
                tot["changed"] += 1
                if not dry_run:
                    models3d.apply_rewrites(plan, lambda *a: None, backup_zip=backup, what="board(s)")
                    tot["backup"] = backup
        verb = "to fix" if dry_run else "fixed"
        log(f"  {tot['boards']} board(s) checked: {tot['paths']} path(s) in {tot['changed']} board(s) {verb}, "
            f"{tot['missing']} model(s) not found anywhere, {len(tot['open'])} open board(s) skipped.", "ok")
        if tot["backup"]:
            log(f"  Originals saved in {tot['backup']}", "muted")
        return tot

    def _legacy_vars(self, have: dict) -> dict:
        """Old names that boards made on earlier PCs / KiCad versions still use.

        Boards keep their own copy of each footprint, so the library fix doesn't reach them.
        - Older Würth libraries used ${WE_3DMODELS_DIR} (with an S).
        - Boards from older KiCad versions use ${KICAD6..9_3DMODEL_DIR}; point those at the
          3D models of the KiCad version in use.
        """
        out = {}
        if "WE_3DMODEL_DIR" in have:
            out["WE_3DMODELS_DIR"] = have["WE_3DMODEL_DIR"]
        share = paths.kicad_share_3d(self.ver)
        major = int(self.ver.split(".")[0])
        if share.is_dir():
            for n in range(6, major):
                out[f"KICAD{n}_3DMODEL_DIR"] = str(share)
        return out

    # ── GitHub ───────────────────────────────────────────────────────────────

    def check_updates(self, lib_ids=None) -> dict:
        cat = self.catalog()
        out = {}
        for lib in cat["libraries"]:
            if lib["source"]["type"] != "github" or (lib_ids and lib["id"] not in lib_ids):
                continue
            try:
                out[lib["id"]] = github.check(lib, self.root)
            except Exception as e:
                out[lib["id"]] = {"error": str(e)}
        return out

    def update(self, lib_ids=None, force=False, then_sync=True):
        cat = self.catalog()
        changed = []
        self.log("\n== Updating from GitHub ==", "head")
        for lib in cat["libraries"]:
            if self.cancel.is_set():
                break
            if lib["source"]["type"] != "github" or not lib.get("enabled", True):
                continue
            if lib_ids and lib["id"] not in lib_ids:
                continue
            try:
                r = github.sync(lib, self.root, self.log, self.progress, self.cancel, force=force)
                changed += r["changed"]
            except github.Cancelled:
                self.log("  Cancelled.", "warn")
                break
            except Exception as e:
                self.log(f"  {lib['name']}: {e}", "err")
        self.save(cat)  # stores detected default branches
        if then_sync:
            self.sync_pc()
        return changed
