"""Spotify on the Marshall speaker, through the server in this repository."""

from homeassistant.const import CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import SpeakerClient
from .coordinator import SpeakerConfigEntry, SpeakerCoordinator

PLATFORMS = [Platform.BINARY_SENSOR, Platform.MEDIA_PLAYER]


async def async_setup_entry(hass: HomeAssistant, entry: SpeakerConfigEntry) -> bool:
    """Connect to the server."""
    client = SpeakerClient(async_get_clientsession(hass), entry.data[CONF_URL])
    coordinator = SpeakerCoordinator(hass, entry, client)
    await coordinator.async_start()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SpeakerConfigEntry) -> bool:
    """Disconnect; Home Assistant stops the background task itself."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
