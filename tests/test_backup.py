import os
import sqlite3
import tempfile
import time
import unittest
import unittest.mock

from energie.backup import BackupManager, clean_settings
from energie.store import Store

CHANNELS = [{"key": "c01", "name": "Kreis", "kind": "circuit", "phase": "L1"}]


def local_ts(year, month, day, hour=0, minute=0):
    return time.mktime((year, month, day, hour, minute, 0, 0, 0, -1))


class FakeNotifier:
    def __init__(self):
        self.sent = []

    def notify(self, title, message, **_options):
        self.sent.append((title, message))


class BeforeUpdateTest(unittest.TestCase):
    """Die Sicherung vor einem Update darf die tägliche nicht für erledigt erklären."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(os.path.join(folder.name, "live.db"), CHANNELS, 0.3)
        self.addCleanup(self.store._db.close)
        self.manager = BackupManager(self.store, os.path.join(folder.name, "sicher"))

    def state(self):
        return self.store.json_setting("backup_state", {})

    def names(self):
        return sorted(os.listdir(self.manager.directory))

    def test_it_writes_a_file_but_not_the_state(self):
        info = self.manager.run_before_update()
        self.assertTrue(info["name"].startswith("energie-update-"))
        self.assertEqual(self.names(), [info["name"]])
        self.assertEqual(self.state(), {})

    def test_it_does_not_push_out_a_daily_backup(self):
        self.manager.save({"keep": 1})
        daily = self.manager.run(local_ts(2026, 12, 1, 3))["name"]
        before = self.manager.run_before_update()["name"]
        self.assertEqual(self.names(), sorted([daily, before]))
        later = self.manager.run(local_ts(2026, 12, 2, 3))["name"]
        self.assertEqual(self.names(), sorted([later, before]))

    def test_its_rotation_leaves_the_daily_backups_alone(self):
        daily = [
            self.manager.run(local_ts(2026, 12, d, 3))["name"] for d in range(1, 6)
        ]
        for day in range(6, 10):
            self.manager.run(local_ts(2026, 12, day, 3), record=False)
        updates = [f"energie-update-2026120{d}-030000.db" for d in (7, 8, 9)]
        self.assertEqual(self.names(), sorted(daily + updates))

    def test_a_clock_set_back_does_not_delete_the_backup_just_written(self):
        for day in (7, 8, 9):
            self.manager.run(local_ts(2026, 12, day, 3), record=False)
        self.manager.run(local_ts(2026, 12, 1, 3), record=False)
        self.assertEqual(
            self.names(), [f"energie-update-2026120{d}-030000.db" for d in (1, 8, 9)]
        )

    def test_only_the_newest_three_are_kept(self):
        for day in (1, 2, 3, 4):
            self.manager.run(local_ts(2026, 12, day, 3), record=False)
        self.assertEqual(
            self.names(), [f"energie-update-2026120{d}-030000.db" for d in (2, 3, 4)]
        )

    def test_a_failure_leaves_the_state_of_the_daily_backup(self):
        before = {"ts": 1.0, "ok": True}
        self.store.set_json_setting("backup_state", before)
        with (
            unittest.mock.patch.object(
                self.manager, "_create", side_effect=OSError("Platte voll")
            ),
            self.assertRaises(OSError),
        ):
            self.manager.run_before_update()
        self.assertEqual(self.state(), before)


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"), CHANNELS, 0.3)
        self.dir = os.path.join(self.tmp.name, "backups")
        self.notifier = FakeNotifier()
        self.manager = BackupManager(self.store, self.dir, self.notifier)

    def tearDown(self):
        self.store._db.close()
        self.tmp.cleanup()

    def test_backup_is_a_consistent_copy_with_the_data(self):
        self.store.set_setting("probe", "wert")
        info = self.manager.run(local_ts(2026, 12, 1, 3))
        self.assertEqual(info["name"], "energie-20261201-030000.db")
        copy = sqlite3.connect(os.path.join(self.dir, info["name"]))
        try:
            row = copy.execute(
                "SELECT value FROM setting WHERE key = 'probe'"
            ).fetchone()
        finally:
            copy.close()
        self.assertEqual(row, ("wert",))
        self.assertEqual(os.listdir(self.dir), [info["name"]])  # keine .part-Reste

    def test_only_newest_copies_are_kept(self):
        self.manager.save({"keep": 2})
        for day in (1, 2, 3):
            self.manager.run(local_ts(2026, 12, day, 3))
        names = [f["name"] for f in self.manager.files()]
        self.assertEqual(
            names, ["energie-20261203-030000.db", "energie-20261202-030000.db"]
        )

    def test_foreign_files_are_never_deleted(self):
        os.makedirs(self.dir)
        other = os.path.join(self.dir, "wichtig.db")
        open(other, "w").close()
        self.manager.save({"keep": 1})
        for day in (1, 2):
            self.manager.run(local_ts(2026, 12, day, 3))
        self.assertTrue(os.path.exists(other))

    def test_due_once_per_day_after_the_set_time(self):
        self.assertFalse(self.manager.due(local_ts(2026, 12, 1, 2, 59)))
        self.assertTrue(self.manager.due(local_ts(2026, 12, 1, 3, 0)))
        self.manager.tick(local_ts(2026, 12, 1, 3, 0))
        self.assertFalse(self.manager.due(local_ts(2026, 12, 1, 18)))
        self.assertTrue(self.manager.due(local_ts(2026, 12, 2, 3, 1)))

    def test_late_start_still_runs_and_disabled_does_not(self):
        self.assertTrue(self.manager.due(local_ts(2026, 12, 1, 22)))
        self.manager.save({"enabled": False})
        self.assertFalse(self.manager.due(local_ts(2026, 12, 1, 22)))

    def test_failure_is_reported_once_and_remembered(self):
        blocker = os.path.join(self.tmp.name, "datei")
        open(blocker, "w").close()
        broken = BackupManager(self.store, os.path.join(blocker, "x"), self.notifier)
        now = local_ts(2026, 12, 1, 4)
        with self.assertLogs("energie", "ERROR") as logs:
            broken.tick(now)
        self.assertIn("Backup fehlgeschlagen", logs.output[0])
        self.assertIsNotNone(logs.records[0].exc_info)  # mit Traceback
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertEqual(self.notifier.sent[0][0], "Backup fehlgeschlagen")
        self.assertFalse(broken.status()["last"]["ok"])
        broken.tick(now + 60)  # heute nicht noch einmal versuchen
        self.assertEqual(len(self.notifier.sent), 1)

    def test_custom_folder_is_used_and_created(self):
        target = os.path.join(self.tmp.name, "netz", "energie")
        self.manager.save({"dir": target})
        info = self.manager.run(local_ts(2026, 12, 1, 3))
        self.assertTrue(os.path.exists(os.path.join(target, info["name"])))
        self.assertFalse(os.path.exists(self.dir))  # Standardordner bleibt unberührt
        self.assertEqual(self.manager.status()["directory"], target)

    def test_empty_folder_setting_falls_back_to_default(self):
        self.manager.save({"dir": os.path.join(self.tmp.name, "x")})
        self.manager.save({"dir": ""})
        self.assertEqual(self.manager.directory, self.dir)

    def test_folder_must_be_absolute_and_writable(self):
        with self.assertRaises(ValueError):
            self.manager.save({"dir": "relativ/ordner"})
        blocker = os.path.join(self.tmp.name, "datei")
        open(blocker, "w").close()
        target = os.path.join(blocker, "sub")
        with self.assertRaises(ValueError):
            self.manager.save({"dir": target})
        self.assertEqual(self.manager.settings()["dir"], "")  # nichts gespeichert

    def test_folder_that_takes_no_data_is_rejected(self):
        target = os.path.join(self.tmp.name, "voll")
        probe = unittest.mock.MagicMock()
        probe.__enter__.return_value.write.side_effect = OSError("Platte voll")
        patched = unittest.mock.patch("tempfile.NamedTemporaryFile", return_value=probe)
        with patched, self.assertRaises(ValueError):
            self.manager.save({"dir": target})
        self.assertEqual(self.manager.settings()["dir"], "")

    def test_no_partial_file_is_left_when_the_copy_to_the_target_fails(self):
        target = os.path.join(self.tmp.name, "ziel")
        self.manager.save({"dir": target})
        broken = unittest.mock.patch("shutil.copyfile", side_effect=OSError("Netz weg"))
        due = local_ts(2026, 12, 1, 3)
        with broken, self.assertRaises(OSError):
            self.manager.run(due)
        self.assertEqual(os.listdir(target), [])

    def test_settings_are_validated(self):
        self.assertEqual(clean_settings({})["keep"], 14)
        for bad in ({"time": "25:00"}, {"keep": "0"}, {"keep": "x"}, {"keep": "999"}):
            with self.assertRaises(ValueError):
                clean_settings(bad)


if __name__ == "__main__":
    unittest.main()
