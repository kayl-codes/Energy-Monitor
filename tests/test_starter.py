"""Starter `run.py`: Wahl der Fassung, Rückfall, Neustart und Beenden."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import app
import run
from energie import mdns, updater

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Nachgebaute Fassung: protokolliert ihren Start und endet mit den Codes aus `codes`
FAKE_APP = """\
import json, os, sys, time

name = os.path.basename(os.path.dirname(os.path.abspath(__file__)))
root = os.environ["ENERGIE_STARTER"]
env = {k: v for k, v in os.environ.items() if k.startswith("ENERGIE_")}
with open(os.path.join(root, "starts.log"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"name": name, "args": sys.argv[1:], "env": env,
                         "pid": os.getpid()}) + "\\n")
plan = os.path.join(root, "codes")
codes = []
if os.path.exists(plan):
    with open(plan, encoding="utf-8") as fh:
        codes = fh.read().split()
code = codes.pop(0) if codes else "0"
with open(plan, "w", encoding="utf-8") as fh:
    fh.write(" ".join(codes))
if code == "wait":
    import signal
    def graceful(*_):  # Stopp-Signal angekommen: Markierung setzen, sauber enden
        with open(os.path.join(root, "graceful"), "w", encoding="utf-8") as fh:
            fh.write("1")
        sys.exit(0)
    signal.signal(signal.SIGTERM, graceful)
    if hasattr(signal, "SIGBREAK"):  # Strg+Pause trifft die ganze Prozessgruppe: nur der Starter darf beenden
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)
    time.sleep(60)
sys.exit(int(code))
"""
BROKEN_APP = "def kaputt(:\n"


class Installation(unittest.TestCase):
    """Installationsordner im Temp-Verzeichnis."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def release(self, name, source=FAKE_APP):
        folder = os.path.join(self.root, "releases", name)
        os.makedirs(os.path.join(folder, "energie"))
        with open(os.path.join(folder, "app.py"), "w", encoding="utf-8") as fh:
            fh.write(source)

    def write(self, name, text):
        with open(os.path.join(self.root, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def state(self, **entries):
        self.write("state.json", json.dumps(entries))

    def stored(self):
        with open(os.path.join(self.root, "state.json"), encoding="utf-8") as fh:
            return json.load(fh)


class VersionNames(unittest.TestCase):
    def test_sorts_like_the_updater(self):
        names = ["0.9.1", "0.9.1-rc1", "0.9.1-rc.2", "v1.0.0", "0.10.0", "x", None]
        self.assertEqual(
            [run.version_key(n) for n in names],
            [updater.version_key(n) for n in names],
        )

    def test_rejects_anything_but_a_bare_version(self):
        names = ["..", "../0.9.1", "0.9.1/..", "0.9.1\n", "", 91]
        self.assertEqual([n for n in names if run.version_key(n)], [])


class ReadState(Installation):
    def test_missing_file_is_empty(self):
        with self.assertNoLogs("starter"):
            self.assertEqual(run.read_state(self.root), {})

    def corrupt(self):
        """Inhalt von `state.json.corrupt`; verlangt, dass `state.json` weg ist."""
        self.assertFalse(os.path.exists(os.path.join(self.root, "state.json")))
        with open(
            os.path.join(self.root, "state.json.corrupt"), encoding="utf-8"
        ) as fh:
            return fh.read()

    def test_broken_json_is_reported_and_kept(self):
        self.write("state.json", "{")
        with self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.read_state(self.root), {})
        self.assertEqual(self.corrupt(), "{")

    def test_other_json_types_are_reported_and_kept(self):
        self.write("state.json", "[1]")
        with self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.read_state(self.root), {})
        self.assertEqual(self.corrupt(), "[1]")

    def test_too_deep_json_is_reported_and_kept(self):
        deep = "[" * 100000
        self.write("state.json", deep)
        with self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.read_state(self.root), {})
        self.assertEqual(self.corrupt(), deep)

    def test_unsettable_corrupt_file_is_still_reported(self):
        self.write("state.json", "{")
        with (
            mock.patch("run.os.replace", side_effect=PermissionError("belegt")),
            self.assertLogs("starter", "ERROR") as logs,
        ):
            self.assertEqual(run.read_state(self.root), {})
        self.assertIn("beiseitelegen", logs.output[-1])

    def test_unreadable_file_stays_where_it_is(self):
        self.state(current="0.9.1")
        denied = mock.patch("run.open", create=True, side_effect=PermissionError("x"))
        with denied, self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.read_state(self.root), {})
        self.assertEqual(self.stored(), {"current": "0.9.1"})

    def test_a_write_syncs_the_folder_entry(self):
        seen = []
        # gesichert wird erst, wenn die neue Datei an ihrem Platz liegt
        with mock.patch(
            "run.sync_directory", side_effect=lambda root: seen.append(self.stored())
        ) as synced:
            self.assertTrue(run.write_state(self.root, {"current": "0.9.2"}))
        synced.assert_called_once_with(self.root)
        self.assertEqual(seen, [{"current": "0.9.2"}])

    def test_the_folder_is_synced_on_posix(self):
        calls = []
        with (
            mock.patch.object(run, "POSIX", True),
            mock.patch(
                "run.os.open",
                side_effect=lambda p, f: calls.append(("open", p, f)) or 99,
            ),
            mock.patch(
                "run.os.fsync", side_effect=lambda fd: calls.append(("fsync", fd))
            ),
            mock.patch(
                "run.os.close", side_effect=lambda fd: calls.append(("close", fd))
            ),
        ):
            run.sync_directory(self.root)
        self.assertEqual(
            calls, [("open", self.root, os.O_RDONLY), ("fsync", 99), ("close", 99)]
        )

    def test_a_folder_that_cannot_be_synced_is_only_a_warning(self):
        with (
            mock.patch.object(run, "POSIX", True),
            mock.patch("run.os.open", side_effect=PermissionError("x")),
            self.assertLogs("starter", "WARNING"),
        ):
            run.sync_directory(self.root)

    def test_a_failed_folder_sync_keeps_the_write_successful(self):
        with (
            mock.patch.object(run, "POSIX", True),
            mock.patch("run.os.open", side_effect=OSError("x")),
            self.assertLogs("starter", "WARNING"),
        ):
            self.assertTrue(run.write_state(self.root, {"current": "0.9.3"}))
        self.assertEqual(self.stored(), {"current": "0.9.3"})

    def test_nothing_is_synced_outside_posix(self):
        with (
            mock.patch.object(run, "POSIX", False),
            mock.patch("run.os.open") as opened,
        ):
            run.sync_directory(self.root)
        opened.assert_not_called()

    def test_failed_write_keeps_the_old_file(self):
        self.state(current="0.9.1")
        belegt = PermissionError("belegt")
        with (
            mock.patch("run.os.replace", side_effect=belegt),
            self.assertLogs("starter", "ERROR"),
        ):
            self.assertFalse(run.write_state(self.root, {"current": "0.9.2"}))
        self.assertEqual(self.stored(), {"current": "0.9.1"})
        self.assertFalse(os.path.exists(os.path.join(self.root, "state.json.tmp")))


