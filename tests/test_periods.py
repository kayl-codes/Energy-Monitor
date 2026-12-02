import datetime as dt
import unittest

from energie import periods


class ShiftTest(unittest.TestCase):
    def test_day_over_month_end(self):
        self.assertEqual(
            periods.shift("day", dt.date(2026, 2, 28), 1), dt.date(2026, 3, 1)
        )

    def test_month_over_year_end(self):
        self.assertEqual(
            periods.shift("month", dt.date(2026, 12, 15), 1), dt.date(2027, 1, 1)
        )
        self.assertEqual(
            periods.shift("month", dt.date(2026, 1, 31), -1), dt.date(2025, 12, 1)
        )

    def test_year(self):
        self.assertEqual(
            periods.shift("year", dt.date(2026, 7, 4), -1), dt.date(2025, 1, 1)
        )

    def test_invalid_period(self):
        with self.assertRaises(ValueError):
            periods.shift("week", dt.date(2026, 1, 1), 1)


class BucketTest(unittest.TestCase):
    def test_day_has_96_quarter_hours(self):
        b = periods.buckets("day", dt.date(2026, 6, 10))
        self.assertEqual(len(b) - 1, 96)
        self.assertEqual(b[-1] - b[0], 86400)

    def test_day_in_hour_buckets_when_only_hourly_data(self):
        b = periods.buckets(
            "day", dt.date(2026, 6, 10), quarter_s=periods.HOUR_BUCKET_S
        )
        self.assertEqual(len(b) - 1, 24)
        self.assertEqual(b[-1] - b[0], 86400)

    def test_dst_days_follow_real_time(self):
        spring = periods.buckets("day", dt.date(2026, 3, 29))
        autumn = periods.buckets("day", dt.date(2026, 10, 25))
        # Bei Mitteleuropäischer Zeit: 23 bzw. 25 Stunden. Andere Zonen: 24 Stunden.
        self.assertIn(len(spring) - 1, (92, 96))
        self.assertIn(len(autumn) - 1, (96, 100))

    def test_month_and_year(self):
        self.assertEqual(len(periods.buckets("month", dt.date(2026, 2, 10))) - 1, 28)
        self.assertEqual(len(periods.buckets("year", dt.date(2026, 2, 10))) - 1, 12)

    def test_bounds_match_buckets(self):
        start, end = periods.bounds("month", dt.date(2026, 11, 29))
        b = periods.buckets("month", dt.date(2026, 11, 29))
        self.assertEqual((start, end), (b[0], b[-1]))


class RangeTest(unittest.TestCase):
    START, END = dt.date(2026, 11, 1), dt.date(2026, 11, 10)

    def test_shift_jumps_by_own_length(self):
        self.assertEqual(
            periods.shift("range", self.START, -1, self.END), dt.date(2026, 10, 22)
        )
        self.assertEqual(
            periods.shift("range", self.START, 1, self.END), dt.date(2026, 11, 11)
        )

    def test_end_must_not_precede_start(self):
        with self.assertRaises(ValueError):
            periods.bounds("range", self.START, dt.date(2026, 10, 31))
        with self.assertRaises(ValueError):
            periods.bounds("range", self.START, None)

    def test_too_long_is_rejected(self):
        with self.assertRaises(ValueError):
            periods.bounds("range", self.START, dt.date(2037, 1, 1))

    def test_resolution_follows_length(self):
        def kind(days):
            end = self.START + dt.timedelta(days=days - 1)
            return periods.resolution("range", self.START, end)

        self.assertEqual(kind(1), periods.QUARTER)
        self.assertEqual(kind(2), periods.QUARTER)
        self.assertEqual(kind(3), periods.DAY)
        self.assertEqual(kind(62), periods.DAY)
        self.assertEqual(kind(63), periods.MONTH)

    def test_bounds_include_end_day(self):
        start, stop = periods.bounds("range", self.START, self.END)
        self.assertEqual(stop - start, 10 * 86400)

    def test_day_buckets(self):
        b = periods.buckets("range", self.START, self.END)
        self.assertEqual(len(b) - 1, 10)
        self.assertEqual((b[0], b[-1]), periods.bounds("range", self.START, self.END))

    def test_quarter_buckets_for_two_days(self):
        b = periods.buckets("range", self.START, dt.date(2026, 11, 2))
        self.assertEqual(len(b) - 1, 192)

    def test_month_buckets_split_at_month_starts(self):
        # 15.01. bis 20.05.: 15.01.–01.02., Februar, März, April, 01.05.–21.05.
        start, end = dt.date(2026, 1, 15), dt.date(2026, 5, 20)
        b = periods.buckets("range", start, end)
        self.assertEqual(len(b) - 1, 5)
        self.assertEqual((b[0], b[-1]), periods.bounds("range", start, end))
        self.assertEqual(periods.iso_day(b[1]), "2026-02-01")

    def test_describe_names_neighbours(self):
        info = periods.describe(
            "range", self.START, today=dt.date(2026, 11, 29), end=self.END
        )
        self.assertEqual(info["days"], 10)
        self.assertEqual(info["last_day"], "2026-11-10")
        self.assertEqual((info["prev"], info["prev_end"]), ("2026-10-22", "2026-10-31"))
        self.assertEqual((info["next"], info["next_end"]), ("2026-11-11", "2026-11-20"))
        self.assertTrue(info["has_next"])
        self.assertEqual((info["resolution"], info["unit"]), ("day", "kWh"))

    def test_plain_periods_report_resolution(self):
        today = dt.date(2026, 11, 29)
        for name, kind in (("day", "quarter"), ("month", "day"), ("year", "month")):
            self.assertEqual(
                periods.describe(name, today, today=today)["resolution"], kind
            )


class DescribeTest(unittest.TestCase):
    def test_no_next_for_current_period(self):
        info = periods.describe(
            "month", dt.date(2026, 11, 5), today=dt.date(2026, 11, 29)
        )
        self.assertEqual(info["anchor"], "2026-11-01")
        self.assertEqual(info["prev"], "2026-10-01")
        self.assertFalse(info["has_next"])

    def test_next_for_past_period(self):
        info = periods.describe(
            "day", dt.date(2026, 11, 27), today=dt.date(2026, 11, 29)
        )
        self.assertTrue(info["has_next"])
        self.assertEqual(info["unit"], "W")

    def test_parse_anchor(self):
        self.assertEqual(
            periods.parse_anchor("", today=dt.date(2026, 1, 2)), dt.date(2026, 1, 2)
        )
        with self.assertRaises(ValueError):
            periods.parse_anchor("29.11.2026")


if __name__ == "__main__":
    unittest.main()
