"""Run the integration in a real Home Assistant container against fakes.

Signs in through the config flow (OAuth with PKCE), then watches the fake camera
(Chrome) the two ways Home Assistant offers: HLS (what Google displays play) and
WebRTC (dashboards). Home Assistant's own go2rtc and stream integrations do the
work; nothing is mocked inside the container.

Usage: python scripts/e2e_home_assistant.py [image]
Needs Docker, Google Chrome, ffmpeg and ffprobe. Removes the container it starts.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientSession

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.fake_camera import FakeCamera  # noqa: E402
from scripts.webrtc_viewer import PAGE  # noqa: E402
from tests.fake_server import PHONE_CAMERA, FakeServer  # noqa: E402

IMAGE = "homeassistant/home-assistant:2026.12.3"
NAME = "baby-zzz-e2e"
FAKE_PORT = 18999
HA = "http://127.0.0.1:18123"


async def run(*command: str, timeout: float = 90) -> str:
    """Run a command and return its output."""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output, _ = await asyncio.wait_for(process.communicate(), timeout)
    return output.decode(errors="replace")


class Ws:
    """A minimal client of Home Assistant's WebSocket API."""

    def __init__(self, ws) -> None:
        self.ws = ws
        self.last = 0

    async def send(self, message: dict) -> int:
        self.last += 1
        await self.ws.send_json({"id": self.last, **message})
        return self.last

    async def call(self, message: dict):
        ident = await self.send(message)
        while True:
            reply = await self.ws.receive_json(timeout=90)
            if reply.get("id") == ident and reply["type"] == "result":
                if not reply["success"]:
                    raise RuntimeError(reply["error"])
                return reply["result"]


async def webrtc_through_ha(ws: Ws, entity: str) -> dict:
    """Watch the camera as a Home Assistant dashboard does."""
    from playwright.async_api import async_playwright  # noqa: PLC0415

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            channel="chrome", args=["--disable-features=WebRtcHideLocalIpsWithMdns"]
        )
        page = await browser.new_page()
        await page.set_content(PAGE)
        offer = await page.evaluate("window.offer()")
        ident = await ws.send(
            {"type": "camera/webrtc/offer", "entity_id": entity, "offer": offer}
        )
        deadline = time.monotonic() + 45
        answered = 0.0
        while not answered or time.monotonic() - answered < 10:
            if time.monotonic() > deadline:
                raise RuntimeError("no WebRTC answer")
            try:
                reply = await ws.ws.receive_json(timeout=2)
            except TimeoutError:
                continue
            if reply.get("id") != ident:
                continue
            if reply["type"] == "result" and not reply["success"]:
                raise RuntimeError(reply["error"])
            event = reply.get("event") or {}
            if event.get("type") == "answer":
                await page.evaluate("s => window.answer(s)", event["answer"])
                answered = time.monotonic()
            elif event.get("type") == "candidate":
                await page.evaluate(
                    "c => window.remote(c)", event["candidate"]["candidate"]
                )
            elif event.get("type") == "error":
                raise RuntimeError(event)
        result = await page.evaluate("window.got()")
        await ws.call({"type": "unsubscribe_events", "subscription": ident})
        await browser.close()
        return result


