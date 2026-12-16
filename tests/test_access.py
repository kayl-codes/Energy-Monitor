# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Freigabe-Modell: Regeln in energie/access.py und Konten-Spalten im Speicher."""

import gc
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from energie import flows
from energie import store as store_module
from energie.access import (
    DEFAULT_FLAGS,
    clean_access,
    clean_flags,
    dump_access,
    flags_of,
    group_id,
    is_damaged,
    load_access,
    load_flags,
    scope_for,
)
from energie.store import Store

ADMIN_USER = {"name": "Chef", "role": "admin", "access": None}
GROUPS = [
    {"id": 1, "members": ["c1", "c2"]},
    {"id": 2, "members": ["c2", "c3"]},
]
CIRCUITS = ["c1", "c2", "c3"]


class ScopeTest(unittest.TestCase):
    def test_admin_sees_everything(self):
        self.assertIsNone(scope_for(ADMIN_USER, CIRCUITS, GROUPS))

    def test_user_without_list_sees_everything(self):
        # Altkonten vor dem Freigabe-Modell
        user = {"role": "user", "access": None}
        self.assertIsNone(scope_for(user, CIRCUITS, GROUPS))

    def test_user_without_access_key_sees_nothing(self):
        # ein fehlender Schlüssel ist keine Freigabe „alle“
        scope = scope_for({"role": "user", "flags": {}}, CIRCUITS, GROUPS)
        self.assertIsNotNone(scope)
        self.assertEqual(scope["allowed"], set())
        self.assertEqual(scope["groups"], set())

    def test_user_with_empty_list_sees_nothing(self):
        # so speichern die Trigger neue und herabgestufte Benutzer
        user = {"role": "user", "access": [], "flags": {}}
        scope = scope_for(user, CIRCUITS, GROUPS)
        self.assertEqual(scope["allowed"], set())
        self.assertEqual(scope["groups"], set())

    def test_user_with_list_sees_only_those_circuits(self):
        user = {"role": "user", "access": ["c1"], "flags": {}}
        scope = scope_for(user, CIRCUITS, GROUPS)
        self.assertEqual(scope["allowed"], {"c1"})

    def test_group_only_visible_when_all_members_are_granted(self):
        user = {"role": "user", "access": ["c1", "c2"], "flags": {}}
        scope = scope_for(user, CIRCUITS, GROUPS)
        self.assertEqual(scope["groups"], {1})

    def test_empty_group_is_never_visible(self):
        user = {"role": "user", "access": CIRCUITS, "flags": {}}
        scope = scope_for(user, CIRCUITS, [{"id": 3, "members": []}])
        self.assertEqual(scope["groups"], set())

    def test_unknown_circuit_in_list_is_ignored(self):
        user = {"role": "user", "access": ["c1", "geist"], "flags": {}}
        scope = scope_for(user, CIRCUITS, GROUPS)
        self.assertEqual(scope["allowed"], {"c1"})

    def test_unknown_role_sees_nothing(self):
        user = {"role": "gast", "access": None, "flags": {}}
        scope = scope_for(user, CIRCUITS, GROUPS)
        self.assertEqual(scope["allowed"], set())
        self.assertEqual(scope["groups"], set())

    def test_missing_account_sees_nothing(self):
        scope = scope_for(None, CIRCUITS, GROUPS)
        self.assertIsNotNone(scope)
        self.assertEqual(scope["allowed"], set())
        self.assertEqual(scope["groups"], set())


