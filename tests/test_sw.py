# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Service Worker (static/sw.js) mit nachgebauten Browser-Schnittstellen.

Der Harness `sw_harness.cjs` führt den Worker unter Node aus. Ohne `node` im Pfad werden die
Tests übersprungen: Das Repo braucht zum Betrieb kein Node, nur diese Prüfung. In der CI
(Umgebungsvariable `CI`) ist ein fehlendes `node` dagegen ein Fehler, sonst fiele die Prüfung
dort unbemerkt weg.
"""

import json
import os
import shutil
import subprocess
import unittest

HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sw_harness.cjs")
NODE = shutil.which("node")
IN_CI = bool(os.environ.get("CI"))
CURRENT = "energy-shell-v1"
OLD = ("energy-shell-alt1", "energy-shell-alt2")


@unittest.skipIf(NODE is None and not IN_CI, "node nicht gefunden")
class ServiceWorkerTest(unittest.TestCase):
    def run_case(self, name):
        self.assertIsNotNone(NODE, "node fehlt, in der CI ist es Pflicht")
        done = subprocess.run(
            [NODE, HARNESS, name],
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_install_fills_the_cache_from_the_server_and_takes_over(self):
        self.assertEqual(
            self.run_case("install_ok"),
            {
                "rejected": False,
                "added": ["/ no-cache", "/main.js no-cache"],
                "skipWaiting": 1,
                "stored": ["/", "/main.js"],
                # eine vorgeladene Datei kommt danach ohne Netz
                "body": "vorgeladen",
                "fetched": [],
            },
        )

    def test_failed_install_removes_its_half_filled_cache_and_fails(self):
        self.assertEqual(
            self.run_case("install_fails_new_cache"),
            {
                "rejected": True,
                "message": "Netz weg",
                "order": [f"delete {CURRENT}", f"done {CURRENT}"],
                "skipWaiting": 0,
                # der schon geschriebene Teil ist mit dem Speicher verschwunden
                "stored": [],
            },
        )

    def test_failed_install_leaves_the_cache_of_the_active_worker(self):
        self.assertEqual(
            self.run_case("install_fails_cache_of_active_worker"),
            {"rejected": True, "message": "Netz weg", "order": [], "kept": True},
        )

    def test_failed_cleanup_does_not_hide_the_reason_the_install_failed(self):
        self.assertEqual(
            self.run_case("install_fails_and_cleanup_fails"),
            {
                "rejected": True,
                "message": "Netz weg",
                "warned": [
                    "Web-App: halber Speicher nicht gelöscht Error: nicht löschbar"
                ],
            },
        )

    def test_activation_deletes_every_old_cache_and_claims_after_that(self):
        # beide alten Speicher lassen sich nicht löschen: Warnung je Speicher, Aktivierung gelingt;
        # das Löschen ist erst später fertig (done), und erst danach übernimmt der Worker die Seiten
        result = self.run_case("activate_with_undeletable_old_caches")
        order = result.pop("order")
        self.assertEqual(
            result,
            {
                "rejected": False,
                "warned": [
                    f"Web-App: alter Speicher bleibt {name} Error: nicht löschbar"
                    for name in OLD
                ],
            },
        )
        # gleichzeitig oder nacheinander gelöscht ist gleich, nur „claim“ muss zuletzt kommen
        self.assertEqual(order[-1], "claim")
        self.assertCountEqual(
            order[:-1],
            [f"{step} {name}" for step in ("delete", "done") for name in OLD],
        )

    def test_activation_succeeds_when_the_caches_cannot_be_listed(self):
        self.assertEqual(
            self.run_case("activate_with_failing_enumeration"),
            {
                "rejected": False,
                "order": ["claim"],
                "warned": [
                    "Web-App: Speicher nicht aufzählbar Error: Aufzählung kaputt"
                ],
            },
        )

    def test_a_file_in_the_cache_is_served_without_the_network(self):
        self.assertEqual(
            self.run_case("fetch_hit_comes_from_storage"),
            {"body": "aus dem Speicher", "fetched": []},
        )

    def test_the_start_page_is_fetched_and_kept_under_the_root(self):
        self.assertEqual(
            self.run_case("fetch_start_page_is_kept_under_the_root"),
            {"body": "vom Server", "fetched": ["/ no-cache"], "stored": ["/"]},
        )

    def test_a_failed_answer_is_passed_on_but_not_kept(self):
        self.assertEqual(
            self.run_case("fetch_keeps_only_good_answers"),
            # die Antwort des Servers kommt unverändert durch, auch ihr Inhalt
            {"status": 404, "body": "vom Server", "stored": []},
        )

    def test_data_license_worker_posts_and_foreign_origins_bypass_the_cache(self):
        self.assertEqual(
            self.run_case("fetch_leaves_data_and_foreign_requests_alone"),
            {"handled": []},
        )

    def test_full_storage_still_delivers_the_file_but_does_not_keep_it(self):
        self.assertEqual(
            self.run_case("fetch_with_full_storage"),
            {
                "body": "vom Server",
                "stored": [],
                "warned": ["Web-App: nicht gespeichert /main.js Error: Speicher voll"],
            },
        )

    def test_failing_lookup_counts_as_a_miss_and_the_file_is_kept_afterwards(self):
        self.assertEqual(
            self.run_case("fetch_with_failing_lookup"),
            {
                "body": "vom Server",
                "stored": ["/main.js"],
                "warned": ["Web-App: Speicher nicht lesbar /main.js Error: Lesefehler"],
            },
        )

    def test_offline_without_a_hit_fails_the_request_and_keeps_nothing(self):
        self.assertEqual(
            self.run_case("fetch_offline_without_a_hit"),
            {"rejected": True, "message": "offline", "stored": []},
        )

    def test_unreadable_storage_falls_back_to_the_server(self):
        self.assertEqual(
            self.run_case("fetch_with_unreadable_storage"),
            {
                "body": "vom Server",
                "fetched": ["/main.js no-cache"],
                "warned": [
                    "Web-App: Speicher nicht lesbar /main.js Error: Speicher kaputt",
                    "Web-App: nicht gespeichert /main.js Error: Speicher kaputt",
                ],
            },
        )


if __name__ == "__main__":
    unittest.main()
