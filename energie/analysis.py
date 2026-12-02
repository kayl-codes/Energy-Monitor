# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Auswertung: Verbrauch und Kosten je Kanal, Gruppe, Phase und Diagramm-Bucket."""

import bisect

from .config import PHASES


def consumption_kwh(start_wh, end_wh):
    if start_wh is None or end_wh is None:
        return 0.0
    return max(end_wh - start_wh, 0.0) / 1000


def sum_known(values):
    known = [v for v in values if v is not None]
    return sum(known) if known else None


# --------------------------------------------------------------------------- Preisplan


def price_at(schedule, ts):
    """Preis zum Zeitpunkt ts. schedule: [(gültig_ab_ts, preis)] aufsteigend.

    Vor dem ersten Eintrag gilt der erste Preis.
    """
    idx = bisect.bisect_right([s[0] for s in schedule], ts) - 1
    return schedule[max(idx, 0)][1]


def price_changes(schedule, lo, hi):
    """Zeitpunkte der Preiswechsel strikt innerhalb von (lo, hi)."""
    return [ts for ts, _price in schedule if lo < ts < hi]


def segmented_cost(stamps, energies, schedule):
    """Kosten über Teilstücke: stamps[i] ist der Anfang des Teilstücks i.

    energies hat ein Element mehr als stamps (Zählerstand am Ende).
    """
    return sum(
        consumption_kwh(energies[i], energies[i + 1]) * price_at(schedule, ts)
        for i, ts in enumerate(stamps)
    )


def bucket_costs(seg_kwh, stamps, boundaries, schedule):
    """Kosten je Bucket aus Teilstücken, die zusätzlich an Preiswechseln getrennt sind.

    stamps: alle Grenzen (Buckets und Preiswechsel), seg_kwh: kWh je Teilstück.
    """
    costs = []
    j = 0
    for end in boundaries[1:]:
        total = None
        while j < len(seg_kwh) and stamps[j] < end:
            if seg_kwh[j] is not None:
                total = (total or 0.0) + seg_kwh[j] * price_at(schedule, stamps[j])
            j += 1
        costs.append(total)
    return costs


def price_list(schedule, to_iso):
    """Preisplan für die Oberfläche mit 'von' und 'bis' (letzter Tag, einschließlich)."""
    out = []
    for i, (ts, price) in enumerate(schedule):
        nxt = schedule[i + 1][0] if i + 1 < len(schedule) else None
        out.append(
            {
                "valid_from": ts,
                "from": to_iso(ts) if i else None,
                "to": to_iso(nxt - 1) if nxt is not None else None,
                "price": price,
            }
        )
    return out


# --------------------------------------------------------------------------- Zeilen


def channel_row(ch, kwh, cost, live, price):
    """price: angezeigter Preis (eigener Kreispreis oder der aktuell gültige)."""
    return {
        "key": ch["key"],
        "name": ch["name"],
        "kind": ch["kind"],
        "phase": ch["phase"],
        "price": ch["price"] if ch["price"] is not None else price,
        "price_custom": ch["price"] is not None,
        "live_w": live.get(ch["key"]),
        "kwh": kwh,
        "cost": cost,
        "alarm_w": ch.get("alarm_w"),
    }


def group_row(group, rows_by_key):
    members = [rows_by_key[k] for k in group["members"] if k in rows_by_key]
    return {
        "id": group["id"],
        "key": f"g{group['id']}",
        "name": group["name"],
        "members": group["members"],
        "live_w": sum_known([m["live_w"] for m in members]),
        "kwh": sum(m["kwh"] for m in members),
        "cost": sum(m["cost"] for m in members),
        "alarm_w": group.get("alarm_w"),
    }


def phase_row(phase, rows):
    mains = [r for r in rows if r["kind"] == "main" and r["phase"] == phase]
    circuits = [r for r in rows if r["kind"] == "circuit" and r["phase"] == phase]
    mains_kwh = sum(r["kwh"] for r in mains)
    mains_cost = sum(r["cost"] for r in mains)
    circuits_kwh = sum(r["kwh"] for r in circuits)
    rest_kwh = mains_kwh - circuits_kwh
    # Rest zum Durchschnittspreis der Hauptphase (berücksichtigt Preiswechsel im Zeitraum)
    avg_price = mains_cost / mains_kwh if mains_kwh > 0 else 0.0
    return {
        "phase": phase,
        "live_w": sum_known([r["live_w"] for r in mains]),
        "mains_kwh": mains_kwh,
        "mains_cost": mains_cost,
        "circuits_kwh": circuits_kwh,
        "circuits_cost": sum(r["cost"] for r in circuits),
        "rest_kwh": rest_kwh,
        "rest_cost": rest_kwh * avg_price,
    }


def phase_rows(rows):
    return [phase_row(p, rows) for p in PHASES]


def totals(rows):
    mains = [r for r in rows if r["kind"] == "main"]
    circuits = [r for r in rows if r["kind"] == "circuit"]
    return {
        "mains_kwh": sum(r["kwh"] for r in mains),
        "mains_cost": sum(r["cost"] for r in mains),
        "live_mains_w": sum_known([r["live_w"] for r in mains]),
        "circuits_kwh": sum(r["kwh"] for r in circuits),
        "circuits_cost": sum(r["cost"] for r in circuits),
        "live_circuits_w": sum_known([r["live_w"] for r in circuits]),
    }


# --------------------------------------------------------------------------- Diagramm


def bucket_values(energies, boundaries, now, live_energy, unit):
    """Verbrauch je Bucket aus Zählerständen an den Grenzen.

    unit 'kWh': Energie je Bucket. unit 'W': Durchschnittsleistung im Bucket.
    Zukünftige Buckets sind None; der laufende Bucket endet mit dem Live-Stand.
    """
    values = []
    for i in range(len(boundaries) - 1):
        start_ts, end_ts = boundaries[i], boundaries[i + 1]
        start_e = energies[i]
        if start_ts >= now or start_e is None:
            values.append(None)
            continue
        end_e = energies[i + 1] if end_ts <= now else live_energy
        if end_e is None:
            values.append(None)
            continue
        wh = max(end_e - start_e, 0.0)
        if unit == "W":
            hours = (min(end_ts, now) - start_ts) / 3600
            values.append(wh / hours if hours > 0 else None)
        else:
            values.append(wh / 1000)
    return values


def sum_series(series_list):
    """Elementweise Summe; ein Bucket ist None, wenn kein Mitglied einen Wert hat."""
    if not series_list:
        return []
    return [sum_known(col) for col in zip(*series_list, strict=True)]


# Hochrechnung: nur für laufende Monate und Jahre, und erst wenn genug Tage vorliegen
FORECAST_MIN_DAYS = {"month": 2, "year": 14}
FORECAST_END = {"month": "Monatsende", "year": "Jahresende"}
DAY_S = 86400


def forecast(period, start, end, now, kwh, cost):
    """Hochrechnung bis zum Ende des Zeitraums beim bisherigen Tagesschnitt.

    start, end: Grenzen des Zeitraums (Unix-Zeit), now liegt dazwischen. Liefert None, wenn
    es keine Hochrechnung gibt (Tag, frei gewählter Zeitraum, zu wenig Daten).
    """
    min_days = FORECAST_MIN_DAYS.get(period)
    elapsed = now - start
    if min_days is None or not start < now < end or elapsed < min_days * DAY_S:
        return None
    factor = (end - start) / elapsed
    return {
        "kwh": kwh * factor,
        "cost": cost * factor,
        "until": FORECAST_END[period],
        "days": elapsed / DAY_S,
    }
