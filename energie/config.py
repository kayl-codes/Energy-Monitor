# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Konfiguration: Standardkanäle des Vue 3 und Laden der config.json."""

import json
import logging
import os
import re

from .flows import METER_STORE_KEYS, SOURCE_KEYS
from .i18n import fmt

LOG = logging.getLogger("energie")

HOLIDAY_STATES = (
    "BW", "BY", "BE", "BB", "HB", "HH", "HE", "MV",
    "NI", "NW", "RP", "SL", "SN", "ST", "SH", "TH",
)  # fmt: skip

PHASES = ("L1", "L2", "L3")

# Kreisnummern und Namen aus der Emporia-Integration in Home Assistant
CIRCUIT_NAMES = {
    1: "#01 Schlafzimmer",
    2: "#02 Bad",
    3: "#03 Wäscheraum",
    4: "#04 Büro",
    5: "#05 Flur/WC/Dach",
    6: "#06 Wohnzimmer",
    7: "#07.1 Küche SD",
    8: "#07.2 GS / BO",
    9: "#08 Aussen",
    10: "#09 Garage",
    11: "#11 Klima L3",
    12: "#12 Klima L1 (Reserve)",
    13: "#13 Klima L2 (Reserve)",
    14: "#14 Rolladen",
    15: "#15 Comexio",
    16: "#16 Licht",
}

# Phasen-Zuordnung der Kreise aus den HA-Labels "Phase L1/L2/L3" (Gerät Emporia Vue 3)
CIRCUIT_PHASES = {
    1: "L1",
    4: "L1",
    8: "L1",
    12: "L1",
    14: "L1",
    3: "L2",
    6: "L2",
    7: "L2",
    10: "L2",
    13: "L2",
    15: "L2",
    2: "L3",
    5: "L3",
    9: "L3",
    11: "L3",
    16: "L3",
}

DEFAULTS = {
    "source": "sim",
    "poll_seconds": 5,
    "port": 8080,
    "db_path": "energie.db",
    "backup_dir": "backups",  # relativ zum Ordner der Datenbank
    "default_price": 0.30,
    "retention_days": 35,
    "ha_url": "http://homeassistant.local:8123",  # NOSONAR S5332: HA läuft im lokalen Netz ohne TLS, bewusst
    "ha_token_env": "HA_TOKEN",
    # nur einschalten, wenn ein Proxy auf diesem Rechner X-Forwarded-For selbst setzt (README)
    "trust_proxy": False,
}


# Kanal-Schlüssel dürfen nicht wie Quellen oder Gruppen aussehen: Messung und Auswertung legen sie
# in denselben Reihen ab, ein Kreis mit diesem Namen und deren Werte würden sich überschreiben.
# STORE_KEYS: Namen, unter denen die Erfassung selbst Zählerstände speichert.
STORE_KEYS = frozenset({*SOURCE_KEYS, *METER_STORE_KEYS.values()})
RESERVED_CHANNEL_KEYS = STORE_KEYS | {"house", "soc"}
GROUP_KEY = re.compile(r"g\d+", re.ASCII)


def is_reserved_key(key):
    """True für Namen, die Quellen, Zählerständen oder Gruppen gehören, und für alles, was kein
    Text ist (alte Datenbanken können eine Zeile ohne Schlüssel enthalten)."""
    if not isinstance(key, str):
        return True
    return key in RESERVED_CHANNEL_KEYS or GROUP_KEY.fullmatch(key) is not None


def check_channel_keys(channels):
    """Jeder Schlüssel nur einmal und nicht reserviert; sonst startet der Server nicht.

    Nicht Teil von `load_config`: Passwort-Reset und Datenordner-Prüfung müssen auch eine
    Konfiguration lesen können, mit der der Server nicht startet.
    """
    seen = set()
    for channel in channels:
        key = channel["key"]
        # 1 und "1" wären in der Datenbank derselbe Schlüssel
        if not isinstance(key, str):
            raise TypeError(
                fmt("Kanal-Schlüssel {} muss in Anführungszeichen stehen", key)
            )
        if key in seen:
            raise ValueError(fmt("Kanal-Schlüssel {} kommt doppelt vor", key))
        if is_reserved_key(key):
            raise ValueError(
                fmt("Kanal-Schlüssel {} ist für Quellen oder Gruppen reserviert", key)
            )
        seen.add(key)


def default_channels():
    """Drei Hauptphasen und 16 Branch-Kreise der Vue-3-Entitäten in Home Assistant."""
    mains = [
        {
            "key": f"main_{p}",
            "entity": f"sensor.emporiavue3_phase_{p}_power",
            "name": f"Hauptphase {p.upper()}",
            "kind": "main",
            "phase": p.upper(),
        }
        for p in ("l1", "l2", "l3")
    ]
    circuits = [
        {
            "key": f"c{n:02d}",
            "entity": f"sensor.emporiavue3_circuit_{n}_power",
            "name": name,
            "kind": "circuit",
            "phase": CIRCUIT_PHASES.get(n, ""),
        }
        for n, name in CIRCUIT_NAMES.items()
    ]
    return mains + circuits


def load_config(path, base_dir):
    cfg = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            cfg |= json.load(fh)
    cfg["channels"] = cfg.get("channels") or default_channels()
    if not isinstance(cfg["trust_proxy"], bool):
        # "false" in Anführungszeichen darf nicht als eingeschaltet gelten
        LOG.warning(
            "config.json: trust_proxy muss true oder false sein (ohne Anführungszeichen), "
            "gilt als false"
        )
        cfg["trust_proxy"] = False
    cfg["ha_token"] = os.environ.get(cfg["ha_token_env"], "")
    cfg["ingest_secret"] = os.environ.get(
        "ENERGIE_INGEST_SECRET", cfg.get("ingest_secret", "")
    )
    if not os.path.isabs(cfg["db_path"]):
        cfg["db_path"] = os.path.join(base_dir, cfg["db_path"])
    if not os.path.isabs(cfg["backup_dir"]):
        cfg["backup_dir"] = os.path.join(
            os.path.dirname(cfg["db_path"]), cfg["backup_dir"]
        )
    cfg["backup_dir"] = os.path.normpath(cfg["backup_dir"])
    return cfg
