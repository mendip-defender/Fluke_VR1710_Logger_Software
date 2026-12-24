"""Opens and saves recordings in any supported format."""

from __future__ import annotations

import csv
from pathlib import Path

from . import fpq, xmlfile
from .model import TREND_COLUMNS, Recording, from_ms

OPEN_PATTERNS = ("*.fpq", "*.xml", "*.xml.gz")
SAVE_SUFFIXES = (".fpq", ".xml", ".xml.gz", ".csv")


def read(path: str | Path, warnings: list[str] | None = None) -> Recording:
    """The content decides the format, not the name."""
    path = Path(path)
    with open(path, "rb") as f:
        start = f.read(512)
    if start.startswith(fpq.MAGIC):
        return fpq.read(path, warnings)
    if start.startswith(b"\x1f\x8b") or start.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
        try:
            return xmlfile.read(path)
        except (SyntaxError, KeyError, EOFError, OSError) as error:  # ParseError is a SyntaxError
            raise ValueError(f"{path.name} is not a readable VR1710 XML recording ({error})") from error
    raise ValueError(f"{path.name} is not a .fpq or VR1710 XML recording")


def write(rec: Recording, path: str | Path) -> Path:
    path = Path(path)
    name = path.name.lower()
    if name.endswith(".fpq"):
        fpq.write(rec, path)
    elif name.endswith((".xml", ".xml.gz")):
        xmlfile.write(rec, path)
    elif name.endswith(".csv"):
        write_csv(rec, path)
    else:
        raise ValueError(f"choose a name ending in {', '.join(SAVE_SUFFIXES)}")
    return path


def write_csv(rec: Recording, path: Path) -> None:
    """Voltage and frequency only, one row per reading."""
    columns = [rec.trend.get(c).tolist() for c in TREND_COLUMNS]
    with open(path, "w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["time", *TREND_COLUMNS])
        for t, *row in zip(rec.trend.t.tolist(), *columns, strict=True):
            out.writerow([from_ms(t).isoformat(sep=" "), *("" if v != v else f"{v:.3f}" for v in row)])
