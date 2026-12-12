# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Zugriff der Benutzerkonten auf Kreise und Gruppen, Rolle Manager, Freigaben."""

import os
import sqlite3
import tempfile
import unittest

from energie import access, auth_http, export, flows, store
from energie.alarms import KIND_CHANNEL, KIND_GROUP
from energie.auth import ADMIN, MANAGER, USER, Auth, Throttle
from energie.store import Store

HERE = ("127.0.0.1", 1)
PW = "geheim-123"
CIRCUITS = {"kueche", "wohnzi", "waschm", "trockner", "garage"}
GROUPS = [
    {"id": 1, "name": "Erdgeschoss", "members": ["kueche", "wohnzi"], "alarm_w": None},
    {"id": 2, "name": "Keller", "members": ["waschm", "trockner"], "alarm_w": None},
]


def user(access_keys, flags=None, role=USER):
    # ohne Angabe gelten die Standardfreigaben, wie beim Anlegen eines Kontos
    return {
        "name": "Anna",
        "role": role,
        "access": access_keys,
        "flags": access.DEFAULT_FLAGS if flags is None else flags,
    }


def scope(access_keys, flags=None):
    return access.scope_for(user(access_keys, flags), CIRCUITS, GROUPS)


class ScopeTest(unittest.TestCase):
    def test_admin_manager_and_unrestricted_user_see_everything(self):
        self.assertIsNone(access.scope_for(user(None, role=ADMIN), CIRCUITS, GROUPS))
        self.assertIsNone(access.scope_for(user([], role=MANAGER), CIRCUITS, GROUPS))
        self.assertIsNone(access.scope_for(user(None), CIRCUITS, GROUPS))
        self.assertIsNone(access.scope_for(None, CIRCUITS, GROUPS))

    def test_group_is_visible_only_when_all_members_are_allowed(self):
        partial = scope(["kueche", "wohnzi", "waschm"])
        self.assertEqual(
            partial["groups"], {1}
        )  # Erdgeschoss vollständig, Keller nicht
        self.assertEqual(partial["allowed"], {"kueche", "wohnzi", "waschm"})

    def test_unknown_keys_and_mains_are_not_allowed(self):
        found = scope(["kueche", "hauptphase-l1", "unbekannt"])
        self.assertEqual(found["allowed"], {"kueche"})

    def test_unknown_role_sees_nothing(self):
        # eine unbekannte Rolle in der Datenbank darf nicht als unbeschränkt gelten
        found = access.scope_for(user(None, role="gast"), CIRCUITS, GROUPS)
        self.assertIsNotNone(found)
        self.assertEqual(found["allowed"], set())

    def test_defective_flags_count_as_not_granted(self):
        # fehlende oder defekte Angaben zählen als nicht freigegeben (auch Alarme)
        flags = scope(["kueche"], {"totals": "ja", "export": 1})["flags"]
        self.assertEqual(flags, {"totals": False, "alarms": False, "export": False})


