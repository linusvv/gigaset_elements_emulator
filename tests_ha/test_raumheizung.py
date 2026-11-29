"""Tests of the Raumheizung integration against a real Home Assistant core.

Run with pytest-homeassistant-custom-component (see tests_ha/README.md);
these need Home Assistant installed, unlike the gateway tests in tests/.
"""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
    mock_restore_cache,
)

DOMAIN = "raumheizung"
OPEN_ATTRS = {"min_temp": 5, "max_temp": 30}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


async def _room(hass: HomeAssistant) -> str:
    area = ar.async_get(hass).async_create("Wohnzimmer")
    entities = er.async_get(hass)

    def add(domain, platform, unique_id, object_id, device_class=None):
        entry = entities.async_get_or_create(
            domain,
            platform,
            unique_id,
            suggested_object_id=object_id,
            original_device_class=device_class,
        )
        entities.async_update_entity(entry.entity_id, area_id=area.id)
        return entry.entity_id

    add("switch", "mqtt", "gigaset_ts01_02ebb2eee0_heating_valve", "kachelofen_heating_valve")
    add("sensor", "mqtt", "gigaset_cl01_1_temperature", "klima_temperature", "temperature")
    add("sensor", "fritzbox", "fritz_440_temperature", "fritz_temperature", "temperature")
    add("sensor", "mqtt", "gigaset_cl01_1_humidity", "klima_humidity", "humidity")
    hass.states.async_set("sensor.klima_temperature", "21.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.fritz_temperature", "23.0", {"device_class": "temperature"})
    hass.states.async_set("switch.kachelofen_heating_valve", "off")
    return area.id


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="Raumheizung", data={}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _entity(hass: HomeAssistant, domain: str, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    assert entity_id, unique_id
    return entity_id


def _component_entity(hass: HomeAssistant, entity_id: str):
    """The entity object, to call it directly while its services are mocked."""
    return hass.data["entity_components"][entity_id.split(".")[0]].get_entity(entity_id)


def _thermostat(hass: HomeAssistant, area_id: str, serial: str, name: str) -> None:
    """A Gigaset thermostat with gateway 1.0.77+ entities in the area."""
    entities = er.async_get(hass)
    source = MockConfigEntry(domain="mqtt")
    source.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=source.entry_id, identifiers={("mqtt", f"gigaset_ts01_{serial}")}
    )
    dr.async_get(hass).async_update_device(device.id, area_id=area_id)
    for domain, suffix in (
        ("switch", "heating_valve"),
        ("climate", "climate"),
        ("number", "room_temperature"),
        ("button", "own_sensor"),
    ):
        entities.async_get_or_create(
            domain,
            "mqtt",
            f"gigaset_ts01_{serial}_{suffix}",
            suggested_object_id=f"{name}_{suffix}",
            device_id=device.id,
        )
    hass.states.async_set(f"climate.{name}_climate", "heat", {**OPEN_ATTRS, "temperature": 5})


async def _flur(hass: HomeAssistant, temperature: str = "21.1") -> tuple[str, str]:
    """Flur with one thermostat and one climate sensor: (area id, sensor)."""
    area = ar.async_get(hass).async_create("Flur")
    _thermostat(hass, area.id, "02ebab4c10", "flur")
    sensor = er.async_get(hass).async_get_or_create(
        "sensor",
        "mqtt",
        "gigaset_cl01_2_temperature",
        suggested_object_id="flur_klima",
        original_device_class="temperature",
    )
    er.async_get(hass).async_update_entity(sensor.entity_id, area_id=area.id)
    hass.states.async_set(sensor.entity_id, temperature, {"device_class": "temperature"})
    return area.id, sensor.entity_id


def _window(hass: HomeAssistant, area_id: str, object_id: str, device_class: str = "window") -> str:
    entry = er.async_get(hass).async_get_or_create(
        "binary_sensor",
        "mqtt",
        f"window_{object_id}",
        suggested_object_id=object_id,
        original_device_class=device_class,
    )
    er.async_get(hass).async_update_entity(entry.entity_id, area_id=area_id)
    hass.states.async_set(entry.entity_id, "off", {"device_class": device_class})
    return entry.entity_id


