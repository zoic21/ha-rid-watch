"""Verify receiver decoding and the Home Assistant detection lifecycle."""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from struct import pack, pack_into
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aioesphomeapi import APIConnectionError, SupportsResponseType
from homeassistant import config_entries
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.rid_watch import coordinator
from custom_components.rid_watch.const import (
    CONF_RECEIVERS,
    CONF_TIMEOUT,
    DOMAIN,
    READ_ACTION,
)
from custom_components.rid_watch.protocol import (
    AircraftID,
    IdentifierType,
    Position,
    decode_frame,
)
from custom_components.rid_watch.tracker import TrackStore

try:
    from pytest_homeassistant.common import (
        MockConfigEntry,
        MockModule,
        async_fire_time_changed,
        mock_integration,
    )
    from pytest_homeassistant.components.recorder.common import (
        async_wait_recording_done,
    )
except (
    ModuleNotFoundError
):  # The minimum supported HA release uses the earlier test package.
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        MockModule,
        async_fire_time_changed,
        mock_integration,
    )
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

_SERIAL = "TESTDRONE0001"
_REMOTE_ID = (
    b"\x05\xf2\x19\x02"
    + b"\x02\x12"
    + _SERIAL.encode().ljust(20, b"\x00")
    + bytes(3)
    + pack(
        "<BBBBBiiHHH2xH2x",
        0x12,
        0x22,
        90,
        40,
        0,
        457000000,
        -32000000,
        0,
        2400,
        2100,
        0xFFFF,
    )
)
_FRENCH = (
    b"\x01\x01\x01\x03"
    + bytes([len(_SERIAL)])
    + _SERIAL.encode()
    + b"\x04\x04"
    + pack(">i", 4570000)
    + b"\x05\x04"
    + pack(">i", -320000)
    + b"\x06\x02\x00\xc8\x07\x02\x00\x32\x0a\x01\x0a\x0b\x02\x01\x0e"
)


def _row(
    payload: bytes = _REMOTE_ID, transport: str = "wifi_beacon"
) -> dict[str, object]:
    return {
        "age_ms": 0,
        "transport": transport,
        "source_mac": "02:00:00:00:00:01",
        "channel": 6,
        "rssi": -62,
        "payload_hex": payload.hex(),
    }


@pytest.mark.parametrize(
    ("payload", "transport"),
    [
        (_REMOTE_ID, "wifi_beacon"),
        (_REMOTE_ID, "wifi_nan"),
        (_FRENCH, "fr_beacon"),
    ],
)
def test_decode_coordinates_and_units(payload, transport):
    frame = decode_frame(_row(payload, transport), "rid-watch")
    assert frame is not None
    assert frame.identifiers == {AircraftID(IdentifierType.SERIAL, _SERIAL)}
    french = transport == "fr_beacon"
    assert frame.position == Position(
        45.7,
        -3.2,
        200,
        50,
        10,
        270,
        "mean_sea_level" if french else "wgs84_ellipsoid",
        "takeoff_or_pilot" if french else "takeoff",
    )


@pytest.mark.parametrize(
    "event",
    [
        _row(_REMOTE_ID[:-1]),
        _row(_FRENCH[:-1], "fr_beacon"),
        _row(b"\x01\x01\x02" + _FRENCH[3:], "fr_beacon"),
        {**_row(), "channel": True},
        {**_row(), "source_mac": "invalid"},
        {**_row(), "payload_hex": "zz"},
    ],
)
def test_invalid_reports_are_ignored(event):
    assert decode_frame(event, "rid-watch") is None


