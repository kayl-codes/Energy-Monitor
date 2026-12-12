"""ENERGIE_HOME: Konfiguration und Daten getrennt vom Programmordner."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import app as program

CONFIG_NAME = "config.json"
DB_NAME = "energie.db"
OLD_DB = "alt.db"


def write(path, content=b"Daten"):
    with open(path, "wb") as fh:
        fh.write(content)


class DataDirTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = os.path.abspath(folder.name)
        # nie der Ordner des Repos: dort kann eine echte Datenbank liegen
        self.program = self.program_folder()

    def config(self, name, db_path, folder=None):
        path = os.path.join(folder or self.home, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"db_path": db_path}, fh)
        return path

    def opened(self, env):
        """main() bis zum Öffnen der Datenbank; liefert (Konfigurationsdatei, Datenbank).

        Die erste von main() geladene Konfiguration (die des Servers) bleibt in `self.cfg`.
        """
        load = program.load_config
        loaded = []

        def remember(*args):
            loaded.append(load(*args))
            return loaded[-1]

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
        self.cfg = loaded[0]
        self.assertEqual(store.call_args.args[0], required.call_args.args[1])
        return required.call_args.args

    def test_config_and_database_come_from_the_data_folder(self):
        config = self.config(CONFIG_NAME, "daten.db")
        self.assertEqual(
            self.opened({program.HOME_ENV: self.home}),
            (config, os.path.join(self.home, "daten.db")),
        )
        self.assertEqual(self.cfg["backup_dir"], os.path.join(self.home, "backups"))

    def test_explicit_config_wins_and_its_paths_stay_in_the_data_folder(self):
        # außerhalb des Datenordners: relative Pfade zählen nicht ab der Konfiguration
        config = self.config("andere.json", "daten.db", self.program)
        env = {program.HOME_ENV: self.home, program.CONFIG_ENV: config}
        self.assertEqual(
            self.opened(env), (config, os.path.join(self.home, "daten.db"))
        )
        self.assertEqual(self.cfg["backup_dir"], os.path.join(self.home, "backups"))

    def test_a_missing_database_names_both_variables(self):
        with self.assertRaisesRegex(SystemExit, "ENERGIE_CONFIG oder ENERGIE_HOME"):
            program.require_database(
                os.path.join(self.home, CONFIG_NAME),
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

    def import_ha(self, store=None, config=None):
        """main() mit --import-ha und ENERGIE_HOME; liefert die Attrappe des Store."""
        store = store or mock.Mock()
        env = {program.HOME_ENV: self.home, program.CONFIG_ENV: config or ""}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(sys, "argv", ["app.py", "--import-ha"]),
            mock.patch.object(program.logging, "basicConfig"),
            mock.patch.object(program, "Store", store),
            mock.patch.object(program, "import_ha"),
        ):
            program.main()
        return store

    def test_old_data_outside_the_data_folder_stops_the_start(self):
        folder = self.program
        # auch ein eingestellter Pfad der bisherigen Konfiguration zählt
        with open(os.path.join(folder, CONFIG_NAME), "w", encoding="utf-8") as fh:
            json.dump({"db_path": OLD_DB}, fh)
        old = os.path.join(folder, OLD_DB)
        write(old)
        store = mock.Mock()
        with self.assertRaisesRegex(SystemExit, "fehlt, die bisherige liegt in .*alt"):
            self.import_ha(store)
        store.assert_not_called()  # sonst läge die leere Datenbank schon da
        self.assertEqual(os.listdir(self.home), [])

    def test_the_configured_file_of_the_old_service_counts_too(self):
        folder = self.program
        config = os.path.join(folder, "eigene.json")
        with open(config, "w", encoding="utf-8") as fh:
            json.dump({"db_path": OLD_DB}, fh)
        write(os.path.join(folder, OLD_DB))
        with self.assertRaisesRegex(SystemExit, "die bisherige liegt in .*alt"):
            self.import_ha(config=config)

    def test_the_old_file_counts_when_the_service_points_to_a_new_one(self):
        folder = self.program
        with open(os.path.join(folder, CONFIG_NAME), "w", encoding="utf-8") as fh:
            json.dump({"db_path": OLD_DB}, fh)
        write(os.path.join(folder, OLD_DB))
        new = os.path.join(self.home, CONFIG_NAME)
        write(new, b"{}")
        with self.assertRaisesRegex(SystemExit, "die bisherige liegt in .*alt"):
            self.import_ha(config=new)

    def test_a_stale_config_variable_stops_the_start(self):
        # Konfiguration und eigene Datenbank sind umgezogen, die Variable zeigt noch auf alt
        self.config(CONFIG_NAME, "eigene.db")
        write(os.path.join(self.home, "eigene.db"))
        stale = os.path.join(self.program, CONFIG_NAME)
        store = mock.Mock()
        with self.assertRaisesRegex(SystemExit, "ENERGIE_CONFIG zeigt auf .*fehlt"):
            self.import_ha(store, config=stale)
        store.assert_not_called()

    def test_an_unreadable_old_configuration_is_named(self):
        folder = self.program
        with open(os.path.join(folder, CONFIG_NAME), "w", encoding="utf-8") as fh:
            fh.write("{")
        with self.assertRaisesRegex(
            SystemExit, "Bisherige Konfiguration .*config.json"
        ):
            self.import_ha()

    def test_without_an_own_data_folder_an_old_database_does_not_stop(self):
        folder = self.program
        write(os.path.join(folder, DB_NAME))
        new = os.path.join(folder, "neu.db")
        config = os.path.join(folder, "eigene.json")
        with open(config, "w", encoding="utf-8") as fh:
            json.dump({"db_path": "neu.db"}, fh)
        self.home = folder  # Datenordner und Programmordner sind derselbe
        self.assertEqual(self.import_ha(config=config).call_args.args[0], new)

    def test_without_an_own_data_folder_a_missing_config_file_does_not_stop(self):
        self.home = self.program  # Datenordner und Programmordner sind derselbe
        store = self.import_ha(config=os.path.join(self.program, "fehlt.json"))
        store.assert_called_once()

    def test_a_config_left_beside_the_program_stops_the_start(self):
        # nur die Datenbank ist umgezogen: sonst gälten still die Vorgaben
        write(os.path.join(self.program, CONFIG_NAME), b"{}")
        write(os.path.join(self.home, DB_NAME))
        store = mock.Mock()
        with self.assertRaisesRegex(
            SystemExit, "Konfiguration .* fehlt, die bisherige"
        ):
            self.import_ha(store)
        store.assert_not_called()

    def old_backup(self):
        folder = os.path.join(self.program, "backups")
        os.mkdir(folder)
        write(os.path.join(folder, "energie-20260101-030000.db"))
        write(os.path.join(self.home, DB_NAME))
        return folder

    def test_backups_left_beside_the_program_are_named(self):
        folder = self.old_backup()
        with self.assertLogs(program.LOG, "WARNING") as logs:
            self.import_ha().assert_called_once()
        self.assertIn(f"noch Sicherungen: {folder}", "".join(logs.output))

    def test_a_backup_folder_still_in_use_is_not_reported(self):
        folder = self.old_backup()
        with open(os.path.join(self.home, CONFIG_NAME), "w", encoding="utf-8") as fh:
            json.dump({"backup_dir": folder}, fh)
        with self.assertLogs(program.LOG, "INFO") as logs:
            self.import_ha()
        self.assertNotIn("Sicherungen", "".join(logs.output))

    def test_a_copied_config_with_the_old_one_left_over_starts(self):
        write(os.path.join(self.program, CONFIG_NAME), b"{}")
        write(os.path.join(self.home, CONFIG_NAME), b"{}")
        write(os.path.join(self.home, DB_NAME))
        self.import_ha().assert_called_once()

    def test_backups_in_a_folder_of_their_own_are_named_too(self):
        folder = os.path.join(self.program, "sicherung")
        os.mkdir(folder)
        write(os.path.join(folder, "energie-20260101-030000.db"))
        write(os.path.join(self.home, DB_NAME))
        with open(os.path.join(self.home, CONFIG_NAME), "w", encoding="utf-8") as fh:
            json.dump({"backup_dir": "sicherung"}, fh)
        with self.assertLogs(program.LOG, "WARNING") as logs:
            self.import_ha()
        self.assertIn(f"noch Sicherungen: {folder}", "".join(logs.output))

    def test_the_backup_folder_of_the_config_left_behind_is_named(self):
        folder = os.path.join(self.program, "sicherung")
        os.mkdir(folder)
        write(os.path.join(folder, "energie-20260101-030000.db"))
        with open(os.path.join(self.program, CONFIG_NAME), "w", encoding="utf-8") as fh:
            json.dump({"backup_dir": "sicherung"}, fh)
        write(os.path.join(self.home, CONFIG_NAME), b"{}")
        write(os.path.join(self.home, DB_NAME))
        with self.assertLogs(program.LOG, "WARNING") as logs:
            self.import_ha()
        self.assertIn(f"noch Sicherungen: {folder}", "".join(logs.output))

    def test_other_databases_in_the_old_backup_folder_are_no_backups(self):
        os.mkdir(os.path.join(self.program, "backups"))
        write(os.path.join(self.program, "backups", "fremd.db"))
        write(os.path.join(self.home, CONFIG_NAME), b"{}")
        write(os.path.join(self.home, DB_NAME))
        with self.assertLogs(program.LOG, "INFO") as logs:
            self.import_ha()
        self.assertNotIn("Sicherungen", "".join(logs.output))

    def start_beside_old_config(self, content):
        write(os.path.join(self.program, CONFIG_NAME), content)
        write(os.path.join(self.home, CONFIG_NAME), b"{}")
        write(os.path.join(self.home, DB_NAME))
        with self.assertLogs(program.LOG, "WARNING") as logs:
            self.import_ha().assert_called_once()
        self.assertIn("nicht lesbar", "".join(logs.output))

    def test_a_broken_old_config_does_not_stop_a_moved_installation(self):
        self.start_beside_old_config(b"{")

    def test_an_old_config_of_the_wrong_type_does_not_stop_it_either(self):
        self.start_beside_old_config(b"null")

    def test_a_moved_config_without_its_database_stops_the_start(self):
        folder = self.program
        self.config(CONFIG_NAME, OLD_DB)
        write(os.path.join(folder, OLD_DB))
        with self.assertRaisesRegex(SystemExit, "die bisherige liegt in .*alt"):
            self.import_ha()
        self.assertEqual(os.listdir(self.home), [CONFIG_NAME])

    def test_an_empty_file_in_the_data_folder_does_not_count_as_moved(self):
        write(os.path.join(self.program, DB_NAME))
        write(os.path.join(self.home, DB_NAME), b"")
        with self.assertRaisesRegex(SystemExit, "die bisherige liegt in"):
            self.import_ha()

    def test_an_empty_file_beside_the_program_does_not_stop_the_start(self):
        write(os.path.join(self.program, DB_NAME), b"")
        with self.assertLogs(program.LOG, "WARNING") as logs:
            store = self.import_ha()
        store.assert_called_once()
        self.assertIn("Noch keine Datenbank", "".join(logs.output))

    def test_the_password_reset_names_the_database_left_behind(self):
        write(os.path.join(self.program, DB_NAME))
        with self.assertRaisesRegex(SystemExit, "die bisherige liegt in"):
            self.opened({program.HOME_ENV: self.home})

    def test_a_database_in_the_data_folder_is_used(self):
        folder = self.program
        write(os.path.join(folder, DB_NAME))
        new = os.path.join(self.home, DB_NAME)
        write(new)
        self.assertEqual(self.import_ha().call_args.args[0], new)

    def test_a_fresh_data_folder_starts_and_says_so(self):
        with self.assertLogs(program.LOG, "WARNING") as logs:
            store = self.import_ha()
        store.assert_called_once()
        self.assertIn("Keine Konfiguration", "".join(logs.output))
        self.assertIn("Noch keine Datenbank", "".join(logs.output))

    def test_an_empty_config_variable_counts_as_unset(self):
        config = self.config(CONFIG_NAME, "daten.db")
        env = {program.HOME_ENV: self.home, program.CONFIG_ENV: ""}
        self.assertEqual(self.opened(env)[0], config)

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
