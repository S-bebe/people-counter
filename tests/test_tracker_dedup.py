"""One person must not be counted twice when briefly lost (occlusion / missed detections)."""

import numpy as np

from people_counter.counter import LineCounter
from people_counter.detector import Detections
from people_counter.tracker import PersonTracker, TrackRegistry

W, H = 640, 480


def dets(boxes, conf=0.9):
    if not boxes:
        return Detections.empty()
    a = np.array(boxes, np.float32)
    return Detections(a, np.full(len(a), conf, np.float32), np.zeros(len(a), np.float32))


def person(cx, bottom):
    return [cx - 25, bottom - 140, cx + 25, bottom]


def run(make_config, frames):
    cfg = make_config()
    tracker = PersonTracker(cfg.tracker)
    reg = TrackRegistry(cfg.tracker, cfg.age)
    lc = LineCounter(cfg.counting)
    ids, crossings = set(), []
    for i, boxes in enumerate(frames):
        ts = i / 15
        people = tracker.update(dets(boxes))
        reg.update(people, ts, None)
        for p in people:
            ids.add(p.track_id)
            c = lc.update(p.track_id, p.box, ts, W, H)
            if c:
                crossings.append((c.track_id, c.direction))
    counted = [t for t in reg.all() if t.counted]
    return ids, crossings, counted


def test_brief_occlusion_keeps_single_id(make_config):
    # walks down across the line y=240; detections missing for 10 frames mid-way
    frames = []
    for i in range(60):
        y = 120 + i * 5
        frames.append([] if 25 <= i < 35 else [person(320, y)])
    ids, crossings, counted = run(make_config, frames)
    assert len(ids) == 1, ids
    assert len(counted) == 1
    assert crossings == [(next(iter(ids)), "in")]


def test_two_people_crossing_paths_stay_two(make_config):
    # A walks down on the left->right diagonal, B walks up; their boxes overlap for a few frames
    frames = []
    for i in range(60):
        a = person(200 + i * 4, 120 + i * 5)
        b = person(440 - i * 4, 420 - i * 5)
        frames.append([a, b])
    _, crossings, counted = run(make_config, frames)
    assert len(counted) == 2
    dirs = sorted(d for _, d in crossings)
    assert dirs == ["in", "out"]


def test_long_absence_beyond_buffer_gives_new_id(make_config):
    # Documented limitation: gaps longer than tracker.track_buffer start a new track.
    cfg_buffer = make_config().tracker.track_buffer
    frames = [[person(320, 150)] for _ in range(10)]
    frames += [[] for _ in range(cfg_buffer + 5)]
    frames += [[person(320, 150)] for _ in range(10)]
    ids, _, _ = run(make_config, frames)
    assert len(ids) == 2
