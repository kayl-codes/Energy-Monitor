# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Selbst-Update aus GitHub-Releases (auch aus einem privaten Repo).

Ablauf: Im eingestellten Abstand (Standard stündlich) fragt der Server die Release-Liste des
Repos ab (ETag, kostet kein Abruf-Limit). Gibt es ein neueres Release (Tag wie `v0.9.1`, mit Schalter auch `v1.0.0-rc1`),
lädt er das Archiv, prüft es in einem Zwischenordner (Dateien, Version, Syntax, Import), tauscht
die Programmdateien aus, merkt sich die alte Fassung und startet neu. `data/` und `config.json`
bleiben unberührt.

Rückfall: Läuft die neue Version nicht an (mehr als zwei Starts ohne Bestätigung) oder
antwortet sie nach dem Start nicht, stellt der Server die gesicherte alte Fassung wieder her.
Das fehlgeschlagene Release wird danach nicht noch einmal versucht.
"""

import compileall
import contextlib
import errno
import fnmatch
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

from .about import VERSION

LOG = logging.getLogger("energie")

API = "https://api.github.com"
SETTING_KEY = "update"
INTERVAL_KEY = "interval_s"
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
TAG_PATTERN = re.compile(r"^v?(\d{1,5})\.(\d{1,5})\.(\d{1,5})(?:-rc\.?(\d{0,5}))?$")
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
STATE_DIR = ".update"
MARKER_FILE = "pending.json"
FAILED_FILE = "failed.json"
BACKUP_DIR = "backup"
SWAP_STATE = "state"
SWAP_RUNNING = "swapping"
SWAP_DONE = "done"
SWAP_RESTORING = "restoring"
SWAP_OLD_BACK = "old_back"  # Vermerk von `restore()`: Das Alte liegt wieder im Programm
SWAP_FILE = "swap.json"  # Plan und Stand des Dateitauschs, Grundlage für Rückweg und Selbstheilung
# Feld der Update-Marke: was über die eingespielte Fassung entschieden ist. Fehlt es, ist sie offen.
# Die Entscheidung wird zuerst geschrieben, danach aufgeräumt: So überlebt sie jeden Neustart.
MARKER_PHASE = "phase"
PHASE_PENDING = "pending"
PHASE_ROLLING_BACK = "rolling_back"
PHASE_CONFIRMED = "confirmed"
PHASE_ROLLED_BACK = "rolled_back"
# Feld der Fehlmarke: früher gescheiterte Releases als [Tag, Repo]. Sonst höbe ein zweites
# gescheitertes Release die Sperre des ersten auf, und beide kämen im Wechsel immer wieder.
EARLIER_KEY = "earlier"
EARLIER_REASON = "früher gescheitert"
DECIDED = (PHASE_CONFIRMED, PHASE_ROLLED_BACK)
LOG_MARKER_KEPT = "Update-Marke bleibt vorerst liegen: %s"
ROLLBACK_RETRY_S = 600  # Wartezeit nach einem gescheiterten Rückfall des Wächters
APP_FILE = "app.py"  # Startdatei: ohne sie ist das Programm nicht intakt
PACKAGE_DIR = "energie"  # Programmpaket, darin steht in `about.py` die Version

# Namen im Programmordner, die zum Programm gehören. Das Update tauscht diese und alles, was das
# neue Release mitbringt. Andere Einträge (ein Ordner, den jemand dort angelegt hat) bleiben
# unberührt: Ein Eintrag, der sich nicht verschieben lässt, soll das Update nicht gefährden.
PROGRAM_NAMES = frozenset(
    {
        APP_FILE,
        PACKAGE_DIR,
        "static",
        "tests",
        "docs",
        "README.md",
        "CHANGELOG.md",
        "LICENSE",
        "ruff.toml",
        "config.example.json",
        "energie.service",
        "run.py",  # Starter, siehe docs/VERSIONSORDNER.md
    }
)
# bleiben bei Update und Rückfall; state.json und releases/ gehören dem Starter (run.py)
KEEP = {
    "data",
    "config.json",
    "__pycache__",
    "venv",
    "releases",
    "state.json",
    "state.json.tmp",
    "state.json.corrupt",
}
# Datenbank und Sicherungen im Programmordner (Standard: `energie.db` neben `app.py`) gehören
# nie zum Programm, auch wenn sie nicht unter `data/` liegen. Die Muster gelten nur für Einträge
# direkt im Programmordner; eine Datenbank in einem Unterordner schützt der eingestellte Pfad.
KEEP_PATTERNS = (
    "*.db",
    "*.db-*",
    "*.db.*",
    "*.sqlite",
    "*.sqlite-*",
    "*.sqlite.*",
    "*.sqlite3",
    "*.sqlite3-*",
    "*.sqlite3.*",
    "backups",
)
MAX_START_ATTEMPTS = 2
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


class UpdateError(Exception):
    """Update nicht möglich (Netz, Zugang); beim nächsten Durchlauf erneut versuchen."""


class InstallError(UpdateError):
    """Das Release selbst ist unbrauchbar; es wird nicht noch einmal versucht."""


class RestoreError(InstallError):
    """Der Rückweg ist unvollständig: Reste der alten Fassung liegen noch im Backup-Ordner."""

    def __init__(self, message, problems=""):
        super().__init__(message)
        self.problems = problems


class InternalUpdateError(UpdateError):
    """Unerwarteter Fehler im Updater selbst; kein Fehler des Aufrufers (Traceback im Log)."""


# ---------------------------------------------------------------- Versionen


def version_key(tag):
    """Sortierschlüssel eines Tags (`v1.2.3`, `1.2.3-rc1`); None, wenn es keine Version ist."""
    match = TAG_PATTERN.match(str(tag or "").strip())
    if not match:
        return None
    major, minor, patch, candidate = match.groups()
    return (
        int(major),
        int(minor),
        int(patch),
        0 if candidate is not None else 1,  # Release Candidate liegt vor dem Release
        int(candidate or 0),
    )


def pick_release(releases, current, allow_rc, skip=None):
    """Neuestes passendes Release, das neuer als `current` ist; sonst None.

    `skip`: ein gesperrter Tag oder eine Menge davon.
    """
    skipped = {skip} if isinstance(skip, str) else set(skip or ())
    best, best_key = None, version_key(current)
    if best_key is None:
        return None
    for release in releases or []:
        tag = release.get("tag_name")
        key = version_key(tag)
        if key is None or release.get("draft") or tag in skipped:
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
    """Prüft den entpackten Stand, bevor er die laufende Fassung ersetzt."""
    app = os.path.join(tree, APP_FILE)
    if not (os.path.isfile(app) and os.path.isfile(_about_path(tree))):
        raise InstallError("Release enthält kein Programm (app.py/energie fehlt)")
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


def protected_names(app_dir, *paths):
    """Namen im Programmordner, die zu den Daten gehören (Datenbank mit -wal/-shm, Ordner).

    `paths` sind die tatsächlich eingestellten Pfade (Datenbank, Sicherungsordner, Konfiguration).
    Liegt einer außerhalb des Programmordners, braucht er keinen Schutz.
    """
    # Der Programmordner und jeder Pfad zählen unter ihrem Namen und unter ihrem aufgelösten
    # Ziel (Link, Junction). Ein Link im Programmordner, der nach außen zeigt, ist selbst der
    # Eintrag, den das Update nicht anfassen darf.
    roots = {os.path.abspath(app_dir), os.path.realpath(app_dir)}
    names = set()
    for path in paths:
        for candidate in {os.path.abspath(path), os.path.realpath(path)}:
            for root in roots:
                if first := _first_component(root, candidate):
                    names.update(
                        {first, f"{first}-wal", f"{first}-shm", f"{first}-journal"}
                    )
    return names


def _first_component(root, path):
    """Oberster Eintrag von `path` unterhalb von `root`; None, wenn er nicht darin liegt."""
    try:
        relative = os.path.relpath(path, root)
    except ValueError:  # Windows: anderes Laufwerk, also nicht im Programmordner
        return None
    first = relative.split(os.sep)[0]
    # Ein Ordner namens `..daten` ist kein Verweis nach oben, nur `..` selbst
    return None if first in (os.curdir, os.pardir) else first


def _kept(name, keep):
    # normcase: Windows unterscheidet bei Dateinamen nicht zwischen Groß- und Kleinschreibung
    name = os.path.normcase(name)
    return name in {os.path.normcase(n) for n in KEEP | set(keep)} or any(
        fnmatch.fnmatch(name, pattern) for pattern in KEEP_PATTERNS
    )


def _folded(names):
    """Namen, wie das Dateisystem sie vergleicht (Windows: Groß- und Kleinschreibung egal)."""
    return {os.path.normcase(n) for n in names}


def _managed(path, keep=()):
    return {n for n in os.listdir(path) if not n.startswith(".") and not _kept(n, keep)}


def _keep_names(keep):
    """Die geschützten Namen jetzt; ein Datenpfad im Ordner des Updaters wird abgelehnt.

    Der Ordner des Updaters wird beim Update geleert und enthält auch das Archiv, das gleich
    heruntergeladen wird. Ein `UpdateError`: Nach einer Korrektur der Einstellung klappt das Update.
    """
    state = os.path.normcase(STATE_DIR)
    try:
        names = keep() if callable(keep) else keep
        # Ein einzelner String ist ein Name, kein Feld aus Zeichen
        names = (names,) if isinstance(names, str) else tuple(names)
        # Hier, weil ein Eintrag ohne Pfadnamen (None, Zahl) dabei einen TypeError auslöst;
        # sqlite3.Error: Der Sicherungsordner steht in der Datenbank (gesperrt, beschädigt)
        in_state_dir = any(os.path.normcase(name) == state for name in names)
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        raise UpdateError(f"Geschützte Pfade nicht bestimmbar: {exc}") from exc
    if in_state_dir:
        raise UpdateError(
            f"Ein Datenpfad liegt im Ordner {STATE_DIR} des Updaters, der beim Update geleert wird"
        )
    return names


def _checked_keep(keep, tree):
    """Die geschützten Namen zur Update-Zeit; ein Datenpfad in einem Eintrag des Releases wird abgelehnt.

    Das Release würde ihn sonst nicht installieren (der Eintrag bliebe auf dem alten Stand).
    """
    names = _keep_names(keep)
    for name in names:
        # Versteckte Einträge tauscht das Update nie (siehe `_managed`), sie sind unbedenklich
        if name.startswith("."):
            continue
        if not _kept(name, ()) and os.path.lexists(os.path.join(tree, name)):
            raise UpdateError(
                f"Ein Datenpfad liegt in '{name}', das das Release mitbringt: "
                "Ordner für Datenbank oder Sicherungen außerhalb des Programms wählen"
            )
    return names


def _swap_path(state_dir):
    return os.path.join(state_dir, SWAP_FILE)


def _read_plan(state_dir):
    """Inhalt der Tauschmarke als Dict; leer, wenn sie fehlt oder kein JSON-Objekt ist."""
    data = read_json(_swap_path(state_dir))
    return data if isinstance(data, dict) else {}


_UNCHECKABLE_REPORTED = set()


def _present(path):
    """Wie `os.path.lexists`, aber False nur, wenn es den Eintrag sicher nicht gibt.

    Für Statusdateien: Verhindert ein Rechte- oder Plattenfehler schon die Abfrage, gelten sie als
    vorhanden und unlesbar, nicht als abwesend.
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        if path not in _UNCHECKABLE_REPORTED:  # einmal, die Abfrage läuft jeden Takt
            _UNCHECKABLE_REPORTED.add(path)
            LOG.warning("Statusdatei nicht prüfbar, bitte Rechte prüfen: %s", exc)
    return True