class RestrictTest(unittest.TestCase):
    def setUp(self):
        self.summary = {
            "period": {"start": 1},
            "channels": [
                {"key": "kueche", "kind": "circuit"},
                {"key": "waschm", "kind": "circuit"},
                {"key": "L1", "kind": "main"},
            ],
            "groups": [{"id": 1, "key": "g1"}, {"id": 2, "key": "g2"}],
            "phases": [{"phase": "L1"}],
            "totals": {"mains_kwh": 9.0},
            "energy": {"kwh": {"house": 3.0}},
            "source": "sim",
        }
        self.series = {
            "period": {},
            "series": {
                "kueche": {"kwh": [1]},
                "waschm": {"kwh": [2]},
                "L1": {"kwh": [5]},
                "g1": {"kwh": [1]},
                "g2": {"kwh": [2]},
                "house": {"kwh": [3]},
            },
        }

    def test_fully_granted_group_is_kept_with_and_without_totals(self):
        out = access.restrict_summary(self.summary, scope(["kueche", "wohnzi"]))
        self.assertEqual([g["id"] for g in out["groups"]], [1])
        flags = {"totals": True}
        out = access.restrict_summary(self.summary, scope(["kueche", "wohnzi"], flags))
        self.assertEqual([g["id"] for g in out["groups"]], [1])

    def test_export_without_totals_builds_rows(self):
        # Export mit Freigabe, aber ohne Gesamtwerte: kein fehlender "energy"-Schlüssel
        named = dict(
            self.summary,
            channels=[
                dict(c, name=c["key"], kwh=1.0, cost=0.5)
                for c in self.summary["channels"]
            ],
        )
        cut = access.restrict_summary(named, scope(["kueche"], {"export": True}))
        self.assertNotIn("energy", cut)
        rows = export.summary_rows(cut, export.parse_options({}))
        cells = [
            cell for row in rows[1:] for cell in row
        ]  # Datenzeilen, nicht nur die Kopfzeile
        self.assertIn("kueche", cells)
        self.assertNotIn("garage", cells)

    def test_summary_without_totals_keeps_only_allowed_circuits_and_full_groups(self):
        out = access.restrict_summary(self.summary, scope(["kueche"]))
        self.assertEqual([c["key"] for c in out["channels"]], ["kueche"])
        self.assertEqual([g["id"] for g in out["groups"]], [])
        for hidden in ("phases", "totals", "energy", "source"):
            self.assertNotIn(hidden, out)
        self.assertEqual(out["period"], {"start": 1})

    def test_totals_flag_adds_house_figures_but_no_other_circuits(self):
        out = access.restrict_summary(self.summary, scope(["kueche"], {"totals": True}))
        self.assertEqual(out["totals"], {"mains_kwh": 9.0})
        # Hauptphasen gehören zu den Gesamtwerten, andere Kreise bleiben verborgen
        self.assertEqual([c["key"] for c in out["channels"]], ["kueche", "L1"])

    def test_series_drops_other_circuits_sources_and_partial_groups(self):
        out = access.restrict_series(self.series, scope(["kueche", "waschm"]))
        self.assertEqual(set(out["series"]), {"kueche", "waschm"})

    def test_series_with_totals_keeps_mains_and_sources_but_not_other_circuits(self):
        out = access.restrict_series(self.series, scope(["kueche"], {"totals": True}))
        self.assertEqual(set(out["series"]), {"kueche", "L1", "house"})

    def test_alarms_follow_the_flag_and_the_allowed_refs(self):
        log = {
            "log": [
                {"kind": KIND_CHANNEL, "ref": "kueche"},
                {"kind": KIND_CHANNEL, "ref": "garage"},
                {"kind": KIND_GROUP, "ref": "1"},
                {"kind": KIND_GROUP, "ref": "2"},
            ],
            "warnings": ["mDNS läuft nicht"],
        }
        shown = access.restrict_alarms(log, scope(["kueche", "wohnzi"]))
        self.assertEqual(
            shown["log"],
            [{"kind": KIND_CHANNEL, "ref": "kueche"}, {"kind": KIND_GROUP, "ref": "1"}],
        )  # Kreis kueche und Gruppe 1, sonst nichts
        self.assertEqual(shown["warnings"], [])
        off = access.restrict_alarms(log, scope(["kueche"], {"alarms": False}))
        self.assertEqual(off["log"], [])

    def test_unrestricted_answers_pass_unchanged(self):
        self.assertIs(access.restrict_summary(self.summary, None), self.summary)
        self.assertIs(access.restrict_series(self.series, None), self.series)

    def test_export_needs_the_export_flag(self):
        with self.assertRaises(PermissionError):
            access.check_export(scope(["kueche"]))
        access.check_export(scope(["kueche"], {"export": True}))
        access.check_export(None)


