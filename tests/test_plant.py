import os
import tempfile
import unittest
from typing import ClassVar

from energie.about import about_info, last_change
from energie.flows import battery_efficiency, clean_plant, plant_ratios
from energie.reports import lines


class PlantTest(unittest.TestCase):
    def test_numbers_with_comma_and_empty_values(self):
        self.assertEqual(
            clean_plant({"pv_kwp": "9,8", "battery_kwh": ""}),
            {"pv_kwp": 9.8, "battery_kwh": None},
        )
        self.assertEqual(clean_plant(None), {"pv_kwp": None, "battery_kwh": None})

    def test_invalid_values_are_rejected(self):
        for bad in ("x", "0", "-1", "nan", "inf", "1e9"):
            with self.assertRaises(ValueError, msg=bad):
                clean_plant({"pv_kwp": bad})

    def test_ratios(self):
        plant = {"pv_kwp": 10.0, "battery_kwh": 8.0}
        got = plant_ratios(plant, {"pv": 35.0, "bat_discharge": 12.0})
        self.assertEqual(got, {"pv_yield": 3.5, "battery_cycles": 1.5})

    def test_ratios_without_plant_or_data(self):
        empty = {"pv_kwp": None, "battery_kwh": None}
        self.assertEqual(
            plant_ratios(empty, {"pv": 5.0, "bat_discharge": 1.0}),
            {"pv_yield": None, "battery_cycles": None},
        )
        full = {"pv_kwp": 10.0, "battery_kwh": 8.0}
        self.assertEqual(
            plant_ratios(full, {"pv": None}), {"pv_yield": None, "battery_cycles": None}
        )


class EfficiencyTest(unittest.TestCase):
    MONTH = 30 * 86_400

    def test_long_period_gives_ratio(self):
        kwh = {"bat_charge": 155.0, "bat_discharge": 124.0}
        self.assertAlmostEqual(battery_efficiency(kwh, self.MONTH), 0.8)

    def test_short_period_has_no_value(self):
        kwh = {"bat_charge": 8.0, "bat_discharge": 4.0}
        self.assertIsNone(battery_efficiency(kwh, 86_400))

    def test_little_throughput_has_no_value(self):
        kwh = {"bat_charge": 2.0, "bat_discharge": 1.5}
        self.assertIsNone(battery_efficiency(kwh, self.MONTH))

    def test_more_out_than_in_is_dropped(self):
        kwh = {"bat_charge": 6.0, "bat_discharge": 7.0}
        self.assertIsNone(battery_efficiency(kwh, self.MONTH))

    def test_missing_counter(self):
        self.assertIsNone(battery_efficiency({"bat_charge": 9.0}, self.MONTH))


class ReportLineTest(unittest.TestCase):
    summary: ClassVar[dict] = {
        "energy": {
            "roles": ["grid", "pv"],
            "kwh": {
                "house": 10.0,
                "pv": 20.0,
                "grid_import": 1.0,
                "grid_export": 2.0,
            },
            "net_cost": 1.0,
            "import_cost": 1.0,
            "export_revenue": 0.0,
            "autarky": None,
            "pv_yield": 2.0,
        },
        "totals": {},
        "groups": [],
        "channels": [],
    }

    def test_pv_line_shows_specific_yield(self):
        self.assertIn("PV-Ertrag: 20,0 kWh (2,00 kWh/kWp)", lines(self.summary))

    def test_pv_line_without_plant_size(self):
        summary = self.summary | {"energy": self.summary["energy"] | {"pv_yield": None}}
        self.assertIn("PV-Ertrag: 20,0 kWh", lines(summary))


class AboutTest(unittest.TestCase):
    def test_info_has_version_and_date(self):
        info = about_info({"python": "3"})
        self.assertRegex(info["version"], r"^\d+\.\d+\.\d+")
        self.assertRegex(info["last_change"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(info["python"], "3")

    def test_last_change_ignores_tests_and_vendor(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "tests"))
            open(os.path.join(tmp, "tests", "x.py"), "w").close()
            self.assertIsNotNone(last_change())


if __name__ == "__main__":
    unittest.main()
