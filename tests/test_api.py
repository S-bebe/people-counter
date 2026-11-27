"""REST API auth/filters and the phone-camera WebSocket, with fake models (fast)."""

import json
import threading

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from people_counter.api import AppState, create_app
from people_counter.detector import Detections
from people_counter.location import LocationService
from people_counter.pipeline import Pipeline
from people_counter.storage import Storage
from people_counter.video_source import MobileSource

TOKEN = "test-token"


class FakeDetector:
    """One person walking down 20 px per frame."""

    def __init__(self):
        self.i = 0

    def detect(self, img):
        y = 60 + self.i * 20
        self.i += 1
        return Detections(np.array([[300, y, 340, y + 120]], np.float32), np.array([0.9], np.float32), np.zeros(1))


class NoFace:
    def find(self, frame, box):
        return None


class NoAge:
    def predict(self, frame, face):
        return None


@pytest.fixture
def env(make_config):
    cfg = make_config(source__uri="mobile", location__providers=["mobile", "static"])
    stop = threading.Event()
    storage = Storage(cfg.resolve(cfg.storage.db_path))
    source = MobileSource(stop)
    location = LocationService(
        cfg.location, lambda f: storage.add_location(f.ts, f.lat, f.lon, f.accuracy_m, f.provider)
    )
    p = Pipeline(cfg, source, storage, location, FakeDetector(), NoFace(), NoAge())
    p.start()
    state = AppState(cfg, storage, TOKEN, p, location, "https://x/?t=" + TOKEN, "http://x/ca.crt")
    client = TestClient(create_app(state))
    yield client, p, storage
    p.stop()
    storage.close()


def jpeg(w=640, h=480) -> bytes:
    ok, buf = cv2.imencode(".jpg", np.full((h, w, 3), 128, np.uint8))
    assert ok
    return buf.tobytes()


def test_auth_required(env):
    client, _, _ = env
    assert client.get("/stats").status_code == 401
    assert client.get("/events").status_code == 401
    assert client.get("/stats", headers={"X-Token": "wrong"}).status_code == 401
    assert client.get("/stats", headers={"X-Token": TOKEN}).status_code == 200
    assert client.get("/events?t=" + TOKEN).status_code == 200


def test_invite_only_from_laptop(env):
    client, _, _ = env
    assert client.get("/invite").status_code == 403  # TestClient is not localhost


def test_static_shell_is_public(env):
    client, _, _ = env
    assert client.get("/").status_code == 200
    assert client.get("/sw.js").status_code == 200
    assert client.get("/static/app.js").status_code == 200


def test_bad_time_filter(env):
    client, _, _ = env
    r = client.get("/events", params={"from": "yesterday"}, headers={"X-Token": TOKEN})
    assert r.status_code == 422


def test_phone_camera_websocket(env):
    client, p, storage = env
    with client.websocket_connect(f"/ws/camera?t={TOKEN}") as ws:
        hello = json.loads(ws.receive_text())
        assert hello["type"] == "hello" and hello["geometry"]["mode"] == "line"
        ws.send_text(json.dumps({"type": "gps", "lat": 41.31112, "lon": 69.27971, "acc": 15}))
        results = []
        for _ in range(16):  # person crosses y=240 around frame 7
            ws.send_bytes(jpeg())
            while True:
                m = json.loads(ws.receive_text())
                if m["type"] == "result":
                    results.append(m)
                    break
        last = results[-1]
        assert last["counters"]["unique_people"] == 1
        assert last["counters"]["ins"] == 1
        assert last["tracks"] and last["tracks"][0]["age"] is None  # no face -> no guess
        ws.send_text(json.dumps({"type": "line", "points": [[0.5, 0.0], [0.5, 1.0]]}))
    storage.flush()
    stats = client.get("/stats", headers={"X-Token": TOKEN}).json()
    assert stats["live"]["ins"] == 1
    assert stats["location"] == {"lat": 41.3111, "lon": 69.2797, "accuracy_m": 15.0, "provider": "mobile"}
    locs = client.get("/locations", headers={"X-Token": TOKEN}).json()["locations"]
    assert len(locs) == 1
    assert p.geometry()["points"] == [[0.5, 0.0], [0.5, 1.0]]


def test_websocket_rejects_without_token(env):
    client, _, _ = env
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as e, client.websocket_connect("/ws/camera") as ws:
        ws.receive_text()
    assert e.value.code == 4401
