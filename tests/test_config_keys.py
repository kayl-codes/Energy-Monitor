# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Kanal-Schlüssel: eindeutig und nie wie Quellen oder Gruppen benannt."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import app as program
from energie.config import check_channel_keys, default_channels, load_config
from energie.flows import METER_STORE_KEYS, SOURCE_KEYS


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


if __name__ == "__main__":
    unittest.main()
