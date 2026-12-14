# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Schwellwert-Alarme je Kreis und Gruppe auf die Live-Leistung.

Ein Alarm beginnt, wenn der Wert mindestens die eingestellte Verzögerung (Standard 60 s)
ununterbrochen über der Schwelle lag; als Beginn gilt der erste Wert darüber. Er endet mit
dem ersten Wert, der nicht mehr darüber liegt. Kürzere Spitzen ergeben keinen Alarm.
Solange er läuft, wird nur der Höchstwert nachgeführt: eine Überschreitung ergibt genau
einen Eintrag, egal wie lange sie dauert.
Laufende Alarme überstehen einen Neustart (sie stehen ohne Ende in der Datenbank).
"""

import logging
import threading

from .analysis import sum_known

LOG = logging.getLogger("energie")

KIND_CHANNEL = "channel"
KIND_GROUP = "group"
SETTING_KEY = "alarm"
DEFAULT_DELAY_S = 60
MAX_DELAY_S = 3600


def clean_delay(value):
    """Verzögerung in Sekunden (0 = sofort); ValueError bei Unsinn."""
    try:
        delay = int(str(value).strip())
    except ValueError as exc:
        raise ValueError("Verzögerung muss eine ganze Zahl in Sekunden sein") from exc
    if not 0 <= delay <= MAX_DELAY_S:
        raise ValueError(f"Verzögerung: 0 bis {MAX_DELAY_S} Sekunden")
    return delay


class AlarmMonitor:
    def __init__(self, store):
        self.store = store
        self._lock = threading.Lock()
        self._targets = None  # Zwischenspeicher, wird nach Änderungen neu geladen
        self._delay = DEFAULT_DELAY_S
        self._pending = {}  # über der Schwelle, aber noch nicht lange genug
        # Beginn: Name, Wert, Schwelle, Schlüssel (Art, Ref, Alarm-Nr.; z. B. für den Push)
        self.on_open = lambda _name, _value, _threshold, _key: None
        # Ende: Name, Schwelle, Höchstwert, Dauer in Sekunden, Schlüssel
        self.on_close = lambda _name, _threshold, _peak, _seconds, _key: None
        self._open = {
            (a["kind"], a["ref"]): {
                "id": a["id"],
                "max": a["max_value"],
                "start": a["start_ts"],
            }
            for a in store.alarms(active_only=True)
        }

    def invalidate(self):
        """Nach Änderungen an Kreisen, Gruppen oder Schwellen aufrufen."""
        with self._lock:
            self._targets = None

    def delay_s(self):
        """Eingestellte Verzögerung in Sekunden."""
        value = self.store.json_setting(SETTING_KEY, {}).get("delay_s")
        return DEFAULT_DELAY_S if value is None else int(value)

    def _load_targets(self):
        """[(Art, Ref, Name, Schwelle W, Kanal-Keys)] aller Kreise/Gruppen mit Schwelle."""
        targets = [
            (KIND_CHANNEL, c["key"], c["name"], c["alarm_w"], [c["key"]])
            for c in self.store.channels()
            if c["alarm_w"] is not None
        ]
        targets += [
            (KIND_GROUP, str(g["id"]), g["name"], g["alarm_w"], g["members"])
            for g in self.store.groups()
            # ohne Mitglieder gäbe es nie einen Wert: ein offener Alarm liefe ewig weiter
            if g["alarm_w"] is not None and g["members"]
        ]
        return targets

    def check(self, live, now):
        """Einmal je Messung: live = {Kanal-Key: W}."""
        with self._lock:
            if self._targets is None:
                self._targets = self._load_targets()
                self._delay = self.delay_s()
            targets = self._targets
            seen = set()
            for kind, ref, name, threshold, members in targets:
                seen.add((kind, ref))
                # wie in der Gruppenzeile: Summe der bekannten Werte
                value = sum_known([live.get(k) for k in members])
                if value is not None:  # ohne Wert bleibt der Zustand, wie er ist
                    self._step((kind, ref), name, threshold, value, now)
            # Schwelle entfernt oder Kreis/Gruppe gelöscht: laufenden Alarm beenden
            for key in [k for k in self._pending if k not in seen]:
                del self._pending[key]
            for key in [k for k in self._open if k not in seen]:
                self.store.close_alarm(self._open.pop(key)["id"], now)

    def _step(self, key, name, threshold, value, now):
        current = self._open.get(key)
        if value <= threshold:
            self._pending.pop(key, None)
            if current is not None:
                self._finish(key, name, threshold, current, now)
        elif current is not None:
            if value > current["max"]:
                self.store.raise_alarm_max(current["id"], value, now)
                current["max"] = value
        else:
            self._rise(key, name, threshold, value, now)

    def _rise(self, key, name, threshold, value, now):
        """Wert über der Schwelle, noch kein Alarm: erst nach der Verzögerung öffnen."""
        pend = self._pending.setdefault(
            key, {"since": now, "first": value, "max": value}
        )
        pend["max"] = max(pend["max"], value)
        if now - pend["since"] < self._delay:
            return
        del self._pending[key]
        alarm_id = self.store.open_alarm(
            *key, name, threshold, pend["since"], pend["first"]
        )
        if pend["max"] > pend["first"]:
            self.store.raise_alarm_max(alarm_id, pend["max"], now)
        self._open[key] = {"id": alarm_id, "max": pend["max"], "start": pend["since"]}
        LOG.warning("Alarm %s: %.0f W, Schwelle %.0f W", name, value, threshold)
        self.on_open(name, value, threshold, (*key, alarm_id))

    def _finish(self, key, name, threshold, current, now):
        self.store.close_alarm(current["id"], now)
        del self._open[key]
        LOG.info("Alarm %s beendet", name)
        self.on_close(
            name,
            threshold,
            current["max"],
            now - current["start"],
            (*key, current["id"]),
        )
