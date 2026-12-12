# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""CSV-Export des gewählten Zeitraums für Excel & Co.

Trennzeichen Semikolon, Dezimalkomma, UTF-8 mit BOM (Excel erkennt dann die Umlaute).
Zwei Arten: "summary" = eine Zeile je Gruppe/Kreis/Hauptphase/Energie mit der Summe des
Zeitraums, "series" = eine Zeile je Zeitabschnitt des Verlaufs, Spalten je Eintrag.
Wählbar sind die Bereiche und ob Kosten und der Preis je kWh dabei sind.
"""

import csv
import io
import time

from .i18n import tr

PARTS = ("groups", "circuits", "mains", "energy")
MODES = ("summary", "series")
PART_LABELS = {
    "groups": "Gruppe",
    "circuits": "Kreis",
    "mains": "Hauptphase",
    "energy": "Energie",
}
ENERGY_NAMES = {
    "house": "Hausverbrauch",
    "grid_import": "Netzbezug",
    "grid_export": "Einspeisung",
    "pv": "PV-Ertrag",
    "bat_discharge": "Batterie entladen",
    "bat_charge": "Batterie laden",
}
DECIMALS = {"kwh": 3, "cost": 4, "price": 4}


def parse_options(qs):
    """Bereiche und Schalter aus der Abfrage; ValueError bei unbekannten Werten."""
    raw = qs.get("parts")
    parts = [p for p in raw.split(",") if p] if raw is not None else list(PARTS)
    unknown = [p for p in parts if p not in PARTS]
    if unknown or not parts:
        raise ValueError(tr("Mindestens ein bekannter Bereich muss gewählt sein"))
    mode = qs.get("mode", "summary")
    if mode not in MODES:
        raise ValueError(tr("Art muss summary oder series sein"))
    return {
        "parts": parts,
        "mode": mode,
        "costs": qs.get("costs", "1") == "1",
        "price": qs.get("price", "1") == "1",
    }


def number(value, kind):
    """3.5 → '3,500'; None → ''."""
    if value is None:
        return ""
    return f"{value:.{DECIMALS[kind]}f}".replace(".", ",")


FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def text_cell(value):
    """Nutzereingaben wie Namen: Zeichen, mit denen Excel eine Formel beginnt, bekommen ein Hochkomma davor."""
    # führende Leerzeichen zählen nicht: „ =1+1“ wird in Tabellenkalkulationen trotzdem ausgewertet
    if value.startswith(FORMULA_START) or value.lstrip().startswith(FORMULA_START):
        return f"'{value}"
    return value


def tr_energy(part, name):
    """Namen der Energie-Zeilen übersetzen; Namen von Gruppen und Kreisen sind Nutzereingaben."""
    return tr(name) if part == "energy" else name


def price_of(kwh, cost):
    """Preis je kWh = Kosten / kWh; leer, wenn nichts verbraucht wurde."""
    if kwh is None or cost is None or kwh <= 0:
        return None
    return cost / kwh


def entries(summary, parts):
    """[(Bereich, Serien-Schlüssel, Name, kWh, Kosten)] der gewählten Bereiche."""
    out = []
    if "groups" in parts:
        out += [
            ("groups", g["key"], g["name"], g["kwh"], g.get("cost"))
            for g in summary["groups"]
        ]
    for part, kind in (("circuits", "circuit"), ("mains", "main")):
        if part in parts:
            out += [
                (part, c["key"], c["name"], c["kwh"], c.get("cost"))
                for c in summary["channels"]
                if c["kind"] == kind
            ]
    energy = summary.get("energy")  # fehlt bei Konten ohne Gesamtwerte-Freigabe
    if "energy" in parts and energy:
        costs = {
            "grid_import": energy["import_cost"],
            "grid_export": energy["export_revenue"],
            "house": energy["net_cost"],
        }
        out += [
            ("energy", key, name, energy["kwh"][key], costs.get(key))
            for key, name in ENERGY_NAMES.items()
            if energy["kwh"].get(key) is not None
        ]
    return out


def summary_rows(summary, options):
    head = [tr("Bereich"), tr("Name"), "kWh"]
    if options["costs"]:
        head.append(tr("Kosten (€)"))
    if options["price"]:
        head.append(tr("Preis (€/kWh)"))
    rows = [head]
    for part, _key, name, kwh, cost in entries(summary, options["parts"]):
        row = [
            tr(PART_LABELS[part]),
            text_cell(tr_energy(part, name)),
            number(kwh, "kwh"),
        ]
        if options["costs"]:
            row.append(number(cost, "cost"))
        if options["price"]:
            row.append(number(price_of(kwh, cost), "price"))
        rows.append(row)
    return rows


def _series_head(chosen, options):
    head = [tr("Von")]
    for part, _key, name, _kwh, _cost in chosen:
        label = f"{tr(PART_LABELS[part])} {tr_energy(part, name)}"
        # Kreis- und Gruppennamen stehen in den Überschriften: ebenso gegen Formeln schützen
        head.append(text_cell(f"{label} kWh"))
        if options["costs"]:
            head.append(text_cell(f"{label} €"))
        if options["price"]:
            head.append(text_cell(f"{label} €/kWh"))
    return head


def _series_cells(chosen, series, i, options):
    cells = []
    for _part, key, _name, _kwh, _cost in chosen:
        data = series["series"][key]
        kwh = data["kwh"][i]
        cost = data["cost"][i] if "cost" in data else None
        cells.append(number(kwh, "kwh"))
        if options["costs"]:
            cells.append(number(cost, "cost"))
        if options["price"]:
            cells.append(number(price_of(kwh, cost), "price"))
    return cells


def series_rows(summary, series, options):
    chosen = [e for e in entries(summary, options["parts"]) if e[1] in series["series"]]
    rows = [_series_head(chosen, options)]
    for i, start in enumerate(series["buckets"][:-1]):
        row = [time.strftime("%Y-%m-%d %H:%M", time.localtime(start))]
        row.extend(_series_cells(chosen, series, i, options))
        rows.append(row)
    return rows


def to_csv(rows):
    """Zeilen → Bytes (UTF-8 mit BOM, Semikolon, Windows-Zeilenenden)."""
    buffer = io.StringIO()
    csv.writer(buffer, delimiter=";", lineterminator="\r\n").writerows(rows)
    return b"\xef\xbb\xbf" + buffer.getvalue().encode("utf-8")


def filename(qs):
    period, anchor = qs.get("period", "day"), qs.get("anchor") or "heute"
    end = f"_bis_{qs['end']}" if period == "range" and qs.get("end") else ""
    return f"energie-{period}-{anchor}{end}.csv"
