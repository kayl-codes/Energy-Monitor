import socketserver
import struct
import threading
import time
import unittest
from unittest import mock

from energie.connectors import CATEGORIES, TYPES, ConnectorError
from energie.connectors.deye import (
    MODES,
    PROFILES,
    DeyeConnector,
    crc16,
    decode,
    mbap_request,
    modbus_request,
    v5_frames,
    v5_request,
)

LOGGER_SERIAL = 2712345678


def signed(value):
    return value & 0xFFFF


def place(spec, words, name, raw):
    """Rohwert eines Messwerts an seine Registerstelle schreiben (32-Bit: niedriges Wort zuerst)."""
    address = spec["values"][name][0]
    if isinstance(address, tuple):
        low, high = address
        words[low - spec["start"]] = raw & 0xFFFF
        words[high - spec["start"]] = raw >> 16 & 0xFFFF
    else:
        words[address - spec["start"]] = raw


def response_frame(request, modbus, serial=None, control=0x15):
    """Antwortrahmen des Loggers auf eine Anfrage (Zähler und Seriennummer übernommen)."""
    payload = bytes([0x02, 0x01]) + bytes(12) + modbus
    head = struct.pack("<BHBB", 0xA5, len(payload), 0x10, control) + request[5:7]
    head += request[7:11] if serial is None else struct.pack("<I", serial)
    body = head + payload
    return body + bytes([sum(body[1:]) & 0xFF, 0x15])


def modbus_answer(slave, words):
    body = bytes([slave, 0x03, 2 * len(words)]) + struct.pack(f">{len(words)}H", *words)
    return body + struct.pack("<H", crc16(body))


class Logger(socketserver.BaseRequestHandler):
    """Spielt den WLAN-Logger: liest eine V5-Anfrage und antwortet nach Vorgabe des Tests."""

    behaviour = None  # Funktion (Anfrage) → Liste von Antwort-Bytes

    def handle(self):
        request = self.request.recv(2048)
        for chunk in Logger.behaviour(request):
            self.request.sendall(chunk)


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Logger)
        cls.server.daemon_threads = True
        cls.host = f"127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def connector(self, profile="sg04lp3", **extra):
        cfg = DeyeConnector.clean(
            {
                "host": self.host,
                "serial": str(LOGGER_SERIAL),
                "profile": profile,
                **extra,
            }
        )
        return DeyeConnector(cfg)

    @staticmethod
    def words(profile, **values):
        spec = PROFILES[profile]
        out = [0] * spec["count"]
        for name, raw in values.items():
            place(spec, out, name, raw)
        return out


