import unittest

from energie.units import entity_hints, guess_unit


class GuessUnitTest(unittest.TestCase):
    def test_names_of_the_real_sources(self):
        for entity, unit in (
            ("sensor.sma_energy_meter_grid_power", "W"),
            ("sensor.wechselrichter_pv_power", "W"),
            ("sensor.sonnenbatterie_state_battery_inout", "W"),
            ("sensor.sonnenbatterie_state_battery_percentage_user", "%"),
            ("ehz:bezug_kwh", "kWh"),
            ("ehz:einspeisung_kwh", "kWh"),
            ("ehz:leistung", "W"),
            ("ehz:leistung2", "W"),
            ("sensor.pv_energy_total", "kWh"),
            ("sensor.pv_energy_today", "kWh"),
            ("sensor.pv_power_energy", "kWh"),  # das letzte passende Wort zählt
        ):
            self.assertEqual(guess_unit(entity), unit, entity)

    def test_unknown_names_stay_unknown(self):
        for entity in ("sensor.temperatur", "shelly:x", "sensor.powerwall_x", ""):
            self.assertEqual(guess_unit(entity), "", entity)


class EntityHintsTest(unittest.TestCase):
    def test_known_unit_wins_over_the_name_and_circuits_are_marked(self):
        available = {
            "sonnen:frequency": 50.0,  # Name ohne Hinweis, Konnektor kennt Hz
            "vue:c01": 5.0,
            "sensor.vue_circuit_1_power": 5.0,
            "sensor.grid_power": 100.0,
            "ehz:leistung": 1.0,
        }
        known = {
            "sonnen:frequency": {"unit": "Hz", "channel": False},
            "vue:c01": {"unit": "W", "channel": True},
            "ehz:leistung": {"unit": "", "channel": False},
        }
        hints = entity_hints(available, known, {"sensor.vue_circuit_1_power"})
        self.assertEqual(hints["sonnen:frequency"], {"unit": "Hz", "channel": False})
        self.assertEqual(hints["vue:c01"], {"unit": "W", "channel": True})
        self.assertEqual(
            hints["sensor.vue_circuit_1_power"], {"unit": "W", "channel": True}
        )
        self.assertEqual(hints["sensor.grid_power"], {"unit": "W", "channel": False})
        self.assertEqual(hints["ehz:leistung"], {"unit": "W", "channel": False})


if __name__ == "__main__":
    unittest.main()
