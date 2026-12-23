"""Constants of the Baby Zzz's integration."""

from typing import Final

DOMAIN: Final = "baby_zzz"
NAME: Final = "Baby Zzz's"
VERSION: Final = "0.1.0"

# A public OAuth client (Authorization Code with PKCE): there is no client secret.
CLIENT_ID: Final = "baby-zzz-homeassistant"
DEFAULT_API_URL: Final = "https://api.babyzzz.app"
DEFAULT_ISSUER: Final = "https://auth.babyzzz.app/realms/baby-zzz"
# offline_access keeps Home Assistant signed in without a password.
OAUTH_SCOPE: Final = "openid offline_access"

# Development only, from configuration.yaml.
CONF_API_URL: Final = "api_url"
CONF_ISSUER: Final = "issuer"
CONF_GO2RTC_RTSP_URL: Final = "go2rtc_rtsp_url"

# Random id of this installation, sent as the viewer's deviceId so that watching
# from Home Assistant does not mute the alerts of the user's phones.
CONF_DEVICE_ID: Final = "device_id"
DEVICE_LABEL: Final = "Home Assistant"

STUN_URLS: Final = ["stun:stun.l.google.com:19302", "stun:stun1.l.google.com:19302"]

# HA's own go2rtc serves RTSP on this loopback port.
HA_MANAGED_RTSP_URL: Final = "rtsp://127.0.0.1:18554"

UPDATE_INTERVAL_SECONDS: Final = 60
IMAGE_CACHE_SECONDS: Final = 60
SNOOZE_MINUTES: Final = 30
