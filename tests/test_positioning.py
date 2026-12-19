import io
import json
import unittest
from datetime import date, timedelta
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import fetch
from build_html import positioning_payload, render_positioning_stats


def day(offset):
    return (date(2026, 1, 1) + timedelta(days=offset)).isoformat()


class CftcFetchTest(unittest.TestCase):
    def test_contract_codes_span_renames_and_keep_report_dates(self):
        reply = [
            {
                "market_and_exchange_names": name,
                "report_date_as_yyyy_mm_dd": d + "T00:00:00.000",
                "open_interest_all": "1000",
                "asset_mgr_positions_long": "555", "asset_mgr_positions_short": "221",
                "lev_money_positions_long": "112", "lev_money_positions_short": "389",
            }
            for d, name in [
                ("2022-02-01", "E-MINI S&P 500 STOCK INDEX - CHICAGO MERCANTILE EXCHANGE"),
                ("2026-12-14", "E-MINI S&P 500 - CHICAGO MERCANTILE EXCHANGE"),
                ("2026-12-16", "E-MINI S&P 500 - CHICAGO MERCANTILE EXCHANGE"),
            ]
        ]
        for series, code in (("cftc_es", "13874A"), ("cftc_nq", "209742")):
            response = io.BytesIO(json.dumps(reply).encode())
            with mock.patch("urllib.request.urlopen", return_value=response) as get:
                rows = fetch.SOURCES["cftc"][series]()
            url = urlsplit(get.call_args.args[0].full_url)
            self.assertEqual(url.path, "/resource/gpe5-46if.json")
            query = parse_qs(url.query)
            self.assertEqual(query["$where"], [f"cftc_contract_market_code='{code}'"])
            self.assertEqual(query["$order"], ["report_date_as_yyyy_mm_dd"])
            self.assertEqual(query["$limit"], ["5000"])
            self.assertEqual(rows, [[d, 1000, 555, 221, 112, 389]
                                    for d in ("2022-02-01", "2026-12-14", "2026-12-16")])


class PositioningTest(unittest.TestCase):
    def test_net_percent_and_calendar_changes_on_irregular_dates(self):
        # Day 77 looks back to day 6, since day 8 is too recent.
        # Three eligible changes are -5, +5 and +5, with one strictly lower.
        es = [[day(i), 200, 2 * value + 10, 10, 50, 101]
              for i, value in [(0, 10), (6, 20), (8, 30), (70, 5), (76, 25), (77, 25)]]
        nq = [[day(0), "300", "10", "60", "90", "40"], [day(1), "0", "0", "0", "0", "0"]]
        data = positioning_payload(es, nq, [], [])["cftc"]
        self.assertEqual(data["es"]["points"][-1], [day(77), 25, -25.5])
        self.assertEqual(data["es"]["latest"], {"date": day(77), "value": 25, "percentile": 50})
        self.assertEqual(data["es"]["median"], 22.5)
        self.assertEqual(data["es"]["change_10w"]["value"], 5)
        self.assertAlmostEqual(data["es"]["change_10w"]["percentile"], 100 / 3)
        self.assertEqual(data["nq"]["points"], [[day(0), -16.7, 16.7]])
        self.assertIsNone(data["nq"]["change_10w"])

    def test_survey_levels_and_average_rank_only_complete_windows(self):
        alloc = [[day(0), "60", "20", "20"], [day(31), "65", "", "15"]]
        sent = [[day(i * 7), 30 + spread, 40 - spread, 30]
                for i, spread in enumerate([-4, 2, 4, 6, 8, 2])]
        sent.append([day(42), "", 40, 30])
        data = positioning_payload([], [], alloc, sent)
        self.assertEqual(data["aaii_alloc"]["points"][-1], [day(31), 65, None, 15])
        self.assertEqual(data["aaii_alloc"]["latest"], {"date": day(31), "value": 65, "percentile": 50})
        survey = data["aaii_sent"]
        self.assertEqual([p[2] for p in survey["points"]], [None, None, None, 2, 5, 5])
        self.assertEqual(survey["latest"]["date"], day(35))
        self.assertEqual(survey["latest"]["value"], 2)
        self.assertAlmostEqual(survey["latest"]["percentile"], 100 / 6)
        self.assertEqual(survey["latest"]["avg4"], 5)
        self.assertAlmostEqual(survey["latest"]["avg4_percentile"], 100 / 3)
        self.assertIn("+5.0 pp", render_positioning_stats(data))

    def test_missing_parts_and_short_history(self):
        self.assertIsNone(positioning_payload(None, [], None, []))
        self.assertIn("unavailable", render_positioning_stats(None))
        data = positioning_payload(None, [], None, [[day(0), 40, 30, 30]])
        self.assertEqual(data["cftc"], {"es": None, "nq": None})
        self.assertIsNone(data["aaii_alloc"])
        self.assertIsNone(data["aaii_sent"]["latest"]["avg4"])
        self.assertIn("Need 4 weeks", render_positioning_stats(data))
        es = positioning_payload([[day(0), 100, 45, 10, 20, 40]], [], [], [])
        self.assertIsNone(es["aaii_sent"])
        self.assertIn("35.0%", render_positioning_stats(es))

    def test_highlight_includes_fifth_percentile(self):
        rows = [[day(i * 7), 100, 50, 0, 0, 0] for i in range(30)]
        rows[-2][2], rows[-1][2] = 30, 40
        data = positioning_payload(rows, [], [], [])
        self.assertIn('class="sig-med neg">-10.0 pp', render_positioning_stats(data))
        rows[-3][2] = 31
        self.assertNotIn("sig-med neg", render_positioning_stats(positioning_payload(rows, [], [], [])))


if __name__ == "__main__":
    unittest.main()
