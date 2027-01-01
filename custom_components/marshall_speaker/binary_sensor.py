"""Is the speaker awake and connected over Bluetooth?"""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SpeakerConfigEntry
from .entity import SpeakerEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SpeakerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensor."""
    async_add_entities([SpeakerConnected(entry.runtime_data, "connected")])


class SpeakerConnected(SpeakerEntity, BinarySensorEntity):
    """Off is normal while nothing plays: the speaker hangs up after about 10 minutes."""

    _attr_translation_key = "bluetooth"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool | None:
        """Return whether the speaker is connected."""
        return (self.coordinator.data.get("speaker") or {}).get("connected")
