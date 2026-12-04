# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""SMA Energy Meter und Sunny Home Manager 2.0 über Speedwire (UDP-Multicast).

Der Zähler sendet etwa einmal pro Sekunde ein Paket an 239.12.255.254:9522. Der Konnektor tritt
der Gruppe bei, wartet auf das nächste Paket und liefert die Leistungen in W:

- `grid`: Netzleistung mit Vorzeichen (Bezug positiv, Einspeisung negativ)
- `consume` / `supply`: Bezug und Einspeisung getrennt
- `l1`, `l2`, `l3`: Netzleistung je Phase mit Vorzeichen

Aufbau des Pakets nach der SMA-Beschreibung „Speedwire Energy Meter“ (Protokoll 0x6069):
Kopf mit Seriennummer, danach Blöcke aus Kanal, Index, Datentyp, Tarif und dem Wert.
"""

import ipaddress
import socket
import struct
import time

from .base import Connector, ConnectorError, register

GROUP = "239.12.255.254"  # NOSONAR S1313: feste SMA-Multicast-Gruppe
PORT = 9522
TIMEOUT_S = 3
MAGIC = b"SMA\x00"
PROTOCOL = b"\x60\x69"
HEADER_END = 28  # ab hier folgen die Messwertblöcke
SERIAL_MAX_DIGITS = 12
TENTH = 0.1  # Leistungen kommen in 0,1 W

# Index im Paket → Name; Werte in 0,1 W
POWER_INDEX = {
    1: "consume",
    2: "supply",
    21: "l1_consume",
    22: "l1_supply",
    41: "l2_consume",
    42: "l2_supply",
    61: "l3_consume",
    62: "l3_supply",
}
SIZES = {
    0: 8,
    4: 8,
    8: 12,
}  # Datentyp → Blocklänge in Byte (0 nur für die Softwareversion)


def parse_packet(data):
    """(seriennummer, {index: rohwert}) oder None, wenn es kein Energy-Meter-Paket ist."""
    if len(data) < HEADER_END + 8 or data[:4] != MAGIC or data[16:18] != PROTOCOL:
        return None
    serial = int.from_bytes(data[20:24], "big")
    values, pos = {}, HEADER_END
    while pos + 8 <= len(data):
        channel, index, datatype = data[pos], data[pos + 1], data[pos + 2]
        if channel == 0 and index == 0:  # Endkennung
            break
        size = SIZES.get(datatype)
        if size is None or pos + size > len(data):
            break
        if channel == 0 and datatype == 4:
            values[index] = int.from_bytes(data[pos + 4 : pos + 8], "big")
        pos += size
    return serial, values


def power_values(raw):
    """Rohwerte (0,1 W) → Leistungen in W; None, wenn der Zähler Bezug und Einspeisung nicht liefert."""
    if 1 not in raw or 2 not in raw:
        return None
    watts = {name: raw[idx] * TENTH for idx, name in POWER_INDEX.items() if idx in raw}
    out = {
        "grid": watts["consume"] - watts["supply"],
        "consume": watts["consume"],
        "supply": watts["supply"],
    }
    for phase in ("l1", "l2", "l3"):
        consume, supply = watts.get(f"{phase}_consume"), watts.get(f"{phase}_supply")
        out[phase] = None if consume is None or supply is None else consume - supply
    return {k: None if v is None else round(v, 1) for k, v in out.items()}


@register
class SmaEnergyMeterConnector(Connector):
    type = "sma_em"
    category = "meter"
    label = "SMA Energy Meter / Home Manager 2.0 (Speedwire)"
    description = (
        "Liest den Zähler per Multicast, ohne Anmeldung. Werte: grid (Bezug positiv, Einspeisung "
        "negativ), consume, supply und l1, l2, l3. Der Rechner muss im selben Netz wie der Zähler "
        "sein. Unter Windows UDP 9522 eingehend in der Firewall für Python zulassen."
    )
    fields = (
        {
            "key": "serial",
            "label": "Seriennummer (optional)",
            "kind": "text",
            "help": "Nur nötig, wenn mehrere Zähler im Netz senden. Leer = der erste gefundene.",
        },
        {
            "key": "interface",
            "label": "Netzwerkadresse dieses Rechners (optional)",
            "kind": "text",
            "placeholder": "z. B. 192.168.0.20",
            "help": "Nur bei mehreren Netzwerkkarten (z. B. VPN), wenn nichts empfangen wird.",
        },
    )

    def unit(self, _name):
        return "W"

    @classmethod
    def clean(cls, config):
        config = config if isinstance(config, dict) else {}
        serial = str(config.get("serial") or "").strip()
        if serial and (not serial.isdigit() or len(serial) > SERIAL_MAX_DIGITS):
            raise ValueError("Seriennummer: nur Ziffern")
        interface = str(config.get("interface") or "").strip()
        if interface:
            try:
                ipaddress.IPv4Address(interface)
            except ValueError as exc:
                raise ValueError("Netzwerkadresse: IPv4-Adresse erwartet") from exc
        return {"serial": serial, "interface": interface}

    def _open(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("", PORT))
            member = struct.pack(
                "4s4s",
                socket.inet_aton(GROUP),
                socket.inet_aton(self.config["interface"] or "0.0.0.0"),
            )
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, member)
        except OSError:
            sock.close()
            raise
        return sock

    def _receive(self):
        wanted = int(self.config["serial"]) if self.config["serial"] else None
        deadline = time.monotonic() + TIMEOUT_S
        try:
            sock = self._open()
        except OSError as exc:
            raise ConnectorError(f"Multicast nicht möglich: {exc}") from exc
        with sock:
            while (remaining := deadline - time.monotonic()) > 0:
                sock.settimeout(remaining)
                try:
                    data, _addr = sock.recvfrom(2048)
                except TimeoutError:
                    break
                except OSError as exc:
                    raise ConnectorError(f"Netzwerkfehler: {exc}") from exc
                parsed = parse_packet(data)
                if parsed and (wanted is None or parsed[0] == wanted):
                    return parsed[1]
        raise ConnectorError(
            "Kein Paket vom Energy Meter empfangen (Netz, Firewall UDP 9522, Seriennummer prüfen)"
        )

    def read(self):
        values = power_values(self._receive())
        if values is None:
            raise ConnectorError("Das Paket enthält keine Leistungswerte")
        return values, {}
