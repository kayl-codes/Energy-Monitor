# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Deye-Hybrid-Wechselrichter über den WLAN-Logger (Solarman V5, TCP-Port 8899) oder ein RS485-Gateway.

Der Logger-Stick im Wechselrichter nimmt Modbus-Anfragen im „Solarman-V5“-Rahmen entgegen. Der
Konnektor baut diesen Rahmen selbst (nur Standardbibliothek). Neuere Logger (Modul „DYDA_WiBLE“,
Seriennummer mit „D“) bieten das lokal nicht an. Dann liest ein RS485-zu-LAN/WLAN-Gateway am
RS485-Anschluss des Wechselrichters dieselben Register, entweder als Modbus TCP oder als Modbus RTU
über TCP (Port 502). Der Konnektor liest in einer Anfrage einen Registerblock und liefert:

- `pv`: Summe aller PV-Eingänge in W, dazu `pv1` und `pv2` (Hochvolt-Modelle auch `pv3`, `pv4`)
- `battery`: Batterieleistung in W (Entladen positiv, Laden negativ)
- `soc` (%) und `battery_voltage` (V) der Batterie
- `grid`: Netzleistung in W (Bezug positiv, Einspeisung negativ)
- `load`: Hausverbrauch in W

Die Registerlisten stammen aus den Gerätebeschreibungen der Solarman-Integrationen für Home
Assistant. Der Logger lässt nur eine Verbindung gleichzeitig zu: Läuft daneben die Solarman-App
im lokalen Netz oder Home Assistant, kann die Abfrage zeitweise fehlschlagen.
"""

import os
import socket
import struct

from .base import Connector, ConnectorError, clean_host, register

TIMEOUT_S = 5
UNEXPECTED_INVERTER_ANSWER = "Unerwartete Antwort des Wechselrichters"
DEFAULT_PORT = 8899
MODBUS_PORT = 502
# Verbindungsart: Solarman-Logger, Modbus TCP (Gateway wandelt) oder RTU über TCP (Gateway reicht durch)
MODE_SOLARMAN, MODE_TCP, MODE_RTU = "solarman", "modbus_tcp", "rtu_tcp"
MODES = {
    MODE_SOLARMAN: "WLAN-Logger (Solarman, Port 8899)",
    MODE_TCP: "RS485-Gateway: Modbus TCP (Port 502)",
    MODE_RTU: "RS485-Gateway: Modbus RTU über TCP (Port 502)",
}
MBAP_HEAD = 7  # Kennung, Protokoll, Länge, Geräteadresse
EXAMPLE_HOST = "192.168.0.50"  # NOSONAR S1313: nur Beispiel für das Eingabefeld
SERIAL_MAX_DIGITS = 10
SERIAL_MAX = 0xFFFF_FFFF  # im V5-Rahmen steht die Seriennummer in vier Byte
SERIAL_LETTER_HINT = (
    "Seriennummer des Loggers: nur die zehn Ziffern des Sticks (z. B. 2712345678). Eine Nummer mit "
    "Buchstaben wie „D…“ gehört zu einem Logger, der das Solarman-V5-Protokoll lokal vermutlich nicht anbietet"
)
MAX_FRAME = 2048
MODBUS_READ = 0x03
V5_START, V5_END = 0xA5, 0x15
V5_REQUEST, V5_RESPONSE = 0x45, 0x15
V5_HEADER = 11  # Start, Länge, Steuercode, Zähler, Seriennummer
V5_PAYLOAD_HEAD = 14  # Rahmentyp, Status und drei Zeitstempel vor dem Modbus-Rahmen
V5_OVERHEAD = 13  # Länge des Rahmens = Nutzlänge + 13
SIGNED, UNSIGNED, SIGNED32 = "s16", "u16", "s32"
NO_VALUE = 0xFFFF  # nicht belegtes Register
PV_STRINGS = ("pv1", "pv2", "pv3", "pv4")
HIDDEN_PREFIX = (
    "_"  # Zwischenwerte, die nur in Summen eingehen und nicht angeboten werden
)

# Profil → Registerblock und Messwerte (Name: Adresse, Typ, Faktor, Einheit).
# Ein 32-Bit-Wert (s32) steht als (niedriges Wort, hohes Wort) in zwei Registern;
# "sums" bildet Werte aus der Summe anderer.
PROFILES = {
    "sg04lp3": {
        "label": "3-phasig, Niedervolt-Batterie (SUN-8/12K-SG04LP3)",
        "start": 587,
        "count": 87,
        "values": {
            "pv1": (672, UNSIGNED, 1, "W"),
            "pv2": (673, UNSIGNED, 1, "W"),
            "battery": (590, SIGNED, 1, "W"),
            "soc": (588, UNSIGNED, 1, "%"),
            "battery_voltage": (587, UNSIGNED, 0.01, "V"),
            "grid": (625, SIGNED, 1, "W"),
            "load": (653, UNSIGNED, 1, "W"),
        },
    },
    "hybrid_1p": {
        "label": "1-phasig (z. B. SUN-5/8K-SG01LP1, SG03LP1, SG04LP1)",
        "start": 169,
        "count": 22,
        "values": {
            "pv1": (186, UNSIGNED, 1, "W"),
            "pv2": (187, UNSIGNED, 1, "W"),
            "battery": (190, SIGNED, 1, "W"),
            "soc": (184, UNSIGNED, 1, "%"),
            "battery_voltage": (183, UNSIGNED, 0.01, "V"),
            "grid": (169, SIGNED, 1, "W"),
            "load": (178, UNSIGNED, 1, "W"),
        },
    },
    # Hochvolt-Modelle SUN-5…25K-SG01HP3: Leistungen in 10-W-Schritten, vier PV-Eingänge.
    # Ein Block von Register 587 bis 708 (122 von höchstens 125 Registern).
    "hp3": {
        "label": "Hochvolt 3-phasig (SUN-5…25K-SG01HP3)",
        "start": 587,
        "count": 122,
        "values": {
            "pv1": (672, UNSIGNED, 10, "W"),
            "pv2": (673, UNSIGNED, 10, "W"),
            "pv3": (674, UNSIGNED, 10, "W"),
            "pv4": (675, UNSIGNED, 10, "W"),
            "battery": (590, SIGNED, 10, "W"),
            "soc": (588, UNSIGNED, 1, "%"),
            "battery_voltage": (587, UNSIGNED, 0.1, "V"),
            "grid": ((619, 708), SIGNED32, 1, "W"),
            "_inverter": ((636, 694), SIGNED32, 1, "W"),
        },
        # Hausverbrauch laut Gerät: Wechselrichterleistung plus Netzbezug
        "sums": {"load": ("_inverter", "grid")},
    },
}
UNITS = {"pv": "W", "load": "W"} | {
    name: spec[3]
    for profile in PROFILES.values()
    for name, spec in profile["values"].items()
}
SOC_MAX = 101


def crc16(data):
    """Modbus-Prüfsumme (CRC-16, Polynom 0xA001)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def modbus_request(slave, start, count):
    """Modbus-RTU-Anfrage „Halteregister lesen“."""
    body = struct.pack(">BBHH", slave, MODBUS_READ, start, count)
    return body + struct.pack("<H", crc16(body))