async def main(image: str) -> int:
    """Run the check."""
    server = FakeServer()
    await server.start(FAKE_PORT)
    fake = f"http://host.docker.internal:{FAKE_PORT}"
    server.cameras[0]["preview"] = f"{fake}/preview/{PHONE_CAMERA}?signature=x"

    config = Path(tempfile.mkdtemp(prefix="bz-ha-"))
    shutil.copytree(
        ROOT / "custom_components",
        config / "custom_components",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (config / "configuration.yaml").write_text(
        "default_config:\n"
        "logger:\n  default: warning\n  logs:\n"
        "    custom_components.baby_zzz: debug\n"
        f"baby_zzz:\n  api_url: {fake}\n  issuer: {fake}\n"
    )
    camera = FakeCamera(f"http://127.0.0.1:{FAKE_PORT}", server.token, PHONE_CAMERA)
    ok = False
    async with ClientSession() as http:
        try:
            print(await run(
                "docker", "run", "-d", "--name", NAME, "-p", "127.0.0.1:18123:8123",
                "-v", f"{config}:/config", image,
            ))  # fmt: skip
            for _ in range(180):
                try:
                    async with http.get(f"{HA}/api/onboarding") as response:
                        if response.status == 200:
                            break
                except OSError:
                    pass
                except Exception as err:
                    print("waiting:", type(err).__name__)
                await asyncio.sleep(1)
            await camera.start()

            async with http.post(
                f"{HA}/api/onboarding/users",
                json={
                    "client_id": f"{HA}/", "name": "Test", "username": "test",
                    "password": "test-only-password", "language": "en",
                },
            ) as response:  # fmt: skip
                code = (await response.json())["auth_code"]
            async with http.post(
                f"{HA}/auth/token",
                data={
                    "client_id": f"{HA}/",
                    "grant_type": "authorization_code",
                    "code": code,
                },
            ) as response:
                token = (await response.json())["access_token"]
            headers = {"Authorization": f"Bearer {token}"}
            await asyncio.sleep(10)

            # The config flow, as the user drives it.
            async with http.post(
                f"{HA}/api/config/config_entries/flow",
                headers=headers,
                json={"handler": "baby_zzz"},
            ) as response:
                flow = await response.json()
            print("flow step:", flow.get("type"), flow.get("reason", ""))
            query = parse_qs(urlsplit(flow["url"]).query)
            print(
                "authorize request:",
                {k: query[k][0] for k in ("client_id", "scope", "redirect_uri",
                                          "code_challenge_method")},
            )  # fmt: skip
            local = flow["url"].replace("host.docker.internal", "127.0.0.1")
            async with http.get(local, allow_redirects=False) as response:
                back = parse_qs(urlsplit(response.headers["Location"]).query)
            # my.home-assistant.io would send the browser here.
            async with http.get(
                f"{HA}/auth/external/callback",
                params={"code": back["code"][0], "state": back["state"][0]},
            ) as response:
                print("callback:", response.status)
            async with http.post(
                f"{HA}/api/config/config_entries/flow/{flow['flow_id']}",
                headers=headers,
                json={},
            ) as response:
                result = await response.json()
            print("flow result:", result.get("type"), result.get("reason", ""))
            await asyncio.sleep(5)

            socket = await http.ws_connect(f"{HA}/api/websocket")
            await socket.receive_json()
            await socket.send_json({"type": "auth", "access_token": token})
            await socket.receive_json()
            ws = Ws(socket)
            states = await ws.call({"type": "get_states"})
            mine = {
                s["entity_id"]: s["state"]
                for s in states
                if s["entity_id"].split(".")[1].startswith(("nursery", "crib"))
            }
            print("entities:", mine)
            entity = "camera.nursery"
            print(
                "capabilities:",
                await ws.call({"type": "camera/capabilities", "entity_id": entity}),
            )
            async with http.get(
                f"{HA}/api/camera_proxy/{entity}", headers=headers
            ) as response:
                print("still image:", response.status, len(await response.read()), "B")
            print("camera offers before anyone watched:", len(camera.offers))

            started = time.monotonic()
            stream = await ws.call(
                {"type": "camera/stream", "entity_id": entity, "format": "hls"}
            )
            url = HA + stream["url"]
            for _ in range(30):
                probe = await run(
                    "ffprobe", "-v", "error", "-show_entries",
                    "stream=codec_name,width,height", "-of", "json", url,
                )  # fmt: skip
                if "h264" in probe:
                    break
                await asyncio.sleep(1)
            print(f"HLS playable after {time.monotonic() - started:.1f} s")
            print("HLS streams:", json.dumps(json.loads(probe)["streams"]))
            frames = await run(
                "ffmpeg", "-hide_banner", "-t", "10", "-i", url, "-map", "0:v",
                "-f", "null", "-",
            )  # fmt: skip
            line = [x for x in frames.splitlines() if "frame=" in x]
            print("HLS read:", line[-1].split("\r")[-1] if line else frames[-500:])
            print(
                "processes in the container:\n",
                await run("docker", "exec", NAME, "sh", "-c",
                          "ps -o pid,time,args | grep -E '[g]o2rtc|[f]fmpeg' | cut -c1-150"),
            )  # fmt: skip
            print(await run("docker", "stats", "--no-stream", "--format",
                            "container CPU {{.CPUPerc}} MEM {{.MemUsage}}", NAME))  # fmt: skip
            print("camera sends:", await camera.stats())

            print("WebRTC through Home Assistant:", await webrtc_through_ha(ws, entity))

            started = time.monotonic()
            while (
                "parent-left" not in camera.notes and time.monotonic() - started < 600
            ):
                await asyncio.sleep(2)
            print(
                f"session closed {time.monotonic() - started:.0f} s after the last "
                f"viewer: {'parent-left' in camera.notes}"
            )
            entry = result["result"]["entry_id"]
            async with http.get(
                f"{HA}/api/diagnostics/config_entry/{entry}", headers=headers
            ) as response:
                diagnostics = (await response.json())["data"]
            print("diagnostics:", json.dumps(diagnostics))
            async with http.delete(
                f"{HA}/api/config/config_entries/entry/{entry}", headers=headers
            ) as response:
                print("removed:", response.status)
            print(
                "sign-in revoked:",
                any(path.endswith("/revoke") for _, path, _ in server.requests),
            )
            print("socket Origin headers:", {c["origin"] for c in server.connections})
            ok = "h264" in probe
        except Exception as err:
            print("FAILED:", type(err).__name__, err)
        finally:
            logs = await run("docker", "logs", NAME)
            print("--- container log (baby_zzz, errors) ---")
            print("\n".join(
                x[:200] for x in logs.splitlines()
                if "baby_zzz" in x or "ERROR" in x
            )[-4000:])  # fmt: skip
            await run("docker", "rm", "-f", NAME)
            await camera.stop()
            await server.stop()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else IMAGE)))
