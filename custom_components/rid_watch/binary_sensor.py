"""Binary sensor for drone detection."""

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import RidWatchConfigEntry, RidWatchCoordinator
from .entity import RidWatchEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RidWatchConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the drone presence sensor."""
    async_add_entities([DronePresence(entry.runtime_data)])


class DronePresence(RidWatchEntity, BinarySensorEntity):
    """Signal when at least one aircraft is detected."""

    _attr_icon = "mdi:radar"

    def __init__(self, coordinator: RidWatchCoordinator) -> None:
        super().__init__(coordinator, "drone_presence")

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.data)

    def _status(self) -> bool | None:
        return self.is_on if self.available else None