def _swap_state(state_dir):
    """Stand des letzten Tauschs: None ohne Tauschmarke, "" bei unlesbarer Marke."""
    # auch ein hängender Link ist eine (kaputte) Marke
    if not _present(_swap_path(state_dir)):
        return None
    state = _read_plan(state_dir).get(SWAP_STATE)
    return state if isinstance(state, str) else ""  # auch null, Zahl, Liste: ungültig


def _forget_swap(state_dir):
    try:
        os.remove(_swap_path(state_dir))
    except FileNotFoundError:
        pass
    except OSError as exc:
        LOG.warning("Tauschmarke ließ sich nicht löschen: %s", exc)


def _program_intact(app_dir):
    """Startdatei, Programmpaket und Oberfläche sind da (ohne eines davon startet nichts brauchbar)."""
    return os.path.isfile(os.path.join(app_dir, APP_FILE)) and all(
        os.path.isdir(os.path.join(app_dir, name)) for name in (PACKAGE_DIR, "static")
    )


def _plain_names(value):
    """Namen aus der Tauschmarke; nur einfache Dateinamen, nie ein Pfad."""
    if not isinstance(value, list):
        return []
    return [
        n
        for n in value
        if isinstance(n, str)
        and n not in ("", os.curdir, os.pardir)
        and not n.startswith(
            "."
        )  # `_managed` plant keine versteckten Namen, nie `.update`
        and os.path.basename(n) == n
        and "/" not in n
        and "\\" not in n
        and "\0" not in n
        and not os.path.splitdrive(n)[0]
    ]


