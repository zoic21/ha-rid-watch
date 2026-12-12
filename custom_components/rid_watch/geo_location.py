"""Live map positions for locally detected drones."""

from homeassistant.components.geo_location import GeolocationEvent
from homeassistant.const import UnitOfLength
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.location import distance

from .const import DOMAIN
from .coordinator import RidWatchConfigEntry
from .tracker import Detection


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RidWatchConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add and retire map points as aircraft positions appear and expire."""
    coordinator = entry.runtime_data
    entities: dict[int, DroneLocation] = {}

    @callback
    def _async_update() -> None:
        located = {drone.key: drone for drone in coordinator.data if drone.position}
        for key in entities.keys() - located.keys():
            entities.pop(key).async_retire()

        new_entities = []
        for key, drone in located.items():
            if (entity := entities.get(key)) is not None:
                entity.async_update_detection(drone)
            else:
                entity = entities[key] = DroneLocation(hass, drone)
                new_entities.append(entity)
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_async_update))
    _async_update()


class DroneLocation(GeolocationEvent):
    """A map point lasting only as long as a valid position is received."""

    _attr_icon = "mdi:drone"
    _attr_should_poll = False
    _attr_source = DOMAIN
    _attr_unit_of_measurement = UnitOfLength.KILOMETERS
    _unrecorded_attributes = frozenset(
        {"latitude", "longitude", "aircraft_id", "friendly_name"}
    )

    def __init__(self, hass: HomeAssistant, detection: Detection) -> None:
        self._home = (hass.config.latitude, hass.config.longitude)
        self._added = False
        self._retired = False
        self._apply_detection(detection)

    @property
    def suggested_object_id(self) -> str:
        """Keep aircraft identifiers out of Recorder's entity IDs."""
        return f"{DOMAIN}_drone_{self._detection.key}"

    def _apply_detection(self, detection: Detection) -> None:
        self._detection = detection
        position = detection.position
        assert position is not None
        identity = detection.identifier
        self._attr_name = f"Drone {identity.value if identity else detection.key}"
        self._attr_latitude = position.latitude
        self._attr_longitude = position.longitude
        distance_m = distance(*self._home, position.latitude, position.longitude)
        self._attr_distance = distance_m / 1000 if distance_m is not None else None
        attributes = {
            "receiver": detection.receiver,
            "transport": detection.transport,
            "channel": detection.channel,
            "rssi_dbm": detection.rssi,
            "altitude_m": position.altitude_m,
            "altitude_reference": position.altitude_reference,
            "height_m": position.height_m,
            "height_reference": position.height_reference,
            "speed_m_s": position.speed_m_s,
            "course_deg": position.course_deg,
        }
        if identity:
            attributes["aircraft_id"] = identity.value
            attributes["id_type"] = identity.kind.name.lower()
        self._attr_extra_state_attributes = {
            key: value for key, value in attributes.items() if value is not None
        }

    async def async_added_to_hass(self) -> None:
        """Complete a pending removal if the position expired during setup."""
        self._added = True
        if self._retired:
            self.hass.async_create_task(self.async_remove(force_remove=True))

    async def async_will_remove_from_hass(self) -> None:
        """Stop publishing once the entity has been removed."""
        self._added = False

    @callback
    def async_retire(self) -> None:
        """Remove the expired map point from Home Assistant."""
        self._retired = True
        if self._added:
            self.hass.async_create_task(self.async_remove(force_remove=True))

    @callback
    def async_update_detection(self, detection: Detection) -> None:
        """Write a changed location or radio signal to Home Assistant."""
        if detection != self._detection:
            self._apply_detection(detection)
            if self._added:
                self.async_write_ha_state()
