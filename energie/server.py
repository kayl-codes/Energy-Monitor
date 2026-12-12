# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""HTTP-Schicht: JSON-API und Auslieferung der statischen Oberfläche."""

import hashlib
import hmac
import json
import logging
import math
import os
import platform
import sqlite3
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse, urlsplit

from . import access, export, i18n, periods
from .about import BASE_DIR, about_info
from .alarms import DEFAULT_DELAY_S, KIND_CHANNEL, clean_delay
from .alarms import SETTING_KEY as ALARM_SETTING_KEY
from .analysis import (
    bucket_costs,
    bucket_values,
    channel_row,
    consumption_kwh,
    forecast,
    group_row,
    phase_rows,
    price_at,
    price_changes,
    price_list,
    segmented_cost,
    sum_known,
    sum_series,
    totals,
)
from .auth import Auth, Busy
from .auth_http import (
    FOREIGN_ORIGIN,
    AuthApi,
    client_address,
    foreign_origin,
    is_https,
    read_session,
    refusal,
    session_cookie,
    visible_to,
)
from .config import HOLIDAY_STATES, PHASES
from .connectors import CATEGORIES, TYPES, type_infos
from .flows import (
    MAINS_POSITIONS,
    MAINS_SUB,
    METER_STORE_KEYS,
    POWER_ROLES,
    PRICE_MIXED,
    PRICE_MODES,
    ROLE_KEYS,
    active_roles,
    allocate,
    battery_efficiency,
    clean_meters,
    clean_plant,
    clean_sources,
    empty_sources,
    house_value,
    plant_ratios,
    ratios,
    role_power,
)
from .mdns import DEFAULT_HOSTNAME, clean_hostname
from .notify import DEFAULTS, Notifier, split_topic_url
from .pwa import SW_URL, ShellChanging, service_worker
from .sources import PushReader, to_watts
from .units import entity_hints
from .updater import InternalUpdateError, UpdateError

LOG = logging.getLogger("energie")

MAX_BODY = 1_000_000
NAME_MAX = 60
UI_MAX_SERIES = 8
PRICE_KINDS = ("import", "export")
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webmanifest": "application/manifest+json; charset=utf-8",
}


TEXT_TYPE = "text/plain; charset=utf-8"
LICENSE_URL = "/license"
API_PREFIX = "/api/"
NOT_FOUND = "nicht gefunden"
DATABASE_ERROR = "Datenbankfehler, Einzelheiten stehen im Server-Log"
INTERNAL_ERROR = "Interner Fehler, Einzelheiten stehen im Server-Log"
# ein Name für config.json, Datenbank und Schnittstelle. In der Datenbank ein eigener Schlüssel
# wie bei der Sprache: eine ältere Version schreibt "system" ohne ihn neu
TRUST_PROXY = "trust_proxy"
LICENSE_FILE = os.path.join(BASE_DIR, "LICENSE")


def _optional_price(value):
    if value is None or not str(value).strip():
        return None
    price = float(str(value).replace(",", "."))
    if not math.isfinite(price) or price < 0:
        raise ValueError("Preis muss eine Zahl ab 0 sein")
    return price


def _optional_watts(value):
    """Alarmschwelle in W; leer = keine Alarmierung."""
    if value is None or not str(value).strip():
        return None
    watts = float(str(value).replace(",", "."))
    if not math.isfinite(watts) or watts <= 0:
        raise ValueError("Alarmschwelle muss eine Zahl über 0 W sein")
    return watts


def _require(value, kind, field):
    if not isinstance(value, kind):
        raise TypeError(f"Feld '{field}' fehlt oder hat den falschen Typ")
    return value


def _period_args(qs):
    """(Zeitraum, Anfangsdatum, Enddatum); das Enddatum gibt es nur bei 'range'."""
    period = qs.get("period", "day")
    if period not in periods.PERIODS:
        raise ValueError(periods.MSG_PERIOD)
    anchor = periods.parse_anchor(qs.get("anchor"))
    end = periods.parse_anchor(qs.get("end")) if period == "range" else None
    return period, anchor, end


def _price_kind(data):
    kind = str(data.get("kind") or "import")
    if kind not in PRICE_KINDS:
        raise ValueError("Preisart muss import oder export sein")
    return kind


def _proxy_choice(data):
    """Der Proxy-Schalter als Datenbank-Eintrag, {} wenn die Anfrage ihn nicht nennt."""
    if TRUST_PROXY not in data:
        return {}
    value = data[TRUST_PROXY]
    if not isinstance(value, bool):  # "false" als Text darf nie einschalten
        raise TypeError("Der Proxy-Schalter kann nur an oder aus sein")
    return {TRUST_PROXY: value}


def _stored_trust_proxy(store, configured):
    """Der Schalter der Oberfläche geht vor; nur ohne ihn gilt config.json."""
    raw = store.setting(TRUST_PROXY)
    if raw is None:
        return configured
    if raw not in ("true", "false"):
        # kein Rückfall auf die Datei: sie könnte "ein" sagen, obwohl ausgeschaltet wurde
        LOG.warning(
            "Gespeicherter Proxy-Schalter ist unlesbar (%.32r), er gilt als aus; "
            "im Reiter System neu speichern",
            raw,
        )
        return False
    enabled = raw == "true"
    if enabled != configured:
        LOG.info(
            "Anmeldesperre je Gerät hinter einem Proxy: %s (Schalter der Einstellungen, "
            "nicht config.json)",
            "ein" if enabled else "aus",
        )
    return enabled


def _times(values, factors):
    """Elementweise values × factors; None, wenn eines fehlt."""
    return [
        v * f if v is not None and f is not None else None
        for v, f in zip(values, factors, strict=True)
    ]


def _all_known(values):
    return all(v is not None for v in values)


def limit_reply(app, user, path, answer):
    """Antwort auf das gekürzt, was dieses Konto sehen darf.

    Ohne Einschränkung für den Pfad wird die App nicht gebraucht."""
    restrict = access.RESTRICTORS.get(path)
    if restrict is None:
        return visible_to(user, path, answer)
    return restrict(answer, app.scope(user))


