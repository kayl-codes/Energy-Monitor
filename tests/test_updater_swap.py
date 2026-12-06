"""Der Dateitausch des Updaters verliert nie Programm oder Daten (Vorfall 05.12.2026).

Auf der VM lag ein root-eigener Fremdordner im Programmordner. Der Tausch scheiterte an ihm,
der Rückweg ebenfalls, und der nächste Versuch löschte die einzige Kopie des Programms.
"""

import contextlib
import errno
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

from energie import updater
from energie.updater import (
    FAILED_FILE,
    MARKER_FILE,
    STATE_DIR,
    InstallError,
    UpdateError,
    UpdateWatcher,
    install,
    read_json,
    startup_guard,
)
from tests import test_updater as base

NEW_TAG = base.NEW_TAG
FOREIGN = "vor-wiederherstellung-20261203"
SWAP_FILE = "swap.json"
RUNS_AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


def denied(path):
    return PermissionError(13, "Permission denied", path)


@contextlib.contextmanager
def stuck(*paths):
    """`_move` und `rmtree` scheitern an diesen Pfaden, wie bei einem Ordner von root."""
    real_move, real_rmtree = updater._move, shutil.rmtree
    blocked = {os.path.normpath(p) for p in paths}

    def move(src, dst, *args, **kwargs):
        if os.path.normpath(src) in blocked:
            raise denied(src)
        return real_move(src, dst, *args, **kwargs)

    def rmtree(path, *args, **kwargs):
        if os.path.normpath(path) in blocked and not kwargs.get("ignore_errors"):
            raise denied(path)
        return real_rmtree(path, *args, **kwargs)

    with (
        mock.patch("energie.updater._move", move),
        mock.patch("shutil.rmtree", rmtree),
    ):
        yield


class SwapTestCase(base.TempDirTest):
    def setUp(self):
        super().setUp()
        self.put(self.app, {"energie.db": "DATEN"})
        self.state = os.path.join(self.app, STATE_DIR)
        self.backup = os.path.join(self.state, "backup")

    def path(self, rel):
        return os.path.join(self.app, *rel.split("/"))

    def new_release(self, version="0.9.1"):
        return self.archive(base.program(version))

    def confirm(self):
        """Wie der Wächter nach der Bestätigung einer laufenden Fassung."""
        os.remove(os.path.join(self.state, MARKER_FILE))
        os.remove(os.path.join(self.state, SWAP_FILE))

    def assert_no_discard(self):
        self.assertEqual(
            [n for n in os.listdir(self.state) if n.startswith("discard-")], []
        )

    def assert_program_and_data(self, version="0.9.0", msg=None):
        """Programm startbar (app.py, energie/, static/) und Daten da, mit Inhalt."""
        self.assertTrue(os.path.isfile(self.path("app.py")), msg)
        self.assertIn(version, self.read("energie/about.py"), msg)
        self.assertTrue(os.path.isfile(self.path("static/index.html")), msg)
        self.assertEqual(self.read("energie.db"), "DATEN", msg)
        self.assertEqual(self.read("data/energie.db"), "DB", msg)
        self.assertEqual(self.read("config.json"), "{}", msg)


