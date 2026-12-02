import datetime as dt
import os
import tempfile
import time
import unittest

from energie import export
from energie.analysis import forecast
from energie.reports import ReportScheduler, build, de, due_period, lines, query
from energie.store import Store

CHANNELS = [{"key": "c01", "name": "Kreis", "kind": "circuit", "phase": "L1"}]
DAY = 86400


def local_ts(year, month, day, hour=0, minute=0):
    return time.mktime((year, month, day, hour, minute, 0, 0, 0, -1))


def grid_summary():
    return {
        "energy": {
            "roles": ["grid", "pv"],
            "kwh": {
                "house": 14.25,
                "pv": 18.0,
                "grid_import": 6.1,
                "grid_export": 9.8,
                "bat_charge": None,
            },
            "net_cost": 3.1,
            "import_cost": 3.9,
            "export_revenue": 0.8,
            "autarky": 0.62,
        },
        "totals": {"mains_kwh": 7.0, "mains_cost": 2.0},
        "groups": [
            {"key": "g1", "name": "Küche", "kwh": 4.5, "cost": 1.0},
            {"key": "g2", "name": "Büro", "kwh": 0.0, "cost": 0.0},
        ],
        "channels": [
            {"key": "c01", "name": "Herd", "kind": "circuit", "kwh": 2.0, "cost": 0.5},
            {"key": "main_l1", "name": "L1", "kind": "main", "kwh": 7.0, "cost": 2.0},
        ],
    }


class DuePeriodTest(unittest.TestCase):
    def test_day_is_yesterday(self):
        key, start, end = due_period("day", dt.date(2026, 3, 1))
        self.assertEqual(
            (key, start, end), ("2026-02-28",) + (dt.date(2026, 2, 28),) * 2
        )

    def test_week_is_previous_monday_to_sunday(self):
        key, start, end = due_period("week", dt.date(2026, 12, 2))  # Mittwoch
        self.assertEqual((start, end), (dt.date(2026, 11, 23), dt.date(2026, 11, 29)))
        self.assertEqual(key, "2026-11-23")

    def test_month_is_previous_month(self):
        key, start, end = due_period("month", dt.date(2027, 1, 5))
        self.assertEqual(
            (key, start, end), ("2026-12", dt.date(2026, 12, 1), dt.date(2026, 12, 31))
        )

    def test_now_is_today(self):
        key, start, end = due_period("now", dt.date(2026, 12, 2))
        self.assertEqual(
            (key, start, end), ("2026-12-02",) + (dt.date(2026, 12, 2),) * 2
        )
        self.assertEqual(query("now", start, end)["period"], "day")

    def test_queries(self):
        week = query("week", dt.date(2026, 11, 23), dt.date(2026, 11, 29))
        self.assertEqual(
            week, {"period": "range", "anchor": "2026-11-23", "end": "2026-11-29"}
        )
        self.assertEqual(query("day", dt.date(2026, 11, 30), None)["period"], "day")


class TextTest(unittest.TestCase):
    def test_german_numbers(self):
        self.assertEqual(de(1234.56, 1), "1.234,6")
        self.assertEqual(de(0.5, 2), "0,50")

    def test_every_line_is_labelled(self):
        text = lines(grid_summary())
        self.assertIn("Hausverbrauch: 14,2 kWh", text[0])
        self.assertTrue(
            text[1].startswith(
                "Kosten: 3,10 € (Netzbezug 3,90 € minus Einspeisung 0,80 €)"
            )
        )
        self.assertIn("PV-Ertrag: 18,0 kWh", text)
        self.assertIn("Autarkie: 62 %", text)
        self.assertEqual(
            text[-1], "Größte Verbraucher: Küche 4,5 kWh"
        )  # 0 kWh bleibt weg

    def test_without_grid_role_uses_mains(self):
        summary = grid_summary() | {"energy": None, "groups": []}
        text = lines(summary)
        self.assertEqual(text[0], "Verbrauch (Summe der Hauptphasen): 7,0 kWh")
        self.assertEqual(text[1], "Kosten: 2,00 €")
        self.assertEqual(text[-1], "Größte Verbraucher: Herd 2,0 kWh")

    def test_titles(self):
        title, _ = build(
            "day", grid_summary(), dt.date(2026, 11, 30), dt.date(2026, 11, 30)
        )
        self.assertEqual(title, "Tagesbericht Mo 30.11.2026")
        title, _ = build(
            "week", grid_summary(), dt.date(2026, 11, 23), dt.date(2026, 11, 29)
        )
        self.assertEqual(title, "Wochenbericht 23.11.–29.11.2026")
        title, _ = build(
            "month", grid_summary(), dt.date(2026, 11, 1), dt.date(2026, 11, 30)
        )
        self.assertEqual(title, "Monatsbericht November 2026")
        title, _ = build(
            "now", grid_summary(), dt.date(2026, 12, 2), dt.date(2026, 12, 2), "12:00"
        )
        self.assertEqual(title, "Aktueller Stand Mi 02.12.2026 12:00 Uhr")