class ServerFault(Exception):
    """Fehler auf dem Server, nicht in der Anfrage: wird als HTTP 500 beantwortet.

    Der Handler protokolliert ihn nicht; wer ihn auslöst, hat den Traceback schon geloggt.
    """


@dataclass
class Span:
    """Auswertungszeitraum [start, stop]; im laufenden Zeitraum endet er mit dem Live-Stand."""

    start: float
    stop: float
    is_now: bool
    energy_now: dict

    def edges(self, store, key):
        start_wh = store.energy_at(key, self.start)
        if self.is_now:
            return start_wh, self.energy_now.get(key)
        return start_wh, store.energy_at(key, self.stop)


class App:
    def __init__(
        self,
        store,
        collector,
        cfg,
        alarms=None,
        notifier=None,
        backup=None,
        mdns=None,
    ):
        self.store = store
        self._system_lock = threading.Lock()
        i18n.set_language(store.json_setting(i18n.SETTING_KEY, None))
        self.auth = Auth(store)
        self.backup = backup
        self.mdns = mdns
        self.connectors = getattr(collector, "connectors", None)
        self.restart = None  # von app.py gesetzt: startet den Server neu
        self.mdns_watchdog = None  # von app.py gesetzt: meldet Namensprobleme
        self.updater = None  # von app.py gesetzt: Auto-Update aus GitHub
        self.collector = collector
        self.alarms = alarms
        self.notifier = notifier or Notifier(store)
        self.source = cfg["source"]
        self.config = {c["key"]: c for c in cfg["channels"]}
        self.ingest_secret = cfg.get("ingest_secret", "")
        self.trust_proxy = _stored_trust_proxy(store, cfg.get(TRUST_PROXY) is True)
        energy = self.energy_config()
        collector.configure(energy["sources"], energy["mains_position"])
        collector.set_channel_connector(self.channel_connector())
        collector.configure_meters(energy["meters"])

    def channel_connector(self):
        """Kennung des Konnektors, von dem Kreise und Hauptphasen kommen; '' = Reader (HA/Push)."""
        return str(self.store.setting("channel_connector", "") or "")

    def circuit_keys(self):
        """Schlüssel aller Kreise; Hauptphasen gehören nicht dazu."""
        return {k for k, c in self.config.items() if c["kind"] == "circuit"}

    def scope(self, user):
        """Was dieses Konto von Kreisen und Gruppen sieht; None = alles."""
        return access.scope_for(user, self.circuit_keys(), self.store.groups())

    def channel_list(self):
        """Konfiguration (Entität, Typ) zusammengeführt mit den gespeicherten Namen und Phasen."""
        return [
            {**self.config[r["key"]], **r}
            for r in self.store.channels()
            if r["key"] in self.config
        ]

    def energy_config(self):
        position = self.store.setting("mains_position", MAINS_SUB)
        mode = self.store.setting("price_mode", PRICE_MIXED)
        return {
            "sources": empty_sources() | self.store.json_setting("sources", {}),
            "mains_position": position if position in MAINS_POSITIONS else MAINS_SUB,
            "price_mode": mode if mode in PRICE_MODES else PRICE_MIXED,
            "plant": clean_plant(self.store.json_setting("plant", {})),
            "meters": clean_meters(self.store.json_setting("meters", {})),
        }

    # ------------------------------------------------------------------ Kosten

    def _scheduled_cost(self, key, span, schedule):
        """Kosten eines Zählers im Zeitraum, getrennt an Preiswechseln."""
        start_wh, end_wh = span.edges(self.store, key)
        changes = price_changes(schedule, span.start, span.stop)
        mids = [self.store.energy_at(key, ts) for ts in changes]
        return segmented_cost(
            [span.start, *changes], [start_wh, *mids, end_wh], schedule
        )

    def _bucket_cost(self, key, kwh, ctx, schedule):
        """Kosten je Bucket; Buckets mit Preiswechsel werden aufgeteilt."""
        boundaries = ctx["boundaries"]
        changes = price_changes(schedule, boundaries[0], boundaries[-1])
        if not changes:
            prices = [price_at(schedule, b) for b in boundaries[:-1]]
            return _times(kwh, prices)
        stamps = sorted({*boundaries, *changes})
        energies = self.store.energy_series(key, stamps, ctx["hourly"])
        live_wh = ctx["energy_now"].get(key)
        seg_kwh = bucket_values(energies, stamps, ctx["now"], live_wh, "kWh")
        return bucket_costs(seg_kwh, stamps, boundaries, schedule)

    # ------------------------------------------------------------------ Lesen

    @staticmethod
    def _forecast(info, now, tot, energy):
        """Hochrechnung des Verbrauchs und der Kosten bis zum Ende des laufenden Monats/Jahres."""
        if energy and energy["kwh"]["house"] is not None:
            kwh, cost = energy["kwh"]["house"], energy["net_cost"]
        else:
            kwh, cost = tot["mains_kwh"], tot["mains_cost"]
        return forecast(info["name"], info["start"], info["end"], now, kwh, cost)

    def _soc_peak(self, span):
        """Durchschnitt der Tageshöchststände des Ladestands (bei einem Tag also dessen
        Höchststand); None, wenn keine Daten vorliegen."""
        days = self.store.soc_days(
            periods.iso_day(span.start), periods.iso_day(span.stop - 1)
        )
        if not days:
            return None
        return {"pct": sum(days) / len(days), "days": len(days)}

    def _meter_readings(self, span, energy):
        """Zählerstände (kWh) des Netzzählers am Anfang und Ende des Zeitraums; None ohne Daten."""
        out = {}
        for key, entity in energy["meters"].items():
            if not entity:
                continue
            store_key = METER_STORE_KEYS[key]
            # strict: vor der ersten Aufzeichnung gibt es keinen Stand (kein erfundener Anfang)
            start_wh = self.store.energy_at(store_key, span.start, strict=True)
            if span.is_now:
                end_wh = span.energy_now.get(store_key)
            else:
                end_wh = self.store.energy_at(store_key, span.stop, strict=True)
            if start_wh is None and end_wh is None:
                continue
            out[key] = {
                "start": None if start_wh is None else start_wh / 1000,
                "end": None if end_wh is None else end_wh / 1000,
            }
        return out or None

    def _energy_summary(self, span, live, energy):
        """Netz, PV, Batterie im Zeitraum; None, wenn keine Quelle zugeordnet ist."""
        roles = active_roles(energy["sources"], energy["mains_position"])
        if not roles:
            return None
        keys = [k for r in roles if r in ROLE_KEYS for k in ROLE_KEYS[r]]
        since = min(
            (t for k in keys if (t := self.store.first_ts_of(k)) is not None),
            default=None,
        )
        has_live = span.is_now and any(live.get(k) is not None for k in keys)
        if (since is None or since > span.stop) and not has_live:
            return None  # in diesem Zeitraum gibt es noch keine Quellen-Daten
        kwh = {k: consumption_kwh(*span.edges(self.store, k)) for k in keys}
        live_w = {k: live.get(k) for k in keys}
        live_ok = _all_known(live_w.values())
        has_grid = "grid" in roles
        house = house_value(kwh) if has_grid else None
        import_cost = export_revenue = mixed = None
        if has_grid:
            import_cost = self._scheduled_cost(
                "grid_import", span, self.store.prices("import")
            )
            export_revenue = self._scheduled_cost(
                "grid_export", span, self.store.prices("export")
            )
            mixed = import_cost / house if house > 0 else None
        return {
            "roles": roles,
            "since": since if since is not None and since > span.start else None,
            "mains_position": energy["mains_position"],
            "price_mode": energy["price_mode"],
            "plant": energy["plant"],
            **plant_ratios(energy["plant"], kwh),
            "battery_efficiency": battery_efficiency(kwh, span.stop - span.start),
            "meters": self._meter_readings(span, energy),
            "kwh": kwh | {"house": house},
            "live": live_w
            | {
                "house": house_value(live_w) if has_grid and live_ok else None,
                "soc": live.get("soc"),
            },
            "soc_peak": self._soc_peak(span),
            "import_cost": import_cost,
            "export_revenue": export_revenue,
            "net_cost": None if import_cost is None else import_cost - export_revenue,
            "mixed_price": mixed,
            "flows_kwh": allocate(kwh) if has_grid else None,
            "flows_w": allocate(live_w) if has_grid and live_ok else None,
        } | (ratios(kwh) if has_grid else {"autarky": None, "self_consumption": None})

    def summary(self, qs):
        period, anchor, end = _period_args(qs)
        info = periods.describe(period, anchor, end=end)
        now = time.time()
        if info["start"] > now:
            raise ValueError("Zeitraum liegt in der Zukunft")
        is_now = info["end"] > now
        energy_now, live = self.collector.snapshot()
        span = Span(info["start"], min(info["end"], now), is_now, energy_now)
        schedule = self.store.prices("import")
        price_now = price_at(schedule, span.stop - 1)
        rows = []
        for c in self.channel_list():
            kwh = consumption_kwh(*span.edges(self.store, c["key"]))
            if c["price"] is not None:
                cost = kwh * c["price"]
            else:
                cost = self._scheduled_cost(c["key"], span, schedule)
            rows.append(channel_row(c, kwh, cost, live, price_now))
        energy_cfg = self.energy_config()
        energy = self._energy_summary(span, live, energy_cfg)
        mixed = energy["mixed_price"] if energy else None
        if mixed is not None and energy_cfg["price_mode"] == PRICE_MIXED:
            for r in rows:
                if not r["price_custom"]:
                    r["cost"] = r["kwh"] * mixed
        tot = totals(rows)
        if (
            energy
            and energy["kwh"]["house"] is not None
            and energy_cfg["mains_position"] == MAINS_SUB
        ):
            energy["kwh"]["outside_vue"] = max(
                energy["kwh"]["house"] - tot["mains_kwh"], 0.0
            )
        by_key = {r["key"]: r for r in rows}
        return {
            "forecast": self._forecast(info, now, tot, energy),
            "updated": now,
            "source": self.source,
            "period": info,
            "is_now": is_now,
            "first_ts": self.store.first_ts(),
            "price_now": price_now,
            "price_changed": bool(price_changes(schedule, span.start, span.stop)),
            "prices": {
                kind: price_list(self.store.prices(kind), periods.iso_day)
                for kind in PRICE_KINDS
            },
            "channels": rows,
            "groups": [group_row(g, by_key) for g in self.store.groups()],
            "phases": phase_rows(rows),
            "totals": tot,
            "energy": energy,
        }

    def _source_series(self, ctx, roles):
        """Verlauf der Quellen-Zähler und des Hausverbrauchs."""
        keys = [k for r in roles if r in ROLE_KEYS for k in ROLE_KEYS[r]]
        out = {key: self._kwh_entry(key, ctx) for key in keys}
        for key, kind in (("grid_import", "import"), ("grid_export", "export")):
            if key in out:
                schedule = self.store.prices(kind)
                out[key]["cost"] = self._bucket_cost(
                    key, out[key]["kwh"], ctx, schedule
                )
        if "grid" in roles:
            out["house"] = {
                field: [
                    house_value(dict(zip(keys, col, strict=True)))
                    if _all_known(col)
                    else None
                    for col in zip(*(out[k][field] for k in keys), strict=True)
                ]
                for field in ("kwh", "w")
                if all(field in out[k] for k in keys)
            }
        return out

    def _kwh_entry(self, key, ctx):
        boundaries, now = ctx["boundaries"], ctx["now"]
        live_wh = ctx["energy_now"].get(key)
        energies = self.store.energy_series(key, boundaries, hourly=ctx["hourly"])
        entry = {"kwh": bucket_values(energies, boundaries, now, live_wh, "kWh")}
        if ctx["watts"]:
            entry["w"] = bucket_values(energies, boundaries, now, live_wh, "W")
        return entry

    def series(self, qs):
        period, anchor, end = _period_args(qs)
        info = periods.describe(period, anchor, end=end)
        energy_now, _live = self.collector.snapshot()
        fine = info["resolution"] == periods.QUARTER
        # Ohne Minutenwerte (nur Stundenwerte, z. B. aus dem HA-Import) wären 15-Minuten-Buckets
        # Spitzen jede Stunde: dann Stunden-Buckets
        coarse = fine and not self.store.has_minutes(info["start"], info["end"])
        ctx = {
            "boundaries": periods.buckets(
                period,
                anchor,
                end,
                periods.HOUR_BUCKET_S if coarse else periods.DAY_BUCKET_S,
            ),
            "hourly": not fine or coarse,
            "watts": fine,
            "now": time.time(),
            "energy_now": energy_now,
        }
        energy = self.energy_config()
        sources = self._source_series(
            ctx, active_roles(energy["sources"], energy["mains_position"])
        )
        mixed = None
        if energy["price_mode"] == PRICE_MIXED and "house" in sources:
            mixed = [
                c / h if c is not None and h else None
                for c, h in zip(
                    sources["grid_import"]["cost"], sources["house"]["kwh"], strict=True
                )
            ]
        schedule = self.store.prices("import")
        out = {}
        for ch in self.channel_list():
            entry = self._kwh_entry(ch["key"], ctx)
            if ch["price"] is not None:
                entry["cost"] = [
                    v * ch["price"] if v is not None else None for v in entry["kwh"]
                ]
            elif mixed is not None:
                entry["cost"] = _times(entry["kwh"], mixed)
            else:
                entry["cost"] = self._bucket_cost(
                    ch["key"], entry["kwh"], ctx, schedule
                )
            out[ch["key"]] = entry
        for g in self.store.groups():
            members = [out[k] for k in g["members"] if k in out]
            out[f"g{g['id']}"] = {
                field: sum_series([m[field] for m in members])
                for field in ("kwh", "cost", "w")
                if all(field in m for m in members) and members
            }
        return {
            "period": info,
            "buckets": ctx["boundaries"],
            "coarse": coarse,
            "series": out | sources,
        }

    def ui(self, _qs):
        return self.store.ui()

    def sources(self, _qs):
        """Zuordnung der Quellen mit aktuell gemeldeten Eingängen und Live-Werten je Rolle."""
        energy = self.energy_config()
        reader = self.collector.reader
        now = time.time()
        available = reader.available(now) if isinstance(reader, PushReader) else {}
        channels = self.collector.channels
        known = {}
        if self.connectors is not None:
            available = available | self.connectors.available(now)
            known = self.connectors.entity_info(now, {c["key"] for c in channels})
        info = entity_hints(available, known, {c.get("entity") for c in channels})
        _energy, live = self.collector.snapshot()
        powers = {
            r: role_power(energy["sources"][r], available)
            for r in (*POWER_ROLES, "soc")
        }
        return energy | {
            "available": available,
            "available_info": info,
            "role_values": powers,
            "live": {k: live.get(k) for keys in ROLE_KEYS.values() for k in keys},
            "push": isinstance(reader, PushReader),
            "push_active": any(e not in known for e in available),
            "channel_connector": self.channel_connector(),
            "channel_connectors": [
                {"id": spec["id"], "name": spec["name"]}
                for spec in (self.connectors.specs() if self.connectors else [])
                if TYPES[spec["type"]].provides_channels
            ],
        }

    def connector_list(self, _qs):
        """Verfügbare Typen mit Formularfeldern und die eingerichteten Konnektoren samt Stand."""
        manager = self._connector_manager()
        return {
            "types": type_infos(),
            "categories": CATEGORIES,
            "items": manager.status(time.time()),
        }

    def _connector_manager(self):
        if self.connectors is None:
            raise ValueError("Konnektoren sind hier nicht verfügbar")
        return self.connectors

    def save_connector(self, data):
        return {"ok": True, "item": self._connector_manager().save(data)}

    def test_connector(self, data):
        return self._connector_manager().test(data)

    def delete_connector(self, data):
        manager = self._connector_manager()
        connector_id = str(data.get("id", ""))
        used = [
            role
            for role, cfg in self.energy_config()["sources"].items()
            if any(str(e).startswith(f"{connector_id}:") for e in cfg["entities"])
        ]
        if self.channel_connector() == connector_id:
            used.append("Kreise und Hauptphasen")
        if used:
            raise ValueError(
                f"Wird in den Quellen verwendet ({', '.join(used)}). Dort zuerst entfernen."
            )
        manager.delete(connector_id)
        return {"ok": True}

    # ------------------------------------------------------------------ Schreiben

    def save_channels(self, data):
        for item in _require(data.get("channels"), list, "channels"):
            key = str(item.get("key", ""))
            if key not in self.config:
                raise ValueError(f"Unbekannter Kanal: {key}")
            if self.config[key]["kind"] != "circuit":
                raise ValueError(
                    "Hauptphasen sind fest und können nicht bearbeitet werden"
                )
            name = str(item.get("name", "")).strip()[:NAME_MAX]
            if not name:
                raise ValueError("Name darf nicht leer sein")
            phase = str(item.get("phase", "")).strip().upper()
            if phase not in ("", *PHASES):
                raise ValueError("Phase muss L1, L2, L3 oder leer sein")
            self.store.update_channel(
                key,
                name,
                phase,
                _optional_price(item.get("price")),
                _optional_watts(item.get("alarm_w")),
            )
        self._alarms_changed()
        return {"ok": True}

    def _alarms_changed(self):
        if self.alarms is not None:
            self.alarms.invalidate()

    def save_group(self, data):
        name = str(data.get("name", "")).strip()[:NAME_MAX]
        if not name:
            raise ValueError("Gruppenname fehlt")
        members = sorted(
            {str(k) for k in _require(data.get("members"), list, "members")}
        )
        unknown = [k for k in members if k not in self.config]
        if unknown or not members:
            raise ValueError("Mindestens ein bekannter Kreis muss gewählt sein")
        raw_id = data.get("id")
        group_id = int(raw_id) if raw_id not in (None, "") else None
        alarm_w = _optional_watts(data.get("alarm_w"))
        group_id = self.store.write_group(group_id, name, members, alarm_w)
        self._alarms_changed()
        return {"id": group_id}

    def delete_group(self, data):
        self.store.delete_group(int(data["id"]))
        self._alarms_changed()
        return {"ok": True}

    def alarm_log(self, _qs):
        """Alarmverlauf, neueste zuerst; laufende mit der aktuellen Leistung."""
        _energy, live = self.collector.snapshot()
        members = {str(g["id"]): g["members"] for g in self.store.groups()}
        log = self.store.alarms()
        for alarm in log:
            if alarm["end_ts"] is None:
                keys = (
                    [alarm["ref"]]
                    if alarm["kind"] == KIND_CHANNEL
                    else members.get(alarm["ref"], [])
                )
                alarm["current_w"] = sum_known([live.get(k) for k in keys])
        return {"log": log, "warnings": self.warnings()}

    def warnings(self):
        """Systemwarnungen für die Anzeige oben auf der Seite."""
        found = [
            watcher.warning()
            for watcher in (self.mdns_watchdog, self.updater)
            if watcher is not None
        ]
        return [text for text in found if text]

    def _updater(self):
        if self.updater is None:
            raise ValueError("Auto-Update ist hier nicht verfügbar")
        return self.updater

    def update_config(self, _qs):
        return self._updater().status()

    def save_update(self, data):
        return self._updater().save(data)

    def run_update(self, _data):
        """Jetzt auf ein neues Release prüfen und es bei Bedarf einspielen."""
        try:
            return self._updater().run(force=True)
        except InternalUpdateError as exc:
            raise ServerFault(str(exc)) from exc
        except UpdateError as exc:
            raise ValueError(str(exc)) from exc

    def clear_alarms(self, _data):
        return {"deleted": self.store.delete_closed_alarms()}

    def push_config(self, _qs):
        """Push-Adresse; das Token wird nie zurückgegeben, nur ob eines gesetzt ist."""
        cfg = self.notifier.config()
        options = {k: cfg[k] for k in DEFAULTS}
        return {"url": cfg["url"], "has_token": bool(cfg["token"]), "options": options}

    def save_push(self, data):
        token = data.get("token")
        self.notifier.save(
            data.get("url"),
            None if token is None else str(token),
            data.get("options"),
        )
        return self.push_config({})

    def alarm_settings(self, _qs):
        delay = self.alarms.delay_s() if self.alarms is not None else DEFAULT_DELAY_S
        return {"delay_s": delay}

    def save_alarm_settings(self, data):
        delay = clean_delay(data.get("delay_s"))
        self.store.set_json_setting(ALARM_SETTING_KEY, {"delay_s": delay})
        self._alarms_changed()
        return {"delay_s": delay}

    def system_config(self, _qs):
        """Rechnername für mDNS (<name>.local) und ob der Responder läuft."""
        stored = self.store.json_setting("system", {})
        name = stored.get("hostname", DEFAULT_HOSTNAME)
        running = self.mdns is not None and self.mdns.address is not None
        return {
            "hostname": name,
            "holiday_state": stored.get("holiday_state", ""),
            "language": i18n.language(),
            "languages": i18n.LANGUAGES,
            TRUST_PROXY: self.trust_proxy,
            "address": self.mdns.address if running else None,
            "running": running and self.mdns.hostname == name,
        }

    def save_system(self, data):
        # alles unter einer Sperre (lesen, zusammenführen, speichern, Sprache, mDNS-Name):
        # zwei Speichern laufen nacheinander, sonst gewinnt in der Datenbank ein anderer
        # Name als im Responder. Das ist Serialisierung, keine Rückabwicklung bei Fehlern.
        with self._system_lock:
            stored = self.store.json_setting("system", {})
            name = clean_hostname(data.get("hostname", stored.get("hostname")))
            state = str(data.get("holiday_state", stored.get("holiday_state", "")))
            if state and state not in HOLIDAY_STATES:
                raise ValueError("Unbekanntes Bundesland")
            lang = i18n.clean_language(data.get("language", i18n.language()))
            proxy = _proxy_choice(data)
            # eigener Schlüssel für die Sprache: eine ältere Version schreibt "system" ohne sie
            # neu und ließe die Wahl sonst verschwinden. Beides in einer Transaktion: scheitert
            # das Speichern, ändern sich weder Datenbank noch Sprache noch mDNS-Name.
            self.store.set_json_settings(
                {
                    "system": {"hostname": name, "holiday_state": state},
                    i18n.SETTING_KEY: lang,
                    **proxy,
                }
            )
            i18n.set_language(lang)
            self._apply_proxy_choice(proxy)
            # auch ohne Namenswechsel, solange der Responder keine Adresse hat: ein früher
            # gescheiterter Start (Netz fehlte) wird beim nächsten Speichern neu versucht
            if self.mdns is not None and (
                self.mdns.hostname != name or self.mdns.address is None
            ):
                # Gespeichertes bleibt gültig; "running" in der Antwort zeigt den Rest
                try:
                    self.mdns.rename(name)
                except Exception:
                    LOG.exception("mDNS-Name konnte nicht auf %s geändert werden", name)
        return self.system_config({})

    def _apply_proxy_choice(self, proxy):
        """Gilt ab der nächsten Anfrage; ein Wechsel steht im Protokoll."""
        enabled = proxy.get(TRUST_PROXY, self.trust_proxy)
        if enabled != self.trust_proxy:
            self.trust_proxy = enabled
            LOG.info(
                "Anmeldesperre je Gerät hinter einem Proxy: %s",
                "ein" if enabled else "aus",
            )

    def about(self, _qs):
        return about_info({"python": platform.python_version(), "pid": os.getpid()})

    def restart_server(self, _data):
        """Server neu starten (Antwort geht vorher raus, der Neustart folgt kurz danach)."""
        if self.restart is None:
            raise ValueError("Neustart ist hier nicht verfügbar")
        self.restart()
        return {"ok": True}

    def backup_status(self, _qs):
        if self.backup is None:
            raise ValueError("Backup ist nicht eingerichtet")
        return self.backup.status()

    def save_backup(self, data):
        if self.backup is None:
            raise ValueError("Backup ist nicht eingerichtet")
        self.backup.save(data)
        return self.backup.status()

    def run_backup(self, _data):
        if self.backup is None:
            raise ValueError("Backup ist nicht eingerichtet")
        try:
            self.backup.run()
        except (OSError, sqlite3.Error, RuntimeError) as exc:
            raise ValueError(f"Backup fehlgeschlagen: {exc}") from exc
        return self.backup.status()

    def export_csv(self, qs, user=None):
        """(Inhalt, Dateiname, Typ) des CSV-Exports für den gewählten Zeitraum."""
        options = export.parse_options(qs)
        scope = self.scope(user)
        access.check_export(scope)
        summary = access.restrict_summary(self.summary(qs), scope)
        if options["mode"] == "series":
            series = access.restrict_series(self.series(qs), scope)
            rows = export.series_rows(summary, series, options)
        else:
            rows = export.summary_rows(summary, options)
        return export.to_csv(rows), export.filename(qs), "text/csv; charset=utf-8"

    def test_push(self, _data):
        try:
            self.notifier.send(
                i18n.tr("Test vom Energy Monitor"),
                i18n.tr("So sehen Alarme auf dem Handy aus."),
            )
        except OSError as exc:
            raise ValueError(f"Senden fehlgeschlagen: {exc}") from exc
        base, topic = split_topic_url(self.notifier.config()["url"])
        # nur das Ende des Themas: reicht zum Vergleich mit der App, ohne es offenzulegen
        return {"ok": True, "server": urlsplit(base).netloc, "topic_end": topic[-6:]}

    def save_price(self, data):
        """Preis mit 'gültig ab' (YYYY-MM-DD); leeres Datum = ab Beginn."""
        kind = _price_kind(data)
        price = _optional_price(data.get("price"))
        if price is None:
            raise ValueError("Preis fehlt")
        raw = str(data.get("valid_from") or "").strip()
        valid_from = int(periods.local_ts(periods.parse_anchor(raw))) if raw else 0
        self.store.set_price(valid_from, price, kind)
        return {"ok": True}

    def delete_price(self, data):
        self.store.delete_price(int(data["valid_from"]), _price_kind(data))
        return {"ok": True}

    def save_sources(self, data):
        """Rollen-Zuordnung, Lage der Vue-Hauptwandler und Preisart der Kreise."""
        sources = clean_sources(_require(data.get("sources"), dict, "sources"))
        position = str(data.get("mains_position") or MAINS_SUB)
        if position not in MAINS_POSITIONS:
            raise ValueError("Lage der Hauptwandler muss sub oder grid sein")
        mode = str(data.get("price_mode") or PRICE_MIXED)
        if mode not in PRICE_MODES:
            raise ValueError("Preisart muss mixed oder import sein")
        plant = clean_plant(data.get("plant"))
        meters = clean_meters(data.get("meters"))
        channel_connector = self._clean_channel_connector(data.get("channel_connector"))
        self.store.set_json_setting("sources", sources)
        self.store.set_json_setting("plant", plant)
        self.store.set_json_setting("meters", meters)
        self.store.set_setting("mains_position", position)
        self.store.set_setting("price_mode", mode)
        self.store.set_setting("channel_connector", channel_connector)
        self.collector.configure(sources, position)
        self.collector.set_channel_connector(channel_connector)
        self.collector.configure_meters(meters)
        return {"ok": True}

    def _clean_channel_connector(self, raw):
        """'' (Reader) oder die Kennung eines eingerichteten Konnektors."""
        connector_id = str(raw or "").strip()
        known = {s["id"] for s in self.connectors.specs()} if self.connectors else set()
        if connector_id and connector_id not in known:
            raise ValueError("Unbekannter Konnektor für die Kreise")
        return connector_id

    def save_ui(self, data):
        """Sichtbare Diagrammreihen mit ihrem festen Farbplatz: {"visible": {key: slot}}."""
        visible = _require(data.get("visible"), dict, "visible")
        if len(visible) > UI_MAX_SERIES:
            raise ValueError(f"Höchstens {UI_MAX_SERIES} Reihen gleichzeitig")
        clean = {}
        for key, slot in visible.items():
            if (
                not isinstance(slot, int)
                or not 0 <= slot < UI_MAX_SERIES
                or len(key) > 40
            ):
                raise ValueError("Ungültige Reihe oder Farbplatz")
            clean[str(key)] = slot
        if len(set(clean.values())) != len(clean):
            raise ValueError("Jeder Farbplatz darf nur einmal vergeben sein")
        self.store.set_ui({"visible": clean})
        return {"ok": True}

    def ingest(self, data):
        """Nimmt Leistungswerte entgegen: {"secret": ..., "values": {entity: W}}."""
        if not self.ingest_secret:
            raise PermissionError("Ingest ist nicht konfiguriert")
        if not hmac.compare_digest(str(data.get("secret", "")), self.ingest_secret):
            raise PermissionError("falsches Geheimnis")
        if not isinstance(self.collector.reader, PushReader):
            raise PermissionError("Quelle ist nicht 'push'")
        values = _require(data.get("values"), dict, "values")
        clean = {str(entity)[:255]: to_watts(raw) for entity, raw in values.items()}
        accepted = self.collector.reader.update(clean, time.time())
        return {"ok": True, "accepted": accepted}


