"""The screens of the desktop app."""

from __future__ import annotations

import webbrowser
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, QTimer, QUrl
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from .. import HOMEPAGE, INDEPENDENT, NO_WARRANTY, __version__, alerts, charts, monitor, report, service, usb
from .. import config as settings
from ..analysis import FAIL, OK
from ..model import DIP, EVENT_LABELS, INTERRUPTION, SWELL, format_duration, format_ms, from_ms
from . import theme
from .plots import SceneView, TrendPlot, WavePlot
from .session import Session, in_background


def label(text: str, name: str = "", wrap: bool = False) -> QLabel:
    out = QLabel(text, objectName=name)
    out.setWordWrap(wrap)
    return out


def button(text: str, action, name: str = "") -> QPushButton:
    out = QPushButton(text, objectName=name)
    out.clicked.connect(lambda _checked=False: action())
    return out


class Card(QFrame):
    def __init__(self, title: str):
        super().__init__(objectName="card")
        self.value = label("–", "figure")
        self.detail = label("", "muted")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(2)
        for w in (label(title, "muted"), self.value, self.detail):
            layout.addWidget(w)

    def set(self, value: str, detail: str = "") -> None:
        self.value.setText(value)
        self.detail.setText(detail)


class Page(QScrollArea):
    """A scrolling column. show_view is called whenever the chosen data changes."""

    needs_data = True

    def __init__(self, session: Session):
        super().__init__()
        self.session = session
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        self.column = QVBoxLayout(inner)
        self.column.setContentsMargins(24, 16, 24, 24)
        self.column.setSpacing(12)
        self.setWidget(inner)

    def show_view(self) -> None: ...


