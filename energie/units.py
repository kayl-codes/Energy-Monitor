# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Einheit und Art eines Eingangs für die Vorschlagslisten in den Quellen.

Konnektoren melden ihre Einheit selbst. Bei Eingängen ohne Einheit (Push aus Home Assistant,
JSON-Werte ohne Einheit) wird sie aus den Namensbestandteilen geschätzt. Passt nichts, bleibt die
Einheit leer, und der Eingang steht in jeder Liste.
"""

import re

WORD = re.compile(r"[a-z0-9]+")
WORD_UNITS = {
    **dict.fromkeys(("percentage", "percent", "soc", "prozent", "ladestand"), "%"),
    **dict.fromkeys(("kwh", "energy", "zaehlerstand"), "kWh"),
    **dict.fromkeys(("power", "inout", "leistung"), "W"),
}


def guess_unit(entity):
    """Einheit aus dem Namen ('sensor.pv_power' → 'W'); leer, wenn nichts passt.

    Das letzte passende Wort zählt: Home Assistant hängt die Messgröße hinten an
    ('sma_energy_meter_grid_power' ist eine Leistung, 'pv_energy_today' eine Energie).
    """
    unit = ""
    for word in WORD.findall(str(entity).lower()):
        unit = WORD_UNITS.get(word.rstrip("0123456789"), unit)
    return unit


def entity_hints(available, known, circuits):
    """Je Eingang {unit, channel}.

    known: Angaben der Konnektoren {Eingang: {unit, channel}}, circuits: die Eingänge der Kreise
    und Hauptphasen aus Home Assistant. Kreise gehören in keine Quelle (channel).
    """
    out = {}
    for entity in available:
        info = known[entity] if entity in known else {}
        out[entity] = {
            "unit": info.get("unit") or guess_unit(entity),
            "channel": bool(info.get("channel")) or entity in circuits,
        }
    return out
