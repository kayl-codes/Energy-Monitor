# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Zeiträume Tag, Monat, Jahr und frei gewählter Zeitraum: Grenzen, Vor/Zurück, Diagramm-Buckets.

Alle Grenzen sind Mitternacht in Ortszeit. Ein Tag mit Zeitumstellung hat deshalb
23 oder 25 Stunden, und die 15-Minuten-Buckets laufen in echter Zeit.

Der frei gewählte Zeitraum ("range") hat Anfangs- und Enddatum (beide inklusive).
Seine Auflösung richtet sich nach der Länge: bis 2 Tage 15 Minuten, bis 62 Tage
Tage, darüber Monate.
"""

import datetime as dt
import time

PERIODS = ("day", "month", "year", "range")
DAY_BUCKET_S = 900
HOUR_BUCKET_S = 3600
QUARTER, DAY, MONTH = "quarter", "day", "month"
RANGE_QUARTER_MAX_DAYS = 2
RANGE_DAY_MAX_DAYS = 62
RANGE_MAX_DAYS = 3660
MSG_PERIOD = "Zeitraum muss day, month, year oder range sein"


def local_today():
    return dt.datetime.now().astimezone().date()


def parse_anchor(text, today=None):
    """Datum aus 'JJJJ-MM-TT'; leer bedeutet heute."""
    if not text:
        return today or local_today()
    try:
        return dt.date.fromisoformat(str(text))
    except ValueError as exc:
        raise ValueError("Ungültiges Datum, erwartet JJJJ-MM-TT") from exc


def _check(period):
    if period not in PERIODS:
        raise ValueError(MSG_PERIOD)


def range_days(anchor, end):
    """Tage des frei gewählten Zeitraums (Anfang und Ende zählen mit)."""
    if end is None or end < anchor:
        raise ValueError("Das Enddatum darf nicht vor dem Anfang liegen")
    days = (end - anchor).days + 1
    if days > RANGE_MAX_DAYS:
        raise ValueError("Der Zeitraum darf höchstens 10 Jahre umfassen")
    return days


def period_start(period, anchor):
    _check(period)
    if period in ("day", "range"):
        return anchor
    if period == "month":
        return anchor.replace(day=1)
    return anchor.replace(month=1, day=1)


def _stop(period, start, end):
    """Erster Tag nach dem Zeitraum."""
    if period == "range":
        return start + dt.timedelta(days=range_days(start, end))
    return shift(period, start, 1)


def shift(period, anchor, steps, end=None):
    """Beginn des Zeitraums, der 'steps' Zeiträume vom Zeitraum des Ankers entfernt liegt.

    Ein frei gewählter Zeitraum springt um seine eigene Länge.
    """
    start = period_start(period, anchor)
    if period == "day":
        return start + dt.timedelta(days=steps)
    if period == "range":
        return start + dt.timedelta(days=steps * range_days(start, end))
    if period == "month":
        months = start.year * 12 + start.month - 1 + steps
        return dt.date(months // 12, months % 12 + 1, 1)
    return dt.date(start.year + steps, 1, 1)


def local_ts(day):
    """Unix-Zeit von Mitternacht (Ortszeit) des Datums."""
    return time.mktime((day.year, day.month, day.day, 0, 0, 0, 0, 0, -1))


def iso_day(ts):
    """Datum (Ortszeit) des Zeitpunkts als YYYY-MM-DD."""
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def bounds(period, anchor, end=None):
    start = period_start(period, anchor)
    return local_ts(start), local_ts(_stop(period, start, end))


def resolution(period, anchor, end=None):
    """Bucket-Größe: 'quarter' (15 Minuten), 'day' oder 'month'."""
    _check(period)
    if period == "range":
        days = range_days(anchor, end)
        if days <= RANGE_QUARTER_MAX_DAYS:
            return QUARTER
        return DAY if days <= RANGE_DAY_MAX_DAYS else MONTH
    return {"day": QUARTER, "month": DAY, "year": MONTH}[period]


def _month_starts(start, stop):
    """Anfang, jeder Monatserste dazwischen, Ende (für Zeiträume über mehrere Monate)."""
    days = [start]
    nxt = shift("month", start, 1)
    while nxt < stop:
        days.append(nxt)
        nxt = shift("month", nxt, 1)
    return [*days, stop]


def buckets(period, anchor, end=None, quarter_s=DAY_BUCKET_S):
    """Bucket-Grenzen inklusive Ende: Tag in 15 Minuten, Monat in Tagen, Jahr in Monaten.

    quarter_s: Bucket-Größe der feinen Auflösung (Stunden, wenn es nur Stundenwerte gibt).
    """
    start = period_start(period, anchor)
    stop = _stop(period, start, end)
    kind = resolution(period, start, end)
    if kind == QUARTER:
        first, last = local_ts(start), local_ts(stop)
        count = round((last - first) / quarter_s)
        return [first + i * quarter_s for i in range(count + 1)]
    if kind == DAY:
        return [
            local_ts(start + dt.timedelta(days=i))
            for i in range((stop - start).days + 1)
        ]
    return [local_ts(d) for d in _month_starts(start, stop)]


def describe(period, anchor, today=None, end=None):
    """Kenndaten für die Oberfläche: Grenzen, Nachbarzeiträume und ob 'vor' möglich ist."""
    today = today or local_today()
    start = period_start(period, anchor)
    stop = _stop(period, start, end)
    first, last = bounds(period, start, end)
    kind = resolution(period, start, end)
    nxt = shift(period, start, 1, end)
    prev = shift(period, start, -1, end)
    days = (stop - start).days
    info = {
        "name": period,
        "resolution": kind,
        "anchor": start.isoformat(),
        "end": last,
        "start": first,
        "last_day": (stop - dt.timedelta(days=1)).isoformat(),
        "days": days,
        "prev": prev.isoformat(),
        "next": nxt.isoformat(),
        "has_next": nxt <= today,
        "unit": "W" if kind == QUARTER else "kWh",
    }
    if period == "range":
        info["prev_end"] = (start - dt.timedelta(days=1)).isoformat()
        info["next_end"] = (nxt + dt.timedelta(days=days - 1)).isoformat()
    return info