class ProtocolTest(unittest.TestCase):
    def test_crc16_known_vector(self):
        self.assertEqual(modbus_request(1, 0, 1), bytes.fromhex("010300000001840a"))

    def test_v5_request_layout(self):
        modbus = modbus_request(1, 587, 87)
        frame = v5_request(LOGGER_SERIAL, 7, modbus)
        self.assertEqual((frame[0], frame[-1]), (0xA5, 0x15))
        self.assertEqual(struct.unpack_from("<H", frame, 1)[0], 15 + len(modbus))
        self.assertEqual((frame[3], frame[4]), (0x10, 0x45))
        self.assertEqual(struct.unpack_from("<H", frame, 5)[0], 7)
        self.assertEqual(struct.unpack_from("<I", frame, 7)[0], LOGGER_SERIAL)
        self.assertEqual(frame[11], 0x02)
        self.assertEqual(frame[26:-2], modbus)  # 11 Byte Kopf + 15 Byte Nutzdatenkopf
        self.assertEqual(frame[-2], sum(frame[1:-2]) & 0xFF)

    def test_frames_are_split_and_junk_is_skipped(self):
        one = v5_request(1, 1, b"\x01\x03\x00\x00\x00\x01\x84\x0a")
        two = v5_request(1, 2, b"\x01\x03\x00\x00\x00\x01\x84\x0a")
        frames, rest = v5_frames(b"\x00\x00" + one + two + one[:5])
        self.assertEqual(frames, [one, two])
        self.assertEqual(rest, one[:5])

    def test_decode_signs_and_sum(self):
        spec = PROFILES["sg04lp3"]
        words = [0] * spec["count"]

        def put(name, raw):
            words[spec["values"][name][0] - spec["start"]] = raw

        put("pv1", 1200)
        put("pv2", 800)
        put("battery", signed(-1500))
        put("soc", 55)
        put("battery_voltage", 5120)
        put("grid", signed(-300))
        put("load", 900)
        values, problems = decode(spec, words)
        self.assertEqual(values["pv"], 2000)
        self.assertEqual(values["battery"], -1500)
        self.assertEqual(values["grid"], -300)
        self.assertEqual(values["battery_voltage"], 51.2)
        self.assertEqual(values["load"], 900)
        self.assertEqual(problems, {})

    def test_every_profile_value_lies_inside_its_block(self):
        for key, spec in PROFILES.items():
            self.assertLessEqual(spec["count"], 125, key)  # Modbus-Grenze je Anfrage
            for name, (address, _kind, _factor, _unit) in spec["values"].items():
                for register in address if isinstance(address, tuple) else (address,):
                    self.assertIn(
                        register,
                        range(spec["start"], spec["start"] + spec["count"]),
                        f"{key}.{name}",
                    )

    def test_hp3_scales_by_ten_and_joins_32_bit_registers(self):
        spec = PROFILES["hp3"]
        words = [0] * spec["count"]
        for name, raw in {
            "pv1": 100,
            "pv2": 200,
            "pv3": 300,
            "pv4": 400,
            "battery": signed(-150),
            "soc": 55,
            "battery_voltage": 4012,
            "grid": -3000,  # liegt in zwei Registern, niedriges Wort zuerst
            "_inverter": 5000,
        }.items():
            place(spec, words, name, raw)
        values, problems = decode(spec, words)
        self.assertEqual(values["pv"], 10000)
        self.assertEqual(values["pv3"], 3000)
        self.assertEqual(values["battery"], -1500)
        self.assertEqual(values["battery_voltage"], 401.2)
        self.assertEqual(values["grid"], -3000)
        self.assertEqual(values["load"], 2000)  # Wechselrichter 5000 + Netz −3000
        self.assertNotIn("_inverter", values)
        self.assertEqual(problems, {})

    def test_32_bit_value_with_a_set_high_word_is_not_truncated(self):
        spec = PROFILES["hp3"]
        words = [0] * spec["count"]
        place(spec, words, "grid", 70000)  # braucht das hohe Wort
        self.assertEqual(decode(spec, words)[0]["grid"], 70000)

    def test_decode_flags_implausible_soc_and_unused_registers(self):
        spec = PROFILES["sg04lp3"]
        words = [0] * spec["count"]
        words[spec["values"]["soc"][0] - spec["start"]] = 250
        words[spec["values"]["pv1"][0] - spec["start"]] = 0xFFFF
        words[spec["values"]["pv2"][0] - spec["start"]] = 0xFFFF
        values, problems = decode(spec, words)
        self.assertIsNone(values["soc"])
        self.assertIn("unplausibel", problems["soc"])
        self.assertIsNone(values["pv1"])
        self.assertIsNone(values["pv"])


