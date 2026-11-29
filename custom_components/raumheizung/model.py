"""Rooms, their sensors, windows and valves, and the stored settings."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.storage import Store

from .const import (
    DOMAIN,
    IGNORED_SOURCE_PLATFORMS,
    KIND_CLIMATE,
    KIND_SWITCH,
    FRITZ_SETPOINT_SUFFIXES,
    PRESET_DEFAULTS,
    WINDOW_DEVICE_CLASSES,
)
from .fusion import METHOD_MEAN

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Source:
    """A temperature sensor in the room."""

    entity_id: str
    name: str
    # Sensors built into a valve (a FRITZ!DECT thermostat on the radiator or
    # in the manifold box) do not measure the room: offered, but off by default.
    default_on: bool


@dataclass(frozen=True)
class Actuator:
    """Something that opens and closes the heating of the room."""

    entity_id: str
    name: str
    kind: str
    # The climate entity whose target shows where the valve really is.  A
    # Gigaset thermostat has no "off": closed is 5 °C, open 30 °C, and any
    # other target means it regulates on its own sensor.
    setpoint_entity: str | None = None
    # Gigaset gateway 1.0.77+: where the room temperature is sent so the
    # thermostat regulates on it, and the button that hands it back to its
    # own sensor.
    room_temperature_entity: str | None = None
    own_sensor_entity: str | None = None
    # FRITZ!DECT: the preset its FRITZ!Box schedule wants now (comfort/eco)
    # and the FRITZ!Box temperatures of both.
    schedule_entity: str | None = None
    comfort_entity: str | None = None
    eco_entity: str | None = None


@dataclass(frozen=True)
class Window:
    """A window or door contact in the room."""

    entity_id: str
    name: str


@dataclass(frozen=True)
class Room:
    """A heating zone: one or more areas regulated together.

    area_id is the zone's leading area (the one the others joined); its
    entities keep that key, so they stay the same when more rooms join.
    """

    area_id: str
    name: str
    sources: tuple[Source, ...]
    actuators: tuple[Actuator, ...]
    members: tuple[str, ...] = ()
    windows: tuple[Window, ...] = ()


@dataclass(frozen=True)
class Candidate:
    """An area that can belong to a heating zone (it has a valve or a sensor)."""

    area_id: str
    name: str
    has_valve: bool


def _area_of(entry: er.RegistryEntry, devices: dr.DeviceRegistry) -> str | None:
    if entry.area_id:
        return entry.area_id
    if entry.device_id:
        device = devices.async_get(entry.device_id)
        if device is not None:
            return device.area_id
    return None


def _display_name(hass: HomeAssistant, entry: er.RegistryEntry) -> str:
    state = hass.states.get(entry.entity_id)
    if state is not None and state.name:
        return state.name
    return entry.name or entry.original_name or entry.entity_id


def _actuator_kind(entry: er.RegistryEntry) -> str | None:
    """Which entities can serve as the valve of a room."""
    unique_id = entry.unique_id or ""
    if entry.domain == "switch" and entry.platform == "mqtt" and unique_id.endswith(
        "_heating_valve"
    ):
        return KIND_SWITCH  # Gigaset thermostat, gateway 1.0.73+
    if entry.domain == "climate" and entry.platform == "fritzbox":
        return KIND_CLIMATE  # FRITZ!DECT 301/302 and compatible thermostats
    return None


def _is_window(hass: HomeAssistant, entry: er.RegistryEntry) -> bool:
    if entry.domain != "binary_sensor" or entry.platform in IGNORED_SOURCE_PLATFORMS:
        return False
    if entry.platform == "fritzbox" and (entry.unique_id or "").endswith("_window_open"):
        return True  # the FRITZ!DECT thermostat's own open-window detection
    device_class = entry.device_class or entry.original_device_class
    if device_class is None:
        state = hass.states.get(entry.entity_id)
        device_class = state.attributes.get("device_class") if state else None
    return device_class in WINDOW_DEVICE_CLASSES


def _is_temperature(hass: HomeAssistant, entry: er.RegistryEntry) -> bool:
    if entry.domain != "sensor" or entry.platform in IGNORED_SOURCE_PLATFORMS:
        return False
    if entry.platform == "fritzbox" and (entry.unique_id or "").endswith(FRITZ_SETPOINT_SUFFIXES):
        return False  # target temperatures of a FRITZ!DECT thermostat, not readings
    device_class = entry.device_class or entry.original_device_class
    if device_class is None:
        state = hass.states.get(entry.entity_id)
        device_class = state.attributes.get("device_class") if state else None
    return device_class == "temperature"


@callback
def discover(hass: HomeAssistant, settings: "Settings") -> tuple[list[Room], list[Candidate]]:
    """Heating zones, and every area that could belong to one.

    An area with a valve forms its own zone unless it joined another one;
    an area with only sensors belongs to no zone until it joins one.
    """
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    areas = ar.async_get(hass)
    enabled = [entry for entry in entities.entities.values() if not entry.disabled_by]

    actuators: dict[str, list[Actuator]] = {}
    actuator_devices: set[str] = set()
    climates = {
        entry.device_id: entry.entity_id
        for entry in enabled
        if entry.domain == "climate" and entry.device_id
    }
    def by_suffix(domain: str, suffix: str, platform: str = "mqtt") -> dict[str, str]:
        return {
            entry.device_id: entry.entity_id
            for entry in enabled
            if entry.domain == domain
            and entry.platform == platform
            and entry.device_id
            and (entry.unique_id or "").endswith(suffix)
        }

    room_temperatures = by_suffix("number", "_room_temperature")
    own_sensors = by_suffix("button", "_own_sensor")
    fritz_schedules = by_suffix("sensor", "_scheduled_preset", "fritzbox")
    fritz_comfort = by_suffix("sensor", "_comfort_temperature", "fritzbox")
    fritz_eco = by_suffix("sensor", "_eco_temperature", "fritzbox")
    for entry in enabled:
        kind = _actuator_kind(entry)
        area_id = _area_of(entry, devices) if kind else None
        if kind is None or area_id is None:
            continue
        setpoint = entry.entity_id if kind == KIND_CLIMATE else climates.get(entry.device_id)
        actuators.setdefault(area_id, []).append(
            Actuator(
                entry.entity_id,
                _display_name(hass, entry),
                kind,
                setpoint,
                room_temperatures.get(entry.device_id),
                own_sensors.get(entry.device_id),
                fritz_schedules.get(entry.device_id),
                fritz_comfort.get(entry.device_id),
                fritz_eco.get(entry.device_id),
            )
        )
        if entry.device_id:
            actuator_devices.add(entry.device_id)

    sources: dict[str, list[Source]] = {}
    for entry in enabled:
        if not _is_temperature(hass, entry):
            continue
        area_id = _area_of(entry, devices)
        if area_id is None:
            continue
        sources.setdefault(area_id, []).append(
            Source(
                entry.entity_id,
                _display_name(hass, entry),
                entry.device_id not in actuator_devices,
            )
        )

    windows: dict[str, list[Window]] = {}
    for entry in enabled:
        if not _is_window(hass, entry):
            continue
        area_id = _area_of(entry, devices)
        if area_id is not None:
            windows.setdefault(area_id, []).append(
                Window(entry.entity_id, _display_name(hass, entry))
            )

    def area_name(area_id: str) -> str:
        area = areas.async_get_area(area_id)
        return area.name if area else area_id

    candidates = sorted(
        (
            Candidate(area_id, area_name(area_id), area_id in actuators)
            for area_id in set(actuators) | set(sources)
            if areas.async_get_area(area_id) is not None
        ),
        key=lambda item: item.name,
    )

    chosen: dict[str, str | None] = {}
    for candidate in candidates:
        choice = settings.zone_choice(candidate.area_id)
        if choice is None or choice == candidate.area_id:
            # Default, or explicitly its own zone: only possible with a valve.
            chosen[candidate.area_id] = candidate.area_id if candidate.has_valve else None
        elif choice == "":
            chosen[candidate.area_id] = None
        else:
            chosen[candidate.area_id] = choice

    def zone_of(area_id: str) -> str | None:
        leader = chosen.get(area_id)
        if leader is None or leader == area_id:
            return leader
        # Joining is only possible into an area that leads its own zone;
        # otherwise (leader gone, or itself joined elsewhere) fall back.
        if chosen.get(leader) == leader:
            return leader
        return area_id if area_id in actuators else None

    members: dict[str, list[str]] = {}
    for candidate in candidates:
        zone = zone_of(candidate.area_id)
        if zone is not None:
            members.setdefault(zone, []).append(candidate.area_id)

    rooms = []
    for leader, member_ids in members.items():
        ordered = [leader] + sorted(
            (item for item in member_ids if item != leader), key=area_name
        )
        names = tuple(area_name(item) for item in ordered)
        zone_sources = [source for item in ordered for source in sources.get(item, [])]
        zone_actuators = [actuator for item in ordered for actuator in actuators.get(item, [])]
        zone_windows = [window for item in ordered for window in windows.get(item, [])]
        rooms.append(
            Room(
                leader,
                " + ".join(names),
                tuple(sorted(zone_sources, key=lambda item: item.name)),
                tuple(sorted(zone_actuators, key=lambda item: item.name)),
                names,
                tuple(sorted(zone_windows, key=lambda item: item.name)),
            )
        )
    return sorted(rooms, key=lambda room: room.name), candidates


def layout_signature(rooms: list[Room], candidates: list[Candidate]) -> tuple:
    """What, if it changes, needs the entities to be created anew."""
    return (
        tuple(
            (
                room.area_id,
                room.name,
                tuple(source.entity_id for source in room.sources),
                tuple(
                    (actuator.entity_id, actuator.room_temperature_entity, actuator.schedule_entity)
                    for actuator in room.actuators
                ),
                tuple(window.entity_id for window in room.windows),
            )
            for room in rooms
        ),
        tuple((item.area_id, item.name, item.has_valve) for item in candidates),
    )


def unique_ids(rooms: list[Room], candidates: list[Candidate]) -> set[str]:
    """Unique ids of every entity the platforms create."""
    ids: set[str] = {f"zone_{item.area_id}" for item in candidates}
    for room in rooms:
        base = room.area_id
        ids |= {
            f"{base}_climate",
            f"{base}_temperature",
            f"{base}_method",
            f"{base}_auto_window",
        }
        ids |= {f"{base}_preset_{preset}" for preset in PRESET_DEFAULTS}
        ids |= {f"{base}_window_{window.entity_id}" for window in room.windows}
        if has_fritz_schedule(room):
            ids.add(f"{base}_schedule")
        ids |= {f"{base}_source_{source.entity_id}" for source in room.sources}
        ids |= {f"{base}_actuator_{actuator.entity_id}" for actuator in room.actuators}
    return ids


def has_fritz_schedule(room: Room) -> bool:
    """Whether the zone has a FRITZ!DECT thermostat with a FRITZ!Box schedule."""
    return any(actuator.schedule_entity for actuator in room.actuators)


def signal_settings(area_id: str) -> str:
    """Dispatcher signal sent when a room's settings change."""
    return f"{DOMAIN}_settings_{area_id}"


