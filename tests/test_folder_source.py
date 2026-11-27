"""Memory-card folder processing: recording timestamps, order, frame skipping, no double counting."""

import os
import threading
from datetime import datetime
from itertools import pairwise

import cv2
import numpy as np
import pytest

from people_counter.video_source import FolderSource, timestamp_from_name


@pytest.mark.parametrize(
    "name",
    [
        "2026_1127_083000.MOV",
        "20261127_083000.mp4",
        "2026-11-27_08-30-00.avi",
        "REC20261127083000.mp4",
        "NORM20261127-083000-000123.MP4",
    ],
)
def test_timestamp_from_name(name):
    assert timestamp_from_name(name) == datetime(2026, 11, 27, 8, 30, 0).timestamp()


def test_timestamp_from_name_without_date():
    assert timestamp_from_name("FILE0001.MOV") is None
    assert timestamp_from_name("2026_1399_999999.mp4") is None  # invalid date


def write_video(path, seconds=2, fps=10, w=160, h=120):
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for i in range(seconds * fps):
        vw.write(np.full((h, w, 3), i * 3 % 255, np.uint8))
    vw.release()


@pytest.fixture
def card(tmp_path):
    d = tmp_path / "DCIM" / "Movie"
    d.mkdir(parents=True)
    # written out of order on purpose; must be read in recording order
    write_video(d / "2026_1127_083100.mp4")
    write_video(d / "2026_1127_083000.mp4")
    (d / "notes.txt").write_text("not a video")
    return tmp_path / "DCIM"


def read_all(src):
    src.open()
    frames = []
    while (f := src.read()) is not None:
        frames.append(f)
    return frames


def test_reads_in_recording_order_with_real_time(make_config, card, tmp_path):
    cfg = make_config(source__process_fps=5)
    src = FolderSource(cfg.source, str(card), threading.Event(), tmp_path / "ledger.json")
    frames = read_all(src)
    t0 = datetime(2026, 11, 27, 8, 30, 0).timestamp()
    # 2 files x 2 s, 10 fps -> every 2nd frame -> 10 frames per file
    assert len(frames) == 20
    assert frames[0].ts == pytest.approx(t0, abs=0.2)
    assert frames[10].ts == pytest.approx(t0 + 60, abs=0.2)  # second file starts at 08:31:00
    assert [f.seq for f in frames] == list(range(1, 21))
    assert all(b.ts > a.ts for a, b in pairwise(frames))
    assert src.describe() == "sd:kamera1"
    assert len(src.done_files) == 2


def test_processed_files_are_skipped_next_time(make_config, card, tmp_path):
    cfg = make_config(source__process_fps=5)
    ledger = tmp_path / "ledger.json"
    read_all(FolderSource(cfg.source, str(card), threading.Event(), ledger))
    again = read_all(FolderSource(cfg.source, str(card), threading.Event(), ledger))
    assert again == []
    # a new recording on the card is picked up
    write_video(card / "Movie" / "2026_1127_083200.mp4")
    new = read_all(FolderSource(cfg.source, str(card), threading.Event(), ledger))
    assert len(new) == 10


def test_interrupted_file_resumes_after_last_position(make_config, card, tmp_path):
    cfg = make_config(source__process_fps=10)
    ledger = tmp_path / "ledger.json"
    stop = threading.Event()
    src = FolderSource(cfg.source, str(card), stop, ledger)
    src.open()
    first = [src.read() for _ in range(5)]  # progress is saved on the first frame of the run
    stop.set()
    src.close()
    resumed = read_all(FolderSource(cfg.source, str(card), threading.Event(), ledger))
    assert min(f.ts for f in resumed) > first[0].ts
    # nothing is read twice beyond the saved point; the total covers both files
    assert len(resumed) == 40 - 1


def test_fallback_to_file_mtime(make_config, tmp_path):
    d = tmp_path / "card"
    d.mkdir()
    p = d / "FILE0001.MP4"
    write_video(p, seconds=2)
    end = datetime(2026, 11, 27, 9, 0, 0).timestamp()
    os.utime(p, (end, end))  # camera closes the file at the end of the segment
    cfg = make_config(source__process_fps=10)
    frames = read_all(FolderSource(cfg.source, str(d), threading.Event(), tmp_path / "l.json"))
    assert frames[0].ts == pytest.approx(end - 2.0, abs=0.2)
