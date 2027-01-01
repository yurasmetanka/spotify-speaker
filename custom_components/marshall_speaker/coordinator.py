"""Keeps the speaker's state current from the server's event stream."""

import asyncio
from contextlib import aclosing
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .client import SpeakerClient, SpeakerError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

type SpeakerConfigEntry = ConfigEntry[SpeakerCoordinator]


class SpeakerCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Pushes every state from the server to the entities. Nothing is polled."""

    config_entry: SpeakerConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: SpeakerConfigEntry, client: SpeakerClient
    ) -> None:
        """Set up without an update interval."""
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN)
        self.client = client
        self._first = asyncio.Event()

    async def async_start(self) -> None:
        """Follow the server in the background; return once the first state is here."""
        task = self.config_entry.async_create_background_task(
            self.hass, self._follow(), f"{DOMAIN} events"
        )
        try:
            async with asyncio.timeout(10):
                await self._first.wait()
        except TimeoutError as err:
            task.cancel()
            raise ConfigEntryNotReady(
                f"No answer from {self.client.url}: {self.last_exception}"
            ) from err

    async def _follow(self) -> None:
        delay = 2
        while True:
            try:
                async with aclosing(self.client.states()) as states:
                    async for state in states:
                        delay = 2
                        self.async_set_updated_data(state)
                        self._first.set()
                raise SpeakerError("The server closed the connection")
            except SpeakerError as err:
                self.async_set_update_error(err)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def _async_update_data(self) -> dict[str, Any]:
        """Answer "update entity" requests: the stream already keeps this current."""
        if not self.last_update_success:
            raise self.last_exception or SpeakerError("Not connected")
        return self.data