class Settings:
    """Choices made on the dashboard, kept across restarts."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.settings")
        self.data: dict[str, Any] = {}

    async def async_load(self) -> None:
        self.data = await self._store.async_load() or {}

    def _room(self, area_id: str) -> dict[str, Any]:
        return self.data.setdefault(area_id, {})

    def _save(self) -> None:
        self._store.async_delay_save(lambda: self.data, 1)

    def method(self, area_id: str) -> str:
        return self._room(area_id).get("method", METHOD_MEAN)

    def set_method(self, area_id: str, method: str) -> None:
        self._room(area_id)["method"] = method
        self._save()

    def zone_choice(self, area_id: str) -> str | None:
        """None: default; "": no zone; an area id: own zone or the zone joined."""
        return self.data.get(area_id, {}).get("zone")

    def set_zone_choice(self, area_id: str, choice: str) -> None:
        self._room(area_id)["zone"] = choice
        self._save()

    def preset_temperature(self, area_id: str, preset: str) -> float:
        value = self._room(area_id).get("presets", {}).get(preset)
        return float(value) if value is not None else PRESET_DEFAULTS[preset]

    def set_preset_temperature(self, area_id: str, preset: str, value: float) -> None:
        self._room(area_id).setdefault("presets", {})[preset] = value
        self._save()

    def schedule(self, area_id: str, default: str) -> str:
        return self._room(area_id).get("schedule", default)

    def set_schedule(self, area_id: str, schedule: str) -> None:
        self._room(area_id)["schedule"] = schedule
        self._save()

    def adopted(self, area_id: str) -> bool:
        """Whether the zone's first start with its own thermostat is done."""
        return bool(self._room(area_id).get("adopted"))

    def set_adopted(self, area_id: str) -> None:
        self._room(area_id)["adopted"] = True
        self._save()

    def auto_window(self, area_id: str) -> bool:
        return bool(self._room(area_id).get("auto_window", True))

    def set_auto_window(self, area_id: str, value: bool) -> None:
        self._room(area_id)["auto_window"] = value
        self._save()

    def enabled(self, area_id: str, group: str, entity_id: str, default: bool) -> bool:
        return bool(self._room(area_id).get(group, {}).get(entity_id, default))

    def set_enabled(self, area_id: str, group: str, entity_id: str, value: bool) -> None:
        self._room(area_id).setdefault(group, {})[entity_id] = value
        self._save()


