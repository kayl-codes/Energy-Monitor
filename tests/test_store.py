import os
import tempfile
import unittest

from energie import periods
from energie.analysis import bucket_values, sum_series
from energie.collector import Collector
from energie.flows import MAINS_SUB, empty_sources
from energie.store import Store

CHANNELS = [{"key": "c01", "name": "Kreis", "kind": "circuit", "phase": "L1"}]


class FakeReader:
    def __init__(self, watts):
        self.watts = watts

    def read(self, channels, _now):
        return {c["key"]: self.watts for c in channels}


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"), CHANNELS, 0.3)

    def tearDown(self):
        self.store._db.close()
        self.tmp.cleanup()

    def test_hourly_fallback_after_purge(self):
        self.store.write_samples(3600, [("c01", 100.0, None)], hourly=True)
        self.store.write_samples(3660, [("c01", 101.0, None)])
        self.store.write_samples(7200, [("c01", 200.0, None)], hourly=True)
        self.store.purge_minutes(10_000)
        self.assertEqual(self.store.energy_at("c01", 7000), 100.0)
        self.assertEqual(self.store.energy_at("c01", 7200), 200.0)

    def test_backfill_keeps_full_hours_written_without_flag(self):
        self.store.write_samples(3600, [("c01", 50.0, None)])
        self.store.purge_minutes(10_000)
        self.assertEqual(self.store.energy_at("c01", 5000), 50.0)

    def test_has_minutes_ignores_hour_table(self):
        self.store.insert_hours("c01", [(3600, 1.0)])
        self.assertFalse(self.store.has_minutes(0, 7200))
        self.store.write_samples(3660, [("c01", 2.0, None)])
        self.assertTrue(self.store.has_minutes(0, 7200))
        self.assertFalse(
            self.store.has_minutes(3660, 7200)
        )  # untere Grenze zählt nicht

    def test_soc_day_keeps_highest_value(self):
        for pct in (40.0, 85.5, 60.0):
            self.store.write_soc_max("2026-11-29", pct)
        self.store.write_soc_max("2026-11-30", 20.0)
        self.assertEqual(self.store.soc_days("2026-11-29", "2026-11-29"), [85.5])
        self.assertEqual(self.store.soc_days("2026-11-01", "2026-11-30"), [85.5, 20.0])
        self.assertEqual(self.store.soc_days("2026-12-01", "2026-12-31"), [])

    def test_energy_at_strict_before_first(self):
        self.store.write_samples(3600, [("c01", 50.0, None)])
        self.assertIsNone(self.store.energy_at("c01", 100, strict=True))
        self.assertEqual(self.store.energy_at("c01", 100), 50.0)

    def test_series_sums_to_total(self):
        for i in range(25):
            self.store.write_samples(i * 900, [("c01", i * 10.0, None)])
        boundaries = [i * 900 for i in range(0, 25, 4)]
        energies = self.store.energy_series("c01", boundaries, hourly=False)
        values = bucket_values(energies, boundaries, 10**9, None, "kWh")
        self.assertAlmostEqual(sum(values), (240.0 - 0.0) / 1000)

    def test_series_before_first_record_is_none(self):
        self.store.write_samples(2000, [("c01", 10.0, None)])
        self.store.write_samples(3600, [("c01", 30.0, None)])
        energies = self.store.energy_series("c01", [0, 1000, 3600], hourly=False)
        self.assertEqual(energies, [None, 10.0, 30.0])

    def test_ui_roundtrip(self):
        self.store.set_ui({"visible": {"c01": 0}})
        self.assertEqual(self.store.ui(), {"visible": {"c01": 0}})


class BucketValuesTest(unittest.TestCase):
    def test_power_and_future(self):
        values = bucket_values([0.0, 250.0, None], [0, 900, 1800], 900, 250.0, "W")
        self.assertAlmostEqual(values[0], 1000.0)
        self.assertIsNone(values[1])

    def test_running_bucket_uses_live(self):
        values = bucket_values([0.0, None], [0, 3600], 1800, 500.0, "kWh")
        self.assertAlmostEqual(values[0], 0.5)

    def test_sum_series_ignores_missing(self):
        self.assertEqual(sum_series([[1, None, None], [2, 3, None]]), [3, 3, None])


class CollectorTest(unittest.TestCase):
    def test_integrates_and_writes_hourly(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(os.path.join(tmp, "c.db"), CHANNELS, 0.3)
            col = Collector(store, FakeReader(3600.0), CHANNELS, 5)
            col.tick(3600.0)
            col.tick(3630.0)
            col.tick(3660.0)
            energy, live = col.snapshot()
            self.assertAlmostEqual(energy["c01"], 60.0)
            self.assertEqual(live["c01"], 3600.0)
            self.assertIsNotNone(store.energy_at("c01", 3600, strict=True))
            store.purge_minutes(10**9)
            self.assertEqual(store.energy_at("c01", 3600, strict=True), 0.0)
            store._db.close()

    def test_remembers_highest_charge_level_of_the_day(self):
        class SocReader(FakeReader):
            level = 0.0

            def read_entities(self, entities, _now):
                return {e: self.level for e in entities}

        start = 1_764_000_000.0  # volle Minute
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(os.path.join(tmp, "c.db"), CHANNELS, 0.3)
            reader = SocReader(0.0)
            col = Collector(store, reader, CHANNELS, 5)
            col.configure(
                empty_sources()
                | {"soc": {"entities": ["sensor.soc"], "invert": False}},
                MAINS_SUB,
            )
            for offset, level in ((0, 50.0), (5, 80.0), (10, 70.0), (60, 60.0)):
                reader.level = level
                col.tick(start + offset)
            day = periods.iso_day(start)
            self.assertEqual(store.soc_days(day, day), [80.0])
            store._db.close()


if __name__ == "__main__":
    unittest.main()
