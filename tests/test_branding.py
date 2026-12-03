# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
import json
import os
import re
import unittest

from energie import about
from energie.server import _static_path

STATIC = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static"
)


def text(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
        return fh.read()


class BrandingTest(unittest.TestCase):
    def test_every_asset_linked_in_the_page_is_served(self):
        links = re.findall(
            r'(?:href|src)="(/(?:assets/[^"]+|manifest\.webmanifest))"',
            text("index.html"),
        )
        self.assertGreaterEqual(len(links), 4)
        for url in links:
            self.assertIsNotNone(_static_path(STATIC, url), url)

    def test_page_declares_icon_touch_icon_and_manifest(self):
        page = text("index.html")
        for rel, url in (
            ("icon", "/assets/icon.svg"),
            ("apple-touch-icon", "/assets/icon-512.png"),
            ("manifest", "/manifest.webmanifest"),
        ):
            self.assertIn(f'<link rel="{rel}" href="{url}"', page)
        self.assertIn(f"<title>{about.NAME}</title>", page)

    def test_manifest_describes_the_installable_app(self):
        manifest = json.loads(text("manifest.webmanifest"))
        self.assertEqual(manifest["name"], about.NAME)
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(
            _static_path(STATIC, "/manifest.webmanifest")[1],
            "application/manifest+json; charset=utf-8",
        )
        self.assertEqual(
            {icon["sizes"] for icon in manifest["icons"]},
            {"any", "192x192", "256x256", "512x512", "1024x1024"},
        )

    def test_manifest_icons_are_served_with_the_declared_type(self):
        manifest = json.loads(text("manifest.webmanifest"))
        for icon in manifest["icons"]:
            found = _static_path(STATIC, icon["src"])
            self.assertIsNotNone(found, icon["src"])
            self.assertEqual(found[1], icon["type"])

    def test_png_sizes_match_the_manifest(self):
        for icon in json.loads(text("manifest.webmanifest"))["icons"]:
            if icon["type"] != "image/png":
                continue
            with open(_static_path(STATIC, icon["src"])[0], "rb") as fh:
                head = fh.read(24)
            self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n", icon["src"])
            size = f"{int.from_bytes(head[16:20], 'big')}x{int.from_bytes(head[20:24], 'big')}"
            self.assertEqual(icon["sizes"], size, icon["src"])
