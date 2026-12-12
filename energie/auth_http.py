# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Anmeldung über HTTP: wer darf welche Adresse, Sitzungs-Cookie und die Anmelde-Endpunkte.

Grundsatz: Alles unter `/api/` braucht ein Admin-Konto, außer es steht in einer der Listen.
Eine neue Route ist damit ohne weiteres Zutun geschützt. Manager dürfen zusätzlich die Listen
in `MANAGER_GET` und `MANAGER_POST` (Einrichtung, Alarm-Schwellen, Push, Konten).
"""

import functools
import ipaddress
import logging
import threading
from urllib.parse import urlparse

from . import i18n
from .auth import ADMIN, MANAGER, SESSION_S, AuthError

LOG = logging.getLogger("energie")

# ohne Anmeldung erreichbar (/api/ingest prüft sein eigenes Geheimnis)
PUBLIC_GET = frozenset({"/api/health", "/api/auth"})
PUBLIC_POST = frozenset(
    {
        "/api/auth/setup",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/emergency",
        "/api/ingest",
    }
)
# für jedes angemeldete Konto
USER_GET = frozenset(
    {
        "/api/summary",
        "/api/series",
        "/api/ui",
        "/api/alarms",
        "/api/about",
        "/api/system",
        "/api/export.csv",
    }
)
USER_POST = frozenset({"/api/ui", "/api/auth/password"})
# Manager: Kreise, Gruppen, Preise, Alarm-Schwellen, Push und Konten (nicht Konnektoren,
# Quellen, System, Sicherung, Update, Notfall-Token)
USERS_PATH = "/api/auth/users"
MANAGER_GET = frozenset(
    {"/api/push", "/api/alarm-settings", USERS_PATH, "/api/export.csv"}
)
MANAGER_POST = frozenset(
    {
        "/api/channel",
        "/api/group",
        "/api/group/delete",
        "/api/price",
        "/api/price/delete",
        "/api/push",
        "/api/push/test",
        "/api/alarm-settings",
        USERS_PATH,
        "/api/auth/users/password",
        "/api/auth/users/role",
        "/api/auth/users/access",
        "/api/auth/users/delete",
    }
)
# Antworten, von denen Benutzerkonten nur diese Felder sehen (der Kalender braucht das Bundesland)
USER_FIELDS = {"/api/system": ("holiday_state",)}

LOGIN_NEEDED = "Anmeldung erforderlich"
ADMIN_NEEDED = "Dafür sind Administrator-Rechte nötig"
FOREIGN_ORIGIN = "Anfrage von einer fremden Seite abgelehnt"


def refusal(method, path, user):
    """None, wenn erlaubt; sonst (HTTP-Status, Meldung)."""
    public, open_to_users = (
        (PUBLIC_GET, USER_GET) if method == "GET" else (PUBLIC_POST, USER_POST)
    )
    if path in public:
        return None
    if user is None:
        return 401, LOGIN_NEEDED
    if path in open_to_users or user["role"] == ADMIN:
        return None
    manager_paths = MANAGER_GET if method == "GET" else MANAGER_POST
    if user["role"] == MANAGER and path in manager_paths:
        return None
    return 403, ADMIN_NEEDED


def visible_to(user, path, answer):
    """Die Antwort, gekürzt auf das, was dieses Konto sehen darf."""
    fields = USER_FIELDS.get(path)
    if fields is None or user["role"] == ADMIN:
        return answer
    return {key: answer[key] for key in fields}


DEFAULT_PORTS = {"http": ":80", "https": ":443"}


def _authority(text, scheme):
    """Rechner und Port ohne Groß-/Kleinschreibung und ohne den Standardport des Schemas."""
    text = text.lower()
    port = DEFAULT_PORTS.get(scheme, "")
    return text[: -len(port)] if port and text.endswith(port) else text


def foreign_origin(headers):
    """True, wenn der Browser die Anfrage von einer anderen Seite aus schickt.

    Hinter einem Proxy (z. B. `tailscale serve`) kann der Host-Kopf die Adresse des Servers
    tragen; dann zählt der Name, den der Proxy in X-Forwarded-Host mitgibt. Eine fremde Seite
    kann diesen Kopf nicht setzen: der Browser verlangt dafür eine CORS-Vorabfrage, die der
    Server nicht beantwortet. Meldet der Proxy https, gilt auch nur ein https-Origin; sonst kennt
    der Server das Schema des Browsers nicht und vergleicht nur Rechner und Port.
    """
    origin = headers.get("Origin")
    if not origin:
        return False
    # mehrere Proxys hintereinander tragen eine Liste ein
    forwarded = headers.get("X-Forwarded-Host", "").split(",")
    own = {headers.get("Host", ""), *(name.strip() for name in forwarded)} - {""}
    try:
        parts = urlparse(origin)
        # ohne Host oder ohne Rechner im Origin („null“) gibt es nichts zu vergleichen
        if not own or not parts.netloc:
            return True
        # meldet der Proxy https, kann nur eine https-Seite dieselbe Herkunft sein
        if is_https(headers) and parts.scheme != "https":
            return True
        mine = {_authority(name, parts.scheme) for name in own}
        return _authority(parts.netloc, parts.scheme) not in mine
    except ValueError:  # etwa „http://[“: unlesbar, also nicht von dieser Seite
        return True


def cookie_name(port):
    # Cookies gelten je Rechner, nicht je Port: mehrere Instanzen brauchen eigene Namen
    return f"em_session_{port}"


def read_session(headers, port):
    # selbst zerlegen: SimpleCookie verwirft alles, wenn ein fremdes Cookie desselben
    # Rechners nicht seinen Regeln folgt, und die Anmeldung ginge dann still verloren
    wanted = cookie_name(port)
    for part in headers.get("Cookie", "").split(";"):
        name, _sep, value = part.strip().partition("=")
        if name == wanted and value:
            return value
    return None


def _is_loopback(peer):
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    # IPv4 in IPv6 (::ffff:127.0.0.1) gilt erst ab Python 3.13 als Loopback, vorher nur ::1
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def _plain_address(text):
    """Adresse in einer einzigen Schreibweise: IPv4 in IPv6 als IPv4, ohne Zonen-Kennung."""
    ip = ipaddress.ip_address(text)
    if ip.version == 6:
        ip = ip.ipv4_mapped or ipaddress.IPv6Address(int(ip))  # zweites: ohne Zone
    return str(ip)


# `functools.cache` sperrt nicht: Gleichzeitige erste Aufrufe liefen alle in die Funktion.
_HINT_LOCK = threading.Lock()


@functools.cache
def _hint_unused_proxy():
    """Einmal je Start: Ein Proxy meldet Geräteadressen, die Einstellung dafür ist aus."""
    LOG.warning(
        "Anfragen über einen Proxy auf diesem Rechner: Die Sperre nach Fehlversuchen gilt für "
        "alle Geräte hinter ihm gemeinsam. Je Gerät zählt sie mit dem Schalter in den "
        "Einstellungen (Reiter System), aber nur wenn der Proxy den Kopf selbst setzt oder "
        "anhängt, nicht wenn er ihn unverändert durchreicht (README)"
    )


def client_address(peer, headers, *, trust_proxy):
    """Adresse des Geräts für die Sperre nach Fehlversuchen.

    `headers` ist die Kopfzeilen-Sammlung der Anfrage (`http.client.HTTPMessage`).
    Kommt die Verbindung von diesem Rechner selbst (ein Proxy wie `tailscale serve`), ist `peer`
    die Adresse des Proxys und für alle Geräte gleich. Nur mit `trust_proxy` (Schalter im Reiter
    System oder config.json, Standard aus) zählt dann der letzte Eintrag von X-Forwarded-For: den hat der
    Proxy selbst angehängt, davor kann das Gerät beliebig viel mitschicken. Die Einstellung ist
    die Zusage, dass der Proxy den Kopf setzt oder anhängt und nicht unverändert durchreicht (sonst
    wählt das Gerät seine Kennung selbst und umgeht die Sperre). Ohne sie bleibt es bei `peer`,
    ein Hinweis im Protokoll nennt die Einstellung. Von jeder anderen Adresse wird der Kopf immer
    ignoriert. Fehlt der Kopf, bleibt es bei `peer` (ein Browser direkt auf dem Server); ist er
    vorhanden, aber keine Adresse, auch, mit einer Warnung im Protokoll. Ein Prozess auf diesem
    Rechner kann sich mit `trust_proxy` eine Kennung selbst geben: Die Sperre schützt dann vor
    Geräten im Netz, nicht vor lokalen Prozessen.
    """
    if not _is_loopback(peer):
        return peer
    lines = headers.get_all("X-Forwarded-For")
    if not lines:
        return peer
    if not trust_proxy:
        with _HINT_LOCK:
            _hint_unused_proxy()
        return peer
    # nur das Ende abtrennen: eine lange Kette ergäbe sonst eine Liste mit Millionen Einträgen
    last = lines[-1].rsplit(",", 1)[-1].strip()
    try:
        return _plain_address(last)
    except ValueError:
        # Freitext des Geräts: gekürzt und als Darstellung, nie roh ins Protokoll
        LOG.warning(
            "X-Forwarded-For vom Proxy ohne Adresse am Ende: %.64r, die Sperre zählt für alle "
            "Geräte hinter ihm gemeinsam (reine IP ohne Port nötig, siehe README)",
            last,
        )
        return peer


def is_https(headers):
    """True, wenn ein Proxy meldet, dass der Browser per https verbunden ist."""
    first = headers.get("X-Forwarded-Proto", "").split(",")[0]
    return first.strip().lower() == "https"


def session_cookie(port, session, secure=False):
    """Set-Cookie-Wert; leere Sitzung löscht das Cookie.

    `secure`: Der Browser schickt das Cookie nur über https mit. Der Server selbst spricht nur
    http; hinter einem Proxy mit https (z. B. `tailscale serve`) setzt der Aufrufer es nach
    `is_https`.
    """
    age = SESSION_S if session else 0
    flags = "HttpOnly; SameSite=Strict"  # NOSONAR S2092: Secure nur hinter https-Proxy
    if secure:
        flags += "; Secure"
    return f"{cookie_name(port)}={session or ''}; Path=/; Max-Age={age}; {flags}"


class AuthApi:
    """Anmelde-Endpunkte. Jede Methode: (Daten, Kontext) → (Antwort, neue Sitzung oder None).

    Kontext: {"session", "user", "client"}. Neue Sitzung "" bedeutet: Cookie löschen.
    """

    def __init__(self, auth, circuits):
        self.auth = auth
        self.circuits = circuits  # Aufruf liefert die Schlüssel aller Kreise
        self.get_routes = {"/api/auth": self.state, USERS_PATH: self.users}
        self.post_routes = {
            "/api/auth/setup": self.setup,
            "/api/auth/login": self.login,
            "/api/auth/logout": self.logout,
            "/api/auth/emergency": self.emergency,
            "/api/auth/password": self.password,
            USERS_PATH: self.add_user,
            "/api/auth/users/password": self.reset_password,
            "/api/auth/users/role": self.set_role,
            "/api/auth/users/access": self.set_access,
            "/api/auth/users/delete": self.delete_user,
            "/api/auth/token": self.new_token,
        }

    def state(self, _data, ctx):
        return {
            "setup_required": self.auth.setup_required(),
            "user": ctx["user"],
            "language": i18n.language(),
        }, None

    def setup(self, data, ctx):
        session, token = self.auth.setup(
            data.get("name"), data.get("password"), data.get("code"), ctx["client"]
        )
        return {"ok": True, "emergency_token": token}, session

    def login(self, data, ctx):
        session = self.auth.login(data.get("name"), data.get("password"), ctx["client"])
        return {"ok": True}, session

    def logout(self, _data, ctx):
        self.auth.logout(ctx["session"])
        return {"ok": True}, ""

    def emergency(self, data, ctx):
        session = self.auth.emergency_reset(
            data.get("token"), data.get("name"), data.get("password"), ctx["client"]
        )
        return {"ok": True}, session

    def password(self, data, ctx):
        self.auth.change_password(
            self._name(ctx),
            data.get("old"),
            data.get("new"),
            ctx["session"],
            ctx["client"],
        )
        return {"ok": True}, None

    def users(self, _data, _ctx):
        return {"users": self.auth.users()}, None

    def add_user(self, data, ctx):
        self.auth.add_user(
            data.get("name"),
            data.get("role"),
            data.get("password"),
            actor=self._role(ctx),
        )
        return self.users(data, ctx)

    def reset_password(self, data, ctx):
        self.auth.reset_password(
            data.get("name"), data.get("password"), actor=self._role(ctx)
        )
        return self.users(data, ctx)

    def set_role(self, data, ctx):
        self.auth.set_role(data.get("name"), data.get("role"), actor=self._role(ctx))
        return self.users(data, ctx)

    def set_access(self, data, ctx):
        self.auth.set_access(
            data.get("name"),
            data.get("access"),
            data.get("flags"),
            self.circuits(),
            actor=self._role(ctx),
        )
        return self.users(data, ctx)

    def delete_user(self, data, ctx):
        self.auth.delete_user(data.get("name"), self._name(ctx), actor=self._role(ctx))
        return self.users(data, ctx)

    def new_token(self, data, ctx):
        token = self.auth.renew_emergency_token(
            self._name(ctx), data.get("password"), ctx["client"]
        )
        return {"emergency_token": token}, None

    @staticmethod
    def _role(ctx):
        return ctx["user"]["role"] if ctx["user"] else None

    @staticmethod
    def _name(ctx):
        if ctx["user"] is None:
            raise AuthError(LOGIN_NEEDED)
        return ctx["user"]["name"]
