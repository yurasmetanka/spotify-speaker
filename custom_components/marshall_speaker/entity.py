"""What the speaker's entities share."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import SpeakerCoordinator


class SpeakerEntity(CoordinatorEntity[SpeakerCoordinator]):
    """An entity of the speaker."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SpeakerCoordinator, key: str) -> None:
        """Attach the entity to the speaker."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Marshall",
            model="Bluetooth speaker",
            configuration_url=coordinator.client.url,
        )
