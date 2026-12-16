# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Stabiler Starter: startet die in `state.json` genannte Fassung und schaltet bei Bedarf zurück.

Liegt im Installationsordner neben `releases/<version>/`. Ohne Versionsordner startet er das
`app.py` daneben (Checkout oder bisheriger Aufbau). Nur Standardbibliothek und ohne Import aus
`energie/`: Eine defekte Fassung darf den Starter nicht mitreißen. Entwurf:
`docs/VERSIONSORDNER.md`.
"""

import contextlib
import json
import logging
import os
import re
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG = logging.getLogger("starter")
STATE_NAME = "state.json"
RELEASES_NAME = "releases"
APP_NAME = "app.py"
# Umgebung der Fassung; `STARTER_ENV` sagt ihr: Neu starten heißt enden, der Starter übernimmt
STARTER_ENV = "ENERGIE_STARTER"
VERSION_ENV = "ENERGIE_VERSION"
HOME_ENV = "ENERGIE_HOME"
PIDFILE_ENV = "ENERGIE_PIDFILE"
RESTARTS_ENV = "ENERGIE_MDNS_RESTARTS"
# Exit-Codes 75 bis 79: „neu starten“, der Abstand zu 75 zählt die mDNS-Selbstneustarts mit
RESTART_CODE = 75
MAX_CARRIED_RESTARTS = 4
MAX_START_ATTEMPTS = 2
RETRY_S = 5  # wie RestartSec in energie.service
POLL_S = 0.5
STOP_GRACE_S = 10
# Lief eine Fassung so lange, war ein Neustart oder Stopp gewollt und kein Fehlstart. Kürzer:
# vor dem Neustart warten, sonst drehte eine Fassung, die gleich wieder neu startet, im Kreis.
HEALTHY_RUN_S = 30
# So lange darf eine Fassung unter Bewährung laufen, ohne sich zu bestätigen (`pending` in
# `state.json` löschen). Danach hängt sie: Der Starter beendet sie, der Versuch bleibt gezählt.
# Gezählt wird seine Wartezeit, nicht die Uhr: Nach einem Ruhezustand des Rechners gälte sonst eine
# gesunde Fassung als hängend.
CONFIRM_DEADLINE_S = 600
RECHECK_S = (
    60  # gibt `state.json` an der Frist keine Auskunft, so viel später noch einmal
)
# Beendet das Stopp-Signal die Fassung, kann es den Starter noch nicht erreicht haben (systemd
# schickt es an beide). Er wartet kurz darauf: Kommt keines, hat jemand anders die Fassung beendet.
STOP_CODES = frozenset({-signal.SIGTERM, -signal.SIGINT})
SIGNAL_WAIT_S = 2
# So viele gewollte Neustarts je Lauf des Starters nimmt er unter Bewährung zurück (der mDNS-Wächter
# startet höchstens dreimal neu). Danach zählen sie: Eine Fassung, die sich ständig selbst neu
# startet und nie bestätigt wird, soll zurückgeschaltet werden.
MAX_FORGIVEN_RESTARTS = 3
# Optionen, mit denen `app.py` einen Befehl statt des Servers ausführt (argparse erlaubt Kürzungen)
COMMAND_OPTIONS = ("--import-ha", "--reset-password", "--help")
POSIX = os.name == "posix"  # nur dort lässt sich ein Ordner mit fsync sichern
VERSION_PATTERN = re.compile(r"v?(\d{1,5})\.(\d{1,5})\.(\d{1,5})(?:-rc\.?(\d{0,5}))?")


def version_key(name):
    """Sortierschlüssel eines Versionsordners; None, wenn der Name keine Version ist."""
    match = VERSION_PATTERN.fullmatch(name) if isinstance(name, str) else None
    if not match:
        return None
    major, minor, patch, candidate = match.groups()
    final = candidate is None  # ein Release Candidate liegt vor dem Release
    return int(major), int(minor), int(patch), int(final), int(candidate or 0)


def app_path(root, name):
    return os.path.join(root, RELEASES_NAME, name, APP_NAME)


def complete(root, name):
    """Nur ein Versionsname (kein Pfad) mit `app.py` und `energie/` darunter ist startbar."""
    if version_key(name) is None:
        return False
    package = os.path.join(root, RELEASES_NAME, name, "energie")
    return os.path.isfile(app_path(root, name)) and os.path.isdir(package)


def read_state(root):
    """Inhalt von `state.json`; {}, wenn sie fehlt oder unbrauchbar ist."""
    path = os.path.join(root, STATE_NAME)
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
    except FileNotFoundError:
        return {}
    except OSError:
        LOG.exception("%s nicht lesbar", path)
        return {}
    except (ValueError, RecursionError):
        LOG.exception("%s ist kein JSON", path)
        return set_aside(path)
    if not isinstance(state, dict):
        LOG.error("%s enthält kein Objekt", path)
        return set_aside(path)
    return state


def set_aside(path):
    """Beschädigte Datei als `.corrupt` behalten: Sie sagt, was schiefging. Gibt {} zurück."""
    try:
        os.replace(path, f"{path}.corrupt")
    except OSError:
        LOG.exception("%s lässt sich nicht beiseitelegen", path)
    return {}


def is_command(args):
    """Führt `app.py` mit diesen Argumenten einen Befehl aus? `--since` allein startet den Server."""
    for arg in args:
        option = arg.split("=", 1)[0]
        if option == "-h" or (
            len(option) > 2 and any(c.startswith(option) for c in COMMAND_OPTIONS)
        ):
            return True
    return False


def sync_directory(path):
    """Sichert den Ordnereintrag der ersetzten Datei, damit er einen Stromausfall überlebt."""
    if not POSIX:
        return  # Windows: ein Ordner lässt sich nicht öffnen
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as err:  # die Datei ist ersetzt: nur eine Schwäche bei Stromausfall
        LOG.warning("Ordner %s nicht gesichert: %s", path, err)


def write_state(root, state):
    """Ersetzt `state.json` in einem Schritt; False, wenn das nicht ging."""
    path = os.path.join(root, STATE_NAME)
    temp = f"{path}.tmp"
    try:
        with open(temp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
        sync_directory(root)
    except OSError:
        LOG.exception("%s nicht schreibbar", path)
        with contextlib.suppress(OSError):
            os.remove(temp)
        return False
    return True


def failed_releases(state):
    failed = state.get("failed")
    return dict(failed) if isinstance(failed, dict) else {}


def highest_release(root, state):
    """Höchste vollständige Fassung; gescheiterte nur, wenn es keine andere gibt."""
    try:
        names = os.listdir(os.path.join(root, RELEASES_NAME))
    except FileNotFoundError:
        return None
    except OSError:
        LOG.exception("%s nicht lesbar", RELEASES_NAME)
        return None
    usable = [name for name in names if complete(root, name)]
    failed = failed_releases(state)
    good = [name for name in usable if name not in failed]
    return max(good or usable, key=version_key, default=None)


def active_release(root, state):
    """`current`, sonst die vorherige, sonst die höchste; None ohne Versionsordner."""
    current, previous = state.get("current"), state.get("previous")
    if complete(root, current):
        return current
    name = previous if complete(root, previous) else highest_release(root, state)
    if name:
        LOG.warning("Aktive Fassung %r nicht startbar, starte %s", current, name)
    return name


def roll_back(root, state, reason):
    """Schaltet in `state.json` auf die vorherige Fassung und sperrt die aktive."""
    current, previous = state["current"], state["previous"]
    LOG.error("Fassung %s: %s, zurück auf %s", current, reason, previous)
    reverted = {**state, "current": previous, "previous": None}
    reverted["failed"] = {**failed_releases(state), current: reason}
    del reverted["pending"]
    if not write_state(root, reverted):
        LOG.error(
            "Rückfall auf %s nicht gespeichert, der nächste Start prüft erneut",
            previous,
        )
    return previous


def unconfirmed(root, name):
    """Ist `name` noch unbestätigt? None, wenn `state.json` keine Auskunft gibt."""
    state = read_state(root)
    if not state:
        return None
    if state.get("current") != name:
        LOG.warning("%s ist nicht mehr die aktive Fassung, läuft aber noch", name)
        return False
    return state.get("pending") is not None


def attempts_of(pending):
    value = pending.get("attempts") if isinstance(pending, dict) else None
    return value if type(value) is int and value > 0 else 0


def forgive_attempt(root):
    """Nimmt den Versuch zurück, den ein gewollter Neustart oder Stopp mitgezählt hat."""
    state = read_state(root)
    pending = state.get("pending")
    if attempts := attempts_of(pending):
        taken_back = {**state, "pending": {**pending, "attempts": attempts - 1}}
        if not write_state(root, taken_back):
            LOG.warning("Der Versuch bleibt gezählt (state.json nicht schreibbar)")


def next_release(root):
    """(Fassung für den Serverstart, unter Bewährung). Zählt den Start, **bevor** er passiert."""
    state = read_state(root)
    current, previous = state.get("current"), state.get("previous")
    pending = state.get("pending")
    if pending is None:
        return active_release(root, state), False
    can_go_back = previous != current and complete(root, previous)
    if not isinstance(current, str) or not can_go_back:
        LOG.error("Unbestätigte Fassung %r ohne vorherige: kein Rückfall", current)
        return active_release(root, state), False
    if not complete(root, current):
        return roll_back(root, state, "Fassung unvollständig"), False
    attempts = attempts_of(pending) + 1
    if attempts > MAX_START_ATTEMPTS:
        reason = f"startete {MAX_START_ATTEMPTS}-mal nicht stabil"
        return roll_back(root, state, reason), False
    counted = {**(pending if isinstance(pending, dict) else {}), "attempts": attempts}
    if not write_state(root, {**state, "pending": counted}):
        # ohne Zählung gäbe es keinen Rückfall mehr: lieber die bewährte Fassung
        LOG.error("Start nicht zählbar, starte vorsorglich %s", previous)
        return previous, False
    return current, True


def kill_with_starter():
    """Windows: Endet der Starter hart (Task-Manager), endet auch die Fassung.

    Der Starter steckt sich in ein Job-Objekt, seine Kindprozesse erben es. Das Handle bleibt
    bis zum Prozessende offen.
    """
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_int64),
            ("job_time", ctypes.c_int64),
            ("flags", wintypes.DWORD),
            ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t),
            ("active_processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority_class", wintypes.DWORD),
            ("scheduling_class", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimits),
            ("io", ctypes.c_uint64 * 6),
            ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t),
            ("peak_job_memory", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    job = kernel32.CreateJobObjectW(None, None)
    extended = 9  # JobObjectExtendedLimitInformation
    if not (
        job
        and kernel32.SetInformationJobObject(
            job, extended, ctypes.byref(limits), ctypes.sizeof(limits)
        )
        and kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess())
    ):
        LOG.warning(
            "Job-Objekt nicht möglich (Fehler %s): Wird der Starter hart beendet, "
            "läuft die Fassung weiter",
            ctypes.get_last_error(),
        )


class Supervisor:
    """Startet die Fassung, wartet auf sie und entscheidet, wie es weitergeht."""

    def __init__(self, root, args):
        self.root = root
        self.args = args
        # z. B. --reset-password: einmal durchreichen, nichts zählen, nichts neu starten
        self.command = is_command(args)
        self.env = dict(os.environ)
        self.stop_signal = None
        self.stopped_at = 0.0
        self.terminated = False
        self.forgiven = 0
        # Name der laufenden Fassung unter Bewährung, solange die Frist läuft
        self.trial = None
        self.check_at = 0.0  # Wartezeit, ab der die Frist (wieder) geprüft wird
        self.overdue = False  # die Frist ist abgelaufen, die Fassung wird beendet

    def on_signal(self, signum, _frame=None):
        # das erste Signal gibt die Zeit vor; ein späteres SIGINT nimmt dem SIGTERM nichts weg
        if self.stop_signal is None:
            self.stopped_at = time.monotonic()
            self.stop_signal = signum
        elif signum != signal.SIGINT:
            self.stop_signal = signum

    def watch_signals(self):
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), self.on_signal)

    def environment(self, name):
        env = dict(self.env)
        env[STARTER_ENV] = self.root
        env.pop(VERSION_ENV, None)
        if name:
            env[VERSION_ENV] = name
            if not env.get(HOME_ENV):
                env[HOME_ENV] = self.root  # die Daten gehören keiner Fassung
        if not self.command:
            env.pop(PIDFILE_ENV, None)  # beendet wird der Starter, siehe write_pidfile
        return env

    def write_pidfile(self):
        """Start-/Stopp-Skripte sollen den Starter beenden, nicht die Fassung darunter."""
        path = self.env.get(PIDFILE_ENV)
        if path and not self.command:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(str(os.getpid()))

    def stop_child(self, child):
        """Strg+C hat die Fassung meist selbst von der Konsole bekommen: erst warten."""
        waited = time.monotonic() - self.stopped_at
        if waited > 2 * STOP_GRACE_S:
            child.kill()
        elif not self.terminated and (
            self.stop_signal != signal.SIGINT or waited > STOP_GRACE_S
        ):
            self.terminated = (
                True  # einmal bitten genügt, danach nur noch der harte Weg
            )
            child.terminate()

    def enforce_deadline(self, child, waited):
        """Beendet eine Fassung, die sich in der Frist nicht bestätigt hat; hart, wenn sie bleibt."""
        if self.overdue:
            if waited >= self.check_at + STOP_GRACE_S:
                LOG.error("Fassung %s endet nicht, wird hart beendet", self.trial)
                self.check_at = float("inf")  # einmal genügt
                child.kill()
        elif self.trial and waited >= self.check_at:
            pending = unconfirmed(self.root, self.trial)
            if pending is None:
                LOG.warning(
                    "Bestätigung von %s nicht prüfbar, neuer Blick in %s s",
                    self.trial,
                    RECHECK_S,
                )
                self.check_at = waited + RECHECK_S
            elif not pending:
                self.trial = None  # bestätigt: nicht weiter nachsehen
            else:
                self.overdue = True
                LOG.error(
                    "Fassung %s nach %d s nicht bestätigt, wird beendet",
                    self.trial,
                    waited,
                )
                child.terminate()

    def wait(self, child):
        waited, self.check_at = 0.0, CONFIRM_DEADLINE_S
        while True:
            try:
                return child.wait(POLL_S)
            except subprocess.TimeoutExpired:
                if self.stop_signal is not None:
                    self.stop_child(child)
                else:
                    waited += POLL_S
                    self.enforce_deadline(child, waited)

    def launch(self, name):
        """Exit-Code der Fassung; `name` None: das `app.py` neben dem Starter."""
        script = app_path(self.root, name) if name else self.fallback_script()
        try:
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
            child = subprocess.Popen(  # NOSONAR S4721: eigene Argumente, keine Shell
                [sys.executable, script, *self.args], env=self.environment(name)
            )
        except OSError:
            LOG.exception("%s lässt sich nicht starten", script)
            return 1
        return self.wait(child)

    def fallback_script(self):
        return os.path.join(self.root, APP_NAME)

    def choose(self):
        if self.command:
            return active_release(self.root, read_state(self.root)), False
        return next_release(self.root)

    def restart_requested(self, code):
        """True bei Code 75 bis 79; merkt sich den mDNS-Zähler für die nächste Fassung."""
        restarts = code - RESTART_CODE
        if self.command or not 0 <= restarts <= MAX_CARRIED_RESTARTS:
            return False
        if restarts:
            self.env[RESTARTS_ENV] = str(restarts)
        else:
            self.env.pop(RESTARTS_ENV, None)
        return True

    def stopping(self):
        """Gewolltes Ende durch ein Stopp-Signal. Ein Befehl behält seinen Code."""
        return self.stop_signal is not None and not self.command

    def may_be_stop(self, code, on_trial):
        """Kann das Ende der Fassung ein Stopp sein, dessen Signal den Starter noch erreicht?

        Durch das Signal beendet (-15, -2), oder unter Bewährung sauber beendet: Strg+C beendet
        die App mit Code 0, oft bevor der Starter das Signal bearbeitet hat.
        """
        return not self.command and (code in STOP_CODES or (on_trial and code == 0))

    def await_signal(self):
        """Gibt einem Stopp-Signal, das die Fassung vor dem Starter traf, Zeit anzukommen."""
        for _ in range(int(SIGNAL_WAIT_S / POLL_S)):
            if self.stop_signal is not None:
                return
            time.sleep(POLL_S)

    def startable(self, name):
        """False, wenn es nichts zu starten gibt; meldet den Rückgriff auf das `app.py` daneben."""
        if name:
            return True
        if not os.path.isfile(self.fallback_script()):
            LOG.error("Keine startbare Fassung in %s", self.root)
            return False
        if os.path.isdir(os.path.join(self.root, RELEASES_NAME)):
            LOG.error(
                "%s ohne vollständige Fassung, starte %s", RELEASES_NAME, APP_NAME
            )
        return True

    def supervise(self, name, on_trial):
        """Ein Start der Fassung bis zu ihrem Ende → (Exit-Code, Laufzeit)."""
        self.trial, self.overdue = name if on_trial else None, False
        started = time.monotonic()
        code = self.launch(name)
        ran = time.monotonic() - started
        if not self.overdue and self.may_be_stop(code, on_trial):
            self.await_signal()
        if on_trial and self.forgivable(code, ran):
            forgive_attempt(self.root)
        return code, ran

    def run(self):
        while not self.stopping():
            name, on_trial = self.choose()
            if not self.startable(name):
                return 1
            code, ran = self.supervise(name, on_trial)
            if self.stopping():
                break
            if not self.start_again(name, on_trial, code, ran):
                return 128 - code if code < 0 else code
        return 0  # gewolltes Ende: systemd soll nicht neu starten

    def forgivable(self, code, ran):
        """Soll der Start unter Bewährung nicht als Fehlversuch zählen?

        Ein Stopp-Signal des Starters selbst nie als Fehler. Ein Neustart auf Wunsch der Fassung
        nur nach einem gesunden Lauf und höchstens `MAX_FORGIVEN_RESTARTS`-mal.
        """
        if self.overdue:
            return False  # auch wenn inzwischen ein Stopp-Signal kam
        if self.stopping():
            return True
        restart = 0 <= code - RESTART_CODE <= MAX_CARRIED_RESTARTS
        if restart and ran >= HEALTHY_RUN_S and self.forgiven < MAX_FORGIVEN_RESTARTS:
            self.forgiven += 1
            return True
        return False

    def start_again(self, name, on_trial, code, ran):
        """Neustart auf Wunsch der Fassung, oder ein neuer Versuch unter Bewährung."""
        if self.overdue:
            return True  # ihr Code zählt nicht; der nächste Start zählt weiter oder schaltet zurück
        if self.restart_requested(code):
            if ran < HEALTHY_RUN_S:
                time.sleep(RETRY_S)
            return True
        if not (on_trial and code):
            return False
        LOG.error("Neue Fassung %s endete mit Code %s, neuer Versuch", name, code)
        time.sleep(RETRY_S)
        return True


def main(args=None, root=ROOT):
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    supervisor = Supervisor(root, sys.argv[1:] if args is None else args)
    kill_with_starter()
    supervisor.watch_signals()
    try:
        supervisor.write_pidfile()
    except OSError:
        LOG.exception("PID-Datei %s nicht schreibbar", os.environ.get(PIDFILE_ENV))
        return 1
    return supervisor.run()


if __name__ == "__main__":
    sys.exit(main())
