"""Settings, kept in one TOML file that both the desktop app and the command line use."""

from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import platformdirs
import tomli_w

APP = "mains-logger"
PASSWORD_ENV = "MAINS_LOGGER_SMTP_PASSWORD"


@dataclass
class Limits:
    """Limits used in the analysis. Defaults: UK statutory voltage and EN 50160."""

    voltage_high: float = 253.0
    voltage_low: float = 216.2
    en50160_percent: float = 10.0
    frequency_percent: float = 1.0
    thd_percent: float = 8.0
    h3_percent: float = 5.0
    h5_percent: float = 6.0
    h7_percent: float = 5.0
    plt: float = 1.0
    neutral_earth_v: float = 10.0


@dataclass
class Monitor:
    download_every_hours: int = 24
    """Reading the logger stops it recording for up to a few minutes, so do not make this short."""
    port: str = ""
    """Serial port of the logger, or empty to find it. An emulator's is like socket://127.0.0.1:1710."""
    logger_name: str = ""
    """Stores downloads under this name. Loggers do not report their serial number over USB."""
    mains_hz: int = 50
    watch_folder: str = ""
    """Also import any .fpq or .xml file that appears here."""
    use_usb: bool = True
    """Turn off to only watch the folder."""


@dataclass
class Alerts:
    loss_of_power: bool = True
    dips: bool = True
    swells: bool = True
    transients: bool = False
    voltage_limits: bool = True
    logger_disconnected: bool = True
    on_battery: bool = True
    """When this computer, or a UPS it can see, switches to battery."""
    memory_full: bool = True
    monthly_report: bool = True
    ignore_older_than_days: int = 7
    """Events older than this when first downloaded are stored but not emailed."""


@dataclass
class Email:
    enabled: bool = False
    host: str = ""
    port: int = 587
    security: str = "starttls"
    """starttls, ssl or none"""
    username: str = ""
    password: str = ""
    """Prefer the system keyring or the MAINS_LOGGER_SMTP_PASSWORD environment variable."""
    sender: str = ""
    recipients: list[str] = field(default_factory=list)

    def get_password(self) -> str:
        if value := os.environ.get(PASSWORD_ENV):
            return value
        if self.password:
            return self.password
        try:
            import keyring

            return keyring.get_password(APP, self.username) or ""
        except Exception:  # no keyring installed, or no desktop session to unlock it
            return ""


@dataclass
class Config:
    database: str = ""
    report_folder: str = ""
    limits: Limits = field(default_factory=Limits)
    monitor: Monitor = field(default_factory=Monitor)
    alerts: Alerts = field(default_factory=Alerts)
    email: Email = field(default_factory=Email)

    @property
    def database_path(self) -> Path:
        return Path(self.database).expanduser() if self.database else data_dir() / "mains-logger.db"

    @property
    def report_path(self) -> Path:
        return Path(self.report_folder).expanduser() if self.report_folder else data_dir() / "reports"

    def save(self, path: Path | None = None) -> Path:
        path = path or default_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # may hold a password
        with os.fdopen(fd, "wb") as f:
            tomli_w.dump(asdict(self), f)
        os.replace(temp, path)
        return path


def data_dir() -> Path:
    return Path(platformdirs.user_data_dir(APP, appauthor=False))


def default_path() -> Path:
    if override := os.environ.get("MAINS_LOGGER_CONFIG"):
        return Path(override)
    return Path(platformdirs.user_config_dir(APP, appauthor=False)) / "config.toml"


def _fill(target, values: dict, where: str) -> None:
    known = {f.name: getattr(target, f.name) for f in fields(target)}
    for key, value in values.items():
        name = f"{where}{key}"
        if key not in known:
            raise ValueError(f"unknown setting {name}")
        current = known[key]
        if hasattr(current, "__dataclass_fields__"):
            if not isinstance(value, dict):
                raise ValueError(f"{name} must be a section")
            _fill(current, value, f"{name}.")
            continue
        if isinstance(current, float) and type(value) is int:
            value = float(value)
        if type(value) is not type(current):
            raise ValueError(f"{name} must be a {type(current).__name__}")
        setattr(target, key, value)


def validate(config: Config) -> None:
    if config.email.security not in ("starttls", "ssl", "none"):
        raise ValueError("email.security must be starttls, ssl or none")
    if config.monitor.download_every_hours < 1:
        raise ValueError("monitor.download_every_hours must be at least 1")
    if config.monitor.mains_hz not in (50, 60):
        raise ValueError("monitor.mains_hz must be 50 or 60")


def load(path: Path | None = None) -> Config:
    path = path or default_path()
    config = Config()
    if path.exists():
        with open(path, "rb") as f:
            try:
                _fill(config, tomllib.load(f), "")
            except (tomllib.TOMLDecodeError, ValueError) as error:
                raise ValueError(f"{path}: {error}") from None
    try:
        validate(config)
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from None
    return config


def assign(config: Config, name: str, text: str) -> None:
    """Change one setting from text, for example "email.port" and "465"."""
    *sections, key = name.split(".")
    target = config
    for section in sections:
        target = getattr(target, section, None)
    if not hasattr(target, "__dataclass_fields__") or key not in target.__dataclass_fields__:
        raise ValueError(f"unknown setting {name}")
    current = getattr(target, key)
    if hasattr(current, "__dataclass_fields__"):
        raise ValueError(f"{name} is a section; choose a setting inside it")
    if isinstance(current, bool):
        if text.lower() not in ("true", "false", "yes", "no", "on", "off"):
            raise ValueError(f"{name} must be true or false")
        value = text.lower() in ("true", "yes", "on")
    elif isinstance(current, list):
        value = [part.strip() for part in text.split(",") if part.strip()]
    else:
        try:
            value = type(current)(text)
        except ValueError:
            raise ValueError(f"{name} must be a number") from None
    setattr(target, key, value)
    validate(config)
