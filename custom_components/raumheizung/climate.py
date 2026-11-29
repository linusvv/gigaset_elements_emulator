"""The thermostat of each heating zone.

It holds the zone's target, presets and on/off, and drives every valve of
the zone: each thermostat gets the target and the zone's room temperature
and moves its valve in small steps by itself.  A zone with FRITZ!DECT
thermostats can follow their FRITZ!Box schedule: at every switching time it
takes over comfort or eco with the FRITZ!Box temperatures.  An open window (a contact of
the zone, or a sudden drop of the room temperature) closes the valves until
it is shut again.
"""

from __future__ import annotations

import time
from collections import deque
from datetime import timedelta
from typing import Any

from homeassistant.components.climate import (
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, EVENT_STATE_CHANGED, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.start import async_at_started

from .const import (
    AUTO_WINDOW_MAX_DURATION,
    AUTO_WINDOW_MIN_SPAN,
    AUTO_WINDOW_SLOPE,
    AUTO_WINDOW_SPAN,
    DEFAULT_TARGET,
    MAX_TEMP,
    MIN_TEMP,
    PRESET_DEFAULTS,
    RECHECK_SECONDS,
    ROLE_CLIMATE,
    SCHEDULE_FRITZ,
    SCHEDULE_OWN,
    ROOM_TEMPERATURE_MIN_INTERVAL,
    ROOM_TEMPERATURE_REFRESH,
    ROOM_TEMPERATURE_STEP,
    STARTUP_CHECK_DELAY,
    WINDOW_CLOSE_DELAY,
    WINDOW_OPEN_DELAY,
)
from .fusion import parse_temperature
from .model import (
    Actuator,
    Room,
    RoomEntity,
    Settings,
    actuator_is_open,
    actuator_target,
    async_send_room_temperature,
    async_set_actuator_target,
    has_fritz_schedule,
    signal_settings,
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    data = entry.runtime_data
    async_add_entities(ZoneThermostat(room, data.settings) for room in data.rooms)


def falling_rate(samples: list[tuple[float, float]]) -> float | None:
    """How fast the temperature falls, in °C per hour (positive: falling).

    None while the readings span too short a time to tell.
    """
    if len(samples) < 2:
        return None
    (start, first), (end, last) = samples[0], samples[-1]
    if end - start < AUTO_WINDOW_MIN_SPAN:
        return None
    return (first - last) / (end - start) * 3600


class ZoneThermostat(RoomEntity, ClimateEntity, RestoreEntity):
    """Target, presets and on/off of one heating zone; drives its valves."""

    _role = ROLE_CLIMATE
    _attr_name = None  # the zone device's name: "Heizzone Wohnzimmer"
    _attr_translation_key = "zone"
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_preset_modes = [PRESET_NONE, *PRESET_DEFAULTS]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.1
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP

    def __init__(self, room: Room, settings: Settings) -> None:
        super().__init__(room, settings, "climate")
        # A new zone starts off: its valves stay closed until it is switched on.
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_target_temperature = DEFAULT_TARGET
        self._attr_preset_mode = PRESET_NONE
        # monotonic time of the last command per valve
        self._commanded: dict[str, float] = {}
        # last room temperature sent per valve, and when
        self._sent: dict[str, tuple[float, float]] = {}
        # last target commanded per valve (None: closed)
        self._targets: dict[str, float | None] = {}
        # window detection
        self._window_sensor_open = False
        self._window_timer = None
        self._auto_window_since: float | None = None
        self._auto_window_timer = None
        self._readings: deque[tuple[float, float]] = deque()
        # Restored at the untouched default of 0.4.0 (off, 20 °C, no preset)
        self._untouched = False

    # ----------------------------------------------------------- set-up

    async def async_added_to_hass(self) -> None:
        last = await self.async_get_last_state()
        self._untouched = last is not None and (
            last.state == HVACMode.OFF
            and parse_temperature(last.attributes.get(ATTR_TEMPERATURE)) == DEFAULT_TARGET
            and last.attributes.get("preset_mode") in (None, PRESET_NONE)
        )
        if last is not None:
            if last.state in (HVACMode.HEAT, HVACMode.OFF):
                self._attr_hvac_mode = HVACMode(last.state)
            target = parse_temperature(last.attributes.get(ATTR_TEMPERATURE))
            if target is not None:
                self._attr_target_temperature = target
            if last.attributes.get("preset_mode") in self._attr_preset_modes:
                self._attr_preset_mode = last.attributes["preset_mode"]
        self.follow_settings()

        watched = {item.setpoint_entity or item.entity_id for item in self.room.actuators}
        if watched:
            self.async_on_remove(
                async_track_state_change_event(self.hass, sorted(watched), self._valve_changed)
            )
        if self.room.windows:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    [window.entity_id for window in self.room.windows],
                    self._windows_changed,
                )
            )

        schedules = sorted(
            {item.schedule_entity for item in self.room.actuators if item.schedule_entity}
        )
        if schedules:

            @callback
            def _fritz_changed(event) -> None:
                old = event.data.get("old_state")
                new = event.data.get("new_state")
                # A switching time of the FRITZ!Box: the preset changed.
                if old is not None and new is not None and old.state != new.state:
                    self._follow_fritz(switch_on=True)

            self.async_on_remove(
                async_track_state_change_event(self.hass, schedules, _fritz_changed)
            )

        # The fused room temperature is our own sensor; its entity id is only
        # known once it is registered, so listen by filter.
        @callback
        def _is_room_temperature(event_data: Any) -> bool:
            return event_data.get("entity_id") == self.temperature_entity_id()

        self.async_on_remove(
            self.hass.bus.async_listen(
                EVENT_STATE_CHANGED, self._room_temperature_changed,
                event_filter=_is_room_temperature,
            )
        )

        @callback
        def _refresh(_now) -> None:
            self.hass.async_create_task(self._send_room_temperature())

        self.async_on_remove(
            async_track_time_interval(
                self.hass, _refresh, timedelta(seconds=ROOM_TEMPERATURE_MIN_INTERVAL)
            )
        )

        # A thermostat already away from where the zone wants it reports no
        # change, so check once after start-up, when the MQTT states are in.
        @callback
        def _started(_hass) -> None:
            self._window_sensor_open = self._any_window_open()
            self._first_start()
            if self._follows_fritz() and self._attr_hvac_mode == HVACMode.HEAT:
                self._follow_fritz(switch_on=False)
            self.async_write_ha_state()
            self.async_on_remove(
                async_call_later(self.hass, STARTUP_CHECK_DELAY, self._valve_changed)
            )

        self.async_on_remove(async_at_started(self.hass, _started))

        @callback
        def _cancel_timer() -> None:
            if self._window_timer is not None:
                self._window_timer()
            if self._auto_window_timer is not None:
                self._auto_window_timer()

        self.async_on_remove(_cancel_timer)

    # ------------------------------------------------------------ state

    @property
    def current_temperature(self) -> float | None:
        state = self.hass.states.get(self.temperature_entity_id() or "")
        return parse_temperature(state.state) if state else None

    @property
    def hvac_action(self) -> HVACAction:
        if self._attr_hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        current = self.current_temperature
        if self.window_open or current is None:
            return HVACAction.IDLE
        target = self._attr_target_temperature or 0
        return HVACAction.HEATING if current < target else HVACAction.IDLE

    @property
    def window_open(self) -> bool:
        return self._window_sensor_open or self._auto_window_since is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            **super().extra_state_attributes,
            "schedule": self._schedule(),
            "window_open": self.window_open,
            "window_reason": (
                "sensor" if self._window_sensor_open
                else "auto" if self._auto_window_since is not None
                else None
            ),
            "windows": [
                {
                    "entity_id": item.entity_id,
                    "name": item.name,
                    "used": self._window_enabled(item.entity_id),
                    "open": self._is_on(item.entity_id),
                }
                for item in self.room.windows
            ],
            **{
                f"{preset}_temp": self.settings.preset_temperature(self.room.area_id, preset)
                for preset in PRESET_DEFAULTS
            },
            "actuators": [
                {
                    "entity_id": item.entity_id,
                    "name": item.name,
                    "used": self._enabled(item),
                    "open": actuator_is_open(self.hass, item),
                    "target": actuator_target(self.hass, item),
                }
                for item in self.room.actuators
            ],
        }

    # --------------------------------------------------------- commands

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (mode := kwargs.get("hvac_mode")) is not None:
            self._attr_hvac_mode = HVACMode(mode)
        if (target := kwargs.get(ATTR_TEMPERATURE)) is not None:
            self._attr_target_temperature = round(
                min(MAX_TEMP, max(MIN_TEMP, float(target))), 1
            )
            self._attr_preset_mode = PRESET_NONE
        await self._changed()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        self._attr_preset_mode = preset_mode
        if preset_mode != PRESET_NONE:
            self._attr_target_temperature = self.settings.preset_temperature(
                self.room.area_id, preset_mode
            )
            self._attr_hvac_mode = HVACMode.HEAT
        await self._changed()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        self._attr_hvac_mode = HVACMode(hvac_mode)
        await self._changed()

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def _changed(self) -> None:
        self.async_write_ha_state()
        await self._apply()

    # ----------------------------------------------------------- events

    @callback
    def _valve_changed(self, _event) -> None:
        # A valve that is not where the zone wants it (set by hand on the
        # device, or a command lost on the radio) is put back, at most every
        # RECHECK_SECONDS so a thermostat that refuses is not flooded.
        self.async_write_ha_state()
        self.hass.async_create_task(self._apply(RECHECK_SECONDS))

    @callback
    def _settings_changed(self, group: str = "") -> None:
        if group == "presets" and self._attr_preset_mode in PRESET_DEFAULTS:
            # The active preset's temperature changed: follow it.
            self._attr_target_temperature = self.settings.preset_temperature(
                self.room.area_id, self._attr_preset_mode
            )
            self.hass.async_create_task(self._apply())
        elif group == "actuators":
            self.hass.async_create_task(self._apply())
        elif group == "windows":
            self._windows_changed(None)
        elif group == "auto_window" and not self.settings.auto_window(self.room.area_id):
            self._end_auto_window()
        elif group == "schedule":
            self._follow_fritz(switch_on=True)
        self.async_write_ha_state()

    @callback
    def _room_temperature_changed(self, _event) -> None:
        self._track_falling()
        self.async_write_ha_state()
        self.hass.async_create_task(self._send_room_temperature())

    # --------------------------------------------------------- schedule

    def _schedule(self) -> str:
        default = SCHEDULE_FRITZ if has_fritz_schedule(self.room) else SCHEDULE_OWN
        return self.settings.schedule(self.room.area_id, default)

    def _follows_fritz(self) -> bool:
        return has_fritz_schedule(self.room) and self._schedule() == SCHEDULE_FRITZ

    def _first_start(self) -> None:
        """Once per zone: take over what ran before.

        A zone following a FRITZ!Box schedule heats right away, as its FRITZ!DECT
        thermostats did on their own.  A zone left at the untouched default of
        0.4.0 (off, 20 °C) heats as its Versatile Thermostat did.  A brand new
        zone without either stays off.
        """
        if self.settings.adopted(self.room.area_id):
            return
        self.settings.set_adopted(self.room.area_id)
        if self._follows_fritz():
            self._follow_fritz(switch_on=True)
        elif self._untouched:
            self._attr_hvac_mode = HVACMode.HEAT
            self.hass.async_create_task(self._apply())

    def _fritz_preset(self) -> tuple[str, float | None] | None:
        """The preset the FRITZ!Box schedule wants now, and its temperature."""
        candidates = sorted(
            (item for item in self.room.actuators if item.schedule_entity),
            key=lambda item: not self._enabled(item),
        )
        for item in candidates:
            state = self.hass.states.get(item.schedule_entity or "")
            preset = state.state if state else None
            if preset not in ("comfort", "eco"):
                continue
            source = item.comfort_entity if preset == "comfort" else item.eco_entity
            reading = self.hass.states.get(source or "")
            return preset, parse_temperature(reading.state) if reading else None
        return None

    @callback
    def _follow_fritz(self, switch_on: bool) -> None:
        """Take over the FRITZ!Box schedule's preset and temperature."""
        if not self._follows_fritz():
            return
        wanted = self._fritz_preset()
        if wanted is None:
            return
        preset, temperature = wanted
        if temperature is not None and temperature != self.settings.preset_temperature(
            self.room.area_id, preset
        ):
            # The FRITZ!Box temperature is the zone's preset temperature.
            self.settings.set_preset_temperature(self.room.area_id, preset, temperature)
            async_dispatcher_send(self.hass, signal_settings(self.room.area_id), "")
        self._attr_preset_mode = preset
        self._attr_target_temperature = self.settings.preset_temperature(
            self.room.area_id, preset
        )
        if switch_on:
            self._attr_hvac_mode = HVACMode.HEAT
        self.async_write_ha_state()
        self.hass.async_create_task(self._apply())

    # ---------------------------------------------------------- windows

    def _is_on(self, entity_id: str) -> bool:
        state = self.hass.states.get(entity_id)
        return state is not None and state.state == "on"

    def _window_enabled(self, entity_id: str) -> bool:
        return self.settings.enabled(self.room.area_id, "windows", entity_id, True)

    def _any_window_open(self) -> bool:
        return any(
            self._window_enabled(item.entity_id) and self._is_on(item.entity_id)
            for item in self.room.windows
        )

    @callback
    def _windows_changed(self, _event) -> None:
        """Open after WINDOW_OPEN_DELAY, closed after WINDOW_CLOSE_DELAY."""
        wanted = self._any_window_open()
        if self._window_timer is not None:
            self._window_timer()
            self._window_timer = None
        if wanted == self._window_sensor_open:
            self.async_write_ha_state()
            return

        @callback
        def _settle(_now) -> None:
            self._window_timer = None
            if self._any_window_open() != wanted:
                return
            self._window_sensor_open = wanted
            self.async_write_ha_state()
            self.hass.async_create_task(self._apply())

        self._window_timer = async_call_later(
            self.hass, WINDOW_OPEN_DELAY if wanted else WINDOW_CLOSE_DELAY, _settle
        )
        self.async_write_ha_state()

    def _track_falling(self) -> None:
        """Automatic window detection from the room temperature alone."""
        temperature = self.current_temperature
        now = time.monotonic()
        if temperature is None:
            return
        self._readings.append((now, temperature))
        while self._readings and now - self._readings[0][0] > AUTO_WINDOW_SPAN:
            self._readings.popleft()
        rate = falling_rate(list(self._readings))
        if self._auto_window_since is not None:
            if (
                now - self._auto_window_since >= AUTO_WINDOW_MAX_DURATION
                or (rate is not None and rate <= 0)
                or not self.settings.auto_window(self.room.area_id)
            ):
                self._end_auto_window()
            return
        if (
            rate is not None
            and rate >= AUTO_WINDOW_SLOPE
            and self._attr_hvac_mode == HVACMode.HEAT
            and self.settings.auto_window(self.room.area_id)
        ):
            self._auto_window_since = now
            # Only the drop after the window shut counts towards ending it.
            self._readings.clear()
            self._readings.append((now, temperature))

            @callback
            def _expired(_now) -> None:
                self._auto_window_timer = None
                self._end_auto_window()
                self.async_write_ha_state()

            # A sensor that reports only on change may stay silent: end it
            # by time as well.
            self._auto_window_timer = async_call_later(
                self.hass, AUTO_WINDOW_MAX_DURATION, _expired
            )
            self.hass.async_create_task(self._apply())

    def _end_auto_window(self) -> None:
        if self._auto_window_timer is not None:
            self._auto_window_timer()
            self._auto_window_timer = None
        if self._auto_window_since is None:
            return
        self._auto_window_since = None
        self._readings.clear()
        self.hass.async_create_task(self._apply())

    # ----------------------------------------------------------- valves

    def _enabled(self, actuator: Actuator) -> bool:
        return self.settings.enabled(self.room.area_id, "actuators", actuator.entity_id, True)

    def _zone_target(self) -> float | None:
        """The target every valve holds now; None: closed (off, window open)."""
        if self._attr_hvac_mode != HVACMode.HEAT or self.window_open:
            return None
        return self._attr_target_temperature

    async def _send_room_temperature(self) -> None:
        temperature = self.current_temperature
        if temperature is None or self._zone_target() is None:
            return  # closed at 5 °C: the room temperature changes nothing
        now = time.monotonic()
        for actuator in self.room.actuators:
            if not actuator.room_temperature_entity or not self._enabled(actuator):
                continue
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
        """Every thermostat holds the zone's target; closed ones get 5 °C.

        Only valves not already where they should be get a command: every
        command wakes a battery thermostat and may move its motor.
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
