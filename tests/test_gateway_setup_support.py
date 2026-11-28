from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "gigaset_gateway" / "gigaset_gateway.py"
SPEC = importlib.util.spec_from_file_location("gigaset_gateway_setup_module", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
gateway = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gateway)

BASE = "192_168_178_172"


class FakeMqttClient:
    def __init__(self) -> None:
        self.published: list[tuple[str, str, bool]] = []

    def publish(self, topic: str, payload: str, retain: bool = True) -> None:
        self.published.append((topic, payload, retain))

    def subscribe(self, topic: str) -> None:
        pass


def bridge(command_handler=None):
    instance = gateway.MqttBridge(
        {"enabled": False, "base_topic": "gigaset", "discovery_prefix": "homeassistant"},
        command_handler,
    )
    instance.client = FakeMqttClient()
    return instance


def configs(mqtt) -> dict[str, dict]:
    return {
        topic: json.loads(payload)
        for topic, payload, _retain in mqtt.client.published
        if topic.endswith("/config") and payload
    }


def last_value(mqtt, topic: str) -> str | None:
    values = [payload for t, payload, _retain in mqtt.client.published if t == topic]
    return values[-1] if values else None


class Cl01ParserTests(unittest.TestCase):
    def test_tenths_and_plain_humidity(self) -> None:
        self.assertEqual(
            gateway.cl01_state_from_payload("ok;215;45;2900"),
            {"temperature": 21.5, "humidity": 45.0},
        )

    def test_hundredths(self) -> None:
        self.assertEqual(
            gateway.cl01_state_from_payload("ok;2150;4520"),
            {"temperature": 21.5, "humidity": 45.2},
        )

    def test_decimal_fields(self) -> None:
        self.assertEqual(
            gateway.cl01_state_from_payload("x;21.5;45.5"),
            {"temperature": 21.5, "humidity": 45.5},
        )

    def test_negative_temperature(self) -> None:
        self.assertEqual(
            gateway.cl01_state_from_payload("ok;-35;80")["temperature"], -3.5
        )

    def test_rejects_garbage(self) -> None:
        self.assertIsNone(gateway.cl01_state_from_payload("calreq"))
        self.assertIsNone(gateway.cl01_state_from_payload("ok;abc;def"))


class Cl01DiscoveryTests(unittest.TestCase):
    def test_state_creates_temperature_and_humidity(self) -> None:
        mqtt = bridge()
        mqtt.publish_event(
            {
                "device_type": "cl01",
                "device_id": "0123456789",
                "sink": "state",
                "payload": "ok;215;45;2900",
            },
            BASE,
        )
        found = configs(mqtt)
        humidity = found["homeassistant/sensor/gigaset_cl01_0123456789_humidity/config"]
        self.assertEqual(humidity["device_class"], "humidity")
        self.assertEqual(humidity["unit_of_measurement"], "%")
        self.assertIn(
            "homeassistant/sensor/gigaset_cl01_0123456789_temperature/config", found
        )
        self.assertEqual(last_value(mqtt, "gigaset/cl01/0123456789/temperature"), "21.5")
        self.assertEqual(last_value(mqtt, "gigaset/cl01/0123456789/humidity"), "45.0")
        self.assertEqual(humidity["device"]["model"], "Climate sensor")
        self.assertEqual(humidity["device"]["model_id"], "cl01")
        self.assertEqual(humidity["device"]["name"], "Gigaset Climate sensor 0123456789")

    def test_unpair_removes_humidity(self) -> None:
        mqtt = bridge()
        mqtt.remove_device("gigaset/cl01/0123456789", "gigaset_cl01_0123456789")
        cleared = {topic for topic, payload, _r in mqtt.client.published if payload == ""}
        self.assertIn(
            "homeassistant/sensor/gigaset_cl01_0123456789_humidity/config", cleared
        )
        self.assertIn("gigaset/cl01/0123456789/humidity", cleared)


