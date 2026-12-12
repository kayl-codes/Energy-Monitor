import contextlib
import functools
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from energie import updater
from energie.server import App, make_handler
from energie.updater import (
    FAILED_FILE,
    MARKER_FILE,
    STATE_DIR,
    InstallError,
    InternalUpdateError,
    UpdateError,
    UpdateWatcher,
    clean_repo,
    extract,
    install,
    pick_release,
    read_json,
    startup_guard,
    validate,
    version_key,
    write_json,
)

NEW_TAG = "v0.9.1"


def release(tag, prerelease=False, draft=False):
    return {"tag_name": tag, "prerelease": prerelease, "draft": draft}


class VersionTest(unittest.TestCase):
    def test_order_release_candidate_before_release(self):
        keys = [version_key(t) for t in ("v1.0.0-rc1", "v1.0.0", "v1.0.1", "0.9.0")]
        self.assertEqual(sorted(keys), [keys[3], keys[0], keys[1], keys[2]])
        self.assertLess(version_key("v1.0.0-rc1"), version_key("v1.0.0-rc2"))
        self.assertLess(version_key("v0.9.9"), version_key("v0.10.0"))

    def test_no_version_gives_none(self):
        for tag in ("latest", "v1", "v1.2.3.4", "v1.2.3-beta", "", None):
            self.assertIsNone(version_key(tag))

    def test_pick_newest_release_only(self):
        rels = [
            release("v0.9.1"),
            release("v0.9.3"),
            release("v0.9.2"),
            release("v0.8.0"),
        ]
        self.assertEqual(pick_release(rels, "0.9.0", False)["tag_name"], "v0.9.3")
        self.assertIsNone(pick_release(rels, "0.9.3", False))

    def test_candidates_need_switch(self):
        rels = [release("v1.0.0-rc1", True), release("v0.9.1")]
        self.assertEqual(pick_release(rels, "0.9.0", False)["tag_name"], "v0.9.1")
        self.assertEqual(pick_release(rels, "0.9.0", True)["tag_name"], "v1.0.0-rc1")

    def test_prerelease_flag_counts_even_without_rc_in_tag(self):
        self.assertIsNone(
            pick_release([release("v0.9.1", prerelease=True)], "0.9.0", False)
        )

    def test_drafts_failed_and_foreign_tags_are_skipped(self):
        rels = [release("v0.9.2", draft=True), release("v0.9.1"), release("nightly")]
        self.assertEqual(pick_release(rels, "0.9.0", True)["tag_name"], "v0.9.1")
        self.assertIsNone(pick_release(rels, "0.9.0", True, skip="v0.9.1"))

    def test_repo_validation(self):
        self.assertEqual(
            clean_repo(" kayl-codes/Energy-Monitor "), "kayl-codes/Energy-Monitor"
        )
        self.assertEqual(clean_repo(""), "")
        for bad in ("nur-name", "a/b/c", "https://github.com/a/b", "a/b c"):
            with self.assertRaises(ValueError):
                clean_repo(bad)


def make_archive(path, files, root="owner-repo-abc123"):
    with tarfile.open(path, "w:gz") as tar:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(f"{root}/{name}" if root else name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def program(version, extra=None):
    files = {
        "app.py": "import energie.about\n",
        "energie/__init__.py": "",
        "energie/about.py": f'VERSION = "{version}"\n',
        "static/index.html": f"<p>{version}</p>",
    }
    return {**files, **(extra or {})}


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # Zustand im Speicher des Moduls darf nicht in den nächsten Test lecken
        self.addCleanup(updater._UNRECORDED.clear)
        self.app = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(self.app, "data"))
        self.put(self.app, program("0.9.0"))
        self.put(
            self.app, {"config.json": "{}", "data/energie.db": "DB", "old_only.py": "x"}
        )

    @staticmethod
    def put(base, files):
        for name, text in files.items():
            path = os.path.join(base, *name.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)

    def read(self, rel):
        with open(os.path.join(self.app, *rel.split("/")), encoding="utf-8") as fh:
            return fh.read()

    def archive(self, files, root="owner-repo-abc123"):
        path = os.path.join(self.tmp, "release.tar.gz")
        make_archive(path, files, root)
        return path


class RecordingLock:
    """Sperre, die festhält, ob sie gerade gehalten wird und wie oft sie genommen wurde."""

    def __init__(self):
        self.held = False
        self.taken = 0

    def __enter__(self):
        self.held = True
        self.taken += 1

    def __exit__(self, *_exc):
        self.held = False


class InstallTest(TempDirTest):
    def test_install_swaps_program_and_keeps_data_and_config(self):
        install(self.archive(program(NEW_TAG.lstrip("v"))), self.app, NEW_TAG)
        self.assertIn("0.9.1", self.read("energie/about.py"))
        self.assertEqual(self.read("data/energie.db"), "DB")
        self.assertEqual(self.read("config.json"), "{}")
        # kein Programmname und nicht im Release: bleibt liegen (siehe PROGRAM_NAMES)
        self.assertEqual(self.read("old_only.py"), "x")
        marker = read_json(os.path.join(self.app, STATE_DIR, MARKER_FILE))
        self.assertEqual((marker["to"], marker["attempts"]), (NEW_TAG, 0))
        self.assertFalse(
            [
                n
                for n in os.listdir(os.path.join(self.app, STATE_DIR))
                if n.startswith("new-")
            ]
        )

    def test_version_must_match_tag(self):
        with self.assertRaises(InstallError) as ctx:
            install(self.archive(program("0.9.5")), self.app, NEW_TAG)
        self.assertIn("passt nicht", str(ctx.exception))
        self.assertIn("0.9.0", self.read("energie/about.py"))

    def test_syntax_error_is_rejected_before_swap(self):
        files = program("0.9.1", {"energie/broken.py": "def (:\n"})
        with self.assertRaises(InstallError):
            install(self.archive(files), self.app, NEW_TAG)
        self.assertIn("0.9.0", self.read("energie/about.py"))

    def test_import_error_is_rejected_before_swap(self):
        files = program("0.9.1", {"app.py": "import gibt_es_nicht\n"})
        with self.assertRaises(InstallError) as ctx:
            install(self.archive(files), self.app, NEW_TAG)
        self.assertIn("Importtest", str(ctx.exception))

    def test_archive_without_program_is_rejected(self):
        with self.assertRaises(InstallError):
            install(self.archive({"README.md": "x"}), self.app, NEW_TAG)

    def test_path_traversal_and_links_are_rejected(self):
        for name in ("../evil.py", "/abs.py"):
            path = os.path.join(self.tmp, "bad.tar.gz")
            make_archive(path, {name: "x"}, root="")
            with self.assertRaises(InstallError):
                extract(path, os.path.join(self.tmp, "out"))
        link = os.path.join(self.tmp, "link.tar.gz")
        with tarfile.open(link, "w:gz") as tar:
            info = tarfile.TarInfo("root/l")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tar.addfile(info)
        with self.assertRaises(InstallError):
            extract(link, os.path.join(self.tmp, "out2"))

    def test_corrupt_archive_is_rejected(self):
        path = os.path.join(self.tmp, "x.tar.gz")
        with open(path, "wb") as fh:
            fh.write(b"kein archiv")
        with self.assertRaises(InstallError):
            install(path, self.app, NEW_TAG)

    def test_dotfiles_of_the_release_are_not_installed(self):
        files = program("0.9.1", {".github/workflows/ci.yml": "x", ".gitignore": "x"})
        install(self.archive(files), self.app, NEW_TAG)
        self.assertFalse(os.path.exists(os.path.join(self.app, ".github")))
        self.assertFalse(os.path.exists(os.path.join(self.app, ".gitignore")))

    def test_failed_swap_restores_everything(self):
        real_move = updater._move
        calls = []

        def flaky(src, dst):
            calls.append(src)
            if len(calls) == 4:  # mitten im Einspielen
                raise OSError("gesperrt")
            return real_move(src, dst)

        with (
            mock.patch("energie.updater._move", flaky),
            self.assertRaises(InstallError),
        ):
            install(self.archive(program("0.9.1")), self.app, NEW_TAG)
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertTrue(os.path.exists(os.path.join(self.app, "old_only.py")))
        self.assertEqual(self.read("data/energie.db"), "DB")

    def test_lock_covers_the_cancel_check_and_the_swap_but_not_the_validation(self):
        lock, held = RecordingLock(), {}
        real_validate, real_swap = updater.validate, updater.swap

        def validate_spy(*args):
            held["validate"] = lock.held
            return real_validate(*args)

        def cancelled():
            held["cancelled"] = lock.held
            return False

        def swap_spy(*args):
            held["swap"] = lock.held
            real_swap(*args)

        with (
            mock.patch("energie.updater.validate", validate_spy),
            mock.patch("energie.updater.swap", swap_spy),
        ):
            done = install(
                self.archive(program("0.9.1")), self.app, NEW_TAG, cancelled, None, lock
            )
        self.assertTrue(done)
        self.assertEqual(held, {"validate": False, "cancelled": True, "swap": True})
        self.assertEqual((lock.taken, lock.held), (1, False))
        self.assertIn("0.9.1", self.read("energie/about.py"))

    def test_cancelled_install_keeps_the_old_version_and_releases_the_lock(self):
        lock, held = RecordingLock(), {}

        def cancelled():
            held["cancelled"] = lock.held
            return True

        with mock.patch("energie.updater.swap") as swap:
            done = install(
                self.archive(program("0.9.1")), self.app, NEW_TAG, cancelled, None, lock
            )
        self.assertFalse(done)
        self.assertEqual((held, lock.taken, lock.held), ({"cancelled": True}, 1, False))
        swap.assert_not_called()
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertFalse(os.path.exists(os.path.join(self.app, STATE_DIR, MARKER_FILE)))

    def test_the_data_names_are_asked_under_the_lock_and_a_failure_releases_it(self):
        lock, held = RecordingLock(), []

        def keep():
            held.append(lock.held)
            return ("strom",)

        self.put(self.app, {"strom": "EIGENE DB"})
        install(
            self.archive(program("0.9.1")), self.app, NEW_TAG, None, None, lock, keep
        )
        self.assertEqual((held, lock.taken, lock.held), ([True], 1, False))
        self.assertEqual(self.read("strom"), "EIGENE DB")

        def broken():
            raise OSError("Store nicht lesbar")

        archive = self.archive(program("0.9.2"))
        with self.assertRaises(UpdateError):
            install(archive, self.app, "v0.9.2", None, None, lock, broken)
        self.assertEqual((lock.taken, lock.held), (2, False))

    def test_lock_is_released_when_the_cancel_check_raises(self):
        lock = RecordingLock()

        def cancelled():
            raise RuntimeError("kaputt")

        archive = self.archive(program("0.9.1"))
        with self.assertRaises(RuntimeError):
            install(archive, self.app, NEW_TAG, cancelled, None, lock)
        self.assertEqual((lock.taken, lock.held), (1, False))
        self.assertIn("0.9.0", self.read("energie/about.py"))

    def test_validate_returns_without_pycache_left(self):
        tree = os.path.join(self.tmp, "tree")
        self.put(tree, program("0.9.1"))
        validate(tree, NEW_TAG)
        left = [d for _r, dirs, _f in os.walk(tree) for d in dirs if d == "__pycache__"]
        self.assertEqual(left, [])


