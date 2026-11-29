"""Which sensors, valves and windows take part in each zone."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import ROLE_ACTUATOR, ROLE_AUTO_WINDOW, ROLE_SOURCE, ROLE_WINDOW
from .model import Actuator, Room, RoomEntity, Settings, Source, Window, signal_settings


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    data = entry.runtime_data
    entities: list = []
    for room in data.rooms:
        entities.append(AutoWindow(room, data.settings))
        entities.extend(SourceChoice(room, data.settings, source) for source in room.sources)
        entities.extend(ActuatorChoice(room, data.settings, actuator) for actuator in room.actuators)
        entities.extend(WindowChoice(room, data.settings, window) for window in room.windows)
    async_add_entities(entities)


class _Choice(RoomEntity, SwitchEntity):
    """Whether one sensor or valve takes part in the room."""

    _attr_entity_category = EntityCategory.CONFIG
    _group = ""
    _group_key = ""

    def __init__(self, room: Room, settings: Settings, item: Source | Actuator | Window, default: bool) -> None:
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


class WindowChoice(_Choice):
    _role = ROLE_WINDOW
    _group = "windows"
    _group_key = "window"
    _attr_icon = "mdi:window-open-variant"

    def __init__(self, room: Room, settings: Settings, window: Window) -> None:
        super().__init__(room, settings, window, True)


class AutoWindow(RoomEntity, SwitchEntity):
    """Detect an open window from a sudden drop of the room temperature."""

    _role = ROLE_AUTO_WINDOW
    _attr_translation_key = "auto_window"
    _attr_icon = "mdi:window-open"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, room: Room, settings: Settings) -> None:
        super().__init__(room, settings, "auto_window")

    async def async_added_to_hass(self) -> None:
        self.follow_settings()

    @property
    def is_on(self) -> bool:
        return self.settings.auto_window(self.room.area_id)

    async def _set(self, value: bool) -> None:
        self.settings.set_auto_window(self.room.area_id, value)
        async_dispatcher_send(self.hass, signal_settings(self.room.area_id), "auto_window")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
