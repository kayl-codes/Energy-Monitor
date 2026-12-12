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
        """main() bis zum Öffnen der Datenbank; liefert (Konfigurationsdatei, Datenbank).

        Die von main() geladene Konfiguration bleibt in `self.cfg`.
        """
        load = program.load_config

        def remember(*args):
            self.cfg = load(*args)
            return self.cfg

        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(sys, "argv", ["app.py", "--reset-password", "Chef"]),
            mock.patch.object(program.logging, "basicConfig"),
            mock.patch.object(program, "load_config", side_effect=remember),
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
        self.assertEqual(self.cfg["backup_dir"], os.path.join(self.home, "backups"))

    def test_explicit_config_wins_and_its_paths_stay_in_the_data_folder(self):
        config = self.config("andere.json", "daten.db")
        env = {program.HOME_ENV: self.home, program.CONFIG_ENV: config}
        self.assertEqual(
            self.opened(env), (config, os.path.join(self.home, "daten.db"))
        )

    def test_a_missing_database_names_both_variables(self):
        with self.assertRaisesRegex(SystemExit, "ENERGIE_CONFIG oder ENERGIE_HOME"):
            program.require_database(
                os.path.join(self.home, "config.json"),
                os.path.join(self.home, "fehlt.db"),
            )

    def program_folder(self):
        """Eigener, leerer Programmordner neben dem Datenordner."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patched = mock.patch.object(program, "BASE_DIR", os.path.abspath(folder.name))
        patched.start()
        self.addCleanup(patched.stop)
        return program.BASE_DIR

    def import_ha(self):
        """main() mit --import-ha und ENERGIE_HOME; liefert die Attrappe des Store."""
        with (
            mock.patch.dict(os.environ, {program.HOME_ENV: self.home}),
            mock.patch.object(sys, "argv", ["app.py", "--import-ha"]),
            mock.patch.object(program.logging, "basicConfig"),
            mock.patch.object(program, "Store") as store,
            mock.patch.object(program, "import_ha"),
        ):
            os.environ.pop(program.CONFIG_ENV, None)
            program.main()
        return store

    def test_old_data_outside_the_data_folder_stops_the_start(self):
        folder = self.program_folder()
        # auch ein eingestellter Pfad der bisherigen Konfiguration zählt
        with open(os.path.join(folder, "config.json"), "w", encoding="utf-8") as fh:
            json.dump({"db_path": "alt.db"}, fh)
        old = os.path.join(folder, "alt.db")
        open(old, "wb").close()
        with self.assertRaisesRegex(SystemExit, "fehlt, die bisherige liegt in .*alt"):
            self.import_ha()
        self.assertEqual(os.listdir(self.home), [])

    def test_a_database_in_the_data_folder_is_used(self):
        folder = self.program_folder()
        open(os.path.join(folder, "energie.db"), "wb").close()
        new = os.path.join(self.home, "energie.db")
        open(new, "wb").close()
        self.assertEqual(self.import_ha().call_args.args[0], new)

    def test_a_fresh_data_folder_starts_and_says_so(self):
        self.program_folder()
        with self.assertLogs(program.LOG, "WARNING") as logs:
            store = self.import_ha()
        store.assert_called_once()
        self.assertIn("Keine Konfiguration", "".join(logs.output))
        self.assertIn("Neue, leere Datenbank", "".join(logs.output))

    def test_an_empty_config_variable_counts_as_unset(self):
        with mock.patch.dict(os.environ, {program.CONFIG_ENV: ""}):
            self.assertEqual(
                program.config_file(self.home),
                os.path.join(self.home, "config.json"),
            )

    def test_without_the_variable_the_program_folder_is_used(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(program.HOME_ENV, None)
            self.assertEqual(program.data_dir(), program.BASE_DIR)

    def test_an_empty_variable_counts_as_unset(self):
        with mock.patch.dict(os.environ, {program.HOME_ENV: ""}):
            self.assertEqual(program.data_dir(), program.BASE_DIR)

    def test_a_relative_data_folder_becomes_absolute(self):
        self.addCleanup(os.chdir, os.getcwd())  # läuft vor dem Löschen des Ordners
        os.chdir(os.path.dirname(self.home))
        with mock.patch.dict(
            os.environ, {program.HOME_ENV: os.path.basename(self.home)}
        ):
            found = program.data_dir()
        self.assertTrue(os.path.isabs(found))
        self.assertTrue(os.path.samefile(found, self.home))

    def test_a_missing_data_folder_stops_before_anything_is_created(self):
        missing = os.path.join(self.home, "fehlt")
        with self.assertRaisesRegex(SystemExit, "ENERGIE_HOME=.*kein Ordner"):
            self.opened({program.HOME_ENV: missing})
        self.assertFalse(os.path.exists(missing))


if __name__ == "__main__":
    unittest.main()
