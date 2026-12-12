"""Read Remote ID frames over the native ESPHome connection."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
from time import monotonic, time
from typing import TYPE_CHECKING

from aioesphomeapi import APIConnectionError, SupportsResponseType, UserService
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import CONF_RECEIVERS, CONF_TIMEOUT, DOMAIN, READ_ACTION
from .protocol import decode_frame
from .tracker import Detection, TrackStore

if TYPE_CHECKING:
    from homeassistant.components.esphome.entry_data import RuntimeEntryData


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


def connected_receiver(entries: Iterable[ConfigEntry]) -> RuntimeEntryData | None:
    """Get the current connection for a selected ESPHome device."""
    for entry in entries:
        if entry.state is ConfigEntryState.LOADED and entry.runtime_data.available:
            return entry.runtime_data
    return None


def read_action(runtime: RuntimeEntryData) -> UserService | None:
    """Find the native, argument-free action that returns a frame batch."""
    return next(
        (
            service
            for service in runtime.services.values()
            if service.name == READ_ACTION
            and not service.args
            and service.supports_response
            in (SupportsResponseType.ONLY, SupportsResponseType.OPTIONAL)
        ),
        None,
    )


class RidWatchCoordinator(DataUpdateCoordinator[tuple[Detection, ...]]):
    """Listen to selected receivers and publish snapshots once per second."""

    config_entry: RidWatchConfigEntry

    def __init__(self, hass: HomeAssistant, entry: RidWatchConfigEntry) -> None:
        """Initialize a coordinator for an existing configuration entry."""
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN)
        config = entry.data | entry.options
        self._receivers = frozenset(config[CONF_RECEIVERS])
        self._timeout = config[CONF_TIMEOUT]
        self._tracks = TrackStore(self._timeout)
        self._healthy: dict[str, set[CALLBACK_TYPE]] = {}
        self.data = ()
        self.receivers_online = False

    def _connected_receiver(self, device_id: str) -> RuntimeEntryData | None:
        return connected_receiver(receiver_entries(self.hass, device_id))

    @callback
    def async_start(self) -> None:
        """Start one native read per receiver and schedule track expiration."""
        for device_id in self._receivers:
            self.config_entry.async_create_background_task(
                self.hass,
                self._async_read_receiver(device_id),
                f"Rid Watch reader {device_id}",
            )
        self.config_entry.async_on_unload(
            async_track_time_interval(
                self.hass, self._async_publish, timedelta(seconds=1)
            )
        )

    async def _async_read_receiver(self, device_id: str) -> None:
        """Renew a five-second long poll on the current ESPHome connection."""
        while True:
            runtime = self._connected_receiver(device_id)
            if runtime is not None and (action := read_action(runtime)) is not None:
                # ESPHome reuses runtime_data but replaces this set on disconnect.
                session = runtime.disconnect_callbacks
                try:
                    response = await runtime.client.execute_service(
                        action,
                        {},
                        return_response=True,
                        timeout=10.0,
                    )
                    if runtime.disconnect_callbacks is not session:
                        self._healthy.pop(device_id, None)
                        continue
                    if (
                        runtime is self._connected_receiver(device_id)
                        and response
                        and response.success
                        and response.response_data
                        and self._ingest_batch(response.response_data, runtime.name)
                    ):
                        self._healthy[device_id] = session
                        continue
                except (APIConnectionError, TimeoutError, ValueError) as err:
                    _LOGGER.debug(
                        "Could not read frames from %s: %s", runtime.name, err
                    )
            self._healthy.pop(device_id, None)
            await asyncio.sleep(1)

    def _ingest_batch(self, payload: bytes, receiver: str) -> bool:
        """Consume an API response in memory, using each frame's capture time."""
        if len(payload) > 8192:
            return False
        batch = json.loads(payload)
        if (
            not isinstance(batch, dict)
            or type(batch.get("version")) is not int
            or batch["version"] != 1
        ):
            return False
        rows = batch.get("frames")
        if (
            batch.get("ready") is not True
            or not isinstance(rows, list)
            or len(rows) > 4
        ):
            return False
        now, utc = monotonic(), time()
        for row in rows:
            if not isinstance(row, dict):
                continue
            age = row.get("age_ms")
            if type(age) is not int or not 0 <= age < self._timeout * 1000:
                continue
            if (frame := decode_frame(row, receiver)) is not None:
                self._tracks.update(frame, now, utc, age / 1000)
        return True

    @callback
    def _async_publish(self, _now: datetime) -> None:
        data = self._tracks.snapshot(monotonic())
        online = any(
            (runtime := self._connected_receiver(device_id)) is not None
            and runtime.disconnect_callbacks is session
            for device_id, session in self._healthy.items()
        )
        if data != self.data or online != self.receivers_online:
            self.receivers_online = online
            self.async_set_updated_data(data)
