# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Minimaler mDNS-Responder: der Server ist im Heimnetz als <hostname>.local erreichbar.

Beantwortet A-Anfragen (IPv4) für `<hostname>.local` im Multicast-Netz (224.0.0.251:5353),
nur mit der Standardbibliothek. Windows 10/11, macOS, Linux mit Avahi/systemd-resolved und
Android lösen `.local`-Namen darüber auf. Der Name ist in den Einstellungen änderbar
(Standard „EnergyMonitor“). Ein Dienst-Eintrag (`_http._tcp`) wird nicht angeboten.

Hinweis Windows: Die Firewall muss UDP 5353 eingehend für Python erlauben (erste Rückfrage
beim Start bestätigen), sonst kommen keine Anfragen an.
"""

import logging
import os
import re
import socket
import struct
import threading
import time

LOG = logging.getLogger("energie")

GROUP = "224.0.0.251"  # NOSONAR S1313: festgelegte mDNS-Multicast-Gruppe
PORT = 5353
DEFAULT_HOSTNAME = "EnergyMonitor"
HOST_PATTERN = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
TYPE_A, TYPE_ANY, CLASS_IN = 1, 255, 1
CACHE_FLUSH = 0x8000
TTL_S = 120
HEADER = struct.Struct("!HHHHHH")
POINTER_MASK = 0xC0
MAX_POINTER_HOPS = 10
RESTARTS_ENV = "ENERGIE_MDNS_RESTARTS"  # überlebt den Neustart des Prozesses
CHECK_INTERVAL_S = 60
MAX_RESTARTS = 3
PROBE_TRIES = 2
PROBE_WAIT_S = 1.5


def clean_hostname(value):
    """Prüft den Rechnernamen (Buchstaben, Ziffern, Bindestrich; höchstens 63 Zeichen)."""
    name = str(value if value is not None else DEFAULT_HOSTNAME).strip()
    if name.lower().endswith(".local"):
        name = name[:-6]
    if not HOST_PATTERN.match(name):
        raise ValueError(
            "Rechnername: Buchstaben, Ziffern und Bindestrich, nicht am Anfang oder Ende"
        )
    return name


def _pointer_target(data, pos, hops):
    """Ziel eines Kompressionsverweises bei pos; prüft Paketende und Sprungzahl."""
    if pos + 1 >= len(data) or hops >= MAX_POINTER_HOPS:
        raise ValueError("Ungültiger Verweis")
    return ((data[pos] & 0x3F) << 8) | data[pos + 1]


def read_name(data, pos):
    """DNS-Name ab pos → (Name in Kleinschreibung, Position hinter dem Namen)."""
    labels, end, hops = [], None, 0
    while True:
        if pos >= len(data):
            raise ValueError("Paket zu kurz")
        length = data[pos]
        if length & POINTER_MASK == POINTER_MASK:
            if end is None:
                end = pos + 2
            pos = _pointer_target(data, pos, hops)
            hops += 1
            continue
        pos += 1
        if length == 0:
            return ".".join(labels).lower(), pos if end is None else end
        labels.append(data[pos : pos + length].decode("ascii", "replace"))
        pos += length


def questions(data):
    """[(Name, Typ)] einer Anfrage; leer, wenn das Paket eine Antwort ist oder kaputt."""
    if len(data) < HEADER.size:
        return []
    _ident, flags, count, *_rest = HEADER.unpack_from(data)
    if flags & 0x8000:  # Antworten anderer Geräte ignorieren
        return []
    out, pos = [], HEADER.size
    try:
        for _ in range(count):
            name, pos = read_name(data, pos)
            qtype, _qclass = struct.unpack_from("!HH", data, pos)
            pos += 4
            out.append((name, qtype))
    except (ValueError, struct.error):
        return []
    return out


def encode_name(name):
    parts = [p.encode("ascii") for p in name.split(".") if p]
    return b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"


def answer(hostname, address, ident=0, question=None):
    """Antwort-Paket: hostname.local → IPv4-Adresse (mit Cache-Flush-Bit)."""
    name = encode_name(f"{hostname}.local")
    head = HEADER.pack(ident, 0x8400, 1 if question else 0, 1, 0, 0)
    echo = question or b""
    record = struct.pack(
        "!HHIH", TYPE_A, CLASS_IN | CACHE_FLUSH, TTL_S, 4
    ) + socket.inet_aton(address)
    return head + echo + name + record


def local_address():
    """IPv4-Adresse der Netzwerkkarte, über die das Heimnetz erreichbar ist."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))  # Testadresse, es wird nichts gesendet
        return probe.getsockname()[0]
    finally:
        probe.close()


