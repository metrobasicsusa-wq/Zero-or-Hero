"""hero/research_industry_slow.py on made-up data: no network, no cache folder, a few seconds."""

import statistics
import unittest

from hero import research_industry_rule as R
from hero import research_industry_slow as M

SPANS = (("一", "19280101", "19281231"), ("二", "19290101", "20991231"))


class IndustrySlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = R.synth(700, 10, seed=4, vol=0.01)
        cls.jia = R.walk(cls.data, M.GEN5, M.MKT)
        cls.ranked = M.quick_ranked(cls.data, M.GEN5)
        cls.bing = M.spaced(cls.data, M.GEN5, M.MKT, 21, 7)
        cls.yi = M.spaced(cls.data, M.GEN5, M.MKT, 5, 3)

    def test_interval_one_is_the_daily_rule(self):
        one = M.spaced(self.data, M.GEN5, M.MKT, 1, 0)
        self.assertEqual(one["weights"], self.jia)
        self.assertEqual((one["sold"], one["picks"]), ([], len(self.data.dates)))
        self.assertTrue(any(self.jia))
        with self.assertRaises(ValueError):
            M.spaced(self.data, M.GEN5, M.MKT, 5, 5)

    def test_names_stay_between_picks_and_weights_follow_the_gate(self):
        for every, offset, run in ((21, 7, self.bing), (5, 3, self.yi)):
            W = run["weights"]
            seen = M.between_picks_ok(self.data, W, every, offset)
            self.assertEqual(seen["bad"], 0)
            self.assertGreater(seen["gate_moved"], 0)              # the gate did move between picks, so the test bites
            self.assertTrue(all(not w for w in W[:offset]))
            for t in range(offset, len(W), every):
                self.assertEqual(W[t], self.jia[t])                # a pick is the engine's own answer that day
            self.assertEqual(M.quick_spaced(self.data, self.ranked, M.GEN5, every, offset), W)

    def test_no_look_ahead(self):
        d, cut = self.data, 520
        short = R.Data(d.dates[: cut + 1], {s: d.ret[s][: cut + 1] for s in d.names}, d.ret[M.MKT][: cut + 1])
        self.assertEqual(M.spaced(short, M.GEN5, M.MKT, 21, 7)["weights"], self.bing["weights"][: cut + 1])
        self.assertEqual(M.spaced(short, M.GEN5, M.MKT, 5, 3)["weights"], self.yi["weights"][: cut + 1])
        self.assertEqual(M.run_way(short, "ding", None)["weights"], M.run_way(d, "ding", None)["weights"][: cut + 1])
        self.assertEqual(M.run_way(short, "classic", 5)["weights"], M.run_way(d, "classic", 5)["weights"][: cut + 1])

    def test_a_held_industry_without_values_is_sold_and_its_share_stays_empty(self):
        d, W = self.data, self.bing["weights"]
        t0 = next(t for t in range(7 + 21 * 14, len(W) - 25, 21) if len(W[t]) >= 2)
        x, m = next(iter(W[t0])), len(W[t0])
        hd = M.holed(d, x, t0 + 3)
        run = M.spaced(hd, M.GEN5, M.MKT, 21, 7)
        Wh = run["weights"]
        self.assertEqual(Wh[: t0 + 3], W[: t0 + 3])
        self.assertIn([t0 + 3, x], run["sold"])
        low = M.under_line(hd.px[M.MKT])
        for t in range(t0 + 3, t0 + 21):
            each = min(0.8 * (0.3 if low[t] else 1.0) / m, 0.2)
            self.assertEqual(set(Wh[t]), set(W[t0]) - {x})
            self.assertTrue(all(v == each for v in Wh[t].values()))
        self.assertTrue(all(x not in w for w in Wh[t0 + 3:]))
        bk = M.books(hd, Wh)
        self.assertIn([t0 + 3, x], bk["same"]["gaps"])             # held into the day without a value: counted, earns 0
        self.assertIn([t0 + 4, x], bk["late"]["gaps"])
        self.assertEqual(M.quick_spaced(hd, M.quick_ranked(hd, M.GEN5), M.GEN5, 21, 7), Wh)
        once = M.spaced(M.holed(d, x, t0 + 3, t0 + 4), M.GEN5, M.MKT, 21, 7)["weights"]
        self.assertTrue(all(x not in w for w in once[t0 + 3: t0 + 21]))    # not bought back before the next pick

    def test_rank_buffer(self):
        d = self.data
        ding = M.run_way(d, "ding", None)["weights"]
        self.assertEqual(R.walk(d, dict(M.GEN5, rank_buffer=0), M.MKT), self.jia)
        self.assertEqual(M.quick_buffered(d, self.ranked, M.GEN5, 0), self.jia)
        self.assertEqual(M.quick_buffered(d, self.ranked, M.GEN5, M.RANK_BUFFER), ding)
        self.assertNotEqual(ding, self.jia)
        self.assertLess(sum(R.turnover(ding)[0]), sum(R.turnover(self.jia)[0]))

    def test_booking_is_experiment_26s_and_a_way_minus_itself_is_zero(self):
        d, W = self.data, self.bing["weights"]
        bj, bw = M.books(d, self.jia), M.books(d, W)
        for _, cost in M.COSTS:
            for key, _, lag in R.TIMINGS:
                ref = R.book(d, W, cost, lag)
                self.assertEqual(M.net(bw, key, lag, cost), (ref["rule"], ref["ctrl"]))
        moved = M.books(d, [{}] + W[:-1])
        self.assertEqual(M.net(moved, "same", 1, M.COST_LINE)[0][2:], M.net(bw, "late", 2, M.COST_LINE)[0][2:])
        bounds = R.span_bounds(d.dates, SPANS)
        base = M.pack(bj)
        itself = M.summarize(d, self.jia, bounds, [], base, bj)
        other = M.summarize(d, W, bounds, self.bing["sold"], base, bw)
        for ck, _ in M.COSTS:
            for key in M.KEYS:
                for c in [itself["cells"][ck][key]["all"]] + itself["cells"][ck][key]["spans"]:
                    self.assertEqual([c["vs"][k] for k in ("ann", "t", "gross", "saved")], [0.0] * 4)
                for c in [other["cells"][ck][key]["all"]] + other["cells"][ck][key]["spans"]:
                    self.assertAlmostEqual(c["vs"]["gross"] + c["vs"]["saved"], c["vs"]["ann"], places=12)
        self.assertGreater(other["cells"]["m"]["same"]["all"]["vs"]["saved"], 0)
        self.assertEqual(other["cells"]["c0"]["same"]["all"]["vs"]["saved"], 0.0)
        self.assertLess(other["describe"]["turnover_year"], itself["describe"]["turnover_year"])
        self.assertGreater(other["describe"]["hold_mean"], itself["describe"]["hold_mean"])

    def test_medians_are_taken_statistic_by_statistic(self):
        got = M.tree([{"a": 1.0, "b": [5.0, {"c": 9.0}], "s": "x"}, {"a": 3.0, "b": [4.0, {"c": 7.0}], "s": "x"},
                      {"a": 2.0, "b": [6.0, {"c": 8.0}], "s": "x"}], statistics.median)
        self.assertEqual(got, {"a": 2.0, "b": [5.0, {"c": 8.0}], "s": "x"})

    def test_the_wording_of_the_lines(self):
        for got, want in M.judge_cases():
            self.assertEqual(got, want)
        self.assertEqual((M.T_MIN, M.MIN_SPANS, M.DD_LINE, M.COST_LINE, M.ORDER), (2.4, 4, 0.03, 0.000149, ("bing", "yi", "ding")))

    def test_the_literature_version_skips_the_last_month(self):
        pl = M.planted_classic()
        last = len(pl.dates) - 1
        got = M.classic(pl, None, offset=last % 21)["weights"][last]
        self.assertEqual(list(got), ["UP"] + [f"N{j:02d}" for j in range(11, 2, -1)])
        self.assertTrue(all(abs(x - 0.08) < 1e-15 for x in got.values()))
        shut = M.classic(pl, [True] * (last + 1), offset=last % 21)["weights"][last]
        self.assertTrue(all(abs(x - 0.024) < 1e-15 for x in shut.values()))


if __name__ == "__main__":
    unittest.main()
