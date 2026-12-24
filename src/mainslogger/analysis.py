"""Turns stored measurements into the numbers the report, the screens and the alerts use."""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from .config import Limits
from .model import DIP, GAP, INTERRUPTION, SWELL, TRANSIENT, Event, Table, format_duration, to_ms

TEN_MINUTES = 600_000
DAY = 86_400_000
OK, FAIL, NO_DATA = "ok", "fail", "no data"


@dataclass
class Check:
    name: str
    requirement: str
    measured: str
    status: str


@dataclass
class Day:
    start_ms: int
    minimum: float
    average: float
    maximum: float


@dataclass
class Analysis:
    start_ms: int
    end_ms: int
    interval_ms: int = 0
    samples: int = 0
    coverage: float = 0.0
    """Share of the period that has measurements, 0 to 1."""
    v_min: float = np.nan
    v_max: float = np.nan
    v_avg: float = np.nan
    v_min_at: int = 0
    v_max_at: int = 0
    v_p5: float = np.nan
    v_p95: float = np.nan
    over_ms: int = 0
    under_ms: int = 0
    ng_max: float = np.nan
    f_min: float = np.nan
    f_max: float = np.nan
    f_avg: float = np.nan
    thd_p95: float = np.nan
    pst_max: float = np.nan
    plt_p95: float = np.nan
    outage_ms: int = 0
    longest_outage_ms: int = 0
    events: list[Event] = field(default_factory=list)
    days: list[Day] = field(default_factory=list)
    hourly: np.ndarray = field(default_factory=lambda: np.full(24, np.nan))
    histogram: tuple[np.ndarray, np.ndarray] = field(default_factory=lambda: (np.empty(0), np.empty(0)))
    """Voltage (lower edge of each 1 V bin) and share of time in it."""
    checks: list[Check] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)

    def count(self, kind: str) -> int:
        return sum(e.kind == kind for e in self.events)


def month_range(year: int, month: int) -> tuple[int, int]:
    days = calendar.monthrange(year, month)[1]
    start = to_ms(datetime(year, month, 1))
    return start, start + days * DAY


def previous_month(now: datetime) -> tuple[int, int]:
    return (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)


