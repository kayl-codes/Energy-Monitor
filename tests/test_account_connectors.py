"""Reiter „Konto“ und „Konnektoren“ der Einstellungen: die echten Module laufen in Node."""

import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from energie.connectors import CATEGORIES, MASK, type_infos

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
HARNESS = Path(__file__).resolve().parent / "js" / "account_connectors_page.mjs"
# Fest benannte Prüfungen des Harness; Namen aus Vorlagen-Texten (`...${x}...`) fehlen hier bewusst
CHECK_NAME = re.compile(r'check\(\s*"([^"]+)"')


class AccountAndConnectorsPageTest(unittest.TestCase):
    """Führt static/account.js und static/connectors.js in Node aus (tests/js/account_connectors_page.mjs).

    Jede Prüfung im Harness ist ein eigener Unterfall: Wer eine Zeile bricht, sieht ihren Namen.
    """

    @classmethod
    def setUpClass(cls):
        node = shutil.which("node")
        if node is None:
            if os.environ.get("CI"):  # dort ist ein Überspringen ein verstecktes Loch
                raise AssertionError("node fehlt in der CI")
            raise unittest.SkipTest("node fehlt (die CI führt den Test aus)")
        result = subprocess.run(
            [
                node,
                str(HARNESS),
                f"{STATIC.as_uri()}/",
                json.dumps(type_infos()),
                json.dumps(CATEGORIES),
                MASK,
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            raise AssertionError(
                f"Harness mit Code {result.returncode}: {result.stderr[:500]} {result.stdout[:500]}"
            )
        try:
            cls.checks = json.loads(result.stdout)["checks"]
        except (ValueError, KeyError) as exc:
            raise AssertionError(
                f"Harness ohne lesbares JSON: {result.stdout[:500]}"
            ) from exc

    def test_the_harness_ran_every_scenario(self):
        # Ein Harness, der nichts oder nur einen Teil ausführt, ließe den Test sonst grün:
        # Jeder im Quelltext fest benannte Check muss in der Ausgabe stehen (ein Szenario, das
        # durch einen frühen Abbruch oder einen umgangenen Zweig ausfällt, fällt hier auf).
        declared = set(CHECK_NAME.findall(HARNESS.read_text(encoding="utf-8")))
        ran = {c["name"] for c in self.checks}
        self.assertGreater(len(declared), 70)
        self.assertEqual(sorted(declared - ran), [])

    def test_every_check_holds(self):
        # Fehlgeschlagene Prüfungen mit Name, Ist- und Sollwert; ein Szenario mit Fehler zählt auch
        failed = [c for c in self.checks if "error" in c or c["got"] != c["want"]]
        self.assertEqual(failed, [])
