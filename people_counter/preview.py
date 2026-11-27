"""OpenCV preview window (disabled with --headless). cv2.putText has no Cyrillic, labels are Latin."""

from __future__ import annotations

import logging
import threading

import cv2
import numpy as np

from .pipeline import Pipeline, Result

log = logging.getLogger(__name__)

_GREEN = (80, 200, 80)
_GREY = (160, 160, 160)
_YELLOW = (0, 220, 255)
_WHITE = (255, 255, 255)


def _text(img: np.ndarray, s: str, org: tuple[int, int], scale: float = 0.55, color=_WHITE) -> None:
    cv2.putText(img, s, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(img, s, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA)


def annotate(img: np.ndarray, res: Result) -> np.ndarray:
    h, w = img.shape[:2]
    geo = res.geometry
    pts = [(int(x * w), int(y * h)) for x, y in geo.get("points", [])]
    if geo.get("mode") == "line" and len(pts) == 2:
        cv2.line(img, pts[0], pts[1], _YELLOW, 2, cv2.LINE_AA)
    elif pts:
        cv2.polylines(img, [np.array(pts, np.int32)], True, _YELLOW, 2, cv2.LINE_AA)
    for t in res.tracks:
        x1, y1, x2, y2 = (int(v) for v in t.box)
        color = _GREEN if t.counted else _GREY
        cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)
        if t.age is None:
            age = "age ?"
        elif t.confirmed:
            age = f"~{t.age:.0f} ({t.group})" + (f" {t.gender}" if t.gender else "")
        else:
            age = f"~{t.age:.0f}? ({t.n_age}/k)"
        _text(img, f"#{t.id} {age}", (x1 + 2, max(16, y1 - 6)), 0.5, color)
    c = res.counters
    lines = [
        f"In frame: {c['current_in_frame']}",
        f"Unique:   {c['unique_people']}",
        f"In: {c['ins']}  Out: {c['outs']}",
        f"FPS: {res.fps:.1f}  stride: {res.stride}",
    ]
    cv2.rectangle(img, (6, 6), (230, 14 + 22 * len(lines)), (0, 0, 0), -1)
    for i, s in enumerate(lines):
        _text(img, s, (12, 28 + 22 * i))
    return img


def run_preview(pipeline: Pipeline, window_name: str, max_width: int, stop: threading.Event) -> None:
    """Blocking UI loop on the main thread. q / Esc closes the program."""
    cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
    last_seq = -1
    try:
        while not stop.is_set() and not pipeline.finished.is_set():
            latest = pipeline.latest()
            if latest is not None and latest[1].seq != last_seq:
                frame, res = latest
                last_seq = res.seq
                img = annotate(frame.image.copy(), res)
                if img.shape[1] > max_width:
                    s = max_width / img.shape[1]
                    img = cv2.resize(img, None, fx=s, fy=s)
                cv2.imshow(window_name, img)
            key = cv2.waitKey(15) & 0xFF
            if key in (ord("q"), 27):
                log.info("Окно предпросмотра закрыто пользователем")
                stop.set()
                break
            if cv2.getWindowProperty(window_name, cv2.WND_PROP_VISIBLE) < 1:
                stop.set()
                break
    finally:
        cv2.destroyAllWindows()
