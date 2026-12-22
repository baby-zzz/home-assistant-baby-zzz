"""A WebRTC viewer of a go2rtc stream (the dashboard's role), in Chrome."""

from __future__ import annotations

import asyncio
from typing import Any

from go2rtc_client.ws import Go2RtcWsClient, WebRTCAnswer, WebRTCCandidate, WebRTCOffer
from playwright.async_api import async_playwright

PAGE = """
<video id="v" autoplay muted playsinline></video>
<script>
let pc, queued = [];
window.offer = async () => {
  pc = new RTCPeerConnection();
  pc.addTransceiver('video', { direction: 'recvonly' });
  pc.addTransceiver('audio', { direction: 'recvonly' });
  pc.ontrack = ({ streams }) => (document.getElementById('v').srcObject = streams[0]);
  await pc.setLocalDescription(await pc.createOffer());
  await new Promise(done => {
    if (pc.iceGatheringState === 'complete') done();
    pc.onicegatheringstatechange = () => pc.iceGatheringState === 'complete' && done();
    setTimeout(done, 2000);
  });
  return pc.localDescription.sdp;
};
window.answer = async sdp => {
  await pc.setRemoteDescription({ type: 'answer', sdp });
  for (const c of queued.splice(0)) await pc.addIceCandidate({ candidate: c, sdpMid: '0' });
};
window.remote = async c => pc.remoteDescription ? pc.addIceCandidate({ candidate: c, sdpMid: '0' }) : queued.push(c);
window.got = async () => {
  const stats = [...(await pc.getStats()).values()];
  return Object.fromEntries(stats.filter(s => s.type === 'inbound-rtp').map(s => [
    s.kind, { codec: stats.find(c => c.id === s.codecId)?.mimeType, packets: s.packetsReceived, frames: s.framesDecoded },
  ]));
};
</script>
"""


async def view(go2rtc: Any, name: str, seconds: float = 8) -> dict[str, Any]:
    """Watch a stream and return what was decoded."""
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            channel="chrome",
            args=["--disable-features=WebRtcHideLocalIpsWithMdns"],
        )
        page = await browser.new_page()
        await page.set_content(PAGE)
        client = Go2RtcWsClient(go2rtc.session, go2rtc.url, source=name)
        messages: asyncio.Queue = asyncio.Queue()
        client.subscribe(messages.put_nowait)

        async def forward() -> None:
            while True:
                message = await messages.get()
                if isinstance(message, WebRTCAnswer):
                    await page.evaluate("s => window.answer(s)", message.sdp)
                elif isinstance(message, WebRTCCandidate):
                    await page.evaluate("c => window.remote(c)", message.candidate)

        task = asyncio.create_task(forward())
        await client.send(WebRTCOffer(await page.evaluate("window.offer()"), []))
        await asyncio.sleep(seconds)
        result = await page.evaluate("window.got()")
        task.cancel()
        await client.close()
        await browser.close()
        return result