class FlagsTest(unittest.TestCase):
    def test_missing_flags_count_as_not_granted(self):
        self.assertEqual(
            flags_of({}), {"totals": False, "alarms": False, "export": False}
        )

    def test_non_boolean_flag_counts_as_not_granted(self):
        flags = flags_of({"flags": {"totals": "ja", "alarms": True}})
        self.assertFalse(flags["totals"])
        self.assertTrue(flags["alarms"])

    def test_clean_flags_fills_defaults(self):
        self.assertEqual(
            clean_flags(None), {"totals": False, "alarms": True, "export": False}
        )
        self.assertTrue(clean_flags({"export": True})["export"])
        self.assertTrue(clean_flags({"export": True})["alarms"])

    def test_unknown_flag_key_is_refused(self):
        # ein Tippfehler darf nicht still den Standard speichern
        with self.assertRaises(ValueError):
            clean_flags({"alrams": False})

    def test_flags_of_non_object_counts_as_denied(self):
        denied = {"totals": False, "alarms": False, "export": False}
        results = [flags_of({"flags": broken}) for broken in ("kaputt", [1], 5)]
        self.assertEqual(results, [denied] * 3)

    def test_clean_flags_refuses_non_boolean(self):
        with self.assertRaises(TypeError):
            clean_flags({"totals": 1})
        with self.assertRaises(TypeError):
            clean_flags(["totals"])


class CleanAccessTest(unittest.TestCase):
    def test_none_means_everything(self):
        self.assertIsNone(clean_access(None, CIRCUITS))

    def test_list_is_sorted_and_unique(self):
        self.assertEqual(clean_access(["c3", "c1", "c3"], CIRCUITS), ["c1", "c3"])

    def test_unknown_circuit_is_refused(self):
        with self.assertRaises(ValueError):
            clean_access(["geist"], CIRCUITS)

    def test_wrong_types_are_refused(self):
        with self.assertRaises(TypeError):
            clean_access("c1", CIRCUITS)
        with self.assertRaises(TypeError):
            clean_access([1], CIRCUITS)


