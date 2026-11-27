"""Per-track age aggregation (confidence-weighted median) and session statistics."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .config import age_group_for, age_group_labels


def weighted_median(values: Sequence[float], weights: Sequence[float]) -> float:
    if not values:
        raise ValueError("weighted_median of empty sequence")
    pairs = sorted(zip(values, weights, strict=True))
    total = sum(w for _, w in pairs)
    if total <= 0:
        raise ValueError("weights must sum to a positive number")
    half = total / 2
    acc = 0.0
    for i, (v, w) in enumerate(pairs):
        acc += w
        if acc > half:
            return v
        if acc == half:
            # Exactly on the boundary: average with the next value (classic median behaviour).
            return (v + pairs[i + 1][0]) / 2 if i + 1 < len(pairs) else v
    return pairs[-1][0]


GENDERS = ("M", "F")


@dataclass
class AgeEstimate:
    age: float
    confidence: float
    n_samples: int
    confirmed: bool
    group: str
    male_prob: float | None = None  # confidence-weighted mean P(male); None if the model gave none
    gender: str | None = None  # "M" / "F" only when confirmed and the model is sure enough


class TrackAgeAggregator:
    """Collects per-frame predictions for one track; final age = confidence-weighted median,
    gender = confidence-weighted mean of P(male), decided only if far enough from 0.5."""

    def __init__(
        self,
        min_confidence: float,
        confirm_k: int,
        max_samples: int,
        groups: list[int],
        gender_min_margin: float = 0.2,
    ):
        self.min_confidence = min_confidence
        self.confirm_k = confirm_k
        self.max_samples = max_samples
        self.groups = groups
        self.gender_min_margin = gender_min_margin
        self.ages: list[float] = []
        self.confs: list[float] = []
        self.male: list[tuple[float, float]] = []  # (P(male), confidence)
        self.last_ts = float("-inf")

    @property
    def n(self) -> int:
        return len(self.ages)

    @property
    def wants_more(self) -> bool:
        return self.n < self.max_samples

    @property
    def confirmed(self) -> bool:
        return self.n >= self.confirm_k

    def add(self, age: float, confidence: float, ts: float, male_prob: float | None = None) -> bool:
        if confidence < self.min_confidence or not self.wants_more:
            return False
        self.ages.append(float(age))
        self.confs.append(float(confidence))
        if male_prob is not None:
            self.male.append((min(1.0, max(0.0, float(male_prob))), float(confidence)))
        self.last_ts = ts
        return True

    def estimate(self) -> AgeEstimate | None:
        if not self.ages:
            return None
        age = weighted_median(self.ages, self.confs)
        conf = sum(self.confs) / len(self.confs)
        male_prob = gender = None
        wsum = sum(w for _, w in self.male)
        if wsum > 0:
            male_prob = sum(p * w for p, w in self.male) / wsum
            if self.confirmed and abs(2 * male_prob - 1) >= self.gender_min_margin:
                gender = "M" if male_prob > 0.5 else "F"
        return AgeEstimate(age, conf, self.n, self.confirmed, age_group_for(age, self.groups), male_prob, gender)


def hour_key(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:00:00Z")


@dataclass
class _TrackStat:
    first_seen: float
    age: float | None = None
    group: str | None = None
    gender: str | None = None


@dataclass
class _Hour:
    unique: int = 0
    ins: int = 0
    outs: int = 0
    groups: dict[str, int] = field(default_factory=dict)
    age_sum: float = 0.0
    age_n: int = 0
    genders: dict[str, int] = field(default_factory=dict)


class StatsAggregator:
    """Live statistics for the current session. Thread-safe."""

    def __init__(self, groups: list[int]):
        self.groups = groups
        self.labels = age_group_labels(groups)
        self._lock = threading.Lock()
        self.current_in_frame = 0
        self.tracks: dict[int, _TrackStat] = {}
        self.crossings: list[tuple[float, str]] = []

    def set_current(self, n: int) -> None:
        with self._lock:
            self.current_in_frame = n

    def add_unique(self, track_id: int, first_seen: float) -> None:
        with self._lock:
            self.tracks.setdefault(track_id, _TrackStat(first_seen))

    def add_crossing(self, direction: str, ts: float) -> None:
        with self._lock:
            self.crossings.append((ts, direction))

    def set_age(self, track_id: int, est: AgeEstimate) -> None:
        """Only confirmed estimates participate in the distribution."""
        with self._lock:
            st = self.tracks.get(track_id)
            if st is None or not est.confirmed:
                return
            st.age, st.group, st.gender = est.age, est.group, est.gender

    def counters(self) -> dict:
        """Cheap per-frame counters (no hourly breakdown)."""
        with self._lock:
            ins = sum(1 for _, d in self.crossings if d == "in")
            return {
                "current_in_frame": self.current_in_frame,
                "unique_people": len(self.tracks),
                "ins": ins,
                "outs": len(self.crossings) - ins,
            }

    def snapshot(self) -> dict:
        with self._lock:
            dist = dict.fromkeys(self.labels, 0)
            gdist = dict.fromkeys(GENDERS, 0)
            ages = []
            hours: dict[str, _Hour] = {}
            for st in self.tracks.values():
                h = hours.setdefault(hour_key(st.first_seen), _Hour())
                h.unique += 1
                if st.gender in gdist:
                    gdist[st.gender] += 1
                    h.genders[st.gender] = h.genders.get(st.gender, 0) + 1
                if st.group is not None and st.age is not None:
                    dist[st.group] += 1
                    ages.append(st.age)
                    h.groups[st.group] = h.groups.get(st.group, 0) + 1
                    h.age_sum += st.age
                    h.age_n += 1
            ins = outs = 0
            for ts, d in self.crossings:
                h = hours.setdefault(hour_key(ts), _Hour())
                if d == "in":
                    ins += 1
                    h.ins += 1
                else:
                    outs += 1
                    h.outs += 1
            return {
                "current_in_frame": self.current_in_frame,
                "unique_people": len(self.tracks),
                "ins": ins,
                "outs": outs,
                "age_confirmed": len(ages),
                "mean_age": round(sum(ages) / len(ages), 1) if ages else None,
                "age_distribution": dist,
                "gender_distribution": gdist,
                "hourly": [
                    {
                        "hour": k,
                        "unique_people": v.unique,
                        "ins": v.ins,
                        "outs": v.outs,
                        "age_distribution": {lbl: v.groups.get(lbl, 0) for lbl in self.labels},
                        "mean_age": round(v.age_sum / v.age_n, 1) if v.age_n else None,
                        "male": v.genders.get("M", 0),
                        "female": v.genders.get("F", 0),
                    }
                    for k, v in sorted(hours.items())
                ],
            }