class CleanTest(unittest.TestCase):
    def test_access_is_sorted_unique_list_or_none(self):
        self.assertIsNone(access.clean_access(None, CIRCUITS))
        self.assertEqual(
            access.clean_access(["waschm", "kueche", "kueche"], CIRCUITS),
            ["kueche", "waschm"],
        )

    def test_unknown_or_wrong_access_is_refused(self):
        with self.assertRaises(ValueError):
            access.clean_access(["niemand"], CIRCUITS)
        with self.assertRaises(TypeError):
            access.clean_access("kueche", CIRCUITS)
        with self.assertRaises(TypeError):
            access.clean_access([1], CIRCUITS)

    def test_flags_default_and_must_be_booleans(self):
        self.assertEqual(access.clean_flags(None), access.DEFAULT_FLAGS)
        self.assertEqual(
            access.clean_flags({"export": True}),
            access.DEFAULT_FLAGS | {"export": True},
        )
        with self.assertRaises(TypeError):
            access.clean_flags({"totals": "ja"})
        with self.assertRaises(TypeError):
            access.clean_flags(["totals"])

    def test_damaged_stored_access_fails_closed(self):
        self.assertEqual(access.load_access("kein json"), [])
        self.assertEqual(access.load_access('[["x"], {}]'), [])
        self.assertEqual(access.load_access('["kueche"]'), ["kueche"])
        self.assertEqual(access.load_access('"text"'), [])
        self.assertIsNone(access.load_access(None))
        self.assertEqual(access.load_flags("kein json"), {})


class AccountRulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(os.path.join(self.tmp.name, "a.db"), [], 0.3)
        self.addCleanup(self.store._db.close)
        self.auth = Auth(
            self.store, Throttle(clock=lambda: 0.0), clock=lambda: 1_000_000.0
        )
        self.session, _token = self.auth.setup("Chef", PW, self.auth.setup_code, HERE)
        self.auth.add_user("Leiter", MANAGER, PW, actor=ADMIN)
        self.auth.add_user("Gast", USER, PW, actor=ADMIN)
        self.known = CIRCUITS

    def account(self, name):
        return next(a for a in self.auth.users() if a["name"] == name)

    def test_new_user_sees_nothing_until_circuits_are_granted(self):
        self.assertEqual(self.account("Gast")["access"], [])
        self.assertIsNone(self.account("Leiter")["access"])

    def test_demoted_account_loses_unrestricted_access(self):
        # Manager hat bisher NULL (unbeschränkt); als Benutzer darf er nichts sehen
        self.assertIsNone(self.account("Leiter")["access"])
        self.auth.set_role("Leiter", USER, actor=ADMIN)
        self.assertEqual(self.account("Leiter")["access"], [])

    def test_manager_grants_circuits_to_users(self):
        self.auth.set_access(
            "Gast", ["kueche"], {"export": True}, self.known, actor=MANAGER
        )
        self.assertEqual(self.account("Gast")["access"], ["kueche"])
        self.assertTrue(self.account("Gast")["flags"]["export"])

    def test_set_access_without_list_is_refused(self):
        with self.assertRaises(TypeError):
            self.auth.set_access("Gast", None, None, self.known, actor=ADMIN)
        self.assertEqual(self.account("Gast")["access"], [])

    def test_access_is_only_for_users_and_only_known_circuits(self):
        with self.assertRaises(ValueError):
            self.auth.set_access("Leiter", ["kueche"], None, self.known, actor=ADMIN)
        with self.assertRaises(ValueError):
            self.auth.set_access("Gast", ["niemand"], None, self.known, actor=ADMIN)

    def test_manager_cannot_touch_administrators(self):
        self.auth.add_user("Zweit", ADMIN, PW, actor=ADMIN)
        calls = (
            lambda: self.auth.add_user("Neu", ADMIN, PW, actor=MANAGER),
            lambda: self.auth.set_role("Zweit", USER, actor=MANAGER),
            lambda: self.auth.set_role("Gast", ADMIN, actor=MANAGER),
            lambda: self.auth.reset_password("Zweit", PW, actor=MANAGER),
            lambda: self.auth.delete_user("Zweit", "Leiter", actor=MANAGER),
        )
        for call in calls:
            with self.assertRaises(PermissionError):
                call()

    def test_manager_manages_users_and_managers(self):
        self.auth.set_role("Gast", MANAGER, actor=MANAGER)
        self.auth.reset_password("Gast", PW, actor=MANAGER)
        self.auth.delete_user("Gast", "Leiter", actor=MANAGER)
        self.assertNotIn("Gast", [a["name"] for a in self.auth.users()])

    def test_last_admin_stays_even_for_admins(self):
        with self.assertRaises(ValueError):
            self.auth.set_role("Chef", USER, actor=ADMIN)
        with self.assertRaises(ValueError):
            self.auth.delete_user("Chef", "Leiter", actor=ADMIN)

    def test_session_carries_access_and_flags(self):
        self.auth.set_access(
            "Gast", ["kueche"], {"alarms": False}, self.known, actor=ADMIN
        )
        session = self.auth.login("Gast", PW, HERE)
        user = self.auth.user_for(session)
        self.assertEqual(user["access"], ["kueche"])
        self.assertFalse(user["flags"]["alarms"])


