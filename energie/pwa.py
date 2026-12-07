# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Web-App fürs Handy: Service Worker mit Dateiliste und Stand der Oberfläche.

Der Service Worker hält die Oberfläche auf dem Gerät, danach gehen nur noch Daten (`/api/`)
übers Netz. Der Server setzt beim Ausliefern zwei Dinge in `static/sw.js` ein: die Dateien zum
Vorladen und eine Version aus dem Inhalt aller Dateien. Ändert sich eine Datei
(Update, Entwicklung), ändert sich `sw.js`, und der Browser holt die neue Oberfläche.
"""

import hashlib
import json
import os

SW_URL = "/sw.js"
SW_FILE = "sw.js"
VERSION_MARK = '"__VERSION__"'
PRECACHE_MARK = "[/* __PRECACHE__ */]"
# Icons holt der Service Worker erst, wenn sie gebraucht werden (zusammen ~300 KB)
LAZY_EXTENSIONS = (".png",)
# So oft wird Liste und Version neu gebaut, wenn sich der Ordner dabei ändert (Tausch im Update)
HASH_TRIES = 3


class ShellChanging(OSError):
    """Die Oberfläche ändert sich noch (Tausch durch das Update): gleich noch einmal fragen."""


def _raise(exc):
    raise exc


def static_files(static_dir, extensions):
    """Sortierte Liste (Adresse, Pfad) aller auslieferbaren Dateien unter static_dir.

    Ein Ordner, der fehlt oder beim Durchlaufen verschwindet (Tausch durch das Update), ist ein
    Fehler und keine kürzere Liste: sonst käme ein Worker mit halber Dateiliste und neuer Version.
    """
    found = []
    for root, _dirs, names in os.walk(static_dir, onerror=_raise):
        for name in names:
            if os.path.splitext(name)[1] not in extensions:
                continue
            path = os.path.join(root, name)
            rel = os.path.relpath(path, static_dir).replace(os.sep, "/")
            found.append((f"/{rel}", path))
    return sorted(found)


def shell_version(files):
    """Kurzer Fingerabdruck aus Adresse und Inhalt jeder Datei.

    Der Inhalt zählt, nicht Größe und Änderungszeit: Eine Änderung gleicher Länge bei
    erhaltener Zeit (Kopie mit übernommenem Zeitstempel) würde sonst unbemerkt bleiben.
    """
    digest = hashlib.sha256()
    for url, path in files:
        with open(path, "rb") as fh:
            content = hashlib.sha256(fh.read()).digest()
        digest.update(url.encode() + b"\0" + content)
    return digest.hexdigest()[:16]


def precache_urls(files):
    """Adressen, die der Service Worker beim Installieren lädt; die Startseite heißt „/“."""
    return [
        "/" if url == "/index.html" else url
        for url, _path in files
        if url != SW_URL and not url.endswith(LAZY_EXTENSIONS)
    ]


def _listed_and_hashed(static_dir, extensions):
    """(Dateiliste, Version); die Liste gilt erst, wenn sie nach dem Hashen noch dieselbe ist.

    Tauscht das Update den Ordner dazwischen, passte die Liste zum alten und der Inhalt zum neuen
    Stand: der Worker lüde dann nicht alle neuen Dateien vor. Darum einmal neu lesen. Erfasst
    sind neue und verschwundene Dateien; bleiben die Namen gleich und ändert sich nur der
    Inhalt, steht eine Mischversion im Worker, die der nächste Abruf durch die richtige ersetzt.
    """
    for _attempt in range(HASH_TRIES):
        files = static_files(static_dir, extensions)
        version = shell_version(files)
        if static_files(static_dir, extensions) == files:
            return files, version
    raise ShellChanging(static_dir)


def service_worker(static_dir, extensions):
    """Inhalt von /sw.js mit eingesetzter Version und Dateiliste."""
    files, version = _listed_and_hashed(static_dir, extensions)
    with open(os.path.join(static_dir, SW_FILE), encoding="utf-8") as fh:
        source = fh.read()
    if VERSION_MARK not in source or PRECACHE_MARK not in source:
        raise ValueError(f"{SW_FILE}: Platzhalter für Version oder Dateiliste fehlt")
    source = source.replace(VERSION_MARK, json.dumps(version))
    source = source.replace(PRECACHE_MARK, json.dumps(precache_urls(files)))
    return source.encode("utf-8")
