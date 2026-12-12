import base64
import contextlib
import functools
import hashlib
import http.client
import io
import itertools
import json
import logging
import os
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import app as program
from app import require_database, reset_password, server_answers
from energie import auth_http
from energie.auth import (
    ADMIN,
    EMERGENCY_KEY,
    LOCK_S,
    MAX_FAILURES,
    MAX_PASSWORD,
    MAX_PER_CLIENT,
    MAX_TRACKED,
    MIN_PASSWORD,
    SCRYPT_SLOT_COUNT,
    SCRYPT_SLOTS,
    SESSION_S,
    SETUP_CODE_BYTES,
    USER,
    Auth,
    AuthError,
    Busy,
    HashUnavailable,
    Throttle,
    _session_key,
    _target,
    clean_password,
    hash_secret,
    new_emergency_token,
    new_setup_code,
    normalize_token,
    verify_secret,
)
from energie.collector import Collector
from energie.config import load_config
from energie.connectors import ConnectorManager
from energie.server import DATABASE_ERROR, INTERNAL_ERROR, App, make_handler
from energie.sources import make_reader
from energie.store import Store

PW = "geheim-123"


def _who(user):
    """Name und Rolle einer Sitzung (die Freigaben prüft der jeweilige Test selbst)."""
    return user["name"], user["role"]


NEW_PW = "anders-456"
HERE = "192.168.1.5"
STATIC = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static"
)


def squashed(text):
    """Nur die Großbuchstaben und Ziffern des Textes, alle Trenner (Leerraum, Bindestriche, Punkte,
    Kommas, ...) entfernt. Ein Code, der in irgendeiner Schreibweise mit Trennern im Text steht,
    steht auch hier. Die Einrichtung selbst nimmt nur Leerraum und Bindestriche an: Das ist enger."""
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def wrong_code(code):
    """Ein Einrichtungscode, der sicher nicht der gültige ist (der echte ist zufällig)."""
    return f"{'B' if code[0] == 'A' else 'A'}{code[1:]}"


# Gegenstelle eines Proxys, dem die Konfiguration vertraut
TRUSTED = functools.partial(auth_http.client_address, trust_proxy=True)


def setUpModule():
    logger = logging.getLogger("energie")
    level = logger.level
    logger.setLevel(logging.CRITICAL)  # Fehlversuche sind hier Absicht
    unittest.addModuleCleanup(logger.setLevel, level)


def hash_secret_fixed(n=16384, r=8, p=1):
    """Gültig aufgebaut (Längen), aber kein echter Hash; die Kostenparameter sind wählbar."""
    salt, digest = (base64.b64encode(bytes(size)).decode() for size in (16, 64))
    return f"scrypt${n}${r}${p}${salt}${digest}"


# Anfragen an den Testserver nie über einen Proxy der Umgebung schicken
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class SecretTest(unittest.TestCase):
    def test_hash_verifies_only_the_same_secret_and_is_salted(self):
        stored = hash_secret(PW)
        self.assertTrue(verify_secret(PW, stored))
        self.assertFalse(verify_secret(NEW_PW, stored))
        self.assertNotEqual(stored, hash_secret(PW))
        self.assertNotIn(PW, stored)

    def test_broken_or_missing_hash_never_verifies(self):
        for stored in (
            None,
            "",
            "abc",
            "scrypt$1$1$1$!!$!!",
            "md5$16384$8$1$QQ==$QQ==",
        ):
            self.assertFalse(verify_secret(PW, stored), stored)

    def test_lone_surrogate_is_refused_not_logged_as_defect(self):
        lone = chr(0xD800)
        self.assertFalse(verify_secret(lone, hash_secret(PW)))
        with self.assertRaises(ValueError):
            clean_password(lone * MIN_PASSWORD)
        with self.assertRaises(
            UnicodeEncodeError
        ):  # Eingabe, nicht „Hash nicht möglich“
            hash_secret(lone)

    def test_scrypt_failure_is_not_blamed_on_the_stored_hash(self):
        # Speichergrenze von OpenSSL oder kein Speicher: kein Defekt der Prüfsumme,
        # kein „falsches Passwort“
        stored = hash_secret_fixed()
        for failure in (ValueError("memory limit"), MemoryError()):
            with (
                mock.patch("energie.auth.hashlib.scrypt", side_effect=failure),
                self.assertNoLogs("energie", "ERROR"),
                self.assertRaisesRegex(HashUnavailable, "nicht möglich"),
            ):
                verify_secret(PW, stored)

    def test_extreme_stored_cost_parameters_are_refused_before_scrypt(self):
        # Salz und Prüfsumme in richtiger Länge: abweisen kann nur die Kostenprüfung
        for stored in (
            hash_secret_fixed(n=1048576),
            hash_secret_fixed(r=2**70),
            hash_secret_fixed(p=1000),
        ):
            with (
                mock.patch("energie.auth.hashlib.scrypt") as scrypt,
                self.assertLogs("energie", "ERROR"),
            ):
                self.assertFalse(verify_secret(PW, stored), stored)
            scrypt.assert_not_called()

    def test_unusable_stored_hash_is_logged(self):
        for stored in (
            "abc",
            "md5$16384$8$1$QQ==$QQ==",
            "scrypt$16384$8$1$QQ==$QQ==",  # richtige Kosten, falsche Längen
        ):
            with self.assertLogs("energie", "ERROR"):
                self.assertFalse(verify_secret(PW, stored), stored)

    def test_emergency_token_is_made_of_bytes_from_the_secure_random_source(self):
        raw = bytes(range(20))  # 160 Bit
        with mock.patch("energie.auth.secrets.token_bytes", return_value=raw) as source:
            token = new_emergency_token()
        source.assert_called_once_with(len(raw))
        self.assertEqual(base64.b32decode(normalize_token(token)), raw)

    def test_emergency_token_is_long_random_and_forgiving_on_input(self):
        token = new_emergency_token()
        self.assertEqual(len(normalize_token(token)), 32)  # 160 Bit
        self.assertNotEqual(token, new_emergency_token())
        typed = f" {token.lower().replace('-', ' ')} "
        self.assertEqual(normalize_token(typed), normalize_token(token))


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(os.path.join(self.tmp.name, "a.db"), [], 0.3)
        self.addCleanup(self.store._db.close)
        self.now = 1_000_000.0
        self.ticks = 0.0
        self.auth = Auth(
            self.store, Throttle(clock=lambda: self.ticks), clock=lambda: self.now
        )

    def admin(self):  # NOSONAR S5899: Hilfsmethode, die Unterklassen aufrufen
        return self.first_admin("Chef")

    def first_admin(self, name, client=HERE, auth=None):  # NOSONAR S5899: Hilfsmethode
        """Erstes Konto mit dem Einrichtungscode, den der Server ins Protokoll schreibt."""
        auth = auth or self.auth
        return auth.setup(name, PW, auth.setup_code, client)

    def assert_signed_in(self, session, name):  # NOSONAR S5899: Hilfsmethode
        """Die gelieferte Sitzung gilt wirklich und gehört zu diesem Konto."""
        user = self.auth.user_for(session)
        self.assertIsNotNone(user, name)
        self.assertEqual(user["name"], name)


