"""Reads and writes Fluke Power Log Classic .fpq files.

The layout comes from the format notes of the MIT-licensed fluke-fpq project (see NOTICE), checked and
corrected against files saved by Power Log 4.4 and 4.6. docs/fpq-format.md lists what is known.
"""

from __future__ import annotations

import re
import struct
from pathlib import Path

import numpy as np

from .model import DIP, GAP, INTERRUPTION, SWELL, TRANSIENT, TREND_COLUMNS, Event, Recording, Table

MAGIC = b"Fichero FPQ"
_MARKER = b"678901234"
_DAY = 86_400_000
_OLE_TO_UNIX_MS = 25569 * _DAY  # 1899-12-30 to 1970-01-01
_FAR = 400 * _DAY  # longer than the logger can record (339 days)
_WAVE_POINTS = 1280
_WAVE_SCALE = 32 * 2**0.5  # stored value to volts
WAVE_STEP_US = 1e6 / 32000  # 640 points per 50 Hz cycle

# record type: whole record size, including the type byte
_G, _F, _D, _P, _I, _J, _H, _K, _L, _HARM, _T, _X97 = b"GFDPIjHKL\\T\x97"
_SIZES = {_G: 77, _F: 30, _D: 22, _P: 22, _I: 18, _J: 18, _H: 65, _K: 22, _L: 22, _HARM: 1262, _T: 5153, _X97: 45}

_f64 = struct.Struct("<d")
_f32 = struct.Struct("<f")
_f3 = struct.Struct("<3f")
_harm = np.dtype({"names": ["avg"], "formats": ["<f4"], "offsets": [8], "itemsize": 24})
HARMONICS = tuple(f"h{n}" for n in range(2, 51))


class FpqError(ValueError):
    pass


def _to_ms(ole_days: float) -> int:
    return round(ole_days * _DAY) - _OLE_TO_UNIX_MS


def _to_ole(ms: int) -> float:
    return (ms + _OLE_TO_UNIX_MS) / _DAY


def threshold_to_volts(raw: float) -> float | None:
    """Transient sensitivity. 300 means transients are switched off."""
    return None if raw >= 300 else round((9 * raw - 710) / 95, 1)


def volts_to_threshold(volts: float | None) -> int:
    return 300 if volts is None else round((95 * volts + 710) / 9)


# --- reading ---------------------------------------------------------------------------------------------


def read(path: str | Path, warnings: list[str] | None = None) -> Recording:
    return parse(Path(path).read_bytes(), warnings)


def _header_text(data: bytes, pattern: bytes, default: str = "") -> str:
    found = re.search(pattern, data)
    return found.group(1).decode("latin-1").strip() if found else default


def parse(data: bytes, warnings: list[str] | None = None) -> Recording:
    warnings = warnings if warnings is not None else []
    marker = data.find(_MARKER, 0, 65536)
    if not data.startswith(MAGIC) or marker < 0 or len(data) < marker + 0x34:
        raise FpqError("not a Power Log .fpq file")
    head = data[:marker]
    dip, swell, raw = (
        float(_header_text(head, rb"Canal= *0.{0,40}?" + name + rb"= *(\d+)", "0"))
        for name in (b"Dip", b"Pico", b"Umbral")
    )
    serial = _header_text(head, rb"<ns>(.*?)</ns>")
    rec = Recording(
        serial="" if serial == "X" else serial,
        firmware=_header_text(head, rb"<fw>(.*?)</fw>"),
        interval_ms=round(_f64.unpack_from(data, marker + 0x20)[0] * _DAY),
        nominal_v=float(_header_text(head, rb"VNom= *([\d.]+)", "230")),
        nominal_hz=float(_header_text(head, rb"FNom= *([\d.]+)", "50")),
        dip_v=dip or None,
        swell_v=swell or None,
        transient_v=threshold_to_volts(raw) if raw else None,
    )
    expected = struct.unpack_from("<I", data, marker + 0x30)[0]

    records: list[list] = []  # [type, time in ms, offset]
    p = marker + 0x34
    size = len(data)
    while p < size:
        kind = data[p]
        length = _SIZES.get(kind)
        if length is None:
            if data.count(0, p) == size - p:
                break  # zero padding at the end is normal
            warnings.append(f"Stopped at an unknown record (type {kind:#x}); {size - p} bytes were not read.")
            break
        if p + length > size:
            warnings.append("The file is cut short; everything before the cut was read.")
            break
        records.append([kind, _to_ms(_f64.unpack_from(data, p + 1)[0]), p])
        p += length
    if len(records) != expected and not warnings:
        warnings.append(f"The header says {expected} records but the file has {len(records)}.")

    durations = {
        i: round(_f64.unpack_from(data, r[2] + 9)[0] * _DAY) for i, r in enumerate(records) if r[0] in (_D, _P, _I, _J)
    }
    _repair_times(records, durations, rec.interval_ms, warnings)
    _build(rec, data, records, durations)
    return rec


