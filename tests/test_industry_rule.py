"""hero/research_industry_rule.py on made-up data: no network, no cache folder, a few seconds."""

import math
import random
import unittest

from hero import backtest
from hero import research_industry_rule as M

SPANS = (("一", "19280101", "19281231"), ("二", "19290101", "20991231"))


class IndustryRuleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = M.synth(700, 9, seed=3, vol=0.004, winner=0.003)
        cls.W = M.walk(cls.data, M.GEN5, M.MKT)

    def test_newey_west_by_hand(self):
        # x = 1, 3, 2, 6: mean 3, e = -2, 0, -1, 3, sum e^2 = 14, lag-1 products -3, lag-2 products 2
        one, two = M.nw_mean([1.0, 3.0, 2.0, 6.0], 1), M.nw_mean([1.0, 3.0, 2.0, 6.0], 2)
        self.assertAlmostEqual(one["se"], math.sqrt(14 + 2 * 0.5 * -3) / 4, places=12)
        self.assertAlmostEqual(two["se"], math.sqrt(14 + 2 * (2 / 3) * -3 + 2 * (1 / 3) * 2) / 4, places=12)
        self.assertAlmostEqual(one["t"], 3 / (math.sqrt(11) / 4), places=12)

    def test_regression_recovers_planted_numbers_and_matches_the_mean(self):
        rng = random.Random(5)
        a, b = [rng.gauss(0, 1) for _ in range(300)], [rng.gauss(0, 1) for _ in range(300)]
        fit = M.ols_hac([1 + 2 * x - 3 * y for x, y in zip(a, b)], [a, b])
        for got, want in zip(fit["beta"], (1, 2, -3)):
            self.assertAlmostEqual(got, want, places=9)
        only = M.ols_hac(a, [])
        self.assertAlmostEqual(only["se"][0], M.nw_mean(a)["se"], places=12)

    def test_a_missing_value_keeps_an_industry_out_for_252_days(self):
        d = self.data
        holed = M.Data(d.dates, {s: (d.ret[s][:300] + [None] + d.ret[s][301:]) if s == "N00" else d.ret[s]
                                 for s in d.names}, d.ret[M.MKT])
        self.assertIn("N00", holed.cands(299))
        self.assertTrue(all("N00" not in holed.cands(t) for t in range(300, 300 + M.MIN_RUN)))
        self.assertIn("N00", holed.cands(300 + M.MIN_RUN))
        self.assertEqual(holed.cands(10), [M.MKT])                 # nothing but the market before 252 values
        self.assertIsNone(M._value("-99.99"))
        self.assertIsNone(M._value(" -999"))

    def test_no_look_ahead(self):
        d, cut = self.data, 520
        short = M.Data(d.dates[: cut + 1], {s: d.ret[s][: cut + 1] for s in d.names}, d.ret[M.MKT][: cut + 1])
        self.assertEqual(M.walk(short, M.GEN5, M.MKT), self.W[: cut + 1])

    def test_the_winner_is_held_and_the_second_reading_agrees(self):
        held = sum(1 for w in self.W[300:] if "WIN" in w) / len(self.W[300:])
        self.assertGreater(held, 0.6)
        self.assertEqual(M.quick_weights(self.data, M.GEN5, True), self.W)
        self.assertEqual(M.quick_weights(self.data, M.GEN5, False), M.walk(self.data, M.GEN5, None))

    def test_late_is_the_same_weights_one_day_on_and_the_control_has_the_rules_exposure(self):
        d, W = self.data, self.W
        same, late = M.book(d, W, backtest.COST, 1), M.book(d, W, backtest.COST, 2)
        moved = M.book(d, [{}] + W[:-1], backtest.COST, 1)
        self.assertEqual(moved["rule"][2:], late["rule"][2:])
        self.assertEqual(moved["ctrl"][2:], late["ctrl"][2:])
        for day in range(1, len(d.dates)):
            e = sum(W[day - 1].values())
            before = sum(W[day - 2].values()) if day >= 2 else 0.0
            self.assertAlmostEqual(same["ctrl"][day], e * d.ret[M.MKT][day] - backtest.COST * abs(e - before), places=15)

    def test_the_engines_own_backtest_gives_the_same_line(self):
        d, start = self.data, 300
        eng = backtest.run({s: d.px[s] for s in d.names + [M.MKT]}, M.GEN5, M.MKT, M.MAX_POS, start, len(d.dates))
        bk = M.book(d, self.W, backtest.COST, 1)
        mine = bk["rule"][start + 1:]
        mine[0] += backtest.COST * (bk["turn"][start] - bk["expo"][start])     # the engine starts from cash that day
        self.assertAlmostEqual(M.path(mine)["total"], eng["total_return"], places=9)
        self.assertAlmostEqual(M.path(mine)["sharpe"], eng["sharpe"], places=9)

    def test_random_versions_fast_equals_slow_and_own_names_give_the_rule(self):
        d, W = self.data, self.W
        bounds = M.span_bounds(d.dates, SPANS)
        su = M.random_setup(d, W, bounds)
        fast, slow = M.simulate(su, random.Random(9)), M.slow_random(d, W, bounds, random.Random(9))
        for key in fast:
            for x, y in zip(fast[key][1:], slow[key][1:]):
                self.assertAlmostEqual(x, y, places=12)
        bk = M.book(d, W, backtest.COST, 1)
        own = M.simulate(su, None)["same"]
        for (_, a, b), got in zip(bounds, own[1:]):
            self.assertAlmostEqual(sum(bk["rule"][i] + backtest.COST * bk["turn"][i - 1] for i in range(a, b)), got, places=12)

    def test_verdict_wording(self):
        five = [0.01] * 5
        r = M._row
        self.assertEqual(M.judge({"same": r(0.02, 3.0, five, 1.0, 0.8), "late": r(0.01, 2.0, five, 0.9, 0.8)})["verdict"], M.STANDS)
        self.assertEqual(M.judge({"same": r(0.02, 3.0, five, 1.0, 0.8), "late": r(0.01, 1.99, five, 0.9, 0.8)})["verdict"], M.NONE_)
        gone = M.judge({"same": r(0.02, 3.0, five, 1.0, 0.8), "late": r(0.01, 2.5, [0.01] * 4 + [-0.01], 0.9, 0.8)})
        self.assertEqual((gone["verdict"], gone["positive"]), (M.GONE, 4))
        cross = M.judge({"same": r(0.02, 3.0, five, 0.85, 0.8), "late": r(0.01, 2.5, five, 0.9, 0.86)})
        self.assertEqual((cross["verdict"], cross["last_sharpe_own_timing"]), (M.GONE, True))   # 0.85 against 0.86
        odd = M.judge({"same": r(0.02, 3.0, [-0.01, 0.01, 0.01, 0.01, 0.01], 1.0, 0.8),
                       "late": r(0.01, 2.5, [0.01, -0.01, 0.01, 0.01, 0.01], 0.9, 0.8)})
        self.assertEqual((odd["verdict"], odd["positive"], odd["passed"]), (M.ODD, 3, False))

    def test_only_the_value_weighted_block_is_read(self):
        text = "\n".join(["made up", "", f"  {M.VW_TITLE}", ",Aa,Bb", "19270103,   1.00, -99.99", "19270104,  -0.50,   2.00",
                          "", f"  {M.EW_TITLE}", ",Aa,Bb", "19270103,   9.00,   9.00", "", "Copyright"])
        got = M.parse_industries(text)
        self.assertEqual(got["dates"], ["19270103", "19270104"])
        self.assertEqual(got["cols"], {"Aa": [0.01, -0.005], "Bb": [None, 0.02]})
        self.assertEqual(got["next_title"], M.EW_TITLE)

    def test_build_runs_on_made_up_data_and_leaves_the_engine_alone(self):
        cost = backtest.COST
        rep = M.build(self.data, 1, n_random=20, seed=1, spans=SPANS, cross=False)
        self.assertEqual(backtest.COST, cost)
        self.assertEqual(rep["days"]["counted"], len(self.data.dates) - M.span_bounds(self.data.dates, SPANS)[0][1])
        self.assertEqual(rep["variants"]["cost3"]["same"]["all"]["days"], rep["days"]["counted"])
        self.assertLess(rep["variants"]["cost3"]["read"]["mean"], rep["variants"]["main"]["read"]["mean"])
        self.assertEqual(rep["random"]["n"], 20)


if __name__ == "__main__":
    unittest.main()
