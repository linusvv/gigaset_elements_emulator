"""Constants of the Raumheizung integration."""

from __future__ import annotations

DOMAIN = "raumheizung"
PLATFORMS = ["sensor", "switch", "select", "number"]

# Actuator kinds.  A "switch" is opened with turn_on and closed with
# turn_off (the Gigaset "Heating valve" switch); a "climate" thermostat is
# driven to its highest target to open and switched off to close (FRITZ!DECT).
KIND_SWITCH = "switch"
KIND_CLIMATE = "climate"

# Sensors of these integrations are never room sensors: our own fused value
# and the internal helper sensors of Versatile Thermostat (EMA temperature...).
IGNORED_SOURCE_PLATFORMS = {DOMAIN, "versatile_thermostat"}

# Seconds to wait after a registry change before checking whether rooms,
# sensors or valves changed; registries change in bursts.
LAYOUT_CHECK_DELAY = 10

# A valve found away from where its zone wants it is commanded again at most
# this often (seconds); a thermostat that keeps refusing is not flooded.
RECHECK_SECONDS = 900

# Seconds after start-up (or a reload) before the valves are checked once.
STARTUP_CHECK_DELAY = 30

# extra_state_attributes["role"] of every entity, so dashboards can find them.
ROLE_TEMPERATURE = "room_temperature"
ROLE_VALVES = "valves"
ROLE_METHOD = "fusion_method"
ROLE_SOURCE = "source"
ROLE_ACTUATOR = "actuator"
ROLE_REGULATOR = "regulator"
ROLE_COEF_INT = "coef_int"
ROLE_AUTO_TPI = "auto_tpi"
ROLE_ZONE_CHOICE = "zone_choice"

# Device holding the "which heating zone" choice of every area.
ZONES_DEVICE = "zones"

VTHERM_DOMAIN = "versatile_thermostat"
REGULATOR_MISSING = "missing"
