"""Video sources: webcam / RTSP / file (OpenCV) and mobile phone (frames pushed over WebSocket)."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .config import SourceConfig

log = logging.getLogger(__name__)


@dataclass
class Frame:
    image: np.ndarray
    ts: float  # wall-clock (or video-time-derived) timestamp, seconds since epoch
    seq: int
    meta: dict = field(default_factory=dict)


class VideoSource:
    """Base class. read() blocks until a frame is available, returns None at end of stream."""

    kind: str = "unknown"
    realtime: bool = True

    def open(self) -> None: ...

    def read(self) -> Frame | None:
        raise NotImplementedError

    def close(self) -> None: ...

    def describe(self) -> str:
        return self.kind


class OpenCVSource(VideoSource):
    def __init__(self, cfg: SourceConfig, uri: str, stop_event: threading.Event):
        self.cfg = cfg
        self.uri = uri
        self.stop_event = stop_event
        self.cap: cv2.VideoCapture | None = None
        self.seq = 0
        if uri.isdigit():
            self.kind = "webcam"
            self.target: int | str = int(uri)
        elif uri.lower().startswith(("rtsp://", "rtsps://", "http://", "https://")):
            self.kind = "rtsp"
            self.target = uri
        else:
            self.kind = "file"
            if not Path(uri).exists():
                raise FileNotFoundError(f"Видеофайл не найден: {uri}")
            self.target = uri
        # Live sources are always realtime; files follow config.
        self.realtime = cfg.realtime if self.kind == "file" else True
        self._file_fps = 0.0
        self._file_start_wall = 0.0
        self._file_start_ts = 0.0

    def describe(self) -> str:
        # Never expose RTSP credentials in logs / DB.
        return self.kind if self.kind != "file" else f"file:{Path(str(self.target)).name}"

    def open(self) -> None:
        if self.kind == "webcam":
            # CAP_DSHOW opens USB/built-in cameras much faster on Windows.
            backend = cv2.CAP_DSHOW if hasattr(cv2, "CAP_DSHOW") else cv2.CAP_ANY
            cap = cv2.VideoCapture(self.target, backend)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.cfg.width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.cfg.height)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        else:
            cap = cv2.VideoCapture(self.target)
            if self.kind == "rtsp":
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        if not cap.isOpened():
            raise RuntimeError(f"Не удалось открыть источник: {self.describe()}")
        self.cap = cap
        if self.kind == "file":
            self._file_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            self._file_start_wall = time.monotonic()
            self._file_start_ts = time.time()
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        log.info("Источник открыт: %s (%dx%d)", self.describe(), w, h)

    def _reopen(self) -> bool:
        while not self.stop_event.is_set():
            log.warning(
                "Источник %s недоступен, переподключение через %.1f с", self.describe(), self.cfg.reconnect_delay_s
            )
            if self.stop_event.wait(self.cfg.reconnect_delay_s):
                return False
            try:
                if self.cap is not None:
                    self.cap.release()
                self.open()
                return True
            except RuntimeError as e:
                log.warning("%s", e)
        return False

    def read(self) -> Frame | None:
        while not self.stop_event.is_set():
            if self.cap is None:
                raise RuntimeError("Источник не открыт: вызовите open()")
            ok, img = self.cap.read()
            if ok and img is not None:
                self.seq += 1
                if self.kind == "file":
                    pos_s = self.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
                    ts = self._file_start_ts + pos_s
                    if self.realtime:
                        # Pace playback to the file's native speed.
                        delay = self._file_start_wall + pos_s - time.monotonic()
                        if delay > 0:
                            time.sleep(delay)
                else:
                    ts = time.time()
                return Frame(img, ts, self.seq)
            if self.kind == "file":
                if self.cfg.loop:
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    self._file_start_wall = time.monotonic()
                    self._file_start_ts = time.time()
                    continue
                log.info("Видеофайл закончился")
                return None
            if not self._reopen():
                return None
        return None

    def close(self) -> None:
        if self.cap is not None:
            self.cap.release()
            self.cap = None


class MobileSource(VideoSource):
    """Frames are pushed by the WebSocket handler (phone camera); read() pops the newest one."""

    kind = "mobile"
    realtime = True

    def __init__(self, stop_event: threading.Event, buffer_size: int = 1):
        self.stop_event = stop_event
        self._buf: deque[tuple[bytes, float, int, dict]] = deque(maxlen=buffer_size)
        self._cond = threading.Condition()
        self._seq = 0
        self.dropped = 0
        self.last_push = 0.0

    def push_jpeg(self, data: bytes, meta: dict | None = None) -> int:
        with self._cond:
            self._seq += 1
            if len(self._buf) == self._buf.maxlen:
                self.dropped += 1
            self._buf.append((data, time.time(), self._seq, meta or {}))
            self.last_push = time.time()
            self._cond.notify()
            return self._seq

    def read(self) -> Frame | None:
        while not self.stop_event.is_set():
            with self._cond:
                if not self._buf:
                    self._cond.wait(timeout=0.5)
                if not self._buf:
                    continue
                data, ts, seq, meta = self._buf.popleft()
            img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                log.warning("Не удалось декодировать кадр с телефона (seq=%d)", seq)
                continue
            return Frame(img, ts, seq, meta)
        return None

    def close(self) -> None:
        with self._cond:
            self._cond.notify_all()


_NAME_TS = re.compile(r"(?<!\d)(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})[-_.T ]?(\d{2})[-_.:]?(\d{2})[-_.:]?(\d{2})(?!\d)")


def timestamp_from_name(name: str) -> float | None:
    """Recording start from a file name such as 2026_1127_083000.MOV, 20261127_083000.mp4,
    2026-11-27_08-30-00.avi or REC20261127083000.mp4. Interpreted as the laptop's local time."""
    m = _NAME_TS.search(name)
    if not m:
        return None
    try:
        return datetime(*(int(g) for g in m.groups())).timestamp()
    except ValueError:
        return None


