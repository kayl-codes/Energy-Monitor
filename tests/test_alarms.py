import os
import sqlite3
import tempfile
import unittest

from energie.alarms import AlarmMonitor, clean_delay
from energie.store import Store

CHANNELS = [
    {"key": "c01", "name": "Herd", "kind": "circuit", "phase": "L1"},
    {"key": "c02", "name": "Ofen", "kind": "circuit", "phase": "L2"},
]


class AlarmTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "t.db")
        self.store = Store(self.path, CHANNELS, 0.3)
        self.store.set_json_setting(
            "alarm", {"delay_s": 0}
        )  # sofort, wie vor der Verzögerung
        self.monitor = AlarmMonitor(self.store)

    def tearDown(self):
        self.store._db.close()
        self.tmp.cleanup()

    def set_channel_alarm(self, key, watts):
        self.store.update_channel(key, key, "L1", None, watts)
        self.monitor.invalidate()

    def test_one_alarm_per_exceedance_with_max(self):
        self.set_channel_alarm("c01", 1000.0)
        for t, w in (
            (0, 500),
            (5, 1200),
            (10, 1800),
            (15, 1100),
            (20, 1000),
            (25, 1300),
        ):
            self.monitor.check({"c01": float(w)}, t)
        first, second = sorted(self.store.alarms(), key=lambda a: a["start_ts"])
        self.assertEqual(
            (first["start_ts"], first["value"], first["max_value"], first["max_ts"]),
            (5, 1200.0, 1800.0, 10),
        )
        self.assertEqual(
            first["end_ts"], 20
        )  # gleich der Schwelle = nicht mehr darüber
        self.assertEqual((second["start_ts"], second["end_ts"]), (25, None))
        self.assertEqual(first["name"], "c01")
        self.assertEqual(first["threshold"], 1000.0)

    def test_missing_value_keeps_state(self):
        self.set_channel_alarm("c01", 100.0)
        self.monitor.check({"c01": 150.0}, 0)
        self.monitor.check({}, 5)
        self.assertEqual(len(self.store.alarms(active_only=True)), 1)

    def test_group_uses_sum_of_members(self):
        gid = self.store.write_group(None, "Küche", ["c01", "c02"], 2000.0)
        self.monitor.invalidate()
        self.monitor.check({"c01": 1200.0, "c02": 900.0}, 0)
        (alarm,) = self.store.alarms()
        self.assertEqual(
            (alarm["kind"], alarm["ref"], alarm["value"]), ("group", str(gid), 2100.0)
        )

    def test_removed_threshold_closes_running_alarm(self):
        self.set_channel_alarm("c01", 100.0)
        self.monitor.check({"c01": 150.0}, 0)
        self.set_channel_alarm("c01", None)
        self.monitor.check({"c01": 150.0}, 5)
        (alarm,) = self.store.alarms()
        self.assertEqual(alarm["end_ts"], 5)

    def test_restart_continues_running_alarm(self):
        self.set_channel_alarm("c01", 100.0)
        self.monitor.check({"c01": 150.0}, 0)
        restarted = AlarmMonitor(self.store)
        restarted.check({"c01": 170.0}, 5)
        restarted.check({"c01": 50.0}, 10)
        (alarm,) = self.store.alarms()
        self.assertEqual((alarm["max_value"], alarm["end_ts"]), (170.0, 10))

    def test_clear_keeps_running(self):
        self.set_channel_alarm("c01", 100.0)
        self.monitor.check({"c01": 150.0}, 0)
        self.monitor.check({"c01": 50.0}, 5)
        self.monitor.check({"c01": 150.0}, 10)
        self.assertEqual(self.store.delete_closed_alarms(), 1)
        self.assertEqual([a["end_ts"] for a in self.store.alarms()], [None])


class DelayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"), CHANNELS, 0.3)
        self.store.update_channel("c01", "Herd", "L1", None, 1000.0)
        self.opened, self.closed = [], []
        self.monitor = AlarmMonitor(self.store)
        self.monitor.on_open = lambda *args: self.opened.append(args)
        self.monitor.on_close = lambda *args: self.closed.append(args)

    def tearDown(self):
        self.store._db.close()
        self.tmp.cleanup()

    def run_values(self, steps):
        for t, w in steps:
            self.monitor.check({"c01": float(w)}, t)

    def test_default_is_60_seconds(self):
        self.assertEqual(self.monitor.delay_s(), 60)

    def test_short_spike_makes_no_alarm(self):
        self.run_values([(0, 1500), (30, 1600), (45, 900), (100, 1500), (130, 800)])
        self.assertEqual((self.store.alarms(), self.opened, self.closed), ([], [], []))

    def test_alarm_after_delay_starts_at_first_exceedance(self):
        self.run_values([(0, 1200), (30, 1800), (60, 1300)])
        (alarm,) = self.store.alarms()
        self.assertEqual((alarm["start_ts"], alarm["value"]), (0, 1200.0))
        self.assertEqual(
            alarm["max_value"], 1800.0
        )  # Höchstwert der Wartezeit zählt mit
        self.assertEqual(self.opened, [("Herd", 1300.0, 1000.0, ("channel", "c01", 1))])

    def test_dip_below_threshold_restarts_the_wait(self):
        self.run_values([(0, 1200), (40, 900), (50, 1200), (100, 1200)])
        self.assertEqual(self.opened, [])
        self.run_values([(110, 1200)])
        self.assertEqual(len(self.opened), 1)

    def test_clear_gets_key_and_duration_from_first_exceedance(self):
        self.run_values([(0, 1200), (60, 1500), (150, 900)])
        self.assertEqual(
            self.closed, [("Herd", 1000.0, 1500.0, 150, ("channel", "c01", 1))]
        )

    def test_delay_setting_is_validated(self):
        self.assertEqual(clean_delay("90"), 90)
        for bad in ("-1", "x", "99999"):
            with self.assertRaises(ValueError):
                clean_delay(bad)


class MigrationTest(unittest.TestCase):
    def test_old_database_gets_alarm_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            db = sqlite3.connect(path)
            db.executescript(
                "CREATE TABLE channel (key TEXT PRIMARY KEY, name TEXT NOT NULL, "
                "phase TEXT NOT NULL DEFAULT '', price REAL);"
                "CREATE TABLE grp (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL);"
                "INSERT INTO grp(name) VALUES ('Alt');"
            )
            db.commit()
            db.close()
            store = Store(path, CHANNELS, 0.3)
            try:
                self.assertEqual(store.groups()[0]["alarm_w"], None)
                self.assertEqual(store.channels()[0]["alarm_w"], None)
            finally:
                store._db.close()


if __name__ == "__main__":
    unittest.main()
