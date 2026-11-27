"""CLI: python -m people_counter --config config.yaml [--headless] [--source ...]."""

from __future__ import annotations

import argparse
import atexit
import contextlib
import logging
import signal
import sys
import threading
import time
import webbrowser
from pathlib import Path

from .config import AppConfig, load_config

log = logging.getLogger("people_counter")


def setup_logging(cfg: AppConfig) -> None:
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if cfg.logging.file:
        path = cfg.resolve(cfg.logging.file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(path, encoding="utf-8"))
    logging.basicConfig(
        level=getattr(logging, cfg.logging.level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    for noisy in ("ultralytics", "uvicorn.error", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="people_counter", description="Подсчёт людей и оценка возраста по видео")
    p.add_argument("--config", default="config.yaml", help="путь к config.yaml")
    p.add_argument(
        "--source",
        help="источник: mobile | 0 | rtsp://... | video.mp4 | папка с записями (E:\\DCIM) | none (только дашборд)",
    )
    p.add_argument("--camera", help="имя камеры для записей с карты памяти (по умолчанию source.camera_name)")
    p.add_argument(
        "--delete-processed",
        action="store_true",
        help="после обработки удалить обработанные видео из папки (приватность: записи с лицами не хранятся)",
    )
    p.add_argument("--headless", action="store_true", help="без окна предпросмотра OpenCV")
    p.add_argument("--debug-save", action="store_true", help="сохранять аннотированные кадры на диск (отладка)")
    p.add_argument("--no-api", action="store_true", help="не запускать веб-сервер / API")
    p.add_argument(
        "--rotate-token", action="store_true", help="перевыпустить токен приглашения (старые QR перестанут работать)"
    )
    p.add_argument("--open-invite", action="store_true", help="открыть страницу с QR-кодом в браузере ноутбука")
    p.add_argument("--open-dashboard", action="store_true", help="открыть дашборд в браузере ноутбука")
    return p.parse_args(argv)


def _install_windows_close_handler(shutdown: callable) -> None:  # type: ignore[valid-type]
    """Console close / logoff / shutdown: finish saving before Windows kills the process (~5 s)."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

    def handler(ctrl_type: int) -> bool:
        if ctrl_type in (2, 5, 6):  # CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT
            log.warning("Получен сигнал завершения Windows (%d) — сохраняю данные", ctrl_type)
            shutdown()
            return True
        return False  # Ctrl+C / Ctrl+Break: default Python handling (KeyboardInterrupt / SIGINT)

    cb = handler_type(handler)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(cb, True)
    _install_windows_close_handler._keep = cb  # type: ignore[attr-defined]  # keep callback alive


def run(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    setup_logging(cfg)
    uri = args.source if args.source is not None else cfg.source.uri
    if args.source is not None:
        cfg.source.uri = uri
    if args.camera:
        cfg.source.camera_name = args.camera
    viewer_only = uri.strip().lower() == "none"

    from .api import AppState, create_app
    from .certs import ca_fingerprint, ensure_server_cert, lan_ip, local_ips
    from .invite import load_token, qr_terminal
    from .location import Fix, LocationService
    from .pipeline import Pipeline
    from .server import ApiServer, CaServer
    from .storage import Storage
    from .video_source import FolderSource, create_source

    stop = threading.Event()
    storage = Storage(cfg.resolve(cfg.storage.db_path))

    def on_new_point(f: Fix) -> int | None:
        if storage.session_id is None:
            return None
        return storage.add_location(f.ts, f.lat, f.lon, f.accuracy_m, f.provider)

    location = LocationService(cfg.location, on_new_point)
    pipeline: Pipeline | None = None
    source = None
    if viewer_only:
        log.info("Режим просмотра: обработка не запускается, доступен только дашборд")
    else:
        source = create_source(cfg.source, uri, stop, cfg.resolve(cfg.server.data_dir))
        log.info("Загрузка моделей…")
        pipeline = Pipeline(cfg, source, storage, location, debug_save=args.debug_save)

    api: ApiServer | None = None
    ca: CaServer | None = None
    if cfg.server.enabled and not args.no_api:
        data_dir = cfg.resolve(cfg.server.data_dir)
        token = load_token(data_dir, rotate=args.rotate_token)
        public = lan_ip() if cfg.server.public_host == "auto" else cfg.server.public_host
        host = "0.0.0.0" if cfg.server.host == "auto" else cfg.server.host  # noqa: S104 — token-protected
        scheme = "https" if cfg.server.https else "http"
        state = AppState(cfg, storage, token, pipeline, location)
        state.app_url = f"{scheme}://{public}:{cfg.server.port}/?t={token}"
        certfile = keyfile = None
        if cfg.server.https:
            certfile, keyfile, ca_path = ensure_server_cert(data_dir, sorted({*local_ips(), public}))
            # fp + ca: the Android app fetches ca.crt over HTTP and pins it by this fingerprint.
            state.app_url += f"&ca={cfg.server.ca_http_port}&fp={ca_fingerprint(ca_path)}"
            ca = CaServer(host, cfg.server.ca_http_port, ca_path, state.app_url)
            state.ca_url = f"http://{public}:{cfg.server.ca_http_port}/ca.crt"
        api = ApiServer(create_app(state), host, cfg.server.port, certfile, keyfile)

    def shutdown() -> None:
        with _shutdown_lock:
            if _done.is_set():
                return
            stop.set()
            if pipeline is not None:
                pipeline.stop()
            if args.delete_processed and isinstance(source, FolderSource):
                for p in source.done_files:  # only files read to the end and already saved to the DB
                    with contextlib.suppress(OSError):
                        p.unlink()
                log.info("Удалено обработанных видео: %d", len(source.done_files))
            location.stop()
            if api:
                api.stop()
            if ca:
                ca.stop()
            storage.close()
            _done.set()
            log.info("Данные сохранены, работа завершена")

    _shutdown_lock = threading.Lock()
    _done = threading.Event()
    atexit.register(shutdown)
    _install_windows_close_handler(shutdown)
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda *_: stop.set())

    if pipeline is not None:
        pipeline.start()
    location.start()
    if api:
        api.start()
        if ca:
            ca.start()
        invite_local = f"{'https' if cfg.server.https else 'http'}://localhost:{cfg.server.port}/invite"
        log.info("Дашборд: %s", state.app_url.split("?")[0])
        log.info("Приглашение (QR) на ноутбуке: %s", invite_local)
        log.info("Отсканируйте телефоном (Android, Chrome):\n%s\n%s", qr_terminal(state.app_url), state.app_url)
        if args.open_invite:
            webbrowser.open(invite_local)
        if args.open_dashboard:
            webbrowser.open(invite_local.rsplit("/", 1)[0] + "/")

    try:
        if pipeline is None:
            while not stop.is_set():  # viewer: until Ctrl+C / window closed
                time.sleep(0.2)
        elif args.headless:
            while not stop.is_set() and not pipeline.finished.is_set():
                time.sleep(0.2)
        else:
            from .preview import run_preview

            run_preview(pipeline, cfg.preview.window_name, cfg.preview.max_width, stop)
    except KeyboardInterrupt:
        pass
    finally:
        shutdown()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not Path(args.config).exists():
        logging.basicConfig(level=logging.ERROR)
        log.error("Файл конфигурации не найден: %s", args.config)
        return 2
    return run(args)
