import socket
import struct
import threading
import unittest
from unittest import mock

from energie.connectors import ConnectorError
from energie.connectors.sma_em import (
    GROUP,
    PORT,
    SmaEnergyMeterConnector,
    parse_packet,
    power_values,
)

SERIAL = 1901425180
TEST_SERIAL = 7654321  # eindeutig, damit kein echter Zähler im Netz den Test stört


def block(index, datatype, value, channel=0):
    size = 8 if datatype == 4 else 12
    return bytes([channel, index, datatype, 0]) + value.to_bytes(size - 4, "big")


def packet(measurements, serial=SERIAL):
    """Energy-Meter-Paket wie vom Zähler: Kopf, Messwertblöcke, Endkennung."""
    head = b"SMA\x00" + bytes.fromhex("000402a000000001") + b"\x02\x44\x00\x10\x60\x69"
    head += b"\x01\x5d" + serial.to_bytes(4, "big") + b"\x32\x1a\xfb\x0b"
    body = b"".join(
        block(i, 4, v) + block(i, 8, v * 1000) for i, v in measurements.items()
    )
    version = bytes([144, 0, 0, 0]) + (33559122).to_bytes(4, "big")
    return head + body + version + bytes(4)


# 691,6 W Bezug, L1 366,3 + L2 199,8 + L3 125,5 (Werte des echten Zählers)
SAMPLE = {1: 6916, 2: 0, 21: 3663, 22: 0, 41: 1998, 42: 0, 61: 1255, 62: 0}


class ParseTest(unittest.TestCase):
    def test_packet_values(self):
        serial, raw = parse_packet(packet(SAMPLE))
        self.assertEqual(serial, SERIAL)
        self.assertEqual(raw[1], 6916)
        self.assertEqual(raw[61], 1255)
        self.assertNotIn(144, raw)  # Softwareversion ist kein Messwert

    def test_powers(self):
        watts = power_values(parse_packet(packet(SAMPLE))[1])
        self.assertEqual(watts["grid"], 691.6)
        self.assertEqual(watts["consume"], 691.6)
        self.assertEqual(watts["supply"], 0.0)
        self.assertEqual((watts["l1"], watts["l2"], watts["l3"]), (366.3, 199.8, 125.5))

    def test_feed_in_is_negative(self):
        watts = power_values({1: 0, 2: 25000, 21: 0, 22: 8000})
        self.assertEqual(watts["grid"], -2500.0)
        self.assertEqual(watts["l1"], -800.0)
        self.assertIsNone(watts["l2"])  # Phase fehlt im Paket

    def test_garbage_and_incomplete_packets(self):
        self.assertIsNone(parse_packet(b"hallo"))
        self.assertIsNone(parse_packet(b"X" * 100))
        self.assertIsNone(power_values({13: 583}))
        cut = packet(SAMPLE)[:-30]  # abgeschnitten: kein Absturz, nur weniger Werte
        self.assertIsNotNone(parse_packet(cut))


class CleanTest(unittest.TestCase):
    def test_config(self):
        self.assertEqual(
            SmaEnergyMeterConnector.clean(
                {"serial": " 123 ", "interface": "192.168.0.2"}
            ),
            {"serial": "123", "interface": "192.168.0.2"},
        )
        self.assertEqual(
            SmaEnergyMeterConnector.clean(None), {"serial": "", "interface": ""}
        )
        for bad in (
            {"serial": "abc"},
            {"serial": "1" * 13},
            {"interface": "x.y"},
            {"interface": "1.2.3"},
        ):
            with self.assertRaises(ValueError, msg=str(bad)):
                SmaEnergyMeterConnector.clean(bad)


class ReceiveTest(unittest.TestCase):
    """Echter UDP-Empfang über Loopback: das Paket geht an den Port, der Konnektor liest es."""

    def connector(self, serial=""):
        return SmaEnergyMeterConnector({"serial": serial, "interface": ""})

    def send_later(self, data):
        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sender.close)
        return lambda: sender.sendto(data, ("127.0.0.1", PORT))

    def test_reads_a_packet_from_the_socket(self):
        conn = self.connector(serial=str(TEST_SERIAL))
        data = packet(SAMPLE, serial=TEST_SERIAL)
        original = conn._open

        done = threading.Event()

        def resend():
            # Läuft auf dem Rechner ein zweiter Empfänger (z. B. der Live-Server), kann das
            # einzelne Loopback-Paket bei ihm landen: deshalb mehrfach senden
            send = self.send_later(data)
            while not done.wait(0.05):
                send()

        def open_and_send():
            sock = original()
            threading.Thread(target=resend, daemon=True).start()
            return sock

        self.addCleanup(done.set)
        with mock.patch.object(conn, "_open", open_and_send):
            values, problems = conn.read()
        done.set()
        self.assertEqual(values["grid"], 691.6)
        self.assertEqual(problems, {})

    def test_wrong_serial_is_ignored_until_timeout(self):
        conn = self.connector(serial="42")
        original = conn._open

        def open_and_send():
            sock = original()
            self.send_later(packet(SAMPLE))()
            return sock

        with (
            mock.patch("energie.connectors.sma_em.TIMEOUT_S", 0.5),
            mock.patch.object(conn, "_open", open_and_send),
            self.assertRaisesRegex(ConnectorError, "Kein Paket"),
        ):
            conn.read()

    def test_socket_errors_become_connector_errors(self):
        conn = self.connector()
        with (
            mock.patch.object(conn, "_open", side_effect=OSError("kaputt")),
            self.assertRaisesRegex(ConnectorError, "kaputt"),
        ):
            conn.read()

    def test_constants(self):
        self.assertEqual((GROUP, PORT), ("239.12.255.254", 9522))
        self.assertEqual(struct.calcsize("4s4s"), 8)


if __name__ == "__main__":
    unittest.main()