class FakeNotifier:
    def __init__(self, reports):
        self.cfg = {"url": "https://ntfy.sh/x", "reports": reports}
        self.sent = []
        self.flushed = 0

    def config(self):
        return self.cfg

    def flush_queue(self, _now):
        self.flushed += 1

    def notify(self, title, message, **_options):
        self.sent.append((title, message))


class FakeApp:
    def summary(self, _qs):
        return grid_summary()


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"), CHANNELS, 0.3)
        self.notifier = FakeNotifier(
            {"day": True, "week": False, "month": False, "now": False, "time": "08:00"}
        )
        self.scheduler = ReportScheduler(FakeApp(), self.notifier, self.store)

    def tearDown(self):
        self.store._db.close()
        self.tmp.cleanup()

    def test_first_report_comes_with_the_next_period(self):
        self.scheduler.tick(local_ts(2026, 12, 2, 9))  # eingeschaltet: nur merken
        self.assertEqual(self.notifier.sent, [])
        self.scheduler.tick(local_ts(2026, 12, 3, 7, 59))  # neuer Tag, aber vor 08:00
        self.assertEqual(self.notifier.sent, [])
        self.scheduler.tick(local_ts(2026, 12, 3, 8, 0))
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertIn("Tagesbericht Mi 02.12.2026", self.notifier.sent[0][0])

    def test_sent_once_per_period(self):
        self.scheduler.tick(local_ts(2026, 12, 2, 9))
        for hour in (9, 12, 20):
            self.scheduler.tick(local_ts(2026, 12, 3, hour))
        self.assertEqual(len(self.notifier.sent), 1)

    def test_late_start_still_sends(self):
        self.scheduler.tick(local_ts(2026, 12, 2, 9))
        self.scheduler.tick(local_ts(2026, 12, 3, 22))  # Server war tagsüber aus
        self.assertEqual(len(self.notifier.sent), 1)

    def test_disabled_kind_sends_nothing_and_does_not_catch_up_later(self):
        self.notifier.cfg["reports"]["day"] = False
        self.scheduler.tick(local_ts(2026, 12, 2, 9))
        self.scheduler.tick(local_ts(2026, 12, 3, 9))
        self.notifier.cfg["reports"]["day"] = True
        self.scheduler.tick(local_ts(2026, 12, 3, 10))  # gestern wurde nicht mitgezählt
        self.assertEqual(self.notifier.sent, [])

    def test_current_state_is_sent_every_day_at_the_set_time(self):
        self.notifier.cfg["reports"] = {
            "day": False,
            "week": False,
            "month": False,
            "now": True,
            "time": "12:00",
        }
        self.scheduler.tick(local_ts(2026, 12, 2, 9))  # eingeschaltet, noch vor 12:00
        self.assertEqual(self.notifier.sent, [])
        self.scheduler.tick(local_ts(2026, 12, 2, 12, 0))
        self.scheduler.tick(local_ts(2026, 12, 2, 18))  # nicht noch einmal
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertIn(
            "Aktueller Stand Mi 02.12.2026 12:00 Uhr", self.notifier.sent[0][0]
        )
        self.scheduler.tick(local_ts(2026, 12, 3, 12, 1))
        self.assertEqual(len(self.notifier.sent), 2)

    def test_queue_flush_runs_every_tick(self):
        self.scheduler.tick(local_ts(2026, 12, 2, 9))
        self.assertEqual(self.notifier.flushed, 1)


