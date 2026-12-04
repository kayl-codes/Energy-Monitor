# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Service Worker (static/sw.js) mit nachgebauten Browser-Schnittstellen.

Der Harness `sw_harness.cjs` führt den Worker unter Node aus. Ohne `node` im Pfad werden die
Tests übersprungen: Das Repo braucht zum Betrieb kein Node, nur diese Prüfung.
"""

import json
import os
import shutil
import subprocess
import unittest

HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sw_harness.cjs")
NODE = shutil.which("node")
CURRENT = "energy-shell-v1"


@unittest.skipUnless(NODE, "node nicht gefunden")
class ServiceWorkerTest(unittest.TestCase):
    def run_case(self, name):
        done = subprocess.run(
            [NODE, HARNESS, name],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_install_keeps_the_filled_cache_and_takes_over(self):
        self.assertEqual(
            self.run_case("install_ok"),
            {"rejected": False, "deleted": [], "skipWaiting": 1},
        )

    def test_failed_install_removes_its_half_filled_cache_and_fails(self):
        self.assertEqual(
            self.run_case("install_fails_new_cache"),
            {
                "rejected": True,
                "message": "Netz weg",
                "deleted": [CURRENT],
                "skipWaiting": 0,
            },
        )

    def test_failed_install_leaves_the_cache_of_the_active_worker(self):
        self.assertEqual(
            self.run_case("install_fails_cache_of_active_worker"),
            {"rejected": True, "message": "Netz weg", "deleted": []},
        )

    def test_failed_cleanup_does_not_hide_the_reason_the_install_failed(self):
        self.assertEqual(
            self.run_case("install_fails_and_cleanup_fails"),
            {"rejected": True, "message": "Netz weg"},
        )

    def test_activation_goes_on_when_an_old_cache_cannot_be_deleted(self):
        self.assertEqual(
            self.run_case("activate_with_undeletable_old_cache"),
            {
                "rejected": False,
                "deleted": ["energy-shell-alt1", "energy-shell-alt2"],
                "claimed": 1,
            },
        )

    def test_unreadable_storage_falls_back_to_the_server(self):
        self.assertEqual(
            self.run_case("fetch_with_unreadable_storage"),
            {"body": True, "fetched": ["/main.js"]},
        )


if __name__ == "__main__":
    unittest.main()
