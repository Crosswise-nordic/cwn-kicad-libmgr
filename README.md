# cwn-kicad-libmgr: CrossWise Library Manager (v5)

CrossWise Nordic's own library manager for easy installation of large libraries into KiCad.
It sets up KiCad on a PC with all CrossWise libraries, 3D models and templates, and keeps them up to date.
It replaces `kicad_lib_manager_v4.py` / `add_kicad_librariesV2.py` (in `ROD_Project\python`).

## New PC

1. Install KiCad. Make sure the CrossWise Nordic SharePoint library is synced with OneDrive.
2. In KiCad: **Plugin and Content Manager → Manage…** → add this repository URL (once per PC):
   `https://raw.githubusercontent.com/Crosswise-nordic/cwn-kicad-libmgr/main/pcm/repository.json`
3. Pick the **CrossWise Nordic** repository → **CrossWise Library Manager** → Install → Apply.
4. Open the PCB editor and click the CrossWise toolbar button. Answer **Yes** to "set up this PC". Restart KiCad.

Without the package you can also double-click **`CrossWise_KiCad\CrossWise Library Manager.cmd`** on SharePoint.
You don't need to install Python or Git: the program runs on the Python that comes with KiCad. It finds the
synced SharePoint folder by itself. Setup also creates a Start menu and desktop shortcut.

## Releasing a new version (for the maintainer)

1. Bump `VERSION` in `cwn_libmgr/__init__.py`.
2. `"C:\Program Files\KiCad\10.0\bin\python.exe" tools\build_pcm.py` rebuilds `pcm/` (zip, packages.json, repository.json).
3. Commit and push. KiCad's PCM offers the update on every PC.

`tools/make_icons.py` rebuilds the icons from `cwn_libmgr/assets/mark.png`. The look follows the CrossWise Nordic
design system: navy header with the white logo, action blue `#3D5AF1` for the one primary button, Open Sans with a
Segoe UI fallback.

## Developing in PyCharm

Use `C:\Program Files\KiCad\10.0\bin\python.exe` as the project interpreter, not Anaconda: the GUI needs KiCad's
wxPython, and the program must run on what a fresh PC has. Run `run_libmgr.pyw`.

## What it does

| | |
|---|---|
| **Libraries** | Every folder in `KiCAD_parts` is one library. All footprint folders and `.kicad_sym` files inside it are added to KiCad's *global* tables, as `${CWN_PARTS}/...`, so the same entries work on every PC. Entries you add in KiCad yourself are never changed. The program's own entries are marked `[CWN]` in their description. |
| **GitHub libraries** | Würth, Espressif and others are downloaded into `KiCAD_parts/<folder>` without Git. **Check for updates** costs one API call per library. **Update** downloads only the files that changed and deletes files that were removed upstream. The state is kept in `<folder>/.cwn_manifest.json`. |
| **3D models** | Checks every `(model ...)` link. It sets path variables where the library expects them (e.g. `WE_3DMODEL_DIR` for Würth). It rewrites broken links, such as `C:\Users\marcl\...` from the old PC, to `${CWN_PARTS}/...` when the file exists somewhere in `KiCAD_parts`. Anything still missing is listed. Originals are zipped to `%APPDATA%\CrossWiseLibMgr\backups` first. |
| **ZIP import** | Drop part ZIPs (SamacSys, Ultra Librarian, SnapEDA, Würth single parts) on the window. Parts are merged into one library (default `CrossWise_Parts`) with one symbol file, one `.pretty` and one `.3dshapes` folder. The symbol's Footprint field and the footprint's 3D model are linked automatically. Every imported symbol gets the fields Manufacturer, MPN, Datasheet, LCSC (filled from the vendor's own fields where possible) and Status = **Draft**. A ZIP with a whole library is unpacked as a library of its own. |
| **Templates** | Sets `KICAD_USER_TEMPLATE_DIR` and `CROSSWISE_LIB`, so the JLCPCB templates and the CrossWise library/worksheet show up. |
| **Part data** | Checks our own libraries (`CrossWise_Parts` and the company library): missing or empty Manufacturer, MPN, Datasheet, LCSC and Status fields, Draft parts, Footprint fields that point to a footprint that doesn't exist, and footprints without a 3D model or with a missing 3D file (logos and other board-only footprints don't need one). **Mark as verified…** sets Status = Verified once footprint and pinout are checked against the datasheet. It can also record Verified_By / Verified_Date and fill in missing fields. Library files are backed up and checked with `kicad-cli` before they are written. |
| **Clean up** | Lists nested git clones, duplicate footprint folders, `.bak` files, empty and unregistered folders, **only inside the parts folder**. `.git` folders are never listed, and folders holding a KiCad project (`*.kicad_pro`) are skipped completely. Ticked items go to the Recycle Bin. The program refuses to remove anything outside the parts folder, a `.git` folder or a project. |
| **3D paths in boards** | *Projects → Fix 3D paths in boards…* checks every `.kicad_pcb` below a folder you pick. Boards keep their own copy of each footprint, so old paths survive there. Old variable names become current ones (`WE_3DMODELS_DIR` → `WE_3DMODEL_DIR`, `KICAD9_3DMODEL_DIR` → `KICAD10_3DMODEL_DIR`), and old-PC paths are pointed at the file in `KiCAD_parts`. It shows what it will change and asks first. Boards open in KiCad are skipped. Originals are zipped to `%APPDATA%\CrossWiseLibMgr\backups`. |
| **New project** | *Projects → New project…* copies a CrossWise template, renames its files to the project name and writes a KiCad `.gitignore`. It can also run `git init`. Keep projects in Git, outside OneDrive and SharePoint; the program warns if you pick a OneDrive folder. |

The list of libraries is shared in `KiCAD_parts/cwn_libraries.json`. Per-PC settings are in `%APPDATA%\CrossWiseLibMgr\settings.json`.
Backups of KiCad's tables are in `%APPDATA%\CrossWiseLibMgr\backups`.

## Command line (e.g. a scheduled task)

```
"C:\Program Files\KiCad\10.0\bin\python.exe" run_libmgr.pyw --check     # list updates
"C:\Program Files\KiCad\10.0\bin\python.exe" run_libmgr.pyw --update    # update GitHub libs + sync
"C:\Program Files\KiCad\10.0\bin\python.exe" run_libmgr.pyw --sync      # just sync this PC
"C:\Program Files\KiCad\10.0\bin\python.exe" run_libmgr.pyw --check-parts  # part data check, exit code 1 if anything needs attention
```
The output also goes to `%APPDATA%\CrossWiseLibMgr\last_run.log`.

GitHub allows 60 API calls per hour without a login. If you hit that, add `"github_token": "..."` to settings.json.
