import math
import random
import tempfile
import unittest
from pathlib import Path

from hero import blackbox as bb


def walk(n, seed=1, drift=0.0005, vol=0.01):
    r = random.Random(seed)
    c = [100.0]
    for _ in range(n - 1):
        c.append(c[-1] * (1 + drift + r.gauss(0, vol)))
    return c


class TestCards(unittest.TestCase):
    def test_lines_and_outcome(self):
        c = walk(400)
        i = 300
        l5, l63 = bb.lines(c, i)
        self.assertGreater(l5, 0)
        self.assertAlmostEqual(l63 / math.sqrt(63) / 1.4826,
                               sorted(abs(c[j] / c[j - 1] - 1) for j in range(i - 249, i + 1))[124:126][0], delta=0.002)
        o = bb.outcome(c, i, l5, l63)
        self.assertEqual(o["up5"], int(c[i + 5] > c[i]))
        self.assertIn(o["b63"], ("up", "flat", "down"))
        self.assertNotIn("r63", bb.outcome(c, len(c) - 10, l5, l63))     # no future, no outcome

    def test_controls_use_only_the_past(self):
        c = walk(600)
        i = 400
        l5, l63 = bb.lines(c, i)
        a = bb.controls(c, i, l5, l63)
        changed = c[:i + 1] + [x * 3 for x in c[i + 1:]]                   # a wild future must not move the base rates
        b = bb.controls(changed, i, l5, l63)
        self.assertEqual(a["base"], b["base"])
        self.assertEqual(a["m200"], b["m200"])
        self.assertAlmostEqual(sum(a["base"]["p63"].values()), 1.0)
        self.assertEqual(a["flat"]["p_up5"], 0.5)

    def test_brier(self):
        self.assertAlmostEqual(bb.brier(0.7, 1), 0.09)
        self.assertAlmostEqual(bb.brier3({"up": 1, "flat": 0, "down": 0}, "up"), 0.0)
        self.assertAlmostEqual(bb.brier3({"up": 1 / 3, "flat": 1 / 3, "down": 1 / 3}, "down"), 2 / 3)

    def test_spacing(self):
        got = bb._pick_spaced(random.Random(1), list(range(1000)), 5, 63)
        self.assertEqual(len(got), 5)
        self.assertTrue(all(b - a >= 63 for a, b in zip(got, got[1:])))

    def test_read_answers_skips_noise(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.jsonl"
            p.write_text('here you go\n{"id":"K001","p_up5":0.6}\n```\n{bad json\n{"id":"K002","p_up5":0.4}\n')
            self.assertEqual([a["id"] for a in bb.read_answers(p)], ["K001", "K002"])
        self.assertEqual(bb._norm3({"p63_up": 2, "p63_flat": 1, "p63_down": 1})["up"], 0.5)
        self.assertIsNone(bb._norm3({"p63_up": 1}))


class TestScoring(unittest.TestCase):
    def test_card_scores_pair_subject_and_controls(self):
        ctl = {"p_up5": 0.5, "p_big5": 0.5, "p63": {"up": 1 / 3, "flat": 1 / 3, "down": 1 / 3}}
        card = {"id": "K001", "set": "hist", "day": "2020-01-02", "etf": False, "long": True,
                "outcome": {"up5": 1, "big5": 0, "b63": "up"}, "controls": {k: ctl for k in ("base", "m200", "mom", "flat")}}
        rows = bb.card_scores([card], {"K001": {"p_up5": 0.8, "p_big5": 0.2, "p63_up": 0.6, "p63_flat": 0.3, "p63_down": 0.1}})
        by = {r["q"]: r for r in rows}
        self.assertAlmostEqual(by["p_up5"]["subject"], 0.04)
        self.assertAlmostEqual(by["p_up5"]["base"], 0.25)
        self.assertAlmostEqual(by["p63"]["subject"], 0.16 + 0.09 + 0.01)
        self.assertEqual(bb.card_scores([card], {}), [])

    def test_picks_excess_momentum_and_random(self):
        blocks = []
        for k in range(6):
            rows = [{"id": f"A{j:03d}", "fwd": {"r5": j / 100, "r63": j / 50}, "mom": -j, "etf": False} for j in range(20)]
            blocks.append({"pid": f"D{k:02d}", "day": f"20{18 + k}-03-01", "set": "hist" if k < 4 else "clean",
                           "long": True, "rows": rows})
        best = {b["pid"]: {"pick5": ["A019", "A018", "A017", "A016", "A015"], "pick63": ["A019"]} for b in blocks}
        res = bb.pick_results(blocks, best, reps=200)
        t5 = [r for r in res["table"] if r["h"] == 5 and r["subset"] == "全部"][0]
        self.assertAlmostEqual(t5["subject"], 0.17 - 0.095)
        self.assertLess(t5["mom"], 0)                                      # momentum picked the worst here
        self.assertTrue(res["verdict"][5])
        self.assertEqual(bb.pick_results(blocks, {}, reps=10)["per"], [])


if __name__ == "__main__":
    unittest.main()
