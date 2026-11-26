"""Valves switch of each room, the per-sensor/per-valve choices and Auto-TPI."""

from __future__ import annotations

import time
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.restore_state import RestoreEntity

from .const import RECHECK_SECONDS, STARTUP_CHECK_DELAY, ROLE_ACTUATOR, ROLE_AUTO_TPI, ROLE_SOURCE, ROLE_VALVES, VTHERM_DOMAIN
from .model import (
    Actuator,
    Room,
    RoomEntity,
    Settings,
    Source,
    actuator_is_open,
    async_command_actuator,
    signal_settings,
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    data = entry.runtime_data
    entities: list = []
    for room in data.rooms:
        entities.append(Valves(room, data.settings))
        entities.append(AutoTpi(room, data.settings))
        entities.extend(SourceChoice(room, data.settings, source) for source in room.sources)
        entities.extend(ActuatorChoice(room, data.settings, actuator) for actuator in room.actuators)
    async_add_entities(entities)


class Valves(RoomEntity, SwitchEntity, RestoreEntity):
    """Opens or closes every valve of the room chosen for it.

    This is the heater of the room's Versatile Thermostat ("Thermostat an
    einem Schalter").  Its state is what was last commanded; the valves
    themselves may take a minute to follow (sleeping radio thermostats).
    """

    _role = ROLE_VALVES
    _attr_translation_key = "valves"
    _attr_icon = "mdi:valve"

    def __init__(self, room: Room, settings: Settings) -> None:
        super().__init__(room, settings, "valves")
        self._attr_is_on = False
        # monotonic time of the last command per valve
        self._commanded: dict[str, float] = {}

    async def async_added_to_hass(self) -> None:
        last = await self.async_get_last_state()
        if last is not None:
            self._attr_is_on = last.state == "on"
        self.follow_settings()
        watched = {
            item.setpoint_entity or item.entity_id for item in self.room.actuators
        }
        if watched:
            self.async_on_remove(
                async_track_state_change_event(self.hass, sorted(watched), self._valve_changed)
            )

        # A thermostat already away from where the zone wants it reports no
        # change, so check once after start-up, when the MQTT states are in.
        @callback
        def _started(_hass) -> None:
            self.async_on_remove(
                async_call_later(self.hass, STARTUP_CHECK_DELAY, self._valve_changed)
            )

        self.async_on_remove(async_at_started(self.hass, _started))

    @callback
    def _valve_changed(self, _event) -> None:
        # A valve that is not where the zone wants it (set by hand on the
        # device, or a command lost on the radio) is put back, at most every
        # RECHECK_SECONDS so a thermostat that refuses is not flooded.
        self.hass.async_create_task(self._apply(RECHECK_SECONDS))

    @callback
    def _settings_changed(self, group: str = "") -> None:
        # A valve switched on or off for the room follows the room at once.
        if group == "actuators":
            self.hass.async_create_task(self._apply())
        self.async_write_ha_state()

    def _enabled(self, actuator: Actuator) -> bool:
        return self.settings.enabled(self.room.area_id, "actuators", actuator.entity_id, True)

    async def _apply(self, min_interval: float = 0) -> None:
        # Only valves not already where they should be get a command:
        # Versatile Thermostat repeats turn_on/turn_off, and every command
        # wakes a battery thermostat and moves its motor.
        now = time.monotonic()
        for actuator in self.room.actuators:
            open_ = self._attr_is_on and self._enabled(actuator)
            if actuator_is_open(self.hass, actuator) == open_:
                continue
            last = self._commanded.get(actuator.entity_id)
            if min_interval and last is not None and now - last < min_interval:
                continue
            self._commanded[actuator.entity_id] = now
            await async_command_actuator(self.hass, actuator, open_)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._attr_is_on = True
        self.async_write_ha_state()
        await self._apply()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._attr_is_on = False
        self.async_write_ha_state()
        await self._apply()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            **super().extra_state_attributes,
            "actuators": [
                {
                    "entity_id": item.entity_id,
                    "name": item.name,
                    "used": self._enabled(item),
                    "open": actuator_is_open(self.hass, item),
                }
                for item in self.room.actuators
            ],
        }


class _Choice(RoomEntity, SwitchEntity):
    """Whether one sensor or valve takes part in the room."""

    _attr_entity_category = EntityCategory.CONFIG
    _group = ""
    _group_key = ""

    def __init__(self, room: Room, settings: Settings, item: Source | Actuator, default: bool) -> None:
        super().__init__(room, settings, f"{self._group_key}_{item.entity_id}")
        self.item = item
        self._default = default
        self._attr_name = item.name

    async def async_added_to_hass(self) -> None:
        self.follow_settings()

    @property
    def is_on(self) -> bool:
        return self.settings.enabled(self.room.area_id, self._group, self.item.entity_id, self._default)

    async def _set(self, value: bool) -> None:
        self.settings.set_enabled(self.room.area_id, self._group, self.item.entity_id, value)
        async_dispatcher_send(self.hass, signal_settings(self.room.area_id), self._group)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {**super().extra_state_attributes, "target": self.item.entity_id}


class SourceChoice(_Choice):
    _role = ROLE_SOURCE
    _group = "sources"
    _group_key = "source"
    _attr_icon = "mdi:thermometer"

    def __init__(self, room: Room, settings: Settings, source: Source) -> None:
        super().__init__(room, settings, source, source.default_on)


class ActuatorChoice(_Choice):
    _role = ROLE_ACTUATOR
    _group = "actuators"
    _group_key = "actuator"
    _attr_icon = "mdi:radiator"

    def __init__(self, room: Room, settings: Settings, actuator: Actuator) -> None:
        super().__init__(room, settings, actuator, True)


class AutoTpi(RoomEntity, SwitchEntity):
    """Auto-TPI learning of the room's Versatile Thermostat."""

    _role = ROLE_AUTO_TPI
    _attr_translation_key = "auto_tpi"
    _attr_icon = "mdi:brain"

    def __init__(self, room: Room, settings: Settings) -> None:
        super().__init__(room, settings, "auto_tpi")

    async def async_added_to_hass(self) -> None:
        self.follow_climates()

    @property
    def available(self) -> bool:
        return self.regulator() is not None

    @property
    def is_on(self) -> bool:
        specific = self.regulator_attributes().get("specific_states") or {}
        return specific.get("auto_tpi_state") == "on"

    async def _set(self, value: bool) -> None:
        regulator = self.regulator()
        if regulator is None:
            return
        await self.hass.services.async_call(
            VTHERM_DOMAIN,
            "set_auto_tpi_mode",
            {
                "entity_id": regulator,
                "auto_tpi_mode": value,
                # Switching it on again keeps what was learnt so far.
                "reinitialise": False,
                "allow_kint_boost_on_stagnation": False,
                "allow_kext_compensation_on_overshoot": False,
            },
            blocking=True,
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
