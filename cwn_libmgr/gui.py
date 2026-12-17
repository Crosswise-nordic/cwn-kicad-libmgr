"""wxPython front end (wx ships with KiCad)."""

import os
import re
import subprocess
import threading
import traceback
from pathlib import Path

import wx

from . import APP_NAME, VERSION, catalog, github, health, importer, parts, paths, projects
from .engine import Engine

# CrossWise Nordic design system tokens (light theme)
C = {k: wx.Colour(int(v[1:3], 16), int(v[3:5], 16), int(v[5:7], 16)) for k, v in {
    "navy": "#1A2150", "brand": "#5271FF", "action": "#3D5AF1", "action_hover": "#3046C8",
    "bg": "#FFFFFF", "surface": "#F4F5FF", "line": "#DDE1F8", "ink": "#1A1A2E", "ink_heading": "#1A2150",
    "ink_muted": "#666688", "on_navy_muted": "#B4BADE", "brand_on_navy": "#7D93FF", "brand_tint": "#EEF1FF",
    "success": "#166534", "warning": "#92400E", "warning_tint": "#FFFBEB", "danger": "#C62F3B",
}.items()}
ACCENT = C["action"]
LOG_COLOURS = {"ok": C["success"], "err": C["danger"], "warn": C["warning"], "muted": C["ink_muted"],
               "head": C["ink_heading"]}


def ui_font(size=10, bold=False):
    """Open Sans (the design system's screen face) when installed, else Segoe UI."""
    info = wx.FontInfo(size).FaceName("Open Sans")
    f = wx.Font(info.Bold() if bold else info)
    if not f.IsOk() or f.GetFaceName().lower() != "open sans":
        info = wx.FontInfo(size).FaceName("Segoe UI")
        f = wx.Font(info.Bold() if bold else info)
    return f


def mono_font(size=9):
    for face in ("JetBrains Mono", "Consolas"):
        f = wx.Font(wx.FontInfo(size).FaceName(face))
        if f.IsOk() and f.GetFaceName().lower() == face.lower():
            return f
    return wx.Font(wx.FontInfo(size).Family(wx.FONTFAMILY_TELETYPE))


def muted(ctrl):
    ctrl.SetForegroundColour(C["ink_muted"])
    return ctrl


