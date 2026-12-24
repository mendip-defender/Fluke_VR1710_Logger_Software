import os
import struct
from pathlib import Path

import numpy as np
import pytest

from mainslogger import files, fpq
from mainslogger.model import INTERRUPTION, format_ms


def assert_same(a, b):
    for name in (
        "serial",
        "firmware",
        "start_ms",
        "end_ms",
        "interval_ms",
        "nominal_v",
        "dip_v",
        "swell_v",
        "transient_v",
    ):
        assert getattr(a, name) == getattr(b, name), name
    for name in ("trend", "quality"):
        x, y = getattr(a, name), getattr(b, name)
        assert np.array_equal(x.t, y.t)
        for column in x.cols:
            np.testing.assert_allclose(x.cols[column], y.get(column), rtol=1e-6, err_msg=column)
    assert len(a.events) == len(b.events)
    for x, y in zip(a.events, b.events, strict=True):
        assert (x.kind, x.start_ms, x.duration_ms) == (y.kind, y.start_ms, y.duration_ms)
        assert x.value == pytest.approx(y.value)
        if x.waveform is not None:
            np.testing.assert_allclose(x.waveform, y.waveform, rtol=1e-6)


@pytest.mark.parametrize("name", ["a.fpq", "a.xml", "a.xml.gz"])
def test_round_trip(recording, tmp_path, name):
    recording.serial = "1234567"
    warnings = []
    assert_same(recording, files.read(files.write(recording, tmp_path / name), warnings))
    assert not warnings


def test_xml_escapes_text(recording, tmp_path):
    recording.site = "Smith & Sons <Unit 1>"
    assert files.read(files.write(recording, tmp_path / "a.xml")).site == recording.site


def test_csv(recording, tmp_path):
    lines = files.write(recording, tmp_path / "a.csv").read_text().splitlines()
    assert len(lines) == len(recording.trend) + 1
    assert lines[1].startswith("2026-06-01 00:00:30,239.500")


@pytest.mark.parametrize("content", [b"", b"hello", b"<a/>", b"<a", b"\x1f\x8bjunk", b"Fichero FPQ V 4.2"])
def test_other_files_are_refused(tmp_path, content):
    path = tmp_path / "x"
    path.write_bytes(content)
    with pytest.raises(ValueError):
        files.read(path)


def test_cut_short_file_keeps_what_is_there(recording):
    warnings = []
    data = fpq.build(recording)
    rec = fpq.parse(data[: len(data) // 2], warnings)
    assert len(rec.trend) > 1000 and warnings


def _set_time(data: bytearray, offset: int, days: float):
    struct.pack_into("<d", data, offset + 1, struct.unpack_from("<d", data, offset + 1)[0] + days)


def test_impossible_dates_are_repaired(recording):
    """Power Log sometimes dates the first rows, or half of an outage, decades away."""
    data = bytearray(fpq.build(recording))
    first = data.find(b"678901234") + 0x34
    for i in range(6):
        _set_time(data, first + i * (77 + 30), 5000)
        _set_time(data, first + i * (77 + 30) + 77, 5000)
    # Split the outage into two halves whose durations only make sense together
    outage = next(e for e in recording.events if e.kind == INTERRUPTION)
    at = data.find(b"I" + struct.pack("<d", fpq._to_ole(outage.start_ms)))
    struct.pack_into("<d", data, at + 9, 8000)
    second = bytearray(data[at : at + 18])
    struct.pack_into("<dd", second, 1, fpq._to_ole(outage.start_ms) + 8000, 11 / 86400 - 8000)
    data[at + 18 : at + 18] = second

    warnings = []
    rec = fpq.parse(bytes(data), warnings)
    assert np.array_equal(rec.trend.t, recording.trend.t)
    outages = [e for e in rec.events if e.kind == INTERRUPTION]
    assert [(e.start_ms, e.duration_ms) for e in outages] == [(outage.start_ms, 11_000)]
    assert len(warnings) >= 2


SAMPLES = Path(os.environ.get("MAINS_LOGGER_SAMPLES", "/nonexistent"))


@pytest.mark.skipif(not SAMPLES.is_dir(), reason="set MAINS_LOGGER_SAMPLES to a folder of real .fpq files")
def test_real_files(tmp_path):
    for path in SAMPLES.glob("*.fpq"):
        rec = files.read(path)
        assert len(rec.trend) and 100 < np.nanmedian(rec.trend.get("l1n_avg")) < 260, path
        assert rec.end_ms - rec.start_ms < 400 * 86_400_000, format_ms(rec.start_ms)
        assert_same(rec, files.read(files.write(rec, tmp_path / "copy.fpq")))
