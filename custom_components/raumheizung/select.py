"""How the zone sensors are combined, and which heating zone each area joins."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import (
    DOMAIN,
    ROLE_METHOD,
    ROLE_SCHEDULE,
    ROLE_ZONE_CHOICE,
    SCHEDULE_FRITZ,
    SCHEDULE_OWN,
    ZONES_DEVICE,
)
from .fusion import METHOD_LABELS
from .model import Candidate, Room, RoomEntity, Settings, has_fritz_schedule, signal_settings

_BY_LABEL = {label: key for key, label in METHOD_LABELS.items()}

OPTION_NONE = "Keine Heizzone"
OPTION_OWN = "Eigene Heizzone"
OPTION_JOIN = "Zu {}"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    data = entry.runtime_data
    entities: list = [FusionMethod(room, data.settings) for room in data.rooms]
    entities.extend(
        ScheduleSource(room, data.settings) for room in data.rooms if has_fritz_schedule(room)
    )
    entities.extend(
        ZoneChoice(entry, data.settings, candidate, data.candidates, data.rooms)
        for candidate in data.candidates
    )
    async_add_entities(entities)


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


SCHEDULE_LABELS = {
    SCHEDULE_FRITZ: "FRITZ!Box-Zeitplan",
    SCHEDULE_OWN: "Eigener Zeitplan (Home Assistant)",
}
_SCHEDULE_BY_LABEL = {label: key for key, label in SCHEDULE_LABELS.items()}


class ScheduleSource(RoomEntity, SelectEntity):
    """Whether a zone with FRITZ!DECT thermostats follows their FRITZ!Box schedule."""

    _role = ROLE_SCHEDULE
    _attr_translation_key = "schedule"
    _attr_icon = "mdi:calendar-clock"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(SCHEDULE_LABELS.values())

    def __init__(self, room: Room, settings: Settings) -> None:
        super().__init__(room, settings, "schedule")

    async def async_added_to_hass(self) -> None:
        self.follow_settings()

    @property
    def current_option(self) -> str:
        return SCHEDULE_LABELS[self.settings.schedule(self.room.area_id, SCHEDULE_FRITZ)]

    async def async_select_option(self, option: str) -> None:
        self.settings.set_schedule(self.room.area_id, _SCHEDULE_BY_LABEL.get(option, SCHEDULE_FRITZ))
        async_dispatcher_send(self.hass, signal_settings(self.room.area_id), "schedule")


class ZoneChoice(SelectEntity):
    """The heating zone of one area: its own, another area's, or none.

    Changing it regroups the zones, so the integration reloads.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_icon = "mdi:home-group"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        entry: ConfigEntry,
        settings: Settings,
        candidate: Candidate,
        candidates: list[Candidate],
        rooms: list[Room],
    ) -> None:
        self._entry = entry
        self._settings = settings
        self.candidate = candidate
        self._attr_unique_id = f"zone_{candidate.area_id}"
        self._attr_name = candidate.name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, ZONES_DEVICE)},
            name="Heizzonen",
            manufacturer="Raumheizung",
            model="Zuordnung",
        )
        # Areas that can lead a zone: the ones with a valve.
        self._leaders = {
            item.name: item.area_id
            for item in candidates
            if item.has_valve and item.area_id != candidate.area_id
        }
        options = [OPTION_NONE]
        if candidate.has_valve:
            options.append(OPTION_OWN)
        options += [OPTION_JOIN.format(name) for name in sorted(self._leaders)]
        self._attr_options = options
        self._zone = next(
            (
                room
                for room in rooms
                if candidate.name in room.members or room.area_id == candidate.area_id
            ),
            None,
        )

    @property
    def current_option(self) -> str:
        if self._zone is None:
            return OPTION_NONE
        if self._zone.area_id == self.candidate.area_id:
            return OPTION_OWN
        leader = next(
            (name for name, area_id in self._leaders.items() if area_id == self._zone.area_id),
            None,
        )
        return OPTION_JOIN.format(leader) if leader else OPTION_NONE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "role": ROLE_ZONE_CHOICE,
            "area_id": self.candidate.area_id,
            "has_valve": self.candidate.has_valve,
            "zone_area_id": self._zone.area_id if self._zone else None,
            "zone": self._zone.name if self._zone else None,
        }

    async def async_select_option(self, option: str) -> None:
        if option == OPTION_NONE:
            choice = ""
        elif option == OPTION_OWN:
            choice = self.candidate.area_id
        else:
            name = option[len(OPTION_JOIN.format("")):]
            choice = self._leaders.get(name, "")
        self._settings.set_zone_choice(self.candidate.area_id, choice)
        self.hass.config_entries.async_schedule_reload(self._entry.entry_id)
