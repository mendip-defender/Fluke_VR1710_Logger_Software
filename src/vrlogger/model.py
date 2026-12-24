"""The in-memory form of a recording, shared by every file format, the database and the drivers.

Times are integer milliseconds counted from 1970-01-01 in the *logger's own clock*. The VR1710 stores
local wall-clock time with no time zone, so no conversion is ever applied: what the logger wrote is what
is stored, shown and exported.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

EPOCH = datetime(1970, 1, 1)

TREND_COLUMNS = (
    "l1n_min", "l1n_max", "l1n_avg",
    "ng_min", "ng_max", "ng_avg",
    "freq_min", "freq_max", "freq_avg",
)  # fmt: skip

DIP, SWELL, INTERRUPTION, TRANSIENT, GAP = "dip", "swell", "interruption", "transient", "gap"
EVENT_KINDS = (DIP, SWELL, INTERRUPTION, TRANSIENT, GAP)
EVENT_LABELS = {
    DIP: "Voltage dip",
    SWELL: "Voltage swell",
    INTERRUPTION: "Loss of power",
    TRANSIENT: "Transient",
    GAP: "Gap in recording",
}


def to_ms(value: datetime) -> int:
    """Naive logger-clock datetime to milliseconds."""
    return round((value - EPOCH) / timedelta(milliseconds=1))


def from_ms(value: int) -> datetime:
    return EPOCH + timedelta(milliseconds=int(value))


def format_ms(value: int, seconds: bool = True) -> str:
    return from_ms(value).strftime("%d/%m/%Y %H:%M:%S" if seconds else "%d/%m/%Y %H:%M")


def format_duration(ms: int | None) -> str:
    if ms is None:
        return "unknown"
    if ms == 0:
        return "under 1 s"  # interruptions are timed in whole seconds
    if ms < 1000:
        return f"{ms} ms"
    seconds = ms / 1000
    if seconds < 60:
        return f"{round(seconds, 1):g} s"
    minutes, sec = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days} d {hours} h {minutes} min"
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min {sec} s"


@dataclass
class Table:
    """Time-ordered samples. Missing values are NaN."""

    t: np.ndarray = field(default_factory=lambda: np.empty(0, np.int64))
    cols: dict[str, np.ndarray] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.t = np.asarray(self.t, np.int64)
        self.cols = {k: np.asarray(v, np.float32) for k, v in self.cols.items()}
        for name, values in self.cols.items():
            if len(values) != len(self.t):
                raise ValueError(f"column {name} has {len(values)} values for {len(self.t)} times")
        if len(self.t) > 1 and np.any(np.diff(self.t) < 0):
            order = np.argsort(self.t, kind="stable")
            self.t = self.t[order]
            self.cols = {k: v[order] for k, v in self.cols.items()}

    def __len__(self) -> int:
        return len(self.t)

    def get(self, name: str) -> np.ndarray:
        """A column, or all-NaN if it was not recorded."""
        found = self.cols.get(name)
        return found if found is not None else np.full(len(self.t), np.nan, np.float32)

    def between(self, start_ms: int, end_ms: int) -> Table:
        """Rows with start <= t < end."""
        a, b = np.searchsorted(self.t, [start_ms, end_ms])
        return Table(self.t[a:b], {k: v[a:b] for k, v in self.cols.items()})


@dataclass
class Event:
    kind: str
    start_ms: int
    duration_ms: int | None = None
    value: float | None = None
    """Extreme voltage reached, in volts (lowest for a dip, highest for a swell, peak for a transient)."""
    channel: str = "L1N"
    waveform: np.ndarray | None = None
    waveform_step_us: float | None = None

    @property
    def end_ms(self) -> int:
        return self.start_ms + (self.duration_ms or 0)

    @property
    def label(self) -> str:
        return EVENT_LABELS.get(self.kind, self.kind)


@dataclass
class Recording:
    serial: str = ""
    model: str = "FLUKE VR1710"
    firmware: str = ""
    start_ms: int = 0
    end_ms: int = 0
    interval_ms: int = 0
    nominal_v: float = 230.0
    nominal_hz: float = 50.0
    dip_v: float | None = None
    swell_v: float | None = None
    transient_v: float | None = None
    site: str = ""
    client: str = ""
    notes: str = ""
    trend: Table = field(default_factory=Table)
    """Voltage and frequency at the recording interval, columns from TREND_COLUMNS."""
    quality: Table = field(default_factory=Table)
    """Ten-minute values: "thd" and "h2".."h32" in % of the fundamental, "pst" for flicker."""
    events: list[Event] = field(default_factory=list)

    def validate(self) -> None:
        unknown = set(self.trend.cols) - set(TREND_COLUMNS)
        if unknown:
            raise ValueError(f"unknown trend columns: {sorted(unknown)}")
        if self.end_ms < self.start_ms:
            raise ValueError("recording ends before it starts")

    def count(self, kind: str) -> int:
        return sum(e.kind == kind for e in self.events)