def _holds(hass: HomeAssistant, target: float) -> None:
    """The Flur thermostat reports the target it was sent."""
    hass.states.async_set("climate.flur_climate", "heat", {**OPEN_ATTRS, "temperature": target})


async def _tick(hass: HomeAssistant, freezer, seconds: float) -> None:
    freezer.tick(seconds)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_fused_temperature_and_choices(hass: HomeAssistant) -> None:
    area_id = await _room(hass)
    await _setup(hass)

    temperature = _entity(hass, "sensor", f"{area_id}_temperature")
    assert float(hass.states.get(temperature).state) == 22.0
    assert hass.states.get(temperature).attributes["sources_used"] == 2

    # Leave the FRITZ! sensor out: only the climate sensor counts.
    fritz_choice = _entity(hass, "switch", f"{area_id}_source_sensor.fritz_temperature")
    await hass.services.async_call("switch", "turn_off", {"entity_id": fritz_choice}, blocking=True)
    await hass.async_block_till_done()
    assert float(hass.states.get(temperature).state) == 21.0

    # A new reading is picked up at once.
    hass.states.async_set("sensor.klima_temperature", "20.5", {"device_class": "temperature"})
    await hass.async_block_till_done()
    assert float(hass.states.get(temperature).state) == 20.5

    # Back on, maximum of both.
    await hass.services.async_call("switch", "turn_on", {"entity_id": fritz_choice}, blocking=True)
    method = _entity(hass, "select", f"{area_id}_method")
    await hass.services.async_call(
        "select", "select_option", {"entity_id": method, "option": "Maximum"}, blocking=True
    )
    await hass.async_block_till_done()
    assert float(hass.states.get(temperature).state) == 23.0

    # Humidity is not a room temperature source.
    assert er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, f"{area_id}_source_sensor.klima_humidity"
    ) is None


async def test_new_valve_creates_room(hass: HomeAssistant, freezer) -> None:
    await _setup(hass)
    assert not er.async_entries_for_config_entry(
        er.async_get(hass), hass.config_entries.async_entries(DOMAIN)[0].entry_id
    )
    area_id = await _room(hass)
    freezer.tick(30)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{area_id}_temperature")
    assert er.async_get(hass).async_get_entity_id("climate", DOMAIN, f"{area_id}_climate")


async def test_single_instance_flow(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] == "form"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"