def v5_request(logger_serial, seq, modbus):
    """Modbus-Rahmen in einen Solarman-V5-Anfragerahmen packen."""
    payload = (
        bytes([0x02]) + bytes(2) + bytes(12) + modbus
    )  # Typ, Sensor, drei Zeitstempel
    head = struct.pack(
        "<BHBBHI", V5_START, len(payload), 0x10, V5_REQUEST, seq, logger_serial
    )
    body = head + payload
    return body + bytes([sum(body[1:]) & 0xFF, V5_END])


def v5_frames(buffer):
    """Zerlegt empfangene Bytes in vollständige V5-Rahmen; (Rahmen, Rest)."""
    frames = []
    while len(buffer) >= 3:
        if buffer[0] != V5_START:
            buffer = buffer[1:]  # Müll vor dem nächsten Rahmenanfang überspringen
            continue
        total = V5_OVERHEAD + struct.unpack_from("<H", buffer, 1)[0]
        if total > MAX_FRAME:
            raise ConnectorError("Ungültige Antwort des Loggers (Rahmen zu lang)")
        if len(buffer) < total:
            break
        frames.append(buffer[:total])
        buffer = buffer[total:]
    return frames, buffer


def is_response(frame, logger_serial, seq):
    """Ist das die Antwort auf unsere Anfrage (und kein Herzschlag oder Fremdrahmen)?"""
    return (
        len(frame) > V5_HEADER + V5_PAYLOAD_HEAD
        and frame[-1] == V5_END
        and frame[-2] == sum(frame[1:-2]) & 0xFF
        and frame[4] == V5_RESPONSE
        and struct.unpack_from("<H", frame, 5)[0] & 0xFF == seq & 0xFF
        and struct.unpack_from("<I", frame, 7)[0] == logger_serial
    )


