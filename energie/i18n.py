# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Sprache der Texte, die der Server erzeugt (Fehlermeldungen, Push, Berichte, CSV).

Der Code enthält die deutschen Texte. Ist Englisch gewählt, ersetzt `tr` sie anhand der Tabelle
in `lang_en.py`. Texte mit eingesetzten Werten (`{}`) werden als Muster erkannt, auch wenn sie
schon formatiert sind. Unbekannte Texte bleiben deutsch.
"""

import re
import threading

from . import lang_en

DE, EN = "de", "en"
LANGUAGES = {DE: "Deutsch", EN: "English"}
# eigene Einstellung, nicht in "system": eine ältere Version schreibt "system" ohne Sprache neu
SETTING_KEY = "language"
# Felder mit Namen aus Nutzereingaben: nie übersetzen
USER_FIELDS = frozenset(
    {
        "name",
        "id",
        "key",
        "unit",
        "path",
        "entity",
        "entities",  # Kennungen der Messwerte je Rolle: werden unverändert zurückgesendet
        "import",  # Eingänge der Netzzähler (meters.import/export): Kennungen der Messwerte
        "export",
        "username",  # Benutzername eines Konnektors: wird beim Speichern zurückgesendet
        "serial",  # Seriennummer (Deye, SMA): Textfeld des Konnektors
        "slave",  # Modbus-Adresse (Deye)
        "interface",  # Netzwerkschnittstelle (SMA Energy Meter)
        "circuit_pattern",  # Namensmuster des ESPHome-Konnektors (Eingabe des Nutzers)
        "phase_pattern",
        "url",
        "address",
        "hostname",
        "host",
        "topic",
        "dir",  # Ordner der Sicherung: Eingabe des Nutzers, nie übersetzen
        "directory",
        "default_directory",
    }
)

_lock = threading.Lock()
_current = DE
_patterns = None


def clean_language(value):
    if not isinstance(value, str) or value not in LANGUAGES:
        raise ValueError(tr("Unbekannte Sprache"))
    return value


def set_language(code):
    global _current
    _current = code if isinstance(code, str) and code in LANGUAGES else DE


def language():
    return _current


def _compiled():
    """[(Muster, englische Vorlage)] für alle Texte mit Platzhaltern."""
    global _patterns
    with _lock:
        if _patterns is None:
            _patterns = [
                (
                    re.compile(
                        "(.*?)".join(re.escape(p) for p in german.split("{}")),
                        re.DOTALL,
                    ),
                    english,
                )
                for german, english in sorted(
                    lang_en.EN.items(), key=lambda item: -len(item[0].replace("{}", ""))
                )
                if "{}" in german
            ]
        return _patterns


def tr(text):
    """Deutschen Text in die gewählte Sprache bringen; alles andere bleibt unverändert."""
    return _tr(text, _current)


def _tr(text, code):
    if code == DE or not isinstance(text, str):
        return text
    hit = lang_en.EN.get(text)
    if hit is not None:
        return hit
    for pattern, english in _compiled():
        if found := pattern.fullmatch(text):
            return english.format(*found.groups())
    return text


def fmt(template, *args):
    """Vorlage mit `{}` übersetzen und füllen (für selbst gebaute Meldungen)."""
    text = lang_en.EN.get(template, template) if _current == EN else template
    return text.format(*args)


def translate(payload):
    """Alle Texte einer JSON-Antwort übersetzen (außer Felder mit Nutzereingaben).

    Die Sprache wird einmal gelesen: Wechselt sie während der Übersetzung (anderer Aufruf),
    bleibt die Antwort trotzdem einsprachig."""
    code = _current
    return payload if code == DE else _translate(payload, code)


def _translate(payload, code):
    if isinstance(payload, str):
        return _tr(payload, code)
    if isinstance(payload, list):
        return [_translate(item, code) for item in payload]
    if isinstance(payload, dict):
        return {
            key: value if key in USER_FIELDS else _translate(value, code)
            for key, value in payload.items()
        }
    return payload


def month_name(number):
    """Monatsname (1 bis 12)."""
    return (lang_en.MONTHS if _current == EN else GERMAN_MONTHS)[number - 1]


def weekday_name(index):
    """Wochentag (0 = Montag)."""
    return (lang_en.WEEKDAYS if _current == EN else GERMAN_WEEKDAYS)[index]


GERMAN_MONTHS = (
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
)
GERMAN_WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
