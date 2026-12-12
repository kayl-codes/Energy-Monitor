import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

from energie.alarms import AlarmMonitor
from energie.notify import (
    PRIORITY_DEFAULT,
    TAG_CLEARED,
    Notifier,
    clean_options,
    duration_text,
    in_quiet,
    sequence_id,
    split_topic_url,
    watts_text,
)
from energie.store import Store

CHANNELS = [{"key": "c01", "name": "Herd", "kind": "circuit", "phase": "L1"}]


class _Capture(BaseHTTPRequestHandler):
    received: ClassVar[list] = []

    def do_POST(self):
        length = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(length))
        type(self).received.append((self.path, self.headers.get("Authorization"), body))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_args):
        pass


class SplitTest(unittest.TestCase):
    def test_split(self):
        self.assertEqual(
            split_topic_url("https://ntfy.sh/energie-x7"),
            ("https://ntfy.sh/", "energie-x7"),
        )
        self.assertEqual(
            split_topic_url("http://nas:8080/ntfy/haus_1/"),
            ("http://nas:8080/ntfy/", "haus_1"),
        )

    def test_invalid(self):
        for url in (
            "ftp://ntfy.sh/a",
            "https://ntfy.sh/",
            "ntfy.sh/a",
            "https://ntfy.sh/a b",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                split_topic_url(url)

    def test_watts_text(self):
        self.assertEqual(watts_text(2500.4), "2.500 W")


class NotifierTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"), CHANNELS, 0.3)
        self.notifier = Notifier(self.store)

    def tearDown(self):
        self.store._db.close()
        self.tmp.cleanup()

    def test_token_kept_unless_given(self):
        self.notifier.save("https://ntfy.sh/a1", "tk_1")
        self.notifier.save("https://ntfy.sh/a1")  # gleiches Ziel: Token bleibt
        cfg = self.notifier.config()
        self.assertEqual((cfg["url"], cfg["token"]), ("https://ntfy.sh/a1", "tk_1"))
        self.notifier.save("https://ntfy.sh/a2")  # neues Ziel: Token fällt weg
        cfg = self.notifier.config()
        self.assertEqual((cfg["url"], cfg["token"]), ("https://ntfy.sh/a2", ""))
        self.notifier.save("https://ntfy.sh/a2", "")
        self.assertEqual(self.notifier.config()["token"], "")
        self.notifier.save("")  # aus: Token fällt mit weg
        cfg = self.notifier.config()
        self.assertEqual((cfg["url"], cfg["token"]), ("", ""))

    def test_token_is_not_sent_to_a_new_target(self):
        self.notifier.save("https://ntfy.sh/a1", "tk_1")
        self.notifier.save("https://evil.example/topic")  # neues Ziel ohne Token
        self.assertEqual(self.notifier.config()["token"], "")

    def test_save_rejects_bad_url(self):
        with self.assertRaises(ValueError):
            self.notifier.save("https://ntfy.sh/")

    def test_send_without_url(self):
        with self.assertRaises(ValueError):
            self.notifier.send("t", "m")

    def test_send_posts_json_with_token(self):
        _Capture.received = []
        server = HTTPServer(("127.0.0.1", 0), _Capture)
        threading.Thread(target=server.handle_request, daemon=True).start()
        try:
            self.notifier.save(
                f"http://127.0.0.1:{server.server_port}/base/thema", "tk_9"
            )
            self.notifier.send("Alarm Herd", "2.500 W, Schwelle 2.000 W")
        finally:
            server.server_close()
        path, auth, body = _Capture.received[0]
        self.assertEqual((path, auth), ("/base/", "Bearer tk_9"))
        self.assertEqual(body["topic"], "thema")
        self.assertEqual(body["title"], "Alarm Herd")
        self.assertEqual(body["message"], "2.500 W, Schwelle 2.000 W")

    def test_alarm_opens_push_once(self):
        calls = []
        self.store.set_json_setting("alarm", {"delay_s": 0})
        monitor = AlarmMonitor(self.store)
        monitor.on_open = lambda *args: calls.append(args[:3])
        self.store.update_channel("c01", "Herd", "L1", None, 1000.0)
        for t, w in ((0, 1200), (5, 1500), (10, 900), (15, 1100)):
            monitor.check({"c01": float(w)}, t)
        self.assertEqual(calls, [("Herd", 1200.0, 1000.0), ("Herd", 1100.0, 1000.0)])

    def test_clear_is_reported_once_with_peak_and_duration(self):
        calls = []
        self.store.set_json_setting("alarm", {"delay_s": 0})
        monitor = AlarmMonitor(self.store)
        monitor.on_close = lambda *args: calls.append(args[:4])
        self.store.update_channel("c01", "Herd", "L1", None, 1000.0)
        for t, w in ((0, 1200), (60, 1800), (150, 900), (160, 800), (170, 1100)):
            monitor.check({"c01": float(w)}, t)
        # nur der erste Alarm ist beendet; der zweite läuft noch
        self.assertEqual(calls, [("Herd", 1000.0, 1800.0, 150)])

    def test_removing_threshold_sends_no_all_clear(self):
        calls = []
        self.store.set_json_setting("alarm", {"delay_s": 0})
        monitor = AlarmMonitor(self.store)
        monitor.on_close = lambda *args: calls.append(args)
        self.store.update_channel("c01", "Herd", "L1", None, 1000.0)
        monitor.check({"c01": 1200.0}, 0)
        self.store.update_channel("c01", "Herd", "L1", None, None)
        monitor.invalidate()
        monitor.check({"c01": 1200.0}, 5)
        self.assertEqual(calls, [])

    def test_cleared_message(self):
        _Capture.received = []
        server = HTTPServer(("127.0.0.1", 0), _Capture)
        threading.Thread(target=server.handle_request, daemon=True).start()
        try:
            self.notifier.save(f"http://127.0.0.1:{server.server_port}/thema")
            self.notifier.send(
                "Entwarnung Herd", "ok", priority=PRIORITY_DEFAULT, tag=TAG_CLEARED
            )
        finally:
            server.server_close()
        body = _Capture.received[0][2]
        self.assertEqual((body["priority"], body["tags"]), (3, ["white_check_mark"]))

    def test_duration_text(self):
        self.assertEqual(duration_text(30), "< 1 min")
        self.assertEqual(duration_text(150), "2 min")
        self.assertEqual(duration_text(3700), "1 h 1 min")

    # ------------------------------------------------------------ Optionen, Ruhezeit

    def stub_sending(self):
        sent = []
        self.notifier.send_later = lambda *args, **kw: sent.append((args, kw))
        return sent

    def configure(self, **options):
        self.notifier.save("https://ntfy.sh/thema", None, options)

    def test_options_default_and_validation(self):
        cfg = self.notifier.config()
        self.assertTrue(cfg["clear"] and cfg["replace"])
        self.assertFalse(cfg["quiet"]["enabled"])
        with self.assertRaises(ValueError):
            clean_options({"quiet": {"start": "25:00"}})
        with self.assertRaises(ValueError):
            clean_options({"reports": {"time": "8:00"}})

    def test_options_survive_saving_only_the_url(self):
        self.configure(clear=False)
        self.notifier.save("https://ntfy.sh/anders")
        self.assertFalse(self.notifier.config()["clear"])

    def test_quiet_hours_across_midnight(self):
        quiet = {"enabled": True, "start": "22:00", "end": "07:00", "resend": True}
        at = lambda h, m: time.mktime((2026, 12, 1, h, m, 0, 0, 0, -1))
        self.assertTrue(in_quiet(quiet, at(23, 30)))
        self.assertTrue(in_quiet(quiet, at(6, 59)))
        self.assertFalse(in_quiet(quiet, at(7, 0)))
        self.assertFalse(in_quiet(quiet, at(12, 0)))
        self.assertFalse(in_quiet(quiet | {"enabled": False}, at(23, 30)))
        self.assertFalse(in_quiet(quiet | {"end": "22:00"}, at(23, 30)))
        same_day = quiet | {"start": "12:00", "end": "13:00"}
        self.assertTrue(in_quiet(same_day, at(12, 30)))
        self.assertFalse(in_quiet(same_day, at(13, 0)))

    def test_quiet_holds_and_flushes_one_digest(self):
        sent = self.stub_sending()
        self.configure(
            quiet={"enabled": True, "start": "22:00", "end": "07:00", "resend": True}
        )
        night = time.mktime((2026, 12, 1, 23, 30, 0, 0, 0, -1))
        self.notifier.notify("Alarm Herd", "2.500 W", now=night)
        self.notifier.notify("Entwarnung Herd", "ok", now=night + 600)
        self.assertEqual(sent, [])
        self.notifier.flush_queue(night + 60)  # noch Ruhezeit
        self.assertEqual(sent, [])
        morning = time.mktime((2026, 12, 2, 7, 0, 0, 0, 0, -1))
        self.notifier.flush_queue(morning)
        ((title, text), _kw) = sent[0]
        self.assertEqual(title, "2 Meldungen aus der Ruhezeit")
        self.assertIn("23:30 Alarm Herd: 2.500 W", text)
        self.assertIn("23:40 Entwarnung Herd: ok", text)
        self.notifier.flush_queue(morning + 60)  # Warteschlange ist leer
        self.assertEqual(len(sent), 1)

    def test_quiet_without_resend_drops_messages(self):
        sent = self.stub_sending()
        self.configure(
            quiet={"enabled": True, "start": "22:00", "end": "07:00", "resend": False}
        )
        night = time.mktime((2026, 12, 1, 23, 30, 0, 0, 0, -1))
        self.notifier.notify("Alarm", "x", now=night)
        self.notifier.flush_queue(night + 8 * 3600)
        self.assertEqual(sent, [])

    def test_outside_quiet_sends_immediately(self):
        sent = self.stub_sending()
        self.configure(
            quiet={"enabled": True, "start": "22:00", "end": "07:00", "resend": True}
        )
        noon = time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))
        self.notifier.notify("Alarm", "x", now=noon, priority=4)
        self.assertEqual(sent, [(("Alarm", "x"), {"priority": 4})])

    def test_clear_replaces_warning_through_sequence_id(self):
        sent = self.stub_sending()
        self.configure()
        self.notifier.alarm("Herd", 2500.0, 2000.0, ("channel", "c01", 7))
        self.notifier.cleared("Herd", 2000.0, 2600.0, 120, ("channel", "c01", 7))
        warning, clear = (kw for _args, kw in sent)
        self.assertEqual(warning["sequence"], clear["sequence"])
        self.assertEqual(clear["sequence"], "alarm-channel-c01-7")

    def test_next_alarm_of_same_source_gets_its_own_sequence(self):
        sent = self.stub_sending()
        self.configure()
        self.notifier.alarm("Herd", 2500.0, 2000.0, ("channel", "c01", 7))
        self.notifier.alarm("Herd", 2500.0, 2000.0, ("channel", "c01", 8))
        self.assertNotEqual(sent[0][1]["sequence"], sent[1][1]["sequence"])

    def test_sequence_id_only_has_characters_ntfy_accepts(self):
        seq = sequence_id(("channel", "Küche 1.2", 3))
        self.assertRegex(seq, r"^[A-Za-z0-9_-]{1,64}$")
        self.assertLessEqual(len(sequence_id(("x" * 200, 1))), 64)
        self.assertIsNone(sequence_id(()))

    # ------------------------------------------------------------ Push-Status je Alarm

    def open_alarm(self):
        return self.store.open_alarm("channel", "c01", "Herd", 1000.0, 0, 1200.0)

    def push_state(self, alarm_id):
        alarm = next(a for a in self.store.alarms() if a["id"] == alarm_id)
        return alarm["push_start"], alarm["push_end"]

    def test_push_result_is_stored_per_alarm_and_phase(self):
        alarm_id = self.open_alarm()
        self.assertEqual(self.push_state(alarm_id), (None, None))
        self.configure()
        self.notifier.send = lambda *_a, **_kw: None  # Versand gelingt
        self.notifier.send_later("x", "y", marks=((alarm_id, "start"),)).join()
        self.assertEqual(self.push_state(alarm_id), (1, None))

        def fail(*_a, **_kw):
            raise OSError("kein Netz")

        self.notifier.send = fail
        self.notifier.send_later("x", "y", marks=((alarm_id, "end"),)).join()
        self.assertEqual(self.push_state(alarm_id), (1, 0))

    def test_alarm_passes_its_id_to_the_status_tracking(self):
        sent = self.stub_sending()
        self.configure()
        self.notifier.alarm("Herd", 2500.0, 2000.0, ("channel", "c01", 7))
        self.notifier.cleared("Herd", 2000.0, 2600.0, 120, ("channel", "c01", 7))
        self.assertEqual(
            [kw["marks"] for _a, kw in sent], [((7, "start"),), ((7, "end"),)]
        )

    def test_held_alarm_is_marked_when_the_digest_is_sent(self):
        alarm_id = self.open_alarm()
        self.configure(
            quiet={"enabled": True, "start": "22:00", "end": "07:00", "resend": True}
        )
        night = time.mktime((2026, 12, 1, 23, 30, 0, 0, 0, -1))
        self.notifier.notify("Alarm", "x", now=night, marks=((alarm_id, "start"),))
        self.notifier.send_later = self.run_now
        self.assertEqual(self.push_state(alarm_id), (None, None))  # zurückgehalten
        self.notifier.flush_queue(time.mktime((2026, 12, 2, 7, 0, 0, 0, 0, -1)))
        self.assertEqual(self.push_state(alarm_id), (1, None))

    def run_now(self, title, message, marks=(), **_options):
        self.notifier._mark(marks, True)

    def test_clear_can_be_separate_or_off(self):
        sent = self.stub_sending()
        self.configure(replace=False)
        self.notifier.cleared("Herd", 2000.0, 2600.0, 120, ("channel", "c01"))
        self.assertIsNone(sent[0][1]["sequence"])
        self.configure(clear=False)
        self.notifier.cleared("Herd", 2000.0, 2600.0, 120, ("channel", "c01"))
        self.assertEqual(len(sent), 1)

    def test_sequence_id_is_sent_to_ntfy(self):
        _Capture.received = []
        server = HTTPServer(("127.0.0.1", 0), _Capture)
        threading.Thread(target=server.handle_request, daemon=True).start()
        try:
            self.notifier.save(f"http://127.0.0.1:{server.server_port}/thema")
            self.notifier.send("Alarm", "x", sequence="alarm-channel-c01")
        finally:
            server.server_close()
        self.assertEqual(_Capture.received[0][2]["sequence_id"], "alarm-channel-c01")


if __name__ == "__main__":
    unittest.main()
