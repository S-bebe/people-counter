"""Camera (device) geolocation. Location of the camera only — never of people.

Providers, in priority order from config: mobile (browser Geolocation API via WebSocket),
windows (Windows Location Service via WinRT), static (coordinates from config.yaml).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from .config import LocationConfig
from .storage import haversine_m

log = logging.getLogger(__name__)


@dataclass
class Fix:
    lat: float
    lon: float
    accuracy_m: float | None
    provider: str
    ts: float


class LocationService:
    def __init__(self, cfg: LocationConfig, on_new_point: Callable[[Fix], int | None] | None = None):
        self.cfg = cfg
        self.on_new_point = on_new_point
        self._lock = threading.Lock()
        self._fixes: dict[str, Fix] = {}
        self._stored: Fix | None = None
        self.location_id: int | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        st = cfg.static
        if "static" in cfg.providers and st.lat is not None and st.lon is not None:
            self._fixes["static"] = Fix(st.lat, st.lon, None, "static", float("inf"))

    def start(self) -> None:
        if "windows" in self.cfg.providers:
            self._thread = threading.Thread(target=self._windows_loop, name="geo-windows", daemon=True)
            self._thread.start()
        self._maybe_store()

    def stop(self) -> None:
        self._stop.set()

    def update(self, lat: float, lon: float, accuracy_m: float | None, provider: str, ts: float | None = None) -> None:
        if provider not in self.cfg.providers:
            return
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return
        if accuracy_m is not None and accuracy_m > self.cfg.max_accuracy_m:
            log.debug("Точка %s отброшена: точность %.0f м", provider, accuracy_m)
            return
        with self._lock:
            self._fixes[provider] = Fix(lat, lon, accuracy_m, provider, ts or time.time())
        self._maybe_store()

    def current(self, now: float | None = None) -> Fix | None:
        now = now or time.time()
        with self._lock:
            for p in self.cfg.providers:
                f = self._fixes.get(p)
                if f is not None and (p == "static" or now - f.ts <= self.cfg.stale_after_s):
                    return f
        return None

    def _maybe_store(self) -> None:
        f = self.current()
        if f is None:
            return
        d = self.cfg.round_decimals
        lat, lon = round(f.lat, d), round(f.lon, d)
        with self._lock:
            prev = self._stored
            moved = prev is None or haversine_m(prev.lat, prev.lon, lat, lon) >= self.cfg.min_move_m
            if not moved:
                return
            self._stored = Fix(lat, lon, f.accuracy_m, f.provider, time.time())
        log.info("Местоположение камеры: %.4f, %.4f (%s, ±%s м)", lat, lon, f.provider,
                 f"{f.accuracy_m:.0f}" if f.accuracy_m else "?")  # fmt: skip
        if self.on_new_point is not None:
            self.location_id = self.on_new_point(Fix(lat, lon, f.accuracy_m, f.provider, time.time()))

    def snapshot(self) -> dict | None:
        s = self._stored
        if s is None:
            return None
        return {"lat": s.lat, "lon": s.lon, "accuracy_m": s.accuracy_m, "provider": s.provider}

    # ---------- Windows Location Service ----------
    def _windows_loop(self) -> None:
        try:
            from winrt.windows.devices.geolocation import Geolocator
        except ImportError:
            log.warning("winrt-Windows.Devices.Geolocation не установлен — провайдер windows отключён")
            return

        async def once() -> Fix:
            pos = await Geolocator().get_geoposition_async()
            c = pos.coordinate
            p = c.point.position
            return Fix(p.latitude, p.longitude, float(c.accuracy), "windows", time.time())

        warned = False
        while not self._stop.is_set():
            try:
                f = asyncio.run(once())
                self.update(f.lat, f.lon, f.accuracy_m, "windows", f.ts)
                warned = False
            except Exception as e:  # access denied / service disabled / no fix
                if not warned:
                    log.warning(
                        "Геолокация Windows недоступна (%s). Включите «Параметры → Конфиденциальность → "
                        "Расположение» или задайте location.static в config.yaml", e
                    )  # fmt: skip
                    warned = True
            self._stop.wait(self.cfg.update_interval_s)
