# Raumheizung

A small Home Assistant integration that turns every area with a heating
valve into one heating zone with its own thermostat. Sensors, valves and
windows can be chosen on a dashboard. Nothing else is needed: no Versatile
Thermostat, no Generic Thermostat.

Per zone it creates:

| Entity | What it does |
| --- | --- |
| *Heizzone &lt;Raum&gt;* (climate) | Target, presets, on/off. Drives every valve of the zone. |
| *Raumtemperatur* | The room temperature fused from the zone's temperature sensors (mean, median, min or max), with every reading as attributes. |
| *Sensoren kombinieren* | How the sensors are combined. |
| one switch per temperature sensor | Whether it counts. Sensors built into a valve (a FRITZ!DECT thermostat) start switched off. |
| one switch per valve | Whether the zone drives it. |
| one switch per window or door contact | Whether it counts for window detection. |
| *Offene Fenster am Temperatursturz erkennen* | Window detection without contacts, see below. |
| *Komfort-*, *Eco-*, *Abwesend-*, *Frostschutz-*, *Boost-Temperatur* | The temperature of each preset. |

## How the valves are driven

Every thermostat of the zone gets the zone's target and the zone's
*Raumtemperatur* (Gigaset gateway 1.0.77+) and regulates its valve in small
steps by itself, on the room temperature instead of its own sensor next to
the radiator. Far fewer motor runs than opening and closing in cycles, so
batteries last much longer.

- The room temperature is sent when it moved by 0.2 °C (at most every
  5 minutes) and at least every 15 minutes.
- A valve left out of the zone, and every valve while the zone is off or a
  window is open, is closed at 5 °C (a Gigaset thermostat has no off).
- A thermostat whose target drifts from the zone's (set by hand on the
  device, a command lost on the radio) is put back, at most every
  15 minutes.
- A FRITZ!DECT thermostat (`fritzbox` integration) gets the target and
  regulates on its own sensor; closed is off.

## FRITZ!Box schedules

A zone with FRITZ!DECT thermostats has a *Zeitplan* choice:

- *FRITZ!Box-Zeitplan* (default): the zone follows the schedule set in the
  FRITZ!Box. At every switching time it takes over *Komfort* or *Eco*,
  with the FRITZ!Box temperatures (they become the zone's preset
  temperatures), and switches on. Anything set in between (by hand, off,
  another preset) holds until the next switching time, as on the
  FRITZ!Box itself.
- *Eigener Zeitplan (Home Assistant)*: the FRITZ!Box times are ignored; use
  a Fluvy heating schedule or automations instead.

The FRITZ!DECT open-window detection counts as a window of the zone, and
the FRITZ!Box comfort, eco and next temperatures are not offered as room
temperature sensors.

## Window detection

- **Contacts:** every `binary_sensor` with device class *window*, *door*,
  *opening* or *garage_door* in a room of the zone. Any number of them: if
  one is open for 30 seconds, the valves close; 30 seconds after the last
  one is shut, heating resumes.
- **Temperature drop:** if the room temperature falls faster than 3 °C per
  hour (over at least 4 minutes of readings), the zone counts the window as
  open until the temperature stops falling, at most 30 minutes. Can be
  switched off per zone.

The climate entity shows it in `window_open` and `window_reason`
(`sensor` or `auto`).

## Presets

*Komfort*, *Eco*, *Abwesend*, *Frostschutz* and *Boost*, each with its own
temperature entity. Setting a temperature directly (by hand or from a
heating schedule) shows the preset *Händisch*.

## Heating zones

Every area with a valve starts as its own heating zone. The device
*Heizzonen* has one choice per area (every area with a valve or a
temperature sensor): *Eigene Heizzone*, *Zu &lt;Raum&gt;* to join that room's
zone, or *Keine Heizzone*. A zone then uses the sensors, valves and windows
of all its rooms. Rooms, sensors, windows and valves follow the areas: give
a device an area and it joins about 10 seconds later.

## Setup

1. Copy `custom_components/raumheizung` to Home Assistant's
   `config/custom_components/` (or add this repository to HACS as a custom
   integration) and restart.
2. Settings → Devices & services → Add integration → **Raumheizung**.

## From 0.3 (Versatile Thermostat) to 0.4

The *Heizventile* switch, *Ventilsteuerung*, *Regler*, *Regelstärke* and
*Auto-TPI* are gone; their entities are removed on start. Delete the
Versatile Thermostats that drove the zones, and point automations and
heating schedules at the zone's new climate entity.

## From 0.4 to 0.5

Once per zone on the first start: a zone following a FRITZ!Box schedule
switches on with the FRITZ!Box preset; a zone still at the untouched 0.4
default (off, 20 °C) switches on, as its Versatile Thermostat heated
before. Before 0.5, zones without a regulator switched their FRITZ!DECT
thermostats off; they now run again.
