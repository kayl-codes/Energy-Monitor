# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Emporia Vue 3 mit ESPHome-Firmware (emporia-vue-local) über den eingebauten web_server.

Der Vue muss in seiner ESPHome-Konfiguration `web_server:` aktiviert haben. Der Konnektor fragt
dann jeden Sensor einzeln ab (`GET /sensor/<Anzeigename>`, Antwort `{"id": …, "value": 12.3, …}`)
und liefert die Leistungen in W unter den Namen der Kanäle der App:

- `c01` … `c16`: Kreis 1 bis 16
- `main_l1` … `main_l3`: Hauptphasen

Die Anzeigenamen der Sensoren stehen in der ESPHome-Konfiguration; die Vorgaben passen zur
Beispiel-Konfiguration „Circuit 1 Power“ und „Phase L1 Power“ und sind einstellbar.
"""

import base64
import http.client
import json
from urllib.parse import quote

from .base import Connector, ConnectorError, clean_host, finite_number, register

TIMEOUT_S = 3
MAX_BYTES = 4096  # ein Sensor ist ein paar Dutzend Byte; mehr ist keine Vue-Antwort
CIRCUITS = 16
PHASES = 3
DEFAULT_HOST = "emporiavue3.local"
CIRCUIT_PATTERN = "Circuit {n} Power"
PHASE_PATTERN = "Phase L{n} Power"
NUMBER = "{n}"
PATTERN_MAX = 60
HTTP_OK, HTTP_UNAUTHORIZED, HTTP_NOT_FOUND = 200, 401, 404


def _clean_pattern(raw, default, label):
    pattern = str(raw or "").strip() or default
    if len(pattern) > PATTERN_MAX or pattern.count(NUMBER) != 1:
        raise ValueError(f"{label}: genau ein {NUMBER} für die Nummer, z. B. {default}")
    return pattern


def sensor_names(config):
    """[(Wertname, Sensor-Anzeigename)] für alle Kreise und Hauptphasen."""
    names = [
        (f"c{n:02d}", config["circuit_pattern"].replace(NUMBER, str(n)))
        for n in range(1, CIRCUITS + 1)
    ]
    names += [
        (f"main_l{n}", config["phase_pattern"].replace(NUMBER, str(n)))
        for n in range(1, PHASES + 1)
    ]
    return names


@register
class EmporiaVueConnector(Connector):
    type = "esphome_vue"
    category = "meter"
    provides_channels = True
    label = "Emporia Vue 3 (ESPHome web_server)"
    description = (
        "Liest die Kreise und Hauptphasen direkt vom Vue, ohne Home Assistant. Im Vue muss in der "
        "ESPHome-Konfiguration `web_server:` aktiv sein. Werte: c01 bis c16 und main_l1 bis main_l3. "
        "Unter Quellen wählst du dann, dass die Vue-Werte von diesem Konnektor kommen."
    )
    fields = (
        {
            "key": "host",
            "label": "Adresse des Vue",
            "kind": "text",
            "required": True,
            "placeholder": DEFAULT_HOST,
            "help": "Rechnername oder IP-Adresse. Wird der Name nicht gefunden, die IP eintragen.",
        },
        {
            "key": "username",
            "label": "Benutzer (optional)",
            "kind": "text",
            "help": "Nur nötig, wenn im web_server ein `auth:` eingestellt ist.",
        },
        {"key": "password", "label": "Passwort (optional)", "kind": "password"},
        {
            "key": "circuit_pattern",
            "label": "Sensorname eines Kreises",
            "kind": "text",
            "placeholder": CIRCUIT_PATTERN,
            "help": f"Name des Leistungssensors in ESPHome, {NUMBER} steht für die Kreisnummer 1 bis 16.",
        },
        {
            "key": "phase_pattern",
            "label": "Sensorname einer Hauptphase",
            "kind": "text",
            "placeholder": PHASE_PATTERN,
            "help": f"{NUMBER} steht für 1 bis 3 (L1 bis L3).",
        },
    )

    def unit(self, _name):
        return "W"

    @classmethod
    def clean(cls, config):
        config = config if isinstance(config, dict) else {}
        return {
            "host": clean_host(config.get("host"), DEFAULT_HOST),
            "username": str(config.get("username") or "").strip(),
            "password": str(config.get("password") or ""),
            "circuit_pattern": _clean_pattern(
                config.get("circuit_pattern"),
                CIRCUIT_PATTERN,
                "Sensorname eines Kreises",
            ),
            "phase_pattern": _clean_pattern(
                config.get("phase_pattern"),
                PHASE_PATTERN,
                "Sensorname einer Hauptphase",
            ),
        }

    def _headers(self):
        user = self.config["username"]
        if not user:
            return {}
        token = base64.b64encode(f"{user}:{self.config['password']}".encode()).decode()
        return {"Authorization": f"Basic {token}"}

    def _once(self, conn, name):
        conn.request("GET", f"/sensor/{quote(name)}", headers=self._headers())
        resp = conn.getresponse()
        return resp.status, resp.read(MAX_BYTES + 1)

    def _request(self, conn, name):
        """(Status, Antworttext) eines Sensors; ein zweiter Versuch fängt abgerissene Verbindungen ab."""
        try:
            return self._once(conn, name)
        except (OSError, http.client.HTTPException):
            conn.close()  # der nächste Aufruf öffnet die Verbindung neu
        try:
            return self._once(conn, name)
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            raise ConnectorError(f"Keine Verbindung: {exc}") from exc

    @staticmethod
    def _number(status, body, name):
        """(Zahl, Problemtext): genau eines von beiden ist None."""
        if status == HTTP_NOT_FOUND:
            return None, f"Sensor '{name}' nicht gefunden"
        if status != HTTP_OK:
            raise ConnectorError(f"Der Vue antwortet mit HTTP {status}")
        try:
            data = json.loads(body)
        except ValueError as exc:
            raise ConnectorError("Die Antwort des Vue ist kein JSON") from exc
        number = finite_number(data.get("value")) if isinstance(data, dict) else None
        if number is None:
            return None, f"Sensor '{name}' meldet keinen Zahlenwert"
        return number, None

    def read(self):
        host, _, port = self.config["host"].partition(":")
        conn = http.client.HTTPConnection(
            host, int(port) if port else 80, timeout=TIMEOUT_S
        )
        values, problems = {}, {}
        try:
            for signal, name in sensor_names(self.config):
                status, body = self._request(conn, name)
                if status == HTTP_UNAUTHORIZED:
                    raise ConnectorError(
                        "Anmeldung abgelehnt (Benutzer und Passwort prüfen)"
                    )
                values[signal], problem = self._number(status, body, name)
                if problem:
                    problems[signal] = problem
        finally:
            conn.close()
        if not any(v is not None for v in values.values()):
            raise ConnectorError(next(iter(problems.values()), "Keine Werte erhalten"))
        return values, problems
