# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Home Assistant als Quelle: liest Sensor-Zustände über die REST-Schnittstelle.

Jeder Wert hat einen Namen und eine Entität (z. B. `sensor.sma_energy_meter_grid_power`) und
optional einen Faktor. Die App fragt `GET /api/states/<entität>` mit einem langlebigen
Zugriffstoken ab (HA: Profil → Sicherheit → Langlebige Zugriffstokens). Das passt für alle, die
Home Assistant behalten und die Messwerte von dort holen wollen, statt sie per Push zu bekommen.
"""

import json
import re
import urllib.error
import urllib.request
from urllib.parse import quote

from .base import Connector, ConnectorError, finite_number, register
from .http_json import UNIT_MAX, clean_signal, clean_url

TIMEOUT_S = 5
MAX_BYTES = 1_000_000
MAX_SIGNALS = 40
TOKEN_MAX = 1000
ENTITY = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
UNKNOWN_STATES = ("unavailable", "unknown", "none", "")
UNAUTHORIZED, NOT_FOUND = 401, 404


@register
class HomeAssistantConnector(Connector):
    type = "homeassistant"
    category = "hub"
    label = "Home Assistant (REST)"
    description = (
        "Liest Sensoren aus Home Assistant. Pro Wert einen Namen und die Entität eintragen, z. B. "
        "sensor.sma_energy_meter_grid_power. Dazu ein langlebiges Zugriffstoken aus dem Profil in "
        "Home Assistant. Der Wert wird so übernommen, wie HA ihn meldet (Vorzeichen und Einheit "
        "bleiben, der Faktor rechnet z. B. kW in W um)."
    )
    fields = (
        {
            "key": "url",
            "label": "Adresse von Home Assistant",
            "kind": "text",
            "required": True,
            "placeholder": "http://homeassistant.local:8123",  # NOSONAR S5332: nur Beispiel, HA im Heimnetz läuft meist ohne TLS
        },
        {
            "key": "token",
            "label": "Langlebiges Zugriffstoken",
            "kind": "password",
            "required": True,
            "help": "In Home Assistant: Profil → Sicherheit → Langlebige Zugriffstokens → Token erstellen.",
        },
        {
            "key": "signals",
            "label": "Werte",
            "kind": "signals",
            "path_label": "Entität",
            "path_placeholder": "z. B. sensor.sma_energy_meter_grid_power",
            "help": "Eine Entität je Zeile. Faktor 1 lässt den Wert unverändert.",
        },
    )

    @classmethod
    def clean(cls, config):
        config = config if isinstance(config, dict) else {}
        token = str(config.get("token") or "").strip()
        if not token:
            raise ValueError("Zugriffstoken fehlt")
        raw_signals = config.get("signals")
        if (
            not isinstance(raw_signals, list)
            or not 1 <= len(raw_signals) <= MAX_SIGNALS
        ):
            raise ValueError(f"Mindestens 1, höchstens {MAX_SIGNALS} Werte eintragen")
        signals, seen = [], set()
        for raw in raw_signals:
            signal = clean_signal(raw, seen)
            signal["path"] = signal["path"].lower()
            if not ENTITY.match(signal["path"]):
                raise ValueError(
                    f"Wert '{signal['name']}': Entität wie sensor.name erwartet"
                )
            seen.add(signal["name"])
            signals.append(signal)
        return {
            "url": clean_url(config.get("url")).rstrip("/"),
            "token": token[:TOKEN_MAX],
            "signals": signals,
        }

    def __init__(self, config):
        super().__init__(config)
        self._units = {}  # von HA gemeldete Einheit je Wertname

    def unit(self, name):
        """Eingetragene Einheit; ohne sie die von HA gemeldete, solange der Faktor 1 ist."""
        for signal in self.config["signals"]:
            if signal["name"] == name:
                if signal.get("unit"):
                    return signal["unit"]
                return self._units.get(name, "") if signal["factor"] == 1 else ""
        return ""

    def _state(self, entity):
        """(Zustandstext, Einheit) einer Entität; (None, "") wenn HA sie nicht kennt."""
        req = urllib.request.Request(
            f"{self.config['url']}/api/states/{quote(entity)}",
            headers={"Authorization": f"Bearer {self.config['token']}"},
        )
        try:
            with urllib.request.urlopen(
                req, timeout=TIMEOUT_S
            ) as resp:  # NOSONAR S5144: Adresse ist Teil der Einstellung, nur Heimnetz
                body = resp.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == NOT_FOUND:
                return None, ""
            if exc.code == UNAUTHORIZED:
                raise ConnectorError(
                    "Home Assistant lehnt das Token ab (Token prüfen)"
                ) from exc
            raise ConnectorError(
                f"Home Assistant antwortet mit HTTP {exc.code}"
            ) from exc
        except (OSError, ValueError) as exc:
            raise ConnectorError(f"Keine Verbindung: {exc}") from exc
        try:
            data = json.loads(body)
        except ValueError as exc:
            raise ConnectorError("Die Antwort ist kein JSON") from exc
        if not isinstance(data, dict):
            return None, ""
        attributes = data.get("attributes")
        unit = (
            attributes.get("unit_of_measurement")
            if isinstance(attributes, dict)
            else None
        )
        return str(data.get("state")), str(unit or "")[:UNIT_MAX]

    def read(self):
        values, problems = {}, {}
        for signal in self.config["signals"]:
            name, entity = signal["name"], signal["path"]
            state, unit = self._state(entity)
            if unit:
                self._units[name] = unit
            if state is None:
                values[name], problems[name] = None, f"'{entity}' nicht gefunden"
            elif state.strip().lower() in UNKNOWN_STATES:
                values[name], problems[name] = None, f"'{entity}' ist {state}"
            elif (number := finite_number(state)) is None:
                values[name], problems[name] = None, f"keine Zahl: {state[:40]}"
            else:
                values[name] = number * signal["factor"]
        if all(v is None for v in values.values()):
            raise ConnectorError(next(iter(problems.values())))
        return values, problems
