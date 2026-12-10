"""Connect the ESPHome broadcasts to Rid Watch entities."""

import logging
from datetime import datetime, timedelta
from time import monotonic

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import CONF_RECEIVERS, CONF_TIMEOUT, DOMAIN, EVENT_FRAME
from .protocol import decode_frame
from .tracker import Detection, TrackStore

_LOGGER = logging.getLogger(__name__)

type RidWatchConfigEntry = ConfigEntry[RidWatchCoordinator]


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
            self._tracks.update(frame, monotonic())

    @callback
    def _async_publish(self, _now: datetime) -> None:
        data = self._tracks.snapshot(monotonic())
        if data != self.data:
            self.async_set_updated_data(data)