class Overview(Page):
    def __init__(self, session: Session):
        super().__init__(session)
        grid = QGridLayout()
        grid.setSpacing(12)
        self.cards = {
            n: Card(n) for n in ("Average voltage", "Lowest", "Highest", "Power lost", "Frequency", "Measured")
        }
        for i, card in enumerate(self.cards.values()):
            grid.addWidget(card, i // 3, i % 3)
        self.column.addLayout(grid)
        self.findings = label("", wrap=True)
        box = QFrame(objectName="card")
        inner = QVBoxLayout(box)
        inner.setContentsMargins(14, 10, 14, 12)
        inner.addWidget(label("In short", "heading"))
        inner.addWidget(self.findings)
        self.column.addWidget(box)
        self.plot = TrendPlot("Voltage", " V", height=300)
        self.column.addWidget(self.plot)
        self.column.addStretch(1)

    def show_view(self) -> None:
        v = self.session.view
        a = v.analysis

        def volts(x: float) -> str:
            return "–" if x != x else f"{x:.1f} V"

        self.cards["Average voltage"].set(volts(a.v_avg), f"Nominal {v.nominal_v:g} V")
        self.cards["Lowest"].set(volts(a.v_min), format_ms(a.v_min_at, False) if a.v_min_at else "")
        self.cards["Highest"].set(volts(a.v_max), format_ms(a.v_max_at, False) if a.v_max_at else "")
        n = a.count(INTERRUPTION)
        self.cards["Power lost"].set(f"{n} time{'' if n == 1 else 's'}" if n else "Never",
                                     f"{format_duration(a.outage_ms)} in total" if n else "")  # fmt: skip
        self.cards["Frequency"].set("–" if a.f_avg != a.f_avg else f"{a.f_avg:.2f} Hz",
                                    "" if a.f_min != a.f_min else f"{a.f_min:.2f} to {a.f_max:.2f} Hz")  # fmt: skip
        self.cards["Measured"].set(f"{a.coverage * 100:.0f}%", "of this period")
        self.findings.setText("<br>".join(a.findings))
        limits = self.session.config.limits
        self.plot.show_band(v.trend, "l1n", a.start_ms, a.end_ms, _near_limits(a, limits), v.events)


def _near_limits(a, limits) -> tuple:
    """Only draw a limit the voltage came near, so the line does not squash the data."""
    return tuple(x for x in (limits.voltage_low, limits.voltage_high) if a.v_min - 5 <= x <= a.v_max + 5)


class Charts(Page):
    def __init__(self, session: Session):
        super().__init__(session)
        self.voltage = TrendPlot("Voltage", " V", height=230)
        self.neutral = TrendPlot("Neutral to earth", " V", 2)
        self.frequency = TrendPlot("Frequency", " Hz", 3)
        self.distortion = TrendPlot("Harmonics", "%", 2)
        self.flicker = TrendPlot("Flicker", "", 2)
        self.plots = (self.voltage, self.neutral, self.frequency, self.distortion, self.flicker)
        row = QHBoxLayout()
        row.addWidget(label("Show", "muted"))
        for plot, name in zip(
            self.plots, ("Voltage", "Neutral to earth", "Frequency", "Harmonics", "Flicker"), strict=True
        ):
            box = QCheckBox(name)
            box.setChecked(True)
            box.toggled.connect(plot.setVisible)
            row.addWidget(box)
            plot.range_changed.connect(lambda span, source=plot: self._link(source, span))
        row.addStretch(1)
        self.column.addLayout(row)
        for plot in self.plots:
            self.column.addWidget(plot)
        self.column.addStretch(1)
        self._linking = False

    def _link(self, source: TrendPlot, span) -> None:
        if self._linking:
            return
        self._linking = True
        for plot in self.plots:
            if plot is not source and plot.table is not None:
                plot.set_range(span)
        self._linking = False

    def show_view(self) -> None:
        v = self.session.view
        span = (v.analysis.start_ms, v.analysis.end_ms)
        self._linking = True
        self.voltage.show_band(v.trend, "l1n", *span, _near_limits(v.analysis, self.session.config.limits), v.events)
        self.neutral.show_band(v.trend, "ng", *span)
        self.frequency.show_band(v.trend, "freq", *span)
        self.distortion.show_lines(v.quality, [("h3", "3rd"), ("h5", "5th"), ("h7", "7th")], *span)
        self.flicker.show_lines(v.quality, [("pst", "Short term (Pst)"), ("plt", "Long term (Plt)")], *span)
        self._linking = False


class EventModel(QAbstractTableModel):
    HEADERS = ("Started", "Event", "Lasted", "Voltage")

    def __init__(self):
        super().__init__()
        self.events: list = []

    def set_events(self, events: list) -> None:
        self.beginResetModel()
        self.events = events
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: B008  Qt's own signature
        return 0 if parent.isValid() else len(self.events)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: B008
        return 4

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole and section >= 2:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        e, column = self.events[index.row()], index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return (
                format_ms(e.start_ms),
                e.label,
                "" if e.duration_ms is None else format_duration(e.duration_ms),
                "" if e.value is None else f"{e.value:.1f} V",
            )[column]
        if role == Qt.ItemDataRole.UserRole:  # sort by the real value
            return (e.start_ms, e.label, e.duration_ms or 0, e.value or 0.0)[column]
        if role == Qt.ItemDataRole.TextAlignmentRole and column >= 2:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.ForegroundRole and column == 1 and e.kind == INTERRUPTION:
            return QColor(theme.current().critical)
        return None


class Events(Page):
    def __init__(self, session: Session):
        super().__init__(session)
        row = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.addItem("All events", None)
        for key, name in EVENT_LABELS.items():
            self.kind.addItem(name, key)
        self.kind.currentIndexChanged.connect(self._filter)
        self.count = label("", "muted")
        row.addWidget(self.kind)
        row.addWidget(self.count)
        row.addStretch(1)
        self.column.addLayout(row)

        self.model = EventModel()
        self.sorted = QSortFilterProxyModel()
        self.sorted.setSourceModel(self.model)
        self.sorted.setSortRole(Qt.ItemDataRole.UserRole)
        self.table = QTableView()
        self.table.setModel(self.sorted)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.SortOrder.DescendingOrder)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.selectionModel().currentRowChanged.connect(self._pick)
        self.table.setMinimumHeight(260)

        self.wave = WavePlot()
        self.curve = QFrame(objectName="plot")
        inner = QVBoxLayout(self.curve)
        inner.addWidget(label("Dips and swells against the ITIC equipment tolerance curve", "heading"))
        self.itic = SceneView()
        inner.addWidget(self.itic, 1)
        self.nothing = label("No dips or swells in this period. Select a transient to see its waveform.", "muted", True)
        self.nothing.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail = QStackedWidget()
        for w in (self.curve, self.wave, self.nothing):
            self.detail.addWidget(w)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.table)
        split.addWidget(self.detail)
        split.setSizes([360, 300])
        split.setChildrenCollapsible(False)
        self.column.addWidget(split, 1)

    def show_view(self) -> None:
        v = self.session.view
        self.itic.set_scene(charts.itic(v.events, v.nominal_v))
        self._filter()

    def _filter(self) -> None:
        if self.session.view is None:
            return
        kind = self.kind.currentData()
        shown = [e for e in self.session.view.events if kind is None or e.kind == kind]
        self.model.set_events(shown)
        self.count.setText(f"{len(shown)} event{'' if len(shown) == 1 else 's'}. Click a column to sort.")
        self._default_detail()

    def _default_detail(self) -> None:
        any_points = any(e.kind in (DIP, SWELL) for e in self.session.view.events)
        self.detail.setCurrentWidget(self.curve if any_points else self.nothing)

    def _pick(self, index, _previous) -> None:
        source = self.sorted.mapToSource(index)
        if not source.isValid():
            return
        e = self.model.events[source.row()]
        if e.waveform is not None:
            self.wave.show_event(e)
            self.detail.setCurrentWidget(self.wave)
        else:
            self._default_detail()


