# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Lokale Energie-Webseite für den Emporia Vue 3 – Startpunkt.

Liest die Leistung je Kanal (Testwerte, Home Assistant oder Push), integriert sie zu
kWh und speichert die Zählerstände in SQLite. Nur Python-Standardbibliothek.
Die Logik liegt im Paket 'energie'.
"""

import argparse
import getpass
import glob
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

import run as starter
from energie import i18n, layout
from energie.alarms import AlarmMonitor
from energie.auth import Auth, Busy, HashUnavailable, clean_name
from energie.backup import BackupManager, BackupScheduler
from energie.collector import Collector
from energie.config import DEFAULTS, check_channel_keys, load_config
from energie.connectors import ConnectorManager
from energie.ha_import import open_statistics, run_import
from energie.mdns import (
    DEFAULT_HOSTNAME,
    MdnsResponder,
    MdnsWatchdog,
    carried_restarts,
)
from energie.notify import Notifier
from energie.reports import ReportScheduler
from energie.server import App, make_handler
from energie.sources import make_reader
from energie.store import Store
from energie.updater import UpdateWatcher

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
LOG = logging.getLogger("energie")
CONFIG_ENV = "ENERGIE_CONFIG"
CONFIG_NAME = "config.json"
HOME_ENV = "ENERGIE_HOME"  # Datenordner, wenn Programm und Daten getrennt liegen
# Absprache mit dem Starter; run.py hat dieselben Werte und importiert nichts von hier
STARTER_ENV = "ENERGIE_STARTER"
RESTART_CODE = 75
MAX_CARRIED_RESTARTS = 4


def program_dir():
    """Installationsordner: unter dem Starter seiner, sonst der Ordner dieses Programms."""
    return os.environ.get(STARTER_ENV) or BASE_DIR


def data_dir():
    """Ordner, gegen den `config.json`, Datenbank und Sicherungen aufgelöst werden.

    Ohne `ENERGIE_HOME` der Installationsordner, auch wenn das Programm in `releases/<version>/`
    liegt. Ein gesetzter, aber fehlender Ordner bricht ab: Sonst liefe der Server still mit den
    Vorgaben oder einer leeren Datenbank.
    """
    home = os.environ.get(HOME_ENV)
    if not home:
        if layout.is_release_folder(BASE_DIR):
            return os.path.dirname(os.path.dirname(BASE_DIR))
        return program_dir()
    if not os.path.isdir(home):
        raise SystemExit(f"{HOME_ENV}={home} ist kein Ordner.")
    return os.path.abspath(home)


def config_file(folder):
    """`ENERGIE_CONFIG`, sonst `config.json` im Ordner; eine leere Variable zählt nicht."""
    return os.environ.get(CONFIG_ENV) or os.path.join(folder, CONFIG_NAME)


def has_content(path):
    """False auch für eine leere Datei: SQLite nähme sie als neue Datenbank."""
    return os.path.isfile(path) and os.path.getsize(path) > 0


def database_beside_program(config_path):
    """Datenbankpfad, den `config_path` mit dem Programmordner als Datenordner ergäbe."""
    try:
        return load_config(config_path, program_dir())["db_path"]
    except (OSError, ValueError, TypeError) as exc:
        raise SystemExit(
            f"Bisherige Konfiguration {config_path} nicht lesbar: {exc}"
        ) from exc


def previous_config_paths(config_path):
    """Konfigurationen, die ohne ENERGIE_HOME gegolten haben können."""
    # ohne ENERGIE_HOME benutzt, oder die Konfiguration ist schon umgezogen; auch die Datei
    # im Programmordner zählt: ENERGIE_CONFIG kann erst jetzt woandershin zeigen
    paths = (
        config_file(program_dir()),
        os.path.join(program_dir(), CONFIG_NAME),
        config_path,
    )
    return tuple(dict.fromkeys(paths))


def check_database(home, config_path, db_path):
    """Nie still leer anfangen, solange die bisherige Datenbank im Programmordner liegt."""
    if has_content(db_path):
        return
    candidates = map(database_beside_program, previous_config_paths(config_path))
    if previous := next(filter(has_content, candidates), None):
        raise SystemExit(
            f"Datenbank {db_path} fehlt, die bisherige liegt in {previous}. "
            "Den Server beenden und die Daten (auch -wal und -shm) nach "
            f"{home} verschieben oder {HOME_ENV} entfernen."
        )
    LOG.warning("Noch keine Datenbank unter %s", db_path)


def check_config(home, config_path):
    """Nie still mit den Vorgaben laufen, während die bisherige Konfiguration zurückblieb."""
    if os.path.isfile(config_path):
        return
    previous = os.path.join(program_dir(), CONFIG_NAME)
    if os.path.isfile(previous):
        raise SystemExit(
            f"Konfiguration {config_path} fehlt, die bisherige liegt in {previous}. "
            f"Die Datei nach {home} verschieben oder {HOME_ENV} entfernen."
        )
    LOG.warning("Keine Konfiguration %s, es gelten die Vorgaben", config_path)


def old_backup_dirs(config_path):
    """Sicherungsordner, die ohne ENERGIE_HOME in Gebrauch gewesen sein können."""
    folders = {os.path.join(program_dir(), DEFAULTS["backup_dir"])}
    for path in previous_config_paths(config_path):
        try:
            folders.add(load_config(path, program_dir())["backup_dir"])
        except (OSError, ValueError, TypeError) as exc:
            # nur für den Hinweis gebraucht: kein Grund, den Start abzubrechen
            LOG.warning(
                "Bisherige Konfiguration %s nicht lesbar: %s "
                "(ein dort eingestellter Sicherungsordner wird nicht geprüft)",
                path,
                exc,
            )
    return folders


def warn_old_backups(config_path, backup_dir):
    """Sicherungen am bisherigen Ort zeigt die Oberfläche nicht mehr."""
    used = os.path.normcase(backup_dir)
    for old in sorted(old_backup_dirs(config_path)):
        snapshots = os.path.join(glob.escape(old), "energie-*.db")
        if os.path.normcase(old) != used and glob.glob(snapshots):
            LOG.warning(
                "Am bisherigen Ort liegen noch Sicherungen: %s (laut Konfiguration gilt %s; "
                "ein in der Oberfläche eingestellter Ordner geht vor)",
                old,
                backup_dir,
            )


def check_data_dir(home, config_path, cfg):
    """Mit eigenem Datenordner nie still ohne die bisherigen Daten starten."""
    if home == program_dir():
        return
    LOG.info("Datenordner: %s", home)
    # z. B. die alte Zeile in energie.service nach dem Umzug: sonst gälten still die Vorgaben
    if os.environ.get(CONFIG_ENV) and not os.path.isfile(config_path):
        raise SystemExit(
            f"{CONFIG_ENV} zeigt auf {config_path}, die Datei fehlt. Den Pfad anpassen oder "
            f"{CONFIG_ENV} entfernen (dann gilt {CONFIG_NAME} in {home})."
        )
    check_database(home, config_path, cfg["db_path"])
    check_config(home, config_path)
    warn_old_backups(config_path, cfg["backup_dir"])


def import_ha(store, cfg, args):
    """Stundenwerte aus der HA-Statistik nachtragen und Ergebnis ausgeben."""
    # Datum in Ortszeit, wie die Zeiträume der Oberfläche
    since = (
        int(time.mktime(time.strptime(args.since, "%Y-%m-%d"))) if args.since else None
    )
    summary = run_import(store, cfg, open_statistics(cfg, args.ha_db), since)
    if not summary:
        LOG.info("Nichts zu importieren")
        return
    for key, (hours, first, kwh) in sorted(summary.items()):
        LOG.info(
            "%-14s %6d Stunden ab %s, %10.2f kWh",
            key,
            hours,
            time.strftime("%d.%m.%Y %H:%M", time.localtime(first)),
            kwh,
        )


def write_pidfile():
    """Prozess-Nr. für Start-/Stopp-Skripte (nur wenn ENERGIE_PIDFILE gesetzt ist)."""
    path = os.environ.get("ENERGIE_PIDFILE")
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))


def respawn():
    """Das Programm mit denselben Argumenten neu starten (beendet diesen Prozess)."""
    if os.environ.get(STARTER_ENV):
        # der Starter (run.py) wartet auf diesen Prozess; der mDNS-Zähler geht im Code mit,
        # die Umgebung dieses Prozesses erreicht die nächste Fassung nicht
        code = RESTART_CODE + min(carried_restarts(), MAX_CARRIED_RESTARTS)
        logging.shutdown()
        os._exit(code)
    args = [sys.executable, os.path.abspath(__file__), *sys.argv[1:]]
    if os.name == "nt":  # execv würde dort nur einen neuen Prozess starten
        subprocess.Popen(args)  # NOSONAR S4721: feste Argumente, kein Nutzereingang
        os._exit(0)
    os.execv(sys.executable, args)  # NOSONAR S4721: feste Argumente, kein Nutzereingang


def make_updater(store, restart, port, backup):
    """Auto-Update mit dem, was der Starter über Installation und laufende Fassung sagt."""
    return UpdateWatcher(
        store,
        restart,
        lambda: server_answers(port),
        root=os.environ.get(STARTER_ENV),
        running=os.environ.get(starter.VERSION_ENV),
        backup=backup.run_before_update,
    )


def use_release_layout(command):
    """Eine Installation im alten Aufbau nach `releases/` übernehmen und an den Starter abgeben.

    Gibt dessen Exit-Code zurück; None, wenn dieser Prozess selbst weitermacht.
    """
    if layout.is_release_folder(BASE_DIR) or layout.is_checkout(BASE_DIR):
        return None
    created = not command and layout.adopt(BASE_DIR)  # ein Befehl stellt nichts um
    if os.environ.get(STARTER_ENV):
        # der Starter hat dieses app.py als Notbehelf gestartet: neu wählen lassen
        if created:
            respawn()
        return None
    if starter.active_release(BASE_DIR, starter.read_state(BASE_DIR)) is None:
        return None
    return starter.main(sys.argv[1:], BASE_DIR)


def restart_process(server, mdns):
    """Port freigeben und das Programm mit denselben Argumenten neu starten."""
    LOG.info("Neustart")
    server.server_close()
    mdns.stop()
    respawn()


def server_answers(port):
    """True, wenn der eigene Server auf Port `port` antwortet (Bestätigung nach Update)."""
    url = f"http://127.0.0.1:{port}/api/health"  # NOSONAR S5332: nur Loopback
    # ohne Proxy: ein Proxy der Umgebung erreicht den Loopback nicht, der Server gälte als tot
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=5) as resp:
            return resp.status == 200
    except OSError:
        return False


ENERGY_TABLES = frozenset(
    {"setting", "channel", "sample_hour"}
)  # in jeder Fassung vorhanden


def is_energy_database(db_path):
    """True, wenn die Datei eine SQLite-Datenbank des Energy Monitors ist; sqlite3.Error, wenn
    sie sich nicht lesen lässt (gesperrt, defekt, keine SQLite-Datei)."""
    db = sqlite3.connect(db_path)
    try:
        db.execute("PRAGMA query_only = ON")  # nur lesen, nichts anlegen
        rows = db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        tables = {name for (name,) in rows}
    finally:
        db.close()
    return ENERGY_TABLES <= tables


def require_database(config_path, db_path):
    """Beim Passwort-Reset nie still eine neue, leere Datenbank anlegen (falsche Konfiguration)."""
    explicit = os.environ.get(CONFIG_ENV)
    if explicit and not os.path.isfile(config_path):
        raise SystemExit(f"Konfiguration {config_path} nicht gefunden.")
    if not os.path.isfile(db_path):
        raise SystemExit(
            f"Datenbank {db_path} nicht gefunden. Läuft der Server mit {CONFIG_ENV} "
            f"oder {HOME_ENV}, die Variablen hier genauso setzen."
        )
    try:
        found = is_energy_database(db_path)
    except sqlite3.Error as exc:
        raise SystemExit(f"{db_path} lässt sich nicht lesen: {exc}") from exc
    if not found:
        raise SystemExit(
            f"{db_path} ist keine Energy-Monitor-Datenbank (Tabellen fehlen)."
        )
    print(f"Datenbank: {db_path}")


def not_reset(exc):
    """Abbruch des Resets, wenn die Datenbank nicht mitspielt (der Server läuft meist noch)."""
    return SystemExit(
        f"Das Passwort wurde nicht geändert ({exc}). Erneut versuchen, "
        "notfalls den Server vorher anhalten."
    )


def announce_setup(auth):
    """Ohne Konto steht der Einrichtungscode im Protokoll: nur wer den Server lesen kann,
    richtet ihn ein, nicht der erste Besucher im Netz."""
    if code := auth.setup_code:
        LOG.warning(
            "Es gibt noch kein Konto. Einrichtungscode für die Ersteinrichtung "
            "im Browser: %s (gilt bis zum nächsten Start)",
            code,
        )


def reset_command(config_path, cfg, name):
    """`--reset-password`: vorhandene Datenbank prüfen, öffnen und das Passwort setzen."""
    require_database(config_path, cfg["db_path"])
    try:  # schon das Öffnen schreibt (Tabellen ergänzen) und kann an der Sperre scheitern
        # ohne Kanäle: auch ein vom Start abgelehnter Schlüssel darf den Reset nicht
        # verhindern und gehört nicht in die Datenbank
        store = Store(cfg["db_path"], [], cfg["default_price"])
    except sqlite3.Error as exc:
        raise not_reset(exc) from exc
    reset_password(store, name)


def reset_password(store, name, ask=getpass.getpass):
    """Notfall auf dem Server: Passwort neu setzen, das Konto ist danach Administrator."""
    try:
        clean_name(name)  # vor den Eingaben, nicht erst nach zwei Passwörtern
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    try:
        password = ask("Neues Passwort: ")
        repeated = ask("Passwort wiederholen: ")
    except (EOFError, KeyboardInterrupt) as exc:
        raise SystemExit("Abgebrochen, das Passwort wurde nicht geändert.") from exc
    if password != repeated:
        raise SystemExit("Die Eingaben stimmen nicht überein")
    try:
        auth = Auth(store)  # rechnet schon einen Hash: kann wie das Setzen scheitern
        # vor der Änderung gelesen: ein Fehler danach dürfte nicht "nicht geändert" melden
        has_token = auth.has_emergency_token()
        saved = auth.make_admin(name, password)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    except HashUnavailable as exc:
        cause = exc.__cause__  # ein MemoryError bringt keinen Text mit
        reason = str(cause or "ohne Angabe") or type(cause).__name__
        raise SystemExit(
            f"Das Passwort wurde nicht geändert ({exc}: {reason}). "
            "Arbeitsspeicher und OpenSSL dieses Servers prüfen."
        ) from exc
    except (sqlite3.Error, Busy) as exc:
        raise not_reset(exc) from exc
    print(f"Passwort gesetzt, {saved} ist Administrator.")
    if not has_token:
        print(
            "Es gibt noch keinen Notfall-Token: unter Einstellungen → Konto erzeugen."
        )


def main():
    parser = argparse.ArgumentParser(description="Energy Monitor")
    parser.add_argument(
        "--import-ha",
        action="store_true",
        help="Stundenwerte aus der Home-Assistant-Statistik nachtragen und beenden",
    )
    parser.add_argument("--since", help="Import ab Datum JJJJ-MM-TT (Standard: alles)")
    parser.add_argument(
        "--ha-db",
        help="Recorder-Datenbank home-assistant_v2.db direkt lesen (statt API mit Token)",
    )
    parser.add_argument(
        "--reset-password",
        metavar="NAME",
        help="Passwort eines Kontos neu setzen (Konto wird bei Bedarf als Admin angelegt)",
    )
    args = parser.parse_args()
    resetting = args.reset_password is not None  # auch ein leerer Name ist ein Befehl
    if args.import_ha and resetting:
        parser.error("--import-ha und --reset-password nicht zusammen angeben")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    command = args.import_ha or resetting  # kein Serverstart
    if (code := use_release_layout(command)) is not None:
        sys.exit(code)
    home = data_dir()
    config_path = config_file(home)
    cfg = load_config(config_path, home)
    check_data_dir(home, config_path, cfg)
    if resetting:
        reset_command(config_path, cfg, args.reset_password)
        return
    check_channel_keys(cfg["channels"])  # vor dem ersten Schreiben in die Datenbank
    store = Store(cfg["db_path"], cfg["channels"], cfg["default_price"])
    if args.import_ha:
        import_ha(store, cfg, args)
        return
    # vor dem Start der Messung: ein früher Alarm soll schon in der gespeicherten Sprache melden
    i18n.set_language(store.json_setting(i18n.SETTING_KEY, None))
    connectors = ConnectorManager(store)
    collector = Collector(
        store,
        make_reader(cfg),
        cfg["channels"],
        cfg["poll_seconds"],
        cfg["retention_days"],
        connectors,
    )
    notifier = Notifier(store)
    alarms = AlarmMonitor(store)
    alarms.on_open = notifier.alarm
    alarms.on_close = notifier.cleared
    collector.on_live = alarms.check
    connectors.start()
    collector.start()
    backup = BackupManager(store, cfg["backup_dir"], notifier)
    mdns = MdnsResponder(
        store.json_setting("system", {}).get("hostname", DEFAULT_HOSTNAME)
    )
    app = App(store, collector, cfg, alarms, notifier, backup, mdns)
    ReportScheduler(app, notifier, store).start()
    BackupScheduler(backup).start()
    mdns.start()
    server = ThreadingHTTPServer(
        ("0.0.0.0", cfg["port"]), make_handler(app, STATIC_DIR)
    )  # NOSONAR S5332: nur lokales Netz, kein TLS vorgesehen
    # erst nach dem Binden: ein zweiter Prozess, der am belegten Port scheitert, nennt sonst
    # einen Code, den der laufende Server nicht kennt
    announce_setup(app.auth)
    restarting = threading.Event()

    def request_restart():
        restarting.set()
        threading.Timer(0.5, server.shutdown).start()  # erst die Antwort ausliefern

    app.restart = request_restart
    app.mdns_watchdog = MdnsWatchdog(mdns, request_restart)
    app.mdns_watchdog.start()
    app.updater = make_updater(store, request_restart, cfg["port"], backup)
    app.updater.start()
    write_pidfile()
    LOG.info("Energy Monitor auf Port %s, Quelle: %s", cfg["port"], cfg["source"])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOG.info("Beendet")
    if restarting.is_set():
        restart_process(server, mdns)


if __name__ == "__main__":
    main()
