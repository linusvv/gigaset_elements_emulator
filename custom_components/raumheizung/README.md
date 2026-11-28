# Raumheizung

A small Home Assistant integration that turns every area with a heating
valve into one "room" device, made for running Versatile Thermostat (VTherm)
with sensors and valves that can be chosen on a dashboard.

Per room it creates:

| Entity | What it does |
| --- | --- |
| *Raumtemperatur* | The room temperature fused from the room's temperature sensors (mean, median, min or max), with every reading as attributes. |
| *Sensoren kombinieren* | How the sensors are combined. |
| one switch per temperature sensor | Whether it counts. Sensors built into a valve (a FRITZ!DECT thermostat) start switched off. |
| *Heizventile* | Opens or closes all valves of the room. This is the heater of the room's VTherm. |
| *Ventilsteuerung* | *Auf/Zu* or *Stufenlos*, see below. |
| one switch per valve | Whether the room drives it. |
| *Regler* | The VTherm that uses *Heizventile*, found automatically. |
| *Regelstärke (coef_int)*, *Auto-TPI* | TPI settings of that VTherm, through its own services. |

Valves it knows:

- Gigaset thermostats (`ts01`) found by the *Heating valve* switch of the
  Gigaset elements local gateway 1.0.73+. A Gigaset thermostat has no
  off: it gets 5 °C to close and 30 °C to open, sent to its climate entity.

Where a valve is comes from its thermostat's target: the highest is open,
the lowest (or off) closed, anything else (set by hand on the device) is
neither, and the valve gets the zone's command. A valve that drifts from
what its zone wants is put back, at most every 15 minutes.
- FRITZ!DECT thermostats (`fritzbox` integration): open = highest target,
  close = off. Not tested on hardware yet.

Rooms, sensors and valves follow the areas: give a device an area and it
joins that room about 10 seconds later.

## Valve control

*Auf/Zu (Versatile Thermostat)*, the default: VTherm switches *Heizventile*
in TPI cycles and every valve goes fully open (30 °C) and closed (5 °C).
Each cycle runs the motor of every thermostat twice.

*Stufenlos (Thermostate regeln)*: every Gigaset thermostat of the zone gets
the VTherm's target and the zone's *Raumtemperatur* (gateway 1.0.77+) and
regulates its valve in small steps by itself, on the room temperature
instead of its own sensor next to the radiator. VTherm still sets the target
(presets, window detection, off); its on/off cycles are ignored. The room
temperature is sent when it moved by 0.2 °C (at most every 5 minutes) and at
least every 15 minutes; a valve left out of the zone, and every valve while
VTherm is off, is closed at 5 °C. Switching back to *Auf/Zu* hands each
thermostat back to its own sensor. A FRITZ!DECT thermostat gets the target
and regulates on its own sensor.

## Heating zones

Every area with a valve starts as its own heating zone. The device
*Heizzonen* has one choice per area (every area with a valve or a
temperature sensor): *Eigene Heizzone*, *Zu <Raum>* to join that room's
zone, or *Keine Heizzone*. A zone then uses the sensors and valves of all
its rooms. Its entities keep the key of the room the others joined, so a
Versatile Thermostat made for that room keeps working.

## Setup

1. Copy `custom_components/raumheizung` to Home Assistant's
   `config/custom_components/` (or add this repository to HACS as a custom
   integration) and restart.
2. Settings → Devices & services → Add integration → **Raumheizung**.
3. Per room, add a Versatile Thermostat of type *Thermostat an einem
   Schalter* with the room's *Raumtemperatur* as temperature sensor and its
   *Heizventile* as the switch, TPI, a 60–120 min cycle and no keep-alive.
