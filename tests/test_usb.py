from datetime import datetime, timedelta

import fake_logger as fake
import numpy as np
import pytest

from mainslogger import usb, wire
from mainslogger.db import Database
from mainslogger.model import DIP, GAP, INTERRUPTION, SWELL, TRANSIENT, from_ms, to_ms

START = datetime(2026, 5, 31, 22, 0, 0)  # runs over a month end


@pytest.fixture
def connect(monkeypatch):
    for name in ("byte_gap", "exchange_gap", "settle"):
        monkeypatch.setattr(usb.Link, name, 0)
    monkeypatch.setattr(usb.time, "sleep", lambda s: None)

    def start(logger):
        monkeypatch.setattr(usb.serial, "Serial", lambda *a, **k: logger)
        return usb.connect("fake")

    return start


def test_download_is_checked_and_recording_resumes(connect):
    memory = fake.recording(START, 1000, 10)
    logger = fake.FakeLogger(memory, corrupt={1, 5})
    with connect(logger) as link:
        got = usb.download(link)
    assert got.data[: len(memory)] == memory
    assert got.status.interval_s == 10
    assert got.status.transient_v == 20
    assert logger.log.count("NAK") == 2
    assert logger.log[-1] == "E" and logger.recording and logger.closed
    assert "B" not in logger.log


def test_empty_memory(connect):
    logger = fake.FakeLogger(b"")
    with connect(logger) as link:
        assert usb.download(link).data == b""
    assert logger.log[-2:] == ["C", "E"]


def test_recording_resumes_after_a_failure(connect):
    logger = fake.FakeLogger(fake.recording(START, 1000, 10))
    with pytest.raises(RuntimeError), connect(logger) as link:
        usb.download(link, lambda share, text: (_ for _ in ()).throw(RuntimeError()))
    assert logger.log[-1] == "E" and logger.recording


def test_a_download_that_keeps_failing_is_cancelled(connect, monkeypatch):
    logger = fake.FakeLogger(fake.recording(START, 1000, 10))
    monkeypatch.setattr(usb.wire, "page_ok", lambda page: False)
    with pytest.raises(usb.LoggerError, match="kept failing"), connect(logger) as link:
        usb.download(link)
    assert logger.log[-2:] == ["CANCEL", "E"] and logger.recording


def test_a_download_stopped_by_an_error_is_cancelled(connect):
    def progress(share, text):
        if share > 0:
            raise RuntimeError

    logger = fake.FakeLogger(fake.recording(START, 1000, 10))
    with pytest.raises(RuntimeError), connect(logger) as link:
        usb.download(link, progress)
    assert logger.log[-2:] == ["CANCEL", "E"] and logger.recording


def test_an_unclear_start_is_cancelled(connect, monkeypatch):
    logger = fake.FakeLogger(fake.recording(START, 1000, 10))
    heard = usb.Link.receive
    monkeypatch.setattr(usb.Link, "receive", lambda link, first, quiet=0.1: heard(link, first, quiet)[
        : 2 if logger._armed else None])  # fmt: skip
    with pytest.raises(usb.LoggerError, match="did not start"), connect(logger) as link:
        usb.download(link)
    assert logger.log[-2:] == ["CANCEL", "E"] and logger.recording


def test_thresholds_are_stepped_and_checked(connect):
    logger = fake.FakeLogger(b"")
    with connect(logger) as link:
        usb.set_thresholds(link, 200, 255, None)
    assert logger.settings == {"i": 200, "j": 255, "r": 300}


def test_erase_clears_memory(connect):
    logger = fake.FakeLogger(fake.recording(START, 10, 10))
    with connect(logger) as link:
        usb.erase(link)
    assert logger.memory == b"" and logger.recording


def _decode(memory, rows, interval, lost=0):
    end = START + timedelta(seconds=rows * interval + lost)
    # The last reading is placed one interval before the stop, so stop one interval later
    stop = (end - datetime(1970, 1, 1)).total_seconds() + interval
    return wire.decode(memory, stop, interval, local=lambda s: (s * 1000).astype(np.int64))


