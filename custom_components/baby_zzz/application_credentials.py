"""Sign-in with OAuth: Authorization Code with PKCE, public client."""

from __future__ import annotations

from homeassistant.components.application_credentials import (
    AuthorizationServer,
    ClientCredential,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_entry_oauth2_flow

from . import settings
from .const import CONF_ISSUER, NAME, OAUTH_SCOPE


class PkceImplementation(config_entry_oauth2_flow.LocalOAuth2ImplementationWithPkce):
    """The sign-in page of Baby Zzz's."""

    @property
    def name(self) -> str:
        """Name of the implementation."""
        return NAME

    @property
    def extra_authorize_data(self) -> dict:
        """Ask for a sign-in that lasts.

        `prompt=login` always shows the form. Without it, a browser that is
        already signed in would add that account without asking.
        """
        return {
            **super().extra_authorize_data,
            "scope": OAUTH_SCOPE,
            "prompt": "login",
        }


def _endpoints(hass: HomeAssistant) -> tuple[str, str]:
    base = f"{settings(hass)[CONF_ISSUER].rstrip('/')}/protocol/openid-connect"
    return f"{base}/auth", f"{base}/token"


async def async_get_authorization_server(hass: HomeAssistant) -> AuthorizationServer:
    """Return the authorization server."""
    authorize_url, token_url = _endpoints(hass)
    return AuthorizationServer(authorize_url=authorize_url, token_url=token_url)


async def async_get_auth_implementation(
    hass: HomeAssistant, auth_domain: str, credential: ClientCredential
) -> config_entry_oauth2_flow.AbstractOAuth2Implementation:
    """Return the implementation for a credential."""
    authorize_url, token_url = _endpoints(hass)
    return PkceImplementation(
        hass,
        auth_domain,
        credential.client_id,
        authorize_url,
        token_url,
        credential.client_secret,
    )
