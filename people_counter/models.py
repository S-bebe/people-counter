"""Model file management: download on first run, extract a single member from an archive."""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

log = logging.getLogger(__name__)


def _download(url: str, dst: Path, attempts: int = 5) -> None:
    """Download with retries; resumes via HTTP Range when the server supports it."""
    for i in range(1, attempts + 1):
        have = dst.stat().st_size if dst.exists() else 0
        req = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
                mode = "ab" if have and resp.status == 206 else "wb"
                with dst.open(mode) as out:
                    shutil.copyfileobj(resp, out, length=1 << 20)
            return
        except (OSError, TimeoutError) as e:
            if i == attempts:
                raise
            log.warning("Загрузка прервана (%s), попытка %d/%d…", e, i + 1, attempts)
            time.sleep(2 * i)


def ensure_model_file(path: Path, url: str, archive_member: str | None = None) -> Path:
    """Download `url` to `path` unless it exists. For archives only `archive_member` is kept."""
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    log.info("Скачивание модели %s из %s", path.name, url)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_file = Path(tmp) / Path(url).name
        _download(url, tmp_file)
        if archive_member:
            with zipfile.ZipFile(tmp_file) as zf:
                member = next((n for n in zf.namelist() if Path(n).name == archive_member), None)
                if member is None:
                    raise FileNotFoundError(f"{archive_member} не найден в архиве {url}")
                # Only the requested member is extracted (e.g. no face-recognition weights).
                with zf.open(member) as src, path.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
        else:
            shutil.move(str(tmp_file), path)
    log.info("Модель сохранена: %s (%.1f МБ)", path, path.stat().st_size / 1e6)
    return path
