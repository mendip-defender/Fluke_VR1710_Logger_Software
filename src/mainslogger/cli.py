"""The command line."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import logging.handlers
import signal
import sys
import threading
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from . import INDEPENDENT, NO_WARRANTY, __version__, alerts, config, files, monitor, report, service, usb
from .analysis import previous_month
from .db import Database
from .model import EVENT_KINDS, format_duration, format_ms


def _month(text: str) -> tuple[int, int]:
    try:
        when = datetime.strptime(text, "%Y-%m")
    except ValueError:
        raise argparse.ArgumentTypeError("use the form 2026-06") from None
    return when.year, when.month


def _logger_id(db: Database, name: str | None) -> int:
    loggers = db.loggers()
    if not loggers:
        raise ValueError("The database is empty. Import a file or download from the logger first.")
    if name is None:
        if len(loggers) > 1:
            names = ", ".join(x["serial"] for x in loggers)
            raise ValueError(f"There is more than one logger. Choose one with --logger: {names}")
        return loggers[0]["id"]
    for x in loggers:
        if x["serial"] == name:
            return x["id"]
    raise ValueError(f"There is no logger called {name}.")


def _progress(share: float, text: str) -> None:
    if sys.stderr and sys.stderr.isatty():
        print(f"\r{text} {share * 100:3.0f}% ", end="\n" if share >= 1 else "", file=sys.stderr, flush=True)


def _summary(rec) -> list[str]:
    counts = ", ".join(f"{rec.count(k)} {k}" for k in EVENT_KINDS)
    return [
        f"Logger      {rec.model} {rec.serial or '(no serial number)'} firmware {rec.firmware or 'unknown'}",
        f"From        {format_ms(rec.start_ms)}",
        f"To          {format_ms(rec.end_ms)}",
        f"Interval    {format_duration(rec.interval_ms)}",
        f"Readings    {len(rec.trend)}",
        f"Events      {counts}",
        f"Thresholds  dip {rec.dip_v or '-'} V, swell {rec.swell_v or '-'} V, transient {rec.transient_v or 'off'} V",
    ]


# --- commands --------------------------------------------------------------------------------------------


def cmd_info(args, cfg) -> int:
    for path in args.files:
        warnings: list[str] = []
        rec = files.read(path, warnings)
        print(path, *("  " + line for line in _summary(rec)), sep="\n")
        for w in warnings:
            print(f"  Note: {w}")
    return 0


def cmd_convert(args, cfg) -> int:
    warnings: list[str] = []
    files.write(files.read(args.input, warnings), args.output)
    for w in warnings:
        print(f"Note: {w}", file=sys.stderr)
    print(f"Saved {args.output}")
    return 0


def cmd_import(args, cfg) -> int:
    failed = 0
    with Database(cfg.database_path) as db:
        for path in args.files:
            warnings: list[str] = []
            try:
                got = db.store(files.read(path, warnings), str(path), args.logger or cfg.monitor.logger_name)
            except (ValueError, OSError) as error:
                print(f"{path}: {error}", file=sys.stderr)
                failed += 1
                continue
            print(f"{path}: {got.new_samples} new readings, {got.new_events} new events")
            for w in warnings:
                print(f"  Note: {w}")
        if not args.alert:
            # Bringing in old files should not send a burst of old news
            db.mark_notified([e.id for e in db.events(unnotified=True, waveforms=False)])
    return 1 if failed else 0


def cmd_list(args, cfg) -> int:
    with Database(cfg.database_path) as db:
        rows = db.recordings()
    for r in rows:
        print(f"{r['id']:4}  {r['serial']:10}  {format_ms(r['start_ms'], False)} to {format_ms(r['end_ms'], False)}  "
              f"every {format_duration(r['interval_ms'])}")  # fmt: skip
    if not rows:
        print("The database is empty.")
    return 0


def cmd_events(args, cfg) -> int:
    with Database(cfg.database_path) as db:
        span = report.month_range(*args.month) if args.month else (None, None)
        logger = _logger_id(db, args.logger) if args.logger else None
        events = [e for e in db.events(logger, *span, waveforms=False) if not args.kind or e.kind in args.kind]
    if args.json:
        print(json.dumps([
            {"kind": e.kind, "start": str(datetime.fromisoformat("1970-01-01") + _ms(e.start_ms)),
             "duration_ms": e.duration_ms, "volts": e.value} for e in events], indent=1))  # fmt: skip
        return 0
    for e in events:
        volts = "" if e.value is None else f"{e.value:8.1f} V"
        duration = "" if e.duration_ms is None else format_duration(e.duration_ms)
        print(f"{format_ms(e.start_ms)}  {e.label:18}{duration:>18}{volts:>12}")
    if not events:
        print("No events.")
    return 0


def _ms(value: int):
    from datetime import timedelta

    return timedelta(milliseconds=value)


def cmd_export(args, cfg) -> int:
    with Database(cfg.database_path) as db:
        files.write(db.load(args.id), args.output)
    print(f"Saved {args.output}")
    return 0


def cmd_report(args, cfg) -> int:
    year, month = args.month or previous_month(datetime.now())
    with Database(cfg.database_path) as db:
        made = report.monthly(db, _logger_id(db, args.logger), year, month, cfg.limits)
        path = report.save(made, args.output or cfg.report_path / f"{year}-{month:02d}.pdf")
        for finding in made.analysis.findings:
            print(f"- {finding}")
        print(f"Saved {path}")
        if args.email:
            db.queue_mail(made.title, "\n".join(made.analysis.findings) + "\n", Path(path).name, path.read_bytes())
            sent = alerts.flush(db, cfg, print)
            print("Emailed." if sent else "Not emailed: it is queued until email is set up and working.")
    return 0


def _print_status(s: usb.Status) -> None:
    print(s.banner)
    print(f"Records every {format_duration(s.interval_s * 1000)}")
    print(f"Dip below {s.dip_v} V, swell above {s.swell_v} V, transients "
          + ("off" if s.transient_v is None else f"over {s.transient_v:g} V"))  # fmt: skip
    print(
        f"Memory {s.memory_used * 100:.0f}% used, {'overwrites the oldest data' if s.circular else 'stops when full'}"
    )


def cmd_logger(args, cfg) -> int:
    port = args.port or cfg.monitor.port
    if args.action == "ports":
        print("\n".join(usb.find_ports()) or "No logger found.")
    elif args.action == "status":
        with usb.connect(port) as link:
            _print_status(usb.read_status(link))
    elif args.action == "download":
        cfg.monitor.port = port
        if args.output:
            rec, _, warnings = monitor.fetch(cfg, _progress)
            files.write(rec, args.output)
            print(*_summary(rec), f"Saved {args.output}", sep="\n")
        else:
            with Database(cfg.database_path) as db:
                got, _, warnings = monitor.download(db, cfg, _progress)
            if got:
                print(f"{got.new_samples} new readings, {got.new_events} new events")
        for w in warnings:
            print(f"Note: {w}")
    elif args.action == "calibration":
        cfg.monitor.port = port
        with Database(cfg.database_path) as db:
            if not args.history:
                print("This downloads the logger's data, then listens while you switch the logger's mains off and on.")
                print("The logger records that as a loss of power. Its calibration is only read, never changed.")
                _, warnings = monitor.read_calibration(db, cfg, _progress)
                for w in warnings:
                    print(f"Note: {w}")
            found = db.calibrations()
        for row in found if args.history else found[:1]:
            print(f"{row['serial']}, read {datetime.fromtimestamp(row['read_at']):%d/%m/%Y %H:%M}")
            print(*(f"  {line}" for line in row["text"].splitlines()), sep="\n")
        if not found:
            print("No calibration factors have been read yet.")
    elif args.action == "erase":
        print("This deletes everything in the logger's memory and cannot be undone.")
        if not args.yes and input("Type ERASE to go on: ") != "ERASE":
            print("Nothing was erased.")
            return 1
        with usb.connect(port) as link:
            usb.erase(link)
        print("The logger's memory is empty and it is recording again.")
    elif args.action == "thresholds":
        with usb.connect(port) as link:
            now = usb.read_status(link)
            transient = now.transient_v if args.transient is None else (args.transient or None)
            dip = now.dip_v if args.dip is None else args.dip
            swell = now.swell_v if args.swell is None else args.swell
            _print_status(usb.set_thresholds(link, dip, swell, transient))
    return 0


def _file_log() -> logging.Logger:
    folder = config.data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("mainslogger.monitor")
    log.setLevel(logging.INFO)
    handlers = [logging.handlers.RotatingFileHandler(folder / "monitor.log", maxBytes=1_000_000, backupCount=2,
                                                     encoding="utf-8")]  # fmt: skip
    if sys.stderr:  # absent when started without a console on Windows
        handlers.append(logging.StreamHandler())
    for h in handlers:
        h.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        log.addHandler(h)
    return log


def cmd_monitor(args, cfg) -> int:
    log = _file_log()
    stop = threading.Event()
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())
    with monitor.SingleInstance(), Database(cfg.database_path) as db:
        m = monitor.Monitor(db, cfg, log.info)
        if args.once:
            m.step()
            alerts.flush(db, cfg, log.info)
            return 0
        log.info("Monitoring started. The logger is read every %d hours.", cfg.monitor.download_every_hours)
        m.run(stop)
        log.info("Monitoring stopped.")
    return 0


def cmd_service(args, cfg) -> int:
    print(service.install() if args.action == "install" else service.remove())
    return 0


def cmd_config(args, cfg) -> int:
    path = args.config or config.default_path()
    if args.action == "path":
        print(path)
    elif args.action == "show":
        shown = asdict(cfg)
        shown["email"]["password"] = "(set)" if cfg.email.password else ""
        import tomli_w

        print(tomli_w.dumps(shown), end="")
    else:
        if not args.name or args.value is None:
            raise ValueError(
                "Give a setting and a value, such as: mains-logger config set email.host smtp.example.com"
            )
        config.assign(cfg, args.name, args.value)
        print(f"Saved {cfg.save(path)}")
    return 0


def cmd_email(args, cfg) -> int:
    if args.action == "password":
        import keyring

        keyring.set_password(config.APP, cfg.email.username, getpass.getpass("Password: "))
        print("Saved in the system keyring.")
    else:
        alerts.send(cfg.email, "Test message", "Email from your mains logger software is working.\n")
        print(f"Sent to {', '.join(cfg.email.recipients)}.")
        if not cfg.email.enabled:
            print("Alerts are still off. Turn them on with: mains-logger config set email.enabled true")
    return 0


def cmd_gui(args, cfg) -> int:
    from .gui.app import main as gui_main

    return gui_main([])


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        "mains-logger",
        description="Software for the Fluke VR1710 mains voltage logger.",
        epilog=f"{INDEPENDENT} {NO_WARRANTY}",
    )
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--config", type=Path, help="use this settings file")
    sub = p.add_subparsers(dest="command", required=True, metavar="command")

    def add(name, func, text):
        c = sub.add_parser(name, help=text, description=text)
        c.set_defaults(func=func)
        return c

    c = add("import", cmd_import, "add .fpq or .xml files to the database")
    c.add_argument("files", nargs="+", type=Path)
    c.add_argument("--logger", help="store under this logger name")
    c.add_argument("--alert", action="store_true", help="email about recent events in these files")
    c = add("info", cmd_info, "describe recording files")
    c.add_argument("files", nargs="+", type=Path)
    c = add("convert", cmd_convert, "convert between .fpq, .xml, .xml.gz and .csv")
    c.add_argument("input", type=Path)
    c.add_argument("output", type=Path)
    add("list", cmd_list, "list the recordings in the database")
    c = add("export", cmd_export, "save a recording from the database to a file")
    c.add_argument("id", type=int, help="number shown by the list command")
    c.add_argument("output", type=Path)
    c = add("events", cmd_events, "list events")
    c.add_argument("--month", type=_month, metavar="YYYY-MM")
    c.add_argument("--logger")
    c.add_argument("--kind", action="append", choices=EVENT_KINDS)
    c.add_argument("--json", action="store_true")
    c = add("report", cmd_report, "make the monthly report")
    c.add_argument("--month", type=_month, metavar="YYYY-MM", help="default: last month")
    c.add_argument("--logger")
    c.add_argument("--output", "-o", type=Path, help=".pdf or .html")
    c.add_argument("--email", action="store_true", help="also email it")
    c = add("device", cmd_logger, "talk to the logger (this pauses its recording briefly)")
    c.add_argument("action", choices=("ports", "status", "download", "thresholds", "calibration", "erase"))
    c.add_argument("--port")
    c.add_argument("--output", "-o", type=Path, help="download to this file instead of the database")
    c.add_argument("--dip", type=int, metavar="V")
    c.add_argument("--swell", type=int, metavar="V")
    c.add_argument("--transient", type=float, metavar="V", help="2 to 20, or 0 for off")
    c.add_argument("--history", action="store_true", help="show the calibration factors already read")
    c.add_argument("--yes", action="store_true", help="erase without asking")
    c = add("monitor", cmd_monitor, "run automatic downloads, alerts and reports until stopped")
    c.add_argument("--once", action="store_true", help="do one round and exit")
    c = add("service", cmd_service, "start the monitor automatically")
    c.add_argument("action", choices=("install", "remove"))
    c = add("config", cmd_config, "show or change settings")
    c.add_argument("action", choices=("show", "path", "set"))
    c.add_argument("name", nargs="?")
    c.add_argument("value", nargs="?")
    c = add("email", cmd_email, "set the email password, or send a test")
    c.add_argument("action", choices=("test", "password"))
    add("gui", cmd_gui, "open the desktop app")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.func(args, config.load(args.config))
    except KeyboardInterrupt:
        return 130
    except (ValueError, KeyError, OSError, RuntimeError, usb.LoggerError) as error:
        message = error.args[0] if isinstance(error, KeyError) and error.args else error
        print(f"Error: {message}", file=sys.stderr)
        return 1