class MigrationTest(unittest.TestCase):
    """Eine Datenbank der Vorversion öffnet sich mit den neuen Spalten; ihre Konten bleiben offen."""

    def test_old_accounts_keep_seeing_everything(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)  # läuft nach dem Schließen der Datenbank (LIFO)
        path = os.path.join(tmp.name, "alt.db")
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute(
            "CREATE TABLE account (name TEXT PRIMARY KEY COLLATE NOCASE, "
            "role TEXT NOT NULL, pw TEXT NOT NULL, created INTEGER NOT NULL)"
        )
        db.execute("INSERT INTO account VALUES ('Gast', 'user', 'x', 1)")
        db.commit()
        db.close()
        store = Store(path, [], 0.3)
        self.addCleanup(store._db.close)
        (guest,) = store.accounts()
        self.assertIsNone(guest["access"])
        self.assertEqual(guest["flags"], {})
        user = {"role": "user", "access": guest["access"], "flags": guest["flags"]}
        self.assertIsNone(access.scope_for(user, CIRCUITS, GROUPS))


class RefusalTest(unittest.TestCase):
    def test_manager_gets_configuration_but_not_connectors_sources_or_system(self):
        for method, path in (
            ("POST", "/api/channel"),
            ("POST", "/api/group"),
            ("POST", "/api/price"),
            ("POST", "/api/push"),
            ("POST", "/api/alarm-settings"),
            ("POST", "/api/auth/users/access"),
            ("GET", "/api/auth/users"),
        ):
            self.assertIsNone(auth_http.refusal(method, path, {"role": MANAGER}), path)
        for method, path in (
            ("POST", "/api/connectors"),
            ("POST", "/api/sources"),
            ("POST", "/api/system"),
            ("POST", "/api/update"),
            ("POST", "/api/auth/token"),
            ("GET", "/api/connectors"),
        ):
            self.assertEqual(
                auth_http.refusal(method, path, {"role": MANAGER})[0], 403, path
            )

    def test_user_cannot_change_configuration(self):
        self.assertEqual(
            auth_http.refusal("POST", "/api/channel", {"role": USER})[0], 403
        )
        self.assertIsNone(auth_http.refusal("GET", "/api/summary", {"role": USER}))

    def test_managers_may_export_csv(self):
        self.assertIsNone(
            auth_http.refusal("GET", "/api/export.csv", {"role": MANAGER})
        )