class ActiveRelease(Installation):
    def active(self):
        return run.active_release(self.root, run.read_state(self.root))

    def test_current_wins_over_higher_versions(self):
        self.release("0.9.1")
        self.release("0.9.2")
        self.state(current="0.9.1")
        self.assertEqual(self.active(), "0.9.1")

    def test_incomplete_current_falls_back_to_previous(self):
        self.release("0.9.1")
        self.release("0.9.3")
        os.makedirs(os.path.join(self.root, "releases", "0.9.2"))
        self.state(current="0.9.2", previous="0.9.1")
        with self.assertLogs("starter", "WARNING"):
            self.assertEqual(self.active(), "0.9.1")

    def test_without_state_the_highest_release_that_did_not_fail(self):
        self.release("0.9.1-rc1")
        self.release("0.9.1")
        self.release("0.10.0")
        self.state(failed={"0.10.0": "startete nicht"})
        with self.assertLogs("starter", "WARNING"):
            self.assertEqual(self.active(), "0.9.1")

    def test_a_failed_release_is_better_than_none(self):
        self.release("0.9.1")
        self.state(failed={"0.9.1": "startete nicht"})
        with self.assertLogs("starter", "WARNING"):
            self.assertEqual(self.active(), "0.9.1")

    def test_unlistable_releases_folder_is_reported(self):
        self.release("0.9.1")
        with (
            mock.patch("run.os.listdir", side_effect=PermissionError("x")),
            self.assertLogs("starter", "ERROR"),
        ):
            self.assertIsNone(self.active())

    def test_no_releases_folder(self):
        with self.assertNoLogs("starter"):
            self.assertIsNone(self.active())


class NextRelease(Installation):
    def setUp(self):
        super().setUp()
        self.release("0.9.1")
        self.release("0.9.2")

    def update(self, pending, **entries):
        self.state(current="0.9.2", previous="0.9.1", pending=pending, **entries)

    def test_confirmed_release_is_not_counted(self):
        self.state(current="0.9.2", previous="0.9.1")
        before = self.stored()
        self.assertEqual(run.next_release(self.root), ("0.9.2", False))
        self.assertEqual(self.stored(), before)

    def test_counts_before_the_start_and_keeps_other_keys(self):
        self.update({"attempts": 0, "since": 5}, extra="bleibt")
        self.assertEqual(run.next_release(self.root), ("0.9.2", True))
        self.assertEqual(self.stored()["pending"], {"attempts": 1, "since": 5})
        self.assertEqual(self.stored()["extra"], "bleibt")

    def test_goes_back_after_the_last_attempt(self):
        self.update({"attempts": 2}, failed={"0.9.0": "alt"}, extra="bleibt")
        with self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.next_release(self.root), ("0.9.1", False))
        self.assertEqual(
            self.stored(),
            {
                "current": "0.9.1",
                "previous": None,
                "extra": "bleibt",
                "failed": {
                    "0.9.0": "alt",
                    "0.9.2": "startete 2-mal nicht stabil",
                },
            },
        )

    def counted(self, pending):
        """Ergebnis und gespeicherter Zähler eines Starts mit diesem `pending`."""
        self.update(pending, failed="kaputt")
        chosen = run.next_release(self.root)
        return chosen, self.stored()["pending"]["attempts"]

    def test_wrong_types_count_as_the_first_attempt(self):
        first = (("0.9.2", True), 1)
        self.assertEqual(self.counted("x"), first)
        self.assertEqual(self.counted({"attempts": "2"}), first)
        self.assertEqual(self.counted({"attempts": True}), first)
        self.assertEqual(self.counted({"attempts": -5}), first)

    def test_incomplete_new_release_is_marked_as_failed(self):
        os.remove(run.app_path(self.root, "0.9.2"))
        self.update({"attempts": 0})
        with self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.next_release(self.root), ("0.9.1", False))
        self.assertEqual(self.stored()["failed"], {"0.9.2": "Fassung unvollständig"})

    def test_an_unsaved_rollback_is_reported_and_still_starts_the_old_release(self):
        os.remove(run.app_path(self.root, "0.9.2"))
        self.update({"attempts": 0})
        before = self.stored()
        with (
            mock.patch("run.write_state", return_value=False),
            self.assertLogs("starter", "ERROR") as logs,
        ):
            self.assertEqual(run.next_release(self.root), ("0.9.1", False))
        self.assertIn("nicht gespeichert", logs.output[-1])
        self.assertEqual(self.stored(), before)
        # der nächste Start entscheidet erneut und hält das Ergebnis diesmal fest
        with self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.next_release(self.root), ("0.9.1", False))
        self.assertEqual(self.stored()["failed"], {"0.9.2": "Fassung unvollständig"})
        self.assertNotIn("pending", self.stored())

    def test_without_previous_there_is_no_way_back(self):
        self.state(current="0.9.2", previous="0.9.0", pending={"attempts": 9})
        before = self.stored()
        with self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.next_release(self.root), ("0.9.2", False))
        self.assertEqual(self.stored(), before)

    def test_uncountable_start_takes_the_proven_release(self):
        self.update({"attempts": 0})
        before = self.stored()
        unwritable = mock.patch("run.write_state", return_value=False)
        with unwritable, self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.next_release(self.root), ("0.9.1", False))
        self.assertEqual(self.stored(), before)

    def test_goes_back_even_if_that_cannot_be_stored(self):
        self.update({"attempts": 2})
        unwritable = mock.patch("run.write_state", return_value=False)
        with unwritable, self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.next_release(self.root), ("0.9.1", False))


