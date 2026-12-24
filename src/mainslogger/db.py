"""SQLite storage for every recording from every logger."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .merge import new_events, new_rows
from .model import EVENT_KINDS, TREND_COLUMNS, Event, Recording, Table

SCHEMA_VERSION = 2
UNNAMED = "VR1710"
"""Where recordings go when the logger does not report a serial number, which older firmware does not."""
_COLS = ", ".join(TREND_COLUMNS)

_SCHEMA = f"""
CREATE TABLE loggers (
    id INTEGER PRIMARY KEY,
    serial TEXT NOT NULL UNIQUE,
    model TEXT NOT NULL,
    firmware TEXT NOT NULL DEFAULT '',
    site TEXT NOT NULL DEFAULT ''
);
CREATE TABLE recordings (
    id INTEGER PRIMARY KEY,
    logger_id INTEGER NOT NULL REFERENCES loggers(id) ON DELETE CASCADE,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    interval_ms INTEGER NOT NULL,
    nominal_v REAL NOT NULL,
    nominal_hz REAL NOT NULL,
    dip_v REAL, swell_v REAL, transient_v REAL,
    site TEXT NOT NULL DEFAULT '', client TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    imported_at INTEGER NOT NULL
);
CREATE TABLE samples (
    logger_id INTEGER NOT NULL REFERENCES loggers(id) ON DELETE CASCADE,
    t INTEGER NOT NULL,
    {", ".join(c + " REAL" for c in TREND_COLUMNS)},
    PRIMARY KEY (logger_id, t)
) WITHOUT ROWID;
CREATE TABLE quality (
    logger_id INTEGER NOT NULL REFERENCES loggers(id) ON DELETE CASCADE,
    t INTEGER NOT NULL,
    name TEXT NOT NULL,
    value REAL NOT NULL,
    PRIMARY KEY (logger_id, t, name)
) WITHOUT ROWID;
CREATE TABLE events (
    id INTEGER PRIMARY KEY,
    logger_id INTEGER NOT NULL REFERENCES loggers(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    channel TEXT NOT NULL,
    start_ms INTEGER NOT NULL,
    duration_ms INTEGER,
    value REAL,
    waveform BLOB,
    waveform_step_us REAL,
    notified INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX events_by_time ON events (logger_id, start_ms);
CREATE TABLE outbox (
    id INTEGER PRIMARY KEY,
    created_at INTEGER NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    attachment_name TEXT,
    attachment BLOB,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    sent_at INTEGER
);
CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
_CALIBRATIONS = """CREATE TABLE calibrations (
    id INTEGER PRIMARY KEY,
    logger_id INTEGER NOT NULL REFERENCES loggers(id) ON DELETE CASCADE,
    read_at INTEGER NOT NULL,
    text TEXT NOT NULL
)"""


@dataclass
class ImportResult:
    logger_id: int
    recording_id: int
    new_samples: int
    new_events: int


@dataclass
class StoredEvent(Event):
    id: int = 0
    notified: bool = False


def _none(value: float) -> float | None:
    return None if value != value else float(value)


class Database:
    """One connection. Open one per thread; SQLite's own locking makes that safe."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys = ON")
        self.con.execute("PRAGMA journal_mode = WAL")
        self.con.execute("PRAGMA synchronous = FULL")
        with self.transaction():
            version = self.con.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError(f"{self.path} was made by a newer version of this software")
            if version == 0:
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        self.con.execute(statement)
            if version < 2:
                self.con.execute(_CALIBRATIONS)
                self.con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def close(self) -> None:
        self.con.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.con.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.con.execute("ROLLBACK")
            raise
        self.con.execute("COMMIT")

    # --- calibration ---------------------------------------------------------------------------------

    def store_calibration(self, logger: str, text: str) -> None:
        """Keep what the logger printed exactly as it came, because its meaning is not known yet."""
        serial = logger or UNNAMED
        with self.transaction():
            self.con.execute("INSERT OR IGNORE INTO loggers (serial, model) VALUES (?, 'VR1710')", (serial,))
            self.con.execute(
                "INSERT INTO calibrations (logger_id, read_at, text) SELECT id, ?, ? FROM loggers WHERE serial = ?",
                (int(time.time()), text, serial),
            )

    def calibrations(self) -> list[sqlite3.Row]:
        """Every one read, newest first."""
        return self.con.execute(
            "SELECT serial, read_at, text FROM calibrations JOIN loggers ON loggers.id = logger_id "
            "ORDER BY read_at DESC, calibrations.id DESC"
        ).fetchall()

    # --- writing -------------------------------------------------------------------------------------

    def store(self, rec: Recording, source: str = "", logger: str = "") -> ImportResult:
        """Add a recording.

        Storing the same data twice is harmless, and so is a later download that contains it again. The
        logger has no clock of its own, so the same reading can come back a few seconds earlier or later
        each time; readings are matched with that in mind (see merge.py).
        """
        rec.validate()
        serial = logger or rec.serial or UNNAMED
        with self.transaction():
            self.con.execute(
                """INSERT INTO loggers (serial, model, firmware, site) VALUES (?,?,?,?)
                   ON CONFLICT (serial) DO UPDATE SET model = excluded.model,
                     firmware = CASE WHEN excluded.firmware = '' THEN firmware ELSE excluded.firmware END""",
                (serial, rec.model, rec.firmware, rec.site),
            )
            logger_id = self.con.execute("SELECT id FROM loggers WHERE serial = ?", (serial,)).fetchone()[0]
            recording_id = self._store_recording(logger_id, rec, source)

            margin = max(3_600_000, 2 * rec.interval_ms)
            around = (logger_id, rec.start_ms - margin, rec.end_ms + margin)
            stored = np.array(
                self.con.execute("SELECT t FROM samples WHERE logger_id = ? AND t BETWEEN ? AND ? ORDER BY t", around)
                .fetchall(), np.int64).reshape(-1)  # fmt: skip
            keep = new_rows(stored, rec.trend.t, rec.interval_ms)
            columns = [rec.trend.get(c)[keep].tolist() for c in TREND_COLUMNS]
            self.con.executemany(
                f"INSERT OR IGNORE INTO samples (logger_id, t, {_COLS}) VALUES (?,?,{','.join('?' * 9)})",
                (
                    (logger_id, t, *(None if v != v else v for v in row))
                    for t, *row in zip(rec.trend.t[keep].tolist(), *columns, strict=True)
                ),
            )

            stored = np.array(
                self.con.execute(
                    "SELECT DISTINCT t FROM quality WHERE logger_id = ? AND t BETWEEN ? AND ? ORDER BY t", around)
                .fetchall(), np.int64).reshape(-1)  # fmt: skip
            keep_quality = new_rows(stored, rec.quality.t, 600_000)
            for name, values in rec.quality.cols.items():
                self.con.executemany(
                    "INSERT OR IGNORE INTO quality (logger_id, t, name, value) VALUES (?,?,?,?)",
                    (
                        (logger_id, t, name, v)
                        for t, v in zip(
                            rec.quality.t[keep_quality].tolist(), values[keep_quality].tolist(), strict=True
                        )
                        if v == v
                    ),
                )

            known = self.events(around[0], around[1], around[2], waveforms=False)
            added = new_events(known, rec.events, rec.interval_ms)
            for e in added:
                if e.kind not in EVENT_KINDS:
                    raise ValueError(f"unknown event kind {e.kind!r}")
                wave = None if e.waveform is None else np.asarray(e.waveform, "<f4").tobytes()
                self.con.execute(
                    """INSERT INTO events (logger_id, kind, channel, start_ms, duration_ms, value,
                         waveform, waveform_step_us) VALUES (?,?,?,?,?,?,?,?)""",
                    (logger_id, e.kind, e.channel, e.start_ms, e.duration_ms,
                     None if e.value is None else _none(e.value), wave, e.waveform_step_us),
                )  # fmt: skip
            return ImportResult(logger_id, recording_id, int(keep.sum()), len(added))

    def _store_recording(self, logger_id: int, rec: Recording, source: str) -> int:
        """One row per continuous stretch: repeated downloads of a running logger extend it."""
        overlapping = self.con.execute(
            """SELECT id, start_ms, end_ms FROM recordings WHERE logger_id = ? AND interval_ms = ?
                 AND start_ms <= ? AND end_ms >= ? ORDER BY start_ms""",
            (logger_id, rec.interval_ms, rec.end_ms, rec.start_ms),
        ).fetchall()
        if overlapping:
            first = overlapping[0]["id"]
            self.con.execute(
                "UPDATE recordings SET start_ms = ?, end_ms = ?, source = ?, imported_at = ? WHERE id = ?",
                (min(rec.start_ms, overlapping[0]["start_ms"]), max(rec.end_ms, *(r["end_ms"] for r in overlapping), 0),
                 source, int(time.time()), first),
            )  # fmt: skip
            self.con.executemany("DELETE FROM recordings WHERE id = ?", [(r["id"],) for r in overlapping[1:]])
            return first
        return self.con.execute(
            """INSERT INTO recordings (logger_id, start_ms, end_ms, interval_ms, nominal_v, nominal_hz,
                 dip_v, swell_v, transient_v, site, client, notes, source, imported_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (logger_id, rec.start_ms, rec.end_ms, rec.interval_ms, rec.nominal_v, rec.nominal_hz, rec.dip_v,
             rec.swell_v, rec.transient_v, rec.site, rec.client, rec.notes, source, int(time.time())),
        ).lastrowid  # fmt: skip

    def mark_notified(self, event_ids: list[int]) -> None:
        self.con.executemany("UPDATE events SET notified = 1 WHERE id = ?", [(i,) for i in event_ids])

    # --- reading -------------------------------------------------------------------------------------

    def loggers(self) -> list[sqlite3.Row]:
        return self.con.execute(
            """SELECT l.*, (SELECT min(start_ms) FROM recordings r WHERE r.logger_id = l.id) AS first_ms,
                      (SELECT max(end_ms) FROM recordings r WHERE r.logger_id = l.id) AS last_ms
               FROM loggers l ORDER BY last_ms DESC"""
        ).fetchall()

    def recordings(self, logger_id: int | None = None) -> list[sqlite3.Row]:
        return self.con.execute(
            """SELECT r.*, l.serial, l.model, l.firmware FROM recordings r JOIN loggers l ON l.id = r.logger_id
               WHERE ?1 IS NULL OR r.logger_id = ?1 ORDER BY r.start_ms""",
            (logger_id,),
        ).fetchall()

    def trend(self, logger_id: int, start_ms: int, end_ms: int) -> Table:
        rows = self.con.execute(
            f"SELECT t, {_COLS} FROM samples WHERE logger_id = ? AND t >= ? AND t < ? ORDER BY t",
            (logger_id, start_ms, end_ms),
        ).fetchall()
        if not rows:
            return Table(cols={c: [] for c in TREND_COLUMNS})
        data = np.array([tuple(r) for r in rows], dtype=np.float64)  # NULL becomes NaN
        return Table(data[:, 0].astype(np.int64), {c: data[:, i + 1] for i, c in enumerate(TREND_COLUMNS)})

    def quality(self, logger_id: int, start_ms: int, end_ms: int) -> Table:
        rows = self.con.execute(
            "SELECT t, name, value FROM quality WHERE logger_id = ? AND t >= ? AND t < ? ORDER BY t",
            (logger_id, start_ms, end_ms),
        ).fetchall()
        t = np.unique(np.array([r[0] for r in rows], np.int64))
        cols: dict[str, np.ndarray] = {}
        for when, name, value in rows:
            if name not in cols:
                cols[name] = np.full(len(t), np.nan, np.float32)
            cols[name][np.searchsorted(t, when)] = value
        return Table(t, cols)

    def events(
        self,
        logger_id: int | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        unnotified: bool = False,
        waveforms: bool = True,
    ) -> list[StoredEvent]:
        """Events that overlap the range, oldest first."""
        wave = "waveform" if waveforms else "NULL AS waveform"
        rows = self.con.execute(
            f"""SELECT id, kind, channel, start_ms, duration_ms, value, {wave}, waveform_step_us, notified
                FROM events WHERE (?1 IS NULL OR logger_id = ?1)
                  AND (?2 IS NULL OR start_ms + coalesce(duration_ms, 0) >= ?2)
                  AND (?3 IS NULL OR start_ms < ?3) AND (?4 = 0 OR notified = 0) ORDER BY start_ms, id""",
            (logger_id, start_ms, end_ms, int(unnotified)),
        ).fetchall()
        return [
            StoredEvent(
                kind=r["kind"], channel=r["channel"], start_ms=r["start_ms"], duration_ms=r["duration_ms"],
                value=r["value"], waveform_step_us=r["waveform_step_us"], id=r["id"], notified=bool(r["notified"]),
                waveform=None if r["waveform"] is None else np.frombuffer(r["waveform"], "<f4").copy(),
            )
            for r in rows
        ]  # fmt: skip

    def load(self, recording_id: int) -> Recording:
        """Rebuild a recording, for example to export it."""
        r = next((r for r in self.recordings() if r["id"] == recording_id), None)
        if r is None:
            raise KeyError(f"no recording {recording_id}")
        span = (r["logger_id"], r["start_ms"], r["end_ms"] + 1)
        return Recording(
            serial=r["serial"], model=r["model"], firmware=r["firmware"], start_ms=r["start_ms"],
            end_ms=r["end_ms"], interval_ms=r["interval_ms"], nominal_v=r["nominal_v"],
            nominal_hz=r["nominal_hz"], dip_v=r["dip_v"], swell_v=r["swell_v"], transient_v=r["transient_v"],
            site=r["site"], client=r["client"], notes=r["notes"], trend=self.trend(*span),
            quality=self.quality(*span),
            events=[Event(e.kind, e.start_ms, e.duration_ms, e.value, e.channel, e.waveform, e.waveform_step_us)
                    for e in self.events(*span)],
        )  # fmt: skip

    # --- state and outgoing mail ---------------------------------------------------------------------

    def get_state(self, key: str, default: str = "") -> str:
        row = self.con.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_state(self, key: str, value: str) -> None:
        self.con.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (key, value))

    def queue_mail(self, subject: str, body: str, name: str | None = None, data: bytes | None = None) -> None:
        self.con.execute(
            "INSERT INTO outbox (created_at, subject, body, attachment_name, attachment) VALUES (?,?,?,?,?)",
            (int(time.time()), subject, body, name, data),
        )

    def pending_mail(self) -> list[sqlite3.Row]:
        return self.con.execute("SELECT * FROM outbox WHERE sent_at IS NULL ORDER BY id").fetchall()

    def mail_result(self, mail_id: int, error: str | None) -> None:
        self.con.execute(
            """UPDATE outbox SET attempts = attempts + 1, last_error = ?1,
                 sent_at = CASE WHEN ?1 IS NULL THEN ?2 END,
                 attachment = CASE WHEN ?1 IS NULL THEN NULL ELSE attachment END WHERE id = ?3""",
            (error, int(time.time()), mail_id),
        )