class CostAndExportTest(unittest.TestCase):
    def setUp(self):
        self.answer = {
            "period": {},
            "channels": [
                {
                    "key": "kueche",
                    "kind": "circuit",
                    "name": "Küche",
                    "kwh": 1.0,
                    "cost": 0.3,
                },
                {"key": "L1", "kind": "main", "name": "L1", "kwh": 2.0, "cost": 1.0},
            ],
            "groups": [
                {"id": 1, "key": "g1", "name": "Erdgeschoss", "kwh": 1.0, "cost": 0.3}
            ],
            "energy": {},
        }

    def test_costs_are_cut_without_totals(self):
        # Im Mischpreis steckt der Hausverbrauch: ohne Gesamtwerte-Freigabe keine Kosten
        out = access.restrict_summary(self.answer, scope(["kueche", "wohnzi"]))
        self.assertNotIn("cost", out["channels"][0])
        self.assertNotIn("cost", out["groups"][0])
        self.assertEqual([c["key"] for c in out["channels"]], ["kueche"])
        kept = access.restrict_summary(
            self.answer, scope(["kueche", "wohnzi"], {"totals": True})
        )
        self.assertEqual(kept["channels"][0]["cost"], 0.3)
        self.assertEqual(
            kept["channels"][1]["cost"], 1.0
        )  # Hauptphase mit Gesamtwerten
        self.assertEqual(kept["groups"][0]["cost"], 0.3)

    def test_series_costs_are_cut_without_totals(self):
        series = {
            "period": {},
            "buckets": [0, 1],
            "series": {
                "kueche": {"kwh": [1.0], "cost": [0.3]},
                "g1": {"kwh": [1.0], "cost": [0.3]},
                "L1": {"kwh": [2.0], "cost": [1.0]},
            },
        }
        out = access.restrict_series(series, scope(["kueche"]))
        self.assertEqual(out["series"]["kueche"], {"kwh": [1.0]})
        self.assertNotIn("g1", out["series"])  # Gruppe nicht vollständig freigegeben
        full = access.restrict_series(series, scope(["kueche", "wohnzi"]))
        self.assertEqual(full["series"]["g1"], {"kwh": [1.0]})
        kept = access.restrict_series(series, scope(["kueche"], {"totals": True}))
        self.assertEqual(kept["series"]["L1"]["cost"], [1.0])
        self.assertEqual(kept["series"]["kueche"]["cost"], [0.3])

    def test_export_with_restricted_costs_still_builds_rows(self):
        cut = access.restrict_summary(self.answer, scope(["kueche"], {"export": True}))
        rows = export.summary_rows(cut, export.parse_options({"costs": "1"}))
        self.assertEqual(rows[1][1], "Küche")
        self.assertEqual(rows[1][3], "")  # keine Kosten ohne Gesamtwerte, kein „None“

    def test_names_that_excel_reads_as_formula_are_marked_as_text(self):
        self.assertEqual(export.text_cell("=HYPERLINK(x)"), "'=HYPERLINK(x)")
        self.assertEqual(export.text_cell("Küche"), "Küche")
        for prefix in export.FORMULA_START:
            summary = {
                "channels": [
                    {
                        "key": "c",
                        "kind": "circuit",
                        "name": f"{prefix}x",
                        "kwh": 1.0,
                        "cost": 0.1,
                    },
                    {
                        "key": "m",
                        "kind": "main",
                        "name": f"{prefix}y",
                        "kwh": 1.0,
                        "cost": 0.1,
                    },
                ],
                "groups": [],
            }
            rows = export.summary_rows(
                summary, export.parse_options({"parts": "circuits,mains"})
            )
            for row in rows[1:]:
                self.assertTrue(row[1].startswith("'"), repr(prefix))
        summary = {
            "channels": [],
            "groups": [{"key": "g1", "name": "-=1+2", "kwh": 1.0, "cost": 0.1}],
        }
        rows = export.summary_rows(summary, export.parse_options({"parts": "groups"}))
        self.assertEqual(rows[1][1], "'-=1+2")
        self.assertEqual(rows[1][2], "1,000")


_G1_SERIES = {
    "period": {},
    "buckets": [0, 1],
    "series": {"g1": {"kwh": [1.0], "cost": [0.3]}},
}


class SeriesKeyTest(unittest.TestCase):
    def test_granted_circuit_named_like_a_group_stays_hidden(self):
        # Ein Kreis „g1“ kann mit der Gruppenreihe „g1“ zusammenfallen: fail-closed, verborgen
        out = access.restrict_series(
            _G1_SERIES, access.scope_for(user(["g1"]), {"g1", "kueche"}, GROUPS)
        )
        self.assertEqual(out["series"], {})

    def test_ungranted_circuit_named_like_a_group_stays_hidden(self):
        out = access.restrict_series(
            _G1_SERIES, access.scope_for(user(["kueche"]), {"g1", "kueche"}, GROUPS)
        )
        self.assertEqual(out["series"], {})

    def test_full_group_keeps_its_series_key(self):
        series = {"period": {}, "buckets": [0, 1], "series": {"g1": {"kwh": [1.0]}}}
        scope_full = access.scope_for(
            user(["kueche", "wohnzi"]), {"kueche", "wohnzi"}, GROUPS
        )
        out = access.restrict_series(series, scope_full)
        self.assertIn("g1", out["series"])


