"""Decides what is worth an email, and sends it.

Mail goes through a queue in the database. When the power fails the router usually fails too, so a message
that cannot be sent is kept and tried again until it can.
"""

from __future__ import annotations

import smtplib
import socket
import ssl
from collections.abc import Callable
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

import numpy as np

from .analysis import block_means
from .config import Config, Email
from .db import Database, StoredEvent
from .model import DIP, GAP, INTERRUPTION, SWELL, TRANSIENT, format_duration, format_ms, to_ms

LONG_GAP_MS = 600_000
MAX_LISTED = 20


def wanted(e: StoredEvent, config: Config) -> bool:
    a, limits = config.alerts, config.limits
    if e.kind == INTERRUPTION:
        return a.loss_of_power
    if e.kind == GAP:
        # Shorter ones are mostly this software reading the logger
        return a.loss_of_power and (e.duration_ms or 0) >= LONG_GAP_MS
    if e.kind == DIP:
        return a.dips and (e.value is None or e.value < limits.voltage_low)
    if e.kind == SWELL:
        return a.swells and (e.value is None or e.value > limits.voltage_high)
    return e.kind == TRANSIENT and a.transients


def _describe(e: StoredEvent) -> str:
    text = f"{format_ms(e.start_ms)}  {e.label}"
    if e.duration_ms is not None:
        text += f", {format_duration(e.duration_ms)}"
    if e.value is not None:
        text += f", {'peak' if e.kind == TRANSIENT else 'reached'} {e.value:.1f} V"
    return text


def queue_new_events(db: Database, config: Config, now: datetime | None = None) -> int:
    """Queue one email covering every new event worth reporting. Returns how many it lists."""
    fresh = db.events(unnotified=True, waveforms=False)
    if not fresh:
        return 0
    oldest = to_ms((now or datetime.now()) - timedelta(days=config.alerts.ignore_older_than_days))
    chosen = [e for e in fresh if e.end_ms >= oldest and wanted(e, config)]
    with db.transaction():
        if chosen:
            outages = [e for e in chosen if e.kind == INTERRUPTION]
            if outages:
                longest = format_duration(max(e.duration_ms or 0 for e in outages))
                subject = f"Power was lost ({longest})" if len(outages) == 1 else f"Power was lost {len(outages)} times"
            elif any(e.kind == GAP for e in chosen):
                subject = "The logger stopped measuring for a while"
            else:
                subject = f"{len(chosen)} supply event{'' if len(chosen) == 1 else 's'} recorded"
            lines = [_describe(e) for e in chosen[:MAX_LISTED]]
            if len(chosen) > MAX_LISTED:
                lines.append(f"... and {len(chosen) - MAX_LISTED} more")
            body = "The logger's latest download contains:\n\n" + "\n".join(lines) + "\n"
            if any(e.kind == GAP for e in chosen):
                body += "\nA gap means the logger was unplugged, or lost power without being able to time it.\n"
            db.queue_mail(subject, body)
        db.mark_notified([e.id for e in fresh])
    return len(chosen)


def queue_voltage_limits(db: Database, config: Config, logger_id: int, since_ms: int) -> bool:
    """Queue an email if ten-minute averages since the last check went outside the statutory limits."""
    if not config.alerts.voltage_limits:
        return False
    newest = max((r["end_ms"] for r in db.recordings(logger_id)), default=0)
    floor = to_ms(datetime.now() - timedelta(days=config.alerts.ignore_older_than_days))
    trend = db.trend(logger_id, max(since_ms, floor), newest + 1)
    blocks = block_means(trend.t, trend.get("l1n_avg"))
    limits = config.limits
    high, low = blocks > limits.voltage_high, blocks < limits.voltage_low
    # A block that contains an outage averages low; the outage has its own alert
    low &= blocks > limits.voltage_low * 0.8
    if not (high.any() or low.any()):
        return False
    parts = []
    if high.any():
        parts.append(f"above {limits.voltage_high:g} V for about {format_duration(int(high.sum()) * 600_000)}, "
                     f"reaching {np.max(blocks):.1f} V")  # fmt: skip
    if low.any():
        parts.append(f"below {limits.voltage_low:g} V for about {format_duration(int(low.sum()) * 600_000)}, "
                     f"falling to {np.min(blocks[low]):.1f} V")  # fmt: skip
    body = (
        f"Between {format_ms(int(trend.t[0]))} and {format_ms(int(trend.t[-1]))} the ten-minute average voltage was "
        + " and ".join(parts)
        + ".\n\nIf this keeps happening, your electricity network operator is responsible for putting it right.\n"
    )
    db.queue_mail("Mains voltage outside the legal limits", body)
    return True


def _connect(email: Email) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if email.security == "ssl":
        return smtplib.SMTP_SSL(email.host, email.port, timeout=30, context=context)
    server = smtplib.SMTP(email.host, email.port, timeout=30)
    if email.security == "starttls":
        server.starttls(context=context)
    return server


def send(email: Email, subject: str, body: str, name: str | None = None, data: bytes | None = None) -> None:
    if not (email.host and email.recipients and (email.sender or email.username)):
        raise ValueError("Email needs a server, a sender and at least one recipient.")
    message = EmailMessage()
    message["Subject"] = f"[Mains logger] {subject}"
    message["From"] = email.sender or email.username
    message["To"] = ", ".join(email.recipients)
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain="mains-logger.invalid")
    message.set_content(body)
    if data is not None:
        subtype = "pdf" if (name or "").endswith(".pdf") else "octet-stream"
        message.add_attachment(data, maintype="application", subtype=subtype, filename=name)
    server = _connect(email)
    try:
        if email.username:
            server.login(email.username, email.get_password())
        server.send_message(message)
    finally:
        try:
            server.quit()
        except (smtplib.SMTPException, OSError):
            server.close()


def flush(db: Database, config: Config, log: Callable[[str], None] = lambda text: None) -> int:
    """Send everything queued. Returns how many were sent; the rest stay queued."""
    if not config.email.enabled:
        return 0
    sent = 0
    for mail in db.pending_mail():
        body = mail["body"]
        delay = datetime.now() - datetime.fromtimestamp(mail["created_at"])
        if delay > timedelta(minutes=30):
            waited = format_duration(int(delay.total_seconds()) * 1000)
            body += f"\n(This message was written {waited} ago but could not be sent until now.)\n"
        try:
            send(config.email, mail["subject"], body, mail["attachment_name"], mail["attachment"])
        except (smtplib.SMTPException, OSError, socket.gaierror, ValueError) as error:
            db.mail_result(mail["id"], str(error))
            log(f"Email not sent, will try again: {error}")
            break
        db.mail_result(mail["id"], None)
        sent += 1
    return sent
