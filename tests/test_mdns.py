import os
import socket
import struct
import unittest
from types import SimpleNamespace
from unittest import mock

from energie.mdns import (
    HEADER,
    MAX_RESTARTS,
    RESTARTS_ENV,
    MdnsResponder,
    MdnsWatchdog,
    answer,
    answer_address,
    clean_hostname,
    encode_name,
    questions,
    read_name,
    resolve,
)
from energie.mdns import query as probe_query
from energie.server import App


def query(name, qtype=1, flags=0):
    return (
        HEADER.pack(0, flags, 1, 0, 0, 0)
        + encode_name(name)
        + struct.pack("!HH", qtype, 1)
    )


class MdnsTest(unittest.TestCase):
    def test_question_is_parsed_case_insensitive(self):
        self.assertEqual(
            questions(query("EnergyMonitor.local")), [("energymonitor.local", 1)]
        )

    def test_answers_from_other_devices_are_ignored(self):
        self.assertEqual(questions(query("x.local", flags=0x8400)), [])

    def test_broken_packets_do_not_raise(self):
        for data in (b"", b"\x00" * 5, HEADER.pack(0, 0, 1, 0, 0, 0) + b"\x3fabc"):
            self.assertEqual(questions(data), [])

    def test_compression_loop_is_rejected(self):
        loop = HEADER.pack(0, 0, 1, 0, 0, 0) + b"\xc0\x0c"  # Verweis auf sich selbst
        self.assertEqual(questions(loop), [])

    def test_compression_loop_fails_on_the_hop_limit(self):
        loop = HEADER.pack(0, 0, 1, 0, 0, 0) + b"\xc0\x0c"
        with self.assertRaisesRegex(ValueError, "Ungültiger Verweis"):
            read_name(loop, HEADER.size)

    def test_pointer_cut_off_at_the_end_of_the_packet_is_rejected(self):
        cut = HEADER.pack(0, 0, 1, 0, 0, 0) + b"\xc0"
        with self.assertRaisesRegex(ValueError, "Ungültiger Verweis"):
            read_name(cut, HEADER.size)

    def test_pointer_is_followed_and_the_end_lies_behind_the_pointer(self):
        data = HEADER.pack(0, 0, 1, 0, 0, 0) + b"\x01A\x00" + b"\xc0\x0c"
        pointer_pos = HEADER.size + 3
        self.assertEqual(read_name(data, pointer_pos), ("a", pointer_pos + 2))

    def test_answer_carries_name_and_address(self):
        data = answer("EnergyMonitor", "192.168.1.20")
        _ident, flags, _qd, an, _ns, _ar = HEADER.unpack_from(data)
        self.assertEqual((flags, an), (0x8400, 1))
        self.assertIn(encode_name("EnergyMonitor.local"), data)
        self.assertTrue(data.endswith(socket.inet_aton("192.168.1.20")))

    def test_hostname_validation(self):
        self.assertEqual(clean_hostname(" EnergyMonitor.local "), "EnergyMonitor")
        self.assertEqual(clean_hostname(None), "EnergyMonitor")
        for bad in ("", "-x", "x-", "a b", "über", "a" * 64):
            with self.assertRaises(ValueError):
                clean_hostname(bad)


if __name__ == "__main__":
    unittest.main()


HERE = "192.168.1.20"


class AnswerAddressTest(unittest.TestCase):
    def test_legacy_answer_to_probe_query_is_read(self):
        question = probe_query("EnergyMonitor", 77)[12:]
        data = answer("EnergyMonitor", HERE, 77, question)
        self.assertEqual(answer_address(data, "EnergyMonitor", 77), HERE)

    def test_multicast_answer_without_question_is_read(self):
        data = answer("EnergyMonitor", HERE, 5)
        self.assertEqual(answer_address(data, "energymonitor", 5), HERE)

    def test_other_name_other_id_or_query_is_ignored(self):
        question = probe_query("EnergyMonitor", 77)[12:]
        data = answer("EnergyMonitor", HERE, 77, question)
        self.assertIsNone(answer_address(data, "Anderer", 77))
        self.assertIsNone(answer_address(data, "EnergyMonitor", 78))
        self.assertIsNone(answer_address(probe_query("EnergyMonitor", 77), "x", 77))

    def test_broken_packets_do_not_raise(self):
        for data in (b"", b"\0" * 5, answer("A", HERE)[:-3]):
            self.assertIsNone(answer_address(data, "A", 0))


