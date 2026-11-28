"""Valves switch of each room, the per-sensor/per-valve choices and Auto-TPI."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_STATE_CHANGED, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.restore_state import RestoreEntity

from .const import (
    CONTROL_MODULATING,
    DOMAIN,
    RECHECK_SECONDS,
    ROLE_ACTUATOR,
    ROLE_AUTO_TPI,
    ROLE_SOURCE,
    ROLE_VALVES,
    ROOM_TEMPERATURE_MIN_INTERVAL,
    ROOM_TEMPERATURE_REFRESH,
    ROOM_TEMPERATURE_STEP,
    STARTUP_CHECK_DELAY,
    VTHERM_DOMAIN,
)
from .model import (
    Actuator,
    Room,
    RoomEntity,
    Settings,
    Source,
    actuator_is_open,
    actuator_target,
    async_command_actuator,
    async_send_room_temperature,
    async_set_actuator_target,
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
        # modulating: last room temperature sent per valve, and when
        self._sent: dict[str, tuple[float, float]] = {}
        # modulating: last target commanded per valve (None: closed)
        self._targets: dict[str, float | None] = {}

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

        # Modulating: follow the regulator's target and the room temperature.
        @callback
        def _is_relevant(event_data: Any) -> bool:
            entity_id = str(event_data.get("entity_id", ""))
            if entity_id == self._temperature_entity():
                return True
            return entity_id.startswith("climate.") and entity_id == self.regulator()

        @callback
        def _relevant_changed(event) -> None:
            if not self._modulating():
                return
            if event.data.get("entity_id") == self._temperature_entity():
                self.hass.async_create_task(self._send_room_temperature())
            else:
                self.hass.async_create_task(self._apply())

        self.async_on_remove(
            self.hass.bus.async_listen(
                EVENT_STATE_CHANGED, _relevant_changed, event_filter=_is_relevant
            )
        )

        @callback
        def _refresh(_now) -> None:
            if self._modulating():
                self.hass.async_create_task(self._send_room_temperature())

        self.async_on_remove(
            async_track_time_interval(
                self.hass, _refresh, timedelta(seconds=ROOM_TEMPERATURE_MIN_INTERVAL)
            )
        )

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
        elif group == "control":
            self.hass.async_create_task(self._control_changed())
        self.async_write_ha_state()

    def _enabled(self, actuator: Actuator) -> bool:
        return self.settings.enabled(self.room.area_id, "actuators", actuator.entity_id, True)

    def _temperature_entity(self) -> str | None:
        return er.async_get(self.hass).async_get_entity_id(
            "sensor", DOMAIN, f"{self.room.area_id}_temperature"
        )

    def _modulating(self) -> bool:
        return (
            self.settings.control(self.room.area_id) == CONTROL_MODULATING
            and self.regulator() is not None
        )

    def _zone_target(self) -> float | None:
        """The regulator's target while it heats; None while it is off."""
        state = self.hass.states.get(self.regulator() or "")
        if state is None or state.state != "heat":
            return None
        try:
            return float(state.attributes.get("temperature"))
        except (TypeError, ValueError):
            return None

    def _room_temperature(self) -> float | None:
        state = self.hass.states.get(self._temperature_entity() or "")
        try:
            return float(state.state) if state else None
        except ValueError:
            return None

    async def _control_changed(self) -> None:
        if not self._modulating():
            # Back to switching: each thermostat regulates on its own sensor
            # again (it only ever sees 5 or 30 °C then).
            for actuator in self.room.actuators:
                if actuator.entity_id in self._sent:
                    await async_send_room_temperature(self.hass, actuator, None)
            self._sent.clear()
        else:
            await self._send_room_temperature()
        self._commanded.clear()
        self._targets.clear()
        await self._apply()

    async def _send_room_temperature(self) -> None:
        temperature = self._room_temperature()
        if temperature is None:
            return
        now = time.monotonic()
        heating = self._zone_target() is not None
        for actuator in self.room.actuators:
            if not actuator.room_temperature_entity:
                continue
            if not (heating and self._enabled(actuator)):
                continue  # closed at 5 °C: the room temperature changes nothing
            last = self._sent.get(actuator.entity_id)
            if last is not None:
                value, when = last
                age = now - when
                if age < ROOM_TEMPERATURE_REFRESH and (
                    age < ROOM_TEMPERATURE_MIN_INTERVAL
                    or abs(value - temperature) < ROOM_TEMPERATURE_STEP
                ):
                    continue
            self._sent[actuator.entity_id] = (temperature, now)
            await async_send_room_temperature(self.hass, actuator, temperature)

    async def _apply(self, min_interval: float = 0) -> None:
        # Only valves not already where they should be get a command:
        # Versatile Thermostat repeats turn_on/turn_off, and every command
        # wakes a battery thermostat and moves its motor.
        if self._modulating():
            await self._apply_targets(min_interval)
            return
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

    async def _apply_targets(self, min_interval: float) -> None:
        """Modulating: every thermostat holds the zone's target itself.

        The regulator's on/off cycles are ignored; a valve left out of the
        zone, or the whole zone while the regulator is off, is closed.
        """
        zone_target = self._zone_target()
        if zone_target is not None:
            await self._send_room_temperature()
        now = time.monotonic()
        for actuator in self.room.actuators:
            target = zone_target if self._enabled(actuator) else None
            if target is None:
                if actuator_is_open(self.hass, actuator) is False:
                    continue
            else:
                current = actuator_target(self.hass, actuator)
                if current is not None and abs(current - target) < 0.05:
                    continue
            # A sleeping thermostat confirms a new target only after a while;
            # the same target is not sent again before RECHECK_SECONDS.
            last = self._commanded.get(actuator.entity_id)
            same = self._targets.get(actuator.entity_id, "") == target
            if last is not None and (same or min_interval) and now - last < max(
                min_interval, RECHECK_SECONDS if same else 0
            ):
                continue
            self._commanded[actuator.entity_id] = now
            self._targets[actuator.entity_id] = target
            await async_set_actuator_target(self.hass, actuator, target)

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
            "control": self.settings.control(self.room.area_id),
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
