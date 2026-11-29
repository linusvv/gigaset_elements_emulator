"""Fused room temperature of each zone."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event

from .const import ROLE_TEMPERATURE
from .fusion import METHOD_LABELS, fuse, parse_temperature
from .model import Room, RoomEntity, Settings


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    data = entry.runtime_data
    entities: list = []
    for room in data.rooms:
        entities.append(RoomTemperature(room, data.settings))
    async_add_entities(entities)


class RoomTemperature(RoomEntity, SensorEntity):
    """The room's temperature, fused from the sensors switched on for it."""

    _role = ROLE_TEMPERATURE
    _attr_translation_key = "room_temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_suggested_display_precision = 1

    def __init__(self, room: Room, settings: Settings) -> None:
        super().__init__(room, settings, "temperature")

    async def async_added_to_hass(self) -> None:
        self.follow_settings()
        if self.room.sources:

            @callback
            def _changed(_event: Event) -> None:
                self.async_write_ha_state()

            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [source.entity_id for source in self.room.sources], _changed
                )
            )

    def _readings(self) -> list[dict[str, Any]]:
        readings = []
        for source in self.room.sources:
            state = self.hass.states.get(source.entity_id)
            readings.append(
                {
                    "entity_id": source.entity_id,
                    "name": source.name,
                    "value": parse_temperature(state.state) if state else None,
                    "used": self.settings.enabled(
                        self.room.area_id, "sources", source.entity_id, source.default_on
                    ),
                }
            )
        return readings

    @property
    def native_value(self) -> float | None:
        method = self.settings.method(self.room.area_id)
        return fuse(
            (item["value"] for item in self._readings() if item["used"] and item["value"] is not None),
            method,
        )

    @property
    def available(self) -> bool:
        return self.native_value is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        readings = self._readings()
        method = self.settings.method(self.room.area_id)
        return {
            **super().extra_state_attributes,
            "method": method,
            "method_label": METHOD_LABELS.get(method, method),
            "sources": readings,
            "sources_used": sum(1 for item in readings if item["used"] and item["value"] is not None),
        }