class ForecastTest(unittest.TestCase):
    def test_month_projects_with_average_so_far(self):
        start, end = 0, 30 * DAY
        result = forecast("month", start, end, 10 * DAY, 100.0, 30.0)
        self.assertAlmostEqual(result["kwh"], 300.0)
        self.assertAlmostEqual(result["cost"], 90.0)
        self.assertEqual(result["until"], "Monatsende")

    def test_none_for_day_range_and_too_early(self):
        self.assertIsNone(forecast("day", 0, DAY, DAY // 2, 1.0, 1.0))
        self.assertIsNone(forecast("range", 0, 7 * DAY, 3 * DAY, 1.0, 1.0))
        self.assertIsNone(forecast("month", 0, 30 * DAY, DAY, 1.0, 1.0))
        self.assertIsNone(forecast("year", 0, 365 * DAY, 10 * DAY, 1.0, 1.0))

    def test_none_when_period_is_over(self):
        self.assertIsNone(forecast("month", 0, 30 * DAY, 31 * DAY, 1.0, 1.0))


class ExportTest(unittest.TestCase):
    def options(self, **kw):
        base = {
            "parts": list(export.PARTS),
            "mode": "summary",
            "costs": True,
            "price": True,
        }
        return base | kw

    def test_summary_rows_with_price(self):
        rows = export.summary_rows(
            grid_summary(), self.options(parts=["groups", "energy"])
        )
        self.assertEqual(
            rows[0], ["Bereich", "Name", "kWh", "Kosten (€)", "Preis (€/kWh)"]
        )
        self.assertEqual(rows[1], ["Gruppe", "Küche", "4,500", "1,0000", "0,2222"])
        self.assertEqual(rows[2][4], "")  # 0 kWh: kein Preis
        names = [r[1] for r in rows if r[0] == "Energie"]
        self.assertEqual(
            names, ["Hausverbrauch", "Netzbezug", "Einspeisung", "PV-Ertrag"]
        )

    def test_summary_without_costs_and_price(self):
        rows = export.summary_rows(
            grid_summary(), self.options(parts=["circuits"], costs=False, price=False)
        )
        self.assertEqual(rows, [["Bereich", "Name", "kWh"], ["Kreis", "Herd", "2,000"]])

    def test_series_rows(self):
        series = {
            "buckets": [0, 3600, 7200],
            "series": {"c01": {"kwh": [1.0, None], "cost": [0.3, None]}},
        }
        rows = export.series_rows(
            grid_summary(), series, self.options(parts=["circuits"], mode="series")
        )
        self.assertEqual(
            rows[0], ["Von", "Kreis Herd kWh", "Kreis Herd €", "Kreis Herd €/kWh"]
        )
        self.assertEqual(rows[1][1:], ["1,000", "0,3000", "0,3000"])
        self.assertEqual(rows[2][1:], ["", "", ""])

    def test_csv_has_bom_semicolon_and_crlf(self):
        data = export.to_csv([["a", "b"], ["ä", "1,5"]])
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(data[3:], "a;b\r\nä;1,5\r\n".encode())

    def test_options_validation(self):
        self.assertEqual(export.parse_options({})["parts"], list(export.PARTS))
        self.assertFalse(export.parse_options({"costs": "0"})["costs"])
        for bad in ({"parts": "nix"}, {"parts": ""}, {"mode": "x"}):
            with self.assertRaises(ValueError):
                export.parse_options(bad)

    def test_filename(self):
        self.assertEqual(
            export.filename(
                {"period": "range", "anchor": "2026-11-01", "end": "2026-11-07"}
            ),
            "energie-range-2026-11-01_bis_2026-11-07.csv",
        )


if __name__ == "__main__":
    unittest.main()