class NamingTests(unittest.TestCase):
    def test_device_controls_are_english(self) -> None:
        mqtt = bridge()
        mqtt.publish_event(
            {"device_type": "um01", "device_id": "0355594c4c", "sink": "ver", "payload": "1"},
            BASE,
        )
        names = {config["name"] for config in configs(mqtt).values()}
        self.assertTrue(
            {"Unpair", "Forget (without base)", "Calibration 1 - closed",
             "Calibration 2 - open", "Reset calibration"} <= names
        )

    def test_base_entities(self) -> None:
        mqtt = bridge()
        mqtt.announce_base(BASE, "home")
        found = configs(mqtt)
        start = found[f"homeassistant/button/gigaset_base_{BASE}_pair_start/config"]
        self.assertEqual(start["name"], "Start pairing")
        self.assertEqual(start["device"]["name"], f"Gigaset base station {BASE}")
        self.assertEqual(start["device"]["model_id"], "bs01")
        pairing = found[f"homeassistant/binary_sensor/gigaset_base_{BASE}_pairing/config"]
        self.assertEqual(pairing["off_delay"], gateway.PAIRING_WINDOW_SECONDS)
        self.assertEqual(last_value(mqtt, f"gigaset/base/{BASE}/pairing"), "OFF")
        self.assertIn(f"homeassistant/sensor/gigaset_base_{BASE}_last_paired/config", found)

    def test_alarm_seeded_off_outside_away(self) -> None:
        mqtt = bridge()
        mqtt.announce_base(BASE, "home")
        self.assertEqual(last_value(mqtt, f"gigaset/base/{BASE}/alarm"), "OFF")

    def test_alarm_not_seeded_in_away(self) -> None:
        mqtt = bridge()
        mqtt.announce_base(BASE, "away")
        self.assertIsNone(last_value(mqtt, f"gigaset/base/{BASE}/alarm"))

    def test_pairing_state_is_seeded_once(self) -> None:
        mqtt = bridge()
        mqtt.announce_base(BASE, "home")
        mqtt.set_pairing(BASE, True)
        mqtt.announce_base(BASE, "home")
        self.assertEqual(last_value(mqtt, f"gigaset/base/{BASE}/pairing"), "ON")

    def test_note_paired(self) -> None:
        mqtt = bridge()
        mqtt.note_paired(BASE, "ws02", "025bcab723", 1700000000)
        document = json.loads(last_value(mqtt, f"gigaset/base/{BASE}/last_paired"))
        self.assertEqual(document["name"], "Gigaset Window sensor 025bcab723")
        self.assertEqual(document["device_type"], "ws02")


class SirenPatternTests(unittest.TestCase):
    def test_legacy_pattern_name_is_mapped(self) -> None:
        calls = []
        mqtt = bridge(lambda *args: calls.append(args))
        mqtt._on_message(
            None,
            None,
            SimpleNamespace(
                topic="gigaset/is01/0300000001/command",
                payload=b"pattern_zvonek",
                retain=False,
            ),
        )
        self.assertEqual(calls[0][0], "pattern_doorbell")
        self.assertEqual(last_value(mqtt, "gigaset/is01/0300000001/pattern"), "doorbell")

    def test_all_pattern_actions_exist(self) -> None:
        for name in list(gateway.SIREN_PATTERNS) + list(gateway.SIREN_PATTERN_ALIASES):
            self.assertIn(f"pattern_{name}", gateway.CONTROL_ACTIONS)
            self.assertIn(f"pattern_{name}", gateway.CONTROL_ACTIONS_NEEDING_DEVICE)


class PlugCommandTopicTests(unittest.TestCase):
    def _send(self, payload: bytes):
        calls = []
        mqtt = bridge(lambda *args: calls.append(args))
        mqtt._on_message(
            None,
            None,
            SimpleNamespace(
                topic="gigaset/sp01/02d5244cbe/command", payload=payload, retain=False
            ),
        )
        return mqtt, calls

    def test_forget_button_on_plug_is_not_a_switch_command(self) -> None:
        mqtt, calls = self._send(b"forget")
        self.assertEqual(calls, [("forget", "sp01", "02d5244cbe", "")])
        self.assertIsNone(last_value(mqtt, "gigaset/sp01/02d5244cbe/state"))

    def test_on_payload_still_switches(self) -> None:
        _mqtt, calls = self._send(b"on")
        self.assertEqual(calls[0][0], "plug_on")


