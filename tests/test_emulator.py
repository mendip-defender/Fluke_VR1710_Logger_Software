"""Mains Logger against an emulated logger behind a real network socket."""

import socket
import threading
from datetime import datetime

import fake_logger as fake
import pytest

from mainslogger import monitor, usb
from mainslogger.config import Config
from mainslogger.db import Database


@pytest.fixture
def emulator(monkeypatch):
    for name in ("byte_gap", "exchange_gap", "settle"):
        monkeypatch.setattr(usb.Link, name, 0.001)
    logger = fake.FakeLogger(fake.recording(datetime(2026, 5, 31, 22), 300, 10))
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        client, _ = server.accept()
        with client:
            while data := client.recv(100):
                logger.write(data)
                client.sendall(logger.read(1 << 20))

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield logger, f"socket://127.0.0.1:{server.getsockname()[1]}"
    server.close()
    thread.join(5)


def test_download_is_kept_apart_from_a_real_logger(emulator, tmp_path, monkeypatch):
    logger, address = emulator
    monkeypatch.setattr(monitor, "_keep_raw", lambda data: pytest.fail("would push out a real logger's download"))
    config = Config(database=str(tmp_path / "db.sqlite"))
    config.monitor.port, config.monitor.logger_name = address, "Unit 23"
    with Database(config.database_path) as db:
        stored, status, _ = monitor.download(db, config)
        assert [x["serial"] for x in db.loggers()] == ["Emulator"]
    assert stored.new_samples == 300 and status.interval_s == 10
    assert logger.log[-1] == "E" and logger.recording


def test_emulator_not_running():
    with socket.create_server(("127.0.0.1", 0)) as free:
        address = f"socket://127.0.0.1:{free.getsockname()[1]}"
    with pytest.raises(usb.LoggerError, match="Could not reach the emulator"), usb.connect(address):
        pass
