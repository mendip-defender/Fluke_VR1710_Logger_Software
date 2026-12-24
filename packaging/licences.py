"""Add to a built program what its libraries' licences ask for, and gather their source code.

    python packaging/licences.py                 licence texts only
    python packaging/licences.py --sources DIR   also download the source of Qt, PySide6 and any system libraries

Run it after `pyinstaller packaging/mains-logger.spec`. The LGPL asks whoever passes on Qt to offer its source, and Qt's
own guidance is that a link to Qt's website is not enough, so the build publishes the sources beside the programs.
"""

import argparse
import importlib.metadata as metadata
import json
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
QT = "https://download.qt.io/official_releases"
UBUNTU = "https://launchpad.net/ubuntu/+archive/primary/+sourcefiles"
LICENCE_FILE = re.compile(r"(licen[sc]e|copying|notice|authors)[^/]*$", re.I)
# The wheels of these carry no licence text of their own.
OWN_TEXT = {"pyserial": ["pyserial.txt"], "pyside6-essentials": [], "shiboken6": []}

INTRO = """\
Mains Logger is under the MIT licence: see LICENSE and NOTICE.

This package uses Qt and Qt for Python (PySide6), version {qt}, under the GNU Lesser General Public License version 3.
Their copyright belongs to The Qt Company Ltd. and other contributors. The licence is in licenses/LGPL-3.0.txt and
licenses/GPL-3.0.txt. Qt is unmodified and is kept as separate library files in the _internal folder, so you may
replace those files with your own build of the same version. You may also change this package and reverse engineer it
to debug such changes.

Their source code is the "sources" download published beside this one, at
https://github.com/mendip-defender/Fluke_VR1710_Logger_Software/actions/workflows/build.yml
The program can be rebuilt from the same repository with packaging/mains-logger.spec.

Everything else in the package, with its licence texts in the licenses folder:

"""


def distributions(contents: dict) -> dict[str, metadata.Distribution]:
    """The Python packages that ended up in the program."""
    owners = metadata.packages_distributions()
    tops = set(contents["modules"]) | {re.split(r"[/\\.]", dest)[0] for dest, _ in contents["files"]}
    names = {name for top in tops for name in owners.get(top, [])} | {"pyinstaller"}
    found = {re.sub(r"[-_.]+", "-", name).lower(): metadata.distribution(name) for name in names}
    found.pop("mains-logger", None)
    return found


def system_packages(contents: dict) -> dict[str, tuple[str, str]]:
    """Ubuntu packages whose libraries were copied in: name -> (source package, source version)."""
    found = {}
    for source in {src for _, src in contents["files"] if src.startswith(("/lib/", "/usr/lib/"))}:
        real = str(Path(source).resolve())
        paths = [real, real.removeprefix("/usr")]
        answer = subprocess.run(["dpkg", "-S", *paths], capture_output=True, text=True).stdout
        owners = [line.split(":")[0] for line in answer.splitlines() if not line.startswith("diversion by")]
        owners = [name for name in owners if " " not in name]
        if not owners:
            raise SystemExit(f"No package owns {real}, so its licence is unknown")
        name = owners[0]
        query = ["dpkg-query", "-W", "-f=${source:Package} ${source:Version}\n", name]
        found[name] = tuple(subprocess.run(query, capture_output=True, text=True, check=True).stdout.split()[:2])
    return found


