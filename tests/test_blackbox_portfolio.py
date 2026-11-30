import unittest

from hero import blackbox as bb
from hero import blackbox_portfolio as bp


class TestAccount(unittest.TestCase):
    def data(self):
        days = ["2025-01-02", "2025-01-03", "2025-01-06"]
        return {"AAA": bb.Series(days, [10.0, 11.0, 12.0]), "BBB": bb.Series(days, [20.0, 20.0, 10.0])}

    def test_rebalance_costs_and_value(self):
        d = self.data()
        a = bp.Account(500.0)
        fee = a.rebalance(d, "2025-01-02", {"AAA": 0.5, "BBB": 0.5})
        self.assertAlmostEqual(fee, 0.5)                                   # 0.1% of $500 traded
        self.assertAlmostEqual(a.value(d, "2025-01-02"), 499.5)
        self.assertAlmostEqual(a.value(d, "2025-01-06"), 25 * 12 + 12.5 * 10 - 0.5)
        a.rebalance(d, "2025-01-06", {})                                   # all to cash
        self.assertEqual(a.shares, {})
        self.assertAlmostEqual(a.cash, 425 - 0.5 - 0.425)

    def test_parse_drops_unknown_and_caps(self):
        ids = {f"A{j:03d}": f"S{j}" for j in range(1, 13)}
        w, ans = bp.parse('text\n{"portfolio": {"A001": 0.6, "A002": 0.6, "Q": 0.3, "A003": -1}}', ids)
        self.assertAlmostEqual(sum(w.values()), 1.0)
        self.assertEqual(set(w), {"S1", "S2"})
        many = {f"A{j:03d}": 0.05 for j in range(1, 13)}
        w, _ = bp.parse(__import__("json").dumps({"portfolio": many}), ids)
        self.assertEqual(len(w), bp.MAX_NAMES)
        self.assertEqual(bp.parse("no json here", ids), ({}, {}))


if __name__ == "__main__":
    unittest.main()
