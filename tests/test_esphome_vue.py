import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from urllib.parse import unquote

from energie.collector import Collector
from energie.connectors import CATEGORIES, TYPES, ConnectorError, ConnectorManager
from energie.connectors.esphome_vue import EmporiaVueConnector, sensor_names
from energie.connectors.manager import Runner
from energie.flows import MAINS_SUB, empty_sources
from energie.store import Store

CHANNELS = [
    {"key": "main_l1", "name": "Hauptphase L1", "kind": "main", "phase": "L1"},
    {"key": "c01", "name": "Kreis 1", "kind": "circuit", "phase": "L1"},
    {"key": "c02", "name": "Kreis 2", "kind": "circuit", "phase": "L1"},
]


class FakeVue(BaseHTTPRequestHandler):
    """Antwortet wie der ESPHome-web_server: GET /sensor/<Anzeigename> → {"id", "value", "state"}."""

    protocol_version = "HTTP/1.1"
    sensors: ClassVar[dict] = {}
    seen: ClassVar[list] = []

    def do_GET(self):
        FakeVue.seen.append((self.path, self.headers.get("Authorization")))
        name = unquote(self.path).removeprefix("/sensor/")
        if self.headers.get("Authorization") == "reject":
            status, body = 401, b""
        elif name in FakeVue.sensors:
            payload = {
                "id": f"sensor/{name}",
                "value": FakeVue.sensors[name],
                "state": "x W",
            }
            status, body = 200, json.dumps(payload).encode()
        else:
            status, body = 404, b"Not Found"
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def all_sensors(config, value=10.0):
    return {name: value for _signal, name in sensor_names(config)}


class CleanTest(unittest.TestCase):
    def test_defaults_and_names(self):
        cfg = EmporiaVueConnector.clean({"host": " http://emporiavue3.local/ "})
        self.assertEqual(cfg["host"], "emporiavue3.local")
        names = dict(sensor_names(cfg))
        self.assertEqual(names["c01"], "Circuit 1 Power")
        self.assertEqual(names["c16"], "Circuit 16 Power")
        self.assertEqual(names["main_l3"], "Phase L3 Power")
        self.assertEqual(len(names), 19)

    def test_custom_patterns(self):
        cfg = EmporiaVueConnector.clean(
            {"host": "192.168.1.9:8080", "circuit_pattern": "Kreis {n}"}
        )
        self.assertEqual(dict(sensor_names(cfg))["c05"], "Kreis 5")

    def test_invalid_input_is_rejected(self):
        for config in (
            {},
            {"host": "bad host"},
            {"host": "x/y"},
            {"host": "a", "circuit_pattern": "ohne Nummer"},
            {"host": "a", "phase_pattern": "{n} und {n}"},
        ):
            with self.assertRaises(ValueError, msg=str(config)):
                EmporiaVueConnector.clean(config)

    def test_registered_as_meter_with_channels(self):
        cls = TYPES["esphome_vue"]
        self.assertIn(cls.category, CATEGORIES)
        self.assertTrue(cls.provides_channels)
        self.assertEqual(TYPES["sma_em"].category, "meter")
        self.assertFalse(TYPES["http_json"].provides_channels)


class ReadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeVue)
        cls.host = f"127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeVue.seen.clear()

    def connector(self, **extra):
        cfg = EmporiaVueConnector.clean({"host": self.host, **extra})
        FakeVue.sensors = all_sensors(cfg)
        return EmporiaVueConnector(cfg)

    def test_reads_all_channels_with_one_value_each(self):
        conn = self.connector()
        FakeVue.sensors["Circuit 3 Power"] = 123.4
        FakeVue.sensors["Phase L2 Power"] = 2500
        values, problems = conn.read()
        self.assertEqual(len(values), 19)
        self.assertAlmostEqual(values["c03"], 123.4)
        self.assertAlmostEqual(values["main_l2"], 2500.0)
        self.assertEqual(problems, {})
        self.assertEqual(FakeVue.seen[0][0], "/sensor/Circuit%201%20Power")

    def test_missing_sensor_is_a_problem_not_an_error(self):
        conn = self.connector()
        del FakeVue.sensors["Circuit 2 Power"]
        FakeVue.sensors["Circuit 4 Power"] = None  # ESPHome meldet "NA" als null
        values, problems = conn.read()
        self.assertIsNone(values["c02"])
        self.assertIn("nicht gefunden", problems["c02"])
        self.assertIsNone(values["c04"])
        self.assertIn("keinen Zahlenwert", problems["c04"])
        self.assertEqual(values["c01"], 10.0)

    def test_wrong_names_raise_with_the_first_problem(self):
        conn = self.connector()
        FakeVue.sensors = {}
        with self.assertRaisesRegex(ConnectorError, "nicht gefunden"):
            conn.read()

    def test_credentials_are_sent_and_rejected_login_is_reported(self):
        self.connector(username="u", password="pw").read()
        self.assertTrue(FakeVue.seen[0][1].startswith("Basic "))
        FakeVue.seen.clear()
        conn = self.connector()
        conn._headers = lambda: {"Authorization": "reject"}
        with self.assertRaisesRegex(ConnectorError, "Anmeldung abgelehnt"):
            conn.read()
        self.assertEqual(len(FakeVue.seen), 1)  # bricht beim ersten Sensor ab

    def test_no_connection(self):
        cfg = EmporiaVueConnector.clean({"host": "127.0.0.1:9"})
        connector = EmporiaVueConnector(cfg)
        with self.assertRaisesRegex(ConnectorError, "Keine Verbindung"):
            connector.read()


class ChannelRoutingTest(unittest.TestCase):
    """Der Collector liest Kreise und Hauptphasen vom gewählten Konnektor."""

    class Reader:
        def read(self, channels, _now):
            return {c["key"]: 1.0 for c in channels}  # HA-Werte, dürfen nicht gewinnen

        def read_entities(self, entities, _now):
            return {e: None for e in entities}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "v.db"), CHANNELS, 0.3)
        self.manager = ConnectorManager(self.store)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.store._db.close)
        saved = self.manager.save(
            {
                "type": "esphome_vue",
                "name": "Vue",
                "enabled": False,
                "config": {"host": "127.0.0.1:9"},
            }
        )
        self.cid = saved["id"]
        spec = self.manager.specs()[0]
        self.runner = Runner(
            spec, EmporiaVueConnector(EmporiaVueConnector.clean(spec["config"]))
        )
        self.manager.runners[self.cid] = self.runner
        self.col = Collector(
            self.store, self.Reader(), CHANNELS, 5, connectors=self.manager
        )
        self.col.configure(empty_sources(), MAINS_SUB)

    def feed(self, values, ts):
        self.runner.values, self.runner.ok_ts, self.runner.tried = values, ts, True

    def test_default_reads_from_the_reader(self):
        self.col.tick(time.time())
        self.assertEqual(self.col.snapshot()[1]["c01"], 1.0)

    def test_channels_come_from_the_connector(self):
        now = time.time()
        self.feed({"c01": 250.0, "c02": 80.0, "main_l1": 900.0}, now)
        self.col.set_channel_connector(self.cid)
        self.col.tick(now)
        self.col.tick(now + 10)
        energy, live = self.col.snapshot()
        self.assertEqual(
            (live["c01"], live["c02"], live["main_l1"]), (250.0, 80.0, 900.0)
        )
        self.assertAlmostEqual(energy["c01"], 250 * 10 / 3600)

    def test_stale_or_missing_connector_gives_no_values(self):
        now = time.time()
        self.feed({"c01": 250.0}, now - 600)  # veraltet
        self.col.set_channel_connector(self.cid)
        self.col.tick(now)
        self.assertNotIn("c01", self.col.snapshot()[1])
        self.col.set_channel_connector("gibtsnicht")
        self.col.tick(now + 10)
        self.assertNotIn("c01", self.col.snapshot()[1])


if __name__ == "__main__":
    unittest.main()
