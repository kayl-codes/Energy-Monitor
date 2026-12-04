import os
import shutil
import sqlite3
import tempfile
import unittest

from energie.ha_import import (
    chain_back,
    hourly_wh,
    open_statistics,
    parse_means,
    run_import,
    soc_day_peaks,
)
from energie.periods import iso_day
from energie.store import Store

H = 3600
T0 = 1_700_000_000 // H * H  # volle Stunde
CHANNELS = [
    {"key": "main_l1", "entity": "sensor.l1", "name": "L1", "kind": "main"},
    {"key": "c01", "entity": "sensor.c1", "name": "K1", "kind": "circuit"},
]
SOURCES = {
    "grid": {"entities": ["sensor.grid"], "invert": True},
    "pv": {"entities": ["sensor.pv"], "invert": False},
    "battery": {"entities": [], "invert": False},
    "soc": {"entities": [], "invert": False},
}


class ChainBackTest(unittest.TestCase):
    def test_aligned_anchor(self):
        hours = {T0: 100.0, T0 + H: 200.0}
        rows = chain_back(hours, T0 + 2 * H, 1000.0)
        # Stand am Ende von T0 + H = 1000; davor je die Stunde abziehen
        self.assertEqual(rows, [(T0, 700.0), (T0 + H, 800.0)])

    def test_partial_hour_before_anchor(self):
        # erster eigener Stand 15 Minuten nach T0 + H: ein Viertel der Stunde zählt
        hours = {T0: 100.0, T0 + H: 400.0}
        rows = chain_back(hours, T0 + H + 900, 0.0)
        self.assertEqual(rows, [(T0, -200.0), (T0 + H, -100.0)])

    def test_gap_counts_zero_and_later_hours_ignored(self):
        hours = {T0: 50.0, T0 + 2 * H: 70.0, T0 + 5 * H: 999.0}
        rows = chain_back(hours, T0 + 3 * H, 0.0)
        self.assertEqual(rows, [(T0, -120.0), (T0 + H, -70.0), (T0 + 2 * H, -70.0)])

    def test_nothing_before_anchor(self):
        self.assertEqual(chain_back({T0 + H: 5.0}, T0 + H, 0.0), [])


class HourlyWhTest(unittest.TestCase):
    def test_split_by_sign_like_collector(self):
        means = {
            T0: {
                "sensor.l1": 300.0,
                "sensor.c1": 120.0,
                "sensor.grid": 250.0,
                "sensor.pv": 900.0,
            }
        }
        out = hourly_wh(CHANNELS, SOURCES, "sub", means)
        self.assertEqual(out["main_l1"], {T0: 300.0})
        self.assertEqual(out["c01"], {T0: 120.0})
        # Netz invertiert: +250 W am Zähler = Einspeisung
        self.assertEqual(out["grid_import"], {T0: 0.0})
        self.assertEqual(out["grid_export"], {T0: 250.0})
        self.assertEqual(out["pv"], {T0: 900.0})
        self.assertNotIn("bat_charge", out)

    def test_missing_source_hour_skipped(self):
        out = hourly_wh(
            CHANNELS, SOURCES, "sub", {T0: {"sensor.l1": 10.0, "sensor.c1": 5.0}}
        )
        self.assertNotIn("grid_import", out)
        self.assertNotIn("pv", out)

    def test_grid_from_mains(self):
        sources = SOURCES | {"grid": {"entities": [], "invert": False}}
        out = hourly_wh(
            CHANNELS, sources, "grid", {T0: {"sensor.l1": -400.0, "sensor.c1": 0.0}}
        )
        self.assertEqual(out["grid_export"], {T0: 400.0})


class ParseMeansTest(unittest.TestCase):
    def test_millis_and_iso(self):
        result = {
            "sensor.a": [
                {"start": T0 * 1000, "mean": 5},
                {"start": (T0 + H) * 1000, "mean": None},
            ],
            "sensor.b": [{"start": "2023-11-15T00:00:00+00:00", "mean": 7.5}],
        }
        out = parse_means(result)
        self.assertEqual(out, {T0: {"sensor.a": 5.0}, T0 + 2 * H: {"sensor.b": 7.5}})


class FakeStats:
    def __init__(self, means, peaks=None):
        self.means = means
        self.peaks = peaks or {}
        self.closed = False

    def hourly_means(self, _entities, start, end):
        return {h: v for h, v in self.means.items() if start <= h < end}

    def hourly_max(self, _entity, start, end):
        return {h: v for h, v in self.peaks.items() if start <= h < end}

    def close(self):
        self.closed = True


