"""Versionsordner: Umstellung einer Installation im alten Aufbau und Abgabe an den Starter."""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import app as program
import run
from energie import layout
from energie.about import VERSION

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OLDER = "0.0.1"


class Folder(unittest.TestCase):
    """Installation im alten Aufbau: Programm und Daten nebeneinander."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.put(
            {
                "app.py": "neu",
                "run.py": "Starter",
                "energie/__init__.py": "",
                "energie/__pycache__/alt.pyc": "x",
                "static/index.html": "<p>",
                "config.json": "{}",
                "data/energie.db": "DB",
                "energie.db": "DB",
                "eigenes/notiz.txt": "x",
            }
        )

    def put(self, files):
        for name, text in files.items():
            path = os.path.join(self.root, *name.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)

    def has(self, rel):
        return os.path.exists(os.path.join(self.root, *rel.split("/")))

    def read(self, rel):
        with open(os.path.join(self.root, *rel.split("/")), encoding="utf-8") as fh:
            return fh.read()

    def release(self, name):
        self.put({f"releases/{name}/app.py": "alt"})
        self.put({f"releases/{name}/energie/__init__.py": ""})


class Adopt(Folder):
    def test_the_program_is_copied_and_the_data_stays_where_it_is(self):
        self.assertTrue(layout.adopt(self.root))
        copy = f"releases/{VERSION}"
        for name in ("app.py", "run.py", "energie/__init__.py", "static/index.html"):
            self.assertTrue(self.has(f"{copy}/{name}"), name)
        for name in ("config.json", "data", "energie.db", "eigenes"):
            self.assertFalse(self.has(f"{copy}/{name}"), name)
        self.assertFalse(self.has(f"{copy}/energie/__pycache__"))
        self.assertEqual(
            run.read_state(self.root),
            {"current": VERSION, "previous": None, "adopted": VERSION},
        )
        # das Programm im Installationsordner bleibt, die Zwischenkopie nicht
        self.assertEqual(self.read("app.py"), "neu")
        self.assertEqual(os.listdir(os.path.join(self.root, ".update")), [])

    def test_a_second_start_changes_nothing(self):
        layout.adopt(self.root)
        self.assertFalse(layout.adopt(self.root))

    def test_the_state_of_the_old_updater_is_removed_but_not_its_backup(self):
        self.put(
            {
                ".update/pending.json": "{}",
                ".update/failed.json": "{}",
                ".update/swap.json": '{"state": "done"}',
                ".update/backup/app.py": "alt",
            }
        )
        self.assertTrue(layout.adopt(self.root))
        for name in ("pending.json", "failed.json", "swap.json"):
            self.assertFalse(self.has(f".update/{name}"), name)
        self.assertTrue(self.has(".update/backup/app.py"))

    def test_a_half_swapped_program_is_not_copied(self):
        for plan in (
            '{"state": "swapping"}',
            '{"state": "restoring"}',
            "{kaputt",
            "[]",
        ):
            self.put({".update/swap.json": plan})
            with self.subTest(plan), self.assertLogs("energie", "ERROR"):
                self.assertFalse(layout.adopt(self.root))
            self.assertFalse(self.has("releases"))

    def test_a_folder_without_the_whole_program_is_left_alone(self):
        os.remove(os.path.join(self.root, "run.py"))
        self.assertFalse(layout.adopt(self.root))
        self.assertFalse(self.has("releases"))

    def test_a_failing_copy_leaves_no_release_behind(self):
        with (
            mock.patch.object(
                layout.shutil, "copytree", side_effect=OSError("Platte voll")
            ),
            self.assertLogs("energie", "ERROR"),
        ):
            self.assertFalse(layout.adopt(self.root))
        self.assertFalse(self.has(f"releases/{VERSION}"))
        self.assertFalse(self.has("state.json"))
        self.assertEqual(os.listdir(os.path.join(self.root, ".update")), [])

    def test_a_state_that_cannot_be_written_keeps_the_old_state_files(self):
        self.put({".update/pending.json": "{}"})
        with mock.patch.object(run, "write_state", return_value=False):
            self.assertFalse(layout.adopt(self.root))
        self.assertTrue(self.has(".update/pending.json"))

    def test_a_rest_without_program_is_replaced(self):
        self.put({f"releases/{VERSION}/halb.txt": "x"})
        self.assertTrue(layout.adopt(self.root))
        self.assertFalse(self.has(f"releases/{VERSION}/halb.txt"))

    def test_a_newer_program_copied_by_hand_runs_on_probation(self):
        self.release(OLDER)
        run.write_state(self.root, {"current": OLDER, "previous": None})
        self.assertTrue(layout.adopt(self.root))
        state = run.read_state(self.root)
        self.assertEqual(
            (state["current"], state["previous"], state["pending"]),
            (VERSION, OLDER, {"attempts": 0}),
        )

    def test_a_newer_release_than_this_program_stays_active(self):
        self.release("999.0.0")
        run.write_state(self.root, {"current": "999.0.0", "previous": None})
        self.assertFalse(layout.adopt(self.root))
        self.assertEqual(run.read_state(self.root)["current"], "999.0.0")

    def test_a_failed_version_is_not_taken_over_again(self):
        self.release(OLDER)
        state = {"current": OLDER, "failed": {VERSION: "startete nicht"}}
        run.write_state(self.root, state)
        self.assertFalse(layout.adopt(self.root))


class RefreshStarter(Folder):
    def test_the_starter_is_replaced_by_the_one_of_the_release(self):
        self.put({f"releases/{VERSION}/run.py": "neuer Starter"})
        layout.refresh_starter(self.root, VERSION)
        self.assertEqual(self.read("run.py"), "neuer Starter")
        self.assertFalse(self.has("run.py.tmp"))

    def test_the_same_starter_or_none_is_left_alone(self):
        with mock.patch.object(layout.os, "replace") as replace:
            layout.refresh_starter(self.root, VERSION)  # kein run.py in der Fassung
            self.put({f"releases/{VERSION}/run.py": "Starter"})
            layout.refresh_starter(self.root, VERSION)
        replace.assert_not_called()


class ProgramNames(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, ".git")), "kein Checkout")
    def test_every_visible_entry_of_the_repo_belongs_to_the_program(self):
        done = subprocess.run(
            ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
        )
        tracked = {line.split("/")[0] for line in done.stdout.splitlines()}
        visible = {name for name in tracked if not name.startswith(".")}
        self.assertEqual(visible - set(layout.PROGRAM_NAMES), set())

    def test_the_files_of_the_starter_are_not_program_files(self):
        mine = {run.RELEASES_NAME, run.STATE_NAME, f"{run.STATE_NAME}.corrupt"}
        self.assertEqual(mine & set(layout.PROGRAM_NAMES), set())


class HandOver(Folder):
    """`app.use_release_layout`: umstellen und an den Starter abgeben."""

    def setUp(self):
        super().setUp()
        for target, value in (("BASE_DIR", self.root), ("respawn", mock.Mock())):
            patcher = mock.patch.object(program, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ENERGIE_STARTER", None)
        patcher = mock.patch.object(run, "main", return_value=7)
        self.starter_main = patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_old_layout_is_adopted_and_the_starter_takes_over(self):
        with mock.patch.object(sys, "argv", ["app.py", "--since", "2026-01-01"]):
            self.assertEqual(program.use_release_layout(False), 7)
        self.assertTrue(run.complete(self.root, VERSION))
        self.starter_main.assert_called_once_with(["--since", "2026-01-01"], self.root)

    def test_a_command_adopts_nothing(self):
        self.assertIsNone(program.use_release_layout(True))
        self.assertFalse(self.has("releases"))
        self.starter_main.assert_not_called()

    def test_a_command_goes_to_the_active_release(self):
        layout.adopt(self.root)
        with mock.patch.object(sys, "argv", ["app.py", "--reset-password", "Chef"]):
            self.assertEqual(program.use_release_layout(True), 7)

    def test_under_the_starter_a_new_release_needs_a_restart(self):
        os.environ["ENERGIE_STARTER"] = self.root
        self.assertIsNone(program.use_release_layout(False))
        program.respawn.assert_called_once_with()
        program.respawn.reset_mock()
        self.assertIsNone(program.use_release_layout(False))  # nur einmal
        program.respawn.assert_not_called()
        self.starter_main.assert_not_called()

    def test_a_checkout_and_a_release_folder_are_left_alone(self):
        self.put({".git": "gitdir: x"})
        self.assertIsNone(program.use_release_layout(False))
        self.assertFalse(self.has("releases"))
        os.remove(os.path.join(self.root, ".git"))
        folder = os.path.join(self.root, "releases", VERSION)
        with mock.patch.object(program, "BASE_DIR", folder):
            self.assertIsNone(program.use_release_layout(False))
        self.assertFalse(self.has("releases"))

    def test_data_lies_in_the_installation_folder_also_from_a_release(self):
        folder = os.path.join(self.root, "releases", VERSION)
        os.environ.pop("ENERGIE_HOME", None)
        with mock.patch.object(program, "BASE_DIR", folder):
            self.assertEqual(program.data_dir(), self.root)
            os.environ["ENERGIE_STARTER"] = self.root
            self.assertEqual(program.program_dir(), self.root)


class OldLayoutStart(unittest.TestCase):
    """Ein echtes `app.py` im alten Aufbau gibt Befehle an die aktive Fassung weiter."""

    def test_a_command_reaches_the_active_release(self):
        with tempfile.TemporaryDirectory() as root:
            for name in layout.PROGRAM_NAMES:
                source = os.path.join(ROOT, name)
                if os.path.isdir(source):
                    shutil.copytree(
                        source,
                        os.path.join(root, name),
                        ignore=shutil.ignore_patterns("__pycache__"),
                    )
                else:
                    shutil.copy2(source, os.path.join(root, name))
            self.assertTrue(layout.adopt(root))
            # die Fassung meldet, womit sie gestartet wurde
            with open(
                os.path.join(root, "releases", VERSION, "app.py"), "w", encoding="utf-8"
            ) as fh:
                fh.write(
                    "import os, sys\n"
                    "print(os.environ['ENERGIE_HOME'], os.environ['ENERGIE_VERSION'],"
                    " *sys.argv[1:], sep='|')\n"
                )
            env = {k: v for k, v in os.environ.items() if not k.startswith("ENERGIE_")}
            done = subprocess.run(
                [sys.executable, "app.py", "--reset-password", "Chef"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            expected = [os.path.realpath(root), VERSION, "--reset-password", "Chef"]
            found = done.stdout.strip().split("|")
            found[0] = os.path.realpath(found[0])
        self.assertEqual((done.returncode, found), (0, expected), done.stderr)


class AdoptAfterInterruption(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        for name in ("app.py", "run.py"):
            with open(os.path.join(self.root, name), "w", encoding="utf-8") as fh:
                fh.write("# neu\n")
        os.makedirs(os.path.join(self.root, "energie"))
        old = os.path.join(self.root, "releases", "0.0.1")
        os.makedirs(os.path.join(old, "energie"))
        with open(os.path.join(old, "app.py"), "w", encoding="utf-8") as fh:
            fh.write("# alt\n")
        run.write_state(self.root, {"current": "0.0.1", "previous": None})

    def test_a_copy_without_the_state_write_is_taken_over_again(self):
        with mock.patch.object(run, "write_state", return_value=False):
            self.assertFalse(layout.adopt(self.root))
        self.assertTrue(run.complete(self.root, VERSION))
        self.assertEqual(run.read_state(self.root)["current"], "0.0.1")
        with self.assertLogs("energie"):
            self.assertTrue(layout.adopt(self.root))
        state = run.read_state(self.root)
        self.assertEqual(
            (state["current"], state["previous"], state["pending"]),
            (VERSION, "0.0.1", {"attempts": 0}),
        )

    def test_a_version_adopted_once_is_not_taken_over_after_a_downgrade(self):
        with self.assertLogs("energie"):
            self.assertTrue(layout.adopt(self.root))
        state = {**run.read_state(self.root), "current": "0.0.1", "previous": None}
        del state["pending"]
        run.write_state(self.root, state)
        self.assertFalse(layout.adopt(self.root))
        self.assertEqual(run.read_state(self.root)["current"], "0.0.1")

    def test_a_write_protected_file_does_not_stop_the_takeover(self):
        # app.py geht über copyfile, die Datei im Ordner über copytree
        names = ("app.py", os.path.join("energie", "x.py"))
        with open(os.path.join(self.root, names[1]), "w", encoding="utf-8") as fh:
            fh.write("# neu\n")
        for name in names:
            source = os.path.join(self.root, name)
            os.chmod(source, stat.S_IREAD)
            self.addCleanup(os.chmod, source, stat.S_IREAD | stat.S_IWRITE)
        folders = ("energie", os.path.join("energie", "sub"))
        os.makedirs(os.path.join(self.root, folders[1]))
        for name in reversed(folders):  # von innen nach außen sperren
            folder = os.path.join(self.root, name)
            os.chmod(folder, stat.S_IREAD | stat.S_IEXEC)
        for name in reversed(folders):  # Cleanups laufen rückwärts: außen zuerst
            self.addCleanup(os.chmod, os.path.join(self.root, name), stat.S_IRWXU)
        with self.assertLogs("energie"):
            self.assertTrue(layout.adopt(self.root))
        for name in (*names, *folders):
            copied = os.path.join(self.root, "releases", VERSION, name)
            self.assertTrue(os.stat(copied).st_mode & stat.S_IWUSR, name)

    def test_every_file_is_flushed_before_the_version_appears(self):
        target = os.path.join(self.root, "releases", VERSION)
        seen = []

        def flushed(tree):
            seen.append((sorted(os.listdir(tree)), os.path.exists(target)))

        with (
            mock.patch.object(layout, "flush_to_disk", side_effect=flushed),
            self.assertLogs("energie"),
        ):
            self.assertTrue(layout.adopt(self.root))
        self.assertEqual(seen, [(["app.py", "energie", "run.py"], False)])

    def test_a_deeply_nested_swap_plan_counts_as_unfinished(self):
        os.makedirs(os.path.join(self.root, ".update"))
        with open(os.path.join(self.root, ".update", "swap.json"), "w") as fh:
            fh.write("[" * 100000)
        with self.assertLogs("energie", "ERROR"):
            self.assertFalse(layout.adopt(self.root))


class ReleaseFolder(unittest.TestCase):
    def test_a_version_below_releases(self):
        self.assertTrue(
            layout.is_release_folder(os.path.join("x", "releases", "1.2.3"))
        )

    def test_an_installation_that_merely_lies_below_releases(self):
        folder = os.path.join("opt", "releases", "energie-web")
        self.assertFalse(layout.is_release_folder(folder))

    def test_a_version_name_elsewhere(self):
        self.assertFalse(layout.is_release_folder(os.path.join("opt", "1.2.3")))


class FlushToDisk(unittest.TestCase):
    def test_a_folder_that_cannot_be_read_is_an_error(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(OSError):
            layout.flush_to_disk(os.path.join(folder, "fehlt"))

    def test_every_file_and_folder_of_the_tree_is_flushed(self):
        with tempfile.TemporaryDirectory() as tree:
            sub = os.path.join(tree, "sub")
            os.makedirs(sub)
            for path in (os.path.join(tree, "a"), os.path.join(sub, "b")):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write("x")
            with (
                mock.patch.object(os, "fsync") as fsync,
                mock.patch.object(run, "sync_directory") as folders,
            ):
                layout.flush_to_disk(tree)
        self.assertEqual(fsync.call_count, 2)
        self.assertEqual(
            sorted(c.args[0] for c in folders.call_args_list), sorted([tree, sub])
        )


class UnderTheStarter(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = os.path.join(folder.name, "inst")
        self.home = os.path.join(folder.name, "daten")
        release = os.path.join(self.root, "releases", "1.2.3")
        os.makedirs(release)
        os.makedirs(self.home)
        for patcher in (
            mock.patch.object(program, "BASE_DIR", release),
            mock.patch.dict(
                os.environ,
                {"ENERGIE_STARTER": self.root, "ENERGIE_VERSION": "1.2.3"},
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_program_folder_is_the_installation(self):
        self.assertEqual(program.program_dir(), self.root)

    def test_a_config_left_in_the_installation_stops_the_start(self):
        with open(os.path.join(self.root, "config.json"), "w", encoding="utf-8") as fh:
            fh.write("{}")
        missing = os.path.join(self.home, "config.json")
        with self.assertRaises(SystemExit):
            program.check_config(self.home, missing)

    def test_the_installation_as_data_folder_needs_no_check(self):
        with mock.patch.object(program, "check_database") as check:
            program.check_data_dir(self.root, "egal", {})
        check.assert_not_called()

    def test_the_updater_gets_installation_version_and_backup(self):
        backup = mock.Mock()
        with mock.patch.object(program, "UpdateWatcher") as watcher:
            program.make_updater("store", "restart", 1234, backup)
        health = watcher.call_args.args[2]
        with mock.patch.object(program, "server_answers", return_value=False) as probe:
            self.assertFalse(health())
        probe.assert_called_once_with(1234)
        self.assertEqual(
            watcher.call_args.kwargs,
            {"root": self.root, "running": "1.2.3", "backup": backup.run_before_update},
        )


if __name__ == "__main__":
    unittest.main()