def block_means(t: np.ndarray, values: np.ndarray, width_ms: int = TEN_MINUTES) -> np.ndarray:
    """RMS of each clock-aligned block, the way EN 50160 aggregates voltage."""
    good = ~np.isnan(values)
    if not good.any():
        return np.empty(0)
    _, index = np.unique(t[good] // width_ms, return_inverse=True)
    squares = np.bincount(index, values[good].astype(np.float64) ** 2)
    return np.sqrt(squares / np.bincount(index))


def long_term_flicker(t: np.ndarray, pst: np.ndarray) -> np.ndarray:
    """Plt for each complete two-hour window of twelve consecutive ten-minute Pst values."""
    good = ~np.isnan(pst)
    t, pst = t[good], pst[good].astype(np.float64)
    if len(t) < 12:
        return np.empty(0)
    unbroken = (t[11:] - t[:-11]) <= 11 * TEN_MINUTES + 60_000
    total = np.convolve(pst**3, np.ones(12), "valid")
    return np.cbrt(total[unbroken] / 12)


def _max(values: np.ndarray) -> float:
    return float(np.nanmax(values)) if len(values) and not np.isnan(values).all() else np.nan


def _min(values: np.ndarray) -> float:
    return -_max(-values)


def _pct(values: np.ndarray, q: float) -> float:
    values = values[~np.isnan(values)]
    return float(np.percentile(values, q)) if len(values) else np.nan


def _share_check(name: str, requirement: str, inside: np.ndarray, needed: float) -> Check:
    if not len(inside):
        return Check(name, requirement, "not recorded", NO_DATA)
    share = float(np.mean(inside))
    # Truncate, so 94.96% is never shown as the 95% it did not reach
    shown = np.floor(share * 10000) / 100
    return Check(name, requirement, f"{shown:g}% of readings", OK if share >= needed else FAIL)


def analyse(
    trend: Table,
    quality: Table,
    events: list[Event],
    start_ms: int,
    end_ms: int,
    limits: Limits | None = None,
    nominal_v: float = 230.0,
    nominal_hz: float = 50.0,
    interval_ms: int = 0,
) -> Analysis:
    limits = limits or Limits()
    a = Analysis(start_ms, end_ms, events=list(events), samples=len(trend))
    t = trend.t
    if not interval_ms and len(t) > 1:
        interval_ms = int(np.median(np.diff(t)))
    a.interval_ms = interval_ms
    avg, low, high = trend.get("l1n_avg"), trend.get("l1n_min"), trend.get("l1n_max")

    if len(t):
        # A reading counts for its interval, or less if the next one comes sooner
        width = np.minimum(np.diff(t, append=t[-1] + interval_ms), interval_ms)
        a.coverage = min(1.0, float(width.sum()) / max(1, end_ms - start_ms))
        a.over_ms = int(width[avg > limits.voltage_high].sum())
        a.under_ms = int(width[avg < limits.voltage_low].sum())
    if len(t) and not np.isnan(avg).all():
        a.v_avg = float(np.nanmean(avg, dtype=np.float64))
        a.v_min, a.v_max = _min(low), _max(high)
        if a.v_min == a.v_min:
            a.v_min_at = int(t[np.nanargmin(low)])
        if a.v_max == a.v_max:
            a.v_max_at = int(t[np.nanargmax(high)])
        a.v_p5, a.v_p95 = _pct(avg, 5), _pct(avg, 95)
        good = avg[~np.isnan(avg)]
        bins, counts = np.unique(np.floor(good).astype(int), return_counts=True)
        a.histogram = (bins, counts / counts.sum())
        hours = (t // 3_600_000) % 24
        a.hourly = np.array([np.nanmean(avg[hours == h]) if (~np.isnan(avg[hours == h])).any() else np.nan
                             for h in range(24)])  # fmt: skip
        for day in np.unique(t // DAY):
            part = trend.between(day * DAY, (day + 1) * DAY)
            values = part.get("l1n_avg")
            if not np.isnan(values).all():
                a.days.append(Day(int(day * DAY), _min(part.get("l1n_min")), float(np.nanmean(values)),
                                  _max(part.get("l1n_max"))))  # fmt: skip

    a.ng_max = _max(trend.get("ng_avg"))
    a.f_min, a.f_max = _min(trend.get("freq_min")), _max(trend.get("freq_max"))
    freq = trend.get("freq_avg")
    a.f_avg = float(np.nanmean(freq)) if len(freq) and not np.isnan(freq).all() else np.nan
    a.thd_p95 = _pct(quality.get("thd"), 95)
    a.pst_max = _max(quality.get("pst"))
    plt = long_term_flicker(quality.t, quality.get("pst"))
    a.plt_p95 = _pct(plt, 95)

    for e in a.events:
        if e.kind == INTERRUPTION:
            # Only the part inside the period: an outage can span midnight on the 1st
            inside = max(0, min(e.end_ms, end_ms) - max(e.start_ms, start_ms))
            a.outage_ms += inside
            a.longest_outage_ms = max(a.longest_outage_ms, e.duration_ms or 0)

    _run_checks(a, trend, quality, plt, limits, nominal_v, nominal_hz)
    _describe(a, limits)
    return a


def _run_checks(a, trend, quality, plt, limits, nominal_v, nominal_hz) -> None:
    blocks = block_means(trend.t, trend.get("l1n_avg"))
    a.checks.append(
        _share_check(
            "Statutory voltage",
            f"10-minute averages between {limits.voltage_low:g} V and {limits.voltage_high:g} V",
            (blocks >= limits.voltage_low) & (blocks <= limits.voltage_high),
            1.0,
        )
    )
    band = nominal_v * limits.en50160_percent / 100
    a.checks.append(
        _share_check(
            "Supply voltage (EN 50160)",
            f"95% of 10-minute averages within {nominal_v:g} V ±{limits.en50160_percent:g}%",
            np.abs(blocks - nominal_v) <= band,
            0.95,
        )
    )
    freq = trend.get("freq_avg")
    freq = freq[~np.isnan(freq)]
    a.checks.append(
        _share_check(
            "Frequency",
            f"99.5% of readings within {nominal_hz:g} Hz ±{limits.frequency_percent:g}%",
            np.abs(freq - nominal_hz) <= nominal_hz * limits.frequency_percent / 100,
            0.995,
        )
    )
    a.checks.append(_share_check("Flicker (Plt)", f"95% of values at or below {limits.plt:g}", plt <= limits.plt, 0.95))
    for name, column, limit in (
        ("Total harmonic distortion", "thd", limits.thd_percent),
        ("3rd harmonic", "h3", limits.h3_percent),
        ("5th harmonic", "h5", limits.h5_percent),
        ("7th harmonic", "h7", limits.h7_percent),
    ):
        values = quality.get(column)
        if column not in quality.cols and "thd" in quality.cols:
            values = quality.get("thd") * 0  # harmonics that were always zero are not stored
        values = values[~np.isnan(values)]
        a.checks.append(_share_check(name, f"95% of values at or below {limit:g}%", values <= limit, 0.95))


def _describe(a: Analysis, limits: Limits) -> None:
    out = a.findings
    if not a.samples:
        out.append("No measurements were recorded in this period.")
        return
    outages = a.count(INTERRUPTION)
    if outages:
        times = "once" if outages == 1 else f"{outages} times"
        out.append(f"Power was lost {times}, for {format_duration(a.outage_ms)} in total.")
    else:
        out.append("No loss of power was recorded.")
    if a.over_ms or a.under_ms:
        for amount, word, limit in (
            (a.over_ms, "above", limits.voltage_high),
            (a.under_ms, "below", limits.voltage_low),
        ):
            if amount:
                out.append(f"Voltage was {word} the {limit:g} V limit for {format_duration(amount)}.")
    else:
        out.append(f"Average voltage stayed between {limits.voltage_low:g} V and {limits.voltage_high:g} V throughout.")
    counts = [(a.count(k), word) for k, word in ((DIP, "dip"), (SWELL, "swell"), (TRANSIENT, "transient"))]
    if any(n for n, _ in counts):
        parts = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in counts if n]
        joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
        out.append(f"The logger recorded {joined}.")
    if a.ng_max > limits.neutral_earth_v:
        out.append(
            f"Neutral-to-earth voltage reached {a.ng_max:.1f} V. A sustained high value can mean a wiring or "
            "earthing fault and is worth having an electrician check."
        )
    gap_ms = sum(e.duration_ms or 0 for e in a.events if e.kind == GAP and (e.duration_ms or 0) > TEN_MINUTES)
    if gap_ms:
        out.append(
            f"The logger was not measuring for {format_duration(gap_ms)}. It may have been unplugged, or have lost "
            "power without being able to time it."
        )
    failed = [c.name for c in a.checks if c.status == FAIL]
    if failed:
        out.append("Outside the limits: " + ", ".join(failed) + ".")
    if a.coverage < 0.95:
        out.append(f"Measurements cover {a.coverage * 100:.0f}% of the period, so anything in the rest is not shown.")
