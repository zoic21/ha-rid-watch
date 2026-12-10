"""Group Wi-Fi reports into active aircraft without retaining a flight history."""

from collections import deque
from dataclasses import dataclass, field, replace
from itertools import count

from .const import MAX_TRACKS
from .protocol import AircraftID, Frame, IdentifierType, Position

_RSSI_UPDATE_INTERVAL = 30


@dataclass(frozen=True)
class Detection:
    """The latest information exposed for one active aircraft."""

    key: int
    identifier: AircraftID | None
    position: Position | None
    receiver: str
    transport: str
    channel: int
    rssi: int


@dataclass
class _Source:
    last_seen: float
    # Before the first known handover, earlier location-only frames can still match.
    claimed_at: float = float("-inf")


@dataclass
class _Track:
    key: int
    frame: Frame
    last_seen: float
    identifiers: dict[IdentifierType, str] = field(default_factory=dict)
    sources: dict[str, _Source] = field(default_factory=dict)
    position: Position | None = None
    position_time: float = float("-inf")
    last_timestamp_ds: int | None = None
    recent_untimed: deque[tuple[str, str, int, Position]] = field(
        default_factory=lambda: deque(maxlen=8)
    )
    published: Detection | None = None
    published_at: float = float("-inf")

    def update_position(
        self, frame: Frame, now: float, utc: float, timeout: int
    ) -> None:
        """Keep radio presence and measurement freshness independent."""
        position = frame.position
        if position is None:
            return

        measured_at = now
        if position.timestamp_ds is not None:
            # The wire timestamp wraps every UTC hour, including at midnight.
            hour = round((utc - position.timestamp_ds / 10) / 3600)
            stamp = hour * 36_000 + position.timestamp_ds
            age = utc - stamp / 10
            if age < -1 or age >= timeout:
                return
            if self.last_timestamp_ds is not None and stamp <= self.last_timestamp_ds:
                return
            self.last_timestamp_ds = stamp
            measured_at -= max(0.0, age)
        elif frame.counter is not None:
            # Multiple receivers can forward the same untimed Wi-Fi pack.
            key = (frame.source_mac, frame.transport, frame.counter, position)
            if key in self.recent_untimed:
                return
            self.recent_untimed.append(key)

        if measured_at >= self.position_time:
            self.position = position
            self.position_time = measured_at

    def matches(self, frame: Frame, received: float) -> bool:
        """Recognize the same aircraft across transports or a change of MAC."""
        serial = self.identifiers.get(IdentifierType.SERIAL)
        if serial is not None and any(
            item.kind == IdentifierType.SERIAL and item.value != serial
            for item in frame.identifiers
        ):
            return False
        if any(
            self.identifiers.get(item.kind) == item.value for item in frame.identifiers
        ):
            return True
        source = self.sources.get(frame.source_mac)
        return (
            source is not None
            and received >= source.claimed_at
            and all(
                self.identifiers.get(item.kind, item.value) == item.value
                for item in frame.identifiers
            )
        )

    def remember_source(self, mac: str, source: _Source) -> None:
        """Retain the eight most recently heard addresses by capture time."""
        self.sources[mac] = source
        if len(self.sources) > 8:
            del self.sources[
                min(self.sources, key=lambda key: self.sources[key].last_seen)
            ]

    def snapshot(self, now: float, timeout: int) -> Detection:
        """Publish movement immediately and sample signal-only changes."""
        kind = min(self.identifiers, default=None)
        current = Detection(
            self.key,
            AircraftID(kind, self.identifiers[kind]) if kind is not None else None,
            self.position if now - self.position_time < timeout else None,
            self.frame.receiver,
            self.frame.transport,
            self.frame.channel,
            self.frame.rssi,
        )
        previous = self.published
        if current == previous:
            return current
        if (
            previous is not None
            and now - self.published_at < _RSSI_UPDATE_INTERVAL
            and current.rssi != previous.rssi
            and replace(current, rssi=previous.rssi) == previous
        ):
            return previous
        self.published, self.published_at = current, now
        return current


class TrackStore:
    """Maintain a bounded set of aircraft and independently expire positions."""

    def __init__(self, timeout: int) -> None:
        """Create an empty store with the given expiry in seconds."""
        self._tracks: dict[int, _Track] = {}
        self._keys = count(1)
        self._timeout = timeout

    def update(self, frame: Frame, now: float, utc: float, age: float = 0.0) -> None:
        """Associate a valid frame with its aircraft."""
        self._expire(now)
        received = now - age
        mac = frame.source_mac
        owner = next((t for t in self._tracks.values() if mac in t.sources), None)
        if (
            owner is not None
            and received < owner.sources[mac].claimed_at
            and not frame.identifiers
        ):
            return  # An anonymous position from before a handover has no reliable owner.
        matches = [
            track for track in self._tracks.values() if track.matches(frame, received)
        ]
        if matches:
            track = next(
                (item for item in matches if frame.source_mac in item.sources),
                matches[0],
            )
        else:
            if len(self._tracks) == MAX_TRACKS:
                oldest = min(self._tracks.values(), key=lambda item: item.last_seen)
                del self._tracks[oldest.key]
            track = _Track(next(self._keys), frame, received)
            self._tracks[track.key] = track

        if owner is None:
            track.remember_source(mac, _Source(received))
        else:
            source = owner.sources[mac]
            if owner is track:
                source.last_seen = max(source.last_seen, received)
            elif received > source.last_seen:
                del owner.sources[mac]
                track.remember_source(mac, _Source(received, claimed_at=received))
            elif received >= source.claimed_at:
                # The older owner arrived late. Only the newer sighting is certain.
                source.claimed_at = source.last_seen

        for duplicate in matches:
            if duplicate is track:
                continue
            serial = track.identifiers.get(IdentifierType.SERIAL)
            other_serial = duplicate.identifiers.get(IdentifierType.SERIAL)
            if serial is None or other_serial is None or serial == other_serial:
                self._merge(track, duplicate)
        for identifier in sorted(frame.identifiers):
            track.identifiers[identifier.kind] = identifier.value
        track.update_position(frame, received, utc - age, self._timeout)
        if received >= track.last_seen:
            track.frame = frame
            track.last_seen = received

    def _merge(self, track: _Track, duplicate: _Track) -> None:
        for kind, value in duplicate.identifiers.items():
            track.identifiers.setdefault(kind, value)
        for mac, source in duplicate.sources.items():
            track.remember_source(mac, source)
        if duplicate.position is not None and (
            track.position is None or duplicate.position_time > track.position_time
        ):
            track.position = duplicate.position
            track.position_time = duplicate.position_time
        if duplicate.last_timestamp_ds is not None and (
            track.last_timestamp_ds is None
            or duplicate.last_timestamp_ds > track.last_timestamp_ds
        ):
            track.last_timestamp_ds = duplicate.last_timestamp_ds
        for key in duplicate.recent_untimed:
            if key not in track.recent_untimed:
                track.recent_untimed.appendleft(key)
        if duplicate.last_seen > track.last_seen:
            track.last_seen = duplicate.last_seen
            track.frame = duplicate.frame
        del self._tracks[duplicate.key]

    def _expire(self, now: float) -> None:
        for key in [
            key
            for key, track in self._tracks.items()
            if now - track.last_seen >= self._timeout
        ]:
            del self._tracks[key]

    def snapshot(self, now: float) -> tuple[Detection, ...]:
        """Return the active detections and fresh positions."""
        self._expire(now)
        return tuple(
            track.snapshot(now, self._timeout) for track in self._tracks.values()
        )
