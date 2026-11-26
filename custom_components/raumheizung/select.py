"""How the room sensors are combined."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import ROLE_METHOD
from .fusion import METHOD_LABELS
from .model import Room, RoomEntity, Settings, signal_settings

_BY_LABEL = {label: key for key, label in METHOD_LABELS.items()}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    data = entry.runtime_data
    async_add_entities(FusionMethod(room, data.settings) for room in data.rooms)


class FusionMethod(RoomEntity, SelectEntity):
    _role = ROLE_METHOD
    _attr_translation_key = "fusion_method"
    _attr_icon = "mdi:sigma"
    _attr_options = list(METHOD_LABELS.values())

    def __init__(self, room: Room, settings: Settings) -> None:
        super().__init__(room, settings, "method")

    async def async_added_to_hass(self) -> None:
        self.follow_settings()

    @property
    def current_option(self) -> str:
        method = self.settings.method(self.room.area_id)
        return METHOD_LABELS.get(method, METHOD_LABELS["mean"])

    async def async_select_option(self, option: str) -> None:
        self.settings.set_method(self.room.area_id, _BY_LABEL.get(option, "mean"))
        async_dispatcher_send(self.hass, signal_settings(self.room.area_id), "method")
