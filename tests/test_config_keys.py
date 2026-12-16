"""Kanal-Schlüssel: eindeutig und nie wie Quellen oder Gruppen benannt."""

import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

import app as program
from energie.alarms import KIND_CHANNEL, KIND_GROUP, SETTING_KEY, AlarmMonitor
from energie.collector import Collector
from energie.config import check_channel_keys, default_channels, load_config
from energie.flows import METER_STORE_KEYS, SOURCE_KEYS
from energie.server import App
from energie.store import Store


def channels(*keys):
    return [{"key": key, "name": key, "kind": "circuit"} for key in keys]


def reserved_message(key):
    # die Meldung muss den Schlüssel nennen, den der Nutzer ändern soll
    return re.escape(f"Kanal-Schlüssel {key} ist für Quellen oder Gruppen reserviert")


class ChannelKeyTest(unittest.TestCase):
    def test_default_channels_pass(self):
        check_channel_keys(default_channels())

    def test_duplicate_key_is_refused(self):
        doubled = channels("kueche", "kueche")
        with self.assertRaisesRegex(ValueError, "kueche kommt doppelt"):
            check_channel_keys(doubled)

    def test_a_key_that_is_no_text_is_refused(self):
        # (1, 1): sonst fiele nicht auf, wenn zuerst auf doppelte Schlüssel geprüft würde
        for keys in ((1,), (None,), (["a"],), (1, 1)):
            numbered = channels(*keys)
            message = re.escape(f"{keys[0]} muss in Anführungszeichen")
            with (
                self.subTest(keys=keys),
                self.assertRaisesRegex(TypeError, message),
            ):
                check_channel_keys(numbered)

    def test_source_names_are_reserved(self):
        for key in ("house", "soc", *SOURCE_KEYS, *METER_STORE_KEYS.values()):
            reserved = channels(key)
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(ValueError, reserved_message(key)),
            ):
                check_channel_keys(reserved)

    def test_group_shaped_keys_are_reserved(self):
        for key in ("g1", "g12"):
            reserved = channels(key)
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(ValueError, reserved_message(key)),
            ):
                check_channel_keys(reserved)

    def test_only_ascii_digits_are_group_shaped(self):
        # hochgestellte und arabisch-indische Ziffern sind keine Gruppen-Nummern
        check_channel_keys(channels("g²", "g\u0661"))