class ForgiveAttempt(Installation):
    def test_takes_one_attempt_back_and_keeps_the_rest(self):
        self.state(current="0.9.2", previous="0.9.1", pending={"attempts": 2, "x": 1})
        run.forgive_attempt(self.root)
        self.assertEqual(self.stored()["pending"], {"attempts": 1, "x": 1})
        self.assertEqual(self.stored()["current"], "0.9.2")

    def test_unwritable_state_keeps_the_attempt_and_says_so(self):
        self.state(current="0.9.2", previous="0.9.1", pending={"attempts": 2})
        with (
            mock.patch("run.write_state", return_value=False),
            self.assertLogs("starter", "WARNING"),
        ):
            run.forgive_attempt(self.root)
        self.assertEqual(self.stored()["pending"], {"attempts": 2})

    def test_null_pending_means_confirmed(self):
        self.release("0.9.1")
        self.release("0.9.2")
        self.state(current="0.9.2", previous="0.9.1", pending=None)
        before = self.stored()
        self.assertEqual(run.next_release(self.root), ("0.9.2", False))
        self.assertEqual(self.stored(), before)

    def test_leaves_a_confirmed_or_uncounted_state_alone(self):
        self.state(current="0.9.2", previous="0.9.1")
        before = self.stored()
        run.forgive_attempt(self.root)
        self.assertEqual(self.stored(), before)
        self.state(current="0.9.2", pending={"attempts": 0})
        before = self.stored()
        run.forgive_attempt(self.root)
        self.assertEqual(self.stored(), before)


# Startet `run.py` des Installationsordners mit kurzer Wartezeit: sonst dauert jeder
# Wiederholungstest fünf Sekunden je Neustart
FAST_STARTER = (
    "import sys; sys.path.insert(0, {root!r}); import run; run.RETRY_S = 0.05; "
    "run.CONFIRM_DEADLINE_S = {deadline}; sys.exit(run.main())"
)


