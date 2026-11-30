import math
import unittest

from hero import blackbox as bb
from hero import blackbox_options as bo


class TestOptions(unittest.TestCase):
    def test_put_call_parity_and_skew(self):
        c, p = bo.bs(100, 105, 0.25, 0.3, "C"), bo.bs(100, 105, 0.25, 0.3, "P")
        self.assertAlmostEqual(c - p, 100 - 105 * math.exp(-bo.RATE * 0.25), places=6)
        self.assertAlmostEqual(bo.skewed(0.3, 0.9), 0.33)
        self.assertAlmostEqual(bo.skewed(0.3, 1.1), 0.285)

    def test_buy_then_expire_in_the_money(self):
        days = [f"2025-01-{d:02d}" for d in range(1, 31)]
        up = [100.0] * 5 + [100.0 + 2 * j for j in range(25)]
        flat = [100.0 + 0.5 * math.sin(j) for j in range(30)]
        data = {"XYZ": bb.Series(days, up), "VIX": bb.Series(days, [20.0] * 30)}
        for n in ("XYZ",):
            data[n].c = [100.0 * (1 + 0.01 * math.sin(j)) for j in range(-300, 0)] + data[n].c        # history for the vol
            data[n].d = [f"2024-{(j // 28) % 12 + 1:02d}-{j % 28 + 1:02d}x{j}" for j in range(300)] + days
            data[n].at = {d: i for i, d in enumerate(data[n].d)}
        m = bo.Market(data, days)
        a = bo.OptAccount(500.0)
        a.apply(m, 0, {}, set(), [{"sym": "XYZ", "kind": "C", "months": 1, "strike_pct": 0.0, "weight": 0.2}])
        self.assertAlmostEqual(a.cash, 400.0)
        self.assertEqual(len(a.opts), 1)
        o = a.opts[0]
        o["exp"] = 20                                                        # make it expire inside the sample
        a.settle(m, 20)
        self.assertEqual(a.opts, [])
        self.assertAlmostEqual(a.cash, 400.0 + o["qty"] * (m.close("XYZ", 20) - o["strike"]), places=6)

    def test_parse(self):
        ids = {"A001": "AAA", "A002": "BBB"}
        s, keep, new, _ = bo.parse('{"stocks": {"A001": 0.5, "A009": 0.2}, "options": [{"id": "A002", "type": "put", '
                                   '"months": 5, "strike_pct": -50, "weight": 0.1}, {"id": "A009", "type": "call", '
                                   '"months": 1, "strike_pct": 0, "weight": 0.1}], "keep": ["O1", "O7"]}', ids, {"O1"})
        self.assertEqual(s, {"AAA": 0.5})
        self.assertEqual(keep, {"O1"})
        self.assertEqual(new, [{"sym": "BBB", "kind": "P", "months": 3, "strike_pct": -30.0, "weight": 0.1}])


if __name__ == "__main__":
    unittest.main()