def _remove(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


def _move(src, dst):
    """Eintrag umbenennen; nur über Laufwerksgrenzen kopieren (siehe unten).

    `shutil.move` fällt bei jedem Fehler von `os.rename` auf Kopieren und Löschen zurück. Ein
    Fehler mitten im Kopieren hinterlässt dann eine Teilkopie neben dem vollständigen Original,
    und der Rückweg würde das Original durch die Teilkopie ersetzen. Innerhalb des Programmordners
    (ein Dateisystem) genügt das Umbenennen: Es gelingt ganz oder ändert nichts.
    """
    try:
        os.rename(src, dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        _copy_across(src, dst)


def _hidden_sibling(path, kind):
    """Versteckter Name neben `path`: Einträge mit Punkt tauscht und sichert das Update nie."""
    head, tail = os.path.split(path)
    return os.path.join(head, f".{kind}-{time.time_ns()}-{tail}")


def _remove_quietly(path):
    """Hilfsdatei wegräumen; was bleibt, steht im Log (es trägt einen versteckten Namen)."""
    if not os.path.lexists(path):
        return
    try:
        _remove(path)
    except OSError as exc:
        LOG.warning("Hilfseintrag %s bleibt liegen: %s", path, exc)


def _discard(path):
    """Eintrag atomar aus dem Weg räumen: umbenennen, den Rest nur noch versuchen zu löschen."""
    gone = _hidden_sibling(path, "gone")
    os.rename(path, gone)
    _remove_quietly(gone)


def _copy_across(src, dst):
    """Über eine Laufwerksgrenze: erst ganz neben das Ziel kopieren, dann umbenennen.

    Scheitert das Kopieren, bleibt am Ziel nichts Halbes zurück und die Quelle unberührt.
    Danach wird die Quelle atomar weggeräumt; geht das nicht, wird das Ziel wieder frei
    gemacht, die Quelle bleibt ganz (nie eine halb gelöschte Quelle neben einem vollen Ziel).
    """
    part = _hidden_sibling(dst, "part")
    try:
        if os.path.isdir(src) and not os.path.islink(src):
            shutil.copytree(src, part, symlinks=True)
        else:
            shutil.copy2(src, part, follow_symlinks=False)
        os.rename(part, dst)
    except BaseException:
        _remove_quietly(part)
        raise
    try:
        _discard(src)
    except OSError:
        try:
            _discard(dst)
        except OSError:
            LOG.warning(
                "Ziel %s ließ sich nicht wegräumen, es liegt neben der Quelle", dst
            )
        raise


def _set_aside(backup):
    """Backup unter neuem Namen beiseitelegen, statt es zu löschen."""
    aside = f"{backup}-rest-{time.time_ns()}"
    os.replace(backup, aside)
    LOG.warning("Backup beiseitegelegt, es liegt jetzt in %s", aside)
    return aside


def _discard_backup(backup):
    """Das Backup einer bestätigten Fassung löschen; was sich nicht löschen lässt, beiseitelegen.

    Ein Ordner von root im alten Backup (Rest eines früheren Updates als root) lässt `rmtree`
    scheitern und das Backup halb gelöscht zurück. Bräche das Update dann ab, scheiterte jedes
    folgende am selben Ordner, bis jemand ihn von Hand entfernt. Der Rest wandert stattdessen
    unter neuem Namen neben das Backup (Umbenennen braucht nur Recht im Ordner `.update`); das
    Update läuft weiter, das neue Backup beginnt leer. Klappt auch das nicht, bricht der Aufrufer
    ab, bevor am Programm etwas verändert ist (das alte Backup ist dann womöglich teilweise
    gelöscht; der nächste Versuch behandelt es wieder als ersetzbar, solange die Marke nicht
    „pending“ ist). Die Reste räumt nichts selbst weg: Sie können Daten enthalten (`_settle_backup`).
    """
    try:
        shutil.rmtree(backup)
    except OSError as exc:
        LOG.warning(
            "Altes Backup ließ sich nicht löschen (%s), lege den Rest beiseite", exc
        )
        aside = _set_aside(backup)
        LOG.warning(
            "Der Rest des alten Backups darf von Hand gelöscht werden: %s", aside
        )


def _settle_backup(app_dir, state_dir, keep):
    """Ein vorhandenes Backup nie überschreiben: erst zurückspielen oder das Update verweigern.

    Ein Rest eines unterbrochenen oder gescheiterten Tauschs (Tauschmarke nicht „done“, auch eine
    unlesbare, oder das Programm fehlt) wird zurückgespielt, das ist die Selbstheilung. Schlägt
    das fehl, bricht das Update ab (`RestoreError`), das Backup bleibt. Auch ein fertiger Tausch
    ohne Update-Marke gilt als unterbrochen: Der Prozess endete zwischen Tausch und Marke, die
    neue Fassung wurde nie bestätigt (`_confirm` löscht die Tauschmarke vor der Update-Marke).

    True, wenn nur noch die Vorgängerfassung einer bestätigten Version im Backup liegt: Der
    Aufrufer löscht sie erst, wenn die Vorprüfung des neuen Tauschs bestanden ist.
    """
    backup = os.path.join(state_dir, BACKUP_DIR)
    if not (os.path.isdir(backup) and os.listdir(backup)):
        return False
    state = _swap_state(state_dir)
    phase = _marker_phase(state_dir)
    # eine bestätigte Marke, die noch liegt, belegt den fertigen Tausch wie eine offene
    finished = phase in (PHASE_PENDING, PHASE_CONFIRMED)
    interrupted = state is not None and (state != SWAP_DONE or not finished)
    if interrupted or not _program_intact(app_dir):
        LOG.warning("Rest eines gescheiterten Dateitauschs gefunden, spiele ihn zurück")
        restore(app_dir, state_dir, keep)
        if os.listdir(backup):  # Daten, die schon neu angelegt waren: nicht löschen
            _set_aside(backup)
        return False
    if phase == PHASE_PENDING:
        raise UpdateError(
            "Die zuletzt eingespielte Version ist noch nicht bestätigt, "
            "ihre Vorgängerfassung bleibt gesichert"
        )
    if any(_kept(name, keep) for name in os.listdir(backup)):
        _set_aside(backup)  # Datenbank im Backup (Rest von 0.9.1-rc1): nie löschen
        return False
    return True


def _blocked_dir(path):
    """Erstes Verzeichnis unter `path` (mit ihm selbst), in dem man nicht schreiben darf."""
    errors = []
    for root, _dirs, _files in os.walk(path, onerror=errors.append):
        if not os.access(root, os.R_OK | os.W_OK | os.X_OK):
            return root
    return errors[0].filename if errors else None


def _preflight(app_dir, names):
    """Prüft vor dem ersten Verschieben, ob sich alles verschieben lässt (Rechte).

    Verzeichnisse lassen sich nur verschieben, wenn man in ihnen schreiben darf; ein Ordner von
    root im Programmordner verhindert das. Dann bricht das Update ab, bevor etwas verändert wurde.
    Geprüft wird der ganze Baum, nicht nur der oberste Ordner: Über Laufwerksgrenzen kopiert
    `_move` und löscht die Quelle, das braucht Schreibrecht in jedem Unterordner. (Das Löschen des
    alten Backups braucht es nicht: `_discard_backup` legt einen Rest beiseite.)
    Unter Windows und als root meldet `os.access` fast immer „erlaubt“: Dort schützt nur der
    Rückweg (und dass fremde Einträge gar nicht erst angefasst werden).
    """
    blocked = []
    if not os.access(app_dir, os.W_OK | os.X_OK):
        blocked.append(os.path.basename(os.path.abspath(app_dir)) or app_dir)
    for name in names:
        path = os.path.join(app_dir, name)
        if os.path.islink(path) or not os.path.isdir(path):
            continue
        if bad := _blocked_dir(path):
            blocked.append(os.path.relpath(bad, app_dir))
    if blocked:
        names = ", ".join(blocked[:5])
        raise InstallError(
            f"Dateien lassen sich nicht verschieben (Rechte?), nichts wurde verändert: {names}"
        )


def _prepare_swap(app_dir, tree, state_dir, keep):
    """Backup klären, Plan machen, Rechte prüfen; verändert noch nichts am Programm."""
    backup = os.path.join(state_dir, BACKUP_DIR)
    try:
        replaceable = _settle_backup(app_dir, state_dir, keep)
        names_in = sorted(_managed(tree, keep))
        wanted = _folded(set(names_in) | PROGRAM_NAMES)
        names_out = sorted(
            n for n in _managed(app_dir, keep) if os.path.normcase(n) in wanted
        )
        _preflight(app_dir, names_out)
        if replaceable:
            # Erst jetzt, nach bestandener Vorprüfung: scheitert sie, bleibt das Backup stehen.
            _discard_backup(backup)
        os.makedirs(backup, exist_ok=True)
    except OSError as exc:
        raise InstallError(f"Dateien ließen sich nicht ersetzen: {exc}") from exc
    return backup, {"out": names_out, "in": names_in}


def swap(app_dir, tree, state_dir, keep=()):
    """Programmdateien durch die des neuen Stands ersetzen; die alten kommen in den Backup-Ordner.

    Getauscht werden die Namen des neuen Stands und die bekannten Programmnamen
    (`PROGRAM_NAMES`); fremde Einträge im Programmordner bleiben liegen. Erst wandert alles Alte
    in den Backup-Ordner, dann das Neue hinein. So lässt sich der Vorgang an jeder Stelle mit
    `restore()` rückgängig machen. Plan und Stand stehen in `swap.json`. Ein Backup eines
    früheren Tauschs wird nie überschrieben (`_settle_backup`). Daten (siehe `KEEP`,
    `KEEP_PATTERNS` und `keep`) bleiben liegen.
    """
    backup, plan = _prepare_swap(app_dir, tree, state_dir, keep)
    try:
        write_json(_swap_path(state_dir), {**plan, SWAP_STATE: SWAP_RUNNING})
        for name in plan["out"]:
            _move(os.path.join(app_dir, name), os.path.join(backup, name))
        for name in plan["in"]:
            _move(os.path.join(tree, name), os.path.join(app_dir, name))
        write_json(_swap_path(state_dir), {**plan, SWAP_STATE: SWAP_DONE})
    except Exception as exc:
        try:
            leftovers = restore(app_dir, state_dir, keep)
        except RestoreError as back:
            LOG.error("Dateitausch gescheitert (%s), Rückweg ebenfalls", exc)
            raise RestoreError(
                f"Dateien ließen sich nicht ersetzen, der Rückweg ist unvollständig: {back.problems}",
                back.problems,
            ) from back
        # die alte Fassung ist ganz, Reste der neuen sind trotzdem zu melden
        if leftovers:
            names = ", ".join(leftovers[:5])
            raise InstallError(
                f"Dateien ließen sich nicht ersetzen: {exc}; Reste der neuen Fassung bleiben liegen: {names}"
            ) from exc
        raise InstallError(f"Dateien ließen sich nicht ersetzen: {exc}") from exc


def _nothing_to_restore(app_dir, backup, plan, keep):
    """True, wenn `restore()` aus dem Backup nichts mehr zurückholen würde.

    Das Backup fehlt oder enthält nur Hilfsnamen und Daten, die im Programmordner schon liegen,
    und kein geplanter alter Eintrag fehlt (sonst muss `restore()` das als Fehler melden).
    `restore()` lässt den leeren Ordner stehen; ohne diese Prüfung liefe der Rückweg bei einer
    Tauschmarke, die sich nicht löschen ließ, bei jedem Takt mit Neustart von vorn. Reste der
    neuen Fassung entfernt dann nur noch `_stale_restore`, und nur mit `SWAP_OLD_BACK`.
    """
    try:
        names = os.listdir(backup)
    except (FileNotFoundError, NotADirectoryError):
        names = []
    except OSError as exc:
        LOG.warning("Backup nicht lesbar: %s", exc)
        return False  # `restore()` meldet den Fehler
    return not _missing_old(app_dir, plan, keep) and all(
        name.startswith(".")
        or (_kept(name, keep) and os.path.lexists(os.path.join(app_dir, name)))
        for name in names
    )


def _undo_aside(aside, target):
    try:
        _move(aside, target)
    except OSError:
        LOG.exception(
            "Beiseitegelegte neue Fassung ließ sich nicht zurückstellen: %s", aside
        )


def _put_back(app_dir, backup, aside_dir, name, keep, problems):
    """Einen Eintrag aus dem Backup zurückholen; Fehler kommen in `problems`, nichts bricht ab.

    Die neue Fassung wird erst beiseitegelegt und nach dem Zurückholen verworfen; scheitert
    das Zurückholen, kommt sie wieder an ihren Platz.
    """
    target = os.path.join(app_dir, name)
    aside = None
    if os.path.lexists(target):
        if _kept(name, keep):
            # Marke ohne `keep` (0.9.1-rc1): die Daten im Backup stammen aus dem Tausch von
            # damals, die Datei im Programmordner ist inzwischen neu angelegt. Nicht überschreiben.
            LOG.warning(
                "Rückfall: %s liegt schon im Programmordner, alte Fassung bleibt im Backup",
                name,
            )
            return
        aside = os.path.join(aside_dir, name)
        try:
            _move(target, aside)
        except OSError as exc:
            problems.append(f"{name}: {exc}")
            return
    try:
        _move(os.path.join(backup, name), target)
    except OSError as exc:
        problems.append(f"{name}: {exc}")
        if aside and not os.path.lexists(target):
            _undo_aside(aside, target)


def _drop_new_only(app_dir, plan, keep):
    """Dateien entfernen, die erst die neue Fassung mitbrachte (es gab sie vorher nicht).

    Gibt die Namen zurück, die sich nicht entfernen ließen. Die alte Fassung ist dann trotzdem
    vollständig; ein Rest nur der neuen Fassung hält den Rückfall nicht auf (sonst bliebe er
    für immer „unvollständig“), er wird gemeldet.
    """
    leftovers = []
    # `docs` neben einem alten `Docs` ist unter Windows derselbe Eintrag, also nicht „neu“
    old = _folded(_plain_names(plan.get("out")))
    added = {n for n in _plain_names(plan.get("in")) if os.path.normcase(n) not in old}
    for name in sorted(added):
        target = os.path.join(app_dir, name)
        if not os.path.lexists(target) or _kept(name, keep):
            continue
        try:
            _remove(target)
        except OSError as exc:
            LOG.warning("Rückfall: %s der neuen Fassung bleibt liegen: %s", name, exc)
            leftovers.append(name)
    return leftovers


def _missing_old(app_dir, plan, keep):
    """Geplante alte Einträge, die weder im Programm liegen noch im Backup waren."""
    return [
        f"{name}: fehlt im Backup und im Programm"
        for name in sorted(_plain_names(plan.get("out")))
        if not _kept(name, keep) and not os.path.lexists(os.path.join(app_dir, name))
    ]


def _clear_aside(app_dir, aside_dir):
    """Beiseitegelegte neue Fassungen verwerfen, deren Platz die alte wieder einnimmt.

    Fehlt der Platz (Zurückholen und Zurückstellen scheiterten), bleibt der Eintrag liegen.
    """
    try:
        names = os.listdir(aside_dir)
    except OSError:
        return
    for name in names:
        if os.path.lexists(os.path.join(app_dir, name)):
            try:
                _remove(os.path.join(aside_dir, name))
            except OSError as exc:
                LOG.warning(
                    "Rückfall: %s der neuen Fassung bleibt liegen: %s", name, exc
                )
    with contextlib.suppress(OSError):
        os.rmdir(aside_dir)  # nur, wenn leer


def _sweep_discards(state_dir):
    """Beiseitegelegte neue Fassungen früherer Rückfall-Versuche verwerfen (nur nach Erfolg)."""
    try:
        names = [n for n in os.listdir(state_dir) if n.startswith("discard-")]
    except OSError:
        return
    for name in names:
        try:
            _remove(os.path.join(state_dir, name))
        except OSError as exc:
            LOG.warning("Rückfall: %s bleibt in .update liegen: %s", name, exc)


def _begin_restore(state_dir, plan):
    """Tauschmarke auf „restoring“: Bleibt der Rückweg stecken, gilt das Backup nicht als bestätigt.

    Mit `SWAP_OLD_BACK` im Plan vermerkt sie zudem, dass die alte Fassung wieder im Programm liegt.
    Erst damit darf ein späterer Takt Einträge der neuen Fassung wegräumen (`_stale_restore`):
    Ohne den Vermerk sähe ein von Hand geleertes Backup, hinter dem die neue Fassung läuft,
    genauso aus wie eine kurz vor dem Ende abgebrochene Rückkehr.
    """
    try:
        write_json(_swap_path(state_dir), {**plan, SWAP_STATE: SWAP_RESTORING})
    except OSError as exc:
        LOG.warning("Tauschmarke ließ sich nicht schreiben: %s", exc)


def _restore_order(name):
    """Erst die Startdatei, dann das Programmpaket, dann der Rest.

    Ab dem Paket nennt `about.py` die alte Version (`_old_version_is_back`). Die Startdatei muss
    davor zurück sein: Ein neues `app.py` neben dem alten Paket startete womöglich nicht mehr.
    """
    first = (APP_FILE, PACKAGE_DIR)
    key = os.path.normcase(name)
    return (first.index(key) if key in first else len(first)), name


def restore(app_dir, state_dir, keep=()):
    """Gesicherte alte Fassung wieder einsetzen; Daten bleiben unberührt.

    Arbeitet Eintrag für Eintrag. Ein Eintrag der neuen Fassung wird erst beiseitegelegt und nur
    verworfen, wenn die alte aus dem Backup an ihrem Platz liegt; das Backup wird nie gelöscht.
    Was nicht gelingt, sammelt sich und kommt am Ende als `RestoreError`: Das Backup und die
    Tauschmarke (Stand „restoring“) bleiben, ein späterer Versuch macht weiter. Gibt die Namen
    zurück, die von der neuen Fassung liegen blieben (die alte ist dann vollständig zurück).
    """
    backup = os.path.join(state_dir, BACKUP_DIR)
    if not os.path.isdir(backup):
        raise UpdateError("Keine gesicherte Fassung vorhanden")
    plan = _read_plan(state_dir)
    if not plan and _present(_swap_path(state_dir)):
        LOG.warning("Tauschmarke unlesbar, der Rückweg läuft ohne Plan")
    plan.pop(SWAP_OLD_BACK, None)  # gilt nur für den Lauf, der ihn selbst setzt
    _begin_restore(state_dir, plan)
    problems = []
    aside_dir = None
    try:
        aside_dir = tempfile.mkdtemp(prefix="discard-", dir=state_dir)
        for name in sorted(os.listdir(backup), key=_restore_order):
            if not name.startswith("."):  # Hilfseinträge von `_copy_across`
                _put_back(app_dir, backup, aside_dir, name, keep, problems)
    except OSError as exc:
        problems.append(str(exc))
    # ein Eintrag, der nirgends mehr liegt, ist kein gelungener Rückfall
    missing = [] if problems else _missing_old(app_dir, plan, keep)
    # Solange die alte Fassung nicht ganz zurück ist, braucht das Programm die neuen Einträge
    leftovers = []
    if not (problems or missing):
        _begin_restore(state_dir, {**plan, SWAP_OLD_BACK: True})
        leftovers = _drop_new_only(app_dir, plan, keep)
    if aside_dir:
        _clear_aside(app_dir, aside_dir)
    if missing:
        text = "; ".join(missing[:5])
        raise RestoreError(
            f"Rückfall nicht möglich, die alte Fassung ist nicht mehr vollständig, von Hand wiederherstellen: {text}",
            text,
        )
    if problems:
        text = "; ".join(problems[:5])
        raise RestoreError(
            f"Rückfall unvollständig, die alte Fassung liegt noch in .update/backup: {text}",
            text,
        )
    # alles Alte ist zurück: Reste früherer Versuche sind Ballast
    _sweep_discards(state_dir)
    _forget_swap(state_dir)
    return leftovers


def _drop_old_failure(app_dir, tag, repo):
    """Vor dem Tausch muss eine Fehlmarke weg, die für die neue Fassung spräche, sonst UpdateError.

    Sonst nähme der Wächter die neu eingespielte Fassung ohne Gesundheitsprüfung zurück. Die
    Sperre eines anderen Release oder desselben Tags in einem anderen Repo bleibt.
    """
    failed = read_failed(app_dir) or {}
    if not _counts_as_rollback(failed, tag, repo):
        return
    path = _state_path(app_dir, FAILED_FILE)
    rest = [
        [old, marked]
        for old, marked in _earlier(failed)
        if old != tag or not _same_repo(marked, repo or "")
    ]
    try:
        if rest:
            write_json(path, _promoted(rest))
        else:
            os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise UpdateError(
            f"Die alte Fehlmarke ließ sich nicht entfernen, bitte .update/failed.json prüfen ({exc})"
        ) from exc


def _promoted(rest):
    """Fehlmarke aus den früheren Sperren: die jüngste rückt nach oben."""
    tag, repo = rest.pop()
    marker = {"tag": tag, "reason": EARLIER_REASON, "ts": int(time.time())}
    if repo:
        marker["repo"] = repo
    if rest:
        marker[EARLIER_KEY] = rest
    return marker


def _lift_incomplete(app_dir):
    """Nach gelungenem Tausch ist das Programm vollständig: „incomplete“ gilt nicht mehr.

    Die Sperre des betroffenen Release bleibt. Sonst warnte die Seite weiter vor einem halben
    Programm und verwiese auf `.update/backup`, wo jetzt ein anderer Stand liegt.
    """
    failed = read_failed(app_dir) or {}
    if failed.get("incomplete") is True:
        reason = str(failed.get("reason", ""))
        _try_mark_failed(app_dir, failed.get("tag"), reason, failed.get("repo"))


def install(archive, app_dir, tag, cancelled=None, repo=None, lock=None, keep=()):
    """Archiv prüfen und einspielen; schreibt die Marke für den Start der neuen Fassung.

    `cancelled()` wird nach dem Prüfen unmittelbar vor dem Dateitausch gefragt: Bei True bleibt
    die alte Fassung stehen und das Ergebnis ist False, sonst True. `lock` (ein Kontextmanager)
    gilt von dieser Abfrage bis zum Ende des Tauschs: Wer währenddessen etwas ändern will,
    kommt erst danach an die Reihe. `cancelled` läuft unter `lock` und darf ihn nicht erneut
    nehmen (die Sperre ist nicht wiederholbar). `repo` kommt in die Marke, damit ein
    Rückfall das Release nur für dieses Repo sperrt. `keep` sind Namen im Programmordner, die
    zu den Daten gehören (siehe `protected_names`), oder eine Funktion, die sie liefert und
    erst unter `lock` vor dem Tausch gefragt wird; sie stehen auch in der Marke, weil der
    Rückfall beim Start ohne Konfiguration auskommen muss.
    """
    state_dir = os.path.join(app_dir, STATE_DIR)
    os.makedirs(state_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="new-", dir=state_dir)
    try:
        tree = extract(archive, work)
        validate(tree, tag)
        with lock if lock is not None else contextlib.nullcontext():
            if cancelled and cancelled():
                return False
            # erst jetzt, unter der Sperre: die Einstellungen können sich nicht mehr ändern
            keep = _checked_keep(keep, tree)
            _end_old_marker(app_dir)
            _drop_old_failure(app_dir, tag, repo)
            swap(app_dir, tree, state_dir, keep)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _lift_incomplete(app_dir)
    marker_path = os.path.join(state_dir, MARKER_FILE)
    marker = {"from": VERSION, "to": tag, "attempts": 0, "keep": sorted(keep)}
    if repo:
        marker["repo"] = repo
    try:
        write_json(marker_path, marker)
    except OSError as exc:
        # Ohne Marke gäbe es keinen Rückfall: lieber die alte Fassung wieder einsetzen
        leftovers = restore(app_dir, state_dir, keep)
        if leftovers:
            names = ", ".join(leftovers[:5])
            raise InstallError(
                f"Update-Marke nicht schreibbar: {exc}; Reste der neuen Fassung bleiben liegen: {names}"
            ) from exc
        raise InstallError(f"Update-Marke nicht schreibbar: {exc}") from exc
    return True


# ---------------------------------------------------------------- Marken-Dateien


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _sync_dir(path):
    """Die Umbenennung selbst auf die Platte bringen, wo das geht (Windows öffnet keine Ordner).

    Ein Fehler steht nur im Log: Die Datei ist schon ersetzt, der Aufrufer darf das Schreiben
    nicht für gescheitert halten.
    """
    if os.name == "nt":
        return
    try:
        fd = os.open(path or ".", os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        LOG.warning("Ordner nicht auf die Platte geschrieben: %s", exc)


def write_json(path, data):
    """Atomar und dauerhaft: erst der Inhalt auf die Platte, dann die Umbenennung.

    Sonst ginge ein Vermerk wie „Rückfall begonnen“ bei einem Stromausfall verloren.
    """
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    _sync_dir(os.path.dirname(path))


def _state_path(app_dir, name):
    return os.path.join(app_dir, STATE_DIR, name)


# unlesbare Fehlmarken, die schon im Log stehen (je Pfad einmal)
_UNREADABLE_REPORTED = set()
# Programmordner, deren Rückfall sich nirgends vermerken ließ: Die Platte hat die alte Fassung,
# dieser Prozess läuft noch mit der neuen. Gilt für `startup_guard` und den Wächter; nach einem
# Neustart gibt es den Unterschied nicht mehr.
_UNRECORDED = set()


def read_failed(app_dir):
    """Fehlmarke (`failed.json`); None, wenn es keine gibt oder sie unlesbar ist.

    Eine unlesbare Marke steht einmal im Log: Ohne sie entfallen die Sperre des gescheiterten
    Release und die Warnung auf der Seite. Scheitert dasselbe Release erneut, schreibt der
    Rückfall die Marke neu.
    """
    path = _state_path(app_dir, FAILED_FILE)
    failed = read_json(path)
    if failed is not None or not _present(path):
        _UNREADABLE_REPORTED.discard(path)
    elif path not in _UNREADABLE_REPORTED:
        _UNREADABLE_REPORTED.add(path)
        LOG.error("Fehlmarke unlesbar, Sperre und Warnung entfallen: %s", path)
    return failed


def read_marker(app_dir):
    """Offene Update-Marke als Dict; None ohne oder mit entschiedener, UpdateError, wenn unlesbar."""
    path = _state_path(app_dir, MARKER_FILE)
    if marker := read_json(path):
        return None if marker.get(MARKER_PHASE) in DECIDED else marker
    if _present(path):
        raise UpdateError("Update-Marke unlesbar")
    return None


def _marker_phase(state_dir):
    """None ohne Update-Marke, sonst PHASE_*.

    Offen (`PHASE_PENDING`) sind auch eine unlesbare Marke und ein begonnener Rückfall.
    """
    path = os.path.join(state_dir, MARKER_FILE)
    if not _present(path):
        return None
    phase = (read_json(path) or {}).get(MARKER_PHASE)
    return phase if phase in DECIDED else PHASE_PENDING


def _marker_target(marker, tag_key="to"):
    """Tag und Repo einer Marke; was kein Text ist (von Hand geändert), gilt als unbekannt."""
    tag, repo = marker.get(tag_key), marker.get("repo")
    return (tag if isinstance(tag, str) else "?"), (
        repo if isinstance(repo, str) else None
    )


def _old_version_is_back(app_dir, marker):
    """True, wenn im Programmordner wieder die Fassung von vor dem Update liegt.

    Braucht keinen Schreibzugriff und gilt deshalb auch, wenn sich der Rückfall nirgends vermerken
    ließ (volle Platte, Prozessende): Eine solche Marke wird nie bestätigt.
    """
    old, new = marker.get("from"), marker.get("to")
    if not isinstance(old, str):
        return False
    old = old.lstrip("v")
    # ein unlesbares Ziel (von Hand geändert) ändert nichts daran, was auf der Platte liegt
    if isinstance(new, str) and new.lstrip("v") == old:
        return False
    try:
        found = _read_version(app_dir)
    except (OSError, ValueError) as exc:
        LOG.warning("Version im Programmordner nicht lesbar: %s", exc)
        return False
    return found == old


def _decided(marker, phase, **extra):
    """Marke mit Entscheidung; der Startzähler beginnt neu (ältere Fassungen kennen `phase` nicht)."""
    return {**marker, **extra, MARKER_PHASE: phase, "attempts": 0}


def _write_decision(app_dir, decided):
    """Entscheidung in die Update-Marke schreiben. OSError, wenn das nicht geht.

    Nur über `write_json`: Direkt in die Marke zu schreiben könnte sie abgeschnitten zurücklassen.
    """
    write_json(_state_path(app_dir, MARKER_FILE), decided)


def _earlier(failed):
    """Früher gesperrte Releases der Fehlmarke als (Tag, Repo); Unpassendes entfällt."""
    entries = failed.get(EARLIER_KEY)
    if not isinstance(entries, list):
        return []
    return [
        (entry[0], entry[1] if isinstance(entry[1], str) else None)
        for entry in entries
        if isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], str)
    ]


def _history(before, tag, repo):
    """Was eine neue Fehlmarke für (tag, repo) von der bisherigen als `earlier` übernimmt."""
    pairs = _earlier(before)
    if isinstance(before.get("tag"), str):
        pairs.append(_marker_target(before, "tag"))
    kept = [list(pair) for pair in dict.fromkeys(pairs) if pair != (tag, repo)]
    return kept


def _newer(tag, base):
    key = version_key(tag)
    return key is not None and key > base


def _prune_failure(app_dir, installed):
    """Nach einer Bestätigung bleiben nur die Sperren neuerer Releases; OSError an den Aufrufer.

    `installed` ist der bestätigte Tag aus der Marke; ist er unbekannt, gilt die laufende Version.
    Eine unlesbare Fehlmarke bleibt liegen, sie kann Sperren enthalten.
    """
    path = _state_path(app_dir, FAILED_FILE)
    failed = read_failed(app_dir)
    if failed is None:
        # eine Lesesperre wirft hier, damit das Aufräumen wiederkommt; kaputter Inhalt nicht
        with contextlib.suppress(FileNotFoundError), open(path, "rb") as fh:
            fh.read()
        return
    base = version_key(installed) or version_key(VERSION)
    rest = [[tag, repo] for tag, repo in _earlier(failed) if _newer(tag, base)]
    if _newer(failed.get("tag"), base):
        # die bestätigte Fassung ist vollständig: „incomplete“ entfällt
        kept = {
            key: value
            for key, value in failed.items()
            if key not in ("incomplete", EARLIER_KEY)
        }
        if rest:
            kept[EARLIER_KEY] = rest
    elif rest:
        kept = _promoted(rest)
    else:
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)
        return
    if kept != failed:
        write_json(path, kept)


