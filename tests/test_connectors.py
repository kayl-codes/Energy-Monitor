import base64
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

from energie.collector import Collector
from energie.connectors import MASK, ConnectorError, ConnectorManager
from energie.connectors.http_json import HttpJsonConnector, lookup, path_parts
from energie.flows import MAINS_SUB, empty_sources
from energie.store import Store

CHANNELS = [{"key": "c01", "name": "Kreis", "kind": "circuit", "phase": "L1"}]
STATUS = {"apower": 123.4, "meters": [{"power": "55,5"}], "name": "x", "kw": 1.5}


class Device(BaseHTTPRequestHandler):
    """Kleines Test-Gerät: /ok liefert JSON, /bad HTTP 500, /text kein JSON."""

    seen_auth: ClassVar[list] = []

    def do_GET(self):
        Device.seen_auth.append(self.headers.get("Authorization"))
        if self.path == "/ok":
            body, status = json.dumps(STATUS).encode(), 200
        elif self.path == "/text":
            body, status = b"hallo", 200
        else:
            body, status = b"{}", 500
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def signals(*items):
    return [{"name": n, "path": p, "factor": f} for n, p, f in items]


class PathTest(unittest.TestCase):
    def test_path_syntax(self):
        self.assertEqual(path_parts("meters[0].power"), ["meters", "0", "power"])
        self.assertEqual(path_parts("a.b.0.c"), ["a", "b", "0", "c"])

    def test_lookup_follows_lists_and_dicts(self):
        data = {"meters": [{"power": 7}]}
        self.assertEqual(lookup(data, path_parts("meters[0].power")), 7)
        self.assertEqual(lookup(data, path_parts("meters.0.power")), 7)

    def test_lookup_reports_the_missing_part(self):
        with self.assertRaisesRegex(LookupError, "'x'"):
            lookup({"a": 1}, ["a", "x"])
        with self.assertRaises(LookupError):
            lookup({"a": [1]}, ["a", "3"])


class CleanTest(unittest.TestCase):
    def base(self, **extra):
        return {
            "url": "http://192.168.1.5/ok",
            "signals": signals(("p", "apower", 1)),
            **extra,
        }

    def test_valid_config_is_normalized(self):
        cfg = HttpJsonConnector.clean(
            self.base(signals=signals(("P", "apower", "0,001")), token=" abc ")
        )
        self.assertEqual(
            cfg["signals"],
            [{"name": "p", "path": "apower", "factor": 0.001, "unit": ""}],
        )
        self.assertEqual(cfg["token"], "abc")

    def test_unit_is_optional_trimmed_and_limited(self):
        item = {"name": "e", "path": "kwh", "factor": 1, "unit": " kWh "}
        cfg = HttpJsonConnector.clean(self.base(signals=[item]))
        self.assertEqual(cfg["signals"][0]["unit"], "kWh")
        self.assertEqual(HttpJsonConnector(cfg).unit("e"), "kWh")
        self.assertEqual(HttpJsonConnector(cfg).unit("anderer"), "")
        config = self.base(signals=[item | {"unit": "x" * 9}])
        with self.assertRaisesRegex(ValueError, "Einheit"):
            HttpJsonConnector.clean(config)

    def test_invalid_input_is_rejected(self):
        bad = [
            self.base(url="ftp://x/y"),
            self.base(url=""),
            self.base(signals=[]),
            self.base(signals=signals(("a b", "x", 1))),
            self.base(signals=signals(("a", "x", 1), ("a", "y", 1))),
            self.base(signals=signals(("a", "x", 0))),
            self.base(signals=signals(("a", "x", "abc"))),
            self.base(signals=signals(("a", "", 1))),
        ]
        for config in bad:
            with self.assertRaises(ValueError, msg=str(config)):
                HttpJsonConnector.clean(config)
        config = self.base(signals=["x"])
        with self.assertRaises(TypeError):
            HttpJsonConnector.clean(config)


class HttpReadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Device)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def connector(self, path, items, **extra):
        cfg = HttpJsonConnector.clean(
            {"url": self.url + path, "signals": signals(*items), **extra}
        )
        return HttpJsonConnector(cfg)

    def test_values_with_factor_and_problems(self):
        conn = self.connector(
            "/ok",
            [
                ("p", "apower", 1),
                ("q", "meters[0].power", 2),
                ("kw", "kw", 1000),
                ("n", "name", 1),
                ("m", "gibtsnicht", 1),
            ],
        )
        values, problems = conn.read()
        self.assertAlmostEqual(values["p"], 123.4)
        self.assertAlmostEqual(values["q"], 111.0)  # Text mit Komma, Faktor 2
        self.assertAlmostEqual(values["kw"], 1500.0)
        self.assertIsNone(values["n"])
        self.assertIn("keine Zahl", problems["n"])
        self.assertIsNone(values["m"])
        self.assertIn("gibtsnicht", problems["m"])

    def test_device_errors_raise(self):
        for path, text in (("/bad", "HTTP 500"), ("/text", "kein JSON")):
            connector = self.connector(path, [("p", "apower", 1)])
            with self.assertRaisesRegex(ConnectorError, text):
                connector.read()

    def test_no_connection(self):
        cfg = HttpJsonConnector.clean(
            {"url": "http://127.0.0.1:9/x", "signals": signals(("p", "a", 1))}
        )
        connector = HttpJsonConnector(cfg)
        with self.assertRaisesRegex(ConnectorError, "Keine Verbindung"):
            connector.read()

    def test_authentication_headers(self):
        Device.seen_auth.clear()
        self.connector("/ok", [("p", "apower", 1)], token="geheim").read()
        self.connector("/ok", [("p", "apower", 1)], username="u", password="pw").read()
        expected = "Basic " + base64.b64encode(b"u:pw").decode()
        self.assertEqual(Device.seen_auth, ["Bearer geheim", expected])


class ManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "c.db"), CHANNELS, 0.3)
        self.manager = ConnectorManager(self.store)

    def tearDown(self):
        self.manager.stop_all()
        self.store._db.close()
        self.tmp.cleanup()

    def raw(self, **extra):
        config = {
            "url": "http://127.0.0.1:9/x",
            "password": "pw",
            "signals": signals(("p", "apower", 1)),
        }
        return {
            "type": "http_json",
            "name": "Shelly Büro",
            "enabled": False,
            "config": config,
        } | extra

    def test_save_creates_slug_and_hides_secrets(self):
        saved = self.manager.save(self.raw())
        self.assertEqual(saved["id"], "shelly-buero")
        self.assertEqual(saved["config"]["password"], MASK)
        self.assertEqual(
            self.manager.specs()[0]["config"]["password"], "pw"
        )  # gespeichert im Klartext
        second = self.manager.save(self.raw())
        self.assertEqual(second["id"], "shelly-buero-2")

    def test_masked_secret_keeps_the_stored_one(self):
        saved = self.manager.save(self.raw())
        update = self.raw(
            id=saved["id"], config=saved["config"] | {"url": "http://127.0.0.1:9/y"}
        )
        self.manager.save(update)
        spec = self.manager.specs()[0]
        self.assertEqual(spec["config"]["password"], "pw")
        self.assertTrue(spec["config"]["url"].endswith("/y"))

    def test_validation(self):
        for extra in (
            {"name": " "},
            {"interval": 0},
            {"interval": "x"},
            {"type": "nope"},
            {"id": "gibtsnicht"},
        ):
            raw = self.raw(**extra)
            with self.assertRaises(ValueError, msg=str(extra)):
                self.manager.save(raw)
        saved = self.manager.save(self.raw())
        clash = self.raw(id=saved["id"], type="sim")
        with self.assertRaises(ValueError):
            self.manager.save(clash)

    def test_delete(self):
        saved = self.manager.save(self.raw())
        self.manager.delete(saved["id"])
        self.assertEqual(self.manager.specs(), [])
        with self.assertRaises(ValueError):
            self.manager.delete(saved["id"])

    def test_test_reports_values_and_errors(self):
        device = ThreadingHTTPServer(("127.0.0.1", 0), Device)
        threading.Thread(target=device.serve_forever, daemon=True).start()
        self.addCleanup(device.server_close)
        self.addCleanup(device.shutdown)
        url = f"http://127.0.0.1:{device.server_address[1]}/ok"
        good = self.manager.test(
            self.raw(config={"url": url, "signals": signals(("p", "apower", 1))})
        )
        self.assertTrue(good["ok"])
        self.assertAlmostEqual(good["values"][0]["value"], 123.4)
        self.assertEqual(good["values"][0]["entity"], "shelly-buero:p")
        self.assertFalse(
            self.manager.test(self.raw())["ok"]
        )  # Port 9: keine Verbindung

    def test_running_connector_feeds_entities(self):
        saved = self.manager.save(self.raw())
        spec = self.manager.specs()[0]
        runner = self.start_runner(spec)
        runner.values, runner.ok_ts, runner.tried = {"p": 42.0}, 1000.0, True
        entity = f"{saved['id']}:p"
        self.assertTrue(self.manager.owns(entity))
        self.assertFalse(self.manager.owns("sensor.x"))
        self.assertEqual(self.manager.read_entities([entity], 1005.0), {entity: 42.0})
        self.assertEqual(self.manager.available(1005.0), {entity: 42.0})
        stale = self.manager.read_entities([entity, f"{saved['id']}:q"], 1100.0)
        self.assertEqual(stale, {entity: None, f"{saved['id']}:q": None})
        runner.error = "weg"
        self.assertEqual(self.manager.available(1005.0), {})
        self.assertEqual(self.manager.status(1005.0)[0]["status"]["state"], "error")

    def test_entity_info_gives_units_and_marks_circuits(self):
        from energie.connectors.esphome_vue import EmporiaVueConnector
        from energie.connectors.manager import Runner

        raw = self.raw(
            config={
                "url": "http://192.168.1.5/ok",
                "signals": [{"name": "p", "path": "apower", "factor": 1, "unit": "W"}],
            }
        )
        saved = self.manager.save(raw)
        runner = self.start_runner(self.manager.specs()[0])
        runner.values, runner.ok_ts, runner.tried = {"p": 42.0}, 1000.0, True
        vue = Runner(
            {"id": "vue", "type": "esphome_vue", "interval": 5},
            EmporiaVueConnector(EmporiaVueConnector.clean({"host": "vue.local"})),
        )
        vue.values, vue.ok_ts, vue.tried = {"c01": 5.0, "andere": 1.0}, 1000.0, True
        self.manager.runners["vue"] = vue
        info = self.manager.entity_info(1005.0, {"c01"})
        self.assertEqual(info[f"{saved['id']}:p"], {"unit": "W", "channel": False})
        self.assertEqual(info["vue:c01"], {"unit": "W", "channel": True})
        self.assertFalse(info["vue:andere"]["channel"])  # nur Kreis-Schlüssel zählen

    def start_runner(self, spec):
        """Läuft ohne Netz: Instanz ohne Thread-Start registrieren."""
        from energie.connectors.manager import Runner

        runner = Runner(
            spec, HttpJsonConnector(HttpJsonConnector.clean(spec["config"]))
        )
        self.manager.runners[spec["id"]] = runner
        return runner

    def test_disabled_connector_is_not_started(self):
        saved = self.manager.save(self.raw())
        self.assertNotIn(saved["id"], self.manager.runners)
        self.assertEqual(self.manager.status(time.time())[0]["status"]["state"], "off")


