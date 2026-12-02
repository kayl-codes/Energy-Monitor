# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Netz, PV und Batterie: Rollen, Aufteilung in Zähler, Hausverbrauch und Energiefluss.

Vorzeichen nach der Umrechnung (invert): Netz positiv = Bezug, PV positiv = Erzeugung,
Batterie positiv = Entladen, Ladestand in %.
"""

ROLES = ("grid", "pv", "battery", "soc")
POWER_ROLES = ("grid", "pv", "battery")
SOURCE_KEYS = ("grid_import", "grid_export", "pv", "bat_discharge", "bat_charge")
ROLE_KEYS = {
    "grid": ("grid_import", "grid_export"),
    "pv": ("pv",),
    "battery": ("bat_discharge", "bat_charge"),
}

MAINS_SUB = "sub"  # Vue-Hauptwandler in einer Unterverteilung
MAINS_GRID = "grid"  # Vue-Hauptwandler am Netzanschluss: die Hauptphasen sind das Netz
MAINS_POSITIONS = (MAINS_SUB, MAINS_GRID)
PRICE_MIXED = "mixed"  # Kreise zum Mischpreis (Bezugskosten / Hausverbrauch)
PRICE_IMPORT = "import"  # Kreise zum Bezugspreis
PRICE_MODES = (PRICE_MIXED, PRICE_IMPORT)
MAX_ENTITIES = 8
ENTITY_MAX_LEN = 255


def empty_sources():
    return {role: {"entities": [], "invert": False} for role in ROLES}


def _clean_entities(role, entities):
    if not isinstance(entities, list) or len(entities) > MAX_ENTITIES:
        raise ValueError(f"Quelle '{role}': höchstens {MAX_ENTITIES} Eingänge")
    clean = []
    for ent in entities:
        text = str(ent).strip()
        if not text or len(text) > ENTITY_MAX_LEN:
            raise ValueError(f"Quelle '{role}': ungültiger Eingang")
        if text not in clean:
            clean.append(text)
    if role == "soc" and len(clean) > 1:
        raise ValueError("Ladestand: nur ein Eingang möglich")
    return clean


PLANT_LABELS = {"pv_kwp": "PV-Leistung (kWp)", "battery_kwh": "Batteriekapazität (kWh)"}
PLANT_MAX = 100000


def clean_plant(raw):
    """Installierte Anlage: {pv_kwp, battery_kwh}, je eine positive Zahl oder None (leer)."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key, label in PLANT_LABELS.items():
        value = raw.get(key)
        text = "" if value is None else str(value).strip().replace(",", ".")
        if not text:
            out[key] = None
            continue
        try:
            number = float(text)
        except ValueError as exc:
            raise ValueError(f"{label}: Zahl erwartet") from exc
        if not 0 < number <= PLANT_MAX:
            raise ValueError(f"{label}: größer 0 und höchstens {PLANT_MAX}")
        out[key] = number
    return out


METER_KEYS = ("import", "export")
# Schlüssel der Zählerstände in der Messreihen-Tabelle
METER_STORE_KEYS = {key: f"meter_{key}" for key in METER_KEYS}
ENTITY_MAX = 255


def clean_meters(raw):
    """Zählerstände des Netzzählers (nur Anzeige): {import, export} mit je einem Eingang oder ''."""
    raw = raw if isinstance(raw, dict) else {}
    return {key: str(raw.get(key) or "").strip()[:ENTITY_MAX] for key in METER_KEYS}


def plant_ratios(plant, kwh):
    """Spezifischer PV-Ertrag (kWh je kWp) und Batteriezyklen (entladen / Kapazität)."""
    pv, discharge = kwh.get("pv"), kwh.get("bat_discharge")
    kwp, capacity = plant["pv_kwp"], plant["battery_kwh"]
    return {
        "pv_yield": pv / kwp if pv is not None and kwp else None,
        "battery_cycles": discharge / capacity
        if discharge is not None and capacity
        else None,
    }


EFFICIENCY_MIN_DAYS = 7  # kürzer verfälscht der Ladestand zu Beginn und Ende den Wert
EFFICIENCY_MIN_KWH = 5.0
DAY_SECONDS = 86_400


def battery_efficiency(kwh, seconds):
    """Wirkungsgrad der Batterie (entladen / geladen, AC-seitig) für längere Zeiträume;
    None bei kurzen Zeiträumen, zu wenig Durchsatz oder unplausiblem Wert über 100 %."""
    charge, discharge = kwh.get("bat_charge"), kwh.get("bat_discharge")
    if charge is None or discharge is None:
        return None
    if seconds < EFFICIENCY_MIN_DAYS * DAY_SECONDS or charge < EFFICIENCY_MIN_KWH:
        return None
    ratio = discharge / charge
    return ratio if ratio <= 1 else None