class PairingWindowTests(unittest.TestCase):
    def test_window(self) -> None:
        import time

        fake = SimpleNamespace(pairing_until={})
        self.assertFalse(gateway.Gateway.pairing_open(fake, BASE))
        fake.pairing_until[BASE] = time.time() + 60
        self.assertTrue(gateway.Gateway.pairing_open(fake, BASE))
        self.assertFalse(gateway.Gateway.pairing_open(fake, "other"))
        fake.pairing_until = {"": time.time() + 60}
        self.assertTrue(gateway.Gateway.pairing_open(fake, BASE))
        fake.pairing_until = {BASE: time.time() - 1}
        self.assertFalse(gateway.Gateway.pairing_open(fake, BASE))


class CleanupForgetTests(unittest.TestCase):
    def test_cleanup_forgets_only_listed_devices(self) -> None:
        import threading

        forgotten = []
        fake = SimpleNamespace(
            lock=threading.Lock(),
            state={"cl01/0355533e07": {}, "ts01/02ebb58d20": {}, "sp01/02d5244cbe": {}},
            _forget_device=lambda t, i: forgotten.append((t, i)),
        )
        gateway.Gateway._forget_cleaned_devices(fake, "02ebb58d20;02d5244cbe;0000000000")
        self.assertEqual(
            sorted(forgotten), [("sp01", "02d5244cbe"), ("ts01", "02ebb58d20")]
        )


class ModelNameTests(unittest.TestCase):
    def test_legacy_types_have_names(self) -> None:
        self.assertEqual(gateway.DEVICE_NAMES["sd01"], "Gigaset Smoke detector")
        self.assertEqual(gateway.DEVICE_NAMES["ps01"], "Gigaset Motion detector")


class ActivityLogTests(unittest.TestCase):
    def test_activity_is_published_for_announced_base(self) -> None:
        mqtt = bridge()
        mqtt.log_activity("vor der Base")
        mqtt.announce_base(BASE, "home")
        self.assertIn(
            f"homeassistant/sensor/gigaset_base_{BASE}_activity/config", configs(mqtt)
        )
        mqtt.log_activity("Neues Gerät angelernt: Klimasensor 0355533e07.", "success", "0355533e07")
        document = json.loads(last_value(mqtt, f"gigaset/base/{BASE}/activity"))
        self.assertEqual(document["text"], "Neues Gerät angelernt: Klimasensor 0355533e07.")
        self.assertEqual(document["level"], "success")
        self.assertEqual(
            [entry["text"] for entry in document["entries"]],
            ["Neues Gerät angelernt: Klimasensor 0355533e07.", "vor der Base"],
        )
        self.assertEqual(document["entries"][0]["device"], "0355533e07")

    def test_activity_is_capped(self) -> None:
        mqtt = bridge()
        mqtt.announce_base(BASE, "home")
        for number in range(gateway.ACTIVITY_LIMIT + 5):
            mqtt.log_activity(f"Eintrag {number}")
        document = json.loads(last_value(mqtt, f"gigaset/base/{BASE}/activity"))
        self.assertEqual(len(document["entries"]), gateway.ACTIVITY_LIMIT)

    def test_last_seen_sensor(self) -> None:
        mqtt = bridge()
        mqtt.publish_event(
            {"device_type": "is01", "device_id": "0300000001", "sink": "ver", "payload": "1"},
            BASE,
        )
        seen = configs(mqtt)["homeassistant/sensor/gigaset_is01_0300000001_last_seen/config"]
        self.assertEqual(seen["device_class"], "timestamp")
        mqtt.remove_device("gigaset/is01/0300000001", "gigaset_is01_0300000001")
        cleared = {topic for topic, payload, _r in mqtt.client.published if payload == ""}
        self.assertIn("homeassistant/sensor/gigaset_is01_0300000001_last_seen/config", cleared)
        self.assertIn("gigaset/is01/0300000001/last_seen", cleared)


