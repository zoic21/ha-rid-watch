"""Rid Watch integration for Home Assistant."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import RidWatchConfigEntry, RidWatchCoordinator

PLATFORMS = (Platform.BINARY_SENSOR, Platform.GEO_LOCATION, Platform.SENSOR)


async def async_setup_entry(hass: HomeAssistant, entry: RidWatchConfigEntry) -> bool:
    """Set up Rid Watch and subscribe to the configured ESPHome devices."""
    coordinator = RidWatchCoordinator(hass, entry)
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: RidWatchConfigEntry) -> bool:
    """Remove Rid Watch's entities and listeners."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