DB_FILES = {
    "energie.db": "DB",
    "energie.db-wal": "WAL",
    "energie.db-shm": "SHM",
    "energie.db.alt": "ALT",
    "backups/energie-1.db": "SICHERUNG",
}


class DataSafetyTest(TempDirTest):
    """Die Standard-Datenbank liegt neben app.py, nicht unter data/ (Fehler in 0.9.1-rc1)."""

    def setUp(self):
        super().setUp()
        self.put(self.app, DB_FILES)

    def assert_data_untouched(self, files=DB_FILES):
        for name, text in files.items():
            self.assertEqual(self.read(name), text, name)

    def test_database_next_to_the_program_survives_an_update(self):
        install(self.archive(program("0.9.1")), self.app, NEW_TAG)
        self.assertIn("0.9.1", self.read("energie/about.py"))
        self.assert_data_untouched()
        backup = os.path.join(self.app, STATE_DIR, "backup")
        # Datenbank, Begleiter und Sicherungsordner wurden nie ins Backup verschoben
        self.assertFalse(set(os.listdir(backup)) & {n.split("/")[0] for n in DB_FILES})

    def test_database_survives_a_rollback(self):
        install(self.archive(program("0.9.1")), self.app, NEW_TAG)
        self.put(self.app, {"energie.db": "NEUER STAND"})  # läuft weiter und schreibt
        for _ in range(3):
            startup_guard(self.app)
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assert_data_untouched({**DB_FILES, "energie.db": "NEUER STAND"})

    def test_rollback_does_not_overwrite_a_database_created_since(self):
        """Marke ohne `keep` (0.9.1-rc1): die Datenbank liegt im Backup, eine neue daneben."""
        state = os.path.join(self.app, STATE_DIR)
        backup = os.path.join(state, "backup")
        os.makedirs(backup)
        self.put(backup, {"energie.db": "ALT", "app.py": "ALTES PROGRAMM"})
        self.put(self.app, {"energie.db": "NEU", "app.py": "NEUES PROGRAMM"})
        write_json(
            os.path.join(state, MARKER_FILE),
            {"from": "0.9.0", "to": NEW_TAG, "attempts": 3},
        )
        self.assertTrue(startup_guard(self.app))
        self.assertEqual(self.read("app.py"), "ALTES PROGRAMM")  # der Rückfall lief
        self.assertEqual(self.read("energie.db"), "NEU")
        self.assertEqual(self.read(f"{STATE_DIR}/backup/energie.db"), "ALT")

    def test_names_are_kept_regardless_of_case_on_windows(self):
        with mock.patch.object(updater.os.path, "normcase", str.lower):
            self.assertTrue(updater._kept("Strom", {"strom"}))
            self.assertFalse(updater._kept("Strom2", {"strom"}))
            self.assertTrue(updater._kept("ENERGIE.DB", ()))  # auch die Muster
            self.assertTrue(updater._kept("Backups", ()))

    def test_configured_names_are_kept_and_remembered_for_the_rollback(self):
        self.put(self.app, {"strom": "EIGENE DB", "strom-wal": "W", "meine/x.txt": "X"})
        keep = updater.protected_names(
            self.app,
            os.path.join(self.app, "strom"),
            os.path.join(self.app, "meine", "sicherung"),
        )
        install(self.archive(program("0.9.1")), self.app, NEW_TAG, keep=keep)
        marker = read_json(os.path.join(self.app, STATE_DIR, MARKER_FILE))
        self.assertEqual(set(marker["keep"]), keep)
        self.assert_data_untouched(
            {"strom": "EIGENE DB", "strom-wal": "W", "meine/x.txt": "X"}
        )
        # ohne Konfiguration, nur mit der Marke: der dritte Start nimmt das Update zurück
        self.assertEqual(
            [startup_guard(self.app) for _ in range(3)], [False, False, True]
        )
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assert_data_untouched(
            {"strom": "EIGENE DB", "strom-wal": "W", "meine/x.txt": "X"}
        )

    def test_failed_swap_restores_without_touching_configured_data(self):
        self.put(self.app, {"strom": "EIGENE DB"})
        real_move = updater._move
        calls = []

        def failing_move(src, dst):
            calls.append(src)
            if len(calls) == 3:  # mitten im Tausch
                raise OSError("Platte voll")
            return real_move(src, dst)

        archive = self.archive(program("0.9.1"))
        keep = frozenset({"strom"})
        with (
            mock.patch("energie.updater._move", failing_move),
            self.assertRaises(InstallError),
        ):
            install(archive, self.app, NEW_TAG, keep=keep)
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assert_data_untouched({**DB_FILES, "strom": "EIGENE DB"})
        self.assert_no_pending_update()

    def test_failed_swap_while_the_new_files_move_in_restores_the_old_ones(self):
        """Der Fehler kommt erst im zweiten Teil: Neues liegt schon halb im Programmordner."""
        self.put(self.app, {"strom": "EIGENE DB"})
        real_move = updater._move
        failed = []

        def failing_move(src, dst):
            # `static` kommt als Letztes an die Reihe: app.py und energie sind dann schon neu
            if not failed and dst == os.path.join(self.app, "static"):
                failed.append(src)
                raise OSError("Platte voll")
            return real_move(src, dst)

        new = program("0.9.1", {"app.py": "# neu\n", "energie/new_only.py": "x"})
        archive = self.archive(new)
        with (
            mock.patch("energie.updater._move", failing_move),
            self.assertRaises(InstallError),
        ):
            install(archive, self.app, NEW_TAG, keep={"strom"})
        self.assertTrue(failed)
        self.assertEqual(self.read("app.py"), "import energie.about\n")
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertFalse(
            os.path.exists(os.path.join(self.app, "energie", "new_only.py"))
        )
        self.assertTrue(os.path.exists(os.path.join(self.app, "old_only.py")))
        self.assert_data_untouched({**DB_FILES, "strom": "EIGENE DB"})
        self.assert_no_pending_update()

    def assert_no_pending_update(self):
        self.assertFalse(os.path.exists(os.path.join(self.app, STATE_DIR, MARKER_FILE)))

    def test_damaged_keep_in_the_marker_deletes_nothing(self):
        """Ein lückenhaft gelesener Schutz würde Daten unter eigenem Namen mitlöschen."""
        state = os.path.join(self.app, STATE_DIR)
        os.makedirs(os.path.join(state, "backup"))
        self.put(os.path.join(state, "backup"), {"app.py": "ALT"})
        self.put(self.app, {"app.py": "NEU", "strom": "EIGENE DB"})
        for keep in ("strom", ["strom", 7], 5, {"strom": 1}, None):  # None: `null`
            with self.subTest(keep=keep):
                marker = {
                    "from": "0.9.0",
                    "to": NEW_TAG,
                    "attempts": updater.MAX_START_ATTEMPTS + 1,
                    "keep": keep,
                }
                write_json(os.path.join(state, MARKER_FILE), marker)
                with self.assertLogs("energie", "ERROR"):
                    self.assertFalse(startup_guard(self.app))  # kein Rückfall
                self.assertEqual(self.read("app.py"), "NEU")
                self.assertEqual(self.read("strom"), "EIGENE DB")
                self.assertTrue(os.path.exists(os.path.join(state, MARKER_FILE)))
                self.assertEqual(self.read(f"{STATE_DIR}/backup/app.py"), "ALT")

    def test_protected_names_skip_a_path_that_relpath_rejects(self):
        """Unter Windows wirft `relpath` bei einem anderen Laufwerk einen ValueError."""
        with mock.patch("os.path.relpath", side_effect=ValueError("anderes Laufwerk")):
            self.assertEqual(
                updater.protected_names(self.app, "D:\\x\\energie.db"), set()
            )

    def test_protected_names_ignore_paths_outside_the_program_folder(self):
        outside = os.path.join(self.tmp, "woanders", "energie.db")
        self.assertEqual(updater.protected_names(self.app, outside), set())
        inside = updater.protected_names(self.app, os.path.join(self.app, "a", "b.db"))
        self.assertEqual(inside, {"a", "a-wal", "a-shm", "a-journal"})

    def test_protected_names_keep_the_link_inside_the_program_folder(self):
        target = os.path.join(self.tmp, "woanders")
        os.makedirs(target)
        link = os.path.join(self.app, "meinlink")
        try:
            os.symlink(target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Links sind hier nicht erlaubt")
        names = updater.protected_names(self.app, os.path.join(link, "energie.db"))
        self.assertIn("meinlink", names)

    def test_protected_names_treat_a_folder_starting_with_dots_as_inside(self):
        inside = updater.protected_names(
            self.app, os.path.join(self.app, "..daten", "energie.db")
        )
        self.assertEqual(
            inside, {"..daten", "..daten-wal", "..daten-shm", "..daten-journal"}
        )

    def test_data_path_in_the_updater_folder_stops_the_update(self):
        archive = self.archive(program("0.9.1"))
        with self.assertRaises(UpdateError):
            install(archive, self.app, NEW_TAG, keep=(STATE_DIR,))
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assert_no_pending_update()

    def test_data_path_in_the_updater_folder_is_found_regardless_of_case(self):
        archive = self.archive(program("0.9.1"))
        with (
            mock.patch.object(updater.os.path, "normcase", str.lower),
            self.assertRaises(UpdateError),
        ):
            install(archive, self.app, NEW_TAG, keep=(".Update",))
        self.assert_no_pending_update()

    def test_watcher_takes_the_data_names_as_they_are_when_it_asks(self):
        names = ["a"]
        watcher = UpdateWatcher(
            FakeStore(), self.app, lambda: None, lambda: True, keep=lambda: tuple(names)
        )
        names.append("b")  # Sicherungsordner zur Laufzeit geändert
        self.assertEqual(tuple(watcher.keep()), ("a", "b"))
        fixed = UpdateWatcher(
            FakeStore(), self.app, lambda: None, lambda: True, keep="strom"
        )
        self.assertEqual(fixed.keep(), "strom")  # nicht in Zeichen zerlegt

    def test_sqlite_files_with_any_suffix_are_kept(self):
        self.assertTrue(updater._kept("x.sqlite", ()))
        self.assertTrue(updater._kept("x.sqlite3", ()))
        self.assertTrue(updater._kept("x.sqlite3-wal", ()))
        self.assertTrue(updater._kept("x.sqlite-shm", ()))
        self.assertTrue(updater._kept("x.sqlite.bak", ()))
        self.assertTrue(updater._kept("x.sqlite3.alt", ()))
        self.assertFalse(updater._kept("sqlite_helper.py", ()))

    def test_data_path_in_a_folder_of_the_release_stops_the_update(self):
        self.put(self.app, {"energie/meine.dat": "D"})
        archive = self.archive(program("0.9.1"))
        with self.assertRaises(UpdateError):
            install(archive, self.app, NEW_TAG, keep=("energie",))
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertEqual(self.read("energie/meine.dat"), "D")
        self.assert_no_pending_update()

    def test_install_asks_for_the_data_names_right_before_the_swap(self):
        names = []

        def settings_change_meanwhile():
            names.append("strom")  # Einstellung während Download und Prüfung geändert
            return False

        self.put(self.app, {"strom": "EIGENE DB"})
        install(
            self.archive(program("0.9.1")),
            self.app,
            NEW_TAG,
            cancelled=settings_change_meanwhile,
            keep=lambda: tuple(names),
        )
        marker = read_json(os.path.join(self.app, STATE_DIR, MARKER_FILE))
        self.assertEqual(marker["keep"], ["strom"])
        self.assert_data_untouched({**DB_FILES, "strom": "EIGENE DB"})

    def test_a_single_name_is_not_split_into_characters(self):
        self.put(self.app, {"strom": "EIGENE DB"})
        install(self.archive(program("0.9.1")), self.app, NEW_TAG, keep="strom")
        marker = read_json(os.path.join(self.app, STATE_DIR, MARKER_FILE))
        self.assertEqual(marker["keep"], ["strom"])
        self.assert_data_untouched({**DB_FILES, "strom": "EIGENE DB"})

    def test_data_path_under_a_hidden_folder_of_the_release_does_not_block(self):
        self.put(self.app, {".meins/energie.db": "EIGENE DB"})
        extra = {".meins/readme": "aus dem Release"}
        install(
            self.archive(program("0.9.1", extra)), self.app, NEW_TAG, keep=(".meins",)
        )
        self.assertIn("0.9.1", self.read("energie/about.py"))
        self.assertEqual(self.read(".meins/energie.db"), "EIGENE DB")
        self.assertFalse(os.path.exists(os.path.join(self.app, ".meins", "readme")))

    def test_data_names_that_cannot_be_determined_stop_the_update(self):
        def broken():
            raise OSError("Store nicht lesbar")

        def locked():
            raise sqlite3.OperationalError("database is locked")

        def invalid():
            raise ValueError("kein Pfad")

        archive = self.archive(program("0.9.1"))
        for keep in (
            broken,
            locked,  # der Sicherungsordner steht in der Datenbank
            invalid,
            lambda: None,  # keine Namen
            lambda: [None],  # Eintrag ohne Pfadnamen
            lambda: (7,),
        ):
            with self.subTest(keep=keep), self.assertRaises(UpdateError):
                install(archive, self.app, NEW_TAG, keep=keep)
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assert_no_pending_update()


class RollbackTest(TempDirTest):
    def installed(self):
        install(self.archive(program("0.9.1")), self.app, NEW_TAG)

    def test_first_starts_are_counted_and_keep_new_version(self):
        self.installed()
        self.assertFalse(startup_guard(self.app))
        self.assertFalse(startup_guard(self.app))
        self.assertIn("0.9.1", self.read("energie/about.py"))

    def test_third_start_without_confirmation_rolls_back(self):
        self.installed()
        startup_guard(self.app)
        startup_guard(self.app)
        self.assertTrue(startup_guard(self.app))
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertTrue(os.path.exists(os.path.join(self.app, "old_only.py")))
        self.assertEqual(self.read("data/energie.db"), "DB")
        state = os.path.join(self.app, STATE_DIR)
        self.assertEqual(read_json(os.path.join(state, FAILED_FILE))["tag"], NEW_TAG)
        self.assertFalse(os.path.exists(os.path.join(state, MARKER_FILE)))
        self.assertFalse(startup_guard(self.app))  # danach keine Marke mehr

    def test_rollback_blocks_the_release_only_for_its_repo(self):
        install(self.archive(program("0.9.1")), self.app, NEW_TAG, repo="kayl-codes/a")
        startup_guard(self.app)
        startup_guard(self.app)
        startup_guard(self.app)
        failed = read_json(os.path.join(self.app, STATE_DIR, FAILED_FILE))
        self.assertEqual(updater.skipped_tag(failed, "kayl-codes/a"), NEW_TAG)
        self.assertIsNone(updater.skipped_tag(failed, "kayl-codes/b"))

    def test_rollback_without_a_repo_blocks_the_release_everywhere(self):
        self.installed()  # ohne Repo, etwa von einer älteren Fassung installiert
        startup_guard(self.app)
        startup_guard(self.app)
        startup_guard(self.app)
        failed = read_json(os.path.join(self.app, STATE_DIR, FAILED_FILE))
        self.assertNotIn("repo", failed)
        self.assertEqual(updater.skipped_tag(failed, "kayl-codes/b"), NEW_TAG)

    def test_no_marker_means_nothing_to_do(self):
        self.assertFalse(startup_guard(self.app))

    def pending(self):
        return os.path.join(self.app, STATE_DIR, MARKER_FILE)

    def set_counter(self, value):
        write_json(self.pending(), {**read_json(self.pending()), "attempts": value})

    def test_unreadable_start_counter_is_counted_anew(self):
        self.installed()
        marker = read_json(self.pending())
        for value in ("x", "2", None, [], True, 2.9, float("inf"), float("nan")):
            with self.subTest(value=value):
                # aus der Kopie, damit ein Fehlschlag die folgenden Werte nicht verdeckt
                write_json(self.pending(), {**marker, "attempts": value})
                with self.assertLogs(updater.LOG, "WARNING"):
                    self.assertFalse(startup_guard(self.app))
                self.assertEqual(read_json(self.pending())["attempts"], 1)
        self.assertIn("0.9.1", self.read("energie/about.py"))

    def test_marker_without_a_start_counter_starts_at_one(self):
        self.installed()
        marker = read_json(self.pending())
        del marker["attempts"]
        write_json(self.pending(), marker)
        self.assertFalse(startup_guard(self.app))
        self.assertEqual(read_json(self.pending())["attempts"], 1)

    def test_unreadable_marker_is_logged_and_left_alone(self):
        self.installed()
        for content in ("", "{", "[1]", "{}"):
            with self.subTest(content=content):
                with open(self.pending(), "w", encoding="utf-8") as fh:
                    fh.write(content)
                with self.assertLogs(updater.LOG, "ERROR"):
                    self.assertFalse(startup_guard(self.app))
                self.assertEqual(self.read(f"{STATE_DIR}/{MARKER_FILE}"), content)
        self.assertIn("0.9.1", self.read("energie/about.py"))

    def test_negative_start_counter_does_not_postpone_the_rollback(self):
        self.installed()
        self.set_counter(-50)
        self.assertEqual(
            [startup_guard(self.app) for _ in range(3)], [False, False, True]
        )
        self.assertIn("0.9.0", self.read("energie/about.py"))

    def test_start_counter_that_cannot_be_saved_does_not_stop_the_start(self):
        self.installed()
        os.mkdir(f"{self.pending()}.tmp")  # die Hilfsdatei lässt sich nicht anlegen
        with self.assertLogs(updater.LOG, "ERROR") as logs:
            starts = [startup_guard(self.app) for _ in range(3)]
        self.assertEqual(len(logs.records), 3)  # jeder ungezählte Start steht im Log
        self.assertEqual(starts, [False, False, False])  # ungezählt, kein Rückfall
        self.assertEqual(read_json(self.pending())["attempts"], 0)
        self.assertIn("0.9.1", self.read("energie/about.py"))
        self.assertEqual(self.read("data/energie.db"), "DB")

    def test_reached_limit_rolls_back_even_if_the_counter_cannot_be_saved(self):
        self.installed()
        self.set_counter(2)
        os.mkdir(f"{self.pending()}.tmp")
        self.assertTrue(startup_guard(self.app))
        self.assertIn("0.9.0", self.read("energie/about.py"))
        failed = read_json(os.path.join(self.app, STATE_DIR, FAILED_FILE))
        self.assertEqual(failed["tag"], NEW_TAG)
        self.assertFalse(os.path.exists(self.pending()))

    def locked_marker(self, writable=True):
        """Die Update-Marke lässt sich nicht löschen, mit `writable=False` auch nicht beschreiben."""
        real_remove, real_replace, real_open = os.remove, os.replace, open

        def remove(path, *args, **kwargs):
            if os.path.basename(path) == MARKER_FILE:
                raise PermissionError(13, "Permission denied", path)
            return real_remove(path, *args, **kwargs)

        def opener(path, mode="r", *args, **kwargs):
            if os.path.basename(str(path)) == MARKER_FILE and "w" in mode:
                raise PermissionError(13, "Permission denied", path)
            return real_open(path, mode, *args, **kwargs)

        def replace(src, dst, *args, **kwargs):
            if os.path.basename(dst) == MARKER_FILE:
                raise PermissionError(13, "Permission denied", dst)
            return real_replace(src, dst, *args, **kwargs)

        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch("os.remove", remove))
        if not writable:
            stack.enter_context(mock.patch("builtins.open", opener))
            stack.enter_context(mock.patch("os.replace", replace))
        return stack

    def failed_path(self):
        return os.path.join(self.app, STATE_DIR, FAILED_FILE)

    def test_marker_that_cannot_be_removed_keeps_the_decision_and_does_not_loop(self):
        self.installed()
        with self.locked_marker(), self.assertLogs(updater.LOG, "WARNING"):
            starts = [startup_guard(self.app) for _ in range(5)]
        self.assertEqual(
            starts, [False, False, True, False, False]
        )  # ein Neustart, dann Ruhe
        marker = read_json(self.pending())
        self.assertEqual(marker[updater.MARKER_PHASE], updater.PHASE_ROLLED_BACK)
        # die Felder bleiben: Eine ältere Fassung liest die Marke weiter und kennt die Namen
        self.assertEqual((marker["to"], marker["attempts"]), (NEW_TAG, 0))
        self.assertIn("keep", marker)
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertEqual(read_json(self.failed_path())["tag"], NEW_TAG)
        self.assertFalse(startup_guard(self.app))  # Hindernis weg: nur noch aufräumen
        self.assertFalse(os.path.lexists(self.pending()))

    def test_rollback_that_cannot_be_recorded_does_not_restart_until_it_can(self):
        self.installed()
        for _ in range(2):  # die Starts werden noch gezählt
            startup_guard(self.app)
        with (
            self.locked_marker(writable=False),
            self.assertLogs(updater.LOG, "ERROR") as logs,
        ):
            starts = [startup_guard(self.app) for _ in range(3)]
        self.assertEqual(starts, [False] * 3)  # sonst startete jeder Start neu
        self.assertTrue(any("bleibt liegen" in r.getMessage() for r in logs.records))
        self.assertIn("0.9.0", self.read("energie/about.py"))  # der Rückfall gelang
        self.assertTrue(startup_guard(self.app))  # wiederholbar, jetzt mit Neustart
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertFalse(os.path.lexists(self.pending()))

    def test_rollback_restarts_when_only_the_decision_cannot_be_written(self):
        self.installed()
        for _ in range(2):
            startup_guard(self.app)
        with (
            mock.patch.object(
                updater, "_write_decision", side_effect=OSError(28, "Platte voll")
            ),
            self.assertLogs(updater.LOG, "ERROR"),
        ):
            self.assertTrue(startup_guard(self.app))  # die Marke ließ sich löschen
        self.assertFalse(os.path.lexists(self.pending()))
        self.assertEqual(read_json(self.failed_path())["tag"], NEW_TAG)

    def test_repeated_rollback_keeps_the_note_about_leftovers(self):
        self.installed()
        marker = updater.read_marker(self.app)
        with (
            mock.patch.object(updater, "restore", side_effect=[["extra"], []]),
            self.assertLogs(updater.LOG, "ERROR"),
        ):
            with self.locked_marker(writable=False):
                self.assertFalse(updater.rollback(self.app, "erster Lauf", marker))
            self.assertTrue(updater.rollback(self.app, "zweiter Lauf", marker))
        reason = read_json(self.failed_path())["reason"]
        self.assertIn("erster Lauf", reason)
        self.assertIn("extra", reason)

    def test_reason_from_the_failure_marker_cannot_forge_log_lines(self):
        self.installed()
        marker = updater.read_marker(self.app)
        write_json(self.failed_path(), {"tag": NEW_TAG, "reason": "a\r\nFAKE entry"})
        with self.assertLogs(updater.LOG, "ERROR") as logs:
            updater.rollback(self.app, "Test", marker)
        line = logs.records[-1].getMessage()
        self.assertIn("FAKE entry", line)
        self.assertNotIn("\n", line)
        self.assertNotIn("\r", line)

    def test_confirmed_cleanup_keeps_what_an_open_way_back_needs(self):
        self.installed()
        swap = os.path.join(self.app, STATE_DIR, updater.SWAP_FILE)
        write_json(swap, {updater.SWAP_STATE: updater.SWAP_RESTORING})
        write_json(self.failed_path(), {"tag": NEW_TAG, "incomplete": True})
        updater._clean_up(self.app, {"phase": updater.PHASE_CONFIRMED})
        self.assertTrue(os.path.isfile(swap))
        self.assertEqual(read_json(self.failed_path())["tag"], NEW_TAG)
        self.assertFalse(os.path.lexists(self.pending()))

    def test_failure_marker_with_a_repo_does_not_cover_a_marker_without_one(self):
        failed = {"tag": NEW_TAG, "repo": "a/b"}
        self.assertFalse(updater._blocks(failed, NEW_TAG, None))
        self.assertTrue(updater._blocks(failed, NEW_TAG, "A/B"))
        self.assertFalse(updater._blocks(failed, NEW_TAG, "a/c"))
        self.assertTrue(updater._blocks({"tag": NEW_TAG}, NEW_TAG, None))

    def test_a_decision_that_cannot_be_written_leaves_the_marker_untouched(self):
        self.installed()
        before = read_json(self.pending())
        # der echte Schreiber läuft, erst das Ersetzen scheitert
        denied = PermissionError(13, "denied")
        with (
            mock.patch("os.replace", side_effect=denied) as replace,
            self.assertRaises(PermissionError),
        ):
            updater._write_decision(self.app, {"phase": updater.PHASE_CONFIRMED})
        replace.assert_called_once()
        self.assertEqual(read_json(self.pending()), before)

    def test_rolled_back_marker_goes_only_once_the_release_is_blocked(self):
        self.installed()
        marker = {**read_json(self.pending()), "phase": "rolled_back", "reason": "x"}
        write_json(self.pending(), marker)
        with (
            mock.patch.object(updater, "mark_failed", side_effect=OSError("voll")),
            self.assertLogs(updater.LOG, "WARNING"),
        ):
            self.assertFalse(startup_guard(self.app))
        self.assertTrue(
            os.path.lexists(self.pending())
        )  # sie sperrt das Release selbst
        self.assertFalse(startup_guard(self.app))
        self.assertFalse(os.path.lexists(self.pending()))
        failed = read_json(self.failed_path())
        self.assertEqual((failed["tag"], failed["reason"]), (NEW_TAG, "x"))

    def test_cleanup_of_a_rollback_replaces_a_stale_failure_marker(self):
        self.installed()
        repo = "kayl-codes/a"
        marker = {**read_json(self.pending()), "repo": repo, "phase": "rolled_back"}
        for stale in (
            {"tag": NEW_TAG, "repo": repo, "incomplete": True},
            {"tag": NEW_TAG, "repo": "kayl-codes/b"},
            {"tag": "v0.0.1", "repo": repo},
        ):
            with self.subTest(stale=stale):
                write_json(self.pending(), marker)
                write_json(self.failed_path(), stale)
                startup_guard(self.app)
                failed = read_json(self.failed_path())
                self.assertEqual((failed["tag"], failed["repo"]), (NEW_TAG, repo))
                self.assertNotIn("incomplete", failed)

    def test_rollback_log_line_has_no_line_breaks_from_the_marker(self):
        self.installed()
        write_json(
            self.pending(), {**read_json(self.pending()), "to": "v1\nFAKE entry"}
        )
        with self.assertLogs(updater.LOG, "ERROR") as logs:
            for _ in range(3):
                startup_guard(self.app)
        lines = [
            r.getMessage() for r in logs.records if "zurückgenommen" in r.getMessage()
        ]
        self.assertEqual(len(lines), 1)
        self.assertNotIn("\n", lines[0])
        self.assertIn("v1 FAKE entry", lines[0])

    def test_only_the_known_phases_count_as_decided(self):
        self.installed()
        state = os.path.join(self.app, STATE_DIR)
        for value in ("Confirmed", "pending", True, ["confirmed"], None):
            with self.subTest(value=value):
                write_json(
                    self.pending(), {**read_json(self.pending()), "phase": value}
                )
                self.assertIsNotNone(updater.read_marker(self.app))
                self.assertEqual(updater._marker_phase(state), updater.PHASE_PENDING)

    def test_marker_fields_of_the_wrong_type_do_not_reach_the_failed_marker(self):
        self.installed()
        write_json(
            self.pending(), {**read_json(self.pending()), "repo": ["x"], "to": 5}
        )
        for _ in range(3):
            startup_guard(self.app)
        failed = read_json(os.path.join(self.app, STATE_DIR, FAILED_FILE))
        self.assertEqual(failed["tag"], "?")
        self.assertNotIn("repo", failed)
        self.assertEqual(updater.skipped_tag(failed, "kayl-codes/a"), "?")

    def test_skipped_tag_tolerates_wrong_types_in_the_failure_marker(self):
        cases = (
            ({"tag": ["x"], "repo": 5}, None),
            ({"tag": "v1", "repo": 5}, "v1"),
            ({"tag": "v1", "repo": None}, "v1"),
            ({"tag": "v1", "repo": "KAYL-codes/A"}, "v1"),
            ({"tag": "v1", "repo": "kayl-codes/b"}, None),
        )
        for failed, expected in cases:
            with self.subTest(failed=failed):
                self.assertEqual(updater.skipped_tag(failed, "kayl-codes/a"), expected)

    def test_unreadable_failed_marker_is_logged_once(self):
        self.installed()
        path = os.path.join(self.app, STATE_DIR, FAILED_FILE)
        self.addCleanup(updater._UNREADABLE_REPORTED.clear)
        self.assertIsNone(updater.read_failed(self.app))  # keine Marke: kein Eintrag

        def damage():
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{")

        damage()
        with self.assertLogs(updater.LOG, "ERROR"):
            self.assertIsNone(updater.read_failed(self.app))
        with self.assertNoLogs(updater.LOG, "ERROR"):
            self.assertIsNone(updater.read_failed(self.app))
        write_json(path, {"tag": NEW_TAG})  # wieder lesbar, danach erneut beschädigt
        self.assertEqual(updater.read_failed(self.app), {"tag": NEW_TAG})
        damage()
        with self.assertLogs(updater.LOG, "ERROR"):
            self.assertIsNone(updater.read_failed(self.app))
        os.remove(path)
        self.assertIsNone(updater.read_failed(self.app))
        damage()  # nach dem Löschen und neuem Schaden steht es wieder im Log
        with self.assertLogs(updater.LOG, "ERROR"):
            self.assertIsNone(updater.read_failed(self.app))
        write_json(path, {})  # leer, aber lesbar: kein Fehlalarm
        with self.assertNoLogs(updater.LOG, "ERROR"):
            self.assertEqual(updater.read_failed(self.app), {})

    def test_rollback_works_with_the_marker_it_is_given(self):
        self.installed()
        marker = updater.read_marker(self.app)
        with open(self.pending(), "w", encoding="utf-8") as fh:
            fh.write(
                "{"
            )  # nach dem Lesen beschädigt: der Rückfall darf es nicht merken
        real = updater.read_json

        def no_second_read(path):
            self.assertNotEqual(
                os.path.basename(path), MARKER_FILE, "Marke zweimal gelesen"
            )
            return real(path)

        with mock.patch.object(updater, "read_json", no_second_read):
            self.assertTrue(updater.rollback(self.app, "Test", marker))
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertFalse(os.path.lexists(self.pending()))
        failed = read_json(os.path.join(self.app, STATE_DIR, FAILED_FILE))
        self.assertEqual(failed["tag"], NEW_TAG)

    def test_read_marker_tells_missing_from_unreadable(self):
        self.assertIsNone(updater.read_marker(self.app))
        self.installed()
        self.assertEqual(updater.read_marker(self.app)["to"], NEW_TAG)
        for content in ("", "{", "[1]", "{}"):
            with self.subTest(content=content):
                with open(self.pending(), "w", encoding="utf-8") as fh:
                    fh.write(content)
                with self.assertRaisesRegex(UpdateError, "unlesbar"):
                    updater.read_marker(self.app)
        for phase in updater.DECIDED:
            write_json(self.pending(), {updater.MARKER_PHASE: phase})
            self.assertIsNone(updater.read_marker(self.app), "entschieden ist beendet")


class FakeStore:
    def __init__(self):
        self.data = {}

    def json_setting(self, key, default):
        return self.data.get(key, default)

    def set_json_setting(self, key, value):
        self.data[key] = value


class WatchedLock:
    """Sperre, die meldet, sobald ein Aufrufer auf sie warten muss."""

    def __init__(self):
        self._lock = threading.Lock()
        self.contended = threading.Event()

    def __enter__(self):
        if not self._lock.acquire(blocking=False):
            self.contended.set()
            if not self._lock.acquire(timeout=10):  # statt ewig zu hängen
                raise AssertionError("Sperre wird nicht freigegeben")

    def __exit__(self, *_exc):
        self._lock.release()


class WatcherTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.store = FakeStore()
        self.restarts = []
        self.healthy = True
        self.watcher = UpdateWatcher(
            self.store, self.app, lambda: self.restarts.append(1), lambda: self.healthy
        )
        # Nimmt ein Code-Pfad die Sperre doppelt, schlägt der Test nach 10 s fehl, statt zu hängen
        self.watcher._save_lock = WatchedLock()
        self.watcher.save(
            {"enabled": True, "repo": "kayl-codes/Energy-Monitor", "token": "T0K"}
        )
        self.fetches = []
        self.releases = [release(NEW_TAG)]

        def fetch(repo, token, etag=None):
            self.fetches.append((repo, token, etag))
            return self.releases, "etag-1"

        def fake_download(_repo, tag, _token, target):
            make_archive(target, program(tag.lstrip("v")))

        for name, fn in (("fetch_releases", fetch), ("download", fake_download)):
            patcher = mock.patch(f"energie.updater.{name}", fn)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_new_release_is_installed_and_restart_requested(self):
        self.watcher.tick()
        self.assertEqual(len(self.restarts), 1)
        self.assertIn("0.9.1", self.read("energie/about.py"))
        self.assertTrue(self.watcher.status()["pending"])

    def test_installed_version_is_confirmed_when_server_answers(self):
        self.watcher.tick()
        self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertFalse(self.watcher.status()["pending"])

    def test_unhealthy_new_version_is_rolled_back_after_three_ticks(self):
        self.watcher.tick()
        self.healthy = False
        self.assertEqual(self.watcher.tick(), "waiting")
        self.assertEqual(self.watcher.tick(), "waiting")
        self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertEqual(len(self.restarts), 2)
        self.assertIn(NEW_TAG, self.watcher.warning())

    def test_failed_release_is_not_tried_again(self):
        self.releases = [release("v0.9.1")]
        with mock.patch("energie.updater.install", side_effect=InstallError("kaputt")):
            self.watcher.tick()
        self.assertEqual(self.watcher.status()["error"], "kaputt")
        self.assertEqual(self.restarts, [])
        self.assertIn("kaputt", self.watcher.warning())
        self.watcher._last_run = float("-inf")  # Abstand abgelaufen
        with mock.patch("energie.updater.install") as again:
            self.watcher.tick()
        again.assert_not_called()
        self.assertEqual(len(self.fetches), 2)  # die Liste wurde wieder abgefragt

    def test_newer_release_after_failure_is_tried(self):
        updater.mark_failed(self.app, "v0.9.1", "kaputt")
        self.releases = [release("v0.9.1"), release("v0.9.2")]
        self.watcher.tick()
        self.assertIn("0.9.2", self.read("energie/about.py"))

    def test_check_happens_only_after_the_chosen_interval(self):
        self.releases = [release("v0.9.0")]
        self.watcher.tick()
        self.age(3590)  # kurz vor Ablauf der Stunde (Standard)
        self.watcher.tick()
        self.assertEqual(len(self.fetches), 1)
        self.age(10)
        self.watcher.tick()
        self.assertEqual(len(self.fetches), 2)

    def test_interval_is_validated_and_defaults_to_hourly(self):
        self.assertEqual(self.watcher.status()["interval_s"], 3600)
        self.watcher.save({"interval_s": 300})
        self.assertEqual(self.watcher.status()["interval_s"], 300)
        for bad in (7, "60", None, 0):
            with self.assertRaises(ValueError):
                self.watcher.save({"interval_s": bad})
        self.assertEqual(self.watcher.status()["interval_s"], 300)

    def age(self, seconds):
        self.watcher._last_run -= seconds

    def test_tick_uses_the_chosen_interval(self):
        self.releases = [release("v0.9.0")]
        self.watcher.save({"interval_s": 300})
        self.watcher.tick()
        self.age(290)
        self.watcher.tick()
        self.assertEqual(len(self.fetches), 1)
        self.age(10)
        self.watcher.tick()
        self.assertEqual(len(self.fetches), 2)

    def test_saving_without_interval_keeps_it(self):
        self.watcher.save({"interval_s": 300})
        self.watcher.save({"rc": True})
        self.assertEqual(self.watcher.status()["interval_s"], 300)

    def test_invalid_stored_interval_falls_back_to_default(self):
        self.releases = [release("v0.9.0")]
        self.store.data[updater.SETTING_KEY]["interval_s"] = "300"
        self.assertEqual(self.watcher.status()["interval_s"], updater.DEFAULT_CHECK_S)
        self.watcher.tick()
        self.age(300)  # der ungültige Wert zählt nicht
        self.watcher.tick()
        self.assertEqual(len(self.fetches), 1)
        self.age(updater.DEFAULT_CHECK_S - 300)
        self.watcher.tick()
        self.assertEqual(len(self.fetches), 2)

    def test_saved_settings_are_checked_at_the_next_tick(self):
        self.releases = [release(NEW_TAG, prerelease=True)]  # nur mit "rc" gewünscht
        self.watcher.tick()
        self.assertEqual(self.restarts, [])
        self.watcher.save({"rc": True})
        self.watcher.tick()
        self.assertEqual(len(self.fetches), 2)
        self.assertEqual(len(self.restarts), 1)  # mit den gespeicherten Einstellungen

    def test_settings_saved_during_a_check_are_not_swallowed(self):
        self.releases = [release(NEW_TAG, prerelease=True)]  # nur mit "rc" gewünscht

        def fetch_and_save(_repo, _token, _etag=None):
            self.watcher.save({"rc": True})
            return self.releases, "etag-1"

        with mock.patch("energie.updater.fetch_releases", fetch_and_save):
            self.watcher.tick()
        self.assertTrue(self.watcher.status()["rc"])  # während der Prüfung gespeichert
        self.assertEqual(self.restarts, [])  # die Prüfung lief mit den alten Werten
        self.watcher.tick()
        self.assertEqual(len(self.fetches), 1)
        self.assertEqual(len(self.restarts), 1)  # die Folgeprüfung nutzt die neuen

    def test_manual_run_restarts_the_interval(self):
        self.releases = [release("v0.9.0")]
        self.watcher.run(force=True)
        self.assertEqual(len(self.fetches), 1)  # die manuelle Prüfung hat abgefragt
        self.watcher.tick()
        self.assertEqual(len(self.fetches), 1)

    def test_failed_checks_retry_early_until_the_warning_stands(self):
        self.watcher.save({"interval_s": 86400})
        with mock.patch(
            "energie.updater.fetch_releases", side_effect=UpdateError("kein Netz")
        ) as fetch:
            with self.assertRaises(UpdateError):
                self.watcher.tick()
            self.age(290)  # kurz vor Ablauf der 5 Minuten
            self.assertIsNone(self.watcher.tick())
            for _ in range(updater.ERROR_WARN_AFTER - 1):
                self.age(updater.RETRY_S)
                with self.assertRaises(UpdateError):
                    self.watcher.tick()
            self.age(updater.RETRY_S)
            self.assertIsNone(self.watcher.tick())
        self.assertEqual(fetch.call_count, updater.ERROR_WARN_AFTER)
        self.assertIn("kein Netz", self.watcher.warning())

    def test_unexpected_error_reaches_the_status(self):
        failing = mock.patch(
            "energie.updater.fetch_releases", side_effect=OSError("voll")
        )
        with failing, self.assertLogs("energie", "ERROR"):
            for _ in range(updater.ERROR_WARN_AFTER):
                with self.assertRaises(UpdateError):
                    self.watcher.run()
        self.assertIn("OSError", self.watcher.status()["error"])
        self.assertIn("OSError", self.watcher.warning())

    def test_successful_check_waits_the_whole_interval(self):
        self.releases = [release("v0.9.0")]
        self.watcher.save({"interval_s": 86400})
        self.watcher.tick()
        self.age(updater.RETRY_S)
        self.assertIsNone(self.watcher.tick())
        self.assertEqual(len(self.fetches), 1)

    def test_short_interval_is_not_slowed_down_by_the_retry_delay(self):
        self.watcher.save({"interval_s": 60})
        with mock.patch(
            "energie.updater.fetch_releases", side_effect=UpdateError("kein Netz")
        ):
            with self.assertRaises(UpdateError):
                self.watcher.tick()
            self.age(60)
            with self.assertRaises(UpdateError):
                self.watcher.tick()

    def test_a_tick_slightly_early_still_counts(self):
        self.releases = [release("v0.9.0")]
        self.watcher.save({"interval_s": 60})
        with mock.patch("energie.updater.time.monotonic") as clock:  # feste Uhr
            clock.return_value = 1000.0
            self.watcher.tick()
            clock.return_value = 1058.5
            self.watcher.tick()
            self.assertEqual(len(self.fetches), 1)
            clock.return_value = 1059.5
            self.watcher.tick()
        self.assertEqual(len(self.fetches), 2)

    def test_saving_clears_the_old_warning(self):
        with mock.patch(
            "energie.updater.fetch_releases", side_effect=UpdateError("kein Netz")
        ):
            for _ in range(updater.ERROR_WARN_AFTER):
                with self.assertRaises(UpdateError):
                    self.watcher.run()
        self.watcher.save({"rc": True})
        self.assertIsNone(self.watcher.warning())
        self.assertIsNone(self.watcher.status()["error"])

    def test_unchanged_list_after_saving_during_a_check_is_fetched_again(self):
        self.releases = [release("v0.9.0")]
        self.watcher.run()

        def unchanged(_repo, _token, etag=None):
            self.watcher.save({"rc": True})
            return None, etag

        with mock.patch("energie.updater.fetch_releases", unchanged):
            self.watcher.run()
        self.watcher.tick()
        self.assertEqual(len(self.fetches), 2)  # die neuen Einstellungen wurden geprüft
        self.assertIsNone(self.fetches[-1][2])

    def test_settings_saved_during_a_check_stop_the_installation(self):
        def fetch_and_save(_repo, _token, _etag=None):
            self.watcher.save({"rc": True})
            return self.releases, "etag-1"

        with (
            mock.patch("energie.updater.fetch_releases", fetch_and_save),
            mock.patch("energie.updater.download") as download,
        ):
            status = self.watcher.run()
        download.assert_not_called()  # schon der Download unterbleibt
        self.assertEqual(self.restarts, [])
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertIsNone(status["checked"])  # gehört zu den alten Werten
        self.watcher.tick()  # der nächste Durchlauf prüft mit den neuen Werten
        self.assertEqual(len(self.restarts), 1)

    def test_settings_saved_during_the_download_stop_the_installation(self):
        def download_and_save(_repo, tag, _token, target):
            self.watcher.save({"enabled": False})
            make_archive(target, program(tag.lstrip("v")))

        patched = mock.patch("energie.updater.download", download_and_save)
        installing = mock.patch("energie.updater.install")
        with patched, installing as install_call, self.assertLogs("energie") as logs:
            status = self.watcher.run()
        install_call.assert_not_called()  # das Archiv wird gar nicht erst geprüft
        self.assertIn("nicht installiert", "\n".join(logs.output))
        self.assertEqual(
            (status["checked"], status["error"], status["pending"], status["failed"]),
            (None, None, False, None),
        )
        self.assertEqual(self.restarts, [])
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertFalse(
            os.path.exists(os.path.join(self.app, STATE_DIR, "release.tar.gz"))
        )

    def test_settings_saved_during_the_validation_stop_the_installation(self):
        real_validate = updater.validate

        def validate_and_save(tree, tag):
            real_validate(tree, tag)
            self.watcher.save({"enabled": False})

        patched = mock.patch("energie.updater.validate", validate_and_save)
        with patched, self.assertLogs("energie", "INFO") as logs:
            status = self.watcher.run()
        self.assertIn("nicht installiert", "\n".join(logs.output))
        self.assertEqual(
            (status["checked"], status["error"], status["pending"], status["failed"]),
            (None, None, False, None),
        )
        self.assertEqual(self.restarts, [])
        self.assertIn("0.9.0", self.read("energie/about.py"))
        # weder Archiv noch Zwischenordner noch Sicherung bleiben liegen
        self.assertEqual(os.listdir(os.path.join(self.app, STATE_DIR)), [])

    def test_a_data_path_in_the_updater_folder_stops_before_the_download(self):
        self.watcher.keep = lambda: (STATE_DIR,)
        refused = self.assertRaises(UpdateError)
        with mock.patch("energie.updater.download") as download, refused:
            self.watcher.run()
        download.assert_not_called()
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.assertEqual(self.restarts, [])
        self.assertFalse(os.path.exists(self.failed_file()))  # das Release bleibt frei

    def failed_file(self):
        return os.path.join(self.app, STATE_DIR, FAILED_FILE)

    def test_the_watcher_hands_its_data_names_to_the_installation(self):
        self.put(self.app, {"strom": "EIGENE DB"})
        self.watcher.keep = lambda: ("strom",)
        self.watcher.tick()
        self.assertEqual(len(self.restarts), 1)
        self.assertIn("0.9.1", self.read("energie/about.py"))
        self.assertEqual(self.read("strom"), "EIGENE DB")
        marker = read_json(os.path.join(self.app, STATE_DIR, MARKER_FILE))
        self.assertEqual(marker["keep"], ["strom"])

    def test_a_data_path_in_the_release_is_not_blocked_for_good(self):
        self.put(self.app, {"energie/meine.dat": "D"})
        self.watcher.keep = lambda: ("energie",)  # das Release bringt `energie/` mit
        with self.assertRaises(UpdateError):
            self.watcher.run()
        self.assertEqual(self.restarts, [])
        self.assertFalse(os.path.exists(self.failed_file()))
        self.assertIn("0.9.0", self.read("energie/about.py"))
        self.watcher.keep = lambda: ()  # Einstellung korrigiert
        self.watcher.run()
        self.assertEqual(len(self.restarts), 1)
        self.assertIn("0.9.1", self.read("energie/about.py"))

    def test_settings_saved_during_the_installation_keep_the_restart(self):
        real_install = updater.install

        def install_and_save(*args):
            installed = real_install(*args)
            self.watcher.save({"rc": True})
            return installed

        with mock.patch("energie.updater.install", install_and_save):
            status = self.watcher.run()
        self.assertEqual(len(self.restarts), 1)
        self.assertEqual((status["pending"], status["latest"]), (True, None))

    def test_save_waits_for_the_file_swap_of_the_installation(self):
        lock = self.watcher._save_lock
        real_swap = updater.swap
        saver = threading.Thread(
            target=lambda: self.watcher.save({"rc": True}), daemon=True
        )
        seen = {}

        def swap_with_a_save_waiting(*args):
            saver.start()
            seen["waits"] = lock.contended.wait(5)
            seen["settings_during_swap"] = self.store.json_setting(
                updater.SETTING_KEY, {}
            )
            real_swap(*args)

        with mock.patch("energie.updater.swap", swap_with_a_save_waiting):
            self.watcher.run()
        saver.join(5)
        self.assertFalse(saver.is_alive())
        self.assertTrue(seen["waits"], "Speichern wartet nicht auf den Dateitausch")
        self.assertFalse(seen["settings_during_swap"].get("rc"))
        self.assertTrue(self.store.json_setting(updater.SETTING_KEY, {})["rc"])
        self.assertEqual(len(self.restarts), 1)
        self.assertIn("0.9.1", self.read("energie/about.py"))

    def test_save_lock_is_held_during_a_failed_swap_and_released_after_it(self):
        lock = self.watcher._save_lock
        saver = threading.Thread(
            target=lambda: self.watcher.save({"rc": True}), daemon=True
        )
        seen = {"waits": False, "saved_during_swap": {}}

        def failing_swap_with_a_save_waiting(*_args):
            saver.start()
            seen["waits"] = lock.contended.wait(5)
            seen["saved_during_swap"] = self.store.json_setting(updater.SETTING_KEY, {})
            raise InstallError("kaputt")

        with (
            mock.patch("energie.updater.swap", failing_swap_with_a_save_waiting),
            self.assertLogs("energie", "ERROR"),
        ):
            status = self.watcher.run()
        saver.join(5)
        self.assertFalse(saver.is_alive(), "Sperre nach dem Fehler nicht freigegeben")
        self.assertEqual(status["error"], "kaputt")
        self.assertTrue(seen["waits"], "Speichern wartet nicht auf den Dateitausch")
        self.assertFalse(seen["saved_during_swap"].get("rc"))
        self.assertTrue(self.store.json_setting(updater.SETTING_KEY, {}).get("rc"))

    def read_during_a_save(self, data, read):
        """Ergebnis von `read()`, aufgerufen nach dem Schreiben, aber vor dem Zählen."""
        lock = self.watcher._save_lock
        real_set = self.store.set_json_setting
        answers = []
        reader = threading.Thread(target=lambda: answers.append(read()))

        def set_and_read(key, value):
            real_set(key, value)  # gespeichert, die Revision ist noch die alte
            reader.start()
            self.assertTrue(lock.contended.wait(5), "Lesen wartet nicht aufs Speichern")

        with mock.patch.object(self.store, "set_json_setting", set_and_read):
            self.watcher.save(data)
        reader.join(5)
        return answers[0]

    def test_install_check_waits_for_a_save_in_progress(self):
        revision, _cfg = self.watcher._snapshot()
        outdated = self.read_during_a_save(
            {"enabled": False}, lambda: self.watcher._outdated(revision, NEW_TAG)
        )
        self.assertTrue(outdated)

    def test_snapshot_waits_for_a_save_in_progress(self):
        before, _cfg = self.watcher._snapshot()
        revision, cfg = self.read_during_a_save({"rc": True}, self.watcher._snapshot)
        self.assertEqual((revision, cfg["rc"]), (before + 1, True))

    def test_automatic_check_uses_the_settings_that_allowed_it(self):
        def disable_while_deciding(_cfg):
            self.watcher.save({"enabled": False})  # nach der Freigabe durch tick
            return 0

        with mock.patch.object(self.watcher, "_wait_s", disable_while_deciding):
            self.watcher.tick()
        self.assertEqual(len(self.fetches), 1)  # geprüft wurde, nur nicht installiert
        self.assertEqual(self.restarts, [])
        self.assertIn("0.9.0", self.read("energie/about.py"))

    def test_save_during_the_end_of_a_check_is_not_overwritten(self):
        self.releases = [release("v0.9.0")]

        def save_then_stamp():
            self.watcher.save({"rc": True})  # zwischen Prüfung und Zuweisung
            return 5000.0

        stamp = mock.patch(
            "energie.updater.time.monotonic", side_effect=save_then_stamp
        )
        with stamp as clock:
            self.watcher.run()
        clock.assert_called()  # die Zuweisung lief, und damit das Speichern darin
        self.assertTrue(self.watcher.status()["rc"])
        self.assertEqual(self.watcher._last_run, float("-inf"))

    def test_saving_forgets_the_outdated_check_result(self):
        with mock.patch.object(self.watcher, "_install"):
            status = self.watcher.run()
        self.assertEqual(status["latest"], NEW_TAG)
        self.assertIsNotNone(status["checked"])
        status = self.watcher.save({"enabled": False})
        self.assertIsNone(status["latest"])
        self.assertIsNone(status["checked"])

    def test_unchanged_save_keeps_the_last_check(self):
        self.releases = [release("v0.9.0")]
        self.watcher.tick()
        revision, etag = self.watcher._settings_rev, self.watcher._etag
        last_run, checked = self.watcher._last_run, self.watcher.state["checked"]
        self.assertIsNotNone(etag)
        self.assertIsNotNone(checked)
        self.watcher.save({})  # nichts geändert
        self.assertEqual(self.watcher._settings_rev, revision)
        self.assertEqual(self.watcher._etag, etag)
        self.assertEqual(self.watcher._last_run, last_run)
        self.assertEqual(self.watcher.state["checked"], checked)

    def test_unchanged_save_during_the_download_keeps_the_installation(self):
        def download_and_save(_repo, tag, _token, target):
            self.watcher.save({})  # nichts geändert
            make_archive(target, program(tag.lstrip("v")))

        with mock.patch("energie.updater.download", download_and_save):
            self.watcher.run()
        self.assertEqual(len(self.restarts), 1)
        self.assertIn("0.9.1", self.read("energie/about.py"))

    def test_rejected_save_changes_nothing(self):
        before = dict(self.store.data[updater.SETTING_KEY])
        self.watcher._last_run = 123.0
        with self.assertRaises(ValueError):
            self.watcher.save({"interval_s": 7})
        self.assertEqual(self.store.data[updater.SETTING_KEY], before)
        self.assertEqual(self.watcher._last_run, 123.0)
        self.watcher.save({"rc": True})  # die Sperre ist wieder frei
        self.assertTrue(self.watcher.status()["rc"])

    def test_overlapping_saves_do_not_overwrite_each_other(self):
        lock = self.watcher._save_lock
        real_set = self.store.set_json_setting
        other = threading.Thread(target=self.watcher.save, args=({"rc": True},))

        def set_and_overlap(key, value):
            self.store.set_json_setting = real_set  # der zweite Aufruf läuft direkt
            other.start()
            self.assertTrue(lock.contended.wait(5), "zweites Speichern wartet nicht")
            real_set(key, value)

        with mock.patch.object(self.store, "set_json_setting", set_and_overlap):
            self.watcher.save({"interval_s": 300})
        other.join(5)
        status = self.watcher.status()
        self.assertEqual((status["interval_s"], status["rc"]), (300, True))

    def test_failure_of_a_check_with_old_settings_is_dropped(self):
        def fail_after_save(_repo, _token, _etag=None):
            self.watcher.save({"enabled": False})
            raise UpdateError("altes Token")

        failing = mock.patch("energie.updater.fetch_releases", fail_after_save)
        with failing, self.assertLogs("energie", "WARNING") as logs:
            status = self.watcher.run()  # der Aufrufer bekommt den alten Fehler nicht
        self.assertIn("altes Token", "\n".join(logs.output))
        self.assertEqual((status["checked"], status["error"]), (None, None))
        self.assertIsNone(self.watcher.status()["error"])

    def test_internal_error_is_raised_even_if_settings_change_meanwhile(self):
        def crash_after_save(_repo, _token, _etag=None):
            self.watcher.save({"rc": True})
            raise OSError("voll")

        failing = mock.patch("energie.updater.fetch_releases", crash_after_save)
        with (
            failing,
            self.assertLogs("energie", "ERROR"),
            self.assertRaises(InternalUpdateError),
        ):
            self.watcher.run()
        self.assertIsNone(self.watcher.status()["error"])

    def post_update_run(self):
        """`POST /api/update/run` gegen den echten Handler → (HTTP-Status, Antwort)."""
        app = mock.Mock()
        app.auth.user_for.return_value = {"name": "Chef", "role": "admin"}
        fake = SimpleNamespace(_updater=lambda: self.watcher)
        app.run_update = functools.partial(App.run_update, fake)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app, self.app))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/api/update/run",
            data=b"{}",
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def test_internal_error_of_a_manual_run_is_answered_with_500(self):
        def crash(_repo, _token, _etag=None):
            raise OSError("voll")

        with (
            mock.patch("energie.updater.fetch_releases", crash),
            self.assertLogs("energie", "ERROR"),
        ):
            status, body = self.post_update_run()
        self.assertEqual(status, 500)
        self.assertIn("Interner Fehler (OSError)", body["error"])

    def test_error_of_the_request_is_still_answered_with_400(self):
        self.watcher.save(
            {"enabled": False, "clear_token": True}
        )  # ohne Token keine Prüfung
        status, body = self.post_update_run()
        self.assertEqual(status, 400)
        self.assertIn("Zugriffstoken", body["error"])

    def test_page_offers_exactly_the_accepted_intervals(self):
        path = os.path.join(os.path.dirname(__file__), "..", "static", "settings.js")
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        block = source.split("const UPDATE_INTERVALS = [")[1].split("];\nconst")[0]
        offered = [int(sec) for sec in re.findall(r"\[(\d+),", block)]
        self.assertEqual(offered, list(updater.CHECK_CHOICES_S))
        default = int(re.search(r"const DEFAULT_INTERVAL_S = (\d+);", source)[1])
        self.assertIn(default, offered)  # sonst bliebe die Auswahl anfangs leer

    def test_page_builds_one_option_per_accepted_interval(self):
        node = shutil.which("node")
        if node is None:
            if os.environ.get("CI"):  # dort ist ein Überspringen ein verstecktes Loch
                self.fail("node fehlt in der CI")
            self.skipTest("node fehlt (die CI führt den Test aus)")
        static = Path(__file__).resolve().parent.parent / "static"
        # jedes akzeptierte Intervall muss showUpdate() aus dem Status übernehmen
        saved = [str(sec) for sec in updater.CHECK_CHOICES_S]
        result = subprocess.run(
            [
                node,
                str(Path(__file__).resolve().parent / "js" / "settings_page.mjs"),
                (static / "settings.js").as_uri(),
                *saved,
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        page = json.loads(result.stdout)
        options = page["options"]
        self.assertEqual(
            [(tag, value) for tag, value, _label in options],
            [("option", str(sec)) for sec in updater.CHECK_CHOICES_S],
        )
        with open(static / "settings.js", encoding="utf-8") as fh:
            source = fh.read()
        block = source.split("const UPDATE_INTERVALS = [")[1].split("];")[0]
        listed = re.findall(r'\[(\d+), "([^"]+)"\]', block)
        self.assertEqual(
            [(value, label) for _tag, value, label in options], listed
        )  # Wert und Beschriftung der Liste kommen unverändert in der Auswahl an
        default = re.search(r"const DEFAULT_INTERVAL_S = (\d+);", source)[1]
        # erst vorbelegt, dann aus dem Status übernommen
        self.assertEqual((page["initial"], page["shown"]), (default, saved))

    def test_install_error_is_reported_even_if_settings_change_meanwhile(self):
        def broken(*_args):
            self.watcher.save({"repo": "kayl-codes/anderes"})
            raise InstallError("kaputt")

        patched = mock.patch("energie.updater.install", broken)
        with patched, self.assertLogs("energie", "ERROR") as logs:
            status = self.watcher.run()
        self.assertEqual(status["error"], "kaputt")
        self.assertIn("kaputt", logs.output[0])
        self.assertEqual(status["failed"]["repo"], "kayl-codes/Energy-Monitor")
        self.watcher.tick()  # derselbe Tag aus dem neuen Repo wird nicht übersprungen
        self.assertEqual(self.fetches[-1][0], "kayl-codes/anderes")
        self.assertEqual(len(self.restarts), 1)

    def test_failure_stays_remembered_if_the_repo_stays(self):
        def broken(*_args):
            self.watcher.save({"enabled": False})  # gleiches Repo
            raise InstallError("kaputt")

        with (
            mock.patch("energie.updater.install", broken),
            self.assertLogs("energie", "ERROR"),
        ):
            self.watcher.run()
        self.assertEqual(self.watcher.status()["failed"]["tag"], NEW_TAG)
        self.assertIn("kaputt", self.watcher.warning())

    def test_failure_marker_blocks_the_tag_only_for_its_repo(self):
        updater.mark_failed(self.app, NEW_TAG, "kaputt", "kayl-codes/Energy-Monitor")
        self.watcher.run()  # gleiches Repo: gesperrt
        self.assertEqual((len(self.fetches), self.restarts), (1, []))
        self.watcher.save({"repo": "kayl-codes/anderes"})  # später gewechselt
        self.watcher.run()
        self.assertEqual(len(self.fetches), 2)
        self.assertEqual(len(self.restarts), 1)

    def test_failure_marker_ignores_the_case_of_the_repo_name(self):
        updater.mark_failed(self.app, NEW_TAG, "kaputt", "kayl-codes/Energy-Monitor")
        self.watcher.save({"repo": "KAYL-CODES/energy-monitor"})  # gleiches Repo
        self.watcher.run()
        self.assertEqual((len(self.fetches), self.restarts), (1, []))

    def test_install_hands_the_repo_to_the_marker_of_the_new_version(self):
        self.watcher.run()
        marker = read_json(os.path.join(self.app, STATE_DIR, MARKER_FILE))
        self.assertEqual(marker["repo"], self.store.data[updater.SETTING_KEY]["repo"])

    def test_failure_marker_without_repo_blocks_every_repo(self):
        updater.mark_failed(self.app, NEW_TAG, "kaputt")  # etwa nach einem Rückfall
        self.watcher.save({"repo": "kayl-codes/anderes"})
        self.watcher.run()
        self.assertEqual((len(self.fetches), self.restarts), (1, []))

    def test_disabled_does_not_check(self):
        self.watcher.save({"enabled": False})
        self.watcher.tick()
        self.assertEqual(self.fetches, [])

    def test_manual_run_works_when_disabled_and_ignores_etag(self):
        self.watcher.save({"enabled": False})
        self.watcher.run(force=True)
        self.assertEqual(self.fetches[0][2], None)
        self.assertEqual(len(self.restarts), 1)

    def test_network_errors_warn_only_after_repeats_and_clear_again(self):
        with mock.patch(
            "energie.updater.fetch_releases", side_effect=UpdateError("kein Netz")
        ):
            for _ in range(updater.ERROR_WARN_AFTER):
                self.assertIsNone(self.watcher.warning())
                with self.assertRaises(UpdateError):
                    self.watcher.run()
            self.assertIn("kein Netz", self.watcher.warning())
        self.releases = []
        self.watcher.run()
        self.assertIsNone(self.watcher.warning())

    def test_etag_is_sent_and_304_reuses_last_list(self):
        self.releases = [release("v0.9.0")]
        self.watcher.run()
        self.assertEqual(self.fetches[-1][2], None)
        self.watcher.run()
        self.assertEqual(self.fetches[-1][2], "etag-1")

    def test_rc_switch_applies_to_cached_list(self):
        self.releases = [release("v1.0.0-rc1", True)]
        self.watcher.run()
        self.assertEqual(self.restarts, [])
        self.watcher.save({"rc": True})
        self.watcher.run()
        self.assertEqual(len(self.restarts), 1)

    def test_token_is_never_reported_and_kept_when_empty(self):
        self.assertTrue(self.watcher.status()["token_set"])
        self.assertNotIn("T0K", repr(self.watcher.status()))
        self.watcher.save({"repo": "kayl-codes/Energy-Monitor", "token": ""})
        self.assertEqual(self.store.data["update"]["token"], "T0K")
        self.watcher.save({"enabled": False, "clear_token": True})
        self.assertFalse(self.watcher.status()["token_set"])

    def test_enabling_needs_repo_and_token(self):
        fresh = UpdateWatcher(FakeStore(), self.app, lambda: None, lambda: True)
        with self.assertRaises(ValueError):
            fresh.save({"enabled": True, "repo": "a/b"})

    def test_manual_run_over_http_rolls_back_a_swap_that_fails_midway(self):
        """Der Dateitausch bricht mitten im Programmordner ab: Die Anfrage bekommt den Fehler,
        das alte Programm liegt wieder da, die Daten bleiben, und es folgt kein Neustart."""
        self.put(self.app, {"data/energie.db": "EIGENE DB"})
        real_move = updater._move
        calls = []

        def failing_move(src, dst):
            calls.append(src)
            if len(calls) == 3:  # mitten im Tausch
                raise OSError("Platte voll")
            return real_move(src, dst)

        with (
            mock.patch("energie.updater._move", failing_move),
            self.assertLogs("energie", "ERROR"),
        ):
            status, body = self.post_update_run()
        self.assertEqual(status, 200)
        self.assertIn("Platte voll", body["error"])
        self.assertEqual(self.read("energie/about.py"), 'VERSION = "0.9.0"\n')
        self.assertEqual(self.read("app.py"), "import energie.about\n")
        self.assertEqual(self.read("static/index.html"), "<p>0.9.0</p>")
        self.assertEqual(self.read("energie/__init__.py"), "")
        self.assertEqual(self.read("data/energie.db"), "EIGENE DB")
        self.assertEqual(self.restarts, [])
        self.assertFalse(self.watcher.status()["pending"])
        self.assertEqual(body["failed"]["tag"], NEW_TAG)

    def test_app_reports_update_warning(self):
        updater.mark_failed(self.app, NEW_TAG, "kaputt")
        app = SimpleNamespace(mdns_watchdog=None, updater=self.watcher)
        self.assertEqual(len(App.warnings(app)), 1)


class JsonTest(TempDirTest):
    def test_garbage_json_reads_as_none(self):
        path = os.path.join(self.tmp, "x.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("[1]")
        self.assertIsNone(read_json(path))
        write_json(path, {"a": 1})
        self.assertEqual(read_json(path), {"a": 1})
