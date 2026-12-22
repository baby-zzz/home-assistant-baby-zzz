"""Add a Baby Zzz's account by signing in."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any
import uuid

from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlowResult
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import settings
from .api import BabyZzzApi, BabyZzzAuthError, BabyZzzError, token_claims
from .const import CLIENT_ID, CONF_API_URL, CONF_DEVICE_ID, DOMAIN, NAME


class BabyZzzFlowHandler(
    config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN
):
    """Sign in with OAuth; one entry per account."""

    DOMAIN = DOMAIN
    VERSION = 1

    @property
    def logger(self) -> logging.Logger:
        """Return the logger."""
        return logging.getLogger(__name__)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Register the public client, so nobody has to type credentials."""
        await async_import_client_credential(
            self.hass, DOMAIN, ClientCredential(CLIENT_ID, "", NAME)
        )
        return await super().async_step_user(user_input)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start signing in again."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Explain why a new sign-in is needed."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        return await self.async_step_user()

    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Create or update the entry of the signed-in account."""
        try:
            access_token = data["token"]["access_token"]
            claims = token_claims(access_token)
        except BabyZzzAuthError:
            return self.async_abort(reason="oauth_error")
        # The API needs these claims; a client set up without them cannot work.
        if not claims.get("userid") or not claims.get("account"):
            return self.async_abort(reason="missing_claims")

        async def get_token() -> str:
            return access_token

        # A server that does not accept this client yet would refuse every call.
        api = BabyZzzApi(
            async_get_clientsession(self.hass),
            settings(self.hass)[CONF_API_URL],
            get_token,
        )
        try:
            await api.get_cameras()
        except BabyZzzAuthError:
            return self.async_abort(reason="not_allowed")
        except BabyZzzError:
            return self.async_abort(reason="cannot_connect")
        await self.async_set_unique_id(str(claims["userid"]))
        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates=data
            )
        self._abort_if_unique_id_configured()
        title = claims.get("email") or claims.get("name") or NAME
        return self.async_create_entry(
            title=str(title), data={**data, CONF_DEVICE_ID: str(uuid.uuid4())}
        )