class StartupTest(unittest.TestCase):
    """main() mit einer echten config.json, deren Kanal-Schlüssel abgelehnt wird."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        self.path = os.path.join(self.home, "config.json")
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"channels": channels("pv")}, fh)

    def run_main(self, *argv):
        with (
            mock.patch.object(sys, "argv", ["app.py", *argv]),
            mock.patch.object(program.logging, "basicConfig"),
            mock.patch.object(program, "use_release_layout", return_value=None),
            mock.patch.object(program, "data_dir", return_value=self.home),
            mock.patch.object(program, "config_file", return_value=self.path),
            mock.patch.object(program, "check_data_dir"),
            mock.patch.object(program, "require_database"),
            mock.patch.object(program, "reset_password") as reset,
            mock.patch.object(program, "Store") as store,
        ):
            self.store, self.reset = store, reset
            program.main()

    def test_server_start_and_import_refuse_before_touching_the_database(self):
        for argv in ((), ("--import-ha",)):
            with self.subTest(argv=argv):
                with self.assertRaisesRegex(ValueError, reserved_message("pv")):
                    self.run_main(*argv)
                self.store.assert_not_called()

    def test_import_with_good_keys_stores_the_configured_channels(self):
        # Gegenfall zum Reset: nur dort wird bewusst ohne Kanäle geöffnet
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"channels": channels("kueche")}, fh)
        with mock.patch.object(program, "import_ha"):
            self.run_main("--import-ha")
        self.assertEqual(self.store.call_args.args[1], channels("kueche"))

    def test_password_reset_still_works_and_stores_no_channels(self):
        self.run_main("--reset-password", "Chef")
        self.reset.assert_called_once_with(self.store.return_value, "Chef")
        self.assertEqual(self.store.call_args.args[1], [])

    def test_the_old_database_path_is_still_readable(self):
        # die Datenordner-Prüfung braucht nur den Pfad, nicht die Kanäle
        self.assertEqual(
            program.database_beside_program(self.path),
            os.path.join(program.BASE_DIR, "energie.db"),
        )


class LegacyRowTest(unittest.TestCase):
    """Datenbank einer Installation, die heute abgelehnte Kanal-Namen benutzt hat."""

    OLD = ("g1", "meter_import", "pv")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "a.db")
        self.store = Store(self.path, channels("kueche", *self.OLD), 0.3)
        self.addCleanup(self.store._db.close)
        for key in self.OLD:
            self.store.update_channel(key, f"Alt {key}", "", None, 100)
        members = ["kueche", *self.OLD]
        self.mixed = self.store.write_group(None, "Gemischt", members, 100)
        self.only = self.store.write_group(None, "Nur alt", list(self.OLD), 100)
        self.store.set_json_setting(SETTING_KEY, {"delay_s": 0})

    def test_old_rows_are_no_channels_and_no_group_members(self):
        self.assertEqual([c["key"] for c in self.store.channels()], ["kueche"])
        members = {g["id"]: g["members"] for g in self.store.groups()}
        self.assertEqual(members, {self.mixed: ["kueche"], self.only: []})

    def test_old_rows_stay_in_the_database(self):
        rows = self.store._rows("SELECT key FROM channel ORDER BY key")
        self.assertEqual([k for (k,) in rows], ["g1", "kueche", "meter_import", "pv"])
        rows = self.store._rows("SELECT COUNT(*) FROM grp_member")
        self.assertEqual(rows[0][0], 7)

    def test_only_the_remaining_member_raises_an_alarm(self):
        AlarmMonitor(self.store).check({"pv": 5000.0, "kueche": 500.0}, 1000)
        opened = [(a["kind"], a["ref"], a["max_value"]) for a in self.store.alarms()]
        self.assertEqual(opened, [(KIND_GROUP, str(self.mixed), 500.0)])

    def test_running_alarms_of_the_old_circuit_are_closed(self):
        for kind, ref in ((KIND_CHANNEL, "pv"), (KIND_GROUP, str(self.only))):
            self.store.open_alarm(kind, ref, "alt", 100, 900, 500)
        AlarmMonitor(self.store).check({"pv": 5000.0}, 1000)
        self.assertEqual(self.store.alarms(active_only=True), [])

    def test_counters_of_old_circuits_are_not_carried_on(self):
        dead = ("house", "soc", "g1")
        kept = ("kueche", "weg", "pv", "meter_import")
        self.store.write_samples(60, [(key, 5.0, None) for key in (*dead, *kept)])
        collector = Collector(self.store, mock.Mock(), channels("kueche"), 60)
        self.assertEqual(collector.snapshot()[0], dict.fromkeys(kept, 5.0))

    def test_a_row_without_key_does_not_block_the_start(self):
        self.store._write("INSERT INTO channel(key, name) VALUES (NULL, 'Ohne')")
        with self.assertLogs("energie", "WARNING") as logs:
            store = Store(self.path, channels("kueche"), 0.3)
        self.addCleanup(store._db.close)
        self.assertEqual([c["key"] for c in store.channels()], ["kueche"])
        self.assertIn("None ('Ohne') gilt nicht mehr", "\n".join(logs.output))

    def test_a_group_without_known_circuit_has_no_history(self):
        missing = os.path.join(os.path.dirname(self.path), "none.json")
        cfg = load_config(missing, os.path.dirname(self.path))
        collector = mock.Mock()
        collector.snapshot.return_value = ({}, {})
        app = App(self.store, collector, cfg | {"channels": channels("kueche")})
        # ein aus der config.json entfernter Kreis zählt ebenso wenig
        self.store._write("INSERT INTO channel(key, name) VALUES ('weg', 'Weg')")
        removed = self.store.write_group(None, "Entfernt", ["weg"])
        series = app.series({})["series"]
        self.assertIn("kwh", series[f"g{self.mixed}"])
        self.assertNotIn(f"g{self.only}", series)
        self.assertNotIn(f"g{removed}", series)

    def test_a_line_break_in_a_stored_name_makes_no_extra_log_line(self):
        self.store.update_channel("pv", "Alt\npv", "", None, 100)
        self.store.write_group(self.only, "Nur\nalt", ["pv"], 100)
        with self.assertLogs("energie", "WARNING") as logs:
            Store(self.path, channels("kueche"), 0.3)._db.close()
        self.assertEqual(len(logs.output), len(self.OLD))
        self.assertNotIn("\n", "".join(logs.output))

    def test_opening_the_database_names_the_values_that_no_longer_apply(self):
        with self.assertLogs("energie", "WARNING") as logs:
            Store(self.path, channels("kueche"), 0.3)._db.close()
        self.assertEqual(len(logs.output), len(self.OLD))
        self.assertIn("'pv' ('Alt pv') gilt nicht mehr", logs.output[-1])
        self.assertIn(
            "Alarmschwelle 100.0, Gruppen: 'Gemischt', 'Nur alt'", logs.output[-1]
        )


if __name__ == "__main__":
    unittest.main()
