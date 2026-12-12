"""Common device information for the Rid Watch status entities."""

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import RidWatchCoordinator


class RidWatchEntity(CoordinatorEntity[RidWatchCoordinator]):
    """An entity belonging to the Rid Watch service device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RidWatchCoordinator, key: str) -> None:
        """Set up the entity's metadata."""
        super().__init__(coordinator)
        self._last_status = self._status()
        entry_id = coordinator.config_entry.entry_id
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name="Rid Watch",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def available(self) -> bool:
        return self.coordinator.receivers_online

    def _status(self) -> int | None:
        """Compare only the value visible in Home Assistant."""
        return len(self.coordinator.data) if self.available else None

    @callback
    def _handle_coordinator_update(self) -> None:
        status = self._status()
        if self._last_status != status:
            self._last_status = status
            self.async_write_ha_state()