def registers(frame, slave, count):
    """Registerwerte aus der Modbus-Antwort im V5-Rahmen; wirft ConnectorError bei Fehlern."""
    return parse_rtu(frame[V5_HEADER + V5_PAYLOAD_HEAD : -2], slave, count)


def mbap_request(tid, unit, start, count):
    """Modbus-TCP-Anfrage „Halteregister lesen“ (MBAP-Kopf, keine Prüfsumme)."""
    return struct.pack(">HHHBBHH", tid, 0, 6, unit, MODBUS_READ, start, count)


def recv_exact(sock, size):
    """Genau size Bytes lesen; die Antwort darf in Teilen eintreffen."""
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectorError("Das Gateway hat die Verbindung beendet")
        data += chunk
    return data


def tcp_words(sock, tid, slave, count):
    """Antwort auf eine Modbus-TCP-Anfrage lesen; die Registerwerte."""
    got_tid, protocol, length, unit = struct.unpack(
        ">HHHB", recv_exact(sock, MBAP_HEAD)
    )
    # Länge = Geräteadresse + Funktion + Daten; ein Fehler hat nur Funktion und Code
    if got_tid != tid or protocol != 0 or length not in (3, 3 + 2 * count):
        raise ConnectorError("Unerwartete Antwort des Gateways")
    pdu = recv_exact(sock, length - 1)
    if unit != slave:
        raise ConnectorError("Antwort einer anderen Modbus-Adresse")
    if pdu[0] == MODBUS_READ | 0x80:
        raise ConnectorError(f"Wechselrichter meldet Modbus-Fehler {pdu[1]}")
    if pdu[0] != MODBUS_READ or pdu[1] != 2 * count or len(pdu) != 2 + 2 * count:
        raise ConnectorError(UNEXPECTED_INVERTER_ANSWER)
    return list(struct.unpack_from(f">{count}H", pdu, 2))


def rtu_words(sock, slave, count):
    """Antwort auf eine Modbus-RTU-Anfrage (über TCP durchgereicht) lesen; die Registerwerte."""
    head = recv_exact(sock, 3)
    if head[1] == MODBUS_READ | 0x80:
        size = 5  # Adresse, Funktion, Fehlercode, Prüfsumme
    elif head[1] == MODBUS_READ and head[2] == 2 * count:
        size = 5 + 2 * count
    else:
        raise ConnectorError(UNEXPECTED_INVERTER_ANSWER)
    return parse_rtu(head + recv_exact(sock, size - 3), slave, count)


def parse_rtu(modbus, slave, count):
    """Registerwerte aus einer Modbus-RTU-Antwort (Adresse, Funktion, Daten, Prüfsumme)."""
    if len(modbus) < 5:
        raise ConnectorError("Leere Antwort des Wechselrichters")
    if struct.unpack_from("<H", modbus, len(modbus) - 2)[0] != crc16(modbus[:-2]):
        raise ConnectorError("Prüfsummenfehler in der Antwort des Wechselrichters")
    if modbus[0] != slave:
        raise ConnectorError("Antwort einer anderen Modbus-Adresse")
    if modbus[1] == MODBUS_READ | 0x80:
        raise ConnectorError(f"Wechselrichter meldet Modbus-Fehler {modbus[2]}")
    if (
        modbus[1] != MODBUS_READ
        or modbus[2] != 2 * count
        or len(modbus) != 5 + 2 * count
    ):
        raise ConnectorError(UNEXPECTED_INVERTER_ANSWER)
    return list(struct.unpack_from(f">{count}H", modbus, 3))