def test_decode_values_and_times():
    codes = [1, 20, 0, 25, 3, 10, 0, 5]
    wave = np.round(700 * np.sin(np.arange(1280) * 2 * np.pi / 640)).astype(int)
    extras = {
        60: fake.block(1.25, codes),
        100: fake.dip(120.5, 20),
        200: fake.swell(255.25, 500),
        300: fake.capture(wave, START),
    }
    rec, warnings = _decode(fake.recording(START, 2000, 10, extras), 2000, 10)
    assert not warnings and len(rec.trend) == 2000
    assert from_ms(rec.start_ms) == START + timedelta(seconds=10)
    assert np.all(np.diff(rec.trend.t) == 10_000)
    assert rec.trend.get("l1n_avg")[41] == 240.125
    assert rec.trend.get("l1n_min")[41] == 239.625 and rec.trend.get("l1n_max")[41] == 240.75
    assert rec.trend.get("freq_avg")[25] == 50
    assert [rec.quality.get(f"h{n}")[0] for n in (2, 3, 5, 9)] == pytest.approx(
        [100 / 1024 * c for c in (1, 20, 25, 5)]
    )
    assert rec.quality.get("pst")[0] == 1.25
    events = {e.kind: e for e in rec.events}
    assert set(events) == {DIP, SWELL, TRANSIENT}
    assert (events[DIP].value, events[DIP].duration_ms) == (120.5, 100)
    assert (events[SWELL].value, events[SWELL].duration_ms) == (255.25, 2500)
    assert events[TRANSIENT].waveform[::-1] == pytest.approx(wave * 10 / (32 * 2**0.5), rel=1e-6)


def test_outages_and_gaps_are_timed_across_a_month_end():
    # Row 300: a timed loss of power. Row 1000: nine hours unplugged, over midnight on the 1st
    pauses = {300: (125, True), 1000: (32_400, False)}
    rec, _ = _decode(fake.recording(START, 2000, 10, pauses=pauses), 2000, 10, 125 + 32_400)
    assert from_ms(rec.start_ms) == START + timedelta(seconds=10)
    assert [(e.kind, e.start_ms, e.duration_ms) for e in rec.events] == [
        (INTERRUPTION, to_ms(START + timedelta(seconds=3000)), 125_000),
        (GAP, to_ms(START + timedelta(seconds=10_125)), 32_400_000),
    ]


def test_leftovers_after_memory_wrapped_are_dropped():
    old = fake.recording(START - timedelta(days=10), 30, 10)
    rec, _ = _decode(fake.recording(START, 500, 10) + old, 500, 10)
    assert len(rec.trend) == 500


def test_no_false_gaps_over_a_long_recording():
    rec, warnings = _decode(fake.recording(START, 20_000, 30), 20_000, 30)
    assert not rec.events and not warnings


BOOT = (
    b"\x00Registro OK\r\nMem=0701622\r\nConfiguracion OK\r\nCalibracion OK\r\n"
    b"Offs=0016275,0016282 Coefs=0009009,0009008 Ruido=0000000,0000000\r\nUsing > 1.13 calibration\r\n....."
)


class Listener:
    """A port that only listens: sending anything is an error."""

    def __init__(self, chunks):
        self.chunks, self.in_waiting = list(chunks), 0

    def read(self, size):
        chunk = self.chunks.pop(0) if self.chunks else b""
        if chunk is None:
            raise usb.serial.SerialException("gone")
        return chunk

    def close(self):
        pass


def _clock(monkeypatch):
    now = [0.0]

    def tick():
        now[0] += 0.5
        return now[0]

    monkeypatch.setattr(usb.time, "monotonic", tick)
    monkeypatch.setattr(usb.time, "sleep", lambda s: None)


def test_calibration_is_caught_when_the_port_vanishes_with_the_power(monkeypatch):
    _clock(monkeypatch)
    ports = [Listener([b"...", None]), OSError("no port"), OSError("no port"), Listener([BOOT[:90], b"", BOOT[90:]])]

    def start(*a, **k):
        port = ports.pop(0)
        if isinstance(port, Exception):
            raise port
        return port

    monkeypatch.setattr(usb.serial, "Serial", start)
    text = usb.listen_for_start_up("fake")
    assert text.splitlines()[0] == "Registro OK" and text.endswith("Using > 1.13 calibration")
    assert usb.calibration_factors(text) == {"Offs": [16275, 16282], "Coefs": [9009, 9008], "Ruido": [0, 0]}


def test_no_calibration_heard(monkeypatch):
    _clock(monkeypatch)
    monkeypatch.setattr(usb.serial, "Serial", lambda *a, **k: Listener([b"...."]))
    with pytest.raises(usb.LoggerError, match="Nothing was heard"):
        usb.listen_for_start_up("fake", 20)


def test_calibration_is_kept_and_old_databases_gain_the_table(tmp_path):
    path = tmp_path / "old.db"
    with Database(path) as db:
        db.con.execute("DROP TABLE calibrations")
        db.con.execute("PRAGMA user_version = 1")
    with Database(path) as db:
        db.store_calibration("", "first")
        db.store_calibration("", "second")
    with Database(path) as db:
        assert [(r["serial"], r["text"]) for r in db.calibrations()] == [("VR1710", "second"), ("VR1710", "first")]
