"""Setup form: where the speaker server is."""

import asyncio
from contextlib import aclosing
from typing import Any

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_URL
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import SpeakerClient, SpeakerError, normalize_url
from .const import DEFAULT_URL, DOMAIN


class SpeakerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the address and check that a speaker server answers there."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the only step."""
        return await self._form("user", user_input, DEFAULT_URL)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address later."""
        current = self._get_reconfigure_entry().data[CONF_URL]
        return await self._form("reconfigure", user_input, current)

    async def _form(
        self, step: str, user_input: dict[str, Any] | None, default: str
    ) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            default = user_input[CONF_URL]
            try:
                url = normalize_url(default)
                client = SpeakerClient(async_get_clientsession(self.hass), url)
                async with asyncio.timeout(10), aclosing(client.states()) as states:
                    await anext(states)
            except ValueError:
                errors[CONF_URL] = "invalid_url"
            except (SpeakerError, StopAsyncIteration, TimeoutError):
                errors["base"] = "cannot_connect"
            else:
                if step == "reconfigure":
                    return self.async_update_reload_and_abort(
                        self._get_reconfigure_entry(), data_updates={CONF_URL: url}
                    )
                return self.async_create_entry(title="Spotify speaker", data={CONF_URL: url})
        return self.async_show_form(
            step_id=step,
            data_schema=probatio.Schema(
                {probatio.Required(CONF_URL, default=default): str}
            ),
            errors=errors,
        )
