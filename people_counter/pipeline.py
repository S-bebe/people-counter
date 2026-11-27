"""Capture thread -> bounded queue -> inference thread. Publishes results for preview / API / phone."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import cv2

from .age_estimator import AgeEstimator, FaceFinder, create_age_estimator, create_face_finder
from .aggregator import StatsAggregator
from .config import AppConfig, Point
from .counter import LineCounter, ZoneCounter, create_counter
from .detector import PersonDetector
from .location import LocationService
from .storage import Storage, TrackRecord
from .tracker import PersonTracker, TrackInfo, TrackRegistry
from .video_source import Frame, VideoSource

log = logging.getLogger(__name__)


class FrameQueue:
    """Bounded queue. Realtime sources drop the oldest frame (no latency build-up); files block."""

    def __init__(self, maxsize: int, drop_oldest: bool):
        self._dq: deque[Frame | None] = deque()
        self.maxsize = maxsize
        self.drop_oldest = drop_oldest
        self._cond = threading.Condition()
        self.dropped = 0

    def put(self, item: Frame | None, stop: threading.Event) -> None:
        with self._cond:
            if item is not None and len(self._dq) >= self.maxsize:
                if self.drop_oldest:
                    self._dq.popleft()
                    self.dropped += 1
                else:
                    while len(self._dq) >= self.maxsize and not stop.is_set():
                        self._cond.wait(0.1)
            self._dq.append(item)
            self._cond.notify_all()

    def get(self, timeout: float) -> tuple[bool, Frame | None]:
        """Returns (got_item, item). item None with got_item=True means end of stream."""
        with self._cond:
            if not self._dq:
                self._cond.wait(timeout)
            if not self._dq:
                return False, None
            item = self._dq.popleft()
            self._cond.notify_all()
            return True, item


class RateMeter:
    def __init__(self) -> None:
        self.n = 0
        self.t0 = time.monotonic()

    def tick(self, k: int = 1) -> None:
        self.n += k

    def rate_and_reset(self) -> float:
        now = time.monotonic()
        r = self.n / max(1e-6, now - self.t0)
        self.n, self.t0 = 0, now
        return r


@dataclass
class TrackView:
    id: int
    box: tuple[float, float, float, float]
    age: float | None
    group: str | None
    confirmed: bool
    counted: bool
    n_age: int
    gender: str | None = None  # "M" / "F" once confirmed and certain enough


@dataclass
class Result:
    seq: int
    ts: float
    width: int
    height: int
    tracks: list[TrackView]
    counters: dict
    fps: float
    stride: int
    geometry: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "type": "result",
            "seq": self.seq,
            "ts": self.ts,
            "w": self.width,
            "h": self.height,
            "fps": round(self.fps, 1),
            "stride": self.stride,
            "counters": self.counters,
            "geometry": self.geometry,
            "tracks": [
                {
                    "id": t.id,
                    "box": [round(v, 1) for v in t.box],
                    "age": round(t.age) if t.age is not None else None,
                    "group": t.group,
                    "gender": t.gender,
                    "confirmed": t.confirmed,
                    "counted": t.counted,
                }
                for t in self.tracks
            ],
        }


class Pipeline:
    def __init__(
        self,
        cfg: AppConfig,
        source: VideoSource,
        storage: Storage,
        location: LocationService | None = None,
        detector: PersonDetector | None = None,
        face_finder: FaceFinder | None = None,
        age_estimator: AgeEstimator | None = None,
        debug_save: bool = False,
    ):
        self.cfg = cfg
        self.source = source
        self.storage = storage
        self.location = location
        self.detector = detector or PersonDetector(cfg)
        self.face_finder = face_finder or create_face_finder(cfg)
        self.age_estimator = age_estimator or create_age_estimator(cfg)
        self.tracker = PersonTracker(cfg.tracker)
        self.registry = TrackRegistry(cfg.tracker, cfg.age)
        self.counter: LineCounter | ZoneCounter = create_counter(cfg.counting)
        self.stats = StatsAggregator(cfg.age.groups)
        self.queue = FrameQueue(cfg.performance.queue_size, drop_oldest=source.realtime)
        self.stop_event = threading.Event()
        self.finished = threading.Event()
        self.stride = cfg.performance.detect_every_n
        self._detect_ema: float | None = None
        self._result_cond = threading.Condition()
        self._latest: tuple[Frame, Result] | None = None
        self._last_flush = 0.0
        self._age_attempt: dict[int, float] = {}
        self._threads: list[threading.Thread] = []
        self.debug_save = debug_save
        self._debug_dir = cfg.resolve(cfg.debug.save_dir)
        self._debug_last = 0.0
        self._debug_count = 0
        self.processed = 0
        self.last_frame_wall = 0.0
        self._m_capture, self._m_proc, self._m_det = RateMeter(), RateMeter(), RateMeter()
        self._last_log = time.monotonic()
        self._last_adapt = time.monotonic()
        self.fps = 0.0
        if debug_save:
            self._debug_dir.mkdir(parents=True, exist_ok=True)
            log.warning("ВКЛЮЧЕНО --debug-save: аннотированные кадры сохраняются в %s (макс. %d файлов)",
                        self._debug_dir, cfg.debug.max_files)  # fmt: skip

    # ---------- lifecycle ----------
    def start(self) -> None:
        self.source.open()
        self.storage.start_session(self.source.describe(), time.time())
        self._threads = [
            threading.Thread(target=self._capture_loop, name="capture", daemon=True),
            threading.Thread(target=self._inference_loop, name="inference", daemon=True),
        ]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.source.close()
        for t in self._threads:
            t.join(timeout=10)
        self._finalize()

    def wait(self, timeout: float | None = None) -> bool:
        return self.finished.wait(timeout)

    # ---------- capture ----------
    def _capture_loop(self) -> None:
        try:
            while not self.stop_event.is_set():
                frame = self.source.read()
                if frame is None:
                    break
                self._m_capture.tick()
                self.queue.put(frame, self.stop_event)
        except Exception:
            log.exception("Ошибка в потоке захвата")
        finally:
            self.queue.put(None, self.stop_event)

    # ---------- inference ----------
    def _inference_loop(self) -> None:
        try:
            while not self.stop_event.is_set():
                got, frame = self.queue.get(timeout=0.5)
                if not got:
                    self._idle()
                    continue
                if frame is None:
                    break
                self._process(frame)
                self._periodic(frame.ts)
        except Exception:
            log.exception("Ошибка в потоке инференса")
        finally:
            self.finished.set()

    def _idle(self) -> None:
        """No frames (phone disconnected / camera stall): people are no longer 'in frame'."""
        if not self.source.realtime:
            return
        now = time.time()
        if self.last_frame_wall and now - self.last_frame_wall > self.cfg.mobile.frame_timeout_s:
            if self.stats.current_in_frame:
                self.stats.set_current(0)
            self._expire(now)
            self._flush_if_due(now)

    def _process(self, frame: Frame) -> None:
        t0 = time.perf_counter()
        img, ts = frame.image, frame.ts
        h, w = img.shape[:2]
        self.processed += 1
        self.last_frame_wall = time.time()
        loc_id = self.location.location_id if self.location else None
        do_detect = (self.processed - 1) % self.stride == 0
        if do_detect:
            dets = self.detector.detect(img)
            people = self.tracker.update(dets)
            for t in self.registry.update(people, ts, loc_id):
                self.stats.add_unique(t.track_id, t.first_seen)
                est = t.age.estimate()
                if est is not None:
                    self.stats.set_age(t.track_id, est)
            for p in people:
                info = self.registry.tracks.get(p.track_id)
                c = self.counter.update(p.track_id, p.box, ts, w, h)
                if c is not None and info is not None and info.counted:
                    info.direction, info.dirty = c.direction, True
                    self.stats.add_crossing(c.direction, ts)
                    self.storage.add_crossing(c.track_id, ts, c.direction, loc_id)
                    log.info("Трек #%d: %s", c.track_id, "вход" if c.direction == "in" else "выход")
            self._estimate_ages(img, ts)
            self.stats.set_current(len(people))
            self._m_det.tick()
            dt = time.perf_counter() - t0
            self._detect_ema = dt if self._detect_ema is None else 0.8 * self._detect_ema + 0.2 * dt
        self._m_proc.tick()
        self._publish(frame, w, h)
        if self.debug_save:
            self._save_debug(frame)

    def _estimate_ages(self, img, ts: float) -> None:
        budget = self.cfg.age.max_faces_per_frame
        cands = [
            t for t in self.registry.visible()
            if t.age.wants_more and ts - self._age_attempt.get(t.track_id, -math.inf) >= self.cfg.age.interval_s
        ]  # fmt: skip
        # Tracks with the fewest samples first.
        cands.sort(key=lambda t: t.age.n)
        for t in cands[:budget]:
            self._age_attempt[t.track_id] = ts
            face = self.face_finder.find(img, t.box)
            if face is None:
                continue  # face not visible / weak detection: no estimate for this frame
            pred = self.age_estimator.predict(img, face)
            if pred is None or not t.age.add(pred.age, pred.confidence, ts, pred.male_prob):
                continue
            t.dirty = True
            est = t.age.estimate()
            if est is not None and t.counted:
                self.stats.set_age(t.track_id, est)

    def _publish(self, frame: Frame, w: int, h: int) -> None:
        views = []
        for t in self.registry.visible():
            est = t.age.estimate()
            views.append(
                TrackView(
                    t.track_id,
                    t.box,
                    est.age if est else None,
                    est.group if est else None,
                    bool(est and est.confirmed),
                    t.counted,
                    t.age.n,
                    est.gender if est else None,
                )
            )
        res = Result(frame.seq, frame.ts, w, h, views, self.counters(), self.fps, self.stride, self.geometry())
        with self._result_cond:
            self._latest = (frame, res)
            self._result_cond.notify_all()

    def counters(self) -> dict:
        return self.stats.counters()

    def geometry(self) -> dict:
        if isinstance(self.counter, LineCounter):
            return {"mode": "line", "points": [list(p) for p in self.counter.line_norm]}
        return {"mode": "zone", "points": [list(p) for p in self.counter.zone_norm]}

    def set_line(self, points: list[Point]) -> None:
        if isinstance(self.counter, LineCounter):
            self.counter.set_line(points)
            log.info("Линия счёта изменена: %s", points)

    def latest(self) -> tuple[Frame, Result] | None:
        with self._result_cond:
            return self._latest

    def wait_result(self, after_seq: int, timeout: float) -> Result | None:
        deadline = time.monotonic() + timeout
        with self._result_cond:
            while self._latest is None or self._latest[1].seq <= after_seq:
                left = deadline - time.monotonic()
                if left <= 0 or self.stop_event.is_set():
                    return None
                self._result_cond.wait(left)
            return self._latest[1]

    # ---------- periodic: expiry, autosave, FPS log, adaptation ----------
    def _periodic(self, ts: float) -> None:
        self._expire(ts)
        self._flush_if_due(ts)
        now = time.monotonic()
        perf = self.cfg.performance
        if perf.adapt and now - self._last_adapt >= perf.adapt_window_s and self._detect_ema:
            self._last_adapt = now
            want = max(perf.detect_every_n, min(perf.max_detect_every_n, math.ceil(perf.target_fps * self._detect_ema)))
            if want != self.stride:
                log.info("Адаптация: детекция каждый %d-й кадр (было %d), время детекции %.0f мс, цель %.0f FPS",
                         want, self.stride, self._detect_ema * 1000, perf.target_fps)  # fmt: skip
                self.stride = want
        if now - self._last_log >= perf.log_interval_s:
            self._last_log = now
            cap, proc, det = (
                self._m_capture.rate_and_reset(),
                self._m_proc.rate_and_reset(),
                self._m_det.rate_and_reset(),
            )
            self.fps = proc
            dropped = self.queue.dropped + getattr(self.source, "dropped", 0)
            log.info(
                "FPS: захват %.1f | обработка %.1f | детекция %.1f | шаг %d | детекция %.0f мс | пропущено %d",
                cap, proc, det, self.stride, (self._detect_ema or 0) * 1000, dropped,
            )  # fmt: skip
            if proc < perf.target_fps * 0.9 and cap >= perf.target_fps and self.stride >= perf.max_detect_every_n:
                log.warning("FPS %.1f ниже целевого %.0f даже при максимальном шаге детекции", proc, perf.target_fps)

    def _expire(self, ts: float) -> None:
        gone = self.registry.expire(ts)
        if not gone:
            return
        for t in gone:
            self.counter.forget(t.track_id)
            self._age_attempt.pop(t.track_id, None)
        self.storage.upsert_tracks([self._record(t) for t in gone if t.counted], time.time())

    def _flush_if_due(self, ts: float) -> None:
        now = time.monotonic()
        if now - self._last_flush < self.cfg.storage.flush_interval_s:
            return
        self._last_flush = now
        dirty = [t for t in self.registry.all() if t.counted and t.dirty]
        for t in dirty:
            t.dirty = False
        self.storage.upsert_tracks([self._record(t) for t in dirty], time.time())

    @staticmethod
    def _record(t: TrackInfo) -> TrackRecord:
        est = t.age.estimate()
        return TrackRecord(
            track_id=t.track_id,
            first_seen=t.first_seen,
            last_seen=t.last_seen,
            direction=t.direction,
            age=round(est.age, 1) if est else None,
            age_confidence=round(est.confidence, 3) if est else None,
            age_group=est.group if est and est.confirmed else None,
            n_age_samples=t.age.n,
            confirmed=bool(est and est.confirmed),
            location_id=t.location_id,
            gender=est.gender if est else None,
            male_prob=round(est.male_prob, 3) if est and est.male_prob is not None else None,
        )

    def _finalize(self) -> None:
        records = [self._record(t) for t in self.registry.all() if t.counted]
        self.storage.upsert_tracks(records, time.time())
        self.storage.end_session(time.time())
        self.storage.flush()
        snap = self.stats.snapshot()
        g = snap["gender_distribution"]
        log.info("Итог сессии: уникальных %d, входов %d, выходов %d, возраст подтверждён у %d, средний возраст %s, "
                 "мужчин %d, женщин %d", snap["unique_people"], snap["ins"], snap["outs"], snap["age_confirmed"],
                 snap["mean_age"], g["M"], g["F"])  # fmt: skip

    # ---------- debug ----------
    def _save_debug(self, frame: Frame) -> None:
        now = time.monotonic()
        if now - self._debug_last < self.cfg.debug.every_s or self._debug_count >= self.cfg.debug.max_files:
            return
        self._debug_last = now
        from .preview import annotate

        latest = self.latest()
        if latest is None:
            return
        img = annotate(frame.image.copy(), latest[1])
        path = Path(self._debug_dir) / f"frame_{frame.seq:07d}.jpg"
        cv2.imwrite(str(path), img)
        self._debug_count += 1