class SetupAndLoginTest(StoreCase):
    def test_setup_creates_admin_and_token_only_once(self):
        self.assertTrue(self.auth.setup_required())
        session, token = self.admin()
        self.assertEqual(_who(self.auth.user_for(session)), ("Chef", ADMIN))
        self.assertFalse(self.auth.setup_required())
        stored = self.store.setting("auth_emergency")
        self.assertTrue(
            stored.startswith("scrypt$")
        )  # nur der Hash, nie der Token selbst
        self.assertTrue(verify_secret(normalize_token(token), stored))
        self.assertNotIn(normalize_token(token), stored)
        with self.assertRaises(AuthError):
            self.first_admin("Zweiter")

    def test_setup_needs_the_code_from_the_server_log(self):
        code = self.auth.setup_code
        for wrong in (None, "", wrong_code(code), "x" * 500):
            with self.assertRaisesRegex(AuthError, "Einrichtungscode"):
                self.auth.setup("Chef", PW, wrong, HERE)
        self.assertTrue(self.auth.setup_required())
        self.assertIsNone(self.store.setting("auth_emergency"))
        # Schreibweise, Bindestrich und Leerzeichen sind egal; das Konto entsteht
        typed = f" {code.lower().replace('-', ' ')} "
        session, _token = self.auth.setup("Chef", PW, typed, HERE)
        self.assert_signed_in(session, "Chef")

    def test_near_misses_of_the_code_are_refused(self):
        code = self.auth.setup_code
        other_last = "B" if code[-1] == "A" else "A"
        flipped = f"{code[:-1]}{other_last}"
        for wrong in (code[:-1], code[:4], f"{code}A", flipped):
            with self.assertRaisesRegex(AuthError, "Einrichtungscode"):
                self.auth.setup("Chef", PW, wrong, HERE)
        self.assert_signed_in(self.auth.setup("Chef", PW, code, HERE)[0], "Chef")

    def test_finished_setup_answers_done_and_costs_no_attempt(self):
        self.admin()
        for _ in range(MAX_PER_CLIENT + 1):
            with self.assertRaisesRegex(AuthError, "bereits"):
                self.auth.setup("Zweiter", PW, "AAAA-AAAA-AAAA-AAAA", HERE)
        self.assert_signed_in(self.auth.login("Chef", PW, HERE), "Chef")

    def test_log_never_shows_the_code(self):
        code = self.auth.setup_code
        wrong = wrong_code(
            code
        )  # sicher falsch, auch wenn der echte Code zufällig "ZZZZ-ZZZZ" wäre
        # auch eine Meldung unterhalb von INFO darf den Code nicht verraten
        with self.assertLogs("energie", "DEBUG") as logged:
            with self.assertRaises(AuthError):
                self.auth.setup("Chef", PW, wrong, HERE)
            self.auth.setup("Chef", PW, code, HERE)
        text = "\n".join(logged.output)
        self.assertIn(HERE, text)
        self.assertNotIn(normalize_token(code), squashed(text))
        self.assertNotIn(
            normalize_token(wrong), squashed(text)
        )  # auch ein Fehlversuch bleibt draußen

    def test_setup_code_comes_from_the_secure_source(self):
        # zwei verschiedene Byte-Folgen, je mit dem Base32-Ergebnis: ein Code, der sie ignoriert
        # (auch einer mit fester Zeichenfolge), besteht höchstens eine der beiden Prüfungen.
        # Geprüft wird der Code, den der Server ausgibt (Auth.setup_code), nicht nur der Helfer.
        # Auth() holt selbst Zufall (Salz des Blindhashs): die Server vor dem Patch anlegen.
        first, second = Auth(self.store, Throttle()), Auth(self.store, Throttle())
        with mock.patch(
            "energie.auth.secrets.token_bytes", return_value=bytes(range(1, 11))
        ) as source:
            self.assertEqual(first.setup_code, "AEBA-GBAF-AYDQ-QCIK")
        source.assert_called_once_with(SETUP_CODE_BYTES)
        with mock.patch(
            "energie.auth.secrets.token_bytes",
            return_value=bytes(range(246, 256)),
        ):
            self.assertEqual(second.setup_code, "6337-R6P2-7P6P-37X7")

    def test_setup_code_is_long_random_and_gone_after_setup(self):
        code = self.auth.setup_code
        self.assertRegex(code, r"^[A-Z2-7]{4}(-[A-Z2-7]{4}){3}$")
        self.assertEqual(self.auth.setup_code, code)  # bleibt, bis es ein Konto gibt
        self.assertNotEqual(code, new_setup_code())
        self.admin()
        self.assertIsNone(self.auth.setup_code)
        # nach einem Neustart gibt es mit Konto keinen Code mehr
        self.assertIsNone(Auth(self.store, Throttle()).setup_code)

    def test_used_code_is_not_valid_again_when_the_accounts_vanish(self):
        old = self.auth.setup_code
        self.admin()
        # etwa eine ausgetauschte Datenbank: ohne Neustart wieder ohne Konto
        with self.store._lock, self.store._db:
            self.store._db.execute("DELETE FROM account")
        self.assertTrue(self.auth.setup_required())
        self.assertNotEqual(self.auth.setup_code, old)
        with self.assertRaisesRegex(AuthError, "Einrichtungscode"):
            self.auth.setup("Neu", PW, old, HERE)

    def empty_accounts(self):
        with self.store._lock, self.store._db:
            self.store._db.execute("DELETE FROM account")

    def test_code_is_dropped_when_another_process_created_the_account(self):
        old = self.auth.setup_code
        self.store.create_first_admin(
            ("Anderer", ADMIN, hash_secret(PW), 1.0), ("x", "y"), ("k", "Anderer", 9.0)
        )
        with self.assertRaisesRegex(AuthError, "bereits"):
            self.auth.setup("Neu", PW, old, HERE)
        self.empty_accounts()
        self.assertNotEqual(self.auth.setup_code, old)

    def test_code_is_dropped_when_the_account_appears_during_the_check(self):
        old = self.auth.setup_code
        real = self.auth.setup_required
        # Vorprüfung und Holen des Codes sehen noch kein Konto, das Anlegen schon
        calls = iter([True, True, False])
        with (
            mock.patch.object(
                self.auth, "setup_required", side_effect=lambda: next(calls, real())
            ),
            self.assertRaisesRegex(AuthError, "bereits"),
        ):
            self.auth.setup("Neu", PW, old, HERE)
        self.assertNotEqual(self.auth.setup_code, old)

    def test_code_is_dropped_when_another_process_wins_the_race(self):
        old = self.auth.setup_code
        with (
            mock.patch.object(self.store, "create_first_admin", return_value=False),
            self.assertRaisesRegex(AuthError, "bereits"),
        ):
            self.auth.setup("Neu", PW, old, HERE)
        self.assertNotEqual(self.auth.setup_code, old)

    def test_every_start_has_its_own_code(self):
        codes = {Auth(self.store, Throttle()).setup_code for _ in range(5)}
        self.assertEqual(len(codes), 5)

    def test_guessing_the_setup_code_is_locked_out(self):
        wrong = wrong_code(self.auth.setup_code)
        for _ in range(
            MAX_FAILURES
        ):  # bis zur Grenze zählt jeder Versuch nur als falsch
            with self.assertRaisesRegex(AuthError, "Einrichtungscode"):
                self.auth.setup("Chef", PW, wrong, HERE)
        with self.assertRaisesRegex(AuthError, "Zu viele"):  # jetzt auch der richtige
            self.auth.setup("Chef", PW, self.auth.setup_code, HERE)
        self.assertTrue(self.auth.setup_required())
        self.assert_signed_in(self.first_admin("Chef", "192.168.1.6")[0], "Chef")

    def test_database_error_while_reading_the_code_costs_no_attempt(self):
        # setup() liest zweimal: erst die Vorprüfung (vor der Sperre), dann beim Holen des
        # Codes (nach dem Zählen des Versuchs); nur die zweite Abfrage schlägt fehl
        reads = itertools.cycle([[], sqlite3.OperationalError("locked")])
        with mock.patch.object(self.store, "accounts", side_effect=reads) as accounts:
            for _ in range(MAX_FAILURES + 1):  # wäre sonst eine Sperre
                with self.assertRaises(sqlite3.Error):
                    self.auth.setup("Chef", PW, "AAAA-AAAA-AAAA-AAAA", HERE)
        # beide Abfragen je Versuch liefen: der Fehler kam nach dem Zählen, nicht schon in der
        # Vorprüfung (dort bliebe ein fehlender Refund unsichtbar)
        self.assertEqual(accounts.call_count, 2 * (MAX_FAILURES + 1))
        self.assert_signed_in(self.admin()[0], "Chef")

    def test_account_created_meanwhile_is_reported_as_done_and_costs_no_attempt(self):
        code = self.auth.setup_code
        real = self.auth.setup_required
        calls = iter([True])  # die erste Prüfung sieht noch kein Konto
        with mock.patch.object(
            self.auth, "setup_required", side_effect=lambda: next(calls, real())
        ):
            self.store.create_first_admin(
                ("Anderer", ADMIN, hash_secret(PW), 1.0),
                ("x", "y"),
                ("k", "Anderer", 9.0),
            )
            for _ in range(MAX_FAILURES + 1):
                with self.assertRaisesRegex(AuthError, "bereits"):
                    self.auth.setup("Chef", PW, code, HERE)
        self.assertNotIn((HERE, "setup"), self.auth.throttle._tries)

    def test_wrong_code_is_reported_as_done_when_setup_finished_during_the_check(self):
        old = self.auth.setup_code
        wrong = wrong_code(old)
        real = self.auth.setup_required
        # Vorprüfung und Holen des Codes sehen noch kein Konto, der Vergleich danach schon
        calls = iter([True, True, False])
        with (
            mock.patch.object(
                self.auth, "setup_required", side_effect=lambda: next(calls, real())
            ),
            self.assertRaisesRegex(AuthError, "bereits"),
        ):
            self.auth.setup("Chef", PW, wrong, HERE)
        self.assertNotIn((HERE, "setup"), self.auth.throttle._tries)
        # verbraucht: wird die Kontentabelle später ohne Neustart leer, gilt der alte Code nicht
        self.assertNotEqual(self.auth.setup_code, old)

    def test_wrong_code_type_is_a_type_error_and_not_counted(self):
        for _ in range(MAX_FAILURES + 1):
            with self.assertRaises(TypeError):
                self.auth.setup("Chef", PW, 12345678, HERE)
        self.assert_signed_in(self.admin()[0], "Chef")

    def test_second_setup_loses_even_if_it_passed_the_check(self):
        self.admin()
        other = Auth(self.store, Throttle(), clock=lambda: self.now)  # anderer Prozess
        with (
            mock.patch.object(other, "setup_required", return_value=True),
            self.assertRaisesRegex(AuthError, "bereits"),
        ):
            self.first_admin("Zweiter", auth=other)
        self.assertEqual([a["name"] for a in self.store.accounts()], ["Chef"])

    def test_invalid_input_creates_nothing(self):
        for name, password in (("", PW), ("a/b", PW), ("ok", "kurz"), ("ok", None)):
            with self.assertRaises(ValueError):
                self.auth.setup(name, password, self.auth.setup_code, HERE)
        self.assertTrue(self.auth.setup_required())
        self.assertIsNone(self.store.setting("auth_emergency"))

    def test_wrong_field_types_are_a_type_error_not_a_coerced_value(self):
        for name, password in ((123, PW), ("ok", 12345678), (["a"], PW)):
            with self.assertRaises(TypeError):
                self.auth.setup(name, password, self.auth.setup_code, HERE)
        self.assertTrue(self.auth.setup_required())

    def test_oversized_token_is_refused_without_a_hash_check(self):
        _session, token = self.admin()
        with (
            mock.patch("energie.auth.hashlib.scrypt") as scrypt,
            self.assertRaisesRegex(AuthError, "falsch"),
        ):
            self.auth.emergency_reset("A" * 100_000, "Chef", NEW_PW, HERE)
        scrypt.assert_not_called()
        self.assert_signed_in(
            self.auth.emergency_reset(token, "Chef", NEW_PW, HERE), "Chef"
        )

    def test_input_errors_are_reported_before_the_credentials_are_checked(self):
        _session, _token = self.admin()
        with self.assertRaises(TypeError):
            self.auth.emergency_reset("falsch", 123, NEW_PW, HERE)
        with self.assertRaises(ValueError):
            self.auth.emergency_reset("falsch", "Chef", "kurz", HERE)
        with self.assertRaises(ValueError):
            self.auth.change_password("Chef", "falsch-000", "kurz", "s", HERE)
        self.assertEqual(self.auth.throttle._tries, {})

    def test_admin_reset_of_an_account_deleted_in_the_gap_is_an_error(self):
        self.admin()
        self.auth.add_user("Gast", USER, PW)
        other = Auth(self.store, Throttle(), clock=lambda: self.now)  # eigener Lock
        real = self.store.set_password

        def set_after_delete(*args, **kwargs):
            other.delete_user("Gast", "Chef")
            return real(*args, **kwargs)

        with (
            mock.patch.object(self.store, "set_password", side_effect=set_after_delete),
            self.assertRaisesRegex(ValueError, "nicht gefunden"),
        ):
            self.auth.reset_password("Gast", NEW_PW)

    def test_reset_creates_the_account_when_it_was_deleted_in_the_gap(self):
        self.admin()
        self.auth.add_user("Gast", USER, PW)
        other = Auth(self.store, Throttle(), clock=lambda: self.now)  # eigener Lock
        real = self.store.account
        calls = []

        def account_then_delete(name):
            found = real(name)
            if not calls:
                calls.append(name)
                other.delete_user("Gast", "Chef")
            return found

        with mock.patch.object(self.store, "account", side_effect=account_then_delete):
            self.assertEqual(self.auth.make_admin("Gast", NEW_PW), "Gast")
        self.assertEqual(self.store.account("Gast")["role"], ADMIN)

    def test_oversized_password_is_refused_without_a_hash_check(self):
        self.admin()
        with (
            mock.patch("energie.auth.hashlib.scrypt") as scrypt,
            self.assertRaisesRegex(AuthError, "falsch"),
        ):
            self.auth.login("Chef", "x" * (MAX_PASSWORD + 1), HERE)
        scrypt.assert_not_called()

    def test_wrong_field_types_in_login_and_recovery_cost_no_attempt(self):
        self.admin()
        token = self.auth.renew_emergency_token("Chef", PW, HERE)
        calls = (
            lambda: self.auth.login(123, PW, HERE),
            lambda: self.auth.login("Chef", 12345678, HERE),
            lambda: self.auth.login("Chef", ["x"], HERE),
            lambda: self.auth.emergency_reset(12345, "Chef", PW, HERE),
            lambda: self.auth.renew_emergency_token("Chef", 12345678, HERE),
            lambda: self.auth.reset_password(123, PW),
            lambda: self.auth.set_role("Chef", ["admin"]),
        )
        for number, call in enumerate(calls):
            with self.subTest(number), self.assertRaises(TypeError):
                call()
        self.assertEqual(self.auth.throttle._tries, {})
        with self.assertRaisesRegex(AuthError, "falsch"):
            self.auth.login(
                None, None, HERE
            )  # fehlende Felder: wie ein falsches Passwort
        self.assert_signed_in(
            self.auth.emergency_reset(token, "Chef", NEW_PW, HERE), "Chef"
        )

    def test_login_ignores_case_of_name_but_not_of_password(self):
        self.admin()
        self.assert_signed_in(self.auth.login(" chef ", PW, HERE), "Chef")
        shouted = PW.upper()
        with self.assertRaises(AuthError):
            self.auth.login("Chef", shouted, HERE)
        with self.assertRaises(AuthError):
            self.auth.login("Niemand", PW, HERE)

    def test_session_expires_and_logout_ends_it(self):
        session, _token = self.admin()
        other = self.auth.login("Chef", PW, HERE)
        self.auth.logout(other)
        self.assertIsNone(self.auth.user_for(other))
        self.assertIsNotNone(self.auth.user_for(session))
        self.now += SESSION_S + 1
        self.assertIsNone(self.auth.user_for(session))
        self.assertIsNone(self.auth.user_for(None))

    def test_session_survives_a_restart(self):
        session, _token = self.admin()
        reopened = Store(
            os.path.join(self.tmp.name, "a.db"), [], 0.3
        )  # wie nach einem Neustart
        self.addCleanup(reopened._db.close)
        again = Auth(reopened, clock=lambda: self.now)
        self.assertEqual(_who(again.user_for(session)), ("Chef", ADMIN))

    def test_too_many_failures_lock_even_the_right_password_for_a_while(self):
        self.admin()
        for _ in range(MAX_FAILURES):
            with self.assertRaises(AuthError):
                self.auth.login("Chef", "falsch-000", HERE)
        with self.assertRaisesRegex(AuthError, "Zu viele"):
            self.auth.login("Chef", PW, HERE)
        self.assert_signed_in(self.auth.login("Chef", PW, "192.168.1.6"), "Chef")
        self.ticks += LOCK_S + 1
        self.assert_signed_in(self.auth.login("Chef", PW, HERE), "Chef")

    def test_success_and_waiting_reset_the_failure_count(self):
        self.admin()

        def fail(times):
            for _ in range(times):
                with self.assertRaisesRegex(AuthError, "falsch"):
                    self.auth.login("Chef", "falsch-000", HERE)

        fail(MAX_FAILURES - 1)
        self.auth.login("Chef", PW, HERE)
        fail(1)
        self.assert_signed_in(self.auth.login("Chef", PW, HERE), "Chef")
        fail(MAX_FAILURES)
        self.ticks += LOCK_S + 1
        fail(1)
        self.assert_signed_in(self.auth.login("Chef", PW, HERE), "Chef")

    def test_sessions_are_stored_only_as_hash_and_expired_ones_are_removed(self):
        session, _token = self.admin()

        def keys():
            return [row[0] for row in self.store._rows("SELECT key FROM session")]

        self.assertEqual(keys(), [_session_key(session)])  # der Hash, nicht die Sitzung
        self.assertNotIn(session, keys())
        self.now += SESSION_S + 1
        self.auth.login("Chef", PW, HERE)
        self.assertEqual(len(keys()), 1)

    def test_own_login_does_not_reset_the_count_for_another_account(self):
        self.admin()
        self.auth.add_user("Gast", USER, PW)
        for _ in range(MAX_FAILURES):
            with self.assertRaisesRegex(AuthError, "falsch"):
                self.auth.login("Chef", "falsch-000", HERE)
            self.auth.login("Gast", PW, HERE)
        with self.assertRaisesRegex(AuthError, "Zu viele"):
            self.auth.login("CHEF ", PW, HERE)

    def test_tracking_table_stays_bounded_and_keeps_locks(self):
        throttle = Throttle(clock=lambda: 0.0)
        for _ in range(MAX_FAILURES):
            throttle.attempt(("angreifer", "chef"))
        for number in range(
            MAX_TRACKED * 3
        ):  # viele andere Gegenstellen fluten die Tabelle
            throttle.attempt((f"host{number}", "name"))
        self.assertLessEqual(len(throttle._tries), MAX_TRACKED + 2)
        with self.assertRaisesRegex(AuthError, "Zu viele"):
            throttle.attempt(("angreifer", "chef"))

    def test_full_table_of_locks_stays_bounded_and_keeps_the_newest(self):
        throttle = Throttle(clock=lambda: 100.0)
        throttle._tries = {  # alle gesperrt, je ein anderer Zeitpunkt
            (f"host{number}", "name:x"): (MAX_FAILURES, 100.0 - number * 0.1)
            for number in range(MAX_TRACKED * 2)
        }
        throttle.attempt(("neu", "name:chef"))
        self.assertLessEqual(len(throttle._tries), MAX_TRACKED + 2)
        self.assertIn(("host0", "name:x"), throttle._tries)  # die neueste Sperre bleibt
        self.assertNotIn((f"host{MAX_TRACKED * 2 - 1}", "name:x"), throttle._tries)

    def test_full_table_keeps_a_partial_counter_of_a_client(self):
        throttle = Throttle(clock=lambda: 10.0)
        throttle._tries = {
            (f"host{number}", "name:x"): (MAX_FAILURES, 0.0)
            for number in range(MAX_TRACKED - 1)
        }
        throttle._tries[("neu", "name:chef")] = (MAX_FAILURES - 2, 9.0)
        throttle._tries[("neu", "*")] = (MAX_FAILURES - 2, 9.0)
        throttle.attempt(("neu", "name:chef"))  # löst die Kürzung aus
        throttle.attempt(("neu", "name:chef"))
        with self.assertRaisesRegex(AuthError, "Zu viele"):
            throttle.attempt(("neu", "name:chef"))

    def test_full_table_of_locks_keeps_the_counters_of_a_client_that_keeps_guessing(
        self,
    ):
        throttle = Throttle(clock=lambda: 0.0)
        throttle._tries = {
            (f"host{number}", "name:x"): (MAX_FAILURES, 0.0)
            for number in range(MAX_TRACKED)
        }
        for _ in range(MAX_FAILURES):  # bis zur Grenze erlaubt
            throttle.attempt(("neu", "name:chef"))
        with self.assertRaisesRegex(AuthError, "Zu viele"):
            throttle.attempt(("neu", "name:chef"))

    def test_full_table_still_enforces_the_limit_over_all_names_of_a_client(self):
        throttle = Throttle(clock=lambda: 0.0)
        throttle._tries = {
            (f"host{number}", "name:x"): (MAX_FAILURES, 0.0)
            for number in range(MAX_TRACKED)
        }
        for number in range(MAX_PER_CLIENT):  # bis zur Grenze erlaubt
            throttle.attempt(("neu", f"name:{number}"))
        with self.assertRaisesRegex(AuthError, "Zu viele"):
            throttle.attempt(("neu", "name:noch-einer"))

    def test_successful_logins_do_not_relax_the_limit_over_all_names(self):
        self.admin()
        self.auth.add_user("Eigen", USER, PW)

        def outcome(name, password):
            try:
                self.auth.login(name, password, HERE)
            except AuthError as exc:
                return str(exc)
            return "angemeldet"

        results = []
        for number in range(MAX_PER_CLIENT):
            results.append(outcome(f"Fremd{number}", "falsch-000"))
            results.append(outcome("Eigen", PW))
        self.assertIn("Zu viele", results[-1])  # trotz der Erfolge dazwischen

    def test_database_error_before_the_check_costs_no_attempt(self):
        self.admin()
        with mock.patch.object(
            self.store, "account", side_effect=sqlite3.OperationalError("locked")
        ):
            for _ in range(MAX_FAILURES + 1):  # wäre sonst eine Sperre
                with self.assertRaises(sqlite3.Error):
                    self.auth.login("Chef", PW, HERE)
        self.auth.login("Chef", PW, HERE)  # nicht gesperrt

    def test_database_error_costs_no_attempt_in_confirmation_and_emergency_reset(self):
        _session, token = self.admin()
        broken = sqlite3.OperationalError("locked")
        stored = self.store.setting(EMERGENCY_KEY)
        for method, effect, call in (
            (
                "account",
                broken,
                lambda: self.auth.renew_emergency_token("Chef", PW, HERE),
            ),
            (  # die erste Abfrage („gibt es einen Token?“) gelingt, die der Prüfung nicht
                "setting",
                [stored, broken],
                lambda: self.auth.emergency_reset(token, "Chef", PW, HERE),
            ),
        ):
            with (
                mock.patch.object(self.store, method, side_effect=effect),
                self.assertRaises(sqlite3.Error),
            ):
                call()
            self.assertEqual(self.auth.throttle._tries, {}, method)

    def test_failed_login_logs_only_the_name_of_an_existing_account(self):
        self.admin()
        typed_password = (
            "MeinPasswort123"  # erfüllt das Namensmuster, ist aber kein Konto
        )
        with (
            self.assertLogs("energie", "WARNING") as logs,
            self.assertRaises(AuthError),
        ):
            self.auth.login(typed_password, PW, HERE)
        self.assertNotIn("Passwort123", "\n".join(logs.output))
        self.assertIn("Zeichen", "\n".join(logs.output))
        with (
            self.assertLogs("energie", "WARNING") as logs,
            self.assertRaises(AuthError),
        ):
            self.auth.login("Chef", "falsch-000", HERE)
        self.assertIn("'Chef'", "\n".join(logs.output))
        self.assertNotIn("falsch-000", "\n".join(logs.output))

    def test_emergency_use_is_logged_even_when_the_session_cannot_start(self):
        _session, token = self.admin()
        with (
            mock.patch.object(
                self.auth, "_start_session", side_effect=AuthError("geändert")
            ),
            self.assertLogs("energie", "WARNING") as logs,
            self.assertRaises(AuthError),
        ):
            self.auth.emergency_reset(token, "Chef", NEW_PW, HERE)
        self.assertIn("Notfall-Token benutzt", "\n".join(logs.output))
        self.assertTrue(verify_secret(NEW_PW, self.store.account("Chef")["pw"]))

    def test_unavailable_hashing_costs_no_attempt(self):
        _session, token = self.admin()
        failure = ValueError("maxmem")
        with mock.patch("energie.auth.hashlib.scrypt", side_effect=failure):
            for _ in range(MAX_FAILURES + 1):  # wäre sonst eine Sperre
                with self.assertRaises(HashUnavailable):
                    self.auth.login("Chef", PW, HERE)
                with self.assertRaises(HashUnavailable):
                    self.auth.emergency_reset(token, "Chef", NEW_PW, HERE)
        self.auth.login("Chef", PW, HERE)  # nicht gesperrt
        self.auth.emergency_reset(token, "Chef", NEW_PW, HERE)

    def test_lock_message_names_the_remaining_minutes_rounded_up(self):
        seconds = [0.0]
        throttle = Throttle(clock=lambda: seconds[0])
        key = _target(HERE, "Chef")
        for _ in range(MAX_FAILURES):
            throttle.attempt(key)
        for passed, minutes in ((0, 5), (1, 5), (61, 4), (LOCK_S - 1, 1), (LOCK_S, 1)):
            seconds[0] = passed
            with self.assertRaisesRegex(AuthError, f"bitte {minutes} min"):
                throttle.attempt(key)

    def test_lock_log_names_the_client_not_the_typed_name(self):
        throttle = Throttle(clock=lambda: 0.0)
        key = _target(HERE, "MeinPasswort123")
        for _ in range(MAX_FAILURES):
            throttle.attempt(key)
        with (
            self.assertLogs("energie", "WARNING") as logs,
            self.assertRaises(AuthError),
        ):
            throttle.attempt(key)
        written = " ".join(
            logs.output
        ).casefold()  # der Schlüssel enthält den Namen klein
        self.assertNotIn("passwort", written)
        self.assertNotIn("name:", written)
        self.assertIn(HERE, written)

    def test_hash_with_unexpected_lengths_is_unusable_not_a_server_error(self):
        salt = base64.b64encode(bytes(3)).decode()
        digest = base64.b64encode(bytes(64)).decode()
        with self.assertLogs("energie", "ERROR"):
            self.assertFalse(verify_secret(PW, f"scrypt$16384$8$1${salt}${digest}"))

    def test_refund_takes_back_an_unchecked_attempt(self):
        throttle = Throttle(clock=lambda: 0.0)
        key = (HERE, "name:chef")
        throttle.attempt(key)
        throttle.attempt(key)
        throttle.refund(key)
        self.assertEqual(throttle._tries[key][0], 1)
        self.assertEqual(throttle._tries[(HERE, "*")][0], 1)
        throttle.refund(key)
        self.assertEqual(throttle._tries, {})

    def test_names_fold_like_the_database_so_buckets_match_accounts(self):
        self.assertEqual(_target(HERE, " CHEF "), _target(HERE, "chef"))
        self.assertNotEqual(_target(HERE, "Jürgen"), _target(HERE, "JÜRGEN"))
        self.assertNotEqual(_target(HERE, "*"), (HERE, "*"))

    def test_one_client_cannot_try_unlimited_accounts(self):
        throttle = Throttle(clock=lambda: 0.0)
        for number in range(MAX_PER_CLIENT):  # bis zur Grenze erlaubt
            throttle.attempt(("x", f"name{number}"))
        with self.assertRaisesRegex(AuthError, "Zu viele"):
            throttle.attempt(("x", "noch-einer"))
        throttle.attempt(("anderer", "name0"))  # andere Gegenstellen bleiben frei

    def test_unknown_account_still_costs_a_password_check(self):
        self.admin()
        with (
            mock.patch("energie.auth.hashlib.scrypt", wraps=hashlib.scrypt) as derive,
            self.assertNoLogs("energie", "ERROR"),  # die Attrappe ist ein gültiger Hash
            self.assertRaises(AuthError),
        ):
            self.auth.login("Niemand", PW, HERE)
        derive.assert_called_once()  # gerechnet wird wirklich, nicht nur nachgesehen

    def test_running_checks_already_count(self):
        self.admin()
        checks = []

        def still_running(_secret, _stored):
            """Während diese Prüfung läuft, kommt die nächste Anmeldung."""
            checks.append(True)
            if len(checks) <= MAX_FAILURES:  # begrenzt, falls die Sperre ausbleibt
                with self.assertRaises(AuthError):
                    self.auth.login("Chef", "falsch-000", HERE)
            return False

        with (
            mock.patch("energie.auth.verify_secret", still_running),
            self.assertRaisesRegex(AuthError, "falsch"),
        ):
            self.auth.login("Chef", "falsch-000", HERE)
        self.assertEqual(len(checks), MAX_FAILURES)  # die nächste kam nicht zur Prüfung

    def test_names_and_passwords_that_cannot_be_stored_are_input_errors(self):
        self.admin()
        lone = chr(0xD800)
        for call in (
            lambda: self.auth.login(lone, PW, HERE),
            lambda: self.auth.login("Chef", lone * MIN_PASSWORD, HERE),
            lambda: self.auth.set_role(lone, USER),
            lambda: self.auth.emergency_reset(lone, "Chef", PW, HERE),
        ):
            with self.assertRaisesRegex(ValueError, "ungültige Zeichen"):
                call()

    def test_failed_setup_leaves_nothing_behind(self):
        self.store._write("DROP TABLE session")
        with self.assertRaises(sqlite3.Error):
            self.admin()
        self.assertTrue(self.auth.setup_required())
        self.assertIsNone(self.store.setting("auth_emergency"))


class AccountTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.session, self.token = self.admin()
        self.auth.add_user("Gast", USER, PW)

    def test_own_password_change_needs_old_one_and_ends_other_sessions(self):
        other = self.auth.login("Chef", PW, HERE)
        with self.assertRaises(AuthError):
            self.auth.change_password("Chef", "falsch-000", NEW_PW, self.session, HERE)
        self.auth.change_password("Chef", PW, NEW_PW, self.session, HERE)
        self.assertIsNone(self.auth.user_for(other))
        self.assertIsNotNone(self.auth.user_for(self.session))
        self.assert_signed_in(self.auth.login("Chef", NEW_PW, HERE), "Chef")

    def test_admin_reset_ends_sessions_of_that_account(self):
        guest = self.auth.login("Gast", PW, HERE)
        self.auth.reset_password("Gast", NEW_PW)
        self.assertIsNone(self.auth.user_for(guest))
        self.assert_signed_in(self.auth.login("Gast", NEW_PW, HERE), "Gast")

    def test_role_change_applies_to_running_sessions(self):
        guest = self.auth.login("Gast", PW, HERE)
        self.auth.set_role("Gast", ADMIN)
        self.assertEqual(self.auth.user_for(guest)["role"], ADMIN)

    def test_last_admin_and_own_account_are_protected(self):
        with self.assertRaises(ValueError):
            self.auth.set_role("Chef", USER)
        with self.assertRaises(ValueError):
            self.auth.delete_user("Chef", "Gast")
        self.auth.add_user("Zweit", ADMIN, PW)
        with self.assertRaises(ValueError):
            self.auth.delete_user("chef", "Chef")
        self.auth.delete_user("Chef", "Zweit")
        self.assertIsNone(self.auth.user_for(self.session))

    def test_an_admin_can_be_confirmed_or_demoted_while_one_remains(self):
        self.auth.set_role("Chef", ADMIN)  # unverändert: kein „letzter Admin“
        self.auth.set_role("Gast", ADMIN)
        self.auth.set_role("Chef", USER)
        user = self.auth.user_for(self.session)
        self.assertEqual((user["name"], user["role"]), ("Chef", USER))

    def test_duplicate_name_unknown_role_and_unknown_account_are_rejected(self):
        for call in (
            lambda: self.auth.add_user("gast", USER, PW),
            lambda: self.auth.add_user("Neu", "root", PW),
            lambda: self.auth.reset_password("Niemand", PW),
            lambda: self.auth.delete_user("Niemand", "Chef"),
        ):
            with self.assertRaises(ValueError):
                call()

    def test_user_list_has_no_hashes(self):
        self.assertEqual(
            {k for u in self.auth.users() for k in u},
            {"name", "role", "created", "access", "flags"},
        )

    def test_emergency_token_resets_admin_password_and_stays_valid(self):
        with self.assertRaises(AuthError):
            self.auth.emergency_reset(new_emergency_token(), "Chef", NEW_PW, HERE)
        session = self.auth.emergency_reset(self.token.lower(), "Chef", NEW_PW, HERE)
        self.assertEqual(self.auth.user_for(session)["role"], ADMIN)
        self.assertIsNone(self.auth.user_for(self.session))  # alte Sitzungen enden
        self.assert_signed_in(
            self.auth.emergency_reset(self.token, "Chef", PW, HERE), "Chef"
        )
        self.assert_signed_in(self.auth.login("Chef", PW, HERE), "Chef")
        with self.assertRaisesRegex(AuthError, "falsch"):
            self.auth.login("Chef", NEW_PW, HERE)

    def test_emergency_token_promotes_a_user_or_creates_the_account(self):
        for name in ("Gast", "Retter"):
            session = self.auth.emergency_reset(self.token, name, NEW_PW, HERE)
            self.assertEqual(_who(self.auth.user_for(session)), (name, ADMIN))

    def test_renewed_token_replaces_the_old_one_and_needs_the_password(self):
        with self.assertRaises(AuthError):
            self.auth.renew_emergency_token("Chef", "falsch-000", HERE)
        fresh = self.auth.renew_emergency_token("Chef", PW, HERE)
        with self.assertRaises(AuthError):
            self.auth.emergency_reset(self.token, "Chef", NEW_PW, HERE)
        self.assert_signed_in(
            self.auth.emergency_reset(fresh, "Chef", NEW_PW, HERE), "Chef"
        )

    def test_guessing_is_throttled_for_token_and_own_password_too(self):
        attempts = (
            lambda pw, tk: self.auth.emergency_reset(tk, "Chef", PW, "a"),
            lambda pw, tk: self.auth.change_password("Chef", pw, PW, self.session, "b"),
            lambda pw, tk: self.auth.renew_emergency_token("Chef", pw, "c"),
        )
        for attempt in attempts:
            for _ in range(MAX_FAILURES):
                with self.assertRaisesRegex(AuthError, "falsch"):
                    attempt("falsch-000", "falsch")
            with self.assertRaisesRegex(AuthError, "Zu viele"):
                attempt(PW, self.token)

    def test_every_way_to_set_a_password_checks_its_length(self):
        for bad in ("kurz", "x" * (MAX_PASSWORD + 1)):
            for call in (
                lambda pw: self.auth.add_user("Neu", USER, pw),
                lambda pw: self.auth.reset_password("Gast", pw),
                lambda pw: self.auth.change_password(
                    "Chef", PW, pw, self.session, HERE
                ),
                lambda pw: self.auth.make_admin("Gast", pw),
            ):
                with self.assertRaises(ValueError):
                    call(bad)
        self.assertIsNone(self.store.account("Neu"))
        self.assertIsNotNone(self.auth.user_for(self.session))
        self.assert_signed_in(self.auth.login("Gast", PW, HERE), "Gast")

    def test_password_stays_if_old_sessions_cannot_be_ended(self):
        self.store._write(
            "CREATE TRIGGER stop BEFORE DELETE ON session "
            "BEGIN SELECT RAISE(ABORT, 'kaputt'); END"
        )
        with self.assertRaises(sqlite3.Error):
            self.auth.reset_password("Chef", NEW_PW)
        self.assert_signed_in(self.auth.login("Chef", PW, HERE), "Chef")

    def test_without_token_the_emergency_way_says_so(self):
        self.store._write("DELETE FROM setting WHERE key = 'auth_emergency'")
        with self.assertRaisesRegex(AuthError, "kein Notfall-Token"):
            self.auth.emergency_reset(self.token, "Chef", NEW_PW, HERE)
        # nach dem Reset auf dem Server gibt es noch keinen: der erste lässt sich erzeugen
        first = self.auth.renew_emergency_token("Chef", PW, HERE)
        self.assert_signed_in(
            self.auth.emergency_reset(first, "Chef", NEW_PW, HERE), "Chef"
        )

    def test_deleted_account_takes_its_sessions_with_it(self):
        self.auth.add_user("Zweit", ADMIN, PW)
        self.auth.delete_user("Chef", "Zweit")
        self.auth.add_user("Chef", USER, PW)
        self.assertIsNone(self.auth.user_for(self.session))

    def test_console_reset(self):
        answers = iter([NEW_PW, NEW_PW])
        with contextlib.redirect_stdout(io.StringIO()):
            reset_password(self.store, "Gast", ask=lambda _p: next(answers))
        self.assertEqual(self.store.account("Gast")["role"], ADMIN)
        self.assert_signed_in(self.auth.login("Gast", NEW_PW, HERE), "Gast")
        for pair in ((NEW_PW, PW), ("kurz", "kurz")):
            answers = iter(pair)
            with self.assertRaises(SystemExit):
                reset_password(self.store, "Gast", ask=lambda _p, a=answers: next(a))
        self.assert_signed_in(
            self.auth.login("Gast", NEW_PW, HERE), "Gast"
        )  # unverändert


