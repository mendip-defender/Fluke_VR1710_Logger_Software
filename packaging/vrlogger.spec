# PyInstaller: pyinstaller packaging/vrlogger.spec
# Builds one folder with two programs: vrlogger (command line) and vrlogger-gui (desktop app).
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).parent
launchers = Path(workpath)
launchers.mkdir(parents=True, exist_ok=True)
(launchers / "cli_start.py").write_text("from vrlogger.cli import main\nraise SystemExit(main())\n")
(launchers / "gui_start.py").write_text("from vrlogger.gui.app import main\nraise SystemExit(main())\n")

hidden = collect_submodules("keyring.backends") + ["vrlogger.gui.app"]
skip = ["PySide6.QtWebEngineCore", "PySide6.QtQml", "PySide6.QtQuick", "matplotlib", "scipy", "tkinter", "PyQt5", "PyQt6"]


def program(script, name, console):
    a = Analysis([str(launchers / script)], pathex=[str(root / "src")], hiddenimports=hidden, excludes=skip)
    exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name=name, console=console)
    return exe, a


cli, cli_parts = program("cli_start.py", "vrlogger", True)
gui, gui_parts = program("gui_start.py", "vrlogger-gui", False)
COLLECT(cli, cli_parts.binaries, cli_parts.datas, gui, gui_parts.binaries, gui_parts.datas, name="vrlogger")
