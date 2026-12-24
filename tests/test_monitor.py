import smtplib
from datetime import datetime, timedelta

import fake_logger as fake
import pytest
from conftest import make

from mainslogger import alerts, cli, files, monitor, usb
from mainslogger.config import Config
from mainslogger.db import Database


class Mailbox:
    """Stands in for smtplib.SMTP."""

    down = False

    def __init__(self):
        self.messages = []

    def __call__(self, host, port, **_):
        if self.down:
            raise OSError("no network")
        return self

    def starttls(self, context):
        assert context.check_hostname

    def login(self, user, password):
        assert password == "secret"

    def send_message(self, message):
        self.messages.append(message)

    def quit(self):
        pass


@pytest.fixture
def mailbox(monkeypatch):
    box = Mailbox()
    monkeypatch.setattr(smtplib, "SMTP", box)
    return box


@pytest.fixture
def config(tmp_path):
    c = Config(database=str(tmp_path / "db.sqlite"), report_folder=str(tmp_path / "reports"))
    c.email.enabled, c.email.host, c.email.username = True, "mail.example.com", "me@example.com"
    c.email.recipients = ["you@example.com"]
    c.monitor.use_usb = False
    return c


@pytest.fixture
def db(config):
    with Database(config.database_path) as database:
        yield database


NOW = datetime(2026, 6, 3)


def test_events_are_emailed_once(db, config, mailbox):
    db.store(make())
    assert alerts.queue_new_events(db, config, NOW) == 4  # all but the transient
    assert alerts.queue_new_events(db, config, NOW) == 0
    assert alerts.flush(db, config) == 1
    message = mailbox.messages[0]
    assert "Power was lost (11 s)" in message["Subject"]
    assert "195.5 V" in message.get_content()
    db.store(make())
    assert alerts.queue_new_events(db, config, NOW) == 0


def test_old_events_are_not_emailed(db, config):
    db.store(make())
    assert alerts.queue_new_events(db, config, NOW + timedelta(days=60)) == 0
    assert not db.events(unnotified=True)


def test_swell_inside_the_limits_is_not_worth_an_email(db, config):
    rec = make()
    rec.events = [e for e in rec.events if e.kind == "swell"]
    rec.events[0].value = 246.0
    db.store(rec)
    assert alerts.queue_new_events(db, config, NOW) == 0


def test_mail_waits_until_the_network_is_back(db, config, mailbox):
    db.queue_mail("Test", "Body")
    mailbox.down = True
    assert alerts.flush(db, config) == 0
    assert db.pending_mail()[0]["last_error"] == "no network"
    mailbox.down = False
    assert alerts.flush(db, config) == 1
    assert not db.pending_mail()


def test_high_voltage_is_reported(db, config):
    start = datetime.now().replace(microsecond=0) - timedelta(days=1)
    logger = db.store(make(start=start, hours=12, volts=256, events=False)).logger_id
    assert alerts.queue_voltage_limits(db, config, logger, 0)
    assert "above 253 V" in db.pending_mail()[0]["body"]


def test_watched_folder_and_monthly_report(db, config, mailbox, tmp_path):
    first = datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last_month = make(start=first - timedelta(days=3), hours=71)
    folder = tmp_path / "in"
    folder.mkdir()
    path = files.write(last_month, folder / "a.fpq")
    import os

    os.utime(path, (1e9, 1e9))
    config.monitor.watch_folder = str(folder)
    log = []
    m = monitor.Monitor(db, config, log.append)
    m.import_folder()
    m.import_folder()
    assert len([x for x in log if x.startswith("Imported")]) == 1
    db.store(make(start=first, hours=1, events=False))
    m.monthly_report()
    m.monthly_report()
    alerts.flush(db, config)
    reports = [x for x in mailbox.messages if "supply report" in x["Subject"]]
    assert len(reports) == 1
    assert next(reports[0].iter_attachments()).get_content().startswith(b"%PDF")


def _use_fake(monkeypatch, memory):
    for name in ("byte_gap", "exchange_gap", "settle"):
        monkeypatch.setattr(usb.Link, name, 0)
    monkeypatch.setattr(usb.time, "sleep", lambda s: None)
    logger = fake.FakeLogger(memory)
    monkeypatch.setattr(usb.serial, "Serial", lambda *a, **k: logger)
    monkeypatch.setattr(usb, "find_ports", lambda: ["fake"])
    return logger


def test_scheduled_download_with_an_outage(db, config, mailbox, monkeypatch):
    config.monitor.use_usb = True
    start = datetime.now() - timedelta(hours=6)
    logger = _use_fake(monkeypatch, fake.recording(start, 2000, 10, pauses={1000: (300, True)}))
    log = []
    m = monitor.Monitor(db, config, log.append)
    m.step()
    m.step()  # not due again
    assert logger.recording and "B" not in logger.log
    assert logger.log.count("V") == 1
    assert len(db.trend(1, 0, 1 << 60)) == 2000
    m.step()
    assert any("Power was lost (5 min 0 s)" in x["Subject"] for x in mailbox.messages), log


def test_reading_calibration_downloads_first(tmp_path, monkeypatch, capsys):
    logger = _use_fake(monkeypatch, fake.recording(datetime.now() - timedelta(hours=1), 100, 10))
    monkeypatch.setattr(usb, "listen_for_start_up", lambda port, progress: f"Coefs=1,2 {logger.log.count('V')}")
    assert cli.main(["config", "set", "database", str(tmp_path / "x.db")]) == 0
    assert cli.main(["device", "calibration"]) == 0
    assert "Coefs=1,2 1" in capsys.readouterr().out
    assert cli.main(["device", "calibration", "--history"]) == 0
    assert "Coefs=1,2 1" in capsys.readouterr().out and logger.log.count("V") == 1


def test_unplugging_the_logger_is_reported(db, config, monkeypatch):
    config.monitor.use_usb = True
    m = monitor.Monitor(db, config, lambda text: None)
    m.connected = True
    monkeypatch.setattr(usb, "find_ports", lambda: [])
    m.check_signals()
    m.check_signals()
    assert [x["subject"] for x in db.pending_mail()] == ["The logger has disconnected"]


def test_only_one_monitor_runs(tmp_path):
    with monitor.SingleInstance(tmp_path / "lock"), pytest.raises(monitor.AlreadyRunning):
        monitor.SingleInstance(tmp_path / "lock").__enter__()
    with monitor.SingleInstance(tmp_path / "lock"):
        pass


def test_command_line(tmp_path, capsys):
    source = files.write(make(), tmp_path / "a.fpq")
    run = lambda *args: cli.main([str(a) for a in args])  # noqa: E731
    assert run("config", "set", "database", tmp_path / "x.db") == 0
    assert run("import", source) == 0
    assert run("list") == 0
    assert run("export", 1, tmp_path / "b.xml") == 0
    assert run("report", "--month", "2026-06", "-o", tmp_path / "r.html") == 0
    assert run("events", "--month", "2026-06", "--json") == 0
    out = capsys.readouterr().out
    assert "5 new events" in out and '"kind": "interruption"' in out
    assert (tmp_path / "r.html").exists() and (tmp_path / "b.xml").exists()
    assert run("import", tmp_path / "missing.fpq") == 1
    assert run("device", "status") == 1