async def test_rooms_join_a_heating_zone(hass: HomeAssistant) -> None:
    living = await _room(hass)
    areas = ar.async_get(hass)
    entities = er.async_get(hass)
    kitchen = areas.async_create("Küche")
    bath = areas.async_create("Bad")

    def add(domain, platform, unique_id, object_id, area_id, device_class=None):
        entry = entities.async_get_or_create(
            domain, platform, unique_id, suggested_object_id=object_id,
            original_device_class=device_class,
        )
        entities.async_update_entity(entry.entity_id, area_id=area_id)

    add("switch", "mqtt", "gigaset_ts01_02ebacc3d8_heating_valve", "kueche_heating_valve", kitchen.id)
    add("sensor", "fritzbox", "fritz_kueche_temperature", "kueche_temperature", kitchen.id, "temperature")
    add("sensor", "mqtt", "gigaset_cl01_bad_temperature", "bad_temperature", bath.id, "temperature")
    add("binary_sensor", "mqtt", "gigaset_um01_bad_contact", "bad_fenster", bath.id, "opening")
    hass.states.async_set("sensor.kueche_temperature", "19.0", {"device_class": "temperature"})
    hass.states.async_set("sensor.bad_temperature", "24.0", {"device_class": "temperature"})
    entry = await _setup(hass)

    # Two zones (Wohnzimmer, Küche); Bad has only a sensor and joins nothing.
    assert _entity(hass, "sensor", f"{kitchen.id}_temperature")
    bath_choice = _entity(hass, "select", f"zone_{bath.id}")
    assert hass.states.get(bath_choice).state == "Keine Heizzone"
    assert "Eigene Heizzone" not in hass.states.get(bath_choice).attributes["options"]

    # Küche and Bad join Wohnzimmer.
    for area in (kitchen, bath):
        await hass.services.async_call(
            "select", "select_option",
            {"entity_id": _entity(hass, "select", f"zone_{area.id}"), "option": "Zu Wohnzimmer"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{kitchen.id}_temperature") is None
    assert er.async_get(hass).async_get_entity_id("climate", DOMAIN, f"{kitchen.id}_climate") is None
    temperature = _entity(hass, "sensor", f"{living}_temperature")
    state = hass.states.get(temperature)
    # Wohnzimmer 21 + FRITZ! 23 + Küche 19 + Bad 24
    assert float(state.state) == 21.75
    assert state.attributes["members"] == ["Wohnzimmer", "Bad", "Küche"]
    zone = hass.states.get(_entity(hass, "climate", f"{living}_climate"))
    assert [item["entity_id"] for item in zone.attributes["actuators"]] == [
        "switch.kachelofen_heating_valve",
        "switch.kueche_heating_valve",
    ]
    # The window of the Bad counts for the whole zone.
    assert [item["entity_id"] for item in zone.attributes["windows"]] == ["binary_sensor.bad_fenster"]
    assert _entity(hass, "switch", f"{living}_window_binary_sensor.bad_fenster")
    # The choice survives a reload.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(_entity(hass, "select", f"zone_{kitchen.id}")).state == "Zu Wohnzimmer"


async def test_zone_sends_target_and_room_temperature(hass: HomeAssistant, freezer) -> None:
    """Each thermostat gets the zone's target and the room temperature."""
    area_id, sensor = await _flur(hass)
    await _setup(hass)
    zone = _entity(hass, "climate", f"{area_id}_climate")
    set_temperature = async_mock_service(hass, "climate", "set_temperature")
    set_value = async_mock_service(hass, "number", "set_value")
    entity = _component_entity(hass, zone)

    await entity.async_set_temperature(temperature=20.5, hvac_mode="heat")
    await hass.async_block_till_done()
    assert [dict(call.data) for call in set_temperature] == [
        {"entity_id": "climate.flur_climate", "temperature": 20.5}
    ]
    # Once the thermostat holds it, nothing is sent again.
    _holds(hass, 20.5)
    await hass.async_block_till_done()
    assert [dict(call.data) for call in set_value] == [
        {"entity_id": "number.flur_room_temperature", "value": 21.1}
    ]
    state = hass.states.get(zone)
    assert state.state == "heat"
    assert state.attributes["current_temperature"] == 21.1
    assert state.attributes["preset_mode"] == "none"
    assert state.attributes["hvac_action"] == "idle"

    assert len(set_temperature) == 1

    # Small changes of the room temperature wait; a bigger one after 5 min goes out.
    hass.states.async_set(sensor, "21.2", {"device_class": "temperature"})
    await hass.async_block_till_done()
    assert len(set_value) == 1
    freezer.tick(301)
    hass.states.async_set(sensor, "21.4", {"device_class": "temperature"})
    await hass.async_block_till_done()
    assert set_value[-1].data["value"] == 21.4

    # Off: the valve closes at 5 °C, never an "off".
    await entity.async_turn_off()
    await hass.async_block_till_done()
    assert set_temperature[-1].data == {"entity_id": "climate.flur_climate", "temperature": 5}
    assert hass.states.get(zone).attributes["hvac_action"] == "off"


async def test_presets(hass: HomeAssistant) -> None:
    area_id, _sensor = await _flur(hass)
    await _setup(hass)
    zone = _entity(hass, "climate", f"{area_id}_climate")
    eco = _entity(hass, "number", f"{area_id}_preset_eco")
    set_temperature = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "number", "set_value")
    entity = _component_entity(hass, zone)

    await entity.async_set_preset_mode("eco")
    await hass.async_block_till_done()
    assert hass.states.get(zone).attributes["temperature"] == 18.0
    assert set_temperature[-1].data["temperature"] == 18.0

    # The active preset's temperature changed: the zone follows.
    await _component_entity(hass, eco).async_set_native_value(17.5)
    await hass.async_block_till_done()
    assert float(hass.states.get(eco).state) == 17.5
    assert hass.states.get(zone).attributes["temperature"] == 17.5
    assert set_temperature[-1].data["temperature"] == 17.5

    # A temperature set directly is "manual".
    await entity.async_set_temperature(temperature=21)
    await hass.async_block_till_done()
    assert hass.states.get(zone).attributes["preset_mode"] == "none"


async def test_any_open_window_closes_the_valves(hass: HomeAssistant, freezer) -> None:
    area_id, _sensor = await _flur(hass)
    window = _window(hass, area_id, "flur_fenster")
    door = _window(hass, area_id, "flur_tuer", "door")
    await _setup(hass)
    zone = _entity(hass, "climate", f"{area_id}_climate")
    set_temperature = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "number", "set_value")
    entity = _component_entity(hass, zone)
    await entity.async_set_temperature(temperature=20, hvac_mode="heat")
    await hass.async_block_till_done()
    _holds(hass, 20)
    await hass.async_block_till_done()
    assert sorted(item["entity_id"] for item in hass.states.get(zone).attributes["windows"]) == sorted(
        [door, window]
    )

    # Open for a moment only: nothing happens.
    hass.states.async_set(door, "on", {"device_class": "door"})
    await hass.async_block_till_done()
    await _tick(hass, freezer, 10)
    hass.states.async_set(door, "off", {"device_class": "door"})
    await hass.async_block_till_done()
    await _tick(hass, freezer, 60)
    assert len(set_temperature) == 1
    assert hass.states.get(zone).attributes["window_open"] is False

    # Two open, one shut again: closed until the last one is shut.
    hass.states.async_set(door, "on", {"device_class": "door"})
    hass.states.async_set(window, "on", {"device_class": "window"})
    await hass.async_block_till_done()
    await _tick(hass, freezer, 31)
    state = hass.states.get(zone)
    assert state.attributes["window_open"] is True
    assert state.attributes["window_reason"] == "sensor"
    assert state.attributes["hvac_action"] == "idle"
    assert set_temperature[-1].data == {"entity_id": "climate.flur_climate", "temperature": 5}
    _holds(hass, 5)
    hass.states.async_set(door, "off", {"device_class": "door"})
    await hass.async_block_till_done()
    await _tick(hass, freezer, 60)
    assert hass.states.get(zone).attributes["window_open"] is True

    # A window taken out of the zone no longer counts.
    choice = _entity(hass, "switch", f"{area_id}_window_{window}")
    await _component_entity(hass, choice).async_turn_off()
    await hass.async_block_till_done()
    await _tick(hass, freezer, 31)
    assert hass.states.get(zone).attributes["window_open"] is False
    assert set_temperature[-1].data == {"entity_id": "climate.flur_climate", "temperature": 20}


