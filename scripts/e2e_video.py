"""Prove the video path with real software, on one machine.

fake camera (Chrome, initiator) -> fake signaling -> this integration's bridge
-> a real go2rtc started with Home Assistant's own managed configuration
-> RTSP, read with ffprobe and ffmpeg.

Usage: python scripts/e2e_video.py /path/to/go2rtc
Needs Google Chrome, ffmpeg and ffprobe.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import sys
import tempfile
import time

from aiohttp import ClientSession, UnixConnector, encode_basic_auth

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from custom_components.baby_zzz import stream as bridge  # noqa: E402
from custom_components.baby_zzz.api import BabyZzzApi  # noqa: E402
from homeassistant.components.go2rtc.server import _create_temp_file  # noqa: E402
from homeassistant.components.go2rtc.util import (  # noqa: E402
    get_go2rtc_unix_socket_path,
)
from scripts.fake_camera import FakeCamera  # noqa: E402
from tests.fake_server import PHONE_CAMERA, FakeServer  # noqa: E402


async def run(*command: str, timeout: float = 60) -> str:
    """Run a command and return its output."""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output, _ = await asyncio.wait_for(process.communicate(), timeout)
    return output.decode(errors="replace")


async def cpu_seconds(pid: int) -> float:
    """Return the CPU time a process has used."""
    value = (await run("ps", "-o", "time=", "-p", str(pid))).strip()
    total = 0.0
    for part in value.split(":"):
        total = total * 60 + float(part)
    return total


async def main(binary: str) -> int:
    """Run the check."""
    server = FakeServer()
    await server.start()
    work = tempfile.mkdtemp(prefix="bz-", dir="/tmp")
    # Exactly the configuration Home Assistant writes for its managed go2rtc.
    config = _create_temp_file(False, "user", "secret", work)
    go2rtc_log = Path(work, "go2rtc.log")
    with go2rtc_log.open("wb") as log:
        process = await asyncio.create_subprocess_exec(
            binary, "-c", config, stdout=log, stderr=log
        )
    session = ClientSession(
        connector=UnixConnector(path=get_go2rtc_unix_socket_path(work)),
        headers={"Authorization": encode_basic_auth("user", "secret")},
    )
    http = ClientSession()
    camera = FakeCamera(server.url, server.token, PHONE_CAMERA)
    go2rtc = bridge.Go2Rtc(session, "http://localhost:11984/", "rtsp://127.0.0.1:18554")

    async def get_token() -> str:
        return server.token

    api = BabyZzzApi(http, server.url, get_token)
    stream = bridge.CameraStream(
        api, lambda: go2rtc, lambda: server.cameras[0], "e2e-device"
    )
    ok = False
    try:
        for _ in range(100):
            if Path(get_go2rtc_unix_socket_path(work)).exists():
                break
            await asyncio.sleep(0.1)
        await camera.start()
        started = time.monotonic()
        await stream.ensure()
        print(f"media at go2rtc after {time.monotonic() - started:.1f} s")
        video_codecs = [
            line for line in camera.offers[-1].splitlines() if "a=rtpmap" in line
        ]
        print("camera offered:", [c.split()[-1] for c in video_codecs][:12])

        url = stream.rtsp_url
        probe = await run(
            "ffprobe", "-v", "error", "-rtsp_transport", "tcp",
            "-show_entries", "stream=codec_name,width,height,sample_rate",
            "-of", "json", url,
        )  # fmt: skip
        print("ffprobe HLS source:", json.dumps(json.loads(probe)["streams"]))

        go2rtc_cpu = await cpu_seconds(process.pid)
        frames = await run(
            "ffmpeg", "-hide_banner", "-rtsp_transport", "tcp", "-t", "15", "-i", url,
            "-map", "0:v", "-f", "null", "-",
            "-map", "0:a", "-f", "null", "-",
        )  # fmt: skip
        summary = [line for line in frames.splitlines() if "frame=" in line]
        print("ffmpeg read 15 s:", summary[-1].split("\r")[-1] if summary else frames)
        print(
            f"go2rtc CPU during those 15 s: "
            f"{await cpu_seconds(process.pid) - go2rtc_cpu:.2f} s"
        )
        print(
            "ffmpeg processes (audio to AAC):",
            (
                await run("sh", "-c", "ps -axo %cpu,command | grep '[f]fmpeg.*aac'")
            ).strip()[:200]
            or "none running now",
        )
        info = await go2rtc.streams(stream.name)
        print("go2rtc producers:", [
            (p.get("format_name"), p.get("protocol"), p.get("medias"), p.get("bytes_recv"))
            for p in info["producers"] if p.get("bytes_recv")
        ])  # fmt: skip
        print("camera sends:", await camera.stats())
        print("camera saw:", sorted(set(camera.notes)))

        # A WebRTC viewer is served by the same stream (what a dashboard gets).
        from scripts.webrtc_viewer import view  # noqa: PLC0415

        print("WebRTC viewer:", await view(go2rtc, stream.name))

        # Nobody watches: the session must close by itself.
        started = time.monotonic()
        while stream.active and time.monotonic() - started < 90:
            await asyncio.sleep(1)
        await asyncio.sleep(1)
        print(
            f"closed after {time.monotonic() - started:.0f} s without viewers "
            f"(active={stream.active}); camera saw parent-left: "
            f"{'parent-left' in camera.notes}"
        )

        # And it opens again on the next request.
        await stream.ensure()
        await asyncio.sleep(2)
        probe = await run(
            "ffprobe", "-v", "error", "-rtsp_transport", "tcp",
            "-show_entries", "stream=codec_name", "-of", "csv=p=0", stream.rtsp_url,
        )  # fmt: skip
        print("second session:", probe.split())
        ok = "h264" in probe
    except Exception:
        logging.exception("e2e failed")
        print(go2rtc_log.read_text()[-3000:])
        print("camera saw:", camera.notes)
    finally:
        await stream.close()
        await camera.stop()
        await session.close()
        await http.close()
        process.terminate()
        await process.wait()
        await server.stop()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    sys.exit(asyncio.run(main(sys.argv[1])))