def clean_sources(data):
    """Prüft die Rollen-Zuordnung aus der Oberfläche; wirft ValueError/TypeError bei Unsinn."""
    if not isinstance(data, dict):
        raise TypeError("Quellen müssen ein Objekt sein")
    out = empty_sources()
    for role in ROLES:
        item = data.get(role) or {}
        if not isinstance(item, dict):
            raise TypeError(f"Quelle '{role}' ist ungültig")
        entities = _clean_entities(role, item.get("entities") or [])
        out[role] = {"entities": entities, "invert": bool(item.get("invert"))}
    return out


def active_roles(sources, mains_position):
    """Rollen, für die Werte vorliegen können."""
    roles = [r for r in ROLES if sources.get(r, {}).get("entities")]
    if mains_position == MAINS_GRID and "grid" not in roles:
        roles.insert(0, "grid")
    return roles


def role_power(role_cfg, values):
    """Summe der Eingänge einer Rolle; None, wenn ein Eingang fehlt."""
    entities = role_cfg.get("entities") or []
    if not entities:
        return None
    parts = [values.get(e) for e in entities]
    if any(p is None for p in parts):
        return None
    total = sum(parts)
    return -total if role_cfg.get("invert") else total


def split_powers(powers, roles):
    """Leistung mit Vorzeichen → getrennte, nicht negative Zähler je Richtung.

    powers: {"grid": W|None, "pv": W|None, "battery": W|None}. Fehlt ein Wert einer
    aktiven Rolle, sind ihre Zähler None (die Erfassung pausiert dann).
    """
    out = {}
    for role in POWER_ROLES:
        if role not in roles:
            continue
        value = powers.get(role)
        keys = ROLE_KEYS[role]
        if value is None:
            out |= dict.fromkeys(keys)
        elif len(keys) == 1:
            out[keys[0]] = max(value, 0.0)
        else:
            out[keys[0]] = max(value, 0.0)
            out[keys[1]] = max(-value, 0.0)
    return out


def source_split(sources, mains_position, raw, mains):
    """Getrennte Zähler-Leistungen (grid_import, pv, …) aus den Eingangswerten.

    raw: {Entität: W}. mains: Leistungen der Vue-Hauptphasen; am Netzanschluss sind sie
    das Netz. Gemeinsam für die laufende Erfassung und den Import aus Home Assistant.
    """
    roles = active_roles(sources, mains_position)
    powers = {r: role_power(sources[r], raw) for r in POWER_ROLES}
    if mains_position == MAINS_GRID:
        grid = None if any(m is None for m in mains) else sum(mains)
        invert = sources["grid"]["invert"]
        powers["grid"] = -grid if grid is not None and invert else grid
    return split_powers(powers, roles)


def _get(values, key):
    return values.get(key) or 0.0


def house_value(values):
    """Hausverbrauch = Bezug − Einspeisung + PV + Entladen − Laden (W oder kWh)."""
    total = (
        _get(values, "grid_import")
        - _get(values, "grid_export")
        + _get(values, "pv")
        + _get(values, "bat_discharge")
        - _get(values, "bat_charge")
    )
    return max(total, 0.0)


def allocate(values):
    """Aufteilung der Flüsse wie in der HA-Energieverteilung.

    PV versorgt zuerst das Haus, dann die Batterie, der Rest geht ins Netz.
    Die Batterie versorgt das Haus, der Rest geht ins Netz. Den Rest des Hauses
    deckt das Netz, ebenso die Batterieladung, die nicht aus PV kommt.
    """
    pv = _get(values, "pv")
    charge = _get(values, "bat_charge")
    discharge = _get(values, "bat_discharge")
    export = _get(values, "grid_export")
    house = house_value(values)
    pv_house = min(pv, house)
    pv_battery = min(pv - pv_house, charge)
    pv_grid = min(max(pv - pv_house - pv_battery, 0.0), export)
    battery_house = min(discharge, house - pv_house)
    battery_grid = min(max(discharge - battery_house, 0.0), max(export - pv_grid, 0.0))
    return {
        "pv_house": pv_house,
        "pv_battery": pv_battery,
        "pv_grid": pv_grid,
        "battery_house": battery_house,
        "battery_grid": battery_grid,
        "grid_house": max(house - pv_house - battery_house, 0.0),
        "grid_battery": max(charge - pv_battery, 0.0),
        "house": house,
    }


def _share(value):
    return None if value is None else min(max(value, 0.0), 1.0)


def ratios(kwh):
    """Autarkie und Eigenverbrauch als Anteil 0..1 oder None."""
    house = house_value(kwh)
    pv = _get(kwh, "pv")
    autarky = 1 - _get(kwh, "grid_import") / house if house > 0 else None
    own_use = (pv - _get(kwh, "grid_export")) / pv if pv > 0 else None
    return {"autarky": _share(autarky), "self_consumption": _share(own_use)}
