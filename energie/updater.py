# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Selbst-Update aus GitHub-Releases (auch aus einem privaten Repo).

Ablauf: Im eingestellten Abstand (Standard stündlich) fragt der Server die Release-Liste des
Repos ab (ETag, kostet kein Abruf-Limit). Gibt es ein neueres Release (Tag wie `v0.9.1`, mit Schalter auch `v1.0.0-rc1`),
lädt er das Archiv, prüft es in einem Zwischenordner (Dateien, Version, Syntax, Import), legt es
als `releases/<version>/` ab, schaltet in `state.json` darauf um und startet neu. Die laufende
Fassung und die Daten bleiben unberührt.

Rückfall: Antwortet die neue Fassung nach dem Start nicht, schaltet sie selbst auf die vorherige
zurück. Startet sie gar nicht, tut das der Starter (`run.py`). Das fehlgeschlagene Release wird
danach nicht noch einmal versucht. Ohne Starter (etwa in einem Git-Checkout) gibt es kein Update.
"""

import compileall
import contextlib
import functools
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import run as starter

from .about import VERSION
from .layout import (
    PACKAGE_DIR,
    STARTER_FILE,
    STATE_DIR,
    flush_to_disk,
    refresh_starter,
    release_folder,
)

LOG = logging.getLogger("energie")

API = "https://api.github.com"
SETTING_KEY = "update"
INTERVAL_KEY = "interval_s"
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
VERSION_LINE = re.compile(r'^VERSION\s*=\s*"([^"]+)"', re.MULTILINE)
CHECK_INTERVAL_S = 60  # Takt des Wächters (Bestätigung einer neuen Version)
DEFAULT_CHECK_S = 3600
RETRY_S = 300  # früher erneut, solange noch keine Warnung steht
CLOCK_SLACK_S = 1  # sonst verpasst „jede Minute“ gelegentlich einen Takt
CHECK_CHOICES_S = (
    86400,
    43200,
    3600,
    1800,
    900,
    600,
    300,
    60,
)  # Abstand der Release-Abfrage
ROLLBACK_RETRY_S = 600  # Wartezeit nach einem gescheiterten Rückfall
# Scheitert das Umschalten nach der Datensicherung, legt der nächste Versuch nicht wieder eine an:
# Die Sicherungen rotieren, Wiederholungen verdrängten sonst die guten.
BACKUP_REUSE_S = 86400
HEALTH_FAILURES = 3
ERROR_WARN_AFTER = 3
LIST_TIMEOUT_S = 20
DOWNLOAD_TIMEOUT_S = 120
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
SMOKE_TIMEOUT_S = 60
USER_AGENT = "energie-monitor-updater"
HTTP_STATUS_HINTS = {
    401: "Zugriffstoken ungültig oder abgelaufen",
    403: "Zugriff verweigert oder Abruf-Limit erreicht",
    404: "Repo nicht gefunden (oder das Token hat keinen Zugriff darauf)",
}
UNAVAILABLE = (
    "Auto-Update braucht Versionsordner und den Starter run.py "
    "(ein Git-Checkout wird mit git pull aktualisiert)"
)


class UpdateError(Exception):
    """Update nicht möglich (Netz, Zugang); beim nächsten Durchlauf erneut versuchen."""


class InstallError(UpdateError):
    """Das Release selbst ist unbrauchbar; es wird nicht noch einmal versucht."""


class InternalUpdateError(UpdateError):
    """Unerwarteter Fehler im Updater selbst; kein Fehler des Aufrufers (Traceback im Log)."""


# ---------------------------------------------------------------- Versionen

version_key = starter.version_key  # dieselbe Regel wie für die Namen der Versionsordner


def pick_release(releases, current, allow_rc, skip=None):
    """Neuestes passendes Release, das neuer als `current` ist; sonst None.

    `skip`: ein gesperrter Tag oder eine Menge davon, mit oder ohne führendes `v`.
    """
    skipped = {skip} if isinstance(skip, str) else set(skip or ())
    skipped = {tag.lstrip("v") for tag in skipped}
    best, best_key = None, version_key(current)
    if best_key is None:
        return None
    for release in releases or []:
        tag = release.get("tag_name")
        key = version_key(tag)
        if key is None or release.get("draft") or tag.lstrip("v") in skipped:
            continue
        if (release.get("prerelease") or key[3] == 0) and not allow_rc:
            continue
        if key > best_key:
            best, best_key = release, key
    return best


def check_seconds(cfg):
    """Abstand der Release-Abfrage aus den Einstellungen (Standard stündlich)."""
    value = cfg.get(INTERVAL_KEY)
    return value if value in CHECK_CHOICES_S else DEFAULT_CHECK_S


def clean_repo(value):
    repo = str(value or "").strip()
    if repo and not REPO_PATTERN.match(repo):
        raise ValueError(
            "Repo im Format besitzer/name angeben, z. B. kayl-codes/Energy-Monitor"
        )
    return repo


# ---------------------------------------------------------------- GitHub


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """Das Token geht nur an den Host, an den es gerichtet war, nicht an Weiterleitungsziele."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and (
            urllib.parse.urlparse(newurl).netloc
            != urllib.parse.urlparse(req.full_url).netloc
        ):
            new.headers.pop("Authorization", None)
        return new


