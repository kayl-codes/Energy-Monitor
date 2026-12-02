import os
import tempfile
import unittest

from energie.collector import Collector
from energie.flows import (
    MAINS_GRID,
    MAINS_SUB,
    active_roles,
    allocate,
    clean_sources,
    empty_sources,
    house_value,
    ratios,
    role_power,
    split_powers,
)
from energie.store import Store

MAINS = [
    {"key": f"main_{p}", "entity": f"m{p}", "name": p, "kind": "main", "phase": p}
    for p in ("L1", "L2", "L3")
]


class FlowsTest(unittest.TestCase):
    def test_role_power_sum_and_invert(self):
        cfg = {"entities": ["a", "b"], "invert": False}
        self.assertEqual(role_power(cfg, {"a": 100.0, "b": 50.0}), 150.0)
        self.assertIsNone(role_power(cfg, {"a": 100.0}))
        self.assertEqual(role_power(cfg | {"invert": True}, {"a": 1.0, "b": 2.0}), -3.0)
        self.assertIsNone(role_power({"entities": []}, {}))

    def test_split_signed_into_two_counters(self):
        out = split_powers(
            {"grid": -300.0, "battery": 200.0, "pv": -5.0}, ["grid", "pv", "battery"]
        )
        self.assertEqual(out["grid_import"], 0.0)
        self.assertEqual(out["grid_export"], 300.0)
        self.assertEqual(out["bat_discharge"], 200.0)
        self.assertEqual(out["bat_charge"], 0.0)
        self.assertEqual(out["pv"], 0.0)  # negative PV (Nachtverbrauch) zählt nicht

    def test_split_missing_value_pauses_role(self):
        out = split_powers({"grid": None}, ["grid"])
        self.assertEqual(out, {"grid_import": None, "grid_export": None})

    def test_house_value(self):
        v = {
            "grid_import": 1.0,
            "grid_export": 2.0,
            "pv": 5.0,
            "bat_discharge": 0.5,
            "bat_charge": 1.5,
        }
        self.assertAlmostEqual(house_value(v), 3.0)

    def test_allocate_balances(self):
        cases = [
            {
                "grid_import": 0.0,
                "grid_export": 2.0,
                "pv": 6.0,
                "bat_discharge": 0.0,
                "bat_charge": 1.0,
            },
            {
                "grid_import": 2.0,
                "grid_export": 0.0,
                "pv": 0.0,
                "bat_discharge": 1.0,
                "bat_charge": 0.0,
            },
            {
                "grid_import": 1.0,
                "grid_export": 0.0,
                "pv": 0.5,
                "bat_discharge": 0.0,
                "bat_charge": 1.0,
            },
        ]
        for v in cases:
            f = allocate(v)
            # Haus = alle Zuflüsse ins Haus
            self.assertAlmostEqual(
                f["pv_house"] + f["battery_house"] + f["grid_house"], f["house"]
            )
            # PV verteilt sich vollständig, Batterieladung kommt aus PV oder Netz
            self.assertAlmostEqual(
                f["pv_house"] + f["pv_battery"] + f["pv_grid"], v["pv"]
            )
            self.assertAlmostEqual(f["pv_battery"] + f["grid_battery"], v["bat_charge"])
            self.assertAlmostEqual(f["pv_grid"] + f["battery_grid"], v["grid_export"])

    def test_ratios(self):
        r = ratios({"grid_import": 1.0, "grid_export": 2.0, "pv": 5.0})
        self.assertAlmostEqual(r["autarky"], 0.75)  # Haus 4, davon 1 aus dem Netz
        self.assertAlmostEqual(r["self_consumption"], 0.6)
        self.assertIsNone(ratios({})["autarky"])

    def test_active_roles_grid_mode(self):
        self.assertEqual(active_roles(empty_sources(), MAINS_SUB), [])
        self.assertEqual(active_roles(empty_sources(), MAINS_GRID), ["grid"])

    def test_clean_sources(self):
        out = clean_sources({"pv": {"entities": [" a ", "a", "b"], "invert": 1}})
        self.assertEqual(out["pv"], {"entities": ["a", "b"], "invert": True})
        with self.assertRaises(ValueError):
            clean_sources({"soc": {"entities": ["a", "b"]}})
        with self.assertRaises(TypeError):
            clean_sources({"grid": "x"})


class Reader:
    def __init__(self, entities, mains=None):
        self.entities = entities
        self.mains = mains or {}

    def read(self, channels, _now):
        return {c["key"]: self.mains.get(c["key"]) for c in channels}

    def read_entities(self, entities, _now):
        return {e: self.entities.get(e) for e in entities}


class CollectorSourcesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "f.db"), MAINS, 0.3)

    def tearDown(self):
        self.store._db.close()
        self.tmp.cleanup()

    def test_signed_sources_integrate_into_counters(self):
        sources = empty_sources() | {
            "grid": {"entities": ["g"], "invert": False},
            "battery": {"entities": ["b"], "invert": True},
            "soc": {"entities": ["s"], "invert": False},
        }
        reader = Reader({"g": -600.0, "b": 300.0, "s": 55.0})
        col = Collector(self.store, reader, MAINS, 5)
        col.configure(sources, MAINS_SUB)
        col.tick(0)
        col.tick(60)  # eine Minute
        energy, live = col.snapshot()
        self.assertAlmostEqual(energy["grid_export"], 10.0)  # 600 W × 1/60 h
        self.assertAlmostEqual(energy["grid_import"], 0.0)
        self.assertAlmostEqual(energy["bat_charge"], 5.0)  # invertiert: Laden
        self.assertEqual(live["soc"], 55.0)

    def test_grid_mode_uses_mains(self):
        mains = {"main_L1": 100.0, "main_L2": -400.0, "main_L3": 0.0}
        col = Collector(self.store, Reader({}, mains), MAINS, 5)
        col.configure(empty_sources(), MAINS_GRID)
        col.tick(0)
        col.tick(60)
        energy, _live = col.snapshot()
        self.assertAlmostEqual(energy["grid_export"], 5.0)  # saldiert −300 W


if __name__ == "__main__":
    unittest.main()


class MetersTest(unittest.TestCase):
    def test_clean_meters(self):
        from energie.flows import clean_meters

        self.assertEqual(clean_meters(None), {"import": "", "export": ""})
        self.assertEqual(
            clean_meters({"import": " ehz:bezug_kwh ", "export": None, "x": "y"}),
            {"import": "ehz:bezug_kwh", "export": ""},
        )
        long = clean_meters({"import": "a" * 400})
        self.assertEqual(len(long["import"]), 255)