class Frame(wx.Frame):
    def __init__(self, from_kicad=False):
        super().__init__(None, title=f"{APP_NAME} {VERSION}", size=(1120, 800))
        self.SetMinSize((900, 620))
        self.from_kicad = from_kicad
        self.settings = paths.load_settings()
        self.versions = paths.installed_kicad_versions() or ["10.0"]
        self.ver = self.settings.get("kicad_version") if self.settings.get("kicad_version") in self.versions \
            else self.versions[0]
        self.root = paths.default_parts_root()
        self.cancel = threading.Event()
        self.busy = False
        self.rows = []
        self.findings = []
        icon = paths.ASSETS / "icon.ico"
        if icon.exists():
            self.SetIcons(wx.IconBundle(str(icon), wx.BITMAP_TYPE_ICO))
        self._build()
        self.SetDropTarget(_ZipDrop(self))
        self.Centre()
        wx.CallAfter(self.refresh)
        wx.CallAfter(self._first_run)

    # ── layout ───────────────────────────────────────────────────────────────

    def _build(self):
        self.SetFont(ui_font(10))
        p = wx.Panel(self)
        p.SetBackgroundColour(C["bg"])
        p.SetForegroundColour(C["ink"])
        self.panel = p
        v = wx.BoxSizer(wx.VERTICAL)

        # Header band: CrossWise Navy with the white-wordmark logo (design system: dark ground → white logo)
        band = wx.Panel(p)
        band.SetBackgroundColour(C["navy"])
        hb = wx.BoxSizer(wx.HORIZONTAL)
        logo = paths.ASSETS / "logo_white.png"
        if logo.exists():
            img = wx.Image(str(logo))
            h = 40
            img = img.Scale(int(img.GetWidth() * h / img.GetHeight()), h, wx.IMAGE_QUALITY_HIGH)
            hb.Add(wx.StaticBitmap(band, bitmap=wx.Bitmap(img)), 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 16)
        titles = wx.BoxSizer(wx.VERTICAL)
        over = wx.StaticText(band, label="K I C A D   L I B R A R I E S")
        over.SetFont(ui_font(8, bold=True))
        over.SetForegroundColour(C["brand_on_navy"])
        title = wx.StaticText(band, label="Library manager")
        title.SetFont(ui_font(15, bold=True))
        title.SetForegroundColour(wx.WHITE)
        titles.Add(over, 0, wx.BOTTOM, 2)
        titles.Add(title)
        hb.Add(titles, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 8)
        hb.AddStretchSpacer()
        ver_lbl = wx.StaticText(band, label=f"v{VERSION}    KiCad")
        ver_lbl.SetForegroundColour(C["on_navy_muted"])
        hb.Add(ver_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.ver_choice = wx.Choice(band, choices=self.versions)
        self.ver_choice.SetStringSelection(self.ver)
        self.ver_choice.Bind(wx.EVT_CHOICE, self._on_version)
        hb.Add(self.ver_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 16)
        band.SetSizer(hb)
        v.Add(band, 0, wx.EXPAND)
        rule = wx.Panel(p, size=(-1, 3))
        rule.SetBackgroundColour(C["brand"])
        v.Add(rule, 0, wx.EXPAND)

        root_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl = wx.StaticText(p, label="Parts folder (SharePoint)")
        lbl.SetFont(ui_font(10, bold=True))
        root_row.Add(lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.root_txt = wx.TextCtrl(p, value=str(self.root), style=wx.TE_READONLY)
        root_row.Add(self.root_txt, 1, wx.ALIGN_CENTER_VERTICAL)
        b = wx.Button(p, label="Change…")
        b.Bind(wx.EVT_BUTTON, self._on_change_root)
        root_row.Add(b, 0, wx.LEFT, 8)
        v.Add(root_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 16)

        main_row = wx.BoxSizer(wx.HORIZONTAL)
        self.sync_btn = wx.Button(p, label="Set up and sync this PC", size=(-1, 40))
        self.sync_btn.SetFont(ui_font(10, bold=True))
        self.sync_btn.SetBackgroundColour(C["action"])
        self.sync_btn.SetForegroundColour(wx.WHITE)
        self.sync_btn.Bind(wx.EVT_BUTTON, self._on_sync)
        self.sync_btn.Bind(wx.EVT_ENTER_WINDOW, lambda e: (self.sync_btn.SetBackgroundColour(C["action_hover"]), e.Skip()))
        self.sync_btn.Bind(wx.EVT_LEAVE_WINDOW, lambda e: (self.sync_btn.SetBackgroundColour(C["action"]), e.Skip()))
        main_row.Add(self.sync_btn, 0)
        self.pc_status = wx.StaticText(p, label="")
        self.pc_status.SetFont(ui_font(10, bold=True))
        main_row.Add(self.pc_status, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 16)
        self.pc_counts = muted(wx.StaticText(p, label=""))
        main_row.Add(self.pc_counts, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 12)
        v.Add(main_row, 0, wx.EXPAND | wx.ALL, 16)

        self.nb = wx.Notebook(p)
        self.nb.AddPage(self._libraries_page(self.nb), "Libraries")
        self.nb.AddPage(self._parts_page(self.nb), "Part data")
        self.nb.AddPage(self._cleanup_page(self.nb), "Clean up")
        self.nb.AddPage(self._projects_page(self.nb), "Projects")
        self.nb.AddPage(self._pc_page(self.nb), "This PC")
        v.Add(self.nb, 3, wx.EXPAND | wx.LEFT | wx.RIGHT, 16)

        bar = wx.BoxSizer(wx.HORIZONTAL)
        act = wx.StaticText(p, label="Activity")
        act.SetFont(ui_font(10, bold=True))
        act.SetForegroundColour(C["ink_heading"])
        bar.Add(act, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
        self.gauge = wx.Gauge(p, range=1000, size=(-1, 6))
        bar.Add(self.gauge, 1, wx.ALIGN_CENTER_VERTICAL)
        self.cancel_btn = wx.Button(p, label="Cancel")
        self.cancel_btn.Disable()
        self.cancel_btn.Bind(wx.EVT_BUTTON, lambda e: self.cancel.set())
        bar.Add(self.cancel_btn, 0, wx.LEFT, 8)
        v.Add(bar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 16)

        self.logctl = wx.TextCtrl(p, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2 | wx.HSCROLL | wx.BORDER_SIMPLE)
        self.logctl.SetBackgroundColour(C["surface"])
        self.logctl.SetFont(mono_font(9))
        v.Add(self.logctl, 2, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP | wx.BOTTOM, 16)
        p.SetSizer(v)

    def _libraries_page(self, parent):
        pg = wx.Panel(parent)
        pg.SetBackgroundColour(C["bg"])
        s = wx.BoxSizer(wx.VERTICAL)
        hint = wx.StaticText(pg, label="Ticked libraries are added to KiCad. Drop a ZIP file anywhere on this window "
                                       "to import parts.")
        hint.SetForegroundColour(LOG_COLOURS["muted"])
        s.Add(hint, 0, wx.ALL, 6)
        self.lib_list = wx.ListCtrl(pg, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        self.lib_list.EnableCheckBoxes(True)
        for i, (name, w) in enumerate([("Library", 230), ("Source", 260), ("Footprint libs", 95),
                                       ("Symbol libs", 85), ("3D models", 80), ("Version / status", 260)]):
            self.lib_list.InsertColumn(i, name, width=w)
        self.lib_list.Bind(wx.EVT_LIST_ITEM_CHECKED, self._on_lib_check)
        self.lib_list.Bind(wx.EVT_LIST_ITEM_UNCHECKED, self._on_lib_check)
        self.lib_list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, lambda e: self._on_open_folder(None))
        s.Add(self.lib_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 6)

        r1 = wx.BoxSizer(wx.HORIZONTAL)
        for label, fn in [("Check for updates", self._on_check), ("Update selected", self._on_update_sel),
                          ("Update all", self._on_update_all)]:
            b = wx.Button(pg, label=label)
            b.Bind(wx.EVT_BUTTON, fn)
            r1.Add(b, 0, wx.RIGHT, 6)
        r1.AddStretchSpacer()
        for label, fn in [("Open folder", self._on_open_folder), ("Remove", self._on_remove)]:
            b = wx.Button(pg, label=label)
            b.Bind(wx.EVT_BUTTON, fn)
            r1.Add(b, 0, wx.LEFT, 6)
        s.Add(r1, 0, wx.EXPAND | wx.ALL, 6)

        r2 = wx.BoxSizer(wx.HORIZONTAL)
        r2.Add(wx.StaticText(pg, label="Add:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        for label, fn in [("Popular GitHub libraries…", self._on_presets), ("GitHub repo…", self._on_add_github),
                          ("Import ZIP…", self._on_import_zip), ("Existing folder…", self._on_add_folder)]:
            b = wx.Button(pg, label=label)
            b.Bind(wx.EVT_BUTTON, fn)
            r2.Add(b, 0, wx.RIGHT, 6)
        s.Add(r2, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        pg.SetSizer(s)
        return pg

    def _cleanup_page(self, parent):
        pg = wx.Panel(parent)
        pg.SetBackgroundColour(C["bg"])
        s = wx.BoxSizer(wx.VERTICAL)
        hint = wx.StaticText(pg, label="Finds duplicate copies, nested git clones and leftover backup files in the "
                                       "parts folder. Removed items go to the Recycle Bin (and SharePoint's recycle bin).")
        hint.SetForegroundColour(LOG_COLOURS["muted"])
        s.Add(hint, 0, wx.ALL, 6)
        self.clean_list = wx.ListCtrl(pg, style=wx.LC_REPORT)
        self.clean_list.EnableCheckBoxes(True)
        for i, (name, w) in enumerate([("What", 160), ("Path", 420), ("Size", 80), ("Details", 400)]):
            self.clean_list.InsertColumn(i, name, width=w)
        s.Add(self.clean_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 6)
        r = wx.BoxSizer(wx.HORIZONTAL)
        b = wx.Button(pg, label="Scan")
        b.Bind(wx.EVT_BUTTON, self._on_clean_scan)
        r.Add(b, 0, wx.RIGHT, 6)
        b = wx.Button(pg, label="Move ticked to Recycle Bin")
        b.SetForegroundColour(C["danger"])   # destructive: danger colour, confirmation dialog follows
        b.Bind(wx.EVT_BUTTON, self._on_clean_apply)
        r.Add(b, 0, wx.RIGHT, 6)
        b = wx.Button(pg, label="Check 3D models (no changes)")
        b.Bind(wx.EVT_BUTTON, self._on_check_models)
        r.Add(b, 0, wx.RIGHT, 6)
        s.Add(r, 0, wx.ALL, 6)
        pg.SetSizer(s)
        return pg

    def _parts_page(self, parent):
        pg = wx.Panel(parent)
        pg.SetBackgroundColour(C["bg"])
        s = wx.BoxSizer(wx.VERTICAL)
        hint = muted(wx.StaticText(pg, label=(
            "Checks our own libraries (CrossWise_Parts and the company library): the fields Manufacturer, MPN, "
            "Datasheet, LCSC and Status, footprints that don't exist, and missing 3D models. Imported parts start "
            "as Draft. Check footprint and pinout against the datasheet, then mark them Verified.")))
        hint.Wrap(1000)
        s.Add(hint, 0, wx.ALL, 6)
        self.parts_list = wx.ListCtrl(pg, style=wx.LC_REPORT)
        for i, (name, w) in enumerate([("Library", 170), ("Part", 200), ("Status", 90), ("Problems", 600)]):
            self.parts_list.InsertColumn(i, name, width=w)
        self.parts_list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, lambda e: self._on_verify(None))
        s.Add(self.parts_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 6)
        r = wx.BoxSizer(wx.HORIZONTAL)
        b = wx.Button(pg, label="Check part data")
        b.Bind(wx.EVT_BUTTON, self._on_parts_check)
        r.Add(b, 0, wx.RIGHT, 6)
        b = wx.Button(pg, label="Mark as verified…")
        b.SetToolTip("Select one or more symbols. You can fill in missing fields at the same time.")
        b.Bind(wx.EVT_BUTTON, self._on_verify)
        r.Add(b, 0, wx.RIGHT, 6)
        self.draft_only = wx.CheckBox(pg, label="Show Draft parts only")
        self.draft_only.Bind(wx.EVT_CHECKBOX, lambda e: self._fill_parts())
        r.Add(self.draft_only, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 12)
        self.parts_summary = muted(wx.StaticText(pg, label=""))
        r.Add(self.parts_summary, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 12)
        s.Add(r, 0, wx.EXPAND | wx.ALL, 6)
        pg.SetSizer(s)
        self.part_rows, self.parts_shown = [], []
        return pg

    def _projects_page(self, parent):
        pg = wx.Panel(parent)
        pg.SetBackgroundColour(C["bg"])
        s = wx.BoxSizer(wx.VERTICAL)
        for title, text, label, fn in [
            ("New project", "Copies a CrossWise template, names the files after your project and writes a KiCad "
             ".gitignore. Keep projects in Git, outside OneDrive and SharePoint.", "New project…",
             self._on_new_project),
            ("3D paths in existing boards", "Repairs 3D model paths inside .kicad_pcb files, e.g. boards made on an "
             "older PC or KiCad version. Shows what it will change and asks first; originals are backed up.",
             "Fix 3D paths in boards…", self._on_fix_boards)]:
            h = wx.StaticText(pg, label=title)
            h.SetFont(ui_font(11, bold=True))
            h.SetForegroundColour(C["ink_heading"])
            s.Add(h, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
            d = muted(wx.StaticText(pg, label=text))
            d.Wrap(900)
            s.Add(d, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
            b = wx.Button(pg, label=label)
            b.Bind(wx.EVT_BUTTON, fn)
            s.Add(b, 0, wx.ALL, 12)
        pg.SetSizer(s)
        return pg

    def _pc_page(self, parent):
        pg = wx.Panel(parent)
        pg.SetBackgroundColour(C["bg"])
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(wx.StaticText(pg, label="What 'Set up and sync this PC' does:"), 0, wx.ALL, 8)
        opts = self.settings.get("options", {})
        self.opt = {}
        for key, label, default in [
            ("fix_models", "Fix 3D model links (sets path variables, repairs old C:\\Users\\... paths)", True),
            ("templates", "CrossWise project templates, drawing sheet and company library", True),
            ("plugin", "Toolbar button in KiCad's PCB editor that opens this program", True),
            ("shortcuts", "Start menu and desktop shortcut", True)]:
            cb = wx.CheckBox(pg, label=label)
            cb.SetValue(opts.get(key, default))
            if key == "plugin" and paths.PCM_INSTALL:
                cb.SetLabel(label + " (provided by the KiCad package)")
                cb.SetValue(True)
                cb.Disable()
            cb.Bind(wx.EVT_CHECKBOX, self._on_opt)
            self.opt[key] = cb
            s.Add(cb, 0, wx.LEFT | wx.BOTTOM, 10)
        s.Add(wx.StaticText(pg, label="Libraries are registered with ${CWN_PARTS} paths, so the same entries "
                                      "work on every PC. Entries you made yourself in KiCad are never changed."),
              0, wx.ALL, 10)
        self.pc_detail = wx.StaticText(pg, label="")
        s.Add(self.pc_detail, 0, wx.ALL, 10)
        pg.SetSizer(s)
        return pg

    # ── helpers ──────────────────────────────────────────────────────────────

    def log(self, msg, level=""):
        def do():
            attr = wx.TextAttr(LOG_COLOURS.get(level, C["ink"]), C["surface"])
            if level == "head":
                attr.SetFontWeight(wx.FONTWEIGHT_BOLD)
            self.logctl.SetDefaultStyle(attr)
            self.logctl.AppendText(msg + "\n")
        if wx.IsMainThread():
            do()
        else:
            wx.CallAfter(do)

    def progress(self, done, total):
        def do():
            if total:
                self.gauge.SetValue(int(1000 * min(done, total) / total))
            else:
                self.gauge.Pulse()
        wx.CallAfter(do)

    def engine(self):
        return Engine(self.root, self.ver, self.log, self.progress, self.cancel)

    def run(self, fn, done=None):
        if self.busy:
            wx.Bell()
            return
        self.busy = True
        self.cancel.clear()
        self._set_enabled(False)
        self.gauge.Pulse()

        def work():
            try:
                fn()
            except github.Cancelled:
                self.log("Cancelled.", "warn")
            except Exception as e:
                self.log(f"Error: {e}", "err")
                self.log(traceback.format_exc(), "muted")
            finally:
                wx.CallAfter(finish)

        def finish():
            self.busy = False
            self._set_enabled(True)
            self.gauge.SetValue(0)
            self.refresh()
            if done:
                done()

        threading.Thread(target=work, daemon=True).start()

    def _set_enabled(self, on):
        for w in self._all_buttons(self.panel):
            if w is not self.cancel_btn:
                w.Enable(on)
        self.cancel_btn.Enable(not on)
        self.lib_list.Enable(on)

    def _all_buttons(self, w):
        for c in w.GetChildren():
            if isinstance(c, wx.Button):
                yield c
            yield from self._all_buttons(c)

    def _selected_lib(self):
        i = self.lib_list.GetFirstSelected()
        if i < 0:
            wx.MessageBox("Select a library first.", APP_NAME, wx.ICON_INFORMATION, self)
            return None
        return self.rows[i]["lib"]

    def _save_settings(self):
        # the engine also writes settings (managed variables), so merge with what's on disk
        disk = paths.load_settings()
        disk.update({k: v for k, v in self.settings.items() if k not in ("managed_vars", "model_vars")})
        self.settings = disk
        self.settings["options"] = {k: cb.GetValue() for k, cb in self.opt.items()}
        self.settings["kicad_version"] = self.ver
        self.settings["parts_root"] = str(self.root)
        paths.save_settings(self.settings)

    # ── refresh ──────────────────────────────────────────────────────────────

    def refresh(self):
        eng = self.engine()
        if not self.root.is_dir():
            self.pc_status.SetLabel("Parts folder not found - is SharePoint synced? Use Change… to pick it.")
            self.lib_list.DeleteAllItems()
            return
        self._filling = True
        self.rows = eng.library_status()
        self.lib_list.DeleteAllItems()
        for i, r in enumerate(self.rows):
            lib = r["lib"]
            src = lib["source"]
            src_txt = f"GitHub: {src['repo']}" if src["type"] == "github" else "SharePoint folder"
            if src["type"] == "github":
                if not r["exists"] or not r["sha"]:
                    status = "not downloaded yet" if not r["exists"] else "not synced with GitHub yet"
                else:
                    status = f"{r['sha'][:7]} from {(r['commit_date'] or '')[:10]}"
                upd = getattr(self, "_updates", {}).get(lib["id"])
                if upd:
                    status = ("error: " + upd["error"]) if "error" in upd else \
                        (f"UPDATE available ({upd['head']['date'][:10]})" if upd["update"] else "✓ " + status + ", up to date")
            else:
                status = "" if r["exists"] else "folder missing"
            self.lib_list.InsertItem(i, lib["name"])
            for c, val in enumerate([src_txt, r["fp"], r["sym"], r["models"], status], start=1):
                self.lib_list.SetItem(i, c, str(val))
            self.lib_list.CheckItem(i, lib.get("enabled", True))
            if i % 2:
                self.lib_list.SetItemBackgroundColour(i, C["surface"])
            if "UPDATE" in status:
                self.lib_list.SetItemTextColour(i, C["warning"])
            elif status.startswith("error"):
                self.lib_list.SetItemTextColour(i, C["danger"])
        self._filling = False
        st = eng.pc_status()
        ok = st["parts_var"] and Path(st["parts_var"]) == self.root and st["managed_fp"] > 0
        self.pc_status.SetLabel("✓ This PC is set up" if ok else "! This PC is not set up yet")
        self.pc_status.SetForegroundColour(C["success"] if ok else C["warning"])
        self.pc_counts.SetLabel(f"{sum(r['fp'] for r in self.rows)} footprint libraries · "
                                f"{sum(r['sym'] for r in self.rows)} symbol libraries · "
                                f"{sum(r['models'] for r in self.rows)} 3D models")
        self.pc_detail.SetLabel(
            f"KiCad {self.ver} config: {paths.kicad_cfg_dir(self.ver)}\n"
            f"CWN_PARTS = {st['parts_var'] or '(not set)'}\n"
            f"Templates = {st['templates'] or '(not set)'}\n"
            f"Libraries registered by this program: {st['managed_fp']} footprint\n"
            f"KiCad toolbar button: {'installed' if st['plugin'] else 'no'}   ·   "
            f"Start menu shortcut: {'yes' if st['shortcut'] else 'no'}")
        self.panel.Layout()

    def _first_run(self):
        if not self.root.is_dir():
            wx.MessageBox(f"The parts folder was not found:\n{self.root}\n\nMake sure the CrossWise Nordic "
                          "SharePoint library is synced with OneDrive, or use Change… to pick the KiCAD_parts folder.",
                          APP_NAME, wx.ICON_WARNING, self)
            return
        if not self.settings.get("setup_done"):
            if wx.MessageBox("This PC has not been set up yet.\n\nAdd all CrossWise libraries, 3D models and "
                             "templates to KiCad now?", APP_NAME, wx.YES_NO | wx.ICON_QUESTION, self) == wx.YES:
                self._on_sync(None)

    # ── events: top ──────────────────────────────────────────────────────────

    def _on_version(self, _e):
        self.ver = self.ver_choice.GetStringSelection()
        self._save_settings()
        self.refresh()

    def _on_change_root(self, _e):
        with wx.DirDialog(self, "Pick the KiCAD_parts folder", str(self.root)) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.root = Path(dlg.GetPath())
                self.root_txt.SetValue(str(self.root))
                self._save_settings()
                self.refresh()

    def _on_opt(self, _e):
        self._save_settings()

    def _on_sync(self, _e):
        o = {k: cb.GetValue() for k, cb in self.opt.items()}

        def job():
            self.engine().sync_pc(**o)
            self.settings["setup_done"] = True
            wx.CallAfter(self._save_settings)
        self.run(job)

    # ── events: libraries ────────────────────────────────────────────────────

    def _on_lib_check(self, e):
        if getattr(self, "_filling", False) or self.busy:
            return
        i = e.GetIndex()
        eng = self.engine()
        cat = eng.catalog()
        lib = catalog.find_lib(cat, self.rows[i]["lib"]["id"])
        lib["enabled"] = self.lib_list.IsItemChecked(i)
        eng.save(cat)
        self.rows[i]["lib"]["enabled"] = lib["enabled"]
        self.log(f"{lib['name']} {'enabled' if lib['enabled'] else 'disabled'} - click 'Set up and sync this PC' "
                 f"to apply.", "muted")

    def _on_check(self, _e):
        def job():
            self.log("\nChecking GitHub for updates ...", "head")
            self._updates = self.engine().check_updates()
            n = sum(1 for u in self._updates.values() if u.get("update"))
            self.log(f"{n} update(s) available." if n else "Everything is up to date.", "ok")
        self.run(job)

    def _on_update_sel(self, _e):
        lib = self._selected_lib()
        if not lib:
            return
        if lib["source"]["type"] != "github":
            wx.MessageBox("Only GitHub libraries can be updated. Folders on SharePoint are always current.",
                          APP_NAME, wx.ICON_INFORMATION, self)
            return
        self.run(lambda: self.engine().update([lib["id"]]), done=self._clear_updates)

    def _on_update_all(self, _e):
        self.run(lambda: self.engine().update(), done=self._clear_updates)

    def _clear_updates(self):
        self._updates = {}
        self.refresh()

    def _on_open_folder(self, _e):
        lib = self._selected_lib()
        if lib:
            d = self.root / lib["folder"]
            os.startfile(d if d.exists() else self.root)

    def _on_remove(self, _e):
        lib = self._selected_lib()
        if not lib:
            return
        if wx.MessageBox(f"Remove '{lib['name']}' from the catalog?\n\nIts KiCad entries are removed at the next "
                         f"sync. The files in '{lib['folder']}' are NOT deleted (use Clean up for that).",
                         APP_NAME, wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
            return
        eng = self.engine()
        cat = eng.catalog()
        cat["libraries"] = [l for l in cat["libraries"] if l["id"] != lib["id"]]
        eng.save(cat)
        self.refresh()

    def _add_github_lib(self, entry):
        eng = self.engine()
        cat = eng.catalog()
        if any(l["source"].get("repo", "").lower() == entry["source"]["repo"].lower() for l in cat["libraries"]):
            self.log(f"{entry['name']} is already in the list.", "muted")
            return None
        entry = dict(entry, enabled=True)
        entry["id"] = catalog.unique_id(cat, entry.get("id") or catalog.slug(entry["name"]))
        cat["libraries"].append(entry)
        eng.save(cat)
        self.log(f"Added {entry['name']} ({entry['source']['repo']})", "ok")
        return entry

    def _on_presets(self, _e):
        cat = self.engine().catalog()
        have = {l["source"].get("repo", "").lower() for l in cat["libraries"]}
        choices = [p for p in catalog.PRESETS if p["source"]["repo"].lower() not in have]
        if not choices:
            wx.MessageBox("All preset libraries are already added.", APP_NAME, wx.ICON_INFORMATION, self)
            return
        with wx.MultiChoiceDialog(self, "Pick libraries to download from GitHub into the parts folder:",
                                  "Popular GitHub libraries",
                                  [f"{p['name']}  —  github.com/{p['source']['repo']}" for p in choices]) as dlg:
            if dlg.ShowModal() != wx.ID_OK or not dlg.GetSelections():
                return
            added = [self._add_github_lib(choices[i]) for i in dlg.GetSelections()]
        ids = [a["id"] for a in added if a]
        if ids:
            self.run(lambda: self.engine().update(ids))

    def _on_add_github(self, _e):
        dlg = GithubDialog(self)
        if dlg.ShowModal() == wx.ID_OK:
            entry = dlg.entry()
            dlg.Destroy()
            added = self._add_github_lib(entry)
            if added:
                self.run(lambda: self.engine().update([added["id"]]))
        else:
            dlg.Destroy()

    def _on_add_folder(self, _e):
        with wx.DirDialog(self, "Pick a folder with KiCad libraries", str(self.root)) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            src = Path(dlg.GetPath())
        eng = self.engine()
        cat = eng.catalog()
        if self.root in src.parents and src.parent != self.root:
            src = self.root / src.relative_to(self.root).parts[0]
        if src.parent != self.root:
            dest = self.root / src.name
            if wx.MessageBox(f"Copy '{src}' into the shared parts folder as '{dest.name}'?",
                             APP_NAME, wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
                return
            import shutil

            def job():
                self.log(f"Copying {src} ...")
                shutil.copytree(src, dest, dirs_exist_ok=True)
                self._register_folder(dest.name)
            self.run(job)
            return
        self._register_folder(src.name)
        self.refresh()

    def _register_folder(self, name):
        eng = self.engine()
        cat = eng.catalog()
        if any(l["folder"].lower() == name.lower() for l in cat["libraries"]):
            self.log(f"{name} is already in the catalog.", "muted")
            return
        cat["libraries"].append({"id": catalog.unique_id(cat, catalog.slug(name)), "name": name, "folder": name,
                                 "source": {"type": "local"}, "enabled": True})
        eng.save(cat)
        self.log(f"Added folder {name}. Click 'Set up and sync this PC' to register it in KiCad.", "ok")

    def _on_import_zip(self, _e):
        with wx.FileDialog(self, "Pick KiCad part / library ZIP(s)", wildcard="ZIP files (*.zip)|*.zip",
                           style=wx.FD_OPEN | wx.FD_MULTIPLE | wx.FD_FILE_MUST_EXIST) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.import_zips([Path(p) for p in dlg.GetPaths()])

    def import_zips(self, zips):
        if self.busy:
            wx.Bell()
            return
        try:
            infos = [(z, importer.inspect_zip(z)) for z in zips]
        except Exception as e:
            wx.MessageBox(f"Could not read ZIP: {e}", APP_NAME, wx.ICON_ERROR, self)
            return
        dlg = ImportDialog(self, infos, self.engine().catalog(), self.settings.get("last_import_folder"))
        if dlg.ShowModal() != wx.ID_OK:
            dlg.Destroy()
            return
        folder, as_library = dlg.result()
        dlg.Destroy()
        self.settings["last_import_folder"] = folder
        self._save_settings()

        def job():
            eng = self.engine()
            cat = eng.catalog()
            lib = next((l for l in cat["libraries"] if l["folder"].lower() == folder.lower()), None)
            if lib is None:
                lib = {"id": catalog.unique_id(cat, catalog.slug(folder)), "name": folder, "folder": folder,
                       "source": {"type": "local"}, "enabled": True}
                cat["libraries"].append(lib)
                eng.save(cat)
            for z, _info in infos:
                self.log(f"\n== Importing {z.name} ==", "head")
                importer.import_zip(z, self.root, lib, self.ver, self.log, as_library=as_library)
            eng.sync_pc(fix_models=True, templates=self.opt["templates"].GetValue())
        self.run(job)

    # ── events: clean up ─────────────────────────────────────────────────────

    def _on_clean_scan(self, _e):
        def job():
            self.log("\nScanning parts folder for clean-up ...", "head")
            self.findings = health.scan(self.root, self.engine().catalog())
            total = sum(f["size"] for f in self.findings)
            self.log(f"{len(self.findings)} finding(s), {health.human(total)} in total.", "ok")
        self.run(job, done=self._fill_cleanup)

    def _fill_cleanup(self):
        self.clean_list.DeleteAllItems()
        for i, f in enumerate(self.findings):
            rel = f["path"].relative_to(self.root) if self.root in f["path"].parents else f["path"]
            self.clean_list.InsertItem(i, f["kind"])
            self.clean_list.SetItem(i, 1, str(rel))
            self.clean_list.SetItem(i, 2, health.human(f["size"]))
            self.clean_list.SetItem(i, 3, f["detail"])
            self.clean_list.CheckItem(i, f["default"])
        self.nb.SetSelection(2)

    def _on_clean_apply(self, _e):
        picked = [f for i, f in enumerate(self.findings) if self.clean_list.IsItemChecked(i)]
        if not picked:
            return
        size = health.human(sum(f["size"] for f in picked))
        if wx.MessageBox(f"Move {len(picked)} item(s) ({size}) to the Recycle Bin?\n\n"
                         + "\n".join(str(f["path"].relative_to(self.root)) for f in picked[:12])
                         + ("\n..." if len(picked) > 12 else ""),
                         APP_NAME, wx.YES_NO | wx.ICON_WARNING, self) != wx.YES:
            return

        def job():
            health.recycle([f["path"] for f in picked], self.root)
            self.log(f"Moved {len(picked)} item(s) to the Recycle Bin.", "ok")
            self.findings = health.scan(self.root, self.engine().catalog())
        self.run(job, done=self._fill_cleanup)

    def _on_check_models(self, _e):
        self.run(lambda: self.engine().fix_models(dry_run=True))

    # ── events: part data ────────────────────────────────────────────────────

    def _on_parts_check(self, _e):
        def job():
            self.log("\n== Part data ==", "head")
            targets = parts.default_targets(self.root)
            if not targets:
                self.log("  No own libraries found (CrossWise_Parts or the company library).", "warn")
            self.part_rows = parts.scan(self.root, self.ver, targets)
            self.log("  " + parts.summary(self.part_rows), "ok")
        self.run(job, done=self._fill_parts)

    def _fill_parts(self):
        rows = self.part_rows
        if self.draft_only.GetValue():
            rows = [r for r in rows if r["status"].lower() == parts.DRAFT.lower()]
        rows = sorted(rows, key=lambda r: (r["kind"] != "symbol", r["status"].lower() != "draft", r["lib"], r["name"]))
        self.parts_shown = rows
        self.parts_list.DeleteAllItems()
        for i, r in enumerate(rows):
            self.parts_list.InsertItem(i, r["lib"])
            self.parts_list.SetItem(i, 1, r["name"] if r["kind"] == "symbol" else f"{r['name']} (footprint)")
            self.parts_list.SetItem(i, 2, r["status"] or "-")
            self.parts_list.SetItem(i, 3, "; ".join(r["problems"]) or "✓ OK")
            if r["status"].lower() == parts.DRAFT.lower():
                self.parts_list.SetItemTextColour(i, C["warning"])
            elif r["problems"]:
                self.parts_list.SetItemTextColour(i, C["danger"])
            if i % 2:
                self.parts_list.SetItemBackgroundColour(i, C["surface"])
        self.parts_summary.SetLabel(parts.summary(self.part_rows) if self.part_rows else "")
        self.nb.SetSelection(1)

    def _on_verify(self, _e):
        sel, i = [], self.parts_list.GetFirstSelected()
        while i != -1:
            sel.append(self.parts_shown[i])
            i = self.parts_list.GetNextSelected(i)
        sel = [r for r in sel if r["kind"] == "symbol"]
        if not sel:
            wx.MessageBox("Select one or more symbols in the list first.", APP_NAME, wx.ICON_INFORMATION, self)
            return
        with VerifyDialog(self, sel, self.settings.get("verifier_name", os.environ.get("USERNAME", ""))) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            fields, by = dlg.result()
        self.settings["verifier_name"] = by or self.settings.get("verifier_name", "")
        self._save_settings()

        def job():
            by_file = {}
            for r in sel:
                by_file.setdefault(r["file"], []).append(r["name"])
            for f, names in by_file.items():
                parts.verify(f, names, self.ver, fields, by=by, log=self.log)
            self.part_rows = parts.scan(self.root, self.ver)
            self.log("  " + parts.summary(self.part_rows), "ok")
        self.run(job, done=self._fill_parts)

    # ── events: projects ─────────────────────────────────────────────────────

    def _on_new_project(self, _e):
        tpls = projects.templates(self.root)
        if not tpls:
            wx.MessageBox("No CrossWise templates found in KiCAD_template\\CrossWise_KiCad\\templates.",
                          APP_NAME, wx.ICON_WARNING, self)
            return
        with NewProjectDialog(self, tpls) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            tpl, name, where, git = dlg.result()
        if projects.in_onedrive(where) and wx.MessageBox(
                f"{where} is synced by OneDrive. OneDrive and Git don't work well on the same folder.\n\n"
                "Create the project there anyway?", APP_NAME, wx.YES_NO | wx.ICON_WARNING, self) != wx.YES:
            return
        try:
            dest = projects.create(tpls[tpl], name, Path(where), git, log=self.log)
        except Exception as e:
            wx.MessageBox(str(e), APP_NAME, wx.ICON_WARNING, self)
            return
        self.settings["projects_dir"] = str(where)
        self._save_settings()
        if wx.MessageBox(f"Created {dest}.\n\nOpen the folder?", APP_NAME, wx.YES_NO | wx.ICON_INFORMATION,
                         self) == wx.YES:
            os.startfile(dest)

    def _on_fix_boards(self, _e):
        start = self.settings.get("boards_folder") or str(paths.find_share_root() or self.root.parent)
        with wx.DirDialog(self, "Folder with your KiCad projects (all boards below it are checked)",
                          defaultPath=start, style=wx.DD_DEFAULT_STYLE | wx.DD_DIR_MUST_EXIST) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            folder = Path(dlg.GetPath())
        self.settings["boards_folder"] = str(folder)
        self._save_settings()
        result = {}

        def check():
            result.update(self.engine().fix_boards(folder, dry_run=True))

        def ask():
            if not result or not result.get("paths"):
                self.log("  Nothing to fix.", "ok")
                return
            text = (f"Fix {result['paths']} 3D path(s) in {result['changed']} board(s)?\n\n"
                    "The boards are edited in place. The originals are saved in a backup ZIP first. "
                    "Close these boards in KiCad before you continue, or KiCad will overwrite the fix "
                    "when you save.")
            if result["open"]:
                text += f"\n\n{len(result['open'])} board(s) open in KiCad are skipped."
            if wx.MessageBox(text, APP_NAME, wx.YES_NO | wx.ICON_QUESTION, self) == wx.YES:
                self.run(lambda: self.engine().fix_boards(folder))

        self.run(check, done=ask)


class _ZipDrop(wx.FileDropTarget):
    def __init__(self, frame):
        super().__init__()
        self.frame = frame

    def OnDropFiles(self, x, y, filenames):
        zips = [Path(f) for f in filenames if f.lower().endswith(".zip")]
        if zips:
            wx.CallAfter(self.frame.import_zips, zips)
        return bool(zips)


class GithubDialog(wx.Dialog):
    def __init__(self, parent):
        super().__init__(parent, title="Add library from GitHub")
        s = wx.BoxSizer(wx.VERTICAL)
        g = wx.FlexGridSizer(2, 8, 8)
        g.AddGrowableCol(1)
        self.url = wx.TextCtrl(self, size=(420, -1))
        self.name = wx.TextCtrl(self)
        self.folder = wx.TextCtrl(self)
        self.prefix = wx.TextCtrl(self)
        for lbl, ctl in [("GitHub URL", self.url), ("Name", self.name), ("Folder in KiCAD_parts", self.folder),
                         ("Nickname prefix (optional)", self.prefix)]:
            g.Add(wx.StaticText(self, label=lbl), 0, wx.ALIGN_CENTER_VERTICAL)
            g.Add(ctl, 1, wx.EXPAND)
        s.Add(wx.StaticText(self, label="e.g. https://github.com/WurthElektronik/KiCad-Library"), 0, wx.ALL, 10)
        s.Add(g, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        s.Add(self.CreateButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, 10)
        self.SetSizerAndFit(s)
        self.url.Bind(wx.EVT_TEXT, self._auto)
        self.Bind(wx.EVT_BUTTON, self._ok, id=wx.ID_OK)

    def _auto(self, _e):
        try:
            repo = github.parse_repo(self.url.GetValue())
        except ValueError:
            return
        owner, name = repo.split("/")
        nice = name.replace("-", " ").replace("_", " ")
        nice = re.sub(r"(?i)\bkicad\b|\blibrar(y|ies)\b", "", nice).strip() or name
        self.name.SetValue(f"{owner} {nice}".strip() if nice.lower() != owner.lower() else owner)
        self.folder.SetValue(re.sub(r"[^\w\- ]", "", owner))

    def _ok(self, e):
        try:
            github.parse_repo(self.url.GetValue())
        except ValueError as ex:
            wx.MessageBox(str(ex), APP_NAME, wx.ICON_WARNING, self)
            return
        if not self.name.GetValue().strip() or not self.folder.GetValue().strip():
            wx.MessageBox("Name and folder are required.", APP_NAME, wx.ICON_WARNING, self)
            return
        e.Skip()

    def entry(self):
        e = {"name": self.name.GetValue().strip(), "folder": self.folder.GetValue().strip(),
             "source": {"type": "github", "repo": github.parse_repo(self.url.GetValue())}}
        if self.prefix.GetValue().strip():
            e["prefix"] = self.prefix.GetValue().strip()
        return e


class VerifyDialog(wx.Dialog):
    """Mark symbols Verified; optionally fill in missing fields at the same time."""

    def __init__(self, parent, rows, who):
        super().__init__(parent, title="Mark as verified")
        s = wx.BoxSizer(wx.VERTICAL)
        names = ", ".join(r["name"] for r in rows[:6]) + (" …" if len(rows) > 6 else "")
        t = wx.StaticText(self, label=f"{len(rows)} part(s): {names}")
        t.SetFont(ui_font(10, bold=True))
        s.Add(t, 0, wx.ALL, 10)
        s.Add(wx.StaticText(self, label="Only mark parts verified after checking footprint and pinout against "
                                        "the datasheet."), 0, wx.LEFT | wx.RIGHT, 10)
        g = wx.FlexGridSizer(2, 8, 8)
        g.AddGrowableCol(1)
        self.fields = {}
        for f in ("Manufacturer", "MPN", "Datasheet", "LCSC"):
            vals = {r["fields"].get(f, "").strip() for r in rows}
            single = len(rows) == 1
            val = next(iter(vals)) if single else ""
            if val in parts.EMPTY:
                val = ""
            g.Add(wx.StaticText(self, label=f), 0, wx.ALIGN_CENTER_VERTICAL)
            c = wx.TextCtrl(self, value=val, size=(380, -1))
            if not single:
                c.SetHint("leave empty to keep each part's own value")
            g.Add(c, 1, wx.EXPAND)
            self.fields[f] = (c, val)
        s.Add(g, 0, wx.EXPAND | wx.ALL, 10)
        self.record = wx.CheckBox(self, label="Record who verified it and when (Verified_By, Verified_Date)")
        self.record.SetValue(True)
        s.Add(self.record, 0, wx.LEFT | wx.RIGHT, 10)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(self, label="Verified by"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.who = wx.TextCtrl(self, value=who, size=(200, -1))
        row.Add(self.who)
        s.Add(row, 0, wx.ALL, 10)
        s.Add(self.CreateButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, 10)
        self.FindWindowById(wx.ID_OK).SetLabel("Mark verified")
        self.SetSizerAndFit(s)

    def result(self):
        # only fields the user actually changed or filled in
        out = {f: c.GetValue().strip() for f, (c, orig) in self.fields.items()
               if c.GetValue().strip() and c.GetValue().strip() != orig}
        return out, (self.who.GetValue().strip() if self.record.GetValue() else "")


class NewProjectDialog(wx.Dialog):
    def __init__(self, parent, tpls):
        super().__init__(parent, title="New KiCad project")
        s = wx.BoxSizer(wx.VERTICAL)
        g = wx.FlexGridSizer(2, 8, 8)
        g.AddGrowableCol(1)
        g.Add(wx.StaticText(self, label="Template"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.tpl = wx.Choice(self, choices=list(tpls))
        self.tpl.SetSelection(0)
        g.Add(self.tpl, 1, wx.EXPAND)
        g.Add(wx.StaticText(self, label="Project name"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.name = wx.TextCtrl(self, size=(320, -1))
        g.Add(self.name, 1, wx.EXPAND)
        g.Add(wx.StaticText(self, label="Create in"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.where = wx.DirPickerCtrl(self, path=str(projects.default_location()),
                                      style=wx.DIRP_USE_TEXTCTRL | wx.DIRP_SMALL)
        g.Add(self.where, 1, wx.EXPAND)
        s.Add(g, 0, wx.EXPAND | wx.ALL, 10)
        self.git = wx.CheckBox(self, label="Make it a Git repository (git init)")
        self.git.SetValue(projects.git_exe() is not None)
        self.git.Enable(projects.git_exe() is not None)
        s.Add(self.git, 0, wx.LEFT | wx.RIGHT, 10)
        s.Add(muted(wx.StaticText(self, label="The project gets its own folder named after it.")), 0, wx.ALL, 10)
        s.Add(self.CreateButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, 10)
        self.FindWindowById(wx.ID_OK).SetLabel("Create project")
        self.Bind(wx.EVT_BUTTON, self._ok, id=wx.ID_OK)
        self.SetSizerAndFit(s)

    def _ok(self, e):
        if not projects.NAME_RE.match(self.name.GetValue().strip()):
            wx.MessageBox("Enter a project name (letters, digits, space, '_', '-' or '.').", APP_NAME,
                          wx.ICON_INFORMATION, self)
            return
        if not self.where.GetPath():
            wx.MessageBox("Choose a folder for the project.", APP_NAME, wx.ICON_INFORMATION, self)
            return
        e.Skip()

    def result(self):
        return (self.tpl.GetStringSelection(), self.name.GetValue().strip(), self.where.GetPath(),
                self.git.GetValue())


class ImportDialog(wx.Dialog):
    NEW = "New library…"

    def __init__(self, parent, infos, cat, last):
        super().__init__(parent, title="Import from ZIP")
        s = wx.BoxSizer(wx.VERTICAL)
        lines = []
        for z, i in infos:
            lines.append(f"{z.name}:  {len(i['symbols']) + len(i['legacy'])} symbol file(s), "
                         f"{len(i['footprints'])} footprint(s), {len(i['models'])} 3D model(s)")
        s.Add(wx.StaticText(self, label="\n".join(lines)), 0, wx.ALL, 10)
        is_lib = any(i["kind"] == "library" for _z, i in infos)
        self.mode = wx.RadioBox(self, label="How to import", choices=[
            "Merge the parts into a library (one symbol file, one footprint folder)",
            "Unpack as a library of its own (for whole libraries)"], majorDimension=1)
        self.mode.SetSelection(1 if is_lib else 0)
        s.Add(self.mode, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(self, label="Library:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        local = [l["folder"] for l in cat["libraries"] if l["source"]["type"] != "github"]
        self.choice = wx.Choice(self, choices=local + [self.NEW])
        default = last if last in local else ("CrossWise_Parts" if "CrossWise_Parts" in local else None)
        self.choice.SetStringSelection(default or self.NEW)
        row.Add(self.choice, 0, wx.RIGHT, 6)
        stem = re.sub(r"(?i)[_\- ]?(kicad|lib|library)$", "", infos[0][0].stem)
        self.new_name = wx.TextCtrl(self, value="CrossWise_Parts" if not is_lib else stem, size=(220, -1))
        row.Add(self.new_name, 1)
        s.Add(row, 0, wx.EXPAND | wx.ALL, 10)
        s.Add(self.CreateButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, 10)
        self.choice.Bind(wx.EVT_CHOICE, self._upd)
        self._upd(None)
        self.SetSizerAndFit(s)

    def _upd(self, _e):
        self.new_name.Enable(self.choice.GetStringSelection() == self.NEW)

    def result(self):
        sel = self.choice.GetStringSelection()
        folder = re.sub(r'[<>:"/\\|?*]+', "_", self.new_name.GetValue().strip()) if sel == self.NEW else sel
        return folder or "CrossWise_Parts", self.mode.GetSelection() == 1


def main(from_kicad=False):
    app = wx.App(False)
    Frame(from_kicad).Show()
    app.MainLoop()
