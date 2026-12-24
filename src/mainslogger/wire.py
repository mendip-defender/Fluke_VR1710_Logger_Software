"""Decodes the data a VR1710 sends over USB.

The encoding was worked out by the MIT-licensed fluke-fpq project (see NOTICE), on 60 Hz mains. The 50 Hz
constants here come from .fpq files recorded at 50 Hz. docs/usb-protocol.md has the details.
"""

from __future__ import annotations

import binascii
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from .fpq import HARMONICS, WAVE_STEP_US
from .model import DIP, GAP, INTERRUPTION, SWELL, TRANSIENT, TREND_COLUMNS, Event, Recording, Table

PAGE_DATA = 1024
PAGE_SIZE = 3 + PAGE_DATA + 2

COUNTER, OUTAGE_START, RESUME = 0x06, 0x09, 0x0A
_WAVE_VOLTS = 10 / (32 * 2**0.5)
_WAVE_POINTS = 1280
_FULL_CAPTURE = 427


def page_ok(page: bytes) -> bool:
    return (
        len(page) == PAGE_SIZE
        and page[0] == 0x02
        and page[1] ^ page[2] == 0xFF
        and binascii.crc_hqx(page[3:-2], 0) == int.from_bytes(page[-2:], "big")
    )


@dataclass
class Mark:
    kind: int
    row: int
    """Index of the first row that follows it."""
    clock: int
    """The logger's running clock as sent."""


@dataclass
class Dump:
    rows: list[tuple] = field(default_factory=list)
    marks: list[Mark] = field(default_factory=list)
    blocks: list[tuple[int, float, list[float]]] = field(default_factory=list)
    """(row, Pst, harmonics 2..50 in %)"""
    dips: list[tuple[int, int, float, int]] = field(default_factory=list)
    """(row, quarter-second counter, volts, duration in quarter cycles)"""
    swells: list[tuple[int, float, int]] = field(default_factory=list)
    captures: list[tuple[int, np.ndarray]] = field(default_factory=list)
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)


def _signed(value: int) -> int:
    return value - 4096 if value >= 2048 else value


def _triple(b: bytes) -> tuple[int, int, int]:
    """max, average, min"""
    return (
        _signed((b[1] & 15) << 8 | b[2]),
        _signed(b[3] << 4 | b[4] >> 4),
        _signed((b[4] & 15) << 8 | b[5]),
    )


def _clock_valid(raw: int) -> bool:
    return raw >> 7 & 63 < 60 and raw >> 13 & 63 < 60 and raw >> 19 & 31 < 24


_MONTHS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def _elapsed(a: int, b: int, expected: float) -> float | None:
    """Seconds from one clock mark to a later one, or None if the clock was restarted between them.

    The clock is a packed date: 1/128 s in 7 bits, seconds and minutes in 6, hours and day in 5, and the
    low 3 bits of the month. That is why it appears to jump by 4 s a minute, 256 s an hour and 32768 s a day.
    The month's length is not known for certain, so where a month ends in between, the reading that fits
    the recording best is used.
    """

    def in_day(raw: int) -> float:
        return (raw >> 19 & 31) * 3600 + (raw >> 13 & 63) * 60 + (raw >> 7 & 63) + (raw & 127) / 128

    day_a, day_b, month_a, months = a >> 24 & 31, b >> 24 & 31, a >> 29, ((b >> 29) - (a >> 29)) % 8
    if months > 3:
        return None
    if months == 0:
        days = {day_b - day_a}
    else:
        days = {((b >> 24) - (a >> 24)) % 256}
        for first in (month_a, month_a + 8):
            if 1 <= first <= 12:
                days |= {day_b - day_a + sum(_MONTHS[(first - 1 + i) % 12] for i in range(months)) + leap
                         for leap in (0, 1)}  # fmt: skip
    options = [d * 86400 + in_day(b) - in_day(a) for d in days]
    options = [o for o in options if o >= 0]
    return min(options, key=lambda o: abs(o - expected)) if options else None


def _capture(data: bytes, start: int, limit: int) -> tuple[np.ndarray, int]:
    """Transient samples as volts, and how many bytes they took."""
    out: list[int] = []
    p = start
    while len(out) < 3 * limit and p + 6 <= len(data) and data[p] in (0x14, 0xD4):
        b = data[p : p + 6]
        out += (
            _signed(b[1] << 4 | b[2] >> 4),
            _signed((b[2] & 15) << 8 | b[3]) * 4 + (b[4] >> 6),
            _signed((b[4] & 15) << 8 | b[5]),
        )
        p += 6
    wave = np.zeros(_WAVE_POINTS, np.float32)
    samples = np.array(out[:_WAVE_POINTS], np.float32) * np.float32(_WAVE_VOLTS)
    wave[: len(samples)] = samples
    return wave[::-1].copy(), p - start


