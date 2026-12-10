"""Verify receiver decoding and the Home Assistant detection lifecycle."""

from datetime import timedelta
from pathlib import Path
from struct import pack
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
        "<BBBBBiiHHH6x",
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
    assert frame.position == Position(45.7, -3.2, 200, 50, 10, 270)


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
    tracks.update(first, 1)
    tracks.update(second, 2)
    (drone,) = tracks.snapshot(2)
    assert drone.position == second.position
    tracks.update(identity_only, 29)
    (drone,) = tracks.snapshot(32)
    assert drone.position is None
    assert drone.identifier == AircraftID(IdentifierType.SERIAL, _SERIAL)
    assert tracks.snapshot(59) == ()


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
    esphome = MockConfigEntry(domain="esphome", title="Rid Watch receiver")
    esphome.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=esphome.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:05")},
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["step_id"] == "user"

    invalid = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_RECEIVERS: [], CONF_TIMEOUT: 30}
    )
    assert invalid["errors"] == {CONF_RECEIVERS: "invalid_receivers"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_RECEIVERS: [device.id], CONF_TIMEOUT: 30}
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

    moved = _REMOTE_ID[:34] + pack("<i", 457100000) + _REMOTE_ID[38:]
    hass.bus.async_fire(EVENT_FRAME, {**_event(moved), ATTR_DEVICE_ID: device.id})
    await hass.async_block_till_done()
    async_fire_time_changed(hass, now + timedelta(seconds=6))
    await hass.async_block_till_done()
    (updated_marker,) = hass.states.async_all("geo_location")
    assert updated_marker.entity_id == marker.entity_id
    assert updated_marker.attributes["latitude"] == 45.71

    clock.return_value = 130.0
    async_fire_time_changed(hass, now + timedelta(seconds=33))
    await hass.async_block_till_done()
    assert hass.states.get(count_id).state == "0"
    assert hass.states.get(presence_id).state == "off"
    assert not hass.states.async_all("geo_location")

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
