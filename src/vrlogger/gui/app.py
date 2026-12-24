"""The desktop app's window."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import config as settings
from .. import files
from . import pages, plots, theme
from .session import Period, Session, in_background, periods

OPEN_FILTER = "Recordings (*.fpq *.xml *.xml.gz)"
SAVE_FILTERS = {
    "Fluke Power Log (*.fpq)": ".fpq",
    "XML (*.xml)": ".xml",
    "Compressed XML (*.xml.gz)": ".xml.gz",
    "Spreadsheet (*.csv)": ".csv",
}


class Window(QMainWindow):
    def __init__(self, session: Session):
        super().__init__()
        self.session = session
        self.setWindowTitle("VR1710 Mains Logger")
        self.setAcceptDrops(True)
        self.resize(QSize(1180, 800))

        self.pages = [
            ("Overview", pages.Overview(session)),
            ("Charts", pages.Charts(session)),
            ("Events", pages.Events(session)),
            ("Report", pages.Reports(session)),
            ("Logger", pages.LoggerPage(session)),
            ("Settings", pages.SettingsPage(session)),
        ]
        self.nav = QListWidget(objectName="nav")
        self.nav.setAccessibleName("Pages")
        self.stack = QStackedWidget()
        self.empty = self._empty_page()
        for name, page in self.pages:
            self.nav.addItem(name)
            self.stack.addWidget(page)
        self.stack.addWidget(self.empty)
        self.nav.currentRowChanged.connect(self._show_page)

        side = QFrame(objectName="side")
        side.setFixedWidth(190)
        column = QVBoxLayout(side)
        column.setContentsMargins(0, 18, 0, 14)
        name = pages.label("Mains Logger", "heading")
        name.setContentsMargins(18, 0, 0, 8)
        column.addWidget(name)
        column.addWidget(self.nav, 1)
        actions = QVBoxLayout()
        actions.setContentsMargins(12, 0, 12, 0)
        actions.addWidget(pages.button("Open files…", self.open_files))
        self.export = pages.button("Export…", self.export_recording)
        actions.addWidget(self.export)
        column.addLayout(actions)

        self.title = pages.label("", "title")
        self.loggers, self.periods = QComboBox(), QComboBox()
        self.loggers.setAccessibleName("Logger")
        self.periods.setAccessibleName("Period")
        self.periods.setMinimumWidth(170)
        self.loggers.currentIndexChanged.connect(self._logger_chosen)
        self.periods.currentIndexChanged.connect(self._period_chosen)
        self.choices = QWidget()
        row = QHBoxLayout(self.choices)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.loggers)
        row.addWidget(self.periods)
        top = QHBoxLayout()
        top.setContentsMargins(24, 18, 24, 4)
        top.addWidget(self.title)
        top.addStretch(1)
        top.addWidget(self.choices)

        main = QVBoxLayout()
        main.setSpacing(0)
        main.addLayout(top)
        main.addWidget(self.stack, 1)
        whole = QWidget()
        layout = QHBoxLayout(whole)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(side)
        layout.addLayout(main, 1)
        self.setCentralWidget(whole)

        session.changed.connect(self._view_ready)
        session.library_changed.connect(self.load_library)
        session.message.connect(lambda text: self.statusBar().showMessage(text, 10_000))
        self._stale: set[int] = set()
        self.nav.setCurrentRow(0)
        self.load_library()

    def _empty_page(self) -> QWidget:
        page = QWidget()
        column = QVBoxLayout(page)
        column.addStretch(1)
        for w in (
            pages.label("No recordings yet", "title"),
            pages.label("Open your .fpq files, drop them on this window, or download from the logger.", "muted"),
        ):
            w.setAlignment(Qt.AlignmentFlag.AlignCenter)
            column.addWidget(w)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(pages.button("Open files…", self.open_files, "primary"))
        row.addWidget(pages.button("Go to the logger", lambda: self.nav.setCurrentRow(4)))
        row.addStretch(1)
        column.addLayout(row)
        column.addStretch(2)
        return page

    # --- choosing what to show -----------------------------------------------------------------------

    def load_library(self) -> None:
        """Refresh the logger and period choices, keeping the current ones where possible."""
        logger, period = self.loggers.currentData(), self.periods.currentText()
        with self.session.database() as db:
            found = db.loggers()
            self.recordings = db.recordings()
        self.loggers.blockSignals(True)
        self.loggers.clear()
        for x in found:
            if x["last_ms"]:
                self.loggers.addItem(x["site"] or x["serial"], x["id"])
        self.loggers.setCurrentIndex(max(0, self.loggers.findData(logger)) if self.loggers.count() else -1)
        self.loggers.blockSignals(False)
        self.loggers.setVisible(self.loggers.count() > 1)
        self._logger_chosen(keep=period)

    def _logger_chosen(self, _index: int = 0, keep: str = "") -> None:
        logger = self.loggers.currentData()
        self.periods.blockSignals(True)
        self.periods.clear()
        for p in periods([r for r in self.recordings if r["logger_id"] == logger]):
            self.periods.addItem(p.label, p)
        self.periods.setCurrentIndex(max(0, self.periods.findText(keep)) if self.periods.count() else -1)
        self.periods.blockSignals(False)
        self._period_chosen()

    def _period_chosen(self, _index: int = 0) -> None:
        period: Period | None = self.periods.currentData()
        self.session.select(self.loggers.currentData(), period)

    def _view_ready(self) -> None:
        self._stale = set(range(len(self.pages)))
        self._show_page(self.nav.currentRow())

    def _show_page(self, index: int) -> None:
        name, page = self.pages[index]
        self.title.setText(name)
        ready = self.session.view is not None
        self.choices.setVisible(page.needs_data and ready)
        self.export.setEnabled(ready)
        if page.needs_data and self.session.logger_id is None:
            self.title.setText("")
            self.stack.setCurrentWidget(self.empty)
            return
        self.stack.setCurrentWidget(page)
        if ready and index in self._stale:
            self._stale.discard(index)
            page.show_view()

    # --- files ---------------------------------------------------------------------------------------

    def open_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Open recordings", "", OPEN_FILTER)
        self.import_files(paths)

    def import_files(self, paths: list[str]) -> None:
        if not paths:
            return
        name = self.session.config.monitor.logger_name
        self.statusBar().showMessage("Opening…")

        def work(_progress) -> tuple[int, list[str]]:
            count, notes = 0, []
            with self.session.database() as db:
                for path in paths:
                    warnings: list[str] = []
                    try:
                        result = db.store(files.read(path, warnings), path, name)
                    except (ValueError, OSError) as error:
                        notes.append(f"{Path(path).name}: {error}")
                        continue
                    count += result.new_samples
                    notes += [f"{Path(path).name}: {w}" for w in warnings]
                # These are being looked at now, so there is no need to email about them
                db.mark_notified([e.id for e in db.events(unnotified=True, waveforms=False)])
            return count, notes

        def done(result) -> None:
            count, notes = result
            self.statusBar().showMessage(f"Added {count:,} new readings.", 10_000)
            self.load_library()
            if notes:
                QMessageBox.information(self, "Opening files", "\n".join(notes))

        in_background(work, done, lambda error: QMessageBox.warning(self, "Opening files", error))

    def export_recording(self) -> None:
        mine = [r for r in self.recordings if r["logger_id"] == self.session.logger_id]
        names = [pages.recording_label(r) for r in mine]
        name, ok = QInputDialog.getItem(self, "Export", "Recording:", names, len(names) - 1, False)
        if not ok:
            return
        path, chosen = QFileDialog.getSaveFileName(self, "Export recording", f"{name}.fpq", ";;".join(SAVE_FILTERS))
        if not path:
            return
        if not path.lower().endswith(files.SAVE_SUFFIXES):
            path += SAVE_FILTERS.get(chosen, ".fpq")
        recording = mine[names.index(name)]["id"]

        def work(_progress):
            with self.session.database() as db:
                return files.write(db.load(recording), path)

        in_background(work, lambda p: self.statusBar().showMessage(f"Saved {p}", 10_000),
                      lambda error: QMessageBox.warning(self, "Export", f"Not saved. {error}"))  # fmt: skip

    def dragEnterEvent(self, event) -> None:
        if any(u.toLocalFile().lower().endswith((".fpq", ".xml", ".xml.gz")) for u in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        self.import_files([u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()])


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "monitor":  # how Windows starts automatic downloads without a console window
        from ..cli import main as cli_main

        return cli_main(argv)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("VR1710 Mains Logger")
    theme.apply(app)
    plots.configure()
    path = settings.default_path()
    try:
        config = settings.load(path)
        window = Window(Session(config, path))
    except (ValueError, OSError, RuntimeError) as error:
        QMessageBox.critical(None, "VR1710 Mains Logger", str(error))
        return 1

    def restyle() -> None:
        theme.apply(app)
        window._view_ready()

    app.styleHints().colorSchemeChanged.connect(restyle)
    window.show()
    if argv:
        window.import_files([a for a in argv if Path(a).is_file()])
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