class RunImportTest(unittest.TestCase):
    def setUp(self):
        # eigener Ordner, damit auch die Sicherungskopie des Imports aufgeräumt wird
        self.folder = tempfile.mkdtemp()
        self.path = os.path.join(self.folder, "test.db")
        self.store = Store(self.path, CHANNELS, 0.30)
        self.cfg = {
            "channels": CHANNELS,
            "ha_token": "x",
            "ha_token_env": "HA_TOKEN",
            "ha_url": "http://ha",
            "db_path": self.path,
        }

    def tearDown(self):
        self.store._db.close()
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_import_joins_own_data_seamlessly(self):
        start = T0 + 3 * H
        self.store.write_samples(
            start, [("c01", 5000.0, 100.0), ("main_l1", 9000.0, 300.0)]
        )
        self.store.write_samples(
            start + 60, [("c01", 5001.0, 100.0), ("main_l1", 9005.0, 300.0)]
        )
        means = {T0 + i * H: {"sensor.c1": 100.0, "sensor.l1": 200.0} for i in range(5)}
        fake = FakeStats(means)
        self.store.add_account("Chef", "admin", "pw", start)
        self.store.add_session("s1", "Chef", start + 10**9)
        summary = run_import(self.store, self.cfg, fake, since=T0)
        # die Sicherung davor: mit den eigenen Ständen, ohne Sitzungen und ohne die
        # importierten Stunden
        (name,) = [n for n in os.listdir(self.folder) if ".vor-import-" in n]
        copy = sqlite3.connect(os.path.join(self.folder, name))
        self.addCleanup(copy.close)
        own = copy.execute(
            "SELECT ts FROM sample WHERE channel_key = 'c01' ORDER BY ts"
        )
        self.assertEqual(own.fetchall(), [(start,), (start + 60,)])
        self.assertEqual(copy.execute("SELECT COUNT(*) FROM session").fetchone(), (0,))
        self.assertEqual(
            copy.execute(
                "SELECT COUNT(*) FROM sample_hour WHERE ts = ?", (T0,)
            ).fetchone(),
            (0,),
        )
        self.assertTrue(fake.closed)
        self.assertEqual(summary["c01"], (3, T0, 0.3))
        # Verbrauch über den Übergang: 3 h importiert + 1 Minute eigene Daten
        self.assertAlmostEqual(
            self.store.energy_at("c01", start + 60) - self.store.energy_at("c01", T0),
            301.0,
        )
        # zweiter Lauf: nichts mehr vor dem ersten Stand
        self.assertEqual(
            run_import(self.store, self.cfg, FakeStats(means), since=T0), {}
        )

    def test_day_series_uses_hours_before_first_minute(self):
        start = T0 + 2 * H
        self.store.write_samples(start, [("c01", 0.0, 0.0)])
        self.store.write_samples(start + 60, [("c01", 1.0, 60.0)])
        stats = FakeStats({T0: {"sensor.c1": 50.0}, T0 + H: {"sensor.c1": 80.0}})
        run_import(self.store, self.cfg, stats, since=T0)
        series = self.store.energy_series(
            "c01", [T0, T0 + H, T0 + 2 * H, T0 + 2 * H + 60], hourly=False
        )
        self.assertEqual(series, [-130.0, -80.0, 0.0, 1.0])

    def test_soc_peaks_per_day_keep_higher_own_value(self):
        sources = {"soc": {"entities": ["sensor.soc"], "invert": False}}
        self.store.set_json_setting("sources", sources)
        day = iso_day(T0)
        self.store.write_soc_max(day, 90.0)  # eigener Wert ist höher als der aus HA
        peaks = {T0: 40.0, T0 + H: 80.0, T0 + 30 * H: 55.0}
        run_import(self.store, self.cfg, FakeStats({}, peaks), since=T0)
        self.assertEqual(self.store.soc_days(day, day), [90.0])
        later = iso_day(T0 + 30 * H)
        self.assertEqual(self.store.soc_days(later, later), [55.0])

    def test_soc_day_peak_is_highest_hour(self):
        noon = T0 + 12 * H  # mittags, damit alle drei Stunden am selben Ortstag liegen
        self.assertEqual(
            soc_day_peaks({noon: 40.0, noon + H: 80.0, noon + 2 * H: 60.0}),
            {iso_day(noon): 80.0},
        )

    def test_token_required_without_db(self):
        with self.assertRaises(ValueError):
            open_statistics(self.cfg | {"ha_token": ""})


class HaDbStatisticsTest(unittest.TestCase):
    """Lesen aus einer Datei mit dem Schema der HA-Recorder-Datenbank."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.path = os.path.join(self.folder, "home-assistant_v2.db")
        db = sqlite3.connect(self.path)
        db.executescript(
            "CREATE TABLE statistics_meta (id INTEGER PRIMARY KEY, statistic_id TEXT, "
            "unit_of_measurement TEXT);"
            "CREATE TABLE statistics (id INTEGER PRIMARY KEY, metadata_id INTEGER, "
            "start_ts REAL, mean REAL, max REAL);"
        )
        db.executemany(
            "INSERT INTO statistics_meta VALUES (?, ?, ?)",
            [(1, "sensor.w", "W"), (2, "sensor.kw", "kW"), (3, "sensor.pct", "%")],
        )
        db.executemany(
            "INSERT INTO statistics(metadata_id, start_ts, mean) VALUES (?, ?, ?)",
            [
                (1, T0, 100.0),
                (1, T0 + H, None),
                (2, T0, 1.5),
                (3, T0, 50.0),
                (1, T0 + 9 * H, 7.0),
            ],
        )
        db.executemany(
            "INSERT INTO statistics(metadata_id, start_ts, max) VALUES (?, ?, ?)",
            [(3, T0, 71.0), (3, T0 + H, 64.0), (3, T0 + 9 * H, 99.0), (1, T0, 5.0)],
        )
        db.commit()
        db.close()

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_means_in_watts_within_range(self):
        stats = open_statistics({}, self.path)
        try:
            out = stats.hourly_means(
                ["sensor.w", "sensor.kw", "sensor.pct"], T0, T0 + 2 * H
            )
        finally:
            stats.close()
        self.assertEqual(out, {T0: {"sensor.w": 100.0, "sensor.kw": 1500.0}})

    def test_hourly_max_of_percent_sensor(self):
        stats = open_statistics({}, self.path)
        try:
            out = stats.hourly_max("sensor.pct", T0, T0 + 2 * H)
        finally:
            stats.close()
        self.assertEqual(out, {T0: 71.0, T0 + H: 64.0})


if __name__ == "__main__":
    unittest.main()
