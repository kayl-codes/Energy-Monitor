import os
import tempfile
import unittest

from energie.analysis import (
    bucket_costs,
    price_at,
    price_changes,
    price_list,
    segmented_cost,
)
from energie.store import Store

SCHEDULE = [(0, 0.30), (1000, 0.40)]


class PriceScheduleTest(unittest.TestCase):
    def test_price_at(self):
        self.assertEqual(price_at(SCHEDULE, 999), 0.30)
        self.assertEqual(price_at(SCHEDULE, 1000), 0.40)
        # vor dem ersten Eintrag gilt der erste Preis
        self.assertEqual(price_at([(500, 0.2), (900, 0.5)], 10), 0.2)

    def test_changes_strictly_inside(self):
        self.assertEqual(price_changes(SCHEDULE, 0, 2000), [1000])
        self.assertEqual(price_changes(SCHEDULE, 1000, 2000), [])
        self.assertEqual(price_changes(SCHEDULE, 0, 1000), [])

    def test_segmented_cost_splits_at_change(self):
        # 2 kWh vor dem Wechsel zu 0,30 und 3 kWh danach zu 0,40
        cost = segmented_cost([0, 1000], [0.0, 2000.0, 5000.0], SCHEDULE)
        self.assertAlmostEqual(cost, 2 * 0.30 + 3 * 0.40)

    def test_bucket_costs_with_change_inside_bucket(self):
        boundaries = [0, 2000, 4000]
        stamps = [0, 1000, 2000, 4000]
        seg_kwh = [1.0, 2.0, None]
        costs = bucket_costs(seg_kwh, stamps, boundaries, SCHEDULE)
        self.assertAlmostEqual(costs[0], 1.0 * 0.30 + 2.0 * 0.40)
        self.assertIsNone(costs[1])

    def test_price_list_from_to(self):
        rows = price_list([(0, 0.3), (86400 * 10, 0.4)], lambda ts: str(ts))
        self.assertIsNone(rows[0]["from"])
        self.assertEqual(rows[0]["to"], str(86400 * 10 - 1))
        self.assertEqual(rows[1]["from"], str(86400 * 10))
        self.assertIsNone(rows[1]["to"])


class PriceStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "p.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_initial_price_and_last_cannot_be_deleted(self):
        store = Store(self.path, [], 0.3)
        self.assertEqual(store.prices(), [(0, 0.3)])
        with self.assertRaises(ValueError):
            store.delete_price(0)
        store.set_price(1000, 0.4)
        store.set_price(1000, 0.45)  # gleiches Datum überschreibt
        self.assertEqual(store.prices(), [(0, 0.3), (1000, 0.45)])
        store.delete_price(0)
        self.assertEqual(store.prices(), [(1000, 0.45)])
        store._db.close()

    def test_migrates_old_default_price(self):
        store = Store(self.path, [], 0.3)
        with store._db:
            store._db.execute("DELETE FROM price")
        store.set_setting("default_price", "0.37")
        store._db.close()
        store = Store(self.path, [], 0.3)
        self.assertEqual(store.prices(), [(0, 0.37)])
        store._db.close()


if __name__ == "__main__":
    unittest.main()
