"""KiCad PCB-editor toolbar button for the CrossWise Library Manager.

In the PCM package this file sits in the plugin folder next to `cwn_libmgr/`
and `run_libmgr.pyw`. The button opens the manager as its own process (with
the pythonw.exe that ships with KiCad), so its window and threads never block
KiCad.
"""
import os
import subprocess
import sys

import pcbnew

HERE = os.path.dirname(os.path.abspath(__file__))


class CrossWiseLibraryManager(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "CrossWise Library Manager"
        self.category = "Libraries"
        self.description = "Install, update and import CrossWise KiCad libraries"
        self.show_toolbar_button = True
        self.icon_file_name = os.path.join(HERE, "cwn_libmgr", "assets", "icon_24.png")

    def Run(self):
        pyw = os.path.join(sys.prefix, "pythonw.exe")
        if not os.path.exists(pyw):
            pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        subprocess.Popen([pyw, os.path.join(HERE, "run_libmgr.pyw"), "--from-kicad"], close_fds=True)


CrossWiseLibraryManager().register()
