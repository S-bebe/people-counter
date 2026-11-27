"""FastAPI: REST (/stats, /events, /locations), phone camera WebSocket, PWA dashboard, invite page."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import AppConfig, age_group_labels
from .invite import qr_svg
from .location import LocationService
from .pipeline import Pipeline
from .storage import Storage, iso
from .video_source import MobileSource

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
_LOCAL = {"127.0.0.1", "::1", "localhost"}


@dataclass
class AppState:
    cfg: AppConfig
    storage: Storage
    token: str
    pipeline: Pipeline | None = None
    location: LocationService | None = None
    app_url: str = ""
    ca_url: str = ""
    mobile_clients: int = 0


def _parse_ts(v: str | None, name: str) -> str | None:
    if not v:
        return None
    try:
        d = datetime.fromisoformat(v)
    except ValueError as e:
        raise HTTPException(422, f"{name}: ожидается ISO-8601, например 2026-11-20T10:00:00Z") from e
    if d.tzinfo is None:
        d = d.astimezone()  # naive = local time of the laptop
    return iso(d.astimezone(UTC).timestamp())


def _parse_near(near: str | None) -> tuple[float, float] | None:
    if not near:
        return None
    try:
        lat, lon = (float(x) for x in near.split(","))
    except ValueError as e:
        raise HTTPException(422, "near: ожидается 'lat,lon'") from e
    return lat, lon


def create_app(state: AppState) -> FastAPI:
    app = FastAPI(title="People Counter", version="1.0", docs_url="/docs", redoc_url=None)
    cfg = state.cfg

    def is_local(host: str | None) -> bool:
        return cfg.server.trust_localhost and (host or "") in _LOCAL

    def check_token(given: str | None, host: str | None) -> bool:
        return is_local(host) or (given is not None and secrets.compare_digest(given, state.token))

    def auth(request: Request) -> None:
        given = request.headers.get("x-token") or request.query_params.get("t")
        if not check_token(given, request.client.host if request.client else None):
            raise HTTPException(401, "Нужен токен приглашения: отсканируйте QR-код на ноутбуке")

    def location_filter(near: str | None, radius_m: float) -> list[int] | None:
        p = _parse_near(near)
        return None if p is None else state.storage.location_ids_near(p[0], p[1], radius_m)

    # ---------- REST ----------
    @app.get("/stats", dependencies=[Depends(auth)])
    def stats(
        from_: str | None = Query(None, alias="from"),
        to: str | None = None,
        near: str | None = None,
        radius_m: float = 200.0,
    ) -> JSONResponse:
        f, t = _parse_ts(from_, "from"), _parse_ts(to, "to")
        loc_ids = location_filter(near, radius_m)
        p = state.pipeline
        return JSONResponse(
            {
                "server_time": iso(time.time()),
                "source": p.source.describe() if p else None,
                "session_id": state.storage.session_id,
                "age_groups": age_group_labels(cfg.age.groups),
                "live": p.stats.snapshot() if p else None,
                "fps": round(p.fps, 1) if p else None,
                "location": state.location.snapshot() if state.location else None,
                "totals": state.storage.totals(f, t, loc_ids),
                "hourly": state.storage.hourly(f, t),
            }
        )

    @app.get("/events", dependencies=[Depends(auth)])
    def events(
        from_: str | None = Query(None, alias="from"),
        to: str | None = None,
        updated_since: str | None = None,
        near: str | None = None,
        radius_m: float = 200.0,
        limit: int = Query(200, ge=1, le=5000),
        offset: int = Query(0, ge=0),
    ) -> JSONResponse:
        rows = state.storage.events(
            _parse_ts(from_, "from"),
            _parse_ts(to, "to"),
            _parse_ts(updated_since, "updated_since"),
            location_filter(near, radius_m),
            limit,
            offset,
        )
        return JSONResponse({"count": len(rows), "events": rows})

    @app.get("/locations", dependencies=[Depends(auth)])
    def locations() -> JSONResponse:
        return JSONResponse(
            {"locations": state.storage.locations(), "current": state.location.snapshot() if state.location else None}
        )

    @app.get("/client-config", dependencies=[Depends(auth)])
    def client_config() -> JSONResponse:
        m, d = cfg.mobile, cfg.dashboard
        return JSONResponse(
            {
                "mobile_source": cfg.is_mobile if state.pipeline is None else state.pipeline.source.kind == "mobile",
                "send_fps": m.send_fps,
                "send_width": m.send_width,
                "jpeg_quality": m.jpeg_quality,
                "max_in_flight": m.max_in_flight,
                "sync_interval_s": m.sync_interval_s,
                "gps_interval_s": cfg.location.update_interval_s,
                "gps_enabled": "mobile" in cfg.location.providers,
                "map_enabled": d.map_enabled,
                "map_tile_url": d.map_tile_url,
                "history_hours": d.history_hours,
                "events_page_size": d.events_page_size,
                "age_groups": age_group_labels(cfg.age.groups),
            }
        )

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    # ---------- pages ----------
    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/sw.js", include_in_schema=False)
    def sw() -> FileResponse:
        return FileResponse(STATIC_DIR / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest() -> FileResponse:
        return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/invite", include_in_schema=False)
    def invite(request: Request) -> HTMLResponse:
        if not is_local(request.client.host if request.client else None):
            raise HTTPException(403, "Страница приглашения доступна только на самом ноутбуке")
        html = (STATIC_DIR / "invite.html").read_text(encoding="utf-8")
        html = (
            html.replace("{{APP_QR}}", qr_svg(state.app_url))
            .replace("{{APP_URL}}", state.app_url)
            .replace("{{CA_QR}}", qr_svg(state.ca_url))
            .replace("{{CA_URL}}", state.ca_url)
        )
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # ---------- phone camera ----------
    @app.websocket("/ws/camera")
    async def ws_camera(ws: WebSocket) -> None:
        host = ws.client.host if ws.client else None
        p = state.pipeline
        # Accept first, then close with an application code: a close *before* accept becomes a bare
        # HTTP 403 and neither browsers nor OkHttp would see why (4401 / 4409 / 4429).
        reject = None
        if not check_token(ws.query_params.get("t"), host):
            reject = 4401
        elif p is None or not isinstance(p.source, MobileSource):
            reject = 4409  # current source is not the phone
        elif state.mobile_clients >= cfg.mobile.max_clients:
            reject = 4429
        await ws.accept()
        if reject is not None or p is None:
            await ws.close(code=reject or 4409)
            return
        state.mobile_clients += 1
        source: MobileSource = p.source
        send_lock = asyncio.Lock()
        log.info("Телефон подключён (%s)", host)

        async def send(obj: dict) -> None:
            async with send_lock:
                await ws.send_text(json.dumps(obj))

        async def sender() -> None:
            last = 0
            while True:
                res = await asyncio.to_thread(p.wait_result, last, 1.0)
                if res is not None:
                    last = res.seq
                    await send(res.to_json())

        await send({"type": "hello", "geometry": p.geometry()})
        task = asyncio.create_task(sender())
        try:
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("bytes"):
                    seq = source.push_jpeg(msg["bytes"])
                    await send({"type": "ack", "seq": seq})
                elif msg.get("text"):
                    _handle_text(msg["text"], p, state.location)
        except WebSocketDisconnect:
            pass
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            state.mobile_clients -= 1
            log.info("Телефон отключён (%s)", host)

    return app


def _handle_text(text: str, p: Pipeline, location: LocationService | None) -> None:
    try:
        m = json.loads(text)
    except ValueError:
        return
    kind = m.get("type")
    if kind == "gps" and location is not None:
        try:
            location.update(float(m["lat"]), float(m["lon"]), float(m["acc"]) if m.get("acc") else None, "mobile")
        except (KeyError, TypeError, ValueError):
            log.debug("Некорректное GPS-сообщение: %s", m)
    elif kind == "line":
        pts = m.get("points")
        if (
            isinstance(pts, list)
            and len(pts) == 2
            and all(isinstance(q, list) and len(q) == 2 and all(0 <= float(v) <= 1 for v in q) for q in pts)
        ):
            p.set_line([(float(a), float(b)) for a, b in pts])