class FoldTest(StoreCase):
    def test_accounts_that_differ_beyond_ascii_case_are_separate(self):
        self.admin()
        self.auth.add_user("Jürgen", ADMIN, PW)
        self.auth.add_user("JÜRGEN", USER, PW)
        self.auth.delete_user("JÜRGEN", "Jürgen")  # ein anderes Konto: erlaubt
        with self.assertRaisesRegex(ValueError, "eigene"):
            self.auth.delete_user("jürgen", "Jürgen")
        with self.assertRaisesRegex(ValueError, "eigene"):
            self.auth.delete_user("chef", "Chef")

    def test_failures_of_one_spelling_do_not_lock_the_other(self):
        self.admin()
        self.auth.add_user("Jürgen", USER, PW)
        self.auth.add_user("JÜRGEN", USER, PW)
        for _ in range(MAX_FAILURES):
            with self.assertRaisesRegex(AuthError, "falsch"):
                self.auth.login("Jürgen", "falsch-000", HERE)
        self.assert_signed_in(self.auth.login("JÜRGEN", PW, HERE), "JÜRGEN")


class RaceTest(StoreCase):
    """Eine Prüfung läuft, während ein Reset oder eine Erneuerung dazwischenkommt."""

    def setUp(self):
        super().setUp()
        self.session, self.token = self.admin()
        self.auth.add_user("Gast", USER, PW)

    def interrupted(self, between):
        """verify_secret meldet „passt“, nachdem `between` gelaufen ist."""

        pending = [between]

        def verify(_secret, _stored):
            if pending:  # nur die erste Prüfung wird unterbrochen
                pending.pop()()
            return True

        return mock.patch("energie.auth.verify_secret", side_effect=verify)

    def sessions(self):
        return self.store._rows("SELECT key FROM session WHERE account = 'Gast'")

    def test_login_overlapping_a_reset_gets_no_session(self):
        with (
            self.interrupted(lambda: self.auth.reset_password("Gast", NEW_PW)),
            self.assertRaisesRegex(AuthError, "inzwischen"),
        ):
            self.auth.login("Gast", PW, HERE)
        self.assertEqual(self.sessions(), [])

    def test_password_change_overlapping_a_reset_does_not_overwrite_it(self):
        guest = self.auth.login("Gast", PW, HERE)
        with (
            self.interrupted(lambda: self.auth.reset_password("Gast", NEW_PW)),
            self.assertRaisesRegex(AuthError, "inzwischen"),
        ):
            self.auth.change_password("Gast", PW, "dritter-789", guest, HERE)
        self.assert_signed_in(self.auth.login("Gast", NEW_PW, HERE), "Gast")

    def test_emergency_reset_with_a_token_renewed_meanwhile_is_refused(self):
        with (
            self.interrupted(lambda: self.auth.renew_emergency_token("Chef", PW, HERE)),
            self.assertRaisesRegex(AuthError, "inzwischen"),
        ):
            self.auth.emergency_reset(self.token, "Chef", NEW_PW, HERE)
        self.assert_signed_in(self.auth.login("Chef", PW, HERE), "Chef")

    def test_reset_by_another_process_in_the_last_gap_is_not_overwritten_or_followed(
        self,
    ):
        other = Auth(self.store, Throttle(), clock=lambda: self.now)  # eigener Lock
        guest = self.auth.login("Gast", PW, HERE)
        # Anmeldung: der Reset fällt zwischen Prüfung und Anlegen der Sitzung
        with (
            mock.patch.object(
                self.store,
                "purge_sessions",
                side_effect=lambda _now: other.reset_password("Gast", NEW_PW),
            ),
            self.assertRaisesRegex(AuthError, "inzwischen"),
        ):
            self.auth.login("Gast", PW, HERE)
        self.assertEqual(self.sessions(), [])
        # Passwortänderung: der Reset fällt zwischen Prüfung und Schreiben
        real_set = self.store.set_password
        pending = [lambda: other.reset_password("Gast", "dritter-789")]

        def set_after_reset(*args, **kwargs):
            if pending:  # nur der erste Aufruf löst den Reset aus
                pending.pop()()
            return real_set(*args, **kwargs)

        with (
            mock.patch.object(self.store, "set_password", side_effect=set_after_reset),
            self.assertRaisesRegex(AuthError, "inzwischen"),
        ):
            self.auth.change_password("Gast", NEW_PW, "vierter-000", guest, HERE)
        self.assert_signed_in(self.auth.login("Gast", "dritter-789", HERE), "Gast")

    def test_password_change_of_an_account_deleted_in_the_gap_is_refused(self):
        other = Auth(self.store, Throttle(), clock=lambda: self.now)
        guest = self.auth.login("Gast", PW, HERE)
        real_set = self.store.set_password

        def set_after_delete(*args, **kwargs):
            other.delete_user("Gast", "Chef")
            return real_set(*args, **kwargs)

        with (
            mock.patch.object(self.store, "set_password", side_effect=set_after_delete),
            self.assertRaisesRegex(AuthError, "inzwischen"),
        ):
            self.auth.change_password("Gast", PW, "vierter-000", guest, HERE)
        self.assertIsNone(self.store.account("Gast"))

    def test_emergency_reset_overtaken_by_a_server_reset_leaves_no_session(self):
        other = Auth(self.store, Throttle(), clock=lambda: self.now)  # eigener Lock
        real_session = self.auth._start_session

        def start_after_reset(name, pw=None):
            other.reset_password(name, "dritter-789")
            return real_session(name, pw)

        with (
            mock.patch.object(
                self.auth, "_start_session", side_effect=start_after_reset
            ),
            self.assertRaisesRegex(AuthError, "inzwischen"),
        ):
            self.auth.emergency_reset(self.token, "Chef", NEW_PW, HERE)
        self.assertEqual(self.store._rows("SELECT key FROM session"), [])

    def test_renewal_waits_for_an_emergency_reset_that_already_read_the_token(self):
        # beide Wege laufen unter demselben Lock: ein altes Token setzt nichts mehr zurück
        old_token = self.token
        fresh = self.auth.renew_emergency_token("Chef", PW, HERE)
        with self.assertRaises(AuthError):
            self.auth.emergency_reset(old_token, "Chef", NEW_PW, HERE)
        self.assert_signed_in(
            self.auth.emergency_reset(fresh, "Chef", NEW_PW, HERE), "Chef"
        )

    def test_last_admin_survives_a_second_process_in_the_gap(self):
        """Der andere Prozess hat eigene Locks: Die Regel muss in der Änderung selbst stecken."""
        other = Auth(self.store, Throttle(), clock=lambda: self.now)
        changes = (
            ("set_account_role", lambda: self.auth.set_role("Chef", USER)),
            ("delete_account", lambda: self.auth.delete_user("Chef", "Gast")),
        )
        for method, change in changes:
            other.add_user("Zweit", ADMIN, PW)
            real = getattr(self.store, method)

            def late(*args, write=real):
                self.store._write("DELETE FROM account WHERE name = 'Zweit'")
                return write(*args)

            with (
                mock.patch.object(self.store, method, late),
                self.assertRaisesRegex(ValueError, "Mindestens ein Admin"),
            ):
                change()
            self.assertEqual(self.store.account("Chef")["role"], ADMIN, method)
            self.assert_signed_in(self.session, "Chef")

    def test_change_of_an_account_deleted_in_the_gap_says_not_found(self):
        changes = (
            ("set_account_role", lambda: self.auth.set_role("Gast", ADMIN)),
            ("delete_account", lambda: self.auth.delete_user("Gast", "Chef")),
        )
        for method, change in changes:
            if self.store.account("Gast") is None:
                self.auth.add_user("Gast", USER, PW)
            real = getattr(self.store, method)

            def late(*args, write=real):
                self.store._write("DELETE FROM account WHERE name = 'Gast'")
                return write(*args)

            with (
                mock.patch.object(self.store, method, late),
                self.assertRaisesRegex(ValueError, "nicht gefunden"),
            ):
                change()

    def test_of_two_overlapping_token_renewals_only_one_wins(self):
        won = []

        def other():
            won.append(self.auth.renew_emergency_token("Chef", PW, HERE))

        with (
            self.interrupted(other),
            self.assertRaisesRegex(AuthError, "inzwischen"),
        ):
            self.auth.renew_emergency_token("Chef", PW, HERE)
        self.assert_signed_in(
            self.auth.emergency_reset(won[0], "Chef", NEW_PW, HERE), "Chef"
        )

    def test_login_of_an_account_deleted_meanwhile_gets_no_session(self):
        with (
            self.interrupted(lambda: self.auth.delete_user("Gast", "Chef")),
            self.assertRaisesRegex(AuthError, "inzwischen"),
        ):
            self.auth.login("Gast", PW, HERE)
        self.assertEqual(self.sessions(), [])

    def test_token_renewal_overlapping_a_reset_is_refused(self):
        with (
            self.interrupted(lambda: self.auth.reset_password("Chef", NEW_PW)),
            self.assertRaisesRegex(AuthError, "inzwischen"),
        ):
            self.auth.renew_emergency_token("Chef", PW, HERE)
        self.assert_signed_in(
            self.auth.emergency_reset(self.token, "Chef", PW, HERE), "Chef"
        )


class ConditionalWriteTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.admin()
        self.auth.add_user("Gast", USER, PW)
        self.old = self.store.account("Gast")["pw"]

    def sessions(self):
        return [
            r[0]
            for r in self.store._rows("SELECT key FROM session WHERE account = 'Gast'")
        ]

    def test_password_is_set_only_while_the_stored_one_matches(self):
        self.store.add_session("s1", "Gast", self.now + 100)
        self.assertFalse(
            self.store.set_password("Gast", "neu", role=ADMIN, expected="anderer")
        )
        account = self.store.account("Gast")
        self.assertEqual((account["pw"], account["role"]), (self.old, USER))
        self.assertEqual(self.sessions(), ["s1"])  # nichts beendet
        self.assertTrue(
            self.store.set_password("Gast", "neu", role=ADMIN, expected=self.old)
        )
        self.assertEqual(self.store.account("Gast")["pw"], "neu")
        self.assertEqual(self.sessions(), [])
        self.assertTrue(self.store.set_password("Gast", "noch", expected=None))

    def test_setting_is_replaced_only_while_it_and_the_password_are_unchanged(self):
        replace = self.store.replace_setting_if_password
        self.assertFalse(replace("k", "v", None, "Gast", "anderer"))
        self.assertFalse(replace("k", "v", "alt", "Gast", self.old))  # fehlt noch
        self.assertIsNone(self.store.setting("k"))
        self.assertTrue(replace("k", "v", None, "Gast", self.old))
        self.assertFalse(replace("k", "w", None, "Gast", self.old))  # inzwischen da
        self.assertFalse(replace("k", "w", "alt", "Gast", self.old))
        self.assertFalse(replace("k", "w", "v", "Niemand", self.old))
        self.assertEqual(self.store.setting("k"), "v")
        self.assertTrue(replace("k", "w", "v", "gast", self.old))
        self.assertEqual(self.store.setting("k"), "w")

    def test_two_backups_to_the_same_file_do_not_disturb_each_other(self):
        folder = os.path.join(self.tmp.name, "zwei")
        os.mkdir(folder)
        target = os.path.join(folder, "kopie.db")
        real, pending = os.replace, [True]

        def other_one_first(source, goal):
            if pending:  # während die erste fertig wird, läuft eine zweite ganz durch
                pending.pop()
                self.store.backup_to(target)
            real(source, goal)

        with mock.patch("energie.store.os.replace", other_one_first):
            self.store.backup_to(target)
        self.assertEqual(os.listdir(folder), ["kopie.db"])

    def test_backups_carry_no_sessions(self):
        # weit in der Zukunft: nur ein Entfernen aller Sitzungen besteht den Test,
        # nicht eines, das bloß die abgelaufenen löscht
        future = 4_000_000_000
        self.assertTrue(self.store.add_session("s1", "Gast", future, self.old))
        copy = os.path.join(self.tmp.name, "kopie.db")
        self.store.backup_to(copy)
        db = sqlite3.connect(copy)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM session").fetchone(), (0,))
        # eine einzelne, vollständige Datei: nichts liegt in einer WAL-Nebendatei
        self.assertEqual(db.execute("PRAGMA journal_mode").fetchone(), ("delete",))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM account").fetchone(), (2,))
        self.assertEqual(self.sessions(), ["s1"])  # die laufende bleibt

    def test_a_failed_backup_leaves_no_file_behind(self):
        folder = os.path.join(self.tmp.name, "ziel")
        os.mkdir(folder)
        self.store._db.execute(
            "DROP TABLE session"
        )  # das Löschen in der Kopie scheitert
        with self.assertRaises(sqlite3.OperationalError):
            self.store.backup_to(os.path.join(folder, "kopie.db"))
        self.assertEqual(os.listdir(folder), [])

    def test_a_backup_that_cannot_leave_wal_mode_is_refused(self):
        target = mock.Mock()
        target.execute.return_value.fetchone.return_value = ("wal",)
        with (
            mock.patch.object(self.store, "_db"),
            mock.patch("energie.store.sqlite3.connect", return_value=target),
            self.assertRaisesRegex(RuntimeError, "Modus wal"),
        ):
            self.store.backup_to(os.path.join(self.tmp.name, "kopie.db"))
        target.close.assert_called_once()
        target.execute.assert_called_once()  # nichts gelöscht

    def test_session_is_added_only_while_the_account_has_that_password(self):
        self.assertTrue(self.store.add_session("s1", "Gast", self.now, self.old))
        self.assertFalse(self.store.add_session("s2", "Gast", self.now, "anderer"))
        self.assertFalse(self.store.add_session("s3", "Niemand", self.now, self.old))
        self.assertTrue(self.store.add_session("s4", "Niemand", self.now))  # unbedingt
        self.assertEqual(self.sessions(), ["s1"])


class BusyTest(StoreCase):
    def hold_all_slots(self):
        held = [SCRYPT_SLOTS.acquire() for _ in range(SCRYPT_SLOT_COUNT)]
        self.addCleanup(lambda: [SCRYPT_SLOTS.release() for _ in held])
        patch = mock.patch("energie.auth.SCRYPT_WAIT_S", 0.01)
        patch.start()
        self.addCleanup(patch.stop)

    def test_login_without_a_free_slot_gives_up_and_costs_no_attempt(self):
        self.admin()
        self.hold_all_slots()
        for _ in range(MAX_FAILURES + 1):  # wäre sonst eine Sperre
            with self.assertRaisesRegex(Busy, "ausgelastet"):
                self.auth.login("Chef", PW, HERE)
        self.assertEqual(self.auth.throttle._tries, {})

    def test_every_check_path_reports_busy_as_its_own_error(self):
        self.admin()
        self.hold_all_slots()
        for call, args in (
            (self.auth.emergency_reset, ("X", "Chef", NEW_PW, HERE)),
            (self.auth.change_password, ("Chef", PW, NEW_PW, "s", HERE)),
        ):
            with self.assertRaises(Busy):
                call(*args)


class AnnouncementTest(StoreCase):
    def test_log_names_the_code_while_there_is_no_account(self):
        with self.assertLogs("energie", "WARNING") as logged:
            program.announce_setup(self.auth)
        self.assertEqual(len(logged.records), 1)
        self.assertIn(self.auth.setup_code, logged.output[0])

    def test_log_is_silent_once_an_account_exists(self):
        self.admin()
        # auch unterhalb von WARNING darf nichts stehen
        with self.assertNoLogs("energie", "DEBUG"):
            program.announce_setup(self.auth)


