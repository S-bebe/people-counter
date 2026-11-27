"""Compare automatic counting with a manual annotation (eval/*.gt.json) and measure FPS.

Usage:
  python tools/evaluate_video.py --video path/to/one-by-one-person-detection.mp4 \
      --gt eval/one-by-one.gt.json [--realtime] [--imgsz 480]
"""

from __future__ import annotations

import argparse
import json
import logging
import tempfile
import threading
import time
from pathlib import Path

import yaml

from people_counter.config import AppConfig
from people_counter.pipeline import Pipeline
from people_counter.storage import Storage
from people_counter.video_source import create_source

ROOT = Path(__file__).resolve().parents[1]
log = logging.getLogger("evaluate")


class RecordingPipeline(Pipeline):
    """Records (video time, people in frame) for every processed frame."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.trace: list[tuple[float, int]] = []
        self.t0: float | None = None

    def _publish(self, frame, w, h):
        super()._publish(frame, w, h)
        if self.t0 is None:
            self.t0 = frame.ts
        self.trace.append((frame.ts - self.t0, self.stats.current_in_frame))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--gt", required=True)
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--realtime", action="store_true", help="play at native speed (drop frames under load)")
    ap.add_argument("--imgsz", type=int)
    ap.add_argument("--out", help="write metrics JSON here")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("people_counter.pipeline").setLevel(logging.WARNING)

    gt = json.loads(Path(args.gt).read_text(encoding="utf-8"))
    raw = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    tmp = Path(tempfile.mkdtemp(prefix="pc-eval-"))
    raw["base_dir"] = ROOT
    raw["storage"]["db_path"] = str(tmp / "eval.db")
    raw["source"]["realtime"] = args.realtime
    raw["counting"]["mode"] = "line"
    raw["counting"]["line"] = gt["line"]
    raw["counting"]["anchor"] = gt["anchor"]
    if args.imgsz:
        raw["models"]["detector"]["imgsz"] = args.imgsz
    cfg = AppConfig.model_validate(raw)

    stop = threading.Event()
    storage = Storage(cfg.resolve(cfg.storage.db_path))
    source = create_source(cfg.source, args.video, stop)
    p = RecordingPipeline(cfg, source, storage)
    t_start = time.perf_counter()
    p.start()
    p.wait()
    wall = time.perf_counter() - t_start
    p.stop()
    snap = p.stats.snapshot()
    tracks = [
        {k: e[k] for k in ("track_id", "first_seen", "last_seen", "direction", "age", "age_confidence",
                           "age_group", "n_age_samples", "confirmed", "gender", "male_prob")}
        for e in storage.events(limit=5000)
    ]  # fmt: skip
    storage.close()

    # Per-second "people in frame" accuracy, skipping +-1 s around every enter/leave (ambiguous).
    def gt_count(t: float) -> int:
        return sum(1 for q in gt["people"] if q["visible_s"][0] <= t <= q["visible_s"][1])

    edges = [e for q in gt["people"] for e in q["visible_s"]]
    duration = p.trace[-1][0] if p.trace else 0
    checked = correct = 0
    for sec in range(int(duration) + 1):
        if any(abs(sec - e) <= 1 for e in edges):
            continue
        samples = [n for t, n in p.trace if sec - 0.05 <= t <= sec + 0.15]
        if not samples:
            continue
        checked += 1
        correct += samples[0] == gt_count(sec)

    exp = gt["expected"]
    metrics = {
        "video": gt["video"],
        "duration_s": round(duration, 1),
        "mode": "realtime" if args.realtime else "max-throughput",
        "imgsz": cfg.models.detector.imgsz,
        "processed_frames": p.processed,
        "wall_s": round(wall, 1),
        "processing_fps": round(p.processed / wall, 1),
        "detect_ms_ema": round((p._detect_ema or 0) * 1000, 1),
        "dropped_frames": p.queue.dropped,
        "unique_people": {"auto": snap["unique_people"], "manual": exp["unique_people"]},
        "ins": {"auto": snap["ins"], "manual": exp["ins"]},
        "outs": {"auto": snap["outs"], "manual": exp["outs"]},
        "in_frame_accuracy": {"seconds_checked": checked, "correct": correct,
                              "accuracy": round(correct / checked, 3) if checked else None},
        "age": {"confirmed": snap["age_confirmed"], "mean_age": snap["mean_age"],
                "distribution": snap["age_distribution"]},
        "tracks": tracks,
    }  # fmt: skip
    text = json.dumps(metrics, ensure_ascii=False, indent=2)
    log.info("Результат:\n%s", text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