_OPENER = urllib.request.build_opener(_SameHostRedirect)


def _open(url, token, timeout, etag=None, accept="application/vnd.github+json"):
    request = urllib.request.Request(  # NOSONAR S5144: Host fest (api.github.com)
        url, headers={"Accept": accept, "User-Agent": USER_AGENT}
    )
    request.add_header("Authorization", f"Bearer {token}")
    if etag:
        request.add_header("If-None-Match", etag)
    return _OPENER.open(request, timeout=timeout)


def _http_error(exc):
    hint = HTTP_STATUS_HINTS.get(exc.code, f"HTTP {exc.code}")
    return UpdateError(f"GitHub: {hint}")


def fetch_releases(repo, token, etag=None):
    """(Releases, ETag); Releases ist None, wenn sich nichts geändert hat (304)."""
    url = f"{API}/repos/{repo}/releases?per_page=20"
    try:
        with _open(url, token, LIST_TIMEOUT_S, etag) as resp:
            return json.loads(resp.read().decode("utf-8")), resp.headers.get("ETag")
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return None, etag
        raise _http_error(exc) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise UpdateError(f"GitHub nicht erreichbar: {exc}") from exc


def download(repo, tag, token, target):
    """Quellarchiv des Tags nach `target` laden (höchstens 50 MB)."""
    url = f"{API}/repos/{repo}/tarball/{urllib.parse.quote(tag, safe='')}"
    size = 0
    try:
        with (
            _open(
                url, token, DOWNLOAD_TIMEOUT_S, accept="application/vnd.github+json"
            ) as resp,
            open(target, "wb") as out,
        ):
            while chunk := resp.read(65536):
                size += len(chunk)
                if size > MAX_DOWNLOAD_BYTES:
                    raise UpdateError("Archiv ist größer als 50 MB, abgebrochen")
                out.write(chunk)
    except urllib.error.HTTPError as exc:
        raise _http_error(exc) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise UpdateError(f"Download fehlgeschlagen: {exc}") from exc


# ---------------------------------------------------------------- Installation


def _unsafe(name):
    parts = name.replace("\\", "/").split("/")
    return name.startswith(("/", "\\")) or ".." in parts or ":" in parts[0]


