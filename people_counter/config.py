"""Configuration loading and validation (config.yaml -> pydantic models)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

Point = tuple[float, float]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceConfig(_Strict):
    uri: str
    realtime: bool
    width: int
    height: int
    reconnect_delay_s: float
    loop: bool
    camera_name: str  # label stored in the DB (sd:<name>), e.g. kamera1
    process_fps: float  # memory-card folders: frames per second actually analysed
    video_extensions: list[str]


class DetectorModelConfig(_Strict):
    weights: str
    format: Literal["onnx", "pt"]
    imgsz: int
    device: str


class DownloadableModel(_Strict):
    path: str
    url: str
    archive_member: str | None = None


class AgeModelConfig(DownloadableModel):
    backend: str


class ModelsConfig(_Strict):
    dir: str
    detector: DetectorModelConfig
    face_detector: DownloadableModel
    age: AgeModelConfig


class DetectionConfig(_Strict):
    conf: float = Field(ge=0, le=1)
    iou: float = Field(ge=0, le=1)
    person_class_id: int
    min_box_height_px: int
    min_aspect_ratio: float  # box height / width; people are taller than wide, cars are not
    max_aspect_ratio: float
    ignore_zones: list[list[Point]]  # normalized polygons; detections centred inside are dropped


class TrackerConfig(_Strict):
    track_high_thresh: float
    track_low_thresh: float
    new_track_thresh: float
    track_buffer: int
    match_thresh: float
    fuse_score: bool
    min_hits_to_count: int
    min_mean_conf_to_count: float
    remove_after_s: float


class CountingConfig(_Strict):
    mode: Literal["line", "zone"]
    anchor: Literal["bottom", "center"]
    line: list[Point]
    in_direction: Literal["neg_to_pos", "pos_to_neg"]
    hysteresis_px: float
    cooldown_s: float
    zone: list[Point]
    zone_min_frames: int

    @field_validator("line")
    @classmethod
    def _two_points(cls, v: list[Point]) -> list[Point]:
        if len(v) != 2:
            raise ValueError("counting.line must contain exactly two points")
        return v

    @field_validator("zone")
    @classmethod
    def _polygon(cls, v: list[Point]) -> list[Point]:
        if len(v) < 3:
            raise ValueError("counting.zone must contain at least three points")
        return v


class FaceConfig(_Strict):
    search_top_fraction: float = Field(gt=0, le=1)
    min_person_height_px: int
    score_threshold: float
    nms_threshold: float
    min_size_px: int
    good_size_px: int
    min_frontal: float
    min_sharpness: float  # variance of Laplacian on a 64x64 face crop; blurred faces are skipped


class AgeConfig(_Strict):
    min_confidence: float
    confirm_k: int = Field(ge=1)
    max_samples: int = Field(ge=1)
    interval_s: float
    max_faces_per_frame: int = Field(ge=1)
    flip_tta: bool  # also predict on the mirrored face and average
    calibration_scale: float  # final age = scale * raw + offset (fit on people of known age)
    calibration_offset: float
    groups: list[int]
    # Gender from the same model: confidence-weighted mean P(male) over the track's estimates.
    gender_enabled: bool = True
    gender_min_margin: float = Field(0.2, ge=0.0, lt=1.0)  # |2*P(male)-1| below this -> "unknown"

    @field_validator("groups")
    @classmethod
    def _sorted(cls, v: list[int]) -> list[int]:
        if not v or v[0] != 0 or sorted(set(v)) != v:
            raise ValueError("age.groups must be strictly increasing and start with 0")
        return v


class PerformanceConfig(_Strict):
    target_fps: float
    queue_size: int = Field(ge=1)
    detect_every_n: int = Field(ge=1)
    max_detect_every_n: int = Field(ge=1)
    adapt: bool
    adapt_window_s: float
    log_interval_s: float
    onnx_threads: int


class StorageConfig(_Strict):
    db_path: str
    flush_interval_s: float


class StaticLocation(_Strict):
    lat: float | None
    lon: float | None


class LocationConfig(_Strict):
    providers: list[Literal["mobile", "windows", "static"]]
    static: StaticLocation
    update_interval_s: float
    min_move_m: float
    round_decimals: int
    max_accuracy_m: float
    stale_after_s: float


class ServerConfig(_Strict):
    enabled: bool
    host: str
    port: int
    https: bool
    ca_http_port: int
    public_host: str
    trust_localhost: bool
    data_dir: str


class MobileConfig(_Strict):
    send_fps: float
    send_width: int
    jpeg_quality: float
    max_in_flight: int
    sync_interval_s: float
    frame_timeout_s: float
    max_clients: int


class DashboardConfig(_Strict):
    map_enabled: bool
    map_tile_url: str
    history_hours: int
    events_page_size: int


class PreviewConfig(_Strict):
    window_name: str
    max_width: int


class DebugConfig(_Strict):
    save_dir: str
    every_s: float
    max_files: int


class LoggingConfig(_Strict):
    level: str
    file: str | None


class AppConfig(_Strict):
    source: SourceConfig
    models: ModelsConfig
    detection: DetectionConfig
    tracker: TrackerConfig
    counting: CountingConfig
    face: FaceConfig
    age: AgeConfig
    performance: PerformanceConfig
    storage: StorageConfig
    location: LocationConfig
    server: ServerConfig
    mobile: MobileConfig
    dashboard: DashboardConfig
    preview: PreviewConfig
    debug: DebugConfig
    logging: LoggingConfig

    # Directory of the config file; relative paths are resolved against it.
    base_dir: Path = Path(".")

    def resolve(self, path: str) -> Path:
        p = Path(path)
        return p if p.is_absolute() else (self.base_dir / p).resolve()

    @property
    def is_mobile(self) -> bool:
        return self.source.uri.strip().lower() == "mobile"


def load_config(path: str | Path) -> AppConfig:
    path = Path(path)
    with path.open(encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    raw["base_dir"] = path.resolve().parent
    return AppConfig.model_validate(raw)


def age_group_labels(bounds: list[int]) -> list[str]:
    labels = []
    for i, lo in enumerate(bounds):
        if i + 1 < len(bounds):
            labels.append(f"{lo}-{bounds[i + 1] - 1}")
        else:
            labels.append(f"{lo}+")
    return labels


def age_group_for(age: float, bounds: list[int]) -> str:
    labels = age_group_labels(bounds)
    idx = 0
    for i, lo in enumerate(bounds):
        if age >= lo:
            idx = i
    return labels[idx]