class FolderSource(VideoSource):
    """All videos of a memory card / folder, in recording order, as ONE continuous stream.

    - Timestamps are the real recording time (from the file name, else file mtime - duration),
      so hourly statistics match when people were actually there.
    - Only `process_fps` frames per second are decoded (people walk slowly; 5 fps is plenty).
    - A ledger remembers finished files and how far an interrupted file got, so re-running on the
      same card never counts the same people twice.
    """

    kind = "sd"
    realtime = False

    def __init__(self, cfg: SourceConfig, folder: str, stop_event: threading.Event, ledger_path: Path):
        self.cfg = cfg
        self.folder = Path(folder)
        self.stop_event = stop_event
        self.ledger_path = ledger_path
        self.camera = cfg.camera_name
        self.seq = 0
        self.cap: cv2.VideoCapture | None = None
        self.files: list[tuple[float, Path]] = []
        self.done_files: list[Path] = []
        self._ledger: dict[str, dict] = {}
        self._idx = -1
        self._start_ts = 0.0
        self._step = 1
        self._frame_no = 0
        self._skip_until = -1.0
        self._key = ""
        self._last_save = 0.0

    def describe(self) -> str:
        return f"sd:{self.camera}"

    # ---------- ledger ----------
    @staticmethod
    def _file_key(p: Path) -> str:
        st = p.stat()
        return f"{p.name}|{st.st_size}"

    def _load_ledger(self) -> None:
        try:
            self._ledger = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            self._ledger = {}

    def _save_ledger(self) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._ledger, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.ledger_path)

    # ---------- files ----------
    def _start_of(self, p: Path) -> float:
        ts = timestamp_from_name(p.name)
        if ts is not None:
            return ts
        # Cameras usually close the file at the end of the segment: start = mtime - duration.
        cap = cv2.VideoCapture(str(p))
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        n = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        cap.release()
        return p.stat().st_mtime - n / fps

    def open(self) -> None:
        if not self.folder.is_dir():
            raise FileNotFoundError(f"Папка не найдена: {self.folder}")
        exts = {e.lower() for e in self.cfg.video_extensions}
        paths = [p for p in self.folder.rglob("*") if p.is_file() and p.suffix.lower() in exts]
        self._load_ledger()
        todo = []
        skipped = 0
        for p in paths:
            entry = self._ledger.get(self._file_key(p), {})
            if entry.get("done"):
                skipped += 1
                continue
            todo.append((self._start_of(p), p))
        self.files = sorted(todo)
        log.info(
            "Папка %s (камера %s): к обработке %d файлов, уже обработано ранее %d",
            self.folder, self.camera, len(self.files), skipped,
        )  # fmt: skip
        if self.files:
            first, last = self.files[0][0], self.files[-1][0]
            log.info("Период записи: %s — %s", datetime.fromtimestamp(first), datetime.fromtimestamp(last))

    def _next_file(self) -> bool:
        if self.cap is not None:
            self.cap.release()
            self.cap = None
        self._idx += 1
        if self._idx >= len(self.files):
            return False
        self._start_ts, path = self.files[self._idx]
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            log.warning("Не удалось открыть %s — пропускаю", path.name)
            return self._next_file()
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        self._step = max(1, round(fps / self.cfg.process_fps))
        self._frame_no = 0
        self._key = self._file_key(path)
        self._skip_until = float(self._ledger.get(self._key, {}).get("until_ts", -1.0))
        self.cap = cap
        log.info(
            "[%d/%d] %s (%s, %.0f к/с, анализ каждого %d-го кадра)%s",
            self._idx + 1, len(self.files), path.name, datetime.fromtimestamp(self._start_ts), fps, self._step,
            " — продолжаю с места остановки" if self._skip_until > 0 else "",
        )  # fmt: skip
        return True

    def _finish_file(self) -> None:
        if self._key:
            self._ledger[self._key] = {"done": True, "start": self._start_ts}
            self._save_ledger()
            self.done_files.append(self.files[self._idx][1])
            self._key = ""

    def read(self) -> Frame | None:
        while not self.stop_event.is_set():
            if self.cap is None and not self._next_file():
                log.info("Все файлы обработаны")
                return None
            if self.cap is None:
                return None
            if not self.cap.grab():
                self._finish_file()
                self.cap.release()
                self.cap = None
                continue
            self._frame_no += 1
            if (self._frame_no - 1) % self._step:
                continue
            ok, img = self.cap.retrieve()
            if not ok or img is None:
                continue
            ts = self._start_ts + self.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
            if ts <= self._skip_until:
                continue  # already processed before an interruption
            self.seq += 1
            # Progress for an interrupted run (capture is at most a couple of frames ahead of analysis).
            if ts - self._last_save >= 30:
                self._ledger[self._key] = {"done": False, "until_ts": ts, "start": self._start_ts}
                self._save_ledger()
                self._last_save = ts
            return Frame(img, ts, self.seq)
        return None

    def close(self) -> None:
        if self.cap is not None:
            self.cap.release()
            self.cap = None


def create_source(
    cfg: SourceConfig, uri: str, stop_event: threading.Event, ledger_dir: Path | None = None
) -> VideoSource:
    if uri.strip().lower() == "mobile":
        return MobileSource(stop_event)
    if Path(uri).is_dir():
        ledger = (ledger_dir or Path("data")) / f"processed_{cfg.camera_name}.json"
        return FolderSource(cfg, uri, stop_event, ledger)
    return OpenCVSource(cfg, uri, stop_event)
