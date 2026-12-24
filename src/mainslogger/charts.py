"""Small static charts for the report, drawn once and output as SVG or PDF."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import timedelta
from html import escape

import numpy as np

from .analysis import DAY, Analysis
from .config import Limits
from .model import DIP, INTERRUPTION, SWELL, Table, from_ms

INK, MUTED, GRID, AXIS = "#191919", "#666666", "#e6e6e6", "#b5b5b5"
SERIES, BAND, CRITICAL, LIMIT = "#257de0", "#b6d5f8", "#dc3c3d", "#666666"
WIDTH = 720


@dataclass
class Scene:
    """Shapes in points, y downwards."""

    title: str
    height: float
    width: float = WIDTH
    shapes: list[tuple] = field(default_factory=list)

    def line(self, points, color, width=1.0, dash=False):
        self.shapes.append(("line", points, color, width, dash))

    def area(self, points, color):
        self.shapes.append(("area", points, color))

    def rect(self, x, y, w, h, color):
        self.area([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], color)

    def text(self, x, y, value, anchor="start", color=MUTED, size=10):
        self.shapes.append(("text", x, y, value, anchor, color, size))

    def svg(self) -> str:
        out = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.width:g} {self.height:g}" role="img" '
            f'aria-label="{escape(self.title)}" font-family="system-ui, sans-serif">'
        ]
        for kind, *s in self.shapes:
            if kind == "text":
                x, y, value, anchor, color, size = s
                out.append(
                    f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" fill="{color}" font-size="{size}">'
                    f"{escape(value)}</text>"
                )
                continue
            points = " ".join(f"{x:.1f},{y:.1f}" for x, y in s[0])
            if kind == "area":
                out.append(f'<polygon points="{points}" fill="{s[1]}"/>')
            else:
                dash = ' stroke-dasharray="4 3"' if s[3] else ""
                out.append(
                    f'<polyline points="{points}" fill="none" stroke="{s[1]}" stroke-width="{s[2]}" '
                    f'stroke-linejoin="round"{dash}/>'
                )
        return "".join(out) + "</svg>"

    def pdf(self, width: float):
        """A reportlab drawing scaled to the given width."""
        from reportlab.graphics.shapes import Drawing, Group, Polygon, PolyLine, String
        from reportlab.lib.colors import HexColor

        scale = width / self.width
        group = Group(transform=(scale, 0, 0, scale, 0, 0))
        for kind, *s in self.shapes:
            if kind == "text":
                x, y, value, anchor, color, size = s
                group.add(String(x, self.height - y, value, textAnchor=anchor, fillColor=HexColor(color),
                                 fontName="Helvetica", fontSize=size))  # fmt: skip
                continue
            flat = [v for x, y in s[0] for v in (x, self.height - y)]
            if kind == "area":
                group.add(Polygon(flat, fillColor=HexColor(s[1]), strokeColor=None))
            else:
                group.add(PolyLine(flat, strokeColor=HexColor(s[1]), strokeWidth=s[2], strokeLineJoin=1,
                                   strokeDashArray=[4, 3] if s[3] else None))  # fmt: skip
        return Drawing(width, self.height * scale, group)


def nice_ticks(low: float, high: float, count: int = 5) -> list[float]:
    span = max(high - low, 1e-9)
    raw = span / count
    size = 10 ** math.floor(math.log10(raw))
    step = next(m * size for m in (1, 2, 2.5, 5, 10) if m * size >= raw * 0.999)
    first = math.ceil(low / step - 1e-9)
    return [round((first + i) * step, 10) for i in range(int((high - first * step) / step + 1e-9) + 1)]


def envelope(trend: Table, prefix: str, start_ms: int, end_ms: int, buckets: int):
    """(centre time, min, max, average) of each bucket that has data."""
    good = ~np.isnan(trend.get(f"{prefix}_avg"))
    t = trend.t[good]
    if not len(t):
        return (np.empty(0),) * 4
    width = max(1, (end_ms - start_ms) / buckets)
    index = np.clip(((t - start_ms) / width).astype(np.int64), 0, buckets - 1)
    used, first = np.unique(index, return_index=True)
    average = trend.get(f"{prefix}_avg")[good].astype(np.float64)
    low = np.fmin(trend.get(f"{prefix}_min")[good], average)
    high = np.fmax(trend.get(f"{prefix}_max")[good], average)
    counts = np.diff(first, append=len(t))
    return (
        start_ms + (used + 0.5) * width,
        np.minimum.reduceat(low, first),
        np.maximum.reduceat(high, first),
        np.add.reduceat(average, first) / counts,
    )


def _frame(title: str, height: float, ticks: list[float], low: float, high: float, unit: str):
    scene = Scene(title, height)
    left, right, top, bottom = 48, WIDTH - 12, 14, height - 24

    def y(value: float) -> float:
        return bottom - (value - low) / (high - low) * (bottom - top)

    for tick in ticks:
        scene.line([(left, y(tick)), (right, y(tick))], GRID)
        scene.text(left - 6, y(tick) + 3.5, f"{tick:g}{unit}", "end")
    return scene, left, right, top, bottom, y


def voltage_trend(a: Analysis, trend: Table, limits: Limits) -> Scene:
    title = "Voltage through the period, with the lowest and highest readings shaded"
    t, low, high, average = envelope(trend, "l1n", a.start_ms, a.end_ms, 480)
    # Dips and outages would flatten everything else, so the scale stops a little outside the limits
    floor = min(limits.voltage_low - 4, np.percentile(low, 2) - 2 if len(low) else 1e9)
    ceiling = max(limits.voltage_high + 4, np.percentile(high, 98) + 2 if len(high) else 0)
    scene, left, right, top, bottom, y = _frame(title, 230, nice_ticks(floor, ceiling), floor, ceiling, " V")

    def x(ms: float) -> float:
        return left + (ms - a.start_ms) / (a.end_ms - a.start_ms) * (right - left)

    days = (a.end_ms - a.start_ms) / DAY
    step = next((s for s in (1, 2, 5, 7, 14, 28) if days / s <= 11), 56)
    day = from_ms(a.start_ms).replace(hour=0, minute=0, second=0, microsecond=0)
    while (ms := (day - from_ms(0)) / timedelta(milliseconds=1)) < a.end_ms:
        if ms >= a.start_ms:
            scene.line([(x(ms), bottom), (x(ms), bottom + 4)], AXIS)
            scene.text(x(ms), bottom + 16, f"{day.day} {day:%b}", "middle")
        day += timedelta(days=step)

    if len(t):
        bucket = (a.end_ms - a.start_ms) / 480
        breaks = np.flatnonzero(np.diff(t) > 1.5 * bucket) + 1
        for part in np.split(np.arange(len(t)), breaks):
            xs = [x(v) for v in t[part]]
            lows = [y(max(floor, v)) for v in low[part]]
            highs = [y(min(ceiling, v)) for v in high[part]]
            if len(part) == 1:
                scene.line([(xs[0], lows[0]), (xs[0], highs[0])], BAND, 1.5)
                continue
            scene.area([*zip(xs, highs, strict=True), *reversed([*zip(xs, lows, strict=True)])], BAND)
            scene.line(
                [(p, y(min(ceiling, max(floor, v)))) for p, v in zip(xs, average[part], strict=True)], SERIES, 1.6
            )
    for value in (limits.voltage_low, limits.voltage_high):
        scene.line([(left, y(value)), (right, y(value))], LIMIT, 1, True)
        scene.text(left + 4, y(value) - 4, f"{value:g} V limit")
    for e in a.events:
        if e.kind == INTERRUPTION and a.start_ms <= e.start_ms < a.end_ms:
            p = x(e.start_ms)
            scene.line([(p, top), (p, bottom)], CRITICAL, 1.2)
            scene.area([(p - 4, top - 7), (p + 4, top - 7), (p, top)], CRITICAL)
    scene.line([(left, bottom), (right, bottom)], AXIS)
    return scene


def _bars(title, labels, values, unit, every=1, ticks=None, low=0.0, high=None, limits=None) -> Scene:
    high = high or max([*values, 1e-6]) * 1.12
    scene, left, right, _, bottom, y = _frame(title, 180, ticks or nice_ticks(low, high, 4), low, high, unit)
    slot = (right - left) / max(1, len(values))
    bar = min(slot - 2, 26)
    for i, (label, value) in enumerate(zip(labels, values, strict=True)):
        centre = left + (i + 0.5) * slot
        if value == value and value > low:
            scene.rect(centre - bar / 2, y(value), bar, bottom - y(value), SERIES)
        if i % every == 0:
            scene.text(centre, bottom + 14, str(label), "middle")
        if limits and i in limits and limits[i] <= high:
            scene.line([(centre - slot / 2 + 1, y(limits[i])), (centre + slot / 2 - 1, y(limits[i]))], INK, 1.4)
    scene.line([(left, bottom), (right, bottom)], AXIS)
    return scene


def voltage_distribution(a: Analysis) -> Scene:
    bins, share = a.histogram
    low, high = int(np.floor(a.v_p5)) - 6, int(np.ceil(a.v_p95)) + 6
    labels = list(range(low, high + 1))
    found = dict(zip(bins.tolist(), (share * 100).tolist(), strict=True))
    return _bars("Share of time at each voltage", labels, [found.get(v, 0.0) for v in labels], "%",
                 every=max(1, len(labels) // 14))  # fmt: skip


def voltage_by_hour(a: Analysis) -> Scene:
    good = a.hourly[~np.isnan(a.hourly)]
    low, high = good.min() - 1.5, good.max() + 1.0
    title = "Average voltage by hour of day"
    scene, left, right, _, bottom, y = _frame(title, 180, nice_ticks(low, high, 4), low, high, " V")
    points = []
    for hour, value in enumerate(a.hourly):
        x = left + (hour + 0.5) * (right - left) / 24
        if hour % 3 == 0:
            scene.text(x, bottom + 14, f"{hour:02d}:00", "middle")
        if value == value:
            points.append((x, y(value)))
    if len(points) > 1:
        scene.line(points, SERIES, 2)
    scene.line([(left, bottom), (right, bottom)], AXIS)
    return scene


def harmonics(quality: Table, limits: Limits) -> Scene:
    orders = range(2, 26)
    values = []
    for n in orders:
        column = quality.get(f"h{n}")
        column = column[~np.isnan(column)]
        values.append(float(np.percentile(column, 95)) if len(column) else 0.0)
    marks = {1: limits.h3_percent, 3: limits.h5_percent, 5: limits.h7_percent}
    return _bars("Harmonics: level not exceeded for 95% of the time, with limits for the 3rd, 5th and 7th",
                 list(orders), values, "%", high=max(max(values), *marks.values()) * 1.1, limits=marks)  # fmt: skip


def itic(events: list, nominal_v: float) -> Scene | None:
    """None when there is nothing to plot."""
    points = [e for e in events if e.kind in (DIP, SWELL) and e.value and e.duration_ms]
    return None if not points else _itic(points, nominal_v)


def _itic(points, nominal_v) -> Scene:
    scene, left, right, _, bottom, y = _frame(
        "Dips and swells against the ITIC equipment tolerance curve", 230, [0, 40, 80, 100, 120, 160, 200], 0, 210, "%"
    )

    def x(seconds: float) -> float:
        return left + (math.log10(min(max(seconds, 1e-3), 1e3)) + 3) / 6 * (right - left)

    for power, label in zip(range(-3, 4), ("1 ms", "10 ms", "100 ms", "1 s", "10 s", "100 s", "1000 s"), strict=True):
        scene.line([(x(10**power), bottom), (x(10**power), bottom + 4)], AXIS)
        scene.text(x(10**power), bottom + 16, label, "end" if power == 3 else "middle")
    upper = [(1e-3, 200), (1e-3, 140), (3e-3, 140), (3e-3, 120), (0.5, 120), (0.5, 110), (1e3, 110)]
    lower = [(0.02, 0), (0.02, 70), (0.5, 70), (0.5, 80), (10, 80), (10, 90), (1e3, 90)]
    for curve in (upper, lower):
        scene.line([(x(a), y(b)) for a, b in curve], LIMIT, 1.2, True)
    for e in points:
        px, py = x(e.duration_ms / 1000), y(min(209, 100 * e.value / nominal_v))
        scene.area(
            [(px + 4 * math.cos(k * math.pi / 6), py + 4 * math.sin(k * math.pi / 6)) for k in range(12)], SERIES
        )
    scene.line([(left, bottom), (right, bottom)], AXIS)
    return scene
