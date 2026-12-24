from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from conftest import START, make

from mainslogger import __version__, config, report
from mainslogger.analysis import FAIL, NO_DATA, OK, analyse, block_means, long_term_flicker, month_range
from mainslogger.db import Database
from mainslogger.model import DIP, INTERRUPTION, Event, Table, to_ms


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "test.db") as database:
        yield database


def test_database_round_trip(db, recording):
    result = db.store(recording)
    assert (result.new_samples, result.new_events) == (len(recording.trend), 5)
    back = db.load(result.recording_id)
    for name, values in recording.trend.cols.items():
        assert np.array_equal(back.trend.cols[name], values)
    assert back.quality.get("h5")[0] == recording.quality.get("h5")[0]
    assert [e.kind for e in back.events] == [e.kind for e in recording.events]
    assert np.array_equal(back.events[-1].waveform, recording.events[-1].waveform.astype(np.float32))


@pytest.mark.parametrize("drift", [0, 4000, -9000, 40_000])
def test_overlapping_downloads_are_stored_once(db, drift):
    """The same memory read again comes back with shifted times, plus what was recorded since."""
    db.store(make(hours=48))
    longer = make(hours=60)
    longer.trend.t += drift
    longer.quality.t += drift
    longer.start_ms += drift
    longer.end_ms += drift
    for e in longer.events:
        e.start_ms += drift
    result = db.store(longer)
    assert abs(result.new_samples - 12 * 120) <= 2
    assert result.new_events == 0
    assert len(db.recordings()) == 1


def test_database_from_a_newer_version_is_left_alone(tmp_path):
    path = tmp_path / "new.db"
    with Database(path) as db:
        db.con.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError, match="newer version"):
        Database(path)


def _analyse(rec, start=START, days=2, limits=None):
    a = to_ms(start)
    return analyse(rec.trend, rec.quality, rec.events, a, a + days * 86_400_000, limits)


def test_analysis_of_a_good_supply(recording):
    a = _analyse(recording)
    assert a.coverage == pytest.approx(1, abs=0.001)
    assert (a.v_min, a.v_max) == (237.5, 242.75)
    assert a.outage_ms == 11_000 and a.count(DIP) == 1
    assert {c.status for c in a.checks} == {OK}
    assert a.findings[0] == "Power was lost once, for 11 s in total."


def test_analysis_of_high_voltage():
    a = _analyse(make(volts=256))
    status = {c.name: c.status for c in a.checks}
    assert status["Statutory voltage"] == FAIL and status["Supply voltage (EN 50160)"] == FAIL
    assert a.over_ms == pytest.approx(2 * 86_400_000, rel=0.01)


def test_analysis_with_nothing_recorded():
    a = analyse(Table(), Table(), [], *month_range(2026, 6))
    assert a.coverage == 0 and {c.status for c in a.checks} == {NO_DATA}


def test_outage_over_month_end_counts_only_its_part():
    start, end = month_range(2026, 6)
    outage = Event(INTERRUPTION, end - 60_000, 180_000)
    a = analyse(Table(), Table(), [outage], start, end)
    assert a.outage_ms == 60_000 and a.longest_outage_ms == 180_000


def test_block_means_are_rms():
    t = np.array([0, 300_000, 600_000])
    assert block_means(t, np.array([3.0, 4.0, 5.0])) == pytest.approx([12.5**0.5, 5])


def test_long_term_flicker_needs_twelve_in_a_row():
    t = np.arange(24) * 600_000
    t[12:] += 3_600_000
    assert len(long_term_flicker(t, np.ones(24))) == 2


def test_monthly_report(db, recording, tmp_path):
    recording.site = "Unit <23>"
    logger = db.store(recording).logger_id
    made = report.monthly(db, logger, 2026, 6, config.Limits())
    page = report.save(made, tmp_path / "r.html").read_text(encoding="utf-8")
    assert "June 2026" in page and "Unit &lt;23&gt;" in page and page.count("<svg") == 5
    assert "not made, endorsed or supported by Fluke" in page
    assert report.save(made, tmp_path / "r.pdf").read_bytes().startswith(b"%PDF")


def test_report_for_an_empty_month(db, recording, tmp_path):
    logger = db.store(recording).logger_id
    made = report.monthly(db, logger, 2025, 1, config.Limits())
    assert report.save(made, tmp_path / "r.pdf").stat().st_size
    assert "No measurements" in report.to_html(made)


def test_settings_round_trip_and_mistakes(tmp_path):
    path = tmp_path / "c.toml"
    c = config.Config()
    config.assign(c, "email.recipients", "a@example.com, b@example.com")
    config.assign(c, "limits.voltage_low", "207")
    c.save(path)
    assert config.load(path) == c
    for name, value in (("email.nope", "1"), ("email.port", "x"), ("monitor.mains_hz", "55"), ("email", "x")):
        with pytest.raises(ValueError):
            config.assign(config.Config(), name, value)
    path.write_text("[email]\nport = 'x'\n")
    with pytest.raises(ValueError, match="email.port"):
        config.load(path)


def test_month_names_do_not_depend_on_length():
    assert month_range(2028, 2)[1] == to_ms(datetime(2028, 3, 1))


def test_this_version_has_release_notes():
    changes = (Path(__file__).parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"\n## {__version__}\n" in changes, "add this version to CHANGELOG.md"
