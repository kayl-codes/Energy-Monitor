# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Verwaltung der Konnektor-Instanzen: Einstellungen speichern, je Instanz zyklisch abfragen."""

import logging
import re
import threading
import time

from .base import TYPES, ConnectorError

LOG = logging.getLogger("energie")

SETTING = "connectors"
MASK = "********"  # Platzhalter für gespeicherte Geheimnisse (Passwort, Token)
MAX_CONNECTORS = 20
NAME_MAX = 40
MIN_INTERVAL_S, MAX_INTERVAL_S, DEFAULT_INTERVAL_S = 1, 3600, 5
STALE_MIN_S = 15  # ältere Werte gelten als fehlend: mindestens 15 s, sonst das Dreifache des Intervalls
UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def make_slug(name, taken):
    """Kennung aus dem Namen, z. B. 'Shelly Büro' → 'shelly-buero'; eindeutig gegenüber taken."""
    base = re.sub(r"[^a-z0-9]+", "-", name.lower().translate(UMLAUTS)).strip("-")[:20]
    base = base or "konnektor"
    slug, n = base, 1
    while slug in taken:
        n += 1
        slug = f"{base}-{n}"
    return slug


def entity_name(connector_id, signal):
    return f"{connector_id}:{signal}"


class Runner(threading.Thread):
    """Fragt eine Instanz im eingestellten Takt ab und merkt sich den letzten Stand."""

    def __init__(self, spec, connector):
        super().__init__(name=f"connector-{spec['id']}", daemon=True)
        self.spec = spec
        self.connector = connector
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self.values = {}
        self.problems = {}
        self.error = None
        self.ok_ts = None
        self.tried = False

    def run(self):
        while not self._stop_event.is_set():
            self.poll(time.time())
            self._stop_event.wait(self.spec["interval"])

    def poll(self, now):
        try:
            values, problems = self.connector.read()
            error = None
        except ConnectorError as exc:
            values, problems, error = {}, {}, str(exc)
        except Exception:  # ein defekter Konnektor darf die Erfassung nicht stoppen
            LOG.exception("Konnektor %s fehlgeschlagen", self.spec["id"])
            values, problems, error = {}, {}, "Unerwarteter Fehler, siehe Protokoll"
        with self._lock:
            self.values, self.problems, self.error, self.tried = (
                values,
                problems,
                error,
                True,
            )
            if error is None:
                self.ok_ts = now

    def stop(self):
        self._stop_event.set()

    def fresh(self, now):
        """Aktuelle Werte; leer bei Fehler oder veralteten Daten."""
        limit = max(STALE_MIN_S, 3 * self.spec["interval"])
        with self._lock:
            if self.error or self.ok_ts is None or now - self.ok_ts > limit:
                return {}
            return dict(self.values)

    def status(self, now):
        with self._lock:
            if not self.tried:
                state = "wait"
            else:
                state = "error" if self.error else "ok"
            signals = [
                {
                    "name": name,
                    "entity": entity_name(self.spec["id"], name),
                    "value": value,
                    "unit": self.connector.unit(name),
                    "problem": self.problems.get(name),
                }
                for name, value in self.values.items()
            ]
            age = None if self.ok_ts is None else round(now - self.ok_ts)
            return {
                "state": state,
                "error": self.error,
                "age_s": age,
                "signals": signals,
            }