class Reports(Page):
    def __init__(self, session: Session):
        super().__init__(session)
        self.column.addWidget(
            label("A report on the period chosen above. Choose a month for a monthly report.", "muted", True)
        )
        row = QHBoxLayout()
        self.buttons = [
            button("Save as PDF…", lambda: self.save("pdf"), "primary"),
            button("Save as web page…", lambda: self.save("html")),
            button("Open in browser", self.preview),
        ]
        for b in self.buttons:
            row.addWidget(b)
        row.addStretch(1)
        self.column.addLayout(row)
        self.checks = QGridLayout()
        self.checks.setHorizontalSpacing(24)
        self.checks.setVerticalSpacing(10)
        box = QFrame(objectName="card")
        inner = QVBoxLayout(box)
        inner.setContentsMargins(16, 12, 16, 14)
        inner.addWidget(label("Against the limits", "heading"))
        inner.addLayout(self.checks)
        self.column.addWidget(box)
        self.scenes: list[tuple[QFrame, QLabel, SceneView]] = []
        for _ in range(3):
            frame = QFrame(objectName="plot")
            layout = QVBoxLayout(frame)
            heading, view = label("", "heading", True), SceneView()
            layout.addWidget(heading)
            layout.addWidget(view)
            self.scenes.append((frame, heading, view))
            self.column.addWidget(frame)
        self.column.addStretch(1)

    def show_view(self) -> None:
        while item := self.checks.takeAt(0):
            item.widget().deleteLater()
        for i, name in enumerate(("Check", "Requirement", "Within it", "Result")):
            self.checks.addWidget(label(name, "muted"), 0, i)
        words = {OK: "✓ Within limits", FAIL: "✗ Outside limits"}
        v = self.session.view
        for i, c in enumerate(v.analysis.checks, 1):
            cells = (label(c.name), label(c.requirement, wrap=True), label(c.measured),
                     label(words.get(c.status, "Not recorded"), "bad" if c.status == FAIL else ""))  # fmt: skip
            for j, w in enumerate(cells):
                self.checks.addWidget(w, i, j)
        self.checks.setColumnStretch(1, 1)
        made = []
        if v.analysis.v_avg == v.analysis.v_avg:
            made = [charts.voltage_distribution(v.analysis), charts.voltage_by_hour(v.analysis)]
            if len(v.quality):
                made.append(charts.harmonics(v.quality, self.session.config.limits))
        for i, (frame, heading, view) in enumerate(self.scenes):
            frame.setVisible(i < len(made))
            if i < len(made):
                heading.setText(made[i].title)
                view.set_scene(made[i])

    def _make(self, path: Path, done) -> None:
        s = self.session
        logger_id, period, limits = s.logger_id, s.period, s.config.limits
        for b in self.buttons:
            b.setEnabled(False)

        def work(_progress) -> Path:
            with s.database() as db:
                title = f"Mains supply report, {period.label}"
                return report.save(report.build(db, logger_id, period.start_ms, period.end_ms, title, limits), path)

        def finish(result=None, error="") -> None:
            for b in self.buttons:
                b.setEnabled(True)
            if error:
                QMessageBox.warning(self, "Report", f"The report was not made. {error}")
            else:
                done(result)

        in_background(work, finish, lambda error: finish(error=error))

    def save(self, kind: str) -> None:
        folder = self.session.config.report_path
        folder.mkdir(parents=True, exist_ok=True)
        name = "".join(c if c.isalnum() else "-" for c in self.session.period.label)
        pattern = "PDF (*.pdf)" if kind == "pdf" else "Web page (*.html)"
        path, _ = QFileDialog.getSaveFileName(self, "Save report", str(folder / f"{name}.{kind}"), pattern)
        if path:
            path = path if path.lower().endswith(f".{kind}") else f"{path}.{kind}"
            self._make(Path(path), lambda p: self.session.message.emit(f"Saved {p}"))

    def preview(self) -> None:
        self._make(
            settings.data_dir() / "preview.html", lambda p: webbrowser.open(QUrl.fromLocalFile(str(p)).toString())
        )


