"""Line / zone crossing counters (in / out). Pure geometry, no CV dependencies."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass

import cv2
import numpy as np

from .config import CountingConfig, Point


@dataclass
class Crossing:
    track_id: int
    direction: str  # "in" | "out"
    ts: float


def anchor_point(box: tuple[float, float, float, float], anchor: str) -> tuple[float, float]:
    x1, y1, x2, y2 = box
    if anchor == "bottom":
        return (x1 + x2) / 2, y2
    return (x1 + x2) / 2, (y1 + y2) / 2


def _to_px(points: list[Point], w: int, h: int) -> list[tuple[float, float]]:
    return [(x * w, y * h) for x, y in points]


@dataclass
class _LineState:
    side: int = 0  # last stable side: -1 / +1, 0 = unknown
    last_cross_ts: float = -math.inf


class LineCounter:
    """Counts crossings of a segment A-B.

    Side of point P = sign((B-A) x (P-A)). A crossing is registered when the stable side flips,
    where "stable" means |signed distance| > hysteresis (jitter on the line is ignored), and the
    point projects onto the segment. Each track keeps its own state, so a track ID that is lost
    for a moment and re-acquired by the tracker is never counted twice for the same pass.
    """

    def __init__(self, cfg: CountingConfig):
        self.cfg = cfg
        self._lock = threading.Lock()
        self.line_norm: list[Point] = list(cfg.line)
        self.states: dict[int, _LineState] = {}
        self.ins = 0
        self.outs = 0

    def set_line(self, points: list[Point]) -> None:
        with self._lock:
            self.line_norm = [tuple(p) for p in points]  # type: ignore[misc]
            # Sides relative to the old line are meaningless now.
            self.states.clear()

    def line_px(self, w: int, h: int) -> list[tuple[float, float]]:
        return _to_px(self.line_norm, w, h)

    def _signed_side(self, p: tuple[float, float], w: int, h: int) -> tuple[float, float]:
        (ax, ay), (bx, by) = self.line_px(w, h)
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy) or 1.0
        cross = dx * (p[1] - ay) - dy * (p[0] - ax)
        t = ((p[0] - ax) * dx + (p[1] - ay) * dy) / (length * length)
        return cross / length, t

    def update(
        self, track_id: int, box: tuple[float, float, float, float], ts: float, w: int, h: int
    ) -> Crossing | None:
        p = anchor_point(box, self.cfg.anchor)
        with self._lock:
            dist, t = self._signed_side(p, w, h)
            st = self.states.setdefault(track_id, _LineState())
            if abs(dist) <= self.cfg.hysteresis_px:
                return None
            side = 1 if dist > 0 else -1
            if st.side == 0:
                st.side = side
                return None
            if side == st.side:
                return None
            if ts - st.last_cross_ts < self.cfg.cooldown_s:
                # Bounce right after a counted crossing: keep the side of that crossing, so the
                # next genuine pass is not counted a second time in the same direction.
                return None
            prev = st.side
            st.side = side
            if not (0.0 <= t <= 1.0):
                return None  # passed beside the segment
            st.last_cross_ts = ts
            neg_to_pos = prev < 0 < side
            is_in = neg_to_pos if self.cfg.in_direction == "neg_to_pos" else not neg_to_pos
            if is_in:
                self.ins += 1
            else:
                self.outs += 1
            return Crossing(track_id, "in" if is_in else "out", ts)

    def forget(self, track_id: int) -> None:
        with self._lock:
            self.states.pop(track_id, None)


@dataclass
class _ZoneState:
    inside: bool | None = None
    streak_value: bool | None = None
    streak: int = 0
    last_cross_ts: float = -math.inf


class ZoneCounter:
    """Counts entering / leaving a polygon. State change requires `zone_min_frames` consecutive frames."""

    def __init__(self, cfg: CountingConfig):
        self.cfg = cfg
        self._lock = threading.Lock()
        self.zone_norm: list[Point] = list(cfg.zone)
        self.states: dict[int, _ZoneState] = {}
        self.ins = 0
        self.outs = 0

    def zone_px(self, w: int, h: int) -> list[tuple[float, float]]:
        return _to_px(self.zone_norm, w, h)

    def update(
        self, track_id: int, box: tuple[float, float, float, float], ts: float, w: int, h: int
    ) -> Crossing | None:
        p = anchor_point(box, self.cfg.anchor)
        poly = np.array(self.zone_px(w, h), dtype=np.float32)
        inside = cv2.pointPolygonTest(poly, (float(p[0]), float(p[1])), False) >= 0
        with self._lock:
            st = self.states.setdefault(track_id, _ZoneState())
            if inside == st.streak_value:
                st.streak += 1
            else:
                st.streak_value, st.streak = inside, 1
            if st.streak < self.cfg.zone_min_frames:
                return None
            if st.inside is None:
                st.inside = inside  # first appearance: unknown origin, not counted
                return None
            if inside == st.inside or ts - st.last_cross_ts < self.cfg.cooldown_s:
                return None
            st.inside = inside
            st.last_cross_ts = ts
            if inside:
                self.ins += 1
            else:
                self.outs += 1
            return Crossing(track_id, "in" if inside else "out", ts)

    def forget(self, track_id: int) -> None:
        with self._lock:
            self.states.pop(track_id, None)


def create_counter(cfg: CountingConfig) -> LineCounter | ZoneCounter:
    return LineCounter(cfg) if cfg.mode == "line" else ZoneCounter(cfg)