@dataclass
class RuntimeData:
    settings: Settings
    rooms: list[Room]
    candidates: list[Candidate]


async def _call(
    hass: HomeAssistant, domain: str, service: str, data: dict[str, Any], blocking: bool = False
) -> None:
    """A service call to a valve that may fail (not there yet, unavailable).

    One valve failing must not keep the others of the zone from their command.
    """
    try:
        await hass.services.async_call(domain, service, data, blocking=blocking)
    except HomeAssistantError as err:
        _LOGGER.warning("%s.%s %s failed: %s", domain, service, data.get("entity_id"), err)


@callback
def actuator_is_open(hass: HomeAssistant, actuator: Actuator) -> bool | None:
    """Whether a valve is open now.

    None while unknown, and while its thermostat holds a target of its own
    (neither fully open nor closed): then it is in neither state and needs
    a command either way.
    """
    if actuator.setpoint_entity:
        state = hass.states.get(actuator.setpoint_entity)
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        if state.state == "off":
            return False
        try:
            target = float(state.attributes.get("temperature"))
            lowest = float(state.attributes.get("min_temp", 5))
            highest = float(state.attributes.get("max_temp", 28))
        except (TypeError, ValueError):
            return None
        if target >= highest - 0.5:
            return True
        if target <= lowest + 0.5:
            return False
        return None
    state = hass.states.get(actuator.entity_id)
    if state is None or state.state in ("unknown", "unavailable"):
        return None
    return state.state == "on"