def parse(data: bytes) -> Dump:
    """Split the joined page data into readings, events and clock marks."""
    dump = Dump()
    bad_clocks = 0
    p, size = 0, len(data)
    voltage = neutral = None
    while p + 6 <= size:
        b = data[p : p + 6]
        kind, flag = b[0], b[1]
        row = len(dump.rows)
        if kind == 0x12 and flag >> 4 == 0:
            voltage = _triple(b)
        elif kind == 0x12 and flag >> 4 == 1:
            neutral = _triple(b)
        elif kind == 0x17 and flag >> 4 == 0:
            if voltage is not None:
                dump.rows.append((voltage, neutral, _triple(b)))
            voltage = neutral = None
        elif kind in (COUNTER, OUTAGE_START, RESUME) and flag in (0, 2):
            clock = int.from_bytes(b[2:], "big")
            if _clock_valid(clock):
                dump.marks.append(Mark(kind, row, clock))
            else:
                bad_clocks += 1
        elif kind == 0x0B and b[3:] == b"\0\0\0":
            lanes = [0.0] * 49
            q, last = p + 6, -1
            while q + 6 <= size and data[q] == 1 and last < data[q + 1] <= 12:
                last = data[q + 1]
                base = 8 * (last // 2) + (last % 2 == 0)
                for i, code in enumerate(data[q + 2 : q + 6]):
                    if base + 2 * i < 49:
                        lanes[base + 2 * i] = code * 100 / 1024
                q += 6
            dump.blocks.append((row, int.from_bytes(b[1:3], "big") / 256, lanes))
            p = q
            continue
        elif kind == 0x04:
            low = b[1] | b[2] << 8
            quarters = low >> 12 << 8 | low & 255
            dump.dips.append((row, quarters, b[3] / 8 + 32 * (low >> 8 & 15), b[4] << 8 | b[5]))
        elif kind == 0x10:
            dump.swells.append((row, ((b[2] << 8 | b[3]) & 0xFFF) / 8, b[4] << 8 | b[5]))
        elif kind == 0x15 and flag in (0, 2):
            wave, used = _capture(data, p + 6, _FULL_CAPTURE if flag == 2 else _WAVE_POINTS // 3)
            if used:
                dump.captures.append((row, wave))
                p += 6 + used
                continue
            dump.skipped += 1
            p += 1
            continue
        else:
            # Not a record start: step one byte and find the next one
            dump.skipped += 1
            p += 1
            continue
        p += 6
    if bad_clocks > max(2, len(dump.marks) // 50):
        dump.warnings.append("The logger's clock marks were not understood, so gaps in the recording may be wrong.")
        dump.marks = []
    return dump


def _drop_stale_tail(dump: Dump, interval: float) -> None:
    """After memory has wrapped, the end of a download holds a few leftover old readings."""
    for i, (a, b) in enumerate(zip(dump.marks, dump.marks[1:], strict=False)):
        if _elapsed(a.clock, b.clock, (b.row - a.row) * interval) is not None:
            continue
        if len(dump.rows) - a.row > 200:
            dump.warnings.append("The logger's clock restarted during the recording; times before that are estimates.")
            continue
        dump.rows = dump.rows[: b.row]
        dump.marks = dump.marks[: i + 1]
        for name in ("blocks", "dips", "swells", "captures"):
            setattr(dump, name, [x for x in getattr(dump, name) if x[0] < b.row])
        return


@dataclass
class Stop:
    """Time with no readings just before a row."""

    row: int
    extra: float
    """Seconds between the two readings beyond the normal interval."""
    outages: list[float] = field(default_factory=list)
    """Length of each timed loss of power in it."""


def _find_stops(dump: Dump, interval: float) -> list[Stop]:
    rows = len(dump.rows)
    tolerance = 2.5 * interval + 5
    stops: list[Stop] = []
    previous: Mark | None = None
    outage: Mark | None = None
    pending: list[Stop] = []  # timed outages since the previous ordinary mark
    resumed_at: int | None = None
    for m in dump.marks:
        if m.kind == OUTAGE_START:
            outage = m
            continue
        if m.kind == RESUME:
            length = _elapsed(outage.clock, m.clock, 0) if outage and outage.row == m.row else None
            outage = None
            if length is not None:
                if not pending or pending[-1].row != m.row:
                    pending.append(Stop(m.row, 0.0))
                pending[-1].extra += length
                pending[-1].outages.append(length)
            else:
                resumed_at = m.row
            continue
        if previous is not None:
            known = sum(s.extra for s in pending)
            normal = (m.row - previous.row) * interval
            passed = _elapsed(previous.clock, m.clock, normal + known)
            left = 0.0 if passed is None else passed - normal - known
            if pending:
                # The readings either side of an outage are cut short, so a little more time is lost
                pending[0].extra += max(0.0, left)
            elif left > tolerance:
                pending.append(Stop(resumed_at if resumed_at is not None else m.row, left))
        stops += pending
        pending, resumed_at = [], None
        previous = m
    return [s for s in stops + pending if 0 < s.row < rows]


def _local_ms(utc_seconds: np.ndarray) -> np.ndarray:
    """Local wall-clock milliseconds, with the daylight-saving offset that applied at each moment."""
    hours, index = np.unique(np.floor(utc_seconds / 900).astype(np.int64), return_inverse=True)
    offsets = np.array(
        [datetime.fromtimestamp(h * 900).astimezone().utcoffset().total_seconds() for h in hours.tolist()]
    )
    return np.round((utc_seconds + offsets[index]) * 1000).astype(np.int64)


def decode(
    data: bytes,
    stopped_at: float,
    interval_s: int,
    nominal_hz: float = 50.0,
    local: Callable[[np.ndarray], np.ndarray] = _local_ms,
) -> tuple[Recording, list[str]]:
    """Build a recording. stopped_at is the Unix time at which the logger stopped measuring to be read."""
    dump = parse(data)
    _drop_stale_tail(dump, interval_s)
    n = len(dump.rows)
    rec = Recording(interval_ms=interval_s * 1000, nominal_hz=nominal_hz)
    if not n:
        return rec, dump.warnings
    stops = _find_stops(dump, interval_s)

    # The newest reading ended one interval before the logger was stopped, as Power Log assumes
    steps = np.full(n, float(interval_s))
    for stop in stops:
        steps[stop.row] += stop.extra
    elapsed = np.cumsum(steps)
    seconds = stopped_at - interval_s - (elapsed[-1] - elapsed)
    times = local(np.round(seconds))
    after = int(local(np.round(np.array([stopped_at])))[0])

    hz_step = 1 / 1080 if nominal_hz < 55 else 0.0011106768
    codes = np.array([[c or (np.nan,) * 3 for c in r] for r in dump.rows], np.float64)  # row, channel, max/avg/min
    table = np.empty((n, 9))
    for channel, (scale, offset) in enumerate(((1 / 8, 0), (1 / 8, 0), (hz_step, nominal_hz))):
        part = codes[:, channel] * scale + offset
        table[:, 3 * channel : 3 * channel + 3] = part[:, [2, 0, 1]]  # stored as min, max, average
    rec.trend = Table(times, {c: table[:, i] for i, c in enumerate(TREND_COLUMNS)})
    rec.start_ms, rec.end_ms = int(times[0]), int(times[-1])

    def row_time(row: int) -> int:
        return int(times[row]) if row < n else after

    if dump.blocks:
        pst = np.array([b[1] for b in dump.blocks])
        lanes = np.array([b[2] for b in dump.blocks])
        cols = {"thd": np.sqrt((lanes**2).sum(1)), "pst": pst, "plt": _plt(pst, [row_time(b[0]) for b in dump.blocks])}
        cols |= {h: lanes[:, i] for i, h in enumerate(HARMONICS) if lanes[:, i].any()}
        rec.quality = Table([row_time(b[0]) for b in dump.blocks], cols)

    quarter_ms = 1000 / (4 * nominal_hz)
    middle = rec.interval_ms // 2
    for i, (row, quarters, volts, length) in enumerate(dump.dips):
        same = [d[1] for j, d in enumerate(dump.dips) if d[0] == row and j >= i]
        end = row_time(row) - (middle if len(same) == 1 and (i == 0 or dump.dips[i - 1][0] != row)
                               else (same[-1] - quarters) % 4096 * 250)  # fmt: skip
        duration = round(length * quarter_ms)
        rec.events.append(Event(DIP, end - duration, duration, volts))
    for row, volts, length in dump.swells:
        duration = round(length * quarter_ms)
        rec.events.append(Event(SWELL, row_time(row) - middle - duration, duration, volts))
    for row, wave in dump.captures:
        peak = float(wave[np.argmax(np.abs(wave))])
        rec.events.append(
            Event(TRANSIENT, row_time(row) - middle, None, peak, waveform=wave, waveform_step_us=WAVE_STEP_US)
        )
    for stop in stops:
        end = row_time(stop.row) - rec.interval_ms
        if not stop.outages:
            length = round(stop.extra) * 1000
            rec.events.append(Event(GAP, end - length, length))
        for length in reversed(stop.outages):
            end -= round(length) * 1000
            rec.events.append(Event(INTERRUPTION, end, round(length) * 1000))
    rec.events.sort(key=lambda e: e.start_ms)
    return rec, dump.warnings


def _plt(pst: np.ndarray, times: list[int]) -> np.ndarray:
    """Long-term flicker after every twelfth ten-minute value, as Power Log records it."""
    out = np.full(len(pst), np.nan)
    for i in range(11, len(pst), 12):
        if times[i] - times[i - 11] <= 7_200_000:
            out[i] = np.cbrt(np.mean(pst[i - 11 : i + 1] ** 3))
    return out
