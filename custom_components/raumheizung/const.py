"""Constants of the Raumheizung integration."""

from __future__ import annotations

DOMAIN = "raumheizung"
PLATFORMS = ["climate", "sensor", "switch", "select", "number"]

# Actuator kinds.  A "switch" is the Gigaset "Heating valve" switch (its
# thermostat's climate entity carries the target); a "climate" thermostat is
# driven through its own climate entity (FRITZ!DECT).
KIND_SWITCH = "switch"
KIND_CLIMATE = "climate"

# Sensors of these integrations are never room sensors or windows: our own
# entities and the helpers of Versatile Thermostat (EMA temperature, window
# state...), should it still be installed.
IGNORED_SOURCE_PLATFORMS = {DOMAIN, "versatile_thermostat"}

# Sensors of a FRITZ!DECT thermostat that hold targets, not readings.
FRITZ_SETPOINT_SUFFIXES = ("_comfort_temperature", "_eco_temperature", "_nextchange_temperature")

# Where the times of a zone come from.  "fritzbox": the zone follows the
# FRITZ!Box schedule of its FRITZ!DECT thermostats (comfort/eco at each
# switching time, with the FRITZ!Box temperatures); "own": only what is set
# in Home Assistant (by hand, a Fluvy heating schedule, automations).
SCHEDULE_FRITZ = "fritzbox"
SCHEDULE_OWN = "own"

# binary_sensor device classes that count as a window of the zone.
WINDOW_DEVICE_CLASSES = {"window", "door", "opening", "garage_door"}

# Seconds to wait after a registry change before checking whether rooms,
# sensors or valves changed; registries change in bursts.
LAYOUT_CHECK_DELAY = 10

# A valve found away from where its zone wants it is commanded again at most
# this often (seconds); a thermostat that keeps refusing is not flooded.
RECHECK_SECONDS = 900

# Seconds after start-up (or a reload) before the valves are checked once.
STARTUP_CHECK_DELAY = 30

# Every thermostat gets the zone's target and the zone's room temperature and
# moves its valve in small steps by itself.  The room temperature is sent when
# it moved by ROOM_TEMPERATURE_STEP, at most every ROOM_TEMPERATURE_MIN_INTERVAL
# seconds, and in any case every ROOM_TEMPERATURE_REFRESH seconds so the
# thermostat never regulates on a stale value.
ROOM_TEMPERATURE_STEP = 0.2
ROOM_TEMPERATURE_MIN_INTERVAL = 300
ROOM_TEMPERATURE_REFRESH = 900

# Window detection.  A window sensor must report open for WINDOW_OPEN_DELAY
# seconds before the valves close (a door walked through changes nothing);
# heating resumes WINDOW_CLOSE_DELAY seconds after the last one closed.
WINDOW_OPEN_DELAY = 30
WINDOW_CLOSE_DELAY = 30
# Without (or besides) sensors: a room temperature falling faster than
# AUTO_WINDOW_SLOPE °C per hour, over at least AUTO_WINDOW_MIN_SPAN seconds of
# readings from the last AUTO_WINDOW_SPAN seconds, counts as an open window.
# It ends when the temperature stops falling, at the latest after
# AUTO_WINDOW_MAX_DURATION seconds.
AUTO_WINDOW_SLOPE = 3.0
AUTO_WINDOW_SPAN = 900
AUTO_WINDOW_MIN_SPAN = 240
AUTO_WINDOW_MAX_DURATION = 1800

# Target range of a zone.
MIN_TEMP = 5.0
MAX_TEMP = 30.0
DEFAULT_TARGET = 20.0

# Presets and their default temperatures; each one is a number entity.
PRESET_DEFAULTS = {
    "comfort": 20.0,
    "eco": 18.0,
    "away": 16.0,
    "frost": 7.0,
    "boost": 23.0,
}

# extra_state_attributes["role"] of every entity, so dashboards can find them.
ROLE_CLIMATE = "climate"
ROLE_TEMPERATURE = "room_temperature"
ROLE_METHOD = "fusion_method"
ROLE_SOURCE = "source"
ROLE_ACTUATOR = "actuator"
ROLE_WINDOW = "window"
ROLE_AUTO_WINDOW = "auto_window"
ROLE_PRESET = "preset"
ROLE_SCHEDULE = "schedule"
ROLE_ZONE_CHOICE = "zone_choice"

# Device holding the "which heating zone" choice of every area.
ZONES_DEVICE = "zones"
