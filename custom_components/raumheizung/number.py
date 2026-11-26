"""TPI coef_int of the room's Versatile Thermostat."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import ROLE_COEF_INT, VTHERM_DOMAIN
from .model import Room, RoomEntity, Settings


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    data = entry.runtime_data
    async_add_entities(CoefInt(room, data.settings) for room in data.rooms)


class CoefInt(RoomEntity, NumberEntity):
    """How strongly the valves react to the gap between room and target.

    Small values suit slow systems such as underfloor heating.
    """

    _role = ROLE_COEF_INT
    _attr_translation_key = "coef_int"
    _attr_icon = "mdi:tune-variant"
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0.0
    _attr_native_max_value = 2.0
    _attr_native_step = 0.01

    def __init__(self, room: Room, settings: Settings) -> None:
        super().__init__(room, settings, "coef_int")

    async def async_added_to_hass(self) -> None:
        self.follow_climates()

    @property
    def available(self) -> bool:
        return self.native_value is not None

    @property
    def native_value(self) -> float | None:
        over_switch = self.regulator_attributes().get("vtherm_over_switch") or {}
        value = over_switch.get("tpi_coef_int") if isinstance(over_switch, dict) else None
        return float(value) if value is not None else None

    async def async_set_native_value(self, value: float) -> None:
        regulator = self.regulator()
        if regulator is None:
            return
        await self.hass.services.async_call(
            VTHERM_DOMAIN,
            "set_tpi_parameters",
            {"entity_id": regulator, "tpi_coef_int": round(value, 2)},
            blocking=True,
        )