def _static_path(static_dir, url_path):
    """Datei unterhalb von static_dir oder None (kein Ausbruch per '..')."""
    rel = "index.html" if url_path in ("", "/") else url_path.lstrip("/")
    full = os.path.normpath(os.path.join(static_dir, rel))
    if not full.startswith(os.path.normpath(static_dir) + os.sep):
        return None
    ext = os.path.splitext(full)[1]
    if ext not in CONTENT_TYPES or not os.path.isfile(full):
        return None
    return full, CONTENT_TYPES[ext]


def _etag_matches(header, tag):
    """True, wenn If-None-Match den ETag nennt (auch in einer Liste oder als schwacher W/)."""
    if not header:
        return False
    tags = {part.strip().removeprefix("W/") for part in header.split(",")}
    return tag in tags or "*" in tags


def _static_reply(path, ctype, if_none_match):
    """(Status, Kopfzeilen, Inhalt); kennt der Browser den Stand schon, „304“ ohne Inhalt."""
    with open(path, "rb") as fh:
        body = fh.read()
    # aus dem Inhalt, nicht aus Größe und Zeit: auch eine Änderung gleicher Länge fällt auf
    tag = f'"{hashlib.sha256(body).hexdigest()[:16]}"'
    # jedes Mal nachfragen: nach einem Update gilt sofort die neue Datei
    headers = {"ETag": tag, "Cache-Control": "no-cache"}
    if _etag_matches(if_none_match, tag):
        return 304, headers, b""
    return (
        200,
        headers | {"Content-Type": ctype, "Content-Length": str(len(body))},
        body,
    )


