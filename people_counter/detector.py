"""Person detector: Ultralytics YOLO, exported to ONNX and run with onnxruntime (or PyTorch)."""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .config import AppConfig, DetectionConfig

log = logging.getLogger(__name__)


@dataclass
class Detections:
    xyxy: np.ndarray  # (N, 4) float32, pixel coords
    conf: np.ndarray  # (N,) float32
    cls: np.ndarray  # (N,) float32

    @classmethod
    def empty(cls) -> Detections:
        return cls(np.zeros((0, 4), np.float32), np.zeros(0, np.float32), np.zeros(0, np.float32))

    def __len__(self) -> int:
        return len(self.conf)

    def filter(self, mask: np.ndarray) -> Detections:
        return Detections(self.xyxy[mask], self.conf[mask], self.cls[mask])


def letterbox(img: np.ndarray, size: int, pad_value: int = 114) -> tuple[np.ndarray, float, tuple[int, int]]:
    h, w = img.shape[:2]
    r = min(size / h, size / w)
    nw, nh = round(w * r), round(h * r)
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR) if (nw, nh) != (w, h) else img
    top, left = (size - nh) // 2, (size - nw) // 2
    out = np.full((size, size, 3), pad_value, dtype=np.uint8)
    out[top : top + nh, left : left + nw] = resized
    return out, r, (left, top)


def filter_person_boxes(dets: Detections, w: int, h: int, cfg: DetectionConfig) -> Detections:
    """Drop boxes that cannot be a person: too small, wrong shape (wide = car), or in an ignore zone."""
    if not len(dets):
        return dets
    bw = dets.xyxy[:, 2] - dets.xyxy[:, 0]
    bh = dets.xyxy[:, 3] - dets.xyxy[:, 1]
    ratio = bh / np.maximum(bw, 1.0)
    keep = (bh >= cfg.min_box_height_px) & (ratio >= cfg.min_aspect_ratio) & (ratio <= cfg.max_aspect_ratio)
    for zone in cfg.ignore_zones:
        poly = np.array([(x * w, y * h) for x, y in zone], np.float32)
        for i in np.flatnonzero(keep):
            x1, y1, x2, y2 = dets.xyxy[i]
            if cv2.pointPolygonTest(poly, (float(x1 + x2) / 2, float(y1 + y2) / 2), False) >= 0:
                keep[i] = False
    return dets.filter(keep)


def _export_onnx(weights: Path, onnx_path: Path, imgsz: int) -> Path:
    from ultralytics import YOLO
    from ultralytics.utils.downloads import attempt_download_asset

    weights.parent.mkdir(parents=True, exist_ok=True)
    if not weights.exists():
        log.info("Скачивание весов %s", weights.name)
        downloaded = Path(attempt_download_asset(weights.name))
        if downloaded.resolve() != weights.resolve():
            shutil.move(str(downloaded), weights)
    log.info("Экспорт %s в ONNX (imgsz=%d), это делается один раз", weights.name, imgsz)
    exported = Path(YOLO(str(weights)).export(format="onnx", imgsz=imgsz, simplify=True, dynamic=False))
    shutil.move(str(exported), onnx_path)
    return onnx_path


class PersonDetector:
    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        mcfg = cfg.models.detector
        models_dir = cfg.resolve(cfg.models.dir)
        weights = models_dir / mcfg.weights
        self.imgsz = mcfg.imgsz
        self.conf = cfg.detection.conf
        self.iou = cfg.detection.iou
        self.class_id = cfg.detection.person_class_id
        self.format = mcfg.format
        if self.format == "onnx":
            import onnxruntime as ort

            onnx_path = models_dir / f"{weights.stem}_{self.imgsz}.onnx"
            if not onnx_path.exists():
                _export_onnx(weights, onnx_path, self.imgsz)
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = cfg.performance.onnx_threads
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            self.session = ort.InferenceSession(str(onnx_path), opts, providers=["CPUExecutionProvider"])
            self.input_name = self.session.get_inputs()[0].name
            log.info("Детектор: %s (onnxruntime CPU, %d потоков)", onnx_path.name, opts.intra_op_num_threads)
        else:
            from ultralytics import YOLO

            if not weights.exists():
                from ultralytics.utils.downloads import attempt_download_asset

                weights.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(attempt_download_asset(weights.name)), weights)
            self.model = YOLO(str(weights))
            log.info("Детектор: %s (PyTorch, %s)", weights.name, mcfg.device)

    def detect(self, img: np.ndarray) -> Detections:
        dets = self._detect_onnx(img) if self.format == "onnx" else self._detect_pt(img)
        h, w = img.shape[:2]
        return filter_person_boxes(dets, w, h, self.cfg.detection)

    def _detect_pt(self, img: np.ndarray) -> Detections:
        r = self.model.predict(
            img,
            imgsz=self.imgsz,
            conf=self.conf,
            iou=self.iou,
            classes=[self.class_id],
            device=self.cfg.models.detector.device,
            verbose=False,
        )[0]
        b = r.boxes
        return Detections(
            b.xyxy.cpu().numpy().astype(np.float32),
            b.conf.cpu().numpy().astype(np.float32),
            b.cls.cpu().numpy().astype(np.float32),
        )

    def _detect_onnx(self, img: np.ndarray) -> Detections:
        h, w = img.shape[:2]
        lb, r, (left, top) = letterbox(img, self.imgsz)
        blob = cv2.dnn.blobFromImage(lb, 1 / 255.0, swapRB=True)
        out = self.session.run(None, {self.input_name: blob})[0][0]  # (4 + num_classes, N)
        scores = out[4 + self.class_id]
        keep = scores >= self.conf
        if not np.any(keep):
            return Detections.empty()
        cx, cy, bw, bh = out[0][keep], out[1][keep], out[2][keep], out[3][keep]
        scores = scores[keep]
        x1 = (cx - bw / 2 - left) / r
        y1 = (cy - bh / 2 - top) / r
        x2 = (cx + bw / 2 - left) / r
        y2 = (cy + bh / 2 - top) / r
        boxes = np.stack([x1, y1, x2, y2], axis=1)
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, w)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, h)
        xywh = np.column_stack([boxes[:, 0], boxes[:, 1], boxes[:, 2] - boxes[:, 0], boxes[:, 3] - boxes[:, 1]])
        idx = cv2.dnn.NMSBoxes(xywh.tolist(), scores.tolist(), self.conf, self.iou)
        idx = np.array(idx, dtype=int).reshape(-1)
        return Detections(
            boxes[idx].astype(np.float32),
            scores[idx].astype(np.float32),
            np.full(len(idx), self.class_id, np.float32),
        )
