"""Binary sensor for drone detection."""

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant, callback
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
    _attr_is_on = False

    def __init__(self, coordinator: RidWatchCoordinator) -> None:
        super().__init__(coordinator, "drone_presence")

    @callback
    def _handle_coordinator_update(self) -> None:
        detected = bool(self.coordinator.data)
        if detected != self._attr_is_on:
            self._attr_is_on = detected
            self.async_write_ha_state()