def _fresh_reply(status, body, ctype, extra=None):
    """Antwort, die nie zwischengespeichert wird."""
    headers = {
        "Content-Type": ctype,
        "Content-Length": str(len(body)),
        "Cache-Control": "no-store",
    }
    return status, headers | (extra or {}), body


def _build_service_worker(static_dir):
    """Inhalt von /sw.js. Verschwindet eine Datei der Liste, während sie gelesen wird (der
    Tausch durch das Update kam nach dem Durchlaufen des Ordners), liest ein zweiter Versuch
    den neuen Stand; erst ein erneuter Fehler zählt."""
    try:
        return service_worker(static_dir, CONTENT_TYPES)
    except FileNotFoundError as exc:
        LOG.debug("sw.js: Datei verschwunden (%s), zweiter Versuch", exc)
        return service_worker(static_dir, CONTENT_TYPES)


def _service_worker_reply(static_dir):
    """Antwort für /sw.js. Fehlt die Vorlage oder ist sie kaputt: 500 und Eintrag im Log.

    Kein 404: das Handy behält dann seinen bisherigen Worker und dessen Oberfläche. Ist die
    Oberfläche erst während des Lesens verschwunden (Tausch durch das Update), gilt wie bei
    den anderen Dateien: 503, später noch einmal fragen.
    """
    try:
        body = _build_service_worker(static_dir)
    except ShellChanging as exc:
        LOG.warning(
            "sw.js: Oberfläche in %s ändert sich noch, später erneut fragen", exc
        )
        return _retry_reply()
    except (OSError, ValueError) as exc:
        # ValueError: kaputte Vorlage, das bleibt ein Fehler; OSError ohne Oberfläche: Tausch
        if not isinstance(exc, ValueError) and _shell_missing(static_dir):
            return _retry_reply()
        LOG.error("Service Worker nicht auslieferbar", exc_info=exc)
        return _fresh_reply(500, b"service worker unavailable", TEXT_TYPE)
    return _fresh_reply(200, body, CONTENT_TYPES[".js"])