@unittest.skipUnless(
    os.name == "nt", "Multicast-Schleife nur auf dem Zielrechner geprüft"
)
class ResolveTest(unittest.TestCase):
    def test_running_responder_resolves_and_unknown_name_does_not(self):
        responder = MdnsResponder("EnergieTestProbe")
        if not responder.start():
            self.skipTest("mDNS nicht startbar")
        self.addCleanup(responder.stop)
        self.assertEqual(
            resolve("EnergieTestProbe", responder.address, tries=2, wait=1.0),
            responder.address,
        )
        self.assertIsNone(
            resolve("EnergieNichtDa", responder.address, tries=1, wait=0.3)
        )


class FailedStartTest(unittest.TestCase):
    def test_a_failed_start_leaves_no_address_behind(self):
        # sonst meldet die Einstellungsseite "läuft", obwohl kein Socket offen ist
        responder = MdnsResponder("x")
        with (
            mock.patch("energie.mdns.local_address", return_value="192.0.2.1"),
            mock.patch.object(responder, "_open", side_effect=OSError("belegt")),
        ):
            self.assertFalse(responder.rename("neu"))
        self.assertEqual(responder.hostname, "neu")
        self.assertIsNone(responder.address)


class WatchdogTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(RESTARTS_ENV, None)
        addr = mock.patch("energie.mdns.local_address", return_value=HERE)
        addr.start()
        self.addCleanup(addr.stop)
        self.restarts = []
        self.found = HERE

    def watchdog(self):
        mdns = mock.Mock(hostname="EnergyMonitor")
        return MdnsWatchdog(
            mdns, lambda: self.restarts.append(1), lookup=lambda *_a: self.found
        )

    def test_resolvable_name_causes_no_restart(self):
        self.assertTrue(self.watchdog().check())
        self.assertEqual(self.restarts, [])

    def test_failure_restarts_at_most_three_times(self):
        self.found = None
        dog = self.watchdog()
        for _ in range(MAX_RESTARTS + 3):
            self.assertFalse(dog.check())
        self.assertEqual(len(self.restarts), MAX_RESTARTS)

    def test_counter_survives_in_environment_and_resets_on_success(self):
        self.found = None
        self.watchdog().check()
        self.assertEqual(os.environ[RESTARTS_ENV], "1")
        self.found = HERE
        self.assertTrue(self.watchdog().check())
        self.assertNotIn(RESTARTS_ENV, os.environ)
        self.found = None
        for _ in range(MAX_RESTARTS):
            self.watchdog().check()
        self.assertEqual(
            len(self.restarts), MAX_RESTARTS + 1
        )  # Zähler war wieder bei 0

    def test_wrong_address_counts_as_failure(self):
        self.found = "10.0.0.5"
        self.assertFalse(self.watchdog().check())
        self.assertEqual(len(self.restarts), 1)

    def test_missing_network_counts_as_failure_without_raising(self):
        with mock.patch("energie.mdns.local_address", side_effect=OSError("kein Netz")):
            self.assertFalse(self.watchdog().check())
        self.assertEqual(len(self.restarts), 1)

    def test_garbage_in_environment_is_treated_as_zero(self):
        os.environ[RESTARTS_ENV] = "abc"
        self.assertEqual(self.watchdog().restarts, 0)

    def test_no_warning_while_fine_or_not_yet_checked(self):
        dog = self.watchdog()
        self.assertIsNone(dog.warning())
        dog.check()
        self.assertIsNone(dog.warning())

    def test_warning_names_host_and_restart_number(self):
        self.found = None
        dog = self.watchdog()
        dog.check()
        self.assertIn("EnergyMonitor.local", dog.warning())
        self.assertIn("1 von 3", dog.warning())

    def test_warning_stays_after_restart_until_resolved(self):
        os.environ[RESTARTS_ENV] = "2"
        dog = self.watchdog()  # neuer Prozess, noch nicht geprüft
        self.assertIn("2 von 3", dog.warning())
        dog.check()
        self.assertIsNone(dog.warning())

    def test_warning_after_giving_up(self):
        self.found = None
        dog = self.watchdog()
        for _ in range(MAX_RESTARTS + 1):
            dog.check()
        self.assertIn("auch nach 3", dog.warning())

    def test_app_reports_warning_as_list(self):
        self.found = None
        dog = self.watchdog()
        dog.check()
        app = SimpleNamespace(mdns_watchdog=dog, updater=None)
        self.assertEqual(App.warnings(app), [dog.warning()])
        self.assertEqual(
            App.warnings(SimpleNamespace(mdns_watchdog=None, updater=None)), []
        )

    def test_warning_disappears_when_name_resolves_again(self):
        self.found = None
        dog = self.watchdog()
        dog.check()
        self.assertIsNotNone(dog.warning())
        self.found = HERE
        dog.check()
        self.assertIsNone(dog.warning())
        self.assertEqual(
            App.warnings(SimpleNamespace(mdns_watchdog=dog, updater=None)), []
        )