class CleanTest(unittest.TestCase):
    def test_valid_and_defaults(self):
        cfg = DeyeConnector.clean({"host": "192.168.0.50", "serial": " 2712345678 "})
        self.assertEqual(cfg["profile"], "sg04lp3")
        self.assertEqual(cfg["slave"], 1)
        self.assertEqual(cfg["serial"], "2712345678")

    def test_invalid_input_is_rejected(self):
        for config in (
            {"host": "", "serial": "1"},
            {"host": "a", "serial": ""},
            {"host": "a", "serial": "12ab"},
            {"host": "a", "serial": "1" * 11},
            {"host": "a", "serial": "1", "profile": "x"},
            {"host": "a", "serial": "1", "slave": "0"},
            {"host": "a", "serial": "1", "slave": "300"},
        ):
            with self.assertRaises(ValueError, msg=str(config)):
                DeyeConnector.clean(config)

    def test_serial_with_letters_or_beyond_32_bit_is_explained(self):
        with self.assertRaisesRegex(ValueError, "Buchstaben"):
            DeyeConnector.clean({"host": "a", "serial": "D25831234020"})
        with self.assertRaisesRegex(ValueError, "4294967295"):
            DeyeConnector.clean({"host": "a", "serial": "4294967296"})
        cfg = DeyeConnector.clean({"host": "a", "serial": "4294967295"})
        self.assertEqual(cfg["serial"], "4294967295")

    def test_registered_as_inverter_with_select_field(self):
        cls = TYPES["deye"]
        self.assertIn(cls.category, CATEGORIES)
        self.assertEqual(cls.category, "inverter")
        selects = {f["key"]: f for f in cls.fields if f["kind"] == "select"}
        self.assertEqual(
            {o["value"] for o in selects["profile"]["options"]}, set(PROFILES)
        )
        self.assertEqual({o["value"] for o in selects["mode"]["options"]}, set(MODES))
        self.assertFalse(
            next(f for f in cls.fields if f["key"] == "serial").get("required")
        )  # beim Gateway entfällt sie, das Formular darf sie nicht erzwingen

    def test_mode_defaults_to_solarman_and_serial_is_only_needed_there(self):
        self.assertEqual(
            DeyeConnector.clean({"host": "a", "serial": "1"})["mode"], "solarman"
        )
        with self.assertRaises(ValueError):
            DeyeConnector.clean({"host": "a", "mode": "solarman"})  # Seriennummer fehlt
        for mode in ("modbus_tcp", "rtu_tcp"):
            cfg = DeyeConnector.clean({"host": "a", "mode": mode, "serial": "D123"})
            self.assertEqual((cfg["mode"], cfg["serial"]), (mode, ""), mode)
        with self.assertRaisesRegex(ValueError, "Verbindungsart"):
            DeyeConnector.clean({"host": "a", "mode": "x", "serial": "1"})