class Reader:
    def read(self, channels, _now):
        return {c["key"]: None for c in channels}

    def read_entities(self, entities, _now):
        return {
            e: 9.0 for e in entities
        }  # würde fälschlich antworten, wenn der Reader gefragt wird


class CollectorTest(unittest.TestCase):
    def test_connector_values_win_for_their_entities(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(os.path.join(tmp, "k.db"), CHANNELS, 0.3)
            manager = ConnectorManager(store)
            saved = manager.save(
                {
                    "type": "http_json",
                    "name": "Shelly",
                    "enabled": False,
                    "config": {
                        "url": "http://127.0.0.1:9/x",
                        "signals": signals(("p", "apower", 1)),
                    },
                }
            )
            from energie.connectors.manager import Runner

            spec = manager.specs()[0]
            runner = Runner(
                spec, HttpJsonConnector(HttpJsonConnector.clean(spec["config"]))
            )
            runner.values, runner.ok_ts, runner.tried = {"p": 600.0}, time.time(), True
            manager.runners[saved["id"]] = runner
            col = Collector(store, Reader(), CHANNELS, 5, connectors=manager)
            col.configure(
                empty_sources()
                | {"pv": {"entities": [f"{saved['id']}:p"], "invert": False}},
                MAINS_SUB,
            )
            now = time.time()
            col.tick(now)
            col.tick(now + 10)
            energy, live = col.snapshot()
            self.assertEqual(live["pv"], 600.0)
            self.assertAlmostEqual(energy["pv"], 600 * 10 / 3600)
            store._db.close()


if __name__ == "__main__":
    unittest.main()
