import sqlite3

import pytest

from people_counter.storage import Storage, TrackRecord, haversine_m, iso

T0 = 1_763_632_800.0  # 2025-11-20T10:00:00Z


def rec(tid, first, last, direction=None, age=None, confirmed=False, loc=None, group=None):
    return TrackRecord(tid, first, last, direction, age, 0.8 if age else None, group, 5 if age else 0, confirmed, loc)


@pytest.fixture
def storage(tmp_path):
    s = Storage(tmp_path / "db.sqlite")
    s.start_session("test", T0)
    yield s
    s.close()


def test_upsert_and_totals(storage):
    loc = storage.add_location(T0, 41.3111, 69.2797, 12.0, "mobile")
    storage.upsert_tracks([rec(1, T0, T0 + 5, loc=loc), rec(2, T0 + 10, T0 + 20, loc=loc)], T0 + 20)
    # later update of track 1 (age confirmed, direction) must not duplicate the row
    storage.upsert_tracks([rec(1, T0, T0 + 30, "in", 34.0, True, loc, "30-44")], T0 + 30)
    storage.add_crossing(1, T0 + 25, "in", loc)
    storage.flush()
    t = storage.totals()
    assert t["unique_people"] == 2
    assert t["ins"] == 1 and t["outs"] == 0
    assert t["age_confirmed"] == 1 and t["mean_age"] == 34.0
    assert t["age_distribution"] == {"30-44": 1}
    ev = storage.events()
    assert len(ev) == 2
    one = next(e for e in ev if e["track_id"] == 1)
    assert one["direction"] == "in" and one["lat"] == pytest.approx(41.3111)


def test_hourly_aggregates(storage):
    storage.upsert_tracks([rec(1, T0 + 60, T0 + 70, age=20.0, confirmed=True, group="18-29")], T0)
    storage.upsert_tracks([rec(2, T0 + 3700, T0 + 3710)], T0)
    storage.add_crossing(2, T0 + 3705, "out", None)
    storage.flush()
    hours = {h["hour"]: h for h in storage.hourly()}
    assert hours["2025-11-20T10:00:00Z"]["unique_people"] == 1
    assert hours["2025-11-20T10:00:00Z"]["age_distribution"] == {"18-29": 1}
    assert hours["2025-11-20T11:00:00Z"]["outs"] == 1


def test_event_filters(storage):
    storage.upsert_tracks([rec(1, T0, T0 + 1), rec(2, T0 + 7200, T0 + 7201)], T0 + 7201)
    storage.flush()
    assert [e["track_id"] for e in storage.events(ts_from=iso(T0 + 3600))] == [2]
    assert [e["track_id"] for e in storage.events(ts_to=iso(T0 + 3600))] == [1]
    since = storage.events()[0]["updated_at"]
    storage.upsert_tracks([rec(1, T0, T0 + 9000)], T0 + 9000)
    storage.flush()
    assert [e["track_id"] for e in storage.events(updated_since=since)] == [1]


def test_location_near_filter(storage):
    a = storage.add_location(T0, 41.3111, 69.2797, 10.0, "mobile")
    storage.add_location(T0, 39.6542, 66.9597, 10.0, "mobile")  # ~270 km away
    assert storage.location_ids_near(41.3112, 69.2798, 200) == [a]
    assert 260_000 < haversine_m(41.3111, 69.2797, 39.6542, 66.9597) < 280_000


def test_unfinished_session_closed_after_crash(tmp_path):
    db = tmp_path / "db.sqlite"
    s = Storage(db)
    s.start_session("test", T0)
    s.upsert_tracks([rec(1, T0, T0 + 42)], T0 + 42)
    s.flush()
    s.close()  # no end_session -> simulates power loss
    Storage(db).close()
    with sqlite3.connect(db) as c:
        ended = c.execute("SELECT ended_at FROM sessions").fetchone()[0]
    assert ended == iso(T0 + 42)


def test_no_images_or_identity_columns(storage):
    with sqlite3.connect(storage.db_path) as c:
        cols = {r[1] for t in ("track_events", "sessions", "locations", "crossings")
                for r in c.execute(f"PRAGMA table_info({t})")}  # fmt: skip
    # gender is an approximate per-track estimate (like age), not identity; images/embeddings never stored
    forbidden = {"image", "face", "embedding", "name", "photo"}
    assert not {c for c in cols if any(f in c for f in forbidden)}


def test_gender_totals_and_hourly(storage):
    def g(tid, gender, p):
        r = rec(tid, T0 + tid, T0 + tid + 5, age=30.0, confirmed=True, group="30-44")
        r.gender, r.male_prob = gender, p
        return r

    storage.upsert_tracks([g(1, "M", 0.9), g(2, "F", 0.1), g(3, "F", 0.2), g(4, None, 0.55)], T0 + 10)
    storage.flush()
    assert storage.totals()["gender_distribution"] == {"M": 1, "F": 2}
    h = storage.hourly()[0]
    assert (h["male"], h["female"]) == (1, 2)
    ev = {e["track_id"]: e for e in storage.events()}
    assert ev[4]["gender"] is None and ev[4]["male_prob"] == pytest.approx(0.55)


def test_old_database_is_migrated(tmp_path):
    db = tmp_path / "old.sqlite"
    with sqlite3.connect(db) as c:  # schema of the first release: no gender columns
        c.executescript(
            """CREATE TABLE track_events(id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, track_id INTEGER NOT NULL,
                 first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, direction TEXT, age REAL, age_confidence REAL,
                 age_group TEXT, n_age_samples INTEGER NOT NULL DEFAULT 0, confirmed INTEGER NOT NULL DEFAULT 0,
                 location_id INTEGER, updated_at TEXT NOT NULL, UNIQUE(session_id, track_id));
               CREATE TABLE hourly_stats(session_id INTEGER NOT NULL, hour TEXT NOT NULL,
                 unique_people INTEGER NOT NULL, ins INTEGER NOT NULL, outs INTEGER NOT NULL, age_confirmed INTEGER NOT NULL, mean_age REAL,
                 PRIMARY KEY(session_id, hour));"""
        )
    s = Storage(db)
    s.start_session("test", T0)
    r = rec(1, T0, T0 + 1, age=25.0, confirmed=True, group="18-29")
    r.gender = "F"
    s.upsert_tracks([r], T0 + 1)
    s.flush()
    assert s.totals()["gender_distribution"] == {"M": 0, "F": 1}
    s.close()