def _retry_reply():
    """503 mit Wartezeit: kurz darauf noch einmal fragen."""
    return _fresh_reply(503, b"try again", TEXT_TYPE, {"Retry-After": "2"})


def _shell_missing(static_dir):
    """True, wenn die Oberfläche fehlt: Ohne index.html gibt es keine.

    Das ist der Tausch durch das Update (der alte Ordner ist weg, der neue noch nicht da oder
    noch nicht vollständig) oder eine beschädigte Installation.
    """
    if os.path.isfile(os.path.join(static_dir, "index.html")):
        return False
    LOG.warning(
        "Oberfläche in %s fehlt (Update im Gang oder Installation beschädigt)",
        static_dir,
    )
    return True


def _read_error_reply(static_dir, path, exc):
    """Antwort auf einen Lesefehler: 503, wenn die Datei beim Tausch durch das Update verschwand
    (oder die Oberfläche fehlt), sonst ein echter Fehler mit Eintrag im Log (z. B. Rechte)."""
    if isinstance(exc, FileNotFoundError) or _shell_missing(static_dir):
        LOG.warning(
            "Datei %s nicht lesbar: %s", path, exc
        )  # mit der Ursache, auch ohne Ordner
        return _retry_reply()
    LOG.error("Datei %s nicht lesbar", path, exc_info=exc)
    return _fresh_reply(500, b"file unreadable", TEXT_TYPE)


