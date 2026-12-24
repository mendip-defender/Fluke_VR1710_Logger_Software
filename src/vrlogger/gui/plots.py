"""Charts that stay quick with months of readings, by drawing only what the screen can show."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ..charts import Scene, envelope
from ..model import DIP, INTERRUPTION, SWELL, Table, format_ms
from . import theme

BUCKETS = 700


def configure() -> None:
    pg.setConfigOptions(antialias=True, background=None, foreground=theme.current().muted)


def _pen(widget: QWidget, colour: str, width: float, **style) -> QPen:
    """Chart pens are measured in screen pixels, so widen them on high-resolution screens."""
    return pg.mkPen(colour, width=width * widget.devicePixelRatioF(), **style)


class TrendPlot(QFrame):
    """One quantity over time: the average as a line, lowest to highest as a band behind it."""

    range_changed = Signal(object)

    def __init__(self, title: str, unit: str, decimals: int = 1, height: int = 190):
        super().__init__(objectName="plot")
        self.unit, self.decimals = unit, decimals
        self.table: Table | None = None
        self.prefix = ""
        self.lines: list[tuple[str, str]] = []
        heading = QLabel(title, objectName="heading")
        self.readout = QLabel("", objectName="muted")
        self.readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top = QHBoxLayout()
        top.addWidget(heading)
        self.legend = QLabel("")
        self.legend.setTextFormat(Qt.TextFormat.RichText)
        top.addWidget(self.legend)
        top.addWidget(self.readout, 1)

        axis = pg.DateAxisItem(orientation="bottom", utcOffset=0)  # times are already the logger's local time
        self.plot = pg.PlotWidget(axisItems={"bottom": axis})
        self.plot.setFixedHeight(height)
        self.plot.setMenuEnabled(False)
        self.plot.hideButtons()
        self.plot.setMouseEnabled(x=True, y=False)
        self.plot.showGrid(x=False, y=True, alpha=0.18)
        self.plot.getAxis("left").setWidth(52)
        self.plot.getAxis("left").enableAutoSIPrefix(False)
        # Let the page scroll under the mouse; Ctrl and the wheel zooms
        box = self.plot.getViewBox()
        self._wheel = box.wheelEvent
        box.wheelEvent = self._on_wheel
        self.items: list = []
        self.cursor = pg.InfiniteLine(angle=90, movable=False)
        self.cursor.setVisible(False)
        self.plot.addItem(self.cursor, ignoreBounds=True)
        self.plot.sigXRangeChanged.connect(self._on_range)
        self.plot.scene().sigMouseMoved.connect(self._on_mouse)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 10, 8)
        layout.addLayout(top)
        layout.addWidget(self.plot)

    def _on_wheel(self, event, axis=None):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._wheel(event, axis)
        else:
            event.ignore()

    def show_band(self, table: Table, prefix: str, start_ms: int, end_ms: int, limits=(), events=()) -> None:
        self.table, self.prefix, self.lines, self.limits, self.events = table, prefix, [], limits, list(events)
        self._reset(start_ms, end_ms)

    def show_lines(self, table: Table, lines: list[tuple[str, str]], start_ms: int, end_ms: int, limits=()) -> None:
        """lines: (column, label), at most three."""
        self.table, self.prefix, self.lines, self.limits, self.events = table, "", lines, limits, []
        colours = theme.current().series
        self.legend.setText(
            "" if len(lines) < 2 else "&nbsp;&nbsp;&nbsp;".join(
                f'<span style="color:{c}">━</span> {label}' for (_, label), c in zip(lines, colours, strict=False)
            )
        )  # fmt: skip
        self._reset(start_ms, end_ms)

    def _reset(self, start_ms: int, end_ms: int) -> None:
        self.readout.setText("Ctrl + wheel to zoom, drag to move, double-click to reset")
        self.full = (start_ms / 1000, end_ms / 1000)
        self.plot.getViewBox().setLimits(xMin=self.full[0], xMax=self.full[1], minXRange=10)
        self.plot.setXRange(*self.full, padding=0)
        self.draw()

    def mouseDoubleClickEvent(self, event) -> None:
        self.plot.setXRange(*self.full, padding=0)

    def _on_range(self, _box, span) -> None:
        if self.table is not None:
            self.draw()
            self.range_changed.emit(span)

    def set_range(self, span) -> None:
        now = self.plot.getViewBox().viewRange()[0]
        if max(abs(a - b) for a, b in zip(now, span, strict=True)) > 0.5:
            self.plot.setXRange(*span, padding=0)

    def draw(self) -> None:
        for item in self.items:
            self.plot.removeItem(item)
        self.items = []
        if self.table is None:
            return
        t = theme.current()
        self.plot.setBackground(t.surface)
        self.cursor.setPen(_pen(self, t.muted, width=1))
        low_s, high_s = self.plot.getViewBox().viewRange()[0]
        start, end = int(low_s * 1000), int(high_s * 1000) + 1
        part = self.table.between(start, end)
        extent: list[float] = []
        if self.prefix:
            x, low, high, average = envelope(part, self.prefix, start, end, BUCKETS)
            if len(x):
                width = max(1.5, self.plot.width() / BUCKETS + 0.6)
                xs, ys = np.repeat(x / 1000, 2), np.column_stack((low, high)).ravel()
                self._add(pg.PlotCurveItem(xs, ys, pen=_pen(self, t.band, width=width), connect="pairs"))
                self._line(x, average, t.series[0], (end - start) / BUCKETS)
                extent += [np.percentile(low, 0.5), np.percentile(high, 99.5)]
        for (column, _), colour in zip(self.lines, t.series, strict=False):
            values = part.get(column)
            good = ~np.isnan(values)
            if good.any():
                self._line(part.t[good], values[good], colour, 660_000)
                extent += [float(values[good].min()), float(values[good].max())]
        for value in self.limits:
            pen = _pen(self, t.muted, width=1, style=Qt.PenStyle.DashLine)
            label = {"position": 0.02, "color": t.muted, "anchors": [(0, 1), (0, 1)]}
            self._add(pg.InfiniteLine(value, angle=0, pen=pen, label=f"{value:g}{self.unit} limit", labelOpts=label))
        self._events(start, end, t)
        if extent:
            pad = max((max(extent) - min(extent)) * 0.12, 0.05 if self.decimals > 1 else 0.3)
            self.plot.setYRange(min(extent) - pad, max(extent) + pad, padding=0)

    def _add(self, item) -> None:
        self.plot.addItem(item, ignoreBounds=True)
        self.items.append(item)

    def _line(self, t: np.ndarray, values: np.ndarray, colour: str, step: float) -> None:
        joined = np.append(np.diff(t) <= max(1.6 * step, 2.5 * self._interval()), False)
        self._add(pg.PlotCurveItem(t / 1000, values.astype(float), pen=_pen(self, colour, width=2),
                                   connect=joined.astype(np.int32)))  # fmt: skip

    def _interval(self) -> float:
        t = self.table.t
        return float(np.median(np.diff(t[:500]))) if len(t) > 1 else 0.0

    def _events(self, start: int, end: int, t: theme.Theme) -> None:
        shown = [e for e in self.events if start <= e.start_ms < end]
        for e in [e for e in shown if e.kind == INTERRUPTION][:300]:
            self._add(pg.InfiniteLine(e.start_ms / 1000, angle=90, pen=_pen(self, t.critical, width=1.5)))
        points = [e for e in shown if e.kind in (DIP, SWELL) and e.value]
        if points:
            self._add(pg.ScatterPlotItem([e.start_ms / 1000 for e in points], [e.value for e in points], size=9,
                                         brush=t.series[1], pen=_pen(self, t.surface, width=2)))  # fmt: skip

    def _on_mouse(self, position) -> None:
        inside = self.table is not None and len(self.table) and self.plot.sceneBoundingRect().contains(position)
        self.cursor.setVisible(bool(inside))
        if not inside:
            return
        x = self.plot.getViewBox().mapSceneToView(position).x()
        self.cursor.setPos(x)
        times = self.table.t
        i = int(np.clip(np.searchsorted(times, x * 1000), 1, len(times) - 1)) if len(times) > 1 else 0
        if i and abs(times[i - 1] - x * 1000) < abs(times[i] - x * 1000):
            i -= 1
        if abs(times[i] - x * 1000) > max(600_000, 2 * (self._interval())):
            self.readout.setText("No readings here")
            return
        d = self.decimals
        if self.prefix:
            low, high, average = (float(self.table.get(f"{self.prefix}_{k}")[i]) for k in ("min", "max", "avg"))
            text = f"{average:.{d}f}{self.unit}  (lowest {low:.{d}f}, highest {high:.{d}f})"
        else:
            text = ", ".join(
                f"{label} {float(self.table.get(c)[i]):.{d}f}{self.unit}" for c, label in self.lines
                if self.table.get(c)[i] == self.table.get(c)[i]
            )  # fmt: skip
        self.readout.setText(f"{format_ms(int(times[i]))}   {text}")


class WavePlot(QFrame):
    """The waveform of a captured transient."""

    def __init__(self):
        super().__init__(objectName="plot")
        self.heading = QLabel("", objectName="heading")
        self.plot = pg.PlotWidget()
        self.plot.setMenuEnabled(False)
        self.plot.hideButtons()
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.showGrid(x=False, y=True, alpha=0.18)
        self.plot.setLabel("bottom", "milliseconds")
        self.plot.setLabel("left", "volts")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 10, 8)
        layout.addWidget(self.heading)
        layout.addWidget(self.plot)

    def show_event(self, event) -> None:
        self.heading.setText(f"Transient at {format_ms(event.start_ms)}")
        self.plot.clear()
        self.plot.setBackground(theme.current().surface)
        x = np.arange(len(event.waveform)) * (event.waveform_step_us or 1) / 1000
        self.plot.plot(x, event.waveform, pen=_pen(self, theme.current().series[0], width=2))


class SceneView(QWidget):
    """Shows one of the report's charts."""

    def __init__(self):
        super().__init__()
        self.scene: Scene | None = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(200)

    def set_scene(self, scene: Scene | None) -> None:
        self.scene = scene
        self.setAccessibleName(scene.title if scene else "")
        self.update()

    def paintEvent(self, _event) -> None:
        if self.scene is None:
            return
        t = theme.current()
        # The report is always on white; swap its inks for the theme's
        swap = {"#191919": t.ink, "#666666": t.muted, "#e6e6e6": t.line, "#b5b5b5": t.muted, "#257de0": t.series[0]}
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = min(self.width() / self.scene.width, self.height() / self.scene.height)
        p.scale(scale, scale)
        for kind, *s in self.scene.shapes:
            if kind == "text":
                x, y, value, anchor, colour, size = s
                font = p.font()
                font.setPixelSize(size)
                p.setFont(font)
                p.setPen(QColor(swap.get(colour, colour)))
                flag = {"start": Qt.AlignmentFlag.AlignLeft, "middle": Qt.AlignmentFlag.AlignHCenter,
                        "end": Qt.AlignmentFlag.AlignRight}[anchor]  # fmt: skip
                left = {"start": x, "middle": x - 200, "end": x - 400}[anchor]
                p.drawText(QRectF(left, y - 20, 400, 24), flag | Qt.AlignmentFlag.AlignBottom, value)
                continue
            polygon = QPolygonF([QPointF(x, y) for x, y in s[0]])
            colour = QColor(swap.get(s[1], s[1]))
            if kind == "area":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(colour)
                p.drawPolygon(polygon)
            else:
                pen = QPen(colour, s[2])
                if s[3]:
                    pen.setStyle(Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPolyline(polygon)
        p.end()
