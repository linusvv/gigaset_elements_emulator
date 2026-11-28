"""Tests of the Raumheizung integration against a real Home Assistant core.

Run with pytest-homeassistant-custom-component (see tests_ha/README.md);
these need Home Assistant installed, unlike the gateway tests in tests/.
"""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

DOMAIN = "raumheizung"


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


async def test_valves_switch_drives_the_room_valves(hass: HomeAssistant) -> None:
    area_id = await _room(hass)
    await _setup(hass)
    # Mocked after setup, so they replace the real switch services: the
    # Gigaset valve here is only a registry entry with a state.
    turn_on = async_mock_service(hass, "switch", "turn_on")
    turn_off = async_mock_service(hass, "switch", "turn_off")

    valves = _entity(hass, "switch", f"{area_id}_valves")
    # With the services mocked, the room entities are called directly.
    entity = hass.data["entity_components"]["switch"].get_entity(valves)
    await entity.async_turn_on()
    await hass.async_block_till_done()
    assert [call.data["entity_id"] for call in turn_on] == ["switch.kachelofen_heating_valve"]
    assert hass.states.get(valves).state == "on"

    # Once the valve reports open, turning the room on again sends nothing.
    hass.states.async_set("switch.kachelofen_heating_valve", "on")
    await entity.async_turn_on()
    await hass.async_block_till_done()
    assert len(turn_on) == 1

    # A valve taken out of the room is closed.
    choice = hass.data["entity_components"]["switch"].get_entity(
        _entity(hass, "switch", f"{area_id}_actuator_switch.kachelofen_heating_valve")
    )
    await choice.async_turn_off()
    await hass.async_block_till_done()
    assert [call.data["entity_id"] for call in turn_off] == ["switch.kachelofen_heating_valve"]


