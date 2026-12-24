"""Pack a built program for release.

    python packaging/release.py

Run it after `licences.py --sources dist/sources`. It fills dist/release and dist/release-sources.

The .tar.gz keeps the links between Linux libraries and the permission to run the programs, which a .zip would lose.
"""

import re
import shutil
import sys
from pathlib import Path

from mainslogger import __version__

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"


def notes(version: str = __version__) -> str:
    """That version's section of the change log."""
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    found = re.search(rf"^## {re.escape(version)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not found or not found.group(1).strip():
        raise SystemExit(f"CHANGELOG.md has no section for {version}")
    return found.group(1).strip() + "\n"


def main() -> None:
    system, kind = ("windows", "zip") if sys.platform == "win32" else ("linux", "gztar")
    text = notes()
    for folder in ("release", "release-sources"):
        shutil.rmtree(DIST / folder, ignore_errors=True)
        (DIST / folder).mkdir()
    name = f"mains-logger-{__version__}"
    print(shutil.make_archive(str(DIST / "release" / f"{name}-{system}"), kind, DIST, "mains-logger"))
    # The sources are compressed already
    print(shutil.make_archive(str(DIST / "release-sources" / f"{name}-sources-{system}"), "tar", DIST, "sources"))
    (DIST / "release" / "notes.md").write_text(text, encoding="utf-8", newline="\n")
    (DIST / "release" / "version.txt").write_text(__version__, encoding="utf-8")


if __name__ == "__main__":
    main()