class StoredJsonTest(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(load_access(dump_access(["c1"])), ["c1"])
        self.assertIsNone(load_access(dump_access(None)))
        self.assertEqual(load_flags(None), {})

    def test_damaged_stored_json_grants_nothing(self):
        self.assertEqual(load_access("{kaputt"), [])
        self.assertEqual(load_access('{"a": 1}'), [])
        self.assertEqual(load_access("[1, 2]"), [])
        self.assertEqual(load_access("[" * 100000), [])  # zu tief verschachtelt
        self.assertEqual(load_flags("[1]"), {})

    def test_is_damaged_agrees_with_loaders(self):
        # eine Liste mit Nicht-Text ist defekt, genau wie load_access sie ablehnt
        self.assertTrue(is_damaged("[1]", list))
        self.assertTrue(is_damaged('["a", null]', list))
        self.assertFalse(is_damaged('["c1"]', list))
        self.assertFalse(is_damaged(None, list))
        self.assertTrue(is_damaged('{"alarms": "ja"}', dict))
        self.assertTrue(
            is_damaged(42, list)
        )  # Spalte ist eine Zahl, keine Zeichenkette
        self.assertEqual(load_access(42), [])

    def test_blob_column_is_damaged_not_json(self):
        # json.loads nimmt Bytes an: ein BLOB mit gültigem JSON darf trotzdem keine Rechte geben
        blob = b'["c1"]'
        self.assertTrue(is_damaged(blob, list))
        self.assertEqual(load_access(blob), [])
        self.assertTrue(is_damaged(b'{"alarms": true}', dict))
        self.assertEqual(load_flags(b'{"alarms": true}'), {})

    def test_group_id_only_takes_ascii_digits(self):
        self.assertEqual(group_id("g3"), 3)
        self.assertIsNone(group_id("g²"))
        self.assertIsNone(group_id("c3"))


class ReservedKeysTest(unittest.TestCase):
    def test_source_keys_are_not_group_keys(self):
        self.assertEqual({group_id(key) for key in flows.SOURCE_KEYS}, {None})


class DefaultAccessTest(unittest.TestCase):
    """Die Freigaben im Speicher: neue und herabgestufte Benutzer sehen nichts."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "a.db")
        self.store = Store(self.path, [], 0.3)
        self.addCleanup(self.store._db.close)
        self.store.add_account("Chef", "admin", "pw", 1)
        self.store.add_account("Chef2", "admin", "pw", 1)

    def raw(self, sql, params=()):
        """Direkter SQL-Schreibzugriff unter Umgehung der Store-Methoden (prüft die Trigger)."""
        self.store._db.execute(sql, params)
        self.store._db.commit()

    def test_new_user_without_list_sees_nothing(self):
        self.store.add_account("Gast", "user", "pw", 1)
        self.assertEqual(self.store.account("Gast")["access"], [])

    def test_new_admin_without_list_stays_unrestricted(self):
        self.assertIsNone(self.store.account("Chef")["access"])

    def test_raw_insert_of_user_without_list_gets_empty_list(self):
        self.raw(
            "INSERT INTO account(name, role, pw, created) VALUES ('Roh', 'user', 'pw', 1)"
        )
        self.assertEqual(self.store.account("Roh")["access"], [])

    def test_raw_demotion_gets_empty_list(self):
        self.raw("UPDATE account SET role = 'user' WHERE name = 'Chef2'")
        self.assertEqual(self.store.account("Chef2")["access"], [])

    def test_stored_list_and_flags_come_back(self):
        self.store.add_account(
            "Gast", "user", "pw", 1, access=["c1"], flags={"export": True}
        )
        account = self.store.account("Gast")
        self.assertEqual(account["access"], ["c1"])
        self.assertTrue(account["flags"]["export"])

    def test_demotion_without_list_clears_to_nothing(self):
        self.assertTrue(self.store.set_account_role("Chef2", "user"))
        self.assertEqual(self.store.account("Chef2")["access"], [])

    def test_demotion_clears_a_stored_list(self):
        # eine Liste aus der Zeit als Administrator greift nach der Herabstufung nicht weiter
        self.assertTrue(self.store.set_account_access("Chef2", ["c1"], DEFAULT_FLAGS))
        self.assertEqual(self.store.account("Chef2")["access"], ["c1"])
        self.assertTrue(self.store.set_account_role("Chef2", "user"))
        self.assertEqual(self.store.account("Chef2")["access"], [])

    def test_demotion_through_set_password_clears_list(self):
        self.assertTrue(self.store.set_account_access("Chef2", ["c1"], DEFAULT_FLAGS))
        self.assertEqual(self.store.account("Chef2")["access"], ["c1"])
        self.store.set_password("Chef2", "neu", role="user")
        self.assertEqual(self.store.account("Chef2")["access"], [])

    def test_malformed_access_value_is_refused_not_stored(self):
        # eine Zeichenkette statt Liste würde beim Lesen still zu „nichts“
        self.store.add_account("Gast", "user", "pw", 1, access=["c1"])
        with self.assertRaises(TypeError):
            self.store.set_account_access("Gast", "c1", DEFAULT_FLAGS)
        self.assertEqual(self.store.account("Gast")["access"], ["c1"])

    def test_password_change_without_role_keeps_user_list(self):
        self.store.add_account("Gast", "user", "pw", 1, access=["c1"])
        self.store.set_password("Gast", "neu")
        self.assertEqual(self.store.account("Gast")["access"], ["c1"])

    def test_upgrade_replaces_old_demotion_trigger(self):
        # eine Datenbank mit dem alten Trigger v1: Start ersetzt ihn durch v2
        self.store._db.close()
        old = os.path.join(self.tmp.name, "v1.db")
        raw = sqlite3.connect(old)
        raw.execute(
            "CREATE TABLE account (name TEXT PRIMARY KEY COLLATE NOCASE, role TEXT NOT NULL, "
            "pw TEXT NOT NULL, created INTEGER NOT NULL, access TEXT, flags TEXT)"
        )
        raw.execute(
            "CREATE TRIGGER account_access_demote_v1 AFTER UPDATE OF role ON account "
            "WHEN NEW.role = 'user' AND OLD.role != 'user' AND NEW.access IS NULL BEGIN "
            "UPDATE account SET access = '[]' WHERE name = NEW.name; END"
        )
        raw.execute(
            "INSERT INTO account (name, role, pw, created, access) "
            "VALUES ('Chef', 'admin', 'pw', 1, '[\"c1\"]')"
        )
        raw.commit()
        raw.close()
        upgraded = Store(old, [], 0.3)
        self.addCleanup(upgraded._db.close)
        names = [
            row[0]
            for row in upgraded._db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' "
                "AND name LIKE 'account_access_demote%'"
            )
        ]
        self.assertEqual(names, ["account_access_demote_v2"])
        # Verhalten statt Name: nach dem Upgrade leert eine Herabstufung eine gesetzte Liste
        upgraded._write("UPDATE account SET role = 'user' WHERE name = ?", ("Chef",))
        access = upgraded._one("SELECT access FROM account WHERE name = ?", ("Chef",))
        self.assertEqual(access[0], "[]")

    def test_first_admin_gets_default_flags(self):
        # der Erstadmin wird später herabgestuft: seine Schalter müssen die Standardwerte sein
        fresh = Store(os.path.join(self.tmp.name, "frisch.db"), [], 0.3)
        self.addCleanup(fresh._db.close)
        self.assertTrue(
            fresh.create_first_admin(
                ("Erst", "admin", "pw", 1),
                ("auth_emergency", "x"),
                ("schluessel", "Erst", 9_999_999_999),
            )
        )
        fresh.add_account("Zweit", "admin", "pw", 1)
        self.assertTrue(fresh.set_account_role("Erst", "user"))
        self.assertEqual(
            fresh.account("Erst")["flags"],
            {"totals": False, "alarms": True, "export": False},
        )

    def test_promotion_to_admin_keeps_list_but_is_unrestricted(self):
        self.store.add_account("Gast", "user", "pw", 1, access=["c1"])
        self.assertTrue(self.store.set_account_role("Gast", "admin"))
        self.assertEqual(self.store.account("Gast")["access"], ["c1"])
        self.assertIsNone(scope_for(self.store.account("Gast"), CIRCUITS, GROUPS))

    def test_last_admin_cannot_be_demoted(self):
        self.assertTrue(self.store.set_account_role("Chef2", "user"))
        self.assertFalse(self.store.set_account_role("Chef", "user"))
        self.assertEqual(self.store.account("Chef")["role"], "admin")

    def test_set_access_unknown_account_reports_false(self):
        self.assertFalse(
            self.store.set_account_access("Niemand", ["c1"], DEFAULT_FLAGS)
        )

    def test_set_access_none_for_user_means_nothing_not_everything(self):
        self.store.add_account("Gast", "user", "pw", 1, access=["c1"])
        self.assertTrue(self.store.set_account_access("Gast", None, DEFAULT_FLAGS))
        self.assertEqual(self.store.account("Gast")["access"], [])

    def test_set_access_none_for_admin_stays_unrestricted(self):
        self.assertTrue(self.store.set_account_access("Chef", None, DEFAULT_FLAGS))
        self.assertIsNone(self.store.account("Chef")["access"])

    def test_flags_default_when_none_given(self):
        self.store.add_account("Gast", "user", "pw", 1)
        self.assertEqual(
            self.store.account("Gast")["flags"],
            {"totals": False, "alarms": True, "export": False},
        )
        self.store.set_account_access("Gast", ["c1"], {"export": True})
        self.assertEqual(self.store.account("Gast")["access"], ["c1"])
        self.assertEqual(
            self.store.account("Gast")["flags"], dict(DEFAULT_FLAGS, export=True)
        )

    def test_malformed_stored_values_read_as_nothing(self):
        self.store.add_account("Gast", "user", "pw", 1, access=["c1"])
        self.raw(
            "UPDATE account SET access = '{kaputt', flags = '[1]' WHERE name = 'Gast'"
        )
        with self.assertLogs("energie", level="WARNING") as logs:
            account = self.store.account("Gast")
        self.assertIn(
            "Gast", logs.output[0]
        )  # der Name steht im Protokoll, die Werte nicht
        self.assertEqual(account["access"], [])
        self.assertEqual(account["flags"], {})
        scope = scope_for(account, CIRCUITS, GROUPS)
        self.assertIsNotNone(scope)
        self.assertEqual(scope["allowed"], set())

    def test_store_refuses_malformed_access(self):
        with self.assertRaises(TypeError):
            self.store.add_account("Roh", "user", "pw", 1, access="c1")
        self.assertIsNone(self.store.account("Roh"))

    def test_store_refuses_unknown_flag_key(self):
        with self.assertRaises(ValueError):
            self.store.add_account("Roh", "user", "pw", 1, flags={"alrams": False})
        self.assertIsNone(self.store.account("Roh"))

    def test_reopening_store_keeps_triggers_working(self):
        self.store._db.close()
        reopened = Store(self.path, [], 0.3)
        self.addCleanup(reopened._db.close)
        reopened.add_account("Gast", "user", "pw", 1)
        self.assertEqual(reopened.account("Gast")["access"], [])

    def test_old_database_gets_the_columns(self):
        # eine Datenbank ohne die neuen Spalten: Start ergänzt sie, ohne Daten zu verlieren
        self.store._db.close()
        old = os.path.join(self.tmp.name, "old.db")
        raw = sqlite3.connect(old)
        raw.execute(
            "CREATE TABLE account (name TEXT PRIMARY KEY COLLATE NOCASE, role TEXT NOT NULL, "
            "pw TEXT NOT NULL, created INTEGER NOT NULL)"
        )
        raw.execute("INSERT INTO account VALUES ('Alt', 'user', 'pw', 1)")
        raw.commit()
        raw.close()
        migrated = Store(old, [], 0.3)
        self.addCleanup(migrated._db.close)
        altkonto = migrated.account("Alt")
        self.assertIsNone(altkonto["access"])  # Altkonto: alles sichtbar
        self.assertEqual(altkonto["flags"], {})
        migrated.add_account("Neu", "user", "pw", 1)
        self.assertEqual(migrated.account("Neu")["access"], [])


class MigrationRollbackTest(unittest.TestCase):
    """Eine fehlgeschlagene Migration rollt ganz zurück und gibt die Sperre wieder frei."""

    def test_failed_migration_rolls_back_and_releases_lock(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "alt.db")
        raw = sqlite3.connect(path)
        raw.execute(
            "CREATE TABLE account (name TEXT PRIMARY KEY COLLATE NOCASE, role TEXT NOT NULL, "
            "pw TEXT NOT NULL, created INTEGER NOT NULL)"
        )
        raw.commit()
        raw.close()
        with (
            mock.patch.object(store_module, "SQL_ACCESS_DEMOTE", "NOT SQL"),
            self.assertRaises(sqlite3.OperationalError),
        ):
            Store(path, [], 0.3)
        gc.collect()  # der Speicher des fehlgeschlagenen Starts hält die Datei sonst offen
        check = sqlite3.connect(path)
        self.addCleanup(check.close)
        columns = {row[1] for row in check.execute("PRAGMA table_info(account)")}
        self.assertNotIn("access", columns)  # alles zurückgerollt
        check.execute(
            "INSERT INTO account(name, role, pw, created) VALUES ('Alt', 'user', 'pw', 1)"
        )
        check.commit()  # die Sperre ist frei
        store = Store(
            path, [], 0.3
        )  # ein zweiter Start ohne Fehler holt die Migration nach
        self.addCleanup(store._db.close)
        self.assertIsNone(store.account("Alt")["access"])  # Altkonto ohne Liste


if __name__ == "__main__":
    unittest.main()
