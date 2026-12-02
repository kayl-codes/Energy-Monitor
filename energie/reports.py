# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Berichte per Push: Tagesbericht (gestern), Wochenbericht (Vorwoche Mo–So), Monatsbericht
(Vormonat) und der aktuelle Stand des heutigen Tages. Jeder lässt sich in den Einstellungen
ein- und ausschalten; gesendet wird einmal je Zeitraum ab der eingestellten Uhrzeit. Läuft der
Server zu der Zeit nicht, kommt der Bericht beim nächsten Start.
"""

import datetime as dt
import logging
import threading
import time

from .notify import PRIORITY_DEFAULT

LOG = logging.getLogger("energie")

STATE_KEY = "report_state"
TICK_S = 30
TAG_REPORT = "bar_chart"
KINDS = ("day", "week", "month", "now")
TOP_N = 3
WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
MONTHS = (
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


def de(value, digits=1):
    """1234.5 → '1.234,5' (deutsches Zahlenformat)."""
    text = f"{value:,.{digits}f}"
    return text.replace(",", "\0").replace(".", ",").replace("\0", ".")


def euro(value):
    return f"{de(value, 2)} €"


def due_period(kind, today):
    """Letzter abgeschlossener Zeitraum: (Schlüssel, Anfang, Ende), beide inklusive."""
    if kind == "now":  # der heutige Tag bis jetzt
        return today.isoformat(), today, today
    if kind == "day":
        day = today - dt.timedelta(days=1)
        return day.isoformat(), day, day
    if kind == "week":
        monday = today - dt.timedelta(days=today.weekday() + 7)
        return monday.isoformat(), monday, monday + dt.timedelta(days=6)
    last = today.replace(day=1) - dt.timedelta(days=1)
    return last.strftime("%Y-%m"), last.replace(day=1), last


def query(kind, start, end):
    """Abfrage-Parameter für App.summary."""
    if kind == "week":
        return {"period": "range", "anchor": start.isoformat(), "end": end.isoformat()}
    return {"period": kind if kind == "month" else "day", "anchor": start.isoformat()}


def title(kind, start, end, clock=None):
    if kind == "now":
        return (
            f"Aktueller Stand {WEEKDAYS[start.weekday()]} {start:%d.%m.%Y} {clock} Uhr"
        )
    if kind == "day":
        return f"Tagesbericht {WEEKDAYS[start.weekday()]} {start:%d.%m.%Y}"
    if kind == "week":
        return f"Wochenbericht {start:%d.%m.}–{end:%d.%m.%Y}"
    return f"Monatsbericht {MONTHS[start.month - 1]} {start.year}"


def _top(summary):
    """Größte Gruppen, sonst größte Kreise: 'Name 4,5 kWh · …'."""
    rows = summary["groups"] or [
        c for c in summary["channels"] if c["kind"] == "circuit"
    ]
    best = sorted((r for r in rows if r["kwh"] > 0), key=lambda r: -r["kwh"])[:TOP_N]
    return " · ".join(f"{r['name']} {de(r['kwh'], 1)} kWh" for r in best)


def lines(summary):
    """Beschriftete Zeilen des Berichts; ohne Netz-Zuordnung nur Verbrauch der Hauptphasen."""
    energy = summary["energy"]
    out = []
    if energy and "grid" in energy["roles"]:
        kwh = energy["kwh"]
        out.append(f"Hausverbrauch: {de(kwh['house'])} kWh")
        out.append(
            f"Kosten: {euro(energy['net_cost'])} "
            f"(Netzbezug {euro(energy['import_cost'])} minus Einspeisung "
            f"{euro(energy['export_revenue'])})"
        )
        if "pv" in kwh:
            specific = energy.get("pv_yield")
            extra = "" if specific is None else f" ({de(specific, 2)} kWh/kWp)"
            out.append(f"PV-Ertrag: {de(kwh['pv'])} kWh{extra}")
        if energy["autarky"] is not None:
            out.append(f"Autarkie: {de(energy['autarky'] * 100, 0)} %")
        out.append(
            f"Netzbezug: {de(kwh['grid_import'])} kWh · "
            f"Einspeisung: {de(kwh['grid_export'])} kWh"
        )
    else:
        totals = summary["totals"]
        out.append(f"Verbrauch (Summe der Hauptphasen): {de(totals['mains_kwh'])} kWh")
        out.append(f"Kosten: {euro(totals['mains_cost'])}")
    top = _top(summary)
    if top:
        out.append(f"Größte Verbraucher: {top}")
    return out


def build(kind, summary, start, end, clock=None):
    """(Titel, Text) des Berichts; clock = Uhrzeit "HH:MM" beim aktuellen Stand."""
    return title(kind, start, end, clock), "\n".join(lines(summary))


class ReportScheduler(threading.Thread):
    """Prüft alle 30 Sekunden: Berichte fällig? Ruhezeit vorbei? Dann Sammelmeldung senden."""

    def __init__(self, app, notifier, store):
        super().__init__(name="reports", daemon=True)
        self.app = app
        self.notifier = notifier
        self.store = store

    def run(self):
        while True:
            try:
                self.tick(time.time())
            except Exception:  # der Zeitplan darf den Server nicht stoppen
                LOG.exception("Bericht fehlgeschlagen")
            time.sleep(TICK_S)

    def tick(self, now):
        self.notifier.flush_queue(now)
        cfg = self.notifier.config()
        if not cfg["url"]:
            return
        local = dt.datetime.fromtimestamp(now, tz=dt.timezone.utc).astimezone()
        send_at = dt.time.fromisoformat(cfg["reports"]["time"])
        state = self.store.json_setting(STATE_KEY, {})
        changed = False
        for kind in KINDS:
            key, start, end = due_period(kind, local.date())
            if state.get(kind) == key:
                continue
            # Der aktuelle Stand gilt für heute, auch wenn er erst heute eingeschaltet wurde
            known = kind in state or kind == "now"
            send = cfg["reports"][kind] and known and local.time() >= send_at
            if send:
                summary = self.app.summary(query(kind, start, end))
                self.notifier.notify(
                    *build(kind, summary, start, end, f"{local:%H:%M}"),
                    now=now,
                    priority=PRIORITY_DEFAULT,
                    tag=TAG_REPORT,
                )
            # Ein neu eingeschalteter Bericht startet mit dem nächsten Zeitraum
            skip = not cfg["reports"][kind] or kind not in state
            if send or (skip and kind != "now"):
                state[kind] = key
                changed = True
        if changed:
            self.store.set_json_setting(STATE_KEY, state)