@callback
def actuator_target(hass: HomeAssistant, actuator: Actuator) -> float | None:
    """The target the valve's thermostat holds now; None if off or unknown."""
    state = hass.states.get(actuator.setpoint_entity) if actuator.setpoint_entity else None
    if state is None or state.state in ("unknown", "unavailable", "off"):
        return None
    try:
        return float(state.attributes.get("temperature"))
    except (TypeError, ValueError):
        return None


async def async_set_actuator_target(
    hass: HomeAssistant, actuator: Actuator, target: float | None
) -> None:
    """Let the valve's thermostat regulate to target; None closes it."""
    if target is None:
        await async_command_actuator(hass, actuator, False)
        return
    if not actuator.setpoint_entity:
        await async_command_actuator(hass, actuator, True)
        return
    data: dict[str, Any] = {"entity_id": actuator.setpoint_entity, "temperature": target}
    if actuator.kind == KIND_CLIMATE:
        data["hvac_mode"] = "heat"
    await _call(hass, "climate", "set_temperature", data, blocking=False)


async def async_send_room_temperature(
    hass: HomeAssistant, actuator: Actuator, temperature: float | None
) -> None:
    """Have a thermostat regulate on the room temperature; None: on its own sensor."""
    if temperature is None:
        if actuator.own_sensor_entity:
            await _call(
                hass,
                "button", "press", {"entity_id": actuator.own_sensor_entity}, blocking=False
            )
        return
    if actuator.room_temperature_entity:
        await _call(
            hass,
            "number",
            "set_value",
            {"entity_id": actuator.room_temperature_entity, "value": round(temperature, 1)},
            blocking=False,
        )


