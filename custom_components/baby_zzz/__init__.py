"""Baby Zzz's cameras in Home Assistant."""

from __future__ import annotations

import logging

from aiohttp import ClientError, ClientTimeout
import voluptuous as vol
from yarl import URL

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryNotReady,
    OAuth2TokenRequestConnectionError,
    OAuth2TokenRequestError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.typing import ConfigType

from .api import BabyZzzApi, BabyZzzAuthError, BabyZzzError
from .const import (
    CLIENT_ID,
    CONF_API_URL,
    CONF_DEVICE_ID,
    CONF_GO2RTC_RTSP_URL,
    CONF_ISSUER,
    DEFAULT_API_URL,
    DEFAULT_ISSUER,
    DOMAIN,
    HA_MANAGED_RTSP_URL,
)
from .coordinator import BabyZzzCoordinator
from .stream import Go2Rtc

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CAMERA,
    Platform.SENSOR,
    Platform.SWITCH,
]

type BabyZzzConfigEntry = ConfigEntry[BabyZzzCoordinator]

# Only for development: production needs no YAML.
CONFIG_SCHEMA = vol.Schema(
    {
        vol.Optional(DOMAIN): vol.Schema(
            {
                vol.Optional(CONF_API_URL): cv.url,
                vol.Optional(CONF_ISSUER): cv.url,
                vol.Optional(CONF_GO2RTC_RTSP_URL): cv.string,
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


def settings(hass: HomeAssistant) -> dict[str, str]:
    """Return the service addresses."""
    return {
        CONF_API_URL: DEFAULT_API_URL,
        CONF_ISSUER: DEFAULT_ISSUER,
        **hass.data.get(DOMAIN, {}),
    }


def get_go2rtc(hass: HomeAssistant) -> Go2Rtc | None:
    """Return the go2rtc server Home Assistant uses, if it has one.

    Home Assistant offers no public interface for this: its go2rtc integration
    keeps the address and the authenticated session in `hass.data`.
    """
    data = hass.data.get("go2rtc")
    url = getattr(data, "url", None)
    session = getattr(data, "session", None)
    if not url or session is None:
        return None
    if not (rtsp := settings(hass).get(CONF_GO2RTC_RTSP_URL)):
        parsed = URL(url)
        managed = parsed.host == "localhost" and parsed.port == 11984
        rtsp = HA_MANAGED_RTSP_URL if managed else f"rtsp://{parsed.host}:8554"
    return Go2Rtc(session, url, rtsp.rstrip("/"))


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Read the development overrides."""
    hass.data[DOMAIN] = dict(config.get(DOMAIN, {}))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BabyZzzConfigEntry) -> bool:
    """Set up an account."""
    try:
        implementation = await async_get_config_entry_implementation(hass, entry)
    except ImplementationUnavailableError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="sign_in_unavailable"
        ) from err
    oauth = OAuth2Session(hass, entry, implementation)

    async def get_token() -> str:
        try:
            await oauth.async_ensure_token_valid()
        except OAuth2TokenRequestReauthError as err:
            entry.async_start_reauth(hass)
            raise BabyZzzAuthError("The sign-in expired") from err
        except (
            OAuth2TokenRequestError,
            OAuth2TokenRequestConnectionError,
            ClientError,
        ) as err:
            raise BabyZzzError("The sign-in service cannot be reached") from err
        return oauth.token["access_token"]

    api = BabyZzzApi(
        async_get_clientsession(hass), settings(hass)[CONF_API_URL], get_token
    )
    coordinator = BabyZzzCoordinator(
        hass, entry, api, lambda: get_go2rtc(hass), entry.data[CONF_DEVICE_ID]
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_create_background_task(
        hass, coordinator.account_signaling.run(), f"{DOMAIN} account socket"
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BabyZzzConfigEntry) -> bool:
    """Unload an account and end its streams."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_close_streams()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """End the sign-in on the server when the account is removed."""
    refresh_token = entry.data.get("token", {}).get("refresh_token")
    if not refresh_token:
        return
    url = f"{settings(hass)[CONF_ISSUER].rstrip('/')}/protocol/openid-connect/revoke"
    try:
        async with async_get_clientsession(hass).post(
            url,
            data={
                "client_id": CLIENT_ID,
                "token": refresh_token,
                "token_type_hint": "refresh_token",
            },
            timeout=ClientTimeout(total=10),
        ) as response:
            if response.status >= 400:
                _LOGGER.warning("Could not sign out: %s", response.status)
    except (ClientError, TimeoutError) as err:
        _LOGGER.debug("Could not revoke the sign-in: %s", type(err).__name__)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: BabyZzzConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow removing the device of a camera that no longer exists."""
    return not any(
        domain == DOMAIN and camera_id in entry.runtime_data.data.cameras
        for domain, camera_id in device.identifiers
    )