class ReadTest(Fixture):
    def serve(self, profile, answer_for=None, **values):
        words = self.words(profile, **values)

        def behaviour(request):
            modbus = modbus_answer(1, words)
            replies = [response_frame(request, modbus)]
            return answer_for(request, modbus) if answer_for else replies

        Logger.behaviour = staticmethod(behaviour)

    def test_reads_all_values(self):
        self.serve(
            "sg04lp3",
            pv1=1500,
            pv2=500,
            battery=signed(-800),
            soc=60,
            battery_voltage=5100,
            grid=signed(250),
            load=1950,
        )
        values, problems = self.connector().read()
        self.assertEqual(values["pv"], 2000)
        self.assertEqual(values["battery"], -800)
        self.assertEqual(values["soc"], 60)
        self.assertEqual(values["grid"], 250)
        self.assertEqual(values["load"], 1950)
        self.assertEqual(problems, {})

    def test_single_phase_profile_uses_its_own_registers(self):
        self.serve("hybrid_1p", pv1=900, battery=signed(400), soc=80, grid=signed(-120))
        values, _problems = self.connector("hybrid_1p").read()
        self.assertEqual(values["pv"], 900)
        self.assertEqual(values["battery"], 400)
        self.assertEqual(values["soc"], 80)
        self.assertEqual(values["grid"], -120)

    def test_hp3_profile_reads_its_large_block_and_four_strings(self):
        self.serve(
            "hp3",
            pv1=250,
            pv2=250,
            pv3=100,
            pv4=0,
            battery=signed(300),
            soc=72,
            grid=-1200,
            _inverter=4000,
        )
        values, problems = self.connector("hp3").read()
        self.assertEqual(values["pv"], 6000)
        self.assertEqual(values["battery"], 3000)
        self.assertEqual(values["soc"], 72)
        self.assertEqual(values["grid"], -1200)
        self.assertEqual(values["load"], 2800)
        self.assertEqual(problems, {})

    def test_heartbeat_and_foreign_frames_before_the_answer_are_ignored(self):
        def answer(request, modbus):
            heartbeat = response_frame(request, b"\x01", control=0x47)
            foreign = response_frame(request, modbus, serial=1)
            return [heartbeat + foreign, response_frame(request, modbus)]

        self.serve("sg04lp3", answer_for=answer, pv1=700)
        self.assertEqual(self.connector().read()[0]["pv"], 700)

    def test_modbus_exception_is_reported(self):
        def answer(request, _modbus):
            body = bytes([1, 0x83, 2])
            return [response_frame(request, body + struct.pack("<H", crc16(body)))]

        self.serve("sg04lp3", answer_for=answer)
        connector = self.connector()
        with self.assertRaisesRegex(ConnectorError, "Modbus-Fehler 2"):
            connector.read()

    def test_corrupt_checksum_is_reported(self):
        def answer(request, modbus):
            return [response_frame(request, modbus[:-1] + bytes([modbus[-1] ^ 0xFF]))]

        self.serve("sg04lp3", answer_for=answer)
        connector = self.connector()
        with self.assertRaisesRegex(ConnectorError, "Prüfsumme"):
            connector.read()

    def test_silent_logger_times_out_with_a_hint(self):
        def silent(_request, _modbus):
            time.sleep(1.5)  # die Verbindung bleibt offen, es kommt nur nichts
            return []

        self.serve("sg04lp3", answer_for=silent)
        connector = self.connector()
        with (
            mock.patch("energie.connectors.deye.TIMEOUT_S", 0.5),
            self.assertRaisesRegex(ConnectorError, "Keine Antwort"),
        ):
            connector.read()

    def test_no_connection(self):
        cfg = DeyeConnector.clean({"host": "127.0.0.1:9", "serial": "1"})
        connector = DeyeConnector(cfg)
        with self.assertRaisesRegex(ConnectorError, "Keine Verbindung"):
            connector.read()

    def test_units(self):
        conn = self.connector()
        self.assertEqual(
            [conn.unit(n) for n in ("pv", "battery", "soc", "battery_voltage")],
            ["W", "W", "%", "V"],
        )


