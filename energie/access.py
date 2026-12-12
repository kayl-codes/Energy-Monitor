# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Was ein Konto von Kreisen und Gruppen sieht.

Gilt nur für Konten mit der Rolle `user` und einer Liste freigegebener Kreise. Ohne Liste
(`None`, etwa Konten aus älteren Versionen), für Administratoren und für Manager sind alle Werte
sichtbar. Eine Gruppe erscheint nur, wenn alle ihre Kreise freigegeben sind: ihre Summe würde
sonst den Verbrauch der fehlenden Kreise verraten. Die Hauptphasen, Netz, PV, Batterie und die
Gesamtwerte des Hauses gibt es nur mit der Freigabe „totals“.

Jede Funktion bekommt den Bereich (`scope`) aus `scope_for`; `None` heißt: nichts kürzen.
"""

import json

from .alarms import KIND_CHANNEL, KIND_GROUP
from .i18n import fmt

USER = "user"  # wie auth.USER; hier nicht importiert, sonst entstünde ein Import-Zyklus
ADMIN = "admin"  # wie auth.ADMIN
MANAGER = "manager"  # wie auth.MANAGER

FLAGS = ("totals", "alarms", "export")
DEFAULT_FLAGS = {"totals": False, "alarms": True, "export": False}
# Antwort der Auswertung, die jedes eingeschränkte Konto sieht (Zeitraum, Preise, Kreise, Gruppen)
SUMMARY_KEEP = (
    "period",
    "is_now",
    "first_ts",
    "updated",
    "price_now",
    "price_changed",
    "prices",
)
# nur mit der Freigabe „totals“
SUMMARY_TOTALS = ("source", "forecast", "phases", "totals", "energy")
CIRCUIT = "circuit"  # Art der Kreise in den Zeilen der Auswertung
MAIN = "main"  # Art der Hauptphasen
# Schlüssel der Quellenreihen (flows.SOURCE_KEYS) und des Hausverbrauchs; ein Kreis mit diesem Namen
# würde die Reihe überschreiben. tests/test_access.py prüft die Übereinstimmung mit flows.
RESERVED_SERIES_KEYS = frozenset(
    {"house", "grid_import", "grid_export", "pv", "bat_discharge", "bat_charge"}
)
UNRESTRICTED = None


def flags_of(user):
    """Freigaben des Kontos; fehlende oder defekte Angaben zählen als nicht freigegeben."""
    stored = user.get("flags") or {}
    return {
        key: stored[key] if isinstance(stored.get(key), bool) else False
        for key in FLAGS
    }


def scope_for(user, circuits, groups):
    """Sichtbarer Bereich des Kontos, `None` wenn alles sichtbar ist.

    circuits: Schlüssel aller Kreise (ohne Hauptphasen); groups: Gruppen aus dem Speicher.
    """
    # Nur Administratoren, Manager und Benutzer ohne Liste (Altbestand) sehen alles; jede andere Rolle
    # bekommt nichts (fail-closed)
    role = user.get("role") if user else None
    if (
        user is None
        or role in (ADMIN, MANAGER)
        or (role == USER and user.get("access") is None)
    ):
        return UNRESTRICTED
    allowed = set(user.get("access") or []) & set(circuits)
    full = {
        g["id"]
        for g in groups
        if g["members"] and all(m in allowed for m in g["members"])
    }
    return {
        "allowed": allowed,
        "groups": full,
        "circuits": set(circuits),
        "flags": flags_of(user),
    }


COST = "cost"


def _without_cost(entry):
    """Ohne Kosten: Im Mischpreis steckt Netzbezug / Hausverbrauch, also die Gesamtwerte."""
    return {key: value for key, value in entry.items() if key != COST}


def restrict_summary(answer, scope):
    if scope is None:
        return answer
    out = {key: answer[key] for key in SUMMARY_KEEP if key in answer}
    totals = scope["flags"]["totals"]
    channels = [
        row
        for row in answer["channels"]
        if (row["kind"] == CIRCUIT and row["key"] in scope["allowed"])
        or (totals and row["kind"] == MAIN)  # Hauptphasen gehören zu den Gesamtwerten
    ]
    groups = [g for g in answer["groups"] if g["id"] in scope["groups"]]
    if not totals:
        channels = [_without_cost(row) for row in channels]
        groups = [_without_cost(g) for g in groups]
    out["channels"] = channels
    out["groups"] = groups
    if scope["flags"]["totals"]:
        out |= {key: answer[key] for key in SUMMARY_TOTALS if key in answer}
    return out


def group_id(key):
    """Zahl hinter „g“ bei Gruppen-Schlüsseln (g3 → 3), sonst None. Nur ASCII-Ziffern: „g²“ ist keine Zahl."""
    digits = key[1:]
    return (
        int(digits)
        if key.startswith("g") and digits.isascii() and digits.isdigit()
        else None
    )


def _granted(key, scope):
    """Sieht dieses Konto die Reihe? Ein Kreis mit gruppen- oder quellenähnlichem Schlüssel ist mehrdeutig:
    seine Reihe kann die Gruppen- oder Quellenreihe sein, also wird sie verborgen (fail-closed)."""
    gid = group_id(key)
    if key in scope["circuits"]:
        return (
            gid is None and key not in RESERVED_SERIES_KEYS and key in scope["allowed"]
        )
    return gid in scope["groups"]


def _hidden_in_ui(key, scope):
    """Schlüssel in den gespeicherten Diagrammeinstellungen, die dieses Konto nicht sehen darf."""
    if key in scope["circuits"]:
        return key not in scope["allowed"]
    gid = group_id(key)
    if gid is not None:
        return gid not in scope["groups"]
    return key in RESERVED_SERIES_KEYS and not scope["flags"]["totals"]


def _is_hidden(value, hidden):
    return isinstance(value, str) and hidden(value)


def _strip(value, hidden):
    if isinstance(value, dict):
        return {
            k: _strip(v, hidden) for k, v in value.items() if not _is_hidden(k, hidden)
        }
    if isinstance(value, list):
        return [_strip(v, hidden) for v in value if not _is_hidden(v, hidden)]
    return value


def restrict_ui(answer, scope):
    """Gespeicherte Diagrammeinstellungen ohne Kreise und Gruppen, die dieses Konto nicht sieht."""
    if scope is None:
        return answer
    return _strip(answer, lambda key: _hidden_in_ui(key, scope))


def restrict_series(answer, scope):
    if scope is None:
        return answer
    series = answer["series"]
    keep = {key for key in series if _granted(key, scope)}
    if scope["flags"]["totals"]:
        keep |= {
            key
            for key in series
            if key not in scope["circuits"] and group_id(key) is None
        }
    kept = {key: series[key] for key in series if key in keep}
    if not scope["flags"]["totals"]:
        kept = {key: _without_cost(entry) for key, entry in kept.items()}
    return answer | {"series": kept}


def _alarm_visible(alarm, scope):
    ref = alarm["ref"]
    if alarm["kind"] == KIND_CHANNEL:
        return ref in scope["allowed"]
    if alarm["kind"] == KIND_GROUP:
        return ref.isdigit() and int(ref) in scope["groups"]
    return False


def restrict_alarms(answer, scope):
    if scope is None:
        return answer
    if not scope["flags"]["alarms"]:
        log = []
    else:
        log = [a for a in answer["log"] if _alarm_visible(a, scope)]
    # Systemwarnungen (mDNS, Update) gehören nicht zur Auswertung eines Kontos
    return {"log": log, "warnings": []}


def check_export(scope):
    """Ein CSV-Export braucht die Freigabe „export“ (Administratoren und Manager dürfen immer)."""
    if scope is not None and not scope["flags"]["export"]:
        raise PermissionError("Der CSV-Export ist für dieses Konto nicht freigegeben")


RESTRICTORS = {
    "/api/summary": restrict_summary,
    "/api/series": restrict_series,
    "/api/alarms": restrict_alarms,
    "/api/ui": restrict_ui,
}


def clean_access(value, known):
    """Liste freigegebener Kreise oder None (= alle). Unbekannte Schlüssel sind ein Fehler."""
    if value is None:
        return None
    if not isinstance(value, list):
        raise TypeError("Zugriff muss eine Liste von Kreisen sein")
    keys = []
    for key in value:
        if not isinstance(key, str):
            raise TypeError("Kreis-Schlüssel müssen Text sein")
        if key not in known:
            raise ValueError(fmt("Unbekannter Kreis: {}", key))
        keys.append(key)
    return sorted(set(keys))


def clean_flags(value):
    """Freigaben als Schalter (wahr/falsch); fehlende Schalter bekommen den Standard."""
    if value is None:
        return dict(DEFAULT_FLAGS)
    if not isinstance(value, dict):
        raise TypeError("Freigaben müssen ein Objekt sein")
    out = {}
    for key in FLAGS:
        flag = value.get(key, DEFAULT_FLAGS[key])
        if not isinstance(flag, bool):
            raise TypeError("Freigaben sind wahr oder falsch")
        out[key] = flag
    return out


def load_access(text):
    """Gespeicherte Liste (JSON) oder None. Defekte Angaben gelten als keine Freigabe."""
    if text is None:
        return None
    try:
        value = json.loads(text)
    except (
        ValueError,
        RecursionError,
    ):  # zu tief verschachteltes JSON wirft RecursionError
        return []
    if isinstance(value, list) and all(isinstance(key, str) for key in value):
        return value
    return []


def load_flags(text):
    try:
        value = json.loads(text) if text is not None else {}
    except (ValueError, RecursionError):
        value = {}
    return value if isinstance(value, dict) else {}


def dump_access(value):
    return None if value is None else json.dumps(value)


def dump_flags(value):
    return json.dumps(value)