def test_group_receivers_and_expire_location_independently():
    first = decode_frame(_row(), "rid-watch")
    second = decode_frame(
        {**_row(_FRENCH, "fr_beacon"), "source_mac": "02:00:00:00:00:02"}, "roof"
    )
    identity_only = decode_frame(
        _row(b"\x05\xf2\x19\x01" + _REMOTE_ID[4:29]), "rid-watch"
    )
    assert first and second and identity_only

    tracks = TrackStore(30)
    tracks.update(first, 1, 1)
    tracks.update(second, 2, 2)
    (drone,) = tracks.snapshot(2)
    assert drone.position == second.position
    tracks.update(identity_only, 29, 29)
    (drone,) = tracks.snapshot(32)
    assert drone.position is None
    assert drone.identifier == AircraftID(IdentifierType.SERIAL, _SERIAL)
    assert tracks.snapshot(59) == ()


def _location(stamp, latitude, *, receiver="roof", counter=5):
    raw = bytearray(_REMOTE_ID)
    raw[0] = counter
    pack_into("<i", raw, 34, round(latitude * 10_000_000))
    pack_into("<H", raw, 50, stamp)
    frame = decode_frame(_row(raw), receiver)
    assert frame is not None
    return frame


def test_measurement_order_expiry_and_hour_rollover():
    tracks = TrackStore(30)
    before = _location(35998, 45.7)
    after = _location(0, 45.71)
    tracks.update(before, 100, 3599.9)
    tracks.update(after, 101, 3600.9)
    tracks.update(before, 102, 3601.9)
    tracks.update(_location(0, 45.71, receiver="garage"), 125, 3624.9)
    assert tracks.snapshot(125)[0].position == after.position
    assert tracks.snapshot(131)[0].position is None
    # A late copy still indicates radio presence, but cannot recreate the marker.
    tracks.update(after, 140, 3639.9)
    assert tracks.snapshot(140)[0].position is None


def test_old_first_fix_and_untimed_duplicate():
    tracks = TrackStore(30)
    tracks.update(_location(1_000, 45.7), 12, 144)
    assert tracks.snapshot(12)[0].position is None
    untimed = _location(0xFFFF, 45.72, counter=255)
    tracks.update(untimed, 13, 145)
    tracks.update(_location(0xFFFF, 45.72, receiver="garage", counter=255), 35, 167)
    assert tracks.snapshot(43)[0].position is None
    current = _location(0xFFFF, 45.72, counter=0)
    tracks.update(current, 44, 176)
    assert tracks.snapshot(44)[0].position == current.position


def test_delayed_receiver_cannot_revive_an_old_position_or_extend_presence():
    tracks = TrackStore(30)
    recent = _location(0xFFFF, 45.72, receiver="roof")
    delayed = _location(0xFFFF, 45.71, receiver="garage")
    tracks.update(recent, 100, 100)
    tracks.update(delayed, 110, 110, age=20)
    (drone,) = tracks.snapshot(110)
    assert drone.position == recent.position
    assert drone.receiver == "roof"
    assert not tracks.snapshot(130)


@pytest.mark.parametrize("old_report_first", [False, True])
def test_late_reports_do_not_reclaim_a_reused_mac(old_report_first):
    tracks = TrackStore(30)
    first = _location(0xFFFF, 45.7)
    second = replace(
        _location(0xFFFF, 45.8),
        position=None,
        identifiers=frozenset({AircraftID(IdentifierType.SERIAL, "SECOND")}),
    )
    if old_report_first:
        tracks.update(first, 100, 100)
    tracks.update(second, 105, 105)
    tracks.update(replace(first, receiver="garage"), 106, 106, age=6)
    # A late anonymous position predating the handover must not move either drone.
    late = replace(_location(0xFFFF, 45.6), identifiers=frozenset())
    tracks.update(late, 107, 107, age=5)
    drones = {d.identifier.value: d for d in tracks.snapshot(107)}
    assert drones["SECOND"].position == second.position
    assert drones[_SERIAL].position == first.position
    current = replace(_location(0xFFFF, 45.81), identifiers=frozenset())
    tracks.update(current, 108, 108)
    drones = {d.identifier.value: d for d in tracks.snapshot(108)}
    assert drones["SECOND"].position == current.position
    assert drones[_SERIAL].position == first.position


