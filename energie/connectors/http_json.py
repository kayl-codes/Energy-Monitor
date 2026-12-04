# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Allgemeiner Konnektor: ruft eine HTTP-Adresse ab und liest Zahlen aus der JSON-Antwort.

Damit lassen sich ohne Programmieren Geräte mit lokaler JSON-Schnittstelle anbinden, z. B.
Shelly (`/rpc/Switch.GetStatus?id=0` → `apower`, Gen1: `/status` → `meters[0].power`) oder eine
Sonnenbatterie (`/api/v2/status` → `Pac_total_W`, `USOC`). Jeder Wert hat einen Namen, einen
Pfad in der Antwort und einen Faktor (z. B. 1000 für kW → W).
"""

import base64
import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .base import SIGNAL, Connector, ConnectorError, finite_number, register

TIMEOUT_S = 5
MAX_BYTES = 1_000_000
MAX_SIGNALS = 20
TEXT_MAX = 200
URL_MAX = 500
UNIT_MAX = 8
PATH_PART = re.compile(r"\[(\d+)\]|([^.\[\]]+)")


def path_parts(path):
    """'meters[0].power' → ['meters', '0', 'power']."""
    return [index or name for index, name in PATH_PART.findall(path)]


def lookup(data, parts):
    """Wert an einem Pfad; wirft LookupError mit Hinweis, wo es nicht weiterging."""
    current = data
    for part in parts:
        if isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        elif isinstance(current, dict) and part in current:
            current = current[part]
        else:
            raise LookupError(f"'{part}' nicht in der Antwort")
    return current


def clean_signal(raw, seen):
    if not isinstance(raw, dict):
        raise TypeError("Ungültiger Wert")
    name = str(raw.get("name", "")).strip().lower()
    if not SIGNAL.match(name):
        raise ValueError(f"Wertname '{name}': nur a–z, 0–9 und _, höchstens 32 Zeichen")
    if name in seen:
        raise ValueError(f"Wertname '{name}' kommt doppelt vor")
    path = str(raw.get("path", "")).strip()
    if not path_parts(path) or len(path) > TEXT_MAX:
        raise ValueError(f"Wert '{name}': Pfad fehlt")
    factor = finite_number(
        raw.get("factor", 1) if str(raw.get("factor", "")).strip() else 1
    )
    if factor is None or factor == 0:
        raise ValueError(f"Wert '{name}': Faktor muss eine Zahl ungleich 0 sein")
    unit = str(raw.get("unit") or "").strip()
    if len(unit) > UNIT_MAX:
        raise ValueError(f"Wert '{name}': Einheit höchstens {UNIT_MAX} Zeichen")
    return {"name": name, "path": path, "factor": factor, "unit": unit}


def clean_url(raw):
    url = str(raw or "").strip()
    parts = urlsplit(url)
    if (
        len(url) > URL_MAX
        or parts.scheme not in ("http", "https")
        or not parts.hostname
    ):
        raise ValueError("Adresse muss mit http:// oder https:// beginnen")
    return url


@register
class HttpJsonConnector(Connector):
    type = "http_json"
    label = "HTTP / JSON (allgemein)"
    description = (
        "Ruft eine Adresse im Heimnetz ab und liest Zahlen aus der JSON-Antwort, "
        "z. B. Shelly oder die lokale API einer Batterie."
    )
    fields = (
        {
            "key": "url",
            "label": "Adresse (URL)",
            "kind": "text",
            "required": True,
            "placeholder": "http://192.168.1.50/rpc/Switch.GetStatus?id=0",  # NOSONAR S1313 S5332: nur Beispiel im Formular
        },
        {"key": "username", "label": "Benutzer (optional)", "kind": "text"},
        {"key": "password", "label": "Passwort (optional)", "kind": "password"},
        {
            "key": "token",
            "label": "Bearer-Token (optional)",
            "kind": "password",
        },
        {
            "key": "signals",
            "label": "Werte",
            "kind": "signals",
            "help": "Pfad z. B. apower oder meters[0].power. Faktor 1000 rechnet kW in W um. Die Einheit "
            "(W, kWh, %) ist optional; mit ihr schlägt die Quellen-Auswahl nur passende Werte vor.",
        },
    )

    @classmethod
    def clean(cls, config):
        config = config if isinstance(config, dict) else {}
        raw_signals = config.get("signals")
        if (
            not isinstance(raw_signals, list)
            or not 1 <= len(raw_signals) <= MAX_SIGNALS
        ):
            raise ValueError(f"Mindestens 1, höchstens {MAX_SIGNALS} Werte eintragen")
        signals, seen = [], set()
        for raw in raw_signals:
            signal = clean_signal(raw, seen)
            seen.add(signal["name"])
            signals.append(signal)
        return {
            "url": clean_url(config.get("url")),
            "username": str(config.get("username") or "").strip()[:TEXT_MAX],
            "password": str(config.get("password") or "")[:TEXT_MAX],
            "token": str(config.get("token") or "").strip()[:TEXT_MAX],
            "signals": signals,
        }

    def unit(self, name):
        for signal in self.config["signals"]:
            if signal["name"] == name:
                return signal.get("unit", "")
        return ""

    def _headers(self):
        cfg = self.config
        headers = {"Accept": "application/json"}
        if cfg["token"]:
            headers["Authorization"] = f"Bearer {cfg['token']}"
        elif cfg["username"]:
            pair = f"{cfg['username']}:{cfg['password']}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()
        return headers

    def _fetch(self):
        req = urllib.request.Request(self.config["url"], headers=self._headers())
        try:
            with urllib.request.urlopen(
                req, timeout=TIMEOUT_S
            ) as resp:  # NOSONAR S5144: Adresse ist Teil der Einstellung, nur Heimnetz
                body = resp.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise ConnectorError(f"Das Gerät antwortet mit HTTP {exc.code}") from exc
        except (OSError, ValueError) as exc:
            raise ConnectorError(f"Keine Verbindung: {exc}") from exc
        if len(body) > MAX_BYTES:
            raise ConnectorError("Antwort ist zu groß")
        try:
            return json.loads(body)
        except ValueError as exc:
            raise ConnectorError("Die Antwort ist kein JSON") from exc

    def read(self):
        data = self._fetch()
        values, problems = {}, {}
        for signal in self.config["signals"]:
            name = signal["name"]
            try:
                raw = lookup(data, path_parts(signal["path"]))
            except LookupError as exc:
                values[name], problems[name] = None, str(exc)
                continue
            number = finite_number(raw)
            if number is None:
                values[name], problems[name] = None, f"keine Zahl: {str(raw)[:40]}"
            else:
                values[name] = number * signal["factor"]
        return values, problems