def raw_value(words, start, address, kind):
    """Rohwert eines Registers (oder Registerpaars) mit Vorzeichen."""
    if kind == SIGNED32:
        low, high = (words[a - start] for a in address)
        raw = low | high << 16
        return raw - 0x1_0000_0000 if raw >= 0x8000_0000 else raw
    raw = words[address - start]
    return raw - 0x10000 if kind == SIGNED and raw >= 0x8000 else raw


def decode(profile, words):
    """Messwerte aus dem Registerblock; (werte, probleme)."""
    start = profile["start"]
    values, problems = {}, {}
    for name, (address, kind, factor, _unit) in profile["values"].items():
        raw = raw_value(words, start, address, kind)
        if raw == NO_VALUE and kind == UNSIGNED:
            values[name], problems[name] = None, "Register nicht belegt"
        elif name == "soc" and raw >= SOC_MAX:
            values[name], problems[name] = None, f"Ladestand unplausibel ({raw})"
        else:
            values[name] = round(raw * factor, 2)
    for name, parts in profile.get("sums", {}).items():
        terms = [values[part] for part in parts]
        values[name] = None if None in terms else round(sum(terms), 2)
    strings = [values[k] for k in PV_STRINGS if values.get(k) is not None]
    values["pv"] = sum(strings) if strings else None
    values = {k: v for k, v in values.items() if not k.startswith(HIDDEN_PREFIX)}
    return values, problems


def clean_serial(raw):
    """Seriennummer des Loggers: höchstens zehn Ziffern, passt in vier Byte."""
    serial = str(raw or "").strip()
    if serial[:1].isalpha():
        raise ValueError(SERIAL_LETTER_HINT)
    if (
        not serial.isdigit()
        or len(serial) > SERIAL_MAX_DIGITS
        or int(serial) > SERIAL_MAX
    ):
        raise ValueError(
            "Seriennummer des Loggers: nur Ziffern, höchstens 10 und nicht über 4294967295"
        )
    return serial