def _clean_up(app_dir, decided):
    """Nach einer Entscheidung aufräumen; beliebig oft wiederholbar. OSError, solange etwas bleibt.

    Bestätigt: Tauschmarke und alte Fehlmarke weg, dann die Update-Marke; von der Fehlmarke bleiben
    die Sperren noch neuerer Releases. Zurückgenommen: Die Update-Marke geht erst, wenn die
    Fehlmarke das Release sperrt; bis dahin sperrt sie selbst.
    """
    state_dir = os.path.join(app_dir, STATE_DIR)
    if decided[MARKER_PHASE] == PHASE_CONFIRMED:
        # ein offener Rückweg braucht Tauschmarke und Fehlmarke noch
        if _swap_state(state_dir) != SWAP_RESTORING:
            with contextlib.suppress(FileNotFoundError):
                os.remove(_swap_path(state_dir))
            _prune_failure(app_dir, decided.get("to"))
    else:
        tag, repo = _marker_target(decided)
        failed = read_failed(app_dir) or {}
        if not _blocks(failed, tag, repo) or failed.get("incomplete") is True:
            mark_failed(app_dir, tag, str(decided.get("reason", "")), repo)
    with contextlib.suppress(FileNotFoundError):
        os.remove(_state_path(app_dir, MARKER_FILE))