class CommandLineTest(unittest.TestCase):
    # alles, was main() beim Serverstart baut oder startet und der Test nicht braucht
    SERVER_PARTS = (
        "ConnectorManager",
        "Collector",
        "make_reader",
        "Notifier",
        "AlarmMonitor",
        "BackupManager",
        "MdnsResponder",
        "ReportScheduler",
        "BackupScheduler",
        "make_handler",
        "MdnsWatchdog",
        "UpdateWatcher",
        "write_pidfile",  # sonst schriebe der Test eine echte PID-Datei
        "restart_process",  # nur nach request_restart(), das der Test nie auslöst
    )

    def start_server(self, bind_error=None):
        """main() als Serverstart mit Attrappen; `self.order` hält Binden und Ankündigung."""
        self.order = order = mock.Mock()
        order.bind.side_effect = bind_error
        order.bind.return_value.serve_forever.side_effect = KeyboardInterrupt
        cfg = self.config() | {
            "poll_seconds": 1,
            "retention_days": 1,
            "backup_dir": "sicherung",
            "port": 8099,
            "source": "sim",
        }
        with (
            mock.patch.object(sys, "argv", ["app.py"]),
            mock.patch.object(program.logging, "basicConfig"),
            mock.patch.object(program, "load_config", return_value=cfg),
            mock.patch.object(program, "startup_guard", return_value=False),
            mock.patch.object(program, "Store"),
            mock.patch.multiple(
                program,
                announce_setup=order.announce,
                ThreadingHTTPServer=order.bind,
                App=order.App,
                respawn=mock.Mock(
                    side_effect=AssertionError
                ),  # kein Neustart des Tests
                **dict.fromkeys(self.SERVER_PARTS, mock.DEFAULT),
            ),
        ):
            program.main()

    def announce_and_bind_calls(self):
        return [n for n, _a, _k in self.order.mock_calls if n in ("bind", "announce")]

    def test_server_start_announces_the_setup_code_after_binding(self):
        # ohne diese Zeile im Protokoll käme niemand mehr an die Ersteinrichtung; und erst
        # nach dem Binden, sonst nennt ein am belegten Port scheiternder zweiter Prozess
        # einen Code, den der laufende Server nicht kennt
        self.start_server()
        self.assertEqual(self.announce_and_bind_calls(), ["bind", "announce"])
        # der Code gehört zur Auth des laufenden Servers, nicht zu irgendeinem Objekt
        self.order.announce.assert_called_once_with(self.order.App.return_value.auth)

    def test_failed_bind_announces_no_setup_code(self):
        occupied = OSError("Port belegt")
        with self.assertRaises(OSError):
            self.start_server(occupied)
        self.assertEqual(self.announce_and_bind_calls(), ["bind"])

    @staticmethod
    def config():
        return {"db_path": "daten/a.db", "channels": [], "default_price": 0.3}

    def test_reset_password_neither_runs_the_update_guard_nor_starts_the_server(self):
        argv = ["app.py", "--reset-password", "Chef"]
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(program.logging, "basicConfig"),
            mock.patch.object(program, "startup_guard") as guard,
            mock.patch.object(program, "respawn", side_effect=AssertionError),
            mock.patch.object(program, "load_config", return_value=self.config()),
            mock.patch.object(program, "require_database") as required,
            mock.patch.object(program, "Store") as store,
            mock.patch.object(program, "reset_password") as reset,
            mock.patch.object(program, "ConnectorManager") as connectors,
        ):
            program.main()
        guard.assert_not_called()
        connectors.assert_not_called()
        reset.assert_called_once_with(store.return_value, "Chef")
        # geprüft und geöffnet wird dieselbe Datenbank
        required.assert_called_once_with(mock.ANY, "daten/a.db")
        store.assert_called_once_with("daten/a.db", [], 0.3)

    def run_main(self, argv, opening=None):
        """main() mit Attrappen; liefert die Reihenfolge der Aufrufe von Prüfung und Store."""
        order = mock.Mock()
        order.store.side_effect = opening
        with (
            mock.patch.object(sys, "argv", ["app.py", *argv]),
            mock.patch.object(program.logging, "basicConfig"),
            mock.patch.object(program, "startup_guard") as guard,
            # fiele der Fix zurück, würde respawn() den Testprozess ersetzen oder beenden
            mock.patch.object(program, "respawn", side_effect=AssertionError),
            mock.patch.object(program, "load_config", return_value=self.config()),
            mock.patch.object(program, "require_database", order.required),
            mock.patch.object(program, "Store", order.store),
            mock.patch.object(program, "reset_password", order.reset),
            mock.patch.object(program, "ConnectorManager", order.connectors),
        ):
            program.main()
        guard.assert_not_called()
        self.order = order
        return [name for name, _args, _kw in order.mock_calls]

    def test_database_is_checked_before_the_store_creates_one(self):
        self.assertEqual(
            self.run_main(["--reset-password", "Chef"]), ["required", "store", "reset"]
        )
        # geprüft und geöffnet wird dieselbe Datenbank
        self.assertEqual(self.order.required.call_args.args[1], "daten/a.db")
        self.assertEqual(self.order.store.call_args.args[0], "daten/a.db")

    def test_a_database_that_cannot_be_opened_for_the_reset_is_reported(self):
        locked = sqlite3.OperationalError("database is locked")
        with self.assertRaisesRegex(SystemExit, "nicht geändert.*locked"):
            self.run_main(["--reset-password", "Chef"], opening=locked)

    def test_empty_name_still_is_a_reset_and_never_starts_the_server(self):
        calls = self.run_main(["--reset-password", ""])
        self.assertEqual(calls, ["required", "store", "reset"])

    def test_reset_password_reports_instead_of_crashing(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)  # läuft nach dem Schließen der Datenbank
        store = Store(os.path.join(folder.name, "a.db"), [], 0.3)
        self.addCleanup(store._db.close)
        for error, text in (
            (sqlite3.OperationalError("database is locked"), "nicht geändert.*locked"),
            (Busy("ausgelastet"), "nicht geändert.*ausgelastet"),
            (
                HashUnavailable("kein scrypt"),
                "nicht geändert.*kein scrypt: ohne Angabe",
            ),
        ):
            with (
                mock.patch.object(Auth, "make_admin", side_effect=error),
                self.assertRaisesRegex(SystemExit, text),
            ):
                reset_password(store, "Chef", ask=lambda _prompt: PW)

        def interrupted(_prompt):
            raise KeyboardInterrupt

        def ended(_prompt):
            raise EOFError

        for ask in (interrupted, ended):
            with self.assertRaisesRegex(SystemExit, "Abgebrochen"):
                reset_password(store, "Chef", ask=ask)
        with (  # der Server hält die Datenbank: erst die Abfrage scheitert, nichts ist geändert
            mock.patch.object(
                Auth,
                "has_emergency_token",
                side_effect=sqlite3.OperationalError("database is locked"),
            ),
            self.assertRaisesRegex(SystemExit, "nicht geändert"),
        ):
            reset_password(store, "Chef", ask=lambda _prompt: PW)
        failure = HashUnavailable("scrypt")
        failure.__cause__ = ValueError("memory limit exceeded")
        with (  # scrypt scheitert schon beim Anlegen von Auth; die Ursache steht dabei
            mock.patch.object(program, "Auth", side_effect=failure),
            self.assertRaisesRegex(
                SystemExit, "nicht geändert.*memory limit exceeded.*OpenSSL"
            ),
        ):
            reset_password(store, "Chef", ask=lambda _prompt: PW)
        silent = HashUnavailable("scrypt")
        silent.__cause__ = MemoryError()  # ohne Text: dann wenigstens die Art
        with (
            mock.patch.object(program, "Auth", side_effect=silent),
            self.assertRaisesRegex(SystemExit, "scrypt: MemoryError"),
        ):
            reset_password(store, "Chef", ask=lambda _prompt: PW)
        asked = []
        with self.assertRaises(SystemExit):  # ungültiger Name: kein Passwort erfragen
            reset_password(store, "", ask=asked.append)
        self.assertEqual(asked, [])

    def test_reset_refuses_to_create_a_new_database(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = os.path.join(folder, "weg.db")
            with (
                mock.patch.dict(os.environ, {"ENERGIE_CONFIG": ""}),
                self.assertRaisesRegex(SystemExit, "nicht gefunden"),
            ):
                require_database(os.path.join(folder, "config.json"), missing)
            self.assertFalse(os.path.exists(missing))
            open(missing, "wb").close()
            with (
                mock.patch.dict(os.environ, {"ENERGIE_CONFIG": "gesetzt"}),
                self.assertRaisesRegex(SystemExit, "Konfiguration"),
            ):
                require_database(os.path.join(folder, "config.json"), missing)

    def test_reset_refuses_a_file_that_is_no_energy_monitor_database(self):
        with tempfile.TemporaryDirectory() as folder:
            foreign = os.path.join(folder, "fremd.db")
            sqlite3.connect(foreign).close()  # leere SQLite-Datei
            with (
                mock.patch.dict(os.environ, {"ENERGIE_CONFIG": ""}),
                self.assertRaisesRegex(SystemExit, "keine Energy-Monitor"),
            ):
                require_database(os.path.join(folder, "config.json"), foreign)
            text = os.path.join(folder, "text.db")
            with open(text, "w", encoding="utf-8") as fh:
                fh.write("das ist keine Datenbank " * 20)
            with (
                mock.patch.dict(os.environ, {"ENERGIE_CONFIG": ""}),
                self.assertRaisesRegex(SystemExit, "lässt sich nicht lesen"),
            ):
                require_database(os.path.join(folder, "config.json"), text)
            odd = os.path.join(folder, "a b#c ü")
            os.mkdir(odd)
            other = sqlite3.connect(os.path.join(folder, "andere.db"))
            other.execute(
                "CREATE TABLE setting (key TEXT, value TEXT)"
            )  # nur eine Tabelle
            other.close()
            with (
                mock.patch.dict(os.environ, {"ENERGIE_CONFIG": ""}),
                self.assertRaisesRegex(SystemExit, "keine Energy-Monitor"),
            ):
                require_database(
                    os.path.join(folder, "config.json"),
                    os.path.join(folder, "andere.db"),
                )
            Store(os.path.join(odd, "echt.db"), [], 0.3)._db.close()
            with mock.patch.dict(os.environ, {"ENERGIE_CONFIG": ""}):
                require_database(
                    os.path.join(folder, "config.json"), os.path.join(odd, "echt.db")
                )


ADMINISTRATOR = {"name": "a", "role": ADMIN}
GUEST = {"name": "g", "role": USER}


class RuleTest(unittest.TestCase):
    def test_unknown_routes_need_an_admin(self):
        for method in ("GET", "POST"):
            self.assertEqual(auth_http.refusal(method, "/api/neu", None)[0], 401)
            self.assertEqual(auth_http.refusal(method, "/api/neu", GUEST)[0], 403)
            self.assertIsNone(auth_http.refusal(method, "/api/neu", ADMINISTRATOR))

    def test_public_and_user_routes_depend_on_the_method(self):
        self.assertIsNone(auth_http.refusal("POST", "/api/ingest", None))
        self.assertEqual(auth_http.refusal("GET", "/api/summary", None)[0], 401)
        self.assertIsNone(auth_http.refusal("GET", "/api/system", GUEST))
        self.assertEqual(auth_http.refusal("POST", "/api/system", GUEST)[0], 403)

    def test_open_routes_are_exactly_these(self):
        # Wer hier etwas ergänzt, öffnet eine Adresse: bewusst auch den Test ändern
        self.assertEqual(auth_http.PUBLIC_GET, {"/api/health", "/api/auth"})
        self.assertEqual(
            auth_http.PUBLIC_POST,
            {
                "/api/auth/setup",
                "/api/auth/login",
                "/api/auth/logout",
                "/api/auth/emergency",
                "/api/ingest",
            },
        )
        self.assertEqual(
            auth_http.USER_GET,
            {
                "/api/summary",
                "/api/series",
                "/api/ui",
                "/api/alarms",
                "/api/about",
                "/api/system",
                "/api/export.csv",
            },
        )
        self.assertEqual(auth_http.USER_POST, {"/api/ui", "/api/auth/password"})

    def test_foreign_origin(self):
        host = {"Host": "energymonitor.local:8097"}
        self.assertFalse(auth_http.foreign_origin(host))
        same = host | {"Origin": "http://energymonitor.local:8097"}
        self.assertFalse(auth_http.foreign_origin(same))
        self.assertTrue(
            auth_http.foreign_origin(host | {"Origin": "http://boese.example"})
        )
        self.assertTrue(auth_http.foreign_origin(host | {"Origin": "null"}))
        self.assertTrue(auth_http.foreign_origin(host | {"Origin": "http://["}))

    def test_origin_without_host_is_foreign(self):
        # Fehlt der Host, lässt sich die Herkunft nicht prüfen: abweisen, nicht durchlassen
        origin = "http://energymonitor.local"
        self.assertTrue(auth_http.foreign_origin({"Origin": origin}))
        self.assertTrue(auth_http.foreign_origin({"Host": "", "Origin": origin}))
        self.assertTrue(auth_http.foreign_origin({"Host": "  ", "Origin": origin}))
        # ein Origin ohne Rechner („null“, „http://“) gleicht einem fehlenden Host nie
        self.assertTrue(auth_http.foreign_origin({"Origin": "null"}))
        self.assertTrue(auth_http.foreign_origin({"Origin": "http://"}))
        self.assertTrue(auth_http.foreign_origin({"Host": "", "Origin": "null"}))
        self.assertTrue(auth_http.foreign_origin({"Host": "", "Origin": "http://"}))
        # ohne Origin gibt es nichts zu prüfen, auch ohne Host (Skripte, curl)
        self.assertFalse(auth_http.foreign_origin({}))

    def test_origin_and_host_may_differ_in_case_and_default_port(self):
        def foreign(host, origin):
            return auth_http.foreign_origin({"Host": host, "Origin": origin})

        self.assertFalse(
            foreign("EnergyMonitor.Local:8097", "http://energymonitor.local:8097")
        )
        self.assertFalse(
            foreign("energymonitor.local:80", "http://energymonitor.local")
        )
        self.assertFalse(
            foreign("energymonitor.local", "http://energymonitor.local:80")
        )
        self.assertFalse(
            foreign("energymonitor.local:443", "https://energymonitor.local")
        )
        # hinter einem TLS-Proxy spricht der Server HTTP, der Browser-Origin ist HTTPS:
        # das Schema des Origin wird nicht gegen das der Serveranfrage verglichen
        self.assertFalse(foreign("energymonitor.local", "https://energymonitor.local"))
        self.assertFalse(
            foreign("energymonitor.local:8097", "https://energymonitor.local:8097")
        )
        # ein anderer Port bleibt eine andere Herkunft, auch der Standardport eines anderen Schemas
        self.assertTrue(
            foreign("energymonitor.local:8097", "http://energymonitor.local")
        )
        self.assertTrue(
            foreign("energymonitor.local:80", "https://energymonitor.local")
        )
        self.assertTrue(
            foreign("energymonitor.local:443", "http://energymonitor.local")
        )
        self.assertTrue(
            foreign("energymonitor.local", "http://energymonitor.local:8097")
        )
        # Schema ohne Standardport, und ein Name, der nur auf „80“ endet
        self.assertTrue(foreign("energymonitor.local:8097", "ws://boese.example"))
        self.assertTrue(foreign("energymonitor", "http://energymonitor80"))
        # dasselbe für https und in beide Richtungen: nur „:443“ mit Doppelpunkt ist ein Port
        self.assertTrue(foreign("energymonitor", "https://energymonitor443"))
        self.assertTrue(foreign("energymonitor443", "https://energymonitor"))

    def test_origin_behind_a_proxy_counts_the_forwarded_host(self):
        # tailscale serve: Host kann die Adresse des Servers sein, der Name kommt mitgegeben
        proxied = {"Host": "127.0.0.1:8097", "X-Forwarded-Host": "em.tail1.ts.net"}
        self.assertFalse(
            auth_http.foreign_origin(proxied | {"Origin": "https://em.tail1.ts.net"})
        )
        self.assertTrue(
            auth_http.foreign_origin(proxied | {"Origin": "https://boese.example"})
        )
        # mehrere Proxys hintereinander: jeder genannte Name zählt
        chain = {"Host": "127.0.0.1:8097", "X-Forwarded-Host": "a.example, em.ts.net"}
        self.assertFalse(
            auth_http.foreign_origin(chain | {"Origin": "https://a.example"})
        )
        self.assertFalse(
            auth_http.foreign_origin(chain | {"Origin": "https://em.ts.net"})
        )
        self.assertTrue(
            auth_http.foreign_origin(chain | {"Origin": "https://boese.example"})
        )
        # ohne beide Köpfe gibt es nichts, womit ein Origin übereinstimmen könnte
        self.assertTrue(auth_http.foreign_origin({"Origin": "https://em.tail1.ts.net"}))
        # nur Kommas und Leerzeichen zählen nicht als Name
        empty = {"Host": "", "X-Forwarded-Host": " , ,"}
        self.assertTrue(
            auth_http.foreign_origin(empty | {"Origin": "https://em.ts.net"})
        )

    def test_http_origin_is_foreign_when_the_proxy_reports_https(self):
        secure = {
            "Host": "127.0.0.1:8097",
            "X-Forwarded-Host": "em.ts.net",
            "X-Forwarded-Proto": "https",
        }
        self.assertFalse(
            auth_http.foreign_origin(secure | {"Origin": "https://em.ts.net"})
        )
        # dieselbe Adresse über http ist eine andere Herkunft
        self.assertTrue(
            auth_http.foreign_origin(secure | {"Origin": "http://em.ts.net"})
        )
        # ohne die Meldung des Proxys kennt der Server das Schema nicht und vergleicht es nicht
        plain = {"Host": "127.0.0.1:8097", "X-Forwarded-Host": "em.ts.net"}
        self.assertFalse(
            auth_http.foreign_origin(plain | {"Origin": "http://em.ts.net"})
        )

    def test_forwarded_host_alone_is_enough(self):
        # der Proxy nennt den Namen, ein Host-Kopf fehlt
        only = {"X-Forwarded-Host": "em.ts.net"}
        self.assertFalse(
            auth_http.foreign_origin(only | {"Origin": "https://em.ts.net"})
        )
        self.assertTrue(
            auth_http.foreign_origin(only | {"Origin": "https://boese.example"})
        )

    def test_forwarded_host_ignores_case_and_default_port(self):
        upper = {"Host": "127.0.0.1:8097", "X-Forwarded-Host": "EM.TS.NET:443"}
        self.assertFalse(
            auth_http.foreign_origin(upper | {"Origin": "https://em.ts.net"})
        )
        other_port = {"Host": "127.0.0.1:8097", "X-Forwarded-Host": "em.ts.net:8443"}
        self.assertTrue(
            auth_http.foreign_origin(other_port | {"Origin": "https://em.ts.net"})
        )


class HttpTest(unittest.TestCase):
    """Echte Anfragen gegen den Handler."""

    ADMIN_ONLY_GET = (
        "/api/sources",
        "/api/push",
        "/api/alarm-settings",
        "/api/connectors",
        "/api/backup",
        "/api/update",
        "/api/auth/users",
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cfg = load_config(os.path.join(self.tmp.name, "none.json"), self.tmp.name)
        cfg |= {"source": "push", "ingest_secret": "push-geheimnis"}
        store = Store(cfg["db_path"], cfg["channels"], cfg["default_price"])
        self.addCleanup(store._db.close)
        collector = Collector(
            store,
            make_reader(cfg),
            cfg["channels"],
            cfg["poll_seconds"],
            cfg["retention_days"],
            ConnectorManager(store),
        )
        self.app = App(store, collector, cfg)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.app, STATIC)
        )
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def call(self, path, body=None, cookie=None, headers=None):
        """(Status, Antwort, Set-Cookie)"""
        sent = dict(headers or {})
        if cookie:
            sent["Cookie"] = cookie
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, headers=sent
        )
        try:
            with OPENER.open(request, timeout=10) as resp:
                raw, status, found = resp.read(), resp.status, resp.headers
        except urllib.error.HTTPError as exc:
            with exc:
                raw, status, found = exc.read(), exc.code, exc.headers
        is_json = found.get("Content-Type", "").startswith("application/json")
        return status, json.loads(raw) if is_json else raw, found.get("Set-Cookie")

    def chef(self):
        """Anfragetext der Ersteinrichtung mit dem Einrichtungscode aus dem Protokoll."""
        return {"name": "Chef", "password": PW, "code": self.app.auth.setup_code}

    def signed_in(self, path, body):
        status, answer, cookie = self.call(path, body)
        self.assertEqual(status, 200, answer)
        return cookie.split(";")[0], answer

    def test_without_login_only_shell_health_and_state_are_open(self):
        self.assertEqual(self.call("/")[0], 200)
        self.assertEqual(self.call("/api/health")[0], 200)
        self.assertEqual(
            self.call("/api/auth")[1],
            {"setup_required": True, "user": None, "language": "de"},
        )
        for path in (
            *self.ADMIN_ONLY_GET,
            "/api/summary",
            "/api/about",
            "/api/export.csv",
        ):
            self.assertEqual(self.call(path)[0], 401, path)
        self.assertEqual(self.call("/api/system/restart", {})[0], 401)

    def test_update_health_check_works_with_password_protection(self):
        self.signed_in("/api/auth/setup", self.chef())
        self.assert_health_check_reaches_server()

    def assert_health_check_reaches_server(self):
        """Die Prüfung meldet "lebt" und der Server hat ihre Anfrage wirklich bekommen."""
        with mock.patch.object(
            self.server, "finish_request", wraps=self.server.finish_request
        ) as served:
            self.assertTrue(server_answers(self.port))
        served.assert_called_once()

    def test_update_health_check_ignores_a_proxy_in_the_environment(self):
        # ein Proxy der Umgebung erreicht den Loopback nicht: ginge die Prüfung dorthin, gälte
        # der Server als tot und der Updater rollte ohne Grund zurück
        asked = []

        class Proxy(BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                self.send_error(500)

            def log_message(self, *args):
                pass

        proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        # no_proxy leeren: sonst führte ein no_proxy der Umgebung den Loopback am Proxy vorbei
        # und der Test bliebe auch mit proxy-fähigem Code grün
        env = {
            name: f"http://127.0.0.1:{proxy.server_port}"
            for name in ("http_proxy", "HTTP_PROXY")
        } | {"no_proxy": "", "NO_PROXY": ""}
        # urlopen baut seinen Standard-Opener einmal je Prozess: frisch bauen lassen, sonst
        # hinge das Ergebnis davon ab, ob davor schon ein Test urlopen benutzt hat
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(urllib.request, "_opener", None),
        ):
            # Vorbedingung: die Umgebung wirkt wirklich als Proxy, sonst prüfte der Test nichts
            self.assertEqual(
                urllib.request.getproxies().get("http"),
                f"http://127.0.0.1:{proxy.server_port}",
            )
            self.assert_health_check_reaches_server()
        self.assertEqual(asked, [])

    def answer_headers(self, method, path, cookie=None, body=None):
        """(Status, Kopfzeilen der Antwort)"""
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"Cookie": cookie} if cookie else {},
            method=method,
        )
        try:
            with OPENER.open(request, timeout=10) as resp:
                return resp.status, resp.headers
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.headers

    def test_no_answer_may_be_framed(self):
        cookie, _ = self.signed_in("/api/auth/setup", self.chef())
        wrong = {"name": "Chef", "password": "falsch-000"}
        cases = (
            ("GET", "/", None, None, 200),
            ("GET", "/help.html", None, None, 200),
            ("GET", "/api/health", None, None, 200),
            ("GET", "/api/summary", None, None, 401),
            ("GET", "/api/export.csv", cookie, None, 200),  # Download
            ("GET", "/gibt-es-nicht", None, None, 404),
            ("POST", "/api/auth/login", None, wrong, 403),
            ("PUT", "/", None, None, 501),  # Fehlerseite der Standardbibliothek
        )
        for method, path, sent, body, expected in cases:
            status, headers = self.answer_headers(method, path, sent, body)
            self.assertEqual(status, expected, path)
            self.assertEqual(headers.get_all("X-Frame-Options"), ["DENY"], path)
            self.assertEqual(
                headers.get_all("Content-Security-Policy"),
                ["frame-ancestors 'none'"],
                path,
            )

    def test_setup_cookie_roles_and_logout(self):
        admin, answer = self.signed_in("/api/auth/setup", self.chef())
        self.assertIn("emergency_token", answer)
        self.assertTrue(admin.startswith(f"em_session_{self.port}="))
        not_set_up = ("/api/backup", "/api/update")  # hier nicht eingerichtet: 400
        for path in self.ADMIN_ONLY_GET:
            if path not in not_set_up:
                self.assertEqual(self.call(path, cookie=admin)[0], 200, path)
        for path in not_set_up:
            self.assertIn(self.call(path, cookie=admin)[0], (200, 400), path)
        for path in ("/api/summary", "/api/export.csv"):
            self.assertEqual(self.call(path, cookie=admin)[0], 200, path)
        new_user = {"name": "Gast", "role": USER, "password": PW}
        self.assertEqual(self.call("/api/auth/users", new_user, admin)[0], 200)

        guest, _ = self.signed_in("/api/auth/login", {"name": "Gast", "password": PW})
        for path in ("/api/summary", "/api/about", "/api/system"):
            self.assertEqual(self.call(path, cookie=guest)[0], 200, path)
        # ein neues Konto darf nicht exportieren, bis ihm die Freigabe gegeben wird
        self.assertEqual(self.call("/api/export.csv", cookie=guest)[0], 403)
        for path in self.ADMIN_ONLY_GET:
            self.assertEqual(self.call(path, cookie=guest)[0], 403, path)
        self.assertEqual(self.call("/api/auth/users", new_user, guest)[0], 403)

        status, _answer, cleared = self.call("/api/auth/logout", {}, guest)
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", cleared)
        self.assertEqual(self.call("/api/summary", cookie=guest)[0], 401)

    ADMIN_ONLY_POST = (
        "/api/group",
        "/api/channel",
        "/api/price",
        "/api/sources",
        "/api/push",
        "/api/connectors",
        "/api/connectors/test",
        "/api/backup",
        "/api/update",
        "/api/update/run",
        "/api/system",
        "/api/system/restart",
        "/api/alarms/clear",
        "/api/alarm-settings",
        "/api/group/delete",
        "/api/price/delete",
        "/api/push/test",
        "/api/backup/run",
        "/api/connectors/delete",
        "/api/auth/users",
        "/api/auth/users/password",
        "/api/auth/users/role",
        "/api/auth/users/delete",
        "/api/auth/token",
    )

    def two_accounts(self):
        admin, answer = self.signed_in("/api/auth/setup", self.chef())
        new_user = {"name": "Gast", "role": USER, "password": PW}
        self.assertEqual(self.call("/api/auth/users", new_user, admin)[0], 200)
        guest, _ = self.signed_in("/api/auth/login", {"name": "Gast", "password": PW})
        return admin, guest, answer["emergency_token"]

    def test_changing_anything_needs_an_admin(self):
        _admin, guest, _token = self.two_accounts()
        for path in self.ADMIN_ONLY_POST:
            self.assertEqual(self.call(path, {})[0], 401, path)
            self.assertEqual(self.call(path, {}, guest)[0], 403, path)
        self.assertEqual(self.call("/api/ui", {"visible": {}}, guest)[0], 200)
        for path in auth_http.USER_POST:  # offen für Konten, nicht für Fremde
            self.assertEqual(self.call(path, {})[0], 401, path)

    def test_restricted_user_gets_cut_answers_over_http(self):
        admin, _ = self.signed_in("/api/auth/setup", self.chef())
        circuit = min(self.app.circuit_keys())
        new_user = {"name": "Gast", "role": USER, "password": PW}
        self.assertEqual(self.call("/api/auth/users", new_user, admin)[0], 200)
        grant = {"name": "Gast", "access": [circuit], "flags": {"export": True}}
        self.assertEqual(self.call("/api/auth/users/access", grant, admin)[0], 200)
        guest, _ = self.signed_in("/api/auth/login", {"name": "Gast", "password": PW})
        _status, summary, _ = self.call("/api/summary", cookie=guest)
        self.assertEqual({c["key"] for c in summary["channels"]}, {circuit})
        for hidden in ("totals", "energy", "phases"):
            self.assertNotIn(hidden, summary)
        self.assertEqual(self.call("/api/export.csv", cookie=guest)[0], 200)

    def test_a_guest_sees_only_the_holiday_state_of_the_system_settings(self):
        admin, guest, _token = self.two_accounts()
        saved = {"hostname": "testname", "holiday_state": "BY"}
        self.assertEqual(self.call("/api/system", saved, admin)[0], 200)
        self.assertEqual(
            self.call("/api/system", cookie=guest)[1], {"holiday_state": "BY"}
        )
        self.assertEqual(
            self.call("/api/system", cookie=admin)[1]["hostname"], "testname"
        )

    def test_every_route_a_guest_may_read_exists_and_answers(self):
        _admin, guest, _token = self.two_accounts()
        for path in sorted(auth_http.USER_GET - {"/api/export.csv"}):
            status = self.call(path, cookie=guest)[0]
            self.assertEqual(status, 200, path)
        # ohne Freigabe „export“ kommt der CSV-Export nicht durch, auch nicht für ein Konto
        self.assertEqual(self.call("/api/export.csv", cookie=guest)[0], 403)

    def test_setup_works_only_once_over_http(self):
        admin, answer = self.signed_in("/api/auth/setup", self.chef())
        self.assertIn("emergency_token", answer)
        second = {"name": "Zweiter", "password": PW}
        for cookie in (None, admin):
            status, again, _c = self.call("/api/auth/setup", second, cookie)
            self.assertEqual(status, 403, again)
            self.assertNotIn("emergency_token", again)
        self.assertEqual([u["name"] for u in self.app.auth.users()], ["Chef"])

    def test_account_routes_over_http(self):
        admin, guest, _token = self.two_accounts()
        change = {"old": PW, "new": NEW_PW}
        self.assertEqual(self.call("/api/auth/password", change, guest)[0], 200)
        self.assertEqual(self.call("/api/summary", cookie=guest)[0], 200)

        self.assertEqual(
            self.call("/api/auth/users/delete", {"name": "Chef"}, admin)[0], 400
        )
        reset = {"name": "Gast", "password": PW}
        self.assertEqual(self.call("/api/auth/users/password", reset, admin)[0], 200)
        self.assertEqual(self.call("/api/summary", cookie=guest)[0], 401)
        role = {"name": "Gast", "role": ADMIN}
        self.assertEqual(self.call("/api/auth/users/role", role, admin)[0], 200)
        status, answer, _c = self.call(
            "/api/auth/users/delete", {"name": "Gast"}, admin
        )
        self.assertEqual(
            (status, [u["name"] for u in answer["users"]]), (200, ["Chef"])
        )
        status, answer, _c = self.call("/api/auth/token", {"password": PW}, admin)
        self.assertEqual(status, 200)
        self.assertIn("emergency_token", answer)

    def test_emergency_reset_over_http_signs_in_without_a_session(self):
        _admin, _guest, token = self.two_accounts()
        data = {"token": token, "name": "Chef", "password": NEW_PW}
        cookie, _answer = self.signed_in("/api/auth/emergency", data)
        self.assertEqual(self.call("/api/connectors", cookie=cookie)[0], 200)

    def test_cookie_is_hidden_from_scripts_and_other_sites(self):
        _s, _a, cookie = self.call("/api/auth/setup", self.chef())
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn(f"Max-Age={SESSION_S}", cookie)

    def test_cookie_has_no_secure_flag_over_plain_http(self):
        # sonst schickte der Browser das Cookie über http nie mit, die Anmeldung ginge verloren
        _s, _a, cookie = self.call("/api/auth/setup", self.chef())
        self.assertNotIn("; Secure", cookie)

    def test_cookie_is_secure_behind_an_https_proxy(self):
        # tailscale serve: der Browser spricht https, der Proxy den Server http
        proxied = {"X-Forwarded-Proto": "https"}
        _s, _a, cookie = self.call("/api/auth/setup", self.chef(), headers=proxied)
        self.assertIn("; Secure", cookie)
        self.assertIn("HttpOnly", cookie)

    def test_deleting_the_cookie_behind_an_https_proxy_stays_secure(self):
        # ein Cookie ohne Secure kann ein Secure-Cookie nicht überschreiben (Chrome)
        proxied = {"X-Forwarded-Proto": "https"}
        _s, _a, cookie = self.call("/api/auth/setup", self.chef(), headers=proxied)
        _s, _a, cleared = self.call(
            "/api/auth/logout", {}, cookie.split(";")[0], headers=proxied
        )
        self.assertIn("Max-Age=0; HttpOnly; SameSite=Strict; Secure", cleared)

    def test_https_is_taken_from_the_first_forwarded_protocol(self):
        self.assertTrue(auth_http.is_https({"X-Forwarded-Proto": "HTTPS, http"}))
        self.assertTrue(auth_http.is_https({"X-Forwarded-Proto": " https , http"}))
        self.assertFalse(auth_http.is_https({"X-Forwarded-Proto": "http, https"}))
        self.assertFalse(auth_http.is_https({}))

    @staticmethod
    def forwarded(*lines):
        """Kopfzeilen X-Forwarded-For, wie der Server sie liest (eine Zeile je Wert)."""
        headers = http.client.HTTPMessage()
        for line in lines:
            headers.add_header("X-Forwarded-For", line)
        return headers

    def test_client_behind_a_local_proxy_is_the_last_forwarded_address(self):
        own = TRUSTED
        self.assertEqual(own("127.0.0.1", self.forwarded("100.64.0.7")), "100.64.0.7")
        self.assertEqual(own("::1", self.forwarded("100.64.0.7")), "100.64.0.7")
        # was das Gerät selbst vorangestellt hat, zählt nicht
        self.assertEqual(
            own("127.0.0.1", self.forwarded("6.6.6.6, 100.64.0.7")), "100.64.0.7"
        )
        # mehrere Kopfzeilen: der letzte Eintrag der letzten Zeile
        self.assertEqual(
            own("127.0.0.1", self.forwarded("6.6.6.6", "7.7.7.7, 100.64.0.7")),
            "100.64.0.7",
        )
        # IPv6 wird in die kurze Schreibweise gebracht, ein Gerät hat so nur eine Kennung
        self.assertEqual(
            own("127.0.0.1", self.forwarded("FD7A:115C:A1E0:0:0:0:0:1")),
            "fd7a:115c:a1e0::1",
        )

    def test_client_without_a_usable_forwarded_address_stays_the_peer(self):
        own = TRUSTED
        unusable = ((), ("",), ("unbekannt",), ("100.64.0.7,",), ("a" * 5000,))
        # eine gültige Zeile davor ersetzt die ungültige letzte nicht
        unusable += (("100.64.0.7", "unbekannt"),)
        # mit Port oder Klammern ist es keine reine Adresse
        unusable += (("100.64.0.7:51234",), ("[fd7a::1]:443",))
        for lines in unusable:
            for peer in ("127.0.0.1", "::1"):  # es bleibt die jeweilige Gegenstelle
                self.assertEqual(own(peer, self.forwarded(*lines)), peer)

    def test_unusable_forwarded_address_is_logged_short_and_quoted(self):
        own = TRUSTED
        with self.assertLogs("energie", "WARNING") as logged:
            own("127.0.0.1", self.forwarded("x" * 500))
        self.assertLess(len(logged.output[0]), 250)
        self.assertIn("'xxx", logged.output[0])  # als Darstellung mit Anführungszeichen
        for empty in ("", "100.64.0.7,"):  # auch ein leerer letzter Eintrag fällt auf
            with self.assertLogs("energie", "WARNING"):
                own("127.0.0.1", self.forwarded(empty))
        # kein Fehler: kein Kopf, gültige Adresse, Unsinn von einem anderen Rechner
        with self.assertNoLogs("energie", "WARNING"):
            own("127.0.0.1", self.forwarded())
            own("127.0.0.1", self.forwarded("100.64.0.7"))
            own("192.168.0.20", self.forwarded("unbekannt"))

    def test_one_device_has_one_address_in_any_spelling(self):
        own = TRUSTED
        for spelling in ("::ffff:100.64.0.7", "::FFFF:6440:7", "100.64.0.7"):
            self.assertEqual(own("127.0.0.1", self.forwarded(spelling)), "100.64.0.7")
        self.assertEqual(
            own("127.0.0.1", self.forwarded("fe80::1%eth0")), "fe80::1"
        )  # ohne Zonen-Kennung

    def test_forwarded_address_from_another_machine_is_ignored(self):
        # sonst wählte sich jedes Gerät seine Kennung selbst und umginge die Sperre
        spoofed = self.forwarded("100.64.0.7")
        for peer in ("192.168.0.20", "100.64.0.8", "fe80::1", "0.0.0.0", "128.0.0.1"):
            self.assertEqual(TRUSTED(peer, spoofed), peer)

    def test_every_loopback_peer_counts_as_a_local_proxy(self):
        spoofed = self.forwarded("100.64.0.7")
        for peer in ("127.0.0.1", "127.0.0.2", "::1", "::ffff:127.0.0.1"):
            self.assertEqual(TRUSTED(peer, spoofed), "100.64.0.7")
        # IPv4 in IPv6 von einem anderen Rechner bleibt ein fremder Peer
        self.assertEqual(TRUSTED("::ffff:192.168.0.20", spoofed), "::ffff:192.168.0.20")

    def test_forwarded_address_counts_only_when_the_proxy_is_trusted(self):
        auth_http._hint_unused_proxy.cache_clear()
        self.addCleanup(auth_http._hint_unused_proxy.cache_clear)
        spoofed = self.forwarded("100.64.0.7")
        with self.assertLogs("energie", "WARNING") as logged:
            for peer in ("127.0.0.1", "127.0.0.1", "::1"):
                own = auth_http.client_address(peer, spoofed, trust_proxy=False)
                self.assertEqual(own, peer)
        self.assertEqual(len(logged.output), 1)  # der Hinweis kommt einmal je Start
        self.assertIn("Reiter System", logged.output[0])
        with self.assertNoLogs(
            "energie", "WARNING"
        ):  # mit der Einstellung gibt es keinen
            auth_http._hint_unused_proxy.cache_clear()
            TRUSTED("127.0.0.1", spoofed)

    def test_unusable_header_without_the_setting_names_the_setting(self):
        auth_http._hint_unused_proxy.cache_clear()
        self.addCleanup(auth_http._hint_unused_proxy.cache_clear)
        with self.assertLogs("energie", "WARNING") as logged:
            own = auth_http.client_address(
                "127.0.0.1", self.forwarded("unbekannt"), trust_proxy=False
            )
        self.assertEqual(own, "127.0.0.1")
        self.assertEqual(len(logged.output), 1)
        self.assertIn("Reiter System", logged.output[0])
        self.assertNotIn("ohne Adresse", logged.output[0])

    def test_untrusted_proxy_hint_needs_a_local_proxy(self):
        auth_http._hint_unused_proxy.cache_clear()
        self.addCleanup(auth_http._hint_unused_proxy.cache_clear)
        with self.assertNoLogs("energie", "WARNING"):
            auth_http.client_address("127.0.0.1", self.forwarded(), trust_proxy=False)
            spoofed = self.forwarded("100.64.0.7")
            auth_http.client_address("192.168.0.20", spoofed, trust_proxy=False)

    def test_second_first_request_does_not_log_the_proxy_hint_again(self):
        auth_http._hint_unused_proxy.cache_clear()
        self.addCleanup(auth_http._hint_unused_proxy.cache_clear)
        spoofed = self.forwarded("100.64.0.7")
        writing, contending, finish = (threading.Event() for _ in range(3))
        self.addCleanup(finish.set)

        def slow_warning(*_args, **_kwargs):
            writing.set()
            finish.wait(5)

        class ProbeLock:
            """Meldet jeden Versuch, die Sperre zu nehmen, während der Hinweis noch geschrieben wird."""

            def __init__(self, real):
                self.real = real

            def __enter__(self):
                if writing.is_set():
                    contending.set()
                return self.real.__enter__()

            def __exit__(self, *exc):
                return self.real.__exit__(*exc)

        errors = []

        def request():
            try:
                auth_http.client_address("127.0.0.1", spoofed, trust_proxy=False)
            except Exception as err:  # noqa: BLE001 - der Test prüft, dass keiner auftrat
                errors.append(err)

        # Die erste Anfrage schreibt den Hinweis und hält ihn fest, die zweite kommt dazu, bevor
        # er fertig ist. functools.cache allein ließe auch sie schreiben, erst die Sperre nicht.
        # Ohne Sperre im Code meldet die Sonde nie einen Versuch, dann schlägt contending.wait fehl.
        with (
            mock.patch.object(
                auth_http.LOG, "warning", side_effect=slow_warning
            ) as warned,
            mock.patch.object(auth_http, "_HINT_LOCK", ProbeLock(auth_http._HINT_LOCK)),
        ):
            first = threading.Thread(target=request, daemon=True)
            second = threading.Thread(target=request, daemon=True)
            first.start()
            self.assertTrue(writing.wait(5))
            second.start()
            self.assertTrue(contending.wait(5))
            second.join(
                0.3
            )  # mit der Sperre wartet sie noch, ohne wäre sie längst im Hinweis
            finish.set()
            first.join(5)
            second.join(5)
        # ein nie freigegebener Lock ließe die zweite Anfrage für immer hängen
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(warned.call_count, 1)

    def test_made_up_addresses_do_not_dodge_the_lock_by_default(self):
        self.addCleanup(auth_http._hint_unused_proxy.cache_clear)
        # ein Weiterleiter reicht den Kopf durch, das Gerät erfindet jedes Mal eine Adresse
        for number in range(MAX_FAILURES):
            self.failed_setup({"X-Forwarded-For": f"10.9.9.{number}"})
        status, error = self.failed_setup({"X-Forwarded-For": "10.1.1.1"})
        self.assertEqual(status, 403)
        self.assertIn("Zu viele", error)

    def test_proxy_is_trusted_only_with_a_real_true_in_the_config(self):
        path = os.path.join(self.tmp.name, "config.json")
        for written, expected in ((True, True), (False, False)):
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"trust_proxy": written}, fh)
            with self.assertNoLogs("energie", "WARNING"):
                self.assertIs(load_config(path, self.tmp.name)["trust_proxy"], expected)
        for written in ("true", "false", 1, None):
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"trust_proxy": written}, fh)
            with self.assertLogs("energie", "WARNING"):
                self.assertIs(load_config(path, self.tmp.name)["trust_proxy"], False)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({}, fh)  # Schlüssel fehlt: aus, ohne Warnung
        with self.assertNoLogs("energie", "WARNING"):
            self.assertIs(load_config(path, self.tmp.name)["trust_proxy"], False)

    def test_example_config_keeps_the_proxy_setting_off(self):
        # die Datei wird auf jede Installation verteilt: ein true darin schaltete es überall ein
        example = os.path.join(os.path.dirname(STATIC), "config.example.json")
        self.assertIs(load_config(example, self.tmp.name)["trust_proxy"], False)
        with open(example, encoding="utf-8") as fh:
            self.assertIs(json.load(fh)["trust_proxy"], False)

    def test_app_takes_the_proxy_setting_from_the_config(self):
        self.assertFalse(self.app.trust_proxy)  # Standard: aus
        cfg = load_config(os.path.join(self.tmp.name, "none.json"), self.tmp.name)
        cfg |= {"source": "push", "trust_proxy": True}
        app = App(self.app.store, self.app.collector, cfg)
        self.assertTrue(app.trust_proxy)
        cfg |= {"trust_proxy": "false"}  # ein Text zählt nie als eingeschaltet
        self.assertFalse(App(self.app.store, self.app.collector, cfg).trust_proxy)

    def test_proxy_switch_counts_per_device_without_a_restart(self):
        admin, _ = self.signed_in("/api/auth/setup", self.chef())
        status, answer, _c = self.call("/api/system", {"trust_proxy": True}, admin)
        self.assertEqual((status, answer["trust_proxy"]), (200, True))
        wrong = {"name": "Chef", "password": f"{PW}x"}
        phone = {"X-Forwarded-For": "100.64.0.7"}
        for _ in range(MAX_FAILURES):
            answer = self.call("/api/auth/login", wrong, headers=phone)[1]
            self.assertNotIn("Zu viele", answer["error"])
        answer = self.call("/api/auth/login", wrong, headers=phone)[1]
        self.assertIn("Zu viele", answer["error"])
        right = {"name": "Chef", "password": PW}
        other = {"X-Forwarded-For": "100.64.0.9"}
        self.assertEqual(self.call("/api/auth/login", right, headers=other)[0], 200)
        # wieder aus, ohne Neustart: alle hinter dem Proxy teilen sich einen Zähler
        self.call("/api/system", {"trust_proxy": False}, admin)
        self.assertFalse(self.app.trust_proxy)
        for _ in range(MAX_FAILURES):
            self.call("/api/auth/login", wrong, headers=phone)
        answer = self.call("/api/auth/login", wrong, headers=other)[1]
        self.assertIn("Zu viele", answer["error"])

    def test_proxy_switch_survives_a_restart_and_beats_the_config(self):
        cfg = load_config(os.path.join(self.tmp.name, "none.json"), self.tmp.name)
        cfg |= {"source": "push"}
        for stored, in_config in ((True, False), (False, True)):
            self.app.save_system({"trust_proxy": stored})
            again = App(
                self.app.store, self.app.collector, cfg | {"trust_proxy": in_config}
            )
            self.assertIs(again.trust_proxy, stored)
            self.assertIs(again.system_config({})["trust_proxy"], stored)

    def test_saving_other_settings_leaves_the_proxy_choice_to_the_config(self):
        self.app.save_system({"holiday_state": "BY"})
        cfg = load_config(os.path.join(self.tmp.name, "none.json"), self.tmp.name)
        cfg |= {"source": "push", "trust_proxy": True}
        self.assertTrue(App(self.app.store, self.app.collector, cfg).trust_proxy)

    def test_saving_other_settings_keeps_the_running_proxy_choice(self):
        self.app.trust_proxy = True
        self.app.save_system({"holiday_state": "BY"})
        self.assertTrue(self.app.trust_proxy)

    def test_proxy_switch_stays_when_saving_it_fails(self):
        with (
            mock.patch.object(
                self.app.store,
                "set_json_settings",
                side_effect=sqlite3.OperationalError("voll"),
            ),
            self.assertRaises(sqlite3.OperationalError),
        ):
            self.app.save_system({"trust_proxy": True})
        self.assertFalse(self.app.trust_proxy)

    def test_unreadable_stored_proxy_switch_counts_as_off(self):
        cfg = load_config(os.path.join(self.tmp.name, "none.json"), self.tmp.name)
        cfg |= {"source": "push", "trust_proxy": True}
        for broken in ("kaputt", "1", '"true"', ""):
            self.app.store.set_setting("trust_proxy", broken)
            with self.assertLogs("energie", "WARNING"):
                app = App(self.app.store, self.app.collector, cfg)
            self.assertFalse(app.trust_proxy, broken)

    def test_start_names_a_switch_that_overrules_the_config(self):
        self.app.save_system({"trust_proxy": False})
        cfg = load_config(os.path.join(self.tmp.name, "none.json"), self.tmp.name)
        cfg |= {"source": "push", "trust_proxy": True}
        with self.assertLogs("energie", "INFO") as logged:
            App(self.app.store, self.app.collector, cfg)
        self.assertIn("nicht config.json", "\n".join(logged.output))
        with self.assertNoLogs("energie", "INFO"):
            App(self.app.store, self.app.collector, cfg | {"trust_proxy": False})

    def test_proxy_switch_takes_only_true_or_false(self):
        admin, _ = self.signed_in("/api/auth/setup", self.chef())
        for bad in ("true", "false", 1, 0, None):
            status, _answer, _c = self.call("/api/system", {"trust_proxy": bad}, admin)
            self.assertEqual(status, 400, bad)
            with self.assertRaises(TypeError):  # falscher Feldtyp, nicht falscher Wert
                self.app.save_system({"trust_proxy": bad})
        self.assertFalse(self.app.trust_proxy)
        self.assertIsNone(self.app.store.setting("trust_proxy"))

    def failed_setup(self, headers):
        """Falscher Einrichtungscode: (Status, Fehlertext)."""
        body = self.chef()
        status, answer, _c = self.call(
            "/api/auth/setup",
            body | {"code": wrong_code(body["code"])},
            headers=headers,
        )
        return status, answer["error"]

    def test_lock_over_a_local_proxy_hits_only_the_device_that_failed(self):
        self.app.trust_proxy = True
        phone = {"X-Forwarded-For": "100.64.0.7"}
        for _ in range(
            MAX_FAILURES
        ):  # erlaubte Versuche scheitern am Code, nicht an der Sperre
            status, error = self.failed_setup(phone)
            self.assertEqual(status, 403)
            self.assertNotIn("Zu viele", error)
        status, error = self.failed_setup(phone)
        self.assertEqual(status, 403)
        self.assertIn("Zu viele", error)
        # ein anderes Gerät hinter demselben Proxy ist nicht gesperrt
        other = {"X-Forwarded-For": "100.64.0.9"}
        self.assertEqual(
            self.call("/api/auth/setup", self.chef(), headers=other)[0], 200
        )

    def test_lock_over_a_local_proxy_leaves_direct_access_alone(self):
        self.app.trust_proxy = True
        phone = {"X-Forwarded-For": "100.64.0.7"}
        for _ in range(MAX_FAILURES):
            self.failed_setup(phone)
        # erst belegen, dass das Telefon gesperrt ist: sonst bewiese der Rest nichts
        self.assertIn("Zu viele", self.failed_setup(phone)[1])
        status, error = self.failed_setup(None)  # ohne Kopf: eigener Zähler
        self.assertEqual(status, 403)
        self.assertNotIn("Zu viele", error)

    def test_lock_cannot_be_dodged_with_a_made_up_first_address(self):
        self.app.trust_proxy = True
        # das Gerät wechselt bei jedem Versuch den vorangestellten Wert
        for number in range(MAX_FAILURES):
            status, error = self.failed_setup(
                {"X-Forwarded-For": f"10.9.9.{number}, 100.64.0.7"}
            )
            self.assertEqual(status, 403)
            self.assertNotIn("Zu viele", error)
        status, error = self.failed_setup({"X-Forwarded-For": "10.1.1.1, 100.64.0.7"})
        self.assertEqual(status, 403)
        self.assertIn("Zu viele", error)

    def test_every_sign_in_sets_a_cookie_that_lasts(self):
        _admin, _guest, token = self.two_accounts()
        for path, body in (
            ("/api/auth/login", {"name": "Gast", "password": PW}),
            ("/api/auth/emergency", {"token": token, "name": "Chef", "password": PW}),
        ):
            status, answer, cookie = self.call(path, body)
            self.assertEqual(status, 200, answer)
            self.assertIn(f"Max-Age={SESSION_S}", cookie, path)
            self.assertIn("Path=/", cookie, path)

    def test_wrong_password_is_refused_without_cookie(self):
        self.signed_in("/api/auth/setup", self.chef())
        status, answer, cookie = self.call(
            "/api/auth/login", {"name": "Chef", "password": "falsch-000"}
        )
        self.assertEqual((status, cookie), (403, None))
        self.assertIn("falsch", answer["error"])

    def test_wrong_json_type_is_a_400_and_costs_no_attempt(self):
        status, answer, _cookie = self.call(
            "/api/auth/login", {"name": 123, "password": PW}
        )
        self.assertEqual(status, 400, answer)
        self.assertIn("Text", answer["error"])
        self.assertEqual(self.app.auth.throttle._tries, {})

    def test_health_answers_without_touching_the_database(self):
        with mock.patch.object(
            self.app.auth.store, "session_account", side_effect=sqlite3.Error("weg")
        ):
            cookie = f"{auth_http.cookie_name(self.port)}=irgendeine"
            self.assertEqual(self.call("/api/health", cookie=cookie)[0], 200)
            self.assertEqual(self.call("/api/summary", cookie=cookie)[0], 500)

    def test_internal_errors_answer_without_details(self):
        cookie = f"{auth_http.cookie_name(self.port)}=irgendeine"
        with (
            mock.patch.object(
                self.app.auth.store,
                "session_account",
                side_effect=sqlite3.Error("UNIQUE constraint failed: account.name"),
            ),
            self.assertLogs("energie", "ERROR") as logs,
        ):
            status, answer, _c = self.call("/api/summary", cookie=cookie)
        self.assertEqual((status, answer["error"]), (500, DATABASE_ERROR))
        self.assertIn(
            "UNIQUE constraint", "\n".join(logs.output)
        )  # Einzelheiten im Log
        admin, _a = self.signed_in("/api/auth/setup", self.chef())
        with (
            mock.patch.object(
                self.app.collector,
                "snapshot",
                side_effect=RuntimeError("interne Pfade"),
            ),
            self.assertLogs("energie", "ERROR") as logs,
        ):
            status, answer, _c = self.call("/api/summary", cookie=admin)
        self.assertEqual((status, answer["error"]), (500, INTERNAL_ERROR))
        self.assertIn("interne Pfade", "\n".join(logs.output))

    def test_scrypt_failure_over_http_is_an_internal_error_not_a_bad_request(self):
        self.signed_in("/api/auth/setup", self.chef())
        with (
            mock.patch(
                "energie.auth.hashlib.scrypt", side_effect=ValueError("OpenSSL maxmem")
            ),
            self.assertLogs("energie", "ERROR"),
        ):
            status, answer, cookie = self.call(
                "/api/auth/login", {"name": "Chef", "password": PW}
            )
        self.assertEqual((status, answer["error"], cookie), (500, INTERNAL_ERROR, None))

    def test_key_and_type_errors_of_a_route_reach_the_log(self):
        admin, _a = self.signed_in("/api/auth/setup", self.chef())
        with (
            mock.patch.object(
                self.app.collector, "snapshot", side_effect=KeyError("x")
            ),
            self.assertLogs("energie", "WARNING") as logs,
        ):
            status = self.call("/api/summary?secret=1", cookie=admin)[0]
        self.assertEqual(status, 400)
        self.assertIn("/api/summary", "\n".join(logs.output))
        self.assertNotIn("secret=1", "\n".join(logs.output))  # keine Abfragewerte
        self.assertNotIn("Traceback", "\n".join(logs.output))  # eine Zeile, kein Flut

    def test_malformed_origin_gets_a_normal_answer(self):
        status, answer, _c = self.call(
            "/api/auth/login", {"name": "x"}, headers={"Origin": "http://["}
        )
        self.assertEqual((status, answer["error"]), (403, auth_http.FOREIGN_ORIGIN))

    def test_setup_over_http_needs_the_code_and_never_shows_it(self):
        code = self.app.auth.setup_code
        shown = json.dumps(self.call("/api/auth")[1])
        self.assertNotIn(normalize_token(code), squashed(shown))
        body = self.chef()
        for sent in (None, "", wrong_code(code)):
            status, answer, cookie = self.call("/api/auth/setup", body | {"code": sent})
            self.assertEqual(status, 403, answer)
            self.assertIn("Einrichtungscode", answer["error"])
            self.assertNotIn(normalize_token(code), squashed(json.dumps(answer)))
            self.assertIsNone(cookie)
        self.assertTrue(self.app.auth.setup_required())
        status, answer, cookie = self.call("/api/auth/setup", body)
        self.assertEqual(status, 200, answer)
        self.assertIn("emergency_token", answer)
        # auch die erfolgreiche Antwort gibt den eingesandten Code nicht zurück
        self.assertNotIn(normalize_token(code), squashed(json.dumps(answer)))
        self.assertIsNotNone(cookie)
        self.assertNotIn(
            normalize_token(code), squashed(cookie)
        )  # auch nicht im Cookie

    def test_setup_over_http_is_locked_per_client_and_names_it(self):
        body = self.chef()
        wrong = wrong_code(body["code"])
        for _ in range(MAX_FAILURES):
            self.assertEqual(
                self.call("/api/auth/setup", body | {"code": wrong})[0], 403
            )
        status, answer, _c = self.call("/api/auth/setup", body)
        self.assertEqual(status, 403)
        self.assertIn("Zu viele", answer["error"])
        self.assertTrue(self.app.auth.setup_required())
        with mock.patch.object(self.app.auth, "setup") as setup:
            setup.side_effect = AuthError("x")
            self.call("/api/auth/setup", body)
        self.assertEqual(setup.call_args.args[3], "127.0.0.1")

    def test_finished_setup_answers_done_over_http(self):
        self.signed_in("/api/auth/setup", self.chef())
        status, answer, _c = self.call(
            "/api/auth/setup",
            {"name": "Zweiter", "password": PW, "code": "AAAA-AAAA-AAAA-AAAA"},
        )
        self.assertEqual(status, 403)
        self.assertIn("bereits", answer["error"])

    def test_same_site_post_reaches_its_route(self):
        status, answer, _cookie = self.call(
            "/api/auth/setup",
            self.chef(),
            headers={"Origin": f"http://127.0.0.1:{self.port}"},
        )
        self.assertEqual(status, 200, answer)
        self.assertIn("emergency_token", answer)
        self.assertFalse(self.app.auth.setup_required())

    def test_foreign_site_cannot_post(self):
        foreign = {"Origin": "http://boese.example"}
        for path in ("/api/auth/setup", "/api/system/restart", "/api/ingest"):
            status, answer, _c = self.call(
                path, {"name": "x", "password": PW}, headers=foreign
            )
            self.assertEqual(
                (status, answer["error"]), (403, auth_http.FOREIGN_ORIGIN), path
            )
        self.assertTrue(self.app.auth.setup_required())

    def test_http_page_cannot_post_to_the_https_app(self):
        # der Proxy meldet https; dieselbe Adresse über http ist eine fremde Seite
        authority = f"127.0.0.1:{self.port}"
        data = {"name": "x", "password": PW}
        status, answer, _c = self.call(
            "/api/auth/setup",
            data,
            headers={"Origin": f"http://{authority}", "X-Forwarded-Proto": "https"},
        )
        self.assertEqual((status, answer["error"]), (403, auth_http.FOREIGN_ORIGIN))
        # die https-Seite derselben Adresse wird nicht als fremd abgewiesen
        _status, answer, _c = self.call(
            "/api/auth/setup",
            data,
            headers={"Origin": f"https://{authority}", "X-Forwarded-Proto": "https"},
        )
        self.assertNotEqual(answer.get("error"), auth_http.FOREIGN_ORIGIN)

    def test_ingest_needs_its_secret_but_no_login(self):
        status, answer, _c = self.call(
            "/api/ingest", {"secret": "falsch", "values": {}}
        )
        self.assertEqual((status, answer["error"]), (403, "falsches Geheimnis"))
        good = {"secret": "push-geheimnis", "values": {"sensor.x": 5}}
        self.assertEqual(self.call("/api/ingest", good)[0], 200)

    def test_foreign_cookies_of_the_same_host_do_not_log_out(self):
        admin, _ = self.signed_in("/api/auth/setup", self.chef())
        cookies = f'x=hello world; a={{"b":1}}; bad@key=1; {admin}'
        self.assertEqual(self.call("/api/summary", cookie=cookies)[0], 200)

    def test_unusable_content_length_is_refused(self):
        for value in ("-1", "viel"):
            connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            self.addCleanup(connection.close)
            connection.putrequest("POST", "/api/auth/login")
            connection.putheader("Content-Length", value)
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 400, value)

    def test_broken_cookie_is_treated_as_not_signed_in(self):
        cookie = f'{auth_http.cookie_name(self.port)}="; ;='
        self.assertEqual(self.call("/api/summary", cookie=cookie)[0], 401)
