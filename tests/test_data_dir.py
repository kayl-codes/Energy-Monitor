# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""ENERGIE_HOME: Konfiguration und Daten getrennt vom Programmordner."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import app as program


class DataDirTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = os.path.abspath(folder.name)

    def config(self, name, db_path):
        path = os.path.join(self.home, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"db_path": db_path}, fh)
        return path

    def opened(self, env):
        """main() bis zum Öffnen der Datenbank; liefert (Konfigurationsdatei, Datenbank)."""
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(sys, "argv", ["app.py", "--reset-password", "Chef"]),
            mock.patch.object(program.logging, "basicConfig"),
            mock.patch.object(program, "require_database") as required,
            mock.patch.object(program, "Store") as store,
            mock.patch.object(program, "reset_password"),
        ):
            for name in (program.HOME_ENV, program.CONFIG_ENV):
                if name not in env:
                    os.environ.pop(name, None)
            program.main()
        self.assertEqual(store.call_args.args[0], required.call_args.args[1])
        return required.call_args.args

    def test_config_and_database_come_from_the_data_folder(self):
        config = self.config("config.json", "daten.db")
        self.assertEqual(
            self.opened({program.HOME_ENV: self.home}),
            (config, os.path.join(self.home, "daten.db")),
        )

    def test_explicit_config_wins_and_its_paths_stay_in_the_data_folder(self):
        config = self.config("andere.json", "daten.db")
        env = {program.HOME_ENV: self.home, program.CONFIG_ENV: config}
        self.assertEqual(
            self.opened(env), (config, os.path.join(self.home, "daten.db"))
        )

    def test_without_the_variable_the_program_folder_is_used(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(program.HOME_ENV, None)
            self.assertEqual(program.data_dir(), program.BASE_DIR)

    def test_an_empty_variable_counts_as_unset(self):
        with mock.patch.dict(os.environ, {program.HOME_ENV: ""}):
            self.assertEqual(program.data_dir(), program.BASE_DIR)

    def test_a_missing_data_folder_stops_before_anything_is_created(self):
        missing = os.path.join(self.home, "fehlt")
        with self.assertRaisesRegex(SystemExit, "ENERGIE_HOME=.*kein Ordner"):
            self.opened({program.HOME_ENV: missing})
        self.assertFalse(os.path.exists(missing))


if __name__ == "__main__":
    unittest.main()
