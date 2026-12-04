import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

from energie.connectors import TYPES, ConnectorError
from energie.connectors.sonnen import SonnenConnector

STATUS = {
    "Pac_total_W": -1500,  # Laden
    "USOC": 42,
    "RSOC": 47,
    "GridFeedIn_W": -640.0,  # Bezug
    "Production_W": 2100,
    "Consumption_W": 640,
    "Consumption_Avg": 612,
    "Fac": 50.01,
    "Uac": 233.5,
    "Ubat": 51.2,
    "RemainingCapacity_Wh": 3100,
    "BackupBuffer": "20",  # die Batterie liefert diesen Wert als Text
}


class Battery(BaseHTTPRequestHandler):
    """Antwortet wie die sonnenBatterie: /api/v2/status, optional mit Auth-Token."""

    payload: ClassVar[dict] = STATUS
    token: ClassVar[str] = ""
    seen: ClassVar[list] = []

    def do_GET(self):
        Battery.seen.append(self.headers.get("Auth-Token"))
        if self.path != "/api/v2/status":
            status, body = 404, b"{}"
        elif Battery.token and self.headers.get("Auth-Token") != Battery.token:
            status, body = 401, b'{"error":"Unauthorized"}'
        else:
            status, body = 200, json.dumps(Battery.payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class SonnenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Battery)
        cls.host = f"127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Battery.payload, Battery.token = STATUS, ""
        Battery.seen.clear()

    def connector(self, **extra):
        return SonnenConnector(SonnenConnector.clean({"host": self.host, **extra}))

    def test_registered_as_battery(self):
        self.assertEqual(TYPES["sonnen"].category, "battery")

    def test_clean_rejects_bad_hosts(self):
        for host in ("", "bad host", "a/b"):
            with self.assertRaises(ValueError, msg=host):
                SonnenConnector.clean({"host": host})
        self.assertEqual(
            SonnenConnector.clean({"host": "http://192.168.0.217/"})["host"],
            "192.168.0.217",
        )

    def test_values_follow_the_apps_sign_convention(self):
        values, problems = self.connector().read()
        self.assertEqual(values["battery"], -1500)  # Laden negativ
        self.assertEqual(values["grid"], 640)  # Bezug positiv, API meldet -640
        self.assertEqual(values["soc"], 42)
        self.assertEqual(values["soc_total"], 47)
        self.assertEqual(values["pv"], 2100)
        self.assertEqual(values["consumption"], 640)
        self.assertEqual(problems, {})

    def test_extra_values_and_units(self):
        conn = self.connector()
        values, _problems = conn.read()
        self.assertEqual(values["frequency"], 50.01)
        self.assertEqual(values["ac_voltage"], 233.5)
        self.assertEqual(values["battery_voltage"], 51.2)
        self.assertEqual(values["remaining_wh"], 3100)
        self.assertEqual(values["consumption_avg"], 612)
        self.assertEqual(values["backup_buffer"], 20)  # Text → Zahl
        units = {name: conn.unit(name) for name in values}
        self.assertEqual(units["battery"], "W")
        self.assertEqual(units["soc"], "%")
        self.assertEqual(units["frequency"], "Hz")
        self.assertEqual(units["ac_voltage"], "V")
        self.assertEqual(units["remaining_wh"], "Wh")
        self.assertEqual(conn.unit("unbekannt"), "")

    def test_feed_in_becomes_negative_grid(self):
        Battery.payload = STATUS | {"GridFeedIn_W": 900.0}
        self.assertEqual(self.connector().read()[0]["grid"], -900)

    def test_missing_field_is_a_problem_not_an_error(self):
        Battery.payload = {k: v for k, v in STATUS.items() if k != "USOC"}
        values, problems = self.connector().read()
        self.assertIsNone(values["soc"])
        self.assertIn("USOC", problems["soc"])
        self.assertEqual(values["battery"], -1500)

    def test_foreign_device_raises(self):
        Battery.payload = {"hello": "world"}
        connector = self.connector()
        with self.assertRaisesRegex(ConnectorError, "keine Messwerte"):
            connector.read()

    def test_token_is_sent_and_missing_token_is_explained(self):
        Battery.token = "geheim"
        connector = self.connector()
        with self.assertRaisesRegex(ConnectorError, "Auth-Token"):
            connector.read()
        self.assertEqual(self.connector(token="geheim").read()[0]["soc"], 42)
        self.assertEqual(Battery.seen[-1], "geheim")

    def test_no_connection(self):
        conn = SonnenConnector(SonnenConnector.clean({"host": "127.0.0.1:9"}))
        with self.assertRaisesRegex(ConnectorError, "Keine Verbindung"):
            conn.read()


if __name__ == "__main__":
    unittest.main()
