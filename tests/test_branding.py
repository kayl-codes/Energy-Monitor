# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
import json
import os
import threading
import unittest
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.request import ProxyHandler, build_opener

from energie import about
from energie.server import make_handler

STATIC = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static"
)
MANIFEST_URL = "/manifest.webmanifest"
# Bewusst unabhängig von CONTENT_TYPES und Manifest: ein gemeinsamer Fehler dort fällt so auf.
CONTENT_TYPE = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json; charset=utf-8",
}
# Ein eingestellter Proxy soll die Anfragen an den lokalen Testserver nicht abfangen.
OPENER = build_opener(ProxyHandler({}))


def content(url):
    with open(os.path.join(STATIC, url.lstrip("/")), "rb") as fh:
        return fh.read()


def manifest_data():
    return json.loads(content(MANIFEST_URL))


class PageLinks(HTMLParser):
    """Verweise der Seite; Auskommentiertes zählt nicht."""

    def __init__(self):
        super().__init__()
        self.rels = {}
        self.assets = set()
        self.feed(content("/index.html").decode("utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link":
            self.rels[attrs.get("rel")] = attrs.get("href")
        url = attrs.get("href") or attrs.get("src") or ""
        if url == MANIFEST_URL or url.startswith("/assets/"):
            self.assets.add(url)


class BrandingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        handler = make_handler(mock.Mock(), STATIC)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.addClassCleanup(cls.server.server_close)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)

    def assert_served(self, url):
        port = self.server.server_address[1]
        with OPENER.open(f"http://127.0.0.1:{port}{url}", timeout=5) as response:
            self.assertEqual(response.status, 200, url)
            self.assertEqual(
                response.headers["Content-Type"],
                CONTENT_TYPE[os.path.splitext(url)[1]],
                url,
            )
            self.assertEqual(response.read(), content(url), url)

    def test_every_asset_linked_in_the_page_is_served(self):
        assets = PageLinks().assets
        self.assertGreaterEqual(len(assets), 3)
        for url in assets:
            self.assert_served(url)

    def test_page_declares_icon_touch_icon_and_manifest(self):
        rels = PageLinks().rels
        for rel, url in (
            ("icon", "/assets/icon.svg"),
            ("apple-touch-icon", "/assets/icon-512.png"),
            ("manifest", MANIFEST_URL),
        ):
            self.assertEqual(rels.get(rel), url, rel)
        self.assertIn(f"<title>{about.NAME}</title>".encode(), content("/index.html"))

    def test_manifest_describes_the_installable_app(self):
        self.assert_served(MANIFEST_URL)
        manifest = manifest_data()
        self.assertEqual(manifest["name"], about.NAME)
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(
            {icon["sizes"] for icon in manifest["icons"]},
            {"any", "192x192", "256x256", "512x512", "1024x1024"},
        )

    def test_manifest_icons_are_served_with_the_declared_type(self):
        for icon in manifest_data()["icons"]:
            url = icon["src"]
            self.assertEqual(icon["type"], CONTENT_TYPE[os.path.splitext(url)[1]], url)
            self.assert_served(url)

    def test_png_sizes_match_the_manifest(self):
        for icon in manifest_data()["icons"]:
            if icon["type"] != "image/png":
                continue
            head = content(icon["src"])[:24]
            self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n", icon["src"])
            size = f"{int.from_bytes(head[16:20], 'big')}x{int.from_bytes(head[20:24], 'big')}"
            self.assertEqual(icon["sizes"], size, icon["src"])


if __name__ == "__main__":
    unittest.main()
