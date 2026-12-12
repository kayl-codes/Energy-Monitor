# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Konten, Anmeldung und Notfall-Token.

Zwei Berechtigungsstufen: `admin` (alles) und `user` (ansehen und exportieren). Passwörter und
der Notfall-Token werden nur als scrypt-Hash gespeichert. Sitzungen stehen in der Datenbank
(nur als Hash), damit ein Neustart niemanden abmeldet.

Der Notfall-Token entsteht beim Anlegen des ersten Admin-Kontos und wird genau einmal gezeigt.
Mit ihm lässt sich ein Admin-Passwort neu setzen, wenn es verloren ging. Er hat 160 Bit
Zufall und eignet sich damit später auch als Schlüsselmaterial für eine Datenbank-Verschlüsselung.
"""

import base64
import contextlib
import functools
import hashlib
import hmac
import logging
import math
import re
import secrets
import sqlite3
import threading
import time

from .access import DEFAULT_FLAGS, clean_access, clean_flags
from .i18n import fmt, tr

LOG = logging.getLogger("energie")
ADMIN, MANAGER, USER = "admin", "manager", "user"
ROLES = (ADMIN, MANAGER, USER)
ADMIN_NEEDED = "Dafür sind Administrator-Rechte nötig"
SESSION_S = 30 * 86400
MIN_PASSWORD, MAX_PASSWORD = 8, 128
NAME_PATTERN = re.compile(r"^[A-Za-z0-9ÄÖÜäöüß][A-Za-z0-9ÄÖÜäöüß ._-]{0,31}$")
EMERGENCY_KEY = "auth_emergency"
TOKEN_BYTES = 20
TOKEN_GROUP = 4
MAX_TOKEN = 64  # der erzeugte Token hat 32 Zeichen; Längeres kann nie passen
# 16 Zeichen (80 Bit): Auch viele Gegenstellen zusammen kommen nicht durch Raten ans Ziel, ohne
# dass eine einzelne die Einrichtungsseite für alle sperren kann. Wird einmal aus dem Protokoll
# kopiert; die Sperre je Gegenstelle bremst zusätzlich.
SETUP_CODE_BYTES = 10
SETUP_KEY = "setup"  # Ziel der Sperre; kein Kontoname (die haben das Präfix "name:")
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
SALT_BYTES, DIGEST_BYTES = 16, 64  # DIGEST_BYTES: Standardlänge von hashlib.scrypt
MAX_FAILURES = 5
MAX_PER_CLIENT = 20  # über alle Namen einer Gegenstelle (Durchprobieren vieler Konten)
LOCK_S = 300
MAX_TRACKED = 500
ANY = "*"  # kein gültiger Kontoname (NAME_PATTERN)
WRONG_LOGIN = "Name oder Passwort falsch"
LAST_ADMIN = "Mindestens ein Admin-Konto muss bleiben"
NO_ACCOUNT = "Konto nicht gefunden"
SETUP_DONE = "Die Ersteinrichtung ist bereits erfolgt"
WRONG_SETUP_CODE = "Einrichtungscode falsch (steht im Protokoll des Servers)"
NO_TOKEN = "Es ist kein Notfall-Token eingerichtet. Passwort auf dem Server zurücksetzen (README)."
HASH_KIND = "scrypt"
SCRYPT_SLOT_COUNT = 4
SCRYPT_SLOTS = threading.BoundedSemaphore(
    SCRYPT_SLOT_COUNT
)  # jede Prüfung braucht rund 16 MB
SCRYPT_WAIT_S = 5  # so lange wartet eine Anfrage auf einen freien Platz
BUSY = "Der Server ist gerade ausgelastet, bitte gleich noch einmal versuchen"
UNAVAILABLE = "Die Passwortprüfung ist auf diesem Server nicht möglich"
CHANGED = "Das Konto wurde inzwischen geändert, bitte erneut versuchen"


class AuthError(PermissionError):
    """Anmeldung oder Berechtigung fehlt; der Text geht an die Oberfläche."""


class Busy(AuthError):
    """Alle Prüfplätze sind belegt: nichts wurde geprüft, ein neuer Versuch ist später möglich."""


class HashUnavailable(RuntimeError):
    """scrypt selbst scheitert (z. B. Speichergrenze von OpenSSL): Umgebung, nichts wurde geprüft."""


# ---------------------------------------------------------------- Hashes


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _derive(secret, salt, n, r, p):
    data = secret.encode(
        "utf-8"
    )  # vor dem try: ein Surrogat ist Eingabe, keine Umgebung
    if not SCRYPT_SLOTS.acquire(timeout=SCRYPT_WAIT_S):
        LOG.warning("Kein Prüfplatz für ein Passwort frei (nach %s s)", SCRYPT_WAIT_S)
        raise Busy(BUSY)  # nicht beliebig viele Anfragen hier aufstauen
    try:
        return hashlib.scrypt(data, salt=salt, n=n, r=r, p=p)
    except (ValueError, MemoryError) as exc:
        # Speichergrenze von OpenSSL oder kein freier Speicher: Umgebung, keine Eingabe
        raise HashUnavailable(UNAVAILABLE) from exc
    finally:
        SCRYPT_SLOTS.release()


def hash_secret(secret):
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _derive(secret, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"{HASH_KIND}${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_secret(secret, stored):
    if not stored:
        return False
    try:
        secret.encode("utf-8")
    except UnicodeEncodeError:
        return False  # Eingabe mit einzelnem Surrogat: kann nie passen, ist aber kein Defekt
    try:
        kind, n, r, p, salt, digest = str(stored).split("$")
        if kind != HASH_KIND:
            raise ValueError("unbekanntes Verfahren")
        if (int(n), int(r), int(p)) != (SCRYPT_N, SCRYPT_R, SCRYPT_P):
            raise ValueError(
                "nicht unterstützte Kostenparameter"
            )  # kein beliebiger Aufwand
        expected = base64.b64decode(digest)
        salt = base64.b64decode(salt)
        if (len(salt), len(expected)) != (SALT_BYTES, DIGEST_BYTES):
            raise ValueError("unerwartete Länge von Salz oder Prüfsumme")
    except (
        ValueError,
        OverflowError,
        TypeError,  # Python 3.10 meldet ein zu großes r so (neuere: OverflowError)
    ):
        # kein Tippfehler des Nutzers: ohne Log bliebe es bei „Passwort falsch“
        LOG.exception(
            "Gespeicherte Prüfsumme eines Passworts oder Tokens ist unbrauchbar"
        )
        return False
    # die Kosten sind oben auf die festen Werte geprüft; ein Fehler von scrypt selbst
    # (Speichergrenze, kein freier Platz) ist kein Defekt der Prüfsumme und läuft durch
    found = _derive(secret, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return hmac.compare_digest(found, expected)


def new_emergency_token():
    raw = base64.b32encode(secrets.token_bytes(TOKEN_BYTES)).decode("ascii")
    return "-".join(raw[i : i + TOKEN_GROUP] for i in range(0, len(raw), TOKEN_GROUP))


def new_setup_code():
    raw = base64.b32encode(secrets.token_bytes(SETUP_CODE_BYTES)).decode("ascii")
    return "-".join(raw[i : i + TOKEN_GROUP] for i in range(0, len(raw), TOKEN_GROUP))


def normalize_token(token, label="Notfall-Token"):
    """Eingabe ohne Rücksicht auf Bindestriche, Leerzeichen und Groß-/Kleinschreibung."""
    _expect_text(token, label)
    return re.sub(r"[\s-]", "", token or "").upper()


def _expect_text(value, label):
    """Fehlt das Feld (None), meldet die Prüfung danach Länge bzw. Zeichen; ein falscher Typ ist
    ein TypeError, Text mit einzelnem Surrogat (nicht speicherbar) ein ValueError."""
    if value is None:
        return
    if not isinstance(value, str):
        raise TypeError(fmt("{}: Text erwartet", tr(label)))
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(fmt("{}: ungültige Zeichen", tr(label))) from exc


def clean_name(value):
    _expect_text(value, "Name")
    name = (value or "").strip()
    if not NAME_PATTERN.match(name):
        raise ValueError(
            "Name: 1 bis 32 Zeichen, Buchstaben, Ziffern, Leerzeichen und . _ -"
        )
    return name


def clean_password(value):
    _expect_text(value, "Passwort")
    password = value or ""
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ValueError(f"Passwort: {MIN_PASSWORD} bis {MAX_PASSWORD} Zeichen")
    return password


def _may_manage(actor, *roles):
    """Ein Manager ändert keine Administratoren und macht niemanden zum Administrator.

    actor: Rolle des angemeldeten Kontos; None heißt: die Prüfung läuft ohne Konto (z. B. Setup).
    """
    if actor == MANAGER and ADMIN in roles:
        raise PermissionError(ADMIN_NEEDED)


def _text(value, label):
    """Text oder leer, wenn das Feld fehlt; ein falscher Typ ist ein TypeError."""
    _expect_text(value, label)
    return value or ""


def clean_role(value):
    _expect_text(value, "Berechtigung")
    if value not in ROLES:
        raise ValueError("Unbekannte Berechtigungsstufe")
    return value


def _session_key(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- Schutz gegen Durchprobieren


class Throttle:
    """Sperrt nach mehreren Fehlversuchen für einige Minuten, je Gegenstelle und Ziel.

    Ein Erfolg bei einem Konto setzt nur dessen Zähler zurück, sonst ließe sich ein fremdes
    Passwort im Wechsel mit der eigenen Anmeldung beliebig oft raten.
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._tries = {}  # (Gegenstelle, Ziel) -> (Anzahl, Zeitpunkt des letzten Versuchs)

    def attempt(self, key):
        """Versuch zählen, bevor geprüft wird: so zählen auch gleichzeitige Anfragen.

        Gezählt wird je (Gegenstelle, Ziel) und zusätzlich je Gegenstelle über alle Ziele.
        """
        with self._lock:
            now = self.clock()
            if len(self._tries) >= MAX_TRACKED:
                self._shrink(now)
            wanted = [(key, MAX_FAILURES), ((key[0], ANY), MAX_PER_CLIENT)]
            for entry, limit in wanted:  # erst alle prüfen, dann zählen
                count, last = self._current(entry, now)
                if count >= limit:
                    # nur die Gegenstelle: der Name im Schlüssel kann ein Passwort sein
                    LOG.warning("Anmeldung gesperrt für Gegenstelle %s", entry[0])
                    minutes = max(1, math.ceil((LOCK_S - (now - last)) / 60))
                    raise AuthError(
                        f"Zu viele Fehlversuche, bitte {minutes} min warten"
                    )
            for entry, _limit in wanted:
                self._tries[entry] = (self._current(entry, now)[0] + 1, now)

    def _current(self, entry, now):
        count, last = self._tries.get(entry, (0, now))
        return (0, now) if now - last > LOCK_S else (count, last)

    @staticmethod
    def _limit(entry):
        return MAX_PER_CLIENT if entry[1] == ANY else MAX_FAILURES

    @staticmethod
    def _newest(items, keep):
        return dict(sorted(items, key=lambda kv: kv[1][1])[-keep:])

    def _shrink(self, now):
        """Abgelaufene Einträge streichen (unter Lock). Reicht das nicht, behalten Sperren und
        offene Zähler je die neuere Hälfte: Die Tabelle bleibt begrenzt, viele frische Namen
        verdrängen weder alle Sperren noch die Zähler einer Gegenstelle auf einen Schlag."""
        fresh = {k: v for k, v in self._tries.items() if now - v[1] <= LOCK_S}
        if len(fresh) >= MAX_TRACKED:
            half = MAX_TRACKED // 2
            locked = [kv for kv in fresh.items() if kv[1][0] >= self._limit(kv[0])]
            counting = [kv for kv in fresh.items() if kv[1][0] < self._limit(kv[0])]
            fresh = self._newest(locked, half) | self._newest(counting, half)
        self._tries = fresh

    def refund(self, key):
        """Einen Versuch zurücknehmen, der nie geprüft wurde (Server ausgelastet)."""
        with self._lock:
            for entry in (key, (key[0], ANY)):
                count, last = self._tries.get(entry, (0, 0.0))
                if count > 1:
                    self._tries[entry] = (count - 1, last)
                else:
                    self._tries.pop(entry, None)

    def success(self, key):
        """Erfolg: nur der Zähler dieses Ziels fällt weg, der der Gegenstelle um eins."""
        with self._lock:
            self._tries.pop(key, None)
            any_key = (key[0], ANY)
            count, last = self._tries.get(any_key, (0, 0.0))
            if count > 1:
                self._tries[any_key] = (count - 1, last)
            else:
                self._tries.pop(any_key, None)


