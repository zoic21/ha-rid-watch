"""Sensor for the number of active aircraft."""

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import RidWatchConfigEntry, RidWatchCoordinator
from .entity import RidWatchEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RidWatchConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the active aircraft count."""
    async_add_entities([DroneCount(entry.runtime_data)])


class DroneCount(RidWatchEntity, SensorEntity):
    """Number of distinct aircraft received within the expiry delay."""

    _attr_icon = "mdi:drone"

    def __init__(self, coordinator: RidWatchCoordinator) -> None:
        super().__init__(coordinator, "drone_count")

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data)
