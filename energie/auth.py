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
import functools
import hashlib
import hmac
import logging
import re
import secrets
import threading
import time

LOG = logging.getLogger("energie")
ADMIN, USER = "admin", "user"
ROLES = (ADMIN, USER)
SESSION_S = 30 * 86400
MIN_PASSWORD, MAX_PASSWORD = 8, 128
NAME_PATTERN = re.compile(r"^[A-Za-z0-9ÄÖÜäöüß][A-Za-z0-9ÄÖÜäöüß ._-]{0,31}$")
EMERGENCY_KEY = "auth_emergency"
TOKEN_BYTES = 20
TOKEN_GROUP = 4
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
MAX_FAILURES = 5
MAX_PER_CLIENT = 20  # über alle Namen einer Gegenstelle (Durchprobieren vieler Konten)
LOCK_S = 300
MAX_TRACKED = 500
ANY = "*"  # kein gültiger Kontoname (NAME_PATTERN)
WRONG_LOGIN = "Name oder Passwort falsch"
LAST_ADMIN = "Mindestens ein Admin-Konto muss bleiben"
NO_ACCOUNT = "Konto nicht gefunden"
SETUP_DONE = "Die Ersteinrichtung ist bereits erfolgt"
NO_TOKEN = "Es ist kein Notfall-Token eingerichtet. Passwort auf dem Server zurücksetzen (README)."
HASH_KIND = "scrypt"
SCRYPT_SLOTS = threading.BoundedSemaphore(4)  # jede Prüfung braucht rund 16 MB


class AuthError(PermissionError):
    """Anmeldung oder Berechtigung fehlt; der Text geht an die Oberfläche."""


# ---------------------------------------------------------------- Hashes


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _derive(secret, salt, n, r, p):
    with SCRYPT_SLOTS:
        return hashlib.scrypt(secret.encode("utf-8"), salt=salt, n=n, r=r, p=p)


def hash_secret(secret):
    salt = secrets.token_bytes(16)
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
        expected = base64.b64decode(digest)
        found = _derive(secret, base64.b64decode(salt), int(n), int(r), int(p))
    except (ValueError, OverflowError):
        # kein Tippfehler des Nutzers: ohne Log bliebe es bei „Passwort falsch“
        LOG.exception(
            "Gespeicherte Prüfsumme eines Passworts oder Tokens ist unbrauchbar"
        )
        return False
    return hmac.compare_digest(found, expected)


def new_emergency_token():
    raw = base64.b32encode(secrets.token_bytes(TOKEN_BYTES)).decode("ascii")
    return "-".join(raw[i : i + TOKEN_GROUP] for i in range(0, len(raw), TOKEN_GROUP))


def normalize_token(token):
    """Eingabe ohne Rücksicht auf Bindestriche, Leerzeichen und Groß-/Kleinschreibung."""
    return re.sub(r"[\s-]", "", str(token or "")).upper()


def clean_name(value):
    name = str(value or "").strip()
    if not NAME_PATTERN.match(name):
        raise ValueError(
            "Name: 1 bis 32 Zeichen, Buchstaben, Ziffern, Leerzeichen und . _ -"
        )
    return name


def clean_password(value):
    password = value if isinstance(value, str) else ""
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ValueError(f"Passwort: {MIN_PASSWORD} bis {MAX_PASSWORD} Zeichen")
    try:
        password.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Passwort: ungültige Zeichen") from exc
    return password