def _repair_times(records: list, durations: dict[int, int], interval_ms: int, warnings: list[str]) -> None:
    """Undo Power Log's occasional impossible dates. Removed records get a time of None."""
    rows = [r[1] for r in records if r[0] == _G]
    if not rows:
        return
    middle = sorted(rows)[len(rows) // 2]

    def far(index: int) -> bool:
        return abs(records[index][1] - middle) > _FAR

    # A first segment dated decades away: its spacing is right, only its start is wrong. It ended where
    # the rest begins.
    lost = [r for r in records if r[0] == _G and abs(r[1] - middle) > _FAR]
    if lost:
        first, last = min(r[1] for r in lost), max(r[1] for r in lost)
        begin = min(r[1] for r in records if r[0] in (_G, _J) and abs(r[1] - middle) <= _FAR)
        for r in records:
            if first - _DAY <= r[1] <= last + _DAY:
                r[1] += begin - interval_ms - last
        warnings.append(f"The first {len(lost)} readings had an impossible date and were moved.")

    # An interruption can be split into two halves whose absurd durations add up to the true one.
    for i, duration in durations.items():
        if records[i][1] is None or (0 <= duration <= _FAR and not far(i)):
            continue
        if far(i):
            records[i][1] = None
            warnings.append("An event with an impossible date was left out.")
            continue
        other = next((j for j in durations if j > i and records[j][0] == records[i][0]
                      and records[j][1] is not None and far(j)), None)  # fmt: skip
        total = duration + durations[other] if other is not None else -1
        if 0 <= total <= _FAR:
            records[other][1] = None
        else:
            total = next((r[1] - interval_ms for r in records[i + 1 :] if r[0] == _G), records[i][1]) - records[i][1]
        durations[i] = max(0, total)
        warnings.append("An event with an impossible duration was corrected.")
    for i, r in enumerate(records):
        if r[1] is not None and far(i):
            r[1] = None


def _build(rec: Recording, data: bytes, records: list, durations: dict[int, int]) -> None:
    nan3 = (np.nan,) * 3
    rows: list[list] = []  # [t, voltage, neutral, frequency]
    quality: dict[int, dict[str, float]] = {}
    harmonics: dict[int, np.ndarray] = {}
    for i, (kind, t, p) in enumerate(records):
        if t is None:
            continue
        if kind == _G:
            rows.append([t, _f3.unpack_from(data, p + 18), _f3.unpack_from(data, p + 45), nan3])
        elif kind == _F:
            if rows and abs(rows[-1][0] - t) <= 1:
                rows[-1][3] = _f3.unpack_from(data, p + 18)
            else:
                rows.append([t, nan3, nan3, _f3.unpack_from(data, p + 18)])
        elif kind == _H:
            quality.setdefault(t, {})["thd"] = _f32.unpack_from(data, p + 26)[0]
        elif kind in (_K, _L):
            quality.setdefault(t, {})["pst" if kind == _K else "plt"] = _f32.unpack_from(data, p + 18)[0]
        elif kind == _HARM:
            harmonics[t] = np.frombuffer(data, _harm, 49, p + 71)["avg"]
        elif kind in (_D, _P):
            # Stamped with the time the event ended
            duration = max(0, durations[i])
            volts = _f32.unpack_from(data, p + 17)[0]
            rec.events.append(Event(DIP if kind == _D else SWELL, t - duration, duration, volts))
        elif kind in (_I, _J):
            rec.events.append(Event(INTERRUPTION if kind == _I else GAP, t, max(0, durations[i])))
        elif kind == _T:
            wave = np.frombuffer(data, "<f4", _WAVE_POINTS, p + 26)[::-1] / np.float32(_WAVE_SCALE)
            peak = float(wave[np.argmax(np.abs(wave))])
            rec.events.append(Event(TRANSIENT, t, None, peak, waveform=wave, waveform_step_us=WAVE_STEP_US))

    t = np.array([r[0] for r in rows], np.int64)
    values = np.array([r[1] + r[2] + r[3] for r in rows], np.float32).reshape(len(rows), 9)
    rec.trend = Table(t, {c: values[:, i] for i, c in enumerate(TREND_COLUMNS)})

    times = sorted(set(quality) | set(harmonics))
    cols = {name: [quality.get(t, {}).get(name, np.nan) for t in times] for name in ("thd", "pst", "plt")}
    if harmonics:
        blank = np.full(49, np.nan, np.float32)
        table = np.array([harmonics.get(t, blank) for t in times])
        cols |= {name: table[:, i] for i, name in enumerate(HARMONICS) if np.nansum(table[:, i]) > 0}
    rec.quality = Table(times, {k: v for k, v in cols.items() if not np.isnan(np.asarray(v, float)).all()})
    rec.events.sort(key=lambda e: e.start_ms)
    if rows:
        rec.start_ms, rec.end_ms = int(rec.trend.t[0]), int(rec.trend.t[-1])


# --- writing ---------------------------------------------------------------------------------------------


def _field(text: str) -> bytes:
    raw = text.encode("latin-1", "replace")
    return struct.pack("<I", len(raw) + 1) + b"\0" + raw


def _header(rec: Recording, count: int) -> bytes:
    raw = volts_to_threshold(rec.transient_v)
    serial, firmware = (re.sub(r"[<>&]", "", v) for v in (rec.serial or "X", rec.firmware or "1.15"))
    fields = ["Tipo=1"]
    fields += [
        f"Canal={channel:2d} Dip={round(rec.dip_v or 0):4d} Pico={round(rec.swell_v or 0):4d} "
        f"Umbral={raw:4d} Interrupciones"
        for channel in range(8)
    ]
    fields += [
        " Me=         0 PT=      1 ST=   1000 PC=      1 SC=   1000",
        f" VNom={rec.nominal_v:10.2f} CNom=      1.00 FNom={rec.nominal_hz:10.2f} Topol=      2 Idiom=      0 NomFa=E",
        " Armon=0 PLVer=4600 <confMode>-1</confMode><appMode>0</appMode><measName>0</measName>"
        f"<fw>{firmware}</fw><ns>{serial}</ns><pm>1</pm><curr></curr><pd>0</pd><mt>0</mt><ne>0</ne><np>0</np>"
        "<cm>1</cm> 678901234 ",
    ]
    out = b"Fichero FPQ V 4.2".ljust(0x19, b"\0") + struct.pack("<I", 12)
    out += b"".join(_field(f) for f in fields)
    out += b"\0" * 18 + _f32.pack(1.0) + _f64.pack(rec.interval_ms / _DAY) + b"\0" * 8
    return out + struct.pack("<I", count)


def _values(values) -> bytes:
    return _f3.pack(*(0.0 if v != v else v for v in values))


def _stamp(kind: int, t: int) -> bytes:
    return bytes((kind,)) + _f64.pack(_to_ole(round(t, -3)))


def build(rec: Recording) -> bytes:
    """The bytes of a .fpq file. Times are rounded to whole seconds, as Power Log does."""
    rec.validate()
    # (time, order at equal times, bytes); the order is the one Power Log uses
    chunks: list[tuple[int, int, bytes]] = []
    trend = [rec.trend.get(c).tolist() for c in TREND_COLUMNS]
    voltage_head = struct.pack("<II", 8, 1) + b"\0"
    frequency_head = struct.pack("<II", 1, 1) + b"\0"
    for t, *v in zip(rec.trend.t.tolist(), *trend, strict=True):
        body = _stamp(_G, t) + voltage_head + _values(v[:3]) + b"\0" * 10 + struct.pack("<I", 1) + b"\0"
        body += _values(v[3:6]) + b"\0" * 20
        body += _stamp(_F, t) + frequency_head + _values(v[6:])
        chunks.append((t, 3, body))

    quality = rec.quality
    lanes = np.nan_to_num(np.array([quality.get(h) for h in HARMONICS]))
    thd, pst, plt = quality.get("thd"), quality.get("pst"), quality.get("plt")
    index_head = struct.pack("<II", 1, 1) + b"\0"
    for i, t in enumerate(quality.t.tolist()):
        body = b""
        if pst[i] == pst[i]:
            body += _stamp(_K, t) + index_head + _f32.pack(pst[i])
        if plt[i] == plt[i]:
            body += _stamp(_L, t) + index_head + _f32.pack(plt[i])
        if thd[i] == thd[i]:
            body += _stamp(_H, t) + struct.pack("<II", 8, 1) + b"\0" * 9 + _f32.pack(thd[i]) + b"\0" * 35
            block = np.zeros(49, _harm)
            block["avg"] = lanes[:, i]
            body += _stamp(_HARM, t) + struct.pack("<IIHH", 0x401, 0x100, 0, 0x33) + b"\0" * 50
            body += block.tobytes() + b"\0" * 15
        chunks.append((t, 2, body))

    for e in rec.events:
        duration = e.duration_ms or 0
        if e.kind in (DIP, SWELL):
            kind = _D if e.kind == DIP else _P
            body = _stamp(kind, e.end_ms) + _f64.pack(duration / _DAY) + _f32.pack(e.value or 0) + b"\0"
            chunks.append((e.end_ms, 1, body))
        elif e.kind in (INTERRUPTION, GAP):
            gap = e.kind == GAP
            body = _stamp(_J if gap else _I, e.start_ms) + _f64.pack(duration / _DAY) + b"\0"
            chunks.append((e.start_ms, 4 if gap else 1, body))
        elif e.kind == TRANSIENT and e.waveform is not None:
            wave = np.zeros(_WAVE_POINTS, "<f4")
            n = min(len(e.waveform), _WAVE_POINTS)
            # Stored values are whole multiples of ten
            wave[:n] = np.round(np.asarray(e.waveform[:n], np.float64) * _WAVE_SCALE / 10) * 10
            body = _stamp(_T, e.start_ms) + b"\0" * 8 + struct.pack("<IBI", 8, 1, _WAVE_POINTS)
            chunks.append((e.start_ms, 1, body + wave[::-1].tobytes() + b"\0" * 7))

    chunks.sort(key=lambda c: c[:2])
    stream = b"".join(c[2] for c in chunks)
    count, p = 0, 0
    while p < len(stream):
        count, p = count + 1, p + _SIZES[stream[p]]
    return _header(rec, count) + stream


def write(rec: Recording, path: str | Path) -> None:
    Path(path).write_bytes(build(rec))
