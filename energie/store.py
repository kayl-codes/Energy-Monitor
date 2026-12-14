# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""SQLite-Speicher: Kanäle, Gruppen, Einstellungen und Zählerstände.

Zählerstände liegen minütlich in 'sample' (begrenzte Aufbewahrung) und zur vollen
Stunde in 'sample_hour' (dauerhaft). Der Verbrauch eines Zeitraums ist die Differenz
zweier Zählerstände.
"""

import bisect
import contextlib
import json
import logging
import os
import secrets
import sqlite3
import threading

from .access import (
    check_access_shape,
    clean_flags,
    dump_access,
    dump_flags,
    is_damaged,
    load_access,
    load_flags,
)
from .config import is_reserved_key

LOG = logging.getLogger("energie")

SCHEMA = """
CREATE TABLE IF NOT EXISTS channel (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phase TEXT NOT NULL DEFAULT '',
    price REAL
);
CREATE TABLE IF NOT EXISTS grp (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS grp_member (
    grp_id INTEGER NOT NULL REFERENCES grp(id) ON DELETE CASCADE,
    channel_key TEXT NOT NULL REFERENCES channel(key) ON DELETE CASCADE,
    PRIMARY KEY (grp_id, channel_key)
);
CREATE TABLE IF NOT EXISTS sample (
    channel_key TEXT NOT NULL,
    ts INTEGER NOT NULL,
    energy_wh REAL NOT NULL,
    power_w REAL,
    PRIMARY KEY (channel_key, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sample_hour (
    channel_key TEXT NOT NULL,
    ts INTEGER NOT NULL,
    energy_wh REAL NOT NULL,
    PRIMARY KEY (channel_key, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS soc_day (
    day TEXT PRIMARY KEY,
    max_pct REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS setting (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account (
    name TEXT PRIMARY KEY COLLATE NOCASE,
    role TEXT NOT NULL,
    pw TEXT NOT NULL,
    created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS session (
    key TEXT PRIMARY KEY,
    account TEXT NOT NULL COLLATE NOCASE,
    expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS session_expires ON session(expires);
CREATE INDEX IF NOT EXISTS session_account ON session(account);
CREATE TABLE IF NOT EXISTS price (
    valid_from INTEGER PRIMARY KEY,
    price REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS price_export (
    valid_from INTEGER PRIMARY KEY,
    price REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS alarm (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    ref TEXT NOT NULL,
    name TEXT NOT NULL,
    threshold REAL NOT NULL,
    start_ts INTEGER NOT NULL,
    value REAL NOT NULL,
    max_value REAL NOT NULL,
    max_ts INTEGER NOT NULL,
    end_ts INTEGER
);
CREATE INDEX IF NOT EXISTS alarm_start ON alarm(start_ts);
"""

# Spalten, die nach der ersten Version dazukamen: (Tabelle, Spalte, Typ)
ADDED_COLUMNS = (
    ("channel", "alarm_w", "REAL"),
    ("grp", "alarm_w", "REAL"),
    ("alarm", "push_start", "INTEGER"),  # 1 = Push gesendet, 0 = Fehler, NULL = nicht
    ("alarm", "push_end", "INTEGER"),
    ("account", "access", "TEXT"),  # JSON-Liste freigegebener Kreise, NULL = alle
    ("account", "flags", "TEXT"),  # JSON-Freigaben (access.FLAGS)
)
PUSH_COLUMNS = {"start": "push_start", "end": "push_end"}
ALARM_FIELDS = (
    "id, kind, ref, name, threshold, start_ts, value, max_value, max_ts, end_ts, "
    "push_start, push_end"
)

# Preisart → Tabelle (feste Namen, nie aus Eingaben zusammengesetzt)
PRICE_TABLES = {"import": "price", "export": "price_export"}

SQL_LAST_MINUTE = (
    "SELECT ts, energy_wh FROM sample WHERE channel_key = ? AND ts <= ? "
    "ORDER BY ts DESC LIMIT 1"
)
SQL_LAST_HOUR = (
    "SELECT ts, energy_wh FROM sample_hour WHERE channel_key = ? AND ts <= ? "
    "ORDER BY ts DESC LIMIT 1"
)
SQL_FIRST_MINUTE = (
    "SELECT ts, energy_wh FROM sample WHERE channel_key = ? ORDER BY ts ASC LIMIT 1"
)
SQL_FIRST_HOUR = "SELECT ts, energy_wh FROM sample_hour WHERE channel_key = ? ORDER BY ts ASC LIMIT 1"
SQL_RANGE_MINUTE = (
    "SELECT ts, energy_wh FROM sample WHERE channel_key = ? AND ts > ? AND ts <= ? "
    "ORDER BY ts"
)
SQL_RANGE_HOUR = (
    "SELECT ts, energy_wh FROM sample_hour WHERE channel_key = ? AND ts > ? AND ts <= ? "
    "ORDER BY ts"
)
SQL_BACKFILL_HOURS = (
    "INSERT OR IGNORE INTO sample_hour(channel_key, ts, energy_wh) "
    "SELECT channel_key, ts, energy_wh FROM sample WHERE ts % 3600 = 0"
)


def _latest(rows):
    """Jüngster (ts, energy) aus mehreren Einzelabfragen, oder None."""
    found = [r for r in rows if r]
    return max(found, key=lambda r: r[0]) if found else None


INSERT_ACCOUNT = "INSERT INTO account(name, role, pw, created, access, flags) VALUES (?, ?, ?, ?, ?, ?)"
# „ein Administrator bleibt“ ist Bedingung derselben Anweisung wie die Änderung, auch wenn
# ein zweiter Prozess gerade den anderen herabstuft oder löscht; feste Texte, nichts eingesetzt
# Herabstufung zu „user“: danach sieht das Konto nichts, bis die Freigaben neu gesetzt sind
# (eine alte Liste aus der Zeit als Administrator würde sonst wieder greifen)
SQL_SET_ROLE = (
    "UPDATE account SET role = ?, access = CASE WHEN ? = 'user' AND role != 'user' "
    "THEN '[]' ELSE access END WHERE name = ? AND (? = 'admin' "
    "OR role != 'admin' OR EXISTS (SELECT 1 FROM account WHERE role = 'admin' AND name != ?))"
)
# versioniert: Ein geänderter Trigger braucht einen neuen Namen, sonst bleibt der alte bestehen
SQL_ACCESS_DEFAULT = (
    "CREATE TRIGGER IF NOT EXISTS account_access_default_v1 AFTER INSERT ON account "
    "WHEN NEW.access IS NULL AND NEW.role = 'user' BEGIN "
    "UPDATE account SET access = '[]' WHERE name = NEW.name; END"
)
# jede Herabstufung zu „user“ leert die Liste, auch über andere Wege (etwa set_password mit Rolle)
SQL_ACCESS_DEMOTE = (
    "CREATE TRIGGER IF NOT EXISTS account_access_demote_v2 AFTER UPDATE OF role ON account "
    "WHEN NEW.role = 'user' AND OLD.role != 'user' BEGIN "
    "UPDATE account SET access = '[]' WHERE name = NEW.name; END"
)
# v1 war nur für NULL-Listen gedacht und ist durch v2 ersetzt
SQL_DROP_DEMOTE_V1 = "DROP TRIGGER IF EXISTS account_access_demote_v1"
# Ein Benutzer bekommt nie NULL („alle“): ohne Liste sieht er nichts
SQL_SET_ACCESS = (
    "UPDATE account SET access = CASE WHEN role = 'user' THEN COALESCE(?, '[]') ELSE ? END, "
    "flags = ? WHERE name = ?"
)
SQL_DELETE_ACCOUNT = (
    "DELETE FROM account WHERE name = ? AND (role != 'admin' "
    "OR EXISTS (SELECT 1 FROM account WHERE role = 'admin' AND name != ?))"
)
INSERT_SESSION = "INSERT INTO session(key, account, expires) VALUES (?, ?, ?)"
UPSERT_SETTING = (
    "INSERT INTO setting(key, value) VALUES (?, ?) "
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
)


def _discard_database(path):
    """Eine liegengebliebene Datenbankdatei samt Nebendateien entfernen (falls vorhanden)."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        with contextlib.suppress(FileNotFoundError):
            os.remove(path + suffix)


def _account_of(row):
    """Konto aus einer Zeile (Name, Rolle, Passwort-Hash, Freigaben, Schalter)."""
    return {
        "name": row[0],
        "role": row[1],
        "pw": row[2],
        "access": load_access(row[3]),
        "flags": load_flags(row[4]),
    }


class Store:
    def __init__(self, path, channels, default_price):
        self._lock = threading.Lock()
        # Kontonamen mit defekten Freigaben, je Start einmal gemeldet
        self._warned_damaged = set()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.executescript(SCHEMA)
        self._add_columns()
        with self._lock, self._db:
            for ch in channels:
                self._db.execute(
                    "INSERT OR IGNORE INTO channel(key, name, phase) VALUES (?, ?, ?)",
                    (ch["key"], ch["name"], ch.get("phase", "")),
                )
            if not self._db.execute("SELECT 1 FROM price LIMIT 1").fetchone():
                # Erster Preis gilt ab Beginn; ein früher gespeicherter Standardpreis hat Vorrang
                row = self._db.execute(
                    "SELECT value FROM setting WHERE key = 'default_price'"
                ).fetchone()
                start_price = float(row[0]) if row else default_price
                self._db.execute(
                    "INSERT INTO price(valid_from, price) VALUES (0, ?)", (start_price,)
                )
            self._db.execute(
                "INSERT OR IGNORE INTO price_export(valid_from, price) VALUES (0, 0)"
            )
            self._db.execute(SQL_BACKFILL_HOURS)
        self._report_refused_rows()

    def _report_refused_rows(self):
        """Je Start nennen, was an Zeilen mit abgelehntem Namen nicht mehr gilt."""
        rows = self._rows("SELECT key, name, price, alarm_w FROM channel")
        for key, name, price, alarm_w in rows:
            if not is_reserved_key(key):
                continue
            groups = self._rows(
                "SELECT g.name FROM grp g JOIN grp_member m ON m.grp_id = g.id "
                "WHERE m.channel_key = ? ORDER BY g.name",
                (key,),
            )
            # Namen mit %r: ein Zeilenumbruch darin darf keine eigene Protokollzeile erzeugen
            LOG.warning(
                "Gespeicherter Kanal %r (%r) gilt nicht mehr: Preis %s, Alarmschwelle %s, "
                "Gruppen: %s",
                key,
                name,
                "-" if price is None else price,
                "-" if alarm_w is None else alarm_w,
                ", ".join(repr(g) for (g,) in groups) or "-",
            )

    def _add_columns(self):
        """Ältere Datenbanken um neue Spalten und Trigger ergänzen, in einer Transaktion.

        `BEGIN IMMEDIATE` sperrt Schreibzugriffe anderer Prozesse, bis alles fertig ist. Ohne das
        könnte ein Konto zwischen Spalte und Trigger ohne Freigabe-Regel entstehen, und die
        Prüfung auf fehlende Spalten könnte zwischen zwei Prozessen gegeneinander laufen.
        """
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for table, column, kind in ADDED_COLUMNS:
                    self._add_column(table, column, kind)
                self._db.execute(SQL_ACCESS_DEFAULT)
                self._db.execute(SQL_DROP_DEMOTE_V1)
                self._db.execute(SQL_ACCESS_DEMOTE)
                self._db.execute("COMMIT")
            except BaseException:
                self._roll_back_migration()
                raise

    def _roll_back_migration(self):
        """Offene Migration zurücknehmen; der ursprüngliche Fehler bleibt der gemeldete."""
        if not self._db.in_transaction:
            return
        try:
            self._db.execute("ROLLBACK")
        except sqlite3.Error as error:
            LOG.warning("Zurückrollen der Migration fehlgeschlagen: %s", error)

    def _add_column(self, table, column, kind):
        # Tabellen- und Spaltennamen aus fester Liste, nie aus Eingaben
        names = {
            r[1] for r in self._db.execute(f"PRAGMA table_info({table})")
        }  # NOSONAR S2077: feste Liste
        if column not in names:
            self._db.execute(
                f"ALTER TABLE {table} ADD COLUMN {column} {kind}"
            )  # NOSONAR S2077: feste Liste

    # ------------------------------------------------------------------ Hilfen

    def _rows(self, sql, params=()):
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    def _one(self, sql, params=()):
        with self._lock:
            return self._db.execute(sql, params).fetchone()

    def _write(self, sql, params=()):
        with self._lock, self._db:
            return self._db.execute(sql, params)

    # ------------------------------------------------------------------ Kanäle

    def channels(self):
        """Zeilen früherer Kanäle mit heute abgelehntem Namen bleiben in der Datenbank (die
        Messwerte darunter können von der Quelle stammen), gelten aber nicht mehr als Kanal."""
        rows = self._rows("SELECT key, name, phase, price, alarm_w FROM channel")
        return [
            {"key": k, "name": n, "phase": p, "price": pr, "alarm_w": a}
            for k, n, p, pr, a in rows
            if not is_reserved_key(k)
        ]

    def update_channel(self, key, name, phase, price, alarm_w=None):
        self._write(
            "UPDATE channel SET name = ?, phase = ?, price = ?, alarm_w = ? "
            "WHERE key = ?",
            (name, phase, price, alarm_w, key),
        )

    # ------------------------------------------------------------------ Konten und Sitzungen

    def accounts(self):
        rows = self._rows("SELECT name, role, created FROM account ORDER BY name")
        return [{"name": n, "role": r, "created": c} for n, r, c in rows]

    def account(self, name):
        row = self._one(
            "SELECT name, role, pw, access, flags FROM account WHERE name = ?", (name,)
        )
        if not row:
            return None
        self._warn_damaged(row)
        return _account_of(row)

    def _warn_damaged(self, row):
        """Meldet defekte Freigaben eines Kontos einmal je Start, ohne die Werte zu protokollieren."""
        if not (is_damaged(row[3], list) or is_damaged(row[4], dict)):
            return
        # Prüfen und Eintragen zusammen, sonst meldet ein Parallelzugriff doppelt
        with self._lock:
            if row[0] in self._warned_damaged:
                return
            self._warned_damaged.add(row[0])
        LOG.warning(
            "Gespeicherte Freigaben von %r sind defekt und gelten als nichts",
            row[0],
        )

    def add_account(self, name, role, pw, created, access=None, flags=None):
        """Konto anlegen; `access` sind die freigegebenen Kreise (None = alle).

        Ein Benutzer ohne Liste bekommt durch einen Trigger „nichts sichtbar“ ([]).
        """
        self._write(
            INSERT_ACCOUNT,
            (
                name,
                role,
                pw,
                created,
                dump_access(check_access_shape(access)),
                dump_flags(clean_flags(flags)),
            ),
        )

    def set_account_access(self, name, access, flags):
        """Freigaben eines Kontos setzen → False, wenn es dieses Konto nicht gibt.

        `access` ist eine Liste oder None (bei Administratoren: alle); ein Benutzer bekommt bei None
        „nichts“. `flags` fehlt ein Schalter, gilt der Standard.
        """
        value = dump_access(check_access_shape(access))
        return (
            self._write(
                SQL_SET_ACCESS, (value, value, dump_flags(clean_flags(flags)), name)
            ).rowcount
            == 1
        )

    def create_first_admin(self, account, setting, session):
        """Erstes Konto, Notfall-Token und Sitzung zusammen speichern: ganz oder gar nicht.

        → False, wenn es schon ein Konto gibt (auch aus einem anderen Prozess); dann bleibt alles
        unverändert.
        """
        with self._lock, self._db:
            first = self._db.execute(
                "INSERT INTO account(name, role, pw, created, flags) SELECT ?, ?, ?, ?, ? "
                "WHERE NOT EXISTS (SELECT 1 FROM account)",
                (*account, dump_flags(clean_flags(None))),
            )
            if first.rowcount != 1:
                return False
            self._db.execute(UPSERT_SETTING, setting)
            self._db.execute(INSERT_SESSION, session)
        return True

    def set_account_role(self, name, role):
        """→ False, wenn nichts geändert wurde: kein solches Konto oder letzter Administrator."""
        return self._write(SQL_SET_ROLE, (role, role, name, role, name)).rowcount == 1

    def set_password(self, name, pw, role=None, keep="", expected=None):
        """Passwort (und ggf. Rolle) setzen und die Sitzungen außer `keep` beenden, in einem Schritt.

        Mit `expected` nur, solange das Konto noch dieses gespeicherte Passwort hat (auch gegen
        einen anderen Prozess, etwa den Reset auf dem Server). → False, wenn nichts geändert wurde
        (auch wenn es das Konto nicht mehr gibt).
        """
        sql = "UPDATE account SET pw = ?, role = COALESCE(?, role) WHERE name = ?"
        args = [pw, role, name]
        if expected is not None:
            sql += " AND pw = ?"
            args.append(expected)
        with self._lock, self._db:
            if self._db.execute(sql, args).rowcount == 0:
                return (
                    False  # kein solches Konto (oder anderes Passwort bei `expected`)
                )
            self._db.execute(
                "DELETE FROM session WHERE account = ? AND key != ?", (name, keep)
            )
        return True

    def delete_account(self, name):
        """Konto samt Sitzungen löschen → False wie bei `set_account_role`."""
        with self._lock, self._db:
            if self._db.execute(SQL_DELETE_ACCOUNT, (name, name)).rowcount != 1:
                return False
            self._db.execute("DELETE FROM session WHERE account = ?", (name,))
        return True

    def add_session(self, key, name, expires, pw=None):
        """Sitzung anlegen; mit `pw` nur, solange das Konto noch dieses Passwort hat → False sonst."""
        if pw is None:
            self._write(INSERT_SESSION, (key, name, expires))
            return True
        with self._lock, self._db:
            found = self._db.execute(
                "INSERT INTO session(key, account, expires) SELECT ?, ?, ? "
                "WHERE EXISTS (SELECT 1 FROM account WHERE name = ? AND pw = ?)",
                (key, name, expires, name, pw),
            )
        return found.rowcount == 1

    def session_account(self, key, now):
        """{name, role} einer gültigen Sitzung; die Rolle gilt immer so, wie sie jetzt ist."""
        row = self._one(
            "SELECT a.name, a.role FROM session s JOIN account a ON a.name = s.account "
            "WHERE s.key = ? AND s.expires > ?",
            (key, now),
        )
        return {"name": row[0], "role": row[1]} if row else None

    def delete_session(self, key):
        self._write("DELETE FROM session WHERE key = ?", (key,))

    def purge_sessions(self, now):
        self._write("DELETE FROM session WHERE expires <= ?", (now,))

    # ------------------------------------------------------------------ Einstellungen

    def setting(self, key, default=None):
        row = self._one("SELECT value FROM setting WHERE key = ?", (key,))
        return row[0] if row else default

    def set_setting(self, key, value):
        self._write(UPSERT_SETTING, (key, value))

    def replace_setting_if_password(self, key, value, previous, name, pw):
        """Einstellung nur ersetzen, solange sie noch `previous` ist (None: sie fehlt) und das
        Konto noch dieses Passwort hat → False sonst."""
        with self._lock, self._db:
            found = self._db.execute(
                "INSERT INTO setting(key, value) SELECT ?, ? "
                "WHERE (SELECT value FROM setting WHERE key = ?) IS ? "
                "AND EXISTS (SELECT 1 FROM account WHERE name = ? AND pw = ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value, key, previous, name, pw),
            )
        return found.rowcount == 1

    def prices(self, kind="import"):
        """Preisplan [(gültig_ab_ts, €/kWh)], aufsteigend; nie leer.

        kind 'import' = Bezugspreis, 'export' = Einspeisevergütung.
        """
        table = PRICE_TABLES[kind]
        return self._rows(
            f"SELECT valid_from, price FROM {table} ORDER BY valid_from"
        )  # NOSONAR S2077: Tabellenname aus fester Liste

    def set_price(self, valid_from, price, kind="import"):
        table = PRICE_TABLES[kind]
        self._write(
            f"INSERT INTO {table}(valid_from, price) VALUES (?, ?) "  # NOSONAR S2077: Tabellenname aus fester Liste
            "ON CONFLICT(valid_from) DO UPDATE SET price = excluded.price",
            (valid_from, price),
        )

    def delete_price(self, valid_from, kind="import"):
        table = PRICE_TABLES[kind]
        with self._lock, self._db:
            count = self._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[
                0
            ]  # NOSONAR S2077: Tabellenname aus fester Liste
            if count <= 1:
                raise ValueError("Der letzte Preis kann nicht gelöscht werden")
            # Tabellenname aus der festen Liste PRICE_TABLES, der Wert ist gebunden
            # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query
            self._db.execute(
                f"DELETE FROM {table} WHERE valid_from = ?", (valid_from,)
            )  # NOSONAR S2077: Tabellenname aus fester Liste

    def backup_to(self, path):
        """Konsistente Kopie der laufenden Datenbank (SQLite-Backup, auch mit WAL-Datei),
        ohne Sitzungen: beim Zurückspielen soll keine beendete Anmeldung wieder gelten.
        Unter `path` liegt sie erst, wenn sie fertig ist; scheitert sie, bleibt nichts liegen."""
        # eigener Name: zwei gleichzeitige Sicherungen stören sich nicht
        part = f"{path}.{secrets.token_hex(4)}.part"
        try:
            self._copy_without_sessions(part)
            os.replace(part, path)
        finally:
            _discard_database(part)

    def _copy_without_sessions(self, path):
        dest = sqlite3.connect(path)
        try:
            with self._lock:
                self._db.backup(dest)
            # die Kopie erbt WAL: sonst läge das Löschen in einer Nebendatei, die nicht
            # mitkopiert wird, wenn ihr Zurückschreiben beim Schließen still scheitert
            mode = dest.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
            if mode != "delete":
                raise RuntimeError(f"Sicherungskopie bleibt im Modus {mode}")
            with dest:
                dest.execute("DELETE FROM session")
        finally:
            dest.close()

    def json_setting(self, key, default):
        raw = self.setting(key)
        try:
            return json.loads(raw) if raw else default
        except ValueError:
            return default

    def set_json_setting(self, key, value):
        self.set_setting(key, json.dumps(value, ensure_ascii=False))

    def set_json_settings(self, values):
        """Mehrere Einstellungen in einer Transaktion: ganz oder gar nicht gespeichert."""
        rows = [
            (key, json.dumps(value, ensure_ascii=False))
            for key, value in values.items()
        ]
        with self._lock, self._db:
            self._db.executemany(UPSERT_SETTING, rows)

    def ui(self):
        return self.json_setting("ui", {})

    def set_ui(self, data):
        self.set_json_setting("ui", data)

    # ------------------------------------------------------------------ Gruppen

    def groups(self):
        groups = self._rows(
            "SELECT id, name, alarm_w FROM grp ORDER BY name COLLATE NOCASE"
        )
        members = {}
        for gid, key in self._rows(
            "SELECT grp_id, channel_key FROM grp_member ORDER BY channel_key"
        ):
            if not is_reserved_key(key):
                members.setdefault(gid, []).append(key)
        return [
            {"id": gid, "name": name, "members": members.get(gid, []), "alarm_w": a}
            for gid, name, a in groups
        ]

    def write_group(self, group_id, name, members, alarm_w=None):
        with self._lock, self._db:
            if group_id is None:
                group_id = self._db.execute(
                    "INSERT INTO grp(name, alarm_w) VALUES (?, ?)", (name, alarm_w)
                ).lastrowid
            else:
                self._db.execute(
                    "UPDATE grp SET name = ?, alarm_w = ? WHERE id = ?",
                    (name, alarm_w, group_id),
                )
                self._db.execute("DELETE FROM grp_member WHERE grp_id = ?", (group_id,))
            self._db.executemany(
                "INSERT INTO grp_member(grp_id, channel_key) VALUES (?, ?)",
                [(group_id, k) for k in members],
            )
        return group_id

    def delete_group(self, group_id):
        self._write("DELETE FROM grp WHERE id = ?", (group_id,))

    # ------------------------------------------------------------------ Alarme

    def open_alarm(self, kind, ref, name, threshold, ts, value):
        cur = self._write(
            "INSERT INTO alarm(kind, ref, name, threshold, start_ts, value, max_value, "
            "max_ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, ref, name, threshold, int(ts), value, value, int(ts)),
        )
        return cur.lastrowid

    def raise_alarm_max(self, alarm_id, value, ts):
        self._write(
            "UPDATE alarm SET max_value = ?, max_ts = ? WHERE id = ?",
            (value, int(ts), alarm_id),
        )

    def close_alarm(self, alarm_id, ts):
        self._write("UPDATE alarm SET end_ts = ? WHERE id = ?", (int(ts), alarm_id))

    def set_alarm_push(self, alarm_id, phase, ok):
        """Ergebnis des Push vermerken: phase "start" (Warnung) oder "end" (Entwarnung)."""
        column = PUSH_COLUMNS[phase]  # KeyError bei unbekannter Phase, nie aus Eingaben
        self._write(
            f"UPDATE alarm SET {column} = ? WHERE id = ?",  # NOSONAR S2077: feste Liste
            (1 if ok else 0, alarm_id),
        )

    def alarms(self, active_only=False, limit=200):
        """Alarme, neueste zuerst; active_only = nur laufende (ohne Ende)."""
        where = "WHERE end_ts IS NULL " if active_only else ""
        rows = self._rows(
            f"SELECT {ALARM_FIELDS} FROM alarm {where}"  # NOSONAR S2077: feste Teile
            "ORDER BY start_ts DESC, id DESC LIMIT ?",
            (limit,),
        )
        names = [f.strip() for f in ALARM_FIELDS.split(",")]
        return [dict(zip(names, r, strict=True)) for r in rows]

    def delete_closed_alarms(self):
        """Abgeschlossene Alarme löschen; laufende bleiben."""
        return self._write("DELETE FROM alarm WHERE end_ts IS NOT NULL").rowcount

    # ------------------------------------------------------------------ Zählerstände

    def last_energy(self):
        rows = self._rows(
            "SELECT s.channel_key, s.energy_wh FROM sample s "
            "JOIN (SELECT channel_key, MAX(ts) AS ts FROM sample GROUP BY channel_key) m "
            "ON s.channel_key = m.channel_key AND s.ts = m.ts"
        )
        return dict(rows)

    def write_samples(self, ts, entries, hourly=False):
        """entries: (key, energy_wh, power_w). hourly=True schreibt zusätzlich den Stundenwert."""
        with self._lock, self._db:
            self._db.executemany(
                "INSERT OR REPLACE INTO sample(channel_key, ts, energy_wh, power_w) "
                "VALUES (?, ?, ?, ?)",
                [(k, ts, e, p) for k, e, p in entries],
            )
            if hourly:
                self._db.executemany(
                    "INSERT OR REPLACE INTO sample_hour(channel_key, ts, energy_wh) "
                    "VALUES (?, ?, ?)",
                    [(k, ts, e) for k, e, _p in entries],
                )

    def write_soc_max(self, day, pct):
        """Höchster Ladestand (%) eines Tages 'JJJJ-MM-TT'; ein niedrigerer Wert ändert nichts."""
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO soc_day(day, max_pct) VALUES (?, ?) "
                "ON CONFLICT(day) DO UPDATE SET max_pct = MAX(max_pct, excluded.max_pct)",
                (day, pct),
            )

    def soc_days(self, first_day, last_day):
        """Höchststände (%) je Tag von first_day bis last_day (beide inklusive), älteste zuerst."""
        rows = self._rows(
            "SELECT max_pct FROM soc_day WHERE day BETWEEN ? AND ? ORDER BY day",
            (first_day, last_day),
        )
        return [r[0] for r in rows]

    def purge_minutes(self, before_ts):
        """Minutenwerte vor before_ts löschen; volle Stunden sind vorher gesichert."""
        with self._lock, self._db:
            self._db.execute(SQL_BACKFILL_HOURS)
            self._db.execute("DELETE FROM sample WHERE ts < ?", (before_ts,))

    def energy_at(self, key, ts, strict=False):
        """Zählerstand zum Zeitpunkt ts (Minuten- oder Stundenwert, der jüngere zählt).

        strict=False: vor der ersten Aufzeichnung gilt der erste bekannte Stand.
        """
        found = _latest(
            [
                self._one(SQL_LAST_MINUTE, (key, ts)),
                self._one(SQL_LAST_HOUR, (key, ts)),
            ]
        )
        if found is None and not strict:
            firsts = [
                r
                for r in (
                    self._one(SQL_FIRST_MINUTE, (key,)),
                    self._one(SQL_FIRST_HOUR, (key,)),
                )
                if r
            ]
            found = min(firsts, key=lambda r: r[0]) if firsts else None
        return found[1] if found else None

    def has_minutes(self, lo, hi):
        """Gibt es Minutenwerte in (lo, hi]? Sonst liegen dort nur Stundenwerte vor."""
        return (
            self._one("SELECT 1 FROM sample WHERE ts > ? AND ts <= ?", (lo, hi))
            is not None
        )

    def energy_points(self, key, lo, hi, hourly):
        """Zählerstände in (lo, hi] aus der Minuten- oder Stundentabelle, sortiert.

        Vor dem ersten Minutenwert im Bereich zählen die Stundenwerte (Minuten schon
        gelöscht oder Stunden aus einem Import).
        """
        if hourly:
            return self._rows(SQL_RANGE_HOUR, (key, lo, hi))
        rows = self._rows(SQL_RANGE_MINUTE, (key, lo, hi))
        until = rows[0][0] - 1 if rows else hi
        return self._rows(SQL_RANGE_HOUR, (key, lo, until)) + rows

    def insert_hours(self, key, rows):
        """Stundenwerte [(ts, energy_wh)] ergänzen; vorhandene bleiben unverändert."""
        with self._lock, self._db:
            self._db.executemany(
                "INSERT OR IGNORE INTO sample_hour(channel_key, ts, energy_wh) "
                "VALUES (?, ?, ?)",
                [(key, ts, e) for ts, e in rows],
            )

    def energy_series(self, key, boundaries, hourly):
        """Zählerstand an jeder Grenze; vor der ersten Aufzeichnung None.

        Beginnt die Aufzeichnung innerhalb eines Buckets, zählt ihr erster Stand als Anfang.
        """
        lo, hi = boundaries[0], boundaries[-1]
        start = self.energy_at(key, lo, strict=True)
        points = [(lo, start)] if start is not None else []
        points += self.energy_points(key, lo, hi, hourly)
        stamps = [p[0] for p in points]
        result = []
        for i, b in enumerate(boundaries):
            idx = bisect.bisect_right(stamps, b) - 1
            if idx >= 0:
                result.append(points[idx][1])
                continue
            upper = boundaries[i + 1] if i + 1 < len(boundaries) else b
            first = points[0] if points and points[0][0] < upper else None
            result.append(first[1] if first else None)
        return result

    def first_ts_of(self, key):
        """Zeitpunkt des ersten gespeicherten Zählerstands eines Kanals oder None."""
        rows = [self._one(SQL_FIRST_MINUTE, (key,)), self._one(SQL_FIRST_HOUR, (key,))]
        return min((r[0] for r in rows if r), default=None)

    def first_ts(self):
        rows = [
            self._one("SELECT MIN(ts) FROM sample"),
            self._one("SELECT MIN(ts) FROM sample_hour"),
        ]
        return min((r[0] for r in rows if r and r[0] is not None), default=None)