class UnmovableForeignEntryTest(SwapTestCase):
    """Der Fall der VM: ein Eintrag im Programmordner, den das Update nicht verschieben kann."""

    def test_foreign_folder_is_left_alone_and_the_update_succeeds(self):
        foreign = self.path(FOREIGN)
        self.put(foreign, {"sicherung.txt": "WICHTIG"})
        with stuck(foreign):
            install(self.new_release(), self.app, NEW_TAG)
        self.assert_program_and_data("0.9.1")
        self.assertEqual(self.read(f"{FOREIGN}/sicherung.txt"), "WICHTIG")
        self.assertNotIn(FOREIGN, os.listdir(self.backup))

    @unittest.skipIf(os.name == "nt" or RUNS_AS_ROOT, "braucht Linux-Rechte ohne root")
    def test_foreign_folder_without_write_permission_is_left_alone(self):
        """Echte Rechte statt Attrappe: ein Ordner ohne Schreibrecht, wie der von root."""
        foreign = self.path(FOREIGN)
        self.put(foreign, {"sicherung.txt": "WICHTIG"})
        os.chmod(foreign, 0o555)
        self.addCleanup(os.chmod, foreign, 0o755)
        install(self.new_release(), self.app, NEW_TAG)
        self.assert_program_and_data("0.9.1")
        self.assertEqual(self.read(f"{FOREIGN}/sicherung.txt"), "WICHTIG")

    def test_three_attempts_around_a_foreign_folder_lose_nothing(self):
        """Nachstellung von repro_swap.py: drei Versuche, danach fehlte app.py."""
        foreign = self.path(FOREIGN)
        self.put(foreign, {"sicherung.txt": "WICHTIG"})
        with stuck(foreign):
            for attempt, version in enumerate(("0.9.1", "0.9.2", "0.9.3"), 1):
                install(self.new_release(version), self.app, f"v{version}")
                self.assert_program_and_data(version, f"Versuch {attempt}")
                self.assertEqual(self.read(f"{FOREIGN}/sicherung.txt"), "WICHTIG")
                self.assertNotIn(FOREIGN, os.listdir(self.backup))
                self.confirm()  # die neue Fassung läuft: sonst lehnt der nächste Tausch ab

    def test_unknown_entries_stay_and_known_program_names_are_swapped(self):
        self.put(self.app, {"notizen.txt": "MEINE", "docs/alt.md": "ALT"})
        install(
            self.archive(base.program("0.9.1", {"neu.txt": "N"})), self.app, NEW_TAG
        )
        self.assertEqual(self.read("notizen.txt"), "MEINE")  # kein Programmname
        self.assertEqual(self.read("old_only.py"), "x")
        self.assertFalse(
            os.path.exists(self.path("docs"))
        )  # Programmname, nicht mehr im Release
        self.assertEqual(self.read("neu.txt"), "N")  # Name aus dem Release

    def test_program_names_cover_every_entry_of_the_repository(self):
        """Ein neuer Eintrag im Hauptordner gehört in PROGRAM_NAMES, sonst bliebe er veraltet."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(updater.__file__)))
        try:
            listed = subprocess.run(
                ["git", "ls-files", "-z"],
                cwd=root,
                capture_output=True,
                check=True,
            ).stdout.decode("utf-8")
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("kein Git-Repository")
        top = {path.split("/")[0] for path in listed.split("\0") if path}
        top = {n for n in top if not n.startswith(".") and not updater._kept(n, ())}
        self.assertLessEqual(
            top,
            updater.PROGRAM_NAMES,
            "neuen Eintrag des Hauptordners in PROGRAM_NAMES (energie/updater.py) ergänzen",
        )


class FailedSwapTest(SwapTestCase):
    """Ein bekannter Programmeintrag lässt sich nicht verschieben."""

    def test_failed_move_restores_and_marks_the_release_as_failed_by_the_watcher(self):
        with stuck(self.path("static")), self.assertRaises(InstallError):
            install(self.new_release(), self.app, NEW_TAG)
        self.assert_program_and_data()
        self.assertFalse(os.path.exists(os.path.join(self.state, MARKER_FILE)))
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))

    def test_new_top_level_file_is_removed_again_when_the_move_in_fails(self):
        new = base.program("0.9.1", {"neu.txt": "N"})
        real_move = updater._move
        failed = []

        def failing_move(src, dst, *args, **kwargs):
            # `static` kommt zuletzt: neu.txt liegt dann schon im Programmordner
            if not failed and dst == self.path("static"):
                failed.append(src)
                raise OSError("Platte voll")
            return real_move(src, dst, *args, **kwargs)

        with (
            mock.patch("energie.updater._move", failing_move),
            self.assertRaises(InstallError),
        ):
            install(self.archive(new), self.app, NEW_TAG)
        self.assertFalse(os.path.exists(self.path("neu.txt")))
        self.assert_program_and_data()

    def test_repeated_attempts_after_a_failure_destroy_nothing(self):
        for attempt in (1, 2, 3):
            with stuck(self.path("static")), self.assertRaises(InstallError):
                install(self.new_release(), self.app, NEW_TAG)
            self.assert_program_and_data(msg=f"Versuch {attempt}")
        install(self.new_release(), self.app, NEW_TAG)  # Hindernis weg: klappt
        self.assert_program_and_data("0.9.1")

    def test_restore_error_keeps_the_backup_and_never_deletes_it_later(self):
        """Der Rückweg scheitert an `energie`: Backup und app.py bleiben, nichts wird gelöscht."""
        with (
            stuck(self.path("static"), os.path.join(self.backup, "energie")),
            self.assertRaises(updater.RestoreError),
        ):
            install(self.new_release(), self.app, NEW_TAG)
        self.assertEqual(self.read("app.py"), "import energie.about\n")
        self.assertIn("0.9.0", self.read(".update/backup/energie/about.py"))
        self.assertEqual(self.read("energie.db"), "DATEN")
        self.assertTrue(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        # zweiter Versuch, Hindernis besteht noch: verweigert, Backup unangetastet
        with (
            stuck(os.path.join(self.backup, "energie")),
            self.assertRaises(updater.RestoreError),
        ):
            install(self.new_release(), self.app, NEW_TAG)
        self.assertIn("0.9.0", self.read(".update/backup/energie/about.py"))
        self.assertEqual(self.read("energie.db"), "DATEN")

    def test_left_over_backup_is_put_back_before_the_next_update(self):
        """Selbstheilung: Rest eines gescheiterten Tauschs wird zurückgespielt, dann klappt es."""
        with (
            stuck(self.path("static"), os.path.join(self.backup, "energie")),
            self.assertRaises(updater.RestoreError),
        ):
            install(self.new_release(), self.app, NEW_TAG)
        self.assertFalse(os.path.isdir(self.path("energie")))
        install(self.new_release(), self.app, NEW_TAG)  # Hindernis weg
        self.assert_program_and_data("0.9.1")
        self.assertTrue(
            os.path.isfile(os.path.join(self.state, MARKER_FILE)), "Marke für den Start"
        )

    def test_left_over_backup_without_swap_state_is_healed_if_the_program_is_gone(self):
        """Zustand nach einem gescheiterten Tausch der Fassung 0.9.1-rc2 (keine Tauschmarke)."""
        os.makedirs(self.backup)
        for name in ("app.py", "energie", "static"):
            shutil.move(self.path(name), os.path.join(self.backup, name))
        install(self.new_release(), self.app, NEW_TAG)
        self.assert_program_and_data("0.9.1")
        # erst zurückgespielt, dann getauscht: Das Backup ist die alte Fassung, nicht gelöscht
        self.assertIn("0.9.0", self.read(".update/backup/energie/about.py"))

    def test_interrupted_swap_with_leftovers_sets_them_aside_after_healing(self):
        """Die Heilung gelingt, aber eine Datei im Backup ist inzwischen neu angelegt worden."""
        os.makedirs(self.backup)
        for name in ("app.py", "energie", "static"):
            shutil.move(self.path(name), os.path.join(self.backup, name))
        self.put(self.backup, {"energie.db": "ALT"})
        self.put(self.state, {SWAP_FILE: '{"state": "swapping", "out": [], "in": []}'})
        install(self.new_release(), self.app, NEW_TAG)
        self.assert_program_and_data("0.9.1")
        aside = [n for n in os.listdir(self.state) if n.startswith("backup-rest-")]
        self.assertEqual(len(aside), 1)
        self.assertEqual(self.read(f".update/{aside[0]}/energie.db"), "ALT")

    def test_names_in_a_tampered_swap_state_cannot_reach_outside_or_delete_data(self):
        outside = os.path.join(self.tmp, "aussen.txt")
        self.put(self.tmp, {"aussen.txt": "AUSSEN"})
        self.put(self.app, {"sub/x": "X", "neu.txt": "NEU"})
        self.put(self.state, {"backup/app.py": "ALT"})
        plan = {
            "state": "swapping",
            "out": [],
            "in": ["../aussen.txt", "sub/x", "..", "energie.db", "neu.txt"],
        }
        self.put(self.state, {SWAP_FILE: json.dumps(plan)})
        updater.restore(self.app, self.state, ())
        self.assertEqual(self.read("app.py"), "ALT")  # aus dem Backup zurückgeholt
        self.assertTrue(os.path.isfile(outside), "außerhalb des Programmordners")
        self.assertEqual(self.read("sub/x"), "X")  # Pfad statt Name: ignoriert
        self.assertEqual(self.read("energie.db"), "DATEN")  # Daten: nie angefasst
        self.assertFalse(os.path.exists(self.path("neu.txt")))  # echte Neuanlage
        self.assert_no_discard()

    def test_old_backup_holding_a_database_is_set_aside_not_deleted(self):
        """Rest von 0.9.1-rc1: die Datenbank liegt im Backup und ist die einzige Kopie."""
        self.put(self.state, {"backup/energie.db": "ALTE DATEN", "backup/app.py": "x"})
        install(self.new_release(), self.app, NEW_TAG)
        aside = [n for n in os.listdir(self.state) if n.startswith("backup-rest-")]
        self.assertEqual(len(aside), 1)
        self.assertEqual(self.read(f".update/{aside[0]}/energie.db"), "ALTE DATEN")
        self.assert_program_and_data("0.9.1")

    def test_old_confirmed_backup_is_replaced_when_the_program_is_intact(self):
        install(self.new_release("0.9.1"), self.app, NEW_TAG)
        os.remove(os.path.join(self.state, MARKER_FILE))  # bestätigt
        os.remove(os.path.join(self.state, SWAP_FILE))
        install(self.new_release("0.9.2"), self.app, "v0.9.2")
        self.assertIn("0.9.1", self.read(".update/backup/energie/about.py"))

    def test_new_version_goes_back_into_place_if_the_old_one_cannot_be_returned(self):
        """Der Rückweg legt die neue Fassung erst beiseite: Scheitert er, fehlt nichts."""
        real_write = updater.write_json

        def write(path, data):
            if os.path.basename(path) == MARKER_FILE:
                raise OSError("Platte voll")
            return real_write(path, data)

        with (
            mock.patch("energie.updater.write_json", write),
            stuck(os.path.join(self.backup, "static")),
            self.assertRaises(updater.RestoreError),
        ):
            install(self.new_release(), self.app, NEW_TAG)
        self.assertEqual(self.read("static/index.html"), "<p>0.9.1</p>")  # nicht weg
        self.assertEqual(self.read(".update/backup/static/index.html"), "<p>0.9.0</p>")
        self.assertEqual(self.read("energie.db"), "DATEN")
        self.assertEqual(
            read_json(os.path.join(self.state, SWAP_FILE))["state"], "restoring"
        )
        self.assert_no_discard()
        # Ein Folgeversuch hält das Backup nicht für das einer bestätigten Version
        # (Programm ist vollständig), löscht es nicht und holt es zurück, bevor er tauscht.
        with (
            stuck(os.path.join(self.backup, "static")),
            self.assertRaises(updater.RestoreError),
        ):
            install(self.new_release("0.9.2"), self.app, "v0.9.2")
        self.assertEqual(self.read(".update/backup/static/index.html"), "<p>0.9.0</p>")
        install(self.new_release("0.9.2"), self.app, "v0.9.2")
        self.assert_program_and_data("0.9.2")
        self.assertEqual(self.read(".update/backup/static/index.html"), "<p>0.9.0</p>")
        self.assert_no_discard()

    def test_unreadable_swap_state_counts_as_interrupted(self):
        install(self.new_release("0.9.1"), self.app, NEW_TAG)
        os.remove(os.path.join(self.state, MARKER_FILE))  # bestätigt
        self.put(self.state, {SWAP_FILE: "{kaputt"})
        install(self.new_release("0.9.2"), self.app, "v0.9.2")
        self.assert_program_and_data("0.9.2")
        # erst auf die alte Fassung zurück (Heilung), dann getauscht: Backup ist 0.9.0
        self.assertIn("0.9.0", self.read(".update/backup/energie/about.py"))

    def test_error_while_setting_the_old_backup_aside_is_an_install_error(self):
        self.put(self.state, {"backup/energie.db": "ALTE DATEN"})
        with (
            mock.patch("energie.updater._set_aside", side_effect=OSError("gesperrt")),
            self.assertRaises(InstallError),
        ):
            install(self.new_release(), self.app, NEW_TAG)
        self.assertEqual(self.read(".update/backup/energie.db"), "ALTE DATEN")
        self.assert_program_and_data()

    @unittest.skipIf(os.name == "nt" or RUNS_AS_ROOT, "braucht Linux-Rechte ohne root")
    def test_preflight_stops_before_anything_is_moved(self):
        """Ein Ordner ohne Schreibrecht lässt sich nicht verschieben, wie der Ordner von root."""
        os.chmod(self.path("static"), 0o555)
        self.addCleanup(os.chmod, self.path("static"), 0o755)
        with self.assertRaises(InstallError) as caught:
            install(self.new_release(), self.app, NEW_TAG)
        self.assertIn("static", str(caught.exception))
        self.assert_program_and_data()
        self.assertFalse(
            os.path.exists(self.backup)
        )  # nichts angelegt, nichts verschoben

    def test_preflight_with_denied_access_stops_before_anything_is_moved(self):
        real_access = os.access
        target = self.path("static")

        def access(path, mode, *args, **kwargs):
            if os.path.normpath(path) == target and mode & os.W_OK:
                return False
            return real_access(path, mode, *args, **kwargs)

        with (
            mock.patch("os.access", access),
            mock.patch(
                "energie.updater._move", side_effect=AssertionError("verschoben")
            ),
            self.assertRaises(InstallError) as caught,
        ):
            install(self.new_release(), self.app, NEW_TAG)
        self.assertIn("static", str(caught.exception))
        self.assert_program_and_data()


class RollbackFailureTest(SwapTestCase):
    def test_rollback_keeps_what_was_created_in_the_program_folder_since(self):
        install(self.new_release(), self.app, NEW_TAG)
        self.put(self.app, {f"{FOREIGN}/x.txt": "SPÄTER"})
        for _ in range(updater.MAX_START_ATTEMPTS + 1):
            startup_guard(self.app)
        self.assert_program_and_data()
        self.assertEqual(self.read(f"{FOREIGN}/x.txt"), "SPÄTER")

    def test_rollback_with_a_stuck_new_folder_keeps_the_backup_and_retries_later(self):
        install(self.new_release(), self.app, NEW_TAG)
        for _ in range(updater.MAX_START_ATTEMPTS):
            startup_guard(self.app)
        with stuck(self.path("static")):
            self.assertFalse(
                startup_guard(self.app)
            )  # Rückfall nicht möglich, läuft weiter
        self.assertEqual(self.read(".update/backup/static/index.html"), "<p>0.9.0</p>")
        self.assertTrue(os.path.isfile(os.path.join(self.state, MARKER_FILE)))
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertTrue(
            failed["incomplete"], "die Oberfläche warnt vor dem halben Stand"
        )
        self.assertTrue(
            startup_guard(self.app)
        )  # Hindernis weg: jetzt klappt der Rückfall
        self.assert_program_and_data()
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertEqual(failed["tag"], NEW_TAG)
        self.assertNotIn("incomplete", failed)

    def test_new_watcher_after_a_failed_rollback_at_start_does_not_confirm(self):
        """Der Start scheitert beim Rückfall; der Wächter des neuen Prozesses weiß davon nichts."""
        install(self.new_release(), self.app, NEW_TAG)
        for _ in range(updater.MAX_START_ATTEMPTS):
            startup_guard(self.app)
        with stuck(self.path("static")):
            self.assertFalse(startup_guard(self.app))
            restarts = []
            watcher = UpdateWatcher(
                base.FakeStore(), self.app, lambda: restarts.append(1), lambda: True
            )
            with self.assertLogs("energie", "ERROR"):
                self.assertEqual(watcher.tick(), "rollback_failed")  # nicht „confirmed“
        self.assertTrue(watcher.status()["pending"])
        self.assertTrue(read_json(os.path.join(self.state, FAILED_FILE))["incomplete"])
        self.assertTrue(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        self.assertEqual(restarts, [])
        fresh = UpdateWatcher(
            base.FakeStore(), self.app, lambda: restarts.append(1), lambda: True
        )
        self.assertEqual(fresh.tick(), "rolled_back")  # Hindernis weg
        self.assertEqual(restarts, [1])
        self.assert_program_and_data()
        self.assert_no_discard()

    def test_successful_rollback_clears_aside_folders_of_earlier_attempts(self):
        install(self.new_release(), self.app, NEW_TAG)
        self.put(self.state, {"discard-vorher/static/index.html": "<p>NEU</p>"})
        for _ in range(updater.MAX_START_ATTEMPTS + 1):
            startup_guard(self.app)
        self.assert_program_and_data()
        self.assert_no_discard()

    def test_confirmed_version_drops_the_swap_state(self):
        install(self.new_release(), self.app, NEW_TAG)
        self.assertTrue(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        watcher = UpdateWatcher(base.FakeStore(), self.app, lambda: None, lambda: True)
        self.assertEqual(watcher.tick(), "confirmed")
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))


class WatcherSwapFailureTest(SwapTestCase):
    """Der Wächter versucht ein gescheitertes Update nicht im Minutentakt neu."""

    def setUp(self):
        super().setUp()
        self.restarts = []
        self.healthy = True
        self.download_calls = []
        self.watcher = UpdateWatcher(
            base.FakeStore(),
            self.app,
            lambda: self.restarts.append(1),
            lambda: self.healthy,
        )
        self.watcher.save(
            {"enabled": True, "repo": "kayl-codes/Energy-Monitor", "token": "T0K"}
        )

        def fake_download(_repo, tag, _token, target):
            self.download_calls.append(tag)
            base.make_archive(target, base.program(tag.lstrip("v")))

        for name, fn in (
            ("fetch_releases", lambda *_a, **_k: ([base.release(NEW_TAG)], "etag-1")),
            ("download", fake_download),
        ):
            patcher = mock.patch(f"energie.updater.{name}", fn)
            patcher.start()
            self.addCleanup(patcher.stop)

    def failing_swap(self):
        return stuck(self.path("static"))

    def test_failed_swap_is_not_retried_and_is_shown_as_warning(self):
        with self.failing_swap():
            self.watcher.tick()
            self.assertEqual(len(self.download_calls), 1)
            self.assertEqual(self.restarts, [])
            self.watcher._last_run = float("-inf")  # nächster Takt
            self.watcher.tick()
        self.assertEqual(self.download_calls, [NEW_TAG], "kein zweiter Versuch")
        self.assertEqual(
            read_json(os.path.join(self.app, STATE_DIR, FAILED_FILE))["tag"], NEW_TAG
        )
        self.assertIn(NEW_TAG, self.watcher.warning())
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertTrue(os.path.isfile(self.path("app.py")))
        self.assertEqual(self.read("energie.db"), "DATEN")

    def test_failing_failure_marker_does_not_hide_the_reason(self):
        with (
            self.failing_swap(),
            mock.patch(
                "energie.updater.mark_failed", side_effect=OSError("Platte voll")
            ),
        ):
            self.watcher.tick()
        error = self.watcher.status()["error"]
        self.assertIn("Dateien ließen sich nicht ersetzen", error)
        self.assertNotIn("Interner Fehler", error)

    def test_incomplete_program_after_a_failed_restore_is_called_by_name(self):
        with (
            stuck(
                self.path("static"),
                os.path.join(self.app, STATE_DIR, "backup", "energie"),
            ),
        ):
            self.watcher.tick()
        failed = read_json(os.path.join(self.app, STATE_DIR, FAILED_FILE))
        self.assertTrue(failed["incomplete"])
        warning = self.watcher.warning()
        self.assertIn("unvollständig", warning)
        self.assertNotIn("wiederhergestellt (", warning)
        self.assertEqual(self.restarts, [])
        self.assertTrue(os.path.isfile(self.path("app.py")))

    def test_failed_rollback_does_not_restart_and_waits_before_the_next_try(self):
        self.watcher.tick()
        self.healthy = False
        self.watcher.tick()
        self.watcher.tick()
        clock = [1000.0]
        with (
            mock.patch("energie.updater.time.monotonic", lambda: clock[0]),
            stuck(self.path("static")),
            self.assertLogs("energie", "ERROR"),
            mock.patch.object(updater, "rollback", wraps=updater.rollback) as spy,
        ):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
            restarts = len(self.restarts)
            self.assertEqual(spy.call_count, 1)
            self.assertEqual(self.watcher.tick(), "rollback_failed")
            self.assertEqual(spy.call_count, 1, "zu früh: kein neuer Versuch")
        self.assertEqual(len(self.restarts), restarts)
        self.assertEqual(self.read(".update/backup/static/index.html"), "<p>0.9.0</p>")
        self.assertIn(
            "Rückfall auf die alte Version nicht möglich", self.watcher.warning()
        )
        self.healthy = True  # das halbe Programm antwortet: trotzdem nicht bestätigen
        with mock.patch("energie.updater.time.monotonic", lambda: clock[0]):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertTrue(self.watcher.status()["pending"])
        self.assertTrue(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        clock[0] += updater.ROLLBACK_RETRY_S + 1
        with mock.patch("energie.updater.time.monotonic", lambda: clock[0]):
            self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assertNotIn("nicht möglich", self.watcher.warning())  # der Rückfall gelang
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertTrue(os.path.isfile(self.path("app.py")))
        self.assertEqual(self.read("energie.db"), "DATEN")

    def test_failed_rollback_without_swap_state_is_not_confirmed_either(self):
        """Die Tauschmarke ließ sich nicht schreiben: der Merker des Wächters hält allein."""
        self.watcher.tick()
        self.healthy = False
        self.watcher.tick()
        self.watcher.tick()
        with (
            mock.patch.object(updater, "_begin_restore"),  # Marke bleibt auf „done“
            stuck(self.path("static")),
            self.assertLogs("energie", "ERROR"),
        ):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertEqual(
            read_json(os.path.join(self.state, SWAP_FILE))["state"], "done"
        )
        self.healthy = True  # das halbe Programm antwortet: trotzdem nicht bestätigen
        self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertTrue(self.watcher.status()["pending"])
        self.assertTrue(os.path.isfile(self.path("app.py")))
        self.assertEqual(self.read("energie.db"), "DATEN")

    def test_update_is_refused_while_the_last_one_is_unconfirmed(self):
        self.watcher.tick()
        self.assertTrue(self.watcher.status()["pending"])
        with self.assertRaises(UpdateError):
            install(self.new_unconfirmed_archive(), self.app, "v0.9.2")
        self.assertIn("0.9.1", self.read("energie/about.py"))
        self.assertIn("0.9.0", self.read(".update/backup/energie/about.py"))

    def new_unconfirmed_archive(self):
        return self.archive(base.program("0.9.2"))


class MoveTest(unittest.TestCase):
    """Verschieben ist Umbenennen: Es gelingt ganz oder ändert nichts, nie eine Teilkopie."""

    def test_a_failed_rename_does_not_fall_back_to_copying(self):
        with (
            mock.patch("os.rename", side_effect=denied("x")),
            mock.patch("shutil.move", side_effect=AssertionError("kopiert")),
            self.assertRaises(PermissionError),
        ):
            updater._move("a", "b")

    def test_across_drives_it_copies(self):
        exdev = OSError(errno.EXDEV, "Invalid cross-device link")
        with (
            mock.patch("os.rename", side_effect=exdev),
            mock.patch("shutil.move") as copy,
        ):
            updater._move("a", "b")
        copy.assert_called_once_with("a", "b")


if __name__ == "__main__":
    sys.exit(unittest.main())