def test_delayed_new_identity_takes_priority_over_anonymous_observations():
    tracks = TrackStore(30)
    first = _location(0xFFFF, 45.7)
    second = replace(
        first,
        position=None,
        identifiers=frozenset({AircraftID(IdentifierType.SERIAL, "SECOND")}),
    )
    anonymous = replace(_location(0xFFFF, 45.71), identifiers=frozenset())
    tracks.update(first, 100, 100)
    tracks.update(anonymous, 106, 106)
    tracks.update(second, 107, 107, age=2)
    current = replace(_location(0xFFFF, 45.72), identifiers=frozenset())
    tracks.update(current, 108, 108)
    drones = {d.identifier.value: d for d in tracks.snapshot(108)}
    assert drones["SECOND"].position == current.position
    assert drones[_SERIAL].position is None


def test_active_aircraft_does_not_keep_its_old_mac_forever():
    tracks = TrackStore(30)
    first = _location(0xFFFF, 45.7)
    moved = replace(_location(0xFFFF, 45.71), source_mac="02:00:00:00:00:02")
    tracks.update(first, 100, 100)
    tracks.update(moved, 120, 120)
    anonymous = replace(_location(0xFFFF, 45.8), identifiers=frozenset())
    tracks.update(anonymous, 131, 131)
    second = replace(
        first,
        position=None,
        identifiers=frozenset({AircraftID(IdentifierType.SERIAL, "SECOND")}),
    )
    tracks.update(second, 132, 132)
    drones = {d.identifier.value: d for d in tracks.snapshot(132)}
    assert drones[_SERIAL].position == moved.position
    assert drones["SECOND"].position == anonymous.position


@pytest.mark.parametrize("published", [False, True])
def test_merge_keeps_published_marker_and_recent_packs(published):
    tracks = TrackStore(30)
    first = _location(0xFFFF, 45.7)
    tracks.update(first, 100, 100)
    if published:
        (marker,) = tracks.snapshot(100)
    for i in range(8):
        position = replace(
            _location(0xFFFF, 45.71 + i * 0.001, counter=i),
            source_mac="02:00:00:00:00:02",
            identifiers=frozenset(),
        )
        tracks.update(position, 101 + i, 101 + i)
    identity = replace(first, source_mac=position.source_mac, position=None)
    tracks.update(identity, 110, 110)
    (merged,) = tracks.snapshot(110)
    assert merged.position == position.position
    if published:
        assert merged.key == marker.key
    tracks.update(replace(position, receiver="garage"), 112, 112)
    assert tracks.snapshot(138)[0].position is None


def test_receiver_alternation_keeps_radio_attributes_together():
    tracks = TrackStore(30)
    roof = _location(0xFFFF, 45.7)
    garage = replace(roof, receiver="garage", channel=1, rssi=-50)
    for tick in range(60):
        frame = replace(garage if tick % 2 else roof, counter=tick)
        tracks.update(frame, tick, tick)
        (detection,) = tracks.snapshot(tick)
        assert (detection.receiver, detection.channel, detection.rssi) == (
            "roof",
            6,
            -62,
        )
    tracks.update(replace(garage, counter=60), 60, 60)
    (detection,) = tracks.snapshot(61)
    assert (detection.receiver, detection.channel, detection.rssi) == ("garage", 1, -50)
    moved = _location(0xFFFF, 45.72)
    tracks.update(moved, 62, 62)
    assert tracks.snapshot(62)[0].position == moved.position
    assert tracks.snapshot(62)[0].receiver == "roof"


def test_signal_refresh_and_immediate_position_updates():
    tracks = TrackStore(60)
    original = _location(0xFFFF, 45.7)
    tracks.update(original, 100, 100)
    assert tracks.snapshot(100)[0].rssi == original.rssi
    for tick in range(101, 130):
        tracks.update(replace(original, rssi=-50 - tick % 2), tick, tick)
        assert tracks.snapshot(tick)[0].rssi == original.rssi
    # The latest signal is eventually published even if no more frames arrive.
    assert tracks.snapshot(130)[0].rssi == -51
    moved = replace(_location(0xFFFF, 45.8), rssi=-68)
    tracks.update(moved, 131, 131)
    (detection,) = tracks.snapshot(131)
    assert detection.position == moved.position and detection.rssi == -68
    tracks.update(replace(moved, receiver="garage", rssi=-60), 132, 132)
    assert tracks.snapshot(132)[0].receiver == "roof"
    (detection,) = tracks.snapshot(134)
    assert detection.receiver == "garage" and detection.rssi == -60


