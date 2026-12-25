# PyInstaller: pyinstaller packaging/mains-logger.spec
# Builds one folder with two programs: mains-logger (command line) and mains-logger-gui (desktop app).
# Run packaging/licences.py afterwards: a build must not be passed on without what that adds.
import json
import re
from pathlib import Path

from PyInstaller.depend.bindepend import get_imports
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).parent
launchers = Path(workpath)
launchers.mkdir(parents=True, exist_ok=True)
(launchers / "cli_start.py").write_text("from mainslogger.cli import main\nraise SystemExit(main())\n")
(launchers / "gui_start.py").write_text("from mainslogger.gui.app import main\nraise SystemExit(main())\n")

hidden = collect_submodules("keyring.backends") + ["mainslogger.gui.app"]
hidden += ["serial.urlhandler.protocol_socket"]  # looked up by name when connecting to an emulator
skip = ["PySide6.QtWebEngineCore", "PySide6.QtQml", "PySide6.QtQuick", "matplotlib", "scipy", "tkinter", "PyQt5", "PyQt6"]
skip += ["readline", "_gdbm"]  # these link to libraries under the GPL


# The app needs only the plugins that draw windows. The rest would bring in more libraries, such as GTK, and Qt's
# virtual keyboard, which is under the GPL and not the LGPL.
QT_PLUGINS = re.compile(
    r"plugins/(platforms/(lib)?q(windows|offscreen|xcb|wayland)\b|styles/|xcbglintegrations/"
    r"|platforminputcontexts/lib(compose|ibus)|wayland-shell-integration/)"
)
NOT_NEEDED = re.compile(r"opengl32sw|d3dcompiler|/translations/", re.I)


def trim(binaries):
    """Leave out unused Qt plugins, then the shared libraries that nothing left in the package asks for."""
    kept = []
    for entry in binaries:
        path = entry[0].replace("\\", "/")
        if NOT_NEEDED.search(path) or ("PySide6" in path and "/plugins/" in path and not QT_PLUGINS.search(path)):
            continue
        kept.append(entry)

    def droppable(entry):
        name = Path(entry[0]).name
        qt = re.match(r"(lib)?Qt6", name)
        system = entry[1].startswith(("/lib/", "/usr/lib/")) and entry[2] == "BINARY"
        return bool(qt or system) and "/plugins/" not in entry[0].replace("\\", "/")

    wanted, queue = set(), [e for e in kept if not droppable(e)]
    by_name = {}
    for entry in kept:
        by_name.setdefault(Path(entry[0]).name.lower(), []).append(entry)
    seen = {e[0] for e in queue}
    while queue:
        entry = queue.pop()
        wanted.add(entry[0])
        if entry[2] not in ("BINARY", "EXTENSION"):
            continue
        for name, _ in get_imports(entry[1]):
            for other in by_name.get(Path(name).name.lower(), []):
                if other[0] not in seen:
                    seen.add(other[0])
                    queue.append(other)
    return [e for e in kept if e[0] in wanted]


def program(script, name, console):
    a = Analysis([str(launchers / script)], pathex=[str(root / "src")], hiddenimports=hidden, excludes=skip)
    a.binaries = trim(a.binaries)
    present = {Path(e[0]).name for e in a.binaries}
    a.datas = [
        e
        for e in a.datas
        if not NOT_NEEDED.search(e[0].replace("\\", "/")) and (e[2] != "SYMLINK" or Path(e[1]).name in present)
    ]
    exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name=name, console=console)
    return exe, a


cli, cli_parts = program("cli_start.py", "mains-logger", True)
gui, gui_parts = program("gui_start.py", "mains-logger-gui", False)
COLLECT(cli, cli_parts.binaries, cli_parts.datas, gui, gui_parts.binaries, gui_parts.datas, name="mains-logger")

parts = (cli_parts, gui_parts)
contents = {
    "files": sorted({(e[0], str(e[1])) for a in parts for e in (*a.binaries, *a.datas) if e[2] != "SYMLINK"}),
    "modules": sorted({e[0].split(".")[0] for a in parts for e in a.pure}),
}
(launchers / "contents.json").write_text(json.dumps(contents))