def _blocks(failed, tag, repo):
    """Sperrt die Fehlmarke diese Fassung? Ist ihr Repo unbekannt, nur eine Sperre für alle."""
    return failed.get("tag") == tag and _same_repo(failed.get("repo"), repo or "")


def _counts_as_rollback(failed, tag, repo):
    """Wertet der Wächter diese Fehlmarke als begonnenen Rückfall dieser Fassung?"""
    if not isinstance(failed.get("tag"), str):  # unbekannt, welche Fassung halb ist
        return failed.get("incomplete") is True
    return _blocks(failed, tag, repo)


def _unsaved_text(detail):
    return f"Bestätigung des Updates nicht gespeichert, bitte Speicherplatz und Rechte prüfen und .update/pending.json nicht löschen ({detail})"


def _cleanup_text(detail):
    return f"Die Update-Marke ließ sich nicht aufräumen, bitte .update/pending.json prüfen ({detail})"


def _end_old_marker(app_dir):
    """Vor einem neuen Tausch muss eine entschiedene Marke weg, sonst UpdateError.

    Sonst gälte sie nach einem Abbruch als Beleg für die neue Fassung, und ihr Aufräumen
    löschte später die Fehlmarke der neuen Installation.
    """
    marker = read_json(_state_path(app_dir, MARKER_FILE)) or {}
    if marker.get(MARKER_PHASE) not in DECIDED:
        return
    try:
        _clean_up(app_dir, marker)
    except OSError as exc:
        raise UpdateError(_cleanup_text(exc)) from exc


