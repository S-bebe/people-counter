"""ByteTrack (from Ultralytics) + registry of track lifetimes. Track IDs are per-session only."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from types import SimpleNamespace

import numpy as np

from .aggregator import TrackAgeAggregator
from .config import AgeConfig, TrackerConfig
from .detector import Detections


class _ByteTrackInput:
    """Minimal duck-typed stand-in for ultralytics Boxes, as BYTETracker.update expects."""

    def __init__(self, xyxy: np.ndarray, conf: np.ndarray, cls: np.ndarray):
        self.xyxy = xyxy
        self.conf = conf
        self.cls = cls

    @property
    def xywh(self) -> np.ndarray:
        x1, y1, x2, y2 = self.xyxy.T
        return np.stack([(x1 + x2) / 2, (y1 + y2) / 2, x2 - x1, y2 - y1], axis=1)

    def __len__(self) -> int:
        return len(self.conf)

    def __getitem__(self, idx: np.ndarray) -> _ByteTrackInput:
        return _ByteTrackInput(self.xyxy[idx], self.conf[idx], self.cls[idx])


@dataclass
class TrackedPerson:
    track_id: int
    box: tuple[float, float, float, float]
    score: float


class PersonTracker:
    def __init__(self, cfg: TrackerConfig):
        from ultralytics.trackers.byte_tracker import BYTETracker

        args = SimpleNamespace(
            tracker_type="bytetrack",
            track_high_thresh=cfg.track_high_thresh,
            track_low_thresh=cfg.track_low_thresh,
            new_track_thresh=cfg.new_track_thresh,
            track_buffer=cfg.track_buffer,
            match_thresh=cfg.match_thresh,
            fuse_score=cfg.fuse_score,
        )
        # A lost track is kept for `track_buffer` tracker updates (= detection frames).
        self._bt = BYTETracker(args)

    def update(self, dets: Detections) -> list[TrackedPerson]:
        out = self._bt.update(_ByteTrackInput(dets.xyxy, dets.conf, dets.cls))
        return [
            TrackedPerson(int(r[4]), (float(r[0]), float(r[1]), float(r[2]), float(r[3])), float(r[5])) for r in out
        ]


@dataclass
class TrackInfo:
    track_id: int
    first_seen: float
    last_seen: float
    box: tuple[float, float, float, float]
    age: TrackAgeAggregator
    hits: int = 0
    conf_sum: float = 0.0
    counted: bool = False
    direction: str | None = None
    location_id: int | None = None
    dirty: bool = True
    visible: bool = True


class TrackRegistry:
    """Lifetime bookkeeping per track id.

    A track becomes a 'unique person' after `min_hits_to_count` detections with a mean confidence of at
    least `min_mean_conf_to_count`, so short-lived or consistently weak tracks (shadows, cars, clutter)
    are never counted.
    """

    def __init__(self, tcfg: TrackerConfig, acfg: AgeConfig):
        self.tcfg = tcfg
        self.acfg = acfg
        self._lock = threading.Lock()
        self.tracks: dict[int, TrackInfo] = {}

    def update(self, people: list[TrackedPerson], ts: float, location_id: int | None) -> list[TrackInfo]:
        """Returns tracks that just became 'counted' (unique people)."""
        newly: list[TrackInfo] = []
        seen = set()
        with self._lock:
            for p in people:
                seen.add(p.track_id)
                t = self.tracks.get(p.track_id)
                if t is None:
                    t = TrackInfo(
                        p.track_id, ts, ts, p.box,
                        TrackAgeAggregator(self.acfg.min_confidence, self.acfg.confirm_k,
                                           self.acfg.max_samples, self.acfg.groups,
                                           self.acfg.gender_min_margin),
                        location_id=location_id,
                    )  # fmt: skip
                    self.tracks[p.track_id] = t
                t.last_seen, t.box, t.visible, t.dirty = ts, p.box, True, True
                t.hits += 1
                t.conf_sum += p.score
                if t.location_id is None:
                    t.location_id = location_id
                if (
                    not t.counted
                    and t.hits >= self.tcfg.min_hits_to_count
                    and t.conf_sum / t.hits >= self.tcfg.min_mean_conf_to_count
                ):
                    t.counted = True
                    newly.append(t)
            for tid, t in self.tracks.items():
                if tid not in seen:
                    t.visible = False
        return newly

    def expire(self, ts: float) -> list[TrackInfo]:
        with self._lock:
            gone = [t for t in self.tracks.values() if ts - t.last_seen > self.tcfg.remove_after_s]
            for t in gone:
                del self.tracks[t.track_id]
        return gone

    def visible(self) -> list[TrackInfo]:
        with self._lock:
            return [t for t in self.tracks.values() if t.visible]

    def all(self) -> list[TrackInfo]:
        with self._lock:
            return list(self.tracks.values())
