# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Messquellen: Testwerte, Home-Assistant-Abfrage und Push (HA oder ESPHome schickt die Werte)."""

import json
import math
import random
import threading
import urllib.request

STALE_S = 180  # Push-Werte älter als drei Minuten gelten als fehlend


def to_watts(raw):
    """Zahl oder None für 'unavailable', 'unknown' und ungültige Werte."""
    try:
        watts = float(raw)
    except (TypeError, ValueError):
        return None
    return watts if math.isfinite(watts) else None


def _sim_watts(index, now):
    """Plausible Testwerte mit Tagesschwankung, damit die Seite ohne Vue 3 prüfbar ist."""
    base = 15 + (index * 37) % 400
    wave = 0.5 + 0.5 * math.sin(now / (900 + 60 * index))
    return round(base * wave * random.uniform(0.9, 1.1), 1)


class SimReader:
    def read_entities(self, _entities, _now):
        return {}  # Testquelle kennt kein Netz, PV oder Batterie

    def read(self, channels, now):
        circuits = [c for c in channels if c["kind"] == "circuit"]
        values = {c["key"]: _sim_watts(i, now) for i, c in enumerate(circuits)}
        for phase in ("L1", "L2", "L3"):
            on_phase = sum(values[c["key"]] for c in circuits if c["phase"] == phase)
            for c in channels:
                if c["kind"] == "main" and c["phase"] == phase:
                    values[c["key"]] = round(on_phase * random.uniform(1.05, 1.15), 1)
        return values


class HaReader:
    def __init__(self, base_url, token):
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"}

    def read(self, channels, _now):
        return {c["key"]: self._state(c["entity"]) for c in channels}

    def read_entities(self, entities, _now):
        return {e: self._state(e) for e in entities}

    def _state(self, entity):
        req = urllib.request.Request(
            f"{self.base_url}/api/states/{entity}", headers=self.headers
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return to_watts(json.load(resp)["state"])
        except (OSError, ValueError, KeyError):
            return None  # Netzfehler, unbekannte Entität


class PushReader:
    """Quelle 'push': HA oder ESPHome schickt die Werte je Entität per /api/ingest.

    Veraltete Werte gelten als fehlend.
    """

    MAX_ENTITIES = 500  # Schutz gegen unbegrenztes Wachstum

    def __init__(self):
        self._lock = threading.Lock()
        self._values = {}
        self._seen = {}

    def update(self, values, now):
        """values: {entität: W}. Liefert die Zahl der übernommenen Werte."""
        accepted = 0
        with self._lock:
            for entity, watts in values.items():
                if (
                    entity not in self._values
                    and len(self._values) >= self.MAX_ENTITIES
                ):
                    continue
                self._values[entity] = watts
                self._seen[entity] = now
                accepted += 1
        return accepted

    def _fresh(self, entity, now):
        if now - self._seen.get(entity, 0) > STALE_S:
            return None
        return self._values.get(entity)

    def read_entities(self, entities, now):
        with self._lock:
            return {e: self._fresh(e, now) for e in entities}

    def read(self, channels, now):
        with self._lock:
            return {c["key"]: self._fresh(c["entity"], now) for c in channels}

    def available(self, now):
        """Aktuell gemeldete Entitäten mit Wert, für die Zuordnung in der Oberfläche."""
        with self._lock:
            return {
                e: v
                for e, v in sorted(self._values.items())
                if now - self._seen.get(e, 0) <= STALE_S
            }


def make_reader(cfg):
    if cfg["source"] == "ha":
        if not cfg["ha_token"]:
            raise SystemExit(
                f"Quelle 'ha' braucht einen Token in der Umgebungsvariable {cfg['ha_token_env']}"
            )
        return HaReader(cfg["ha_url"], cfg["ha_token"])
    if cfg["source"] == "push":
        return PushReader()
    return SimReader()
