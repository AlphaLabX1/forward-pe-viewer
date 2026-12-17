import unittest
from datetime import date, timedelta

from build_html import breadth_quintile_payload


def day(i):
    return (date(2020, 1, 1) + timedelta(days=i)).isoformat()


class BreadthQuintileTest(unittest.TestCase):
    def test_cuts_include_incomplete_days_and_ties_go_higher(self):
        readings = [(day(i), v) for i, v in enumerate([10, 20, 20, 30, 40, 50, 60, 70, 90, 80])]
        stats = breadth_quintile_payload(readings, [(d, 100) for d, _ in readings])
        self.assertEqual((stats["start"], stats["end"]), (day(0), day(9)))
        self.assertEqual(stats["cuts"], [20, 40, 60, 80])
        self.assertEqual(stats["today"], {"date": day(9), "value": 80, "q": 1})
        self.assertEqual(
            [(b["key"], b["lo"], b["hi"], b["days"]) for b in stats["buckets"]],
            [(1, 80, 100, 2), (2, 60, 80, 2), (3, 40, 60, 2),
             (4, 20, 40, 3), (5, 0, 20, 1), ("all", 0, 100, 10)],
        )

    def test_offsets_use_price_sessions_and_only_complete_windows(self):
        prices = [(day(2 * i), 100 + i) for i in range(253)]
        readings = [(day(1), 80), (day(465), 70), (day(467), 50), (day(469), 30), (day(471), 10)]
        stats = breadth_quintile_payload(readings, prices)
        self.assertEqual(stats["today"]["q"], 5)
        top, *_, bottom, overall = stats["buckets"]
        self.assertEqual([(c["h"], c["mean"]) for c in top["cells"]],
                         [("1M", 21), ("3M", 63), ("6M", 126), ("12M", 252)])
        self.assertEqual(bottom["cells"][0],
                         {"h": "1M", "n": 0, "mean": None, "median": None, "win": None})
        self.assertEqual(overall["days"], 5)
        self.assertEqual([c["n"] for c in overall["cells"]], [1, 1, 1, 1])

    def test_skip_missing_and_stale_prices_but_allow_seven_days(self):
        prices = [(day(1), 100)] + [(day(i), 110) for i in range(10, 31)]
        readings = [(day(0), 10), (day(8), 20), (day(9), 30)]
        stats = breadth_quintile_payload(readings, prices)
        self.assertEqual(stats["cuts"], [10, 20, 20, 30])
        overall = stats["buckets"][-1]
        self.assertEqual(overall["days"], 1)
        self.assertEqual(overall["cells"][0]["mean"], 10)
        self.assertEqual(overall["cells"][0]["n"], 1)

    def test_all_pools_returns_and_flat_days_are_not_wins(self):
        readings = [(day(i), v) for i, v in enumerate([90, 70, 50, 30, 10])]
        closes = [100] * 21 + [120, 110, 100, 95, 90]
        prices = [(day(i), p) for i, p in enumerate(closes)]
        stats = breadth_quintile_payload(readings, prices)
        cells = [b["cells"][0] for b in stats["buckets"]]
        self.assertEqual([c["mean"] for c in cells[:-1]], [20, 10, 0, -5, -10])
        self.assertEqual(cells[-1], {"h": "1M", "n": 5, "mean": 3, "median": 0, "win": 40})

    def test_empty_inputs(self):
        points = [(day(0), 50)]
        self.assertIsNone(breadth_quintile_payload([], points))
        self.assertIsNone(breadth_quintile_payload(points, []))


if __name__ == "__main__":
    unittest.main()
