"""What the window is showing, and loading it without freezing the window."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from ..analysis import DAY, Analysis, analyse, month_range
from ..config import Config
from ..db import Database, StoredEvent
from ..model import Table, from_ms


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(float, str)


class _Task(QRunnable):
    def __init__(self, func: Callable):
        super().__init__()
        self.setAutoDelete(False)  # kept in _running until its signals have been delivered
        self.func, self.signals = func, _Signals()

    def run(self) -> None:
        try:
            result = self.func(self.signals.progress.emit)
        except Exception as error:  # shown to the person instead of vanishing in a thread
            self.signals.failed.emit(str(error) or type(error).__name__)
        else:
            self.signals.done.emit(result)


_running: set[_Task] = set()


def in_background(func: Callable, done: Callable, failed: Callable[[str], None], progress: Callable | None = None):
    """Run func(report_progress) in a worker thread; the callbacks arrive in the window's thread."""
    task = _Task(func)
    _running.add(task)
    relay = _Relay(task, done, failed, progress)
    task.relay = relay
    QThreadPool.globalInstance().start(task)


class _Relay(QObject):
    """Lives in the window's thread, so Qt queues the calls into it."""

    def __init__(self, task: _Task, done, failed, progress):
        super().__init__()
        self.task, self.on_done, self.on_failed, self.on_progress = task, done, failed, progress
        task.signals.done.connect(self.finish)
        task.signals.failed.connect(self.fail)
        task.signals.progress.connect(self.step)

    def finish(self, result) -> None:
        _running.discard(self.task)
        self.on_done(result)

    def fail(self, message: str) -> None:
        _running.discard(self.task)
        self.on_failed(message)

    def step(self, share: float, text: str) -> None:
        if self.on_progress:
            self.on_progress(share, text)


@dataclass
class View:
    """Everything loaded for the chosen logger and period."""

    trend: Table
    quality: Table
    events: list[StoredEvent]
    analysis: Analysis
    nominal_v: float


@dataclass
class Period:
    label: str
    start_ms: int
    end_ms: int


def periods(recordings: list) -> list[Period]:
    """Choices for one logger's recordings, most useful first."""
    if not recordings:
        return []
    first = min(r["start_ms"] for r in recordings)
    last = max(r["end_ms"] for r in recordings) + 1
    out = [Period("Latest 7 days", last - 7 * DAY, last), Period("Latest 24 hours", last - DAY, last)]
    months = set()
    for r in recordings:
        when, end = from_ms(r["start_ms"]), from_ms(r["end_ms"])
        year, month = when.year, when.month
        while (year, month) <= (end.year, end.month):
            months.add((year, month))
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    for year, month in sorted(months, reverse=True):
        start, end = month_range(year, month)
        out.append(Period(f"{from_ms(start):%B %Y}", start, end))
    return [*out, Period("Everything", first, last)]


class Session(QObject):
    changed = Signal()
    """A new view is ready (or there is nothing to show)."""
    library_changed = Signal()
    """Recordings were added, so the choices need rebuilding."""
    message = Signal(str)

    def __init__(self, config: Config, config_path: Path):
        super().__init__()
        self.config, self.config_path = config, config_path
        self.logger_id: int | None = None
        self.period: Period | None = None
        self.view: View | None = None
        self._request = 0

    def database(self) -> Database:
        return Database(self.config.database_path)

    def select(self, logger_id: int | None, period: Period | None) -> None:
        self.logger_id, self.period = logger_id, period
        self.reload()

    def reload(self) -> None:
        self._request += 1
        request = self._request
        if self.logger_id is None or self.period is None:
            self.view = None
            self.changed.emit()
            return
        logger_id, period, limits = self.logger_id, self.period, self.config.limits

        def load(_progress) -> View:
            with self.database() as db:
                span = (logger_id, period.start_ms, period.end_ms)
                trend, quality, events = db.trend(*span), db.quality(*span), db.events(*span)
                nominal = next((r for r in reversed(db.recordings(logger_id)) if r["start_ms"] < period.end_ms), None)
            volts, hertz = (nominal["nominal_v"], nominal["nominal_hz"]) if nominal else (230.0, 50.0)
            result = analyse(trend, quality, events, period.start_ms, period.end_ms, limits, volts, hertz)
            return View(trend, quality, events, result, volts)

        def show(view: View) -> None:
            if request == self._request:  # a newer choice was made while this one loaded
                self.view = view
                self.changed.emit()

        in_background(load, show, self.message.emit)
