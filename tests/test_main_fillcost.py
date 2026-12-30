import json
import tempfile
import unittest
from pathlib import Path

from hero import research_main_fillcost as M


def fill(ts, sym="XLF", side="buy", qty="10", price="50.00", key="k1"):
    return {"transaction_time": ts, "symbol": sym, "side": side, "qty": qty, "price": price, "order_key": key, "execution_key": ts}


class FakeClient:
    """Quotes one second before every fill, 49.99 x 50.01; the minute traded at 49.98 on average."""

    def __init__(self):
        self.asked = []

    def clock(self):
        return {"is_open": False}

    def stock_bars(self, syms, start, end, tf, feed):
        return {s: [{"t": "2026-10-05T13:31:00Z", "vw": 49.98, "c": 50.0}] for s in syms}

    def _d(self, path, params):
        self.asked.append(params)
        t = M.when(params["end"])
        old = t.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        return {"quotes": {params["symbols"]: [{"t": old, "bp": 49.99, "ap": 50.01}]}}


class MainFillCost(unittest.TestCase):
    def root(self, rows):
        d = Path(tempfile.mkdtemp())
        (d / "journal").mkdir()
        (d / "journal" / "fills.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        (d / "journal" / "equity.csv").write_text("date,equity\n2026-10-05,100000,1\n")
        return d

    def test_fills_skip_options_and_carry_no_keys(self):
        rows, n = M.fills(self.root([fill("2026-10-05T13:31:02.123456789Z"), fill("2026-10-05T13:31:03Z"),
                                     fill("2026-10-05T13:31:04Z", sym="XLY270219C00114000", key="k2")]))
        self.assertEqual((len(rows), n), (2, 1))
        self.assertEqual(rows[0]["hhmm"], "09:31")
        self.assertFalse(any("key" in k for r in rows for k in r))

    def test_last_quote_is_the_newest_before_the_fill(self):
        qs = [{"t": "2026-10-05T13:31:01Z", "bp": 1.0, "ap": 1.2}, {"t": "2026-10-05T13:31:02Z", "bp": 1.1, "ap": 1.2},
              {"t": "2026-10-05T13:31:03Z", "bp": 9.0, "ap": 9.1}, {"t": "2026-10-05T13:31:02.5Z", "bp": 0, "ap": 1.2}]
        q = M.last_quote(qs, "2026-10-05T13:31:02.6Z")
        self.assertEqual((q["bid"], q["ask"], q["age"]), (1.1, 1.2, 0.6))
        self.assertIsNone(M.last_quote(qs[:1], "2026-10-05T13:32:02Z"))
        self.assertIsNone(M.last_quote([], "2026-10-05T13:32:02Z"))

    def test_cost_is_positive_when_we_did_worse(self):
        self.assertGreater(M.cost("buy", 50.01, 50.0), 0)
        self.assertGreater(M.cost("sell", 49.99, 50.0), 0)
        self.assertLess(M.cost("buy", 49.99, 50.0), 0)

    def test_average_weights_by_dollars_and_clusters_by_day(self):
        rows = [{"day": "a", "usd": 100.0, "mid": 0.001}, {"day": "a", "usd": 100.0, "mid": 0.001}, {"day": "b", "usd": 200.0, "mid": 0.003}]
        a = M.average(rows, "mid")
        self.assertAlmostEqual(a["avg"], 0.002)
        self.assertEqual((a["n"], a["days"], a["median"]), (3, 2, 0.001))
        self.assertAlmostEqual(a["se"], (0.2 ** 2 * 2 * 2) ** 0.5 / 400)      # each day's sum is 0.2 off; g/(g-1) = 2
        self.assertIsNone(M.average(rows, "vwap"))

    def test_the_line_takes_the_smaller_and_never_goes_below_zero(self):
        s = lambda m, v: {"全部": {"mid": m and {"avg": m}, "vwap": v and {"avg": v}}}
        self.assertEqual(M.line(s(0.0002, 0.0001)), {"use": 0.0001, "from": "vwap"})
        self.assertEqual(M.line(s(0.0002, -0.0001)), {"use": 0.0, "from": "vwap"})
        self.assertEqual(M.line(s(None, None))["use"], None)

    def test_a_whole_run_on_a_fake_client(self):
        d = self.root([fill("2026-10-05T13:31:02.5Z", price="50.01"), fill("2026-10-06T13:31:02.5Z", side="sell", price="49.99", key="k2")])
        c = FakeClient()
        rep = M.run(c, d, pace=type("P", (), {"wait": lambda self: None})())
        self.assertEqual((len(rep["rows"]), rep["orders"]), (2, 2))
        self.assertAlmostEqual(rep["summary"]["全部"]["mid"]["avg"], 0.0002)
        self.assertAlmostEqual(rep["rows"][0]["vwap"], 50.01 / 49.98 - 1)
        self.assertIsNone(rep["rows"][1].get("vwap"))                        # no bar for that minute
        self.assertTrue(all(p["feed"] == "sip" and p["sort"] == "desc" for p in c.asked))
        md = M.report(rep)
        self.assertIn("每边多付 +2.00 个基点", md)
        self.assertNotIn("key", json.dumps(rep["rows"]))


if __name__ == "__main__":
    unittest.main()