async def async_command_actuator(hass: HomeAssistant, actuator: Actuator, open_: bool) -> None:
    """Open or close one valve."""
    if actuator.kind == KIND_SWITCH and actuator.setpoint_entity:
        # A Gigaset thermostat has no "off": it gets its lowest target (5 °C)
        # to close and its highest (30 °C) to open, straight on its climate.
        state = hass.states.get(actuator.setpoint_entity)
        attrs = state.attributes if state else {}
        target = attrs.get("max_temp", 30) if open_ else attrs.get("min_temp", 5)
        await _call(
            hass,
            "climate",
            "set_temperature",
            {"entity_id": actuator.setpoint_entity, "temperature": target},
            blocking=False,
        )
        return
    if actuator.kind == KIND_SWITCH:
        await _call(
            hass,
            "switch",
            "turn_on" if open_ else "turn_off",
            {"entity_id": actuator.entity_id},
            blocking=False,
        )
        return
    if open_:
        state = hass.states.get(actuator.entity_id)
        highest = state.attributes.get("max_temp", 28) if state else 28
        await _call(
            hass,
            "climate",
            "set_temperature",
            {"entity_id": actuator.entity_id, "temperature": highest, "hvac_mode": "heat"},
            blocking=False,
        )
    else:
        await _call(
            hass,
            "climate",
            "set_hvac_mode",
            {"entity_id": actuator.entity_id, "hvac_mode": "off"},
            blocking=False,
        )


class RoomEntity(Entity):
    """Common base: one device per room, a role attribute for dashboards."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _role = ""

    def __init__(self, room: Room, settings: Settings, suffix: str) -> None:
        self.room = room
        self.settings = settings
        self._attr_unique_id = f"{room.area_id}_{suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, room.area_id)},
            name=f"Heizzone {room.name}",
            manufacturer="Raumheizung",
            model="Heizzone",
            suggested_area=room.members[0] if room.members else room.name,
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "role": self._role,
            "area_id": self.room.area_id,
            "zone": self.room.name,
            "members": list(self.room.members),
        }

    def temperature_entity_id(self) -> str | None:
        return er.async_get(self.hass).async_get_entity_id(
            "sensor", DOMAIN, f"{self.room.area_id}_temperature"
        )

    def follow_settings(self) -> None:
        """Rewrite the state whenever the room's settings change."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal_settings(self.room.area_id), self._settings_changed
            )
        )

    @callback
    def _settings_changed(self, group: str = "") -> None:
        self.async_write_ha_state()


__all__ = [
    "Actuator",
    "Candidate",
    "Room",
    "RoomEntity",
    "RuntimeData",
    "Settings",
    "Source",
    "Window",
    "actuator_is_open",
    "actuator_target",
    "async_command_actuator",
    "async_send_room_temperature",
    "async_set_actuator_target",
    "discover",
    "has_fritz_schedule",
    "layout_signature",
    "signal_settings",
    "unique_ids",
]
