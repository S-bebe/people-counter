"""End-to-end on a short generated video: real YOLO + ByteTrack + YuNet + age model + SQLite.

The fixture slides Ultralytics' bus.jpg (4 people) down across the counting line,
so every person crosses the line exactly once, top -> bottom (= "in").
"""

import sqlite3
import threading
from pathlib import Path

import cv2
import numpy as np
import pytest

from people_counter.pipeline import Pipeline
from people_counter.storage import Storage
from people_counter.video_source import create_source

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def bus_video(tmp_path_factory) -> Path:
    import ultralytics

    bus = cv2.imread(str(Path(ultralytics.__file__).parent / "assets" / "bus.jpg"))
    bus = cv2.resize(bus, (608, 810))  # 0.75x: faces ~32 px, above face.min_size_px
    W, H = 960, 720
    path = tmp_path_factory.mktemp("video") / "bus_walk.mp4"
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 15, (W, H))
    for i in range(75):
        frame = np.full((H, W, 3), 90, np.uint8)
        off = -640 + i * 12  # feet (~y=680 in the resized image) move from y~40 to y~930
        y0, y1 = max(0, off), min(H, off + bus.shape[0])
        if y1 > y0:
            frame[y0:y1, 176 : 176 + bus.shape[1]] = bus[y0 - off : y1 - off]
        vw.write(frame)
    vw.release()
    return path


def test_pipeline_on_video(make_config, bus_video, tmp_path):
    cfg = make_config(source__realtime=False, performance__adapt=False, tracker__remove_after_s=1.0)
    stop = threading.Event()
    storage = Storage(cfg.resolve(cfg.storage.db_path))
    source = create_source(cfg.source, str(bus_video), stop)
    p = Pipeline(cfg, source, storage)
    p.start()
    assert p.wait(timeout=300), "pipeline did not finish"
    p.stop()
    snap = p.stats.snapshot()
    storage.close()

    # 4 people in bus.jpg (one cut by the border); none may be counted twice
    assert 3 <= snap["unique_people"] <= 4, snap
    assert snap["ins"] >= 3 and snap["outs"] == 0, snap
    assert snap["ins"] <= snap["unique_people"]
    # at least one face is visible long enough to get a (possibly unconfirmed) estimate
    with sqlite3.connect(cfg.resolve(cfg.storage.db_path)) as c:
        rows = c.execute("SELECT track_id, direction, age, n_age_samples FROM track_events").fetchall()
        ended = c.execute("SELECT ended_at FROM sessions").fetchone()[0]
    assert len(rows) == snap["unique_people"]
    assert all(r[1] == "in" for r in rows if r[1])
    assert any(r[3] > 0 for r in rows), rows
    assert ended is not None
    # privacy: nothing written besides the database
    assert not (tmp_path / "debug").exists()