async def test_regulator_settings(hass: HomeAssistant) -> None:
    area_id = await _room(hass)
    set_tpi = async_mock_service(hass, "versatile_thermostat", "set_tpi_parameters")
    set_auto = async_mock_service(hass, "versatile_thermostat", "set_auto_tpi_mode")
    await _setup(hass)

    regulator = _entity(hass, "sensor", f"{area_id}_regulator")
    coef = _entity(hass, "number", f"{area_id}_coef_int")
    auto = _entity(hass, "switch", f"{area_id}_auto_tpi")
    assert hass.states.get(regulator).state == "missing"
    assert hass.states.get(coef).state == "unavailable"

    valves = _entity(hass, "switch", f"{area_id}_valves")
    hass.states.async_set(
        "climate.wohnbereich",
        "heat",
        {
            "vtherm_over_switch": {"underlying_entities": [valves], "tpi_coef_int": 0.3},
            "specific_states": {"auto_tpi_state": "off"},
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(regulator).state == "climate.wohnbereich"
    assert float(hass.states.get(coef).state) == 0.3
    assert hass.states.get(auto).state == "off"

    await hass.services.async_call(
        "number", "set_value", {"entity_id": coef, "value": 0.25}, blocking=True
    )
    assert set_tpi[0].data == {"entity_id": "climate.wohnbereich", "tpi_coef_int": 0.25}

    await hass.services.async_call("switch", "turn_on", {"entity_id": auto}, blocking=True)
    assert set_auto[0].data["auto_tpi_mode"] is True
    assert set_auto[0].data["reinitialise"] is False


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
    temperature = _entity(hass, "sensor", f"{living}_temperature")
    state = hass.states.get(temperature)
    # Wohnzimmer 21 + FRITZ! 23 + Küche 19 + Bad 24
    assert float(state.state) == 21.75
    assert state.attributes["members"] == ["Wohnzimmer", "Bad", "Küche"]
    valves = hass.states.get(_entity(hass, "switch", f"{living}_valves"))
    assert [item["entity_id"] for item in valves.attributes["actuators"]] == [
        "switch.kachelofen_heating_valve",
        "switch.kueche_heating_valve",
    ]
    # The choice survives a reload.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(_entity(hass, "select", f"zone_{kitchen.id}")).state == "Zu Wohnzimmer"


async def test_thermostat_set_by_hand_is_closed(hass: HomeAssistant, freezer) -> None:
    """A Gigaset thermostat at 21 °C is not closed: the zone sends its 5 °C."""
    from homeassistant.helpers import device_registry as dr

    area = ar.async_get(hass).async_create("Flur")
    entities = er.async_get(hass)
    source = MockConfigEntry(domain="mqtt")
    source.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=source.entry_id, identifiers={("mqtt", "gigaset_ts01_02ebab4c10")}
    )
    dr.async_get(hass).async_update_device(device.id, area_id=area.id)
    for domain, unique_id, object_id in (
        ("switch", "gigaset_ts01_02ebab4c10_heating_valve", "flur_heating_valve"),
        ("climate", "gigaset_ts01_02ebab4c10_climate", "flur_thermostat"),
    ):
        entities.async_get_or_create(
            domain, "mqtt", unique_id, suggested_object_id=object_id, device_id=device.id
        )
    climate_attrs = {"min_temp": 5, "max_temp": 30, "temperature": 21}
    hass.states.async_set("climate.flur_thermostat", "heat", climate_attrs)
    hass.states.async_set("switch.flur_heating_valve", "unknown")
    await _setup(hass)
    set_temperature = async_mock_service(hass, "climate", "set_temperature")

    valves = _entity(hass, "switch", f"{area.id}_valves")
    assert hass.states.get(valves).attributes["actuators"][0]["open"] is None
    assert not set_temperature
    # The zone is off: checked once after start-up, no change needed.
    freezer.tick(31)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    # 5 °C straight to the thermostat, never an "off".
    assert [dict(call.data) for call in set_temperature] == [
        {"entity_id": "climate.flur_thermostat", "temperature": 5}
    ]

    # Closed now; set back to 21 °C by hand at once: not sent again so soon.
    hass.states.async_set("climate.flur_thermostat", "heat", {**climate_attrs, "temperature": 5})
    await hass.async_block_till_done()
    hass.states.async_set("climate.flur_thermostat", "heat", climate_attrs)
    await hass.async_block_till_done()
    assert len(set_temperature) == 1
    assert hass.states.get(valves).attributes["actuators"][0]["open"] is None


async def test_modulating_zone_sends_target_and_room_temperature(
    hass: HomeAssistant, freezer
) -> None:
    """Stufenlos: each thermostat gets the zone's target and room temperature."""
    from homeassistant.helpers import device_registry as dr

    area = ar.async_get(hass).async_create("Flur")
    entities = er.async_get(hass)
    source = MockConfigEntry(domain="mqtt")
    source.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=source.entry_id, identifiers={("mqtt", "gigaset_ts01_02ebab4c10")}
    )
    dr.async_get(hass).async_update_device(device.id, area_id=area.id)
    for domain, unique_id, object_id in (
        ("switch", "gigaset_ts01_02ebab4c10_heating_valve", "flur_heating_valve"),
        ("climate", "gigaset_ts01_02ebab4c10_climate", "flur_thermostat"),
        ("number", "gigaset_ts01_02ebab4c10_room_temperature", "flur_room_temperature"),
        ("button", "gigaset_ts01_02ebab4c10_own_sensor", "flur_own_sensor"),
    ):
        entities.async_get_or_create(
            domain, "mqtt", unique_id, suggested_object_id=object_id, device_id=device.id
        )
    sensor = entities.async_get_or_create(
        "sensor", "mqtt", "gigaset_cl01_2_temperature", suggested_object_id="flur_klima",
        original_device_class="temperature",
    )
    entities.async_update_entity(sensor.entity_id, area_id=area.id)
    hass.states.async_set(sensor.entity_id, "21.1", {"device_class": "temperature"})
    climate_attrs = {"min_temp": 5, "max_temp": 30, "temperature": 5}
    hass.states.async_set("climate.flur_thermostat", "heat", climate_attrs)
    await _setup(hass)
    valves = _entity(hass, "switch", f"{area.id}_valves")
    hass.states.async_set(
        "climate.flur_vtherm",
        "heat",
        {"temperature": 20.5, "vtherm_over_switch": {"underlying_entities": [valves]}},
    )
    await hass.async_block_till_done()
    set_temperature = async_mock_service(hass, "climate", "set_temperature")
    set_value = async_mock_service(hass, "number", "set_value")
    press = async_mock_service(hass, "button", "press")

    control = _entity(hass, "select", f"{area.id}_control")
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": control, "option": "Stufenlos (Thermostate regeln)"}, blocking=True,
    )
    await hass.async_block_till_done()
    assert [dict(call.data) for call in set_temperature] == [
        {"entity_id": "climate.flur_thermostat", "temperature": 20.5}
    ]
    assert [dict(call.data) for call in set_value] == [
        {"entity_id": "number.flur_room_temperature", "value": 21.1}
    ]
    # The regulator's on/off cycles change nothing.
    await hass.services.async_call("switch", "turn_off", {"entity_id": valves}, blocking=True)
    hass.states.async_set("climate.flur_thermostat", "heat", {**climate_attrs, "temperature": 20.5})
    await hass.async_block_till_done()
    assert len(set_temperature) == 1

    # Small changes of the room temperature wait; a bigger one after 5 min goes out.
    hass.states.async_set(sensor.entity_id, "21.2", {"device_class": "temperature"})
    await hass.async_block_till_done()
    assert len(set_value) == 1
    freezer.tick(301)
    hass.states.async_set(sensor.entity_id, "21.4", {"device_class": "temperature"})
    await hass.async_block_till_done()
    assert set_value[-1].data["value"] == 21.4

    # The regulator off (window open, or switched off): the valve closes at 5 °C.
    hass.states.async_set(
        "climate.flur_vtherm", "off",
        {"temperature": 20.5, "vtherm_over_switch": {"underlying_entities": [valves]}},
    )
    await hass.async_block_till_done()
    assert set_temperature[-1].data == {"entity_id": "climate.flur_thermostat", "temperature": 5}

    # Back to switching: the thermostat regulates on its own sensor again.
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": control, "option": "Auf/Zu (Versatile Thermostat)"}, blocking=True,
    )
    await hass.async_block_till_done()
    assert [dict(call.data) for call in press] == [{"entity_id": "button.flur_own_sensor"}]