class Processes(Installation):
    """`run.py` als echter Prozess, die Fassungen sind nachgebaut."""

    def setUp(self):
        super().setUp()
        shutil.copy(os.path.join(ROOT, "run.py"), self.root)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ENERGIE_")}

    def command(self, *args, real=False, deadline=run.CONFIRM_DEADLINE_S):
        if real:
            return [sys.executable, os.path.join(self.root, "run.py"), *args]
        code = FAST_STARTER.format(root=self.root, deadline=deadline)
        return [sys.executable, "-c", code, *args]

    def run_starter(self, *args, **env):
        return subprocess.run(
            self.command(*args),
            check=False,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
        )

    def starts(self):
        path = os.path.join(self.root, "starts.log")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.endswith("\n")]

    def test_version_that_does_not_start_is_replaced_by_the_previous_one(self):
        self.release("0.9.1")
        self.release("0.9.2", BROKEN_APP)
        self.state(current="0.9.2", previous="0.9.1", pending={"attempts": 0})
        result = self.run_starter()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([s["name"] for s in self.starts()], ["0.9.1"])
        self.assertEqual(result.stderr.count("neuer Versuch"), 2)
        self.assertEqual(self.stored()["current"], "0.9.1")
        self.assertIn("0.9.2", self.stored()["failed"])

    def test_crash_of_a_confirmed_version_is_passed_on(self):
        self.release("0.9.1")
        self.state(current="0.9.1")
        self.write("codes", "3")
        self.assertEqual(self.run_starter().returncode, 3)
        self.assertEqual(len(self.starts()), 1)

    def test_restart_codes_carry_the_mdns_counter(self):
        self.release("0.9.1")
        self.state(current="0.9.1")
        self.write("codes", "78 75 75")
        self.assertEqual(self.run_starter().returncode, 0)
        counters = [s["env"].get("ENERGIE_MDNS_RESTARTS") for s in self.starts()]
        self.assertEqual(counters, [None, "3", None, None])

    def test_restart_reads_the_state_again(self):
        source = FAKE_APP.replace(
            "if code ==",
            "if name == '0.9.1':\n"
            "    with open(os.path.join(root, 'state.json'), 'w') as fh:\n"
            "        json.dump({'current': '0.9.2'}, fh)\n"
            "if code ==",
        )
        self.release("0.9.1", source)
        self.release("0.9.2")
        self.state(current="0.9.1")
        self.write("codes", "75")
        self.assertEqual(self.run_starter().returncode, 0)
        self.assertEqual([s["name"] for s in self.starts()], ["0.9.1", "0.9.2"])

    def test_version_gets_the_installation_as_data_folder(self):
        self.release("0.9.1")
        self.run_starter()
        env = self.starts()[0]["env"]
        root = os.path.abspath(self.root)
        self.assertEqual(env["ENERGIE_HOME"], root)
        self.assertEqual(env["ENERGIE_STARTER"], root)
        self.assertEqual(env["ENERGIE_VERSION"], "0.9.1")

    def test_own_data_folder_wins(self):
        self.release("0.9.1")
        self.run_starter(ENERGIE_HOME="anderswo", ENERGIE_VERSION="alt")
        env = self.starts()[0]["env"]
        self.assertEqual(env["ENERGIE_HOME"], "anderswo")
        self.assertEqual(env["ENERGIE_VERSION"], "0.9.1")

    def test_commands_run_once_and_change_nothing(self):
        self.release("0.9.1")
        self.release("0.9.2")
        self.state(current="0.9.2", previous="0.9.1", pending={"attempts": 2})
        before = self.stored()
        self.write("codes", "75")
        result = self.run_starter("--reset-password", "Anna")
        self.assertEqual(result.returncode, 75)
        self.assertEqual(self.stored(), before)
        starts = self.starts()
        self.assertEqual(
            [(s["name"], s["args"]) for s in starts],
            [("0.9.2", ["--reset-password", "Anna"])],
        )

    def test_pidfile_names_the_starter(self):
        self.release("0.9.1")
        pidfile = os.path.join(self.root, "pid")
        process = subprocess.Popen(
            self.command(),
            env={**self.env, "ENERGIE_PIDFILE": pidfile},
            stderr=subprocess.DEVNULL,
        )
        self.assertEqual(process.wait(60), 0)
        with open(pidfile, encoding="utf-8") as fh:
            self.assertEqual(int(fh.read()), process.pid)
        self.assertNotIn("ENERGIE_PIDFILE", self.starts()[0]["env"])

    def test_without_releases_the_app_beside_the_starter(self):
        source = FAKE_APP.replace('os.environ["ENERGIE_STARTER"]', '"."')
        self.write("app.py", source)
        process = subprocess.run(
            self.command(),
            check=False,
            cwd=self.root,
            env={**self.env, "ENERGIE_VERSION": "alt"},
            timeout=60,
            capture_output=True,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        with open(os.path.join(self.root, "starts.log"), encoding="utf-8") as fh:
            env = json.loads(fh.read())["env"]
        self.assertNotIn("ENERGIE_HOME", env)
        self.assertNotIn("ENERGIE_VERSION", env)
        self.assertIn("ENERGIE_STARTER", env)
        self.assertNotIn(b"ohne vollst", process.stderr)

    def test_releases_without_a_complete_one_warn_before_the_app_beside_the_starter(
        self,
    ):
        self.write("app.py", FAKE_APP.replace('os.environ["ENERGIE_STARTER"]', '"."'))
        os.makedirs(os.path.join(self.root, "releases", "0.9.1"))  # unvollständig
        process = subprocess.run(
            self.command(),
            check=False,
            cwd=self.root,
            env=self.env,
            timeout=60,
            capture_output=True,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(
            len(self.starts()), 1, "Die Fassung neben dem Starter startet nicht"
        )
        self.assertIn(
            b"ohne vollst", process.stderr
        )  # Ausgabe in der Codepage der Konsole

    def test_nothing_to_start(self):
        result = self.run_starter()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Keine startbare Fassung", result.stderr)

    def test_a_version_that_hangs_without_confirming_is_replaced(self):
        self.release("0.9.1")
        hanging = FAKE_APP.replace("if code ==", 'code = "wait"\nif code ==')
        self.release("0.9.2", hanging)
        self.state(current="0.9.2", previous="0.9.1", pending={"attempts": 0})
        result = subprocess.run(
            self.command(deadline=5),
            check=False,
            env=self.env,
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            [s["name"] for s in self.starts()], ["0.9.2", "0.9.2", "0.9.1"]
        )
        self.assertEqual(self.stored()["current"], "0.9.1")
        self.assertIn("0.9.2", self.stored()["failed"])
        for started in self.starts():
            self.assert_gone(started["pid"])

    def wait_for_start(self, process):
        deadline = time.monotonic() + 60
        while not self.starts():
            self.assertIsNone(process.poll(), "Starter vorzeitig beendet")
            self.assertLess(time.monotonic(), deadline, "Fassung startet nicht")
            time.sleep(0.05)

    def assert_gone(self, pid):
        """Die Fassung darf den Starter nicht überleben."""
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if not alive(pid):
                return
            time.sleep(0.1)
        os.kill(pid, signal.SIGTERM)
        self.fail("Die Fassung läuft ohne Starter weiter")

    def stop(self, send, **options):
        self.release("0.9.1")
        self.state(current="0.9.1")
        self.write("codes", "wait")
        process = subprocess.Popen(
            self.command(real=True),
            env=self.env,
            stderr=subprocess.DEVNULL,
            **options,
        )
        self.addCleanup(process.kill)
        self.wait_for_start(process)
        self.addCleanup(kill_quietly, self.starts()[0]["pid"])
        sent = time.monotonic()
        send(process)
        code = process.wait(40)
        self.stopped_in = time.monotonic() - sent
        self.assert_gone(self.starts()[0]["pid"])
        return code

    def assert_stopped_by_forwarding(self):
        """Hart beendet der Starter erst nach 2 x STOP_GRACE_S: schneller heißt weitergereicht."""
        self.assertLess(self.stopped_in, 2 * run.STOP_GRACE_S - 5)

    @unittest.skipIf(os.name == "nt", "Signale nur unter POSIX")
    def test_stop_is_passed_on_and_ends_cleanly(self):
        self.assertEqual(self.stop(lambda p: p.send_signal(signal.SIGTERM)), 0)
        self.assertTrue(
            os.path.exists(os.path.join(self.root, "graceful")),
            "Die Fassung hat das Stopp-Signal nicht erhalten (hart beendet)",
        )
        self.assert_stopped_by_forwarding()

    @unittest.skipUnless(os.name == "nt", "Strg+Pause gibt es nur unter Windows")
    def test_ctrl_break_ends_starter_and_version(self):
        code = self.stop(
            lambda p: p.send_signal(signal.CTRL_BREAK_EVENT),
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        self.assertEqual(code, 0)
        self.assert_stopped_by_forwarding()

    @unittest.skipUnless(os.name == "nt", "Job-Objekt nur unter Windows")
    def test_killed_starter_takes_the_version_with_it(self):
        self.stop(lambda p: p.kill())


def kill_quietly(pid):
    """Räumt eine Fassung ab, die ein fehlgeschlagener Test zurückließ."""
    if alive(pid):
        subprocess.run(
            ["taskkill", "/F", "/PID", str(pid)]
            if os.name == "nt"
            else ["kill", "-9", str(pid)],
            check=False,
            capture_output=True,
        )


def alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    listing = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
        check=False,
        capture_output=True,
        text=True,
        errors="replace",
    )
    return f'"{pid}"' in listing.stdout


class StopChild(unittest.TestCase):
    """Nach Strg+C bekommt die Fassung erst Zeit, ein Dienst-Stopp geht sofort weiter."""

    def stop(self, signum, waited):
        supervisor = run.Supervisor("x", [])
        with mock.patch("run.time.monotonic", return_value=100.0):
            supervisor.on_signal(signum)
        child = mock.Mock()
        with mock.patch("run.time.monotonic", return_value=100.0 + waited):
            supervisor.stop_child(child)
        return [c[0] for c in child.method_calls]

    def test_ctrl_c_waits_then_terminates_then_kills(self):
        self.assertEqual(self.stop(signal.SIGINT, 1), [])
        self.assertEqual(self.stop(signal.SIGINT, 11), ["terminate"])
        self.assertEqual(self.stop(signal.SIGINT, 21), ["kill"])

    def test_termination_is_forwarded_at_once(self):
        self.assertEqual(self.stop(signal.SIGTERM, 0), ["terminate"])
        self.assertEqual(self.stop(signal.SIGTERM, 21), ["kill"])

    def test_a_second_signal_does_not_restart_the_grace_time(self):
        supervisor = run.Supervisor("x", [])
        with mock.patch("run.time.monotonic", side_effect=[100.0, 200.0]):
            supervisor.on_signal(signal.SIGINT)
            supervisor.on_signal(signal.SIGINT)
        self.assertEqual(supervisor.stopped_at, 100.0)

    def test_sigint_never_downgrades_a_termination(self):
        supervisor = run.Supervisor("x", [])
        supervisor.on_signal(signal.SIGTERM)
        supervisor.on_signal(signal.SIGINT)
        self.assertEqual(supervisor.stop_signal, signal.SIGTERM)
        later = run.Supervisor("x", [])
        later.on_signal(signal.SIGINT)
        later.on_signal(signal.SIGTERM)
        self.assertEqual(later.stop_signal, signal.SIGTERM)

    def test_terminates_once(self):
        supervisor = run.Supervisor("x", [])
        supervisor.on_signal(signal.SIGTERM)
        child = mock.Mock()
        supervisor.stop_child(child)
        supervisor.stop_child(child)
        child.terminate.assert_called_once_with()


class Decisions(unittest.TestCase):
    """Wann der Starter eine Fassung neu startet und wann er endet."""

    def supervisor(self, *args):
        return run.Supervisor("x", list(args))

    def test_restart_codes_are_75_to_79(self):
        supervisor = self.supervisor()
        got = {code: supervisor.restart_requested(code) for code in (74, 75, 79, 80)}
        self.assertEqual(got, {74: False, 75: True, 79: True, 80: False})
        # 79 trägt den Zähler 4 weiter; 80 ist kein Neustart und ändert ihn nicht
        self.assertEqual(supervisor.env["ENERGIE_MDNS_RESTARTS"], "4")

    def test_only_real_commands_are_commands(self):
        commands = [
            ["--import-ha"],
            ["--import-ha", "--since", "2026-01-01"],
            ["--reset-password", "Anna"],
            ["--reset-password=Anna"],
            ["--reset", "Anna"],  # argparse erlaubt die Kürzung
            ["--r", "Anna"],
            ["--i"],
            ["--import"],
            ["--help"],
            ["-h"],
        ]
        servers = [
            [],
            ["--since", "2026-01-01"],
            ["--ha-db", "x.db"],
            ["--ha"],
            ["--"],
            ["--s"],
        ]
        self.assertEqual(
            [self.supervisor(*a).command for a in commands], [True] * len(commands)
        )
        self.assertEqual(
            [self.supervisor(*a).command for a in servers], [False] * len(servers)
        )

    def test_a_restart_code_of_a_command_is_its_result(self):
        self.assertFalse(self.supervisor("--reset-password", "A").restart_requested(75))

    def test_restart_after_a_short_run_waits(self):
        with mock.patch("run.time.sleep") as sleep:
            self.assertTrue(self.supervisor().start_again("0.9.1", False, 75, 1))
        sleep.assert_called_once_with(run.RETRY_S)

    def test_restart_after_a_healthy_run_does_not_wait(self):
        with mock.patch("run.time.sleep") as sleep:
            self.assertTrue(self.supervisor().start_again("0.9.1", False, 75, 31))
        sleep.assert_not_called()

    def test_clean_end_under_trial_is_the_end(self):
        with mock.patch("run.time.sleep") as sleep:
            self.assertFalse(self.supervisor().start_again("0.9.2", True, 0, 1))
        sleep.assert_not_called()

    def test_crash_under_trial_tries_again_after_a_pause(self):
        with (
            mock.patch("run.time.sleep") as sleep,
            self.assertLogs("starter", "ERROR"),
        ):
            self.assertTrue(self.supervisor().start_again("0.9.2", True, 3, 1))
        sleep.assert_called_once_with(run.RETRY_S)

    def test_crash_without_trial_is_passed_on(self):
        self.assertFalse(self.supervisor().start_again("0.9.1", False, 3, 1))

    def test_launch_failure_counts_as_a_crash(self):
        with (
            mock.patch("run.subprocess.Popen", side_effect=FileNotFoundError("x")),
            self.assertLogs("starter", "ERROR"),
        ):
            self.assertEqual(self.supervisor().launch("0.9.1"), 1)

    def test_pidfile_that_cannot_be_written_stops_the_start(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = os.path.join(folder, "fehlt", "pid")
            with (
                mock.patch.dict(os.environ, {"ENERGIE_PIDFILE": missing}),
                mock.patch("run.kill_with_starter"),
                mock.patch.object(run.Supervisor, "watch_signals"),
                mock.patch.object(run.Supervisor, "launch") as launch,
                self.assertLogs("starter", "ERROR"),
            ):
                self.assertEqual(run.main([], folder), 1)
        launch.assert_not_called()


class Hung:
    """Ende einer Fassung, die der Starter nach Ablauf der Frist beendet hat."""

    def __init__(self, code, stop=False):
        self.code = code
        self.stop = stop  # in der Gnadenfrist kam noch ein Stopp-Signal an


class Running(Installation):
    """`Supervisor.run` mit nachgebautem Start: Zählung und Ende ohne Prozesse."""

    def setUp(self):
        super().setUp()
        self.release("0.9.1")
        self.release("0.9.2")
        self.state(current="0.9.2", previous="0.9.1", pending={"attempts": 0})
        self.seen = []

    def go(self, codes, step, *args, signaled=False):
        """Ergebnis von `run`; `self.seen` hält den Zähler bei jedem Start.

        `signaled`: Das Stopp-Signal erreicht den Starter erst nach dem Ende der Fassung.
        """
        supervisor = run.Supervisor(self.root, list(args))
        self.sleeps = sleeps = mock.Mock(
            side_effect=lambda _s: signaled and supervisor.on_signal(signal.SIGTERM)
        )
        codes = list(codes)

        def launch(name):
            self.seen.append(self.stored().get("pending", {}).get("attempts"))
            code = codes.pop(0)
            if isinstance(code, Hung):
                supervisor.overdue = True
                if code.stop:
                    supervisor.on_signal(signal.SIGTERM)
                self.supervisor = supervisor
                return code.code
            return code

        clock = iter(range(0, 100000, step))
        with (
            mock.patch.object(supervisor, "launch", side_effect=launch),
            mock.patch("run.time.monotonic", side_effect=lambda: next(clock)),
            mock.patch("run.time.sleep", sleeps),
            mock.patch.object(run.LOG, "error"),
        ):
            return supervisor.run()

    def test_deliberate_restart_after_a_healthy_run_is_not_an_attempt(self):
        self.assertEqual(self.go([75, 0], 50), 0)
        self.assertEqual(self.seen, [1, 1])

    def test_endless_self_restarts_are_counted_after_the_limit(self):
        codes = [75] * (run.MAX_FORGIVEN_RESTARTS + 1) + [0]
        self.assertEqual(self.go(codes, 50), 0)
        self.assertEqual(self.seen, [1] * (run.MAX_FORGIVEN_RESTARTS + 1) + [2])

    def test_quick_restarts_stay_counted(self):
        self.assertEqual(self.go([75, 0], 1), 0)
        self.assertEqual(self.seen, [1, 2])

    def test_a_crash_after_a_healthy_run_stays_counted(self):
        self.assertEqual(self.go([3, 0], 50), 0)
        self.assertEqual(self.seen, [1, 2])

    def test_a_stop_after_a_healthy_run_is_not_an_attempt(self):
        self.assertEqual(self.go([-signal.SIGTERM], 50, signaled=True), 0)
        self.assertEqual(self.stored()["pending"]["attempts"], 0)

    def test_a_stop_signal_that_beat_the_starter_is_a_clean_end(self):
        self.assertEqual(self.go([-signal.SIGTERM], 1, signaled=True), 0)
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(
            self.stored()["pending"]["attempts"], 0
        )  # auch nach kurzem Lauf

    def test_ctrl_c_ending_a_trial_version_with_code_0_is_not_an_attempt(self):
        self.assertEqual(self.go([0], 1, signaled=True), 0)
        self.assertEqual(self.stored()["pending"]["attempts"], 0)

    def test_a_trial_version_that_ends_on_its_own_stays_counted(self):
        self.assertEqual(self.go([0], 1), 0)
        self.assertEqual(self.stored()["pending"]["attempts"], 1)

    def test_server_options_without_a_command_are_counted_like_a_start(self):
        self.assertEqual(self.go([3, 0], 50, "--since", "2026-01-01"), 0)
        self.assertEqual(self.seen, [1, 2])

    def test_a_confirmed_clean_end_does_not_wait(self):
        self.state(current="0.9.1")
        self.assertEqual(self.go([0], 1), 0)
        self.sleeps.assert_not_called()

    def test_a_version_ended_by_someone_else_is_not_a_stop(self):
        self.state(current="0.9.1")
        self.assertEqual(self.go([-signal.SIGTERM], 50), 128 + 15)

    def test_someone_elses_signal_is_no_healthy_end_under_trial(self):
        self.assertEqual(self.go([-signal.SIGTERM, 0], 50), 0)
        self.assertEqual(self.seen, [1, 2])

    def test_a_command_killed_by_a_signal_returns_128_plus_signal(self):
        self.assertEqual(self.go([-signal.SIGTERM], 1, "--import-ha"), 128 + 15)
        self.sleeps.assert_not_called()  # kein Warten auf ein Signal, das nur von außen käme

    def test_a_hung_version_is_retried_whatever_its_exit_code(self):
        # sauber beendet, Neustart-Wunsch nach gesundem Lauf, durch das Signal beendet
        for code in (0, run.RESTART_CODE, -signal.SIGTERM):
            with self.subTest(code=code):
                self.state(current="0.9.2", previous="0.9.1", pending={"attempts": 0})
                self.seen = []
                self.assertEqual(self.go([Hung(code), 0], 50), 0)
                self.assertEqual(self.seen, [1, 2])
                # auf ein Stopp-Signal wartet der Starter nur beim zweiten Ende (Code 0)
                waits = int(run.SIGNAL_WAIT_S / run.POLL_S)
                self.assertEqual(self.sleeps.call_count, waits)

    def test_a_stop_after_the_deadline_keeps_the_attempt(self):
        self.assertEqual(self.go([Hung(0, stop=True)], 50), 0)
        self.assertEqual(self.stored()["pending"]["attempts"], 1)

    def test_the_restart_code_of_a_hung_version_carries_nothing(self):
        self.assertEqual(self.go([Hung(run.RESTART_CODE + 3), 0], 50), 0)
        self.assertNotIn(run.RESTARTS_ENV, self.supervisor.env)

    def test_a_version_that_hangs_twice_is_rolled_back(self):
        self.assertEqual(self.go([Hung(0), Hung(0), 0], 50), 0)
        self.assertEqual(self.stored()["current"], "0.9.1")
        self.assertIn("0.9.2", self.stored()["failed"])

    def test_a_killed_version_returns_128_plus_signal(self):
        self.state(current="0.9.1")
        self.assertEqual(self.go([-9], 1), 128 + 9)


class Waiting(unittest.TestCase):
    """`wait` reicht ein Stopp-Signal weiter, solange die Fassung noch läuft."""

    def wait(self, stop_signal):
        supervisor = run.Supervisor("x", [])
        if stop_signal:
            supervisor.on_signal(stop_signal)
        child = mock.Mock()
        child.wait.side_effect = [subprocess.TimeoutExpired("app", 1), 0]
        self.assertEqual(supervisor.wait(child), 0)
        return child.terminate.called

    def test_only_a_stop_signal_ends_the_version(self):
        self.assertTrue(self.wait(signal.SIGTERM))
        self.assertFalse(self.wait(None))


class Deadline(Installation):
    """Eine Fassung unter Bewährung, die sich nicht bestätigt, wird nach der Frist beendet."""

    def setUp(self):
        super().setUp()
        self.state(current="0.9.2", previous="0.9.1", pending={"attempts": 1})

    def wait(self, polls, trial="0.9.2", supervisor=None, grace=1):
        """Aufrufe am Kind nach `polls` Wartetakten.

        Frist 2 Takte, Gnadenfrist `grace` Takte, neuer Blick nach 2 Takten.
        """
        supervisor = supervisor or run.Supervisor(self.root, [])
        supervisor.trial, supervisor.overdue = trial, False
        child = mock.Mock()
        timeout = subprocess.TimeoutExpired("app", 1)
        child.wait.side_effect = [timeout] * polls + [0]
        with (
            mock.patch("run.CONFIRM_DEADLINE_S", 2 * run.POLL_S),
            mock.patch("run.STOP_GRACE_S", grace * run.POLL_S),
            mock.patch("run.RECHECK_S", 2 * run.POLL_S),
            mock.patch.object(run.LOG, "error") as self.errors,
            mock.patch.object(run.LOG, "warning") as self.warnings,
        ):
            self.assertEqual(supervisor.wait(child), 0)
        self.supervisor = supervisor
        return [c[0] for c in child.method_calls if c[0] != "wait"]

    def test_terminates_at_the_deadline_and_kills_after_the_grace_time(self):
        self.assertEqual(self.wait(1), [])
        self.assertEqual(self.wait(2), ["terminate"])
        self.assertEqual(self.errors.call_args.args[1], "0.9.2")
        self.assertEqual(self.wait(6), ["terminate", "kill"])
        self.assertTrue(self.supervisor.overdue)
        self.assertEqual(self.errors.call_count, 2)  # Beenden und hartes Beenden

    def test_an_unreadable_state_is_asked_again(self):
        unreadable = [{}, run.read_state(self.root)]
        with mock.patch("run.read_state", side_effect=unreadable):
            self.assertEqual(self.wait(3), [])
        self.warnings.assert_called_once()
        with mock.patch("run.read_state", side_effect=unreadable):
            self.assertEqual(self.wait(4), ["terminate"])
        # die Gnadenfrist zählt ab dem späteren Blick, nicht ab der ersten Frist
        for polls, calls in ((5, ["terminate"]), (6, ["terminate", "kill"])):
            with mock.patch("run.read_state", side_effect=unreadable):
                self.assertEqual(self.wait(polls, grace=2), calls)

    def test_a_stop_signal_replaces_the_deadline(self):
        supervisor = run.Supervisor(self.root, [])
        supervisor.on_signal(signal.SIGTERM)
        with mock.patch.object(supervisor, "stop_child"):
            self.assertEqual(self.wait(6, supervisor=supervisor), [])
        self.assertFalse(supervisor.overdue)

    def test_every_start_gets_the_whole_time(self):
        supervisor = run.Supervisor(self.root, [])
        self.assertEqual(self.wait(6, supervisor=supervisor), ["terminate", "kill"])
        self.assertEqual(self.wait(1, supervisor=supervisor), [])
        self.assertEqual(self.wait(2, supervisor=supervisor), ["terminate"])

    def test_a_confirmed_version_is_left_alone(self):
        self.state(current="0.9.2", previous="0.9.1", pending=None)
        with mock.patch("run.read_state", wraps=run.read_state) as read:
            self.assertEqual(self.wait(6), [])
        read.assert_called_once_with(self.root)
        self.assertFalse(self.supervisor.overdue)

    def test_a_version_that_is_no_longer_current_is_left_alone(self):
        self.state(current="0.9.1", pending={"attempts": 0})
        self.assertEqual(self.wait(6), [])
        self.warnings.assert_called_once()

    def test_no_deadline_without_trial(self):
        self.assertEqual(self.wait(6, trial=None), [])

    def test_the_trial_is_set_only_for_a_counted_start(self):
        self.release("0.9.1")
        self.release("0.9.2")
        self.state(current="0.9.2", previous="0.9.1", pending={"attempts": 0})
        seen = []
        supervisor = run.Supervisor(self.root, [])

        def launch(name):
            seen.append(supervisor.trial)
            return 3 if len(seen) == 1 else 0

        with (
            mock.patch.object(supervisor, "launch", side_effect=launch),
            mock.patch("run.time.sleep"),
            mock.patch.object(run.LOG, "error"),
        ):
            supervisor.run()
            self.state(current="0.9.1")
            supervisor.run()
        self.assertEqual(seen, ["0.9.2", "0.9.2", None])


class AppUnderStarter(unittest.TestCase):
    """`app.respawn` endet unter dem Starter mit dem Code, den `run.py` versteht."""

    def exit_code(self, restarts):
        env = {**os.environ, "ENERGIE_STARTER": ROOT}
        env.pop("ENERGIE_MDNS_RESTARTS", None)
        if restarts is not None:
            env["ENERGIE_MDNS_RESTARTS"] = restarts
        return subprocess.run(
            [sys.executable, "-c", "import app; app.respawn()"],
            check=False,
            cwd=ROOT,
            env=env,
            timeout=60,
        ).returncode

    def test_exit_code_carries_the_counter(self):
        cases = {None: 75, "3": 78, "9": 79, "x": 75, "-2": 75}
        self.assertEqual({k: self.exit_code(k) for k in cases}, cases)

    def test_protocol_is_the_same_on_both_sides(self):
        names = ("STARTER_ENV", "HOME_ENV", "RESTART_CODE", "MAX_CARRIED_RESTARTS")
        self.assertEqual(
            [getattr(app, n) for n in names], [getattr(run, n) for n in names]
        )
        self.assertEqual(run.RESTARTS_ENV, mdns.RESTARTS_ENV)
        # der Zähler läuft bis MAX_RESTARTS + 1 („nicht mehr neu starten“)
        self.assertEqual(run.MAX_CARRIED_RESTARTS, mdns.MAX_RESTARTS + 1)
        self.assertEqual(run.MAX_START_ATTEMPTS, updater.MAX_START_ATTEMPTS)

    def test_update_leaves_the_starter_files_alone(self):
        mine = [run.RELEASES_NAME, run.STATE_NAME]
        mine += [f"{run.STATE_NAME}.tmp", f"{run.STATE_NAME}.corrupt"]
        with tempfile.TemporaryDirectory() as folder:
            for name in [*mine, "app.py", "andere.py"]:
                os.mkdir(os.path.join(folder, name))  # Art egal: gezählt wird der Name
            managed = updater._managed(folder)
        self.assertEqual(managed & set(mine), set())
        self.assertIn(
            "app.py", managed
        )  # das Programm selbst bleibt Sache des Updaters


if __name__ == "__main__":
    unittest.main()
