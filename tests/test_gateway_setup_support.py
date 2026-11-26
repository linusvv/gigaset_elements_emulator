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


if __name__ == "__main__":
    unittest.main()