class GatewayTest(Fixture):
    """RS485-Gateway: Modbus TCP (MBAP-Kopf) oder Modbus RTU unverändert über TCP."""

    def serve(self, answer):
        """answer(request) → Liste von Byte-Stücken, die der Test-Server der Reihe nach sendet."""
        Logger.behaviour = staticmethod(answer)

    @staticmethod
    def mbap_answer(request, words, unit=None, tid=None):
        pdu = bytes([0x03, 2 * len(words)]) + struct.pack(f">{len(words)}H", *words)
        head = struct.pack(
            ">HHHB",
            struct.unpack_from(">H", request)[0] if tid is None else tid,
            0,
            len(pdu) + 1,
            request[6] if unit is None else unit,
        )
        return head + pdu

    def hp3_words(self):
        return self.words(
            "hp3",
            pv1=300,
            pv2=200,
            battery=signed(-100),
            soc=40,
            grid=2500,
            _inverter=-500,
        )

    def check_values(self, values):
        self.assertEqual(values["pv"], 5000)
        self.assertEqual(values["battery"], -1000)
        self.assertEqual(values["soc"], 40)
        self.assertEqual(values["grid"], 2500)
        self.assertEqual(values["load"], 2000)

    def test_modbus_tcp_reads_the_hp3_block(self):
        seen = []

        def answer(request):
            seen.append(request)
            return [self.mbap_answer(request, self.hp3_words())]

        self.serve(answer)
        values, problems = self.connector("hp3", mode="modbus_tcp").read()
        self.check_values(values)
        self.assertEqual(problems, {})
        spec = PROFILES["hp3"]
        tid = struct.unpack_from(">H", seen[0])[0]
        self.assertEqual(seen[0], mbap_request(tid, 1, spec["start"], spec["count"]))

    def test_rtu_over_tcp_reads_the_hp3_block_even_when_split(self):
        def answer(request):
            frame = modbus_answer(request[0], self.hp3_words())
            return [
                frame[:2],
                frame[2:7],
                frame[7:],
            ]  # Teile, wie ein Gateway sie schickt

        self.serve(answer)
        values, _problems = self.connector("hp3", mode="rtu_tcp").read()
        self.check_values(values)

    def test_gateway_modes_report_modbus_exceptions(self):
        def tcp(request):
            pdu = bytes([0x83, 2])
            head = struct.pack(">HHHB", struct.unpack_from(">H", request)[0], 0, 3, 1)
            return [head + pdu]

        def rtu(_request):
            body = bytes([1, 0x83, 2])
            return [body + struct.pack("<H", crc16(body))]

        for mode, answer in (("modbus_tcp", tcp), ("rtu_tcp", rtu)):
            self.serve(answer)
            connector = self.connector("hp3", mode=mode)
            with self.assertRaisesRegex(ConnectorError, "Modbus-Fehler 2", msg=mode):
                connector.read()

    def test_modbus_tcp_rejects_foreign_answers(self):
        words = self.hp3_words()
        for label, answer in (
            ("andere Kennung", lambda r: [self.mbap_answer(r, words, tid=1)]),
            ("andere Adresse", lambda r: [self.mbap_answer(r, words, unit=7)]),
            ("zu kurz", lambda r: [self.mbap_answer(r, words[:3])]),
        ):
            self.serve(answer)
            connector = self.connector("hp3", mode="modbus_tcp")
            with self.assertRaises(ConnectorError, msg=label):
                connector.read()

    def test_rtu_over_tcp_rejects_corrupt_checksum_and_wrong_length(self):
        words = self.hp3_words()

        def corrupt(request):
            frame = modbus_answer(request[0], words)
            return [frame[:-1] + bytes([frame[-1] ^ 0xFF])]

        self.serve(corrupt)
        connector = self.connector("hp3", mode="rtu_tcp")
        with self.assertRaisesRegex(ConnectorError, "Prüfsumme"):
            connector.read()
        self.serve(lambda request: [modbus_answer(request[0], words[:5])])
        connector = self.connector("hp3", mode="rtu_tcp")
        with self.assertRaisesRegex(ConnectorError, "Unerwartete"):
            connector.read()

    def test_closed_connection_and_silence_are_explained(self):
        self.serve(lambda _request: [])  # Server schließt, ohne zu antworten
        connector = self.connector("hp3", mode="modbus_tcp")
        with self.assertRaisesRegex(ConnectorError, "Verbindung beendet"):
            connector.read()

        def silent(_request):
            time.sleep(1.5)
            return []

        self.serve(silent)
        connector = self.connector("hp3", mode="rtu_tcp")
        with (
            mock.patch("energie.connectors.deye.TIMEOUT_S", 0.5),
            self.assertRaisesRegex(ConnectorError, "Keine Antwort vom Gateway"),
        ):
            connector.read()

    def test_default_port_depends_on_the_mode(self):
        for mode, port in (("solarman", 8899), ("modbus_tcp", 502), ("rtu_tcp", 502)):
            cfg = DeyeConnector.clean(
                {"host": "192.168.0.9", "serial": "1", "mode": mode}
            )
            connector = DeyeConnector(cfg)
            with (
                mock.patch(
                    "energie.connectors.deye.socket.create_connection",
                    side_effect=OSError("nein"),
                ) as connect,
                self.assertRaisesRegex(ConnectorError, "Keine Verbindung"),
            ):
                connector.read()
            self.assertEqual(connect.call_args.args[0], ("192.168.0.9", port), mode)


if __name__ == "__main__":
    unittest.main()