@functools.cache
def _dummy_hash():
    return hash_secret("kein-konto")


def _password_ok(password, account):
    """Prüft ein Passwort; ohne Konto gegen eine Attrappe, damit die Antwortzeit nichts verrät."""
    if len(password) > MAX_PASSWORD:
        return False  # so langes kann nie gespeichert worden sein: kein Prüfplatz dafür
    if account is None:
        verify_secret(password, _dummy_hash())
        return False
    return verify_secret(password, account["pw"])


def _fold(name):
    """Namen vergleichen wie die Datenbank (NOCASE): nur ASCII-Buchstaben sind gleich groß."""
    return "".join(c.lower() if c.isascii() else c for c in str(name).strip())


def _target(client, name=None):
    """Schlüssel der Sperre; ohne Name: der Notfall-Token."""
    if name is None:
        return client, None
    folded = _fold(name)[:64]
    return client, f"name:{folded}"  # nie gleich ANY, auch nicht für den Namen "*"


# ---------------------------------------------------------------- Konten und Sitzungen


class Auth:
    def __init__(self, store, throttle=None, clock=time.time):
        self.store = store
        self.throttle = throttle or Throttle()
        self.clock = clock
        self._lock = threading.Lock()  # Konten ändern: Prüfen und Schreiben zusammen
        self._setup_code = None
        # jetzt statt bei der ersten Anmeldung (sonst verrät die Zeit ein Konto); scheitert
        # scrypt hier, startet der Server nicht, statt später jede Anmeldung abzulehnen
        _dummy_hash()

    def setup_required(self):
        return not self.store.accounts()

    @property
    def setup_code(self):
        """Einrichtungscode, solange es kein Konto gibt, sonst None. Er lebt nur im Speicher und
        ist nach jedem Start neu: wer ihn kennt, hat Zugriff auf den Server selbst (Protokoll)."""
        with self._lock:
            if not self.setup_required():
                self._setup_code = None
            elif self._setup_code is None:
                self._setup_code = new_setup_code()
            return self._setup_code

    def _forget_setup_code(self):
        """Es gibt ein Konto: der Code ist verbraucht. Wird die Kontentabelle später ohne
        Neustart leer, gilt der alte, schon im Protokoll genannte Code nicht wieder."""
        with self._lock:
            self._setup_code = None

    def setup(self, name, password, code, client):
        """Erstes Admin-Konto → (Sitzung, Notfall-Token). Nur solange es kein Konto gibt und nur
        mit dem Einrichtungscode aus dem Protokoll des Servers."""
        name, password = clean_name(name), clean_password(password)
        given = normalize_token(code, "Einrichtungscode")
        if not self.setup_required():
            self._forget_setup_code()  # auch ein anderer Prozess kann das Konto angelegt haben
            raise AuthError(SETUP_DONE)
        tries = (client, SETUP_KEY)
        self.throttle.attempt(tries)
        with self._refund_if_unchecked(
            tries
        ):  # Datenbankfehler: nichts geprüft, nicht zählen
            wanted = self.setup_code
        if wanted is None:  # inzwischen eingerichtet: kein Fehlversuch
            self.throttle.refund(tries)
            raise AuthError(SETUP_DONE)
        # beide Seiten als Bytes: compare_digest verträgt bei Text nur ASCII
        if not hmac.compare_digest(
            given.encode("utf-8"), normalize_token(wanted).encode("utf-8")
        ):
            if not self.setup_required():  # ein anderer Aufruf war inzwischen schneller
                self._forget_setup_code()
                self.throttle.refund(tries)
                raise AuthError(SETUP_DONE)
            LOG.warning("Falscher Einrichtungscode von %s", client)
            raise AuthError(WRONG_SETUP_CODE)
        self.throttle.success(tries)
        token = new_emergency_token()
        pw, token_hash = hash_secret(password), hash_secret(normalize_token(token))
        with self._lock:  # gehasht wird vorher: unter dem Lock soll nichts warten
            if not self.setup_required():
                self._setup_code = None  # verbraucht, siehe unten
                raise AuthError(SETUP_DONE)
            session, key, expires = self._new_session()
            if not self.store.create_first_admin(
                (name, ADMIN, pw, self._now()),
                (EMERGENCY_KEY, token_hash),
                (key, name, expires),
            ):
                self._setup_code = None  # ein anderer Prozess war schneller: verbraucht
                raise AuthError(SETUP_DONE)
            # verbraucht: wird die Kontentabelle später ohne Neustart leer, gilt er nicht wieder
            # (ein neuer Code steht dann nicht im Protokoll: erst der nächste Start nennt ihn)
            self._setup_code = None
        LOG.info("Ersteinrichtung: Admin-Konto %r angelegt", name)
        return session, token

    def login(self, name, password, client):
        name, password = _text(name, "Name"), _text(password, "Passwort")
        key = _target(client, name)
        self.throttle.attempt(key)
        with self._refund_if_unchecked(key):
            account = self.store.account(name.strip())
            valid = _password_ok(password, account)
        if not valid:
            # nur bestehende Konten beim Namen nennen: ein ins Namensfeld getipptes
            # Passwort erfüllt oft das Namensmuster und darf nicht im Log stehen
            shown = account["name"] if account else f"<{len(name)} Zeichen>"
            LOG.warning("Anmeldung fehlgeschlagen für %r von %s", shown, client)
            raise AuthError(WRONG_LOGIN)
        self.throttle.success(key)
        return self._start_session(account["name"], account["pw"])

    def logout(self, session):
        if session:
            self.store.delete_session(_session_key(session))

    def user_for(self, session):
        """{name, role} zur Sitzung oder None."""
        if not session:
            return None
        return self.store.session_account(_session_key(session), self._now())

    def change_password(self, name, old, new, session, client):
        """Eigenes Passwort ändern; alle anderen Sitzungen des Kontos enden."""
        clean_password(new)  # Eingabefehler vor der Prüfung des alten Passworts melden
        account = self._confirm(name, old, client)
        pw = hash_secret(clean_password(new))
        # nur, wenn das Passwort seit der Prüfung gleich blieb (auch gegen den Reset auf dem Server)
        if not self.store.set_password(
            name, pw, keep=_session_key(session), expected=account["pw"]
        ):
            raise AuthError(CHANGED)

    # ------------------------------------------------------------ Verwaltung (Admin)

    def users(self):
        return self.store.accounts()

    def add_user(self, name, role, password, actor=None):
        name, role = clean_name(name), clean_role(role)
        _may_manage(actor, role)
        pw = hash_secret(clean_password(password))  # gehasht wird vor dem Lock
        # Benutzer sehen nach dem Anlegen nichts, bis ihnen Kreise freigegeben werden
        access = [] if role == USER else None
        with self._lock:
            if self.store.account(name) is not None:
                raise ValueError("Diesen Namen gibt es schon")
            self.store.add_account(
                name, role, pw, self._now(), access=access, flags=DEFAULT_FLAGS
            )
        LOG.info("Konto %r angelegt (%s)", name, role)

    def reset_password(self, name, password, actor=None):
        """Passwort eines Kontos neu setzen; dessen Sitzungen enden."""
        pw = hash_secret(clean_password(password))
        with self._lock:
            account = self._existing(name)
            _may_manage(actor, account["role"])
            if not self.store.set_password(account["name"], pw):
                raise ValueError(NO_ACCOUNT)  # im Spalt gelöscht
        LOG.info("Passwort von %r zurückgesetzt", account["name"])

    def set_role(self, name, role, actor=None):
        role = clean_role(role)
        with self._lock:
            account = self._existing(name)
            _may_manage(actor, account["role"], role)
            if not self.store.set_account_role(account["name"], role):
                raise self._unchanged(account["name"])
        LOG.info("Berechtigung von %r: %s", account["name"], role)

    def set_access(self, name, access, flags, known, actor=None):
        """Freigegebene Kreise und Freigaben eines Benutzerkontos."""
        if access is None:  # fehlende Angabe darf nicht "alle Kreise" heißen
            raise TypeError("Zugriff muss eine Liste von Kreisen sein")
        access = clean_access(access, known)
        flags = clean_flags(flags)
        with self._lock:
            account = self._existing(name)
            _may_manage(actor, account["role"])
            if account["role"] != USER:
                raise ValueError("Der Zugriff gilt nur für Benutzer")
            if not self.store.set_account_access(account["name"], access, flags):
                raise ValueError(NO_ACCOUNT)
        LOG.info("Zugriff von %r: %d Kreise", account["name"], len(access or []))

    def delete_user(self, name, acting, actor=None):
        with self._lock:
            account = self._existing(name)
            if _fold(account["name"]) == _fold(acting):
                raise ValueError("Das eigene Konto kann nicht gelöscht werden")
            _may_manage(actor, account["role"])
            if not self.store.delete_account(account["name"]):
                raise self._unchanged(account["name"])
        LOG.info("Konto %r gelöscht", account["name"])

    def renew_emergency_token(self, name, password, client):
        """Neuer Notfall-Token (der alte wird ungültig); verlangt das eigene Passwort."""
        # vor der Prüfung gelesen: von zwei gleichzeitigen Erneuerungen gewinnt nur eine,
        # sonst könnte eine Oberfläche den schon wieder ungültigen Token anzeigen
        previous = self.store.setting(EMERGENCY_KEY)
        account = self._confirm(name, password, client)
        token = new_emergency_token()
        token_hash = hash_secret(normalize_token(token))
        with (
            self._lock
        ):  # gegen einen Notfall-Reset mit dem alten Token (liest ihn unter dem Lock)
            # nur, wenn Token und Passwort gleich blieben (auch gegen den Server-Reset)
            if not self.store.replace_setting_if_password(
                EMERGENCY_KEY, token_hash, previous, account["name"], account["pw"]
            ):
                raise AuthError(CHANGED)
        LOG.info("Neuer Notfall-Token, erzeugt von %r", name)
        return token

    def has_emergency_token(self):
        return bool(self.store.setting(EMERGENCY_KEY))

    # ------------------------------------------------------------ Notfall

    def emergency_reset(self, token, name, password, client):
        """Mit dem Notfall-Token ein Admin-Passwort setzen (Konto wird bei Bedarf angelegt)."""
        if not self.has_emergency_token():
            raise AuthError(NO_TOKEN)
        token = normalize_token(
            token
        )  # falscher Typ: TypeError, bevor ein Versuch zählt
        # Eingabefehler vor der Prüfung melden
        clean_name(name)
        clean_password(password)
        key = _target(client)
        self.throttle.attempt(key)
        with self._refund_if_unchecked(key):
            stored = self.store.setting(EMERGENCY_KEY)
            valid = len(token) <= MAX_TOKEN and verify_secret(token, stored)
        if not valid:
            LOG.warning("Falscher Notfall-Token von %s", client)
            raise AuthError("Notfall-Token falsch")
        self.throttle.success(key)
        name, pw = self._admin_entry(name, password)
        with self._lock:  # der Token darf seit der Prüfung nicht erneuert worden sein
            if self.store.setting(EMERGENCY_KEY) != stored:
                raise AuthError(CHANGED)
            saved = self._save_admin(name, pw)
            # sofort loggen: das Passwort gilt ab hier, auch wenn die Sitzung scheitert
            LOG.warning(
                "Notfall-Token benutzt von %s: %r ist Administrator", client, saved
            )
            # die Sitzung nur, solange der Reset nicht überholt wird
            return self._start_session(saved, pw)

    def make_admin(self, name, password):
        """Konto als Admin mit neuem Passwort anlegen oder zurücksetzen → Name."""
        name, pw = self._admin_entry(name, password)
        with self._lock:
            return self._save_admin(name, pw)

    @staticmethod
    def _admin_entry(name, password):
        name, password = clean_name(name), clean_password(password)
        return name, hash_secret(password)

    def _save_admin(self, name, pw):
        """Unter dem Lock: Konto anlegen oder zurücksetzen → Name."""
        account = self.store.account(name)
        if account is not None and self.store.set_password(
            account["name"], pw, role=ADMIN
        ):
            return account["name"]
        self.store.add_account(name, ADMIN, pw, self._now())  # fehlt oder eben gelöscht
        return name

    # ------------------------------------------------------------ intern

    def _now(self):
        return int(self.clock())

    def _new_session(self):
        """(Sitzung für das Cookie, gespeicherter Schlüssel, Ablaufzeit)"""
        session = secrets.token_urlsafe(32)
        return session, _session_key(session), self._now() + SESSION_S

    def _start_session(self, name, pw=None):
        """Mit `pw` nur, solange das Konto noch dieses Passwort hat (Reset im Lauf)."""
        session, key, expires = self._new_session()
        self.store.purge_sessions(self._now())
        if not self.store.add_session(key, name, expires, pw):
            raise AuthError(CHANGED)
        return session

    def _confirm(self, name, password, client):
        password = _text(password, "Passwort")
        key = _target(client, name)
        self.throttle.attempt(key)
        with self._refund_if_unchecked(key):
            account = self.store.account(name)
            valid = _password_ok(password, account)
        if not valid:
            LOG.warning(
                "Passwortbestätigung fehlgeschlagen für %r von %s", name, client
            )
            raise AuthError("Aktuelles Passwort falsch")
        self.throttle.success(key)
        return account

    @contextlib.contextmanager
    def _refund_if_unchecked(self, key):
        """Eine Prüfung, die an Prüfplatz, Hash-Verfahren oder Datenbank scheitert, zählt nicht."""
        try:
            yield
        except (Busy, HashUnavailable, sqlite3.Error):
            self.throttle.refund(key)
            raise

    def _existing(self, name):
        account = self.store.account(_text(name, "Name").strip())
        if account is None:
            raise ValueError(NO_ACCOUNT)
        return account

    def _unchanged(self, name):
        """Der Fehler dazu, dass die Datenbank ein Konto nicht geändert oder gelöscht hat."""
        return ValueError(LAST_ADMIN if self.store.account(name) else NO_ACCOUNT)