def add_licences(program: Path, contents: dict, packages: dict[str, tuple[str, str]]) -> None:
    out = program / "licenses"
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(HERE / "licenses", out)
    for name in ("LICENSE", "NOTICE"):
        shutil.copy(ROOT / name, program / name)

    lines = []
    for name, dist in sorted(distributions(contents).items()):
        texts = [f for f in dist.files or [] if LICENCE_FILE.search(f.as_posix()) and f.suffix not in (".py", ".pyc")]
        if not texts and name not in OWN_TEXT:
            raise SystemExit(f"{name} has no licence text: add one to packaging/licenses and OWN_TEXT")
        for text in texts:
            parts = [part for part in text.parts if part != ".."]
            target = out / name / Path(*parts[1:] if len(parts) > 1 else parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(text.locate(), target)
        licence = (dist.metadata.get("License-Expression") or dist.metadata.get("License") or "").splitlines()
        lines.append(f"{name} {dist.version}  {licence[0][:80] if licence else 'see licence text'}")

    python = [Path(sys.base_prefix) / "LICENSE.txt", Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"]
    text = next((path for path in python if path.exists()), None)
    if text is None:
        raise SystemExit("Python's own licence text was not found")
    shutil.copy(text, out / "python.txt")
    lines.append(f"python {sys.version.split()[0]}  PSF-2.0")

    for name, (_, version) in sorted(packages.items()):
        (out / "system").mkdir(exist_ok=True)
        shutil.copy(f"/usr/share/doc/{name}/copyright", out / "system" / f"{name}.txt")
        lines.append(f"{name} {version} (Ubuntu)  see licenses/system/{name}.txt")
    if packages:
        # The Ubuntu texts refer to these for the full wording of the common licences.
        shutil.copytree("/usr/share/common-licenses", out / "system" / "common-licenses")

    intro = INTRO.format(qt=metadata.version("PySide6-Essentials"))
    (program / "THIRD-PARTY.txt").write_text(intro + "\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def fetch(url: str, folder: Path) -> Path:
    target = folder / url.rsplit("/", 1)[1]
    print("Downloading", url, flush=True)
    with urllib.request.urlopen(url, timeout=120) as answer, open(target, "wb") as file:
        shutil.copyfileobj(answer, file)
    return target


def add_qt_notices(archive: Path, out: Path) -> None:
    """Qt contains other people's code too. Its source says where each of those licence texts is."""
    with tarfile.open(archive) as tar:
        members = {m.name: m for m in tar.getmembers() if m.isfile()}
        wanted = {name for name in members if "/LICENSES/" in name}
        for name in [n for n in members if n.endswith("qt_attribution.json")]:
            wanted.add(name)
            entries = json.loads(tar.extractfile(members[name]).read().decode("utf-8", "replace"), strict=False)
            for entry in entries if isinstance(entries, list) else [entries]:
                files = [entry.get("LicenseFile"), *entry.get("LicenseFiles", [])]
                folder = name.rsplit("/", 1)[0]
                wanted |= {f"{folder}/{file}" for file in files if file and f"{folder}/{file}" in members}
        for name in wanted:
            target = out / Path(*Path(name).parts[1:])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tar.extractfile(members[name]).read())
    if not wanted:
        raise SystemExit(f"No licence texts found in {archive.name}")
    print(f"{len(wanted)} licence files from {archive.name}")


def fetch_sources(program: Path, folder: Path, packages: dict[str, tuple[str, str]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    version = metadata.version("PySide6-Essentials")
    series = ".".join(version.split(".")[:2])
    for url in (
        f"{QT}/qt/{series}/{version}/submodules/qtbase-everywhere-src-{version}.tar.xz",
        f"{QT}/qt/{series}/{version}/submodules/qtsvg-everywhere-src-{version}.tar.xz",
        f"{QT}/QtForPython/pyside6/PySide6-{version}-src/pyside-setup-everywhere-src-{version}.tar.xz",
    ):
        archive = fetch(url, folder)
        add_qt_notices(archive, program / "licenses" / "qt" / archive.name.split("-everywhere")[0])
    for source, full_version in sorted(set(packages.values())):
        base = f"{UBUNTU}/{source}/{full_version}"
        control = fetch(f"{base}/{source}_{full_version.split(':')[-1]}.dsc", folder)
        listing = control.read_text(encoding="utf-8").split("\nFiles:")[1]
        for name in re.findall(r"^ [0-9a-f]{32} \d+ (\S+)$", listing, re.M):
            fetch(f"{base}/{name}", folder)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--program", type=Path, default=ROOT / "dist" / "mains-logger")
    parser.add_argument("--contents", type=Path, default=ROOT / "build" / "mains-logger" / "contents.json")
    parser.add_argument("--sources", type=Path, metavar="DIR")
    args = parser.parse_args()
    contents = json.loads(args.contents.read_text())
    packages = system_packages(contents) if sys.platform == "linux" else {}
    add_licences(args.program, contents, packages)
    if args.sources:
        fetch_sources(args.program, args.sources, packages)


if __name__ == "__main__":
    main()