class MigrationRaceTest(unittest.TestCase):
    """Zwei Prozesse ergänzen dieselbe Spalte: der zweite darf nicht abstürzen."""

    def _racing(self, error=None):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        for table, _column, _kind in store.ADDED_COLUMNS:
            conn.execute(f"CREATE TABLE IF NOT EXISTS {table} (id INTEGER)")

        class Racing:
            def __init__(self):
                self.raced = False

            def execute(self, sql, *args):
                if sql.startswith("ALTER") and not self.raced:
                    self.raced = True
                    conn.execute(sql)  # der andere Prozess war schneller
                    if error is not None:
                        raise error
                return conn.execute(sql, *args)

            def __enter__(self):
                return conn.__enter__()

            def __exit__(self, *exc):
                return conn.__exit__(*exc)

        racer = store.Store.__new__(store.Store)
        racer._db = Racing()
        return racer

    def test_duplicate_column_from_another_process_is_accepted(self):
        racer = self._racing(sqlite3.OperationalError("duplicate column name: access"))
        racer._add_columns()  # darf nicht werfen

    def test_other_database_errors_are_raised(self):
        racer = self._racing(sqlite3.OperationalError("disk I/O error"))
        with self.assertRaises(sqlite3.OperationalError):
            racer._add_columns()


