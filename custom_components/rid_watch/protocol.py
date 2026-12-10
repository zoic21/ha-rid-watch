"""Decode the payloads forwarded by the Rid Watch ESPHome receiver."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from struct import Struct

_MAC = re.compile(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}")
_HEX = re.compile(r"[a-fA-F0-9]+")
_MESSAGE_SIZE = 25
_LOCATION = Struct("<BBBiiHHH")
_FR_FIELD_SIZES = {1: 1, 2: 30, 4: 4, 5: 4, 6: 2, 7: 2, 10: 1, 11: 2}


class IdentifierType(IntEnum):
    """Supported identifiers in preference order."""

    SERIAL = 1
    REGISTRATION = 2
    UTM = 3
    SESSION = 4
    FRENCH = 5


@dataclass(frozen=True, order=True)
class AircraftID:
    """An aircraft identifier and its type."""

    kind: IdentifierType
    value: str


@dataclass(frozen=True)
class Position:
    """Position and optional telemetry of the aircraft."""

    latitude: float
    longitude: float
    altitude_m: float | None = None
    height_m: float | None = None
    speed_m_s: float | None = None
    course_deg: int | None = None
    altitude_reference: str | None = None
    height_reference: str | None = None
    # Freshness metadata should not trigger entity writes for a stationary aircraft.
    timestamp_ds: int | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Frame:
    """One decoded radio report."""

    receiver: str
    transport: str
    source_mac: str
    channel: int
    rssi: int
    identifiers: frozenset[AircraftID]
    position: Position | None
    counter: int | None


def decode_frame(data: Mapping[str, object]) -> Frame | None:
    """Validate the ESPHome event and decode its aircraft data."""
    if data.get("version") != "1":
        return None

    receiver = data.get("receiver")
    transport = data.get("transport")
    source_mac = data.get("source_mac")
    channel = data.get("channel")
    rssi = data.get("rssi")
    payload_hex = data.get("payload_hex")
    if (
        not isinstance(receiver, str)
        or not 1 <= len(receiver) <= 63
        or not isinstance(transport, str)
        or not isinstance(source_mac, str)
        or not _MAC.fullmatch(source_mac)
        or not isinstance(channel, str)
        or not 1 <= len(channel) <= 2
        or not isinstance(rssi, str)
        or not 1 <= len(rssi) <= 4
        or not isinstance(payload_hex, str)
        or not 2 <= len(payload_hex) <= 510
        or len(payload_hex) % 2
        or not _HEX.fullmatch(payload_hex)
    ):
        return None
    try:
        channel_number = int(channel)
        rssi_dbm = int(rssi)
    except ValueError:
        return None
    if not 1 <= channel_number <= 13 or not -128 <= rssi_dbm <= 0:
        return None

    payload = bytes.fromhex(payload_hex)
    if transport in ("wifi_beacon", "wifi_nan"):
        identifiers, position = _decode_message_pack(payload)
    elif transport == "fr_beacon":
        identifiers, position = _decode_french(payload)
    else:
        return None
    if not identifiers and position is None:
        return None
    return Frame(
        receiver,
        transport,
        source_mac.lower(),
        channel_number,
        rssi_dbm,
        frozenset(identifiers),
        position,
        payload[0] if transport != "fr_beacon" else None,
    )


def _text_identifier(raw: bytes) -> str | None:
    """Read an ASCII aircraft identifier, excluding padding."""
    raw = raw.rstrip(b"\x00 ")
    if raw and all(0x21 <= byte <= 0x7E for byte in raw):
        return raw.decode("ascii").upper()
    return None


def _decode_message_pack(
    payload: bytes,
) -> tuple[set[AircraftID], Position | None]:
    """Read Basic ID and Location messages from a Wi-Fi message pack."""
    # Byte 0 is the receiver-forwarded broadcast counter. The pack follows.
    if (
        len(payload) < 4
        or payload[1] >> 4 != 0xF
        or (payload[1] & 0xF) > 2
        or payload[2] != _MESSAGE_SIZE
        or not 1 <= payload[3] <= 9
        or len(payload) != 4 + payload[3] * _MESSAGE_SIZE
    ):
        return set(), None

    identifiers = set()
    position = None
    for offset in range(4, len(payload), _MESSAGE_SIZE):
        message = payload[offset : offset + _MESSAGE_SIZE]
        if (message[0] & 0xF) > 2:
            continue
        match message[0] >> 4:
            case 0:
                id_type = message[1] >> 4
                raw_id = message[2:22]
                if id_type in (IdentifierType.SERIAL, IdentifierType.REGISTRATION):
                    if value := _text_identifier(raw_id):
                        identifiers.add(AircraftID(IdentifierType(id_type), value))
                elif id_type in (IdentifierType.UTM, IdentifierType.SESSION) and any(
                    raw_id
                ):
                    identifiers.add(
                        AircraftID(IdentifierType(id_type), raw_id.hex().upper())
                    )
            case 1:
                position = _decode_location(message)
    return identifiers, position


def _decode_location(message: bytes) -> Position | None:
    """Decode OpenDroneID location units and missing-value encodings."""
    flags = message[1]
    course, speed, _, latitude, longitude, _, altitude, height = _LOCATION.unpack_from(
        message, 2
    )
    latitude /= 10_000_000
    longitude /= 10_000_000
    if not _valid_coordinates(latitude, longitude):
        return None
    if flags & 0x02:
        course += 180
    speed_m_s = speed * 0.75 + 63.75 if flags & 0x01 else speed * 0.25
    timestamp_ds = int.from_bytes(message[21:23], "little")
    return Position(
        latitude,
        longitude,
        altitude * 0.5 - 1000 if altitude else None,
        height * 0.5 - 1000 if height else None,
        speed_m_s if speed_m_s < 255 else None,
        course if course < 360 else None,
        altitude_reference="wgs84_ellipsoid" if altitude else None,
        height_reference=("ground" if flags & 0x04 else "takeoff") if height else None,
        timestamp_ds=timestamp_ds if timestamp_ds <= 36_000 else None,
    )


def _decode_french(payload: bytes) -> tuple[set[AircraftID], Position | None]:
    """Read the aircraft data from the French electronic identification TLVs."""
    fields: dict[int, bytes] = {}
    offset = 0
    while offset < len(payload):
        if len(payload) - offset < 2:
            return set(), None
        kind, size = payload[offset : offset + 2]
        offset += 2
        if size > len(payload) - offset:
            return set(), None
        if _FR_FIELD_SIZES.get(kind) == size or (kind == 3 and 1 <= size <= 20):
            fields[kind] = payload[offset : offset + size]
        offset += size
    if fields.get(1) != b"\x01":
        return set(), None

    identifiers = set()
    for kind, id_type in ((2, IdentifierType.FRENCH), (3, IdentifierType.SERIAL)):
        if value := _text_identifier(fields.get(kind, b"")):
            identifiers.add(AircraftID(id_type, value))
    if 4 not in fields or 5 not in fields:
        return identifiers, None

    latitude = int.from_bytes(fields[4], "big", signed=True) / 100_000
    longitude = int.from_bytes(fields[5], "big", signed=True) / 100_000
    if not _valid_coordinates(latitude, longitude):
        return identifiers, None

    course = int.from_bytes(fields[11], "big") if 11 in fields else 360
    return identifiers, Position(
        latitude,
        longitude,
        int.from_bytes(fields[6], "big", signed=True) if 6 in fields else None,
        int.from_bytes(fields[7], "big", signed=True) if 7 in fields else None,
        fields[10][0] if 10 in fields else None,
        course if course < 360 else None,
        altitude_reference="mean_sea_level" if 6 in fields else None,
        height_reference="takeoff_or_pilot" if 7 in fields else None,
    )


def _valid_coordinates(latitude: float, longitude: float) -> bool:
    """Reject coordinates outside the GPS range and the zero placeholder."""
    return (
        (latitude != 0 or longitude != 0)
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
    )
