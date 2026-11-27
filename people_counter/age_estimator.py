"""Face search inside a person bbox and age estimation behind a swappable interface.

No identity recognition is performed: only the age and gender heads of InsightFace genderage.onnx
are used (an approximate demographic estimate), no face embeddings are computed or stored.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import cv2
import numpy as np

from .config import AppConfig, FaceConfig
from .models import ensure_model_file

log = logging.getLogger(__name__)


@dataclass
class Face:
    """Face found in full-frame coordinates."""

    box: tuple[float, float, float, float]  # x1, y1, x2, y2
    landmarks: np.ndarray  # (5, 2): right eye, left eye, nose, right mouth, left mouth
    score: float
    quality: float  # 0..1 = score * size_factor * sqrt(frontal_factor)


@dataclass
class AgePrediction:
    age: float
    confidence: float
    male_prob: float | None = None  # P(male) 0..1, None when the model has no gender output


@runtime_checkable
class AgeEstimator(Protocol):
    """Replaceable age model. Return None when no reliable estimate is possible — never guess."""

    def predict(self, frame: np.ndarray, face: Face) -> AgePrediction | None: ...


class FaceFinder:
    """OpenCV YuNet face detector applied to the upper part of a person bbox."""

    def __init__(self, model_path: Path, cfg: FaceConfig):
        self.cfg = cfg
        self.det = cv2.FaceDetectorYN.create(str(model_path), "", (320, 320), cfg.score_threshold, cfg.nms_threshold, 5)

    def find(self, frame: np.ndarray, person_box: tuple[float, float, float, float]) -> Face | None:
        x1, y1, x2, y2 = (round(v) for v in person_box)
        H, W = frame.shape[:2]
        x1, y1, x2, y2 = max(0, x1), max(0, y1), min(W, x2), min(H, y2)
        if y2 - y1 < self.cfg.min_person_height_px or x2 - x1 < self.cfg.min_size_px:
            return None
        sy2 = y1 + max(self.cfg.min_size_px, int((y2 - y1) * self.cfg.search_top_fraction))
        crop = frame[y1:sy2, x1:x2]
        ch, cw = crop.shape[:2]
        if ch < self.cfg.min_size_px or cw < self.cfg.min_size_px:
            return None
        self.det.setInputSize((cw, ch))
        _, faces = self.det.detect(crop)
        if faces is None or len(faces) == 0:
            return None
        best = max(faces, key=lambda f: f[14])
        fx, fy, fw, fh = best[:4]
        score = float(best[14])
        size = min(fw, fh)
        if score < self.cfg.score_threshold or size < self.cfg.min_size_px:
            return None
        lm = best[4:14].reshape(5, 2).astype(np.float32)
        frontal = frontal_factor(lm)
        if frontal < self.cfg.min_frontal:
            return None
        face_px = crop[max(0, int(fy)) : int(fy + fh), max(0, int(fx)) : int(fx + fw)]
        if sharpness(face_px) < self.cfg.min_sharpness:
            return None  # motion blur / out of focus: age from such a face is unreliable
        size_factor = min(1.0, size / self.cfg.good_size_px)
        lm_full = lm + np.array([x1, y1], np.float32)
        box = (x1 + float(fx), y1 + float(fy), x1 + float(fx + fw), y1 + float(fy + fh))
        # sqrt: a 3/4 view still gives a usable estimate, it just weighs less in the median.
        return Face(box, lm_full, score, score * size_factor * float(np.sqrt(frontal)))


def sharpness(face_bgr: np.ndarray) -> float:
    """Variance of the Laplacian on a 64x64 grayscale face (size-independent focus measure)."""
    if face_bgr.size == 0:
        return 0.0
    g = cv2.cvtColor(cv2.resize(face_bgr, (64, 64), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(g, cv2.CV_64F).var())


def frontal_factor(lm: np.ndarray) -> float:
    """1.0 for a frontal face; drops as the nose moves towards one eye (head turned)."""
    re, le, nose = lm[0], lm[1], lm[2]
    d1 = abs(nose[0] - re[0])
    d2 = abs(le[0] - nose[0])
    if d1 + d2 <= 1e-6:
        return 0.0
    # Nose outside the eye span = strong profile.
    if not (min(re[0], le[0]) <= nose[0] <= max(re[0], le[0])):
        return 0.0
    return float(1.0 - abs(d1 - d2) / (d1 + d2))


class InsightFaceGenderAge:
    """InsightFace genderage.onnx (96x96). Outputs [female, male, age/100] (insightface: argmax 1 = "M").

    The model itself has no confidence output, so confidence = face quality from FaceFinder
    (detector score x size factor x frontality).
    """

    def __init__(self, model_path: Path, threads: int, flip_tta: bool = False):
        import onnx
        import onnxruntime as ort

        # Same normalisation detection as insightface.model_zoo.attribute.Attribute.
        graph = onnx.load(str(model_path)).graph
        ops = [n.op_type for n in graph.node[:8]]
        if "Sub" in ops and "Mul" in ops:
            self.mean, self.std = 0.0, 1.0
        else:
            self.mean, self.std = 127.5, 128.0
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, threads // 2)
        self.session = ort.InferenceSession(str(model_path), opts, providers=["CPUExecutionProvider"])
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.size = int(inp.shape[2]) if isinstance(inp.shape[2], int) else 96
        self.flip_tta = flip_tta

    def predict(self, frame: np.ndarray, face: Face) -> AgePrediction | None:
        x1, y1, x2, y2 = face.box
        w, h = x2 - x1, y2 - y1
        if w <= 1 or h <= 1:
            return None
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        s = self.size / (max(w, h) * 1.5)
        M = np.array([[s, 0, self.size / 2 - cx * s], [0, s, self.size / 2 - cy * s]], dtype=np.float32)
        aligned = cv2.warpAffine(frame, M, (self.size, self.size), borderValue=0.0)
        crops = [aligned, cv2.flip(aligned, 1)] if self.flip_tta else [aligned]
        blob = cv2.dnn.blobFromImages(crops, 1.0 / self.std, (self.size, self.size), (self.mean,) * 3, swapRB=True)
        preds = self.session.run(None, {self.input_name: blob})[0]
        age = float(np.mean(preds[:, 2]) * 100.0)
        if not (0.0 <= age <= 110.0):
            return None
        return AgePrediction(age=age, confidence=face.quality, male_prob=male_probability(preds[:, :2]))


def male_probability(gender_out: np.ndarray) -> float:
    """Mean P(male) over TTA rows of [female, male]; applies softmax if the outputs are raw logits."""
    g = np.asarray(gender_out, np.float64).reshape(-1, 2)
    is_prob = np.all((g >= 0) & (g <= 1)) and np.allclose(g.sum(axis=1), 1.0, atol=1e-3)
    if not is_prob:
        e = np.exp(g - g.max(axis=1, keepdims=True))
        g = e / e.sum(axis=1, keepdims=True)
    return float(np.mean(g[:, 1]))


class GenderDisabled:
    """Wraps any AgeEstimator and drops the gender part (age.gender_enabled: false)."""

    def __init__(self, inner: AgeEstimator):
        self.inner = inner

    def predict(self, frame: np.ndarray, face: Face) -> AgePrediction | None:
        p = self.inner.predict(frame, face)
        return None if p is None else AgePrediction(p.age, p.confidence, None)


class CalibratedAgeEstimator:
    """Wraps any AgeEstimator: age = scale * raw + offset (linear correction fit on known ages)."""

    def __init__(self, inner: AgeEstimator, scale: float, offset: float):
        self.inner, self.scale, self.offset = inner, scale, offset

    def predict(self, frame: np.ndarray, face: Face) -> AgePrediction | None:
        p = self.inner.predict(frame, face)
        if p is None:
            return None
        age = min(110.0, max(0.0, self.scale * p.age + self.offset))
        return AgePrediction(age=age, confidence=p.confidence, male_prob=p.male_prob)


_BACKENDS = {"insightface_genderage": InsightFaceGenderAge}


def create_face_finder(cfg: AppConfig) -> FaceFinder:
    m = cfg.models.face_detector
    path = ensure_model_file(cfg.resolve(m.path), m.url, m.archive_member)
    return FaceFinder(path, cfg.face)


def create_age_estimator(cfg: AppConfig) -> AgeEstimator:
    m = cfg.models.age
    if m.backend not in _BACKENDS:
        raise ValueError(f"Неизвестный age.backend: {m.backend}. Доступны: {', '.join(_BACKENDS)}")
    path = ensure_model_file(cfg.resolve(m.path), m.url, m.archive_member)
    est: AgeEstimator = _BACKENDS[m.backend](path, cfg.performance.onnx_threads, cfg.age.flip_tta)
    log.info("Оценщик возраста: %s (%s, flip_tta=%s)", m.backend, path.name, cfg.age.flip_tta)
    a = cfg.age
    if a.calibration_scale != 1.0 or a.calibration_offset != 0.0:
        est = CalibratedAgeEstimator(est, a.calibration_scale, a.calibration_offset)
        log.info("Калибровка возраста: %.3f × оценка %+.1f", a.calibration_scale, a.calibration_offset)
    if not a.gender_enabled:
        est = GenderDisabled(est)
        log.info("Оценка пола отключена (age.gender_enabled: false)")
    return est