class DefaultAccessTest(unittest.TestCase):
    """Ein Konto ohne Freigabeliste sieht nichts; bestehende Konten (NULL) bleiben unbeschränkt."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "a.db")
        self.store = Store(self.path, [], 0.3)
        self.addCleanup(self.store._db.close)

    def _access(self, name):
        return self.store._db.execute(
            "SELECT access FROM account WHERE name = ?", (name,)
        ).fetchone()[0]

    def test_new_account_without_list_sees_nothing(self):
        self.store.add_account("Neu", USER, "pw", 0, access=None, flags={})
        self.assertEqual(self._access("Neu"), "[]")

    def test_role_only_demotion_by_an_old_process_gets_an_empty_list(self):
        # ein älterer Prozess schreibt nur die Rolle: der Trigger füllt die Liste
        self.store.add_account("Chef", ADMIN, "pw", 0, access=None, flags={})
        self.store.add_account("Zweiter", ADMIN, "pw", 0, access=None, flags={})
        self.store._db.execute("UPDATE account SET role = 'user' WHERE name = 'Chef'")
        self.assertEqual(self._access("Chef"), "[]")

    def test_legacy_user_keeps_unrestricted_access_on_resave(self):
        self.store.add_account("Alt", USER, "pw", 0, access=None, flags={})
        # so sieht ein Konto aus, das vor der Spalte angelegt wurde
        self.store._db.execute("UPDATE account SET access = NULL WHERE name = 'Alt'")
        self.assertTrue(self.store.set_account_role("Alt", USER))
        self.assertIsNone(self._access("Alt"))

    def test_demotion_to_user_still_restricts_legacy_admin(self):
        self.store.add_account("Chef", ADMIN, "pw", 0, access=None, flags={})
        self.store._db.execute("UPDATE account SET access = NULL WHERE name = 'Chef'")
        self.store.add_account("Zweiter", ADMIN, "pw", 0, access=None, flags={})
        self.assertTrue(self.store.set_account_role("Chef", USER))
        self.assertEqual(self._access("Chef"), "[]")

    def test_admin_and_manager_without_list_stay_unrestricted(self):
        # der Trigger gilt nur für Benutzer: ein NULL bei Administratoren heißt "alles"
        self.store.add_account("Adm", ADMIN, "pw", 0, access=None, flags={})
        self.store.add_account("Man", MANAGER, "pw", 0, access=None, flags={})
        self.assertIsNone(self._access("Adm"))
        self.assertIsNone(self._access("Man"))

    def test_explicit_list_is_not_overwritten(self):
        self.store.add_account("Li", USER, "pw", 0, access=["kueche"], flags={})
        self.assertEqual(self._access("Li"), store.dump_access(["kueche"]))

    def test_demoted_manager_and_admin_get_an_empty_list(self):
        self.store.add_account("Man", MANAGER, "pw", 0, access=None, flags={})
        self.assertTrue(self.store.set_account_role("Man", USER))
        self.assertEqual(self._access("Man"), "[]")

    def test_admin_turned_manager_stays_unrestricted(self):
        self.store.add_account("Adm", ADMIN, "pw", 0, access=None, flags={})
        self.store.add_account("Zweiter", ADMIN, "pw", 0, access=None, flags={})
        self.assertTrue(self.store.set_account_role("Adm", MANAGER))
        self.assertIsNone(self._access("Adm"))

    def test_reopened_database_keeps_legacy_rows(self):
        self.store.add_account("Alt", USER, "pw", 0, access=None, flags={})
        self.store._db.execute("UPDATE account SET access = NULL WHERE name = 'Alt'")
        self.store._db.commit()  # Roh-SQL ohne Commit würde beim Schließen zurückgerollt
        self.store._db.close()
        # Start mit bestehendem Trigger: darf nicht scheitern und NULL nicht anfassen
        reopened = Store(self.path, [], 0.3)
        self.addCleanup(reopened._db.close)
        self.assertIsNone(
            reopened._db.execute(
                "SELECT access FROM account WHERE name = 'Alt'"
            ).fetchone()[0]
        )


class ReservedKeysTest(unittest.TestCase):
    def test_reserved_keys_cover_the_source_series(self):
        # Quellenschlüssel aus flows, dazu der Hausverbrauch
        self.assertEqual(
            access.RESERVED_SERIES_KEYS - set(flows.SOURCE_KEYS), {"house"}
        )

    def test_granted_circuit_named_like_a_source_stays_hidden(self):
        series = {"period": {}, "buckets": [0, 1], "series": {"pv": {"kwh": [1.0]}}}
        out = access.restrict_series(
            series, access.scope_for(user(["pv"]), {"pv", "kueche"}, GROUPS)
        )
        self.assertEqual(out["series"], {})


UI_ANSWER = {
    "selected": ["kueche", "wohnzi", "g1", "g2", "pv", "kellerkreis"],
    "chart": {"kueche": 1, "g2": 2, "pv": 3, "theme": "dark"},
}


class TextCellTest(unittest.TestCase):
    def test_leading_whitespace_does_not_hide_a_formula(self):
        self.assertEqual(export.text_cell(" =1+1"), "' =1+1")
        self.assertEqual(export.text_cell("\t+x"), "'\t+x")

    def test_plain_names_stay_unchanged(self):
        self.assertEqual(export.text_cell("Küche"), "Küche")


class UiSettingsTest(unittest.TestCase):
    """Gespeicherte Diagrammeinstellungen sind global: Benutzer sehen nur ihre Kreise und Gruppen."""

    def test_hidden_circuits_groups_and_sources_are_removed(self):
        scope = access.scope_for(
            user(["kueche"]), {"kueche", "wohnzi", "kellerkreis"}, GROUPS
        )
        out = access.restrict_ui(UI_ANSWER, scope)
        self.assertEqual(out["selected"], ["kueche"])  # nur der freigegebene Kreis
        self.assertEqual(out["chart"], {"kueche": 1, "theme": "dark"})

    def test_superscript_digits_are_no_group_key(self):
        # „g²“ besteht aus ASCII-fremden Ziffern: keine Gruppe, und die Filterung darf nicht abbrechen
        self.assertIsNone(access.group_id("g²"))
        out = access.restrict_ui(
            {"selected": ["g²"]}, access.scope_for(user(["kueche"]), {"kueche"}, GROUPS)
        )
        self.assertEqual(
            out["selected"], ["g²"]
        )  # kein Schlüssel dieses Kontos, aber auch kein Absturz

    def test_unrestricted_accounts_get_the_settings_unchanged(self):
        self.assertIs(access.restrict_ui(UI_ANSWER, None), UI_ANSWER)


class DamagedStoredJsonTest(unittest.TestCase):
    def test_deeply_nested_access_counts_as_no_grant(self):
        self.assertEqual(access.load_access("[" * 100000 + "]" * 100000), [])

    def test_deeply_nested_flags_count_as_not_granted(self):
        self.assertEqual(access.load_flags("[" * 100000 + "]" * 100000), {})


if __name__ == "__main__":
    unittest.main()
