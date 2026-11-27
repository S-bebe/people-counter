"""False-positive guards: box shape / ignore zones, track confidence, age calibration."""

import numpy as np
import pytest

from people_counter.age_estimator import AgePrediction, CalibratedAgeEstimator, sharpness
from people_counter.detector import Detections, filter_person_boxes
from people_counter.tracker import TrackedPerson, TrackRegistry

W, H = 640, 480


def dets(boxes, conf=0.9):
    a = np.array(boxes, np.float32)
    return Detections(a, np.full(len(a), conf, np.float32), np.zeros(len(a), np.float32))


def test_wide_boxes_are_not_people(make_config):
    cfg = make_config().detection
    person = [100, 100, 150, 250]  # 50x150, ratio 3.0
    car = [300, 200, 500, 300]  # 200x100, ratio 0.5
    kept = filter_person_boxes(dets([person, car]), W, H, cfg)
    assert kept.xyxy.tolist() == [person]


def test_too_small_boxes_dropped(make_config):
    cfg = make_config(detection__min_box_height_px=40).detection
    kept = filter_person_boxes(dets([[10, 10, 20, 40]]), W, H, cfg)
    assert len(kept) == 0


def test_ignore_zone(make_config):
    road = [[0.0, 0.0], [1.0, 0.0], [1.0, 0.4], [0.0, 0.4]]  # top 40 % of the frame
    cfg = make_config(detection__ignore_zones=[road]).detection
    in_road = [100, 20, 140, 120]  # centre y=70 -> inside
    on_walk = [300, 250, 340, 400]  # centre y=325 -> outside
    kept = filter_person_boxes(dets([in_road, on_walk]), W, H, cfg)
    assert kept.xyxy.tolist() == [on_walk]


def test_weak_track_never_counted(make_config):
    cfg = make_config(tracker__min_hits_to_count=5, tracker__min_mean_conf_to_count=0.55)
    reg = TrackRegistry(cfg.tracker, cfg.age)
    box = (100.0, 100.0, 150.0, 250.0)
    for i in range(20):
        reg.update([TrackedPerson(1, box, 0.4)], i / 15, None)  # consistently weak (shadow, clutter)
        reg.update([TrackedPerson(2, box, 0.8)], i / 15, None)  # a real person
    counted = {t.track_id for t in reg.all() if t.counted}
    assert counted == {2}


def test_track_needs_min_hits(make_config):
    cfg = make_config(tracker__min_hits_to_count=5)
    reg = TrackRegistry(cfg.tracker, cfg.age)
    for i in range(4):
        assert reg.update([TrackedPerson(1, (0, 0, 10, 30), 0.9)], i, None) == []
    assert [t.track_id for t in reg.update([TrackedPerson(1, (0, 0, 10, 30), 0.9)], 5, None)] == [1]


class _Fixed:
    def __init__(self, age):
        self.age = age

    def predict(self, frame, face):
        return AgePrediction(self.age, 0.7) if self.age is not None else None


def test_age_calibration():
    est = CalibratedAgeEstimator(_Fixed(40.0), scale=0.9, offset=-3.0)
    p = est.predict(None, None)
    assert p.age == pytest.approx(33.0) and p.confidence == 0.7
    assert CalibratedAgeEstimator(_Fixed(None), 1.0, 0.0).predict(None, None) is None
    assert CalibratedAgeEstimator(_Fixed(2.0), 1.0, -10.0).predict(None, None).age == 0.0


def test_sharpness_detects_blur():
    rng = np.random.default_rng(0)
    sharp = (rng.random((64, 64, 3)) * 255).astype(np.uint8)
    import cv2

    blurred = cv2.GaussianBlur(sharp, (15, 15), 5)
    assert sharpness(sharp) > 10 * sharpness(blurred)
    assert sharpness(np.zeros((0, 0, 3), np.uint8)) == 0.0