def mark_failed(app_dir, tag, reason, repo=None, incomplete=False):
    """Release als gescheitert merken; mit `repo` gilt die Sperre nur für dieses Repo.

    `incomplete`: Der Rückweg ist gescheitert, das Programm ist nicht vollständig.
    """
    os.makedirs(os.path.join(app_dir, STATE_DIR), exist_ok=True)
    tag = tag if isinstance(tag, str) else "?"
    repo = repo if repo and isinstance(repo, str) else None
    marker = {"tag": tag, "reason": reason, "ts": int(time.time())}
    if repo:
        marker["repo"] = repo
    if incomplete:
        marker["incomplete"] = True
    if earlier := _history(read_failed(app_dir) or {}, tag, repo):
        marker[EARLIER_KEY] = earlier
    write_json(_state_path(app_dir, FAILED_FILE), marker)


def _try_mark_failed(app_dir, tag, reason, repo=None, incomplete=False):
    """`mark_failed` ohne Ausnahme: Der Aufrufer hat einen wichtigeren Fehler zu melden.

    True, wenn die Marke geschrieben wurde.
    """
    try:
        mark_failed(app_dir, tag, reason, repo, incomplete)
    except OSError:
        LOG.exception("Fehlmarke ließ sich nicht schreiben")
        return False
    return True


def _same_repo(marked, repo):
    """Gilt eine Sperre für dieses Repo? Ohne (lesbares) Repo in der Sperre gilt sie für jedes."""
    return not isinstance(marked, str) or marked.casefold() == repo.casefold()


def skipped_tag(failed, repo):
    """Tag, den die Fehlmarke für dieses Repo sperrt (ohne Repo in der Marke: für jedes).

    GitHub unterscheidet bei Repo-Namen nicht zwischen Groß- und Kleinschreibung. Ein Tag, der
    kein Text ist (von Hand geändert), sperrt nichts.
    """
    tag = failed.get("tag")
    return (
        tag if isinstance(tag, str) and _same_repo(failed.get("repo"), repo) else None
    )


def _marker_keep(marker):
    """Die geschützten Namen aus der Marke; fehlt der Eintrag ganz (0.9.1-rc1), keine.

    `install` schreibt eine Liste von Namen. Alles andere, auch ein vorhandenes `null` (von Hand
    geändert, abgeschnitten), bricht den Rückfall ab: Der Rückfall löscht jeden Eintrag, der nicht
    geschützt ist, und ein lückenhaft gelesener Schutz würde Daten mitlöschen. `startup_guard`
    meldet den Fehler und startet die neue Fassung weiter.
    """
    if "keep" not in marker:
        return ()
    keep = marker["keep"]
    if not isinstance(keep, list) or not all(isinstance(n, str) for n in keep):
        raise UpdateError("Update-Marke beschädigt: geschützte Pfade unlesbar")
    return tuple(keep)


def _one_line(text):
    """Für Logzeilen: Texte aus Zustandsdateien ohne Zeilenumbrüche (keine gefälschten Einträge)."""
    return str(text).replace("\r", " ").replace("\n", " ")


def _restore_if_needed(app_dir, state_dir, keep, marker):
    """`restore`, außer es gibt nichts zurückzuholen: kein Backup, aber die alte Fassung ist da.

    So nach einer Reparatur von Hand. Ohne diese Ausnahme bliebe die Marke für immer offen.
    Ein begonnener Rückweg ohne den Vermerk `SWAP_OLD_BACK` kann halb sein: Dann gilt sie nicht,
    und `restore` meldet das fehlende Backup.
    """
    half = (
        _swap_state(state_dir) == SWAP_RESTORING
        and _read_plan(state_dir).get(SWAP_OLD_BACK) is not True
    )
    if (
        not (half or os.path.isdir(os.path.join(state_dir, BACKUP_DIR)))
        and _program_intact(app_dir)
        and _old_version_is_back(app_dir, marker)
    ):
        LOG.warning("Kein Backup, die alte Fassung liegt schon im Programmordner")
        return []
    return restore(app_dir, state_dir, keep)


def rollback(app_dir, reason, marker):
    """Alte Fassung wiederherstellen, das Release als gescheitert merken, Marke beenden.

    `marker` ist die Marke, die der Aufrufer schon gelesen hat (`read_marker`): Ein zweites Lesen
    könnte scheitern, und der Rückfall liefe dann ohne die geschützten Namen.
    True, wenn der Rückfall festgehalten ist (in der Marke vermerkt oder die Marke gelöscht): Nur
    dann darf ein Neustart folgen, sonst nähme der nächste Start die Fassung erneut zurück.
    """
    state_dir = os.path.join(app_dir, STATE_DIR)
    # vor dem Vermerk prüfen: Ohne die geschützten Namen gibt es keinen Rückfall
    keep = _marker_keep(marker)
    # Fortsetzung eines abgebrochenen Rückfalls: Der erste Grund gilt
    if marker.get(MARKER_PHASE) == PHASE_ROLLING_BACK:
        reason = str(marker.get("reason") or reason)
    elif os.path.isdir(os.path.join(state_dir, BACKUP_DIR)):  # sonst kein Rückfall
        # Absicht zuerst: Ein Abbruch mitten im Rückfall darf nie als Erfolg gelten
        try:
            intent = _decided(marker, PHASE_ROLLING_BACK, reason=reason)
            _write_decision(app_dir, intent)
        except OSError:
            LOG.exception("Beginn des Rückfalls nicht in der Update-Marke vermerkt")
    if leftovers := _restore_if_needed(app_dir, state_dir, keep, marker):
        names = ", ".join(leftovers[:5])
        reason = f"{reason}; Reste der neuen Fassung bleiben liegen: {names}"
    tag, repo = _marker_target(marker)
    # Eine Wiederholung findet keine Reste mehr: Der Grund des ersten Laufs nennt sie
    before = read_failed(app_dir) or {}
    if _blocks(before, tag, repo) and before.get("incomplete") is not True:
        reason = str(before.get("reason") or reason)
    # Ab hier ist die alte Fassung wieder da: Fehler hier dürfen den Rückfall nicht abbrechen
    _try_mark_failed(app_dir, tag, reason, repo)
    decided = _decided(marker, PHASE_ROLLED_BACK, reason=reason)
    recorded = True
    try:
        _write_decision(app_dir, decided)
    except OSError:
        LOG.exception("Rückfall nicht in der Update-Marke vermerkt")
        recorded = False
    try:
        _clean_up(app_dir, decided)
        recorded = True
    except OSError as exc:
        LOG.warning(LOG_MARKER_KEPT, exc)
    if recorded:
        _UNRECORDED.discard(app_dir)
    else:
        _UNRECORDED.add(app_dir)
    LOG.error("Update auf %s zurückgenommen: %s", _one_line(tag), _one_line(reason))
    return recorded


def _next_attempt(marker):
    """Nummer dieses Starts laut Marke; was keine ganze Zahl ist, beginnt neu."""
    previous = marker.get("attempts", 0)
    # `install` schreibt nur ganze Zahlen; `True` oder `2.9` gelten als beschädigt
    if type(previous) is not int:
        LOG.warning(
            "Update-Marke beschädigt: Startzähler unlesbar, es wird neu gezählt"
        )
        previous = 0
    return max(previous, 0) + 1


def _rollback_due(app_dir, marker):
    """Zählt den Start einer unbestätigten Fassung; True, wenn jetzt zurückgenommen werden muss."""
    if marker.get(MARKER_PHASE) == PHASE_ROLLING_BACK:  # begonnen und nicht fertig
        return True
    if _old_version_is_back(app_dir, marker):  # zurückgespielt, aber nirgends vermerkt
        return True
    marker["attempts"] = _next_attempt(marker)
    if marker["attempts"] > MAX_START_ATTEMPTS:
        return True
    try:
        write_json(_state_path(app_dir, MARKER_FILE), marker)
    except OSError:
        LOG.exception(
            "Startzähler nicht gespeichert, so greift kein Rückfall nach Fehlstarts"
        )
    return False


def startup_guard(app_dir):
    """Beim Programmstart: zählt Starts einer unbestätigten Fassung.

    True, wenn die alte Fassung wiederhergestellt wurde und neu gestartet werden muss.
    Ein unlesbarer Startzähler oder ein Schreibfehler beim Zählen bricht den Start nicht ab.
    """
    path = _state_path(app_dir, MARKER_FILE)
    marker = read_json(path)
    if not marker:
        if _present(path):
            LOG.error("Update-Marke unlesbar, kein Rückfall beim Start: %s", path)
        return False
    if marker.get(MARKER_PHASE) in DECIDED:  # nichts zu zählen, nur noch aufräumen
        try:
            _clean_up(app_dir, marker)
        except OSError as exc:
            LOG.warning(LOG_MARKER_KEPT, exc)
        return False
    if not _rollback_due(app_dir, marker):
        return False
    try:
        recorded = rollback(app_dir, "Neue Version startete nicht stabil", marker)
    except (UpdateError, OSError) as exc:
        LOG.error("Rückfall nicht möglich: %s", exc)
        if isinstance(
            exc, RestoreError
        ):  # Programm halb alt, halb neu: die Oberfläche warnt
            tag, repo = _marker_target(marker)
            _try_mark_failed(app_dir, tag, str(exc), repo, True)
        return False
    if not recorded:
        # Der nächste Start nähme die Fassung erneut zurück und startete wieder neu: eine Schleife
        LOG.error("Update-Marke bleibt liegen, der Neustart entfällt: %s", path)
        return False
    return True


