"""Ring-Modelle nachrüsten.

Home Assistant bringt für die Ring-Integration noch ring_doorbell 0.9.14 mit.
Diese Version kennt einige neuere Geräte nicht und behandelt sie als
„Unknown …“: ohne Klingel-, Bewegungs- und Akku-Entitäten. Die neuere
Bibliothek (ab 0.10/0.11) kennt sie bereits.

Diese Integration trägt die fehlenden Modellkennungen beim Laden in die
Listen der Bibliothek ein. Danach legt die normale Ring-Integration die
Entitäten selbst an (z. B. event.<klingel>_klingeln). Ist die Ring-Integration
beim Eintragen schon geladen, wird sie nach dem HA-Start einmal neu geladen.

Sobald HA eine Bibliothek mitbringt, die die Modelle kennt, tut die
Integration nichts mehr und kann entfernt werden.

Einrichtung: in configuration.yaml die Zeile `ring_modelle:` eintragen.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, Event, HomeAssistant
from homeassistant.helpers.typing import ConfigType

_LOGGER = logging.getLogger(__name__)

DOMAIN = "ring_modelle"

# Modellkennung (kind) -> Liste in ring_doorbell.const, in die sie gehört.
# Zuordnung wie in ring_doorbell 0.11.2, angepasst auf die Listen von 0.9.14.
NACHTRAG: dict[str, str] = {
    # Battery Doorbell (2024), in 0.11: DOORBELL_BATTERY_KINDS
    "doorbell_sunray": "DOORBELL_BATTERY_KINDS",
    # Chime (2nd Gen), in 0.11: CHIME_2ND_GEN_KINDS (fehlt in 0.9.14)
    "chime_v4": "CHIME_KINDS",
    # Outdoor Cam Plus (Akku), in 0.11: OUTDOOR_CAM_PLUS_KINDS (fehlt in 0.9.14).
    # Gleiche Fähigkeiten wie die Stick Up Cam (3rd Gen): Akku, Sirene,
    # Bewegung, Video.
    "cocoa_camera_v2": "STICKUP_CAM_GEN3_KINDS",
}


def modelle_nachtragen() -> list[str]:
    """Fehlende Modellkennungen eintragen. Gibt die neu eingetragenen zurück."""
    from ring_doorbell import const  # noqa: PLC0415

    bekannt = {
        kind
        for name, wert in vars(const).items()
        if name.endswith("_KINDS") and isinstance(wert, list)
        for kind in wert
    }
    neu: list[str] = []
    for kind, listenname in NACHTRAG.items():
        if kind in bekannt:
            continue
        liste = getattr(const, listenname, None)
        if not isinstance(liste, list):
            _LOGGER.warning(
                "ring_doorbell hat keine Liste %s, %s wird nicht eingetragen",
                listenname,
                kind,
            )
            continue
        # In der Liste selbst ändern: doorbot.py, stickup_cam.py und chime.py
        # haben dieselben Listenobjekte importiert.
        liste.append(kind)
        neu.append(kind)
    return neu


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Modelle eintragen und Ring bei Bedarf neu laden."""
    ring_stand = {
        entry.entry_id: entry.state for entry in hass.config_entries.async_entries("ring")
    }
    neu = await hass.async_add_executor_job(modelle_nachtragen)
    if not neu:
        _LOGGER.info("Ring-Bibliothek kennt alle Modelle, nichts nachzutragen")
        return True
    _LOGGER.info("Ring-Modelle nachgetragen: %s", ", ".join(neu))

    # Ring wurde schon (teilweise) eingerichtet, bevor die Modelle bekannt
    # waren: nach dem Start neu laden, damit die Entitäten entstehen.
    neu_laden = [
        entry_id
        for entry_id, state in ring_stand.items()
        if state is not ConfigEntryState.NOT_LOADED
    ]
    if not neu_laden:
        return True

    async def _ring_neu_laden(_event: Event | None = None) -> None:
        for entry_id in neu_laden:
            _LOGGER.info("Ring-Integration wird neu geladen")
            await hass.config_entries.async_reload(entry_id)

    if hass.state is CoreState.running:
        hass.async_create_task(_ring_neu_laden())
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _ring_neu_laden)
    return True
