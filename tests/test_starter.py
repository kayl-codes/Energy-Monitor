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

    def test_broken_json_is_reported(self):
        self.write("state.json", "{")
        with self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.read_state(self.root), {})

    def test_other_json_types_are_reported(self):
        self.write("state.json", "[1]")
        with self.assertLogs("starter", "ERROR"):
            self.assertEqual(run.read_state(self.root), {})

    def test_failed_write_keeps_the_old_file(self):
        self.state(current="0.9.1")
        belegt = PermissionError("belegt")
        with (
            mock.patch("run.os.replace", side_effect=belegt),
            self.assertLogs("starter", "ERROR"),
        ):
            self.assertFalse(run.write_state(self.root, {"current": "0.9.2"}))
        self.assertEqual(self.stored(), {"current": "0.9.1"})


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

    def test_without_previous_there_is_no_way_back(self):
        self.state(current="0.9.2", previous="0.9.0", pending={"attempts": 9})
        before = self.stored()
        with self.assertLogs("starter", "WARNING"):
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


class Processes(Installation):
    """`run.py` als echter Prozess, die Fassungen sind nachgebaut."""

    def setUp(self):
        super().setUp()
        shutil.copy(os.path.join(ROOT, "run.py"), self.root)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ENERGIE_")}

    def command(self, *args):
        return [sys.executable, os.path.join(self.root, "run.py"), *args]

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

    def test_nothing_to_start(self):
        result = self.run_starter()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Keine startbare Fassung", result.stderr)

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
            self.command(), env=self.env, stderr=subprocess.DEVNULL, **options
        )
        self.addCleanup(process.kill)
        self.wait_for_start(process)
        send(process)
        code = process.wait(40)
        self.assert_gone(self.starts()[0]["pid"])
        return code

    @unittest.skipIf(os.name == "nt", "Signale nur unter POSIX")
    def test_stop_is_passed_on_and_ends_cleanly(self):
        self.assertEqual(self.stop(lambda p: p.send_signal(signal.SIGTERM)), 0)

    @unittest.skipUnless(os.name == "nt", "Strg+Pause gibt es nur unter Windows")
    def test_ctrl_break_ends_starter_and_version(self):
        code = self.stop(
            lambda p: p.send_signal(signal.CTRL_BREAK_EVENT),
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        self.assertEqual(code, 0)

    @unittest.skipUnless(os.name == "nt", "Job-Objekt nur unter Windows")
    def test_killed_starter_takes_the_version_with_it(self):
        self.stop(lambda p: p.kill())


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
        self.assertLessEqual({run.STATE_NAME, run.RELEASES_NAME}, updater.KEEP)


if __name__ == "__main__":
    unittest.main()
