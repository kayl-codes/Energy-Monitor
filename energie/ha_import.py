# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Import der Stundenwerte aus der Langzeitstatistik von Home Assistant.

HA speichert je Leistungssensor und Stunde das zeitgewichtete Mittel. Mittel (W) × 1 h
ergibt die Wh dieser Stunde, also dasselbe, was die eigene Erfassung durch Integration
bekommt. Netz und Batterie werden je Stunde nach Vorzeichen getrennt wie in der
Erfassung. Bezug und Einspeisung derselben Stunde verrechnen sich dabei.

Die Zählerstände werden je Kanal rückwärts vom ersten eigenen Stand aus berechnet,
damit der Übergang nahtlos ist. Vorhandene Werte werden nie überschrieben; ein zweiter
Lauf ergänzt nur, was vor dem bisher ersten Stand liegt. Vor dem Schreiben wird die
Datenbank gesichert.

Zwei Wege zur Statistik:
- über die WebSocket-API: HA_TOKEN setzen, `python app.py --import-ha`
- direkt aus der Recorder-Datenbank (nur lesend, ohne Token):
  `python app.py --import-ha --ha-db X:\\home-assistant_v2.db`
Optional jeweils `--since JJJJ-MM-TT`.
"""

import base64
import json
import logging
import os
import socket
import sqlite3
import ssl
import struct
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

from .flows import MAINS_POSITIONS, MAINS_SUB, empty_sources, source_split
from .periods import iso_day

LOG = logging.getLogger("energie")

HOUR = 3600
CHUNK_S = 30 * 86400  # je Anfrage 30 Tage, damit die Antworten klein bleiben
DEFAULT_YEARS = 5

OP_CONT, OP_TEXT, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x8, 0x9, 0xA


# --------------------------------------------------------------------- WebSocket


class WsClient:
    """Minimaler WebSocket-Client (RFC 6455) für die HA-API, nur Standardbibliothek."""

    def __init__(self, base_url, timeout=60):
        parsed = urlparse(base_url)
        secure = parsed.scheme == "https"
        host = parsed.hostname or "localhost"
        port = parsed.port or (443 if secure else 80)
        sock = socket.create_connection((host, port), timeout=timeout)
        if secure:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        self.sock = sock
        self._buf = b""
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            "GET /api/websocket HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(request.encode())
        status = self._read_head().split(b"\r\n", 1)[0]
        if b" 101 " not in status:
            raise ConnectionError(
                f"Kein WebSocket von HA: {status.decode(errors='replace')}"
            )

    def _fill(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise ConnectionError("HA hat die Verbindung beendet")
        self._buf += chunk

    def _read_head(self):
        while b"\r\n\r\n" not in self._buf:
            self._fill()
        head, self._buf = self._buf.split(b"\r\n\r\n", 1)
        return head

    def _exact(self, size):
        while len(self._buf) < size:
            self._fill()
        data, self._buf = self._buf[:size], self._buf[size:]
        return data

    def _read_frame(self):
        b1, b2 = self._exact(2)
        size = b2 & 0x7F
        if size == 126:
            size = struct.unpack("!H", self._exact(2))[0]
        elif size == 127:
            size = struct.unpack("!Q", self._exact(8))[0]
        mask = self._exact(4) if b2 & 0x80 else None
        data = self._exact(size)
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        return bool(b1 & 0x80), b1 & 0x0F, data

    def _send_frame(self, opcode, payload):
        size = len(payload)
        if size < 126:
            header = struct.pack("!BB", 0x80 | opcode, 0x80 | size)
        elif size < 65536:
            header = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, size)
        else:
            header = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, size)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def send_json(self, message):
        self._send_frame(OP_TEXT, json.dumps(message).encode())

    def recv_json(self):
        parts = []
        while True:
            fin, opcode, data = self._read_frame()
            if opcode == OP_PING:
                self._send_frame(OP_PONG, data)
                continue
            if opcode == OP_CLOSE:
                raise ConnectionError("HA hat die Verbindung geschlossen")
            if opcode in (OP_TEXT, OP_CONT):
                parts.append(data)
            if fin and parts:
                return json.loads(b"".join(parts))

    def close(self):
        try:
            self._send_frame(OP_CLOSE, b"")
        except OSError:
            pass  # Verbindung ist ohnehin weg
        self.sock.close()


# --------------------------------------------------------------------- HA-Statistik


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


POWER_UNITS = {"W": 1.0, "kW": 1000.0, "MW": 1_000_000.0}
SQL_DB_MAX = (
    "SELECT s.start_ts, s.max FROM statistics s "
    "JOIN statistics_meta m ON m.id = s.metadata_id "
    "WHERE m.statistic_id = ? AND s.start_ts >= ? AND s.start_ts < ? "
    "AND s.max IS NOT NULL"
)
SQL_DB_MEANS = (
    "SELECT m.statistic_id, m.unit_of_measurement, s.start_ts, s.mean "
    "FROM statistics s JOIN statistics_meta m ON m.id = s.metadata_id "
    "WHERE m.statistic_id IN ({marks}) AND s.start_ts >= ? AND s.start_ts < ? "
    "AND s.mean IS NOT NULL"
)


def _sqlite_uri(path):
    """Datei-URI für SQLite, auch für Netzfreigaben (\\\\host\\share → file:////host/share).

    Path.as_uri() setzt den Host als Authority, die SQLite ablehnt.
    """
    text = quote(os.path.abspath(path).replace("\\", "/"), safe="/:")
    return f"file://{text}" if text.startswith("/") else f"file:///{text}"


class HaDbStatistics:
    """Stundenmittel direkt aus der Recorder-Datenbank (home-assistant_v2.db).

    immutable=1: keine Sperren, die laufende HA-Instanz merkt nichts davon. Was noch im
    WAL steht (die letzten Minuten), fehlt; für den Import alter Stunden unerheblich.
    """

    def __init__(self, path):
        uri = f"{_sqlite_uri(path)}?mode=ro&immutable=1"
        self.db = sqlite3.connect(uri, uri=True)  # NOSONAR S8706: quote() im Pfad

    def hourly_means(self, entities, start, end):
        """{Stunde (ts): {Entität: W}} für [start, end); Einheit kW/MW wird umgerechnet."""
        sql = SQL_DB_MEANS.format(marks=",".join("?" * len(entities)))
        rows = self.db.execute(
            sql, (*entities, start, end)
        ).fetchall()  # NOSONAR S2077: nur Platzhalter eingesetzt
        out = {}
        for entity, unit, ts, mean in rows:
            factor = POWER_UNITS.get(unit)
            if factor is not None:  # keine Leistung (z. B. %): nicht verwendbar
                out.setdefault(int(ts), {})[entity] = mean * factor
        return out

    def hourly_max(self, entity, start, end):
        """{Stunde (ts): Höchstwert} eines Sensors (z. B. Ladestand in %) für [start, end)."""
        rows = self.db.execute(SQL_DB_MAX, (entity, start, end)).fetchall()
        return {int(ts): float(peak) for ts, peak in rows}

    def close(self):
        self.db.close()


def open_statistics(cfg, db_path=None):
    """Datenbank-Datei, wenn angegeben, sonst die WebSocket-API mit Token."""
    if db_path:
        return HaDbStatistics(db_path)
    if not cfg.get("ha_token"):
        raise ValueError(
            f"Kein Token: Umgebungsvariable {cfg['ha_token_env']} setzen "
            "oder --ha-db mit der Recorder-Datenbank angeben"
        )
    return HaStatistics(cfg["ha_url"], cfg["ha_token"])


class HaStatistics:
    """Stundenmittel von Leistungssensoren über die WebSocket-API."""

    def __init__(self, base_url, token, client=WsClient):
        self.ws = client(base_url)
        self._id = 0
        first = self.ws.recv_json()
        if first.get("type") != "auth_required":
            raise ConnectionError(f"Unerwartete Antwort von HA: {first.get('type')}")
        self.ws.send_json({"type": "auth", "access_token": token})
        reply = self.ws.recv_json()
        if reply.get("type") != "auth_ok":
            raise PermissionError("HA hat den Token abgelehnt")

    def _statistics(self, entities, start, end, types, units=None):
        """Antwort von recorder/statistics_during_period (stündlich) als {Entität: [Zeilen]}."""
        self._id += 1
        request = {
            "id": self._id,
            "type": "recorder/statistics_during_period",
            "start_time": _iso(start),
            "end_time": _iso(end),
            "statistic_ids": entities,
            "period": "hour",
            "types": types,
        }
        if units:
            request["units"] = units
        self.ws.send_json(request)
        reply = self.ws.recv_json()
        while reply.get("id") != self._id:  # fremde Nachrichten überspringen
            reply = self.ws.recv_json()
        if not reply.get("success"):
            message = (reply.get("error") or {}).get("message", "unbekannter Fehler")
            raise RuntimeError(f"HA-Statistik: {message}")
        return reply.get("result") or {}

    def hourly_means(self, entities, start, end):
        """{Stunde (ts): {Entität: W}} für [start, end)."""
        result = self._statistics(entities, start, end, ["mean"], {"power": "W"})
        return parse_means(result)

    def hourly_max(self, entity, start, end):
        """{Stunde (ts): Höchstwert} eines Sensors (z. B. Ladestand in %) für [start, end)."""
        result = self._statistics([entity], start, end, ["max"])
        parsed = parse_means(result, field="max")
        return {ts: values[entity] for ts, values in parsed.items() if entity in values}

    def close(self):
        self.ws.close()


def parse_means(result, field="mean"):
    """HA-Antwort {Entität: [{start, mean}]} → {Stunde: {Entität: Wert}}."""
    out = {}
    for entity, rows in result.items():
        for row in rows:
            mean = row.get(field)
            if mean is None:
                continue
            start = row["start"]
            # neuere HA-Versionen liefern Millisekunden, ältere ISO-Text
            ts = (
                int(start / 1000)
                if isinstance(start, (int, float))
                else int(datetime.fromisoformat(start).timestamp())
            )
            out.setdefault(ts, {})[entity] = float(mean)
    return out


# --------------------------------------------------------------------- Rechnung


def hourly_wh(channels, sources, mains_position, means):
    """{Kanal-Key: {Stunde: Wh}} aus den Stundenmitteln, wie die Erfassung rechnet."""
    out = {}
    main_keys = [c["key"] for c in channels if c.get("kind") == "main"]
    for hour, raw in means.items():
        values = {c["key"]: raw.get(c.get("entity")) for c in channels}
        mains = [values[k] for k in main_keys]
        split = source_split(sources, mains_position, raw, mains)
        for key, watts in (values | split).items():
            if watts is not None:
                out.setdefault(key, {})[hour] = watts  # 1 h × W = Wh
    return out


def chain_back(hours_wh, anchor_ts, anchor_energy):
    """Zählerstände [(ts, Wh)] für die Stunden vor anchor_ts, rückwärts verkettet.

    anchor_energy ist der eigene Zählerstand bei anchor_ts. Stunden ohne Wert zählen 0.
    """
    earlier = [h for h in hours_wh if h < anchor_ts]
    if not earlier:
        return []
    first = min(earlier)
    rows = []
    energy = anchor_energy
    hour = anchor_ts // HOUR * HOUR
    if hour < anchor_ts:  # angebrochene Stunde bis zum ersten eigenen Stand
        energy -= hours_wh.get(hour, 0.0) * (anchor_ts - hour) / HOUR
        rows.append((hour, energy))
    hour -= HOUR
    while hour >= first:
        energy -= hours_wh.get(hour, 0.0)
        rows.append((hour, energy))
        hour -= HOUR
    rows.reverse()
    return rows


# --------------------------------------------------------------------- Ablauf


def _entities(channels, sources):
    ents = [c["entity"] for c in channels if c.get("entity")]
    for role in ("grid", "pv", "battery"):
        ents += sources.get(role, {}).get("entities", [])
    return list(dict.fromkeys(ents))


def fetch_means(stats, entities, start, end):
    means = {}
    t = start
    while t < end:
        stop = min(t + CHUNK_S, end)
        chunk = stats.hourly_means(entities, t, stop)
        for hour, values in chunk.items():
            means.setdefault(hour, {}).update(values)
        LOG.info(
            "HA-Statistik %s bis %s: %d Stunden",
            _iso(t)[:10],
            _iso(stop)[:10],
            len(chunk),
        )
        t = stop
    return means


def soc_day_peaks(hourly_max):
    """{Stunde (ts): %} → {Tag 'JJJJ-MM-TT' (Ortszeit): höchster Wert des Tages}."""
    peaks = {}
    for ts, pct in hourly_max.items():
        day = iso_day(ts)
        peaks[day] = max(peaks.get(day, pct), pct)
    return peaks


def fetch_soc_peaks(stats, soc_entities, start, end):
    """Tageshöchststände des Ladestands aus der HA-Statistik; leer ohne Ladestand-Quelle."""
    if not soc_entities:
        return {}
    hours = {}
    t = start
    while t < end:
        stop = min(t + CHUNK_S, end)
        hours |= stats.hourly_max(soc_entities[0], t, stop)
        t = stop
    return soc_day_peaks(hours)


def run_import(store, cfg, stats, since=None):
    """Import ausführen und stats schließen; liefert {Kanal-Key: (Stunden, erste Stunde, kWh)}."""
    channels = cfg["channels"]
    sources = empty_sources() | store.json_setting("sources", {})
    position = store.setting("mains_position", MAINS_SUB)
    if position not in MAINS_POSITIONS:
        position = MAINS_SUB
    now = int(time.time()) // 60 * 60
    start = since if since is not None else now - DEFAULT_YEARS * 365 * 86400
    try:
        means = fetch_means(stats, _entities(channels, sources), start, now)
        peaks = fetch_soc_peaks(stats, sources["soc"]["entities"], start, now)
    finally:
        stats.close()
    plan = {}
    for key, hours in hourly_wh(channels, sources, position, means).items():
        anchor = store.first_ts_of(key)
        energy = store.energy_at(key, anchor) if anchor is not None else 0.0
        rows = chain_back(hours, anchor if anchor is not None else now, energy)
        if rows:
            plan[key] = (rows, (energy - rows[0][1]) / 1000)
    _write_soc_peaks(
        store, peaks
    )  # idempotent (behält den höheren Wert), braucht keine Sicherung
    if not plan:
        return {}
    backup = f"{cfg['db_path']}.vor-import-{time.strftime('%Y%m%d-%H%M%S')}"
    store.backup_to(backup)
    LOG.info("Sicherung: %s", backup)
    for key, (rows, _kwh) in plan.items():
        store.insert_hours(key, rows)
    return {key: (len(rows), rows[0][0], kwh) for key, (rows, kwh) in plan.items()}


def _write_soc_peaks(store, peaks):
    for day, pct in peaks.items():
        store.write_soc_max(day, pct)
    if peaks:
        LOG.info("Ladestand: Höchststände von %d Tagen übernommen", len(peaks))