async def test_temperature_drop_counts_as_open_window(hass: HomeAssistant, freezer) -> None:
    area_id, sensor = await _flur(hass, "21.0")
    await _setup(hass)
    zone = _entity(hass, "climate", f"{area_id}_climate")
    set_temperature = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "number", "set_value")
    await _component_entity(hass, zone).async_set_temperature(temperature=21, hvac_mode="heat")
    await hass.async_block_till_done()
    _holds(hass, 21)

    # 0.6 °C in 5 minutes: 7 °C per hour.
    for wait, value in ((0, "20.9"), (120, "20.6"), (180, "20.3")):
        freezer.tick(wait)
        hass.states.async_set(sensor, value, {"device_class": "temperature"})
        await hass.async_block_till_done()
    state = hass.states.get(zone)
    assert state.attributes["window_open"] is True
    assert state.attributes["window_reason"] == "auto"
    assert set_temperature[-1].data == {"entity_id": "climate.flur_climate", "temperature": 5}
    _holds(hass, 5)

    # Ends at the latest after 30 minutes.
    await _tick(hass, freezer, 1801)
    assert hass.states.get(zone).attributes["window_open"] is False
    assert set_temperature[-1].data == {"entity_id": "climate.flur_climate", "temperature": 21}


async def test_auto_window_can_be_switched_off(hass: HomeAssistant, freezer) -> None:
    area_id, sensor = await _flur(hass, "21.0")
    await _setup(hass)
    zone = _entity(hass, "climate", f"{area_id}_climate")
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "number", "set_value")
    await _component_entity(hass, _entity(hass, "switch", f"{area_id}_auto_window")).async_turn_off()
    for wait, value in ((0, "20.9"), (120, "20.6"), (180, "20.3")):
        freezer.tick(wait)
        hass.states.async_set(sensor, value, {"device_class": "temperature"})
        await hass.async_block_till_done()
    assert hass.states.get(zone).attributes["window_open"] is False