class LoggerPage(Page):
    needs_data = False

    def __init__(self, session: Session):
        super().__init__(session)
        self.busy = False
        self.connection = label("", "heading")
        self.column.addWidget(self.connection)
        self.column.addWidget(label(
            "The logger cannot record while it is being read. Everything here pauses the recording, for a few "
            "seconds to read settings or up to a few minutes to download, and then starts it again.",
            "muted", True))  # fmt: skip
        row = QHBoxLayout()
        self.fetch = button("Download now", self.download, "primary")
        self.read = button("Read settings", self.read_settings)
        row.addWidget(self.fetch)
        row.addWidget(self.read)
        row.addStretch(1)
        self.column.addLayout(row)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.hide()
        self.status = label("", wrap=True)
        self.column.addWidget(self.bar)
        self.column.addWidget(self.status)

        auto = QGroupBox("Automatic downloads")
        inner = QVBoxLayout(auto)
        self.auto_text = label("", wrap=True)
        inner.addWidget(self.auto_text)
        line = QHBoxLayout()
        self.auto_on = button("Turn on", lambda: self._service(service.install))
        self.auto_off = button("Turn off", lambda: self._service(service.remove))
        line.addWidget(self.auto_on)
        line.addWidget(self.auto_off)
        line.addStretch(1)
        inner.addLayout(line)
        self.column.addWidget(auto)

        limits = QGroupBox("What the logger records as an event")
        form = QFormLayout(limits)
        self.dip, self.swell, self.transient = QSpinBox(), QSpinBox(), QSpinBox()
        for box, low, high in ((self.dip, 0, 300), (self.swell, 0, 300), (self.transient, 1, 20)):
            box.setRange(low, high)
            box.setSuffix(" V")
            box.setMaximumWidth(140)
        self.transient.setSpecialValueText("Off")
        form.addRow("Dip below", self.dip)
        form.addRow("Swell above", self.swell)
        form.addRow("Transient over", self.transient)
        self.apply = button("Send to logger", self.send_thresholds)
        self.apply.setMaximumWidth(180)
        form.addRow(label("Read the settings first to see the current values.", "muted"))
        form.addRow(self.apply)
        self.column.addWidget(limits)

        calibration = QGroupBox("Calibration factors")
        inner = QVBoxLayout(calibration)
        self.factors = label("", wrap=True)
        inner.addWidget(self.factors)
        self.calibrate = button("Read calibration factors…", self.read_calibration)
        self.calibrate.setMaximumWidth(240)
        inner.addWidget(self.calibrate)
        self.column.addWidget(calibration)
        self._show_calibration()

        erase = QGroupBox("Erase the logger")
        inner = QVBoxLayout(erase)
        inner.addWidget(label("Deletes everything in the logger's memory. Download first: this cannot be undone.",
                              wrap=True))  # fmt: skip
        self.erase_button = button("Erase memory…", self.erase, "danger")
        self.erase_button.setMaximumWidth(180)
        inner.addWidget(self.erase_button)
        self.column.addWidget(erase)
        self.column.addStretch(1)
        self.known: usb.Status | None = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(3000)
        self.refresh()

    def refresh(self) -> None:
        ports = usb.find_ports()
        chosen = self.session.config.monitor.port
        found = bool(chosen or ports)
        self.connection.setText(f"Logger connected on {chosen or ports[0]}" if found else "No logger connected")
        for b in (self.fetch, self.read, self.calibrate, self.erase_button):
            b.setEnabled(found and not self.busy)
        self.apply.setEnabled(found and not self.busy and self.known is not None)
        try:
            with monitor.SingleInstance():
                running = False
        except monitor.AlreadyRunning:
            running = True
        hours = self.session.config.monitor.download_every_hours
        self.auto_text.setText(
            f"On. The logger is read every {hours} hours, even when this window is closed."
            if running
            else f"Off. Turn on to read the logger every {hours} hours, even when this window is closed."
        )
        self.auto_on.setEnabled(not running)
        self.auto_off.setEnabled(running)

    def _service(self, action) -> None:
        def failed(error: str) -> None:
            QMessageBox.warning(self, "Automatic downloads", error)

        def done(text: str) -> None:
            self.status.setText(text)
            self.refresh()

        in_background(lambda _p: action(), done, failed)

    def _start(self, work, done) -> None:
        self.busy = True
        self.status.setText("Talking to the logger…")
        self.bar.setValue(0)
        self.bar.show()
        self.refresh()

        def end() -> None:
            self.busy = False
            self.bar.hide()
            self.refresh()

        def good(result) -> None:
            end()
            done(result)

        def bad(error: str) -> None:
            end()
            self.status.setText(error)

        def step(share: float, text: str) -> None:
            self.bar.setValue(round(share * 100))
            self.status.setText(f"{text}…")

        in_background(work, good, bad, step)

    def _show_status(self, s: usb.Status) -> None:
        self.known = s
        self.dip.setValue(s.dip_v)
        self.swell.setValue(s.swell_v)
        self.transient.setValue(1 if s.transient_v is None else round(s.transient_v))
        full = "overwrites its oldest data when full" if s.circular else "stops when full"
        self.status.setText(f"{s.banner}. Records every {format_duration(s.interval_s * 1000)}. Memory is "
                            f"{s.memory_used * 100:.0f}% used and it {full}.")  # fmt: skip
        self.refresh()

    def read_settings(self) -> None:
        port = self.session.config.monitor.port

        def work(_progress):
            with usb.connect(port) as link:
                return usb.read_status(link)

        self._start(work, self._show_status)

    def download(self) -> None:
        def work(progress):
            with self.session.database() as db:
                return monitor.download(db, self.session.config, progress)

        def done(result) -> None:
            stored, status, warnings = result
            self._show_status(status)
            text = f"{stored.new_samples} new readings and {stored.new_events} new events saved. " if stored else ""
            self.status.setText(text + " ".join(warnings) + "\n" + self.status.text())
            self.session.library_changed.emit()

        self._start(work, done)

    def _show_calibration(self) -> None:
        with self.session.database() as db:
            found = db.calibrations()
        if not found:
            self.factors.setText("Not read yet.")
            return
        lines = [f"{found[0]['serial']}, read {datetime.fromtimestamp(found[0]['read_at']):%d/%m/%Y %H:%M}"]
        names = {"Offs": "Offsets", "Coefs": "Coefficients", "Ruido": "Noise"}
        for name, values in usb.calibration_factors(found[0]["text"]).items():
            lines.append(f"{names[name]}: {', '.join(map(str, values))}")
        lines.append("These are the logger's own numbers. Fluke does not say what they mean.")
        self.factors.setText("\n".join(lines))

    def read_calibration(self) -> None:
        answer = QMessageBox.question(
            self, "Read calibration factors",
            "The logger only sends these as it starts up. Its data is downloaded first. Then, when asked, switch the "
            "logger's mains off for ten seconds and on again, leaving the USB cable in.\n\nThe logger records this as "
            "a loss of power. Its calibration is only read, never changed.\n\nGo on?",
        )  # fmt: skip
        if answer != QMessageBox.StandardButton.Yes:
            return

        def work(progress):
            with self.session.database() as db:
                return monitor.read_calibration(db, self.session.config, progress)

        def done(result) -> None:
            self.status.setText("Calibration factors saved. " + " ".join(result[1]))
            self._show_calibration()
            self.session.library_changed.emit()

        self._start(work, done)

    def send_thresholds(self) -> None:
        port = self.session.config.monitor.port
        dip, swell = self.dip.value(), self.swell.value()
        transient = None if self.transient.value() == 1 else self.transient.value()

        def work(_progress):
            with usb.connect(port) as link:
                return usb.set_thresholds(link, dip, swell, transient)

        self._start(work, self._show_status)

    def erase(self) -> None:
        text, ok = QInputDialog.getText(
            self, "Erase the logger", "This deletes everything in the logger's memory "
            "and cannot be undone.\nType ERASE to go on:"
        )  # fmt: skip
        if not ok or text != "ERASE":
            return
        port = self.session.config.monitor.port

        def work(_progress):
            with usb.connect(port) as link:
                usb.erase(link)

        self._start(work, lambda _r: self.status.setText("The logger's memory is empty and it is recording again."))


