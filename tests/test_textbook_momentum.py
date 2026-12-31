"""hero/research_textbook_momentum.py on made-up data: no network, no cache folder, a few seconds."""

import unittest

from hero import research_fewer_switches as W
from hero import research_textbook_momentum as M
from hero.strategies import momentum


class TextbookMomentumTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pl = M.planted()
        cls.pool, cls.T, cls.s, cls.e = cls.pl["pool"], cls.pl["T"], cls.pl["start"], cls.pl["end"]
        cls.tb = M.textbook(cls.pool, cls.s, cls.e, 0)
        seg = W.synth_segment()
        cls.e13, cls.start, cls.end = seg["pools"]["E13"], seg["start"], seg["end"] + 1

    def at(self, t):
        return self.tb["weights"][t - self.s]

    def test_counting_rule(self):
        self.assertEqual([M.how_many(n) for n in (13, 20, 100, 3, 0, 23, 97, 500)], [4, 4, 20, 3, 0, 5, 19, 20])
        self.assertEqual((M.how_many(100, 1, 4, 10), M.how_many(100, 3, 4, 30), M.how_many(94, 1, 4, 10)), (10, 30, 9))
        with self.assertRaises(ValueError):
            M.how_many(-1)

    def test_planted_winner_is_picked(self):
        T = self.T
        self.assertEqual(self.at(T), {"WIN": 0.2, "G1": 0.2, "G2": 0.2, "TA": 0.2})     # a negative gain is taken, a tie goes by name
        gains = {n: g for g, n in M.rankable(self.pool, T)}
        self.assertEqual(min(gains, key=gains.get), "LATE")                             # best over the last month, last here
        self.assertNotIn("NEW", gains)                                                  # no price 252 days earlier
        self.assertNotIn(M.REGIME, gains)                                               # SPY is only the gate in this pool
        self.assertEqual(list(M.textbook(self.pool, self.s, self.e, 1)["weights"][T + 1 - self.s])[0], "NEW")
        self.assertEqual([p for p in self.tb["picks"] if p[0] == T], [[T, 12, 4, True]])
        self.assertTrue(all(not w for w in M.textbook(self.pool, self.s, self.e, 5)["weights"][:5]))   # flat before the first pick

    def test_left_the_list_is_kept_and_lost_price_is_sold(self):
        T = self.T
        self.assertNotIn("G1", self.pool.cand(T + 5))
        self.assertTrue(all("G1" in self.at(t) for t in range(T, T + M.EVERY)))
        self.assertNotIn("G1", self.at(T + M.EVERY))
        self.assertIn("G2", self.at(T + 9))
        for t in range(T + 10, T + M.EVERY):
            self.assertEqual(self.at(t), {"WIN": 0.2, "G1": 0.2, "TA": 0.2})            # the share stays empty, the others do not move
        self.assertEqual(self.tb["sold"], [[T + 10, "G2"]])
        self.assertEqual(list(self.at(T + M.EVERY)), ["NEW", "LATE", "WIN", "TA"])

    def test_no_look_ahead(self):
        bent = M.planted(bend_after=self.T)
        other = M.textbook(bent["pool"], self.s, self.e, 0)["weights"]
        cut = self.T - self.s + 1
        self.assertEqual(other[:cut], self.tb["weights"][:cut])
        self.assertNotEqual(other, self.tb["weights"])

    def test_names_stay_between_picks_and_weights_follow_the_gate(self):
        moved = dropped = 0
        for o in (0, 9, 20):
            run = M.textbook(self.e13, self.start, self.end, o)
            seen = M.between_picks(self.e13, run, self.start, self.end, o)
            self.assertEqual(seen["bad"], 0)
            self.assertEqual(seen["dropped"], len(run["sold"]))
            moved += seen["gate_moved"]
            dropped += seen["dropped"]
        self.assertGreater(moved, 0)                                                    # the gate did move, so the test bites
        self.assertGreater(dropped, 0)                                                  # and a held fund did lose its price

    def test_late_is_the_same_weights_a_day_later_and_slow_agrees(self):
        run = M.textbook(self.e13, self.start, self.end, 9)
        fin = M.finish(self.e13, run, self.e13.get(M.REGIME).adj)
        c = M.I.MEASURED
        self.assertEqual(W.book(self.e13, self.start, [{}] + run["weights"][:-1])["gs"], fin["gl"])
        self.assertEqual(fin["net"]["m"]["late"], [g - c * x for g, x in zip(fin["gl"], [0.0] + fin["turn"][:-1])])
        self.assertLessEqual(W.worst_gap(M.slow(self.e13, self.start, self.end, 9, c), fin["net"]["m"]), M.TIGHT)
        self.assertGreater(W.worst_gap(M.slow(self.e13, self.start, self.end, 10, c), fin["net"]["m"]), 1e-6)
        g0, g1 = self.start + 30, self.end - 1
        dates = self.e13.world.dates
        me = M.cell(fin, "m", dates, g0, g1, fin, full=True)
        self.assertEqual((me["same"]["vs_jia"]["ann"], me["late"]["vs_jia"]["t"], me["same"]["gap_ex_best"]), (0.0, 0.0, 0.0))

    def test_lookback_swap_leaves_the_engine_as_it_was(self):
        real = momentum.momentum
        plain = W.daily(self.e13, M.GEN5, self.start, self.end)["weights"]
        swapped = M.daily_lookback(self.e13, M.GEN5, self.start, self.end)["weights"]
        same = M.daily_lookback(self.e13, M.GEN5, self.start, self.end, look=M.GEN5["momentum_lookback"], skip=0)["weights"]
        self.assertIs(momentum.momentum, real)
        self.assertEqual(same, plain)
        self.assertNotEqual(swapped, plain)
        xs = [float(i + 1) for i in range(260)]
        self.assertEqual(M.lookback()(xs, 126), xs[-22] / xs[-253] - 1)
        self.assertIsNone(M.lookback()(xs[:252], 126))

    def test_the_two_lines(self):
        mk = lambda a1, d1, a2, d2: {"same": {"ann": a1, "mdd": d1}, "late": {"ann": a2, "mdd": d2}}
        zero = mk(0.0, 0.0, 0.0, 0.0)
        self.assertTrue(M.line_a(mk(0.01, -0.0299, 0.01, 0.0), zero)["ok"])
        self.assertFalse(M.line_a(mk(0.0099, 0.0, 0.05, 0.0), zero)["ok"])
        self.assertFalse(M.line_a(mk(0.05, 0.0, 0.05, -0.03), zero)["ok"])
        vb = lambda a, b: {"same": {"vs_spy": {"ann": a}}, "late": {"vs_spy": {"ann": b}}}
        self.assertTrue(M.line_b(vb(0.01, 0.002))["ok"])
        self.assertFalse(M.line_b(vb(0.05, 0.0))["ok"])
        three = lambda *x: dict(zip(("E13", "p3", "p4"), x))
        self.assertEqual(M.decide(three(True, True, True), three(True, True, False))["reading"], M.SECOND)
        self.assertEqual(M.decide(three(True, True, False), three(True, True, True))["reading"], M.LEAD)
        self.assertEqual(M.decide(three(True, True, True), three(True, False, False))["reading"], M.LEAD)
        self.assertEqual(M.decide(three(False, True, True), three(False, False, True))["reading"], M.DROPPED)

    def test_by_hand_numbers(self):
        g = M.gap_stat([0.01, 0.03, -0.01, 0.02], [0.0, 0.01, 0.0, 0.0], ["2001-12-28", "2001-12-31", "2002-01-02", "2002-01-03"])
        self.assertAlmostEqual(g["ann"], 0.04 / 4 * 252, places=12)
        self.assertAlmostEqual(g["ex_best"], 0.01 / 2 * 252, places=12)
        self.assertEqual(M.priced([None, 2.0, 2.2], 1, 2), [2.0, 2.0, 2.2])
        with self.assertRaises(ValueError):
            M.priced([None, None, 1.0, 1.1], 1, 3)
        run = {"start": 0, "weights": [{"A": 0.5}] * 4, "net": {"m": {"same": [0.10, -0.20, -0.10, 0.05], "late": [0.0] * 4}}}
        e = M.episode(run, "m", "same", ["d0", "d1", "d2", "d3", "d4"], 0, 4)
        self.assertEqual((e["peak"], e["trough"], e["names"]), ("d1", "d3", ["A"]))
        self.assertAlmostEqual(e["mdd"], 0.8 * 0.9 - 1, places=12)


if __name__ == "__main__":
    unittest.main()
