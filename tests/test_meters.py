import os
import tempfile
import time
import unittest

from energie.collector import Collector
from energie.connectors import ConnectorManager
from energie.connectors.http_json import HttpJsonConnector
from energie.connectors.manager import Runner
from energie.flows import MAINS_SUB, METER_STORE_KEYS, empty_sources
from energie.store import Store

CHANNELS = [{"key": "c01", "name": "Kreis", "kind": "circuit", "phase": "L1"}]
IMPORT_KEY = METER_STORE_KEYS["import"]
EXPORT_KEY = METER_STORE_KEYS["export"]


class Reader:
    def read(self, channels, _now):
        return {c["key"]: None for c in channels}

    def read_entities(self, entities, _now):
        return dict.fromkeys(entities)


class MeterRecordingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(os.path.join(self.tmp.name, "m.db"), CHANNELS, 0.3)
        self.addCleanup(self.store._db.close)
        manager = ConnectorManager(self.store)
        saved = manager.save(
            {
                "type": "http_json",
                "name": "EHZ",
                "enabled": False,
                "config": {
                    "url": "http://127.0.0.1:9/x",
                    "signals": [
                        {"name": "bezug_kwh", "path": "a", "factor": 1},
                        {"name": "einspeisung_kwh", "path": "b", "factor": 1},
                    ],
                },
            }
        )
        spec = manager.specs()[0]
        self.runner = Runner(
            spec, HttpJsonConnector(HttpJsonConnector.clean(spec["config"]))
        )
        manager.runners[saved["id"]] = self.runner
        self.cid = saved["id"]
        self.col = Collector(self.store, Reader(), CHANNELS, 5, connectors=manager)
        self.col.configure(empty_sources(), MAINS_SUB)

    def feed(self, values, ts):
        self.runner.values, self.runner.ok_ts, self.runner.tried = values, ts, True

    def tick_at(self, now):
        self.col.tick(now)
        return self.col.snapshot()[0]

    def test_readings_are_recorded_as_counter_in_wh(self):
        self.col.configure_meters(
            {
                "import": f"{self.cid}:bezug_kwh",
                "export": f"{self.cid}:einspeisung_kwh",
            }
        )
        now = time.time() // 60 * 60  # volle Minute: wird gespeichert
        self.feed({"bezug_kwh": 9364.0, "einspeisung_kwh": 33053.0}, now)
        energy = self.tick_at(now)
        self.assertEqual(energy[IMPORT_KEY], 9_364_000.0)
        self.assertEqual(energy[EXPORT_KEY], 33_053_000.0)
        self.assertEqual(self.store.energy_at(IMPORT_KEY, now + 1), 9_364_000.0)
        self.assertEqual(self.store.energy_at(EXPORT_KEY, now + 1), 33_053_000.0)

    def test_values_are_not_integrated_over_time(self):
        self.col.configure_meters({"import": f"{self.cid}:bezug_kwh", "export": ""})
        now = time.time() // 60 * 60
        self.feed({"bezug_kwh": 100.0}, now)
        self.tick_at(now)
        self.feed({"bezug_kwh": 100.5}, now + 10)
        energy = self.tick_at(now + 10)
        self.assertEqual(energy[IMPORT_KEY], 100_500.0)  # Stand, nicht Summe
        self.assertNotIn(EXPORT_KEY, energy)  # leerer Eingang: nichts aufgezeichnet

    def test_missing_reading_keeps_the_last_value(self):
        self.col.configure_meters({"import": f"{self.cid}:bezug_kwh", "export": ""})
        now = time.time() // 60 * 60
        self.feed({"bezug_kwh": 200.0}, now)
        self.tick_at(now)
        self.feed({"bezug_kwh": None}, now + 10)  # Zähler gerade nicht lesbar
        self.assertEqual(self.tick_at(now + 10)[IMPORT_KEY], 200_000.0)

    def test_nothing_is_recorded_without_configuration(self):
        now = time.time() // 60 * 60
        self.feed({"bezug_kwh": 5.0}, now)
        energy = self.tick_at(now)
        self.assertNotIn(IMPORT_KEY, energy)


if __name__ == "__main__":
    unittest.main()
