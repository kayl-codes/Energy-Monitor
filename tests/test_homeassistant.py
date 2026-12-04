import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

from energie.connectors import CATEGORIES, TYPES, ConnectorError
from energie.connectors.homeassistant import HomeAssistantConnector

TOKEN = "abc.def.ghi"
STATES = {
    "sensor.grid": "-640.5",
    "sensor.pv_kw": "1.5",
    "sensor.gone": "unavailable",
    "sensor.text": "standby",
}
UNITS = {"sensor.grid": "W", "sensor.pv_kw": "kW"}


class FakeHa(BaseHTTPRequestHandler):
    """Antwortet wie die HA-REST-API: GET /api/states/<entität> mit Bearer-Token."""

    seen: ClassVar[list] = []

    def do_GET(self):
        FakeHa.seen.append(self.path)
        entity = self.path.removeprefix("/api/states/")
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            status, body = 401, b'{"message":"401: Unauthorized"}'
        elif entity in STATES:
            status = 200
            attributes = (
                {"unit_of_measurement": UNITS[entity]} if entity in UNITS else {}
            )
            body = json.dumps(
                {"entity_id": entity, "state": STATES[entity], "attributes": attributes}
            ).encode()
        else:
            status, body = 404, b'{"message":"Entity not found."}'
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def signals(*items):
    return [{"name": n, "path": p, "factor": f} for n, p, f in items]


class CleanTest(unittest.TestCase):
    def base(self, **extra):
        return {
            "url": "http://homeassistant.local:8123/",
            "token": f" {TOKEN} ",
            "signals": signals(("netz", "Sensor.Grid", 1)),
        } | extra

    def test_valid_config_is_normalized(self):
        cfg = HomeAssistantConnector.clean(self.base())
        self.assertEqual(cfg["url"], "http://homeassistant.local:8123")
        self.assertEqual(cfg["token"], TOKEN)
        self.assertEqual(cfg["signals"][0]["path"], "sensor.grid")

    def test_invalid_input_is_rejected(self):
        for extra in (
            {"token": " "},
            {"url": "ftp://x"},
            {"signals": []},
            {"signals": signals(("a", "kein-entity", 1))},
            {"signals": signals(("a", "sensor.x", 1), ("a", "sensor.y", 1))},
            {"signals": signals(("a", "sensor.x", 0))},
        ):
            config = self.base(**extra)
            with self.assertRaises(ValueError, msg=str(extra)):
                HomeAssistantConnector.clean(config)

    def test_registered_as_hub(self):
        self.assertIn(TYPES["homeassistant"].category, CATEGORIES)
        self.assertEqual(TYPES["homeassistant"].category, "hub")
        self.assertEqual(TYPES["homeassistant"].secret_keys(), ["token"])


class ReadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeHa)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def connector(self, items, token=TOKEN):
        cfg = HomeAssistantConnector.clean(
            {"url": self.url, "token": token, "signals": signals(*items)}
        )
        return HomeAssistantConnector(cfg)

    def test_values_with_factor(self):
        values, problems = self.connector(
            [("netz", "sensor.grid", 1), ("pv", "sensor.pv_kw", 1000)]
        ).read()
        self.assertAlmostEqual(values["netz"], -640.5)  # Vorzeichen bleibt wie in HA
        self.assertAlmostEqual(values["pv"], 1500.0)
        self.assertEqual(problems, {})

    def test_unit_comes_from_home_assistant_unless_overridden_or_scaled(self):
        conn = self.connector(
            [
                ("netz", "sensor.grid", 1),
                (
                    "pv",
                    "sensor.pv_kw",
                    1000,
                ),  # Faktor ≠ 1: die HA-Einheit gilt nicht mehr
                ("text", "sensor.text", 1),
            ]
        )
        self.assertEqual(conn.unit("netz"), "")  # vor dem ersten Abruf unbekannt
        conn.read()
        self.assertEqual(conn.unit("netz"), "W")
        self.assertEqual(conn.unit("pv"), "")
        self.assertEqual(conn.unit("text"), "")
        conn.config["signals"][1]["unit"] = "W"
        self.assertEqual(conn.unit("pv"), "W")  # eingetragene Einheit gewinnt

    def test_unknown_entities_and_states_are_problems(self):
        values, problems = self.connector(
            [
                ("ok", "sensor.grid", 1),
                ("weg", "sensor.gone", 1),
                ("text", "sensor.text", 1),
                ("fehlt", "sensor.gibtsnicht", 1),
            ]
        ).read()
        self.assertIsNotNone(values["ok"])
        self.assertIn("unavailable", problems["weg"])
        self.assertIn("keine Zahl", problems["text"])
        self.assertIn("nicht gefunden", problems["fehlt"])

    def test_only_problems_raise(self):
        connector = self.connector([("x", "sensor.gibtsnicht", 1)])
        with self.assertRaisesRegex(ConnectorError, "nicht gefunden"):
            connector.read()

    def test_wrong_token_is_explained(self):
        connector = self.connector([("x", "sensor.grid", 1)], token="falsch")
        with self.assertRaisesRegex(ConnectorError, "Token"):
            connector.read()

    def test_no_connection(self):
        cfg = HomeAssistantConnector.clean(
            {
                "url": "http://127.0.0.1:9",
                "token": TOKEN,
                "signals": signals(("x", "sensor.grid", 1)),
            }
        )
        connector = HomeAssistantConnector(cfg)
        with self.assertRaisesRegex(ConnectorError, "Keine Verbindung"):
            connector.read()


if __name__ == "__main__":
    unittest.main()
