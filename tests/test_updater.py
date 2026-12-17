import functools
import io
import json
import os
import re
import shutil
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

import run
from energie import updater
from energie.server import App, make_handler
from energie.updater import (
    STATE_DIR,
    InstallError,
    InternalUpdateError,
    UpdateError,
    UpdateWatcher,
    clean_repo,
    extract,
    install,
    pick_release,
    validate,
    version_key,
)

NEW_TAG = "v0.9.1"
OLD = "0.9.0"
NEW = "0.9.1"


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

    def test_a_blocked_version_is_skipped_with_and_without_the_v(self):
        rels = [release("v0.9.1"), release("0.9.2")]
        self.assertIsNone(pick_release(rels, "0.9.0", False, skip={"0.9.1", "v0.9.2"}))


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
        "run.py": f"# Starter {version}\n",
        "energie/__init__.py": "",
        "energie/about.py": f'VERSION = "{version}"\n',
        "static/index.html": f"<p>{version}</p>",
    }
    return {**files, **(extra or {})}


class TempDirTest(unittest.TestCase):
    """Installationsordner mit der laufenden Fassung 0.9.0 unter `releases/`."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "app")
        self.put(self.root, {"config.json": "{}", "data/energie.db": "DB"})
        self.put(self.root, {"run.py": "# Starter alt\n"})
        self.put(self.release(OLD), program(OLD))
        self.write_state({"current": OLD, "previous": None})

    @staticmethod
    def put(base, files):
        for name, text in files.items():
            path = os.path.join(base, *name.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)

    def release(self, name):
        return os.path.join(self.root, "releases", name)

    def read(self, rel):
        with open(os.path.join(self.root, *rel.split("/")), encoding="utf-8") as fh:
            return fh.read()

    def write_state(self, state):
        self.put(self.root, {"state.json": json.dumps(state)})

    def state(self):
        return json.loads(self.read("state.json"))

    # Fehlalarm S5899: Hilfsmethode, die Unterklassen benutzen
    def current(self):  # NOSONAR
        return self.state()["current"]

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


class ArchiveTest(TempDirTest):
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
            install(path, self.root, NEW_TAG, OLD)

    def test_validate_returns_without_pycache_left(self):
        tree = os.path.join(self.tmp, "tree")
        self.put(tree, program(NEW))
        validate(tree, NEW_TAG)
        left = [d for _r, dirs, _f in os.walk(tree) for d in dirs if d == "__pycache__"]
        self.assertEqual(left, [])


class InstallTest(TempDirTest):
    def install(self, files=None, tag=NEW_TAG, **kwargs):
        archive = self.archive(files or program(tag.lstrip("v")))
        return install(archive, self.root, tag, OLD, **kwargs)

    def assert_untouched(self):
        self.assertEqual(self.state(), {"current": OLD, "previous": None})
        self.assertFalse(os.path.exists(self.release(NEW)))

    def test_release_is_placed_and_state_switches_to_it_on_probation(self):
        self.assertTrue(self.install())
        state = self.state()
        self.assertEqual(
            (state["current"], state["previous"], state["pending"]),
            (NEW, OLD, {"attempts": 0}),
        )
        self.assertIn(NEW, self.read(f"releases/{NEW}/energie/about.py"))
        # die laufende Fassung und die Daten bleiben unberührt
        self.assertIn(OLD, self.read(f"releases/{OLD}/energie/about.py"))
        self.assertEqual(self.read("data/energie.db"), "DB")
        self.assertEqual(self.read("run.py"), "# Starter alt\n")
        self.assertEqual(os.listdir(os.path.join(self.root, STATE_DIR)), [])

    def test_hidden_top_level_entries_are_not_installed(self):
        files = program(NEW, {".github/ci.yml": "x", ".gitignore": "x"})
        self.install(files)
        names = os.listdir(self.release(NEW))
        self.assertEqual([n for n in names if n.startswith(".")], [])

    def test_a_rest_of_an_earlier_attempt_is_replaced(self):
        self.put(self.release(NEW), {"halb.txt": "x"})
        self.install()
        self.assertFalse(os.path.exists(os.path.join(self.release(NEW), "halb.txt")))
        self.assertTrue(run.complete(self.root, NEW))

    def test_the_block_of_this_version_is_lifted_and_others_stay(self):
        failed = {NEW: "kaputt", "0.9.7": "auch"}
        self.write_state({"current": OLD, "previous": None, "failed": failed})
        self.install()
        self.assertEqual(self.state()["failed"], {"0.9.7": "auch"})

    def test_a_bad_release_changes_nothing(self):
        cases = {
            "passt nicht": program("0.9.5"),
            "Syntaxfehler": program(NEW, {"energie/broken.py": "def (:\n"}),
            "Importtest": program(NEW, {"app.py": "import gibt_es_nicht\n"}),
            "kein Programm": {"README.md": "x"},
            "run.py": {k: v for k, v in program(NEW).items() if k != "run.py"},
        }
        for text, files in cases.items():
            with self.subTest(text), self.assertRaisesRegex(InstallError, text):
                self.install(files)
            self.assert_untouched()

    def test_the_running_version_is_never_overwritten(self):
        files, tag = program(OLD), f"v{OLD}"
        with self.assertRaises(UpdateError):
            self.install(files, tag=tag)
        self.assertIn(OLD, self.read(f"releases/{OLD}/energie/about.py"))

    def test_lock_covers_the_cancel_check_and_the_switch_but_not_the_validation(self):
        lock, held = RecordingLock(), {}
        real_validate, real_place = updater.validate, updater._place

        def validate_spy(*args):
            held["validate"] = lock.held
            return real_validate(*args)

        def cancelled():
            held["cancelled"] = lock.held
            return False

        def place_spy(*args):
            held["switch"] = lock.held
            real_place(*args)

        def backup():
            held["backup"] = lock.held

        with (
            mock.patch("energie.updater.validate", validate_spy),
            mock.patch("energie.updater._place", place_spy),
        ):
            done = self.install(cancelled=cancelled, lock=lock, before_switch=backup)
        self.assertTrue(done)
        expected = {"validate": False, "backup": False, "cancelled": True}
        self.assertEqual(held, {**expected, "switch": True})
        self.assertEqual((lock.taken, lock.held), (1, False))

    def test_cancelled_install_keeps_the_old_version_and_releases_the_lock(self):
        lock = RecordingLock()
        self.assertFalse(self.install(cancelled=lambda: True, lock=lock))
        self.assertEqual((lock.taken, lock.held), (1, False))
        self.assert_untouched()

    def test_a_failed_backup_stops_before_the_switch(self):
        def backup():
            raise UpdateError("Platte voll")

        with self.assertRaisesRegex(UpdateError, "Platte voll"):
            self.install(before_switch=backup)
        self.assert_untouched()

    def test_an_unreadable_state_stops_the_switch(self):
        os.remove(os.path.join(self.root, "state.json"))
        os.mkdir(os.path.join(self.root, "state.json"))  # lässt sich nicht öffnen
        with (
            self.assertLogs("starter", "ERROR"),
            self.assertRaisesRegex(UpdateError, "nicht lesbar"),
        ):
            self.install()
        self.assertFalse(os.path.exists(self.release(NEW)))

    def test_a_state_that_cannot_be_written_is_an_error_without_a_switch(self):
        with (
            mock.patch.object(run, "write_state", return_value=False),
            self.assertRaisesRegex(UpdateError, "nicht schreiben"),
        ):
            self.install()
        self.assertEqual(self.current(), OLD)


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
        self.backups = []
        self.watcher = self.make_watcher(OLD)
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

    def make_watcher(self, running, root=None):
        watcher = UpdateWatcher(
            self.store,
            lambda: self.restarts.append(1),
            lambda: self.healthy,
            root=self.root if root is None else root,
            running=running,
            backup=lambda: self.backups.append(self.current()),
        )
        # Nimmt ein Code-Pfad die Sperre doppelt, schlägt der Test nach 10 s fehl, statt zu hängen
        watcher._save_lock = WatchedLock()
        return watcher

    def restarted_into_the_new_version(self):
        """Wie nach dem Neustart: Die neue Fassung läuft und wird beobachtet."""
        self.watcher.tick()
        self.watcher = self.make_watcher(NEW)

    def test_new_release_is_installed_and_restart_requested(self):
        self.watcher.tick()
        self.assertEqual(len(self.restarts), 1)
        self.assertEqual(self.current(), NEW)
        self.assertTrue(self.watcher.status()["pending"])
        self.assertEqual(self.backups, [OLD])  # gesichert vor dem Umschalten

    def test_nothing_is_installed_again_before_the_restart(self):
        self.watcher.tick()
        with self.assertRaisesRegex(UpdateError, "Neustart"):
            self.watcher.run()
        self.assertEqual(len(self.restarts), 1)

    def test_an_unconfirmed_version_takes_no_further_update(self):
        self.restarted_into_the_new_version()
        self.releases = [release("v0.9.2")]
        with self.assertRaisesRegex(UpdateError, "noch nicht bestätigt"):
            self.watcher.run()
        self.assertEqual(self.current(), NEW)

    def test_installed_version_is_confirmed_when_server_answers(self):
        self.restarted_into_the_new_version()
        self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertNotIn("pending", self.state())
        self.assertFalse(self.watcher.status()["pending"])
        self.assertEqual(self.state()["previous"], OLD)
        # der Starter im Installationsordner bekommt den Stand der bestätigten Fassung
        self.assertEqual(self.read("run.py"), f"# Starter {NEW}\n")

    def test_a_repair_release_keeps_the_last_proven_version_as_previous(self):
        self.restarted_into_the_new_version()
        archive = os.path.join(self.root, "repair.tar.gz")
        make_archive(archive, program("0.9.2"))
        self.assertTrue(install(archive, self.root, "v0.9.2", NEW))
        state = self.state()
        self.assertEqual((state["current"], state["previous"]), ("0.9.2", OLD))

    def test_a_stuck_rollback_can_be_repaired_by_a_newer_release(self):
        self.restarted_into_the_new_version()
        shutil.rmtree(self.release(OLD))
        self.healthy = False
        self.watcher.tick()
        self.watcher.tick()
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.releases = [release("v0.9.2")]
        self.watcher.run()
        self.assertEqual(self.current(), "0.9.2")
        self.assertEqual(len(self.restarts), 2)

    def test_a_version_never_rolls_back_to_itself(self):
        self.restarted_into_the_new_version()
        run.write_state(
            self.root, {"current": NEW, "previous": NEW, "pending": {"attempts": 1}}
        )
        self.healthy = False
        self.watcher.tick()
        self.watcher.tick()
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertNotIn("failed", self.state())
        self.assertEqual(len(self.restarts), 1)

    def test_a_trial_is_not_judged_beside_a_running_check(self):
        self.restarted_into_the_new_version()
        asked = []
        self.watcher.health = lambda: asked.append(1) or True
        results = []
        with self.watcher._lock:
            worker = threading.Thread(
                target=lambda: results.append(self.watcher.tick()), daemon=True
            )
            worker.start()
            worker.join(10)
            self.assertEqual(results, ["busy"])
        self.assertEqual(asked, [])
        self.assertIn("pending", self.state())

    def test_a_release_that_could_not_be_placed_is_tried_again(self):
        with (
            mock.patch("energie.updater._place", side_effect=UpdateError("gesperrt")),
            self.assertRaises(UpdateError),
        ):
            self.watcher.run()
        self.assertFalse(self.state().get("failed"))
        self.watcher.run()
        self.assertEqual(self.current(), NEW)

    def test_a_rename_that_fails_is_no_defect_of_the_release(self):
        with (
            mock.patch.object(updater.os, "rename", side_effect=OSError("gesperrt")),
            self.assertRaises(UpdateError) as caught,
        ):
            updater._place(os.path.join(self.root, "a"), os.path.join(self.root, "b"))
        self.assertNotIsInstance(caught.exception, InstallError)

    def test_the_rollback_warning_ends_with_the_trial(self):
        self.restarted_into_the_new_version()
        shutil.rmtree(self.release(OLD))
        self.healthy = False
        self.watcher.tick()
        self.watcher.tick()
        with self.assertLogs("energie", "ERROR"):
            self.watcher.tick()
        self.assertIsNotNone(self.watcher.warning())
        run.write_state(self.root, {"current": NEW})
        self.releases = []
        self.watcher.tick()
        self.assertIsNone(self.watcher.warning())

    def test_the_starter_is_checked_once_after_a_restart(self):
        run.write_state(self.root, {"current": NEW})
        watcher = self.make_watcher(NEW)
        with mock.patch("energie.updater.refresh_starter") as refresh:
            self.releases = []
            watcher.tick()
            watcher.tick()
        refresh.assert_called_once_with(self.root, NEW)

    def test_a_rolled_back_version_does_not_install_its_starter(self):
        run.write_state(self.root, {"current": OLD, "failed": {NEW: "kaputt"}})
        watcher = self.make_watcher(NEW)
        with mock.patch("energie.updater.refresh_starter") as refresh:
            self.releases = []
            watcher.tick()
        refresh.assert_not_called()

    def test_the_old_version_does_not_confirm_the_new_one(self):
        self.watcher.tick()
        self.watcher.tick()  # läuft noch bis zum Neustart
        self.assertIn("pending", self.state())

    def test_a_starter_that_cannot_be_replaced_keeps_the_confirmation(self):
        self.restarted_into_the_new_version()
        with (
            mock.patch("energie.updater.refresh_starter", side_effect=OSError("zu")),
            self.assertLogs("energie", "WARNING") as logs,
        ):
            self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertIn("run.py", "\n".join(logs.output))
        self.assertNotIn("pending", self.state())

    def test_a_confirmation_that_cannot_be_saved_is_retried(self):
        self.restarted_into_the_new_version()
        with mock.patch.object(run, "write_state", return_value=False):
            self.assertEqual(self.watcher.tick(), "waiting")
        self.assertIn("nicht gespeichert", self.watcher.warning())
        self.assertIn("pending", self.state())
        self.assertEqual(
            self.read("run.py"), f"# Starter {OLD}\n"
        )  # nicht der der neuen
        self.assertEqual(self.watcher.tick(), "confirmed")
        self.assertIsNone(self.watcher.warning())

    def test_unhealthy_new_version_is_rolled_back_after_three_ticks(self):
        self.restarted_into_the_new_version()
        self.healthy = False
        self.assertEqual(self.watcher.tick(), "waiting")
        self.assertEqual(self.watcher.tick(), "waiting")
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rolled_back")
        state = self.state()
        self.assertEqual((state["current"], state["previous"]), (OLD, None))
        self.assertNotIn("pending", state)
        self.assertEqual(state["failed"], {NEW: "Neue Version antwortet nicht"})
        self.assertEqual(len(self.restarts), 2)
        self.assertEqual(
            self.read("run.py"), f"# Starter {OLD}\n"
        )  # nicht der der neuen

    def test_a_healthy_tick_starts_the_count_again(self):
        self.restarted_into_the_new_version()
        self.healthy = False
        self.watcher.tick()
        self.watcher.tick()
        self.healthy = True
        self.watcher._unsaved = False
        with mock.patch.object(run, "write_state", return_value=False):
            self.watcher.tick()
        self.healthy = False
        self.assertEqual(self.watcher.tick(), "waiting")
        self.assertEqual(self.current(), NEW)

    def test_without_a_previous_version_there_is_no_rollback(self):
        self.restarted_into_the_new_version()
        shutil.rmtree(self.release(OLD))
        self.healthy = False
        self.watcher.tick()
        self.watcher.tick()
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertIn("Keine vorherige Version", self.watcher.warning())
        self.assertEqual(self.current(), NEW)
        self.assertEqual(len(self.restarts), 1)
        self.assertEqual(self.watcher.tick(), "rollback_failed")  # erst später erneut

    def test_a_rollback_that_cannot_be_saved_restarts_nothing(self):
        self.restarted_into_the_new_version()
        self.healthy = False
        self.watcher.tick()
        self.watcher.tick()
        with (
            mock.patch.object(run, "write_state", return_value=False),
            self.assertLogs("energie", "ERROR"),
        ):
            self.assertEqual(self.watcher.tick(), "rollback_failed")
        self.assertEqual(len(self.restarts), 1)
        self.watcher._rollback_retry_at = float("-inf")  # Wartezeit abgelaufen
        with self.assertLogs("energie", "ERROR"):
            self.assertEqual(self.watcher.tick(), "rolled_back")
        self.assertEqual(self.current(), OLD)

    def test_a_rolled_back_release_is_reported_and_not_tried_again(self):
        self.write_state({"current": OLD, "failed": {NEW: "kaputt"}})
        self.watcher.run()
        self.assertEqual((len(self.fetches), self.restarts), (1, []))
        self.assertEqual(
            self.watcher.status()["failed"], {"tag": NEW_TAG, "reason": "kaputt"}
        )
        self.assertIn(NEW_TAG, self.watcher.warning())

    def test_newer_release_after_failure_is_tried(self):
        self.write_state({"current": OLD, "failed": {NEW: "kaputt"}})
        self.releases = [release("v0.9.1"), release("v0.9.2")]
        self.watcher.run()
        self.assertEqual(self.current(), "0.9.2")

    def test_a_failure_that_is_outdated_is_not_reported(self):
        self.write_state({"current": OLD, "failed": {"0.8.0": "alt"}})
        self.assertIsNone(self.watcher.status()["failed"])
        self.assertIsNone(self.watcher.warning())

    def test_a_bad_release_is_remembered_and_not_loaded_again(self):
        with (
            mock.patch("energie.updater.install", side_effect=InstallError("kaputt")),
            self.assertLogs("energie", "ERROR"),
        ):
            self.watcher.tick()
        self.assertEqual(self.watcher.status()["error"], "kaputt")
        self.assertEqual(self.state()["failed"], {NEW: "kaputt"})
        self.assertEqual(self.current(), OLD)
        self.assertIn("kaputt", self.watcher.warning())
        with mock.patch("energie.updater.install") as again:
            self.watcher.run()
        again.assert_not_called()

    def test_a_bad_release_that_cannot_be_noted_is_skipped_until_the_restart(self):
        with (
            mock.patch("energie.updater.install", side_effect=InstallError("kaputt")),
            mock.patch.object(run, "write_state", return_value=False),
            self.assertLogs("energie", "WARNING"),
        ):
            self.watcher.run()
        with mock.patch("energie.updater.install") as again:
            self.watcher.run()
        again.assert_not_called()

    def test_without_version_folders_there_is_no_update(self):
        for root, running in (("", OLD), (self.root, None), (self.root, "main")):
            with self.subTest(running=running, root=bool(root)):
                watcher = self.make_watcher(running, root)
                with self.assertRaisesRegex(UpdateError, "Versionsordner"):
                    watcher.run()
                self.assertEqual(
                    (watcher.status()["pending"], watcher.status()["failed"]),
                    (False, None),
                )
        self.assertEqual(self.restarts, [])

    def test_a_failing_backup_stops_the_update_and_is_tried_again(self):
        def full():
            raise OSError("Platte voll")

        self.watcher.backup = full
        with self.assertRaisesRegex(UpdateError, "Datensicherung.*Platte voll"):
            self.watcher.run()
        self.assertEqual((self.current(), self.restarts), (OLD, []))
        self.assertNotIn("failed", self.state())  # das Release selbst ist in Ordnung
        self.watcher.backup = None
        self.watcher.run()
        self.assertEqual(self.current(), NEW)

    def test_the_archive_is_removed_after_the_installation(self):
        self.watcher.run()
        self.assertEqual(os.listdir(os.path.join(self.root, STATE_DIR)), [])

    def test_a_manual_run_over_http_reports_a_failed_switch(self):
        """Die Anfrage bekommt den Fehler, alles bleibt beim Alten, und es folgt kein Neustart."""
        with (
            mock.patch.object(run, "write_state", return_value=False),
        ):
            status, body = self.post_update_run()
        self.assertEqual(status, 400)
        self.assertIn("state.json", body["error"])
        self.assertEqual((self.current(), self.restarts), (OLD, []))

    def test_app_reports_update_warning(self):
        self.write_state({"current": OLD, "failed": {NEW: "kaputt"}})
        app = SimpleNamespace(mdns_watchdog=None, updater=self.watcher)
        self.assertEqual(len(App.warnings(app)), 1)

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
        self.assertEqual(self.current(), "0.9.0")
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
        self.assertEqual(self.current(), "0.9.0")
        self.assertFalse(
            os.path.exists(os.path.join(self.root, STATE_DIR, "release.tar.gz"))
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
        self.assertEqual(self.current(), "0.9.0")
        # weder Archiv noch Zwischenordner noch Sicherung bleiben liegen
        self.assertEqual(os.listdir(os.path.join(self.root, STATE_DIR)), [])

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

    def test_save_waits_for_the_switch_of_the_installation(self):
        lock = self.watcher._save_lock
        real_swap = updater._place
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

        with mock.patch("energie.updater._place", swap_with_a_save_waiting):
            self.watcher.run()
        saver.join(5)
        self.assertFalse(saver.is_alive())
        self.assertTrue(seen["waits"], "Speichern wartet nicht auf das Umschalten")
        self.assertFalse(seen["settings_during_swap"].get("rc"))
        self.assertTrue(self.store.json_setting(updater.SETTING_KEY, {})["rc"])
        self.assertEqual(len(self.restarts), 1)
        self.assertEqual(self.current(), "0.9.1")

    def test_save_lock_is_held_during_a_failed_switch_and_released_after_it(self):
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
            mock.patch("energie.updater._place", failing_swap_with_a_save_waiting),
            self.assertLogs("energie", "ERROR"),
        ):
            status = self.watcher.run()
        saver.join(5)
        self.assertFalse(saver.is_alive(), "Sperre nach dem Fehler nicht freigegeben")
        self.assertEqual(status["error"], "kaputt")
        self.assertTrue(seen["waits"], "Speichern wartet nicht auf das Umschalten")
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
        self.assertEqual(self.current(), "0.9.0")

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
        self.assertEqual(self.current(), "0.9.1")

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
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app, self.root))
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
        fresh = UpdateWatcher(FakeStore(), lambda: None, lambda: True)
        with self.assertRaises(ValueError):
            fresh.save({"enabled": True, "repo": "a/b"})


class SwitchTargetTest(unittest.TestCase):
    """Worauf ein Rückfall zeigt, und wann umgeschaltet werden darf."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        for name in ("0.9.0", "0.9.1"):
            folder = os.path.join(self.root, "releases", name)
            os.makedirs(os.path.join(folder, "energie"))
            with open(os.path.join(folder, "app.py"), "w", encoding="utf-8") as fh:
                fh.write("#\n")

    def previous(self, state, running="0.9.1", name="0.9.2"):
        return updater._previous_for(self.root, state, running, name)

    def test_a_confirmed_version_becomes_the_previous_one(self):
        state = {"current": "0.9.1", "previous": "0.9.0"}
        self.assertEqual(self.previous(state), "0.9.1")

    def test_a_version_on_trial_keeps_the_last_proven_one(self):
        state = {"current": "0.9.1", "previous": "0.9.0", "pending": {"attempts": 1}}
        self.assertEqual(self.previous(state), "0.9.0")

    def test_without_a_usable_previous_the_running_one_stays(self):
        state = {"current": "0.9.1", "previous": "0.8.0", "pending": {"attempts": 1}}
        self.assertEqual(self.previous(state), "0.9.1")

    def test_the_target_itself_is_never_the_previous_one(self):
        state = {"current": "0.9.1", "previous": "0.9.0", "pending": {"attempts": 1}}
        self.assertEqual(self.previous(state, name="0.9.0"), "0.9.1")

    def test_a_trial_of_another_version_does_not_count(self):
        state = {"current": "0.9.2", "previous": "0.9.0", "pending": {"attempts": 1}}
        self.assertEqual(self.previous(state), "0.9.1")

    def watcher(self):
        return updater.UpdateWatcher(
            None, lambda: None, lambda: True, root=self.root, running="0.9.0"
        )

    def test_a_startable_other_version_waits_for_its_restart(self):
        updater.save_state(self.root, {"current": "0.9.1"})
        watcher = self.watcher()
        with self.assertRaises(updater.UpdateError):
            watcher._check_ready()

    def test_an_incomplete_current_version_does_not_block_the_repair(self):
        updater.save_state(self.root, {"current": "0.9.7"})
        self.watcher()._check_ready()

    def test_a_backup_error_without_text_names_its_type(self):
        def backup():
            raise OSError

        watcher = updater.UpdateWatcher.__new__(updater.UpdateWatcher)
        watcher.backup = backup
        watcher._backed_up = None
        with self.assertRaisesRegex(updater.UpdateError, "OSError"):
            watcher._save_database("v9.9.9")

    def test_a_retry_for_the_same_tag_makes_no_second_backup(self):
        watcher = self.watcher()
        watcher.backup = mock.Mock()
        watcher._save_database("v0.9.2")
        watcher._save_database("v0.9.2")
        self.assertEqual(watcher.backup.call_count, 1)
        watcher._save_database("v0.9.3")
        self.assertEqual(watcher.backup.call_count, 2)

    def test_an_old_backup_is_not_reused(self):
        watcher = self.watcher()
        watcher.backup = mock.Mock()
        with mock.patch.object(updater.time, "monotonic", return_value=1000.0):
            watcher._save_database("v0.9.2")
        later = 1000.0 + updater.BACKUP_REUSE_S
        with mock.patch.object(updater.time, "monotonic", return_value=later):
            watcher._save_database("v0.9.2")
        self.assertEqual(watcher.backup.call_count, 2)

    def test_a_failed_backup_is_tried_again(self):
        watcher = self.watcher()
        watcher.backup = mock.Mock(side_effect=[OSError("voll"), None])
        with self.assertRaises(updater.UpdateError):
            watcher._save_database("v0.9.2")
        watcher._save_database("v0.9.2")
        self.assertEqual(watcher.backup.call_count, 2)

    def test_a_switch_that_cannot_be_saved_leaves_no_untried_folder(self):
        updater.save_state(self.root, {"current": "0.9.1"})

        def extracted(_archive, work):
            tree = os.path.join(work, "tree")
            os.makedirs(os.path.join(tree, "energie"))
            return tree

        with (
            mock.patch.object(updater, "extract", side_effect=extracted),
            mock.patch.object(updater, "validate"),
            mock.patch.object(updater.starter, "write_state", return_value=False),
            self.assertRaises(updater.UpdateError),
        ):
            updater.install("x.tar.gz", self.root, "v0.9.2", "0.9.1")
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.root, "releases"))), ["0.9.0", "0.9.1"]
        )

    def test_an_unswitched_version_leaves_releases_before_anything_is_deleted(self):
        updater.save_state(self.root, {"current": "0.9.1"})

        def extracted(_archive, work):
            tree = os.path.join(work, "tree")
            os.makedirs(os.path.join(tree, "energie"))
            return tree

        with (
            mock.patch.object(updater, "extract", side_effect=extracted),
            mock.patch.object(updater, "validate"),
            mock.patch.object(updater.starter, "write_state", return_value=False),
            mock.patch.object(updater.shutil, "rmtree"),  # Löschen kommt nie zu Ende
            self.assertRaises(updater.UpdateError),
        ):
            updater.install("x.tar.gz", self.root, "v0.9.2", "0.9.1")
        self.assertFalse(os.path.exists(os.path.join(self.root, "releases", "0.9.2")))

    def test_a_version_is_flushed_before_it_appears(self):
        tree = os.path.join(self.root, "tree")
        target = os.path.join(self.root, "releases", "0.9.2")
        os.makedirs(tree)
        seen = []
        with mock.patch.object(
            updater,
            "flush_to_disk",
            side_effect=lambda t: seen.append((t, os.path.exists(target))),
        ):
            updater._place(tree, target)
        self.assertEqual(seen, [(tree, False)])

    def test_a_version_that_cannot_be_flushed_is_not_placed(self):
        tree = os.path.join(self.root, "tree")
        target = os.path.join(self.root, "releases", "0.9.2")
        os.makedirs(tree)
        with (
            mock.patch.object(updater, "flush_to_disk", side_effect=OSError("voll")),
            self.assertRaises(updater.UpdateError),
        ):
            updater._place(tree, target)
        self.assertFalse(os.path.exists(target))

    def test_a_folder_that_cannot_be_withdrawn_is_named_in_the_log(self):
        with (
            mock.patch.object(updater.os, "rename", side_effect=OSError("gesperrt")),
            self.assertLogs("energie", "ERROR") as logs,
        ):
            updater._withdraw(os.path.join(self.root, "releases", "0.9.1"), self.root)
        self.assertIn("0.9.1", "\n".join(logs.output))

    def test_a_failed_starter_refresh_is_tried_again(self):
        store = mock.Mock()
        store.json_setting.return_value = {}
        watcher = self.watcher()
        watcher.store = store
        updater.save_state(self.root, {"current": "0.9.0"})
        with mock.patch.object(
            updater, "refresh_starter", side_effect=[OSError("gesperrt"), None]
        ) as refresh:
            with self.assertLogs("energie", "WARNING"):
                watcher._refresh_starter()
            watcher.tick()
            watcher.tick()
        self.assertEqual(refresh.call_count, 2)

    def test_warns_when_auto_update_is_on_without_version_folders(self):
        store = mock.Mock()
        store.json_setting.return_value = {"enabled": True}
        watcher = updater.UpdateWatcher(store, lambda: None, lambda: True)
        self.assertIn(updater.UNAVAILABLE, watcher.warning())
        store.json_setting.return_value = {}
        self.assertIsNone(watcher.warning())


if __name__ == "__main__":
    unittest.main()
