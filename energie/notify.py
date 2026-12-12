# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Push aufs Handy über ntfy (App für Android/iOS, Server ntfy.sh oder eigener).

Eingestellt wird die Adresse des Themas, z. B. https://ntfy.sh/energie-x7k2…, optional
mit Zugangstoken. Gesendet wird im Hintergrund, damit die Messung nicht wartet.

Optionen (Einstellungen → Push):
- Entwarnung senden; sie ersetzt die Warnung auf dem Handy (ntfy-Sequenz-ID, Server ab
  2.16 und Android-App ab 1.22.2, ältere zeigen beide Meldungen),
- Ruhezeit: in dieser Zeit wird nichts gesendet; auf Wunsch kommt danach eine Sammelmeldung,
- Berichte, auch der tägliche aktuelle Stand (siehe reports.py).
"""

import json
import logging
import re
import sqlite3
import threading
import time
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from .i18n import EN, fmt, language

LOG = logging.getLogger("energie")

SETTING_KEY = "push"
QUEUE_KEY = "push_queue"
TIMEOUT_S = 10
TOPIC_MAX = 64
QUEUE_MAX = 50
DIGEST_LINES = 15
PRIORITY_HIGH = 4
PRIORITY_DEFAULT = 3
TAG_WARNING = "warning"
TAG_CLEARED = "white_check_mark"
TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

DEFAULTS = {
    "clear": True,
    "replace": True,
    "quiet": {"enabled": False, "start": "22:00", "end": "07:00", "resend": True},
    "reports": {
        "day": False,
        "week": False,
        "month": False,
        "now": False,
        "time": "08:00",
    },
}


def split_topic_url(url):
    """https://host/pfad/thema → (https://host/pfad/, thema); ValueError bei ungültiger Adresse."""
    parts = urlsplit(str(url).strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("Adresse muss mit http:// oder https:// beginnen")
    base_path, _, topic = parts.path.rstrip("/").rpartition("/")
    if (
        not topic
        or len(topic) > TOPIC_MAX
        or not topic.replace("-", "").replace("_", "").isalnum()
    ):
        raise ValueError(
            "Am Ende der Adresse fehlt das Thema (Buchstaben, Ziffern, - und _)"
        )
    return urlunsplit((parts.scheme, parts.netloc, f"{base_path}/", "", "")), topic


def watts_text(value):
    """2500.4 → '2.500 W' (deutsche Tausenderpunkte), auf Englisch '2,500 W'."""
    text = f"{value:,.0f} W"
    return text if language() == EN else text.replace(",", ".")


def duration_text(seconds):
    """75 → '1 min', 3700 → '1 h 1 min', unter einer Minute '< 1 min'."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "< 1 min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def _minutes(text):
    hours, minutes = text.split(":")
    return int(hours) * 60 + int(minutes)


def in_quiet(quiet, now):
    """Liegt now (Unix-Zeit) in der Ruhezeit? Sie darf über Mitternacht gehen."""
    if not quiet["enabled"]:
        return False
    local = time.localtime(now)
    minute = local.tm_hour * 60 + local.tm_min
    start, end = _minutes(quiet["start"]), _minutes(quiet["end"])
    if start == end:
        return False
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def _clock(value, default, label):
    text = str(value if value is not None else default).strip()
    if not TIME_PATTERN.match(text):
        raise ValueError(f"{label}: Uhrzeit im Format HH:MM erwartet")
    return text


def clean_options(raw):
    """Prüft die Optionen aus der Oberfläche; fehlende Felder bekommen die Standardwerte."""
    raw = raw if isinstance(raw, dict) else {}
    quiet_in = raw.get("quiet") if isinstance(raw.get("quiet"), dict) else {}
    reports_in = raw.get("reports") if isinstance(raw.get("reports"), dict) else {}
    quiet_default, reports_default = DEFAULTS["quiet"], DEFAULTS["reports"]
    return {
        "clear": bool(raw.get("clear", DEFAULTS["clear"])),
        "replace": bool(raw.get("replace", DEFAULTS["replace"])),
        "quiet": {
            "enabled": bool(quiet_in.get("enabled", quiet_default["enabled"])),
            "start": _clock(
                quiet_in.get("start"), quiet_default["start"], "Ruhezeit ab"
            ),
            "end": _clock(quiet_in.get("end"), quiet_default["end"], "Ruhezeit bis"),
            "resend": bool(quiet_in.get("resend", quiet_default["resend"])),
        },
        "reports": {
            "day": bool(reports_in.get("day", False)),
            "week": bool(reports_in.get("week", False)),
            "month": bool(reports_in.get("month", False)),
            "now": bool(reports_in.get("now", False)),
            "time": _clock(reports_in.get("time"), reports_default["time"], "Berichte"),
        },
    }


def sequence_id(key):
    """Je Alarm eine eigene Sequenz: die Entwarnung ersetzt nur die Warnung desselben Alarms.

    Eine gemeinsame Sequenz je Kreis würde den nächsten Alarm still in die alte Entwarnung
    hineinschreiben, auf dem Handy käme dann kein neuer Alarmton. ntfy erlaubt nur
    Buchstaben, Ziffern, - und _ (höchstens 64 Zeichen).
    """
    if not key:
        return None
    return re.sub(r"[^A-Za-z0-9_-]", "_", "alarm-" + "-".join(map(str, key)))[:64]


def alarm_marks(key, phase):
    """Alarm-Nr. (letzter Teil des Schlüssels) für den Push-Status, sonst nichts."""
    if len(key) >= 3 and isinstance(key[-1], int):
        return ((key[-1], phase),)
    return ()


class Notifier:
    def __init__(self, store):
        self.store = store
        self._queue_lock = threading.Lock()

    def config(self):
        """Adresse, Token und Optionen; leere Adresse = Push aus."""
        cfg = self.store.json_setting(SETTING_KEY, {})
        options = clean_options(cfg)
        return {
            "url": str(cfg.get("url") or ""),
            "token": str(cfg.get("token") or ""),
            **options,
        }

    def save(self, url, token=None, options=None):
        """Speichert Adresse und Optionen; token None = bisheriges Token behalten, "" = löschen.

        options None = bisherige Optionen behalten.
        """
        url = str(url or "").strip()
        if url:
            split_topic_url(url)
        old = self.config()
        if token is None:
            # ein neues Ziel bekommt nicht das alte Token mitgeschickt
            token = old["token"] if url == old["url"] else ""
        else:
            token = str(token).strip()
        keep = {k: old[k] for k in DEFAULTS}
        opts = keep if options is None else clean_options(options)
        self.store.set_json_setting(
            SETTING_KEY, {"url": url, "token": token if url else "", **opts}
        )

    def send(
        self,
        title,
        message,
        priority=PRIORITY_HIGH,
        tag=TAG_WARNING,
        sequence=None,
    ):
        """Sendet sofort; wirft OSError/ValueError bei Fehlern (für den Test-Knopf)."""
        cfg = self.config()
        if not cfg["url"]:
            raise ValueError("Keine Push-Adresse eingestellt")
        base, topic = split_topic_url(cfg["url"])
        body = {
            "topic": topic,
            "title": title,
            "message": message,
            "priority": priority,
            "tags": [tag],
        }
        if sequence:
            body["sequence_id"] = sequence
        headers = {"Content-Type": "application/json"}
        if cfg["token"]:
            headers["Authorization"] = f"Bearer {cfg['token']}"
        req = urllib.request.Request(
            base, json.dumps(body).encode("utf-8"), headers, method="POST"
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            resp.read()

    def send_later(self, title, message, marks=(), **options):
        """Im Hintergrund senden; Fehler landen im Log, die Messung läuft weiter.

        marks: [(Alarm-Nr., "start"|"end")], deren Push-Ergebnis in der Alarmliste steht.
        """

        def run():
            try:
                self.send(title, message, **options)
            except (OSError, ValueError) as exc:
                LOG.warning("Push fehlgeschlagen: %s", exc)
                self._mark(marks, False)
            else:
                self._mark(marks, True)

        thread = threading.Thread(target=run, name="push", daemon=True)
        thread.start()
        return thread

    # ------------------------------------------------------------------ Ruhezeit

    def _mark(self, marks, ok):
        for alarm_id, phase in marks:
            try:
                self.store.set_alarm_push(alarm_id, phase, ok)
            except sqlite3.Error as exc:
                LOG.warning("Push-Ergebnis nicht gespeichert: %s", exc)

    def notify(self, title, message, now=None, marks=(), **options):
        """Meldung senden, in der Ruhezeit zurückhalten (oder verwerfen, ohne Nachsenden)."""
        cfg = self.config()
        if not cfg["url"]:
            return
        now = time.time() if now is None else now
        if not in_quiet(cfg["quiet"], now):
            if marks:
                options["marks"] = marks
            self.send_later(title, message, **options)
        elif cfg["quiet"]["resend"]:
            self._hold(now, title, message, marks)

    def _hold(self, now, title, message, marks=()):
        with self._queue_lock:
            queue = self.store.json_setting(QUEUE_KEY, [])
            item = {"ts": now, "title": title, "message": message}
            if marks:
                item["marks"] = [list(m) for m in marks]
            queue.append(item)
            self.store.set_json_setting(QUEUE_KEY, queue[-QUEUE_MAX:])

    def flush_queue(self, now=None):
        """Nach der Ruhezeit: zurückgehaltene Meldungen als eine Sammelmeldung senden."""
        now = time.time() if now is None else now
        cfg = self.config()
        if not cfg["url"] or in_quiet(cfg["quiet"], now):
            return
        with self._queue_lock:
            queue = self.store.json_setting(QUEUE_KEY, [])
            if not queue:
                return
            self.store.set_json_setting(QUEUE_KEY, [])
        marks = [tuple(m) for item in queue for m in item.get("marks", [])]
        self.send_later(
            *digest(queue),
            marks=marks,
            priority=PRIORITY_DEFAULT,
            tag=TAG_WARNING,
        )

    # ------------------------------------------------------------------ Alarme

    def alarm(self, name, value, threshold, key=()):
        self.notify(
            fmt("Alarm {}", name),
            fmt("{}, Schwelle {}", watts_text(value), watts_text(threshold)),
            priority=PRIORITY_HIGH,
            tag=TAG_WARNING,
            sequence=sequence_id(key),
            marks=alarm_marks(key, "start"),
        )

    def cleared(self, name, threshold, peak, seconds, key=()):
        """Entwarnung: der Wert liegt wieder unter der Schwelle."""
        cfg = self.config()
        if not cfg["clear"]:
            return
        self.notify(
            fmt("Entwarnung {}", name),
            fmt(
                "Wieder unter {} nach {}, Höchstwert {}",
                watts_text(threshold),
                duration_text(seconds),
                watts_text(peak),
            ),
            priority=PRIORITY_DEFAULT,
            tag=TAG_CLEARED,
            sequence=sequence_id(key) if cfg["replace"] else None,
            marks=alarm_marks(key, "end"),
        )


def digest(queue):
    """(Titel, Text) der Sammelmeldung über die in der Ruhezeit zurückgehaltenen Meldungen."""
    count = len(queue)
    shown = queue[-DIGEST_LINES:]
    lines = [
        f"{time.strftime('%H:%M', time.localtime(item['ts']))} {item['title']}: {item['message']}"
        for item in shown
    ]
    if count > len(shown):
        lines.insert(0, fmt("… {} ältere Meldungen", count - len(shown)))
    if count == 1:
        plural = ""
    elif language() == EN:
        plural = "s"
    else:
        plural = "en"
    return fmt("{} Meldung{} aus der Ruhezeit", count, plural), "\n".join(lines)
