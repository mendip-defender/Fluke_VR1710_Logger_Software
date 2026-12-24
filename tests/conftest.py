import numpy as np
import pytest

from mainslogger.model import DIP, GAP, INTERRUPTION, SWELL, TRANSIENT, Event, Recording, Table, datetime, to_ms

START = datetime(2026, 6, 1)


@pytest.fixture(autouse=True)
def private_folders(tmp_path, monkeypatch):
    """Never touch the real settings, data or keyring of whoever runs the tests."""
    from mainslogger import config

    monkeypatch.setenv("MAINS_LOGGER_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("MAINS_LOGGER_SMTP_PASSWORD", "secret")
    monkeypatch.setattr(config, "data_dir", lambda: tmp_path / "data")
    for name in ("monitor", "cli"):
        module = __import__(f"mainslogger.{name}", fromlist=["x"])
        if hasattr(module, "data_dir"):
            monkeypatch.setattr(module, "data_dir", lambda: tmp_path / "data")


def make(start=START, hours=48, interval_s=30, volts=240.0, events=True) -> Recording:
    n = hours * 3600 // interval_s
    t0 = to_ms(start)
    t = t0 + np.arange(1, n + 1) * interval_s * 1000
    average = np.round((volts + 2 * np.sin(np.arange(n) / 200)) * 8) / 8
    trend = {
        "l1n_min": average - 0.5, "l1n_max": average + 0.75, "l1n_avg": average,
        "ng_min": np.full(n, 0.25), "ng_max": np.full(n, 0.75), "ng_avg": np.full(n, 0.5),
        "freq_min": np.full(n, 49.95), "freq_max": np.full(n, 50.05), "freq_avg": np.full(n, 50.0),
    }  # fmt: skip
    tq = t[599 // interval_s :: 600 // interval_s]
    lanes = {"h3": np.full(len(tq), 0.78125), "h5": np.full(len(tq), 1.953125)}
    quality = {"thd": np.hypot(*lanes.values()), "pst": np.full(len(tq), 0.25), **lanes}
    wave = np.round(325 * np.sin(np.arange(1280) * 2 * np.pi / 640) * 32 * 2**0.5 / 10) * 10 / (32 * 2**0.5)
    found = [
        Event(DIP, t0 + 3_600_000, 1000, 195.5),
        Event(SWELL, t0 + 7_200_000, 2000, 255.25),
        Event(INTERRUPTION, t0 + 10_800_000, 11_000),
        Event(GAP, t0 + 14_400_000, 1_200_000),
        Event(TRANSIENT, t0 + 18_000_000, None, float(wave[np.argmax(abs(wave))]), waveform=wave,
              waveform_step_us=31.25),
    ]  # fmt: skip
    return Recording(
        firmware="1.15", start_ms=int(t[0]), end_ms=int(t[-1]), interval_ms=interval_s * 1000, dip_v=207, swell_v=253,
        transient_v=20.0, trend=Table(t, trend), quality=Table(tq, quality), events=found if events else [],
    )  # fmt: skip


@pytest.fixture
def recording() -> Recording:
    return make()
