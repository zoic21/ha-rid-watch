"""Verify receiver decoding and the Home Assistant detection lifecycle."""

from datetime import timedelta
from pathlib import Path
from struct import pack, pack_into
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from homeassistant import config_entries
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.rid_watch import coordinator
from custom_components.rid_watch.const import (
    CONF_RECEIVERS,
    CONF_TIMEOUT,
    DOMAIN,
    EVENT_FRAME,
)
from custom_components.rid_watch.protocol import (
    AircraftID,
    IdentifierType,
    Position,
    decode_frame,
)
from custom_components.rid_watch.tracker import TrackStore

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


def _event(
    payload: bytes = _REMOTE_ID, transport: str = "wifi_beacon"
) -> dict[str, str]:
    return {
        "version": "1",
        "receiver": "rid-watch",
        "transport": transport,
        "source_mac": "02:00:00:00:00:01",
        "channel": "6",
        "rssi": "-62",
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
    frame = decode_frame(_event(payload, transport))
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
        _event(_REMOTE_ID[:-1]),
        _event(_FRENCH[:-1], "fr_beacon"),
        _event(b"\x01\x01\x02" + _FRENCH[3:], "fr_beacon"),
        {**_event(), "version": "2"},
        {**_event(), "source_mac": "invalid"},
        {**_event(), "payload_hex": "zz"},
    ],
)
def test_invalid_reports_are_ignored(event):
    assert decode_frame(event) is None


def test_group_receivers_and_expire_location_independently():
    first = decode_frame(_event())
    second = decode_frame(
        {**_event(_FRENCH, "fr_beacon"), "source_mac": "02:00:00:00:00:02"}
    )
    identity_only = decode_frame(_event(b"\x05\xf2\x19\x01" + _REMOTE_ID[4:29]))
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
    frame = decode_frame({**_event(raw), "receiver": receiver})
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


def test_ground_height_reference():
    payload = bytearray(_REMOTE_ID)
    payload[30] |= 4
    frame = decode_frame(_event(payload))
    assert frame.position.height_reference == "ground"


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Make the custom integration available in an isolated HA configuration."""
    root = Path(hass_tmp_config_dir) / "custom_components"
    root.mkdir(exist_ok=True)
    source = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
    (root / DOMAIN).symlink_to(source, target_is_directory=True)
    return hass_tmp_config_dir


@pytest.mark.asyncio
async def test_setup_receive_expire_and_unload(hass, monkeypatch):
    """Exercise setup through the UI, the event bus, and the entity platforms."""
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(coordinator, "monotonic", clock)
    esphome = MockConfigEntry(
        domain="esphome",
        title="Rid Watch receiver",
        state=config_entries.ConfigEntryState.LOADED,
    )
    esphome.runtime_data = SimpleNamespace(available=True)
    esphome.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=esphome.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:05")},
    )
    backup = MockConfigEntry(
        domain="esphome",
        title="Second receiver",
        state=config_entries.ConfigEntryState.LOADED,
    )
    backup.runtime_data = SimpleNamespace(available=False)
    backup.add_to_hass(hass)
    second = dr.async_get(hass).async_get_or_create(
        config_entry_id=backup.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:06")},
    )
    esphome.runtime_data.available = False
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["step_id"] == "user"

    invalid = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_RECEIVERS: [], CONF_TIMEOUT: 30}
    )
    assert invalid["errors"] == {CONF_RECEIVERS: "invalid_receivers"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_RECEIVERS: [device.id, second.id], CONF_TIMEOUT: 30}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state is config_entries.ConfigEntryState.LOADED
    registered = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    count_id = next(item.entity_id for item in registered if item.domain == "sensor")
    presence_id = next(
        item.entity_id for item in registered if item.domain == "binary_sensor"
    )
    assert hass.states.get(count_id).state == "unavailable"
    assert hass.states.get(presence_id).state == "unavailable"
    esphome.runtime_data.available = True
    now = dt_util.utcnow()

    hass.bus.async_fire(EVENT_FRAME, {**_event(), ATTR_DEVICE_ID: "another-receiver"})
    async_fire_time_changed(hass, now + timedelta(seconds=2))
    await hass.async_block_till_done()
    assert hass.states.get(count_id).state == "0"
    assert hass.states.get(presence_id).state == "off"

    hass.bus.async_fire(EVENT_FRAME, {**_event(), ATTR_DEVICE_ID: device.id})
    await hass.async_block_till_done()
    async_fire_time_changed(hass, now + timedelta(seconds=4))
    await hass.async_block_till_done()
    assert hass.states.get(count_id).state == "1"
    assert hass.states.get(presence_id).state == "on"
    (marker,) = hass.states.async_all("geo_location")
    assert marker.attributes["aircraft_id"] == _SERIAL
    assert marker.attributes["latitude"] == 45.7
    assert marker.attributes["longitude"] == -3.2
    assert marker.attributes["source"] == DOMAIN
    assert marker.attributes["altitude_reference"] == "wgs84_ellipsoid"
    assert marker.attributes["height_reference"] == "takeoff"

    moved = _REMOTE_ID[:34] + pack("<i", 457100000) + _REMOTE_ID[38:]
    hass.bus.async_fire(EVENT_FRAME, {**_event(moved), ATTR_DEVICE_ID: device.id})
    await hass.async_block_till_done()
    async_fire_time_changed(hass, now + timedelta(seconds=6))
    await hass.async_block_till_done()
    (updated_marker,) = hass.states.async_all("geo_location")
    assert updated_marker.entity_id == marker.entity_id
    assert updated_marker.attributes["latitude"] == 45.71

    backup.runtime_data.available = True
    esphome.runtime_data.available = False
    async_fire_time_changed(hass, now + timedelta(seconds=8))
    await hass.async_block_till_done()
    assert hass.states.get(count_id).state == "1"
    assert hass.states.get(presence_id).state == "on"
    backup.runtime_data.available = False
    async_fire_time_changed(hass, now + timedelta(seconds=10))
    await hass.async_block_till_done()
    assert hass.states.get(count_id).state == "unavailable"
    assert hass.states.get(presence_id).state == "unavailable"
    clock.return_value = 130.0
    async_fire_time_changed(hass, now + timedelta(seconds=33))
    await hass.async_block_till_done()
    assert not hass.states.async_all("geo_location")
    assert hass.states.get(count_id).state == "unavailable"
    backup.runtime_data.available = True
    async_fire_time_changed(hass, now + timedelta(seconds=35))
    await hass.async_block_till_done()
    assert hass.states.get(count_id).state == "0"
    assert hass.states.get(presence_id).state == "off"

    original_coordinator = entry.runtime_data
    options = await hass.config_entries.options.async_init(entry.entry_id)
    assert options["step_id"] == "init"
    saved = await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_RECEIVERS: [device.id], CONF_TIMEOUT: 5}
    )
    assert saved["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options[CONF_TIMEOUT] == 5
    assert entry.runtime_data is not original_coordinator
    assert hass.bus.async_listeners()[EVENT_FRAME] == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hass.bus.async_listeners().get(EVENT_FRAME)

    # These API connections are simulated; no ESPHome manager was actually loaded.
    for receiver in (esphome, backup):
        receiver.mock_state(hass, config_entries.ConfigEntryState.NOT_LOADED)
