"""Group Wi-Fi reports into active aircraft without retaining a flight history."""

from collections import deque
from dataclasses import dataclass, field
from itertools import count

from .const import MAX_TRACKS
from .protocol import AircraftID, Frame, IdentifierType, Position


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
class _Track:
    key: int
    frame: Frame
    last_seen: float
    identifiers: dict[IdentifierType, str] = field(default_factory=dict)
    sources: deque[str] = field(default_factory=lambda: deque(maxlen=8))
    position: Position | None = None
    position_time: float = float("-inf")
    last_timestamp_ds: int | None = None
    recent_untimed: deque[tuple[str, str, int, Position]] = field(
        default_factory=lambda: deque(maxlen=8)
    )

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

    def matches(self, frame: Frame) -> bool:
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
        return frame.source_mac in self.sources and all(
            self.identifiers.get(item.kind, item.value) == item.value
            for item in frame.identifiers
        )

    def remember_source(self, source: str) -> None:
        """Keep the most recent radio addresses used by this aircraft."""
        if source in self.sources:
            self.sources.remove(source)
        self.sources.append(source)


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
        matches = [track for track in self._tracks.values() if track.matches(frame)]
        if matches:
            track = next(
                (item for item in matches if frame.source_mac in item.sources),
                matches[0],
            )
            for duplicate in matches:
                if duplicate is track:
                    continue
                serial = track.identifiers.get(IdentifierType.SERIAL)
                other_serial = duplicate.identifiers.get(IdentifierType.SERIAL)
                if serial is None or other_serial is None or serial == other_serial:
                    self._merge(track, duplicate)
        else:
            if len(self._tracks) == MAX_TRACKS:
                oldest = min(self._tracks.values(), key=lambda item: item.last_seen)
                del self._tracks[oldest.key]
            track = _Track(next(self._keys), frame, received)
            self._tracks[track.key] = track

        # A transmitter address may be reused by an aircraft with a different ID.
        for other in self._tracks.values():
            if other is not track and frame.source_mac in other.sources:
                other.sources.remove(frame.source_mac)
        track.remember_source(frame.source_mac)
        for identifier in sorted(frame.identifiers):
            track.identifiers[identifier.kind] = identifier.value
        track.update_position(frame, received, utc - age, self._timeout)
        if received >= track.last_seen:
            track.frame = frame
            track.last_seen = received

    def _merge(self, track: _Track, duplicate: _Track) -> None:
        for kind, value in duplicate.identifiers.items():
            track.identifiers.setdefault(kind, value)
        for source in duplicate.sources:
            track.remember_source(source)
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
        detections = []
        for track in self._tracks.values():
            kind = min(track.identifiers, default=None)
            identifier = (
                AircraftID(kind, track.identifiers[kind]) if kind is not None else None
            )
            frame = track.frame
            detections.append(
                Detection(
                    track.key,
                    identifier,
                    track.position
                    if now - track.position_time < self._timeout
                    else None,
                    frame.receiver,
                    frame.transport,
                    frame.channel,
                    frame.rssi,
                )
            )
        return tuple(detections)