def query(hostname, ident):
    """Anfrage-Paket (A-Record) für hostname.local."""
    return (
        HEADER.pack(ident, 0, 1, 0, 0, 0)
        + encode_name(f"{hostname}.local")
        + struct.pack("!HH", TYPE_A, CLASS_IN)
    )


def answer_address(data, hostname, ident):
    """IPv4-Adresse aus einer Antwort auf `query()`; None, wenn es keine passende ist."""
    if len(data) < HEADER.size:
        return None
    reply_id, flags, qd_count, an_count, *_rest = HEADER.unpack_from(data)
    if reply_id != ident or not flags & 0x8000:
        return None
    wanted, pos = f"{hostname}.local".lower(), HEADER.size
    try:
        for _ in range(qd_count):
            _name, pos = read_name(data, pos)
            pos += 4
        for _ in range(an_count):
            name, pos = read_name(data, pos)
            rtype, _rclass, _ttl, length = struct.unpack_from("!HHIH", data, pos)
            pos += 10
            if pos + length > len(data):
                return None
            if name == wanted and rtype == TYPE_A and length == 4:
                return socket.inet_ntoa(data[pos : pos + 4])
            pos += length
    except (ValueError, struct.error):
        return None
    return None


def resolve(hostname, address, tries=PROBE_TRIES, wait=PROBE_WAIT_S):
    """Fragt `<hostname>.local` wie ein Client im Netz ab → IPv4-Adresse oder None."""
    ident = os.getpid() & 0xFFFF
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(
            socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address)
        )
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        for _ in range(tries):
            sock.sendto(query(hostname, ident), (GROUP, PORT))
            deadline = time.monotonic() + wait
            while (left := deadline - time.monotonic()) > 0:
                sock.settimeout(left)
                try:
                    data, _source = sock.recvfrom(4096)
                except OSError:  # TimeoutError ist eine Unterklasse
                    break
                found = answer_address(data, hostname, ident)
                if found:
                    return found
    finally:
        sock.close()
    return None


class MdnsResponder:
    """Hört im Hintergrund auf Anfragen nach `<hostname>.local`."""

    def __init__(self, hostname=DEFAULT_HOSTNAME):
        self.hostname = hostname
        self.address = None
        self._stop = threading.Event()
        self._thread = None
        self._sock = None

    def start(self):
        try:
            self.address = local_address()
            self._sock = self._open(self.address)
        except OSError as exc:
            LOG.warning("mDNS nicht gestartet: %s", exc)
            self.address = None  # die Einstellungsseite wertet das als "läuft nicht"
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._serve, name="mdns", daemon=True)
        self._thread.start()
        self._send(answer(self.hostname, self.address), (GROUP, PORT))  # Ankündigung
        LOG.info("mDNS: %s.local -> %s", self.hostname, self.address)
        return True

    @staticmethod
    def _open(address):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", PORT))
        membership = socket.inet_aton(GROUP) + socket.inet_aton(address)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        sock.setsockopt(
            socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address)
        )
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        sock.settimeout(1.0)
        return sock

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        if self._sock is not None:
            self._sock.close()
        self._thread = self._sock = None

    def rename(self, hostname):
        """Neuen Namen übernehmen: Responder neu starten."""
        self.stop()
        self.hostname = hostname
        return self.start()

    def _send(self, payload, target):
        try:
            self._sock.sendto(payload, target)
        except OSError as exc:
            LOG.warning("mDNS senden fehlgeschlagen: %s", exc)

    def _serve(self):
        wanted = f"{self.hostname}.local".lower()
        while not self._stop.is_set():
            try:
                data, source = self._sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                return
            if any(
                name == wanted and qtype in (TYPE_A, TYPE_ANY)
                for name, qtype in questions(data)
            ):
                legacy = source[1] != PORT  # einfacher Client: Antwort direkt an ihn
                if legacy:
                    ident = struct.unpack_from("!H", data)[0]
                    question = data[HEADER.size :]
                    self._send(
                        answer(self.hostname, self.address, ident, question), source
                    )
                else:
                    self._send(answer(self.hostname, self.address), (GROUP, PORT))