async def test_thermostat_set_by_hand_is_put_back(hass: HomeAssistant) -> None:
    """A Gigaset thermostat at 21 °C in a zone that is off gets its 5 °C."""
    area_id, _sensor = await _flur(hass)
    _holds(hass, 21)
    await _setup(hass)
    zone = _entity(hass, "climate", f"{area_id}_climate")
    set_temperature = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "number", "set_value")
    await _component_entity(hass, zone).async_turn_off()
    await hass.async_block_till_done()
    assert [dict(call.data) for call in set_temperature] == [
        {"entity_id": "climate.flur_climate", "temperature": 5}
    ]

    # Closed now; set back to 21 °C by hand at once: not sent again so soon.
    _holds(hass, 5)
    await hass.async_block_till_done()
    _holds(hass, 21)
    await hass.async_block_till_done()
    assert len(set_temperature) == 1
    assert hass.states.get(zone).attributes["actuators"][0]["open"] is None


async def test_new_zone_starts_off(hass: HomeAssistant) -> None:
    area_id, _sensor = await _flur(hass)
    await _setup(hass)
    assert hass.states.get(_entity(hass, "climate", f"{area_id}_climate")).state == "off"


async def test_state_survives_a_restart(hass: HomeAssistant) -> None:
    area_id, _sensor = await _flur(hass)
    entity_id = "climate.heizzone_flur"
    er.async_get(hass).async_get_or_create(
        "climate", DOMAIN, f"{area_id}_climate", suggested_object_id="heizzone_flur"
    )
    mock_restore_cache(
        hass, [State(entity_id, "off", {"temperature": 19.5, "preset_mode": "eco"})]
    )
    await _setup(hass)
    state = hass.states.get(entity_id)
    assert state.state == "off"
    assert state.attributes["temperature"] == 19.5
    assert state.attributes["preset_mode"] == "eco"


