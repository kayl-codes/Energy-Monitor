"""Der Dateitausch des Updaters verliert nie Programm oder Daten (Vorfall 05.12.2026).

Auf der VM lag ein root-eigener Fremdordner im Programmordner. Der Tausch scheiterte an ihm,
der Rückweg ebenfalls, und der nächste Versuch löschte die einzige Kopie des Programms.
"""

import contextlib
import errno
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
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
    write_json,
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

    def aside_dirs(self):
        return [n for n in os.listdir(self.state) if n.startswith("backup-rest-")]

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


class NameCaseTest(SwapTestCase):
    """Ein Eintrag, der sich vom Namen im Release nur in der Groß- und Kleinschreibung unterscheidet."""

    def setUp(self):
        super().setUp()
        self.put(self.app, {"Docs/alt.md": "ALT"})

    def docs_release(self):
        return self.archive(base.program("0.9.1", {"docs/neu.md": "NEU"}))

    def test_the_old_entry_is_part_of_the_plan(self):
        """Ohne Windows nachgestellt: `normcase` vergleicht ohne Groß- und Kleinschreibung."""
        # `werkzeug` steht nicht in PROGRAM_NAMES, `readme.md` nicht im Release
        self.put(self.app, {"werkzeug/alt.py": "ALT", "readme.md": "ALT"})
        tree = os.path.join(self.tmp, "tree")
        self.put(tree, {"docs/neu.md": "NEU", "Werkzeug/neu.py": "NEU"})
        with mock.patch("os.path.normcase", str.lower):
            _backup, plan = updater._prepare_swap(self.app, tree, self.state, ())
        self.assertLessEqual({"Docs", "werkzeug", "readme.md"}, set(plan["out"]))
        self.assertEqual(plan["in"], ["Werkzeug", "docs"])

    def test_an_entry_that_is_old_under_another_spelling_is_not_removed_as_new(self):
        self.put(self.app, {"neu.txt": "N", "Zwei.txt": "Z"})
        plan = {"in": ["neu.txt", "Zwei.txt"], "out": ["Neu.txt", "zwei.txt"]}
        with mock.patch("os.path.normcase", str.lower):
            self.assertEqual(updater._drop_new_only(self.app, plan, ()), [])
        self.assertEqual(self.read("neu.txt"), "N")
        self.assertEqual(self.read("Zwei.txt"), "Z")

    @unittest.skipUnless(sys.platform.startswith("linux"), "braucht Linux")
    def test_another_spelling_is_a_foreign_entry_under_linux(self):
        install(self.docs_release(), self.app, NEW_TAG)
        self.assertEqual(self.read("Docs/alt.md"), "ALT")
        self.assertEqual(self.read("docs/neu.md"), "NEU")

    @unittest.skipUnless(os.name == "nt", "braucht ein Dateisystem wie unter Windows")
    def test_the_update_replaces_the_entry_and_keeps_the_old_one_in_the_backup(self):
        install(self.docs_release(), self.app, NEW_TAG)
        self.assert_program_and_data("0.9.1")
        self.assertEqual(self.read("docs/neu.md"), "NEU")
        with open(os.path.join(self.backup, "Docs", "alt.md"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "ALT")

    @unittest.skipUnless(os.name == "nt", "braucht ein Dateisystem wie unter Windows")
    def test_a_failed_update_brings_the_old_entry_back(self):
        with stuck(self.path("static")), self.assertRaises(InstallError):
            install(self.docs_release(), self.app, NEW_TAG)
        self.assert_program_and_data()
        self.assertIn("Docs", os.listdir(self.app))
        self.assertEqual(self.read("Docs/alt.md"), "ALT")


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
        self.assertEqual(self.aside_dirs(), [], "ein löschbares Backup wird gelöscht")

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

    def test_failing_preflight_after_healing_leaves_a_complete_old_program(self):
        with (
            stuck(self.path("static"), os.path.join(self.backup, "energie")),
            self.assertRaises(updater.RestoreError),
        ):
            install(self.new_release(), self.app, NEW_TAG)
        with (
            mock.patch.object(updater, "_preflight", side_effect=denied("static")),
            self.assertRaises(InstallError),
        ):
            install(self.new_release(), self.app, NEW_TAG)
        self.assert_program_and_data()  # die Selbstheilung hat die alte Fassung zurückgeholt

    def test_undeletable_old_backup_is_set_aside_and_the_update_goes_on(self):
        """Ein Ordner von root im alten Backup: Das Update läuft, der Rest liegt daneben."""
        install(self.new_release(), self.app, NEW_TAG)
        self.confirm()
        self.put(self.backup, {"hinweis.txt": "ALT"})
        with stuck(self.backup), self.assertLogs("energie", "WARNING") as logs:
            install(self.archive(base.program("0.9.2")), self.app, "v0.9.2")
        self.assert_program_and_data("0.9.2")
        self.assertIn("0.9.1", self.read(".update/backup/energie/about.py"))
        self.assertFalse(os.path.exists(os.path.join(self.backup, "hinweis.txt")))
        (aside,) = self.aside_dirs()
        with open(os.path.join(self.state, aside, "energie", "about.py")) as f:
            self.assertIn("0.9.0", f.read())
        with open(os.path.join(self.state, aside, "hinweis.txt")) as f:
            self.assertEqual(f.read(), "ALT")
        # beide Hinweise stehen im Protokoll: Ursache und Pfad des Rests
        self.assertTrue(any("nicht löschen" in line for line in logs.output))
        self.assertTrue(
            any("von Hand gelöscht" in line and aside in line for line in logs.output)
        )

    def test_the_update_after_a_set_aside_backup_is_not_blocked(self):
        """Vorher blieb das halb gelöschte Backup stehen und blockierte jedes weitere Update."""
        install(self.new_release(), self.app, NEW_TAG)
        self.confirm()
        with stuck(self.backup), self.assertLogs("energie", "WARNING"):
            install(self.archive(base.program("0.9.2")), self.app, "v0.9.2")
        self.confirm()
        install(self.archive(base.program("0.9.3")), self.app, "v0.9.3")
        self.assert_program_and_data("0.9.3")
        self.assertIn("0.9.2", self.read(".update/backup/energie/about.py"))
        self.assertEqual(
            len(self.aside_dirs()), 1, "der Rest wird nicht noch einmal angefasst"
        )

    def test_failing_removal_and_failing_set_aside_stop_the_update_and_change_nothing(
        self,
    ):
        install(self.new_release(), self.app, NEW_TAG)
        self.confirm()
        with (
            stuck(self.backup),
            mock.patch(
                "energie.updater._set_aside", side_effect=OSError("gesperrt")
            ) as aside,
            self.assertLogs("energie", "WARNING"),
            self.assertRaisesRegex(InstallError, "Dateien ließen sich nicht ersetzen"),
        ):
            install(self.archive(base.program("0.9.2")), self.app, "v0.9.2")
        aside.assert_called_once()
        self.assert_program_and_data("0.9.1")
        self.assertIn("0.9.0", self.read(".update/backup/energie/about.py"))
        self.assertEqual(self.aside_dirs(), [])
        # ist die Sperre weg, geht das nächste Update durch
        install(self.archive(base.program("0.9.2")), self.app, "v0.9.2")
        self.assert_program_and_data("0.9.2")

    @unittest.skipIf(os.name == "nt" or RUNS_AS_ROOT, "braucht Linux-Rechte ohne root")
    def test_old_backup_with_a_folder_without_write_permission_is_set_aside(self):
        """Echte Rechte statt Attrappe: Ein Ordner wie der von root hält das Backup fest."""
        install(self.new_release(), self.app, NEW_TAG)
        self.confirm()
        locked = os.path.join(self.backup, "energie", "gesperrt")
        self.put(locked, {"datei.txt": "ALT"})
        os.chmod(locked, 0o555)
        self.addCleanup(self.unlock_all)
        with self.assertLogs("energie", "WARNING"):
            install(self.archive(base.program("0.9.2")), self.app, "v0.9.2")
        self.assert_program_and_data("0.9.2")
        self.assertIn("0.9.1", self.read(".update/backup/energie/about.py"))
        (aside,) = self.aside_dirs()
        kept = os.path.join(self.state, aside, "energie", "gesperrt")
        self.assertEqual(stat.S_IMODE(os.stat(kept).st_mode), 0o555)
        with open(os.path.join(kept, "datei.txt")) as f:
            self.assertEqual(f.read(), "ALT")
        # der Rest bleibt liegen, das nächste Update läuft ohne ihn anzufassen
        self.confirm()
        install(self.archive(base.program("0.9.3")), self.app, "v0.9.3")
        self.assert_program_and_data("0.9.3")
        self.assertEqual(self.aside_dirs(), [aside])
        self.assertTrue(os.path.isfile(os.path.join(kept, "datei.txt")))

    def unlock_all(self):
        """Aufräumen: Ordner ohne Schreibrecht wieder freigeben, sonst bleibt der Testordner stehen."""
        for root, dirs, _files in os.walk(self.state):
            for name in dirs:
                os.chmod(os.path.join(root, name), 0o755)

    def test_interrupted_swap_without_update_marker_is_healed_before_the_next_update(
        self,
    ):
        """Prozess endete zwischen Tausch und Marke: 0.9.1 wurde nie bestätigt, 0.9.0 nicht verlieren."""
        install(self.new_release(), self.app, NEW_TAG)
        os.remove(
            os.path.join(self.state, MARKER_FILE)
        )  # Abbruch vor dem Schreiben der Marke
        self.assertEqual(
            read_json(os.path.join(self.state, SWAP_FILE))["state"], "done"
        )
        install(self.archive(base.program("0.9.2")), self.app, "v0.9.2")
        self.assert_program_and_data("0.9.2")
        self.assertIn(
            "0.9.0",
            self.read(".update/backup/energie/about.py"),
            "die zuletzt bestätigte Fassung bleibt gesichert, nicht die unbestätigte",
        )
        self.assertEqual(
            read_json(os.path.join(self.state, SWAP_FILE))["state"], "done"
        )
        self.assertEqual(
            read_json(os.path.join(self.state, MARKER_FILE))["to"], "v0.9.2"
        )

    def test_confirmed_backup_survives_a_failing_preflight(self):
        install(self.new_release(), self.app, NEW_TAG)
        self.confirm()
        with (
            mock.patch.object(
                updater, "_preflight", side_effect=InstallError("Rechte")
            ),
            self.assertRaises(InstallError),
        ):
            install(self.archive(base.program("0.9.2")), self.app, "v0.9.2")
        self.assertIn("0.9.0", self.read(".update/backup/energie/about.py"))
        self.assert_program_and_data("0.9.1")

    def test_legacy_backup_is_kept_if_the_user_interface_folder_is_missing(self):
        """Ältere Fassung ohne Tauschmarke: app.py und energie/ allein reichen nicht als „heil“."""
        os.makedirs(self.backup)
        self.put(self.state, {"backup/static/index.html": "<p>ALT</p>"})
        shutil.rmtree(self.path("static"))
        install(self.new_release(), self.app, NEW_TAG)
        # die alte Oberfläche aus dem Backup kam zurück, bevor sie wieder ins Backup wanderte
        self.assertEqual(self.read(".update/backup/static/index.html"), "<p>ALT</p>")
        self.assertEqual(self.read("static/index.html"), "<p>0.9.1</p>")
        self.assert_program_and_data("0.9.1")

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

    def test_new_entries_stay_while_the_old_version_is_not_back_yet(self):
        install(
            self.archive(base.program("0.9.1", {"extras/x.txt": "X", "neu.py": "N"})),
            self.app,
            NEW_TAG,
        )
        for _ in range(updater.MAX_START_ATTEMPTS):
            startup_guard(self.app)
        with stuck(self.path("static")):
            self.assertFalse(startup_guard(self.app))
        self.assertEqual(
            self.read("neu.py"), "N", "das halbe Programm braucht sie noch"
        )
        self.assertTrue(os.path.isdir(self.path("extras")))
        self.assertTrue(os.path.isfile(self.path("app.py")))
        self.assertEqual(self.read("energie.db"), "DATEN")
        marker = read_json(os.path.join(self.state, SWAP_FILE))
        self.assertEqual(marker["state"], "restoring")
        self.assertNotIn("old_back", marker, "das Alte ist noch nicht zurück")
        self.assertTrue(startup_guard(self.app))  # Hindernis weg
        self.assertFalse(os.path.exists(self.path("neu.py")))
        self.assertFalse(os.path.exists(self.path("extras")))
        self.assert_program_and_data()

    def test_leftovers_of_a_failed_swap_are_named_in_the_error(self):
        real_write = updater.write_json

        def write(path, data):
            if os.path.basename(path) == SWAP_FILE and data.get("state") == "done":
                raise OSError("Platte voll")
            return real_write(path, data)

        archive = self.archive(base.program("0.9.1", {"extras/x.txt": "X"}))
        with (
            mock.patch.object(updater, "write_json", write),
            stuck(self.path("extras")),
            self.assertLogs("energie", "WARNING"),
            self.assertRaisesRegex(
                updater.InstallError,
                "Dateien ließen sich nicht ersetzen: .*; Reste der neuen Fassung bleiben liegen: extras",
            ),
        ):
            install(archive, self.app, NEW_TAG)
        self.assert_program_and_data()

    def test_leftovers_are_named_when_the_update_marker_cannot_be_written(self):
        real_write = updater.write_json

        def write(path, data):
            if os.path.basename(path) == MARKER_FILE:
                raise OSError("Platte voll")
            return real_write(path, data)

        archive = self.archive(base.program("0.9.1", {"extras/x.txt": "X"}))
        with (
            mock.patch.object(updater, "write_json", write),
            stuck(self.path("extras")),
            self.assertLogs("energie", "WARNING"),
            self.assertRaisesRegex(
                updater.InstallError,
                "Update-Marke nicht schreibbar: .*; Reste der neuen Fassung bleiben liegen: extras",
            ),
        ):
            install(archive, self.app, NEW_TAG)
        self.assert_program_and_data()

    def test_a_dangling_link_as_swap_marker_is_an_invalid_marker_not_a_missing_one(
        self,
    ):
        link = os.path.join(self.state, SWAP_FILE)
        os.makedirs(self.state, exist_ok=True)
        try:
            os.symlink(os.path.join(self.state, "gibt-es-nicht"), link)
        except (OSError, NotImplementedError):
            self.skipTest("keine Symlinks erlaubt")
        self.assertEqual(updater._swap_state(self.state), "")

    def test_new_entry_that_cannot_be_removed_is_reported_but_does_not_block_the_rollback(
        self,
    ):
        install(
            self.archive(base.program("0.9.1", {"extras/x.txt": "X"})),
            self.app,
            NEW_TAG,
        )
        for _ in range(updater.MAX_START_ATTEMPTS):
            startup_guard(self.app)
        with stuck(self.path("extras")):
            self.assertTrue(startup_guard(self.app))  # die alte Fassung ist ganz zurück
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        self.assertTrue(
            os.path.isdir(self.path("extras")), "bleibt liegen, wird gemeldet"
        )
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertIn("extras", failed["reason"])
        self.assertNotIn("incomplete", failed)
        self.assert_program_and_data()

    def test_leftovers_are_appended_to_the_reason_and_listed_at_most_five_times(self):
        names = [f"extra{i}" for i in range(7)]
        install(
            self.archive(base.program("0.9.1", {f"{n}/x.txt": "X" for n in names})),
            self.app,
            NEW_TAG,
        )
        for _ in range(updater.MAX_START_ATTEMPTS):
            startup_guard(self.app)
        with stuck(*(self.path(n) for n in names)):
            self.assertTrue(startup_guard(self.app))
        reason = read_json(os.path.join(self.state, FAILED_FILE))["reason"]
        self.assertIn("Reste der neuen Fassung bleiben liegen", reason)
        self.assertEqual(sum(n in reason for n in names), 5)
        self.assertGreater(len(reason.split(";")[0]), 0, "der Grund steht davor")

    def test_an_old_entry_that_is_nowhere_any_more_makes_the_restore_fail(self):
        install(
            self.archive(base.program("0.9.1", {"extras/x.txt": "X"})),
            self.app,
            NEW_TAG,
        )
        shutil.rmtree(os.path.join(self.backup, "static"))  # Backup beschädigt
        shutil.rmtree(self.path("static"))
        for _ in range(updater.MAX_START_ATTEMPTS):
            startup_guard(self.app)
        with self.assertRaisesRegex(
            updater.RestoreError, "von Hand wiederherstellen: static"
        ):
            updater.rollback(self.app, "Test", updater.read_marker(self.app))
        marker = read_json(os.path.join(self.state, SWAP_FILE))
        self.assertEqual(marker["state"], "restoring")
        self.assertNotIn("old_back", marker, "ein alter Eintrag fehlt")
        self.assertTrue(os.path.isdir(self.backup), "das Backup bleibt")
        self.assertTrue(
            os.path.isdir(self.path("extras")), "neue Einträge bleiben, solange es hakt"
        )

    def test_an_old_entry_that_was_never_moved_is_not_reported_missing(self):
        """Tausch abgebrochen, bevor der Eintrag verschoben wurde: er liegt noch im Programm."""
        plan = {"out": ["static", "energie"], "in": []}
        self.assertEqual(updater._missing_old(self.app, plan, ()), [])
        self.assertEqual(
            updater._missing_old(self.app, {"out": ["gibt-es-nicht"]}, ()),
            ["gibt-es-nicht: fehlt im Backup und im Programm"],
        )

    def test_hidden_names_are_never_part_of_a_plan(self):
        os.makedirs(self.state, exist_ok=True)
        self.assertEqual(updater._plain_names([".update", "x", ".git"]), ["x"])
        plan = {"in": [".update", "extras"], "out": []}
        self.assertEqual(updater._drop_new_only(self.app, plan, ()), [])
        self.assertTrue(os.path.isdir(self.state), "`.update` bleibt")

    def test_a_marker_with_a_null_state_is_present_but_invalid(self):
        os.makedirs(self.state, exist_ok=True)
        self.assertIsNone(updater._swap_state(self.state))
        for content in ('{"state": null}', '{"state": 3}', "kaputt"):
            with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
                fh.write(content)
            self.assertEqual(updater._swap_state(self.state), "", content)

    def test_hidden_helper_entries_in_the_backup_are_not_put_back(self):
        install(self.new_release(), self.app, NEW_TAG)
        self.put(
            self.backup, {".gone-1-static/x.txt": "REST", ".part-2-app.py": "TEIL"}
        )
        for _ in range(updater.MAX_START_ATTEMPTS + 1):
            startup_guard(self.app)
        self.assert_program_and_data()
        self.assertFalse(os.path.exists(self.path(".gone-1-static")))
        self.assertFalse(os.path.exists(self.path(".part-2-app.py")))

    def test_the_new_version_is_not_put_back_over_an_old_entry_that_is_in_place(self):
        """`_move` scheitert nach vollständigem Zurückholen: die Beiseitegelegte bleibt weg."""
        os.makedirs(self.backup)
        self.put(self.backup, {"neuer-name.txt": "ALT"})
        self.put(self.app, {"neuer-name.txt": "NEU"})
        real_move = updater._move

        def move(src, dst):
            real_move(src, dst)
            if os.path.dirname(src) == self.backup:
                raise denied(src)  # der Eintrag liegt, der Fehler kommt trotzdem

        aside_dir = os.path.join(self.state, "discard-test")
        os.makedirs(aside_dir)
        problems = []
        with (
            mock.patch.object(updater, "_move", move),
            mock.patch.object(updater, "_undo_aside") as undo,
        ):
            updater._put_back(
                self.app, self.backup, aside_dir, "neuer-name.txt", (), problems
            )
        self.assertEqual(len(problems), 1)
        undo.assert_not_called()
        self.assertEqual(self.read("neuer-name.txt"), "ALT")

    def test_names_with_a_null_character_or_a_drive_are_not_plain_names(self):
        self.assertEqual(updater._plain_names(["a", "b\0c", "d/e", ".."]), ["a"])
        if os.name == "nt":
            self.assertEqual(updater._plain_names(["D:wichtig.dat", "x"]), ["x"])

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
        now = 1000.0
        with (
            mock.patch("energie.updater.time.monotonic", return_value=now),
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
        with mock.patch("energie.updater.time.monotonic", return_value=now):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertTrue(self.watcher.status()["pending"])
        self.assertTrue(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        later = now + updater.ROLLBACK_RETRY_S + 1
        with mock.patch("energie.updater.time.monotonic", return_value=later):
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

    def test_rollback_does_not_run_while_an_update_check_is_running(self):
        self.watcher.tick()
        self.healthy = False
        self.watcher.tick()
        self.watcher.tick()
        with (
            self.watcher._lock,
            mock.patch.object(updater, "rollback") as spy,
        ):
            self.assertEqual(self.watcher.tick(), "busy")
            self.assertEqual(self.watcher.tick(), "busy")
        spy.assert_not_called()
        self.assertEqual(self.watcher.tick(), "rolled_back")

    def test_new_watcher_does_not_confirm_after_a_failed_rollback_even_without_swap_state(
        self,
    ):
        """Die Tauschmarke ließ sich nicht schreiben; die Fehlmarke „incomplete“ hält allein."""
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
            self.assertTrue(
                read_json(os.path.join(self.state, FAILED_FILE))["incomplete"]
            )
            fresh = UpdateWatcher(
                base.FakeStore(), self.app, lambda: None, lambda: True
            )
            self.assertEqual(fresh.tick(), "rollback_failed")  # nicht „confirmed“
        self.assertTrue(fresh.status()["pending"])
        self.assertEqual(self.read("energie.db"), "DATEN")
        later = UpdateWatcher(base.FakeStore(), self.app, lambda: None, lambda: True)
        self.assertEqual(later.tick(), "rolled_back")  # Hindernis weg
        self.assert_program_and_data()

    def test_confirmation_keeps_the_update_marker_if_the_swap_state_stays(self):
        self.watcher.tick()
        real_remove = os.remove

        def remove(path):
            if os.path.basename(path) == SWAP_FILE:
                raise denied(path)
            return real_remove(path)

        with mock.patch("os.remove", remove), self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "confirmed")
            self.assertIn("nicht aufräumen", self.watcher.warning())
        self.assertTrue(os.path.isfile(os.path.join(self.state, MARKER_FILE)))
        self.assert_program_and_data("0.9.1")
        self.retry_clean_up()
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        self.assertFalse(os.path.exists(os.path.join(self.state, MARKER_FILE)))

    def test_failed_swap_is_not_retried_even_if_the_failure_marker_cannot_be_written(
        self,
    ):
        with (
            self.failing_swap(),
            mock.patch(
                "energie.updater.mark_failed", side_effect=OSError("Platte voll")
            ),
        ):
            self.watcher.tick()
            self.watcher._last_run = float("-inf")  # nächster Takt
            self.watcher.tick()
        self.assertEqual(self.download_calls, [NEW_TAG], "kein zweiter Versuch")
        self.assertTrue(os.path.isfile(self.path("app.py")))
        self.assertEqual(self.read("energie.db"), "DATEN")

    def test_incomplete_flag_of_another_release_or_without_the_flag_does_not_block_confirmation(
        self,
    ):
        self.watcher.tick()
        for failed in (
            {"tag": "v0.0.1", "reason": "alt", "incomplete": True},
            {"tag": NEW_TAG, "repo": "someone/else"},
        ):
            with self.subTest(failed=failed):
                with open(
                    os.path.join(self.state, FAILED_FILE), "w", encoding="utf-8"
                ) as fh:
                    json.dump(failed, fh)
                self.assertEqual(self.watcher.tick(), "confirmed")
                self.assertFalse(os.path.exists(os.path.join(self.state, FAILED_FILE)))
                with open(
                    os.path.join(self.state, MARKER_FILE), "w", encoding="utf-8"
                ) as fh:  # nächster Durchlauf: wieder unbestätigt
                    json.dump({"to": NEW_TAG, "repo": "a/b", "attempts": 0}, fh)
        self.assert_program_and_data("0.9.1")

    def test_an_unreadable_swap_state_is_dropped_on_confirmation(self):
        self.watcher.tick()
        with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
            fh.write("{kaputt")
        self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        self.assert_program_and_data("0.9.1")

    def test_confirmation_keeps_the_update_marker_if_the_failure_marker_stays(self):
        self.watcher.tick()
        self.put(self.state, {FAILED_FILE: json.dumps({"tag": "v0.0.1"})})
        real_remove = os.remove

        def remove(path):
            if os.path.basename(path) == FAILED_FILE:
                raise denied(path)
            return real_remove(path)

        with mock.patch("os.remove", remove), self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "confirmed")
            self.assertIn("nicht aufräumen", self.watcher.warning())
        self.assertTrue(os.path.isfile(os.path.join(self.state, MARKER_FILE)))
        self.retry_clean_up()
        self.assertFalse(os.path.exists(os.path.join(self.state, FAILED_FILE)))
        self.assertIsNone(self.watcher.warning())
        self.assert_program_and_data("0.9.1")

    def retry_clean_up(self):
        """Wartezeit vorbei, keine Release-Prüfung: nur das Aufräumen läuft."""
        self.watcher._cleanup_at = 0
        self.watcher._last_run = float("inf")
        self.assertIsNone(self.watcher.tick())

    def test_confirmation_removes_the_update_marker_last(self):
        self.watcher.tick()
        with self.locked_marker(), self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        self.assertEqual(self.marker()["phase"], "confirmed")
        self.retry_clean_up()
        self.assertFalse(os.path.exists(os.path.join(self.state, MARKER_FILE)))
        self.assert_program_and_data("0.9.1")

    def damage_marker(self, content="{"):
        with open(os.path.join(self.state, MARKER_FILE), "w", encoding="utf-8") as fh:
            fh.write(content)

    def test_unreadable_marker_counts_as_pending_and_a_healthy_start_confirms_it(self):
        self.watcher.tick()
        for content in ("", "{", "[1]", "{}"):
            with self.subTest(content=content):
                self.damage_marker(content)
                self.assertTrue(self.watcher.status()["pending"])
        self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertFalse(os.path.lexists(os.path.join(self.state, MARKER_FILE)))
        self.assertFalse(self.watcher.status()["pending"])

    def test_unreadable_marker_stops_the_rollback_instead_of_guessing(self):
        self.watcher.tick()
        self.damage_marker()
        self.healthy = False
        with self.assertLogs("energie", "ERROR"):
            results = [self.watcher.tick() for _ in range(updater.HEALTH_FAILURES)]
        self.assertEqual(results[-1], "rollback_failed")
        self.assertIn("unlesbar", self.watcher.warning())
        self.assertEqual(len(self.restarts), 1, "nur der Neustart der Installation")
        self.assertFalse(os.path.exists(os.path.join(self.state, FAILED_FILE)))
        with open(os.path.join(self.state, MARKER_FILE), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{", "die Marke bleibt, wie sie ist")
        with self.assertNoLogs("energie", "ERROR"):  # Wartezeit: kein neuer Versuch
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assert_program_and_data("0.9.1")  # nichts zurückgespielt, nichts gelöscht

    def locked_marker(self, writable=True):
        """Die Update-Marke lässt sich nicht löschen, mit `writable=False` auch nicht beschreiben."""
        real_remove, real_replace, real_open = os.remove, os.replace, open

        def remove(path, *args, **kwargs):
            if os.path.basename(path) == MARKER_FILE:
                raise denied(path)
            return real_remove(path, *args, **kwargs)

        def opener(path, mode="r", *args, **kwargs):
            if os.path.basename(str(path)) == MARKER_FILE and "w" in mode:
                raise denied(path)
            return real_open(path, mode, *args, **kwargs)

        def replace(src, dst, *args, **kwargs):
            if os.path.basename(dst) == MARKER_FILE:
                raise denied(dst)
            return real_replace(src, dst, *args, **kwargs)

        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch("os.remove", remove))
        if not writable:
            stack.enter_context(mock.patch("builtins.open", opener))
            stack.enter_context(mock.patch("os.replace", replace))
        return stack

    def marker(self):
        return read_json(os.path.join(self.state, MARKER_FILE))

    def test_confirmation_is_recorded_when_the_marker_cannot_be_removed(self):
        self.watcher.tick()
        with self.locked_marker(), self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "confirmed")
            self.assertEqual(self.marker()["phase"], "confirmed")
            self.assertFalse(self.watcher.status()["pending"])
            self.assertIn("nicht aufräumen", self.watcher.warning())
            self.watcher._last_run = float("inf")
            with self.assertNoLogs("energie", "WARNING"):  # Wartezeit
                self.assertIsNone(self.watcher.tick(), "kein zweites Bestätigen")
            # Der dritte Start darf die bestätigte Fassung nicht zurücknehmen
            self.assertEqual([startup_guard(self.app) for _ in range(4)], [False] * 4)
        self.retry_clean_up()
        self.assertFalse(os.path.lexists(os.path.join(self.state, MARKER_FILE)))
        self.assertIsNone(self.watcher.warning())
        self.assert_program_and_data("0.9.1")

    def test_unreadable_undeletable_marker_is_shown_and_retried(self):
        self.watcher.tick()
        self.damage_marker()
        with self.locked_marker(), self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "confirmed")
            self.assertIn("nicht aufräumen", self.watcher.warning())
            with self.assertNoLogs("energie", "WARNING"):  # kein Versuch je Takt
                self.assertEqual(self.watcher.tick(), "confirmed")
        self.watcher._cleanup_at = 0
        self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertIsNone(self.watcher.warning())
        self.assertFalse(os.path.lexists(os.path.join(self.state, MARKER_FILE)))
        self.assert_program_and_data("0.9.1")

    def test_confirmation_never_writes_into_an_unreadable_marker(self):
        self.watcher.tick()
        self.damage_marker()
        with self.locked_marker(), self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "confirmed")
        with open(os.path.join(self.state, MARKER_FILE), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{", "kein Vermerk ohne die geschützten Namen")

    def test_rollback_after_an_untouchable_confirmation_shows_a_warning(self):
        self.watcher.tick()
        with self.locked_marker(writable=False), self.assertLogs("energie", "WARNING"):
            self.watcher.tick()  # bestätigt, Marke bleibt unverändert
            self.healthy = False
            self.watcher._cleanup_at = 0
            for _ in range(updater.HEALTH_FAILURES):
                self.watcher.tick()
            self.assertIn("Neustart entfällt", self.watcher.warning())
        self.assertEqual(len(self.restarts), 1, "nur der Neustart der Installation")

    def install_from_old_version(self):
        """Installation wie auf einem echten Server: Die Marke nennt die ersetzte Version."""
        with mock.patch.object(updater, "VERSION", "0.9.0"):
            self.watcher.tick()
        self.assertEqual(self.marker()["from"], "0.9.0")

    def test_new_version_on_disk_is_confirmed(self):
        self.install_from_old_version()
        self.assertEqual(self.watcher.tick(), "confirmed")
        self.assert_program_and_data("0.9.1")

    def test_watcher_never_confirms_the_old_version(self):
        self.install_from_old_version()
        updater.restore(self.app, self.state)  # Rückfall ohne jeden Vermerk
        self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assertEqual(
            read_json(os.path.join(self.state, FAILED_FILE))["tag"], NEW_TAG
        )
        self.assertFalse(os.path.lexists(os.path.join(self.state, MARKER_FILE)))
        self.assert_program_and_data("0.9.0")

    def test_start_guard_records_an_unnoted_rollback(self):
        self.install_from_old_version()
        updater.restore(self.app, self.state)
        with self.assertLogs("energie", "ERROR"):
            self.assertTrue(startup_guard(self.app))
        self.assertEqual(
            read_json(os.path.join(self.state, FAILED_FILE))["tag"], NEW_TAG
        )
        self.assert_program_and_data("0.9.0")

    def test_a_hand_repaired_program_without_backup_ends_the_marker(self):
        self.install_from_old_version()
        updater.restore(self.app, self.state)
        shutil.rmtree(os.path.join(self.state, updater.BACKUP_DIR))
        with self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assertEqual(
            read_json(os.path.join(self.state, FAILED_FILE))["tag"], NEW_TAG
        )
        self.assertFalse(os.path.lexists(os.path.join(self.state, MARKER_FILE)))

    def test_an_unreadable_version_does_not_count_as_the_old_one(self):
        self.install_from_old_version()
        with open(self.path("energie/about.py"), "wb") as fh:
            fh.write(b"\xff\xfe")
        with self.assertLogs("energie", "WARNING"):
            self.assertFalse(startup_guard(self.app))
            # weder zurücknehmen noch bestätigen, solange offen ist, was auf der Platte liegt
            self.assertEqual(self.watcher.tick(), "waiting")
        self.assertNotIn("phase", self.marker())

    def test_equal_versions_in_the_marker_are_no_rollback(self):
        self.watcher.tick()
        marker = {"from": "0.9.1", "to": "v0.9.1"}
        self.assertFalse(updater._old_version_is_back(self.app, marker))

    @unittest.skipIf(os.name == "nt", "Windows öffnet keine Ordner")
    def test_a_failing_folder_sync_does_not_fail_the_write(self):
        real_fsync = os.fsync
        calls = []

        def fsync(fd):
            calls.append(fd)
            if len(calls) > 1:
                raise OSError("kein Ordner-fsync")
            real_fsync(fd)

        with mock.patch("os.fsync", fsync), self.assertLogs("energie", "WARNING"):
            write_json(self.path("marke.json"), {"a": 1})
        self.assertEqual(read_json(self.path("marke.json")), {"a": 1})

    def interrupt_restore_after_two_entries(self):
        """Rückfall mit Prozessende nach dem zweiten Eintrag → Namen der zurückgeholten."""
        real_put_back = updater._put_back
        names = []

        def put_back(app_dir, backup, aside_dir, name, *args):
            if len(names) == 2:
                raise KeyboardInterrupt  # Prozessende nach dem zweiten Eintrag
            names.append(name)
            real_put_back(app_dir, backup, aside_dir, name, *args)

        with (
            mock.patch.object(updater, "_put_back", put_back),
            self.assertRaises(KeyboardInterrupt),
        ):
            updater.restore(self.app, self.state)
        return names

    def test_rollback_restores_start_file_and_package_first(self):
        # beide sortieren ohne eigene Reihenfolge vor dem Programmpaket
        self.put(self.app, {"README.md": "ALT", "docs/alt.md": "ALT"})
        self.install_from_old_version()
        names = self.interrupt_restore_after_two_entries()
        self.assertEqual(names, ["app.py", "energie"])
        self.assertTrue(updater._old_version_is_back(self.app, self.marker()))

    def test_a_half_restore_without_backup_does_not_count_as_done(self):
        self.install_from_old_version()
        self.interrupt_restore_after_two_entries()
        shutil.rmtree(os.path.join(self.state, updater.BACKUP_DIR))
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertTrue(os.path.lexists(os.path.join(self.state, MARKER_FILE)))
        self.assertEqual(len(self.restarts), 1)

    def test_state_files_reach_the_disk_before_and_after_the_rename(self):
        calls = []
        real_fsync, real_replace = os.fsync, os.replace

        sizes = []
        data = {"phase": "rolling_back"}

        def fsync(fd):
            calls.append("fsync")
            sizes.append(os.fstat(fd).st_size)
            real_fsync(fd)

        def replace(src, dst):
            calls.append("replace")
            real_replace(src, dst)

        with mock.patch("os.fsync", fsync), mock.patch("os.replace", replace):
            write_json(self.path("marke.json"), data)
        expected = ["fsync", "replace"] + ([] if os.name == "nt" else ["fsync"])
        self.assertEqual(calls, expected)
        self.assertEqual(sizes[0], len(json.dumps(data)), "der Inhalt ist vollständig")

    def test_a_failing_restart_is_tried_again(self):
        self.watcher.tick()
        self.fail_start_rollback_on_a_full_disk()
        os.remove(os.path.join(self.state, MARKER_FILE))
        with (
            mock.patch.object(self.watcher, "restart", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            self.watcher.tick()
        self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assertEqual(len(self.restarts), 2)

    def test_unfinished_rollback_is_found_even_if_the_marker_target_is_no_text(self):
        os.makedirs(self.state, exist_ok=True)
        # `from` liegt nicht auf der Platte: Allein die Fehlmarke kann den Rückfall anzeigen
        write_json(os.path.join(self.state, MARKER_FILE), {"from": "0.8.0", "to": 5})
        write_json(
            os.path.join(self.state, FAILED_FILE), {"tag": "?", "incomplete": True}
        )
        self.assertTrue(self.watcher._rollback_unfinished(self.state))

    def test_incomplete_counts_only_when_it_is_exactly_true(self):
        os.makedirs(self.state, exist_ok=True)
        self.damage_marker()  # ohne Tag zählt allein der Vermerk „incomplete“
        for value in ("yes", 1, [1]):
            with self.subTest(value=value):
                write_json(
                    os.path.join(self.state, FAILED_FILE),
                    {"tag": NEW_TAG, "incomplete": value},
                )
                self.assertFalse(self.watcher._rollback_unfinished(self.state))

    def test_error_without_text_still_shows_a_warning(self):
        self.watcher.tick()
        with (
            mock.patch.object(updater, "_clean_up", side_effect=OSError()),
            self.assertLogs("energie", "WARNING"),
        ):
            self.watcher.tick()
        self.assertIn("OSError", self.watcher.warning())

    def test_cleanup_warning_goes_away_when_the_marker_is_removed_by_hand(self):
        self.watcher.tick()
        with self.locked_marker(), self.assertLogs("energie", "WARNING"):
            self.watcher.tick()
        self.assertIn("nicht aufräumen", self.watcher.warning())
        os.remove(os.path.join(self.state, MARKER_FILE))
        self.watcher._last_run = float("inf")  # keine Prüfung anstoßen
        self.watcher.tick()
        self.assertIsNone(self.watcher.warning())

    def test_watcher_does_not_roll_back_a_confirmed_marker(self):
        self.watcher.tick()
        with self.locked_marker(), self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "confirmed")
            self.healthy = False
            self.watcher._last_run = float("inf")
            self.watcher._cleanup_at = 0  # die Marke sitzt weiter fest
            with mock.patch.object(self.watcher, "health") as health:
                for _ in range(updater.HEALTH_FAILURES + 1):
                    self.watcher.tick()
            health.assert_not_called()  # entschieden: keine Prüfung mehr
            self.assertEqual(self.marker()["phase"], "confirmed")
        self.assertEqual(len(self.restarts), 1)
        self.assertFalse(os.path.exists(os.path.join(self.state, FAILED_FILE)))
        self.assert_program_and_data("0.9.1")

    def test_watcher_rollback_is_recorded_when_the_marker_cannot_be_removed(self):
        self.watcher.tick()
        self.healthy = False
        with self.locked_marker(), self.assertLogs("energie", "WARNING"):
            results = [self.watcher.tick() for _ in range(updater.HEALTH_FAILURES)]
        self.assertEqual(results[-1], "rolled_back")
        self.assertEqual(len(self.restarts), 2)  # Installation, Rückfall
        self.assertEqual(self.marker()["phase"], "rolled_back")
        self.assertFalse(self.watcher.status()["pending"])
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.watcher.tick()
        self.assertEqual(len(self.restarts), 2, "kein zweiter Rückfall")
        self.assertEqual(
            read_json(os.path.join(self.state, FAILED_FILE))["tag"], NEW_TAG
        )

    def test_rolled_back_marker_blocks_the_release_without_a_failure_marker(self):
        self.watcher.tick()
        self.healthy = False
        with (
            mock.patch.object(updater, "mark_failed", side_effect=OSError("voll")),
            self.assertLogs("energie", "WARNING"),
        ):
            for _ in range(updater.HEALTH_FAILURES):
                self.watcher.tick()
            self.watcher._cleanup_at = 0
            self.watcher._last_run = float("-inf")  # nächste Release-Prüfung
            self.watcher.tick()
        self.assertEqual(self.download_calls, [NEW_TAG], "nicht erneut eingespielt")
        self.assertFalse(os.path.exists(os.path.join(self.state, FAILED_FILE)))
        self.assertIn("nicht aufräumen", self.watcher.warning())

    def test_watcher_does_not_restart_when_the_rollback_cannot_be_recorded(self):
        self.watcher.tick()
        self.healthy = False
        with self.locked_marker(writable=False), self.assertLogs("energie", "ERROR"):
            results = [self.watcher.tick() for _ in range(updater.HEALTH_FAILURES)]
            self.assertEqual(results[-1], "rollback_failed")
            self.assertEqual(
                len(self.restarts), 1, "ein Neustart träfe die Marke wieder"
            )
            self.assertIn("Neustart entfällt", self.watcher.warning())
            self.assertNotIn("nicht möglich", self.watcher.warning())
            # Die Platte hat die alte Fassung: gesund oder nicht, es wird nichts bestätigt
            self.healthy = True
            self.watcher._rollback_retry_at = 0
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.watcher._rollback_retry_at = 0
        self.assertEqual(self.watcher.tick(), "rolled_back")  # Sperre aufgehoben
        self.assertEqual(len(self.restarts), 2)
        self.assertFalse(os.path.lexists(os.path.join(self.state, MARKER_FILE)))
        self.assertNotIn("Neustart entfällt", self.watcher.warning() or "")
        self.assertEqual(
            read_json(os.path.join(self.state, FAILED_FILE))["tag"], NEW_TAG
        )

    def test_unrecorded_rollback_is_not_confirmed_without_a_failure_marker(self):
        self.watcher.tick()
        self.healthy = False
        with (
            mock.patch.object(updater, "mark_failed", side_effect=OSError("voll")),
            self.locked_marker(writable=False),
            self.assertLogs("energie", "ERROR"),
        ):
            for _ in range(updater.HEALTH_FAILURES):
                self.watcher.tick()
            self.healthy = True
            self.watcher._rollback_retry_at = 0
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertEqual(len(self.restarts), 1)

    def test_marker_left_by_the_start_guard_is_not_confirmed_by_the_watcher(self):
        self.watcher.tick()
        for _ in range(2):  # die Starts werden noch gezählt
            startup_guard(self.app)
        with self.locked_marker(writable=False), self.assertLogs("energie", "ERROR"):
            self.assertFalse(startup_guard(self.app))
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.healthy = True  # das neue Programm im Speicher antwortet
        with self.locked_marker(writable=False), self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertEqual(failed["tag"], NEW_TAG, "keine Bestätigung, Sperre bleibt")
        self.watcher._rollback_retry_at = 0
        self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assertEqual(len(self.restarts), 2)

    def fail_start_rollback_on_a_full_disk(self):
        """Dritter Start: Rückfall gelingt, aber weder Fehlmarke noch Entscheidung sind schreibbar."""
        for _ in range(2):
            startup_guard(self.app)
        full = OSError(28, "Platte voll")
        with (
            mock.patch.object(updater, "mark_failed", side_effect=full),
            mock.patch.object(updater, "_write_decision", side_effect=full),
            self.assertLogs("energie", "ERROR"),
        ):
            self.assertFalse(startup_guard(self.app))

    def test_start_rollback_that_left_no_trace_is_not_confirmed_by_the_watcher(self):
        self.watcher.tick()
        self.fail_start_rollback_on_a_full_disk()
        self.assertIn("Neustart entfällt", self.watcher.warning())
        self.healthy = True  # das neue Programm im Speicher antwortet
        self.assertEqual(self.watcher.tick(), "rolled_back")  # Platz wieder da
        self.assertEqual(len(self.restarts), 2)
        self.assertEqual(
            read_json(os.path.join(self.state, FAILED_FILE))["tag"], NEW_TAG
        )
        self.assertNotIn("Neustart entfällt", self.watcher.warning() or "")

    def test_removing_the_marker_by_hand_catches_up_on_the_restart(self):
        self.watcher.tick()
        self.fail_start_rollback_on_a_full_disk()
        os.remove(os.path.join(self.state, MARKER_FILE))
        with (
            self.watcher._lock
        ):  # eine Installation läuft: nicht dazwischen neu starten
            self.assertEqual(self.watcher.tick(), "busy")
        self.assertEqual(len(self.restarts), 1)
        self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assertEqual(len(self.restarts), 2)
        self.watcher._last_run = float("inf")
        self.watcher.tick()
        self.assertEqual(len(self.restarts), 2, "nur ein Neustart")

    def test_stuck_marker_stops_the_download_so_no_block_gets_lost(self):
        self.watcher.tick()
        with self.locked_marker(), self.assertLogs("energie", "WARNING"):
            self.watcher.tick()
            with self.assertRaisesRegex(UpdateError, "nicht aufräumen"):
                self.watcher._install("a/b", None, "v0.9.2", 0)
        self.assertEqual(self.download_calls, [NEW_TAG], "nichts geladen")

    def test_next_update_removes_a_decided_marker_before_the_swap(self):
        self.watcher.tick()
        with self.locked_marker(), self.assertLogs("energie", "WARNING"):
            self.watcher.tick()
        path = os.path.join(self.state, MARKER_FILE)
        seen = []
        real_swap = updater.swap

        def swap(*args):
            seen.append(os.path.lexists(path))
            return real_swap(*args)

        with mock.patch.object(updater, "swap", swap):
            install(self.archive(base.program("0.9.2")), self.app, "v0.9.2")
        self.assertEqual(seen, [False])
        self.assert_program_and_data("0.9.2")

    def test_next_update_stops_while_the_decided_marker_stays(self):
        self.watcher.tick()
        with self.locked_marker(), self.assertLogs("energie", "WARNING"):
            self.watcher.tick()
            with self.assertRaisesRegex(UpdateError, "nicht aufräumen") as stop:
                install(self.archive(base.program("0.9.2")), self.app, "v0.9.2")
        # kein InstallError: Der sperrte das unschuldige neue Release
        self.assertNotIsInstance(stop.exception, updater.InstallError)
        self.assert_program_and_data("0.9.1")

    def test_next_update_blocks_a_rolled_back_release_before_the_swap(self):
        self.watcher.tick()
        updater.restore(self.app, self.state)
        write_json(
            os.path.join(self.state, MARKER_FILE),
            {"to": NEW_TAG, "phase": "rolled_back"},
        )
        with (
            mock.patch.object(updater, "mark_failed", side_effect=OSError("voll")),
            self.assertRaisesRegex(UpdateError, "nicht aufräumen"),
        ):
            install(self.archive(base.program("0.9.2")), self.app, "v0.9.2")
        self.assert_program_and_data()
        install(self.archive(base.program("0.9.2")), self.app, "v0.9.2")
        self.assertEqual(
            read_json(os.path.join(self.state, FAILED_FILE))["tag"], NEW_TAG
        )
        self.assert_program_and_data("0.9.2")

    def abort_rollback(self, at):
        """Der Prozess endet mitten im Rückfall: `at` ist die Stelle, die nicht mehr läuft."""
        self.watcher.tick()
        marker = {**updater.read_marker(self.app), "attempts": 2}
        write_json(os.path.join(self.state, MARKER_FILE), marker)
        with (
            mock.patch.object(updater, at, side_effect=SystemExit),
            self.assertRaises(SystemExit),
        ):
            updater.rollback(self.app, "Grund eins", marker)
        self.assertEqual(self.marker()["phase"], "rolling_back")
        self.assertEqual(self.marker()["attempts"], 0)

    def assert_rollback_finished(self):
        self.assertIsNone(self.marker())
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertEqual((failed["tag"], failed["reason"]), (NEW_TAG, "Grund eins"))
        self.assert_program_and_data()

    def test_abort_after_the_way_back_is_not_confirmed_by_the_watcher(self):
        self.abort_rollback("_try_mark_failed")
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assert_rollback_finished()

    def test_abort_before_the_way_back_is_resumed_at_the_next_start(self):
        self.abort_rollback("restore")
        self.assert_program_and_data("0.9.1")
        with self.assertLogs("energie", "ERROR"):
            self.assertTrue(startup_guard(self.app))  # ohne Fehlstarts zu zählen
        self.assert_rollback_finished()

    def test_a_begun_rollback_blocks_its_release_without_a_failure_marker(self):
        self.put(
            self.state,
            {MARKER_FILE: json.dumps({"to": NEW_TAG, "phase": "rolling_back"})},
        )
        self.watcher.run()
        self.assertEqual(self.download_calls, [])

    def test_rollback_runs_although_its_start_cannot_be_noted(self):
        self.watcher.tick()
        marker = updater.read_marker(self.app)
        write = updater._write_decision

        def first_write_fails(app_dir, decided):
            if decided["phase"] == "rolling_back":
                raise OSError(28, "Platte voll")
            write(app_dir, decided)

        with (
            mock.patch.object(updater, "_write_decision", first_write_fails),
            self.assertLogs("energie", "ERROR"),
        ):
            self.assertTrue(updater.rollback(self.app, "Grund eins", marker))
        self.assert_rollback_finished()

    def test_without_a_backup_no_begun_rollback_is_noted(self):
        self.watcher.tick()
        shutil.rmtree(os.path.join(self.state, "backup"))
        marker = updater.read_marker(self.app)
        with self.assertRaisesRegex(UpdateError, "Keine gesicherte Fassung"):
            updater.rollback(self.app, "Grund eins", marker)
        self.assertNotIn("phase", self.marker())

    def test_confirmation_that_cannot_be_noted_removes_nothing(self):
        self.watcher.tick()
        # fremdes Release: sperrt weiter, verhindert die Bestätigung aber nicht
        self.put(self.state, {FAILED_FILE: json.dumps({"tag": "v0.0.1"})})
        self.watcher._rollback_error = "kaputt"
        with self.locked_marker(writable=False):
            with self.assertLogs("energie", "WARNING"):
                self.assertEqual(self.watcher.tick(), "waiting")
            with self.assertNoLogs("energie", "WARNING"):  # nur einmal im Log
                self.assertEqual(self.watcher.tick(), "waiting")
        for name in (MARKER_FILE, SWAP_FILE, FAILED_FILE):
            self.assertTrue(os.path.exists(os.path.join(self.state, name)), name)
        self.assertIn("nicht löschen", self.watcher.warning())
        self.assertEqual(self.watcher.tick(), "confirmed")
        for name in (MARKER_FILE, SWAP_FILE, FAILED_FILE):
            self.assertFalse(os.path.exists(os.path.join(self.state, name)), name)
        self.assert_program_and_data("0.9.1")

    def test_health_is_still_checked_while_the_confirmation_is_unsaved(self):
        self.watcher.tick()
        with self.locked_marker(writable=False), self.assertLogs("energie", "WARNING"):
            self.watcher.tick()
            self.healthy = False
            self.assertEqual(self.watcher.tick(), "waiting")
            self.assertIsNone(self.watcher.warning())
            results = [self.watcher.tick() for _ in range(updater.HEALTH_FAILURES - 1)]
        expected = ["waiting"] * (updater.HEALTH_FAILURES - 2) + ["rollback_failed"]
        self.assertEqual(results, expected, "die Fehlschläge zählen weiter")
        self.assert_program_and_data("0.9.0")

    def test_unreadable_marker_drops_a_failure_marker_that_blocks_nothing(self):
        self.watcher.tick()
        self.put(self.state, {FAILED_FILE: json.dumps({"tag": "v0.0.1"})})
        self.damage_marker()
        with self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertFalse(os.path.exists(os.path.join(self.state, FAILED_FILE)))

    def test_a_damaged_keep_list_notes_no_begun_rollback(self):
        self.watcher.tick()
        marker = {**updater.read_marker(self.app), "keep": None}
        write_json(os.path.join(self.state, MARKER_FILE), marker)
        with self.assertRaises(UpdateError):
            updater.rollback(self.app, "Grund", marker)
        self.assertNotIn("phase", self.marker())
        self.assertEqual(self.watcher.tick(), "confirmed")  # antwortet: bleibt

    def test_an_undeletable_old_failure_marker_stops_before_the_swap(self):
        self.put(self.state, {FAILED_FILE: json.dumps({"tag": NEW_TAG})})
        remove = os.remove

        def locked(path, *args, **kwargs):
            if os.path.basename(path) == FAILED_FILE:
                raise denied(path)
            return remove(path, *args, **kwargs)

        with (
            mock.patch("os.remove", locked),
            self.assertRaisesRegex(UpdateError, "Fehlmarke"),
        ):
            install(self.archive(base.program("0.9.1")), self.app, NEW_TAG)
        self.assertIsNone(self.marker())
        self.assert_program_and_data()

    def test_installation_keeps_the_block_of_the_same_tag_in_another_repo(self):
        other = {"tag": NEW_TAG, "repo": "someone/else"}
        self.put(self.state, {FAILED_FILE: json.dumps(other)})
        install(self.archive(base.program("0.9.1")), self.app, NEW_TAG, repo="a/b")
        self.assertEqual(read_json(os.path.join(self.state, FAILED_FILE)), other)
        self.assert_program_and_data("0.9.1")

    def test_rollback_without_a_repo_blocks_the_release_for_every_repo(self):
        self.watcher.tick()
        marker = updater.read_marker(self.app)
        del marker["repo"]
        self.put(
            self.state,
            {
                FAILED_FILE: json.dumps(
                    {"tag": NEW_TAG, "repo": "someone/else", "reason": "alt"}
                )
            },
        )
        with self.assertLogs("energie", "ERROR"):
            updater.rollback(self.app, "Grund eins", marker)
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertEqual(
            (failed["tag"], failed.get("repo"), failed["reason"]),
            (NEW_TAG, None, "Grund eins"),
        )

    def test_unreadable_marker_keeps_the_failure_marker_when_confirmed(self):
        self.watcher.tick()
        self.put(self.state, {FAILED_FILE: json.dumps({"tag": NEW_TAG})})
        self.damage_marker()
        with self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertIsNone(self.marker())
        self.assertEqual(
            read_json(os.path.join(self.state, FAILED_FILE))["tag"], NEW_TAG
        )

    def test_incomplete_failure_marker_without_a_readable_tag_is_not_confirmed(self):
        self.watcher.tick()
        self.put(self.state, {FAILED_FILE: json.dumps({"tag": 7, "incomplete": True})})
        self.assertTrue(self.watcher._rollback_unfinished(self.state))

    def test_installing_a_failed_release_again_starts_with_a_clean_slate(self):
        for failed in (
            {"tag": NEW_TAG, "reason": "alt"},
            {"tag": "v0.0.1", "reason": "alt", "incomplete": True},
        ):
            with self.subTest(failed=failed):
                self.put(self.state, {FAILED_FILE: json.dumps(failed)})
                install(self.archive(base.program("0.9.1")), self.app, NEW_TAG)
                self.assertEqual(self.watcher.tick(), "confirmed")
                self.assertIsNone(read_json(os.path.join(self.state, FAILED_FILE)))

    def test_wrong_types_in_the_failure_marker_do_not_stop_the_release_check(self):
        self.put(self.state, {FAILED_FILE: json.dumps({"tag": ["x"], "repo": 5})})
        self.watcher.tick()
        self.assertEqual(self.download_calls, [NEW_TAG])
        self.assert_program_and_data("0.9.1")

    def test_a_failure_marker_that_is_no_object_does_not_stop_the_release_check(self):
        self.put(self.state, {FAILED_FILE: "[1]"})
        with self.assertLogs("energie", "ERROR"):
            self.watcher.tick()
        self.assertEqual(self.download_calls, [NEW_TAG])
        self.assert_program_and_data("0.9.1")

    def test_installation_lifts_incomplete_and_keeps_the_other_block(self):
        old = {"tag": "v0.0.1", "reason": "alt", "repo": "a/b", "incomplete": True}
        self.put(self.state, {FAILED_FILE: json.dumps(old)})
        install(self.archive(base.program("0.9.1")), self.app, NEW_TAG, repo="a/b")
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertEqual((failed["tag"], failed["repo"]), ("v0.0.1", "a/b"))
        self.assertNotIn("incomplete", failed)
        self.assert_program_and_data("0.9.1")

    def test_a_second_failed_release_keeps_the_first_one_blocked(self):
        repo = "kayl-codes/Energy-Monitor"
        updater.mark_failed(self.app, NEW_TAG, "erstes", repo)
        updater.mark_failed(self.app, "v0.9.2", "zweites", repo)
        releases = ([base.release(NEW_TAG), base.release("v0.9.2")], "etag-2")
        with (
            mock.patch.object(updater, "VERSION", "0.9.0"),
            mock.patch.object(updater, "fetch_releases", return_value=releases),
        ):
            self.watcher.tick()
        self.assertEqual(self.download_calls, [], "keines von beiden erneut")

    def test_earlier_blocks_of_another_repo_do_not_count(self):
        updater.mark_failed(self.app, NEW_TAG, "erstes", "someone/else")
        updater.mark_failed(self.app, "v0.0.1", "zweites", "someone/else")
        with mock.patch.object(updater, "VERSION", "0.9.0"):
            self.watcher.tick()
        self.assertEqual(self.download_calls, [NEW_TAG])

    def failed_marker(self):
        return read_json(os.path.join(self.state, FAILED_FILE))

    def test_marking_the_same_release_again_adds_no_history(self):
        updater.mark_failed(self.app, NEW_TAG, "erstes", "a/b")
        updater.mark_failed(self.app, NEW_TAG, "zweites", "a/b")
        self.assertNotIn("earlier", self.failed_marker())

    def test_history_keeps_every_failed_release(self):
        for number in range(30):
            updater.mark_failed(self.app, f"v1.0.{number}", "x")
        earlier = self.failed_marker()["earlier"]
        self.assertEqual(len(earlier), 29)
        self.assertEqual(earlier[0], ["v1.0.0", None])

    def test_confirmation_waits_while_the_version_cannot_be_read(self):
        self.watcher.tick()
        about = os.path.join(self.app, "energie", "about.py")
        moved = f"{about}.weg"
        os.replace(about, moved)
        with self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "waiting")
        self.assertIn("about.py", self.watcher.warning())
        self.assertNotIn("phase", self.marker())
        os.replace(moved, about)
        self.assertEqual(self.watcher.tick(), "confirmed")

    def test_confirmation_waits_while_the_version_line_is_missing(self):
        self.watcher.tick()
        about = os.path.join(self.app, "energie", "about.py")
        original = self.read("energie/about.py")
        with open(about, "w", encoding="utf-8") as fh:
            fh.write("# keine Versionszeile\n")
        with self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "waiting")
        self.assertIn("keine Versionsnummer", self.watcher.warning())
        self.assertNotIn("phase", self.marker())
        with open(about, "w", encoding="utf-8") as fh:
            fh.write(original)
        self.assertEqual(self.watcher.tick(), "confirmed")

    def test_a_manual_run_does_not_install_over_an_open_marker(self):
        self.watcher.tick()
        shutil.rmtree(os.path.join(self.state, updater.BACKUP_DIR))
        releases = ([base.release("v9.0.0")], "etag-2")
        with (
            mock.patch.object(updater, "fetch_releases", return_value=releases),
            self.assertRaisesRegex(updater.UpdateError, "noch nicht bestätigt"),
        ):
            self.watcher.run(force=True)
        self.assertEqual(self.download_calls, [NEW_TAG])
        self.assertEqual(self.marker()["to"], NEW_TAG)

    def test_a_stuck_rollback_leaves_a_manual_repair_but_not_the_same_release(self):
        self.watcher.tick()
        shutil.rmtree(os.path.join(self.state, updater.BACKUP_DIR))
        self.watcher._rollback_error = "steckt fest"
        releases = ([base.release(NEW_TAG), base.release("v9.0.0")], "etag-2")
        with (
            mock.patch.object(updater, "VERSION", "0.9.0"),
            mock.patch.object(updater, "fetch_releases", return_value=releases),
        ):
            self.watcher.run(force=True)
        self.assertEqual(self.download_calls, [NEW_TAG, "v9.0.0"])
        self.assertEqual(self.marker()["to"], "v9.0.0")  # wirklich eingespielt

    def test_the_release_of_an_open_marker_is_not_fetched_again(self):
        self.watcher.tick()
        self.watcher._rollback_error = "steckt fest"
        with mock.patch.object(updater, "VERSION", "0.9.0"):
            self.watcher.run(force=True)
        self.assertEqual(self.download_calls, [NEW_TAG])

    def test_a_marker_without_the_old_version_needs_no_version_line(self):
        self.watcher.tick()
        write_json(os.path.join(self.state, MARKER_FILE), {"to": NEW_TAG})
        os.remove(os.path.join(self.app, "energie", "about.py"))
        self.assertEqual(self.watcher.tick(), "confirmed")

    def test_only_a_missing_entry_counts_as_absent(self):
        path = os.path.join(self.state, "irgendwas")
        self.assertFalse(updater._present(path))
        with (
            mock.patch.object(updater.os, "lstat", side_effect=denied(path)),
            self.assertLogs("energie", "WARNING"),
        ):
            self.assertTrue(updater._present(path))

    @contextlib.contextmanager
    def cannot_be_checked(self, name):
        """`lstat` scheitert an Dateien dieses Namens; `os.path.lexists` hielte sie für abwesend."""
        real_lstat, real_lexists = os.lstat, os.path.lexists

        def lstat(path, *args, **kwargs):
            if os.path.basename(path) == name:
                raise denied(path)
            return real_lstat(path, *args, **kwargs)

        def lexists(path):  # was `os.path.lexists` bei diesem Fehler meldet
            return os.path.basename(path) != name and real_lexists(path)

        with (
            mock.patch.object(updater.os, "lstat", lstat),
            mock.patch.object(updater.os.path, "lexists", lexists),
            self.assertLogs("energie", "WARNING"),
        ):
            yield

    def test_a_marker_that_cannot_be_checked_does_not_count_as_absent(self):
        self.watcher.tick()
        with self.cannot_be_checked(MARKER_FILE):
            self.assertTrue(self.watcher.status()["pending"])

    def test_an_unreadable_marker_that_cannot_be_checked_is_not_taken_for_absent(self):
        self.watcher.tick()
        self.damage_marker()
        with (
            self.cannot_be_checked(MARKER_FILE),
            self.assertRaisesRegex(updater.UpdateError, "unlesbar"),
        ):
            updater.read_marker(self.app)

    def test_a_swap_marker_that_cannot_be_checked_is_not_taken_for_absent(self):
        with self.cannot_be_checked(SWAP_FILE):
            self.assertEqual(updater._swap_state(self.state), "")

    def test_an_entry_below_a_file_counts_as_absent(self):
        # Linux meldet das als NotADirectoryError, Windows als FileNotFoundError
        path = os.path.join(self.state, "datei", "darunter")
        error = NotADirectoryError(20, "Not a directory", path)
        with (
            mock.patch.object(updater.os, "lstat", side_effect=error),
            self.assertNoLogs("energie", "WARNING"),
        ):
            self.assertFalse(updater._present(path))

    def test_a_path_that_cannot_be_checked_is_reported_only_once(self):
        path = os.path.join(self.state, "einmalig")
        reported = mock.patch.object(updater, "_UNCHECKABLE_REPORTED", set())
        reported.start()
        self.addCleanup(reported.stop)
        with (
            mock.patch.object(updater.os, "lstat", side_effect=denied(path)),
            self.assertLogs("energie", "WARNING"),
        ):
            self.assertTrue(updater._present(path))
        with (
            mock.patch.object(updater.os, "lstat", side_effect=denied(path)),
            self.assertNoLogs("energie", "WARNING"),
        ):
            self.assertTrue(updater._present(path))

    def test_confirmation_keeps_the_block_of_a_newer_release(self):
        old = {"tag": "v9.0.0", "reason": "alt", "incomplete": True}
        self.watcher.tick()
        write_json(os.path.join(self.state, FAILED_FILE), old)
        self.assertEqual(self.watcher.tick(), "confirmed")
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertEqual(failed["tag"], "v9.0.0")
        self.assertNotIn("incomplete", failed)

    def test_confirmation_keeps_a_newer_main_block_and_its_newer_history(self):
        self.watcher.tick()
        updater.mark_failed(self.app, "v0.0.1", "alt")
        updater.mark_failed(self.app, "v9.0.0", "neu")
        updater.mark_failed(self.app, "v9.1.0", "neuer")
        self.assertEqual(self.watcher.tick(), "confirmed")
        failed = self.failed_marker()
        self.assertEqual(failed["tag"], "v9.1.0")
        self.assertEqual(failed["earlier"], [["v9.0.0", None]])

    def test_confirmation_keeps_a_newer_block_from_the_history(self):
        self.watcher.tick()
        updater.mark_failed(self.app, "v9.0.0", "neu")
        updater.mark_failed(self.app, "v0.0.1", "alt")
        self.assertEqual(self.watcher.tick(), "confirmed")
        failed = self.failed_marker()
        self.assertEqual(
            (failed["tag"], failed["reason"]), ("v9.0.0", updater.EARLIER_REASON)
        )
        self.assertNotIn("earlier", failed)

    def test_confirmation_measures_the_blocks_against_the_installed_release(self):
        with mock.patch.object(updater, "VERSION", "0.9.0"):
            self.watcher.tick()
            updater.mark_failed(self.app, "v0.9.1-rc1", "Vorabversion")
            self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertFalse(os.path.exists(os.path.join(self.state, FAILED_FILE)))

    def test_confirmation_leaves_an_unreadable_failure_marker(self):
        self.watcher.tick()
        self.put(self.state, {FAILED_FILE: "{"})
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertTrue(os.path.isfile(os.path.join(self.state, FAILED_FILE)))
        self.assertFalse(os.path.exists(os.path.join(self.state, MARKER_FILE)))

    def test_confirmation_retries_if_the_failure_marker_cannot_be_read(self):
        self.watcher.tick()
        updater.mark_failed(self.app, "v0.0.1", "alt")

        def locked(path, *args, **kwargs):
            if os.path.basename(path) == FAILED_FILE:
                raise denied(path)
            return open(path, *args, **kwargs)

        with (
            mock.patch.object(updater, "open", locked, create=True),
            self.assertLogs("energie", "WARNING"),
        ):
            self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertTrue(os.path.isfile(os.path.join(self.state, MARKER_FILE)))
        self.retry_clean_up()
        self.assertFalse(os.path.exists(os.path.join(self.state, FAILED_FILE)))

    def locked_failure_marker(self):
        real_write = updater.write_json

        def write(path, data):
            if os.path.basename(path) == FAILED_FILE:
                raise denied(path)
            return real_write(path, data)

        return mock.patch.object(updater, "write_json", write)

    def test_confirmation_retries_if_the_kept_block_cannot_be_written(self):
        self.watcher.tick()
        updater.mark_failed(self.app, "v9.0.0", "halb", incomplete=True)
        with self.locked_failure_marker(), self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "confirmed")
            self.assertIn("nicht aufräumen", self.watcher.warning())
        self.assertTrue(os.path.isfile(os.path.join(self.state, MARKER_FILE)))
        self.retry_clean_up()
        self.assertNotIn("incomplete", self.failed_marker())
        self.assertFalse(os.path.exists(os.path.join(self.state, MARKER_FILE)))

    def test_a_kept_block_does_not_hide_a_broken_auto_update(self):
        updater.mark_failed(self.app, "v9.0.0", "alt")
        self.watcher._errors = updater.ERROR_WARN_AFTER
        self.watcher.state["error"] = "kein Netz"
        self.assertIn("kein Netz", self.watcher.warning())

    def test_installing_a_blocked_release_keeps_the_earlier_blocks(self):
        for tag in ("v9.1.0", "v9.0.0", NEW_TAG):
            updater.mark_failed(self.app, tag, "x", "a/b")
        install(self.archive(base.program("0.9.1")), self.app, NEW_TAG, repo="a/b")
        failed = self.failed_marker()
        self.assertEqual((failed["tag"], failed["repo"]), ("v9.0.0", "a/b"))
        self.assertEqual(failed["earlier"], [["v9.1.0", "a/b"]])
        self.assert_program_and_data("0.9.1")

    def test_installation_drops_every_block_of_the_installed_release(self):
        updater.mark_failed(self.app, NEW_TAG, "ohne Repo")
        updater.mark_failed(self.app, NEW_TAG, "mit Repo", "a/b")
        install(self.archive(base.program("0.9.1")), self.app, NEW_TAG, repo="a/b")
        self.assertFalse(os.path.exists(os.path.join(self.state, FAILED_FILE)))
        self.assert_program_and_data("0.9.1")

    def test_installation_stops_if_the_earlier_blocks_cannot_be_written(self):
        updater.mark_failed(self.app, "v9.0.0", "x", "a/b")
        updater.mark_failed(self.app, NEW_TAG, "x", "a/b")
        archive = self.archive(base.program("0.9.1"))
        with self.locked_failure_marker(), self.assertRaises(updater.UpdateError):
            install(archive, self.app, NEW_TAG, repo="a/b")
        self.assert_program_and_data("0.9.0")

    def test_damaged_history_entries_are_ignored(self):
        damaged = {"tag": 5, "earlier": [1, ["v0.9.1"], [2, "a/b"], ["v0.9.3", 7]]}
        self.assertEqual(updater._earlier(damaged), [("v0.9.3", None)])
        self.assertEqual(updater._earlier({"earlier": "v0.9.1"}), [])

    def test_a_damaged_target_does_not_hide_the_old_version(self):
        marker = {"from": "0.9.0", "to": 5}
        self.assertTrue(updater._old_version_is_back(self.app, marker))

    def test_installation_drops_the_block_of_its_own_repo(self):
        self.put(self.state, {FAILED_FILE: json.dumps({"tag": NEW_TAG, "repo": "a/b"})})
        install(self.archive(base.program("0.9.1")), self.app, NEW_TAG, repo="a/b")
        self.assertIsNone(read_json(os.path.join(self.state, FAILED_FILE)))
        self.assertEqual(self.watcher.tick(), "confirmed")

    def test_cleanup_waits_while_an_installation_holds_the_lock(self):
        self.watcher.tick()
        with self.locked_marker(), self.assertLogs("energie", "WARNING"):
            self.watcher.tick()
        self.watcher._cleanup_at = 0
        self.watcher._last_run = float("inf")
        with self.watcher._lock:
            self.watcher.tick()
        self.assertTrue(os.path.lexists(os.path.join(self.state, MARKER_FILE)))
        self.watcher.tick()
        self.assertFalse(os.path.lexists(os.path.join(self.state, MARKER_FILE)))

    def test_rolled_back_marker_of_another_repo_blocks_nothing(self):
        os.makedirs(self.state, exist_ok=True)
        write_json(
            os.path.join(self.state, MARKER_FILE),
            {"to": NEW_TAG, "repo": "someone/else", "phase": "rolled_back"},
        )
        with (
            mock.patch.object(updater, "mark_failed", side_effect=OSError("voll")),
            self.assertLogs("energie", "WARNING"),
            self.assertRaisesRegex(UpdateError, "nicht aufräumen"),
        ):
            self.watcher.tick()
        # ausgewählt, aber nicht geladen: erst muss die fremde Sperre gesichert sein
        self.assertEqual(self.watcher.state["latest"], NEW_TAG)
        self.assertEqual(self.download_calls, [])

    def test_confirmed_marker_next_to_a_finished_swap_restores_nothing(self):
        self.watcher.tick()  # Tauschmarke „done“, Backup mit der alten Fassung
        write_json(os.path.join(self.state, MARKER_FILE), {"phase": "confirmed"})
        updater._settle_backup(self.app, self.state, ())
        self.assert_program_and_data("0.9.1")

    def test_unreadable_marker_with_an_incomplete_failure_marker_is_not_confirmed(self):
        self.put(
            self.state,
            {FAILED_FILE: json.dumps({"tag": NEW_TAG, "incomplete": True})},
        )
        self.damage_marker()
        self.assertTrue(self.watcher._rollback_unfinished(self.state))

    def test_way_back_runs_with_a_confirmed_marker_lying_around(self):
        clock = mock.Mock(return_value=1000.0)
        with (
            mock.patch.object(updater.time, "monotonic", clock),
            self.break_both_ways(),
            self.assertLogs("energie", "ERROR"),
        ):
            self.watcher.tick()
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        write_json(os.path.join(self.state, MARKER_FILE), {"phase": "confirmed"})
        clock.return_value = 1000.0 + updater.ROLLBACK_RETRY_S + 1
        with (
            mock.patch.object(updater.time, "monotonic", clock),
            self.locked_marker(),
        ):
            self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assertEqual(self.marker()["phase"], "confirmed")
        self.assert_program_and_data()

    def test_hand_edited_failure_marker_does_not_stop_the_way_back(self):
        self.put(
            self.state,
            {
                FAILED_FILE: json.dumps(
                    {"tag": ["x"], "repo": 3, "reason": 5, "incomplete": True}
                )
            },
        )
        self.watcher._note_restored(["extra"])
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertEqual(failed["tag"], "?")
        self.assertNotIn("repo", failed)
        self.assertIn("extra", failed["reason"])
        self.assertNotIn("incomplete", failed)

    def test_a_rollback_error_that_leaves_the_program_whole_does_not_block_confirmation(
        self,
    ):
        self.watcher.tick()
        self.healthy = False
        self.watcher.tick()
        self.watcher.tick()
        with (
            mock.patch.object(updater, "rollback", side_effect=UpdateError("kaputt")),
            self.assertLogs("energie", "ERROR"),
        ):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertIn("kaputt", self.watcher.warning())
        self.healthy = True  # die neue Fassung antwortet doch: bestätigen, Warnung weg
        self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertIsNone(self.watcher.warning())
        self.assert_program_and_data("0.9.1")

    def test_a_half_finished_swap_without_marker_is_finished_by_the_watcher(self):
        with (
            stuck(self.path("static"), os.path.join(self.backup, "energie")),
            self.assertLogs("energie", "ERROR"),
        ):
            self.watcher.tick()  # Tausch und Rückweg scheitern
        self.assertFalse(os.path.isdir(self.path("energie")))
        self.assertIn("Rückweg ist unvollständig", self.watcher.warning())
        self.assertEqual(self.watcher.tick(), "rolled_back")  # Hindernis weg
        self.assert_program_and_data()
        self.assertEqual(self.restarts, [1])
        self.assertIn("vorherige Version ist wiederhergestellt", self.watcher.warning())
        self.assertNotIn("Programm ist unvollständig", self.watcher.warning())
        self.assertNotIn("incomplete", read_json(os.path.join(self.state, FAILED_FILE)))

    def test_a_stale_restoring_state_without_backup_is_dropped(self):
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
            json.dump({"state": "restoring", "out": [], "in": []}, fh)
        self.watcher.tick()
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))

    def test_a_failed_failure_marker_does_not_free_older_failed_releases(self):
        self.put(self.state, {FAILED_FILE: json.dumps({"tag": "v0.9.1"})})
        releases = [base.release("v0.9.1"), base.release("v0.9.2")]
        with (
            mock.patch(
                "energie.updater.fetch_releases",
                return_value=(releases, "etag-2"),
            ),
            self.failing_swap(),
            mock.patch(
                "energie.updater.mark_failed", side_effect=OSError("Platte voll")
            ),
        ):
            self.watcher.tick()
            self.watcher._last_run = float("-inf")  # nächster Takt
            self.watcher.tick()
        self.assertEqual(self.download_calls, ["v0.9.2"], "v0.9.1 bleibt gesperrt")
        self.assert_program_and_data()

    def test_busy_check_leaves_the_health_counter_alone_and_a_rollback_holds_the_lock(
        self,
    ):
        self.watcher.tick()
        self.healthy = False
        self.watcher.tick()
        with self.watcher._lock:
            self.assertEqual(self.watcher.tick(), "busy")
        self.assertEqual(self.watcher._unhealthy, 1)
        seen = []

        def spy(app_dir, reason, marker):
            seen.append(self.watcher._lock.locked())
            with self.assertRaisesRegex(
                UpdateError, "läuft bereits"
            ):  # kein Update dazwischen
                self.watcher.run()
            raise UpdateError("nur zum Test")

        self.watcher.tick()
        with (
            mock.patch.object(updater, "rollback", spy),
            self.assertLogs("energie", "ERROR"),
        ):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertEqual(seen, [True])
        self.assertFalse(self.watcher._lock.locked(), "Sperre nach dem Fehler frei")

    def break_both_ways(self):
        """Tausch und Rückweg scheitern: das Programm ist halb alt, halb neu, keine Update-Marke."""
        return stuck(self.path("static"), os.path.join(self.backup, "energie"))

    def test_a_failing_way_back_without_marker_waits_before_the_next_try(self):
        clock = mock.Mock(return_value=1000.0)  # vom Test geführte Uhr, fester Start
        with (
            mock.patch.object(updater.time, "monotonic", clock),
            self.break_both_ways(),
            self.assertLogs("energie", "ERROR"),
        ):
            self.watcher.tick()
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertEqual(
            read_json(os.path.join(self.state, SWAP_FILE))["state"], "restoring"
        )
        with (
            mock.patch.object(updater.time, "monotonic", clock),
            mock.patch.object(updater, "restore", wraps=updater.restore) as spy,
        ):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
            spy.assert_not_called()  # noch in der Wartezeit
            clock.return_value = 1000.0 + updater.ROLLBACK_RETRY_S + 1
            self.assertEqual(self.watcher.tick(), "rolled_back")
            spy.assert_called_once()
        self.assert_program_and_data()
        self.assertIsNone(self.watcher._rollback_error)
        self.assertFalse(self.watcher._rollback_half)

    def test_the_way_back_is_finished_even_with_auto_update_off(self):
        with self.break_both_ways(), self.assertLogs("energie", "ERROR"):
            self.watcher.tick()
        self.watcher.save(
            {"enabled": False, "repo": "kayl-codes/Energy-Monitor", "token": "T0K"}
        )
        self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assert_program_and_data()

    def test_the_way_back_without_marker_does_not_run_beside_another_check(self):
        with self.break_both_ways(), self.assertLogs("energie", "ERROR"):
            self.watcher.tick()
        with (
            self.watcher._lock,
            mock.patch.object(updater, "restore") as spy,
        ):
            self.assertEqual(self.watcher.tick(), "busy")
        spy.assert_not_called()
        self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assert_program_and_data()
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))

    def test_after_the_way_back_a_newer_release_is_confirmed_not_rolled_back(self):
        with self.break_both_ways(), self.assertLogs("energie", "ERROR"):
            self.watcher.tick()
        self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assertFalse(self.watcher._rollback_half)
        self.assertIsNone(self.watcher._rollback_error)
        newer = [base.release("v0.9.2")]
        with mock.patch("energie.updater.fetch_releases", return_value=(newer, "e")):
            self.watcher._last_run = float("-inf")
            self.watcher.tick()
        self.assertEqual(self.download_calls[-1], "v0.9.2")
        self.assertEqual(self.watcher.tick(), "confirmed")
        self.assert_program_and_data("0.9.2")

    def test_a_later_successful_install_clears_the_flags_of_a_failed_way_back(self):
        with self.break_both_ways(), self.assertLogs("energie", "ERROR"):
            self.watcher.tick()
        self.assertTrue(self.watcher._rollback_half)
        newer = [base.release("v0.9.2")]
        with mock.patch("energie.updater.fetch_releases", return_value=(newer, "e")):
            self.watcher.run(
                force=True
            )  # das Hindernis ist weg: der Rückweg gelingt zuerst
        self.assertFalse(self.watcher._rollback_half)
        self.assertIsNone(self.watcher._rollback_error)
        self.assertEqual(self.watcher.tick(), "confirmed", "gesund: kein Rückfall")
        self.assert_program_and_data("0.9.2")

    def test_a_failed_way_back_is_shown_even_if_the_failure_marker_cannot_be_written(
        self,
    ):
        with (
            self.break_both_ways(),
            mock.patch(
                "energie.updater.mark_failed", side_effect=OSError("Platte voll")
            ),
            self.assertLogs("energie", "ERROR"),
        ):
            self.watcher.tick()
            self.assertFalse(os.path.exists(os.path.join(self.state, FAILED_FILE)))
            self.watcher._last_run = float("-inf")
            self.watcher.tick()
        self.assertTrue(
            self.watcher.warning().startswith(
                "Rückfall auf die alte Version nicht möglich"
            )
        )
        self.assertEqual(self.download_calls, [NEW_TAG], "kein zweiter Versuch")

    def test_a_failure_marker_that_cannot_be_updated_after_the_way_back_still_blocks_the_tag(
        self,
    ):
        with self.break_both_ways(), self.assertLogs("energie", "ERROR"):
            self.watcher.tick()
        with (
            mock.patch(
                "energie.updater.mark_failed", side_effect=OSError("Platte voll")
            ),
            self.assertLogs("energie", "ERROR"),
        ):
            self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assertIn(("kayl-codes/Energy-Monitor", NEW_TAG), self.watcher._skipped)
        self.watcher._last_run = float("-inf")
        self.watcher.tick()
        self.assertEqual(self.download_calls, [NEW_TAG], "nicht erneut geladen")

    def test_leftovers_of_the_way_back_without_marker_are_added_to_the_reason(self):
        self.put(self.app, {"extras/x.txt": "X"})
        with self.break_both_ways(), self.assertLogs("energie", "ERROR"):
            self.watcher.tick()
        swap = read_json(os.path.join(self.state, SWAP_FILE))
        swap["in"] = [*swap.get("in", []), "extras"]
        with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
            json.dump(swap, fh)
        with stuck(self.path("extras")), self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "rolled_back")
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertIn(
            "Reste der neuen Fassung bleiben liegen: extras", failed["reason"]
        )
        self.assertNotIn("incomplete", failed)

    def test_a_skipped_tag_ignores_the_case_of_the_repo_name(self):
        self.watcher._skipped.add(("KAYL-codes/energy-MONITOR", NEW_TAG))
        self.watcher._last_run = float("-inf")
        self.watcher.tick()
        self.assertEqual(self.download_calls, [])
        self.watcher._skipped.clear()

    def test_leftovers_go_into_an_existing_failure_marker_without_a_leading_separator(
        self,
    ):
        self.put(self.app, {"extras/x.txt": "X"})
        self.put(self.state, {FAILED_FILE: json.dumps({"tag": "v0.0.1"})})
        with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
            json.dump({"state": "restoring", "out": [], "in": ["extras"]}, fh)
        self.put(self.backup, {"alt.txt": "alt"})  # etwas, das noch zurückzuholen ist
        with stuck(self.path("extras")), self.assertLogs("energie", "WARNING"):
            self.assertEqual(self.watcher.tick(), "rolled_back")
        reason = read_json(os.path.join(self.state, FAILED_FILE))["reason"]
        self.assertEqual(reason, "Reste der neuen Fassung bleiben liegen: extras")

    def put_swap_state(self, state):
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
            json.dump({"state": state, "out": [], "in": []}, fh)

    def test_an_emptied_backup_beside_a_leftover_restoring_marker_is_stale(self):
        """`restore()` lässt den leeren Backup-Ordner stehen; ist die Marke geblieben, ist sie veraltet."""
        os.makedirs(self.backup, exist_ok=True)
        self.put_swap_state("restoring")
        with self.assertLogs("energie", "WARNING"):
            self.assertIsNone(self.watcher.tick())
        self.assertEqual(self.restarts, [])
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))

    def put_plan(self, plan_in, plan_out=(), old_back=True):
        os.makedirs(self.state, exist_ok=True)
        plan = {"state": "restoring", "out": list(plan_out), "in": list(plan_in)}
        if old_back:
            plan["old_back"] = True
        with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
            json.dump(plan, fh)

    def test_a_stale_marker_still_removes_the_new_only_entries(self):
        """Der Prozess endete nach dem Zurückholen, vor dem Entfernen der neuen Einträge."""
        os.makedirs(self.backup, exist_ok=True)
        self.put(self.app, {"neu.py": "N"})
        self.put_plan(["neu.py", "app.py"], ["app.py"])
        with self.assertLogs("energie", "WARNING"):
            self.assertIsNone(self.watcher.tick())
        self.assertFalse(os.path.exists(os.path.join(self.app, "neu.py")))
        self.assertTrue(os.path.exists(os.path.join(self.app, "app.py")))
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))

    def test_a_stale_marker_without_the_old_back_note_keeps_the_running_program(self):
        """Backup von Hand geleert, die neue Fassung läuft: ohne Vermerk bleibt alles liegen."""
        os.makedirs(self.backup, exist_ok=True)
        self.put(self.app, {"neu.py": "N"})
        self.put_plan(["neu.py"], old_back=False)
        with self.assertLogs("energie", "WARNING"):
            self.assertIsNone(self.watcher.tick())
        self.assertTrue(os.path.exists(os.path.join(self.app, "neu.py")))

    def test_a_stale_marker_reports_new_only_entries_that_stay(self):
        os.makedirs(self.backup, exist_ok=True)
        self.put(self.app, {"neu.py": "N"})
        self.put_plan(["neu.py"])
        updater.mark_failed(self.app, "v0.9.1", "kaputt", incomplete=True)
        with (
            mock.patch.object(updater, "_remove", side_effect=OSError("gesperrt")),
            self.assertLogs("energie", "WARNING") as logs,
        ):
            self.assertIsNone(self.watcher.tick())
        self.assertIn("neu.py", " ".join(logs.output))
        self.assertTrue(os.path.exists(os.path.join(self.app, "neu.py")))
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertIn(
            "kaputt; Reste der neuen Fassung bleiben liegen: neu.py", failed["reason"]
        )
        self.assertFalse(failed.get("incomplete"))

    def test_a_stale_marker_leaves_protected_names_alone(self):
        os.makedirs(self.backup, exist_ok=True)
        self.put(self.app, {"meine.db": "Daten"})
        self.put_plan(["meine.db"])
        self.watcher.keep = mock.Mock(return_value=["meine.db"])
        with self.assertLogs("energie", "WARNING"):
            self.assertIsNone(self.watcher.tick())
        self.assertEqual(self.read("meine.db"), "Daten")

    def test_restore_notes_that_the_old_version_is_back_before_it_drops_the_new_entries(
        self,
    ):
        self.put(self.backup, {"app.py": "alt"})
        self.put(self.app, {"neu.py": "N"})
        self.put_plan(["neu.py", "app.py"], ["app.py"], old_back=False)
        with (
            mock.patch.object(
                updater, "_drop_new_only", side_effect=OSError("Abbruch")
            ),
            self.assertRaises(OSError),
        ):
            updater.restore(self.app, self.state, ())
        self.assertEqual(
            read_json(os.path.join(self.state, SWAP_FILE)),
            {
                "state": "restoring",
                "in": ["neu.py", "app.py"],
                "out": ["app.py"],
                "old_back": True,
            },
        )

    def test_a_failed_new_attempt_drops_an_earlier_old_back_note(self):
        os.makedirs(self.backup, exist_ok=True)
        self.put_plan(["neu.py"], ["gibt-es-nicht"])
        with self.assertRaises(updater.RestoreError):
            updater.restore(self.app, self.state, ())
        self.assertNotIn("old_back", read_json(os.path.join(self.state, SWAP_FILE)))

    def test_restore_with_an_invalid_marker_still_puts_the_backup_back(self):
        self.put(self.backup, {"app.py": "alt"})
        with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
            fh.write('["x"]')
        with self.assertLogs("energie", "WARNING") as logs:
            self.assertEqual(updater.restore(self.app, self.state, ()), [])
        self.assertIn("ohne Plan", " ".join(logs.output))
        self.assertEqual(self.read("app.py"), "alt")

    def test_a_marker_that_cannot_be_removed_does_not_grow_the_reason(self):
        os.makedirs(self.backup, exist_ok=True)
        self.put(self.app, {"neu.py": "N"})
        self.put_plan(["neu.py"])
        updater.mark_failed(self.app, "v0.9.1", "kaputt", incomplete=True)
        with (
            mock.patch.object(updater, "_remove", side_effect=OSError("gesperrt")),
            mock.patch.object(updater, "_forget_swap"),
            self.assertLogs("energie", "WARNING"),
        ):
            self.watcher.tick()
            self.watcher.tick()
        self.assertEqual(
            read_json(os.path.join(self.state, FAILED_FILE))["reason"],
            "kaputt; Reste der neuen Fassung bleiben liegen: neu.py",
        )

    def test_an_old_back_note_removes_nothing_while_the_program_is_incomplete(self):
        shutil.rmtree(self.path("static"))
        os.makedirs(self.backup, exist_ok=True)
        self.put(self.app, {"neu.py": "N"})
        self.put_plan(["neu.py"])
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertEqual(self.read("neu.py"), "N")
        self.assertTrue(os.path.exists(os.path.join(self.state, SWAP_FILE)))

    def test_a_marker_that_is_no_json_object_is_present_but_invalid(self):
        os.makedirs(self.state, exist_ok=True)
        for content in ('["x"]', '"text"', "42"):
            with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
                fh.write(content)
            self.assertEqual(updater._swap_state(self.state), "", content)
            self.assertEqual(updater._read_plan(self.state), {}, content)

    def test_an_unreadable_keep_setting_makes_the_way_back_fail_visibly(self):
        os.makedirs(self.backup, exist_ok=True)
        self.put_swap_state("restoring")
        self.watcher.keep = mock.Mock(side_effect=OSError("gesperrt"))
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertIn("Geschützte Pfade", self.watcher.warning())
        self.assertEqual(self.restarts, [])

    def test_an_empty_backup_with_a_planned_entry_gone_is_not_called_stale(self):
        os.makedirs(self.backup, exist_ok=True)
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
            json.dump({"state": "restoring", "out": ["gibt-es-nicht"], "in": []}, fh)
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertTrue(self.watcher._rollback_half)
        self.assertTrue(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        self.assertIn("gibt-es-nicht", self.watcher.warning())

    def test_data_that_is_already_in_the_program_does_not_keep_the_way_back_running(
        self,
    ):
        os.makedirs(self.backup, exist_ok=True)
        self.put(self.app, {"config.json": "{}"})
        self.put(self.backup, {"config.json": "{}", ".part-x": "Hilfe"})
        self.put_swap_state("restoring")
        with self.assertLogs("energie", "WARNING"):
            self.assertIsNone(self.watcher.tick())
        self.assertEqual(self.restarts, [])

    def test_the_way_back_is_not_resumed_when_another_run_has_finished_it(self):
        """Der Takt sah „restoring“; bis zur Sperre hat ein Update fertig eingespielt."""
        self.watcher.tick()  # Update eingespielt: Tauschmarke „done“, Update-Marke da
        self.assertTrue(self.watcher.status()["pending"])
        restarts = len(self.restarts)
        with mock.patch.object(updater, "restore") as spy:
            self.assertIsNone(self.watcher._finish_restore(self.state))
        spy.assert_not_called()
        self.assertEqual(len(self.restarts), restarts, "kein weiterer Neustart")
        self.assertIn("0.9.1", self.read("energie/about.py"), "die neue Fassung bleibt")

    def test_the_way_back_is_not_resumed_once_the_marker_is_no_longer_restoring(self):
        self.put_swap_state("done")
        with mock.patch.object(updater, "restore") as spy:
            self.assertIsNone(self.watcher._finish_restore(self.state))
        spy.assert_not_called()

    def test_a_skipped_tag_does_not_block_the_same_tag_in_another_repo(self):
        self.watcher._skipped.add(("andere/Repo", NEW_TAG))
        self.watcher._last_run = float("-inf")
        self.watcher.tick()
        self.assertEqual(self.download_calls, [NEW_TAG])
        self.watcher._skipped.clear()

    def test_a_stale_restoring_state_also_clears_a_persisted_incomplete_flag(self):
        updater.mark_failed(self.app, NEW_TAG, "Test", None, True)
        self.put_plan([])  # mit dem Vermerk, dass das Alte zurück war
        with self.assertLogs("energie", "WARNING"):
            self.assertIsNone(self.watcher.tick())
        failed = read_json(os.path.join(self.state, FAILED_FILE))
        self.assertNotIn("incomplete", failed)
        self.assertNotIn("unvollständig", self.watcher.warning())

    def test_a_stale_state_without_the_old_back_note_keeps_the_incomplete_warning(self):
        updater.mark_failed(self.app, NEW_TAG, "Test", None, True)
        self.put_swap_state("restoring")
        with self.assertLogs("energie", "WARNING"):
            self.assertIsNone(self.watcher.tick())
        self.assertTrue(read_json(os.path.join(self.state, FAILED_FILE))["incomplete"])
        self.assertIn("unvollständig", self.watcher.warning())
        self.assertFalse(os.path.exists(os.path.join(self.state, SWAP_FILE)))

    def test_a_stale_restoring_state_clears_the_flags_of_the_failed_way_back(self):
        self.watcher._rollback_half = True
        self.watcher._rollback_error = "alt"
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
            json.dump({"state": "restoring", "out": [], "in": []}, fh)
        self.assertIsNone(self.watcher.tick())
        self.assertFalse(self.watcher._rollback_half)
        self.assertIsNone(self.watcher._rollback_error)

    def test_a_restoring_state_without_backup_and_without_program_is_not_forgotten(
        self,
    ):
        shutil.rmtree(self.path("static"))
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, SWAP_FILE), "w", encoding="utf-8") as fh:
            json.dump({"state": "restoring", "out": [], "in": []}, fh)
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertTrue(os.path.exists(os.path.join(self.state, SWAP_FILE)))
        self.assertIn("Backup fehlt", self.watcher.warning())
        self.assertTrue(self.watcher._rollback_half)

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
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "a"), os.path.join(tmp, "b")
            os.makedirs(src)
            with (
                mock.patch("os.rename", side_effect=denied(src)) as rename,
                mock.patch("shutil.move", side_effect=AssertionError("kopiert")),
                self.assertRaises(PermissionError),
            ):
                updater._move(src, dst)
            rename.assert_called_once_with(src, dst)
            self.assertTrue(os.path.isdir(src))
            self.assertFalse(os.path.lexists(dst))

    def across_drives(self):
        """`os.rename` meldet zwischen den Ordnern „anderes Laufwerk“, innerhalb eines gelingt es."""
        real_rename = os.rename
        exdev = OSError(errno.EXDEV, "Invalid cross-device link")

        def rename(src, dst):
            if os.path.basename(src) == "quelle" and os.path.basename(dst) == "ziel":
                raise exdev
            return real_rename(src, dst)

        return mock.patch("os.rename", rename)

    def test_across_drives_it_copies_a_folder_completely_and_removes_the_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "quelle"), os.path.join(tmp, "ziel")
            os.makedirs(os.path.join(src, "sub"))
            for rel in ("a.txt", os.path.join("sub", "b.txt")):
                with open(os.path.join(src, rel), "w", encoding="utf-8") as fh:
                    fh.write(rel)
            with self.across_drives():
                updater._move(src, dst)
            self.assertFalse(os.path.exists(src))
            with open(os.path.join(dst, "sub", "b.txt"), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), os.path.join("sub", "b.txt"))
            self.assertEqual(os.listdir(tmp), ["ziel"], "keine Teilkopie übrig")

    def test_across_drives_it_copies_a_single_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "quelle"), os.path.join(tmp, "ziel")
            with open(src, "w", encoding="utf-8") as fh:
                fh.write("A")
            with self.across_drives():
                updater._move(src, dst)
            with open(dst, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "A")
            self.assertEqual(os.listdir(tmp), ["ziel"])

    @unittest.skipIf(os.name == "nt", "Verknüpfungen brauchen unter Windows Rechte")
    def test_across_drives_a_link_stays_a_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "quelle"), os.path.join(tmp, "ziel")
            os.makedirs(os.path.join(tmp, "woanders"))
            os.symlink("woanders", src)
            with self.across_drives():
                updater._move(src, dst)
            self.assertEqual(os.readlink(dst), "woanders")
            self.assertTrue(os.path.isdir(os.path.join(tmp, "woanders")))

    def test_across_drives_a_source_that_cannot_be_removed_leaves_a_whole_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "quelle"), os.path.join(tmp, "ziel")
            os.makedirs(src)
            with open(os.path.join(src, "a.txt"), "w", encoding="utf-8") as fh:
                fh.write("A")
            real_remove = updater._remove

            def remove(path):
                if ".gone-" in os.path.basename(path):
                    raise denied(path)
                return real_remove(path)

            with (
                self.across_drives(),
                mock.patch.object(updater, "_remove", remove),
                self.assertLogs("energie", "WARNING"),
            ):
                updater._move(src, dst)  # die Quelle war schon atomar weg: kein Fehler
            self.assertFalse(os.path.exists(src))
            self.assertTrue(os.path.isfile(os.path.join(dst, "a.txt")))
            hidden = [n for n in os.listdir(tmp) if n.startswith(".gone-")]
            self.assertEqual(len(hidden), 1, "der Rest trägt einen versteckten Namen")

    def test_across_drives_a_source_that_cannot_be_set_aside_stays_whole(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "quelle"), os.path.join(tmp, "ziel")
            os.makedirs(src)
            with open(os.path.join(src, "a.txt"), "w", encoding="utf-8") as fh:
                fh.write("A")
            real_rename = os.rename

            def rename(a, b):
                if os.path.basename(a) == "quelle":
                    if os.path.basename(b) == "ziel":
                        raise OSError(errno.EXDEV, "Invalid cross-device link")
                    raise denied(a)  # die Quelle lässt sich nicht beiseiteschieben
                return real_rename(a, b)

            with mock.patch("os.rename", rename), self.assertRaises(PermissionError):
                updater._move(src, dst)
            self.assertEqual(os.listdir(tmp), ["quelle"], "kein volles Ziel daneben")
            self.assertTrue(os.path.isfile(os.path.join(src, "a.txt")))

    def test_across_drives_a_target_that_cannot_be_discarded_is_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "quelle"), os.path.join(tmp, "ziel")
            os.makedirs(src)
            with open(os.path.join(src, "a.txt"), "w", encoding="utf-8") as fh:
                fh.write("A")
            real_rename = os.rename

            def rename(a, b):
                if os.path.basename(a) in ("quelle", "ziel"):
                    if os.path.basename(b) == "ziel":
                        raise OSError(errno.EXDEV, "Invalid cross-device link")
                    raise denied(
                        a
                    )  # weder Quelle noch Ziel lassen sich beiseiteschieben
                return real_rename(a, b)

            with (
                mock.patch("os.rename", rename),
                self.assertRaises(PermissionError),
                self.assertLogs("energie", "WARNING") as logs,
            ):
                updater._move(src, dst)
            self.assertIn("ließ sich nicht wegräumen", logs.output[0])
            self.assertTrue(os.path.isdir(src))
            with open(os.path.join(dst, "a.txt"), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "A", "das Ziel bleibt als ganze Kopie")

    def test_across_drives_a_failed_copy_leaves_no_partial_target_and_keeps_the_source(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "quelle"), os.path.join(tmp, "ziel")
            os.makedirs(src)
            with open(os.path.join(src, "a.txt"), "w", encoding="utf-8") as fh:
                fh.write("A")
            real_copytree = shutil.copytree

            def broken(source, target, *args, **kwargs):
                real_copytree(source, target, *args, **kwargs)  # fast fertig ...
                raise denied(source)  # ... dann der Fehler

            with (
                self.across_drives(),
                mock.patch("shutil.copytree", broken),
                self.assertRaises(PermissionError),
            ):
                updater._move(src, dst)
            self.assertEqual(os.listdir(tmp), ["quelle"])
            self.assertTrue(os.path.isfile(os.path.join(src, "a.txt")))


if __name__ == "__main__":
    sys.exit(unittest.main())
