# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""sonnenBatterie über die lokale JSON-Schnittstelle `/api/v2/status` (sonnen eco, sonnenBatterie 10).

Die Schnittstelle muss in der Batterie freigegeben sein (sonnen-Portal oder Dienstzugang). Auf
neueren Geräten verlangt sie einen Auth-Token; auf älteren antwortet sie ohne. Der Konnektor
liefert diese Werte:

- `battery`: Lade-/Entladeleistung in W (Entladen positiv, Laden negativ)
- `soc`: nutzbarer Ladestand in % (USOC, so zeigt ihn auch die sonnen-App)
- `soc_total`: Gesamt-Ladestand in % (RSOC, inklusive Reserve)
- `grid`: Netzleistung in W (Bezug positiv, Einspeisung negativ)
- `pv`: Erzeugung in W, wie die Batterie sie misst
- `consumption`, `consumption_avg`: Hausverbrauch aktuell und gemittelt in W
- `frequency` (Hz), `ac_voltage` (V), `battery_voltage` (V): Netzfrequenz und Spannungen
- `remaining_wh`: Restenergie in Wh, `backup_buffer`: Notstrom-Reserve in %
"""

import http.client
import json
import urllib.error
import urllib.request

from .base import Connector, ConnectorError, clean_host, finite_number, register

PATH = "/api/v2/status"
TIMEOUT_S = 5
MAX_BYTES = 65_536
EXAMPLE_HOST = "192.168.0.217"  # NOSONAR S1313: nur Beispiel im Formular
# Wert → (Feld in der Antwort, Faktor, Einheit); GridFeedIn_W meldet die Batterie mit Einspeisung positiv
SIGNALS = {
    "battery": ("Pac_total_W", 1, "W"),
    "soc": ("USOC", 1, "%"),
    "soc_total": ("RSOC", 1, "%"),
    "grid": ("GridFeedIn_W", -1, "W"),
    "pv": ("Production_W", 1, "W"),
    "consumption": ("Consumption_W", 1, "W"),
    "consumption_avg": ("Consumption_Avg", 1, "W"),
    "frequency": ("Fac", 1, "Hz"),
    "ac_voltage": ("Uac", 1, "V"),
    "battery_voltage": ("Ubat", 1, "V"),
    "remaining_wh": ("RemainingCapacity_Wh", 1, "Wh"),
    "backup_buffer": ("BackupBuffer", 1, "%"),
}


@register
class SonnenConnector(Connector):
    type = "sonnen"
    category = "battery"
    label = "sonnenBatterie (lokale JSON-API)"
    description = (
        "Liest die sonnenBatterie im Heimnetz über /api/v2/status. Werte: battery (Entladen positiv, "
        "Laden negativ), soc (nutzbarer Ladestand in %), soc_total, grid (Bezug positiv), pv, "
        "consumption sowie Netzfrequenz, Spannungen und Restenergie. Die lokale Schnittstelle muss in "
        "der Batterie freigegeben sein."
    )
    fields = (
        {
            "key": "host",
            "label": "Adresse der Batterie",
            "kind": "text",
            "required": True,
            "placeholder": EXAMPLE_HOST,
            "help": "IP-Adresse oder Rechnername der Batterie.",
        },
        {
            "key": "token",
            "label": "Auth-Token (optional)",
            "kind": "password",
            "help": "Nur nötig, wenn die Batterie „Unauthorized“ meldet. Den Token gibt es im Portal der Batterie.",
        },
    )

    @classmethod
    def clean(cls, config):
        config = config if isinstance(config, dict) else {}
        return {
            "host": clean_host(config.get("host"), EXAMPLE_HOST),
            "token": str(config.get("token") or "").strip(),
        }

    def unit(self, name):
        return SIGNALS[name][2] if name in SIGNALS else ""

    def _fetch(self):
        headers = {"Auth-Token": self.config["token"]} if self.config["token"] else {}
        req = urllib.request.Request(
            f"http://{self.config['host']}{PATH}",  # NOSONAR S5332: die Batterie bietet nur HTTP
            headers=headers,
        )
        try:
            with urllib.request.urlopen(
                req, timeout=TIMEOUT_S
            ) as resp:  # NOSONAR S5144: Adresse ist Teil der Einstellung, nur Heimnetz
                body = resp.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                raise ConnectorError(
                    "Die Batterie verlangt einen Auth-Token (Unauthorized)"
                ) from exc
            raise ConnectorError(f"Die Batterie antwortet mit HTTP {exc.code}") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise ConnectorError(f"Keine Verbindung: {exc}") from exc
        if len(body) > MAX_BYTES:
            raise ConnectorError("Antwort ist zu groß")
        try:
            data = json.loads(body)
        except ValueError as exc:
            raise ConnectorError("Die Antwort ist kein JSON") from exc
        if not isinstance(data, dict):
            raise ConnectorError("Unerwartete Antwort der Batterie")
        return data

    def read(self):
        data = self._fetch()
        values, problems = {}, {}
        for name, (field, factor, _unit) in SIGNALS.items():
            number = finite_number(data.get(field))
            if number is None:
                values[name], problems[name] = None, f"'{field}' fehlt in der Antwort"
            else:
                values[name] = number * factor
        if all(v is None for v in values.values()):
            raise ConnectorError(
                "Die Antwort enthält keine Messwerte (ist das eine sonnenBatterie?)"
            )
        return values, problems