def _fritz(hass: HomeAssistant, area_id: str, ain: str, name: str, preset: str = "comfort") -> None:
    """A FRITZ!DECT thermostat with its FRITZ!Box schedule sensors."""
    entities = er.async_get(hass)
    source = MockConfigEntry(domain="fritzbox")
    source.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=source.entry_id, identifiers={("fritzbox", ain)}
    )
    dr.async_get(hass).async_update_device(device.id, area_id=area_id)
    for domain, suffix, object_id, device_class in (
        ("climate", "", name, None),
        ("sensor", "_temperature", f"{name}_temperatur", "temperature"),
        ("sensor", "_comfort_temperature", f"{name}_komfort", "temperature"),
        ("sensor", "_eco_temperature", f"{name}_eco", "temperature"),
        ("sensor", "_nextchange_temperature", f"{name}_naechste", "temperature"),
        ("sensor", "_scheduled_preset", f"{name}_voreinstellung", None),
        ("binary_sensor", "_window_open", f"{name}_fenster", None),
    ):
        entities.async_get_or_create(
            domain, "fritzbox", f"{ain}{suffix}", suggested_object_id=object_id,
            device_id=device.id, original_device_class=device_class,
        )
    hass.states.async_set(f"climate.{name}", "off", {**OPEN_ATTRS, "max_temp": 28, "temperature": None})
    hass.states.async_set(f"sensor.{name}_temperatur", "19.0", {"device_class": "temperature"})
    hass.states.async_set(f"sensor.{name}_komfort", "21.5", {"device_class": "temperature"})
    hass.states.async_set(f"sensor.{name}_eco", "17.0", {"device_class": "temperature"})
    hass.states.async_set(f"sensor.{name}_voreinstellung", preset)
    hass.states.async_set(f"binary_sensor.{name}_fenster", "off")


async def test_zone_follows_the_fritzbox_schedule(hass: HomeAssistant) -> None:
    area = ar.async_get(hass).async_create("Linus")
    _fritz(hass, area.id, "0739669", "linus_couch")
    await _setup(hass)
    zone = _entity(hass, "climate", f"{area.id}_climate")

    # First start: the zone heats with the FRITZ!Box preset and temperature.
    state = hass.states.get(zone)
    assert state.state == "heat"
    assert state.attributes["preset_mode"] == "comfort"
    assert state.attributes["temperature"] == 21.5
    assert state.attributes["schedule"] == "fritzbox"
    assert float(hass.states.get(_entity(hass, "number", f"{area.id}_preset_comfort")).state) == 21.5
    # Setpoints of the FRITZ!Box are no room temperature; its window detection counts.
    assert er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, f"{area.id}_source_sensor.linus_couch_komfort"
    ) is None
    assert [item["entity_id"] for item in state.attributes["windows"]] == [
        "binary_sensor.linus_couch_fenster"
    ]

    # A switching time of the FRITZ!Box: eco, sent to the thermostat.
    set_temperature = async_mock_service(hass, "climate", "set_temperature")
    hass.states.async_set("climate.linus_couch", "heat", {**OPEN_ATTRS, "max_temp": 28, "temperature": 21.5})
    hass.states.async_set("sensor.linus_couch_voreinstellung", "eco")
    await hass.async_block_till_done()
    state = hass.states.get(zone)
    assert state.attributes["preset_mode"] == "eco"
    assert state.attributes["temperature"] == 17.0
    assert set_temperature[-1].data == {
        "entity_id": "climate.linus_couch", "temperature": 17.0, "hvac_mode": "heat"
    }

    # Own schedule: the FRITZ!Box times no longer change the zone.
    schedule = _entity(hass, "select", f"{area.id}_schedule")
    await _component_entity(hass, schedule).async_select_option("Eigener Zeitplan (Home Assistant)")
    await hass.async_block_till_done()
    hass.states.async_set("sensor.linus_couch_voreinstellung", "comfort")
    await hass.async_block_till_done()
    assert hass.states.get(zone).attributes["preset_mode"] == "eco"


async def test_untouched_zone_of_0_4_heats_once(hass: HomeAssistant) -> None:
    area_id, _sensor = await _flur(hass)
    entity_id = "climate.heizzone_flur"
    er.async_get(hass).async_get_or_create(
        "climate", DOMAIN, f"{area_id}_climate", suggested_object_id="heizzone_flur"
    )
    mock_restore_cache(
        hass, [State(entity_id, "off", {"temperature": 20.0, "preset_mode": "none"})]
    )
    entry = await _setup(hass)
    assert hass.states.get(entity_id).state == "heat"
    # Only once: switched off, it stays off after a reload.
    await _component_entity(hass, entity_id).async_turn_off()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "off"
