# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Grundlage der Konnektoren: Jeder Typ übersetzt ein Gerät oder eine API in Messwerte.

Ein Konnektor liefert ausschließlich benannte Zahlen (Leistung in W, Ladestand in %). Die App
kennt nur diese Form, alles Gerätespezifische bleibt im Konnektor. Eine Instanz heißt z. B.
`shelly1`, ihre Werte erscheinen in den Quellen als `shelly1:<wert>`.
"""

import math
import re

SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
SIGNAL = re.compile(r"^[a-z0-9_]{1,32}$")
HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,98}[A-Za-z0-9])?(:\d{1,5})?$")

TYPES = {}

# Vorfilter bei der Typwahl: Schlüssel → Anzeigename (Reihenfolge wie in der Oberfläche)
CATEGORIES = {
    "inverter": "Wechselrichter",
    "battery": "Batterie",
    "meter": "Energy Meter",
    "device": "Gerät",
    "hub": "Smart-Home-Zentrale",
}


class ConnectorError(Exception):
    """Verbindung oder Antwort unbrauchbar; der Text geht an die Oberfläche."""


class Connector:
    """Basisklasse. Unterklassen setzen type, label, description und fields."""

    type = ""
    category = "device"  # Schlüssel aus CATEGORIES
    provides_channels = (
        False  # True: liefert die Kreise und Hauptphasen (Werte c01…, main_l1…)
    )
    label = ""
    description = ""
    fields = ()  # Formularfelder: {key, label, kind (text|password|signals), required, help, placeholder}

    def __init__(self, config):
        self.config = config

    @classmethod
    def clean(cls, config):
        """Prüft und normalisiert die Einstellungen; wirft ValueError mit lesbarem Text."""
        raise NotImplementedError

    def read(self):
        """(werte, probleme): werte = {name: Zahl oder None}, probleme = {name: Text}.

        Wirft ConnectorError, wenn das Gerät gar nicht antwortet.
        """
        raise NotImplementedError

    def unit(self, _name):
        """Einheit eines Werts für die Anzeige (W, %, Hz …); leer, wenn unbekannt."""
        return ""

    @classmethod
    def secret_keys(cls):
        return [f["key"] for f in cls.fields if f.get("kind") == "password"]


def register(cls):
    """Klassendekorator: macht den Typ in der Oberfläche und im Manager bekannt."""
    TYPES[cls.type] = cls
    return cls


def type_infos():
    return [
        {
            "type": cls.type,
            "category": cls.category,
            "label": cls.label,
            "description": cls.description,
            "fields": list(cls.fields),
        }
        for cls in TYPES.values()
    ]


def finite_number(value):
    """Zahl aus Zahl oder Text (auch mit Komma); None bei allem anderen."""
    if isinstance(value, bool):
        return None
    try:
        number = (
            float(str(value).replace(",", "."))
            if isinstance(value, str)
            else float(value)
        )
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def clean_host(raw, example):
    """Rechnername oder IP mit optionalem Port; ein vorangestelltes http:// wird entfernt."""
    host = str(raw or "").strip().removeprefix("http://").rstrip("/")
    if not HOST.match(host):
        raise ValueError(f"Adresse: Rechnername oder IP, z. B. {example}")
    return host
