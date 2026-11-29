"""Temperature of each preset of a zone (Komfort, Eco, Abwesend...)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import MAX_TEMP, MIN_TEMP, PRESET_DEFAULTS, ROLE_PRESET
from .model import Room, RoomEntity, Settings, signal_settings


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    data = entry.runtime_data
    async_add_entities(
        PresetTemperature(room, data.settings, preset)
        for room in data.rooms
        for preset in PRESET_DEFAULTS
    )


class PresetTemperature(RoomEntity, NumberEntity):
    _role = ROLE_PRESET
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = MIN_TEMP
    _attr_native_max_value = MAX_TEMP
    _attr_native_step = 0.1
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_icon = "mdi:thermometer-lines"

    def __init__(self, room: Room, settings: Settings, preset: str) -> None:
        super().__init__(room, settings, f"preset_{preset}")
        self.preset = preset
        self._attr_translation_key = f"preset_{preset}"

    async def async_added_to_hass(self) -> None:
        self.follow_settings()

    @property
    def native_value(self) -> float:
        return self.settings.preset_temperature(self.room.area_id, self.preset)

    async def async_set_native_value(self, value: float) -> None:
        self.settings.set_preset_temperature(self.room.area_id, self.preset, round(value, 1))
        async_dispatcher_send(self.hass, signal_settings(self.room.area_id), "presets")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {**super().extra_state_attributes, "preset": self.preset}