@register
class DeyeConnector(Connector):
    type = "deye"
    category = "inverter"
    label = "Deye Hybrid-Wechselrichter (Solarman-Logger oder RS485-Gateway)"
    description = (
        "Liest den Wechselrichter über den WLAN-Logger-Stick (Solarman, Port 8899) oder über ein "
        "RS485-Gateway am RS485-Anschluss (Modbus TCP oder RTU über TCP, Port 502). Werte: pv "
        "(Summe), pv1, pv2 (Hochvolt-Modelle auch pv3, pv4), battery (Entladen positiv, Laden "
        "negativ), soc, battery_voltage, grid (Bezug positiv, Einspeisung negativ) und load. Die "
        "Seriennummer des Loggers (nur beim Solarman-Logger nötig) steht auf dem Stick. Der Logger "
        "lässt nur eine Verbindung gleichzeitig zu. Die Vorzeichen folgen der Gerätebeschreibung; "
        "stimmt eines nicht, in den Quellen „Vorzeichen umkehren“ wählen."
    )
    fields = (
        {
            "key": "mode",
            "label": "Verbindung",
            "kind": "select",
            "options": [{"value": k, "label": label} for k, label in MODES.items()],
            "help": "Neuere Logger mit „D“ in der Seriennummer (Modul DYDA_WiBLE) bieten Solarman lokal "
            "vermutlich nicht an; dann ein RS485-Gateway nehmen. „Modbus TCP“: das Gateway wandelt "
            "selbst. „RTU über TCP“: das Gateway reicht die Bytes unverändert durch.",
        },
        {
            "key": "host",
            "label": "IP-Adresse des Loggers oder Gateways",
            "kind": "text",
            "required": True,
            "placeholder": EXAMPLE_HOST,
            "help": "Im Router unter den verbundenen Geräten (Logger oft „Solarman“ oder „LSW3“). "
            "Ein anderer Port steht hinter einem Doppelpunkt, z. B. 192.168.0.50:8502.",
        },
        {
            "key": "serial",
            "label": "Seriennummer des Loggers (nur Solarman-Logger)",
            "kind": "text",
            "placeholder": "2712345678",
            "help": "Die zehnstellige Nummer auf dem Logger-Stick, nicht die des Wechselrichters. "
            "Eine Nummer mit Buchstaben (z. B. „D…“) funktioniert nicht. Beim Gateway leer lassen.",
        },
        {
            "key": "profile",
            "label": "Modell",
            "kind": "select",
            "options": [{"value": k, "label": p["label"]} for k, p in PROFILES.items()],
        },
        {
            "key": "slave",
            "label": "Modbus-Adresse (optional)",
            "kind": "text",
            "placeholder": "1",
            "help": "Fast immer 1.",
        },
    )

    @classmethod
    def clean(cls, config):
        config = config if isinstance(config, dict) else {}
        mode = str(config.get("mode") or MODE_SOLARMAN)
        if mode not in MODES:
            raise ValueError("Unbekannte Verbindungsart")
        serial = clean_serial(config.get("serial")) if mode == MODE_SOLARMAN else ""
        profile = str(config.get("profile") or next(iter(PROFILES)))
        if profile not in PROFILES:
            raise ValueError("Unbekanntes Modell")
        raw_slave = str(config.get("slave") or "").strip() or "1"
        if not raw_slave.isdigit() or not 1 <= int(raw_slave) <= 247:
            raise ValueError("Modbus-Adresse: 1 bis 247")
        return {
            "mode": mode,
            "host": clean_host(config.get("host"), EXAMPLE_HOST),
            "serial": serial,
            "profile": profile,
            "slave": int(raw_slave),
        }

    def unit(self, name):
        return UNITS.get(name, "")

    @property
    def mode(self):
        return self.config.get(
            "mode", MODE_SOLARMAN
        )  # ältere Einstellungen haben keine Art

    def _talk(self, exchange):
        """Verbindung öffnen und exchange(sock) ausführen; Netzfehler werden zu ConnectorError."""
        host, _, port = self.config["host"].partition(":")
        default = DEFAULT_PORT if self.mode == MODE_SOLARMAN else MODBUS_PORT
        try:
            with socket.create_connection(
                (host, int(port) if port else default), TIMEOUT_S
            ) as sock:
                sock.settimeout(TIMEOUT_S)
                return exchange(sock)
        except TimeoutError as exc:
            if self.mode == MODE_SOLARMAN:
                hint = "Keine Antwort vom Logger (Adresse, Seriennummer prüfen; läuft sonst noch ein Zugriff?)"
            else:
                hint = "Keine Antwort vom Gateway (Adresse, Baudrate und Modbus-Adresse prüfen)"
            raise ConnectorError(hint) from exc
        except OSError as exc:
            raise ConnectorError(f"Keine Verbindung: {exc}") from exc

    def _solarman(self, sock, profile):
        """Anfrage im V5-Rahmen senden und den passenden Antwortrahmen abwarten."""
        slave, serial = self.config["slave"], int(self.config["serial"])
        seq = os.urandom(1)[0] or 1  # Zähler im Rahmen, die Antwort gibt ihn zurück
        modbus = modbus_request(slave, profile["start"], profile["count"])
        sock.sendall(v5_request(serial, seq, modbus))
        buffer = b""
        while True:
            chunk = sock.recv(MAX_FRAME)
            if not chunk:
                raise ConnectorError("Der Logger hat die Verbindung beendet")
            frames, buffer = v5_frames(buffer + chunk)
            for frame in frames:
                if is_response(frame, serial, seq):
                    return registers(frame, slave, profile["count"])

    def _modbus_tcp(self, sock, profile):
        tid = int.from_bytes(os.urandom(2), "big")
        slave, count = self.config["slave"], profile["count"]
        sock.sendall(mbap_request(tid, slave, profile["start"], count))
        return tcp_words(sock, tid, slave, count)

    def _rtu_over_tcp(self, sock, profile):
        slave, count = self.config["slave"], profile["count"]
        sock.sendall(modbus_request(slave, profile["start"], count))
        return rtu_words(sock, slave, count)

    def read(self):
        profile = PROFILES[self.config["profile"]]
        exchange = {
            MODE_SOLARMAN: self._solarman,
            MODE_TCP: self._modbus_tcp,
            MODE_RTU: self._rtu_over_tcp,
        }[self.mode]
        words = self._talk(lambda sock: exchange(sock, profile))
        return decode(profile, words)
