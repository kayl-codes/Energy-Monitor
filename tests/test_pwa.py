# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
import http.client
import io
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from unittest import mock

from energie import pwa
from energie.server import CONTENT_TYPES, make_handler

STATIC = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static"
)
TEMPLATE = 'const VERSION = "__VERSION__";\nconst PRECACHE = [/* __PRECACHE__ */];\n'
JS_TYPE = "application/javascript; charset=utf-8"


def write(folder, rel, text):
    path = os.path.join(folder, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def shell_file(url):
    """Inhalt der Datei unter static/, die zu dieser Adresse gehört („/“ ist die Startseite)."""
    rel = "index.html" if url == "/" else url.lstrip("/")
    with open(os.path.join(STATIC, *rel.split("/")), "rb") as fh:
        return fh.read()


def worker_values(body):
    """VERSION und PRECACHE aus dem ausgelieferten Service Worker."""
    text = body.decode("utf-8")
    version = re.search(r'const VERSION = "([^"]*)";', text)[1]
    precache = json.loads(re.search(r"const PRECACHE = (\[.*?\]);", text)[1])
    return version, precache


class ShellTest(unittest.TestCase):
    """Dateiliste und Version, ohne Server."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        write(self.dir, "index.html", "<!doctype html>")
        write(self.dir, "main.js", "export {};")
        write(self.dir, "lang/en.js", "export default {};")
        write(self.dir, "assets/icon-192.png", "png")
        write(self.dir, "notes.txt", "keine Oberfläche")
        write(self.dir, pwa.SW_FILE, TEMPLATE)

    def files(self):
        return pwa.static_files(self.dir, CONTENT_TYPES)

    def test_precache_holds_the_shell_but_not_icons_or_the_worker(self):
        self.assertEqual(
            pwa.precache_urls(self.files()), ["/", "/lang/en.js", "/main.js"]
        )

    def test_missing_folder_is_an_error_not_an_empty_list(self):
        gone = os.path.join(self.dir, "weg")
        with self.assertRaises(FileNotFoundError):
            pwa.static_files(gone, CONTENT_TYPES)

    def test_unknown_file_types_are_not_part_of_the_shell(self):
        urls = [url for url, _path in self.files()]
        self.assertNotIn("/notes.txt", urls)
        self.assertIn("/assets/icon-192.png", urls)

    def rewrite_keeping_time(self, rel, text):
        """Neuer Inhalt, Änderungszeit wie vorher: nur der Inhalt verrät die Änderung."""
        path = os.path.join(self.dir, *rel.split("/"))
        stat = os.stat(path)
        write(self.dir, rel, text)
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    def test_version_is_stable_and_follows_every_change(self):
        first = pwa.shell_version(self.files())
        self.assertEqual(first, pwa.shell_version(self.files()))
        self.assertRegex(first, r"^[0-9a-f]{16}$")
        # gleiche Länge („export {};“ und „export 12;“), gleiche Zeit: nur der Inhalt ändert sich
        self.rewrite_keeping_time("main.js", "export 12;")
        same_size = pwa.shell_version(self.files())
        self.assertNotEqual(first, same_size)
        # auch eine Änderung an einem Icon, das erst bei Bedarf geladen wird, mit neuer Länge
        self.rewrite_keeping_time("assets/icon-192.png", "neues png")
        icon = pwa.shell_version(self.files())
        self.assertNotEqual(same_size, icon)
        write(self.dir, "extra.css", "")
        added = pwa.shell_version(self.files())
        self.assertNotEqual(icon, added)
        os.remove(os.path.join(self.dir, "extra.css"))
        self.assertEqual(icon, pwa.shell_version(self.files()))

    def test_list_is_read_again_when_the_folder_changes_while_hashing(self):
        # Tausch durch das Update zwischen Aufzählen und Hashen: die Liste des alten Stands darf
        # nicht mit der Version des neuen im Worker landen
        real_version = pwa.shell_version
        calls = []

        def swapped_after_hashing(files):
            calls.append([url for url, _path in files])
            version = real_version(files)
            if len(calls) == 1:
                write(self.dir, "neu.js", "export {};")
            return version

        with mock.patch("energie.pwa.shell_version", side_effect=swapped_after_hashing):
            body = pwa.service_worker(self.dir, CONTENT_TYPES)
        version, precache = worker_values(body)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("/neu.js", calls[0])
        self.assertIn("/neu.js", calls[1])
        self.assertIn("/neu.js", precache)
        self.assertEqual(version, real_version(self.files()))

    def test_a_folder_that_keeps_changing_is_an_error_not_a_mixed_worker(self):
        real_version = pwa.shell_version
        changes = []

        def always_changes(files):
            version = real_version(files)
            changes.append(write(self.dir, f"neu{len(changes)}.js", ""))
            return version

        with (
            mock.patch("energie.pwa.shell_version", side_effect=always_changes),
            self.assertRaises(pwa.ShellChanging),
        ):
            pwa.service_worker(self.dir, CONTENT_TYPES)
        self.assertEqual(len(changes), pwa.HASH_TRIES)

    def worker_after_change_while_hashing(self, change):
        """`change` läuft nach dem ersten Hashen → (Version je Durchgang, Version im Worker)."""
        real_version = pwa.shell_version
        calls = []

        def changed_after_hashing(files):
            version = real_version(files)
            calls.append(version)
            if len(calls) == 1:
                change()
            return version

        with mock.patch("energie.pwa.shell_version", changed_after_hashing):
            body = pwa.service_worker(self.dir, CONTENT_TYPES)
        return calls, worker_values(body)[0]

    def assert_read_again(self, change):
        calls, version = self.worker_after_change_while_hashing(change)
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[0], calls[1])
        self.assertEqual(version, calls[1])

    def test_replaced_files_under_the_same_names_are_read_again(self):
        # wie beim Tausch: andere Datei am selben Namen, gleiche Größe und Zeit
        path = os.path.join(self.dir, "main.js")

        def replace():
            old = os.stat(path)
            new = write(self.dir, "main.neu", "export 12;")
            os.utime(new, ns=(old.st_atime_ns, old.st_mtime_ns))
            os.replace(new, path)
            info = os.stat(path)
            # allein die Kennung verrät den Austausch
            self.assertEqual(
                (info.st_size, info.st_mtime_ns), (old.st_size, old.st_mtime_ns)
            )
            self.assertNotEqual(info.st_ino, old.st_ino)

        self.assert_read_again(replace)

    def rewrite_in_place(self, text, shift_ns):
        """Dieselbe Datei neu beschreiben, Änderungszeit um `shift_ns` verschoben."""
        path = os.path.join(self.dir, "main.js")
        old = os.stat(path)
        write(self.dir, "main.js", text)
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + shift_ns))

    def test_a_longer_file_with_the_old_time_is_read_again(self):
        self.assert_read_again(
            lambda: self.rewrite_in_place("export const neu = 1;", 0)
        )

    def test_a_new_time_with_the_old_size_is_read_again(self):
        self.assert_read_again(
            lambda: self.rewrite_in_place("export 12;", 1_000_000_000)
        )

    def test_a_template_changed_while_it_is_read_is_read_again(self):
        # nur die Vorlage ändert sich: ihr alter Text darf nicht im Worker landen
        real_open = open
        changed = []

        def open_then_change(path, *args, **kwargs):
            # nur das Lesen als Text ist die Vorlage, das Hashen liest binär
            if "encoding" not in kwargs or changed:
                return real_open(path, *args, **kwargs)
            with real_open(path, *args, **kwargs) as fh:
                old = fh.read()
            changed.append(write(self.dir, pwa.SW_FILE, TEMPLATE + "// neu\n"))
            return io.StringIO(old)

        with mock.patch("energie.pwa.open", open_then_change, create=True):
            body = pwa.service_worker(self.dir, CONTENT_TYPES)
        self.assertIn(b"// neu", body)
        self.assertEqual(worker_values(body)[0], pwa.shell_version(self.files()))

    def test_version_follows_the_address_of_a_file(self):
        before = pwa.shell_version(self.files())
        os.rename(
            os.path.join(self.dir, "lang", "en.js"),
            os.path.join(self.dir, "lang", "de.js"),
        )
        self.assertNotEqual(before, pwa.shell_version(self.files()))

    def test_version_ignores_a_changed_time_alone(self):
        before = pwa.shell_version(self.files())
        path = os.path.join(self.dir, "main.js")
        stat = os.stat(path)
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        self.assertEqual(before, pwa.shell_version(self.files()))

    def test_worker_gets_version_and_list(self):
        version, precache = worker_values(pwa.service_worker(self.dir, CONTENT_TYPES))
        self.assertEqual(version, pwa.shell_version(self.files()))
        self.assertEqual(precache, ["/", "/lang/en.js", "/main.js"])

    def test_template_without_placeholders_is_refused(self):
        for broken in ('const VERSION = "x";\n', "const PRECACHE = [];\n"):
            write(self.dir, pwa.SW_FILE, broken)
            with self.assertRaises(ValueError):
                pwa.service_worker(self.dir, CONTENT_TYPES)


class ServedTest(unittest.TestCase):
    """Über den echten HTTP-Handler."""

    @classmethod
    def setUpClass(cls):
        cls.server = cls.start(STATIC)

    @classmethod
    def start(cls, static_dir):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(mock.Mock(), static_dir)
        )
        cls.addClassCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        return server

    def tmp_folder(self):
        """Leerer Ordner für einen eigenen Server; verschwindet nach dem Test (auch halb gelöscht)."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        return folder

    def get(self, url, headers=None, server=None):
        port = (server or self.server).server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", url, headers=headers or {})
        response = conn.getresponse()
        return response, response.read()

    def test_worker_is_served_fresh_with_values_filled_in(self):
        response, body = self.get(pwa.SW_URL)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Content-Type"], JS_TYPE)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn(b"__VERSION__", body)
        self.assertNotIn(b"__PRECACHE__", body)
        version, precache = worker_values(body)
        self.assertEqual(
            version, pwa.shell_version(pwa.static_files(STATIC, CONTENT_TYPES))
        )
        for url in (
            "/",
            "/main.js",
            "/pwa.js",
            "/style.css",
            "/vendor/chart.umd.js",
            "/help.js",
            "/help.html",
            "/manifest.webmanifest",
        ):
            self.assertIn(url, precache)
        for url in (pwa.SW_URL, "/index.html"):
            self.assertNotIn(url, precache)
        self.assertEqual([url for url in precache if url.endswith(".png")], [])

    def test_every_precached_file_is_served_with_its_content(self):
        _response, body = self.get(pwa.SW_URL)
        served = {url: self.get(url) for url in worker_values(body)[1]}
        self.assertEqual(
            {url: reply[0].status for url, reply in served.items()},
            dict.fromkeys(served, 200),
        )
        self.assertEqual(
            {url: reply[1] for url, reply in served.items()},
            {url: shell_file(url) for url in served},
        )

    def test_page_loads_the_web_app_module(self):
        class Scripts(HTMLParser):
            """Aktive script-Elemente: ein Tag in einem Kommentar zählt nicht."""

            def __init__(self):
                super().__init__()
                self.found = []

            def handle_starttag(self, tag, attrs):
                if tag == "script":
                    self.found.append(dict(attrs))

        scripts = Scripts()
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as fh:
            scripts.feed(fh.read())
        self.assertIn({"type": "module", "src": "/pwa.js"}, scripts.found)

    def test_static_file_is_revalidated_by_etag(self):
        response, body = self.get("/main.js")
        self.assertEqual(response.status, 200)
        self.assertGreater(len(body), 0)
        self.assertEqual(response.headers["Cache-Control"], "no-cache")
        tag = response.headers["ETag"]
        self.assertRegex(tag, r'^"[0-9a-f]{16}"$')
        self.assertEqual(int(response.headers["Content-Length"]), len(body))
        self.assertEqual(response.headers["Content-Type"], JS_TYPE)
        for known in (tag, f"W/{tag}", f'"alt", {tag}', "*"):
            again, again_body = self.get("/main.js", {"If-None-Match": known})
            self.assertEqual(again.status, 304, known)
            self.assertEqual(again_body, b"", known)
            self.assertEqual(again.headers["ETag"], tag, known)
            self.assertEqual(again.headers["Cache-Control"], "no-cache", known)
            self.assertNotIn("Content-Length", again.headers, known)
        stale, stale_body = self.get("/main.js", {"If-None-Match": '"alt"'})
        self.assertEqual(stale.status, 200)
        self.assertEqual(stale_body, body)

    def test_etag_follows_the_content_not_size_or_time(self):
        folder = self.tmp_folder()
        path = write(folder, "index.html", "eins")
        server = self.start(folder)
        first, _body = self.get("/", server=server)
        etag = first.headers["ETag"]
        stat = os.stat(path)
        # nur die Zeit ändert sich: derselbe Inhalt, also weiter „304“
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        same, _body = self.get("/", {"If-None-Match": etag}, server=server)
        self.assertEqual(same.status, 304)
        # gleiche Länge, Zeit wie beim ersten Abruf: nur der Inhalt ändert sich
        write(folder, "index.html", "zwei")
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        second, body = self.get("/", {"If-None-Match": etag}, server=server)
        self.assertEqual(second.status, 200)
        self.assertEqual(body, b"zwei")
        self.assertNotEqual(second.headers["ETag"], etag)

    def test_missing_static_folder_asks_to_retry(self):
        # Update im Gang: der alte Ordner ist weg, der neue noch nicht da
        folder = self.tmp_folder()
        write(folder, "index.html", "eins")
        server = self.start(folder)
        missing, _body = self.get("/fehlt.js", server=server)
        self.assertEqual(missing.status, 404)
        shutil.rmtree(folder)
        with self.assertLogs("energie", "WARNING") as logs:
            page, _body = self.get("/", server=server)
            script, _body = self.get("/main.js", server=server)
            worker, _body = self.get(pwa.SW_URL, server=server)
        self.assertEqual((page.status, script.status, worker.status), (503, 503, 503))
        self.assertEqual(page.headers["Retry-After"], "2")
        self.assertEqual(script.headers["Cache-Control"], "no-store")
        self.assertEqual(worker.headers["Retry-After"], "2")
        self.assertEqual(len(logs.output), 3)
        self.assertTrue(all("Update im Gang" in line for line in logs.output))

    def test_half_filled_static_folder_asks_to_retry(self):
        # Ordner da, die Startseite noch nicht: beim Kopieren über Laufwerke möglich
        folder = self.tmp_folder()
        write(folder, "lang/en.js", "export default {};")
        server = self.start(folder)
        with self.assertLogs("energie", "WARNING"):
            missing, _body = self.get("/main.js", server=server)
        self.assertEqual(missing.status, 503)
        present, _body = self.get("/lang/en.js", server=server)
        self.assertEqual(present.status, 200)

    def test_license_is_served_with_etag(self):
        response, body = self.get("/license")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Content-Type"], "text/plain; charset=utf-8")
        self.assertIn(b"kayl-codes", body)
        again, _body = self.get("/license", {"If-None-Match": response.headers["ETag"]})
        self.assertEqual(again.status, 304)

    def test_vanished_file_asks_to_retry(self):
        # zwischen Prüfung und Lesen getauscht, etwa beim Update
        gone = FileNotFoundError("weg")
        with (
            mock.patch("energie.server._static_reply", side_effect=gone),
            self.assertLogs("energie", "WARNING") as logs,
        ):
            response, _body = self.get("/main.js")
        self.assertEqual(response.status, 503)
        self.assertEqual(response.headers["Retry-After"], "2")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("nicht lesbar", logs.output[0])

    def test_unreadable_file_is_a_server_error_not_a_retry(self):
        # Rechte oder Platte: wiederholen hilft nicht, also 500 und ein Eintrag im Log
        denied = PermissionError("verweigert")
        with (
            mock.patch("energie.server._static_reply", side_effect=denied),
            self.assertLogs("energie", "ERROR") as logs,
        ):
            response, _body = self.get("/main.js")
        self.assertEqual(response.status, 500)
        self.assertNotIn("Retry-After", response.headers)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("nicht lesbar", logs.output[0])
        self.assertIsNotNone(logs.records[0].exc_info)

    def test_unreadable_file_without_the_shell_asks_to_retry(self):
        # Tausch durch das Update unter Windows: gesperrt statt verschwunden, die Oberfläche fehlt
        folder = self.tmp_folder()
        write(folder, "main.js", "export {};")
        server = self.start(folder)
        with (
            mock.patch(
                "energie.server._static_reply", side_effect=PermissionError("gesperrt")
            ),
            self.assertLogs("energie", "WARNING") as logs,
        ):
            response, _body = self.get("/main.js", server=server)
        self.assertEqual(response.status, 503)
        self.assertEqual(response.headers["Retry-After"], "2")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        # erst die Prüfung auf die Oberfläche, dann die Zeile mit der Ursache des Lesefehlers
        self.assertEqual(len(logs.output), 2)
        self.assertIn("Oberfläche", logs.output[0])
        self.assertIn("gesperrt", logs.output[1])

    def test_data_is_never_cacheable(self):
        response, _body = self.get("/api/health")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("ETag", response.headers)

    def test_broken_worker_template_is_logged_and_not_served(self):
        folder = self.tmp_folder()
        write(folder, "index.html", "")
        write(folder, pwa.SW_FILE, "// ohne Platzhalter\n")
        server = self.start(folder)
        with (
            mock.patch(
                "energie.server.service_worker", wraps=pwa.service_worker
            ) as build,
            self.assertLogs("energie", "ERROR") as logs,
        ):
            response, _body = self.get(pwa.SW_URL, server=server)
        self.assertEqual(response.status, 500)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("Service Worker nicht auslieferbar", logs.output[0])
        # eine kaputte Vorlage ändert sich nicht: kein zweiter Versuch
        self.assertEqual(build.call_count, 1)

    def test_worker_is_built_once_when_nothing_goes_wrong(self):
        folder = self.tmp_folder()
        write(folder, "index.html", "")
        write(folder, pwa.SW_FILE, TEMPLATE)
        server = self.start(folder)
        with mock.patch(
            "energie.server.service_worker", wraps=pwa.service_worker
        ) as build:
            response, _body = self.get(pwa.SW_URL, server=server)
        self.assertEqual(response.status, 200)
        self.assertEqual(build.call_count, 1)

    def test_worker_asks_to_retry_when_the_folder_goes_during_the_read(self):
        # Update: die Prüfung auf die Oberfläche war noch gut, beim Lesen ist sie weg
        folder = self.tmp_folder()
        write(folder, "index.html", "")
        write(folder, pwa.SW_FILE, TEMPLATE)
        server = self.start(folder)

        def swapped(*_args):
            shutil.rmtree(folder)
            raise FileNotFoundError("weg")

        with (
            mock.patch("energie.server.service_worker", side_effect=swapped) as build,
            self.assertLogs("energie", "WARNING") as logs,
        ):
            response, _body = self.get(pwa.SW_URL, server=server)
        self.assertEqual(response.status, 503)
        self.assertEqual(response.headers["Retry-After"], "2")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual([entry.split(":")[0] for entry in logs.output], ["WARNING"])
        # genau ein zweiter Versuch, dann gilt der Fehler
        self.assertEqual(build.call_count, 2)

    def test_worker_reads_the_new_tree_when_a_listed_file_vanished(self):
        # Der Tausch kommt nach dem Durchlaufen des Ordners: der erste echte Aufruf scheitert beim
        # Hashen, der zweite liest den Ordner neu und liefert Version und Liste des neuen Stands
        folder = self.tmp_folder()
        write(folder, "index.html", "")
        write(folder, "neu.js", "export {};")
        write(folder, "alt.js", "export {};")
        write(folder, pwa.SW_FILE, TEMPLATE)
        server = self.start(folder)
        real_version = pwa.shell_version
        calls = []

        def vanished_once(files):
            # Kopie: ein späteres Ändern der Liste verfälscht den Vergleich nicht
            calls.append(list(files))
            if len(calls) == 1:
                # die Datei der alten Liste verschwindet wirklich, bevor das Hashen scheitert
                os.remove(os.path.join(folder, "alt.js"))
                raise FileNotFoundError("alte Liste")
            return real_version(files)

        with mock.patch("energie.pwa.shell_version", side_effect=vanished_once):
            response, body = self.get(pwa.SW_URL, server=server)
        version, precache = worker_values(body)
        self.assertEqual(response.status, 200)
        self.assertEqual(len(calls), 2)
        # der zweite Versuch hat den Ordner neu gelesen: die alte Liste wird nicht wiederverwendet
        self.assertNotEqual(calls[0], calls[1])
        self.assertEqual(version, real_version(pwa.static_files(folder, CONTENT_TYPES)))
        self.assertEqual(precache, ["/", "/neu.js"])

    def test_worker_asks_to_retry_when_the_file_list_keeps_changing(self):
        folder = self.tmp_folder()
        write(folder, "index.html", "")
        write(folder, pwa.SW_FILE, TEMPLATE)
        server = self.start(folder)
        count = []

        def listing(*_args):
            count.append(1)
            return [(f"/n{len(count)}.js", os.path.join(folder, "index.html"))]

        with (
            mock.patch("energie.pwa.static_files", side_effect=listing),
            self.assertLogs("energie", "WARNING") as logs,
        ):
            response, _body = self.get(pwa.SW_URL, server=server)
        self.assertEqual(response.status, 503)
        self.assertEqual(response.headers["Retry-After"], "2")
        self.assertEqual([entry.split(":")[0] for entry in logs.output], ["WARNING"])
        self.assertIn(folder, logs.output[0])
        # je Durchgang zwei Aufzählungen, und kein zweiter Satz Versuche im Server
        self.assertEqual(len(count), 2 * pwa.HASH_TRIES)

    def test_missing_worker_template_is_logged_and_not_served(self):
        folder = self.tmp_folder()
        write(folder, "index.html", "")
        server = self.start(folder)
        with (
            mock.patch(
                "energie.server.service_worker", wraps=pwa.service_worker
            ) as build,
            self.assertLogs("energie", "ERROR") as logs,
        ):
            response, _body = self.get(pwa.SW_URL, server=server)
        self.assertEqual(response.status, 500)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("Service Worker nicht auslieferbar", logs.output[0])
        # fehlt die Vorlage auch beim zweiten Versuch, gilt der Fehler
        self.assertEqual(build.call_count, 2)


if __name__ == "__main__":
    unittest.main()
