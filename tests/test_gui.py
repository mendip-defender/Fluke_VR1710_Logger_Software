import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from conftest import make  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mainslogger import config, files  # noqa: E402
from mainslogger.gui import app, plots, session, theme  # noqa: E402


@pytest.fixture(scope="module")
def qt():
    application = QApplication.instance() or QApplication([])
    theme.apply(application)
    plots.configure()
    return application


def settle(qt):
    end = time.time() + 20
    quiet = 0
    while quiet < 5 and time.time() < end:
        qt.processEvents()
        quiet = 0 if session._running else quiet + 1
        time.sleep(0.01)
    assert not session._running


def test_window(qt, tmp_path):
    c = config.Config(database=str(tmp_path / "gui.db"))
    window = app.Window(session.Session(c, tmp_path / "c.toml"))
    window.show()
    settle(qt)
    assert window.stack.currentWidget() is window.empty
    window.import_files([str(files.write(make(), tmp_path / "a.fpq"))])
    settle(qt)
    window.periods.setCurrentIndex(window.periods.findText("June 2026"))
    settle(qt)
    for i, (_, page) in enumerate(window.pages):
        window.nav.setCurrentRow(i)
        settle(qt)
        assert window.stack.currentWidget() is page
        assert not window.grab().isNull()
    events = window.pages[2][1]
    assert events.model.rowCount() == 5
    row = next(r for r in range(5) if events.sorted.index(r, 1).data() == "Transient")
    events.table.selectRow(row)
    assert events.detail.currentWidget() is events.wave
    settings = window.pages[5][1]
    settings.fields["email.host"].setText("mail.example.com")
    assert settings.save()
    settle(qt)
    assert config.load(tmp_path / "c.toml").email.host == "mail.example.com"
    window.pages[4][1].timer.stop()
    window.close()
