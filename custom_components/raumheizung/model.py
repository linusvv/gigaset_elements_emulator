"""Rooms, their sensors and valves, the stored settings and the VTherm link."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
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
    REGULATOR_MISSING,
    VTHERM_DOMAIN,
)
from .fusion import METHOD_MEAN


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


@dataclass(frozen=True)
class Room:
    area_id: str
    name: str
    sources: tuple[Source, ...]
    actuators: tuple[Actuator, ...]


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


def _is_temperature(hass: HomeAssistant, entry: er.RegistryEntry) -> bool:
    if entry.domain != "sensor" or entry.platform in IGNORED_SOURCE_PLATFORMS:
        return False
    device_class = entry.device_class or entry.original_device_class
    if device_class is None:
        state = hass.states.get(entry.entity_id)
        device_class = state.attributes.get("device_class") if state else None
    return device_class == "temperature"


@callback
def discover_rooms(hass: HomeAssistant) -> list[Room]:
    """Every area with at least one valve, with its valves and room sensors."""
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    areas = ar.async_get(hass)
    enabled = [entry for entry in entities.entities.values() if not entry.disabled_by]

    actuators: dict[str, list[Actuator]] = {}
    actuator_devices: set[str] = set()
    for entry in enabled:
        kind = _actuator_kind(entry)
        area_id = _area_of(entry, devices) if kind else None
        if kind is None or area_id is None:
            continue
        actuators.setdefault(area_id, []).append(
            Actuator(entry.entity_id, _display_name(hass, entry), kind)
        )
        if entry.device_id:
            actuator_devices.add(entry.device_id)

    sources: dict[str, list[Source]] = {}
    for entry in enabled:
        if not _is_temperature(hass, entry):
            continue
        area_id = _area_of(entry, devices)
        if area_id not in actuators:
            continue
        sources.setdefault(area_id, []).append(
            Source(
                entry.entity_id,
                _display_name(hass, entry),
                entry.device_id not in actuator_devices,
            )
        )

    rooms = []
    for area_id, room_actuators in actuators.items():
        area = areas.async_get_area(area_id)
        rooms.append(
            Room(
                area_id,
                area.name if area else area_id,
                tuple(sorted(sources.get(area_id, []), key=lambda item: item.name)),
                tuple(sorted(room_actuators, key=lambda item: item.name)),
            )
        )
    return sorted(rooms, key=lambda room: room.name)


def layout_signature(rooms: list[Room]) -> tuple:
    """What, if it changes, needs the entities to be created anew."""
    return tuple(
        (
            room.area_id,
            room.name,
            tuple(source.entity_id for source in room.sources),
            tuple(actuator.entity_id for actuator in room.actuators),
        )
        for room in rooms
    )


def unique_ids(rooms: list[Room]) -> set[str]:
    """Unique ids of every entity the platforms create for these rooms."""
    ids: set[str] = set()
    for room in rooms:
        base = room.area_id
        ids |= {
            f"{base}_temperature",
            f"{base}_valves",
            f"{base}_method",
            f"{base}_regulator",
            f"{base}_coef_int",
            f"{base}_auto_tpi",
        }
        ids |= {f"{base}_source_{source.entity_id}" for source in room.sources}
        ids |= {f"{base}_actuator_{actuator.entity_id}" for actuator in room.actuators}
    return ids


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

    def enabled(self, area_id: str, group: str, entity_id: str, default: bool) -> bool:
        return bool(self._room(area_id).get(group, {}).get(entity_id, default))

    def set_enabled(self, area_id: str, group: str, entity_id: str, value: bool) -> None:
        self._room(area_id).setdefault(group, {})[entity_id] = value
        self._save()


@dataclass
class RuntimeData:
    settings: Settings
    rooms: list[Room]


@callback
def actuator_is_open(hass: HomeAssistant, actuator: Actuator) -> bool | None:
    """Whether a valve is open now; None while its state is unknown."""
    state = hass.states.get(actuator.entity_id)
    if state is None or state.state in ("unknown", "unavailable"):
        return None
    if actuator.kind == KIND_SWITCH:
        return state.state == "on"
    if state.state == "off":
        return False
    target = state.attributes.get("temperature")
    highest = state.attributes.get("max_temp", 28)
    try:
        return float(target) >= float(highest) - 0.5
    except (TypeError, ValueError):
        return None


async def async_command_actuator(hass: HomeAssistant, actuator: Actuator, open_: bool) -> None:
    """Open or close one valve."""
    if actuator.kind == KIND_SWITCH:
        await hass.services.async_call(
            "switch",
            "turn_on" if open_ else "turn_off",
            {"entity_id": actuator.entity_id},
            blocking=False,
        )
        return
    if open_:
        state = hass.states.get(actuator.entity_id)
        highest = state.attributes.get("max_temp", 28) if state else 28
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": actuator.entity_id, "temperature": highest, "hvac_mode": "heat"},
            blocking=False,
        )
    else:
        await hass.services.async_call(
            "climate",
            "set_hvac_mode",
            {"entity_id": actuator.entity_id, "hvac_mode": "off"},
            blocking=False,
        )


@callback
def find_regulator(hass: HomeAssistant, valves_entity_id: str | None) -> str | None:
    """The Versatile Thermostat that drives this room's valves switch."""
    if not valves_entity_id:
        return None
    for state in hass.states.async_all("climate"):
        over_switch = state.attributes.get("vtherm_over_switch")
        if isinstance(over_switch, dict) and valves_entity_id in (
            over_switch.get("underlying_entities") or []
        ):
            return state.entity_id
    return None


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
            name=f"Raumheizung {room.name}",
            manufacturer="Raumheizung",
            model="Raum",
            suggested_area=room.name,
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"role": self._role, "area_id": self.room.area_id}

    def valves_entity_id(self) -> str | None:
        return er.async_get(self.hass).async_get_entity_id(
            "switch", DOMAIN, f"{self.room.area_id}_valves"
        )

    def regulator(self) -> str | None:
        return find_regulator(self.hass, self.valves_entity_id())

    def regulator_attributes(self) -> dict[str, Any]:
        regulator = self.regulator()
        state = self.hass.states.get(regulator) if regulator else None
        return dict(state.attributes) if state else {}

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

    def follow_climates(self) -> None:
        """Rewrite the state whenever a climate changes (the linked VTherm)."""

        @callback
        def _is_climate(event_data: Any) -> bool:
            return str(event_data.get("entity_id", "")).startswith("climate.")

        @callback
        def _changed(_event: Event) -> None:
            self.async_write_ha_state()

        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_STATE_CHANGED, _changed, event_filter=_is_climate)
        )


__all__ = [
    "Actuator",
    "REGULATOR_MISSING",
    "Room",
    "RoomEntity",
    "RuntimeData",
    "Settings",
    "Source",
    "VTHERM_DOMAIN",
    "actuator_is_open",
    "async_command_actuator",
    "discover_rooms",
    "find_regulator",
    "layout_signature",
    "signal_settings",
    "unique_ids",
]