def test_ground_height_reference():
    payload = bytearray(_REMOTE_ID)
    payload[30] |= 4
    frame = decode_frame(_row(payload), "rid-watch")
    assert frame.position.height_reference == "ground"


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Make the custom integration available in an isolated HA configuration."""
    root = Path(hass_tmp_config_dir) / "custom_components"
    root.mkdir(exist_ok=True)
    source = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
    (root / DOMAIN).symlink_to(source, target_is_directory=True)
    return hass_tmp_config_dir


class NativeReceiver:
    def __init__(self, name):
        self.name = name
        self.available = True
        self.action = SimpleNamespace(
            name=READ_ACTION, args=[], supports_response=SupportsResponseType.ONLY
        )
        self.services = {1: self.action}
        self.disconnect_callbacks = set()
        self.client = self
        self.replies = asyncio.Queue()
        self.pending = 0

    async def execute_service(self, action, args, *, return_response, timeout):
        assert action is self.action and args == {} and return_response and timeout > 5
        self.pending += 1
        try:
            result, ack = await self.replies.get()
            ack.set_result(None)
            if isinstance(result, Exception):
                raise result
            return SimpleNamespace(
                success=True, response_data=json.dumps(result).encode()
            )
        finally:
            self.pending -= 1

    async def send(self, *rows, error=None, **changes):
        ack = asyncio.get_running_loop().create_future()
        self.replies.put_nowait(
            (error or {"version": 1, "ready": True, "frames": rows, **changes}, ack)
        )
        await asyncio.wait_for(ack, timeout=4)


@pytest.mark.asyncio
async def test_setup_receive_expire_and_unload(
    recorder_mock, hass, monkeypatch, enable_custom_integrations
):
    """Exercise native reads, multiple receivers, expiry, retry and cancellation."""
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(coordinator, "monotonic", clock)
    mock_integration(hass, MockModule("esphome"))

    def add_receiver(name, mac):
        entry = MockConfigEntry(
            domain="esphome", title=name, state=config_entries.ConfigEntryState.LOADED
        )
        entry.runtime_data = NativeReceiver(name)
        entry.add_to_hass(hass)
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={(dr.CONNECTION_NETWORK_MAC, mac)},
        )
        return entry, device

    esp, device = add_receiver("roof", "02:00:00:00:00:05")
    backup, second = add_receiver("garage", "02:00:00:00:00:06")
    other, other_device = add_receiver("other", "02:00:00:00:00:07")
    roof, garage = esp.runtime_data, backup.runtime_data
    garage.services.clear()  # Legacy firmware has no native read action.
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    invalid = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_RECEIVERS: [], CONF_TIMEOUT: 30}
    )
    assert invalid["errors"] == {CONF_RECEIVERS: "invalid_receivers"}
    selection = {CONF_RECEIVERS: [device.id, second.id], CONF_TIMEOUT: 30}
    invalid = await hass.config_entries.flow.async_configure(
        result["flow_id"], selection
    )
    assert invalid["errors"] == {CONF_RECEIVERS: "missing_receiver_firmware"}
    garage.available = False  # A known device can be configured while offline.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_RECEIVERS: [device.id, second.id], CONF_TIMEOUT: 30}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    entry = result["result"]
    registered = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    count_id = next(item.entity_id for item in registered if item.domain == "sensor")
    presence_id = next(
        item.entity_id for item in registered if item.domain == "binary_sensor"
    )
    now = dt_util.utcnow()

    async def tick(seconds):
        async_fire_time_changed(hass, now + timedelta(seconds=seconds))
        await hass.async_block_till_done()

    assert hass.states.get(count_id).state == "unavailable"
    assert hass.states.get(presence_id).state == "unavailable"
    await roof.send()
    await tick(2)
    assert hass.states.get(count_id).state == "0"
    assert hass.states.get(presence_id).state == "off"

    await roof.send({"age_ms": -1}, {**_row(), "age_ms": 30001}, _row())
    await tick(4)
    assert hass.states.get(count_id).state == "1"
    assert hass.states.get(presence_id).state == "on"
    (marker,) = hass.states.async_all("geo_location")
    assert marker.entity_id.startswith("geo_location.rid_watch_drone_")
    assert _SERIAL.lower() not in marker.entity_id
    assert marker.attributes["aircraft_id"] == _SERIAL
    assert marker.attributes["latitude"] == 45.7
    assert marker.attributes["receiver"] == "roof"
    assert marker.attributes["altitude_reference"] == "wgs84_ellipsoid"

    await async_wait_recording_done(hass)
    history = await recorder_mock.async_add_executor_job(
        get_significant_states,
        hass,
        now - timedelta(seconds=1),
        None,
        [marker.entity_id, count_id, presence_id],
    )
    recorded = history[marker.entity_id][-1].attributes
    assert recorded["source"] == DOMAIN
    assert not {"latitude", "longitude", "friendly_name", "aircraft_id"}.intersection(
        recorded
    )
    assert history[count_id][-1].state == "1"
    assert history[presence_id][-1].state == "on"

    clock.return_value = 110
    moved = _REMOTE_ID[:34] + pack("<i", 457100000) + _REMOTE_ID[38:]
    await roof.send({**_row(moved), "age_ms": 8000})
    await tick(6)
    (marker,) = hass.states.async_all("geo_location")
    assert marker.attributes["latitude"] == 45.71

    await roof.send(error=APIConnectionError("Disconnected"))
    await tick(8)
    assert hass.states.get(count_id).state == "unavailable"
    garage.available = True
    garage.services[1] = garage.action
    await garage.send()
    await tick(10)
    assert hass.states.get(count_id).state == "1"
    clock.return_value = 132
    await tick(33)
    assert (
        hass.states.get(count_id).state == "0"
    )  # 30 s after capture, including queue age.
    assert not hass.states.async_all("geo_location")
    garage.available = False
    await tick(35)
    assert hass.states.get(presence_id).state == "unavailable"
    await roof.send(ready=False)
    await tick(37)
    assert hass.states.get(count_id).state == "unavailable"
    await roof.send()
    await tick(39)
    assert hass.states.get(presence_id).state == "off"
    assert other.runtime_data.pending == 0

    # ESPHome replaces the callback set even if it reconnects between two ticks.
    roof.disconnect_callbacks = set()
    await tick(41)
    assert hass.states.get(count_id).state == "unavailable"
    await roof.send(_row())  # The response belongs to the old connection.
    await tick(43)
    assert hass.states.get(count_id).state == "unavailable"
    assert not hass.states.async_all("geo_location")
    await roof.send()
    await tick(45)
    assert hass.states.get(count_id).state == "0"

    original = entry.runtime_data
    options = await hass.config_entries.options.async_init(entry.entry_id)
    other.runtime_data.action.supports_response = SupportsResponseType.NONE
    invalid = await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_RECEIVERS: [other_device.id], CONF_TIMEOUT: 5}
    )
    assert invalid["errors"] == {CONF_RECEIVERS: "missing_receiver_firmware"}
    saved = await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_RECEIVERS: [device.id], CONF_TIMEOUT: 5}
    )
    assert saved["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.runtime_data is not original
    assert roof.pending == 1 and garage.pending == 0
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert roof.pending == 0
    for receiver in (esp, backup, other):
        receiver.mock_state(hass, config_entries.ConfigEntryState.NOT_LOADED)