def extract(archive, target):
    """Archiv nach `target` entpacken → Ordner mit dem Programm (ohne Wurzelordner)."""
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar.getmembers():
                if _unsafe(member.name) or member.issym() or member.islnk():
                    raise InstallError(f"Unzulässiger Eintrag im Archiv: {member.name}")
            if hasattr(tarfile, "data_filter"):
                tar.extractall(target, filter="data")
            else:
                tar.extractall(target)  # NOSONAR S5042: Pfade und Links oben geprüft
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise InstallError(f"Archiv unbrauchbar: {exc}") from exc
    roots = os.listdir(target)
    if len(roots) == 1 and os.path.isdir(os.path.join(target, roots[0])):
        return os.path.join(target, roots[0])
    return target


def _about_path(root):
    return os.path.join(root, PACKAGE_DIR, "about.py")


def _read_version(root):
    """Versionsnummer des Programms unter `root`; None, wenn die Zeile fehlt."""
    with open(_about_path(root), encoding="utf-8") as fh:
        match = VERSION_LINE.search(fh.read())
    return match.group(1) if match else None


def validate(tree, tag):
    """Prüft den entpackten Stand, bevor darauf umgeschaltet wird."""
    required = (starter.APP_NAME, STARTER_FILE)
    present = all(os.path.isfile(os.path.join(tree, name)) for name in required)
    if not (present and os.path.isfile(_about_path(tree))):
        raise InstallError(
            "Release enthält kein Programm (app.py/run.py/energie fehlt)"
        )
    found = _read_version(tree)
    wanted = tag.lstrip("v")
    if found != wanted:
        raise InstallError(
            f"Version im Programm ({found or '?'}) passt nicht zum Tag ({wanted}), "
            "sonst würde das Update endlos wiederholt"
        )
    if not compileall.compile_dir(tree, quiet=2, force=True, legacy=False):
        raise InstallError("Syntaxfehler im Release")
    _smoke_import(tree)
    for root, dirs, _files in os.walk(tree):
        for name in [d for d in dirs if d == "__pycache__"]:
            shutil.rmtree(os.path.join(root, name), ignore_errors=True)
            dirs.remove(name)