# ---------------------------------------------------------------- Dauerprüfung


def _record_confirmation(app_dir, marker):
    """Bestätigung in die Marke schreiben; OSError oder ValueError, wenn das nicht geht.

    Ohne lesbare Version in `about.py` ist offen, welche Fassung auf der Platte liegt
    (`_old_version_is_back`): Dann wartet die Bestätigung.
    """
    if isinstance(marker.get("from"), str) and _read_version(app_dir) is None:
        raise ValueError(f"keine Versionsnummer in {_about_path(app_dir)}")
    decided = _decided(marker, PHASE_CONFIRMED)
    _write_decision(app_dir, decided)
    return decided


class UpdateWatcher:
    """Prüft im eingestellten Abstand auf ein neues Release; bestätigt/verwirft die neue Fassung."""

    def __init__(
        self, store, app_dir, restart, health, interval=CHECK_INTERVAL_S, keep=()
    ):
        self.store = store
        self.app_dir = app_dir
        # Namen im Programmordner, die Daten sind und nie getauscht werden; als Funktion
        # gegeben, gilt der Stand beim Update (Einstellungen ändern sich zur Laufzeit)
        self.keep = keep if callable(keep) else lambda: keep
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
        # Aufräumen der Update-Marke gescheitert: Fehlertext für die Warnung, nächster Versuch
        self._cleanup_error = None
        self._cleanup_at = 0.0
        self._unsaved = None  # Fehler beim Speichern der Bestätigung
        self._rollback_half = (
            False  # Rückfall unvollständig: das Programm ist halb alt, halb neu
        )
        self._skipped = set()  # (Repo, Tag) gescheiterter Releases, deren Fehlmarke sich nicht schreiben ließ
        # Monotone Zeit, vor der kein Rückfall folgt. Bewusst nur im Speicher: Nach einem
        # Neustart (etwa nach geordneten Rechten) ist sofort ein neuer Versuch erwünscht.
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

    def status(self):
        failed = read_failed(self.app_dir)
        return {
            **self.public_settings(),
            "version": VERSION,
            "pending": _marker_phase(os.path.join(self.app_dir, STATE_DIR))
            == PHASE_PENDING,
            "failed": failed,
            **self.state,
        }

    def warning(self):
        """Text für die Warnung oben auf der Seite; None, wenn alles in Ordnung ist."""
        if self._rollback_error:
            return (
                f"Rückfall auf die alte Version nicht möglich: {self._rollback_error}"
            )
        if self.app_dir in _UNRECORDED:
            return "Rückfall nicht vermerkt, der Neustart entfällt, bitte .update/pending.json prüfen"
        if self._unsaved is not None:
            return _unsaved_text(self._unsaved)
        if self._cleanup_error is not None:
            return _cleanup_text(self._cleanup_error)
        failed = read_failed(self.app_dir)
        if failed and failed.get("incomplete") is True:
            return (
                f"Update auf {failed.get('tag')} fehlgeschlagen, das Programm ist unvollständig: "
                f"die alte Fassung liegt in .update/backup ({failed.get('reason')})."
            )
        # vor der Fehlmarke: Sie kann lange liegen und verdeckte sonst den Ausfall
        if self._errors >= ERROR_WARN_AFTER and self.settings().get("enabled"):
            return f"Auto-Update funktioniert nicht: {self.state['error']}"
        if failed:
            return (
                f"Update auf {failed.get('tag')} fehlgeschlagen, die vorherige Version ist "
                f"wiederhergestellt ({failed.get('reason')})."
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
        state_dir = os.path.join(self.app_dir, STATE_DIR)
        phase = _marker_phase(state_dir)
        if phase == PHASE_PENDING:
            return self._confirm_or_roll_back()
        self._unsaved = None
        if phase is None:
            self._cleanup_error = None
            if self.app_dir in _UNRECORDED:
                return self._restart_unrecorded()
        else:
            self._retry_clean_up()
        if _swap_state(state_dir) == SWAP_RESTORING:
            return self._finish_restore(state_dir)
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

    def _confirm_or_roll_back(self):
        """Neue Fassung bestätigen oder zurücknehmen; nie gleichzeitig mit einem Update (`run`)."""
        if not self._lock.acquire(blocking=False):
            return "busy"  # eine Prüfung oder Installation läuft: der nächste Takt versucht es neu
        try:
            return self._confirm_or_roll_back_locked()
        finally:
            self._lock.release()

    def _rollback_unfinished(self, state_dir):
        """True, wenn ein Rückfall begonnen, aber nicht fertig wurde: nicht bestätigen.

        Maßgeblich ist die Absicht in der Update-Marke. Die übrigen Quellen gelten, falls sie sich
        nicht schreiben ließ: der Merker des Wächters, die Tauschmarke, die Version im
        Programmordner und die Fehlmarke zu genau der offenen Fassung. `install` entfernt eine
        solche schon vor dem Tausch.
        """
        if self._rollback_half or self.app_dir in _UNRECORDED:
            return True
        if _swap_state(state_dir) == SWAP_RESTORING:
            return True
        marker = read_json(_state_path(self.app_dir, MARKER_FILE)) or {}
        if marker.get(MARKER_PHASE) == PHASE_ROLLING_BACK:
            return True
        if _old_version_is_back(self.app_dir, marker):
            return True
        failed = read_failed(self.app_dir) or {}
        if not marker:  # ohne lesbare Marke ist kein Tag zu vergleichen
            return failed.get("incomplete") is True
        return _counts_as_rollback(failed, *_marker_target(marker))

    def _restart_unrecorded(self):
        """Marke von Hand entfernt: den offenen Neustart nachholen, nie neben einer Installation."""
        if not self._lock.acquire(blocking=False):
            return "busy"
        try:
            self.restart()
            # erst danach: Scheitert der Neustart, versucht es der nächste Takt wieder
            _UNRECORDED.discard(self.app_dir)
        finally:
            self._lock.release()
        return "rolled_back"

    def _clean_up_marker(self, decided):
        """`_clean_up`; ein Fehler steht in der Warnung, der nächste Versuch kommt später."""
        try:
            _clean_up(self.app_dir, decided)
        except OSError as exc:
            LOG.warning(LOG_MARKER_KEPT, exc)
            self._cleanup_error = str(exc) or type(exc).__name__
            self._cleanup_at = time.monotonic() + ROLLBACK_RETRY_S
        else:
            self._cleanup_error = None

    def _retry_clean_up(self):
        """Eine entschiedene Marke liegt noch: erneut aufräumen, nie neben einer Installation."""
        if time.monotonic() < self._cleanup_at or not self._lock.acquire(
            blocking=False
        ):
            return
        try:
            marker = read_json(_state_path(self.app_dir, MARKER_FILE)) or {}
            if marker.get(MARKER_PHASE) in DECIDED:  # unter der Sperre neu gelesen
                self._clean_up_marker(marker)
        finally:
            self._lock.release()

    def _confirm_or_roll_back_locked(self):
        # Ein unfertiger Rückfall lässt das Programm halb alt, halb neu: nicht bestätigen, sondern
        # wiederholen.
        unfinished = self._rollback_unfinished(os.path.join(self.app_dir, STATE_DIR))
        status = None if unfinished else self._try_confirm()
        return status or self._roll_back()

    def _try_confirm(self):
        """Gesunde Fassung bestätigen; None, wenn sie oft genug nicht geantwortet hat."""
        if self._cleanup_error is not None and time.monotonic() < self._cleanup_at:
            return "confirmed"  # bestätigt, nur die Marke bleibt: nicht jeden Takt neu
        if self.health():
            self._unhealthy = 0
            return "confirmed" if self._confirm() else "waiting"
        self._unsaved = None
        self._unhealthy += 1
        return "waiting" if self._unhealthy < HEALTH_FAILURES else None

    def _roll_back(self):
        if time.monotonic() < self._rollback_retry_at:
            return "rollback_failed"
        marker = None
        try:
            # einmal lesen: `rollback` bekommt genau diese Marke
            marker = read_marker(self.app_dir)
            if marker is None:  # inzwischen beendet
                return None
            recorded = rollback(self.app_dir, "Neue Version antwortet nicht", marker)
        except (UpdateError, OSError) as exc:
            # nicht im Minutentakt wiederholen; das Backup bleibt, der nächste Versuch macht weiter
            LOG.exception("Rückfall auf die alte Version nicht möglich")
            self._rollback_half = isinstance(exc, RestoreError)
            if self._rollback_half:  # auch dauerhaft merken, nicht nur im Wächter
                tag, repo = _marker_target(marker)
                _try_mark_failed(self.app_dir, tag, str(exc), repo, True)
            self._rollback_error = str(exc)
            self._rollback_retry_at = time.monotonic() + ROLLBACK_RETRY_S
            return "rollback_failed"
        self._rollback_error = None
        self._rollback_half = False
        if not recorded:
            # wie in `startup_guard`: kein Neustart; der nächste Takt wiederholt den Rückfall
            self._rollback_retry_at = time.monotonic() + ROLLBACK_RETRY_S
            return "rollback_failed"
        self._cleanup_error = None
        self.restart()
        return "rolled_back"

    def _finish_restore(self, state_dir):
        """Rückweg eines gescheiterten Tauschs zu Ende bringen (Tauschmarke „restoring“, keine
        Update-Marke): Das Programm ist halb alt, halb neu, und kein Update steht an."""
        if not self._lock.acquire(blocking=False):
            return "busy"
        try:
            # Ein anderer Lauf (manuelles Update) kann den Rückweg inzwischen erledigt und eine
            # neue Fassung eingespielt haben: Dann gehört das Backup nicht mehr zu diesem Rückweg.
            if (
                _marker_phase(state_dir) == PHASE_PENDING
                or _swap_state(state_dir) != SWAP_RESTORING
            ):
                LOG.info("Rückweg: Der Stand hat sich geändert, nichts mehr zu tun")
                return None
            if time.monotonic() < self._rollback_retry_at:
                return "rollback_failed"
            try:
                keep = _keep_names(self.keep)
                backup = os.path.join(state_dir, BACKUP_DIR)
                plan = _read_plan(state_dir)
                if _nothing_to_restore(self.app_dir, backup, plan, keep):
                    return self._stale_restore(state_dir, plan, keep)
                leftovers = restore(self.app_dir, state_dir, keep)
            except (UpdateError, OSError) as exc:
                LOG.exception("Rückweg des gescheiterten Updates nicht möglich")
                self._rollback_error = str(exc)
                self._rollback_half = isinstance(exc, RestoreError)
                self._rollback_retry_at = time.monotonic() + ROLLBACK_RETRY_S
                return "rollback_failed"
            self._rollback_error = None
            self._rollback_half = False
            self._note_restored(leftovers)
            self.restart()
            return "rolled_back"
        finally:
            self._lock.release()

    def _note_restored(self, leftovers):
        """Fehlmarke nach gelungenem Rückweg nachziehen: nicht mehr „incomplete“, Reste vermerkt."""
        failed = read_failed(self.app_dir) or {}
        reason = old_reason = failed.get("reason")
        if not isinstance(reason, str):  # von Hand geändert: wie leer behandeln
            reason = old_reason = ""
        if leftovers:
            names = ", ".join(leftovers[:5])
            text = f"Reste der neuen Fassung bleiben liegen: {names}"
            if (
                text not in reason
            ):  # die Tauschmarke kann bleiben, dann folgt ein zweiter Takt
                reason = f"{reason}; {text}" if reason else text
        if failed and (failed.get("incomplete") is True or reason != old_reason):
            # incomplete: das Programm ist wieder vollständig, die Marke sagt es auch
            tag, repo = _marker_target(failed, "tag")
            if not _try_mark_failed(self.app_dir, tag, reason, repo):
                self._skipped.add(
                    (repo, tag)
                )  # nicht erneut laden, bis die Marke stimmt
        elif leftovers and not failed:
            LOG.warning(
                "Rückweg beendet, %d Reste der neuen Fassung bleiben liegen",
                len(leftovers),
            )

    def _stale_restore(self, state_dir, plan, keep):
        """Tauschmarke „restoring“ ohne (oder mit leerem) Backup: veraltet, wenn das Programm ganz ist.

        Fehlt zugleich ein Teil des Programms (Backup von Hand oder durch ein Virenprogramm
        entfernt), bleibt die Marke stehen und die Warnung zeigt es: Hier hilft nur Handarbeit.
        Vermerkt die Marke, dass `restore()` die alten Einträge schon zurückgeholt hatte und vor
        dem Entfernen der neuen stehen blieb, holt diese Funktion das nach.
        """
        if not _program_intact(self.app_dir):
            if not self._rollback_error:
                LOG.error(
                    "Rückweg nicht möglich: Backup fehlt und das Programm ist unvollständig"
                )
            self._rollback_error = "Das Backup fehlt und das Programm ist unvollständig"
            self._rollback_half = True
            return "rollback_failed"
        LOG.warning("Veraltete Tauschmarke ohne Backup, wird entfernt")
        # Nur der Vermerk belegt, dass `restore()` alles Alte schon zurück hatte. Ohne ihn bleibt
        # eine „incomplete“-Fehlmarke stehen und die Warnung mit ihr.
        if plan.get(SWAP_OLD_BACK) is True:
            self._note_restored(_drop_new_only(self.app_dir, plan, keep))
        _forget_swap(state_dir)
        self._rollback_error = None
        self._rollback_half = False
        return None

    def _confirm(self):
        """Fassung bestätigen; False, wenn sich das nicht speichern ließ (nächster Takt)."""
        self._rollback_error = None
        self._rollback_half = False
        marker = read_json(_state_path(self.app_dir, MARKER_FILE)) or {}
        if marker:
            try:
                decided = _record_confirmation(self.app_dir, marker)
            except (OSError, ValueError) as exc:
                # ohne Vermerk nichts entfernen: Die Marke ist noch offen, der nächste Takt
                # prüft die Gesundheit und speichert erneut
                if self._unsaved is None:
                    LOG.warning(
                        "Bestätigung nicht in der Update-Marke vermerkt: %s", exc
                    )
                self._unsaved = str(exc) or type(exc).__name__
                return False
        else:
            # nichts hineinschreiben: Ein Rest ohne die geschützten Namen wäre gefährlich
            LOG.warning(
                "Update-Marke unlesbar, die Fassung gilt trotzdem als bestätigt"
            )
            decided = {MARKER_PHASE: PHASE_CONFIRMED}
        self._unsaved = None
        self._clean_up_marker(decided)
        LOG.info(
            "Update %s -> %s bestätigt",
            _one_line(marker.get("from")),
            _one_line(marker.get("to")),
        )
        return True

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
        failed = read_failed(self.app_dir) or {}
        skip = {t for r, t in self._skipped if _same_repo(r, repo)}
        skip.add(skipped_tag(failed, repo))
        skip.update(tag for tag, marked in _earlier(failed) if _same_repo(marked, repo))
        marker = read_json(_state_path(self.app_dir, MARKER_FILE)) or {}
        # die Fassung einer noch liegenden Marke nie erneut holen: Ihre Fehlmarke kann fehlen
        tag, marked = _marker_target(marker)
        if _same_repo(marked, repo):
            skip.add(tag)
        release = pick_release(self._releases, VERSION, cfg.get("rc"), skip=skip)
        self.state["latest"] = release["tag_name"] if release else None
        # Während der Abfrage gespeichert (z. B. Auto-Update ausgeschaltet): nicht mit
        # den alten Werten installieren, der nächste Durchlauf prüft neu.
        if release and not self._outdated(revision, release["tag_name"]):
            self._install(repo, token, release["tag_name"], revision)

    def _install(self, repo, token, tag, revision):
        # auch der manuelle Lauf: Die offene Marke ist der einzige Stand für den Rückfall. Hängt
        # der Rückfall fest, bleibt ein anderes Release als Weg zur Reparatur.
        state_dir = os.path.join(self.app_dir, STATE_DIR)
        if not self._rollback_error and _marker_phase(state_dir) == PHASE_PENDING:
            raise UpdateError(
                "Die zuletzt eingespielte Version ist noch nicht bestätigt, vorher wird nicht erneut eingespielt"
            )
        LOG.info("Update %s -> %s", VERSION, tag)
        _keep_names(
            self.keep
        )  # vor dem Download: er schreibt in den Ordner des Updaters
        os.makedirs(os.path.join(self.app_dir, STATE_DIR), exist_ok=True)
        archive = os.path.join(self.app_dir, STATE_DIR, "release.tar.gz")
        # vor dem Download: Scheitert das neue Release, löschte ein späteres Aufräumen seine Sperre
        _end_old_marker(self.app_dir)
        try:
            download(repo, tag, token, archive)
            if self._outdated(revision, tag):  # der Download dauert: nochmals prüfen
                return
            # Entpacken und Prüfen dauern auch: letzte Abfrage direkt vor dem Dateitausch,
            # unter der Speichersperre. Ein Speichern kommt so vor der Abfrage (die Installation
            # unterbleibt) oder nach dem Tausch an die Reihe, nie dazwischen.
            cancelled = functools.partial(self._outdated, revision, tag, locked=True)
            if not install(
                archive,
                self.app_dir,
                tag,
                cancelled,
                repo,
                self._save_lock,
                self.keep,
            ):
                return
            self._cleanup_error = None  # neue Marke, neuer Stand
        except InstallError as exc:
            LOG.exception("Update auf %s nicht installiert", tag)
            marked = _try_mark_failed(
                self.app_dir, tag, str(exc), repo, isinstance(exc, RestoreError)
            )
            if (
                not marked
            ):  # nicht im nächsten Takt dasselbe Release laden: bis zum Neustart merken
                self._skipped.add((repo, tag))
            if isinstance(
                exc, RestoreError
            ):  # kein Rückfallpfad über die Marke: Warnung zeigen
                self._rollback_error = str(exc)
                self._rollback_half = True
            raise
        finally:
            if os.path.isfile(archive):
                os.remove(archive)
        # Gelungen (auch die Selbstheilung eines früheren Rückwegs): alte Merker gelten nicht
        # mehr, sonst rollte der nächste Takt die frische Fassung ohne Gesundheitsprüfung zurück
        self._rollback_error = None
        self._rollback_half = False
        self.restart()
