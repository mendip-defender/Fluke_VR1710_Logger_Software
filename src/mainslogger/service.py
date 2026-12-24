"""Starts the monitor automatically when the person signs in (Windows) or the computer starts (Linux)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

NAME = "mains-logger-monitor"


def _command() -> list[str]:
    if getattr(sys, "frozen", False):  # the packaged program
        folder = Path(sys.executable).parent
        # The windowed program does not leave a console open
        gui = folder / ("mains-logger-gui.exe" if os.name == "nt" else "mains-logger")
        return [str(gui if gui.exists() else sys.executable), "monitor"]
    python = Path(sys.executable)
    if os.name == "nt" and (python.parent / "pythonw.exe").exists():
        python = python.parent / "pythonw.exe"
    return [str(python), "-m", "mainslogger", "monitor"]


def _unit_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "systemd" / "user" / f"{NAME}.service"


def _run(*command: str) -> None:
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"{' '.join(command[:3])} failed: {(done.stderr or done.stdout).strip()}")


def install() -> str:
    if os.name == "nt":
        _run("schtasks", "/Create", "/F", "/SC", "ONLOGON", "/TN", NAME, "/TR", subprocess.list2cmdline(_command()))
        _run("schtasks", "/Run", "/TN", NAME)
        return "Automatic downloads are running, and will start whenever you sign in to Windows."
    path = _unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    command = " ".join('"' + c.replace("%", "%%").replace('"', '\\"') + '"' for c in _command())
    path.write_text(
        "[Unit]\nDescription=Mains Logger monitor\nAfter=network-online.target\n\n"
        f"[Service]\nExecStart={command}\nRestart=on-failure\nRestartSec=60\n\n"
        "[Install]\nWantedBy=default.target\n"
    )
    _run("systemctl", "--user", "daemon-reload")
    _run("systemctl", "--user", "enable", "--now", f"{NAME}.service")
    return (
        "Automatic downloads are running. To keep them running while nobody is signed in, also run:\n"
        "  loginctl enable-linger"
    )


def remove() -> str:
    if os.name == "nt":
        subprocess.run(("schtasks", "/End", "/TN", NAME), capture_output=True)
        _run("schtasks", "/Delete", "/F", "/TN", NAME)
    else:
        _run("systemctl", "--user", "disable", "--now", f"{NAME}.service")
        _unit_path().unlink(missing_ok=True)
    return "Automatic downloads are switched off."