class DeviceActivityTests(unittest.TestCase):
    def _fake(self):
        lines = []
        mqtt = SimpleNamespace(
            log_activity=lambda text, level="info", device="": lines.append((text, level)),
            note_seen=lambda *_args: None,
        )
        return SimpleNamespace(mqtt=mqtt, activity_seen={}), lines

    def _event(self, payload="ok"):
        return {"device_type": "cl01", "device_id": "0355533e07", "payload": payload}

    def test_paired_seen_and_throttled(self) -> None:
        fake, lines = self._fake()
        run = gateway.Gateway._device_activity
        run(fake, self._event(), "cl01/0355533e07", True)
        run(fake, self._event(), "cl01/0355533e07", False)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0][1], "success")
        self.assertIn("Neues Gerät angelernt: Klimasensor 0355533e07", lines[0][0])
        fake.activity_seen["cl01/0355533e07"] -= gateway.ACTIVITY_SEEN_INTERVAL + 60
        run(fake, self._event(), "cl01/0355533e07", False)
        self.assertIn("meldet sich wieder", lines[-1][0])

    def test_unpaired(self) -> None:
        fake, lines = self._fake()
        gateway.Gateway._device_activity(fake, self._event("deleted"), "cl01/0355533e07", False)
        self.assertEqual(lines, [("Klimasensor 0355533e07 wurde von der Base abgemeldet.", "success")])


class CreFeedbackTests(unittest.TestCase):
    def _fake(self, pairing_until):
        lines, pairing = [], []
        mqtt = SimpleNamespace(
            log_activity=lambda text, level="info", device="": lines.append((text, level)),
            set_pairing=lambda base, active: pairing.append((base, active)),
        )
        fake = SimpleNamespace(
            mqtt=mqtt, pairing_until=pairing_until, base_name=lambda _peer: BASE
        )
        return fake, lines, pairing

    def test_window_open(self) -> None:
        fake, lines, _pairing = self._fake({})
        gateway.Gateway._cre_feedback(fake, "gwctl parovaci okno se zavre za 600 s", "192.168.178.172")
        self.assertEqual(lines[0][1], "success")
        self.assertIn("10 min", lines[0][0])

    def test_window_expired_without_device(self) -> None:
        fake, lines, pairing = self._fake({BASE: 0.0})
        gateway.Gateway._cre_feedback(fake, "gwctl auto-pairoff [Sent JSON object]", "192.168.178.172")
        self.assertEqual(lines[0][1], "warning")
        self.assertEqual(pairing, [(BASE, False)])

    def test_auto_pairoff_after_stop_is_silent(self) -> None:
        fake, lines, _pairing = self._fake({})
        gateway.Gateway._cre_feedback(fake, "gwctl auto-pairoff [x]", "192.168.178.172")
        self.assertEqual(lines, [])


class HeatingValveTests(unittest.TestCase):
    SAMPLE = "ok;2113;2100;2370,2855,2955;0,2920;0,0;71"

    def test_valve_switch_discovery(self) -> None:
        mqtt = bridge()
        mqtt.publish_event(
            {"device_type": "ts01", "device_id": "02ebb2eee0", "sink": "state", "payload": self.SAMPLE},
            BASE,
        )
        valve = configs(mqtt)["homeassistant/switch/gigaset_ts01_02ebb2eee0_heating_valve/config"]
        self.assertEqual(valve["state_topic"], "gigaset/ts01/02ebb2eee0/setpoint")
        self.assertEqual(valve["command_topic"], "gigaset/ts01/02ebb2eee0/valve/set")
        self.assertEqual(
            valve["value_template"], "{{ 'ON' if value | float(0) >= 25 else ('OFF' if value | float(0) <= 5.5 else 'None') }}"
        )

    def _press(self, payload: bytes):
        calls = []
        mqtt = bridge(lambda *args: calls.append(args))
        mqtt._on_message(
            None,
            None,
            SimpleNamespace(topic="gigaset/ts01/02ebb2eee0/valve/set", payload=payload, retain=False),
        )
        return mqtt, calls

    def test_valve_on_and_off_set_extreme_targets(self) -> None:
        mqtt, calls = self._press(b"ON")
        self.assertEqual(calls, [("thermostat_setpoint", "ts01", "02ebb2eee0", "", "30")])
        self.assertEqual(last_value(mqtt, "gigaset/ts01/02ebb2eee0/setpoint"), "30.00")
        _mqtt, calls = self._press(b"OFF")
        self.assertEqual(calls[0][4], "5")

    def test_repeated_valve_command_is_not_resent(self) -> None:
        calls = []
        mqtt = bridge(lambda *args: calls.append(args))
        message = SimpleNamespace(
            topic="gigaset/ts01/02ebb2eee0/valve/set", payload=b"ON", retain=False
        )
        mqtt._on_message(None, None, message)
        mqtt._on_message(None, None, message)
        self.assertEqual(len(calls), 1)
        mqtt._on_message(
            None, None, SimpleNamespace(topic=message.topic, payload=b"OFF", retain=False)
        )
        self.assertEqual(len(calls), 2)