class SettingsPage(Page):
    needs_data = False

    def __init__(self, session: Session):
        super().__init__(session)
        self.fields: dict[str, QWidget] = {}
        self._group("Email", [
            ("email.enabled", "Send emails"), ("email.host", "Mail server"), ("email.port", "Port"),
            ("email.security", "Security"), ("email.username", "User name"), ("email.password", "Password"),
            ("email.sender", "From"), ("email.recipients", "To (separate with commas)"),
        ])  # fmt: skip
        self.test = button("Save and send a test email", self.send_test)
        self.test.setMaximumWidth(260)
        self.column.addWidget(self.test)
        self._group("Email me about", [
            ("alerts.loss_of_power", "Loss of power"), ("alerts.on_battery", "This computer running on battery"),
            ("alerts.logger_disconnected", "The logger disconnecting"),
            ("alerts.voltage_limits", "Voltage outside the legal limits"),
            ("alerts.dips", "Dips below the lower limit"),
            ("alerts.swells", "Swells above the upper limit"), ("alerts.transients", "Transients"),
            ("alerts.memory_full", "The logger's memory filling up"), ("alerts.monthly_report", "The monthly report"),
        ])  # fmt: skip
        self._group("Automatic downloads", [
            ("monitor.use_usb", "Read the logger over USB"),
            ("monitor.download_every_hours", "Hours between downloads"),
            ("monitor.port", "Serial port (empty: find it)"), ("monitor.logger_name", "Name for this logger"),
            ("monitor.mains_hz", "Mains frequency (Hz)"),
            ("monitor.watch_folder", "Also import files from this folder"),
        ])  # fmt: skip
        self._group("Limits", [
            ("limits.voltage_low", "Lowest legal voltage"), ("limits.voltage_high", "Highest legal voltage"),
            ("limits.thd_percent", "Total harmonic distortion (%)"), ("limits.plt", "Long-term flicker"),
            ("limits.neutral_earth_v", "Neutral to earth, for a warning (V)"),
        ])  # fmt: skip
        self._group("Storage", [("database", "Database file (empty: default)"),
                                ("report_folder", "Report folder (empty: default)")])  # fmt: skip
        self.column.addWidget(label(
            f"Settings file: {session.config_path}\nAutomatic downloads pick up changes when they are next started.",
            "muted", True))  # fmt: skip
        self.note = label("", wrap=True)
        save = button("Save settings", self.save, "primary")
        save.setMaximumWidth(180)
        self.column.addWidget(save)
        self.column.addWidget(self.note)
        about = QGroupBox("About")
        inner = QVBoxLayout(about)
        inner.addWidget(label(f"VR1710 Mains Logger {__version__}, under the MIT licence.", wrap=True))
        inner.addWidget(label(INDEPENDENT, wrap=True))
        inner.addWidget(label(NO_WARRANTY, wrap=True))
        inner.addWidget(label("It builds on the work of the fluke-fpq project, and uses Qt and PySide6 under the "
                              "LGPL version 3.", wrap=True))  # fmt: skip
        site = button("Website and source code", lambda: webbrowser.open(HOMEPAGE))
        site.setMaximumWidth(240)
        inner.addWidget(site)
        self.column.addWidget(about)
        self.column.addStretch(1)

    def _current(self, name: str):
        target = self.session.config
        for part in name.split("."):
            target = getattr(target, part)
        return target

    def _group(self, title: str, rows: list[tuple[str, str]]) -> None:
        box = QGroupBox(title)
        form = QFormLayout(box)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        for name, text in rows:
            value = self._current(name)
            if isinstance(value, bool):
                w = QCheckBox(text)
                w.setChecked(value)
                form.addRow(w)
            else:
                if name == "email.security":
                    w = QComboBox()
                    w.addItems(["starttls", "ssl", "none"])
                    w.setCurrentText(value)
                elif isinstance(value, int):
                    w = QSpinBox()
                    w.setRange(1, 65535)
                    w.setValue(value)
                elif isinstance(value, float):
                    w = QDoubleSpinBox()
                    w.setRange(0, 1000)
                    w.setDecimals(1)
                    w.setValue(value)
                else:
                    w = QLineEdit(", ".join(value) if isinstance(value, list) else value)
                    if name == "email.password":
                        w.setText("")
                        w.setPlaceholderText("Unchanged" if self.session.config.email.get_password() else "")
                        w.setEchoMode(QLineEdit.EchoMode.Password)
                w.setMaximumWidth(420)
                form.addRow(text, w)
            self.fields[name] = w
        self.column.addWidget(box)

    def save(self) -> bool:
        config = settings.load(self.session.config_path)
        try:
            for name, w in self.fields.items():
                if isinstance(w, QCheckBox):
                    text = "true" if w.isChecked() else "false"
                elif isinstance(w, QComboBox):
                    text = w.currentText()
                elif isinstance(w, QSpinBox | QDoubleSpinBox):
                    text = str(w.value())
                else:
                    text = w.text().strip() if name != "email.password" else w.text()
                if name != "email.password":
                    settings.assign(config, name, text)
                elif text:
                    config.email.password = _store_password(self.fields["email.username"].text().strip(), text)
            config.save(self.session.config_path)
        except (ValueError, OSError) as error:
            self.note.setText(f"Not saved: {error}")
            return False
        self.session.config = config
        self.note.setText(f"Saved at {datetime.now():%H:%M:%S}.")
        self.session.library_changed.emit()
        return True

    def send_test(self) -> None:
        if not self.save():
            return
        email = self.session.config.email
        self.test.setEnabled(False)

        def finish(text: str) -> None:
            self.test.setEnabled(True)
            self.note.setText(text)
            QMessageBox.information(self, "Test email", text)

        in_background(
            lambda _p: alerts.send(email, "Test message", "Email from your mains logger software is working.\n"),
            lambda _r: finish(f"Sent to {', '.join(email.recipients)}."),
            lambda error: finish(f"The test email was not sent: {error}"),
        )


def _store_password(user: str, password: str) -> str:
    """Use the system keyring if there is one; otherwise the settings file, which only this user can read."""
    try:
        import keyring

        keyring.set_password(settings.APP, user, password)
        if keyring.get_password(settings.APP, user) == password:
            return ""
    except Exception:  # keyring is optional and raises many different errors when it cannot work
        pass
    return password


def recording_label(r) -> str:
    return f"{from_ms(r['start_ms']):%d %b %Y} to {from_ms(r['end_ms']):%d %b %Y}"
