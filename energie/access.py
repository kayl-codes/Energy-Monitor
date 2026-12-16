# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Freigaben eines Kontos: welche Kreise und Gruppen es sehen darf.

Gilt nur für Konten mit der Rolle `user` und einer Liste freigegebener Kreise. Ohne Liste
(`None`, etwa Konten aus älteren Versionen) und für Administratoren sind alle Werte sichtbar.
Jede andere Rolle bekommt nichts (fail-closed). Eine Gruppe ist nur dann sichtbar, wenn alle ihre
Kreise freigegeben sind: ihre Summe würde sonst den Verbrauch der fehlenden Kreise verraten.

Dieses Modul enthält nur die Regeln und das Lesen und Schreiben der gespeicherten Angaben. Die
Auswertung, Serien, Alarme und Export nutzen es in späteren Schritten, Rolle für Rolle.
"""

import json

from .i18n import fmt

ADMIN = "admin"  # wie auth.ADMIN; hier nicht importiert, damit store → access ohne Zyklus bleibt
USER = "user"  # wie auth.USER

FLAGS = ("totals", "alarms", "export")
DEFAULT_FLAGS = {"totals": False, "alarms": True, "export": False}
UNRESTRICTED = None


def flags_of(user):
    """Freigaben des Kontos; fehlende oder defekte Angaben zählen als nicht freigegeben."""
    # defekte Angabe (kein Objekt): nichts freigegeben
    stored = user.get("flags") if isinstance(user.get("flags"), dict) else {}
    return {
        key: stored[key] if isinstance(stored.get(key), bool) else False
        for key in FLAGS
    }


def scope_for(user, circuits, groups):
    """Sichtbarer Bereich des Kontos, `None` wenn alles sichtbar ist.

    Ein fehlendes Konto (None) und eine unbekannte Rolle sehen nichts (fail-closed).
    circuits: Schlüssel aller Kreise (ohne Hauptphasen); groups: Gruppen aus dem Speicher, je
    {"id": int, "members": [Kreis-Schlüssel]}.
    """
    role = user.get("role") if user else None
    # ein fehlender Schlüssel zählt als „keine Liste“ (fail-closed), nur ausdrückliches None ist alles
    if role == ADMIN or (role == USER and user.get("access", []) is None):
        return UNRESTRICTED
    allowed = set(user.get("access") or []) & set(circuits) if role == USER else set()
    full = {
        g["id"]
        for g in groups
        if g["members"] and all(m in allowed for m in g["members"])
    }
    return {
        "allowed": allowed,
        "groups": full,
        "circuits": set(circuits),
        "flags": flags_of(user or {}),
    }


def group_id(key):
    """Zahl hinter „g“ bei Gruppen-Schlüsseln (g3 → 3), sonst None. Nur ASCII-Ziffern: „g²“ ist keine Zahl."""
    digits = key[1:]
    return (
        int(digits)
        if key.startswith("g") and digits.isascii() and digits.isdigit()
        else None
    )


def check_access_shape(value):
    """Form der Liste prüfen (Text je Eintrag, sortiert, ohne Doppelte); None bleibt None.

    Ob die Kreise existieren, prüft `clean_access`, weil nur der Aufrufer die Kreise kennt.
    """
    if value is None:
        return None
    if not isinstance(value, list):
        raise TypeError("Zugriff muss eine Liste von Kreisen sein")
    keys = []
    for key in value:
        if not isinstance(key, str):
            raise TypeError("Kreis-Schlüssel müssen Text sein")
        keys.append(key)
    return sorted(set(keys))


def clean_access(value, known):
    """Liste freigegebener Kreise oder None (= alle). Unbekannte Schlüssel sind ein Fehler."""
    cleaned = check_access_shape(value)
    for key in cleaned or []:
        if key not in known:
            raise ValueError(fmt("Unbekannter Kreis: {}", key))
    return cleaned


def clean_flags(value):
    """Freigaben als Schalter (wahr/falsch); fehlende Schalter bekommen den Standard."""
    if value is None:
        return dict(DEFAULT_FLAGS)
    if not isinstance(value, dict):
        raise TypeError("Freigaben müssen ein Objekt sein")
    if unknown := sorted(str(key) for key in set(value) - set(FLAGS)):
        raise ValueError(fmt("Unbekannte Freigabe: {}", ", ".join(unknown)))
    out = {}
    for key in FLAGS:
        flag = value.get(key, DEFAULT_FLAGS[key])
        if not isinstance(flag, bool):
            raise TypeError("Freigaben sind wahr oder falsch")
        out[key] = flag
    return out


def _json_text(text):
    """JSON aus einer Textspalte. Keine Zeichenkette (etwa ein BLOB) ist defekt, auch wenn json.loads sie annimmt."""
    if not isinstance(text, str):
        raise TypeError("Spalte ist keine Zeichenkette")
    return json.loads(text)


def is_damaged(text, kind):
    """Gespeicherter Text ist kein gültiges JSON vom Typ `kind` (NULL gilt nicht als defekt)."""
    if text is None:
        return False
    try:
        value = _json_text(text)
    except (TypeError, ValueError, RecursionError):
        return True
    return not _has_shape(value, kind)


def _has_shape(value, kind):
    """Dieselben Regeln wie load_access und load_flags: Liste von Text, Objekt mit wahr/falsch."""
    if kind is list:
        return isinstance(value, list) and all(isinstance(k, str) for k in value)
    if kind is dict:
        return isinstance(value, dict) and all(
            isinstance(v, bool) for v in value.values()
        )
    return isinstance(value, kind)


def load_access(text):
    """Gespeicherte Liste (JSON) oder None. Defekte Angaben gelten als keine Freigabe."""
    if text is None:
        return None
    try:
        value = _json_text(text)
    except (
        TypeError,
        ValueError,
        RecursionError,
    ):  # zu tief verschachteltes JSON wirft RecursionError
        return []
    if isinstance(value, list) and all(isinstance(key, str) for key in value):
        return value
    return []


def load_flags(text):
    try:
        value = _json_text(text) if text is not None else {}
    except (TypeError, ValueError, RecursionError):
        value = {}
    return value if isinstance(value, dict) else {}


def dump_access(value):
    return None if value is None else json.dumps(value)


def dump_flags(value):
    return json.dumps(value)