class RoomTemperatureTests(unittest.TestCase):
    def test_command_text(self) -> None:
        self.assertEqual(gateway.ts01_room_temperature_command("21.1"), "set=extemp,rule,2110")
        self.assertEqual(gateway.ts01_room_temperature_command("19.95"), "set=extemp,rule,1995")
        self.assertEqual(gateway.ts01_room_temperature_command("-3"), "set=extemp,rule,0")
        self.assertEqual(gateway.ts01_room_temperature_command("off"), "set=extemp,rule,off")
        for bad in ("41", "abc", "21;cal", "1e3"):
            with self.assertRaises(ValueError):
                gateway.ts01_room_temperature_command(bad)

    def test_discovery_and_mqtt_command(self) -> None:
        calls = []
        mqtt = bridge(lambda *args: calls.append(args))
        mqtt.publish_event(
            {"device_type": "ts01", "device_id": "02ebb2eee0", "sink": "state",
             "payload": HeatingValveTests.SAMPLE},
            BASE,
        )
        found = configs(mqtt)
        number = found["homeassistant/number/gigaset_ts01_02ebb2eee0_room_temperature/config"]
        button = found["homeassistant/button/gigaset_ts01_02ebb2eee0_own_sensor/config"]
        topic = "gigaset/ts01/02ebb2eee0/room_temperature/set"
        self.assertEqual(number["command_topic"], topic)
        self.assertEqual(button["command_topic"], topic)
        self.assertEqual(button["payload_press"], "off")
        mqtt._on_message(None, None, SimpleNamespace(topic=topic, payload=b"20.5", retain=False))
        self.assertEqual(
            calls, [("thermostat_room_temperature", "ts01", "02ebb2eee0", "", "set=extemp,rule,2050")]
        )
        request = gateway.normalize_control_request(
            {"id": "x", "action": "thermostat_room_temperature", "device_type": "ts01",
             "device_id": "02ebb2eee0", "command": "set=extemp,rule,2050"}
        )
        self.assertEqual(
            gateway.control_poll_line(request),
            "endnode|x/thermostat_room_temperature|set=extemp,rule,2050|02ebb2eee0|ts01",
        )


class ActivityLabelTests(unittest.TestCase):
    def test_every_control_action_has_a_german_label(self) -> None:
        for action in gateway.CONTROL_ACTIONS:
            self.assertNotEqual(gateway.activity_action(action), action, action)

    def test_pattern_labels(self) -> None:
        self.assertEqual(gateway.activity_action("pattern_doorbell"), "Tonmuster Türklingel")
        self.assertEqual(gateway.activity_action("pattern_zvonek"), "Tonmuster Türklingel")


if __name__ == "__main__":
    unittest.main()


class RejectedCommandTextTest(unittest.TestCase):
    def test_extemp_for_unknown_thermostat(self):
        body = (
            '{ "type": "endnode", "operation": "set=extemp,rule,1950", '
            '"id": "02ebab8370", "timestamp": 1, "seq_number": 2 }'
        )
        text, device, key = gateway.rejected_command_text(body, {})
        self.assertEqual(device, "02ebab8370")
        self.assertIn("Gerät 02ebab8370", text)
        self.assertIn("Raumtemperatur", text)
        self.assertIn("unbekannt", text)
        # A new temperature is still the same command.
        other = body.replace("1950", "1940")
        self.assertEqual(gateway.rejected_command_text(other, {})[2], key)

    def test_known_device_is_named(self):
        body = '{"operation": "set=foo,1", "id": "02ebb2eee0"}'
        text, _, _ = gateway.rejected_command_text(body, {"02ebb2eee0": "ts01"})
        self.assertTrue(text.startswith("Thermostat 02ebb2eee0 hat"), text)
        self.assertNotIn("unbekannt", text)

    def test_not_json(self):
        text, device, _ = gateway.rejected_command_text("garbage", {})
        self.assertEqual(device, "")
        self.assertIn("garbage", text)
