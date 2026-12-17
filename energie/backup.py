# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
r"""Datensicherung der SQLite-Datenbank, damit die Historie wiederherstellbar bleibt.

Einmal täglich ab einer einstellbaren Uhrzeit (Standard 03:00) entsteht im Backup-Ordner
(einstellbar, auch ein Netzlaufwerk wie `\\nas\freigabe\energie`; ohne Angabe
`backup_dir` der config.json, Standard `backups` neben der Datenbank) eine Kopie
`energie-JJJJMMTT-HHMMSS.db`. Sie wird mit dem SQLite-Backup erzeugt (auch bei laufendem
Server konsistent), danach geprüft und erst dann unter ihrem Namen abgelegt. Die jüngsten
`keep` Kopien bleiben, ältere werden gelöscht. Schlägt das Backup fehl, kommt ein Push.

Zurückspielen: Server beenden, eine Kopie über die Datenbankdatei legen, die Dateien
`<db>-wal` und `<db>-shm` löschen, Server starten.
"""

import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time

from .notify import PRIORITY_HIGH, TAG_WARNING, TIME_PATTERN

LOG = logging.getLogger("energie")

SETTING_KEY = "backup"
STATE_KEY = "backup_state"
TICK_S = 60
KEEP_MAX = 365
DEFAULTS = {"enabled": True, "time": "03:00", "keep": 14, "dir": ""}
DIR_MAX = 400
NAME_PATTERN = re.compile(r"^energie-\d{8}-\d{6}\.db$")
# Sicherungen vor einem Update zählen getrennt: Sie dürfen keine tägliche verdrängen
UPDATE_NAME_PATTERN = re.compile(r"^energie-update-\d{8}-\d{6}\.db$")
UPDATE_KEEP = 3


def clean_settings(raw):
    """Prüft die Eingaben aus der Oberfläche; ValueError bei Unsinn."""
    raw = raw if isinstance(raw, dict) else {}
    clock = str(raw.get("time", DEFAULTS["time"])).strip()
    if not TIME_PATTERN.match(clock):
        raise ValueError("Backup: Uhrzeit im Format HH:MM erwartet")
    try:
        keep = int(str(raw.get("keep", DEFAULTS["keep"])).strip())
    except ValueError as exc:
        raise ValueError("Backup: Anzahl muss eine ganze Zahl sein") from exc
    if not 1 <= keep <= KEEP_MAX:
        raise ValueError(f"Backup: Anzahl 1 bis {KEEP_MAX}")
    folder = str(raw.get("dir") or "").strip()
    if folder and (len(folder) > DIR_MAX or not os.path.isabs(folder)):
        raise ValueError(
            "Backup-Ordner: vollständiger Pfad, z. B. D:\\Sicherung oder \\\\nas\\freigabe\\energie"
        )
    return {
        "enabled": bool(raw.get("enabled", DEFAULTS["enabled"])),
        "time": clock,
        "keep": keep,
        "dir": folder,
    }