class ConnectorManager:
    def __init__(self, store):
        self.store = store
        self._lock = threading.RLock()
        self.runners = {}

    # ------------------------------------------------------------------ Einstellungen

    def specs(self):
        stored = self.store.json_setting(SETTING, [])
        if not isinstance(stored, list):
            return []
        return [s for s in stored if isinstance(s, dict) and s.get("type") in TYPES]

    @staticmethod
    def public(spec):
        """Einstellungen für die Oberfläche: Geheimnisse nur als Platzhalter."""
        cls = TYPES[spec["type"]]
        config = dict(spec["config"])
        for key in cls.secret_keys():
            config[key] = MASK if config.get(key) else ""
        return spec | {"config": config}

    def _clean_spec(self, raw, old, specs):
        cls = TYPES.get(str(raw.get("type")))
        if cls is None:
            raise ValueError("Unbekannter Konnektor-Typ")
        if old is not None and old["type"] != cls.type:
            raise ValueError("Der Typ lässt sich nachträglich nicht ändern")
        name = str(raw.get("name", "")).strip()
        if not 1 <= len(name) <= NAME_MAX:
            raise ValueError(f"Name: 1 bis {NAME_MAX} Zeichen")
        try:
            given = raw.get("interval")
            blank = given is None or str(given).strip() == ""
            interval = DEFAULT_INTERVAL_S if blank else int(given)
        except (TypeError, ValueError) as exc:
            raise ValueError("Abfrage-Intervall muss eine ganze Zahl sein") from exc
        if not MIN_INTERVAL_S <= interval <= MAX_INTERVAL_S:
            raise ValueError(
                f"Abfrage-Intervall: {MIN_INTERVAL_S} bis {MAX_INTERVAL_S} Sekunden"
            )
        config = dict(raw.get("config") if isinstance(raw.get("config"), dict) else {})
        stored = old["config"] if old else {}
        for key in cls.secret_keys():
            if config.get(key) == MASK:
                config[key] = stored.get(key, "")
        return {
            "id": old["id"] if old else make_slug(name, {s["id"] for s in specs}),
            "type": cls.type,
            "name": name,
            "enabled": bool(raw.get("enabled", True)),
            "interval": interval,
            "config": cls.clean(config),
        }

    def _find(self, specs, connector_id):
        old = next((s for s in specs if s["id"] == connector_id), None)
        if connector_id and old is None:
            raise ValueError("Unbekannter Konnektor")
        return old

    def save(self, raw):
        """Legt einen Konnektor an oder ändert ihn; liefert die gespeicherten Einstellungen."""
        with self._lock:
            specs = self.specs()
            old = self._find(specs, raw.get("id"))
            if old is None and len(specs) >= MAX_CONNECTORS:
                raise ValueError(f"Höchstens {MAX_CONNECTORS} Konnektoren")
            spec = self._clean_spec(raw, old, specs)
            if old is None:
                specs.append(spec)
            else:
                specs = [spec if s["id"] == spec["id"] else s for s in specs]
            self.store.set_json_setting(SETTING, specs)
            self._stop(spec["id"])
            self._launch(spec)
        return self.public(spec)

    def delete(self, connector_id):
        with self._lock:
            specs = self.specs()
            if self._find(specs, connector_id) is None:
                raise ValueError("Unbekannter Konnektor")
            self.store.set_json_setting(
                SETTING, [s for s in specs if s["id"] != connector_id]
            )
            self._stop(connector_id)

    def test(self, raw):
        """Ein einzelner Abruf mit den (noch ungespeicherten) Einstellungen."""
        specs = self.specs()
        spec = self._clean_spec(raw, self._find(specs, raw.get("id")), specs)
        connector = TYPES[spec["type"]](spec["config"])
        try:
            values, problems = connector.read()
        except ConnectorError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "values": [
                {
                    "name": name,
                    "entity": entity_name(spec["id"], name),
                    "value": value,
                    "unit": connector.unit(name),
                    "problem": problems.get(name),
                }
                for name, value in values.items()
            ],
        }

    # ------------------------------------------------------------------ Betrieb

    def start(self):
        for spec in self.specs():
            self._launch(spec)

    def _launch(self, spec):
        if not spec["enabled"]:
            return
        cls = TYPES[spec["type"]]
        try:
            connector = cls(cls.clean(spec["config"]))
        except (ValueError, TypeError):
            LOG.warning(
                "Konnektor %s: ungültige Einstellungen, nicht gestartet", spec["id"]
            )
            return
        runner = Runner(spec, connector)
        self.runners[spec["id"]] = runner
        runner.start()

    def _stop(self, connector_id):
        runner = self.runners.pop(connector_id, None)
        if runner is not None:
            runner.stop()

    def stop_all(self):
        for connector_id in list(self.runners):  # NOSONAR S7504: _stop ändert runners
            self._stop(connector_id)

    def owns(self, entity):
        """Gehört der Eingang (z. B. 'shelly1:apower') zu einem laufenden Konnektor?"""
        prefix, sep, _ = str(entity).partition(":")
        return bool(sep) and prefix in self.runners

    def read_entities(self, entities, now):
        out, cache = {}, {}
        for entity in entities:
            connector_id, _, signal = entity.partition(":")
            runner = self.runners.get(connector_id)
            if runner is None:
                continue
            if connector_id not in cache:
                cache[connector_id] = runner.fresh(now)
            out[entity] = cache[connector_id].get(signal)
        return out

    def available(self, now):
        """Aktuelle Werte aller Konnektoren für die Zuordnung in der Oberfläche."""
        out = {}
        # Schnappschuss: runners ändert sich beim Speichern der Einstellungen
        runners = list(self.runners.items())
        for connector_id, runner in runners:
            for name, value in runner.fresh(now).items():
                if value is not None:
                    out[entity_name(connector_id, name)] = value
        return out

    def entity_info(self, now, channel_keys=()):
        """Je Eingang mit aktuellem Wert: Einheit und ob er ein Kreis oder eine Hauptphase ist.

        Die Oberfläche filtert damit die Vorschläge je Quelle (Leistung, Ladestand, Zählerstand);
        Kreise und Hauptphasen gehören in keine Quelle.
        """
        out = {}
        # Schnappschuss: runners ändert sich beim Speichern der Einstellungen
        runners = list(self.runners.items())
        for connector_id, runner in runners:
            circuits = TYPES[runner.spec["type"]].provides_channels
            for name, value in runner.fresh(now).items():
                if value is not None:
                    out[entity_name(connector_id, name)] = {
                        "unit": runner.connector.unit(name),
                        "channel": circuits and name in channel_keys,
                    }
        return out

    def status(self, now):
        items = []
        for spec in self.specs():
            runner = self.runners.get(spec["id"])
            state = runner.status(now) if runner else {"state": "off", "signals": []}
            items.append(self.public(spec) | {"status": state})
        return items