def _file_reply(static_dir, url_path, if_none_match):
    """(Status, Kopfzeilen, Inhalt) für alles außerhalb von /api/; None heißt 404."""
    if url_path == SW_URL:
        if _shell_missing(static_dir):
            return _retry_reply()
        return _service_worker_reply(static_dir)
    if url_path == LICENSE_URL and os.path.isfile(LICENSE_FILE):
        found = (LICENSE_FILE, TEXT_TYPE)
    else:
        found = _static_path(static_dir, url_path)
    if found is None:
        return _retry_reply() if _shell_missing(static_dir) else None
    try:
        return _static_reply(*found, if_none_match)
    except OSError as exc:
        return _read_error_reply(static_dir, found[0], exc)


def _content_length(headers):
    """Länge des Anfragetexts; None, wenn die Angabe unbrauchbar ist."""
    try:
        length = int(headers.get("Content-Length") or 0)
    except ValueError:
        return None
    return length if length >= 0 else None


def make_handler(app, static_dir):
    accounts = AuthApi(app.auth, circuits=app.circuit_keys)
    get_routes = {
        "/api/summary": app.summary,
        "/api/series": app.series,
        "/api/ui": app.ui,
        "/api/sources": app.sources,
        "/api/alarms": app.alarm_log,
        "/api/push": app.push_config,
        "/api/alarm-settings": app.alarm_settings,
        "/api/system": app.system_config,
        "/api/about": app.about,
        "/api/connectors": app.connector_list,
        "/api/backup": app.backup_status,
        "/api/update": app.update_config,
    }
    file_routes = {"/api/export.csv": app.export_csv}
    post_routes = {
        "/api/channel": app.save_channels,
        "/api/group": app.save_group,
        "/api/group/delete": app.delete_group,
        "/api/price": app.save_price,
        "/api/price/delete": app.delete_price,
        "/api/sources": app.save_sources,
        "/api/ui": app.save_ui,
        "/api/ingest": app.ingest,
        "/api/alarms/clear": app.clear_alarms,
        "/api/push": app.save_push,
        "/api/push/test": app.test_push,
        "/api/alarm-settings": app.save_alarm_settings,
        "/api/system": app.save_system,
        "/api/system/restart": app.restart_server,
        "/api/backup": app.save_backup,
        "/api/backup/run": app.run_backup,
        "/api/update": app.save_update,
        "/api/update/run": app.run_update,
        "/api/connectors": app.save_connector,
        "/api/connectors/test": app.test_connector,
        "/api/connectors/delete": app.delete_connector,
    }
    get_routes["/api/health"] = lambda _qs: {"ok": True}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path.startswith(API_PREFIX):
                qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                return self._api("GET", parsed.path, qs)
            reply = _file_reply(
                static_dir, parsed.path, self.headers.get("If-None-Match")
            )
            if reply is None:
                return self._send_json({"error": NOT_FOUND}, 404)
            status, headers, body = reply
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = _content_length(self.headers)
            if foreign_origin(self.headers):
                self._drain(length)
                return self._send_json({"error": FOREIGN_ORIGIN}, 403)
            if length is None:
                return self._send_json({"error": "ungültige Content-Length"}, 400)
            if length > MAX_BODY:
                return self._send_json({"error": "Anfrage zu groß"}, 413)
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._send_json({"error": "ungültiges JSON"}, 400)
            if not isinstance(data, dict):
                return self._send_json({"error": "JSON-Objekt erwartet"}, 400)
            return self._api("POST", urlparse(self.path).path, data)

        def _api(self, method, path, data):
            """Erst prüfen, ob das Konto das darf, dann die Route ausführen."""
            port = self.server.server_address[1]
            session = read_session(self.headers, port)
            try:
                # die Lebenszeichen-Abfrage braucht keine Sitzung: kein Datenbankzugriff
                is_health = method == "GET" and path == "/api/health"
                user = None if is_health else app.auth.user_for(session)
            except sqlite3.Error as exc:
                return self._database_error(exc)
            denied = refusal(method, path, user)
            if denied is not None:
                status, message = denied
                return self._send_json({"error": message}, status)
            account_routes = (
                accounts.get_routes if method == "GET" else accounts.post_routes
            )
            if path in account_routes:
                ctx = {
                    "session": session,
                    "user": user,
                    "client": client_address(
                        self.client_address[0],
                        self.headers,
                        trust_proxy=app.trust_proxy,
                    ),
                }
                return self._run(lambda: account_routes[path](data, ctx), port=port)
            routes = get_routes if method == "GET" else post_routes
            if path in routes:
                return self._run(
                    lambda: limit_reply(app, user, path, routes[path](data))
                )
            if method == "GET" and path in file_routes:
                return self._run(lambda: file_routes[path](data, user), as_file=True)
            return self._send_json({"error": NOT_FOUND}, 404)

        def _run(self, action, as_file=False, port=None):
            """port gesetzt: Anmelde-Route, die (Antwort, neue Sitzung) liefert."""
            try:
                result = action()
            except (ValueError, KeyError, TypeError) as exc:
                path = self._log_path()
                LOG.debug("Eingabefehler bei %s", path, exc_info=exc)  # mit Traceback
                if not isinstance(exc, ValueError):  # fehlendes Feld, falscher Typ
                    LOG.warning("Eingabefehler bei %s: %r", path, exc)  # eine Zeile
                return self._send_json({"error": str(exc)}, 400)
            except Busy as exc:
                return self._send_json({"error": str(exc)}, 503)
            except PermissionError as exc:
                return self._send_json({"error": str(exc)}, 403)
            except ServerFault as exc:
                return self._send_json({"error": str(exc)}, 500)
            except sqlite3.Error as exc:
                return self._database_error(exc)
            except Exception:  # Antwort statt abgebrochener Verbindung
                LOG.exception("Unerwarteter Fehler bei %s", self._log_path())
                return self._send_json({"error": INTERNAL_ERROR}, 500)
            if as_file:
                return self._send_file(*result)
            if port is None:
                return self._send_json(result)
            payload, session = result
            cookie = None
            if session is not None:
                cookie = session_cookie(port, session, is_https(self.headers))
            return self._send_json(payload, cookie=cookie)

        def _drain(self, length):
            """Den Körper einer abgelehnten Anfrage lesen: sonst setzt das Schließen die
            Verbindung zurück, und der Client sieht die Antwort nicht."""
            if length and length <= MAX_BODY:
                self.rfile.read(length)

        def _log_path(self):
            """Adresse ohne Abfrage und ohne Zeilenumbrüche für das Log (kein Einschleusen)."""
            return self.path.partition("?")[0].replace("\r", "").replace("\n", "")

        def _database_error(self, exc):
            # der SQLite-Text nennt Tabellen und Spalten: nur ins Log, auch vor der Anmeldung
            LOG.error("Datenbankfehler", exc_info=exc)
            return self._send_json({"error": DATABASE_ERROR}, 500)

        def _send_file(self, body, name, ctype):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, payload, status=200, cookie=None):
            body = json.dumps(i18n.translate(payload), ensure_ascii=False).encode(
                "utf-8"
            )
            self._respond(status, body, "application/json; charset=utf-8", cookie)

        def _respond(self, status, body, ctype, cookie=None):
            self.send_response(status)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def end_headers(self):  # gilt für jede Antwort, auch Fehlerseiten
            # keine Einbettung in andere Seiten: SameSite schützt nicht vor einem Rahmen
            # derselben Site (anderer Dienst auf demselben Rechner), dort ginge das Cookie mit
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            super().end_headers()

        def log_message(self, fmt, *args):
            LOG.debug(fmt, *args)

    return Handler
