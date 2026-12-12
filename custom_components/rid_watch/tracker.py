"""Group Wi-Fi reports into active aircraft without retaining a flight history."""

from dataclasses import dataclass, field
from itertools import count

from .const import MAX_TRACKS
from .protocol import AircraftID, Frame, IdentifierType, Position

_RSSI_UPDATE_INTERVAL = 30
_RADIO_SWITCH_DELAY = 2
_MAX_UNTIMED = 8

type _PackKey = tuple[str, str, int, Position]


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
    # Anonymous positions must not block a delayed, explicit change of owner.
    identified_at: float = float("-inf")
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
    anonymous_position_mac: str | None = None
    position_time: float = float("-inf")
    last_timestamp_ds: int | None = None
    recent_untimed: dict[_PackKey, float] = field(default_factory=dict)
    published: Detection | None = None
    published_at: float = float("-inf")
    radio_changed_at: float | None = None

    def remember_pack(self, key: _PackKey, received: float) -> None:
        """Keep the eight most recent distinct packs by first capture time."""
        cache = self.recent_untimed
        cache[key] = min(received, cache.get(key, received))
        if len(cache) > _MAX_UNTIMED:
            del cache[min(cache, key=cache.__getitem__)]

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
            self.remember_pack(key, now)

        if measured_at >= self.position_time:
            self.position = position
            self.anonymous_position_mac = (
                None if frame.identifiers else frame.source_mac
            )
            self.position_time = measured_at

    def shares_id(self, frame: Frame) -> bool:
        return any(
            self.identifiers.get(item.kind) == item.value for item in frame.identifiers
        )

    def matches(self, frame: Frame, received: float) -> bool:
        """Recognize the same aircraft across transports or a change of MAC."""
        serial = self.identifiers.get(IdentifierType.SERIAL)
        if serial is not None and any(
            item.kind == IdentifierType.SERIAL and item.value != serial
            for item in frame.identifiers
        ):
            return False
        if self.shares_id(frame):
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
        """Publish telemetry immediately, but ignore transient radio changes."""
        kind = min(self.identifiers, default=None)
        identifier = (
            AircraftID(kind, self.identifiers[kind]) if kind is not None else None
        )
        position = self.position if now - self.position_time < timeout else None
        previous = self.published
        frame = self.frame
        if (
            previous is not None
            and identifier == previous.identifier
            and position == previous.position
        ):
            if (
                frame.receiver == previous.receiver
                and frame.transport == previous.transport
                and frame.channel == previous.channel
            ):
                self.radio_changed_at = None
                if (
                    frame.rssi == previous.rssi
                    or now - self.published_at < _RSSI_UPDATE_INTERVAL
                ):
                    return previous
            else:
                if self.radio_changed_at is None:
                    self.radio_changed_at = now
                if now - self.radio_changed_at < _RADIO_SWITCH_DELAY:
                    return previous

        self.radio_changed_at = None
        self.published_at = now
        self.published = Detection(
            self.key,
            identifier,
            position,
            frame.receiver,
            frame.transport,
            frame.channel,
            frame.rssi,
        )
        return self.published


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
        if owner is not None:
            source = owner.sources[mac]
            if now - source.last_seen >= self._timeout:
                # Another active address must not keep this MAC reserved.
                del owner.sources[mac]
                owner = None
            elif received < source.claimed_at and not frame.identifiers:
                return  # No reliable owner before the handover.
        track = self._select_track(frame, received, owner)
        self._update_source(track, owner, frame, received)
        for identifier in sorted(frame.identifiers):
            track.identifiers[identifier.kind] = identifier.value
        track.update_position(frame, received, utc - age, self._timeout)
        if received >= track.last_seen:
            track.frame = frame
            track.last_seen = received

    def _select_track(
        self, frame: Frame, received: float, owner: _Track | None
    ) -> _Track:
        """Preserve an identified map marker when merging a provisional track."""
        if owner is not None and not frame.identifiers:
            return owner
        matches = [
            track for track in self._tracks.values() if track.matches(frame, received)
        ]
        if not matches:
            if len(self._tracks) == MAX_TRACKS:
                oldest = min(self._tracks.values(), key=lambda item: item.last_seen)
                del self._tracks[oldest.key]
            track = _Track(next(self._keys), frame, received)
            self._tracks[track.key] = track
            return track
        if len(matches) == 1:
            return matches[0]

        track = max(
            matches,
            key=lambda item: (
                item.published is not None
                and item.published.position is not None
                and item.shares_id(frame),
                item is owner,
            ),
        )
        for duplicate in matches:
            if duplicate is track:
                continue
            serial = track.identifiers.get(IdentifierType.SERIAL)
            other_serial = duplicate.identifiers.get(IdentifierType.SERIAL)
            if serial is None or other_serial is None or serial == other_serial:
                self._merge(track, duplicate)
        return track

    @staticmethod
    def _update_source(
        track: _Track, owner: _Track | None, frame: Frame, received: float
    ) -> None:
        """Only explicit identities can transfer a MAC between known aircraft."""
        mac = frame.source_mac
        source = track.sources.get(mac)
        if source is None:
            source = _Source(received)
            if owner is not None and mac in owner.sources:
                old = owner.sources[mac]
                if received <= old.identified_at:
                    if received >= old.claimed_at:
                        old.claimed_at = old.identified_at
                    return
                del owner.sources[mac]
                # A position attributed before the handover arrived is ambiguous.
                if (
                    owner.anonymous_position_mac == mac
                    and owner.position_time >= received
                ):
                    owner.position = None
                    owner.anonymous_position_mac = None
                source.claimed_at = received
            track.remember_source(mac, source)
        source.last_seen = max(source.last_seen, received)
        if frame.identifiers:
            source.identified_at = max(source.identified_at, received)

    def _merge(self, track: _Track, duplicate: _Track) -> None:
        for kind, value in duplicate.identifiers.items():
            track.identifiers.setdefault(kind, value)
        for mac, source in duplicate.sources.items():
            track.remember_source(mac, source)
        if duplicate.position is not None and (
            track.position is None or duplicate.position_time > track.position_time
        ):
            track.position = duplicate.position
            track.anonymous_position_mac = duplicate.anonymous_position_mac
            track.position_time = duplicate.position_time
        if duplicate.last_timestamp_ds is not None and (
            track.last_timestamp_ds is None
            or duplicate.last_timestamp_ds > track.last_timestamp_ds
        ):
            track.last_timestamp_ds = duplicate.last_timestamp_ds
        for key, received in duplicate.recent_untimed.items():
            track.remember_pack(key, received)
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