def _smoke_import(tree):
    try:
        done = subprocess.run(  # NOSONAR S4721: feste Argumente
            [sys.executable, "-c", "import app"],
            cwd=tree,
            capture_output=True,
            text=True,
            timeout=SMOKE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallError(f"Importtest nicht ausführbar: {exc}") from exc
    if done.returncode != 0:
        lines = (done.stderr or "").strip().splitlines()
        raise InstallError(f"Importtest fehlgeschlagen: {lines[-1] if lines else '?'}")


# ---------------------------------------------------------------- state.json


def load_state(root):
    """Inhalt von `state.json`; {} ohne Datei (auch nachdem der Starter eine beschädigte
    beiseitegelegt hat). UpdateError, wenn sie da ist, sich aber nicht lesen lässt."""
    state = starter.read_state(root)
    if not state and os.path.exists(os.path.join(root, starter.STATE_NAME)):
        raise UpdateError("state.json ist nicht lesbar")
    return state


def save_state(root, state):
    if not starter.write_state(root, state):
        raise UpdateError("state.json lässt sich nicht schreiben")


def mark_failed(root, name, reason, running):
    """Fassung `name` als gescheitert vermerken; UpdateError, wenn das nicht geht."""
    state = load_state(root)
    failed = {**starter.failed_releases(state), name: reason}
    current = state.get("current") or running
    save_state(root, {**state, "current": current, "failed": failed})


def newest_failure(state):
    """Jüngstes gescheitertes Release, das neuer als die laufende Version ist, für die Anzeige."""
    base = version_key(VERSION)
    newer = [
        (key, name, reason)
        for name, reason in starter.failed_releases(state).items()
        if (key := version_key(name)) and key > base
    ]
    if not newer:
        return None
    _key, name, reason = max(newer)
    return {"tag": f"v{name.lstrip('v')}", "reason": str(reason)}


def _previous_for(root, state, running, name):
    """Wohin ein Rückfall von `name` führt: auf die laufende Fassung, außer sie ist unbestätigt."""
    kept = state.get("previous")
    on_trial = state.get("current") == running and state.get("pending") is not None
    if on_trial and kept != name and starter.complete(root, kept):
        return kept  # die laufende hängt: zurück führt nur die letzte bewährte
    return running


def _withdraw(target, work):
    """Abgelegte, aber nie umgeschaltete Fassung zurücknehmen.

    Zuerst aus `releases/` heraus umbenennen: Ein halb gelöschter Ordner gälte dort als startbar.
    `work` wird vom Aufrufer gelöscht.
    """
    try:
        os.rename(target, os.path.join(work, "unswitched"))
    except OSError:
        LOG.exception(
            "%s ließ sich nach dem gescheiterten Umschalten nicht entfernen", target
        )


def _drop_hidden(tree):
    """Punkt-Einträge des Repos (`.github`, `.claude` …) gehören nicht in die Installation."""
    for name in os.listdir(tree):
        if not name.startswith("."):
            continue
        path = os.path.join(tree, name)
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                os.remove(path)


def _place(tree, target):
    """Geprüften Ordner als Fassung ablegen; ein Rest eines früheren Versuchs wird ersetzt."""
    old = f"{tree}-old"
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        flush_to_disk(tree)
        if os.path.lexists(target):
            os.rename(target, old)
        os.rename(tree, target)
    except OSError as exc:
        raise UpdateError(f"Neue Version ließ sich nicht ablegen: {exc}") from exc
    finally:
        shutil.rmtree(old, ignore_errors=True)


def install(archive, root, tag, running, cancelled=None, lock=None, before_switch=None):
    """Archiv prüfen, als `releases/<version>/` ablegen und in `state.json` darauf umschalten.

    `running` ist der Ordnername der laufenden Fassung, sie wird die vorherige. `before_switch()`
    läuft nach dem Prüfen (Datensicherung). `cancelled()` wird unmittelbar vor dem Umschalten
    gefragt: Bei True bleibt alles beim Alten und das Ergebnis ist False, sonst True. `lock` (ein
    Kontextmanager) gilt von dieser Abfrage bis nach dem Umschalten: Wer währenddessen etwas
    ändern will, kommt erst danach an die Reihe. `cancelled` läuft unter `lock` und darf ihn
    nicht erneut nehmen (die Sperre ist nicht wiederholbar).
    """
    name = tag.lstrip("v")
    if name == running:
        raise UpdateError("Die laufende Version wird nicht überschrieben")
    state_dir = os.path.join(root, STATE_DIR)
    os.makedirs(state_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="new-", dir=state_dir)
    try:
        tree = extract(archive, work)
        validate(tree, tag)
        _drop_hidden(tree)
        if before_switch:
            before_switch()
        with lock if lock is not None else contextlib.nullcontext():
            if cancelled and cancelled():
                return False
            state = load_state(root)
            previous = _previous_for(root, state, running, name)
            target = release_folder(root, name)
            _place(tree, target)
            failed = starter.failed_releases(state)
            failed.pop(name, None)
            switched = {"current": name, "previous": previous, "failed": failed}
            try:
                save_state(root, {**state, **switched, "pending": {"attempts": 0}})
            except UpdateError:
                # nie erprobt: Ohne state.json nähme der Starter sonst die höchste Fassung
                _withdraw(target, work)
                raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return True


# ---------------------------------------------------------------- Dauerprüfung


class UpdateWatcher:
    """Prüft im eingestellten Abstand auf ein neues Release; bestätigt/verwirft die neue Fassung."""

    def __init__(
        self,
        store,
        restart,
        health,
        root=None,
        running=None,
        backup=None,
        interval=CHECK_INTERVAL_S,
    ):
        """`root` ist der Installationsordner, `running` der Ordnername der laufenden Fassung
        (beides vom Starter); ohne sie gibt es weder Update noch Bestätigung."""
        self.store = store
        self.root = root if root and version_key(running) else None
        self.running = running
        self.backup = backup  # () -> Datensicherung vor dem Umschalten
        self.restart = restart
        self.health = health  # () -> True, wenn der Server auf sich selbst antwortet
        self.interval = interval
        self.state = {"latest": None, "checked": None, "error": None}
        self._etag = None
        self._releases = None
        self._last_run = float("-inf")  # monotone Zeit der letzten Release-Abfrage
        self._errors = 0
        self._unhealthy = 0
        self._rollback_error = None  # Text für die Warnung
        self._unsaved = False  # die Bestätigung ließ sich nicht speichern
        # `run.py` noch mit der eigenen Fassung abgleichen: einmal je Start, nach einem
        # Fehler in jedem Takt
        self._starter_due = self.root is not None
        self._starter_warned = False
        self._backed_up = (
            None  # (Tag, monotone Zeit) der letzten Sicherung vor einem Update
        )
        self._skipped = set()  # gescheiterte Releases, die sich nicht vermerken ließen
        # Monotone Zeit, vor der kein neuer Rückfall-Versuch folgt
        self._rollback_retry_at = float("-inf")
        self._settings_rev = 0
        self._save_lock = threading.Lock()
        self._lock = threading.Lock()
        self._stop = threading.Event()

    # Einstellungen (das Token verlässt den Server nie, nur ob eines gesetzt ist)

    def settings(self):
        return self.store.json_setting(SETTING_KEY, {})

    def public_settings(self):
        cfg = self.settings()
        return {
            "enabled": bool(cfg.get("enabled")),
            "repo": cfg.get("repo", ""),
            "rc": bool(cfg.get("rc")),
            "token_set": bool(cfg.get("token")),
            INTERVAL_KEY: check_seconds(cfg),
        }

    def save(self, data):
        with self._save_lock:  # Lesen, Zusammenführen und Schreiben nie überlappen
            cfg = self.settings()
            merged = self._merge(data, cfg)
            # Unverändert speichern lässt Prüfung, Takt und Fehlerstand in Ruhe; eine neue
            # Prüfung nach einem Fehler startet das Ändern der Einstellung oder „Jetzt prüfen“.
            if merged != cfg:
                self.store.set_json_setting(SETTING_KEY, merged)
                self._settings_rev += 1
                self._forget_last_check()
        return self.status()

    def _snapshot(self):
        """Revision und Einstellungen zusammen lesen, nie mitten in einem Speichern."""
        with self._save_lock:
            return self._settings_rev, self.settings()

    @staticmethod
    def _merge(data, cfg):
        """Neue Einstellungen aus Eingabe und gespeichertem Stand; ValueError bei Fehlern."""
        repo = clean_repo(data.get("repo", cfg.get("repo")))
        token = str(data.get("token") or "").strip() or cfg.get("token", "")
        if data.get("clear_token"):
            token = ""
        enabled = bool(data.get("enabled", cfg.get("enabled")))
        interval = data.get(INTERVAL_KEY, check_seconds(cfg))
        if interval not in CHECK_CHOICES_S:
            raise ValueError("Ungültiges Prüfintervall")
        if enabled and not (repo and token):
            raise ValueError(
                "Für das Auto-Update werden Repo und Zugriffstoken gebraucht"
            )
        return {
            "enabled": enabled,
            "repo": repo,
            "token": token,
            "rc": bool(data.get("rc", cfg.get("rc"))),
            INTERVAL_KEY: interval,
        }

    def _forget_last_check(self):
        """Nach neuen Einstellungen: Liste frisch holen, alten Stand vergessen, gleich prüfen."""
        self._etag = self._releases = None
        self._last_run = float("-inf")
        self._errors = 0
        self.state.update(latest=None, checked=None, error=None)

    def _state(self):
        return starter.read_state(self.root) if self.root else {}

    def _on_trial(self, state):
        """Läuft gerade eine noch unbestätigte Fassung?"""
        return state.get("current") == self.running and state.get("pending") is not None

    def status(self):
        state = self._state()
        return {
            **self.public_settings(),
            "version": VERSION,
            "pending": state.get("pending") is not None,
            "failed": newest_failure(state),
            **self.state,
        }

    def warning(self):
        """Text für die Warnung oben auf der Seite; None, wenn alles in Ordnung ist."""
        if not self.root and self.settings().get("enabled"):
            return f"Auto-Update funktioniert nicht: {UNAVAILABLE}"
        if self._rollback_error:
            return (
                f"Rückfall auf die alte Version nicht möglich: {self._rollback_error}"
            )
        if self._unsaved:
            return "Bestätigung des Updates nicht gespeichert, bitte Speicherplatz und Rechte für state.json prüfen"
        # vor dem gescheiterten Release: Das steht lange und verdeckte sonst den Ausfall
        if self._errors >= ERROR_WARN_AFTER and self.settings().get("enabled"):
            return f"Auto-Update funktioniert nicht: {self.state['error']}"
        if failed := newest_failure(self._state()):
            return (
                f"Update auf {failed['tag']} fehlgeschlagen, die vorherige Version ist "
                f"wiederhergestellt ({failed['reason']})."
            )
        return None

    # Ablauf

    def start(self):
        threading.Thread(target=self._loop, name="updater", daemon=True).start()

    def _loop(self):
        while not self._stop.wait(self.interval):
            try:
                self.tick()
            except Exception:
                LOG.exception("Update-Prüfung fehlgeschlagen")

    def tick(self):
        """Ein Durchlauf: erst eine frisch installierte Fassung bestätigen, sonst Release suchen."""
        state = self._state()
        if self._on_trial(state):
            return self._judge_trial()
        self._unsaved, self._rollback_error = False, None
        # nur als aktive Fassung: Nach einem Rückfall läuft diese bis zum Neustart noch
        if self._starter_due and state.get("current") == self.running:
            self._refresh_starter()
        revision, cfg = self._snapshot()
        if not cfg.get("enabled"):
            return None
        if time.monotonic() - self._last_run < self._wait_s(cfg) - CLOCK_SLACK_S:
            return None
        return self.run(snapshot=(revision, cfg))

    def _wait_s(self, cfg):
        """Abstand bis zur nächsten Abfrage; nach den ersten Fehlern kürzer."""
        interval = check_seconds(cfg)
        if 0 < self._errors < ERROR_WARN_AFTER:
            return min(interval, RETRY_S)
        return interval

    def _judge_trial(self):
        """Neue Fassung bestätigen oder zurücknehmen; nie gleichzeitig mit einem Update (`run`)."""
        if not self._lock.acquire(blocking=False):
            return "busy"  # eine Prüfung oder Installation läuft: der nächste Takt versucht es neu
        try:
            state = self._state()  # unter der Sperre neu gelesen
            if not self._on_trial(state):
                return None
            if self.health():
                self._unhealthy = 0
                return self._confirm(state)
            self._unhealthy += 1
            if self._unhealthy < HEALTH_FAILURES:
                return "waiting"
            return self._roll_back(state)
        finally:
            self._lock.release()

    def _confirm(self, state):
        confirmed = {key: value for key, value in state.items() if key != "pending"}
        self._rollback_error = None
        # ohne Vermerk bleibt die Fassung unbestätigt: der nächste Takt speichert erneut
        self._unsaved = not starter.write_state(self.root, confirmed)
        if self._unsaved:
            return "waiting"
        LOG.info("Version %s bestätigt", self.running)
        self._refresh_starter()
        return "confirmed"

    def _refresh_starter(self):
        try:
            refresh_starter(self.root, self.running)
        except OSError as exc:
            if not self._starter_warned:  # einmal melden, weiter versuchen
                LOG.warning("Der Starter run.py bleibt auf dem alten Stand: %s", exc)
            self._starter_due = self._starter_warned = True
        else:
            self._starter_due = self._starter_warned = False

    def _roll_back(self, state):
        if time.monotonic() < self._rollback_retry_at:
            return "rollback_failed"
        previous = state.get("previous")
        if previous == self.running or not starter.complete(self.root, previous):
            return self._rollback_failed("Keine vorherige Version vorhanden")
        failed = starter.failed_releases(state)
        failed[self.running] = "Neue Version antwortet nicht"
        reverted = {**state, "current": previous, "previous": None, "failed": failed}
        del reverted["pending"]
        if not starter.write_state(self.root, reverted):
            return self._rollback_failed("state.json lässt sich nicht schreiben")
        LOG.error("Version %s antwortet nicht, zurück auf %s", self.running, previous)
        self._rollback_error = None
        self.restart()
        return "rolled_back"

    def _rollback_failed(self, reason):
        LOG.error("Rückfall auf die alte Version nicht möglich: %s", reason)
        self._rollback_error = reason
        self._rollback_retry_at = time.monotonic() + ROLLBACK_RETRY_S
        return "rollback_failed"

    def run(self, force=False, snapshot=None):
        """Release suchen und, falls neuer, installieren (Neustart folgt) → Status.

        `snapshot` (Revision, Einstellungen) nutzt der automatische Lauf, damit er genau mit
        den Einstellungen arbeitet, für die `tick` ihn freigegeben hat.
        """
        revision, cfg = snapshot or self._snapshot()  # kann werfen: vor der Sperre
        if not self._lock.acquire(blocking=False):
            raise UpdateError("Eine Update-Prüfung läuft bereits")
        install_error = None
        try:
            self._run(force, revision, cfg)
        except InstallError as exc:
            self._note_error(str(exc))
            install_error = str(exc)
        except UpdateError as exc:
            self._note_error(str(exc))
            if not self._changed_since(revision):
                raise
            # Der Fehler gehört zu inzwischen ersetzten Einstellungen: nur ins Log
            LOG.warning(
                "Fehler einer Prüfung mit alten Einstellungen verworfen: %s", exc
            )
        except Exception as exc:
            LOG.exception("Update-Prüfung: interner Fehler")
            message = f"Interner Fehler ({type(exc).__name__}), siehe Log"
            self._note_error(message)
            raise InternalUpdateError(message) from exc
        else:
            self._errors = 0
            self.state["error"] = None
        finally:
            self.state["checked"] = int(time.time())
            self._last_run = time.monotonic()
            if revision != self._settings_rev:
                # währenddessen gespeichert: das Ergebnis gehört zu den alten Werten.
                # Erst zuweisen, dann prüfen: ein Speichern dazwischen wird so nie überschrieben.
                self._forget_last_check()
            self._lock.release()
        status = self.status()
        if install_error:  # auch zeigen, wenn währenddessen gespeichert wurde
            status["error"] = install_error
        return status

    def _note_error(self, text):
        self._errors += 1
        self.state["error"] = text

    def _changed_since(self, revision):
        """True, wenn seit der Momentaufnahme neue Einstellungen gespeichert wurden."""
        with self._save_lock:  # ein laufendes Speichern erst zu Ende kommen lassen
            return revision != self._settings_rev

    def _outdated(self, revision, tag, locked=False):
        """Wie `_changed_since`, mit Log-Eintrag zur ausgelassenen Installation.

        `locked`: Der Aufrufer hält `_save_lock` schon (die Sperre ist nicht wiederholbar).
        """
        changed = (
            revision != self._settings_rev if locked else self._changed_since(revision)
        )
        if not changed:
            return False
        LOG.info(
            "Update %s nicht installiert: Einstellungen wurden währenddessen geändert",
            tag,
        )
        return True

    def _run(self, force, revision, cfg):
        repo, token = cfg.get("repo"), cfg.get("token")
        if not repo or not token:
            raise UpdateError("Repo und Zugriffstoken eintragen")
        releases, self._etag = fetch_releases(
            repo, token, None if force else self._etag
        )
        if releases is not None:
            self._releases = releases
        skip = self._skipped | set(starter.failed_releases(self._state()))
        release = pick_release(self._releases, VERSION, cfg.get("rc"), skip=skip)
        self.state["latest"] = release["tag_name"] if release else None
        # Während der Abfrage gespeichert (z. B. Auto-Update ausgeschaltet): nicht mit
        # den alten Werten installieren, der nächste Durchlauf prüft neu.
        if release and not self._outdated(revision, release["tag_name"]):
            self._install(repo, token, release["tag_name"], revision)

    def _check_ready(self):
        """UpdateError, solange jetzt nicht umgeschaltet werden darf."""
        if not self.root:
            raise UpdateError(UNAVAILABLE)
        state = load_state(self.root)
        current = state.get("current")
        # nur eine startbare: Sonst läuft die vorherige, und ein Update ist der Weg zur Reparatur
        if current != self.running and starter.complete(self.root, current):
            raise UpdateError("Der Neustart auf die neue Version steht noch aus")
        # Hängt der Rückfall fest, bleibt ein anderes Release als Weg zur Reparatur
        if self._on_trial(state) and not self._rollback_error:
            raise UpdateError(
                "Die zuletzt eingespielte Version ist noch nicht bestätigt, vorher wird nicht erneut eingespielt"
            )

    def _save_database(self, tag):
        """Vor dem Wechsel eine Datensicherung, für den Weg zurück von Hand."""
        if self.backup is None:
            return
        done_tag, done_at = self._backed_up or (None, 0.0)
        age = time.monotonic() - done_at
        if done_tag == tag and age < BACKUP_REUSE_S:
            LOG.info(
                "Keine neue Datensicherung vor %s, die von vor %d min gilt",
                tag,
                age // 60,
            )
            return
        try:
            self.backup()
        except (OSError, RuntimeError, sqlite3.Error) as exc:
            raise UpdateError(
                "Datensicherung vor dem Update fehlgeschlagen: "
                f"{str(exc) or type(exc).__name__}"
            ) from exc
        self._backed_up = (tag, time.monotonic())

    def _install(self, repo, token, tag, revision):
        self._check_ready()
        LOG.info("Update %s -> %s", VERSION, tag)
        state_dir = os.path.join(self.root, STATE_DIR)
        os.makedirs(state_dir, exist_ok=True)
        archive = os.path.join(state_dir, "release.tar.gz")
        try:
            download(repo, tag, token, archive)
            if self._outdated(revision, tag):  # der Download dauert: nochmals prüfen
                return
            # Entpacken und Prüfen dauern auch: letzte Abfrage direkt vor dem Umschalten,
            # unter der Speichersperre. Ein Speichern kommt so vor der Abfrage (die Installation
            # unterbleibt) oder nach dem Umschalten an die Reihe, nie dazwischen.
            cancelled = functools.partial(self._outdated, revision, tag, locked=True)
            if not install(
                archive,
                self.root,
                tag,
                self.running,
                cancelled,
                self._save_lock,
                functools.partial(self._save_database, tag),
            ):
                return
        except InstallError as exc:
            LOG.exception("Update auf %s nicht installiert", tag)
            self._remember_failure(tag, str(exc))
            raise
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(archive)
        # gelungen: ein früherer, festhängender Rückfall ist damit erledigt
        self._rollback_error = None
        self._unhealthy = 0
        self.restart()

    def _remember_failure(self, tag, reason):
        name = tag.lstrip("v")
        try:
            mark_failed(self.root, name, reason, self.running)
        except UpdateError as exc:
            # nicht im nächsten Takt dasselbe Release laden: bis zum Neustart merken
            LOG.warning("Gescheitertes Release nicht vermerkt: %s", exc)
            self._skipped.add(name)
