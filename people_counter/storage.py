"""SQLite storage. Only anonymous data: track ids, timestamps, age estimates, camera location.

Writes go through a single writer thread (queue); reads open their own connections (WAL mode).
"""

from __future__ import annotations

import logging
import math
import queue
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY,
  started_at TEXT NOT NULL,
  ended_at TEXT,
  source_kind TEXT NOT NULL,
  lat REAL, lon REAL
);
CREATE TABLE IF NOT EXISTS locations(
  id INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES sessions(id),
  ts TEXT NOT NULL,
  lat REAL NOT NULL, lon REAL NOT NULL,
  accuracy_m REAL,
  provider TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS track_events(
  id INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES sessions(id),
  track_id INTEGER NOT NULL,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  direction TEXT CHECK(direction IN ('in','out')),
  age REAL,
  age_confidence REAL,
  age_group TEXT,
  n_age_samples INTEGER NOT NULL DEFAULT 0,
  confirmed INTEGER NOT NULL DEFAULT 0,
  location_id INTEGER REFERENCES locations(id),
  updated_at TEXT NOT NULL,
  gender TEXT CHECK(gender IN ('M','F')),
  male_prob REAL,
  UNIQUE(session_id, track_id)
);
CREATE INDEX IF NOT EXISTS ix_events_first_seen ON track_events(first_seen);
CREATE INDEX IF NOT EXISTS ix_events_updated ON track_events(updated_at);
CREATE TABLE IF NOT EXISTS crossings(
  id INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES sessions(id),
  track_id INTEGER NOT NULL,
  ts TEXT NOT NULL,
  direction TEXT NOT NULL CHECK(direction IN ('in','out')),
  location_id INTEGER REFERENCES locations(id)
);
CREATE INDEX IF NOT EXISTS ix_crossings_ts ON crossings(ts);
CREATE TABLE IF NOT EXISTS hourly_stats(
  session_id INTEGER NOT NULL,
  hour TEXT NOT NULL,
  unique_people INTEGER NOT NULL,
  ins INTEGER NOT NULL,
  outs INTEGER NOT NULL,
  age_confirmed INTEGER NOT NULL,
  mean_age REAL,
  male INTEGER NOT NULL DEFAULT 0,
  female INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(session_id, hour)
);
CREATE TABLE IF NOT EXISTS hourly_age_groups(
  session_id INTEGER NOT NULL,
  hour TEXT NOT NULL,
  age_group TEXT NOT NULL,
  count INTEGER NOT NULL,
  PRIMARY KEY(session_id, hour, age_group)
);
"""

# Columns added after the first release: (table, column, declaration) for ALTER TABLE on old DBs.
MIGRATIONS = [
    ("track_events", "gender", "TEXT CHECK(gender IN ('M','F'))"),
    ("track_events", "male_prob", "REAL"),
    ("hourly_stats", "male", "INTEGER NOT NULL DEFAULT 0"),
    ("hourly_stats", "female", "INTEGER NOT NULL DEFAULT 0"),
]


def migrate(conn: sqlite3.Connection) -> None:
    for table, col, decl in MIGRATIONS:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            log.info("БД: добавлен столбец %s.%s", table, col)


def iso(ts: float) -> str:
    d = datetime.fromtimestamp(ts, UTC)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def hour_of(ts_iso: str) -> str:
    return ts_iso[:13] + ":00:00Z"


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


@dataclass
class TrackRecord:
    track_id: int
    first_seen: float
    last_seen: float
    direction: str | None
    age: float | None
    age_confidence: float | None
    age_group: str | None
    n_age_samples: int
    confirmed: bool
    location_id: int | None
    gender: str | None = None
    male_prob: float | None = None


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


class Storage:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect(db_path)) as conn, conn:
            conn.executescript(SCHEMA)
            migrate(conn)
            # Sessions left open by a crash / power loss: close them at their last known activity.
            n = conn.execute(
                """UPDATE sessions SET ended_at = COALESCE(
                     (SELECT MAX(last_seen) FROM track_events WHERE session_id = sessions.id), started_at)
                   WHERE ended_at IS NULL"""
            ).rowcount
            if n:
                log.warning("Закрыто незавершённых сессий после сбоя: %d", n)
        self._q: queue.Queue[Callable[[sqlite3.Connection], None] | None] = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="storage-writer", daemon=True)
        self._thread.start()
        self.session_id: int | None = None

    # ---------- writer thread ----------
    def _run(self) -> None:
        conn = connect(self.db_path)
        try:
            while True:
                op = self._q.get()
                if op is None:
                    break
                try:
                    with conn:  # one transaction per op
                        op(conn)
                except Exception:
                    log.exception("Ошибка записи в БД")
        finally:
            conn.close()

    def _submit(self, op: Callable[[sqlite3.Connection], None]) -> None:
        self._q.put(op)

    def _call(self, fn: Callable[[sqlite3.Connection], object], timeout: float = 10.0) -> object:
        """Run on the writer thread and wait for the result."""
        box: dict[str, object] = {}
        done = threading.Event()

        def op(conn: sqlite3.Connection) -> None:
            try:
                box["v"] = fn(conn)
            finally:
                done.set()

        self._submit(op)
        if not done.wait(timeout):
            raise TimeoutError("SQLite writer timeout")
        return box.get("v")

    # ---------- writes ----------
    def start_session(self, source_kind: str, ts: float) -> int:
        sid = self._call(
            lambda c: (
                c.execute(
                    "INSERT INTO sessions(started_at, source_kind) VALUES (?, ?)", (iso(ts), source_kind)
                ).lastrowid
            )
        )
        self.session_id = int(sid)  # type: ignore[arg-type]
        log.info("Сессия #%d начата (%s)", self.session_id, source_kind)
        return self.session_id

    def end_session(self, ts: float) -> None:
        sid = self.session_id
        if sid is None:
            return
        self._call(lambda c: c.execute("UPDATE sessions SET ended_at=? WHERE id=?", (iso(ts), sid)))

    def add_location(self, ts: float, lat: float, lon: float, accuracy_m: float | None, provider: str) -> int:
        sid = self.session_id

        def op(c: sqlite3.Connection) -> int:
            lid = c.execute(
                "INSERT INTO locations(session_id, ts, lat, lon, accuracy_m, provider) VALUES (?,?,?,?,?,?)",
                (sid, iso(ts), lat, lon, accuracy_m, provider),
            ).lastrowid
            c.execute("UPDATE sessions SET lat=?, lon=? WHERE id=? AND lat IS NULL", (lat, lon, sid))
            return int(lid)  # type: ignore[arg-type]

        return int(self._call(op))  # type: ignore[arg-type]

    def add_crossing(self, track_id: int, ts: float, direction: str, location_id: int | None) -> None:
        sid = self.session_id

        def op(c: sqlite3.Connection) -> None:
            c.execute(
                "INSERT INTO crossings(session_id, track_id, ts, direction, location_id) VALUES (?,?,?,?,?)",
                (sid, track_id, iso(ts), direction, location_id),
            )
            self._refresh_hours(c, sid, {hour_of(iso(ts))})

        self._submit(op)

    def upsert_tracks(self, records: list[TrackRecord], now: float) -> None:
        if not records:
            return
        sid = self.session_id
        rows = [
            (
                sid, r.track_id, iso(r.first_seen), iso(r.last_seen), r.direction, r.age, r.age_confidence,
                r.age_group, r.n_age_samples, int(r.confirmed), r.location_id, iso(now), r.gender, r.male_prob,
            )
            for r in records
        ]  # fmt: skip

        def op(c: sqlite3.Connection) -> None:
            c.executemany(
                """INSERT INTO track_events(session_id, track_id, first_seen, last_seen, direction, age,
                     age_confidence, age_group, n_age_samples, confirmed, location_id, updated_at,
                     gender, male_prob)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(session_id, track_id) DO UPDATE SET
                     last_seen=excluded.last_seen, direction=COALESCE(excluded.direction, direction),
                     age=excluded.age, age_confidence=excluded.age_confidence, age_group=excluded.age_group,
                     n_age_samples=excluded.n_age_samples, confirmed=excluded.confirmed,
                     gender=excluded.gender, male_prob=excluded.male_prob,
                     location_id=COALESCE(location_id, excluded.location_id), updated_at=excluded.updated_at""",
                rows,
            )
            self._refresh_hours(c, sid, {hour_of(row[2]) for row in rows})

        self._submit(op)

    @staticmethod
    def _refresh_hours(c: sqlite3.Connection, sid: int | None, hours: set[str]) -> None:
        for hour in hours:
            hp = hour[:13]
            p = {"s": sid, "h": hour, "hp": hp}
            c.execute(
                """INSERT OR REPLACE INTO hourly_stats
                     (session_id, hour, unique_people, ins, outs, age_confirmed, mean_age, male, female)
                   SELECT :s, :h,
                     (SELECT COUNT(*) FROM track_events
                       WHERE session_id=:s AND substr(first_seen,1,13)=:hp),
                     (SELECT COUNT(*) FROM crossings
                       WHERE session_id=:s AND substr(ts,1,13)=:hp AND direction='in'),
                     (SELECT COUNT(*) FROM crossings
                       WHERE session_id=:s AND substr(ts,1,13)=:hp AND direction='out'),
                     (SELECT COUNT(*) FROM track_events
                       WHERE session_id=:s AND substr(first_seen,1,13)=:hp AND confirmed=1),
                     (SELECT AVG(age) FROM track_events
                       WHERE session_id=:s AND substr(first_seen,1,13)=:hp AND confirmed=1),
                     (SELECT COUNT(*) FROM track_events
                       WHERE session_id=:s AND substr(first_seen,1,13)=:hp AND gender='M'),
                     (SELECT COUNT(*) FROM track_events
                       WHERE session_id=:s AND substr(first_seen,1,13)=:hp AND gender='F')""",
                p,
            )
            c.execute("DELETE FROM hourly_age_groups WHERE session_id=:s AND hour=:h", p)
            c.execute(
                """INSERT INTO hourly_age_groups(session_id, hour, age_group, count)
                   SELECT :s, :h, age_group, COUNT(*) FROM track_events
                   WHERE session_id=:s AND substr(first_seen,1,13)=:hp AND confirmed=1 AND age_group IS NOT NULL
                   GROUP BY age_group""",
                p,
            )

    def flush(self, timeout: float = 10.0) -> None:
        self._call(lambda c: None, timeout)

    def close(self) -> None:
        self._q.put(None)
        self._thread.join(timeout=10)

    # ---------- reads (own connection, safe from any thread) ----------
    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        conn = connect(self.db_path)
        try:
            yield conn
        finally:
            conn.close()

    def location_ids_near(self, lat: float, lon: float, radius_m: float) -> list[int]:
        with self._read() as c:
            rows = c.execute("SELECT id, lat, lon FROM locations").fetchall()
        return [r["id"] for r in rows if haversine_m(lat, lon, r["lat"], r["lon"]) <= radius_m]

    def _filters(
        self, col: str, ts_from: str | None, ts_to: str | None, location_ids: list[int] | None
    ) -> tuple[str, list]:
        where, args = [], []
        if ts_from:
            where.append(f"{col} >= ?")
            args.append(ts_from)
        if ts_to:
            where.append(f"{col} <= ?")
            args.append(ts_to)
        if location_ids is not None:
            if not location_ids:
                where.append("0")
            else:
                where.append(f"location_id IN ({','.join('?' * len(location_ids))})")
                args.extend(location_ids)
        return (" WHERE " + " AND ".join(where)) if where else "", args

    def events(
        self,
        ts_from: str | None = None,
        ts_to: str | None = None,
        updated_since: str | None = None,
        location_ids: list[int] | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict]:
        where, args = self._filters("first_seen", ts_from, ts_to, location_ids)
        if updated_since:
            where += (" AND " if where else " WHERE ") + "updated_at > ?"
            args.append(updated_since)
        sql = f"""SELECT e.*, l.lat, l.lon FROM track_events e LEFT JOIN locations l ON l.id = e.location_id
                  {where} ORDER BY e.updated_at ASC, e.id ASC LIMIT ? OFFSET ?"""
        with self._read() as c:
            rows = c.execute(sql, [*args, limit, offset]).fetchall()
        return [dict(r) for r in rows]

    def totals(
        self, ts_from: str | None = None, ts_to: str | None = None, location_ids: list[int] | None = None
    ) -> dict:
        ew, ea = self._filters("first_seen", ts_from, ts_to, location_ids)
        cw, ca = self._filters("ts", ts_from, ts_to, location_ids)
        with self._read() as c:
            unique = c.execute(f"SELECT COUNT(*) FROM track_events{ew}", ea).fetchone()[0]
            conf_where = ew + (" AND " if ew else " WHERE ") + "confirmed=1"
            row = c.execute(f"SELECT COUNT(*), AVG(age) FROM track_events{conf_where}", ea).fetchone()
            groups = c.execute(
                f"SELECT age_group, COUNT(*) n FROM track_events{conf_where} GROUP BY age_group", ea
            ).fetchall()
            gw = ew + (" AND " if ew else " WHERE ") + "gender IS NOT NULL"
            genders = c.execute(f"SELECT gender, COUNT(*) n FROM track_events{gw} GROUP BY gender", ea).fetchall()
            dirs = c.execute(f"SELECT direction, COUNT(*) n FROM crossings{cw} GROUP BY direction", ca).fetchall()
            sessions = c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        d = {r["direction"]: r["n"] for r in dirs}
        return {
            "sessions": sessions,
            "unique_people": unique,
            "ins": d.get("in", 0),
            "outs": d.get("out", 0),
            "age_confirmed": row[0],
            "mean_age": round(row[1], 1) if row[1] is not None else None,
            "age_distribution": {r["age_group"]: r["n"] for r in groups},
            "gender_distribution": {"M": 0, "F": 0} | {r["gender"]: r["n"] for r in genders},
        }

    def hourly(self, ts_from: str | None = None, ts_to: str | None = None) -> list[dict]:
        where, args = self._filters("hour", ts_from, ts_to, None)
        with self._read() as c:
            hs = c.execute(
                f"""SELECT hour, SUM(unique_people) unique_people, SUM(ins) ins, SUM(outs) outs,
                      SUM(age_confirmed) age_confirmed,
                      SUM(mean_age * age_confirmed) / NULLIF(SUM(age_confirmed), 0) mean_age,
                      SUM(male) male, SUM(female) female
                    FROM hourly_stats{where} GROUP BY hour ORDER BY hour""",
                args,
            ).fetchall()
            gs = c.execute(
                f"SELECT hour, age_group, SUM(count) n FROM hourly_age_groups{where} GROUP BY hour, age_group", args
            ).fetchall()
        groups: dict[str, dict[str, int]] = {}
        for g in gs:
            groups.setdefault(g["hour"], {})[g["age_group"]] = g["n"]
        out = []
        for h in hs:
            item = dict(h)
            if item["mean_age"] is not None:
                item["mean_age"] = round(item["mean_age"], 1)
            item["age_distribution"] = groups.get(h["hour"], {})
            out.append(item)
        return out

    def locations(self) -> list[dict]:
        with self._read() as c:
            rows = c.execute(
                """SELECT l.id, l.session_id, l.ts, l.lat, l.lon, l.accuracy_m, l.provider,
                     (SELECT COUNT(*) FROM track_events e WHERE e.location_id = l.id) unique_people,
                     (SELECT COUNT(*) FROM crossings x WHERE x.location_id = l.id AND x.direction='in') ins,
                     (SELECT COUNT(*) FROM crossings x WHERE x.location_id = l.id AND x.direction='out') outs,
                     (SELECT AVG(age) FROM track_events e WHERE e.location_id = l.id AND e.confirmed=1) mean_age
                   FROM locations l ORDER BY l.ts"""
            ).fetchall()
        return [dict(r) for r in rows]
