"""The unattended part: regular downloads, alerts and the monthly report."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import psutil

from . import alerts, files, report, usb, wire
from .analysis import previous_month
from .config import Config, data_dir
from .db import UNNAMED, Database, ImportResult
from .model import Recording, format_duration

CHECK_SECONDS = 15
HEARTBEAT_SECONDS = 60
RETRY_SECONDS = 1800
AFTER_RETURN_SECONDS = 120
KEEP_RAW = 10

Log = Callable[[str], None]


class AlreadyRunning(RuntimeError):
    pass


class SingleInstance:
    """Two monitors would fight over the logger and send everything twice."""

    def __init__(self, path: Path | None = None):
        self.path = path or data_dir() / "monitor.lock"

    def __enter__(self) -> SingleInstance:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(self.path, "a+")  # noqa: SIM115  held open for as long as the lock is
        try:
            if os.name == "nt":
                import msvcrt

                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise AlreadyRunning("Automatic downloads are already running on this computer.") from None
        return self

    def __exit__(self, *exc) -> None:
        self.file.close()


def _store_as(config: Config) -> str:
    """The name to store downloads under. An emulator's never mix with a real logger's."""
    return "Emulator" if usb.is_emulator(config.monitor.port) else config.monitor.logger_name


def _keep_raw(data: bytes) -> Path:
    """Save the untouched download, so nothing is lost if decoding it ever turns out to be wrong."""
    folder = data_dir() / "raw"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now():%Y%m%d-%H%M%S}.bin"
    path.write_bytes(data)
    for old in sorted(folder.glob("*.bin"))[:-KEEP_RAW]:
        old.unlink()
    return path


def fetch(config: Config, progress: usb.Progress = lambda share, text: None) -> tuple[Recording, usb.Status, list[str]]:
    """Download from the logger. Nothing is erased, and recording is running again when this returns."""
    with usb.connect(config.monitor.port) as link:
        got = usb.download(link, progress)
    if got.data and not usb.is_emulator(config.monitor.port):  # only the last few are kept
        _keep_raw(got.data)
    rec, warnings = wire.decode(got.data, got.stopped_at, got.status.interval_s, config.monitor.mains_hz)
    s = got.status
    rec.firmware, rec.dip_v, rec.swell_v, rec.transient_v = s.firmware, s.dip_v, s.swell_v, s.transient_v
    return rec, s, warnings


def download(
    db: Database, config: Config, progress: usb.Progress = lambda share, text: None
) -> tuple[ImportResult | None, usb.Status, list[str]]:
    rec, status, warnings = fetch(config, progress)
    if not len(rec.trend):
        return None, status, [*warnings, "The logger has no readings yet."]
    return db.store(rec, "USB download", _store_as(config)), status, warnings


def read_calibration(
    db: Database, config: Config, progress: usb.Progress = lambda share, text: None
) -> tuple[str, list[str]]:
    """Download first, because the logger has to lose power for this, then keep the text it prints as it starts."""
    _, _, warnings = download(db, config, progress)
    text = usb.listen_for_start_up(config.monitor.port, progress=progress)
    db.store_calibration(_store_as(config), text)
    return text, warnings


class Monitor:
    def __init__(self, db: Database, config: Config, log: Log = print):
        self.db, self.config, self.log = db, config, log
        self.next_try = 0.0
        self.connected: bool | None = None
        self.battery: bool | None = None
        self.last_beat = 0.0

    # --- things that happen --------------------------------------------------------------------------

    def _alert(self, enabled: bool, subject: str, body: str) -> None:
        self.log(subject)
        if enabled:
            self.db.queue_mail(subject, body)

    def check_downtime(self) -> None:
        """Tell the person if this computer was off, since it could not warn them at the time."""
        beat = float(self.db.get_state("heartbeat", "0"))
        off = time.time() - beat
        if beat and off > 600 and self.db.get_state("clean_stop") != "1":
            when = datetime.fromtimestamp(beat)
            self._alert(
                self.config.alerts.loss_of_power,
                f"Monitoring stopped without warning for {format_duration(int(off) * 1000)}",
                f"This computer stopped monitoring at about {when:%d/%m/%Y %H:%M} and has just started again. A power "
                "cut is one possible cause. The next download from the logger will show whether the supply failed.\n",
            )
        self.db.set_state("clean_stop", "0")

    def check_signals(self) -> None:
        """Quick signs of trouble that do not need the logger to be read."""
        a = self.config.alerts
        state = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
        on_battery = None if state is None or state.power_plugged is None else not state.power_plugged
        if on_battery is not None and on_battery != self.battery:
            when = f"{datetime.now():%d/%m/%Y %H:%M}"
            if on_battery:
                self._alert(
                    a.on_battery,
                    "Mains power may be off: running on battery",
                    f"This computer switched to battery at {when}.\n",
                )
            elif self.battery:
                self._alert(a.on_battery, "Mains power is back", f"This computer is on mains again since {when}.\n")
                self.next_try = time.time() + AFTER_RETURN_SECONDS
        self.battery = on_battery

        if self.config.monitor.use_usb:
            port = self.config.monitor.port
            connected = (Path(port).exists() if os.name != "nt" else any(
                p.device == port for p in usb.list_ports.comports())) if port else bool(usb.find_ports())  # fmt: skip
            if self.connected and not connected:
                self._alert(a.logger_disconnected, "The logger has disconnected",
                            f"The logger disappeared from USB at {datetime.now():%d/%m/%Y %H:%M}. Either its cable was "
                            "unplugged or it may have lost power.\n")  # fmt: skip
            elif connected and self.connected is False:
                self.log("The logger is connected.")
                self.next_try = time.time() + AFTER_RETURN_SECONDS
            self.connected = connected

    def import_folder(self) -> None:
        folder = self.config.monitor.watch_folder
        if not folder:
            return
        for path in sorted(p for pattern in files.OPEN_PATTERNS for p in Path(folder).expanduser().glob(pattern)):
            info = path.stat()
            stamp = f"{info.st_mtime_ns}:{info.st_size}"
            key = f"file:{path}"
            if self.db.get_state(key) == stamp or time.time() - info.st_mtime < 10:  # may still be being written
                continue
            try:
                result = self.db.store(files.read(path), str(path), self.config.monitor.logger_name)
                self.log(f"Imported {path.name}: {result.new_samples} new readings, {result.new_events} new events.")
                self._after_import(result)
            except (ValueError, OSError) as error:
                self.log(f"Could not import {path.name}: {error}")
            self.db.set_state(key, stamp)

    def _after_import(self, result: ImportResult) -> None:
        if not (result.new_samples or result.new_events):
            return
        alerts.queue_new_events(self.db, self.config)
        key = f"checked:{result.logger_id}"
        newest = max(r["end_ms"] for r in self.db.recordings(result.logger_id))
        alerts.queue_voltage_limits(self.db, self.config, result.logger_id, int(self.db.get_state(key, "0")))
        # Whole ten-minute blocks only, so a part block is looked at again next time
        self.db.set_state(key, str(newest // 600_000 * 600_000))

    def download_if_due(self) -> None:
        now = time.time()
        due = float(self.db.get_state("last_download", "0")) + self.config.monitor.download_every_hours * 3600
        returned = 0 < self.next_try <= now  # power or USB came back, or a retry is due
        if not self.config.monitor.use_usb or not self.connected or (now < due and not returned) or now < self.next_try:
            return
        self.next_try = 0.0
        try:
            result, status, warnings = download(self.db, self.config)
        except usb.LoggerError as error:
            self.log(f"Download failed, will try again: {error}")
            self.next_try = now + RETRY_SECONDS
            return
        self.db.set_state("last_download", str(now))
        for w in warnings:
            self.log(w)
        if result:
            self.log(f"Downloaded {result.new_samples} new readings and {result.new_events} new events.")
            self._after_import(result)
        full = status.memory_used >= 0.8 and not status.circular
        if full and self.db.get_state("memory_warned") != "1":
            self._alert(
                self.config.alerts.memory_full,
                f"The logger's memory is {status.memory_used * 100:.0f}% full",
                "It stops recording when it is full. Its data is already in your database, so you can erase it with "
                '"mains-logger device erase" or from the Logger page.\n',
            )
        self.db.set_state("memory_warned", "1" if full else "0")

    def monthly_report(self) -> None:
        year, month = previous_month(datetime.now())
        name = f"{year}-{month:02d}"
        if self.db.get_state("reported") == name:
            return
        # Wait for a download that covers the end of the month, but not for ever
        start, end = report.month_range(year, month)
        loggers = [x for x in self.db.loggers() if x["last_ms"] and x["first_ms"] < end and x["last_ms"] >= start]
        if not loggers or (all(x["last_ms"] < end for x in loggers) and datetime.now().day <= 3):
            return
        for x in loggers:
            made = report.monthly(self.db, x["id"], year, month, self.config.limits)
            if not made.analysis.samples:
                continue
            label = "" if x["serial"] == UNNAMED else "-" + "".join(c for c in x["serial"] if c.isalnum() or c in "-_")
            path = report.save(made, self.config.report_path / f"{name}{label}.pdf")
            report.save(made, path.with_suffix(".html"))
            self.log(f"Saved the monthly report to {path}.")
            if self.config.alerts.monthly_report:
                body = "\n".join(f"- {f}" for f in made.analysis.findings)
                self.db.queue_mail(made.title, f"{made.subtitle}\n\n{body}\n", path.name, path.read_bytes())
        self.db.set_state("reported", name)

    # --- the loop ------------------------------------------------------------------------------------

    def step(self) -> None:
        now = time.time()
        if now - self.last_beat >= HEARTBEAT_SECONDS:
            self.db.set_state("heartbeat", str(now))
            self.last_beat = now
        self.check_signals()
        # Send news of a power cut before starting a download that takes minutes
        alerts.flush(self.db, self.config, self.log)
        self.import_folder()
        self.download_if_due()
        self.monthly_report()

    def run(self, stop: threading.Event) -> None:
        self.check_downtime()
        while not stop.is_set():
            try:
                self.step()
            except Exception as error:  # an unattended loop must outlive a full disk or a bad file
                self.log(f"Problem while monitoring: {type(error).__name__}: {error}")
                stop.wait(60)
            stop.wait(CHECK_SECONDS)
        self.db.set_state("clean_stop", "1")
