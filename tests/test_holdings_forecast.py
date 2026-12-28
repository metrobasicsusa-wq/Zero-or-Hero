import json
import tempfile
import unittest
from pathlib import Path

from hero import blackbox as bb
from hero import holdings_forecast as hf
from tests.test_blackbox import walk


def series(n, seed, start="2025-01-02"):
    from datetime import date, timedelta
    d, days = date.fromisoformat(start), []
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d.isoformat())
        d += timedelta(days=1)
    return bb.Series(days, walk(n, seed))


class TestHoldingsForecast(unittest.TestCase):
    def test_parse_option_and_holdings(self):
        self.assertEqual(hf.parse_option("MRNA261204C00320000"),
                         {"und": "MRNA", "expiry": "2026-12-04", "cp": "C", "strike": 320.0})
        self.assertIsNone(hf.parse_option("AAPL"))
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a.json", Path(d) / "b.json"
            a.write_text(json.dumps({"positions": [{"symbol": "AAPL", "asset_class": "us_equity"}]}))
            b.write_text(json.dumps({"positions": [{"symbol": "AAPL261204P00347500", "asset_class": "us_option",
                                                    "current_price": "1.11", "fair_price": 1.11}]}))
            h = hf.holdings({"main": a, "s500": b})
        self.assertEqual(h["AAPL"]["accounts"], ["main", "s500"])
        self.assertEqual(h["AAPL"]["options"][0]["strike"], 347.5)

    def test_implied_above_round_trip(self):
        p = hf.bs_price(100, 105, 30 / 365, 0.4, "C")
        q = hf.implied_above(100, 105, 30 / 365, p, "C")
        self.assertTrue(0.2 < q < 0.4)
        self.assertIsNone(hf.implied_above(100, 105, 30 / 365, 0, "C"))

    def test_write_and_score_without_network(self):
        spy, vix, x = series(400, 1), series(400, 2), series(400, 3)
        day = spy.d[300]
        fake = {"SPY": spy, "^VIX": vix, "XYZ": x}
        with tempfile.TemporaryDirectory() as d:
            snap = Path(d) / "s.json"
            snap.write_text(json.dumps({"positions": [{"symbol": "XYZ", "asset_class": "us_equity"}]}))
            rec = hf.write(day, {"main": snap}, Path(d), fetcher=lambda s: fake[s])
            self.assertEqual(rec["cards"][0]["sym"], "XYZ")
            self.assertIn("H01 S+L", (Path(d) / f"{day}.prompt.txt").read_text())
            ans = Path(d) / "ans.jsonl"
            ans.write_text('{"id":"H01","p_up5":0.6,"p_big5":0.5,"p63_up":0.3,"p63_flat":0.4,"p63_down":0.3}\n')
            self.assertEqual(hf.store_answers(day, ans, Path(d)), 1)
            text = hf.score(Path(d), fetcher=lambda s: fake[s])
            self.assertIn("5 天涨", text)

    def test_the_weekly_run_asks_once_and_never_twice_for_the_same_close(self):
        """12-27: the user asked for these cards on 11-30; one day was written and nothing ran it again for four weeks."""
        spy, vix, x = series(400, 1), series(400, 2), series(400, 3)
        fake, asked = {"SPY": spy, "^VIX": vix, "XYZ": x}, []
        def ask(prompt):
            asked.append(prompt)
            return 'sure:\n{"id":"H01","p_up5":0.6,"p_big5":0.5,"p63_up":0.3,"p63_flat":0.4,"p63_down":0.3}\n'
        with tempfile.TemporaryDirectory() as d:
            snap = Path(d) / "s.json"
            snap.write_text(json.dumps({"positions": [{"symbol": "XYZ", "asset_class": "us_equity"}]}))
            run = lambda ask: hf.week(Path(d), {"main": snap}, lambda s: fake[s], ask, spy.d[300])
            self.assertEqual(run(ask)["answers"]["H01"]["p_up5"], 0.6)
            self.assertIn("5 天涨", (Path(d) / "scores.md").read_text())
            run(ask)
            self.assertEqual((len(asked), sorted(f.name for f in Path(d).glob("*.tmp"))), (1, []))
            with self.assertRaises(SystemExit):                                               # a card without an answer is an error, not a gap
                hf.week(Path(d), {"main": snap}, lambda s: fake[s], lambda prompt: "no idea", spy.d[310])


if __name__ == "__main__":
    unittest.main()
