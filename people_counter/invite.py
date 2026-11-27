"""Invite token (persisted across restarts) and QR codes for the phone."""

from __future__ import annotations

import io
import json
import logging
import secrets
from pathlib import Path

import segno

log = logging.getLogger(__name__)


def load_token(data_dir: Path, rotate: bool = False) -> str:
    path = data_dir / "secret.json"
    data_dir.mkdir(parents=True, exist_ok=True)
    if path.exists() and not rotate:
        try:
            return json.loads(path.read_text(encoding="utf-8"))["token"]
        except (KeyError, ValueError):
            log.warning("Файл %s повреждён — создаю новый токен", path)
    token = secrets.token_urlsafe(18)
    path.write_text(json.dumps({"token": token}), encoding="utf-8")
    if rotate:
        log.warning("Токен приглашения перевыпущен — старые QR-коды больше не действуют")
    return token


def qr_svg(url: str, scale: int = 6) -> str:
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=scale, border=2, xmldecl=False, svgns=True)
    return buf.getvalue().decode()


def qr_terminal(url: str) -> str:
    """Compact text QR (two modules per character) for the log.

    Terminals are usually dark, so *light* modules are drawn as blocks (scanners need dark-on-light).
    """
    q = segno.make(url, error="l")
    rows = [[not v for v in row] for row in q.matrix_iter(scale=1, border=2)]
    if len(rows) % 2:
        rows.append([True] * len(rows[0]))
    out = []
    for top, bottom in zip(rows[0::2], rows[1::2], strict=True):
        line = []
        for t, b in zip(top, bottom, strict=True):
            line.append("█" if t and b else "▀" if t else "▄" if b else " ")
        out.append("".join(line))
    return "\n".join(out)
