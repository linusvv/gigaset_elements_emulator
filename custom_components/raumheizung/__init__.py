"""Raumheizung: one heating zone per room, with its own thermostat.

For every area with a valve (Gigaset thermostat, FRITZ!DECT thermostat) the
integration creates a heating zone device with

- a thermostat (target, presets, on/off) that drives every valve of the
  zone: each thermostat gets the target and the zone's room temperature and
  moves its valve in small steps by itself;
- a fused room temperature from the zone's temperature sensors (each can be
  switched on or off, mean / median / min / max);
- window detection from the zone's window and door contacts (each can be
  switched on or off) and from a sudden drop of the room temperature.

Areas without a valve can join a zone with their sensors and windows.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN, LAYOUT_CHECK_DELAY, PLATFORMS, ZONES_DEVICE
from .model import RuntimeData, Settings, discover, layout_signature, unique_ids


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Kept across reloads: a choice made just before a reload (zone changes
    # reload at once) may not have reached the disk yet.
    settings = hass.data.setdefault(DOMAIN, {}).get("settings")
    if settings is None:
        settings = Settings(hass)
        await settings.async_load()
        hass.data[DOMAIN]["settings"] = settings
    rooms, candidates = discover(hass, settings)
    entry.runtime_data = RuntimeData(settings, rooms, candidates)
    _remove_leftovers(hass, entry, rooms, candidates)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _watch_layout(hass, entry, settings, layout_signature(rooms, candidates))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device: dr.DeviceEntry
) -> bool:
    """A room device may be deleted by hand; it comes back while it has a valve."""
    return True


@callback
def _remove_leftovers(
    hass: HomeAssistant, entry: ConfigEntry, rooms: list, candidates: list
) -> None:
    """Drop entities and devices of zones, sensors and valves that are gone."""
    entities = er.async_get(hass)
    wanted = unique_ids(rooms, candidates)
    for item in er.async_entries_for_config_entry(entities, entry.entry_id):
        if item.unique_id not in wanted:
            entities.async_remove(item.entity_id)
    devices = dr.async_get(hass)
    areas = {room.area_id for room in rooms} | {ZONES_DEVICE}
    for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if not any(ident[0] == DOMAIN and ident[1] in areas for ident in device.identifiers):
            devices.async_update_device(device.id, remove_config_entry_id=entry.entry_id)


@callback
def _watch_layout(
    hass: HomeAssistant, entry: ConfigEntry, settings: Settings, signature: tuple
) -> None:
    """Reload when a room, sensor or valve appears or goes away.

    Registries change when a device gets an area, a sensor is added or a
    thermostat is paired; the check waits for the burst to settle.
    """
    pending = None

    @callback
    def _check(_now) -> None:
        nonlocal pending
        pending = None
        if layout_signature(*discover(hass, settings)) != signature:
            hass.config_entries.async_schedule_reload(entry.entry_id)

    @callback
    def _changed(_event: Event) -> None:
        nonlocal pending
        if pending is not None:
            pending()
        pending = async_call_later(hass, LAYOUT_CHECK_DELAY, _check)

    for event_type in (
        er.EVENT_ENTITY_REGISTRY_UPDATED,
        dr.EVENT_DEVICE_REGISTRY_UPDATED,
        ar.EVENT_AREA_REGISTRY_UPDATED,
    ):
        entry.async_on_unload(hass.bus.async_listen(event_type, _changed))

    @callback
    def _cancel() -> None:
        if pending is not None:
            pending()

    entry.async_on_unload(_cancel)
