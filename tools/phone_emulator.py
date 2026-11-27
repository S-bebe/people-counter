"""Emulates the Android client: streams a video file as JPEG frames + GPS over wss://, like the PWA does.

Usage: python tools/phone_emulator.py --video clip.mp4 --url wss://192.168.1.10:8443 --token TOKEN \
          --ca data/certs/ca.crt [--fps 15] [--seconds 30]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import ssl
import time

import cv2
import websockets

log = logging.getLogger("phone-emulator")


async def run(args: argparse.Namespace) -> dict:
    ctx = ssl.create_default_context(cafile=args.ca) if args.url.startswith("wss") else None
    cap = cv2.VideoCapture(args.video)
    pending: set[int] = set()
    unacked = 0
    sent = results = 0
    latencies: list[float] = []
    sent_at: dict[int, float] = {}
    last: dict = {}
    async with websockets.connect(f"{args.url}/ws/camera?t={args.token}", ssl=ctx, max_size=8 * 2**20) as ws:
        hello = json.loads(await ws.recv())
        log.info("hello: %s", hello)
        await ws.send(json.dumps({"type": "gps", "lat": 41.311151, "lon": 69.279737, "acc": 12}))

        async def reader() -> None:
            nonlocal unacked, results, last
            async for raw in ws:
                m = json.loads(raw)
                if m["type"] == "ack":
                    unacked = max(0, unacked - 1)
                    pending.add(m["seq"])
                    sent_at[m["seq"]] = sent_at.pop(-1, time.perf_counter())
                elif m["type"] == "result":
                    results += 1
                    last = m
                    if m["seq"] in sent_at:
                        latencies.append(time.perf_counter() - sent_at.pop(m["seq"]))
                    for s in [s for s in pending if s <= m["seq"]]:
                        pending.discard(s)

        task = asyncio.create_task(reader())
        t_end = time.perf_counter() + args.seconds
        period = 1.0 / args.fps
        while time.perf_counter() < t_end:
            t0 = time.perf_counter()
            ok, frame = cap.read()
            if not ok:
                break
            if len(pending) + unacked < args.max_in_flight:
                w = args.width
                frame = cv2.resize(frame, (w, round(frame.shape[0] * w / frame.shape[1])))
                ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
                unacked += 1
                sent_at[-1] = time.perf_counter()
                await ws.send(buf.tobytes())
                sent += 1
            await asyncio.sleep(max(0.0, period - (time.perf_counter() - t0)))
        await asyncio.sleep(1.0)
        task.cancel()
    lat = sorted(latencies)
    return {
        "frames_sent": sent,
        "results": results,
        "result_fps": round(results / args.seconds, 1),
        "latency_ms_median": round(lat[len(lat) // 2] * 1000) if lat else None,
        "latency_ms_p90": round(lat[int(len(lat) * 0.9)] * 1000) if lat else None,
        "last_counters": last.get("counters"),
        "server_fps": last.get("fps"),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--token", required=True)
    ap.add_argument("--ca")
    ap.add_argument("--fps", type=float, default=15)
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--max-in-flight", type=int, default=2)
    ap.add_argument("--seconds", type=float, default=30)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    log.info("result: %s", json.dumps(asyncio.run(run(args)), ensure_ascii=False))


if __name__ == "__main__":
    main()
