# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Kanal-Schlüssel: eindeutig und nie wie Quellen oder Gruppen benannt."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import app as program
from energie.alarms import KIND_CHANNEL, KIND_GROUP, SETTING_KEY, AlarmMonitor
from energie.config import check_channel_keys, default_channels, load_config
from energie.flows import METER_STORE_KEYS, SOURCE_KEYS
from energie.store import Store


def channels(*keys):
    return [{"key": key, "name": key, "kind": "circuit"} for key in keys]


class ChannelKeyTest(unittest.TestCase):
    def test_default_channels_pass(self):
        check_channel_keys(default_channels())

    def test_duplicate_key_is_refused(self):
        doubled = channels("kueche", "kueche")
        with self.assertRaisesRegex(ValueError, "doppelt"):
            check_channel_keys(doubled)

    def test_source_names_are_reserved(self):
        for key in ("house", "soc", *SOURCE_KEYS, *METER_STORE_KEYS.values()):
            reserved = channels(key)
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(ValueError, "reserviert"),
            ):
                check_channel_keys(reserved)

    def test_group_shaped_keys_are_reserved(self):
        for key in ("g1", "g12"):
            reserved = channels(key)
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(ValueError, "reserviert"),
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
            mock.patch.object(program, "startup_guard", return_value=False),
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
                with self.assertRaisesRegex(ValueError, "reserviert"):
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
            load_config(self.path, program.BASE_DIR)["db_path"],
        )


class LegacyRowTest(unittest.TestCase):
    """Datenbank einer Installation, die einen heute abgelehnten Kanal-Namen benutzt hat."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(
            os.path.join(tmp.name, "a.db"), channels("kueche", "pv"), 0.3
        )
        self.addCleanup(self.store._db.close)
        self.store.update_channel("pv", "Alter Kreis", "", None, 100)
        self.mixed = self.store.write_group(None, "Gemischt", ["kueche", "pv"], 100)
        self.only = self.store.write_group(None, "Nur alt", ["pv"], 100)

    def test_the_old_row_is_no_channel_and_no_group_member(self):
        self.assertEqual([c["key"] for c in self.store.channels()], ["kueche"])
        members = {g["id"]: g["members"] for g in self.store.groups()}
        self.assertEqual(members, {self.mixed: ["kueche"], self.only: []})

    def test_source_power_raises_no_alarm_of_the_old_circuit(self):
        self.store.set_json_setting(SETTING_KEY, {"delay_s": 0})
        monitor = AlarmMonitor(self.store)
        monitor.check({"pv": 5000.0, "kueche": 10.0}, 1000)
        self.assertEqual(self.store.alarms(), [])

    def test_running_alarms_of_the_old_circuit_are_closed(self):
        for kind, ref in ((KIND_CHANNEL, "pv"), (KIND_GROUP, str(self.only))):
            self.store.open_alarm(kind, ref, "alt", 100, 900, 500)
        AlarmMonitor(self.store).check({"pv": 5000.0}, 1000)
        self.assertEqual(self.store.alarms(active_only=True), [])


if __name__ == "__main__":
    unittest.main()
