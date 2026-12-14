# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Erfassung: liest die Kanäle zyklisch, integriert die Leistung zu Wh und speichert."""

import logging
import threading
import time

from .config import STORE_KEYS, is_reserved_key
from .flows import (
    MAINS_SUB,
    METER_STORE_KEYS,
    active_roles,
    empty_sources,
    role_power,
    source_split,
)
from .periods import iso_day

LOG = logging.getLogger("energie")

MAX_GAP_S = 60  # Lücken länger als eine Minute zählen nur eine Minute mit


class Collector(threading.Thread):
    """Speichert jede Minute den Zählerstand, zur vollen Stunde auch dauerhaft."""

    def __init__(
        self, store, reader, channels, poll_seconds, retention_days=35, connectors=None
    ):
        super().__init__(name="collector", daemon=True)
        self.store = store
        self.reader = reader
        self.connectors = connectors  # ConnectorManager oder None
        self.channels = channels
        self.poll = poll_seconds
        self.retention_s = max(int(retention_days), 2) * 86400
        self._lock = threading.Lock()
        self.energy = {c["key"]: 0.0 for c in channels}
        # Stände früherer Kreise mit heute abgelehntem Namen nicht fortschreiben; Quellen- und
        # Zählernamen gehören der Erfassung selbst
        self.energy |= {
            key: wh
            for key, wh in store.last_energy().items()
            if key in STORE_KEYS or not is_reserved_key(key)
        }
        self.live = {}
        self._last_seen = {}
        self._saved_minute = None
        self._soc_peak = None  # (Tag, höchster Ladestand), wird jede Minute gespeichert
        self.sources = empty_sources()
        self.mains_position = MAINS_SUB
        # Kennung des Konnektors für die Kreise, leer = Reader
        self.channel_connector = ""
        # Eingänge der Netzzähler-Stände: {"import": Eingang, "export": Eingang}
        self.meters = {}
        self.on_live = lambda _live, _now: None  # z. B. AlarmMonitor.check

    def configure(self, sources, mains_position):
        """Rollen-Zuordnung für Netz, PV, Batterie und Ladestand übernehmen."""
        with self._lock:
            self.sources = sources
            self.mains_position = mains_position

    def set_channel_connector(self, connector_id):
        """Kreise und Hauptphasen von diesem Konnektor lesen ('' = vom Reader)."""
        with self._lock:
            self.channel_connector = connector_id or ""

    def _read_channels(self, now):
        """Leistung je Kanal: vom gewählten Konnektor (Wert 'kanal') oder vom Reader."""
        with self._lock:
            connector_id = self.channel_connector
        if not connector_id:
            return self.reader.read(self.channels, now)
        entities = {c["key"]: f"{connector_id}:{c['key']}" for c in self.channels}
        if not (self.connectors and self.connectors.owns(f"{connector_id}:")):
            return dict.fromkeys(entities)  # Konnektor aus oder gelöscht: keine Werte
        raw = self.connectors.read_entities(list(entities.values()), now)
        return {key: raw.get(entity) for key, entity in entities.items()}

    def _source_values(self, values, now):
        """Getrennte Zähler-Leistungen (grid_import, pv, …) und Ladestand.

        Läuft ohne Sperre, weil der Reader über das Netz lesen kann.
        """
        with self._lock:
            sources, position = self.sources, self.mains_position
        roles = active_roles(sources, position)
        entities = [e for r in roles for e in sources.get(r, {}).get("entities", [])]
        raw = self._read_entities(entities, now)
        mains = [values.get(c["key"]) for c in self.channels if c["kind"] == "main"]
        split = source_split(sources, position, raw, mains)
        soc = role_power(sources["soc"], raw) if "soc" in roles else None
        return split, soc

    def configure_meters(self, meters):
        """Eingänge der Zählerstände (kWh) des Netzzählers; sie werden mit aufgezeichnet."""
        with self._lock:
            self.meters = dict(meters)

    def _meter_readings(self, now):
        """{Speicherschlüssel: Zählerstand in Wh} der gerade lesbaren Zählerstände."""
        with self._lock:
            inputs = {k: e for k, e in self.meters.items() if e}
        if not inputs:
            return {}
        raw = self._read_entities(list(inputs.values()), now)
        return {
            METER_STORE_KEYS[key]: raw[entity] * 1000
            for key, entity in inputs.items()
            if raw.get(entity) is not None
        }

    def _read_entities(self, entities, now):
        """Eingänge lesen: 'kennung:wert' kommt von einem Konnektor, der Rest vom Reader."""
        own = [e for e in entities if self.connectors and self.connectors.owns(e)]
        other = [e for e in entities if e not in own]
        raw = self.reader.read_entities(other, now) if other else {}
        if own:
            raw |= self.connectors.read_entities(own, now)
        return raw

    def run(self):
        while True:
            try:
                self.tick(time.time())
            except Exception:  # eine Messung darf die Erfassung nicht stoppen
                LOG.exception("Messung fehlgeschlagen")
            time.sleep(self.poll)

    def tick(self, now):
        values = self._read_channels(now)
        split, soc = self._source_values(values, now)
        readings = self._meter_readings(now)
        entries = peak = None
        with self._lock:
            # Zählerstand statt Leistung: nicht integrieren; fehlt er, bleibt der letzte Stand
            self.energy |= readings
            for key, watts in (values | split).items():
                self._integrate(key, watts, now)
            if soc is None:
                self.live.pop("soc", None)
            else:
                self.live["soc"] = soc
                self._track_soc(soc, now)
            live = dict(self.live)
            minute = int(now // 60) * 60
            if minute != self._saved_minute:
                self._saved_minute = minute
                entries = [
                    (k, self.energy.get(k, 0.0), self.live.get(k)) for k in self.energy
                ]
                peak = self._soc_peak
        try:
            self.on_live(live, now)
        except Exception:  # Alarmprüfung darf das Speichern nicht verhindern
            LOG.exception("Alarmprüfung fehlgeschlagen")
        if entries is None:
            return
        full_hour = minute % 3600 == 0
        self.store.write_samples(minute, entries, hourly=full_hour)
        if peak is not None:
            self.store.write_soc_max(*peak)
        if full_hour:
            self.store.purge_minutes(minute - self.retention_s)

    def _track_soc(self, soc, now):
        """Höchsten Ladestand des laufenden Tages merken (unter der Sperre aufrufen)."""
        day = iso_day(now)
        if self._soc_peak is None or self._soc_peak[0] != day:
            self._soc_peak = (day, soc)
        else:
            self._soc_peak = (day, max(self._soc_peak[1], soc))

    def _integrate(self, key, watts, now):
        if watts is None:
            self.live.pop(key, None)
            return
        prev = self._last_seen.get(key)
        if prev is not None:
            hours = min(now - prev, MAX_GAP_S) / 3600
            self.energy[key] = self.energy.get(key, 0.0) + watts * hours
        self._last_seen[key] = now
        self.live[key] = watts

    def snapshot(self):
        with self._lock:
            return dict(self.energy), dict(self.live)