def clean_role(value):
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
                    LOG.warning("Anmeldung gesperrt für %r", entry)
                    minutes = int((LOCK_S - (now - last)) // 60) + 1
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

    def _shrink(self, now):
        """Abgelaufene Einträge streichen (unter Lock). Reicht das nicht, fallen die ältesten
        offenen weg; gesperrte Einträge bleiben, sonst ließe sich eine Sperre durch viele
        frische Namen verdrängen."""
        fresh = {k: v for k, v in self._tries.items() if now - v[1] <= LOCK_S}
        if len(fresh) >= MAX_TRACKED:
            locked = {k: v for k, v in fresh.items() if v[0] >= self._limit(k)}
            open_ = sorted(
                (kv for kv in fresh.items() if kv[0] not in locked),
                key=lambda kv: kv[1][1],
            )
            room = max(MAX_TRACKED // 2 - len(locked), 0)
            fresh = locked | dict(open_[len(open_) - room :])
        self._tries = fresh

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
    if account is None:
        verify_secret(password, _dummy_hash())
        return False
    return verify_secret(password, account["pw"])


def _target(client, name=None):
    """Schlüssel der Sperre; ohne Name: der Notfall-Token."""
    if name is None:
        return client, None
    clean = str(name).strip().casefold()[:64]
    return client, f"name:{clean}"  # nie gleich ANY, auch nicht für den Namen "*"


# ---------------------------------------------------------------- Konten und Sitzungen


class Auth:
    def __init__(self, store, throttle=None, clock=time.time):
        self.store = store
        self.throttle = throttle or Throttle()
        self.clock = clock
        self._lock = threading.Lock()  # Konten ändern: Prüfen und Schreiben zusammen

    def setup_required(self):
        return not self.store.accounts()

    def setup(self, name, password):
        """Erstes Admin-Konto → (Sitzung, Notfall-Token). Nur solange es kein Konto gibt."""
        name, password = clean_name(name), clean_password(password)
        if not self.setup_required():
            raise AuthError(SETUP_DONE)
        token = new_emergency_token()
        pw, token_hash = hash_secret(password), hash_secret(normalize_token(token))
        with self._lock:  # gehasht wird vorher: unter dem Lock soll nichts warten
            if not self.setup_required():
                raise AuthError(SETUP_DONE)
            session, key, expires = self._new_session()
            self.store.create_first_admin(
                (name, ADMIN, pw, self._now()),
                (EMERGENCY_KEY, token_hash),
                (key, name, expires),
            )
        LOG.info("Ersteinrichtung: Admin-Konto %r angelegt", name)
        return session, token

    def login(self, name, password, client):
        key = _target(client, name or "")
        self.throttle.attempt(key)
        account = self.store.account(str(name or "").strip())
        if not _password_ok(str(password or ""), account):
            LOG.warning("Anmeldung fehlgeschlagen für %r von %s", key[1], client)
            raise AuthError(WRONG_LOGIN)
        self.throttle.success(key)
        return self._start_session(account["name"])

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
        self._confirm(name, old, client)
        pw = hash_secret(clean_password(new))
        self.store.set_password(name, pw, keep=_session_key(session))

    # ------------------------------------------------------------ Verwaltung (Admin)

    def users(self):
        return self.store.accounts()

    def add_user(self, name, role, password):
        name, role = clean_name(name), clean_role(role)
        password = clean_password(password)
        with self._lock:
            if self.store.account(name) is not None:
                raise ValueError("Diesen Namen gibt es schon")
            self.store.add_account(name, role, hash_secret(password), self._now())
        LOG.info("Konto %r angelegt (%s)", name, role)

    def reset_password(self, name, password):
        """Passwort eines Kontos neu setzen; dessen Sitzungen enden."""
        pw = hash_secret(clean_password(password))
        with self._lock:
            account = self._existing(name)
            self.store.set_password(account["name"], pw)
        LOG.info("Passwort von %r zurückgesetzt", account["name"])

    def set_role(self, name, role):
        role = clean_role(role)
        with self._lock:
            account = self._existing(name)
            if role != ADMIN:
                self._keep_one_admin(account)
            self.store.set_account_role(account["name"], role)
        LOG.info("Berechtigung von %r: %s", account["name"], role)

    def delete_user(self, name, acting):
        with self._lock:
            account = self._existing(name)
            if account["name"].casefold() == str(acting).casefold():
                raise ValueError("Das eigene Konto kann nicht gelöscht werden")
            self._keep_one_admin(account)
            self.store.delete_account(account["name"])
        LOG.info("Konto %r gelöscht", account["name"])

    def renew_emergency_token(self, name, password, client):
        """Neuer Notfall-Token (der alte wird ungültig); verlangt das eigene Passwort."""
        self._confirm(name, password, client)
        token = new_emergency_token()
        self.store.set_setting(EMERGENCY_KEY, hash_secret(normalize_token(token)))
        LOG.info("Neuer Notfall-Token, erzeugt von %r", name)
        return token

    def has_emergency_token(self):
        return bool(self.store.setting(EMERGENCY_KEY))

    # ------------------------------------------------------------ Notfall

    def emergency_reset(self, token, name, password, client):
        """Mit dem Notfall-Token ein Admin-Passwort setzen (Konto wird bei Bedarf angelegt)."""
        if not self.has_emergency_token():
            raise AuthError(NO_TOKEN)
        key = _target(client)
        self.throttle.attempt(key)
        stored = self.store.setting(EMERGENCY_KEY)
        if not verify_secret(normalize_token(token), stored):
            LOG.warning("Falscher Notfall-Token von %s", client)
            raise AuthError("Notfall-Token falsch")
        self.throttle.success(key)
        saved = self.make_admin(name, password)
        LOG.warning("Notfall-Token benutzt von %s: %r ist Administrator", client, saved)
        return self._start_session(saved)

    def make_admin(self, name, password):
        """Konto als Admin mit neuem Passwort anlegen oder zurücksetzen → Name."""
        name, password = clean_name(name), clean_password(password)
        pw = hash_secret(password)
        with self._lock:
            account = self.store.account(name)
            if account is None:
                self.store.add_account(name, ADMIN, pw, self._now())
                return name
            self.store.set_password(account["name"], pw, role=ADMIN)
        return account["name"]

    # ------------------------------------------------------------ intern

    def _now(self):
        return int(self.clock())

    def _new_session(self):
        """(Sitzung für das Cookie, gespeicherter Schlüssel, Ablaufzeit)"""
        session = secrets.token_urlsafe(32)
        return session, _session_key(session), self._now() + SESSION_S

    def _start_session(self, name):
        session, key, expires = self._new_session()
        self.store.purge_sessions(self._now())
        self.store.add_session(key, name, expires)
        return session

    def _confirm(self, name, password, client):
        key = _target(client, name)
        self.throttle.attempt(key)
        account = self.store.account(name)
        if not _password_ok(str(password or ""), account):
            LOG.warning(
                "Passwortbestätigung fehlgeschlagen für %r von %s", name, client
            )
            raise AuthError("Aktuelles Passwort falsch")
        self.throttle.success(key)

    def _existing(self, name):
        account = self.store.account(str(name or "").strip())
        if account is None:
            raise ValueError(NO_ACCOUNT)
        return account

    def _keep_one_admin(self, account):
        admins = [a for a in self.store.accounts() if a["role"] == ADMIN]
        if account["role"] == ADMIN and len(admins) <= 1:
            raise ValueError(LAST_ADMIN)