class BackupManager:
    def __init__(self, store, default_directory, notifier=None):
        self.store = store
        self.default_directory = default_directory
        self.notifier = notifier
        self._run_lock = threading.Lock()

    def settings(self):
        return clean_settings(DEFAULTS | self.store.json_setting(SETTING_KEY, {}))

    @property
    def directory(self):
        """Ziel der Sicherungen: eingestellter Ordner, sonst der Standard."""
        return self.settings()["dir"] or self.default_directory

    def save(self, raw):
        cfg = clean_settings(DEFAULTS | (raw if isinstance(raw, dict) else {}))
        self._probe(cfg["dir"] or self.default_directory)
        self.store.set_json_setting(SETTING_KEY, cfg)
        return cfg

    @staticmethod
    def _probe(folder):
        """Ordner anlegen und eine Testdatei schreiben, damit Fehler gleich beim Speichern auffallen."""
        try:
            os.makedirs(folder, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".probe-") as probe:
                probe.write(b"probe")
        except OSError as exc:
            raise ValueError(f"Backup-Ordner nicht beschreibbar: {exc}") from exc

    def files(self, pattern=NAME_PATTERN):
        """[{name, size, ts}] der vorhandenen Sicherungen, neueste zuerst."""
        if not os.path.isdir(self.directory):
            return []
        out = []
        for name in os.listdir(self.directory):
            if pattern.match(name):
                stat = os.stat(os.path.join(self.directory, name))
                out.append({"name": name, "size": stat.st_size, "ts": stat.st_mtime})
        return sorted(out, key=lambda f: f["name"], reverse=True)

    def status(self):
        return {
            **self.settings(),
            "directory": self.directory,
            "default_directory": self.default_directory,
            "last": self.store.json_setting(STATE_KEY, {}),
            "files": self.files(),
        }

    def run_before_update(self):
        """Sicherung vor einem Update: eigener Name, eigene Anzahl, ohne Einfluss auf die tägliche."""
        return self.run(record=False)

    def run(self, now=None, record=True):
        """Sicherung anlegen, prüfen, alte löschen. Wirft OSError/RuntimeError bei Fehlern."""
        now = time.time() if now is None else now
        with self._run_lock:
            try:
                if record:
                    info = self._create(now, "energie-")
                    self._rotate(NAME_PATTERN, self.settings()["keep"], info["name"])
                else:
                    info = self._create(now, "energie-update-")
                    self._rotate(UPDATE_NAME_PATTERN, UPDATE_KEEP, info["name"])
            except (OSError, sqlite3.Error, RuntimeError) as exc:
                if record:
                    error = str(exc) or type(exc).__name__
                    state = {"ts": now, "ok": False, "error": error}
                    self.store.set_json_setting(STATE_KEY, state)
                raise
            if record:
                self.store.set_json_setting(STATE_KEY, {"ts": now, "ok": True, **info})
            return info

    def _create(self, now, prefix):
        folder = self.directory
        os.makedirs(folder, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        name = f"{prefix}{stamp}.db"
        final = os.path.join(folder, name)
        part = final + ".part"
        # Erst lokal sichern und prüfen: SQLite direkt auf ein Netzlaufwerk zu schreiben ist unsicher
        with tempfile.TemporaryDirectory() as work:
            local = os.path.join(work, name)
            self.store.backup_to(local)
            self._verify(local)
            try:
                shutil.copyfile(local, part)
                if os.path.getsize(part) != os.path.getsize(local):
                    raise RuntimeError("Kopie ins Ziel unvollständig")
                os.replace(part, final)
            finally:
                if os.path.exists(part):
                    os.remove(part)
        LOG.info("Backup %s (%d Bytes)", name, os.path.getsize(final))
        return {"name": name, "size": os.path.getsize(final)}

    @staticmethod
    def _verify(path):
        db = sqlite3.connect(path)
        try:
            result = db.execute("PRAGMA quick_check").fetchone()
        finally:
            db.close()
        if not result or result[0] != "ok":
            raise RuntimeError("Backup-Prüfung fehlgeschlagen (quick_check)")

    def _rotate(self, pattern, keep, fresh):
        # die eben geschriebene bleibt auch, wenn die Uhr hinter den vorhandenen Namen zurückliegt
        folder = self.directory
        others = [f for f in self.files(pattern) if f["name"] != fresh]
        for old in others[max(keep - 1, 0) :]:
            os.remove(os.path.join(folder, old["name"]))

    def due(self, now):
        """Ist heute noch ein Backup fällig (aktiv, Uhrzeit erreicht, heute noch keins versucht)?"""
        cfg = self.settings()
        if not cfg["enabled"]:
            return False
        local = time.localtime(now)
        hour, minute = map(int, cfg["time"].split(":"))
        if (local.tm_hour, local.tm_min) < (hour, minute):
            return False
        last = self.store.json_setting(STATE_KEY, {}).get("ts")
        today = time.strftime("%Y-%m-%d", local)
        return last is None or time.strftime("%Y-%m-%d", time.localtime(last)) != today

    def tick(self, now):
        if not self.due(now):
            return
        try:
            self.run(now)
        except (OSError, sqlite3.Error, RuntimeError) as exc:
            LOG.exception("Backup fehlgeschlagen")
            if self.notifier is not None:
                self.notifier.notify(
                    "Backup fehlgeschlagen",
                    str(exc),
                    now=now,
                    priority=PRIORITY_HIGH,
                    tag=TAG_WARNING,
                )


class BackupScheduler(threading.Thread):
    def __init__(self, manager):
        super().__init__(name="backup", daemon=True)
        self.manager = manager

    def run(self):
        while True:
            try:
                self.manager.tick(time.time())
            except Exception:  # der Zeitplan darf den Server nicht stoppen
                LOG.exception("Backup-Zeitplan")
            time.sleep(TICK_S)
