"""The camera entity: live video through go2rtc, and the latest preview picture."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
import logging
from time import monotonic
from typing import override

from aiohttp import ClientError
from go2rtc_client.exceptions import Go2RtcClientError
from go2rtc_client.ws import (
    Go2RtcWsClient,
    ReceiveMessages,
    WebRTCAnswer as Go2RtcAnswer,
    WebRTCCandidate as Go2RtcCandidate,
    WebRTCOffer,
    WsError,
)
from webrtc_models import RTCIceCandidateInit

from homeassistant.components.camera import (
    Camera,
    CameraCapabilities,
    CameraEntityFeature,
    StreamType,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.components.stream import Stream
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import BabyZzzConfigEntry
from .const import DOMAIN, IMAGE_CACHE_SECONDS
from .coordinator import KIND_IP, BabyZzzCoordinator
from .entity import BabyZzzEntity, add_per_camera
from .stream import StreamError

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BabyZzzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the cameras."""
    coordinator = entry.runtime_data
    add_per_camera(
        entry,
        async_add_entities,
        lambda: coordinator.data.cameras,
        lambda camera_id: BabyZzzCamera(coordinator, camera_id),
    )


@dataclass
class _Viewer:
    """One browser watching through go2rtc."""

    client: Go2RtcWsClient | None = None
    candidates: list[str] = field(default_factory=list)


class BabyZzzCamera(BabyZzzEntity, Camera):
    """A Baby Zzz's camera.

    Nothing streams until somebody asks. `stream_source` has no side effect,
    because Home Assistant calls it just to look at the camera; a session with
    the camera starts when a WebRTC viewer or an HLS stream is requested.
    """

    _attr_name = None

    def __init__(self, coordinator: BabyZzzCoordinator, camera_id: str) -> None:
        """Initialize."""
        super().__init__(coordinator, camera_id, "camera")
        Camera.__init__(self)
        self._viewers: dict[str, _Viewer] = {}
        self._image: bytes | None = None
        self._image_at = 0.0
        self._image_taken: str | None = None
        self._image_lock = asyncio.Lock()
        if coordinator.go2rtc() is not None:
            self._attr_supported_features = CameraEntityFeature.STREAM

    @property
    @override
    def camera_capabilities(self) -> CameraCapabilities:
        """Offer HLS next to WebRTC.

        Home Assistant gives a camera that handles WebRTC itself no HLS. Google
        displays and other players only play HLS, and this camera has both.
        """
        capabilities = super().camera_capabilities
        if not capabilities.frontend_stream_types:
            return capabilities
        return replace(
            capabilities,
            frontend_stream_types=capabilities.frontend_stream_types | {StreamType.HLS},
        )

    @property
    @override
    def available(self) -> bool:
        """An IP camera needs its relay; a phone camera's state is unknown."""
        if not super().available:
            return False
        data = self.camera_data
        return data.get("kind") != KIND_IP or bool(data.get("relayOnline"))

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return the latest preview; this never wakes the camera.

        An open dashboard asks every 10 seconds, but the picture changes only when
        the last viewer leaves. The camera list says when it was saved, so each
        picture is downloaded once. A service that does not say so yet gives none:
        then one download serves IMAGE_CACHE_SECONDS.
        """
        async with self._image_lock:
            if not (url := self.camera_data.get("preview")):
                self._image = None
                return None
            taken = self.camera_data.get("previewAt")
            unchanged = taken == self._image_taken and (
                taken or monotonic() - self._image_at < IMAGE_CACHE_SECONDS
            )
            if self._image and unchanged:
                return self._image
            self._image = await self.coordinator.api.get_image(url)
            self._image_taken = taken
            self._image_at = monotonic()
            return self._image

    @override
    async def stream_source(self) -> str | None:
        """Return go2rtc's loopback URL of this camera."""
        return self.coordinator.stream(self.camera_id).rtsp_url

    @override
    async def async_create_stream(self) -> Stream | None:
        """Start the camera before Home Assistant makes an HLS stream."""
        try:
            await self.coordinator.stream(self.camera_id).ensure()
        except StreamError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key=err.key
            ) from err
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        return await super().async_create_stream()

    @override
    async def async_handle_async_webrtc_offer(
        self, offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        """Start the camera, then let go2rtc answer the browser."""
        viewer = self._viewers[session_id] = _Viewer()
        stream = self.coordinator.stream(self.camera_id)
        go2rtc = self.coordinator.go2rtc()
        try:
            await stream.ensure()
        except StreamError as err:
            self._viewers.pop(session_id, None)
            send_message(WebRTCError(err.key, f"Baby Zzz's: {err.key}"))
            return
        except Exception:  # an API failure must reach the browser as an error
            _LOGGER.debug("Could not start the stream", exc_info=True)
            self._viewers.pop(session_id, None)
            send_message(WebRTCError("cannot_connect", "Baby Zzz's: cannot_connect"))
            return
        # The viewer may have left while the camera was starting.
        if session_id not in self._viewers or go2rtc is None:
            return

        @callback
        def on_message(message: ReceiveMessages) -> None:
            if isinstance(message, Go2RtcAnswer):
                send_message(WebRTCAnswer(message.sdp))
            elif isinstance(message, Go2RtcCandidate):
                send_message(WebRTCCandidate(RTCIceCandidateInit(message.candidate)))
            elif isinstance(message, WsError):
                send_message(WebRTCError("go2rtc_failed", "Baby Zzz's: go2rtc_failed"))

        client = Go2RtcWsClient(go2rtc.session, go2rtc.url, source=stream.name)
        client.subscribe(on_message)
        config = self.async_get_webrtc_client_configuration()
        try:
            await client.send(WebRTCOffer(offer_sdp, config.configuration.ice_servers))
            # Candidates that arrived while the camera was starting.
            while viewer.candidates:
                await client.send(Go2RtcCandidate(viewer.candidates.pop(0)))
        except Go2RtcClientError, ClientError:
            self._viewers.pop(session_id, None)
            send_message(WebRTCError("go2rtc_failed", "Baby Zzz's: go2rtc_failed"))
            return
        viewer.client = client
        if self._viewers.get(session_id) is not viewer:
            await client.close()

    @override
    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        """Pass a browser candidate to go2rtc."""
        if (viewer := self._viewers.get(session_id)) is None:
            return
        if viewer.client is None:
            viewer.candidates.append(candidate.candidate)
        else:
            await viewer.client.send(Go2RtcCandidate(candidate.candidate))

    @callback
    @override
    def close_webrtc_session(self, session_id: str) -> None:
        """Close a browser's session."""
        viewer = self._viewers.pop(session_id, None)
        if viewer and viewer.client:
            self.hass.async_create_task(viewer.client.close())

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Close the viewers."""
        for session_id in list(self._viewers):
            self.close_webrtc_session(session_id)
        await super().async_will_remove_from_hass()