def carried_restarts():
    """Zahl der Selbstneustarts, die dieser Prozess mitbekommen hat."""
    try:
        return max(0, int(os.environ.get(RESTARTS_ENV, "0")))
    except ValueError:
        return 0


class MdnsWatchdog:
    """Prüft jede Minute, ob der eigene Name im Netz auflösbar ist; sonst Neustart (höchstens 3-mal).

    Die Zahl der Neustarts steht in einer Umgebungsvariablen und bleibt so über den
    Neustart des Prozesses erhalten. Sie wird auf 0 gesetzt, sobald der Name wieder
    zur eigenen Adresse aufgelöst wird.
    """

    def __init__(self, mdns, restart, interval=CHECK_INTERVAL_S, lookup=resolve):
        self.mdns = mdns
        self.restart = restart
        self.interval = interval
        self.lookup = lookup
        self.ok = None  # None = in diesem Prozess noch nicht geprüft
        self._stop = threading.Event()

    @property
    def restarts(self):
        return carried_restarts()

    def warning(self):
        """Text für die Warnung oben auf der Seite; None, wenn alles in Ordnung ist."""
        done = self.restarts
        if self.ok or (self.ok is None and not done):
            return None
        name = f"{self.mdns.hostname}.local"
        if done > MAX_RESTARTS:
            return (
                f"{name} ist im Netz nicht auflösbar, auch nach {MAX_RESTARTS} "
                "automatischen Neustarts. Die Seite bleibt über die IP-Adresse erreichbar."
            )
        return (
            f"{name} ist im Netz nicht auflösbar. Automatischer Neustart "
            f"{max(done, 1)} von {MAX_RESTARTS}."
        )

    def start(self):
        threading.Thread(target=self._loop, name="mdns-watchdog", daemon=True).start()

    def _loop(self):
        while not self._stop.wait(self.interval):
            try:
                self.check()
            except Exception:
                LOG.exception("mDNS-Prüfung fehlgeschlagen")

    def resolves(self):
        """True, wenn der Name zur aktuellen Adresse dieses Rechners aufgelöst wird."""
        try:
            address = local_address()
            return self.lookup(self.mdns.hostname, address) == address
        except OSError as exc:
            LOG.warning("mDNS-Prüfung: %s", exc)
            return False

    def check(self):
        """Ein Prüfschritt → True, wenn der Name auflösbar ist."""
        done = self.restarts
        self.ok = self.resolves()
        if self.ok:
            if done:
                LOG.info("mDNS: %s.local wieder auflösbar", self.mdns.hostname)
            os.environ.pop(RESTARTS_ENV, None)
            return True
        if done >= MAX_RESTARTS:
            if done == MAX_RESTARTS:  # nur einmal melden
                os.environ[RESTARTS_ENV] = str(done + 1)
                LOG.error(
                    "mDNS: %s.local nicht auflösbar, nach %d Neustarts keine weiteren",
                    self.mdns.hostname,
                    MAX_RESTARTS,
                )
            return False
        os.environ[RESTARTS_ENV] = str(done + 1)
        LOG.warning(
            "mDNS: %s.local nicht auflösbar, Neustart %d von %d",
            self.mdns.hostname,
            done + 1,
            MAX_RESTARTS,
        )
        self.restart()
        return False
