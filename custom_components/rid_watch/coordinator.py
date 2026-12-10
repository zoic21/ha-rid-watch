"""Connect the ESPHome broadcasts to Rid Watch entities."""

import logging
from collections.abc import Iterator
from datetime import datetime, timedelta
from time import monotonic

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import CONF_RECEIVERS, CONF_TIMEOUT, DOMAIN, EVENT_FRAME
from .protocol import decode_frame
from .tracker import Detection, TrackStore

_LOGGER = logging.getLogger(__name__)

type RidWatchConfigEntry = ConfigEntry[RidWatchCoordinator]


@callback
def receiver_entries(hass: HomeAssistant, device_id: str) -> Iterator[ConfigEntry]:
    """Find the ESPHome config entries owning this receiver's network device."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None or not any(
        kind == dr.CONNECTION_NETWORK_MAC for kind, _ in device.connections
    ):
        return
    for entry_id in device.config_entries:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is not None and entry.domain == "esphome":
            yield entry


class RidWatchCoordinator(DataUpdateCoordinator[tuple[Detection, ...]]):
    """Listen to selected receivers and publish snapshots once per second."""

    config_entry: RidWatchConfigEntry

    def __init__(self, hass: HomeAssistant, entry: RidWatchConfigEntry) -> None:
        """Initialize a coordinator for an existing configuration entry."""
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN)
        config = entry.data | entry.options
        self._receivers = frozenset(config[CONF_RECEIVERS])
        self._tracks = TrackStore(config[CONF_TIMEOUT])
        self.data = ()
        self.receivers_online = self._any_receiver_online()

    def _any_receiver_online(self) -> bool:
        # A loaded ESPHome entry may still be reconnecting its native API.
        return any(
            entry.state is ConfigEntryState.LOADED and entry.runtime_data.available
            for device_id in self._receivers
            for entry in receiver_entries(self.hass, device_id)
        )

    @callback
    def async_start(self) -> None:
        """Subscribe to the radio feed and schedule track expiration."""
        self.config_entry.async_on_unload(
            self.hass.bus.async_listen(EVENT_FRAME, self._async_ingest)
        )
        self.config_entry.async_on_unload(
            async_track_time_interval(
                self.hass, self._async_publish, timedelta(seconds=1)
            )
        )

    @callback
    def _async_ingest(self, event: Event) -> None:
        device_id = event.data.get(ATTR_DEVICE_ID)
        if not isinstance(device_id, str) or device_id not in self._receivers:
            return
        if (frame := decode_frame(event.data)) is not None:
            self._tracks.update(frame, monotonic(), event.time_fired_timestamp)

    @callback
    def _async_publish(self, _now: datetime) -> None:
        data = self._tracks.snapshot(monotonic())
        online = self._any_receiver_online()
        if data != self.data or online != self.receivers_online:
            self.receivers_online = online
            self.async_set_updated_data(data)
