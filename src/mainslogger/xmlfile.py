"""The open XML recording format (see docs/xml-format.md and recording.xsd)."""

from __future__ import annotations

import gzip
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import numpy as np

from .model import TREND_COLUMNS, Event, Recording, Table, from_ms, to_ms

NS = "urn:mains-logger:recording:1"
_Q = f"{{{NS}}}"


def _time(ms: int) -> str:
    return from_ms(ms).isoformat(timespec="milliseconds" if ms % 1000 else "seconds")


def _strings(values: np.ndarray) -> list[str]:
    """Shortest text that reads back as exactly the same 32-bit value."""
    unique, index = np.unique(np.asarray(values, np.float32), return_inverse=True)
    text = [str(v) if v == v else "NaN" for v in unique]
    return [text[i] for i in index.tolist()]


def _open(path: Path, mode: str):
    return gzip.open(path, mode) if path.suffix.lower() == ".gz" else open(path, mode)


def _attrs(**values) -> str:
    return "".join(f" {k.replace('_', '-')}={quoteattr(str(v))}" for k, v in values.items() if v not in (None, ""))


def write(rec: Recording, path: str | Path) -> None:
    """Write a recording. A path ending in .gz is compressed."""
    rec.validate()
    with _open(Path(path), "wb") as raw:

        def out(line: str) -> None:
            raw.write(line.encode() + b"\n")

        out('<?xml version="1.0" encoding="UTF-8"?>')
        span = _attrs(start=_time(rec.start_ms), end=_time(rec.end_ms), interval_ms=rec.interval_ms)
        out(f'<recording xmlns="{NS}"{span}>')
        out(f"  <instrument{_attrs(model=rec.model, serial=rec.serial, firmware=rec.firmware)}/>")
        out("  <settings" + _attrs(
            nominal_voltage=rec.nominal_v, nominal_frequency=rec.nominal_hz, dip_threshold=rec.dip_v,
            swell_threshold=rec.swell_v, transient_threshold=rec.transient_v) + "/>")  # fmt: skip
        for tag in ("site", "client", "notes"):
            if value := getattr(rec, tag):
                out(f"  <{tag}>{escape(value)}</{tag}>")
        for tag, table in (("trend", rec.trend), ("quality", rec.quality)):
            out(f"  <{tag} columns={quoteattr(' '.join(table.cols))}>")
            columns = [_strings(v) for v in table.cols.values()]
            for t, *row in zip(table.t.tolist(), *columns, strict=True):
                out(f'    <r t="{_time(t)}">{" ".join(row)}</r>')
            out(f"  </{tag}>")
        out("  <events>")
        for e in rec.events:
            value = None if e.value is None else _strings(np.array([e.value]))[0]
            head = _attrs(kind=e.kind, start=_time(e.start_ms), duration_ms=e.duration_ms, value=value,
                          channel=e.channel)  # fmt: skip
            if e.waveform is None:
                out(f"    <event{head}/>")
            else:
                wave = " ".join(_strings(e.waveform))
                out(f"    <event{head}><waveform{_attrs(step_us=e.waveform_step_us)}>{wave}</waveform></event>")
        out("  </events>")
        out("</recording>")


def _ms(text: str) -> int:
    value = datetime.fromisoformat(text)
    if value.tzinfo is not None:
        raise ValueError(f"times are in the logger's own clock and must not have a time zone: {text}")
    return to_ms(value)


def read(path: str | Path) -> Recording:
    rec = Recording()
    rows: list[tuple[int, list[float]]] = []
    columns = ""
    seen_root = False
    with _open(Path(path), "rb") as f:
        parent = None
        for action, el in ET.iterparse(f, ("start", "end")):
            tag = el.tag.removeprefix(_Q)
            if action == "start":
                if not seen_root:
                    if el.tag != f"{_Q}recording":
                        raise ValueError(f"{path}: not a VR1710 XML recording")
                    seen_root = True
                    rec.start_ms, rec.end_ms = _ms(el.attrib["start"]), _ms(el.attrib["end"])
                    rec.interval_ms = int(el.get("interval-ms", "0"))
                elif tag in ("trend", "quality"):
                    parent, rows, columns = el, [], el.get("columns", "")
                continue
            if tag == "r":
                rows.append((_ms(el.attrib["t"]), [float(x) for x in (el.text or "").split()]))
                if len(rows) % 1000 == 0 and parent is not None:
                    parent.clear()  # keep memory flat on long recordings
            elif tag in ("trend", "quality"):
                names = columns.split()
                if tag == "trend" and (bad := set(names) - set(TREND_COLUMNS)):
                    raise ValueError(f"{path}: unknown trend columns {sorted(bad)}")
                if any(len(v) != len(names) for _, v in rows):
                    raise ValueError(f"{path}: a <{tag}> row does not match its columns")
                data = np.array([v for _, v in rows], np.float32).reshape(len(rows), len(names))
                table = Table([t for t, _ in rows], {n: data[:, i] for i, n in enumerate(names)})
                setattr(rec, tag, table)
            elif tag == "instrument":
                rec.model, rec.serial = el.get("model", ""), el.get("serial", "")
                rec.firmware = el.get("firmware", "")
            elif tag == "settings":
                rec.nominal_v = float(el.get("nominal-voltage", 230))
                rec.nominal_hz = float(el.get("nominal-frequency", 50))
                for name, attr in (("dip_v", "dip"), ("swell_v", "swell"), ("transient_v", "transient")):
                    if (value := el.get(f"{attr}-threshold")) is not None:
                        setattr(rec, name, float(value))
            elif tag in ("site", "client", "notes"):
                setattr(rec, tag, el.text or "")
            elif tag == "event":
                wave = el.find(f"{_Q}waveform")
                duration, value = el.get("duration-ms"), el.get("value")
                rec.events.append(
                    Event(
                        kind=el.attrib["kind"],
                        start_ms=_ms(el.attrib["start"]),
                        duration_ms=None if duration is None else int(duration),
                        value=None if value is None else float(value),
                        channel=el.get("channel", "L1N"),
                        waveform=None if wave is None else np.array((wave.text or "").split(), np.float32),
                        waveform_step_us=None if wave is None else float(wave.get("step-us", 0)) or None,
                    )
                )
    return rec
