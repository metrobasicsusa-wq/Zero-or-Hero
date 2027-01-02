import json
import os
import math
import random
import tempfile
import unittest
import unittest.mock
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from hero import alerts, backtest, dashboard, earnings, evolve, macro, market, patrol, review, stops
from hero.alpaca import Alpaca, AlpacaError
from hero.engine import Engine, round_option_price
from hero.indicators import max_drawdown, momentum, rsi, sma
from hero.journal import Journal
from hero.strategies import momentum as mom
from hero.strategies import options as opt

# A frozen copy of the generation-0 config: config/strategy.json changes every week as the
# strategy evolves, and the tests must not depend on whatever generation is live.
CFG = json.loads((Path(__file__).resolve().parent / "fixture_config.json").read_text())
TODAY = date(2026, 10, 1)


def series(drift: float, n: int = 400, seed: int = 0) -> list[float]:
    rng = random.Random(seed)
    xs = [100.0]
    for _ in range(n - 1):
        xs.append(xs[-1] * math.exp(drift + rng.gauss(0, 0.01)))
    return xs


def bars(xs: list[float]) -> list[dict]:
    d0 = TODAY - timedelta(days=len(xs))
    return [{"t": (d0 + timedelta(days=i)).isoformat() + "T04:00:00Z", "c": x} for i, x in enumerate(xs)]


class FakeClient:
    def __init__(self, closes, positions=(), open_orders=(), equity=100_000, last_equity=100_000):
        self.closes, self.pos, self.oo = closes, list(positions), list(open_orders)
        self.equity, self.last = equity, last_equity
        self.orders, self.closed = [], []

    def clock(self): return {"is_open": True}
    def account(self): return {"equity": str(self.equity), "last_equity": str(self.last), "cash": "0"}
    def positions(self): return self.pos
    def open_orders(self): return self.oo
    def daily_bars(self, symbols, start): return {s: bars(self.closes[s]) for s in symbols if s in self.closes}
    def submit_order(self, **o):
        self.orders.append(o)
        return {"id": f"order-{len(self.orders)}"}
    def cancel_order(self, oid):
        self.cancelled = getattr(self, "cancelled", []) + [oid]
        slow = getattr(self, "slow_cancels", ())
        return "pending_cancel" if oid in slow else getattr(self, "cancel_result", "canceled")
    def cancel_orders(self, oids, wait_s=0):
        self.batches = getattr(self, "batches", []) + [list(oids)]
        return {oid: self.cancel_order(oid) for oid in oids}

    def stock_snapshots(self, symbols):
        return {s: v for s, v in getattr(self, "snaps", {}).items() if s in symbols}

    def news(self, symbols, start, limit=50):
        return getattr(self, "headlines", [])

    def order_by_client_id(self, cid):
        found = getattr(self, "by_cid", {})
        if cid not in found:
            raise AlpacaError(f"GET order {cid} -> 404", 404)
        if isinstance(found[cid], Exception):
            raise found[cid]
        return found[cid]

    def close_position(self, s):
        self.closed.append(s)
        return {"id": f"close-{s}", "status": "accepted"}

    def option_contracts(self, und, **kw):
        self.contract_queries = getattr(self, "contract_queries", []) + [(und, kw)]
        spot = self.closes[und][-1]
        exp = (TODAY + timedelta(days=45)).isoformat()
        t = "C" if kw["type"] == "call" else "P"
        return [{"symbol": f"{und}{exp[2:4]}{exp[5:7]}{exp[8:10]}{t}{int(k * 1000):08d}",
                 "strike_price": str(k), "expiration_date": exp, "tradable": True}
                for k in (round(spot * 0.95), round(spot), round(spot * 1.05))]

    def option_snapshots(self, symbols):
        return {s: {"latestQuote": {"bp": 4.0, "ap": 4.2},
                    "greeks": {"delta": 0.3 + 0.2 * i}} for i, s in enumerate(symbols)}


def cfg(**over):
    c = json.loads(json.dumps(CFG))
    c["universe"] = ["SPY", "UP1", "UP2", "DOWN"]
    for k, v in over.items():
        c[k].update(v)
    return c


class Indicators(unittest.TestCase):
    def test_basic(self):
        xs = [1, 2, 3, 4, 5]
        self.assertEqual(sma(xs, 5), 3)
        self.assertIsNone(sma(xs, 6))
        self.assertAlmostEqual(momentum(xs, 4), 4)
        self.assertEqual(rsi([1, 2, 3, 4, 5, 6], 5), 100)
        self.assertAlmostEqual(max_drawdown([1, 2, 1, 3]), -0.5)


class Strategy(unittest.TestCase):
    def test_rank_prefers_uptrends(self):
        closes = {"UP1": series(0.002, seed=1), "UP2": series(0.001, seed=2), "DOWN": series(-0.002, seed=3)}
        ranked = mom.rank(closes, {**CFG["stocks"], "rsi_max": 101})
        self.assertNotIn("DOWN", ranked)
        self.assertEqual(ranked[0], "UP1")

    def test_rsi_filter_on_holdings(self):
        hot = [100.0 * 1.01 ** i for i in range(300)]  # steady climb: RSI 100
        closes = {"HOT": hot}
        p = {**CFG["stocks"], "rsi_max": 80}
        self.assertEqual(mom.rank(closes, {**p, "rsi_applies_to_holdings": True}, frozenset({"HOT"})), [])
        self.assertEqual(mom.rank(closes, {**p, "rsi_applies_to_holdings": False}, frozenset({"HOT"})), ["HOT"])
        # Not held: still blocked from entry either way.
        self.assertEqual(mom.rank(closes, {**p, "rsi_applies_to_holdings": False}), [])

    def test_bear_regime_scales_exposure(self):
        closes = {"SPY": series(-0.002, seed=4), "UP1": series(0.002, seed=1)}
        p = {**CFG["stocks"], "rsi_max": 101}
        w = mom.target_weights(closes, p, "SPY", 1.0)
        self.assertAlmostEqual(w["UP1"], p["gross_exposure"] * mom.BEAR_EXPOSURE_SCALE)

    def test_macro_gauges_and_scaling(self):
        flat = [100.0] * 60
        calm = {"TLT": flat, "USO": flat, "VIXY": flat, "UUP": flat}
        stress = {"TLT": flat[:-20] + [100 - i * 0.4 for i in range(20)],   # bonds -7.6%: yields up
                  "USO": flat[:-20] + [100 + i for i in range(20)],         # oil +19%
                  "VIXY": flat, "UUP": flat}
        self.assertFalse(macro.risk_off(macro.gauges(calm)))
        g = macro.gauges(stress)
        self.assertTrue(g["rates"]["flag"] and g["oil"]["flag"])
        self.assertTrue(macro.risk_off(g))
        self.assertIn("2/4", macro.summary(g))
        closes = {"UP1": series(0.002, seed=1)}
        p = {**CFG["stocks"], "rsi_max": 101}
        base = mom.target_weights(closes, p, "SPY", 1.0, macro_closes=stress)["UP1"]
        self.assertAlmostEqual(base, p["gross_exposure"])  # scale 1.0: record only
        cut = mom.target_weights(closes, {**p, "macro_scale": 0.5}, "SPY", 1.0, macro_closes=stress)["UP1"]
        self.assertAlmostEqual(cut, p["gross_exposure"] * 0.5)
        calm_w = mom.target_weights(closes, {**p, "macro_scale": 0.5}, "SPY", 1.0, macro_closes=calm)["UP1"]
        self.assertAlmostEqual(calm_w, p["gross_exposure"])

    def test_momentum_exit_buffer_and_confirm(self):
        # 300 flat days, then a close just under the 50-day line: dropped today without a buffer,
        # kept with a 3% buffer or a 2-day confirmation, dropped once it is 5% under for 2 days.
        flat = [100.0] * 300
        p = {**CFG["stocks"], "trend_sma": 50, "momentum_lookback": 63, "rsi_max": 101}
        held = frozenset({"A"})
        dip = {"A": flat[:-1] + [99.0]}
        self.assertEqual(mom.rank(dip, p, held), [])                                         # today's rule
        self.assertEqual(mom.rank(dip, {**p, "exit_buffer": 0.03}, held), [])               # mom <= 0 still fails
        up = [100.0 + i * 0.1 for i in range(300)]                                           # rising: mom > 0
        under = up[:-1] + [sma(up[:-1], 50) * 0.985]                                        # ~1.4% under the line
        self.assertEqual(mom.rank({"A": under}, p, held), [])
        self.assertEqual(mom.rank({"A": under}, {**p, "exit_buffer": 0.03}, held), ["A"])
        self.assertEqual(mom.rank({"A": under}, {**p, "exit_confirm": 2}, held), ["A"])
        self.assertEqual(mom.rank({"A": under}, {**p, "exit_buffer": 0.03}, frozenset()), [])  # new entry: no buffer
        deep = up[:-2] + [up[-3] * 0.9, up[-3] * 0.9]
        self.assertEqual(mom.rank({"A": deep}, {**p, "exit_buffer": 0.03, "exit_confirm": 2}, held), [])
        s = mom.scores({"A": deep}, {**p, "exit_buffer": 0.03, "exit_confirm": 2}, held)["A"]
        self.assertIn("连续 2 天", s["fail"][0])

    def test_momentum_rank_buffer_and_group_cap(self):
        ranked = ["NVDA", "AMD", "AVGO", "XLE", "XLF", "MSFT", "JPM"]
        p = {**CFG["stocks"], "top_n": 3}
        self.assertEqual(mom.select(ranked, p), ["NVDA", "AMD", "AVGO"])
        self.assertEqual(mom.select(ranked, p, frozenset({"XLE"})), ["NVDA", "AMD", "AVGO"])          # no hysteresis
        self.assertEqual(mom.select(ranked, {**p, "rank_buffer": 2}, frozenset({"XLE"})), ["NVDA", "AMD", "XLE"])
        self.assertEqual(mom.select(ranked, {**p, "rank_buffer": 1}, frozenset({"XLE"})), ["NVDA", "AMD", "XLE"])
        self.assertEqual(mom.select(ranked, {**p, "rank_buffer": 1}, frozenset({"XLF"})), ["NVDA", "AMD", "AVGO"])
        self.assertEqual(mom.select(ranked, {**p, "group_cap": 2}), ["NVDA", "AMD", "XLE"])
        self.assertEqual(mom.select(ranked, {**p, "group_cap": 1}), ["NVDA", "XLE", "XLF"])
        self.assertEqual(mom.select(ranked, {**p, "group_cap": 2, "rank_buffer": 3}, frozenset({"XLF"})),
                         ["NVDA", "AMD", "XLF"])
        why = mom.why_dropped("AVGO", {"rank": 3, "fail": []}, {**p, "group_cap": 2})
        self.assertIn("已有 2 只", why)
        # Through target_weights: equal weights over the selected names only.
        closes = {s: series(0.002 + i * 0.0005, seed=i) for i, s in enumerate(ranked)}
        w = mom.target_weights(closes, {**p, "rsi_max": 101, "group_cap": 2}, "SPY", 1.0)
        self.assertEqual(len(w), 3)
        self.assertLessEqual(sum(s in mom.GROUPS["大型科技 / AI"] for s in w), 2)

    def test_option_helpers(self):
        self.assertEqual(opt.occ_expiration("AAPL261120C00150000"), "2026-11-20")
        self.assertIsNone(opt.mid({"latestQuote": {"bp": 1.0, "ap": 2.0}}))  # too wide
        self.assertEqual(round_option_price(4.13), 4.15)
        self.assertEqual(round_option_price(1.234), 1.23)
        p = CFG["options"]
        self.assertTrue(opt.should_exit({"unrealized_plpc": "0.7"}, TODAY, "2026-12-01", p).startswith("take"))
        self.assertTrue(opt.should_exit({"unrealized_plpc": "-0.5"}, TODAY, "2026-12-01", p).startswith("stop"))
        self.assertTrue(opt.should_exit({"unrealized_plpc": "0"}, TODAY, "2026-10-05", p).startswith("dte"))
        self.assertIsNone(opt.should_exit({"unrealized_plpc": "0.1"}, TODAY, "2026-12-01", p))


class MomentumFixes(unittest.TestCase):
    """hero/research_momentum_fixes: the four execution timings and the evolve-style metrics."""

    def setUp(self):
        from hero import research_momentum_fixes as m
        self.m = m
        n = 320
        self.days = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(n)]
        syms = ["A", "B", "C", "SPY"]
        self.closes = {s: series(0.001 * (i + 1), n, seed=i) for i, s in enumerate(syms)}
        self.opens = {s: [x * 1.001 for x in xs] for s, xs in self.closes.items()}
        self.cfg = {"regime_symbol": "SPY", "risk": {"max_position_pct": 0.5}, "universe": syms,
                    "stocks": {**CFG["stocks"], "momentum_lookback": 20, "trend_sma": 20, "top_n": 2, "rsi_max": 101}}

    def test_simulate_modes(self):
        m = self.m
        for mode in m.TIMING:
            res = m.simulate(self.days, self.opens, self.closes, self.cfg["stocks"], self.cfg, 30, len(self.days), mode)
            self.assertEqual(len(res["rets"]), len(self.days) - 32)
            self.assertEqual(len(res["equity"]), len(res["rets"]) + 1)
            self.assertTrue(res["trades"], mode)                       # every open position is closed out at the end
            self.assertTrue(all(0 <= x <= 2 for x in res["turnover"]))
        # close mode labels the decision day, the open modes the next session (the fill day)
        c = m.simulate(self.days, self.opens, self.closes, self.cfg["stocks"], self.cfg, 30, len(self.days), "close")
        o = m.simulate(self.days, self.opens, self.closes, self.cfg["stocks"], self.cfg, 30, len(self.days), "open")
        self.assertEqual(c["days"][0], self.days[30])
        self.assertEqual(o["days"][0], self.days[31])
        # flat opens: the open-fill modes earn nothing (and pay only turnover costs)
        flat = {s: [100.0] * len(self.days) for s in self.closes}
        f = m.simulate(self.days, flat, self.closes, self.cfg["stocks"], self.cfg, 30, len(self.days), "open")
        self.assertTrue(all(r <= 0 for r in f["rets"]))
        self.assertLess(f["equity"][-1], 1.0)
        with self.assertRaises(ValueError):
            m.simulate(self.days, self.opens, self.closes, self.cfg["stocks"], self.cfg, 30, len(self.days), "noon")

    def test_metrics_and_window(self):
        m = self.m
        res = m.simulate(self.days, self.opens, self.closes, self.cfg["stocks"], self.cfg, 30, len(self.days), "close")
        full = m.metrics(res)
        self.assertEqual(full["n"], len(res["rets"]))
        self.assertEqual(full["score"], min(full["train"], full["val"]))
        self.assertAlmostEqual(full["total"], res["equity"][-1] - 1, places=3)
        self.assertIn("2025", full["years"])
        self.assertIsNone(full["live"])                                 # nothing on or after 2026-10-01
        later = m.metrics(res, since=self.days[200])
        self.assertEqual(later["from"], self.days[200])
        self.assertLess(later["n"], full["n"])
        self.assertEqual(m.metrics(res, since="2099-01-01"), {"n": 0})
        self.assertEqual(m.window_start(self.days, date(2025, 11, 1)), m.WARMUP)   # all history is inside 3 years

    def test_run_and_markdown(self):
        m = self.m
        n = len(self.days)
        with unittest.mock.patch.object(m, "WARMUP", 30), unittest.mock.patch.object(m, "EXIT_GRID", {
                "exit_buffer": [0, 0.02], "exit_confirm": [1], "rank_buffer": [0, 2]}), \
                unittest.mock.patch.object(m, "CAP_GRID", [0, 1]):
            rep = m.run(self.cfg, self.days, self.opens, self.closes, today=date(2025, 11, 1))
        self.assertEqual(len(rep["timing"]), 4)
        self.assertEqual(len(rep["exits"]["open_partial"]), 4)
        self.assertEqual({k: v for k, v in rep["current"]["params"].items() if k != "group_cap"},
                         {"exit_buffer": 0, "exit_confirm": 1, "rank_buffer": 0})  # group_cap rides along since 11-07
        self.assertIn(rep["best_cap"]["params"]["group_cap"], (0, 1))
        self.assertIsInstance(rep["would_adopt"]["cap"], bool)
        md = m.markdown(rep)
        for key in ("成交时点", "同组上限", "稳健性检查", "提醒", "读法"):
            self.assertIn(key, md)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.j = Journal(Path(self.tmp.name))
        self.closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1),
                       "UP2": series(0.0015, seed=2), "DOWN": series(-0.002, seed=3)}

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_cycle(self):
        c = FakeClient(self.closes, positions=[
            {"symbol": "DOWN", "asset_class": "us_equity", "market_value": "5000"},
            {"symbol": "UP2261001C00010000", "asset_class": "us_option", "unrealized_plpc": "0.9"}])
        res = Engine(c, cfg(stocks={"rsi_max": 101}), self.j).run(today=TODAY)
        self.assertEqual(res["status"], "ok")
        self.assertIn("DOWN", c.closed)
        self.assertIn("UP2261001C00010000", c.closed)
        stock_buys = {o["symbol"] for o in c.orders if o["type"] == "market"}
        expected = set(mom.rank(self.closes, {**CFG["stocks"], "rsi_max": 101})[: CFG["stocks"]["top_n"]])
        self.assertTrue(expected and expected == stock_buys)
        option_buys = [o for o in c.orders if o["type"] == "limit"]
        # One slot is taken by the existing XYZ option (closed this run, but still counted).
        self.assertTrue(1 <= len(option_buys) <= CFG["options"]["max_positions"] - 1)
        # Delta closest to 0.5 is the middle (ATM) contract.
        self.assertIn("C", option_buys[0]["symbol"][-9])
        self.assertEqual(self.j.state()["last_rebalance"], TODAY.isoformat())
        # Quote evidence is journaled with each order but never sent to the broker.
        self.assertFalse(any("evidence" in o or "order_key" in o for o in c.orders))
        from hero.journal import execution_key
        self.assertTrue(any(json.loads(l).get("order_key") == execution_key("order-1")
                            for l in (Path(self.tmp.name) / "trades.jsonl").read_text().splitlines()))
        logged = [json.loads(l) for l in (Path(self.tmp.name) / "trades.jsonl").read_text().splitlines()]
        opt_ev = next(e["evidence"] for e in logged if e["kind"] == "order" and e["type"] == "limit")
        self.assertEqual((opt_ev["bid"], opt_ev["ask"], opt_ev["mid"]), (4.0, 4.2, 4.1))
        self.assertAlmostEqual(opt_ev["spread_pct_of_mid"], 0.0488, places=4)
        whys = {e["symbol"]: e.get("why", "") for e in logged if e["kind"] in ("order", "close")}
        self.assertIn("达到止盈线", whys["UP2261001C00010000"])
        self.assertTrue(whys["DOWN"].startswith("移出目标：跌破"))
        self.assertTrue(all(w for w in whys.values()), whys)
        close_ev = next(e["evidence"] for e in logged if e["kind"] == "close" and e["symbol"].startswith("UP2261"))
        self.assertEqual(close_ev["unrealized_plpc"], "0.9")

        # Second run the same day must not rebalance again.
        c2 = FakeClient(self.closes)
        Engine(c2, cfg(stocks={"rsi_max": 101}, options={"enabled": False}), self.j).run(today=TODAY)
        self.assertEqual(c2.orders, [])

    def test_paused_options_buy_nothing_but_what_is_held_still_leaves_by_the_rules(self):
        # 12-27 (daily experiment 23): the main account's option sleeve stops buying; exits, stock and all else go on
        held = {"symbol": "UP2261001C00010000", "asset_class": "us_option", "qty": "2", "avg_entry_price": "1",
                "current_price": "1.9", "unrealized_plpc": "0.9"}
        bought = {}
        for on in (True, False):
            with tempfile.TemporaryDirectory() as d:
                c = FakeClient(self.closes, positions=[held])
                Engine(c, cfg(stocks={"rsi_max": 101}, options={"enabled": on, **({} if on else {"paused_since": "2026-12-28"})}), Journal(Path(d))).run(today=TODAY)
                bought[on] = [o["symbol"] for o in c.orders if o["type"] == "limit" and len(o["symbol"]) > 12]
                self.assertIn(held["symbol"], c.closed)                                  # +90%: past the take-profit either way
                self.assertTrue([o for o in c.orders if o["type"] == "market"])          # the stock half does not notice
        self.assertTrue(bought[True])
        self.assertEqual(bought[False], [])

    def test_a_sale_stuck_behind_a_pending_stop_cancel_holds_the_buys_and_retries(self):
        # 2026-10-08: SPY's and MSFT's stops were still "pending_cancel" at 9:30, so the sale and the trim
        # were skipped while the buys went out -- the account ended about $10k on margin
        from hero import stops
        held = {"symbol": "DOWN", "asset_class": "us_equity", "qty": "50", "avg_entry_price": "100",
                "current_price": "100", "market_value": "5000"}
        stop = {"id": "s1", "symbol": "DOWN", "qty": "50", "side": "sell", "type": "stop", "status": "new",
                "client_order_id": stops.PREFIX + "abc", "submitted_at": "2026-10-01T14:00:00Z"}
        conf = cfg(stocks={"rsi_max": 101}, options={"enabled": False})
        c = FakeClient(self.closes, positions=[held], open_orders=[stop])
        c.cancel_result = "pending_cancel"
        Engine(c, conf, self.j).run(today=TODAY)
        self.assertEqual((c.closed, [o for o in c.orders if o["type"] == "market"]), ([], []))  # no sale, and no buys
        self.assertNotIn("last_rebalance", self.j.state())                                     # the next cycle retries
        logged = (Path(self.tmp.name) / "trades.jsonl").read_text()
        self.assertIn("rebalance_deferred", logged)
        c2 = FakeClient(self.closes, positions=[held], open_orders=[stop])                     # the cancel went through
        Engine(c2, conf, self.j).run(today=TODAY)
        self.assertIn("DOWN", c2.closed)
        self.assertTrue([o for o in c2.orders if o["type"] == "market" and o["side"] == "buy"])
        self.assertEqual(self.j.state()["last_rebalance"], TODAY.isoformat())

    def test_all_stops_in_the_way_are_cancelled_in_one_go_before_the_first_sale(self):
        # 2026-12-31: SPY opened under its 200-day line and five positions had to shrink. Their stops were
        # cancelled one after another, 5 s each, none had cleared, and everything moved to the next round.
        from hero import stops
        names = ("DOWN", "OLD")
        held = [{"symbol": s, "asset_class": "us_equity", "qty": "50", "avg_entry_price": "100",
                 "current_price": "100", "market_value": "5000"} for s in names]
        rest = [{"id": f"stop-{s}", "symbol": s, "qty": "50", "side": "sell", "type": "stop", "status": "new",
                 "client_order_id": stops.PREFIX + s, "submitted_at": "2026-10-01T14:00:00Z"} for s in names]
        conf = cfg(stocks={"rsi_max": 101}, options={"enabled": False})
        conf["universe"].append("OLD")
        closes = {**self.closes, "OLD": self.closes["DOWN"]}

        def run(**attrs):
            with tempfile.TemporaryDirectory() as d:
                c = FakeClient(closes, positions=held, open_orders=rest)
                for k, v in attrs.items():
                    setattr(c, k, v)
                j = Journal(Path(d))
                Engine(c, conf, j).run(today=TODAY)
                return c, j.state(), [json.loads(l) for l in (Path(d) / "trades.jsonl").read_text().splitlines()]

        c, state, log = run()
        self.assertEqual([sorted(b) for b in c.batches], [["stop-DOWN", "stop-OLD"]])  # one request for both
        self.assertEqual(sorted(c.closed), ["DOWN", "OLD"])                            # sold in this same round
        self.assertEqual(sorted(c.cancelled), ["stop-DOWN", "stop-OLD"])               # and cancelled only once
        acks = [e for e in log if e["kind"] == "cancel_ack"]
        self.assertEqual([(e["status"], "waited_s" in e) for e in acks], [("canceled", True)] * 2)
        self.assertEqual(state["last_rebalance"], TODAY.isoformat())

        c, state, log = run(slow_cancels=("stop-OLD",))  # one is still pending: that one waits, and so do the buys
        self.assertEqual(c.closed, ["DOWN"])
        self.assertFalse([o for o in c.orders if o["type"] == "market" and o["side"] == "buy"])
        self.assertEqual([e["symbols"] for e in log if e["kind"] == "rebalance_deferred"], [["OLD"]])
        self.assertNotIn("last_rebalance", state)

        def broken(oids, wait_s=0):
            raise AlpacaError("503")
        c, state, log = run(cancel_orders=broken)  # no answer at all: nothing is sold on top of a live stop
        self.assertEqual((c.closed, [o for o in c.orders if o["type"] == "market"]), ([], []))
        self.assertTrue(all(e["status"].startswith("error") for e in log if e["kind"] == "cancel_ack"))
        self.assertNotIn("last_rebalance", state)

    def test_macro_cut_is_applied_and_explained(self):
        flat = [100.0] * 400
        stress = {"TLT": flat[:-20] + [100 - i * 0.4 for i in range(20)],
                  "USO": flat[:-20] + [100 + i for i in range(20)], "VIXY": flat, "UUP": flat}
        c = FakeClient({**self.closes, **stress})
        Engine(c, cfg(stocks={"rsi_max": 101, "macro_scale": 0.5}), self.j).run(today=TODAY)
        logged = [json.loads(l) for l in (Path(self.tmp.name) / "trades.jsonl").read_text().splitlines()]
        t = next(e for e in logged if e["kind"] == "targets")
        self.assertTrue(t["macro_risk_off"] and t["macro_applied"])
        self.assertNotIn("TLT", t["weights"])  # gauges are never traded
        buys = [e for e in logged if e["kind"] == "order" and e.get("reason") == "rebalance"]
        self.assertTrue(buys and all("宏观警报 2/4" in e["why"] for e in buys))

    def test_daily_loss_halt_blocks_buys(self):
        c = FakeClient(self.closes, equity=95_000, last_equity=100_000)
        Engine(c, cfg(stocks={"rsi_max": 101}), self.j).run(today=TODAY)
        self.assertFalse([o for o in c.orders if o["side"] == "buy"])

    def test_dry_run_sends_nothing(self):
        c = FakeClient(self.closes)
        Engine(c, cfg(stocks={"rsi_max": 101}), self.j, dry_run=True).run(today=TODAY)
        self.assertEqual(c.orders, [])
        self.assertIn('"dry_run": true', (Path(self.tmp.name) / "trades.jsonl").read_text())
        self.assertEqual(self.j.state(), {})

    def test_bear_regime_buys_index_put(self):
        self.closes["SPY"] = series(-0.002, seed=6)
        c = FakeClient(self.closes)
        Engine(c, cfg(stocks={"rsi_max": 101}), self.j).run(today=TODAY)
        puts = [o for o in c.orders if o["type"] == "limit"]
        self.assertEqual(len(puts), 1)
        self.assertTrue(puts[0]["symbol"].startswith("SPY") and puts[0]["symbol"][-9] == "P")


class Evolution(unittest.TestCase):
    def test_backtest_and_evolve(self):
        raw = {"SPY": bars(series(0.0005, 700, 7)), "UP1": bars(series(0.001, 700, 8)),
               "UP2": bars(series(0.0008, 700, 9)), "DOWN": bars(series(-0.001, 700, 10))}
        dates, closes = backtest.align(raw, "SPY")
        self.assertEqual(len(dates), 700)
        c = cfg()
        # the live grid is 648 combos (~30 s here); two values per knob keeps the test quick
        small = {k: v[:2] for k, v in evolve.GRID.items()}
        self.assertEqual(set(small), {"momentum_lookback", "trend_sma", "top_n", "rsi_applies_to_holdings",
                                      "macro_scale", "rank_buffer", "group_cap"})
        with unittest.mock.patch.object(evolve, "GRID", small):
            new, report = evolve.evolve(c, closes, [100, 110], TODAY)
            self.assertIn("decision:", report)
            self.assertIn("+10.00%", report)
            self.assertIn(new["generation"], (0, 1))
            self.assertNotIn("None ->", report)          # a config without rank_buffer / group_cap trades like 0
            mc = {"TLT": series(0, 700, 11), "USO": series(0, 700, 12), "VIXY": series(0, 700, 13), "UUP": series(0, 700, 14)}
            new, report = evolve.evolve(c, closes, [], TODAY, mc)
        self.assertIn(new["stocks"]["macro_scale"], (1.0, 0.5))
        self.assertIn(new["stocks"].get("group_cap", 0), (0, 2))

    def test_stock_search_reports_only(self):
        """12-13 (research/2026-12-13-evolve-replay.md): the stock half searches and reports; the live set stays,
        and the set the old rule would be holding is carried along as a shadow."""
        self.assertFalse(evolve.AUTO_ADOPT_STOCKS)
        small = {k: v[:2] for k, v in evolve.GRID.items()}
        closes = {"SPY": [100.0] * 400}

        def fake(closes, p, cfg, n, macro_closes=None):      # the score is a plain function of the knobs
            sc = 0.1 * p["top_n"] + (0.3 if p["rank_buffer"] else 0.0) - 0.001 * p["momentum_lookback"]
            run = {"sharpe": sc, "max_drawdown": -0.1}
            return {"train": run, "val": run, "score": sc}

        with unittest.mock.patch.object(evolve, "GRID", small), unittest.mock.patch.object(evolve, "evaluate", fake):
            c = cfg()
            c["stocks"].update({"momentum_lookback": 126, "trend_sma": 50, "top_n": 3, "rsi_applies_to_holdings": True,
                                "macro_scale": 1.0, "rank_buffer": 0, "group_cap": 0})
            new, report = evolve.evolve(c, closes, [], TODAY)
            self.assertEqual(new["stocks"], c["stocks"])                 # the live set is not touched
            self.assertEqual(new["generation"], c["generation"])
            self.assertIn("- decision: keep\n", report)
            self.assertIn("report-only", report)
            self.assertIn("holding the live set; it would ADOPT", report)
            sh = new["evolve_shadow"]
            self.assertEqual(sh["since"], TODAY.isoformat())
            self.assertEqual((sh["stocks"]["momentum_lookback"], sh["stocks"]["top_n"], sh["stocks"]["rank_buffer"]), (63, 5, 4))
            self.assertEqual(sh["path"], [[TODAY.isoformat(), sh["stocks"]]])
            self.assertNotIn("evolve_shadow", c)                         # the input config is not mutated
            # the rule as it ran through 12-12 makes exactly the move the shadow recorded
            with unittest.mock.patch.object(evolve, "AUTO_ADOPT_STOCKS", True):
                old, old_report = evolve.evolve(c, closes, [], TODAY)
            self.assertIn("- decision: ADOPT\n", old_report)
            self.assertNotIn("report-only", old_report)
            self.assertNotIn("evolve_shadow", old)
            self.assertEqual(old["generation"], c["generation"] + 1)
            self.assertEqual({k: old["stocks"][k] for k in small}, sh["stocks"])
            # 2027-01-01: prices that stopped more than three sessions ago move neither, whatever the scores say
            stale, _ = evolve.evolve(c, closes, [], TODAY, old_data=True)
            self.assertEqual((stale["stocks"], stale["evolve_shadow"]["stocks"]["top_n"], stale["evolve_shadow"]["path"]), (c["stocks"], 3, []))
            with unittest.mock.patch.object(evolve, "AUTO_ADOPT_STOCKS", True):
                self.assertEqual(evolve.evolve(c, closes, [], TODAY, old_data=True)[0]["stocks"], c["stocks"])
            # the week after: the shadow starts from its own set (already the best, so it keeps), the live set stays
            new2, report2 = evolve.evolve(new, closes, [], TODAY)
            self.assertEqual(new2["stocks"], c["stocks"])
            self.assertEqual(new2["evolve_shadow"], sh)
            self.assertIn("(1 switches): holding {", report2)
            self.assertIn("it would keep", report2)
            self.assertIn("- decision: keep\n", report2)
            # a move smaller than the gate is no move, for the shadow as for the live set
            near = dict(sh["stocks"], rank_buffer=0, top_n=5, momentum_lookback=63)     # 0.437 against the best 0.737
            with unittest.mock.patch.object(evolve, "MIN_IMPROVEMENT", 0.5):
                new3, report3 = evolve.evolve({**new, "evolve_shadow": {"since": "2026-12-12", "stocks": near, "path": []}},
                                              closes, [], TODAY)
            self.assertEqual(new3["evolve_shadow"], {"since": "2026-12-12", "stocks": near, "path": []})
            self.assertIn("since 2026-12-12 (0 switches)", report3)
            self.assertIn("it would keep", report3)

    def test_evolve_options_gate(self):
        c = cfg()
        c["options"] = {"enabled": True, "allocation": 0.1, "max_positions": 3, "min_dte": 30, "max_dte": 60,
                        "target_delta": 0.5, "take_profit": 0.6, "stop_loss": -0.4, "exit_dte": 7, "earnings_guard": True}
        cur = {"params": {"target_delta": 0.5, "dte": (30, 60), "take_profit": 0.6, "stop_loss": -0.4, "exit_dte": 7,
                          "allocation": 0.1}, "score": 0.27, "val": 0.27, "val_trades": 40, "opt_pnl": -11371}
        best = {"params": {"target_delta": 0.7, "dte": (60, 120), "take_profit": 0.4, "stop_loss": -0.6, "exit_dte": 7,
                           "allocation": 0.05}, "score": 1.54, "val": 1.9, "val_trades": 22, "opt_pnl": 15504}
        # since 12-27 the options half reports only: a verdict to switch changes nothing and is written down
        self.assertFalse(evolve.AUTO_ADOPT_OPTIONS)
        new, report = evolve.evolve_options(c, {"current": cur, "best": best, "would_adopt": True})
        self.assertEqual(new, c)
        self.assertIn("options decision: keep; report-only since 2026-12-27, the old rule would ADOPT", report)
        _, report = evolve.evolve_options(c, {"current": cur, "best": best, "would_adopt": False,
                                              "paused": {"since": "2026-12-28", "closed": 21, "total": 900.0, "without_best3": -40.0, "met": False}})
        self.assertIn("the old rule would keep\n", report)
        self.assertIn("- options entries paused since 2026-12-28: on paper 21 closed, +900, without the best three -40; the line to start again is not met", report)
        # the rule as it ran until then
        with unittest.mock.patch.object(evolve, "AUTO_ADOPT_OPTIONS", True):
            new, report = evolve.evolve_options(c, {"current": cur, "best": best, "would_adopt": False})
            self.assertEqual(new, c)                                       # keep: nothing changes
            self.assertIn("options decision: keep", report)
            self.assertIn("needs >= 20 validation trades", report)
            self.assertIn("'dte': '[30, 60] -> [60, 120]'", report)
            new, report = evolve.evolve_options(c, {"current": cur, "best": best, "would_adopt": True})
            self.assertIn("options decision: ADOPT", report)
            self.assertEqual(new["generation"], c["generation"] + 1)
            o = new["options"]
            self.assertEqual((o["min_dte"], o["max_dte"], o["target_delta"], o["take_profit"], o["stop_loss"],
                              o["exit_dte"], o["allocation"]), (60, 120, 0.7, 0.4, -0.6, 7, 0.05))
            self.assertEqual((o["max_positions"], o["earnings_guard"], o["enabled"]), (3, True, True))  # untouched
            self.assertEqual(c["options"]["min_dte"], 30)                   # the input config is not mutated
            # a JSON round trip turns the dte tuple into a list: the same verdict, no spurious "changed"
            same = {**best, "params": {**cur["params"], "dte": [30, 60]}}
            _, report = evolve.evolve_options(c, {"current": cur, "best": same, "would_adopt": False})
            self.assertIn("options decision: keep\n", report)
            self.assertNotIn("->", report)

    def test_briefing_accuracy_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "scores.csv"
            self.assertEqual(evolve.briefing_accuracy(path), "")
            path.write_text("date,kind,prediction,result,source\n"
                            "2026-10-02,prediction,SPY 0%..+1%,hit,cnbc\n"
                            "2026-10-02,prediction,10y > 5.20%,miss,cnbc\n"
                            "2026-10-02,direction,bullish,hit,cnbc\n"
                            "2026-10-05,prediction,VIX < 20,na,\n")
            line = evolve.briefing_accuracy(path)
            # 11-15: the same call scored on what came after the open (the gap is not the briefing's doing)
            with open(path, "a") as f:
                f.write("2026-10-02,direction_oc,bullish,miss,yahoo\n2026-10-05,direction_oc,bearish,hit,yahoo\n")
            line2 = evolve.briefing_accuracy(path)
        self.assertIn("2 days", line)
        self.assertIn("predictions 1/2 (50%)", line)
        self.assertIn("predictions unverifiable 1", line)
        self.assertIn("bias vs SPY 1/1 (100%)", line)
        self.assertIn("bias vs SPY 1/1 (100%)", line2)
        self.assertIn("bias after the open 1/2 (50%)", line2)
        self.assertNotIn("after the open", line)                      # no such rows yet: the line reads as before

    def test_the_call_that_replaced_the_bias_is_counted(self):
        # 11-16: "will SPY end the day on the other side of its open from the gap"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "scores.csv"
            path.write_text("date,kind,prediction,result,source\n"
                            "2026-11-16,against_gap,gap down: yes,hit,yahoo\n"
                            "2026-11-17,against_gap,gap up: no,miss,yahoo\n"
                            "2026-11-17,against_gap,flat open,na,yahoo\n")
            line = evolve.briefing_accuracy(path)
        self.assertIn("against the gap 1/2 (50%)", line)
        self.assertIn("against the gap unverifiable 1", line)
        self.assertNotIn("bias vs SPY", line)


class Dashboard(unittest.TestCase):
    def test_render_skips_dry_runs_and_escapes(self):
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d))
            j.event("order", symbol="AAPL", side="buy", qty="1", dry_run=True)
            j.event("order", symbol="NVDA", side="buy", qty="2", dry_run=False, reason="</script>")
            j.equity("2026-10-01", 100_000, 50_000, 0, 570.0)
            j.snapshot({"account": {"equity": "100000"}, "positions": [], "open_orders": []})
            data = dashboard.collect(Path(d), cfg())
            self.assertEqual([e["symbol"] for e in data["events"]], ["NVDA"])
            self.assertEqual(data["equity"][0]["benchmark"], "570.00")
            html = dashboard.render(data)
            self.assertNotIn("/*__DATA__*/null", html)
            self.assertNotIn("</script>\"", html)
            self.assertIsNone(data["review"])
            (Path(d) / "reviews").mkdir()
            (Path(d) / "reviews" / "2026-10-01.md").write_text(
                "# 盘后复盘 2026-10-01（Claude）\n\n## 要点（规则自动生成）\n- 今日 +1.00%\n\n# Facts\n- buy 1 X\n\n## AI 分析\nok\n")
            r = dashboard.collect(Path(d), cfg())["review"]
            self.assertEqual((r["date"], r["points"], r["has_ai"]), ("2026-10-01", ["今日 +1.00%"], True))


    def test_ledger_page_carries_the_reconciliation_with_the_account(self):
        # 11-09: the ledger table summed to $46,303 while the account was $61,467; the page now says where the rest is
        book = {"topups": -9020.0, "sleeves": {
            "a-1000": {"start": 1000, "cash": 1000.0, "round": 2, "heroes": 1, "zeros": 0, "open": [], "closed": [
                {"tid": "w", "sym": "SPY261105P00757000", "qty": 10, "paid": 500.0, "proceeds": 10000.0, "ret": 19.0}],
                "rounds": [{"round": 1, "end": "hero", "cash": 10500.0}]},
            "a-500": {"start": 500, "cash": 500.0, "round": 2, "heroes": 0, "zeros": 1, "open": [], "closed": [
                {"tid": "l", "sym": "SPY261104C00771000", "qty": 4, "paid": 480.0, "proceeds": 0.0, "ret": -1.0}],
                "rounds": [{"round": 1, "end": "zero", "cash": 20.0}]}}}
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d))
            j.equity("2026-10-08", 2_000, 2_000, 0, 600.0)
            j.snapshot({"account": {"equity": "11020", "cash": "11020"}, "positions": [], "open_orders": []})
            self.assertIsNone(dashboard.collect(Path(d), cfg())["reconcile"])            # no ledgers: nothing to say
            (Path(d) / "sleeves.json").write_text(json.dumps(book))
            data = dashboard.collect(Path(d), cfg())
            rec = data["reconcile"]
            self.assertEqual((rec["at_cost"], rec["equity"], rec["pool"], rec["unassigned"], rec["back"], rec["refills"]),
                             (1500.0, 11020.0, 9520.0, 500.0, 9500.0, 480.0))
            self.assertEqual((rec["life"], rec["life_total"], rec["other"]), ({"a-1000": 9500.0, "a-500": -480.0}, 9020.0, 0.0))
            self.assertIn("公共资金 $9,520", rec["html"])
            html = dashboard.render(data)
            self.assertIn('"pool":9520.0', html)                                          # the figures reach the page
            self.assertIn('["历轮累计", 1]', html)                                         # ...and the table has the column

    def test_rehearsal_shows_simulated_events_once_a_day(self):
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d))
            for _ in range(3):
                j.event("order", symbol="SPY261005C00777000", side="buy", qty="35", reason="zdte", dry_run=True)
            (Path(d) / "zdte.json").write_text('{"phase": "zero_dte", "sim_cash": 255.0, "history": []}')
            c = {**cfg(), "live_from": "2026-10-08", "launch_approved": False}
            data = dashboard.collect(Path(d), c)
            self.assertTrue(data["rehearsal"])
            self.assertEqual(len(data["events"]), 1)
            self.assertEqual(data["zdte"]["sim_cash"], 255.0)
            self.assertEqual(dashboard.collect(Path(d), {**c, "launch_approved": True})["events"], [])


class OptionMarks(unittest.TestCase):
    """10-15 / 10-20 / 10-27: the broker's after-close mark on a held option was impossible."""
    SYM = "XLE261113C00066500"

    def test_fair_mark(self):
        from hero.strategies import options as o
        pos = {"symbol": self.SYM, "qty": "16", "avg_entry_price": "2", "current_price": "1.18"}
        quote = {"latestQuote": {"bp": 2.55, "ap": 2.65}}
        self.assertEqual(o.fair_mark(pos, quote, 68.0), (2.6, "mid"))          # outside the bid/ask
        self.assertEqual(o.fair_mark(pos, None, 68.0), (1.5, "intrinsic"))     # below intrinsic, no quote
        self.assertEqual(o.fair_mark({**pos, "current_price": "2.6"}, quote, 68.0), (2.6, "broker"))
        self.assertEqual(o.fair_mark({**pos, "current_price": "2.6"}, None, None), (2.6, "broker"))
        put = {**pos, "symbol": "SPY261113P00770000", "current_price": "0"}
        self.assertEqual(o.fair_mark(put, None, 760.0), (10.0, "intrinsic"))
        r = o.remark(pos, 2.6)
        self.assertEqual((r["current_price"], r["unrealized_pl"], r["unrealized_plpc"]), ("2.6", "960.0", "0.3"))

    def test_bad_mark_does_not_stop_out(self):
        closes = {"SPY": series(0.001, seed=5), "XLE": series(0.001, seed=7)}

        class Quoted(FakeClient):
            quote = (2.55, 2.65)

            def option_snapshots(self, symbols):
                return {s: {"latestQuote": {"bp": self.quote[0], "ap": self.quote[1]}} for s in symbols}

            def stock_snapshots(self, symbols):
                return {s: {"latestTrade": {"p": 68.0}} for s in symbols}

        pos = {"symbol": self.SYM, "asset_class": "us_option", "qty": "16", "avg_entry_price": "2",
               "current_price": "1.18", "unrealized_plpc": "-0.41"}
        conf = cfg(options={"stop_loss": -0.4, "take_profit": 0.6, "exit_dte": 1})
        conf["universe"] = ["SPY", "XLE"]
        with tempfile.TemporaryDirectory() as d:
            c = Quoted(closes, positions=[pos])
            Engine(c, conf, Journal(Path(d))).run(today=TODAY)
            self.assertNotIn(self.SYM, c.closed)  # the live quote says 2.60 (+30%): not a stop
            events = [json.loads(l) for l in (Path(d) / "trades.jsonl").read_text().splitlines()]
            self.assertTrue(any(e["kind"] == "option_mark" and e.get("source") == "mid" for e in events))
        with tempfile.TemporaryDirectory() as d:
            c = Quoted(closes, positions=[pos])
            c.quote = (1.1, 1.2)  # the quote agrees with the mark, and it is under intrinsic: 1.50 is -25%
            Engine(c, conf, Journal(Path(d))).run(today=TODAY)
            self.assertNotIn(self.SYM, c.closed)
        with tempfile.TemporaryDirectory() as d:
            c = Quoted(closes, positions=[{**pos, "current_price": "1.10"}])
            c.quote = (1.05, 1.15)
            c.stock_snapshots = lambda symbols: {s: {"latestTrade": {"p": 66.0}} for s in symbols}
            Engine(c, conf, Journal(Path(d))).run(today=TODAY)
            self.assertIn(self.SYM, c.closed)  # a real -45%: the stop still fires

    def test_stop_waits_for_a_quote_that_agrees(self):
        """12-21: XLY 114C marked 6.40 all session, 4.10 after the close with XLY unchanged; entry 7.00, stop -30%."""
        from hero.strategies import options as o
        p = {"stop_loss": -0.3}
        pos = {"symbol": "XLY270219C00114000", "avg_entry_price": "7", "current_price": "4.1"}
        self.assertEqual(o.quote({"latestQuote": {"bp": 6.3, "ap": 6.5}}), {"bid": 6.3, "ask": 6.5, "mid": 6.4})
        self.assertIsNone(o.quote({"latestQuote": {"bp": 4.0, "ap": 8.0}})["mid"])     # wider than half its mid
        self.assertIsNone(o.quote({"latestQuote": {"ap": 8.0}})["mid"])                # one-sided
        self.assertIsNone(o.quote(None)["mid"])
        self.assertFalse(o.stop_confirmed(pos, o.quote({"latestQuote": {"bp": 6.3, "ap": 6.5}}), p))   # -9%
        self.assertFalse(o.stop_confirmed(pos, o.quote({"latestQuote": {"bp": 4.0, "ap": 8.0}}), p))   # no usable mid
        self.assertFalse(o.stop_confirmed(pos, None, p))
        self.assertTrue(o.stop_confirmed(pos, o.quote({"latestQuote": {"bp": 4.7, "ap": 5.1}}), p))    # 4.90 = -30%
        closes = {"SPY": series(0.001, seed=5), "XLY": series(0.001, seed=7)}

        class Quoted(FakeClient):
            quote = (4.0, 8.0)

            def option_snapshots(self, symbols):
                return {s: {"latestQuote": {"bp": self.quote[0], "ap": self.quote[1]}} for s in symbols}

            def stock_snapshots(self, symbols):
                return {s: {"latestTrade": {"p": 117.5}} for s in symbols}

        held = {**pos, "asset_class": "us_option", "qty": "2", "unrealized_plpc": "-0.414"}

        def run(quote, **options):
            conf = cfg(options={"stop_loss": -0.3, "take_profit": 1.0, "exit_dte": 1, **options})
            conf["universe"] = ["SPY", "XLY"]
            with tempfile.TemporaryDirectory() as d:
                c = Quoted(closes, positions=[held])
                c.quote = quote
                Engine(c, conf, Journal(Path(d))).run(today=TODAY)
                events = [json.loads(l) for l in (Path(d) / "trades.jsonl").read_text().splitlines()]
                return held["symbol"] in c.closed, [e for e in events if e["kind"] == "option_stop_wait"]

        sold, waits = run((4.0, 8.0), stop_needs_quote=True)        # the open: a quote too wide to trust
        self.assertFalse(sold)
        self.assertEqual((len(waits), waits[0]["mid"], waits[0]["bid"], waits[0]["ask"]), (1, None, 4.0, 8.0))
        sold, waits = run((4.0, 5.9), stop_needs_quote=True)        # usable quote, mid 4.95 = -29%: not yet
        self.assertFalse(sold)
        self.assertEqual(waits[0]["mid"], 4.95)
        sold, waits = run((3.9, 4.3), stop_needs_quote=True)        # the quote agrees: -41%
        self.assertTrue(sold)
        self.assertEqual(waits, [])
        sold, waits = run((4.0, 8.0), stop_needs_quote=False)       # switch off: the old rule sells on the mark
        self.assertTrue(sold)
        self.assertEqual(waits, [])

    def test_review_flags_bad_mark(self):
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d))
            j.equity("2026-10-01", 100_000, 50_000, 0, 500.0)
            j.equity("2026-10-02", 101_000, 50_000, 0, 505.0)
            pos = {"symbol": self.SYM, "asset_class": "us_option", "qty": "16", "avg_entry_price": "2",
                   "current_price": "1.18", "market_value": "1888", "unrealized_pl": "-1312",
                   "unrealized_plpc": "-0.41", "fair_price": 2.6, "mark_source": "mid"}
            j.snapshot({"account": {"equity": "101000", "last_equity": "100000", "cash": "0"},
                        "positions": [pos], "open_orders": []})
            text = review.report(Path(d), cfg(), "2026-10-02")
            self.assertIn("期权估值可疑", text)
            self.assertIn("少算了 $2,272", text)


class AlpacaErrorRedaction(unittest.TestCase):
    def test_ids_scrubbed(self):
        e = AlpacaError('DELETE https://x/v2/orders/6a1b2c3d-1623-47fc-8139-97d6feb1982a -> 403: '
                        '{"existing_order_id":"0f0e0d0c-aaaa-4bbb-8ccc-123456789abc","account":"PA3XYZ12345"}', 403)
        self.assertNotIn("6a1b2c3d", str(e))
        self.assertNotIn("0f0e0d0c", str(e))
        self.assertNotIn("PA3XYZ12345", str(e))
        self.assertEqual(e.status, 403)


class Review(unittest.TestCase):
    def test_facts(self):
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d))
            j.equity("2026-10-01", 100_000, 50_000, 0, 500.0)
            j.equity("2026-10-02", 101_000, 50_000, 0, 505.0)
            (Path(d) / "trades.jsonl").write_text(json.dumps(
                {"ts": "2026-10-02T15:00:00+00:00", "kind": "order", "symbol": "NVDA261120C00235000", "side": "buy",
                 "qty": "2", "type": "limit", "limit_price": "11.40", "reason": "call on NVDA", "dry_run": False}) + "\n")
            from hero.journal import execution_key
            with open(Path(d) / "trades.jsonl") as f:
                lines = f.read().splitlines()
            ev = json.loads(lines[0]); ev["order_key"] = execution_key("o1")
            (Path(d) / "trades.jsonl").write_text(json.dumps(ev) + "\n")
            j.record_fills([{"id": "a1", "order_id": "o1", "transaction_time": "2026-10-02T15:01:00Z",
                             "symbol": "NVDA261120C00235000", "side": "buy", "qty": "2", "price": "11.35"}])
            text = review.facts(Path(d), cfg(), "2026-10-02")
            self.assertIn("→ filled 2 @ 11.35", text)
            self.assertIsNone(review.facts(Path(d), cfg(), "2026-10-03"))
            self.assertIn("| Day | +1.00% ($1,000) | +1.00% |", text)
            self.assertIn("buy 2 NVDA 11/20 call 235 @ 11.40 (call on NVDA)", text)

    def test_unkeyed_order_error(self):
        # Sleeve order errors carry no intent_key; the review must skip them, not crash.
        with tempfile.TemporaryDirectory() as d:
            Journal(Path(d)).equity("2026-10-12", 50_000, 50_000, 0, 600.0)
            (Path(d) / "trades.jsonl").write_text(json.dumps(
                {"ts": "2026-10-12T19:30:56+00:00", "kind": "order_error", "reason": "sleeve",
                 "symbol": "INTC261012C00103000", "error": "403 no available quote"}) + "\n")
            self.assertEqual(review.decisions(Path(d), "2026-10-12"), [])


class Patrol(unittest.TestCase):
    def test_checks(self):
        from datetime import datetime, timezone
        now = datetime(2026, 10, 2, 16, 0, tzinfo=timezone.utc)
        snap = {"ts": "2026-10-02T15:00:00+00:00",
                "account": {"equity": "97000", "last_equity": "100000"},
                "positions": [{"symbol": "NVDA261120C00235000", "unrealized_plpc": "-0.4"},
                              {"symbol": "AAPL", "unrealized_plpc": "0.02"}],
                "open_orders": [{"symbol": "MSFT", "side": "buy", "status": "new", "submitted_at": "2026-10-02T13:30:00Z"}]}
        problems = patrol.check(snap, market_open=True, now=now)
        self.assertEqual(len(problems), 4)
        self.assertTrue(problems[0].startswith("快照已 60 分钟"))
        self.assertEqual(len(patrol.check(snap, market_open=False, now=now)), 3)
        self.assertEqual(patrol.check({"ts": "2026-10-02T15:55:00+00:00"}, True, now), [])
        self.assertTrue(patrol.check(None, True, now))

    def test_review_report(self):
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d))
            j.equity("2026-10-01", 100_000, 50_000, 0, 500.0)
            j.equity("2026-10-02", 101_000, 50_000, 0, 505.0)
            j.snapshot({"account": {"equity": "101000", "last_equity": "100000", "cash": "1"},
                        "positions": [{"symbol": "NVDA", "asset_class": "us_equity", "qty": "1", "avg_entry_price": "1",
                                       "current_price": "1", "market_value": "50000", "unrealized_pl": "900",
                                       "unrealized_plpc": "0.02"}],
                        "open_orders": []})
            text = review.report(Path(d), cfg(), "2026-10-02")
            self.assertIn("今日 +1.00%，SPY +1.00%，持平", text)
            self.assertIn("浮盈最多：NVDA", text)
            self.assertIn("科技相关持仓占 100%", text)
            self.assertIsNone(review.report(Path(d), cfg(), "2026-10-03"))


class Publication(unittest.TestCase):
    def test_experiment_book_and_broker_benchmark(self):
        from hero import review as rv
        row, prev = {"equity": "278.35", "cash": "278.35", "benchmark": "624.69"}, {"equity": "500", "cash": "500",
                                                                                   "benchmark": "632.05"}
        acct = {"equity": "50000", "last_equity": "50000", "cash": "50000"}
        # A $500 experiment inside a $50,000 paper account reads its own book, never the broker totals.
        eq, last, cash, basis = rv._equity({"attempt": {"start_capital": 500}}, acct, True, row, prev)
        self.assertEqual((eq, last, cash), (278.35, 500.0, 278.35))
        self.assertIn("experiment book", basis)
        self.assertEqual(rv._equity({}, acct, True, row, prev)[:2], (50000.0, 50000.0))  # main account: broker
        # The same setting on a book that is the whole account: the broker's close to close, not 15:50 to 15:50.
        acct = {"equity": "47337.46", "last_equity": "48588.70", "cash": "45342.46"}
        row, prev = {**row, "equity": "47032.46", "cash": "45342.46"}, {**prev, "equity": "48451.00"}
        eq, last, _, basis = rv._equity({"attempt": {"start_capital": 500}}, acct, True, row, prev)
        self.assertEqual((eq, last), (47337.46, 48588.70))
        self.assertIn("broker", basis)
        # Without that day's snapshot there is only the book's own row.
        self.assertEqual(rv._equity({"attempt": {"start_capital": 500}}, acct, False, row, prev)[:2], (47032.46, 48451.0))
        row, prev = {**row, "benchmark": "624.69"}, {**prev, "benchmark": "632.05"}
        cfg = {"regime_symbol": "SPY"}
        snap = {"benchmark": {"symbol": "SPY", "date": "2026-10-07", "close": 777.1, "prev_close": 779.09}}
        self.assertEqual(rv._bench(cfg, "2026-10-07", snap, row, prev)[:2], (777.1, 779.09))
        # Another day's quote, or another symbol, falls back to the journal column.
        self.assertEqual(rv._bench(cfg, "2026-10-08", snap, row, prev)[:2], (624.69, 632.05))
        self.assertEqual(rv._bench({"regime_symbol": "SMH"}, "2026-10-07", snap, row, prev)[:2], (624.69, 632.05))

        class Client:
            def stock_snapshots(self, symbols):
                return {"SPY": {"dailyBar": {"t": "2026-10-07T04:00:00Z", "c": 777.1}, "prevDailyBar": {"c": 779.09}}}

        class Broken:
            def stock_snapshots(self, symbols):
                raise RuntimeError("down")
        self.assertEqual(rv.benchmark_quote(Client(), "SPY"), snap["benchmark"])
        self.assertIsNone(rv.benchmark_quote(Broken(), "SPY"))

    def test_snapshot_drops_identifiers(self):
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d))
            j.snapshot({"account": {"equity": "1", "account_number": "PA123", "id": "uuid"},
                        "positions": [{"symbol": "AAPL", "asset_id": "x", "qty": "1"}],
                        "open_orders": [{"symbol": "AAPL", "id": "o1", "client_order_id": "c1", "status": "new"}]})
            text = (Path(d) / "snapshot.json").read_text()
            for secret in ("PA123", "uuid", "asset_id", "o1", "c1"):
                self.assertNotIn(secret, text)
            self.assertIn('"equity": "1"', text)

    def test_fills_dedupe_and_day(self):
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d))
            fill = {"id": "act-1", "order_id": "ord-9", "transaction_time": "2026-10-01T19:03:59Z", "symbol": "AAPL", "side": "buy",
                    "qty": "47", "price": "329.75", "type": "partial_fill", "cum_qty": "47", "leaves_qty": "1"}
            self.assertEqual(j.record_fills([fill]), 1)
            self.assertEqual(j.record_fills([{**fill, "price": "329.70"}]), 0)  # broker correction, same id
            self.assertEqual([f["price"] for f in j.fills("2026-10-01")], ["329.70"])
            self.assertEqual(j.fills("2026-10-02"), [])
            from hero.journal import execution_key
            self.assertEqual(j.fills("2026-10-01")[0]["order_key"], execution_key("ord-9"))
            self.assertNotIn("ord-9", (Path(d) / "fills.jsonl").read_text())
            self.assertNotIn("act-1", (Path(d) / "fills.jsonl").read_text())

    def test_final_only_after_close(self):
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d))
            j.equity("2026-10-01", 100_000, 50_000, 0, 500.0)
            (Path(d) / "snapshot.json").write_text(json.dumps({"ts": "2026-10-01T19:47:04+00:00"}))
            self.assertFalse(review.is_final(Path(d), "2026-10-01"))
            self.assertTrue(review.report(Path(d), cfg(), "2026-10-01").startswith("# 盘中预审"))
            self.assertEqual(review.export(Path(d), cfg(), "2026-10-01")["status"], "intraday_snapshot")
            (Path(d) / "snapshot.json").write_text(json.dumps({"ts": "2026-10-01T20:10:00+00:00"}))
            self.assertTrue(review.is_final(Path(d), "2026-10-01"))
            self.assertTrue(review.report(Path(d), cfg(), "2026-10-01").startswith("# 盘后复盘"))
            self.assertEqual(review.export(Path(d), cfg(), "2026-10-01")["status"], "post_market_review")


class OrderSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.j = Journal(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def events(self):
        return [json.loads(l) for l in (Path(self.tmp.name) / "trades.jsonl").read_text().splitlines()]

    def test_decision_is_journaled_before_a_failing_submit(self):
        class Boom(FakeClient):
            def submit_order(self, **o):
                raise TimeoutError("network down")
        eng = Engine(Boom({}), cfg(), self.j)
        with self.assertRaises(TimeoutError):
            eng._order("test", {"bid": 1.0}, symbol="AAPL", qty="1", side="buy", type="market", time_in_force="day")
        kinds = [e["kind"] for e in self.events()]
        self.assertEqual(kinds, ["order", "order_error"])
        self.assertEqual(self.events()[0]["evidence"], {"bid": 1.0})
        self.assertNotIn("client_order_id", self.events()[0])

    def test_close_is_linked_to_its_order(self):
        c = FakeClient({})
        Engine(c, cfg(), self.j)._close("AAPL", "dropped", {"current_price": "1"})
        from hero.journal import execution_key
        ack = self.events()[1]
        self.assertEqual((ack["kind"], ack["order_key"]), ("order_ack", execution_key("close-AAPL")))
        self.assertEqual(ack["intent_key"], self.events()[0]["intent_key"])

    def test_submit_retry_cannot_duplicate(self):
        class Resp:
            def __init__(self, code, body):
                self.status_code, self._body = code, body
                self.text = json.dumps(body)
                self.content = self.text.encode()
            def json(self):
                return self._body

        class Session:
            headers = {}
            def __init__(self):
                self.calls = []
            def request(self, method, url, timeout, **kw):
                self.calls.append((method, url))
                if method == "POST" and len(self.calls) == 1:
                    return Resp(502, {"message": "bad gateway"})  # order was accepted, response lost
                if method == "POST":
                    return Resp(422, {"message": "client_order_id must be unique"})
                return Resp(200, {"id": "orig", "status": "new"})

        import hero.alpaca as alpaca
        sess = Session()
        orig_sleep, alpaca.time.sleep = alpaca.time.sleep, lambda s: None
        try:
            placed = Alpaca(session=sess).submit_order(symbol="AAPL", qty="1", side="buy", type="market",
                                                       time_in_force="day")
        finally:
            alpaca.time.sleep = orig_sleep
        self.assertEqual(placed["id"], "orig")
        self.assertEqual([m for m, _ in sess.calls], ["POST", "POST", "GET"])
        self.assertIn("by_client_order_id", sess.calls[-1][1])

    def test_cancel_waits_for_final_state(self):
        class Resp:
            def __init__(self, code, body=None):
                self.status_code, self._b = code, body
                self.content = json.dumps(body).encode() if body is not None else b""
                self.text = self.content.decode()
            def json(self):
                return self._b

        class Session:
            headers = {}
            def __init__(self):
                self.gets = 0
            def request(self, method, url, timeout, **kw):
                if method == "DELETE":
                    return Resp(204)
                self.gets += 1
                return Resp(200, {"status": "pending_cancel" if self.gets < 3 else "canceled"})

        import hero.alpaca as alpaca
        orig, alpaca.time.sleep = alpaca.time.sleep, lambda s: None
        try:
            sess = Session()
            self.assertEqual(Alpaca(session=sess).cancel_order("o1"), "canceled")
            self.assertEqual(sess.gets, 3)

            class Many:
                """a clears on the second look, b fills first, c is refused, d never clears."""
                headers = {}
                def __init__(self):
                    self.calls, self.looks = [], 0
                def request(self, method, url, timeout, **kw):
                    oid = url.rsplit("/", 1)[-1]
                    self.calls.append((method, oid))
                    if method == "DELETE":
                        return Resp(422, {"message": "order is already filled"}) if oid == "c" else Resp(204)
                    if oid == "orders":
                        self.looks += 1
                        if self.looks == 1:
                            return Resp(200, [{"id": x} for x in ("a", "b", "d")])
                        return Resp(200, [{"id": "d"}])
                    return Resp(200, {"status": {"a": "canceled", "b": "filled"}[oid]})

            sess, clock = Many(), iter(range(0, 1000, 10))
            mono, alpaca.time.monotonic = alpaca.time.monotonic, lambda: next(clock)
            try:
                got = Alpaca(session=sess).cancel_orders(["a", "b", "c", "d"], wait_s=45)
            finally:
                alpaca.time.monotonic = mono
            self.assertEqual({k: v for k, v in got.items() if k != "c"},
                             {"a": "canceled", "b": "filled", "d": "pending_cancel"})
            self.assertTrue(got["c"].startswith("error"))
            self.assertEqual([m for m, _ in sess.calls[:4]], ["DELETE"] * 4)       # every request goes out first
            self.assertEqual(sess.calls.count(("GET", "orders")), sess.looks)
            self.assertLess(sess.looks, 7)                                          # and it stops at the deadline
        finally:
            alpaca.time.sleep = orig

    def test_close_position_is_not_retried(self):
        class Session:
            headers = {}
            calls = 0
            def request(self, method, url, timeout, **kw):
                Session.calls += 1
                return type("R", (), {"status_code": 503, "text": "down", "content": b"down"})()
        with self.assertRaises(AlpacaError):
            Alpaca(session=Session()).close_position("AAPL")
        self.assertEqual(Session.calls, 1)


class LiveConfig(unittest.TestCase):
    def test_live_config_has_every_fixture_key(self):
        live = json.loads((Path(__file__).resolve().parent.parent / "config" / "strategy.json").read_text())
        for section in ("stocks", "options", "risk"):
            self.assertEqual(set(CFG[section]), set(live[section]) - {"paused_since"}, section)
        self.assertIsInstance(live["generation"], int)
        # an option sleeve that is off says since when: the weekly search goes on and counts its paper trades from there
        self.assertTrue(live["options"]["enabled"] or date.fromisoformat(live["options"]["paused_since"]))

    def test_s500_config_is_complete_and_disjoint(self):
        root = Path(__file__).resolve().parent.parent
        s500 = json.loads((root / "config" / "s500.json").read_text())
        live = json.loads((root / "config" / "strategy.json").read_text())
        for section in ("stocks", "options", "risk"):
            self.assertLessEqual(set(CFG[section]), set(s500[section]), section)
        self.assertFalse(set(s500["universe"]) & set(live["universe"]))
        self.assertIn(s500["regime_symbol"], s500["universe"])
        self.assertTrue(s500["stocks"]["fractional"])
        self.assertEqual(s500["risk"]["stop_tif"], "day")
        self.assertIsInstance(s500["launch_approved"], bool)  # explicit; launch approved by the user on 2026-10-06
        self.assertTrue(s500["options"]["require_held"])


class Reasons(unittest.TestCase):
    def test_drop_reasons(self):
        p = {**CFG["stocks"], "rsi_max": 80, "top_n": 1}
        closes = {"UP1": series(0.002, seed=1), "UP2": series(0.0015, seed=2),
                  "HOT": [100.0 * 1.01 ** i for i in range(300)]}
        sc = mom.scores(closes, p)
        self.assertIn("RSI 100 过热", mom.why_dropped("HOT", sc["HOT"], p))
        # With RSI unconstrained both climbers are eligible; the steeper one ranks first.
        loose = {**p, "rsi_max": 101}
        sc2 = mom.scores({"HOT": closes["HOT"], "UP1": closes["UP1"]}, loose)
        self.assertEqual((sc2["HOT"]["rank"], sc2["UP1"]["rank"]), (1, 2))
        self.assertEqual(mom.why_dropped("UP1", sc2["UP1"], loose), "动量排名第 2，只持有前 1 名")
        self.assertTrue(mom.why_selected("HOT", sc2["HOT"], loose).startswith("动量排名第 1/1"))
        self.assertEqual(mom.why_dropped("GONE", None, p), "不在股票池或没有行情数据")


class ProtectiveStops(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.j = Journal(Path(self.tmp.name))
        self.closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}

    def tearDown(self):
        self.tmp.cleanup()

    def pos(self, sym, qty="10", entry="100", cur="105"):
        return {"symbol": sym, "asset_class": "us_equity", "qty": qty, "avg_entry_price": entry,
                "current_price": cur, "market_value": str(float(qty) * float(cur))}

    def stop_order(self, sym, qty, oid="s1"):
        return {"id": oid, "symbol": sym, "qty": qty, "side": "sell", "type": "stop", "status": "new",
                "client_order_id": stops.PREFIX + "abc", "submitted_at": "2026-10-01T14:00:00Z"}

    def run_engine(self, c, **over):
        conf = cfg(stocks={"rsi_max": 101}, options={"enabled": False}, **over)
        Engine(c, conf, self.j).run(today=TODAY)
        return c

    def test_places_gtc_stop_sized_to_volatility(self):
        c = self.run_engine(FakeClient(self.closes, positions=[self.pos("UP1")]))
        placed = [o for o in c.orders if o["type"] == "stop"]
        self.assertEqual(len(placed), 1)
        o = placed[0]
        self.assertEqual((o["symbol"], o["qty"], o["side"], o["time_in_force"]), ("UP1", "10", "sell", "gtc"))
        self.assertTrue(o["client_order_id"].startswith(stops.PREFIX))
        pct = 1 - float(o["stop_price"]) / 100  # below the entry (100), which is under the current price
        self.assertTrue(CFG["risk"]["stop_min_pct"] - 0.001 <= pct <= CFG["risk"]["stop_max_pct"] + 0.001, pct)

    def test_existing_matching_stop_is_kept_and_does_not_block_rebalance(self):
        # Held at its 20% target (68 x $294 of $100k), so there is no add-on buy to clear the stop for.
        c = FakeClient(self.closes, positions=[self.pos("UP1", qty="68", cur="294")],
                       open_orders=[self.stop_order("UP1", "68")])
        self.run_engine(c)
        self.assertFalse([o for o in c.orders if o["type"] == "stop"])
        self.assertFalse(getattr(c, "cancelled", []))
        # UP1 is held with a resting stop, yet the rebalance still sized it (stop is not "busy").
        targets = [json.loads(l) for l in (Path(self.tmp.name) / "trades.jsonl").read_text().splitlines()
                   if '"targets"' in l]
        self.assertIn("UP1", targets[0]["weights"])

    def test_quantity_change_replaces_stop(self):
        c = FakeClient(self.closes, positions=[self.pos("UP1", qty="68", cur="294")],
                       open_orders=[self.stop_order("UP1", "60")])
        self.run_engine(c)
        self.assertEqual(c.cancelled, ["s1"])
        self.assertEqual([o["qty"] for o in c.orders if o["type"] == "stop"], ["68"])

    def test_stop_replacement_waits_while_the_old_cancel_is_pending(self):
        # 2026-10-20 AAPL: tightening after a news alert cancelled the old stop and placed the new one at once; the
        # cancel was still pending, so the broker rejected the new stop ("insufficient qty ... held_for_orders").
        c = FakeClient(self.closes, positions=[self.pos("UP1", qty="68", cur="294")],
                       open_orders=[self.stop_order("UP1", "60")])
        c.cancel_result = "pending_cancel"
        self.run_engine(c)
        self.assertEqual(c.cancelled, ["s1"])
        self.assertFalse([o for o in c.orders if o["type"] == "stop"])                 # not this cycle
        self.assertIn("stop_deferred", (Path(self.tmp.name) / "trades.jsonl").read_text())

    def test_an_option_without_a_quote_is_offered_at_a_cent(self):
        # 2026-10-08 SPY 781C: three market closes in a row rejected for "no available quote"
        from hero.alpaca import AlpacaError
        sym = "SPY261008C00781000"
        c = FakeClient(self.closes, positions=[{**self.pos(sym, qty="13", cur="0"), "asset_class": "us_option"}])

        def no_quote(s):
            raise AlpacaError(f'DELETE https://x/v2/positions/{s} -> 403: {{"code":40310000,"message":"order has been '
                              'rejected due to no available quote for symbol. please reenter with a limit"}', 403)
        c.close_position = no_quote
        Engine(c, cfg(), self.j)._close(sym, "zdte_exit", why="末日期权 15:30 前平仓")
        self.assertEqual([(o["symbol"], o["qty"], o["type"], o["limit_price"]) for o in c.orders], [(sym, "13", "limit", "0.01")])
        log = (Path(self.tmp.name) / "trades.jsonl").read_text()
        self.assertIn("close_retry", log)
        self.assertNotIn("order_error", log)
        c.close_position = lambda s: (_ for _ in ()).throw(AlpacaError("DELETE x -> 403: insufficient buying power", 403))
        Engine(c, cfg(), self.j)._close("UP1", "dropped", why="x")                      # other rejections stay errors
        self.assertIn("order_error", (Path(self.tmp.name) / "trades.jsonl").read_text())

    def test_journal_never_writes_broker_ids_or_account_numbers(self):
        self.j.event("order_error", error='403: {"existing_order_id":"6a1b2c3d-1623-47fc-8139-97d6feb1982a",'
                                          '"related_orders":["0f0e0d0c-aaaa-4bbb-8ccc-123456789abc"],"account":"PA3XYZ12345"}',
                     symbol="PANW261023C00200000", nested={"ids": ["6a1b2c3d-1623-47fc-8139-97d6feb1982a"]})
        line = (Path(self.tmp.name) / "trades.jsonl").read_text()
        self.assertNotIn("6a1b2c3d", line)
        self.assertNotIn("0f0e0d0c", line)
        self.assertNotIn("PA3XYZ12345", line)
        self.assertIn("<id>", line)
        self.assertIn("<account>", line)
        self.assertIn("PANW261023C00200000", line)                                      # option symbols are kept

    def test_add_on_buy_cancels_the_stop_first(self):
        # 2026-10-19: an AAPL add-on buy was rejected as a potential wash trade because our GTC sell
        # stop was still resting. Cancel the stop, buy, and re-place the stop next cycle.
        c = self.run_engine(FakeClient(self.closes, positions=[self.pos("UP1")],
                                       open_orders=[self.stop_order("UP1", "10")]))
        self.assertEqual(c.cancelled, ["s1"])
        self.assertTrue([o for o in c.orders if o["symbol"] == "UP1" and o["side"] == "buy"])
        self.assertFalse([o for o in c.orders if o["type"] == "stop" and o["symbol"] == "UP1"])
        kinds = [json.loads(l)["kind"] for l in (Path(self.tmp.name) / "trades.jsonl").read_text().splitlines()
                 if '"UP1"' in l and '"targets"' not in l]
        self.assertLess(kinds.index("cancel"), kinds.index("order"))

    def test_add_on_buy_waits_while_the_stop_cancel_is_pending(self):
        c = FakeClient(self.closes, positions=[self.pos("UP1")], open_orders=[self.stop_order("UP1", "10")])
        c.cancel_result = "pending_cancel"
        self.run_engine(c)
        self.assertFalse([o for o in c.orders if o["symbol"] == "UP1" and o["side"] == "buy"])
        self.assertIn("buy_deferred", (Path(self.tmp.name) / "trades.jsonl").read_text())
        self.assertNotIn("last_rebalance", self.j.state())  # the next cycle retries the add-on

    def test_stop_cancelled_before_closing_position(self):
        down = {**self.pos("DOWN"), "current_price": "50"}
        closes = {**self.closes, "DOWN": series(-0.002, seed=3)}
        c = FakeClient(closes, positions=[down], open_orders=[self.stop_order("DOWN", "10", "sd")])
        self.run_engine(c)
        self.assertEqual(c.cancelled, ["sd"])
        self.assertIn("DOWN", c.closed)
        kinds = [json.loads(l)["kind"] for l in (Path(self.tmp.name) / "trades.jsonl").read_text().splitlines()
                 if '"DOWN"' in l]
        self.assertLess(kinds.index("cancel"), kinds.index("close"))
        self.assertFalse([o for o in c.orders if o["type"] == "stop" and o["symbol"] == "DOWN"])

    def test_stop_that_already_filled_blocks_the_sale(self):
        down = {**self.pos("DOWN"), "current_price": "50"}
        closes = {**self.closes, "DOWN": series(-0.002, seed=3)}
        c = FakeClient(closes, positions=[down], open_orders=[self.stop_order("DOWN", "10", "sd")])
        c.cancel_result = "filled"
        self.run_engine(c)
        self.assertNotIn("DOWN", c.closed)  # the stop already sold it; never sell twice

    def test_stop_price_never_above_market(self):
        self.assertEqual(stops.stop_price(100, 80, 0.1), 72.0)
        self.assertEqual(stops.stop_price(100, 120, 0.1), 90.0)
        self.assertEqual(stops.stop_pct(None, CFG["risk"]), (CFG["risk"]["stop_max_pct"], None))

    def test_patrol_ignores_resting_stops_but_flags_missing_ones(self):
        from datetime import datetime, timezone
        now = datetime(2026, 10, 2, 20, 0, tzinfo=timezone.utc)
        snap = {"ts": "2026-10-02T19:55:00+00:00", "account": {},
                "positions": [{"symbol": "AAPL", "asset_class": "us_equity", "unrealized_plpc": "0"},
                              {"symbol": "MSFT", "asset_class": "us_equity", "unrealized_plpc": "0"}],
                "open_orders": [{"symbol": "AAPL", "side": "sell", "status": "new", "protective_stop": True,
                                 "submitted_at": "2026-09-01T14:00:00Z"}]}
        self.assertEqual(patrol.check(snap, market_open=True, now=now), ["MSFT 没有券商端保护性止损单"])


class Ownership(unittest.TestCase):
    def test_positions_outside_universe_are_left_alone(self):
        with tempfile.TemporaryDirectory() as d:
            closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
            foreign = [{"symbol": "PLTR", "asset_class": "us_equity", "qty": "0.6", "avg_entry_price": "20",
                        "current_price": "21", "market_value": "12.6"},
                       {"symbol": "PLTR261120C00025000", "asset_class": "us_option", "qty": "1",
                        "unrealized_plpc": "-0.9"}]
            c = FakeClient(closes, positions=foreign)
            Engine(c, cfg(stocks={"rsi_max": 101}), Journal(Path(d))).run(today=TODAY)
            self.assertEqual(c.closed, [])  # not sold, not stopped out, even at -90%
            self.assertFalse([o for o in c.orders if o["symbol"].startswith("PLTR")])


class SmallAccount(unittest.TestCase):
    def test_timestamp_parsing(self):
        from datetime import datetime, timezone
        for t in ("2026-10-02T16:00:23Z", "2026-10-02T16:00:23.123456789Z", "2026-10-02T16:00:23.5+00:00"):
            self.assertEqual(opt.parse_ts(t).replace(microsecond=0), datetime(2026, 10, 2, 16, 0, 23, tzinfo=timezone.utc))

    def test_option_filters_budget_delta_age(self):
        from datetime import datetime, timezone
        now = datetime(2026, 10, 2, 16, 1, 0, tzinfo=timezone.utc)
        contracts = [{"symbol": f"C{i}", "strike_price": "10"} for i in range(4)]
        snaps = {
            "C0": {"latestQuote": {"bp": 2.0, "ap": 2.1, "t": "2026-10-02T16:00:30Z"}, "greeks": {"delta": 0.5}},   # too expensive
            "C1": {"latestQuote": {"bp": 0.80, "ap": 0.84, "t": "2026-10-02T16:00:30Z"}, "greeks": {"delta": 0.1}},  # delta out of band
            "C2": {"latestQuote": {"bp": 0.80, "ap": 0.84, "t": "2026-10-02T15:50:00Z"}, "greeks": {"delta": 0.45}}, # stale quote
            "C3": {"latestQuote": {"bp": 0.80, "ap": 0.86, "t": "2026-10-02T16:00:30Z"}, "greeks": {"delta": 0.35}}, # ok
        }
        p = {"target_delta": 0.5, "max_spread": 0.12, "delta_min": 0.25, "delta_max": 0.6, "max_quote_age_s": 120}
        c, price = opt.pick_contract(contracts, snaps, 10.0, p, budget=100, now=now)
        self.assertEqual(c["symbol"], "C3")
        self.assertAlmostEqual(price, 0.83)

    def s500_cfg(self, **over):
        c = cfg(stocks={"rsi_max": 101, "fractional": True, "top_n": 2, "gross_exposure": 0.7},
                options={"enabled": False}, risk={"stop_tif": "day", "daily_loss_halt": -1.0})
        c["universe"] = ["UP1", "UP2", "SPY"]
        c["attempt"] = {"number": 1, "start_capital": 500, "end_loss": 0.4}
        c["live_from"], c["launch_approved"] = "2000-01-01", True  # a gated experiment, already approved
        c.update(over)
        return c

    def test_fractional_notional_orders_and_day_stops(self):
        with tempfile.TemporaryDirectory() as d:
            closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
            held = {"symbol": "SPY", "asset_class": "us_equity", "qty": "0.137", "avg_entry_price": "700",
                    "current_price": "720", "market_value": "98.64"}
            c = FakeClient(closes, positions=[held], equity=500, last_equity=500)
            Engine(c, self.s500_cfg(), Journal(Path(d))).run(today=TODAY)
            buys = [o for o in c.orders if o["side"] == "buy"]
            self.assertTrue(buys and all("notional" in o and "qty" not in o for o in buys), buys)
            stop = next(o for o in c.orders if o["type"] == "stop")
            self.assertEqual((stop["qty"], stop["time_in_force"]), ("0.137", "day"))

    def test_rehearsal_before_live_date_sends_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
            c = FakeClient(closes, equity=500, last_equity=500)
            Engine(c, self.s500_cfg(live_from="2026-10-08"), Journal(Path(d))).run(today=TODAY)
            self.assertEqual(c.orders, [])
            self.assertIn('"dry_run": true', (Path(d) / "trades.jsonl").read_text())

    def _ending(self, d, pos, **kw):
        """Run one cycle of an account past its 40% loss line; returns the client."""
        closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
        c = kw.pop("client", None) or FakeClient(closes, positions=pos, equity=kw.pop("equity", 295),
                                                 last_equity=320, **kw)
        Engine(c, self.s500_cfg(), Journal(Path(d))).run(today=TODAY)
        return c

    @staticmethod
    def _exits(c):
        return [o for o in c.orders if o["client_order_id"].startswith("hero-exit-")]

    POS = {"symbol": "UP1", "asset_class": "us_equity", "qty": "1.5", "avg_entry_price": "400",
           "current_price": "290", "market_value": "435"}

    def test_attempt_end_confirms_flat_before_ending(self):
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d))
            # Cycle 1: loss line hit -> latch, exit sent for the broker-confirmed quantity, not "ended".
            c = self._ending(d, [self.POS])
            self.assertEqual([(o["symbol"], o["qty"], o["side"]) for o in self._exits(c)], [("UP1", "1.5", "sell")])
            self.assertIn("attempt_1_ending", j.state())
            self.assertNotIn("attempt_1_ended", j.state())
            # Cycle 2 (new process): the exit is still working -> wait, nothing re-sent, even though
            # equity bounced above the line.
            working = {"id": "x1", "symbol": "UP1", "side": "sell", "type": "market", "status": "new",
                       "client_order_id": c.orders[0]["client_order_id"]}
            c2 = self._ending(d, [self.POS], open_orders=[working], equity=330)
            self.assertEqual((c2.orders, c2.closed, getattr(c2, "cancelled", [])), ([], [], []))
            self.assertNotIn("attempt_1_ended", j.state())
            # Cycle 3: broker shows flat -> confirmed and ended; later cycles do nothing.
            self._ending(d, [], equity=290)
            self.assertIn("attempt_1_ended", j.state())
            c4 = self._ending(d, [], equity=290)
            self.assertEqual((c4.orders, c4.closed), ([], []))

    def test_attempt_end_partial_fill(self):
        with tempfile.TemporaryDirectory() as d:
            self._ending(d, [self.POS])
            # Partially filled and still working: wait.
            partial = {**self.POS, "qty": "0.4"}
            working = {"id": "x1", "symbol": "UP1", "side": "sell", "type": "market", "status": "partially_filled",
                       "client_order_id": "hero-exit-abc", "qty": "1.5", "filled_qty": "1.1"}
            c2 = self._ending(d, [partial], open_orders=[working])
            self.assertEqual(c2.orders, [])
            # The rest expired unfilled: exactly one new exit, for the remaining 0.4 only.
            c3 = self._ending(d, [partial])
            self.assertEqual([o["qty"] for o in self._exits(c3)], ["0.4"])
            self.assertNotIn("attempt_1_ended", Journal(Path(d)).state())

    def test_attempt_end_uncertain_submit_then_restart(self):
        closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}

        def crashed(d):
            class Timeout(FakeClient):
                def submit_order(self, **o):
                    self.orders.append(o)
                    raise TimeoutError("read timed out")  # did it reach the broker? unknown
            c = Timeout(closes, positions=[self.POS], equity=295, last_equity=320)
            with self.assertRaises(TimeoutError):
                self._ending(d, None, client=c)
            st = Journal(Path(d)).state()
            self.assertIn("attempt_1_ending", st)  # the latch survived the crash
            cid = c.orders[0]["client_order_id"]
            self.assertEqual(st["attempt_1_exits"], {"UP1": cid})  # saved before the broker call
            return cid

        def restart(d, **broker):
            c = FakeClient(closes, positions=broker.pop("positions", [self.POS]), equity=295, last_equity=295,
                           open_orders=broker.pop("open_orders", []))
            c.by_cid = broker.pop("by_cid", {})
            self._ending(d, None, client=c)
            return c

        with tempfile.TemporaryDirectory() as d:  # reached the broker, not yet in the open-orders list
            cid = crashed(d)
            self.assertEqual(restart(d, by_cid={cid: {"status": "accepted"}}).orders, [])
        with tempfile.TemporaryDirectory() as d:  # broker answers "not found": never arrived -> send once
            crashed(d)
            self.assertEqual(len(self._exits(restart(d))), 1)
        with tempfile.TemporaryDirectory() as d:  # lookup itself fails: unknown -> wait, no resend
            cid = crashed(d)
            c = restart(d, by_cid={cid: AlpacaError("GET -> 503", 503)})
            self.assertEqual(c.orders, [])
            self.assertIn("无法确认上一张平仓单的状态", (Path(d) / "trades.jsonl").read_text())
        with tempfile.TemporaryDirectory() as d:  # it filled: flat -> confirmed and ended
            cid = crashed(d)
            c = restart(d, positions=[], by_cid={cid: {"status": "filled"}})
            self.assertEqual(c.orders, [])
            self.assertIn("attempt_1_ended", Journal(Path(d)).state())
        with tempfile.TemporaryDirectory() as d:  # it was canceled with the position intact -> send again
            cid = crashed(d)
            self.assertEqual(len(self._exits(restart(d, by_cid={cid: {"status": "canceled"}}))), 1)

    def test_attempt_end_cancel_and_fill_interleave(self):
        with tempfile.TemporaryDirectory() as d:
            stop = {"id": "s1", "symbol": "UP1", "side": "sell", "type": "stop", "client_order_id": "hero-stop-1"}
            # The stop filled while we were cancelling it: do not also sell this cycle.
            c = FakeClient({"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)},
                           positions=[self.POS], open_orders=[stop], equity=295, last_equity=320)
            c.cancel_result = "filled"
            self._ending(d, None, client=c)
            self.assertEqual((c.cancelled, c.orders), (["s1"], []))
            # Next cycle the broker shows the stop's partial fill left 0.5: exit only that.
            c2 = self._ending(d, [{**self.POS, "qty": "0.5"}])
            self.assertEqual([o["qty"] for o in self._exits(c2)], ["0.5"])

    def test_attempt_end_retries_after_rejection_and_unconfirmed_cancel(self):
        with tempfile.TemporaryDirectory() as d:
            class Rejecting(FakeClient):
                def submit_order(self, **o):
                    self.orders.append(o)
                    raise AlpacaError("403 rejected")
            c = Rejecting({"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)},
                          positions=[self.POS], equity=295, last_equity=320)
            self._ending(d, None, client=c)  # rejection is journaled, not "ended"
            self.assertIn("order_error", (Path(d) / "trades.jsonl").read_text())
            self.assertNotIn("attempt_1_ended", Journal(Path(d)).state())
            stop = {"id": "s1", "symbol": "UP1", "side": "sell", "type": "stop", "client_order_id": "hero-stop-1"}
            c2 = FakeClient({"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)},
                            positions=[self.POS], open_orders=[stop], equity=295, last_equity=295)
            c2.cancel_result = "pending_cancel"
            self._ending(d, None, client=c2)
            self.assertEqual((c2.cancelled, c2.orders), (["s1"], []))
            c3 = self._ending(d, [self.POS], open_orders=[stop])
            self.assertEqual((c3.cancelled, len(self._exits(c3))), (["s1"], 1))

    def test_options_only_on_broker_confirmed_holdings(self):
        with tempfile.TemporaryDirectory() as d:
            closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1), "UP2": series(0.0015, seed=2)}
            conf = self.s500_cfg(options={**CFG["options"], "enabled": True, "max_positions": 1, "allocation": 0.2,
                                          "require_held": True, "bear_puts": False})
            c = FakeClient(closes, equity=100_000, last_equity=100_000)  # no stock held yet
            Engine(c, conf, Journal(Path(d))).run(today=TODAY)
            self.assertFalse([o for o in c.orders if o["type"] == "limit"])
            self.assertIn("还没有券商确认的股票持仓", (Path(d) / "trades.jsonl").read_text())
            held = {"symbol": "UP1", "asset_class": "us_equity", "qty": "3", "avg_entry_price": "100",
                    "current_price": "110", "market_value": "330"}
            c2 = FakeClient(closes, positions=[held], equity=100_000, last_equity=100_000)
            Engine(c2, conf, Journal(Path(d))).run(today=TODAY)
            opts = [o for o in c2.orders if o["type"] == "limit"]
            self.assertTrue(opts and all(o["symbol"].startswith("UP1") for o in opts))
            # Bear regime: no index puts for this experiment.
            bear = {**closes, "SPY": series(-0.002, seed=4)}
            c3 = FakeClient(bear, positions=[held], equity=100_000, last_equity=100_000)
            Engine(c3, conf, Journal(Path(d))).run(today=TODAY)
            self.assertFalse([o for o in c3.orders if o["type"] == "limit"])

    def test_launch_needs_approval_not_just_the_date(self):
        closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
        base = {k: v for k, v in self.s500_cfg().items() if k not in ("live_from", "launch_approved")}

        def sends(conf):
            with tempfile.TemporaryDirectory() as d:
                c = FakeClient(closes, equity=500, last_equity=500)
                Engine(c, conf, Journal(Path(d))).run(today=TODAY)
                return bool(c.orders)
        ok = {**base, "live_from": "2000-01-01", "launch_approved": True}
        self.assertTrue(sends(ok))
        # Every missing, empty or malformed gate field means rehearsal.
        for bad in ({"launch_approved": False}, {"launch_approved": None}, {"launch_approved": "true"},
                    {"live_from": None}, {"live_from": ""}, {"live_from": "soon"}, {"live_from": "2099-01-01"}):
            self.assertFalse(sends({**ok, **bad}), bad)
        self.assertFalse(sends({k: v for k, v in ok.items() if k != "launch_approved"}))
        self.assertFalse(sends({k: v for k, v in ok.items() if k != "live_from"}))
        # The main account has no gate at all and trades normally.
        main = {k: v for k, v in base.items() if k != "attempt"}
        self.assertTrue(sends(main))

    def test_options_limited_to_top_ranked(self):
        with tempfile.TemporaryDirectory() as d:
            closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1),
                      "HOT": [100.0 * 1.004 ** i for i in range(400)]}
            conf = self.s500_cfg(options={**CFG["options"], "enabled": True, "max_rank": 1, "max_positions": 1,
                                          "allocation": 1.0})
            conf["universe"] = ["UP1", "HOT", "SPY"]
            c = FakeClient(closes, equity=500, last_equity=500)
            Engine(c, conf, Journal(Path(d))).run(today=TODAY)
            opts = [o for o in c.orders if o["type"] == "limit"]
            top = mom.rank(closes, conf["stocks"])[0]
            self.assertTrue(opts and all(o["symbol"].startswith(top) for o in opts), (top, opts))

    def test_option_skip_is_explained(self):
        with tempfile.TemporaryDirectory() as d:
            closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
            conf = self.s500_cfg(options={**CFG["options"], "enabled": True, "max_positions": 1,
                                          "allocation": 0.2, "budget_filter": True})
            c = FakeClient(closes, equity=500, last_equity=500)  # fake contracts cost $410 each
            Engine(c, conf, Journal(Path(d))).run(today=TODAY)
            self.assertFalse([o for o in c.orders if o["type"] == "limit"])
            text = (Path(d) / "trades.jsonl").read_text()
            self.assertIn("没有买期权", text)
            self.assertIn("预算 $100", text)
            self.assertIn("超预算", text)  # which filter rejected the contracts

    def test_rehearsal_review_shows_would_be_trades(self):
        with tempfile.TemporaryDirectory() as d:
            closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
            conf = {**self.s500_cfg(), "live_from": "2099-01-01", "name": "Claude-500", "regime_symbol": "SPY"}
            j = Journal(Path(d))
            Engine(FakeClient(closes, equity=500, last_equity=500), conf, j).run(today=TODAY)
            day = TODAY.isoformat()
            log = Path(d) / "trades.jsonl"  # events carry the wall-clock time; pin them to the test day
            log.write_text("\n".join(json.dumps({**json.loads(l), "ts": day + "T14:00:00+00:00"})
                                     for l in log.read_text().splitlines()) + "\n")
            text = review.report(Path(d), conf, day)
            self.assertIn("演练", text.splitlines()[0])
            self.assertIn("| | Claude-500 | SPY |", text)
            self.assertIn("buy $", text)
            self.assertEqual(review.export(Path(d), conf, day)["rehearsal"]["cycles"], 1)
            self.assertIsNone(review.rehearsal(Path(d), {**conf, "live_from": "2000-01-01"}, day))

    def test_same_day_profit_held_overnight_but_stop_is_not(self):
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d))
            j.record_fills([{"id": "f1", "order_id": "o1", "transaction_time": "2026-10-01T15:00:00Z",
                             "symbol": "UP1261009C00300000", "side": "buy", "qty": "1", "price": "0.9"}])
            closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
            conf = self.s500_cfg(options={**CFG["options"], "enabled": False, "hold_overnight": True,
                                          "take_profit": 0.8, "stop_loss": -0.5, "exit_dte": 1,
                                          "stop_needs_quote": False})   # as config/s500.json has it
            win = {"symbol": "UP1261009C00300000", "asset_class": "us_option", "unrealized_plpc": "1.2"}
            c = FakeClient(closes, positions=[win], equity=500, last_equity=500)
            Engine(c, conf, j).run(today=TODAY)
            self.assertNotIn(win["symbol"], c.closed)  # +120% on the day it was bought: wait until tomorrow
            lose = {**win, "unrealized_plpc": "-0.6"}
            c2 = FakeClient(closes, positions=[lose], equity=500, last_equity=500)
            Engine(c2, conf, j).run(today=TODAY)
            self.assertIn(lose["symbol"], c2.closed)  # stop-loss still exits the same day

    def test_broker_rejection_does_not_abort_cycle(self):
        class Rejecting(FakeClient):
            def submit_order(self, **o):
                if o["side"] == "buy":
                    raise AlpacaError("POST /v2/orders -> 403: pattern day trading protection")
                return super().submit_order(**o)
        with tempfile.TemporaryDirectory() as d:
            closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
            c = Rejecting(closes, equity=500, last_equity=500)
            res = Engine(c, self.s500_cfg(), Journal(Path(d))).run(today=TODAY)
            self.assertEqual(res["status"], "ok")
            self.assertIn("pattern day trading", (Path(d) / "trades.jsonl").read_text())


class Earnings(unittest.TestCase):
    ROWS = [{"symbol": "UP1", "reportDate": (TODAY + timedelta(days=5)).isoformat(), "timeOfTheDay": "pre-market",
             "estimate": "1.0", "fiscalDateEnding": "2026-09-30"},
            {"symbol": "ZZZ", "reportDate": TODAY.isoformat(), "timeOfTheDay": "", "estimate": "", "fiscalDateEnding": ""}]

    def cal(self, rows=None, fetched=TODAY):
        from datetime import datetime
        return earnings.build(self.ROWS if rows is None else rows, {"UP1", "UP2", "SPY"},
                              datetime(fetched.year, fetched.month, fetched.day, 9, 0))

    def test_calendar_helpers(self):
        c = self.cal()
        self.assertEqual(list(c["reports"]), ["UP1"])  # only our own symbols are kept
        r = earnings.next_report(c, "UP1", TODAY)
        self.assertEqual(earnings.last_safe_expiry(r), TODAY + timedelta(days=4))  # pre-market: day before
        post = {**r, "time": "post-market"}
        self.assertEqual(earnings.last_safe_expiry(post), TODAY + timedelta(days=5))  # after the close: same day ok
        self.assertIsNone(earnings.next_report(c, "UP2", TODAY))
        self.assertTrue(earnings.usable(c, TODAY + timedelta(days=3)))
        self.assertFalse(earnings.usable(c, TODAY + timedelta(days=4)))
        self.assertFalse(earnings.usable(None, TODAY))

    def test_refresh_calls_api_once_per_day(self):
        from datetime import datetime
        from unittest import mock
        calls = []
        orig = earnings.fetch
        earnings.fetch = lambda key: calls.append(key) or self.ROWS
        nas = {"2026-10-06": [{"symbol": "UP1", "reportDate": "2026-10-06", "timeOfTheDay": "post-market", "estimate": None}]}
        try:
          with mock.patch.object(earnings, "fetch_nasdaq", lambda day, get=None, errors=None: nas.get(day, [])), \
                mock.patch.object(earnings._time, "sleep", lambda s: None), \
                mock.patch.object(earnings, "yahoo_dates", lambda syms, **k: {"UP1": {"date": "2026-10-06", "confirmed": True}}):
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / "earnings.json"
                now = datetime(2026, 10, 1, 9, 35)
                self.assertTrue(earnings.refresh(path, {"UP1"}, "k", now).startswith("fetched"))
                self.assertEqual(earnings.refresh(path, {"UP1"}, "k", now), "fresh")
                self.assertTrue((Path(d) / "earnings" / "2026-10-01.json").exists())  # point-in-time archive
                earnings.refresh(path, {"UP1"}, "k", datetime(2026, 10, 2, 9, 35))
                self.assertEqual(len(calls), 2)
                data = json.loads(path.read_text())
                # Nasdaq moved UP1 to 10-06 after the close; Yahoo says the company confirmed that date
                self.assertEqual(data["reports"]["UP1"], [{"date": "2026-10-06", "time": "post-market", "estimate": "1.0",
                                                          "fiscal_end": "2026-09-30", "checked": "nasdaq", "confirmed": True}])
                self.assertEqual(data["cross_check"]["yahoo"]["confirmed"], 1)
        finally:
            earnings.fetch = orig

    def test_an_answer_with_holes_keeps_what_was_known(self):
        # 2027-01-01 09:00: Alpha Vantage sent its header and no rows, and the calendar the option guard reads went from 84 reports to none
        from unittest import mock
        from hero.sleeves import Runner
        names = ["AAA", "BBB", "CCC", "DDD", "EEE"]
        full = [{"symbol": s, "reportDate": f"2027-01-{14 + i}", "timeOfTheDay": "", "estimate": "", "fiscalDateEnding": ""} for i, s in enumerate(names)]
        answer, calls = [full], []
        at = lambda day, hour=9, minute=0: datetime(2027, 1, day, hour, minute)
        with mock.patch.object(earnings, "fetch", lambda key: calls.append(1) or answer[0]), mock.patch.object(earnings, "cross_check", lambda rows, today: (rows, {})), \
                mock.patch.object(earnings, "yahoo_dates", lambda syms, **k: {}), tempfile.TemporaryDirectory() as d:
            path, mine = Path(d) / "earnings.json", set(names)
            read = lambda: json.loads(path.read_text())
            answer[0] = []
            with self.assertRaises(RuntimeError):                                                                # nothing known before, nothing listed: no file, and no calendar blocks
                earnings.refresh(path, mine, "k", at(4))
            self.assertFalse(path.exists())
            answer[0] = full
            self.assertEqual(earnings.refresh(path, mine, "k", at(4, 9, 10)), "fetched 5 reports for 5 symbols")
            self.assertEqual((read()["whole_on"], "tries" in read()), ("2027-01-04", False))
            answer[0] = full[:4]                                                                                 # one is gone: it moved, or is over
            earnings.refresh(path, mine, "k", at(5))
            self.assertEqual((sorted(read()["reports"]), read()["whole_on"]), (names[:4], "2027-01-05"))
            answer[0] = []
            self.assertIn("the answer was not whole: 4 kept from 2027-01-05", earnings.refresh(path, mine, "k", at(6)))
            cal = read()
            self.assertEqual(cal["reports"]["AAA"][0]["carried"], "2027-01-05")
            self.assertEqual((cal["fetched_on"], cal["whole_on"], cal["cross_check"]["not_whole"]), ("2027-01-06", "2027-01-05", {"listed": 0, "kept": names[:4]}))
            run = Runner.__new__(Runner)
            run.today, run._cal = date(2027, 1, 6), cal["reports"]
            self.assertEqual(run.report_inside("AAA", "2027-01-15")["date"], "2027-01-14")                       # the guard still sees it
            self.assertEqual([earnings.usable(cal, date(2027, 1, k)) for k in (8, 9)], [True, False])            # its age counts from the whole one
            before = len(calls)                                                                                  # asked again twice that day, then left alone
            self.assertEqual([earnings.refresh(path, mine, "k", at(6, 9, m))[:7] for m in (10, 20, 30, 40)], ["fetched", "fetched", "fresh", "fresh"])
            self.assertEqual(len(calls) - before, 2)
            answer[0] = [full[0]]                                                                                # the next day too, in part: the mark and the date stay
            earnings.refresh(path, mine, "k", at(7))
            cal = read()
            self.assertEqual((cal["whole_on"], cal["tries"], "carried" in cal["reports"]["AAA"][0], cal["reports"]["BBB"][0]["carried"]), ("2027-01-05", 1, False, "2027-01-05"))
            answer[0] = full
            earnings.refresh(path, mine, "k", at(7, 9, 10))                                                      # and whole again
            cal = read()
            self.assertEqual((cal["whole_on"], "tries" in cal, any("carried" in r for rs in cal["reports"].values() for r in rs)), ("2027-01-07", False, False))

    def test_an_answer_that_misses_a_few_still_counts_as_the_days(self):
        # 2027-01-02: 83 of 91 came, the eight of 02-09 and 02-10 did not
        from unittest import mock
        names = [f"S{i:02d}" for i in range(20)]
        full = [{"symbol": s, "reportDate": f"2027-02-{1 + i:02d}", "timeOfTheDay": "", "estimate": "", "fiscalDateEnding": ""} for i, s in enumerate(names)]
        answer = [full]
        at = lambda day, minute=0: datetime(2027, 1, day, 9, minute)
        with mock.patch.object(earnings, "fetch", lambda key: answer[0]), mock.patch.object(earnings, "cross_check", lambda rows, today: (rows, {})), \
                mock.patch.object(earnings, "yahoo_dates", lambda syms, **k: {}), tempfile.TemporaryDirectory() as d:
            path = Path(d) / "earnings.json"
            read = lambda: json.loads(path.read_text())
            earnings.refresh(path, set(names), "k", at(4))
            answer[0] = full[:16]                                                                                # four of twenty: a fifth
            self.assertIn("4 kept from 2027-01-04", earnings.refresh(path, set(names), "k", at(5)))
            cal = read()
            self.assertEqual((cal["whole_on"], len(cal["reports"]), cal["reports"]["S19"][0]["carried"], cal["tries"]), ("2027-01-05", 20, "2027-01-04", 1))
            self.assertTrue(earnings.refresh(path, set(names), "k", at(5, 10)).startswith("fetched"))           # asked again all the same
            answer[0] = full[:15]                                                                                # five of twenty: too many
            earnings.refresh(path, set(names), "k", at(6))
            self.assertEqual(read()["whole_on"], "2027-01-05")

    def test_nasdaq_overlay_moves_fills_disputes_and_adds(self):
        av = [{"symbol": "AMZN", "reportDate": "2026-10-29", "timeOfTheDay": "", "estimate": "2.0"},
              {"symbol": "MAT", "reportDate": "2026-10-20", "timeOfTheDay": "", "estimate": "0.9"},       # stale
              {"symbol": "NOC", "reportDate": "2026-10-26", "timeOfTheDay": "pre-market", "estimate": "7"},  # moved up
              {"symbol": "NOC", "reportDate": "2027-01-27", "timeOfTheDay": "pre-market", "estimate": "8"},  # next quarter
              {"symbol": "FAR", "reportDate": "2026-12-01", "timeOfTheDay": "post-market", "estimate": None}]
        row = lambda s, d, t: {"symbol": s, "reportDate": d, "timeOfTheDay": t, "estimate": None, "fiscalDateEnding": None}
        nas = {"2026-10-20": [row("NOC", "2026-10-20", "pre-market"), row("GE", "2026-10-20", "pre-market")],
               "2026-10-29": [row("AMZN", "2026-10-29", "post-market")],
               "2026-10-30": None}                                     # Nasdaq did not answer that day
        out, ch = earnings.overlay(av, nas)
        by = {(r["symbol"], r["reportDate"]): r for r in out}
        self.assertEqual(by[("AMZN", "2026-10-29")]["timeOfTheDay"], "post-market")
        self.assertTrue(by[("MAT", "2026-10-20")]["disputed"])
        self.assertEqual(by[("NOC", "2026-10-20")]["timeOfTheDay"], "pre-market")
        self.assertIn(("NOC", "2027-01-27"), by)                       # the later quarter stays
        self.assertNotIn(("NOC", "2026-10-26"), by)
        self.assertIn(("GE", "2026-10-20"), by)                        # only Nasdaq had it
        self.assertNotIn("checked", by[("FAR", "2026-12-01")])
        self.assertEqual((ch["moved"], ch["time_filled"], ch["disputed"], ch["added"]),
                         ([["NOC", "2026-10-26", "2026-10-20"]], [["AMZN", "unknown", "post-market"]], ["MAT"], 1))

    def test_nasdaq_rows_and_yahoo_confirmation(self):
        class R:
            def __init__(self, j):
                self.j = j
            def raise_for_status(self):
                pass
            def json(self):
                return self.j
        got = earnings.fetch_nasdaq("2026-10-20", get=lambda *a, **k: R({"data": {"rows": [
            {"symbol": "GE", "time": "time-pre-market", "epsForecast": "$2.02"},
            {"symbol": "OMC", "time": "time-not-supplied", "epsForecast": ""}]}}))
        self.assertEqual([(r["symbol"], r["timeOfTheDay"], r["estimate"]) for r in got],
                         [("GE", "pre-market", "2.02"), ("OMC", "", None)])
        self.assertIsNone(earnings.fetch_nasdaq("2026-10-20", get=lambda *a, **k: 1 / 0))
        data = {"reports": {"GE": [{"date": "2026-10-20", "time": "pre-market"}],
                            "NOC": [{"date": "2026-10-26", "time": "pre-market"}],
                            "AAPL": [{"date": "2026-12-30", "time": "post-market"}]}}
        asked = []
        ys = {"GE": {"date": "2026-10-20", "confirmed": True}, "NOC": {"date": "2026-10-20", "confirmed": True}}
        sm = earnings.confirm(data, date(2026, 10, 19), lookup=lambda syms: asked.extend(syms) or ys)
        self.assertEqual(asked, ["GE", "NOC"])                         # AAPL is beyond 30 days
        self.assertTrue(data["reports"]["GE"][0]["confirmed"])
        # 12-27: the date the company announced replaces ours (it was right 9 times of 10, ours never); ours stays as "was"
        self.assertEqual(data["reports"]["NOC"][0], {"date": "2026-10-20", "was": "2026-10-26", "time": "pre-market", "confirmed": True})
        self.assertEqual(sm["conflicts"], [["NOC", "2026-10-26", "2026-10-20"]])

    def test_an_announced_date_moves_ours_and_the_option_guard_follows(self):
        from zoneinfo import ZoneInfo
        from hero.sleeves import Runner
        ts = lambda d, h, m: int(datetime(2027, 1, d, h, m, tzinfo=ZoneInfo("America/New_York")).timestamp())
        fresh = lambda: {"reports": {"TSM": [{"date": "2027-01-21", "time": "unknown"}, {"date": "2027-04-15", "time": "unknown"}],
                                     "GS": [{"date": "2027-01-21", "time": "unknown"}], "JPM": [{"date": "2027-01-14", "time": "unknown"}],
                                     "OLD": [{"date": "2027-01-20", "time": "unknown"}], "FAR": [{"date": "2027-01-04", "time": "unknown"}]}}
        ys = {"TSM": {"date": "2027-01-14", "confirmed": True, "ts": ts(14, 1, 0)}, "GS": {"date": "2027-01-19", "confirmed": False, "ts": ts(19, 7, 30)},
              "JPM": {"date": "2027-01-14", "confirmed": True, "ts": ts(14, 6, 45)}, "OLD": {"date": "2026-12-20", "confirmed": True}, "FAR": {"date": "2027-02-10", "confirmed": True}}
        data = fresh()
        sm = earnings.confirm(data, date(2026, 12, 28), lookup=lambda syms: ys)
        r = data["reports"]
        self.assertEqual(r["TSM"][0], {"date": "2027-01-14", "was": "2027-01-21", "time": "pre-market", "confirmed": True})
        self.assertEqual(r["TSM"][1]["date"], "2027-04-15")                                                     # the next quarter is not touched
        self.assertEqual(r["GS"][0], {"date": "2027-01-21", "time": "unknown", "confirmed": False})              # an estimate does not move ours
        self.assertEqual(r["JPM"][0], {"date": "2027-01-14", "time": "pre-market", "confirmed": True})           # the same day: the hour is filled in
        self.assertEqual((r["OLD"][0]["date"], r["FAR"][0]["date"]), ("2027-01-20", "2027-01-04"))               # last quarter's, or another one: no
        self.assertEqual(sm["conflicts"], [["TSM", "2027-01-21", "2027-01-14"]])
        run = Runner.__new__(Runner)                                                                             # a ticket out on 1-15 now holds the report
        run.today, run._cal = date(2027, 1, 6), r
        self.assertEqual(run.report_inside("TSM", "2027-01-15")["date"], "2027-01-14")
        run._cal = fresh()["reports"]
        self.assertIsNone(run.report_inside("TSM", "2027-01-15"))                                                # and did not see it before

    def test_a_silent_nasdaq_says_why(self):
        def dead(*a, **k):
            raise ConnectionError("403 Forbidden")
        rows, ch = earnings.cross_check([], date(2026, 12, 28), days=2, get=dead, pause=0)
        self.assertEqual((rows, ch["days"]), ([], []))
        self.assertIn("ConnectionError: 403 Forbidden", ch["error"])
        # 12-28: from 12-18 on every call ran into its 30-second timeout, sixteen of them in the 09:00 cycle
        asked = []
        earnings.cross_check([], date(2026, 12, 28), get=lambda *a, **k: asked.append(k["params"]["date"]) or dead(), pause=0)
        self.assertEqual(asked, ["2026-12-28", "2026-12-29"])
        class Row:
            raise_for_status = lambda self: None
            json = lambda self: {"data": {"rows": [{"symbol": "GE", "time": "time-pre-market", "epsForecast": ""}]}}
        asked.clear()                                                                      # it answered once: the holes after that are just holes
        _, ch = earnings.cross_check([], date(2026, 12, 28), days=9, get=lambda *a, **k: asked.append(k["params"]["date"]) or (Row() if len(asked) == 1 else dead()), pause=0)
        self.assertEqual((len(asked), ch["days"], "error" in ch), (8, ["2026-12-28"], False))

    def engine(self, d, cal, positions=()):
        closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
        conf = cfg(stocks={"rsi_max": 101, "top_n": 1},
                   options={"enabled": True, "max_positions": 1, "allocation": 0.2, "min_dte": 3, "max_dte": 10,
                            "earnings_guard": True, "exit_dte": 1, "max_rank": 1})
        c = FakeClient(closes, positions=list(positions))
        Engine(c, conf, Journal(Path(d)), earnings=cal).run(today=TODAY)
        return c, (Path(d) / "trades.jsonl").read_text()

    def test_no_calendar_no_option(self):
        with tempfile.TemporaryDirectory() as d:
            c, log = self.engine(d, None)
            self.assertNotIn("UP1", [u for u, _ in getattr(c, "contract_queries", [])])
            self.assertIn("财报日历不可用", log)

    def test_expiry_capped_before_report(self):
        with tempfile.TemporaryDirectory() as d:
            c, _ = self.engine(d, self.cal())
            und, kw = c.contract_queries[0]
            self.assertEqual(kw["expiration_date_lte"], (TODAY + timedelta(days=4)).isoformat())

    def test_report_too_close_skips(self):
        rows = [{**self.ROWS[0], "reportDate": (TODAY + timedelta(days=2)).isoformat()}]
        with tempfile.TemporaryDirectory() as d:
            c, log = self.engine(d, self.cal(rows))
            self.assertNotIn("UP1", [u for u, _ in getattr(c, "contract_queries", [])])
            self.assertIn("会跨过财报", log)

    def test_held_option_sold_before_report(self):
        exp = TODAY + timedelta(days=6)
        sym = f"UP1{exp:%y%m%d}C00100000"
        pos = {"symbol": sym, "asset_class": "us_option", "unrealized_plpc": "0.1", "qty": "1"}
        rows = [{**self.ROWS[0], "reportDate": (TODAY + timedelta(days=1)).isoformat()}]
        with tempfile.TemporaryDirectory() as d:
            c, log = self.engine(d, self.cal(rows), positions=[pos])
            self.assertIn(sym, c.closed)
            self.assertIn("财报前平仓", log)


class Market(unittest.TestCase):
    def setUp(self):  # never touch CBOE or AAII from tests
        self._orig = market.fetch_putcall, market.fetch_aaii
        market.fetch_putcall = lambda today: {"date": "2026-10-06", "total": 0.82}
        market.fetch_aaii = lambda today: {"date": "2026-09-30", "bullish": 34.6, "neutral": 18.9,
                                           "bearish": 46.5, "spread": -11.9}

    def tearDown(self):
        market.fetch_putcall, market.fetch_aaii = self._orig

    def test_putcall_and_aaii_parsing(self):
        from datetime import date

        class Resp:
            def __init__(self, code, body=None):
                self.status_code, self._body = code, body

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(self.status_code)

            def json(self):
                return self._body
        seen = []

        def get(url, **kw):
            seen.append(url[-24:-14])
            if "2026-10-06" in url:
                return Resp(200, {"ratios": [{"name": "TOTAL PUT/CALL RATIO", "value": "0.82"},
                                             {"name": "EQUITY PUT/CALL RATIO", "value": "0.57"},
                                             {"name": "SPX + SPXW PUT/CALL RATIO", "value": "1.03"}]})
            return Resp(403)
        p = self._orig[0](date(2026, 10, 7), get=get)
        self.assertEqual(seen, ["2026-10-07", "2026-10-06"])  # today not published yet: one day back
        self.assertEqual(p, {"date": "2026-10-06", "total": 0.82, "equity": 0.57, "spx": 1.03})
        html = ("<table><tr><td>Reported Date</td><td>Bullish</td><td>Neutral</td><td>Bearish</td></tr>"
                "<tr><td>Sep 30</td><td>34.6%</td><td>18.9%</td><td>46.5%</td></tr>"
                "<tr><td>Sep 23</td><td>32.7%</td><td>19.2%</td><td>48.1%</td></tr></table>")
        a = market.parse_aaii(html, date(2026, 10, 7))
        self.assertEqual(a, {"date": "2026-09-30", "bullish": 34.6, "neutral": 18.9, "bearish": 46.5,
                             "spread": -11.9})
        self.assertEqual(market.parse_aaii(html.replace("Sep 30", "Dec 31"), date(2027, 1, 5))["date"],
                         "2026-12-31")
        lines = market.lines({"series": {}, "gauges": {"putcall": p, "aaii": a}})
        self.assertIn("CBOE 认沽/认购比（2026-10-06）：全部 0.82，个股 0.57，SPX 1.03", lines)
        self.assertTrue(any("多空差 -11.9 点" in l for l in lines))

    def test_series_and_news_summaries(self):
        pts = [{"date": f"2026-09-{d:02d}", "value": str(4.0 + d / 100)} for d in range(1, 30)] + \
              [{"date": "2026-09-30", "value": "."}]
        x = market.summarize_series(pts, "%")
        self.assertEqual((x["date"], x["latest"], x["chg_1d"]), ("2026-09-29", 4.29, 0.01))
        self.assertEqual(x["chg_20d"], 0.2)
        items = [{"id": 1, "headline": "Nvidia shares surge to record on upgrade", "summary": "", "symbols": ["NVDA", "XYZ"],
                  "url": "u1", "source": "benzinga", "created_at": "t"},
                 {"id": 2, "headline": "Nvidia supplier misses estimates, warns", "summary": "", "symbols": ["NVDA"],
                  "url": "u2", "source": "benzinga", "created_at": "t"},
                 {"id": 3, "headline": "Nvidia to present at conference", "summary": "", "symbols": ["NVDA"],
                  "url": "u3", "source": "benzinga", "created_at": "t"}]
        self.assertEqual(market.score_text("Shares surge on upgrade but guidance cut"), 1 / 3)
        self.assertEqual(market.score_text("Company to present at conference"), 0.0)
        self.assertEqual(market.score_text("Lowered expectations"), 0.0)  # whole words only
        n = market.summarize_news(items, {"NVDA"})
        self.assertEqual(list(n), ["NVDA"])  # only our symbols
        self.assertEqual((n["NVDA"]["articles"], n["NVDA"]["sentiment"]), (3, 0.0))  # (1 - 1 + 0) / 3
        self.assertEqual(n["NVDA"]["label"], "中性")
        self.assertEqual({t["title"] for t in n["NVDA"]["top"][:2]},
                         {"Nvidia shares surge to record on upgrade", "Nvidia supplier misses estimates, warns"})

    def test_fetch_news_chunks_and_dedupes(self):
        from datetime import datetime

        class Client:
            def __init__(self):
                self.calls = []

            def news_range(self, symbols, start, end):
                self.calls.append(len(symbols))
                return iter([{"id": 7, "headline": "x", "symbols": symbols[:1]},
                             {"id": len(self.calls) * 100, "headline": "y", "symbols": symbols[:1]}])
        c = Client()
        syms = {f"S{i:03d}" for i in range(120)}
        items = market.fetch_news(c, syms, datetime(2026, 10, 6, 9), datetime(2026, 10, 7, 9))
        self.assertEqual(c.calls, [50, 50, 20])
        self.assertEqual(len(items), 4)  # id 7 appears in every chunk but is kept once

    def test_build_survives_one_failed_series(self):
        calls = []

        def fake(params, key):
            calls.append(params["function"])
            if params.get("maturity") == "2year":
                raise RuntimeError("premium endpoint")
            if params["function"] == "NEWS_SENTIMENT":
                return {"feed": []}
            return {"data": [{"date": "2026-10-01", "value": "4.1"}]}
        orig = market._get
        market._get = fake
        try:
            from datetime import datetime
            d = market.build("k", {"NVDA"}, datetime(2026, 10, 2, 9, 0), pause=0)
        finally:
            market._get = orig
        self.assertEqual(len(calls), 3)  # yields and oil only; news comes from Alpaca
        self.assertIn("us2y", d["errors"])
        self.assertIn("no Alpaca client", d["errors"]["news"])
        self.assertEqual(sorted(d["series"]), ["us10y", "wti"])
        self.assertTrue(any("10 年期美债 4.10%" in l for l in market.lines(d)))

    def test_retry_only_requests_what_failed(self):
        from datetime import datetime
        calls = []

        def fake(params, key):
            calls.append(params.get("maturity") or params["function"])
            if params["function"] == "NEWS_SENTIMENT":
                return {"feed": []}
            return {"data": [{"date": "2026-10-01", "value": "4.1"}]}
        orig = market._get
        market._get = fake
        try:
            now = datetime(2026, 10, 5, 9, 10)
            prev = {"fetched_on": "2026-10-05", "series": {"us10y": {"latest": 5.2}, "wti": {"latest": 90.0}},
                    "news": {"NVDA": {}}, "news_window": "w", "errors": {"us2y": "rate limited"}}
            d = market.build("k", {"NVDA"}, now, pause=0, previous=prev)
            self.assertEqual(calls, ["2year"])
            self.assertEqual(d["errors"], {})
            self.assertEqual(d["series"]["us10y"], {"latest": 5.2})
            calls.clear()
            market.build("k", {"NVDA"}, now, pause=0, previous={**prev, "fetched_on": "2026-10-02"})
            self.assertEqual(len(calls), 3)  # yesterday's data is not reused
        finally:
            market._get = orig

    def test_news_retries_do_not_spend_alpha_vantage_calls(self):
        from datetime import datetime
        calls = []
        orig = market._get
        market._get = lambda params, key: calls.append(params["function"]) or {"data": []}

        class Client:
            def news_range(self, symbols, start, end):
                return iter([{"id": 1, "headline": "NVDA shares surge", "symbols": ["NVDA"]}])
        try:
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / "market.json"
                # This morning's file: series fine, news failed, both old retries used up, no news counter.
                path.write_text(json.dumps({"fetched_on": "2026-10-07", "attempts": 2,
                                            "series": {k: {"latest": 1.0} for k in market.SERIES},
                                            "gauges": {"putcall": {"total": 1.0}, "aaii": {"spread": 0}},
                                            "errors": {"news": "premium endpoint"}}))
                now = datetime(2026, 10, 7, 10, 0)
                self.assertEqual(market.refresh(path, {"NVDA"}, "k", now), "fresh")  # no news client: wait
                market.refresh(path, {"NVDA"}, "k", now, Client())
                d1 = json.loads(path.read_text())
                self.assertEqual(calls, [])  # no Alpha Vantage call
                self.assertEqual(d1["errors"], {})
                self.assertEqual(d1["news"]["NVDA"]["sentiment"], 1.0)
                self.assertEqual((d1["attempts"], d1["news_attempts"]), (2, 1))
                self.assertEqual(market.refresh(path, {"NVDA"}, "k", now, Client()), "fresh")
                # Series exhausted with a failure left: a news retry must not re-ask Alpha Vantage.
                path.write_text(json.dumps({"fetched_on": "2026-10-07", "attempts": 2, "series": {},
                                            "gauges": {"putcall": {"total": 1.0}, "aaii": {"spread": 0}},
                                            "errors": {"us2y": "x", "news": "y"}}))
                market.refresh(path, {"NVDA"}, "k", now, Client())
                d2 = json.loads(path.read_text())
                self.assertEqual(calls, [])
                self.assertEqual(sorted(d2["errors"]), ["us2y"])
        finally:
            market._get = orig

    def test_refresh_caps_daily_calls(self):
        from datetime import datetime
        runs = []
        orig = market.build
        market.build = lambda key, symbols, now, **kw: runs.append(1) or {"fetched_on": now.date().isoformat(),
                                                                    "series": {}, "errors": {"us2y": "x"}}
        try:
            with tempfile.TemporaryDirectory() as d:
                path, now = Path(d) / "market.json", datetime(2026, 10, 2, 9, 0)
                for _ in range(5):  # every 10-minute cycle of the day
                    market.refresh(path, {"NVDA"}, "k", now)
                self.assertEqual(len(runs), market.MAX_ATTEMPTS)
                market.refresh(path, {"NVDA"}, "k", datetime(2026, 10, 5, 9, 0))  # next day: fetch again
                self.assertEqual(len(runs), market.MAX_ATTEMPTS + 1)
        finally:
            market.build = orig


def snap(prev, last):
    return {"prevDailyBar": {"c": prev}, "latestTrade": {"p": last}}


class Alerts(unittest.TestCase):
    def test_headline_patterns(self):
        hits = {
            "Acme slashes full-year guidance as demand weakens": ["下调指引"],
            "SEC opens probe into Acme accounting": ["监管调查"],
            "Acme files for Chapter 11 bankruptcy protection": ["破产"],
            "Morgan Stanley downgrades Acme to equal-weight": ["降级"],
            "Acme CEO steps down effective immediately": ["高管离职"],
            "Acme announces $500 million stock offering": ["增发"],
            "Trading halted in Acme shares pending news": ["停牌"],
        }
        for headline, want in hits.items():
            self.assertEqual(alerts.match(headline), want, headline)
        for quiet in ("Acme raises guidance after record quarter", "Analyst upgrades Acme to buy",
                      "Cramer recalls the 2008 crash", "Acme beats estimates; CEO says demand strong"):
            self.assertEqual(alerts.match(quiet), [], quiet)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1), "UP2": series(0.0015, seed=2)}
        self.conf = cfg(stocks={"rsi_max": 101, "top_n": 2})

    def tearDown(self):
        self.tmp.cleanup()

    def run_with(self, snaps=None, headlines=(), positions=(), open_orders=()):
        c = FakeClient(self.closes, positions=list(positions), open_orders=list(open_orders))
        c.snaps, c.headlines = snaps or {}, list(headlines)
        Engine(c, self.conf, Journal(Path(self.tmp.name))).run(today=TODAY)
        log = [json.loads(l) for l in (Path(self.tmp.name) / "trades.jsonl").read_text().splitlines()]
        return c, log

    def test_market_breaker_blocks_buys_and_options_and_tightens(self):
        held = {"symbol": "UP1", "asset_class": "us_equity", "qty": "10", "avg_entry_price": "100",
                "current_price": "200", "market_value": "2000"}
        old_stop = {"id": "s1", "symbol": "UP1", "side": "sell", "type": "stop", "qty": "10",
                    "stop_price": "170.00", "client_order_id": "hero-stop-1"}
        c, log = self.run_with(snaps={"SPY": snap(500, 487)}, positions=[held], open_orders=[old_stop])
        kinds = [e["kind"] for e in log]
        self.assertIn("circuit", kinds)
        self.assertFalse([o for o in c.orders if o["side"] == "buy"])  # no stock buys, no options
        self.assertIn("buy_blocked", kinds)
        self.assertEqual(c.cancelled, ["s1"])
        new = [o for o in c.orders if o["type"] == "stop"]
        self.assertEqual(new[0]["stop_price"], "194.00")  # 3% under the 200 current price
        self.assertEqual(c.closed, [])  # the breaker never sells by itself

    def test_breaker_ignores_the_stale_snapshot_before_the_first_trade(self):
        # 11-06 09:30:28: before SPY's first IEX trade the snapshot's dailyBar was still yesterday's bar and
        # prevDailyBar the day before, so 735 read -4.1% against the 11-04 close on a +0.3% day.
        yesterday = (TODAY - timedelta(days=1)).isoformat()
        stale = {"dailyBar": {"t": f"{yesterday}T05:00:00Z", "c": 733.0, "o": 765.0, "l": 731.0},
                 "prevDailyBar": {"c": 766.8}, "latestTrade": {"p": 735.0}}
        self.assertAlmostEqual(alerts.day_move(stale, TODAY.isoformat()), 735.0 / 733.0 - 1)
        self.assertAlmostEqual(alerts.day_move(stale), 735.0 / 766.8 - 1)  # the old reading, without the date
        c, log = self.run_with(snaps={"SPY": stale})
        self.assertNotIn("circuit", [e["kind"] for e in log])
        self.assertTrue([o for o in c.orders if o["side"] == "buy"])  # buying went on as usual
        fresh = {"dailyBar": {"t": f"{TODAY.isoformat()}T05:00:00Z", "c": 487.0, "o": 499.0, "l": 486.0},
                 "prevDailyBar": {"c": 500.0}, "latestTrade": {"p": 487.0}}
        c, log = self.run_with(snaps={"SPY": fresh})
        self.assertIn("circuit", [e["kind"] for e in log])  # a real -2.6% day still trips it

    def test_news_alert_blocks_that_name_only_and_is_logged_once(self):
        h = {"id": 7, "headline": "UP1 slashes outlook on weak orders", "symbols": ["UP1"], "source": "benzinga",
             "url": "https://example.com/7", "created_at": "2026-10-01T12:00:00Z"}
        c, log = self.run_with(headlines=[h])
        bought = {o["symbol"] for o in c.orders if o["side"] == "buy" and o["type"] == "market"}
        self.assertNotIn("UP1", bought)
        self.assertTrue(bought)  # the other targets are still bought
        self.assertEqual([e["matched"] for e in log if e["kind"] == "news_alert"], [["下调指引"]])
        _, log2 = self.run_with(headlines=[h])  # same headline next cycle: no second alert
        self.assertEqual(sum(e["kind"] == "news_alert" for e in log2), 1)

    def test_stock_drop_tightens_stop_without_selling(self):
        held = {"symbol": "UP1", "asset_class": "us_equity", "qty": "10", "avg_entry_price": "100",
                "current_price": "90", "market_value": "900"}
        c, log = self.run_with(snaps={"UP1": snap(100, 90)}, positions=[held])
        self.assertIn("stock_drop_alert", [e["kind"] for e in log])
        stop = [o for o in c.orders if o["type"] == "stop"][0]
        self.assertEqual(stop["stop_price"], "87.30")
        self.assertEqual(c.closed, [])


class ResearchShort(unittest.TestCase):
    def test_runs_on_both_universes_with_late_listings(self):
        from hero import research_short as rs

        class Bars:
            def daily_bars(self, symbols, start):
                out = {}
                for k, sym in enumerate(symbols):
                    xs = series(0.0004 * (k % 5 - 2), 700, k)
                    late = 200 if k % 7 == 3 else 0  # some names list part-way through
                    out[sym] = bars(xs)[late:]
                return out
        rep = rs.run(Bars(), Path(__file__).resolve().parent.parent)
        self.assertEqual(set(rep["results"]), {"Claude", "Claude-500"})
        for r in rep["results"].values():
            self.assertEqual(set(r["variants"]), {"long_only", "short_leg", "long_short", "bear_short", "bear_inverse"})
            self.assertTrue(all(v["days"] > 100 for v in r["variants"].values()))
        self.assertIn("做空研究回测", rs.markdown(rep))


class ResearchUniverse(unittest.TestCase):
    def test_dynamic_pool_uses_only_past_liquidity(self):
        from hero import research_universe as ru

        class Fake:
            def assets(self):
                return [{"symbol": s, "tradable": True, "marginable": True, "shortable": True, "fractionable": True,
                         "exchange": "NYSE"} for s in ("AAA", "BBB", "CCC", "DDD")] + \
                       [{"symbol": "BRK.B", "tradable": True, "marginable": True, "shortable": True,
                         "fractionable": True, "exchange": "NYSE"}]

            def daily_bars(self, symbols, start):
                out = {}
                for k, sym in enumerate(symbols):
                    bs = bars(series(0.0003 * (k % 4 - 1), 900, k))
                    for i, b in enumerate(bs):
                        # DDD becomes the most traded name only in the second half
                        b["v"] = 1e7 if (sym == "DDD" and i > 600) else 1e5 * (10 - k)
                    out[sym] = bs
                return out
        self.assertNotIn("BRK.B", ru.candidates(Fake()))
        c = Fake()
        syms = ["AAA", "BBB", "CCC", "DDD", "SPY"]
        dates, closes, dvol = ru.align(c.daily_bars(syms, "2020-01-01"), "SPY")
        firsts = {s: 0 for s in syms}
        pools = ru.monthly_pools(dates, closes, dvol, firsts, ["AAA", "BBB", "CCC", "DDD"], 1, 300)
        early, late = pools[min(pools)], pools[max(pools)]
        self.assertNotEqual(early, ["DDD"])
        self.assertEqual(late, ["DDD"])  # picked up once it became liquid, not before
        rep = ru.run(c, Path(__file__).resolve().parent.parent)
        self.assertEqual(len(rep["results"]["Claude"]["variants"]), 3)
        self.assertIn("股票池回测", ru.markdown(rep))


class ResearchS500(unittest.TestCase):
    def test_restart_rule_replay(self):
        from hero import research_s500 as r5
        self.assertEqual(r5.attempts([0.1, 0.1]), {"attempts": 1, "final_attempt_multiple": 1.21, "net_per_500": 105.0})
        # -50% ends attempt 1; attempt 2 starts fresh at $500 and doubles: $1000 - $1000 allocated = 0
        self.assertEqual(r5.attempts([-0.5, 1.0]), {"attempts": 2, "final_attempt_multiple": 2.0, "net_per_500": 0.0})
        p = r5.params(10, 2)
        self.assertEqual((p["trend_sma"], p["top_n"], p["gross_exposure"]), (20, 2, 0.9))


class FreshData(unittest.TestCase):
    """2027-01-01 (claude-c, 12-31): nothing changes by itself on data that stopped more than three sessions ago."""
    def test_sessions_behind(self):
        from hero import fresh
        at = lambda d, h=9, m=30: datetime(*map(int, d.split("-")), h, m)                             # noqa: E731
        self.assertEqual(fresh.finished(at("2027-01-01")), date(2026, 12, 31))                       # a holiday
        self.assertEqual(fresh.finished(at("2027-01-04", 15, 59)), date(2026, 12, 31))               # the day is not over
        self.assertEqual(fresh.finished(at("2027-01-04", 16, 0)), date(2027, 1, 4))
        self.assertEqual(fresh.finished(at("2026-12-24", 13, 0)), date(2026, 12, 24))                # early close
        self.assertEqual(fresh.finished(datetime(2027, 1, 4, 20, 59, tzinfo=timezone.utc)), date(2026, 12, 31))   # 15:59 in New York
        self.assertEqual([fresh.behind(d, at("2027-01-02", 11)) for d in ("2026-12-31", "2026-12-28", "2026-12-24")], [0, 3, 4])
        self.assertEqual([fresh.usable(d, at("2027-01-02", 11)) for d in ("2026-12-31", "2026-12-28T05:00:00Z", "2026-12-24", "", None)],
                         [True, True, False, False, False])
        self.assertEqual(fresh.behind("2026-11-06", at("2026-12-26", 11)), 33)                       # the option prices found on 12-26
        self.assertTrue(fresh.usable("2026-12-31", fresh.end_of("2027-01-02")))


class FrozenRules(unittest.TestCase):
    """2027-01-01 (claude-c, 12-31): a copy of the rules that does not move, and what it would have made."""
    def test_every_change_since_the_copy_is_explained_and_has_its_stand_in(self):
        from hero import frozen
        root = Path(__file__).resolve().parent.parent
        # before the open of DAY: run `python3 -m hero.frozen freeze` again. After it: say what changed in changes.json, and open
        # the paper ledger that goes on with the frozen rule (a change in the trading code: `python3 -m hero.frozen declare ...`)
        self.assertEqual(frozen.problems(root), [])

    def test_the_rules_from_before_12_08_go_on_on_paper(self):
        from hero import frozen, goal, notify
        by = frozen.ledgers(json.loads((Path(__file__).resolve().parent.parent / "config" / "s500.json").read_text()))
        self.assertEqual([x for pair in frozen.BEFORE.items() for x in pair if x not in by], [])
        self.assertTrue(all(by[t].get("plan_only") and not by[t].get("stop_entries") for t in frozen.BEFORE.values()))
        for size, entry in (("500", None), ("1000", "09:35")):                           # as the two ledgers were on 12-08: all in, by rounds
            old, now = by[f"spy0dte-near-old-plan-{size}"], by[f"spy0dte-near-{size}"]
            self.assertEqual((old["fraction"], old["start"], old.get("entry")), (1.0, int(size), entry))
            same = lambda s: {k: v for k, v in frozen.rule(s).items() if k not in ("fraction", "equity_stake")}   # noqa: E731
            self.assertEqual(same(old), same(now))
            self.assertEqual(notify.direction(old["id"]), "spy0dte-near")
        self.assertEqual([goal.method(x) for x in ("spy0dte-near-old-plan-500", "spy0dte-near-old-plan-1000")], list(goal.SAME_TRADES) * 2)

    def repo(self, tmp):
        root = Path(tmp)
        for d in ("config", "hero", "journal", "journal-s500"):
            (root / d).mkdir()
        (root / "hero" / "engine.py").write_text("from hero import stops, journal\n")
        (root / "hero" / "stops.py").write_text("X = 1\n")
        (root / "hero" / "journal.py").write_text("Y = 1\n")
        self.main = {"name": "Claude", "stocks": {"top_n": 5}, "evolve_shadow": {"path": []}}
        self.multi = {"name": "x", "sleeves": {"fill_wait_s": 60, "list": [
            {"id": "near-500", "name": "a", "equity_stake": 0.003}, {"id": "near-plan-500", "equity_stake": 0.005, "plan_only": True},
            {"id": "dip-500", "stop_entries": True, "fraction": 0.5}, {"id": "dip-plan-500", "plan_only": True, "fraction": 0.5}]}}
        self.save(root)
        return root

    def save(self, root):
        (root / "config" / "strategy.json").write_text(json.dumps(self.main))
        (root / "config" / "s500.json").write_text(json.dumps(self.multi))

    def test_a_difference_needs_a_line_and_a_ledger_that_sends_orders_a_stand_in(self):
        from hero import frozen
        before, after = datetime(2027, 1, 3, 20, 0), datetime(2027, 1, 11, 18, 0)
        with tempfile.TemporaryDirectory() as tmp:
            root = self.repo(tmp)
            frozen.freeze(root, before)
            self.assertEqual(sorted(frozen.read(root)["meta"]["code"]), ["hero/engine.py", "hero/stops.py"])     # what only writes records is not a rule
            self.assertEqual(frozen.problems(root, after), [])
            # words, the weekly shadow, a paper ledger and a new paper ledger are not rule changes
            self.main["evolve_shadow"]["path"].append("moved")
            led = self.multi["sleeves"]["list"]
            led[0]["name"], led[3]["fraction"] = "b", 1.0
            led.append({"id": "new-plan-500", "plan_only": True})
            (root / "hero" / "journal.py").write_text("Y = 2\n")
            self.save(root)
            self.assertEqual(frozen.problems(root, after), [])
            # a ledger that sends orders is changed, one that did not starts to, a main setting and a code file move
            led[0]["equity_stake"] = 0.01
            led[2].pop("stop_entries")
            self.main["stocks"]["top_n"] = 4
            (root / "hero" / "stops.py").write_text("X = 2\n")
            self.save(root)
            self.assertEqual([(d["account"], d["what"], d["kind"]) for d in frozen.differences(root)],
                             [("main", "stocks", "rule"), ("multi", "dip-500", "new"), ("multi", "near-500", "real"), ("code", "hero/stops.py", "rule")])
            self.assertEqual(len(frozen.problems(root, after)), 4)
            self.assertTrue(all("freeze" in x for x in frozen.problems(root, before)))                           # before the open: just take it again
            path = frozen.home(root) / "changes.json"
            say = [{"from": "2027-01-11", "account": "multi", "what": "near-500", "stand_in": "near-plan-500", "why": "w"},
                   {"from": "2027-01-11", "account": "multi", "what": "dip-500", "why": "w"},
                   {"from": "2027-01-11", "account": "main", "what": "stocks", "stand_in": "research/old-main.json", "why": "w"}]
            path.write_text(json.dumps(say))
            self.assertIn("hero/stops.py", frozen.declare(root, "hero/stops.py", "只是改名", after))
            got = frozen.problems(root, after)
            self.assertEqual(len(got), 2)                                                # near-plan-500 bets 0.5%, not the frozen 0.3%; no file for the main account
            self.assertIn("near-500 改了", got[0] + got[1])
            led[1]["equity_stake"] = 0.003
            self.save(root)
            (root / "research").mkdir()
            (root / "research" / "old-main.json").write_text("{}")
            self.assertEqual(frozen.problems(root, after), [])
            (root / "hero" / "stops.py").write_text("X = 3\n")                           # a second edit of the same file needs its own line
            self.assertEqual(len(frozen.problems(root, after)), 1)
            with self.assertRaises(SystemExit):
                frozen.freeze(root, datetime(2027, 1, 4, 9, 30))                         # from the open on the copy stays as it is
            meta = json.loads((frozen.home(root) / "meta.json").read_text())
            (frozen.home(root) / "meta.json").write_text(json.dumps({**meta, "closed": True}))
            self.assertEqual(frozen.problems(root, after), [])

    def test_what_each_side_made(self):
        from hero import frozen
        with tempfile.TemporaryDirectory() as tmp:
            root = self.repo(tmp)
            frozen.freeze(root, datetime(2027, 1, 3, 20, 0))
            self.assertEqual(frozen.lines(frozen.compare(root, "2027-01-03")), ["- 2027-01-04 起算，还没有数。"])
            head = "date,equity,cash,generation,benchmark,as_of\n"
            (root / "journal" / "equity.csv").write_text(head + "2026-12-31,90000,0,6,720.00,x\n2027-01-04,90900,0,6,727.20,x\n2027-01-08,90450,0,6,734.40,x\n")
            (root / "journal-s500" / "equity.csv").write_text(head + "2026-12-31,48000,0,0,429.00,x\n2027-01-08,48300,0,0,430.00,x\n")
            t = lambda day, paid, got=None, **kw: {"tid": f"{day}-1", "sym": "S1", "qty": 1, "asset": "option", "opened": f"{day} 10:00", "paid": paid,   # noqa: E731
                                                   **({"proceeds": got} if got is not None else {}), **kw}
            real = {"near-500": {"closed": [t("2027-01-04", 100, 400), t("2027-01-06", 100, 50)], "open": []},
                    "spy0dte-near-500": {"closed": [t("2026-12-31", 100, 900), t("2027-01-05", 100, 250)], "open": []}}
            plan = {"near-plan-500": {"closed": [t("2027-01-05", 10, 500), t("2027-01-06", 50, 20)], "open": []},
                    "spy0dte-near-old-plan-500": {"closed": [t("2027-01-05", 500, 1250)], "open": []},
                    "wk-trend-plan-500": {"closed": [], "open": [t("2027-01-04", 300, bid=1.2), t("2027-01-08", 90, sym="S2")]}}
            (root / "journal-s500" / "sleeves.json").write_text(json.dumps({"sleeves": real}))
            (root / "journal-s500" / "sleeves_plan.json").write_text(json.dumps({"sleeves": plan}))
            res = frozen.compare(root, "2027-01-08")
            self.assertEqual((res["actual"], res["frozen"]), ({"main": 450.0, "multi": 300.0},) * 2)              # nothing has changed: one and the same
            self.assertAlmostEqual(res["spy"], 0.02)
            self.assertEqual((res["before"]["near"], res["before"]["near_real"], res["before"]["stopped"], res["before"]["stopped_n"]), (750.0, 150.0, -180.0, 2))
            self.assertEqual(res["before"]["multi"], 300 - 150 + 750 - 180)               # its bid of 1.20 against 300 paid; no bid yet: at cost
            said = "\n".join(frozen.lines(res))
            self.assertIn("到现在没有改过买卖规则", said)
            self.assertIn("合计 +$750", said)
            self.assertIn("同期标普：+2.00%，放在同样多的钱上是 +$2,760", said)
            # from the day of a change the frozen side leaves the ledger's own entries and takes the stand-in's
            (root / "research").mkdir()
            (root / "research" / "old-main.json").write_text(json.dumps({"2027-01-07": -200, "2027-01-08": -250, "2027-01-11": 999}))
            (frozen.home(root) / "changes.json").write_text(json.dumps([
                {"from": "2027-01-06", "account": "multi", "what": "near-500", "stand_in": "near-plan-500", "why": "押多了一倍"},
                {"from": "2027-01-07", "account": "main", "what": "stocks", "stand_in": "research/old-main.json", "why": "拿四只"}]))
            res = frozen.compare(root, "2027-01-08")
            self.assertEqual(res["frozen"], {"main": 450.0 - 250, "multi": 300.0 - (-50) + (-30)})
            said = "\n".join(frozen.lines(res))
            self.assertIn("自己更新的比它多 $230。", said)
            self.assertIn("- 01-06 改了 near-500：押多了一倍；照旧规则到现在多 $20。", said)
            self.assertIn("- 01-07 改了 stocks：拿四只；照旧规则到现在少 $250。", said)


class DynamicUniverse(unittest.TestCase):
    class Broker:
        def assets(self):
            return [{"symbol": s, "tradable": True, "marginable": True, "shortable": True, "fractionable": True,
                     "exchange": "NASDAQ"} for s in ("BIG", "MID", "SMALL", "CHEAP", "NEW")]

        last = date(2026, 10, 1)
        asked = ()

        def daily_bars(self, symbols, start, adjustment="all", feed="iex", end=None):
            self.asked = (feed, end)
            spec = {"BIG": (300, 50, 1e7), "MID": (300, 50, 1e6), "SMALL": (300, 50, 1e4),
                    "CHEAP": (300, 5, 1e9), "NEW": (100, 50, 1e9)}  # (days, price, volume)
            return {s: [{"t": f"{self.last - timedelta(days=spec[s][0] - 1 - i)}T04:00:00Z", "c": spec[s][1], "v": spec[s][2]}
                        for i in range(spec[s][0])] for s in symbols if s in spec}

    def test_build_ranks_by_dollar_volume_with_filters(self):
        from datetime import datetime
        from hero import universe
        broker = self.Broker()
        d = universe.build(broker, 2, datetime(2026, 10, 2, 9, 0))
        self.assertEqual(d["stocks"], ["BIG", "MID"])  # CHEAP under $10, NEW under a year: excluded
        # every exchange's volume, up to the session before: 10-02's own bar begins at 04:00 UTC (05:00 in winter)
        self.assertEqual(broker.asked, ("sip", "2026-10-02T03:59:59Z"))
        self.assertEqual(universe.before(datetime(2027, 1, 4, 14, 2, tzinfo=timezone.utc)), "2027-01-04T04:59:59Z")
        self.assertEqual(d["month"], "2026-10")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "universe.json"
            self.assertTrue(universe.refresh(path, self.Broker(), 2, datetime(2026, 10, 2)).startswith("built"))
            self.assertEqual(universe.refresh(path, self.Broker(), 2, datetime(2026, 10, 20)), "fresh")
            self.assertTrue((Path(tmp) / "universe" / "2026-10.json").exists())
            self.assertIn("SPY", universe.symbols(universe.load(path)))
            # 2027-01-01: bars that stopped more than three sessions ago do not make a new month's list
            self.assertEqual(d["data_to"], "2026-10-01")
            kept = path.read_text()
            with self.assertRaisesRegex(RuntimeError, "end on 2026-10-01"):
                universe.refresh(path, self.Broker(), 2, datetime(2026, 11, 2, 9, 0))
            self.assertEqual(path.read_text(), kept)

    def test_held_name_outside_the_pool_is_sold_when_the_account_is_ours(self):
        closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1), "OLD": series(0.003, seed=9)}
        held = {"symbol": "OLD", "asset_class": "us_equity", "qty": "2", "market_value": "500",
                "avg_entry_price": "100", "current_price": "250"}
        conf = cfg(stocks={"rsi_max": 101, "top_n": 1})
        conf["universe"] = ["SPY", "UP1"]
        with tempfile.TemporaryDirectory() as d:
            c = FakeClient(closes, positions=[held])
            Engine(c, conf, Journal(Path(d))).run(today=TODAY)
            self.assertEqual(c.closed, [])  # not ours without owns_account: left alone
        with tempfile.TemporaryDirectory() as d:
            c = FakeClient(closes, positions=[held])
            Engine(c, {**conf, "owns_account": True}, Journal(Path(d))).run(today=TODAY)
            self.assertEqual(c.closed, ["OLD"])  # strongest momentum, but no longer in the pool
            self.assertIn("不在股票池", (Path(d) / "trades.jsonl").read_text())

    def test_config_falls_back_to_static_list(self):
        from hero import __main__ as cli
        conf = {"universe": ["A"], "dynamic_universe": {"size": 100}}
        orig = cli.UNIVERSE
        try:
            cli.UNIVERSE = Path("/nonexistent/universe.json")
            self.assertEqual(cli.apply_dynamic_universe(conf)["universe"], ["A"])
        finally:
            cli.UNIVERSE = orig


class PoolFilters(unittest.TestCase):
    def test_funds_excluded_and_share_classes_merged(self):
        from hero import research_universe as ru

        class Assets:
            def assets(self):
                base = {"tradable": True, "marginable": True, "shortable": True, "fractionable": True, "exchange": "NASDAQ"}
                return [{**base, "symbol": s, "name": n} for s, n in (
                    ("TQQQ", "ProShares UltraPro QQQ"), ("SQQQ", "ProShares UltraPro Short QQQ"),
                    ("TLT", "iShares 20+ Year Treasury Bond ETF"), ("IBIT", "iShares Bitcoin Trust ETF"),
                    ("GOOGL", "Alphabet Inc. Class A Common Stock"), ("GOOG", "Alphabet Inc. Class C Capital Stock"),
                    ("NVDA", "NVIDIA Corporation Common Stock"))]
        c = ru.candidates(Assets())
        self.assertEqual(sorted(c), ["GOOG", "GOOGL", "NVDA"])
        pool = ru.top_by_company([(5.0, "GOOGL"), (4.0, "GOOG"), (3.0, "NVDA")], c, 2)
        self.assertEqual(pool, ["GOOGL", "NVDA"])  # GOOG is the same company


class ResearchEarnings(unittest.TestCase):
    def test_reaction_day_and_summary(self):
        from datetime import datetime
        from hero import research_earnings as re_
        dates = ["2026-01-05", "2026-01-06", "2026-01-07"]
        pre = datetime(2026, 1, 6, 7, 2, tzinfo=re_.ET)
        post = datetime(2026, 1, 6, 16, 5, tzinfo=re_.ET)
        self.assertEqual(re_.reaction_index(dates, pre), 1)   # before the open: reacts that day
        self.assertEqual(re_.reaction_index(dates, post), 2)  # after the close: reacts next day
        self.assertIsNone(re_.reaction_index(dates, datetime(2026, 1, 7, 16, 30, tzinfo=re_.ET)))
        block = {"form": ["8-K", "8-K", "10-Q"], "filingDate": ["2026-01-06", "2026-01-08", "2026-01-06"],
                 "acceptanceDateTime": ["2026-01-06T21:05:00.000Z", "2026-01-08T12:00:00.000Z", "2026-01-06T21:00:00.000Z"],
                 "items": ["2.02,9.01", "5.02", ""]}
        self.assertEqual([t.hour for t in re_._item_202(block, "2026-01-01")], [16])
        ev = [{"symbol": "X", "move": m, "gap": m, "reaction_day": "2026-01-06", "timing": "after close",
               "implied_move": 0.05, "ratio": abs(m) / 0.05, "mom126": mo, "cheapness": c}
              for m, mo, c in [(0.2, 0.5, 0.5), (-0.02, 0.1, 1.0), (0.03, -0.1, 1.2)] * 12]
        s = re_.summarize({"events": ev})
        self.assertEqual((s["big"], s["big_up"]), (12, 12))
        self.assertEqual(s["by_mom126"][2]["rate"], 1.0)  # the strong-momentum third holds every big up-move
        self.assertIn("超过预期", re_.markdown({"generated": "2026-10-02", "symbols": 1, "since": "2021", "missing": []}, s))


class ResearchLottery(unittest.TestCase):
    def test_costs_strikes_and_bankroll(self):
        from hero import research_lottery as rl
        self.assertAlmostEqual(rl.entry_cost(0.05), 0.06)    # at least a cent of spread
        self.assertAlmostEqual(rl.exit_value(2.0), 1.8)
        self.assertEqual(rl.pick_strike([100, 105, 110], 104), 105)
        self.assertIsNone(rl.pick_strike([100], 120))
        names = rl.strategies({"spot": 100.0, "implied_move": 0.05})
        self.assertAlmostEqual(names["预期波动 2 倍处"], 110.0)
        trades = [{"strategy": "价外 10%", "reaction_day": f"2025-0{i}-01", "ret_reaction": r, "ret_expiry": -1.0}
                  for i, r in enumerate([-1.0, -1.0, 19.0], 1)]
        s = rl.summarize(trades)["价外 10%"]["ret_reaction"]
        self.assertEqual((s["n"], s["hit_rate"], s["best"]), (3, 0.333, 19.0))
        self.assertAlmostEqual(s["bank_500"], 500 * 0.9 * 0.9 * (1 + 0.1 * 19), delta=1)  # 10% of balance per bet
        self.assertIn("持有到期", rl.markdown({"generated": "d", "source": "x", "events": 3, "slippage": 0.1, "bet": 0.1},
                                          rl.summarize(trades)))
        self.assertIn("ret_tp5", dict(rl.EXITS))


class ResearchFlow(unittest.TestCase):
    def test_signal_needs_both_surge_and_breakout(self):
        from hero import research_flow as rf
        self.assertEqual(rf.months("2024-01-15", "2024-03-02")[-1], ("2024-03-01", "2024-03-02"))
        dates = [f"d{i:03d}" for i in range(40)]
        closes = [100.0] * 25 + [101.0, 99.0, 102.0] + [100.0] * 12
        vol = {d: 10.0 for d in dates}
        vol["d025"] = 50.0   # surge on a breakout day -> signal
        vol["d026"] = 50.0   # surge without a breakout -> nothing
        sig, brk = rf.signals(dates, closes, vol)
        self.assertEqual([dates[i] for i in sig], ["d025"])
        self.assertIn(27, brk)  # breakout without a surge
        self.assertAlmostEqual(rf.forward([100.0, 110.0, 121.0], [0], 2)[0], 0.21)


class ResearchRatchet(unittest.TestCase):
    def test_switches_after_a_hit_and_caps_the_loss(self):
        from hero import research_ratchet as rr
        days = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
        idx = rr.growth_index(days, [0.0, 0.0, 0.10, 0.0])
        self.assertAlmostEqual(rr.value_at(idx, days, "2025-01-06"), 1.1)
        self.assertEqual(rr.value_at(idx, days, "2024-12-31"), 1.0)
        evs = [{"reaction_day": "2025-01-03", "ret": -1.0}, {"reaction_day": "2025-01-03", "ret": 19.0},
               {"reaction_day": "2025-01-07", "ret": -1.0}]
        w = rr.window(evs, idx, days, "2025-01-02", "2025-01-07", stake=10, budget=100)
        # core 400 * 1.1; pot 100 - 10 + 190 = 280, switched on 01-03 then +10%; the last bet is never placed
        self.assertTrue(w["hit"])
        self.assertAlmostEqual(w["final"], 400 * 1.1 + 280 * 1.1)
        loss = rr.window([{"reaction_day": "2025-01-03", "ret": -1.0}] * 20, idx, days, "2025-01-02", "2025-01-07", 10, 100)
        self.assertAlmostEqual(loss["final"], 400 * 1.1)  # the most it can lose is the lottery budget
        weekly = rr.pick([{"reaction_day": "2025-01-06", "mom126": 0.1}, {"reaction_day": "2025-01-07", "mom126": 0.5}], "weekly")
        self.assertEqual([e["mom126"] for e in weekly], [0.5])


class LotterySleeve(unittest.TestCase):
    def test_schedule_pick_and_contract(self):
        from datetime import date
        from hero import lottery as lot
        fri = date(2026, 10, 9)
        self.assertEqual(lot.schedule({"date": "2026-10-09", "time": "pre-market"}), (date(2026, 10, 8), fri))
        self.assertEqual(lot.schedule({"date": "2026-10-09", "time": "post-market"}), (fri, date(2026, 10, 12)))
        self.assertEqual(lot.schedule({"date": "2026-10-12", "time": "unknown"}), (fri, date(2026, 10, 13)))
        cal = {"reports": {"A": [{"date": "2026-10-08", "time": "post-market"}],
                           "B": [{"date": "2026-10-09", "time": "pre-market"}],
                           "C": [{"date": "2026-10-20", "time": "post-market"}]}}
        pick = lot.pick_for_week(cal, {"A": 0.5, "B": 0.9, "C": 2.0}, date(2026, 10, 5))
        self.assertEqual((pick["symbol"], pick["entry"], pick["exit"]), ("B", "2026-10-08", "2026-10-09"))
        p = lot.settings({})
        cs = [{"symbol": f"K{k}", "strike_price": str(k)} for k in (105, 110, 115, 130)]
        snaps = {"K110": {"latestQuote": {"ap": 0.80}}, "K115": {"latestQuote": {"ap": 0.40}},
                 "K130": {"latestQuote": {"ap": 0.05}}}
        c, ask = lot.choose_contract(cs, snaps, 100.0, p)
        self.assertEqual((c["symbol"], ask), ("K115", 0.40))  # 110 costs $80 > $50, so walk out to 115

    def test_ledger_stops(self):
        from hero import lottery as lot
        with tempfile.TemporaryDirectory() as d:
            L = lot.Ledger(Path(d) / "lottery.json", lot.settings({}))
            L.opened({"symbol": "X", "cost": 40.0})
            self.assertEqual(L.reserve(), 160.0)
            L.closed(0.0, "d1")
            self.assertTrue(L.active)
            L.opened({"symbol": "Y", "cost": 20.0})
            L.closed(400.0, "d2")  # 20x
            self.assertFalse(L.active)
            self.assertIn("中奖", L.d["done"])
            self.assertEqual(L.reserve(), 0.0)  # everything goes back to the momentum book

    def test_engine_buys_late_on_entry_day_and_sells_after_the_report(self):
        from datetime import datetime, timedelta
        from hero import lottery as lot
        today = TODAY  # 2026-10-01, a Thursday
        cal = {"fetched_on": today.isoformat(),
               "reports": {"UP1": [{"date": (today + timedelta(days=1)).isoformat(), "time": "pre-market"}]}}
        closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
        spot = closes["UP1"][-1]

        class Broker(FakeClient):
            def option_contracts(self, und, **kw):
                exp = kw["expiration_date_gte"]
                return [{"symbol": f"{und}C{k}", "strike_price": str(k), "expiration_date": exp, "type": "call"}
                        for k in (round(spot * 1.12, 2), round(spot * 1.2, 2))]

            def option_snapshots(self, symbols):
                return {s: {"latestQuote": {"bp": getattr(self, "bid", 0.3), "ap": 0.35}} for s in symbols}
        conf = {**cfg(stocks={"rsi_max": 101, "top_n": 1}, options={"enabled": False}),
                "lottery": {"enabled": True, "budget": 200, "stake_max": 50}}
        with tempfile.TemporaryDirectory() as d:
            early = Broker(closes)
            Engine(early, conf, Journal(Path(d)), earnings=cal).run(today=today, now=datetime(2026, 10, 1, 11, 0))
            self.assertFalse([o for o in early.orders if o.get("type") == "limit"])  # picked, but not bought before 15:30
            late = Broker(closes)
            Engine(late, conf, Journal(Path(d)), earnings=cal).run(today=today, now=datetime(2026, 10, 1, 15, 40))
            calls = [o for o in late.orders if o.get("type") == "limit"]
            self.assertEqual([(o["qty"], o["limit_price"]) for o in calls], [("1", "0.35")])
            ledger = json.loads((Path(d) / "lottery.json").read_text())
            self.assertEqual((ledger["pot"], ledger["open"]["exit"]), (165.0, "2026-10-02"))
            # Next day: the call is held as a position with a big loss; the normal stop rules must not touch it,
            # the sleeve sells it at the open after the report.
            pos = {"symbol": ledger["open"]["symbol"], "asset_class": "us_option", "unrealized_plpc": "-0.9", "qty": "1"}
            nxt = Broker(closes, positions=[pos])
            nxt.bid = 3.5  # it paid off
            Engine(nxt, conf, Journal(Path(d)), earnings=cal).run(today=today + timedelta(days=1),
                                                                  now=datetime(2026, 10, 2, 9, 35))
            self.assertEqual(nxt.closed, [pos["symbol"]])
            ledger = json.loads((Path(d) / "lottery.json").read_text())
            self.assertEqual(ledger["bets"][0]["ret"], 9.0)
            self.assertIn("中奖", ledger["done"])
            log = (Path(d) / "trades.jsonl").read_text()
            self.assertIn("lottery_pick", log)
            self.assertIn("lottery_result", log)


class ResearchHero(unittest.TestCase):
    def test_attempts_end_at_target_or_loss_line(self):
        from hero import research_hero as rh
        d = ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"]
        stream = [(d[1], -0.5), (d[2], 9.0), (d[3], 1.0)]
        self.assertEqual(rh.play(stream, d[0], 10)[0], "zero")             # -50% crosses the 40% line
        self.assertEqual(rh.play(stream, d[1], 10)[:2], ("hero", d[2]))    # a fresh attempt from d1 hits 10x
        seq = rh.sequential(stream, d[0], 10)
        self.assertEqual((seq["heroes"], seq["zeros"], seq["median_days_to_hero"]), (1, 1, 1))
        mix = rh.mixed([(d[1], 2.0), (d[5], 5.0)], [(d[2], 1.0), (d[3], 1.0)], 3.0)
        self.assertEqual(rh.play(mix, d[0], 10)[:2], ("hero", d[3]))  # 3x, then the second leg doubles twice


class Research0DTE(unittest.TestCase):
    def test_symbols_strikes_and_exits(self):
        from hero import research_0dte as z
        self.assertEqual(z.occ("SPY", "2024-02-01", "C", 495.0), "SPY240201C00495000")
        self.assertEqual(z.strike_for(490.2, "C", 0.003), 492.0)   # rounded outward
        self.assertEqual(z.strike_for(490.2, "P", 0.003), 488.0)
        bars = {"10:00": {"c": 0.10, "h": 0.10}, "11:00": {"c": 0.20, "h": 0.60}, "15:30": {"c": 0.05, "h": 0.05}}
        self.assertAlmostEqual(z.trade(bars, "10:00", 5), 4.0)     # cost 0.11, the 0.60 high reaches 5x (0.55)
        self.assertAlmostEqual(z.trade(bars, "10:00", 10), (0.04 / 0.11) - 1)  # never 10x: out at 15:30 minus a cent
        self.assertIsNone(z.trade(bars, "12:00", 3))               # nothing traded within 5 minutes of 12:00
        self.assertEqual(z.at_or_after({"10:03": {}}, "10:00")[0], "10:03")


class ResearchEvents(unittest.TestCase):
    def test_events_from_headlines(self):
        from hero import research_events as ev
        days = ["2026-08-20", "2026-08-21", "2026-10-05", "2026-10-06", "2026-10-07"]
        items = [
            {"symbols": ["MRVL"], "created_at": "2026-08-20T12:00:00Z", "headline": "Marvell to host investor day on October 6"},
            {"symbols": ["MRVL"], "created_at": "2026-10-06T15:00:00Z", "headline": "Marvell stock rallies following investor day targets"},
            {"symbols": ["MRVL"], "created_at": "2026-10-06T21:00:00Z", "headline": "Marvell investor day recap"},
            {"symbols": ["MRVL", "A", "B", "C"], "created_at": "2026-10-06T15:00:00Z", "headline": "Investor day roundup"},
            {"symbols": ["MRVL"], "created_at": "2026-10-05T15:00:00Z", "headline": "Why Marvell stock is tanking today"},
        ]
        es = ev.find_events(items, "MRVL", days)
        self.assertEqual(len(es), 1)
        self.assertEqual((es[0]["reaction_day"], es[0]["kind"], es[0]["pre_announced"]), ("2026-10-06", "investor", True))
        self.assertEqual(ev.reaction_day("2026-10-05T20:30:00Z", days), "2026-10-06")   # 16:30 ET -> next day
        self.assertEqual(ev.kind_of("Apple unveils iPhone at keynote"), "product")
        self.assertEqual(ev.half_bank([{"reaction_day": "a", "ret_tp5": 4.0}, {"reaction_day": "b", "ret_tp5": -1.0}], "ret_tp5"),
                         {"final": 750, "best": 1500, "zeros": 0, "heroes": 0})


class ResearchNewsChains(unittest.TestCase):
    def test_a_news_history_that_came_back_short_is_said_out_loud(self):
        from hero import research_news_chains as nc
        whole = nc.news_from({"AAA": "2024-02-01", "BBB": "2024-02-03", "CCC": "2024-03-15", "DDD": "2024-02-02", "EEE": "2024-02-05", "FFF": "2026-01-10"})
        self.assertEqual((whole["stocks"], whole["late"], whole["late_names"]), (6, 1, ["FFF"]))       # one young listing is not a broken feed
        short = nc.news_from({"AAA": "2026-06-01", "BBB": "2026-07-03", "CCC": None, "DDD": "2024-02-02"})
        self.assertEqual((short["late"], short["median"]), (3, "2026-06-01"))
        base = {"generated": "2026-11-21", "start": "2024-02-01", "pool": 4, "headlines": 10, "pressure": 0, "chains": 0, "settled": 0, "priced": 0, "controls": 0,
                "partial": False, "misses": {}, "news_minutes": 1.0, "minutes": 1.0, "table": {}, "peaks": {}, "chain_list": [], "control_list": [], "successor_list": []}
        self.assertIn("新闻历史不完整", nc.markdown({**base, "news_from": short}))
        self.assertNotIn("新闻历史不完整", nc.markdown({**base, "news_from": whole}))
        self.assertNotIn("新闻历史不完整", nc.markdown(base))                                          # an old file without the check

    def test_headlines_chain_stages_and_option_exits(self):
        from hero import research_news_chains as nc
        self.assertEqual(nc.themes_of("Senators Call For Acme CEO To Step Down"), ["政治", "管理层"])
        self.assertEqual(nc.themes_of("Rosen Law Firm Reminds Acme Investors Of Fraud Deadline"), [])   # advertising
        self.assertEqual(nc.themes_of("Investigating Acme's Standing In Software Industry Compared To Competitors"), [])   # auto-written
        self.assertEqual(nc.themes_of("Congressional Trading Report: Sen. X Sold Over $19K In Acme Probe Stock"), [])
        self.assertEqual(nc.settle_kind("Acme CEO Resigns; Names Interim CEO"), "人走了")
        self.assertIsNone(nc.settle_kind("Senators Call For Acme CEO To Step Down"))                  # asked for, not done
        self.assertIsNone(nc.settle_kind("Acme Director Wally Resigns"))                              # not the boss
        self.assertEqual(nc.settle_kind("Acme Settles DOJ Probe"), "案子了结")
        self.assertIsNone(nc.settle_kind("Analyst Dismisses Bear Narrative On Acme"))                 # no case in it
        self.assertIsNone(nc.settle_kind("Commerce Department Cleared Acme Chip Sales"))
        days = [f"2026-{m:02d}-{d:02d}" for m in (9, 10) for d in range(1, 21)]                        # 40 sessions
        self.assertEqual(nc.reaction("2026-10-05T20:30:00Z", days), (25, True))                         # 16:30 ET -> next session
        self.assertEqual(nc.reaction("2026-10-06T13:32:00Z", days), (25, False))                        # 09:32 ET: after the open
        at = lambda i, hh, text: {"symbols": ["ACME"], "created_at": f"{days[i]}T{hh}:00:00Z", "headline": text}
        items = [at(30, 14, "Acme CEO Faces Misconduct Allegations"), at(30, 15, "Analyst Downgrades Acme"),
                 at(31, 14, "Senators Call For Acme CEO To Step Down"), at(32, 14, "DOJ Opens Probe Into Acme"),
                 at(33, 14, "Acme Settles DOJ Probe"), at(34, 12, "Acme CEO Resigns; Names Interim CEO"),
                 at(10, 14, "Acme Launches New Product"),
                 {"symbols": ["ACME", "A", "B", "C"], "created_at": f"{days[12]}T14:00:00Z", "headline": "DOJ Probe Roundup"}]
        hits, ends = nc.scan(items, "ACME", days)
        self.assertEqual((len(hits), [e[:3] for e in ends]), (6, [(33, "案子了结", False), (34, "人走了", True)]))
        self.assertEqual(nc.scan([{"symbols": ["JPM"], "created_at": f"{days[30]}T14:00:00Z",
                                   "headline": "JPMorgan Chase Downgrades Expedia Group to Neutral"}], "JPM", days), ([], []))   # the rater
        (c,) = nc.find_chains(hits, ends, days, "ACME")
        self.assertEqual((c["start"], c["confirmed"], c["settled"], c["settle_kind"], c["hits"], c["open"]),
                         (days[30], days[32], days[34], "人走了", 6, False))      # called on the 4th headline; the boss going settles it
        self.assertEqual(nc.find_chains(hits[:3], [], days), [])                                        # three headlines: not yet
        bars = {d: (100.0, 100.0) for d in days}
        for i, px in ((30, 95.0), (31, 92.0), (32, 90.0), (33, 88.0), (34, 85.0), (35, 87.0), (36, 88.0), (37, 89.0), (38, 90.0), (39, 91.0)):
            bars[days[i]] = (px + 1, px)
        m = nc.measure(dict(c), bars, {d: (50.0, 50.0) for d in days}, days)
        self.assertEqual((m["dir"], m["pre_move"], m["f5"], m["settle_oc"], m["s5"]), (-1, -0.1, -0.0111, round(85 / 86 - 1, 4), round(91 / 85 - 1, 4)))
        ts = nc.stock_trades([m], [{"symbol": "ACME", "day": days[5], "dir": -1, "x5": 0.02}])
        self.assertAlmostEqual(ts["正股·下跌链确认后买、拿 5 天"][0][1], -0.0111)                      # it kept falling
        self.assertAlmostEqual(ts["正股·下跌链且已跌 4% 以上确认后买、拿 5 天、扣 SPY"][0][1], -0.0111)
        self.assertAlmostEqual(ts["正股·落地（人走了）收盘反着做拿 5 天、扣 SPY"][0][1], round(91 / 85 - 1, 4))
        self.assertEqual(ts["正股·对照（下跌链那只股票换个日子）买、拿 5 天、扣 SPY"], [(days[5], 0.02)])
        self.assertTrue(list(ts)[0].startswith("正股·下跌链确认后") and list(ts)[-1].startswith("正股·落地"))   # reading order
        path = [1.2] * 10 + [2.1] + [1.0] * 31
        r = nc.option_exits(1.0, path, True, settle_k=11)
        self.assertEqual((r["d21"], r["d42"], r["take15"], r["take2"], r["take3"], r["trail"], r["settle42"], r["peak"], r["peak_day"]),
                         (-0.05, -0.05, 0.425, 0.9, -0.05, -0.05, 0.995, 2.1, 11))
        self.assertEqual(nc.option_exits(1.0, path[:30], False), {"d21": -0.05})                       # 42 sessions not over: only the 21st
        p, ages, done = nc.option_path(5.0, {days[1]: 6.0}, days[1:4], days[3], 100.0, "put", {days[3]: 90.0})
        self.assertEqual((p, ages, done), ([6.0, 6.0, 10.0], [0, 1, 0], True))                          # carried, then worth 10 at expiry
        ot = nc.option_trades([{**m, "legs": {"along": {"res": r}, "against": {"res": {"d42": 0.3}}}}],
                              [{"symbol": "ACME", "day": days[5], "dir": -1, "legs": {"call": {"res": {"take2": 0.9}}}}])
        self.assertEqual(ot["期权·下跌链买看跌（顺着） · 翻倍卖，否则第 42 天"], [(days[32], 0.9)])
        self.assertEqual(ot["期权·下跌链且已跌 4% 以上买看涨 · 第 42 天卖"], [(days[32], 0.3)])
        self.assertEqual(ot["期权·对照（下跌链那只股票换个日子）买看涨 · 翻倍卖，否则第 42 天"], [(days[5], 0.9)])

    def test_control_days_and_peers(self):
        from hero import research_news_chains as nc
        days = [f"d{i:03d}" for i in range(300)]
        one = {"symbol": "ACME", "start": days[148], "confirmed": days[150], "last": days[152], "dir": -1, "pre_move": -0.05}
        two = {"symbol": "ACME", "start": days[210], "confirmed": days[212], "last": days[214], "dir": -1, "pre_move": -0.02}
        got = nc.placebo_days([one, two], {"ACME": days})
        self.assertEqual([(p["of"], p["day"]) for p in got],                    # 150 + 63 = 213 is inside the other chain: left out
                         [(days[150], days[24]), (days[150], days[87]), (days[212], days[86]), (days[212], days[275])])
        wave = [0.01 if i % 3 == 0 else (-0.02 if i % 3 == 1 else 0.012) for i in range(300)]
        px = lambda rs: (lambda out: [out.append(out[-1] * (1 + r)) or out[-1] for r in rs] and out)([100.0])
        a, b, c = px(wave)[1:], px(wave)[1:], px([-r for r in wave])[1:]
        b = [v * (1.10 if i >= 149 else 1.0) for i, v in enumerate(b)]           # the twin jumps 10% while the chain runs
        adj = {s: {d: (v, v) for d, v in zip(days, vals)} for s, vals in (("ACME", a), ("TWIN", b), ("ANTI", c))}
        spy = {d: (50.0, 50.0) for d in days}
        out = nc.peer_layer(dict(one), adj, spy, days, ["ACME", "TWIN", "ANTI"])
        self.assertEqual(out["peers"], ["TWIN"])                                # the opposite mover is not a peer
        self.assertAlmostEqual(out["peer_pre"] - out["self_pre"], 0.10 * (a[150] / a[147]), places=3)

    def test_a_stock_whose_news_cannot_be_read_is_named_not_dropped(self):
        # 11-13: two runs a day apart found 78 and 107 chains; megacaps whose news failed part-way were skipped silently
        from hero import research_news_chains as nc

        class Flaky:
            def __init__(self, fails):
                self.fails, self.calls = fails, 0

            def news_range(self, syms, start, end):
                self.calls += 1
                if self.calls <= self.fails:
                    raise RuntimeError("429")
                yield {"headline": "x", "symbols": syms, "created_at": "2026-11-12T14:00:00Z"}

        waits = []
        ok = Flaky(2)
        self.assertEqual(len(nc.fetch_news(ok, "AAA", "2026-11-13", wait=waits.append)), 1)   # third try works
        self.assertEqual((ok.calls, waits), (3, [5, 10]))
        self.assertIsNone(nc.fetch_news(Flaky(9), "AAA", "2026-11-13", wait=lambda s: None))    # gives up, says so
        saved = Path(__file__).resolve().parent.parent / "research" / "2026-11-13-news-chains.json"
        if saved.exists():                                                        # a real report, as the workflow wrote it
            rep = json.loads(saved.read_text())
            self.assertNotIn("没取到", nc.markdown(rep))                          # nothing failed: no warning line
            self.assertIn("有 2 只股票的新闻这次没取到（MSFT、AAPL）", nc.markdown({**rep, "news_failed": ["MSFT", "AAPL"]}))

    def test_successor_in_the_press_is_recorded(self):
        import json
        from hero import research_news_chains as nc
        for h in ("Nvidia Names Jane Doe CEO", "Board appoints John Roe as chief executive", "Acme taps insider as next CEO",
                  "X hires Y as CFO", "Company picks successor to founder", "Nvidia approaches Arm's Rene Haas for CEO role - FT",
                  "Z in talks with former Intel exec to become CEO", "interim CEO named", "Acme CEO steps down, names successor",
                  "Nvidia Reportedly Approaches Arm's Rene Haas For CEO Role", "Rene Haas Emerges As Frontrunner For Nvidia CEO Job",
                  "Nvidia Shortlists Three Outsiders For CEO"):
            self.assertTrue(nc.successor_kind(h), h)
        for h in ("CEO resigns", "Investors call for new CEO", "Company could name new CEO next year", "Analysts say Acme could replace CEO",
                  "Acme Shares Fall As Investors Await CEO Successor",
                  "Acme May Be In Talks With Jane Doe To Become CEO", "Is Jane Doe The Frontrunner For Acme CEO?",   # only might
                  "Rosen Law Firm Reminds Investors Acme Names New CEO Before Deadline",                              # advertising
                  "This Week In Chips: Acme Names New CEO",                                                           # a roundup
                  "Acme CEO Named In Shareholder Lawsuit", "Acme Names Jane Doe Chief Operating Officer",              # not a top job filled
                  "Acme Names Jane Doe Senior Vice President Of Cloud", "Acme Hires 500 Engineers, CEO Says",
                  "Nvidia Approaches $5 Trillion As CEO Huang Touts AI Demand", "Nvidia In Talks With OpenAI Over $10B Chip Deal, CEO Says"):
            self.assertFalse(nc.successor_kind(h), h)
        self.assertEqual(nc.settle_kind("Acme CEO steps down, names successor"), "人走了")              # settle_kind is as it was
        self.assertIsNone(nc.settle_kind("Nvidia approaches Arm's Rene Haas for CEO role - FT"))
        days = [f"2026-{m:02d}-{d:02d}" for m in (9, 10) for d in range(1, 21)]                        # 40 sessions
        at = lambda i, hh, text, more=(): {"symbols": ["ACME", *more], "created_at": f"{days[i]}T{hh}:00:00Z", "headline": text}
        items = [at(30, 14, "Acme CEO Faces Misconduct Allegations"), at(30, 15, "Analyst Downgrades Acme"),
                 at(31, 14, "Senators Call For Acme CEO To Step Down"), at(32, 14, "DOJ Opens Probe Into Acme"),
                 at(34, 12, "Acme CEO Resigns"),
                 at(20, 14, "Acme Names Jane Roe CFO"),                                                 # before the chain
                 at(33, 14, "Acme Names John Roe CEO", ("A", "B")),                                     # three tickers: a roundup
                 at(37, 14, "Acme Names Jane Doe CEO"),                                                 # not the first one
                 at(35, 21, "Acme Approaches Rival's Jane Doe For CEO Role - FT")]                      # 17:00 ET -> next session
        hits, ends = nc.scan(items, "ACME", days)
        self.assertEqual((len(hits), [e[:2] for e in ends]), (5, [(34, "人走了"), (37, "人走了")]))     # the scan itself is as it was
        named = nc.successors(items, "ACME", days)
        self.assertEqual([(s[0], s[2]) for s in named], [(20, "Acme Names Jane Roe CFO"), (36, "Acme Approaches Rival's Jane Doe For CEO Role - FT"),
                                                         (37, "Acme Names Jane Doe CEO")])
        (c,) = nc.find_chains(hits, ends, days, "ACME")
        self.assertEqual((c["start"], c["last"], c["settled"], "管理层" in c["themes"]), (days[30], days[34], days[34], True))
        bars = {d: (100.0, 100.0) for d in days}
        spy = {d: (50.0, 50.0) for d in days}
        bars[days[35]], bars[days[36]], bars[days[39]] = (81.0, 80.0), (82.0, 84.0), (88.0, 88.2)
        spy[days[36]], spy[days[39]] = (50.0, 50.5), (51.0, 51.51)
        before = dict(nc.measure(dict(c), bars, spy, days))
        m = nc.successor_layer(dict(before), named, bars, spy, days)
        self.assertEqual((m["successor_day"], m["successor_headline"]), (days[36], "Acme Approaches Rival's Jane Doe For CEO Role - FT"))
        self.assertEqual((m["successor_day0"], m["successor_next3"]), (0.04, 0.03))                    # 84/80 - 50.5/50, 88.2/84 - 51.51/50.5
        self.assertEqual({k: v for k, v in m.items() if not k.startswith("successor_")}, before)        # nothing else on the chain moves
        late = nc.successor_layer(dict(before), [(38, f"{days[38]}T14:00:00Z", "Acme Names Jane Doe CEO")], bars, spy, days)
        self.assertEqual((late["successor_day"], late["successor_day0"], late["successor_next3"]), (days[38], 0.0, None))   # 3 sessions on: not there yet
        other = {**before, "themes": ["丑闻", "调查"], "settle_kind": "案子了结"}
        self.assertNotIn("successor_day", nc.successor_layer(dict(other), named, bars, spy, days))      # not a chain about management
        self.assertNotIn("successor_day", nc.successor_layer(dict(before), named[:1], bars, spy, days))  # nothing inside the window
        rows = nc.successor_rows([m, other])
        self.assertEqual(rows, [{"symbol": "ACME", "start": days[30], "confirmed": days[32], "dir": -1, "successor_day": days[36],
                                 "headline": "Acme Approaches Rival's Jane Doe For CEO Role - FT", "day0": 0.04, "next3": 0.03}])
        rep = {"generated": "2026-11-13", "start": nc.START, "pool": 1, "headlines": 9, "pressure": 5, "chains": 1, "settled": 1,
               "priced": 0, "controls": 0, "partial": False, "misses": {}, "table": {}, "peaks": {}, "chain_list": [m]}
        section = lambda r: nc.markdown(r).split("## 接班人见报（只记录）")[1].split("\n## ")[0]
        self.assertTrue(section(rep).rstrip().endswith("没有"))                                        # a report saved by the old code
        self.assertTrue(section({**rep, "successor_list": []}).rstrip().endswith("没有"))
        full = section(json.loads(json.dumps({**rep, "successor_list": rows})))
        self.assertIn(f"| ACME | {days[30]} | {days[32]} | 下跌 | {days[36]} | +4.0% | +3.0% | Acme Approaches Rival's Jane Doe For CEO Role - FT |", full)
        self.assertIn("共 1 条：当天比 SPY 平均 +4.0%、中位数 +4.0%（1 条有数）；之后 3 天比 SPY 平均 +3.0%、中位数 +3.0%（1 条有数）。", full)
        self.assertIn("不是统计", full)


class ResearchFly(unittest.TestCase):
    def test_butterfly_costs_and_exits(self):
        from hero import research_fly as f
        leg = lambda prices: f.filled({t: {"c": p} for t, p in prices.items()})
        legs = [leg({"14:58": 1.5, "15:40": 1.2}), leg({"14:59": 1.0, "15:40": 0.4}), leg({"15:00": 0.6, "15:40": 0.05})]
        r = f.trade(legs, "15:00", 100.0, 1.0, 100.2)
        self.assertAlmostEqual(r["cost"], 0.225)                  # wings bought high, body sold low
        self.assertEqual(r["15:30"], -1.0)                         # worth nothing after costs at 15:30
        self.assertAlmostEqual(r["15:50"], 0.354 / 0.225 - 1, places=3)
        self.assertEqual(r["tp3"], r["15:50"])                     # never reached 3x: out at 15:50
        self.assertAlmostEqual(r["close"], 0.8 / 0.225 - 1, places=3)  # 1 - |100.2 - 100| at the close
        self.assertIsNone(f.trade(legs, "14:00", 100.0, 1.0, 100.2))   # no leg traded near 14:00


class ResearchTails(unittest.TestCase):
    def test_weeks_expiries_and_multiples(self):
        from hero import research_tails as t
        self.assertEqual(t.week_entries(["2026-09-28", "2026-09-29", "2026-10-05", "2026-10-06"]), ["2026-09-28", "2026-10-05"])
        exps = ["2026-10-02", "2026-10-09", "2026-10-23", "2026-10-30", "2026-11-20"]
        self.assertEqual(t.pick_expiry(exps, "2026-09-28", "weekly"), "2026-10-02")
        self.assertEqual(t.pick_expiry(exps, "2026-09-28", "monthly"), "2026-10-23")   # 25 days: nearest to 28
        bars = {"2026-09-28": {"c": 0.10, "h": 0.10}, "2026-09-30": {"c": 1.0, "h": 2.6}, "2026-10-02": {"c": 0.0, "h": 0.0}}
        o = t.outcome(bars, "2026-09-28", "2026-10-02", 110.0, 105.0)
        self.assertEqual(o["best"], round(2.6 * 0.9 / 0.11, 2))     # 21x at the best day's high
        self.assertEqual((o["ret_expiry"], o["ret_take20"]), (-1.0, 19.0))
        self.assertIsNone(t.outcome(bars, "2026-09-29", "2026-10-02", 110.0, 105.0))   # no trade on entry


class ResearchSeller(unittest.TestCase):
    def test_spread_take_stop_and_expiry(self):
        from hero import research_seller as r
        days = ["d0", "d1", "d2", "d3"]
        short, long = {"d0": 2.0, "d1": 0.8, "d2": 5.0}, {"d0": 1.0, "d1": 0.4, "d2": 3.0}
        # credit (2.0 - 0.06) - (1.0 + 0.03) = 0.91
        held = r.spread_result(short, long, days, "d0", "d3", 100.0, 95.0, 101.0, managed=False)
        self.assertEqual((held["credit"], held["pnl"], held["max_loss"], held["exit"]), (91.0, 91.0, 409.0, "d3"))
        managed = r.spread_result(short, long, days, "d0", "d3", 100.0, 95.0, 101.0, managed=True)
        self.assertEqual(managed["exit"], "d1")                  # cost to close 0.42 <= half the credit
        lost = r.spread_result(short, long, days, "d0", "d3", 100.0, 95.0, 90.0, managed=False)
        self.assertEqual(lost["pnl"], -409.0)                    # settled below both strikes: the full width

    def test_butterfly_reaction_and_expiry(self):
        from hero import research_seller as r
        px = {"L": {"e": 6.0, "r": 5.0}, "M": {"e": 3.0, "r": 1.2}, "H": {"e": 1.0, "r": 0.1}}
        out = r.fly_result(px, ("L", "M", "H"), (95.0, 100.0, 105.0), "e", "r", 100.5, 100.0)
        cost = (6.0 + 0.3) + (1.0 + 0.05) - 2 * (3.0 - 0.15)
        self.assertAlmostEqual(out["cost"], round(cost, 3))
        self.assertAlmostEqual(out["ret_expiry"], round(5.0 / cost - 1, 3))   # pinned at the centre: worth the width

    def test_account_curve(self):
        from hero import research_seller as r
        ts = [{"entry": "2024-03-01", "exit": "2024-03-08", "pnl": 100.0, "max_loss": 400.0},
              {"entry": "2024-03-05", "exit": "2024-03-12", "pnl": -400.0, "max_loss": 400.0},  # overlaps: skipped
              {"entry": "2024-04-01", "exit": "2024-04-08", "pnl": -400.0, "max_loss": 400.0}]
        a = r.account(ts, 0.25, "2024-02-01", "2025-02-01")
        self.assertEqual((a["final"], a["trades"]), (round(10_000 * 1.0625 * 0.75), 2))


class ResearchNet(unittest.TestCase):
    def test_ticket_needs_a_real_move_and_game_rounds(self):
        from hero import research_net as n
        stock = {"d0": 100.0, "d1": 101.0, "d2": 112.0, "d3": 104.0}
        bars = {"d0": {"c": 0.10}, "d1": {"c": 5.0}, "d2": {"c": 3.0}, "d3": {"c": 0.0}}
        t = n.ticket(bars, stock, "d0", "d3", 120.0, 100.0, 0.2)
        # d1's 5.00 print comes with the stock at 101: not counted; d2 (stock 112) is 3 * 0.9 / 0.11 = 24.5x
        self.assertEqual((t["ret_tp10"], t["ret_tp20"], t["ret_expiry"], t["best"]), (9, 19, -1.0, 24.5))
        self.assertEqual(n.game([[19.0]] * 2), {"final": 500, "best": 10_000, "heroes": 1, "zeros": 0})  # 5,250 then 55,125
        self.assertEqual(n.game([[-1.0]] * 3)["zeros"], 0)          # halves each week: $62.50 after 3
        self.assertEqual(n.game([[-1.0]] * 4)["zeros"], 1)          # $31.25 after 4: below $50

    def test_rebound_signal(self):
        from hero import research_net as n
        from datetime import date, timedelta
        days = [(date(2023, 1, 2) + timedelta(days=i)).isoformat() for i in range(400)]
        px = [100.0] * 380 + [90.0, 88.0, 87.0, 88.0, 90.0, 91.0] + [91.0] * 14
        spy = dict(zip(days, px))
        sig = n.signals(spy, [days[385], days[300]])
        self.assertEqual(sig["rebound"], [days[385]])            # down 13% from the high, 4.6% off the low


class ResearchGap(unittest.TestCase):
    def test_trail_take_and_close(self):
        from hero import research_gap as g
        m = {"09:45": {"c": 0.10}, "10:00": {"c": 0.30}, "10:30": {"c": 0.50}, "11:00": {"c": 0.25}, "15:50": {"c": 0.05}}
        r = g.simulate(m)                       # cost 0.11; values are closes less 10%
        self.assertAlmostEqual(r["trail"], 0.225 / 0.11 - 1, places=3)   # doubled, best 0.45, out at 0.225 (<= 60%)
        self.assertEqual(r["tp3"], 2.0)         # 0.45 >= 3 x 0.11
        self.assertAlmostEqual(r["close"], 0.04 / 0.11 - 1, places=3)
        self.assertIsNone(g.simulate({"10:30": {"c": 1.0}}))             # no trade near 9:45
        self.assertEqual(g.game([{"day": "a", "trail": 39.0}], "trail"), {"heroes": 1, "zeros": 0, "best": 10_000})


class ResearchFlush(unittest.TestCase):
    def test_flush_and_confirm_entry(self):
        from hero import research_flush as f
        bar = lambda o, l, c: {"o": o, "l": l, "c": c}
        sm = {"09:30": bar(100, 99.5, 99.6), "09:33": bar(99.6, 98.2, 98.4), "09:36": bar(98.4, 96.8, 97.0),
              "09:40": bar(97.0, 96.9, 97.5), "09:45": bar(97.5, 97.4, 97.9), "10:00": bar(98, 97.9, 98.5)}
        r = f.flush(sm, 0.02)
        self.assertEqual(r["hit"], "09:36")                     # 96.8 is 3.2% under the 100 open
        self.assertAlmostEqual(r["drop"], 0.032)
        self.assertEqual(r["entries"], {"10:00": "10:00", "confirm": "09:46"})  # 97.9 >= 96.8 x 1.01, buy the next minute
        self.assertEqual(f.flush(sm, 0.02)["low_at"], "09:36")
        self.assertIsNone(f.flush(sm, 0.04))                    # never 4% down
        self.assertAlmostEqual(f.first_drop(sm), 0.032)
        self.assertEqual(f.next_minute("09:59"), "10:00")


class ResearchFlushStock(unittest.TestCase):
    def test_close_stop_target_spy_and_next_day(self):
        from hero import research_flush_stock as f
        bar = lambda o, h, l, c: {"o": o, "h": h, "l": l, "c": c}
        sm = {"09:30": bar(100, 100, 97, 97.5), "10:00": bar(98, 98.2, 97.8, 98), "10:30": bar(98, 100.2, 98, 100),
              "15:59": bar(100, 100, 99, 99)}
        spy = {"10:00": 500.0, "15:59": 505.0}
        r = f.after(sm, "10:00", spy, 102.0 / 99)                          # the daily bars' next close over this close
        self.assertEqual(r["entry_at"], "10:00")
        self.assertAlmostEqual(r["close"], 99 / 98 - 1 - f.COST, places=4)
        self.assertAlmostEqual(r["excess"], round(99 / 98 - 1 - f.COST, 4) - 0.01, places=4)
        self.assertAlmostEqual(r["stop"], r["close"], places=4)              # never back to 97
        self.assertAlmostEqual(r["stop_tp"], 0.02 - f.COST, places=4)       # 100.2 >= 98 x 1.02
        self.assertAlmostEqual(r["next_day"], 102 / 98 - 1 - f.COST, places=4)
        sm["10:30"] = bar(98, 98.5, 96.5, 97)                                # back through the 97 low first
        r = f.after(sm, "10:00", None, None)
        self.assertAlmostEqual(r["stop"], 97 / 98 - 1 - f.COST, places=4)
        self.assertAlmostEqual(r["stop_tp"], r["stop"], places=4)
        self.assertNotIn("excess", r)


class ResearchWeekly(unittest.TestCase):
    def test_take_exit_and_spread_settlement(self):
        from hero import research_weekly as w
        m = {"2026-01-05 10:00": {"c": 1.0}, "2026-01-06 11:00": {"c": 1.5, "h": 2.3}, "2026-01-08 15:50": {"c": 0.5}}
        self.assertEqual(w.buy_trade(m, 2, "2026-01-08 15:50"), 1)              # 2.3 >= 2 x 1.10
        self.assertAlmostEqual(w.buy_trade(m, 3, "2026-01-08 15:50"), (0.5 - 0.05) / 1.1 - 1)
        r = w.spread_result(1.00, 0.40, 100, 99, 101)                            # expires above the short put
        self.assertAlmostEqual(r["credit"], (1.00 - 0.03) - (0.40 + 0.012), places=3)
        self.assertAlmostEqual(r["pnl"], r["credit"], places=3)
        self.assertAlmostEqual(w.spread_result(1.00, 0.40, 100, 99, 90)["pnl"], r["credit"] - 1, places=3)  # full loss
        self.assertIsNone(w.spread_result(0.03, 0.02, 100, 99, 101))           # no credit after costs


class ResearchLotto0DTE(unittest.TestCase):
    def test_ticket_costs_a_cent_more_and_the_game_buys_whole_contracts(self):
        from hero import research_lotto0dte as l
        t = l.ticket({"10:00": {"c": 0.02}, "12:00": {"c": 0.5, "h": 0.6}, "15:55": {"c": 2.02}})
        self.assertEqual((t["cost"], t["take20"], t["take50"]), (0.03, 19, 49))   # $0.02 + $0.01; 0.6 >= 20 x 0.03
        self.assertAlmostEqual(t["hold"], (2.02 - 0.202) / 0.03 - 1, places=3)
        self.assertIsNone(l.ticket({"10:00": {"c": 0.20}}))                          # not a lottery ticket
        g = l.game([{"day": "2026-01-02", "cost": 0.03, "hold": 66.0}], 500, "hold")
        self.assertEqual(g["end"], 500 + 8 * 3 * 66)                                 # $25 buys 8 contracts at $3


class ResearchLETF(unittest.TestCase):
    def test_holds_only_after_a_close_above_the_average(self):
        from hero import research_letf as r
        closes = [10, 10, 12, 6, 6, 9]
        eq = r.curve(closes, 2)
        # day 2 closes above its 2-day average (12 > 11): held for day 3 (12 -> 6, -50%); day 3 closes below: out
        self.assertAlmostEqual(eq[3], (1 - r.COST) ** 2 * 0.5)      # in at day 2's close, out at day 3's
        self.assertAlmostEqual(eq[4], eq[3])                       # 6 is not above the average of 6 and 6: still out
        self.assertAlmostEqual(eq[5], eq[4] * (1 - r.COST))        # 9 > 7.5: back in at the close
        self.assertAlmostEqual(r.curve(closes, None)[-1], (1 - r.COST) * 0.9)  # buy and hold
        self.assertAlmostEqual(r.max_dd([1, 2, 1, 3]), -0.5)


class ResearchReclaim(unittest.TestCase):
    def test_signal_after_taking_back_the_prior_close_and_the_exits(self):
        from hero import research_reclaim as r
        bar = lambda o, c: {"o": o, "c": c}
        m = {"09:30": bar(97, 97), "09:45": bar(98, 98.5), "10:05": bar(99, 99.8), "10:18": bar(99.9, 100.2), "11:00": bar(101, 101)}
        self.assertEqual(r.signal(m, 100.0), "10:19")                    # the minute after the first close above 100
        self.assertIsNone(r.signal({**m, "09:30": bar(101, 101)}, 100.0))  # opened above: not this setup
        self.assertIsNone(r.signal({k: v for k, v in m.items() if k < "10:18"}, 100.0))
        opt = {"10:19": {"c": 0.20}, "11:00": {"c": 0.50, "h": 0.70}, "12:00": {"c": 1.40, "h": 1.60}, "15:50": {"c": 0.30}}
        t = r.trade(opt, "10:19")
        self.assertEqual((t["cost"], t["take3"], t["take5"]), (0.22, 2, 4))      # 0.70 >= 3 x 0.22; 1.60 >= 5 x 0.22
        self.assertAlmostEqual(t["hold"], (0.30 - 0.03) / 0.22 - 1, places=3)
        self.assertAlmostEqual(t["trail"], t["hold"], places=3)                    # armed at 1.26 >= 0.44; 0.27 <= 0.6 x 1.26 only at 15:50


class ResearchZDTEFilter(unittest.TestCase):
    def test_2026_10_08_reads_as_too_small_to_call(self):
        from hero import research_zdte_filter as r
        bar = lambda o, c: {"o": o, "c": c}
        m = {"09:30": bar(774.90, 774.95), "10:00": bar(775.3, 775.355), "10:30": bar(773.0, 772.9), "11:00": bar(773.5, 773.6)}
        mv = r.moves(m, 777.15)
        d = r.decisions(mv)
        self.assertEqual(d["live"], ("10:00", "C"))                     # +0.06%: the live rule buys the call
        self.assertEqual(d["bucket|0.0|0.001"], ("10:00", "C"))
        self.assertIsNone(d["bucket|0.001|0.002"])
        self.assertIsNone(d["skip|0.001"])                               # too small: sit out
        self.assertEqual(d["wait|0.002"], ("10:30", "P"))                # -0.26% by 10:30: a put then
        self.assertIsNone(d["wait|0.003"])                               # never 0.3% away at a check
        self.assertEqual(d["prior"], ("10:00", "P"))                     # below yesterday's close
        self.assertIsNone(d["agree"])                                    # open says up, prior close says down
        self.assertIsNone(r.moves({"10:00": bar(1, 1)}, 1.0))            # no opening minute

    def test_trades_for_picks_the_rules_contract(self):
        from hero import research_zdte_filter as r
        row = {"day": "2026-10-08", "move": {"10:00": 0.0006, "10:30": -0.0025, "11:00": -0.0017}, "prior": -0.0023,
               "res": {"10:00|C|0.006": -0.7, "10:30|P|0.006": 2.0, "10:00|P|0.006": 0.5}}
        self.assertEqual(r.trades_for([row], "live", 0.006), [("2026-10-08", -0.7)])
        self.assertEqual(r.trades_for([row], "wait|0.002", 0.006), [("2026-10-08", 2.0)])
        self.assertEqual(r.trades_for([row], "prior", 0.006), [("2026-10-08", 0.5)])
        self.assertEqual(r.trades_for([row], "skip|0.001", 0.006), [])


class ResearchPlanReview(unittest.TestCase):
    def test_picks_and_each_sleeves_exit(self):
        from hero import research_plan_review as r
        ev = [{"kind": "sleeve_plan", "ts": "2026-10-08T14:00:36+00:00", "sleeve": "qqq0dte-500", "symbol": "QQQ261008P00748000",
               "why": "qqq0dte-500（演算，不下单）：...；8 张 × $0.29"},
              {"kind": "sleeve_plan", "ts": "2026-10-08T13:50:00+00:00", "sleeve": "gap-500", "symbol": "COHR261009C00330000",
               "why": "gap-500：一张 $540.00 超过 $125.00，买不起"},
              {"kind": "sleeve_plan", "ts": "2026-10-08T14:00:36+00:00", "sleeve": "tsla0dte-500", "why": "没有要买的"}]
        ps = r.picks(ev, "2026-10-08")
        self.assertEqual(ps, [{"sleeve": "qqq0dte-500", "symbol": "QQQ261008P00748000", "qty": 8, "limit": 0.29, "at": "10:00"}])
        p = ps[0]
        b = lambda h, c: {"h": h, "c": c}
        hit = r.play({"10:00": b(0.3, 0.29), "13:05": b(0.90, 0.85), "15:30": b(1.5, 1.4)}, p, "zdte", 3)
        self.assertEqual((hit["how"], hit["when"]), ("3 倍止盈", "13:05"))
        self.assertAlmostEqual(hit["exit"], 0.87)
        miss = r.play({"10:00": b(0.3, 0.29), "15:30": b(0.1, 0.05), "15:45": b(0.9, 0.9)}, p, "zdte", 3)
        self.assertEqual((miss["exit"], miss["when"]), (0.05, "15:30"))     # nothing after 15:30 counts
        gap = r.play({"10:01": b(0.6, 0.6), "11:00": b(0.9, 0.9), "12:00": b(0.5, 0.5)}, {**p, "at": "10:00"}, "gap", 3)
        self.assertEqual((gap["how"], gap["exit"]), ("翻倍后回撤 40%", 0.5))
        self.assertEqual(r.last_weekday(date(2026, 10, 12)), date(2026, 10, 9))   # a Monday reviews Friday
        held = r.play({"15:59": b(0.4, 0.4)}, p, "weekly", 2)
        self.assertEqual((held["exit"], held["how"]), (0.4, "还拿着（按收盘估值）"))


class ResearchAhReversal(unittest.TestCase):
    def test_points_and_returns_around_an_after_close_report(self):
        from datetime import datetime as dt
        from zoneinfo import ZoneInfo
        from hero import research_ah_reversal as ar
        et = ZoneInfo("America/New_York")
        utc = lambda d, h, m: f"2026-10-{d:02d}T{h + 4:02d}:{m:02d}:00Z"     # EDT -> UTC
        bars = [{"t": utc(21, 15, 58), "o": 99.5, "c": 99.8}, {"t": utc(21, 15, 59), "o": 99.8, "c": 100.0},
                {"t": utc(21, 16, 10), "o": 103, "c": 104.0}, {"t": utc(21, 17, 10), "o": 105, "c": 105.0},
                {"t": utc(21, 19, 55), "o": 102, "c": 102.0},
                {"t": utc(22, 9, 30), "o": 97.0, "c": 97.2}, {"t": utc(22, 9, 35), "o": 96.8, "c": 96.5},
                {"t": utc(22, 10, 0), "o": 96.2, "c": 96.0}, {"t": utc(22, 15, 59), "o": 95.1, "c": 95.0}]
        p = ar.points(bars, date(2026, 10, 21), date(2026, 10, 22), dt(2026, 10, 21, 16, 5, tzinfo=et))
        self.assertEqual((p["c0"], p["a1h"], p["ah20"], p["o"], p["m935"], p["m10"], p["c1"]), (100.0, 0.05, 0.02, -0.03, -0.035, -0.04, -0.05))
        self.assertEqual(p["accepted"], "16:05")
        self.assertAlmostEqual(ar.ret(p["ah20"], p["m935"], ar.COST_AH, ar.COST_RTH), 0.965 * 0.9995 / (1.02 * 1.002) - 1, places=6)
        self.assertIsNone(ar.ret(None, p["m935"], 0, 0))
        # an 8-K accepted too late for an hour of after-hours trading: no first-reaction point
        self.assertIsNone(ar.points(bars, date(2026, 10, 21), date(2026, 10, 22), dt(2026, 10, 21, 19, 30, tzinfo=et))["a1h"])
        row = {**p, "symbol": "X", "day": "2026-10-22", "spy_gap": -0.009}
        md = "\n".join(ar.flips([row]))
        self.assertIn("| ≥ 6% |", md.replace("| 3–6% | 1 |", "| ≥ 6% |")) if False else self.assertIn("| 3–6% | 1 | 100% | 100% |", md)
        G = ar.strategies([row])
        self.assertEqual(len(G["20:00 买盘后涨 2% 以上的，09:35 卖"]), 1)
        self.assertEqual(G["20:00 买盘后跌 2% 以上的，09:35 卖"], [])
        L = ar.ledger_exits([row])
        self.assertAlmostEqual(L["财报前收盘买，20:00 卖"][0][1], 1.02 * 0.998 / 1.0005 - 1, places=6)


class ResearchFadeLotto(unittest.TestCase):
    def test_an_spcx_day_is_found_priced_and_grouped(self):
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo
        from hero import research_fade_lotto as fl
        et = ZoneInfo("America/New_York")
        utc = lambda hhmm: datetime(2026, 10, 21, int(hhmm[:2]), int(hhmm[3:]), tzinfo=et).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        day = lambda d, o, c: {"t": f"{d}T04:00:00Z", "o": o, "c": c}
        # gaps(): a split between two days is not a gap
        adj = [day("2026-10-19", 100, 100), day("2026-10-20", 100, 100), day("2026-10-21", 108.6, 105)]
        raw = [day("2026-10-19", 100, 100), day("2026-10-20", 100, 100), day("2026-10-21", 108.6, 105)]
        self.assertEqual([g["day"] for g in fl.gaps(adj, raw, "2026-10-01")], ["2026-10-21"])
        split = [day("2026-10-19", 100, 100), day("2026-10-20", 200, 200), day("2026-10-21", 108.6, 105)]   # 2-for-1 on 10-21
        self.assertEqual(fl.gaps(adj, split, "2026-10-01"), [])
        # the day: opens 160.56 (+8.6%), above the open until 13:00, then falls through it
        stock = {}
        for h in range(9, 16):
            for m in range(0, 60):
                t = f"{h:02d}:{m:02d}"
                if "09:30" <= t <= "15:59":
                    stock[t] = {"t": utc(t), "c": 162.5 if t < "13:00" else 158.0}
        opt = {t: {"t": utc(t), "c": (0.25 if t < "13:00" else 3.0)} for t in stock if t >= "10:00"}

        class C:
            def _d(self, path, params):
                syms = params["symbols"].split(",")
                bars = {"AAA": [day("2026-10-19", 147, 147), day("2026-10-20", 147.85, 147.85), day("2026-10-21", 160.56, 158.0)]}
                return {"bars": {s: bars[s] for s in syms if s in bars}}

            def stock_bars(self, syms, start, end, feed="sip"):
                return {"AAA": [dict(v) for v in stock.values()]}

            def option_contracts(self, und, **kw):
                return [{"symbol": f"AAA261021P00{k}000", "strike_price": str(k), "expiration_date": "2026-10-21"} for k in (155, 160, 165)]

            def option_bars(self, syms, start, end, timeframe="1Min"):
                return {syms[0]: [dict(v) for v in opt.values()]}
        from unittest import mock
        with mock.patch.object(fl, "START", "2026-10-21"), \
                mock.patch.object(fl.json, "loads", return_value={"stocks": ["AAA"]}):
            rep = fl.run(C(), "2026-10-21")
        rows = rep["rows"]
        self.assertEqual(sorted(r["cap"] for r in rows), [0.5, 1.0])
        r = rows[0]
        self.assertEqual((r["sym"], r["kind"], r["strike"], r["at"], r["same_day"], r["crossed"]), ("AAA", "P", 160.0, "10:00", True, True))
        self.assertEqual(r["cost"], 0.275)                                      # 0.25 + 10% (at least a cent)
        self.assertEqual(r["res"]["take3"], 2.0)                                # 3x reached at 13:00
        self.assertGreater(r["peak"], 10)
        self.assertEqual(rep["counts"]["gaps"], 1)
        g = fl.groups(rows)
        self.assertEqual(len(g["提醒条件：跳空 5%+、≤$0.50"]), 1)
        self.assertEqual(len(g["$500 账本玩法：11:00–14:00 每天第一张"]), 0)   # bought at 10:00: the ledger starts at 11:00
        self.assertIn("10 倍以上 1 张", fl.extras(rep))


class ResearchPlanResults(unittest.TestCase):
    """Owner, 10-21: what the stopped / plan-only rules would have made, run through the live exit code."""

    def test_backfill_skips_what_the_engine_follows_and_the_deploy_time_picks(self):
        from hero import research_plan_results as rp
        pk = lambda sid, sym, day: ({}, {"sym": sym}, 1, day, "15:40", {"id": sid})
        picks = [pk("earn-opt-plan-500", "NOK261023C00011000", "2026-10-21"),      # the engine has it: counted once
                 pk("gap-plan-500", "T261023C00023000", "2026-10-21"),             # only rebuilt: kept
                 pk("spy0dte-old-plan-500", "SPY261021C00778000", "2026-10-21"),   # deploy-time entry: not the rule's
                 pk("gap-plan-500", "X261024C00010000", "2026-10-22")]             # no bars yet
        eng = [{"sleeve": "earn-opt-plan-500", "sym": "NOK261023C00011000", "day": "2026-10-21"}]
        self.assertEqual([p[5]["id"] for p in rp.usable(picks, eng, "2026-10-21")], ["gap-plan-500"])

    def test_an_all_in_rule_is_played_in_order_not_summed(self):
        # one shot 10-14..10-20: the tickets sum to about +$4,500, but all-in one after another it went to zero
        from hero import research_plan_results as rp
        row = lambda d, qty, paid, got: {"day": d, "at": "10:00", "sleeve": "oneshot-500", "family": "oneshot", "qty": qty,
                                         "paid": paid, "got": got, "pnl": got - paid, "ret": got / paid - 1, "valued": True,
                                         "sym": "QQQ261014P00728000", "cost": paid / qty / 100, "how": "到时卖", "src": "backfill"}
        rows = [row("2026-10-14", 22, 462.0, 1320.0), row("2026-10-15", 7, 448.0, 7.0), row("2026-10-16", 14, 462.0, 5474.0),
                row("2026-10-19", 10, 460.0, 10.0), row("2026-10-20", 20, 480.0, 20.0)]
        self.assertGreater(sum(r["got"] - r["paid"] for r in rows), 4000)
        led = rp.ledgers(rows, {"oneshot-500": {"start": 500, "fraction": 1.0}}, {"zero_line": 0.1, "target": 10000})
        x = led["oneshot-500"]
        # 1358 -> 19 contracts lose $63 each -> 161 -> 4 contracts win $358 each -> 1593 -> 31 lose $45 -> 198
        # -> 7 lose $23 -> 37, under $50: zero, $463 topped up
        self.assertEqual((x["zeros"], x["topups"], x["pnl"], x["cash"]), (1, 463.0, -463.0, 500.0))
        poor = rp.ledgers([row("2026-10-14", 1, 46.0, 0.0), row("2026-10-14", 1, 46.0, 0.0)][:1] +
                          [{**row("2026-10-15", 1, 400.0, 0.0)}], {"oneshot-500": {"start": 500}}, {"zero_line": 0.1, "target": 10000})
        self.assertEqual(poor["oneshot-500"]["skipped"], 1)                     # 454 left: 0.9 of a contract
        md = rp.markdown(rows, [], [], "2026-10-20", 0, led)
        self.assertIn("按账本顺序", md)
        self.assertIn("-$463.00 / 1 次", md)

    def ev(self, ts, sleeve, sym, why):
        return {"kind": "sleeve_plan", "ts": ts, "sleeve": sleeve, "symbol": sym, "why": why}

    def test_rebuild_reads_each_rules_exit_from_its_own_words(self):
        from hero import research_plan_results as r
        gap = r.rebuild(self.ev("2026-10-20T13:50:25+00:00", "gap-plan-500", "IREN261023C00026500",
                                "gap-plan-500（演算，不下单）：IREN 低开 -3.4%，买看涨 26.5（2026-10-23 到期），翻倍后回撤 40% 卖，最晚 15:50；1 张 × $1.03"), {})
        pk, qty, day, at = gap
        self.assertEqual((pk["ask"], pk["exit_day"], pk["exit_at"], pk["trail"], "take" in pk, qty, at),
                         (1.02, "2026-10-20", "15:50", True, False, 1, "09:50"))
        pk, *_ = r.rebuild(self.ev("2026-10-19T19:50:30+00:00", "overnight-plan-500", "AMZN261026C00272500",
                                   "…买看涨 272.5（2026-10-26 到期）；翻倍后回撤 40% 卖，否则 10-22 15:50 卖；1 张 × $1.33"), {})
        self.assertEqual((pk["exit_day"], pk["exit_at"], pk["trail"]), ("2026-10-22", "15:50", True))
        pk, *_ = r.rebuild(self.ev("2026-10-16T13:40:00+00:00", "opengap-500", "CRWV261016P00064000",
                                   "…买看跌 64（2026-10-16 到期），一半 3 倍止盈、一半翻倍后回撤 40% 卖，最晚 15:30；3 张 × $0.75"), {})
        self.assertEqual((pk["take"], pk["half"], pk["trail"], pk["exit_at"]), (3.0, True, False, "15:30"))
        pk, *_ = r.rebuild(self.ev("2026-10-21T14:00:00+00:00", "oneshot-500", "QQQ261021C00731000",
                                   "…顺势买当天到期看涨 731（离现价 1.1%），全仓、不止盈，拿到 15:55 赌一把到目标；25 张 × $0.20"), {})
        self.assertEqual(("take" in pk, pk["exit_at"], pk["expiry_out"]), (False, "15:55", "15:55"))
        pk, *_ = r.rebuild(self.ev("2026-10-19T14:00:00+00:00", "spydip-500", "SPY261019C00772000",
                                   "…买当天到期看涨 772（离现价 0.7%），3 倍止盈，15:30 平仓；25 张 × $0.10"), {"half_take": False})
        self.assertEqual((pk["take"], pk["half"], pk["exit_day"], pk["exit_at"]), (3.0, False, "2026-10-19", "15:30"))
        pk, *_ = r.rebuild(self.ev("2026-10-21T13:35:00+00:00", "breakgap-500", "SMCI261023C00040000",
                                   "突破大跳空：…买看涨 40（2026-10-23 到期），拿到 10-22 15:50 卖；1 张 × $2.00"), {})
        self.assertEqual((pk["exit_day"], pk["trail"]), ("2026-10-22", False))
        self.assertIsNone(r.rebuild(self.ev("2026-10-08T13:50:25+00:00", "gap-500", "COHR261009C00330000",
                                            "…一张 $540.00 超过 $125.00，买不起"), {}))

    def test_replay_runs_the_live_exits_on_one_minute_trades(self):
        from hero import research_plan_results as r
        bar = lambda hhmm, c, day="2026-10-20": {"t": f"{day}T{int(hhmm[:2]) + 4:02d}:{hhmm[3:]}:00Z", "c": c}
        gap_spec = {"id": "gap-plan-500", "kind": "gap", "start": 500, "plan_only": True}
        z_spec = {"id": "opengap-500", "kind": "opengap", "start": 500, "plan_only": True}
        e1 = self.ev("2026-10-20T13:50:25+00:00", "gap-plan-500", "AAA261023C00010000", "…翻倍后回撤 40% 卖，最晚 15:50；1 张 × $1.03")
        e2 = self.ev("2026-10-20T13:50:25+00:00", "opengap-500", "BBB261020P00010000",
                     "…一半 3 倍止盈、一半翻倍后回撤 40% 卖，最晚 15:30；4 张 × $0.30")
        e3 = self.ev("2026-10-20T14:00:00+00:00", "gap-plan-500", "CCC261023C00010000", "…翻倍后回撤 40% 卖，最晚 15:50；1 张 × $1.00")
        e4 = self.ev("2026-10-20T19:50:00+00:00", "gap-plan-500", "DDD261030C00010000", "…翻倍后回撤 40% 卖，否则 10-27 15:50 卖；2 张 × $1.00")
        picks = []
        for e, spec in ((e1, gap_spec), (e2, z_spec), (e3, gap_spec), (e4, gap_spec)):
            pk, qty, day, at = r.rebuild(e, spec)
            picks.append((e, pk, qty, day, at, spec))
        tape = r.Tape({"AAA261023C00010000": [bar("10:00", 1.0), bar("11:00", 2.5), bar("11:10", 1.4)],     # armed, then 44% off
                       "BBB261020P00010000": [bar("10:30", 0.9), bar("10:40", 0.5)],                      # take 0.87, runner trails
                       "CCC261023C00010000": [bar("09:59", 1.0)],                                         # nothing after the buy
                       "DDD261030C00010000": [bar("15:55", 1.2), bar("15:00", 1.5, "2026-10-21")]})       # still held
        rows = {x["sym"][:3]: x for x in r.replay(picks, tape, "2026-10-21")}
        self.assertEqual((rows["AAA"]["paid"], rows["AAA"]["got"], rows["AAA"]["pnl"]), (102.0, 140.0, 38.0))
        self.assertIn("翻倍后从最高 $2.50 回撤 40%", rows["AAA"]["how"])
        self.assertEqual((rows["BBB"]["paid"], rows["BBB"]["got"]), (116.0, 274.0))                   # 2 x $0.87 + 2 x $0.50
        self.assertFalse(rows["CCC"]["valued"])
        self.assertEqual((rows["DDD"]["held"], rows["DDD"]["got"]), (True, 300.0))                    # 2 x $1.50, its last trade
        md = r.markdown(list(rows.values()), [], [], "2026-10-21", 0)
        self.assertIn("| gap-plan | 2 |", md)                                                          # CCC not counted
        self.assertIn("估不了值", md)

    def test_live_rows_count_entries_before_the_stop_and_skip_open_ones(self):
        from hero import research_plan_results as r
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "journal-s500").mkdir()
            t = lambda tid, day, paid, got: {"tid": tid, "opened": f"{day} 10:00", "sym": "X", "paid": paid, "proceeds": got}
            (root / "journal-s500" / "sleeves.json").write_text(json.dumps({"sleeves": {
                "gap-500": {"open": [], "closed": [t("a1", "2026-10-15", 100, 0), t("a2", "2026-10-17", 100, 300)]},
                "sniper-500": {"open": [{"tid": "b1r"}], "closed": [t("b1", "2026-10-19", 100, 20), t("c1", "2026-10-15", 100, 0)]}}}))
            rows = {(x["sleeve"], x["day"]): x for x in r.live_rows(root)}
        self.assertEqual(set(rows), {("gap-500", "2026-10-15"), ("sniper-500", "2026-10-15")})          # after the stop / still open: out
        self.assertEqual(rows[("gap-500", "2026-10-15")]["pnl"], -100.0)
        md = r.markdown([], [], list(rows.values()), "2026-10-20", 0)
        self.assertIn("| sniper-plan | 0 |", md)                                         # a stopped rule with only its live record
        self.assertIn("1 / -$100.00 / -100%", md)


class ResearchStreak(unittest.TestCase):
    def test_streaks_and_what_followed(self):
        from hero import research_streak as r
        self.assertEqual(r.streaks([1, 2, 3, 3, 2, 1, 2]), [0, 1, 2, 0, -1, -2, 1])
        closes = [100, 101, 102, 103, 101, 100, 99, 100, 101]
        bars = [{"t": f"2026-01-{i + 1:02d}T05:00:00Z", "c": c, "l": c - 0.5} for i, c in enumerate(closes)]
        rows = r.outcomes(bars)
        self.assertEqual(len(rows), len(closes) - 5)
        third = rows[3]                                     # the 3rd straight up close, at 103
        self.assertEqual(third["streak"], 3)
        self.assertAlmostEqual(third["next"], 101 / 103 - 1)
        self.assertAlmostEqual(third["five"], 101 / 103 - 1)  # 5 days later: 101
        self.assertTrue(third["dip0.01"] and third["dip0.02"])  # low 98.5 <= 103 x 0.98
        g = r.groups(rows)
        self.assertEqual(g["连涨 3 天"]["n"], 1)
        self.assertEqual(g["全部日子"]["n"], 4)


class ResearchZDTEStreak(unittest.TestCase):
    def test_groups_and_rule_results(self):
        from hero import research_zdte_streak as r
        self.assertEqual(r.groups(-2, -0.012), ["全部日子", "连跌 2 天", "连跌 2 天以上", "昨天跌 1% 以上", "连跌 2 天以上且昨天跌 1% 以上"])
        self.assertEqual(r.groups(4, 0.003), ["全部日子", "连涨 3 天以上"])
        self.assertEqual(r.groups(-3, -0.002), ["全部日子", "连跌 3 天以上", "连跌 2 天以上"])
        res = {"C|0.006|3": 2.0, "P|0.006|3": -1.0}
        self.assertEqual(r.results(res, "P", 0.006, 3), {"calls": 2.0, "puts": -1.0, "trend": -1.0, "both": 0.5})
        self.assertEqual(r.results({"C|0.006|3": -0.5}, "C", 0.006, 3), {"calls": -0.5, "trend": -0.5})

    def test_table_counts_a_day_in_each_of_its_groups(self):
        from hero import research_zdte_streak as r
        rows = [{"day": "2026-10-08", "symbol": "QQQ", "streak": -2, "prev_ret": -0.004, "side": "P",
                 "res": {"C|0.006|3": -1.0, "P|0.006|3": 2.0}},
                {"day": "2026-10-09", "symbol": "QQQ", "streak": 1, "prev_ret": 0.004, "side": "C",
                 "res": {"C|0.006|3": -1.0, "P|0.006|3": -1.0}}]
        t = r.table({"rows": rows})
        self.assertEqual(t["QQQ|0.006|3|全部日子|puts"]["n"], 2)
        self.assertEqual(t["QQQ|0.006|3|连跌 2 天以上|puts"]["mean"], 2.0)
        self.assertNotIn("QQQ|0.006|3|昨天跌 1% 以上|puts", t)
        self.assertIn("| 连跌 2 天 | 1 |", r.markdown({"generated": "x", "start": "a", "end": "b"}, t))


class ResearchNvdaHigh(unittest.TestCase):
    def test_highs_events_and_report(self):
        from hero import research_nvda_high as r
        old = r.WARMUP
        r.WARMUP = 2
        try:
            self.assertEqual(r.new_highs([1, 2, 3, 2, 4]), [False, False, True, False, True])
            nv = [False, False, True, True, False, False, False, False, False, False, False, False, False, False, True]
            sp = [False, True, False, False, False, False, False, False, False, False, False, False, False, False, True]
            self.assertEqual(r.events(nv, sp), [2, 14])      # day 3 is the same cluster; SPY's day-1 high counts for day 2

            from datetime import date as _d, timedelta as _td
            days = [(_d(2026, 1, 1) + _td(days=i)).isoformat() for i in range(40)]
            closes = {"SPY": [100 + i for i in range(10)] + [109 - i for i in range(30)],
                      "QQQ": [50.0] * 40, "NVDA": [10 + i for i in range(10)] + [19 - 0.1 * i for i in range(30)]}

            class C:
                def _d(self, path, params):
                    s = params["symbols"]
                    return {"bars": {s: [{"t": d + "T04:00:00Z", "c": c} for d, c in zip(days, closes[s])]}}
            rep = r.run(C())
            self.assertEqual([e["day"] for e in rep["events"]], ["2026-01-03"])   # first joint high after warm-up
            first = rep["events"][0]
            self.assertAlmostEqual(first["SPY_5"], 107 / 102 - 1)
            self.assertEqual(rep["now"]["SPY"]["high_day"], "2026-01-10")
            md = r.markdown(rep)
            self.assertIn("2026-01-03", md)
        finally:
            r.WARMUP = old


class ResearchChase(unittest.TestCase):
    def test_events_and_groups(self):
        from hero import research_chase as r
        closes = [100, 100, 110, 112] + [112 + i for i in range(1, 22)]
        bars = [{"t": f"2026-01-{i + 1:02d}T05:00:00Z", "o": c - 1, "c": c} for i, c in enumerate(closes)]
        bars[3]["o"] = 111.0                                       # the morning after the jump
        rows = r.events(bars)
        jump = rows[0]                                             # day 3: 100 -> 110
        self.assertAlmostEqual(jump["ret"], 0.10)
        self.assertAlmostEqual(jump["gap"], 111 / 110 - 1)
        self.assertAlmostEqual(jump["close_next"], 112 / 110 - 1)
        self.assertAlmostEqual(jump["open_close"], 112 / 111 - 1)
        self.assertAlmostEqual(jump["open_5"], closes[7] / 111 - 1)
        g = r.groups(rows)
        self.assertEqual(g["当天涨 10% 以上"]["n"], 1)
        self.assertEqual(g["当天涨 10% 以上、第二天高开 3% 以上"]["n"], 0)
        self.assertIn("大涨后第二天", r.markdown({"generated": "x", "start": "a", "end": "b", "names": 1,
                                               "all": g, "since2024": g, "recent_big": []}))


class ResearchJumpDip(unittest.TestCase):
    def test_entries_candidates_and_outcome(self):
        from hero import research_jump_dip as r
        b = lambda o, h, c: {"o": o, "h": h, "c": c}
        m = {"09:30": b(95, 96, 95.5), "09:45": b(95.5, 97, 96.5), "10:00": b(96.5, 96.8, 96.0),
             "10:20": b(96, 97.5, 97.2), "11:00": b(97.2, 100.5, 100.2), "15:59": b(100, 101, 101)}
        got = r.entries(m, 100.0)
        self.assertEqual(got["open"], ("09:30", 95.0))
        self.assertEqual(got["10:00"], ("10:00", 96.0))
        self.assertEqual(got["green"], ("10:00", 96.0))                 # above the 95 open from 10:00 on
        self.assertEqual(got["orb"], ("10:20", 97.2))                   # above the 97 high of 9:30-10:00
        self.assertEqual(got["fill"], ("11:00", 100.2))                 # back at yesterday's 100
        self.assertEqual(r.entries({"10:00": b(1, 1, 1)}, 1.0), {})

        day = lambda i, o, c: {"t": f"2026-01-{i:02d}T05:00:00Z", "o": o, "c": c}
        adj = [day(1, 90, 90), day(2, 91, 100), day(3, 95, 101)] + [day(4 + k, 101, 101 + k) for k in range(6)]
        evs = r.candidates(adj, adj)
        self.assertEqual(evs[0]["day"], "2026-01-03")
        self.assertAlmostEqual(evs[0]["ret"], 100 / 90 - 1)
        self.assertAlmostEqual(evs[0]["gap"], 95 / 100 - 1)
        out = r.outcome(evs[0], {"open": ("09:30", 95.0)})
        self.assertAlmostEqual(out["open"]["day"], 101 / 95 - 1)
        self.assertAlmostEqual(out["open"]["five"], evs[0]["close5_adj"] / 95 - 1)
        split = [dict(x) for x in adj]
        raw = [dict(x) for x in adj]
        raw[2] = {**raw[2], "c": 50.5}                                   # a 2:1 split between day 2 and day 3
        self.assertNotIn("2026-01-03", [e["day"] for e in r.candidates(split, raw)])


class ResearchJumpPut(unittest.TestCase):
    def test_pick_and_play(self):
        from hero import research_jump_put as r
        cs = [{"symbol": f"X{e}P{k}", "strike_price": str(k), "expiration_date": e, "type": "put"}
              for e in ("2026-10-09", "2026-10-16", "2026-10-23") for k in (95, 97, 100, 102)]
        self.assertEqual(r.pick_put(cs, 100.5, 0.0, "2026-10-08"), "X2026-10-16P100")    # a week out, at or under the price
        self.assertEqual(r.pick_put(cs, 100.5, 0.03, "2026-10-08"), "X2026-10-16P97")
        later = ["2026-10-09", "2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15"]
        daily = {"2026-10-09": {"h": 1.5, "c": 1.4}, "2026-10-12": {"h": 2.4, "c": 2.0}, "2026-10-15": {"h": 1.0, "c": 0.5}}
        got = r.play(1.0, daily, later)                                     # cost 1.10
        self.assertAlmostEqual(got["next"], 1.26 / 1.10 - 1)
        self.assertAlmostEqual(got["five"], 0.45 / 1.10 - 1)
        self.assertEqual(got["take2"], 1.0)                                  # 2.4 >= 2.2
        self.assertIsNone(r.play(1.0, daily, []))
        self.assertIsNone(r.play(1.0, {}, later))                            # never traded again: left out


class ResearchBarbell(unittest.TestCase):
    def test_a_ticket_risks_its_share_and_the_rest_follows_the_core(self):
        from hero import research_barbell as r
        days = ["d0", "d1", "d2"]
        growth = [1.0, 1.10, 1.0]                       # the core +10% on d1
        p = r.path(days, growth, {"d1": 2.0}, 0.10, 1000.0, 0, 3)
        self.assertAlmostEqual(p[1], 900 * 1.10 + 100 * 3.0)   # 10% in a ticket that tripled
        self.assertAlmostEqual(p[2], p[1])
        self.assertEqual(r.path(days, growth, {"d1": -1.0}, 0.0, 1000.0, 0, 3), [1000.0, 1100.0, 1100.0])
        self.assertAlmostEqual(r.max_dd([1, 2, 1, 3]), -0.5)


class ResearchMovers(unittest.TestCase):
    def test_last_session_change_and_volume(self):
        from hero import research_movers as r
        b = lambda d, c, v=100: {"t": f"2026-10-0{d}T04:00:00Z", "o": c, "h": c * 1.02, "l": c * 0.98, "c": c, "v": v}
        day, rows = r.rows_from({"AAA": [b(6, 100), b(7, 100), b(8, 110, 300)], "OLD": [b(6, 50), b(7, 51)]})
        self.assertEqual((day, [x["symbol"] for x in rows]), ("2026-10-08", ["AAA"]))   # OLD has no bar that day
        self.assertAlmostEqual(rows[0]["chg"], 0.10)
        self.assertAlmostEqual(rows[0]["vol_x"], 3.0)
        self.assertIn("涨得最多", r.markdown({"day": day, "names": 1, "rows": rows}))


class ResearchChipNext(unittest.TestCase):
    def test_groups_and_summary(self):
        from hero import research_chipnext as r
        c = [100, 99, 96, 95, 97, 98, 99, 100, 101]
        rows = r.events(c, [f"d{i}" for i in range(len(c))])
        two = r.pick(rows, "连跌两天、第二天跌 2.5% 以上")
        self.assertEqual([x["day"] for x in two], ["d2"])               # 99 -> 96 after 100 -> 99
        s = r.summary(two)
        self.assertEqual((s["n"], s["down"]), (1, 1.0))                  # 96 -> 95 the next day
        self.assertAlmostEqual(s["five"], 100 / 96 - 1, places=4)       # 5 sessions later: 100
        self.assertEqual(r.summary([]), {"n": 0})


class ResearchChipDipCall(unittest.TestCase):
    def test_pick_play_and_entries(self):
        from hero import research_chip_dipcall as r
        cs = [{"symbol": f"X{e}C{k}", "strike_price": str(k), "expiration_date": e, "type": "call"}
              for e in ("2026-10-09", "2026-10-16") for k in (98, 100, 102, 104)]
        self.assertEqual(r.pick_call(cs, 99.5, 0.0, "2026-10-09")["symbol"], "X2026-10-09C100")
        self.assertEqual(r.pick_call(cs, 99.5, 0.02, "2026-10-09")["symbol"], "X2026-10-09C102")
        b = lambda h, c: {"h": h, "c": c}
        mins = {"10:00": b(1.0, 1.0), "12:00": b(1.5, 1.4), "15:50": b(1.3, 1.2)}
        got = r.play(mins, {"h": 2.4, "c": 0.5}, False)               # cost 1.10
        self.assertAlmostEqual(got["day"], 1.08 / 1.10 - 1)
        self.assertAlmostEqual(got["next"], 0.45 / 1.10 - 1)
        self.assertEqual(got["take2"], 1.0)                            # 2.4 >= 2.2 the next day
        same = r.play(mins, {"h": 9, "c": 9}, True)                     # expires that day: the next day never comes
        self.assertEqual((same["next"], same["take2"]), (same["day"], same["day"]))
        adj = [{"t": f"2026-10-0{i}T04:00:00Z", "c": c} for i, c in enumerate([100, 99, 96, 97, 98], start=1)]
        e = r.entries(adj)
        self.assertEqual((e[0]["day"], e[0]["next_day"]), ("2026-10-04", "2026-10-05"))
        self.assertAlmostEqual(e[0]["drop"], 96 / 99 - 1)


class Notify(unittest.TestCase):
    def capture(self):
        from hero import notify
        sent, ok = [], [True]
        orig = notify.post
        notify.post = lambda url, payload: (sent.append(payload), ok[0])[1]
        self.addCleanup(setattr, notify, "post", orig)
        return notify, sent, ok

    def journal(self, d, name="journal-s500", positions=()):
        root = Path(d) / name
        root.mkdir()
        (root / "snapshot.json").write_text(json.dumps({"account": {"equity": "49908.67", "last_equity": "50000", "cash": "49908.67"},
                                                        "positions": list(positions)}))
        return root

    @staticmethod
    def ev(ts, **k):
        return json.dumps({"ts": ts, **k}, ensure_ascii=False)

    def test_cards_for_new_events_only_and_the_cursor_survives_a_failure(self):
        notify, sent, ok = self.capture()
        with tempfile.TemporaryDirectory() as d:
            root = self.journal(d)
            log = root / "trades.jsonl"
            log.write_text(self.ev("2026-10-08T14:00:42+00:00", kind="zdte_fill", symbol="SPY261008C00781000",
                                   why="末日买单成交：13 张 × $0.07") + "\n")
            noon = datetime(2026, 10, 8, 12, 0, tzinfo=notify.ET)
            self.assertEqual(notify.push_journal(root, None, noon), 0)          # no webhook: nothing at all
            self.assertFalse((root / "notify_cursor.json").exists())
            self.assertEqual(notify.push_journal(root, "u", noon), 0)           # first run: only sets the cursor
            self.assertEqual(sent, [])
            with log.open("a") as f:
                f.write(self.ev("2026-10-08T14:10:26+00:00", kind="order", reason="protective_stop", symbol="AAPL", why="止损") + "\n")
                f.write(self.ev("2026-10-08T14:20:00+00:00", kind="sleeve_plan", dry_run=True, why="演算") + "\n")
                f.write(self.ev("2026-10-08T19:30:35+00:00", kind="close", symbol="SPY261008C00781000",
                                why="末日期权 15:30 前平仓，不留到收盘") + "\n")
                f.write(self.ev("2026-10-08T19:30:36+00:00", kind="alert_error", source="close",
                                error='DELETE https://x/v2/positions/SPY261008C00781000 -> 403: {"code":1,"message":"order has been rejected due to no available quote for symbol"}') + "\n")
            ok[0] = False
            self.assertEqual(notify.push_journal(root, "u", noon), 0)           # failed: cursor stays, retried later
            ok[0] = True
            sent.clear()
            self.assertEqual(notify.push_journal(root, "u", noon), 2)
            embeds = sent[-1]["embeds"]
            self.assertEqual(embeds[0]["title"], "多账本 $50k")
            self.assertIn("净值 **$49,909**", embeds[0]["description"])
            card = embeds[1]
            self.assertEqual((card["title"], card["color"]), ("SPY 10/08 781C", notify.RED))
            self.assertIn("💰 `15:30` 末日期权 15:30 前平仓", card["description"])
            self.assertIn("券商拒绝：合约没有报价", card["description"])
            self.assertNotIn("https://", card["description"])
            self.assertEqual(card["footer"]["text"], "已不在持仓里")
            self.assertEqual(len(embeds), 2)                                     # resting stops and plans stay quiet
            self.assertEqual(notify.push_journal(root, "u", noon), 0)           # nothing new

    def test_a_card_per_holding_once_after_the_close(self):
        notify, sent, _ = self.capture()
        pos = [{"symbol": "AMD", "qty": "15", "avg_entry_price": "636.06", "current_price": "621.5", "market_value": "9322.5",
                "unrealized_pl": "-218.4", "unrealized_plpc": "-0.0229", "unrealized_intraday_pl": "-218.4"}]
        with tempfile.TemporaryDirectory() as d:
            root = self.journal(d, "journal", pos)
            (root / "trades.jsonl").write_text(self.ev("2026-10-08T13:31:00+00:00", kind="order", symbol="AMD", side="buy",
                                                       qty="15", why="动量排名第 2/8") + "\n")
            (root / "notify_cursor.json").write_text(json.dumps({"ts": "2026-10-08T13:31:00+00:00"}))
            late = datetime(2026, 10, 8, 16, 0, tzinfo=notify.ET)
            notify.push_journal(root, "u", late)
            embeds = sent[-1]["embeds"]
            self.assertEqual(embeds[0]["title"], "主账户 $100k（收盘持仓）")
            card = embeds[1]                                                    # all holdings in one card
            self.assertEqual((card["title"], card["color"]), ("收盘持仓 1 个 · 浮动 -218", notify.RED))
            self.assertEqual(card["description"], "🔴 **AMD** 15 股 · $636.06 → $621.50 · **-218**（-2%）")
            self.assertEqual(len(embeds), 2)                                    # no ledgers in this journal
            sent.clear()
            notify.push_journal(root, "u", late)
            self.assertEqual(sent, [])                                          # once a day

    def test_sleeve_lines_lead_with_the_ledger_and_the_result(self):
        from hero import notify
        res = notify.lines([{"ts": "2026-10-14T15:50:00+00:00", "kind": "sleeve_result", "sleeve": "spy0dte-1000",
                             "symbol": "SPY261014P00768000", "ret": 2.0,
                             "why": "spy0dte-1000：SPY261014P00768000 3 倍止盈（券商挂单成交），花 $98.00、收回 $294.00（+200%），账本 $610.00"}])
        self.assertEqual(res, ["🟢 `11:50` [**SPY 末日 $1k**](https://metrobasicsusa-wq.github.io/Zero-or-Hero/f/spy0dte.html) **+200%** · 3 倍止盈（券商挂单成交），花 $98.00、收回 $294.00，账本 $610.00"])
        fill = notify.lines([{"ts": "2026-10-14T14:00:00+00:00", "kind": "sleeve_fill", "sleeve": "tsla0dte-5x-500",
                              "symbol": "TSLA261014P00362500", "why": "tsla0dte-5x-500：TSLA261014P00362500 成交 1 张 × $0.85，花 $85.00；"
                                                                      "1 张 5 倍止盈 $4.25 挂在券商"}])
        self.assertEqual(fill, ["✅ `10:00` [**TSLA 末日·5 倍 $500**](https://metrobasicsusa-wq.github.io/Zero-or-Hero/f/tsla0dte-5x.html) 成交 1 张 × $0.85，花 $85.00；1 张 5 倍止盈 $4.25 已挂单"])
        lost = notify.lines([{"ts": "2026-10-14T13:30:00+00:00", "kind": "sleeve_result", "sleeve": "earn-500", "symbol": "X", "ret": -0.97,
                              "why": "earn-500：X 到时卖出，花 $60.00、收回 $2.00（-97%），账本 $343.00"}])
        self.assertTrue(lost[0].startswith("🔴 `09:30` [**财报彩票 $500**](https://metrobasicsusa-wq.github.io/Zero-or-Hero/f/earn.html) **-97%** · 到时卖出"))

    def test_a_held_position_opens_its_card_with_two_short_lines(self):
        from hero import notify
        pos = [{"symbol": "NVDA261014P00222500", "qty": "15", "avg_entry_price": "0.44", "current_price": "1.27",
                "unrealized_pl": "1245", "unrealized_plpc": "1.886", "unrealized_intraday_pl": "1245"}]
        with tempfile.TemporaryDirectory() as d:
            root = self.journal(d, positions=pos)
            card = notify.cards(root, [{"ts": "2026-10-14T14:00:00+00:00", "kind": "sleeve_fill", "sleeve": "nvda0dte-500",
                                        "symbol": "NVDA261014P00222500", "qty": 10, "price": 0.44,
                                        "why": "nvda0dte-500：NVDA261014P00222500 成交 10 张 × $0.44，花 $440.00"}], "多账本 $50k")[1]
        self.assertNotIn("fields", card)
        self.assertTrue(card["description"].startswith("持仓 15 张 · 成本 $0.44\n现价 $1.27 · 浮动 **+1,245**（+189%）\n\n✅"))

    def test_the_same_contract_across_ledgers_folds_into_one_line_each(self):
        from hero import notify
        sym = "TSLA261014P00362500"
        ev = lambda ts, **k: {"ts": f"2026-10-14T{ts}:00+00:00", "symbol": sym, **k}
        evs = [ev("14:00", kind="sleeve_fill", sleeve="tsla0dte-500", qty=1, price=0.85,
                  why=f"tsla0dte-500：{sym} 成交 1 张 × $0.85，花 $85.00；1 张 3 倍止盈 $2.55 挂在券商"),
               ev("14:00", kind="sleeve_fill", sleeve="tsla0dte-5x-1000", qty=3, price=0.85,
                  why=f"tsla0dte-5x-1000：{sym} 成交 3 张 × $0.85，花 $255.00；1 张 5 倍止盈 $4.25 挂在券商"),
               ev("19:30", kind="sleeve_exit", sleeve="tsla0dte-500", why=f"tsla0dte-500：{sym} 2026-10-14 15:30 到时卖出，卖 1"),
               ev("19:30", kind="sleeve_result", sleeve="tsla0dte-500", ret=-0.965,
                  why=f"tsla0dte-500：{sym} 2026-10-14 15:30 到时卖出，花 $85.00、收回 $3.00（-96%），账本 $250.00"),
               ev("19:31", kind="sleeve_result", sleeve="tsla0dte-5x-1000", ret=-0.965,
                  why=f"tsla0dte-5x-1000：{sym} 2026-10-14 15:30 到时卖出，花 $255.00、收回 $9.00（-96%），账本 $436.00")]
        self.assertEqual(notify.lines(evs), [
            "✅ `10:00` 成交 × $0.85：[TSLA 末日](https://metrobasicsusa-wq.github.io/Zero-or-Hero/f/tsla0dte.html) $500 1 张 · [TSLA 末日·5 倍](https://metrobasicsusa-wq.github.io/Zero-or-Hero/f/tsla0dte-5x.html) $1k 3 张（共 4 张，花 $340）；挂 3/5 倍止盈",
            "🔴 `15:30` **-96%** · 15:30 到时卖出：[TSLA 末日](https://metrobasicsusa-wq.github.io/Zero-or-Hero/f/tsla0dte.html) $500 · [TSLA 末日·5 倍](https://metrobasicsusa-wq.github.io/Zero-or-Hero/f/tsla0dte-5x.html) $1k（花 $340、收回 $12）"])

    def test_ledger_scoreboard_after_the_close(self):
        from hero import notify
        with tempfile.TemporaryDirectory() as d:
            root = self.journal(d)
            led = lambda cash, start, **k: {"cash": cash, "start": start, "round": 1, "open": [], "closed": [], **k}
            (root / "sleeves.json").write_text(json.dumps({"sleeves": {
                "nvda0dte-500": led(1300.0, 500, open=[{"paid": 134.0}],
                                    closed=[{"closed": "2026-10-14 11:00", "paid": 220.0, "proceeds": 660.0},
                                            {"closed": "2026-10-13 15:30", "paid": 100.0, "proceeds": 0.0}]),
                "relay-1000": led(1000.0, 1000, round=2),
                "net-500": led(500.0, 500), "net-1000": led(1000.0, 1000)}}))
            cards = notify.ledger_cards(root, "2026-10-14")
            self.assertEqual(cards[0]["title"], "账本榜 · 合计 $3,934 / 起点 $3,000 · 今天已实现 +440")
            rows = cards[0]["description"].split("\n")
            self.assertEqual(rows[0], "🏆 [**NVDA 末日 $500**](https://metrobasicsusa-wq.github.io/Zero-or-Hero/f/nvda0dte.html) $1,434（2.87 倍） · 今天 +440 · 持 1 笔")
            self.assertEqual(rows[1], "🟢 [**接力 $1k**](https://metrobasicsusa-wq.github.io/Zero-or-Hero/f/relay.html) $1,000（1.00 倍） · 第 2 轮")
            self.assertEqual(rows[2], "⚪ 还没出手：撒网（500/1000）")

    def test_order_lines_say_buy_or_sell_and_how_much(self):
        from hero import notify
        line = notify.lines([{"ts": "2026-10-08T13:30:40+00:00", "kind": "order", "symbol": "XLE", "side": "sell", "qty": "56",
                              "why": "目标仓位 10%"}])[0]
        self.assertEqual(line, "🛒 `09:30` **卖 56 股**：目标仓位 10%")
        self.assertEqual(notify.readable("SPY261008C00781000 / QQQ261008P00748500"), "SPY 10/08 781C / QQQ 10/08 748.5P")

    def test_replay_sends_one_day_and_the_holdings_without_moving_the_cursor(self):
        notify, sent, _ = self.capture()
        with tempfile.TemporaryDirectory() as d:
            root = self.journal(d, "journal")
            (root / "trades.jsonl").write_text("\n".join([
                self.ev("2026-10-08T13:30:40+00:00", kind="order", symbol="AMD", side="buy", qty="15", why="买入"),
                self.ev("2026-10-09T13:30:40+00:00", kind="order", symbol="NVDA", side="buy", qty="1", why="买入")]) + "\n")
            self.assertEqual(notify.replay(root, "u", "2026-10-08"), 1)
            titles = [e["title"] for e in sent[0]["embeds"]]
            self.assertEqual(titles, ["【回放 2026-10-08】主账户 $100k", "AMD"])
            self.assertFalse((root / "notify_cursor.json").exists())

    def test_note_goes_out_as_one_card(self):
        notify, sent, _ = self.capture()
        orig = os.environ.get("DC_WEBHOOK")
        os.environ["DC_WEBHOOK"] = "u"
        try:
            self.assertEqual(notify.main(["--note"]), 0)
        finally:
            if orig is None:
                os.environ.pop("DC_WEBHOOK", None)
            else:
                os.environ["DC_WEBHOOK"] = orig
        self.assertEqual(len(sent[0]["embeds"]), 1)
        self.assertTrue(sent[0]["embeds"][0]["title"] and sent[0]["embeds"][0]["description"])

    def test_messages_stay_under_discord_limits(self):
        from hero import notify
        many = [{"title": f"X{i}", "description": "y" * 900} for i in range(25)]
        msgs = notify.messages(many)
        self.assertTrue(all(len(m["embeds"]) <= 10 and sum(notify.size(c) for c in m["embeds"]) <= notify.CHARS_PER_MESSAGE
                            and notify.nbytes(m) <= notify.MESSAGE_BYTES for m in msgs))
        self.assertEqual(sum(len(m["embeds"]) for m in msgs), 25)
        wide = notify.messages([{"title": "中", "description": "\n".join(["中文" * 100] * 20)}])   # 4,000 chars, ~12 KB
        self.assertTrue(all(notify.nbytes(m) <= notify.MESSAGE_BYTES for m in wide))
        self.assertEqual(sum(len(m["embeds"]) for m in wide), 3)
        self.assertEqual(notify.direction("spy0dte-old-plan-1000"), "spy0dte")
        self.assertEqual(notify.direction("spy0dte-near-off-plan-500"), "spy0dte-near")   # 11-16: the days the live one sits out


class SniperScore(unittest.TestCase):
    def test_candidates_are_scored_by_the_day_in_their_direction_and_grouped_by_confidence(self):
        from hero import research_sniper_score as rs
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "journal-s500" / "sniper").mkdir(parents=True)
            (root / "journal-s500" / "sniper" / "2026-10-13.json").write_text(json.dumps({"date": "2026-10-13", "sniper": None}))
            (root / "journal-s500" / "sniper" / "2026-10-15.json").write_text(json.dumps({"date": "2026-10-15",
                "sniper": {"symbol": "CRWV", "direction": "put", "confidence": 0.3},
                "candidates": [{"rank": 1, "symbol": "CRWV", "direction": "put", "confidence": 0.3},
                               {"rank": 2, "symbol": "MU", "direction": "put", "confidence": 0.2}]}))
            (root / "journal-s500" / "sleeves.json").write_text(json.dumps({"sleeves": {"sniper-500": {"closed": [
                {"opened": "2026-10-15 09:40", "und": "CRWV", "paid": 100.0, "proceeds": 250.0}]}}}))
            ps = rs.picks(root)
            self.assertEqual([(p["symbol"], p["traded"]) for p in ps], [("CRWV", True), ("MU", False)])
            rows = [rs.score(ps[0], {"o": 60, "h": 61, "l": 55.8, "c": 57}), rs.score(ps[1], {"o": 100, "h": 102, "l": 99, "c": 101})]
            self.assertEqual((rows[0]["close_move"], rows[0]["best_move"], rows[0]["hit"]), (0.05, 0.07, True))
            self.assertEqual((rows[1]["close_move"], rows[1]["hit"]), (-0.01, False))
            md = rs.report(rows, rs.booked(root))
            self.assertIn("| 0.3–0.4 | 1 | 100% | 100% | +5.0% | +7.0% |", md)
            self.assertIn("| 2026-10-15 | 1 | CRWV | 看跌 | 0.30 | +5.0% | +7.0% | +150% |", md)

    def test_skipped_names_are_scored_apart_from_the_candidates(self):
        from hero import research_sniper_score as rs
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "journal-s500" / "sniper").mkdir(parents=True)
            (root / "journal-s500" / "sniper" / "2026-10-20.json").write_text(json.dumps({"date": "2026-10-20",
                "sniper": {"symbol": "CLF", "direction": "call", "confidence": 0.3},
                "candidates": [{"rank": 1, "symbol": "CLF", "direction": "call", "confidence": 0.3}],
                "skipped": [{"symbol": "AMZN", "direction": "call", "reason": "分析师评级", "why_not": "首选名单"},
                            {"symbol": "XYZ", "why_not": "no direction: not scored"}]}))
            ps = rs.picks(root)
            self.assertEqual([(p["symbol"], p["skipped"]) for p in ps], [("CLF", False), ("AMZN", True)])
            rows = [rs.score(ps[0], {"o": 14.2, "h": 14.58, "l": 13.32, "c": 13.55}),
                    rs.score(ps[1], {"o": 255.34, "h": 260.0, "l": 255.2, "c": 259.76})]
            md = rs.report(rows, {})
            self.assertIn("| 0.3–0.4 | 1 |", md)                                  # the skipped one stays out of the buckets
            self.assertIn("| 看过没选（全部） | 1 | 100% |", md)
            self.assertIn("| 　没选：分析师评级 | 1 |", md)
            self.assertIn("| 2026-10-20 | 没选（分析师评级） | AMZN | 看涨 | 0.00 |", md)


class ResearchIronFly(unittest.TestCase):
    def test_credit_reaction_buyback_and_expiry(self):
        from hero import research_ironfly as r
        legs = {"sc": "SC", "sp": "SP", "lc": "LC", "lp": "LP"}
        px = {"SC": {"e": 5.0, "r": 1.0}, "SP": {"e": 5.0, "r": 1.2}, "LC": {"e": 1.0, "r": 0.1}, "LP": {"e": 1.0, "r": 0.1}}
        out = r.ironfly(px, legs, 100.0, 10.0, "e", "r", 100.5, 103.0)
        credit = 2 * (5.0 - 0.25) - 2 * (1.0 + 0.05)              # 7.40
        self.assertAlmostEqual(out["credit"], round(credit, 3))
        self.assertAlmostEqual(out["max_loss"], round(10 - credit, 3))
        buyback = (1.0 + 0.05) + (1.2 + 0.06) - 2 * max(0.1 - 0.02, 0)
        self.assertAlmostEqual(out["ret_react"], round((credit - buyback) / (10 - credit), 3))
        self.assertAlmostEqual(out["ret_expiry"], round((credit - 3.0) / (10 - credit), 3))   # settled 3 from the body


class ZeroDTE(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
        self.conf = {**cfg(stocks={"rsi_max": 101, "top_n": 1}, options={"enabled": False}),
                     "attempt": {"number": 1, "start_capital": 500, "end_loss": 0.9},
                     "live_from": "2000-01-01", "launch_approved": False,  # rehearsal: simulated fills
                     "zero_dte": {"enabled": True, "underlying": "SPY", "entry": "12:00", "offset": 0.003,
                                  "direction": "trend", "take": 5, "fraction": 1.0, "exit_at": "15:30", "switch_at": 2.0}}

    def tearDown(self):
        self.tmp.cleanup()

    def cycle(self, hh, mm, bid=0.45, ask=0.50, day=TODAY, equity=500):
        from datetime import datetime

        class Broker(FakeClient):
            def option_snapshots(self, symbols):
                return {s: {"latestQuote": {"bp": bid, "ap": ask}} for s in symbols}
        c = Broker(self.closes, equity=equity, last_equity=equity)
        c.snaps = {"SPY": {"dailyBar": {"o": 600.0}, "latestTrade": {"p": 603.0}}}
        Engine(c, self.conf, Journal(Path(self.tmp.name))).run(today=day, now=datetime(day.year, day.month, day.day, hh, mm))
        book = json.loads((Path(self.tmp.name) / "zdte.json").read_text())
        path = Path(self.tmp.name) / "trades.jsonl"
        log = [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []
        return c, book, log

    def test_buy_take_profit_and_switch_to_momentum(self):
        c, book, log = self.cycle(11, 50)
        self.assertIsNone(book["today"])                      # before the entry time: nothing
        self.assertFalse([e for e in log if e["kind"] == "targets"])  # and no momentum while phase 1 runs
        c, book, log = self.cycle(12, 5)
        t = book["today"]
        self.assertEqual((t["symbol"], t["qty"], t["take_price"]), ("SPY261001C00605000", 10, 2.5))  # up day -> calls
        self.assertEqual(book["sim_cash"], 0.0)               # all in
        self.assertEqual(c.orders, [])                        # rehearsal sends nothing
        c, book, log = self.cycle(12, 15, bid=2.6)
        self.assertEqual(book["history"][0]["ret"], 4.0)
        self.assertEqual(book["phase"], "momentum")           # $2,500 >= 2 x $500: phase 1 over for good
        self.assertIn("zdte_switch", [e["kind"] for e in log])
        c, book, log = self.cycle(12, 25)
        self.assertTrue([e for e in log if e["kind"] == "targets"])  # momentum runs from now on

    def test_losing_day_below_50_ends_the_round(self):
        self.cycle(12, 5)
        c, book, log = self.cycle(15, 35, bid=0.02)
        self.assertEqual(book["history"][0]["proceeds"], 20.0)
        self.assertIn("zdte_attempt_end", [e["kind"] for e in log])
        self.assertEqual(book["sim_cash"], 500)                # rehearsal resets to a fresh $500
        self.assertEqual(book["phase"], "zero_dte")


class ZeroDTELive(unittest.TestCase):
    """Launched: real (paper) orders, the take resting at the broker, a cancel-then-sell exit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "zdte.json").write_text(json.dumps(
            {"phase": "zero_dte", "switched": None, "sim_cash": 990.0, "start": 500.0, "today": None,
             "history": [{"date": "2026-10-05", "ret": 2.0}]}))  # what the rehearsal left behind
        self.conf = {**cfg(stocks={"rsi_max": 101, "top_n": 1}, options={"enabled": False}),
                     "attempt": {"number": 1, "start_capital": 500, "end_loss": 0.9},
                     "live_from": "2000-01-01", "launch_approved": True,
                     "zero_dte": {"enabled": True, "underlying": "SPY", "entry": "10:00", "offset": 0.006,
                                  "direction": "trend", "take": 3, "fraction": 0.5, "exit_at": "15:30", "switch_at": 2.0,
                                  "buy_pad": 0.01, "fill_wait_s": 0, "chase_cap": 1.3}}
        self.closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}
        self.pos, self.oo = [], []
        self.fills = []   # per buy order, in order: "fill", "none", or a partial quantity

    def tearDown(self):
        self.tmp.cleanup()

    def cycle(self, hh, mm, bid=0.06, ask=0.07, asks=None):
        from datetime import datetime
        test = self
        quotes = list(asks or [])

        class Broker(FakeClient):
            def option_snapshots(self, symbols):
                a = quotes.pop(0) if quotes else ask
                return {s: {"latestQuote": {"bp": bid, "ap": a}} for s in symbols}

            def submit_order(self, **o):
                super().submit_order(**o)
                oid = f"order-{len(self.orders)}"
                test.oo.append({"id": oid, "symbol": o["symbol"], "side": o["side"]})
                if o["side"] == "buy":
                    how = test.fills.pop(0) if test.fills else "none"
                    n = int(o["qty"]) if how == "fill" else (how if isinstance(how, int) else 0)
                    self.by_cid = {**getattr(self, "by_cid", {}), o["client_order_id"]: {
                        "id": oid, "status": "filled" if how == "fill" else ("partially_filled" if n else "new"),
                        "filled_qty": str(n), "filled_avg_price": o["limit_price"] if n else None}}
                    if n:
                        test.oo[:] = [x for x in test.oo if x["id"] != oid] if how == "fill" else test.oo
                        test.pos.append({"symbol": o["symbol"], "qty": str(n), "market_value": "0"})
                return {"id": oid}

            def cancel_order(self, oid):
                test.oo[:] = [o for o in test.oo if o["id"] != oid]
                for v in getattr(self, "by_cid", {}).values():
                    if v["id"] == oid and v["status"] != "filled":
                        v["status"] = "canceled"
                return super().cancel_order(oid)

        c = Broker(self.closes, positions=self.pos, open_orders=self.oo, equity=500, last_equity=500)
        c.pos, c.oo = self.pos, self.oo
        c.snaps = {"SPY": {"dailyBar": {"o": 770.0}, "latestTrade": {"p": 772.0}}}
        Engine(c, self.conf, Journal(self.root)).run(today=TODAY, now=datetime(TODAY.year, TODAY.month, TODAY.day, hh, mm))
        book = json.loads((self.root / "zdte.json").read_text())
        log = [json.loads(l) for l in (self.root / "trades.jsonl").read_text().splitlines()]
        return c, book, log

    def test_live_round_trip_with_cancel_then_sell(self):
        self.fills = ["fill"]
        c, book, _ = self.cycle(10, 5)
        self.assertEqual(book["mode"], "live")
        self.assertEqual(book["rehearsal"]["sim_cash"], 990.0)        # the rehearsal is kept, not traded on
        self.assertNotIn("sim_cash", book)
        buy = c.orders[0]
        self.assertEqual((buy["side"], buy["type"], buy["limit_price"], buy["qty"]), ("buy", "limit", "0.08", "31"))  # ask + 1c
        self.assertEqual((book["today"]["qty"], book["today"]["price"], book["today"]["take_price"]), (31, 0.08, 0.24))
        sym = buy["symbol"]
        c, book, _ = self.cycle(10, 15)
        take = c.orders[0]
        self.assertEqual((take["side"], take["limit_price"], take["qty"]), ("sell", "0.24", "31"))
        c, book, _ = self.cycle(15, 30, bid=0.03)                     # time exit: cancel the take, then sell
        self.assertEqual(c.cancelled, ["order-1"])
        self.assertEqual(c.closed, [sym])
        self.assertEqual(book["today"]["status"], "open")             # booked once the broker shows us flat
        self.pos[:] = []
        c, book, log = self.cycle(15, 40)
        self.assertEqual((book["today"]["status"], book["today"]["proceeds"]), ("closed", 93.0))  # 31 x $0.03
        self.assertEqual(c.closed, [])
        self.assertEqual([e for e in log if e["kind"] == "zdte_result"][-1]["dry_run"], False)

    def test_an_unsold_expired_ticket_is_booked_the_next_day(self):
        # 2026-10-08: the bid was $0 at 15:30, the market sell found no buyer and the call expired;
        # the next day's run must book the loss before a new ticket replaces it
        book = json.loads((self.root / "zdte.json").read_text())
        book.update(mode="live", history=[], today={
            "date": (TODAY - timedelta(days=1)).isoformat(), "status": "open", "symbol": "SPY261008C00781000",
            "qty": 13, "price": 0.07, "paid": 91.0, "filled": True, "take_price": 0.21, "take_order": True,
            "exit_sent": True, "exit_bid": 0.0})
        (self.root / "zdte.json").write_text(json.dumps(book))
        self.fills = ["fill"]
        c, book, log = self.cycle(10, 5)
        first = book["history"][0]
        self.assertEqual((first["status"], first["proceeds"], first["ret"]), ("closed", 0.0, -1.0))
        self.assertIn("末日补记", [e for e in log if e["kind"] == "zdte_result"][0]["why"])
        self.assertEqual(c.orders[0]["qty"], "25")                     # half of 500 - 91 = 204.50, at $0.08

    def test_unfilled_buy_is_requoted_once_at_the_new_ask(self):
        self.fills = ["none", "fill"]
        c, book, log = self.cycle(10, 5, asks=[0.07, 0.08])            # the ask moved up a cent
        self.assertEqual(c.cancelled, ["order-1"])
        self.assertEqual([(o["limit_price"], o["qty"]) for o in c.orders], [("0.08", "31"), ("0.09", "27")])
        self.assertEqual((book["today"]["status"], book["today"]["qty"], book["today"]["price"]), ("open", 27, 0.09))
        self.assertEqual([e["attempt"] for e in log if e["kind"] == "zdte_fill"], [2])

    def test_no_chase_above_the_cap_and_no_trade_that_day(self):
        self.fills = ["none"]
        c, book, log = self.cycle(10, 5, asks=[0.07, 0.10])            # 0.11 > 0.07 x 1.3
        self.assertEqual((len(c.orders), c.cancelled), (1, ["order-1"]))
        self.assertEqual(book["today"]["status"], "skipped")
        self.assertIn("超过上限", [e for e in log if e["kind"] == "zdte_skip"][-1]["why"])
        c, book, _ = self.cycle(15, 30)                                # nothing left to do at the exit
        self.assertEqual((c.orders, c.closed), ([], []))
        self.assertEqual(book["today"]["status"], "skipped")

    def test_two_misses_cancel_both_and_skip(self):
        self.fills = ["none", "none"]
        c, book, log = self.cycle(10, 5)
        self.assertEqual(c.cancelled, ["order-1", "order-2"])
        self.assertEqual(book["today"]["status"], "skipped")
        self.assertIn("两次挂单都没成交", [e for e in log if e["kind"] == "zdte_skip"][-1]["why"])

    def test_partial_fill_keeps_what_was_bought(self):
        self.fills = [10]
        c, book, _ = self.cycle(10, 5)
        self.assertEqual((len(c.orders), c.cancelled), (1, ["order-1"]))  # the rest is cancelled, no re-quote
        self.assertEqual((book["today"]["qty"], book["today"]["paid"]), (10, 80.0))
        c, _, _ = self.cycle(10, 15)
        self.assertEqual((c.orders[0]["side"], c.orders[0]["qty"]), ("sell", "10"))

    def test_sizes_on_its_own_ledger_not_a_bigger_account(self):
        # the paper account reset to $50,000: the book still bets half of its own $500, and does not
        # mistake the account for a 100x win and switch phase
        self.fills = ["fill"]
        orig = FakeClient.account
        FakeClient.account = lambda self: {"equity": "50000", "last_equity": "50000", "cash": "50000"}
        try:
            c, book, log = self.cycle(10, 5)
        finally:
            FakeClient.account = orig
        self.assertEqual(c.orders[0]["qty"], "31")                     # 250 / 8, not 25,000 / 8
        self.assertEqual(book["phase"], "zero_dte")
        self.assertNotIn("zdte_switch", [e["kind"] for e in log])

    def test_live_round_ends_below_the_line_and_restarts(self):
        book = json.loads((self.root / "zdte.json").read_text())
        book.update({"mode": "live", "live_from": "2026-10-07", "history": [
            {"date": "2026-10-07", "paid": 250.0, "proceeds": 0.0, "status": "closed"},
            {"date": "2026-10-08", "paid": 210.0, "proceeds": 0.0, "status": "closed"}]})   # $500 -> $40, below the $50 line
        book.pop("sim_cash", None)
        (self.root / "zdte.json").write_text(json.dumps(book))
        c, book, log = self.cycle(9, 45)                               # before the entry: bookkeeping only
        self.assertEqual(book["rounds"], 2)
        self.assertIn("第 2 轮", [e for e in log if e["kind"] == "zdte_attempt_end"][-1]["why"])
        from hero import zero_dte as zd
        b = zd.Book(self.root / "zdte.json", 500)
        self.assertEqual(b.live_cash(), 500.0)                         # the new round starts at $500

    def test_take_filled_at_the_broker(self):
        self.fills = ["fill"]
        self.cycle(10, 5)
        self.cycle(10, 15)
        self.oo[:], self.pos[:] = [], []                               # the take fills
        c, book, _ = self.cycle(11, 0)
        self.assertEqual((book["today"]["exit"], book["today"]["proceeds"]), ("止盈 3 倍（券商挂单成交）", 744.0))  # 31 x 0.24
        self.assertEqual(c.orders, [])                                 # no second trade the same day


class ZeroDTEShadow(unittest.TestCase):
    """Single-stock same-day rule on real quotes: logged, never ordered."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.conf = {**cfg(options={"enabled": False}), "live_from": "2000-01-01", "launch_approved": True,
                     "zdte_shadow": {"enabled": True, "symbols": ["TSLA", "NVDA", "AAPL"], "offset": 0.006, "take": 3}}
        self.closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1)}

    def tearDown(self):
        self.tmp.cleanup()

    def cycle(self, hh, mm, quote):
        from datetime import datetime

        class Broker(FakeClient):
            def option_contracts(self, und, **kw):
                if und == "AAPL":
                    return []                                          # no same-day expiry
                exp = kw["expiration_date"]
                t = "C" if kw["type"] == "call" else "P"
                return [{"symbol": f"{und}{exp}{t}{k}", "strike_price": str(k), "expiration_date": exp}
                        for k in (395, 400, 402.5, 405, 410)]

            def option_snapshots(self, symbols):
                return {s: {"latestQuote": quote(s)} for s in symbols}
        c = Broker(self.closes)
        c.snaps = {"TSLA": {"dailyBar": {"o": 398.0}, "latestTrade": {"p": 400.0}},   # up: a call
                   "NVDA": {"dailyBar": {"o": 404.0}, "latestTrade": {"p": 400.0}},   # down: a put
                   "AAPL": {"dailyBar": {"o": 200.0}, "latestTrade": {"p": 201.0}}}
        Engine(c, self.conf, Journal(self.root)).run(today=TODAY, now=datetime(TODAY.year, TODAY.month, TODAY.day, hh, mm))
        book = json.loads((self.root / "zdte_shadow.json").read_text())["days"][TODAY.isoformat()]
        log = [json.loads(l) for l in (self.root / "trades.jsonl").read_text().splitlines()]
        return c, book, log

    def test_logs_real_spreads_takes_and_time_exits_without_orders(self):
        c, book, log = self.cycle(10, 5, lambda s: {"bp": 0.40, "ap": 0.60})
        options = lambda c: [o for o in c.orders if o["symbol"] not in self.closes]  # the stock sleeve may trade
        self.assertEqual(options(c), [])
        self.assertEqual(book["AAPL"], {"status": "no_expiry"})
        self.assertEqual((book["TSLA"]["kind"], book["TSLA"]["strike"]), ("C", 402.5))   # first strike >= 402.4
        self.assertEqual((book["NVDA"]["kind"], book["NVDA"]["strike"]), ("P", 395.0))   # last strike <= 397.6
        self.assertEqual(book["TSLA"]["spread"], 0.4)                                    # 0.20 / 0.50 mid
        self.assertEqual(len([e for e in log if e["kind"] == "zdte_shadow_open"]), 2)
        c, book, log = self.cycle(11, 0, lambda s: {"bp": 1.85, "ap": 1.95} if "TSLA" in s else {"bp": 0.30, "ap": 0.35})
        self.assertEqual((book["TSLA"]["status"], book["TSLA"]["ret"]), ("closed", 2.0))  # bid 1.85 >= 3 x 0.60
        self.assertEqual(book["NVDA"]["status"], "open")
        c, book, log = self.cycle(15, 30, lambda s: {"bp": 0.10, "ap": 0.14})
        self.assertEqual((book["NVDA"]["exit"], book["NVDA"]["ret"]), ("time", round(0.10 / 0.60 - 1, 3)))
        self.assertEqual(options(c), [])
        self.assertTrue(all(e["dry_run"] for e in log if e["kind"].startswith("zdte_shadow")))
        from hero import zdte_shadow as zs
        summ = zs.Book(self.root / "zdte_shadow.json").summary()
        self.assertEqual((summ["TSLA"]["takes"], summ["NVDA"]["n"]), (1, 1))


class SleeveBroker:
    """A small broker for the sleeve tests: orders by client id, fills decided by `fill(order)`."""

    def __init__(self, quotes, fill=None, cash=50_000):
        self.quotes, self.cash = quotes, cash
        self.fill = fill or (lambda o: o["side"] == "buy")  # resting sells (takes) wait for the test
        self.orders, self.pos, self.cancelled = {}, {}, []
        self.snaps = {"SPY": {"dailyBar": {"o": 700.0, "l": 699.0}, "latestTrade": {"p": 702.0}, "prevDailyBar": {"c": 700.0}}}
        self.bars = {}
        self.untradable, self.whole_only = set(), set()   # assets Alpaca does not trade / will not split

    def asset(self, sym): return {"symbol": sym, "tradable": sym not in self.untradable, "fractionable": sym not in self.whole_only}
    def account(self): return {"cash": str(self.cash), "equity": str(self.cash), "last_equity": str(self.cash)}
    def positions(self): return [{"symbol": k, "qty": str(v)} for k, v in self.pos.items() if v]
    def open_orders(self): return [o for o in self.orders.values() if o["status"] == "new"]
    def stock_snapshots(self, syms): return {s: self.snaps[s] for s in syms if s in self.snaps}
    def option_snapshots(self, syms):
        return {s: {"latestQuote": {"bp": self.quotes(s)[0], "ap": self.quotes(s)[1]}} for s in syms}
    def option_contracts(self, und, **kw):
        exp, t = kw["expiration_date_gte"], kw.get("type", "call")
        return [{"symbol": f"{und}{exp}{t[0].upper()}{k}", "strike_price": str(k), "expiration_date": exp, "type": t}
                for k in range(690, 716)]
    def daily_bars(self, syms, start, adjustment="all"): return {s: self.bars.get(s, []) for s in syms}

    def submit_order(self, **o):
        oid = f"id{len(self.orders)}"
        rec = {**o, "id": oid, "status": "new", "filled_qty": "0", "filled_avg_price": None}
        self.orders[o["client_order_id"]] = rec
        if o["type"] == "market" or self.fill(rec):
            self._fill(rec, float(o.get("limit_price") or self.quotes(o["symbol"])[0 if o["side"] == "sell" else 1] or 1))
        return {"id": oid}

    def _fill(self, rec, px):
        qty = float(rec.get("qty") or (float(rec["notional"]) / px))
        rec.update(status="filled", filled_qty=str(qty), filled_avg_price=str(px))
        sign = 1 if rec["side"] == "buy" else -1
        self.pos[rec["symbol"]] = round(self.pos.get(rec["symbol"], 0) + sign * qty, 6)

    def order_by_client_id(self, c): return self.orders.get(c, {})
    def orders_since(self, after): return [dict(o) for o in reversed(list(self.orders.values()))]
    def cancel_order(self, oid):
        for r in self.orders.values():
            if r["id"] == oid and r["status"] == "new":
                r["status"] = "canceled"
                self.cancelled.append(r["client_order_id"])
        return "canceled"


class Sleeves(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.specs = [{"id": "spy0dte-500", "kind": "zdte", "start": 500, "und": "SPY", "offset": 0.006, "take": 3},
                      {"id": "spy0dte-1000", "kind": "zdte", "start": 1000, "und": "SPY", "offset": 0.006, "take": 3}]
        self.cfg = {"sleeves": {"enabled": True, "fill_wait_s": 0}}

    def tearDown(self):
        self.tmp.cleanup()

    def cycle(self, broker, hh, mm, specs=None):
        from datetime import datetime
        from hero import sleeve_rules, sleeves
        specs = specs or self.specs
        book = sleeves.Book(self.root / "sleeves.json", specs, {"spy0dte-500": 279.0})
        j = Journal(self.root)
        sleeves.Runner(broker, j, self.cfg, specs, book, sleeve_rules.RULES, datetime(2026, 10, 8, hh, mm), date(2026, 10, 8),
                       sleep=lambda s: None).run()
        book.save()
        log = [json.loads(l) for l in (self.root / "trades.jsonl").read_text().splitlines()] if (self.root / "trades.jsonl").exists() else []
        return book, log

    def test_a_staked_ledger_bets_a_share_of_the_account_not_its_own_cash(self):
        """Owner, 12-08 (「为赚钱，改成每天押净值 1%」): `equity_stake` sizes an entry from the account's equity; the
        ledger's own cash is neither the budget nor a cap."""
        specs = [{"id": "spy0dte-near-500", "kind": "zdte", "start": 500, "und": "SPY", "offset": 0.003, "take": 3,
                  "half_take": True, "equity_stake": 0.005}]
        b = SleeveBroker(lambda s: (0.98, 1.00), cash=56_000)                           # stake = 0.5% x $56,000 = $280
        book, log = self.cycle(b, 10, 0, specs)
        buys = [o for o in b.orders.values() if o["side"] == "buy"]
        self.assertEqual([int(o["qty"]) for o in buys], [2])                             # $280 // $101 a contract: 2, not 500 // 101 = 4
        self.assertEqual(book.s("spy0dte-near-500")["cash"], round(500 - 2 * 101, 2))    # the ledger still keeps the running result
        self.assertIn("最多押账户净值的 0.50%（$280.00）", next(e["why"] for e in log if e["kind"] == "sleeve_buy"))

    def test_a_staked_ledger_sits_out_when_one_contract_costs_more_than_its_stake(self):
        specs = [{"id": "spy0dte-near-500", "kind": "zdte", "start": 500, "und": "SPY", "offset": 0.003, "take": 3,
                  "equity_stake": 0.005}]
        b = SleeveBroker(lambda s: (2.95, 3.00), cash=56_000)                           # $301 a contract > the $280 stake
        book, log = self.cycle(b, 10, 0, specs)
        self.assertEqual(b.orders, {})                                                   # never more than the stake: no "all in for one"
        self.assertEqual((book.s("spy0dte-near-500")["cash"], book.s("spy0dte-near-500")["round"]), (500.0, 1))
        self.assertIn("只少不多", next(e["why"] for e in log if e["kind"] == "sleeve_skip"))

    def test_two_unfilled_tries_leave_a_record(self):
        """12-24: near-500 bid twice at 10:00, neither filled, and nothing in the log said the day had no bet."""
        specs = [{"id": "spy0dte-near-500", "kind": "zdte", "start": 500, "und": "SPY", "offset": 0.003, "take": 3,
                  "half_take": True, "equity_stake": 0.005}]
        b = SleeveBroker(lambda s: (0.98, 1.00), fill=lambda o: False, cash=56_000)
        book, log = self.cycle(b, 10, 0, specs)
        self.assertEqual([o["status"] for o in b.orders.values()], ["canceled", "canceled"])
        self.assertEqual((book.s("spy0dte-near-500")["cash"], book.s("spy0dte-near-500")["open"]), (500.0, []))
        skip = [e for e in log if e["kind"] == "sleeve_skip"]
        self.assertEqual([(e["reason"], e["limit"]) for e in skip], [("unfilled", 1.01)])
        self.assertIn("两次挂单都没成交", skip[0]["why"])

        b = SleeveBroker(lambda s: (0.98, 1.00), fill=lambda o: o["client_order_id"].endswith("b2"), cash=56_000)
        (self.root / "sleeves.json").unlink()
        (self.root / "trades.jsonl").unlink()
        book, log = self.cycle(b, 10, 0, specs)                                          # the second try fills: no skip
        self.assertEqual([e["kind"] for e in log if e["kind"] in ("sleeve_skip", "sleeve_fill")], ["sleeve_fill"])

    def test_a_staked_ledger_has_no_rounds_and_buys_nothing_when_the_account_cannot_be_read(self):
        from hero import sleeves
        specs = [{"id": "spy0dte-near-500", "kind": "zdte", "start": 500, "und": "SPY", "offset": 0.003, "take": 3,
                  "equity_stake": 0.005}]
        book = sleeves.Book(self.root / "sleeves.json", specs, {"spy0dte-near-500": -120.0})   # lost more than it started with
        book.save()
        b = SleeveBroker(lambda s: (0.98, 1.00), cash=56_000)
        book, log = self.cycle(b, 10, 0, specs)
        s = book.s("spy0dte-near-500")
        self.assertEqual((s["round"], s["zeros"], s["cash"]), (1, 0, round(-120 - 2 * 101, 2)))   # no zero, no restart: it just bets its stake
        self.assertFalse([e for e in log if e["kind"] == "sleeve_round"])

        class Down(SleeveBroker):
            def account(self): raise RuntimeError("503")
        (self.root / "sleeves.json").unlink()
        (self.root / "trades.jsonl").unlink()
        d = Down(lambda s: (0.98, 1.00))
        book, log = self.cycle(d, 10, 0, specs)
        self.assertEqual(d.orders, {})                                                   # no equity, no stake, no order

    def test_two_sleeves_buy_the_same_contract_on_their_own_money_and_take_profits(self):
        b = SleeveBroker(lambda s: (0.08, 0.10))
        book, log = self.cycle(b, 10, 0)
        buys = [o for o in b.orders.values() if o["side"] == "buy"]
        self.assertEqual({o["symbol"] for o in buys}, {"SPY2026-10-08C707"})          # 702 x 1.006 = 706.2 -> 707
        self.assertEqual(sorted(int(o["qty"]) for o in buys), [12, 45])               # 139.5 / 11 and 500 / 11
        small = book.s("spy0dte-500")
        self.assertEqual((small["cash"], small["open"][0]["take"]), (round(279 - 12 * 11, 2), 0.33))  # 3 x $0.11
        takes = [o for o in b.orders.values() if o["side"] == "sell"]
        self.assertEqual(sorted(int(o["qty"]) for o in takes), [12, 45])
        for o in takes:                                                              # both takes fill
            b._fill(o, 0.33)
        book, log = self.cycle(b, 11, 0)
        self.assertEqual(book.s("spy0dte-500")["cash"], round(279 - 132 + 12 * 33, 2))
        self.assertEqual(book.s("spy0dte-1000")["cash"], round(1000 - 45 * 11 + 45 * 33, 2))
        self.assertEqual(b.pos["SPY2026-10-08C707"], 0)
        book, log = self.cycle(b, 12, 0)
        self.assertEqual(len([o for o in b.orders.values() if o["side"] == "buy"]), 2)  # one try a day

    def test_a_buy_notes_when_its_quote_and_last_trade_were_made_and_never_waits_on_the_note(self):
        # 11-19: at 09:40-10:00 the broker's SPY quotes were still the day before's close; the record now shows how old they are
        b = SleeveBroker(lambda s: (0.08, 0.10))
        plain = b.option_snapshots
        b.option_snapshots = lambda syms: {s: {**v, "latestQuote": {**v["latestQuote"], "t": "2026-10-08T14:00:01.546520818Z"},
                                               "latestTrade": {"p": 0.31, "t": "2026-10-08T13:44:58Z"}}
                                           for s, v in plain(syms).items()}
        book, log = self.cycle(b, 10, 0, self.specs[:1])
        buy = next(e for e in log if e["kind"] == "sleeve_buy")
        self.assertEqual((buy["ask"], buy["quote_ask"], buy["quote_at"], buy["last"], buy["last_at"]),
                         (0.10, 0.10, "2026-10-08T14:00:01.546520818Z", 0.31, "2026-10-08T13:44:58Z"))
        self.assertEqual(len([o for o in b.orders.values() if o["side"] == "buy"]), 1)
        b2, calls = SleeveBroker(lambda s: (0.08, 0.10)), []
        plain2 = b2.option_snapshots
        def flaky(syms):                                                    # the note's own request fails: the order still goes
            calls.append(syms)
            if len(calls) == 2:
                raise RuntimeError("no answer")
            return plain2(syms)
        b2.option_snapshots = flaky
        (self.root / "sleeves.json").unlink()
        (self.root / "trades.jsonl").unlink()
        book, log = self.cycle(b2, 10, 0, self.specs[:1])
        buy = next(e for e in log if e["kind"] == "sleeve_buy")
        self.assertNotIn("quote_ask", buy)                                  # no note this time
        self.assertEqual((len(calls) >= 2, len([o for o in b2.orders.values() if o["side"] == "buy"])), (True, 1))

    def test_no_option_is_bought_on_a_quote_from_before_todays_open(self):
        # 11-19: SPY's same-day options were filled at the day before's closing quote at 09:40 and 10:00 (owner 11-20: 「都看你」)
        from datetime import datetime
        from hero import sleeve_rules, sleeves

        def broker(stamp):
            b = SleeveBroker(lambda s: (0.08, 0.10))
            plain = b.option_snapshots
            b.option_snapshots = lambda syms: {s: {**v, "latestQuote": {**v["latestQuote"], **({"t": stamp} if stamp else {})}} for s, v in plain(syms).items()}
            return b

        def live(stamp):
            for f in ("sleeves.json", "trades.jsonl"):
                (self.root / f).unlink(missing_ok=True)
            b = broker(stamp)
            book, log = self.cycle(b, 10, 0, self.specs[:1])
            return len([o for o in b.orders.values() if o["side"] == "buy"]), [e for e in log if e["kind"] == "sleeve_skip"]

        n, skips = live("2026-10-07T20:15:00Z")                              # yesterday's closing quote
        self.assertEqual((n, len(skips), skips[0]["reason"], skips[0]["dry_run"], skips[0]["quote_at"]), (0, 1, "stale_quote", False, "2026-10-07T20:15:00Z"))
        self.assertIn("报价是 10-07 16:15（美东）的，早于今天 09:30 开盘，这一单不下", skips[0]["why"])
        self.assertEqual(live("2026-10-08T13:29:59Z")[0], 0)                 # a second before the open
        self.assertEqual(live("2026-10-08T13:30:00Z"), (1, []))              # the open itself: a quote of today's session
        self.assertEqual(live("2026-10-08T10:00:00-04:00"), (1, []))         # an offset instead of Z reads the same
        self.assertEqual(live("2026-10-08T14:00:01.546520818Z"), (1, []))    # the broker's nine decimals
        self.assertEqual(live(None), (1, []))                                # no timestamp: the order goes as before
        self.assertEqual(live("yesterday"), (1, []))                         # one that cannot be read: the same
        # the plan ledgers follow the same line: nothing is booked on an old quote
        def plan(stamp):
            for f in ("plan.json", "trades.jsonl"):
                (self.root / f).unlink(missing_ok=True)
            b = broker(stamp)
            book = sleeves.Book(self.root / "plan.json", self.specs)
            sleeves.Runner(b, Journal(self.root), self.cfg, self.specs, book, sleeve_rules.RULES, datetime(2026, 10, 8, 10, 0),
                           date(2026, 10, 8), sleep=lambda s: None).plan()
            log = [json.loads(l) for l in (self.root / "trades.jsonl").read_text().splitlines()]
            return b, [e["kind"] for e in log], log
        b, kinds, log = plan("2026-10-07T20:15:00Z")
        self.assertEqual((b.orders, kinds), ({}, ["sleeve_plan", "sleeve_skip", "sleeve_plan", "sleeve_skip"]))
        self.assertTrue(all(e["dry_run"] for e in log))
        self.assertIn("（演算）", log[1]["why"])
        self.assertIn("这一笔不记（报价太旧）", log[1]["why"])
        self.assertEqual(plan("2026-10-08T14:00:01Z")[1], ["sleeve_plan", "sleeve_plan_fill", "sleeve_plan", "sleeve_plan_fill"])
        self.assertEqual(plan(None)[1], ["sleeve_plan", "sleeve_plan_fill", "sleeve_plan", "sleeve_plan_fill"])

    def test_a_lost_ledger_is_rebuilt_from_the_broker_and_the_slot_is_not_bought_again(self):
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.cycle(b, 10, 0, self.specs[:1])
        buy = next(o for o in b.orders.values() if o["side"] == "buy")
        self.assertTrue(buy["client_order_id"].startswith("sl-spy0dte-500-20261008-"))   # the slot is in the id
        (self.root / "sleeves.json").unlink()                                            # the cycle's commit was lost
        book, log = self.cycle(b, 10, 10, self.specs[:1])
        self.assertEqual(len([o for o in b.orders.values() if o["side"] == "buy"]), 1)   # not bought again
        s = book.s("spy0dte-500")
        t = s["open"][0]
        self.assertEqual((t["qty"], t["cost"], t["trail"], t["exit_at"]), (12, 0.11, True, "15:30"))
        self.assertEqual(s["cash"], round(279 - 12 * 11, 2))
        self.assertIn(next(o for o in b.orders.values() if o["side"] == "sell")["client_order_id"], b.cancelled)  # its take
        self.assertTrue(any(e["kind"] == "sleeve_recover" for e in log))
        self.assertTrue(any(e["kind"] == "sleeve_skip" and "不重复买" in e["why"] for e in log))
        book, log = self.cycle(b, 10, 20, self.specs[:1])                                # known now: nothing more
        self.assertEqual(len(book.s("spy0dte-500")["open"]), 1)

    def test_a_lost_ticket_already_sold_at_the_broker_is_booked_closed(self):
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.cycle(b, 10, 0, self.specs[:1])
        b._fill(next(o for o in b.orders.values() if o["side"] == "sell"), 0.33)          # the take filled
        (self.root / "sleeves.json").unlink()
        book, log = self.cycle(b, 11, 0, self.specs[:1])
        s = book.s("spy0dte-500")
        self.assertEqual(s["open"], [])
        self.assertEqual((s["closed"][-1]["exit_price"], s["closed"][-1]["ret"]), (0.33, 2.0))
        self.assertEqual(s["cash"], round(279 - 132 + 12 * 33, 2))

    def test_orders_from_before_slot_keyed_ids_are_never_recovered(self):
        b = SleeveBroker(lambda s: (0.08, 0.10))
        b.submit_order(symbol="SPY2026-10-08C707", qty="3", side="buy", type="limit", limit_price="0.11", time_in_force="day",
                       client_order_id="sl-spy0dte-500-0123456789-b1")                     # an old random ticket id
        book, log = self.cycle(b, 9, 0, self.specs[:1])
        self.assertEqual(book.s("spy0dte-500")["open"], [])
        self.assertFalse(any(e["kind"] == "sleeve_recover" for e in log))

    def test_the_runner_half_shares_the_buy_ticket_id(self):
        b = SleeveBroker(lambda s: (0.08, 0.10))
        book, _ = self.cycle(b, 10, 0, [{**self.specs[1], "half_take": True}])
        tids = sorted(t["tid"] for t in book.s("spy0dte-1000")["open"])
        self.assertEqual(len(tids), 2)
        self.assertEqual(tids[1], tids[0] + "r")

    def test_stop_entries_keeps_selling_open_tickets_but_buys_nothing_new(self):
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.cycle(b, 10, 0, self.specs[:1])                                             # one open ticket
        stopped = [{**self.specs[0], "stop_entries": True}]
        b.quotes = lambda s: (0.02, 0.03)
        book, log = self.cycle(b, 15, 30, stopped)
        self.assertEqual(book.s("spy0dte-500")["open"], [])                              # still sold at its time exit
        fresh = SleeveBroker(lambda s: (0.08, 0.10))
        (self.root / "sleeves.json").unlink()
        book, log = self.cycle(fresh, 10, 0, stopped)
        self.assertEqual(fresh.orders, {})                                               # nothing new bought

    def test_unfilled_is_requoted_once_then_dropped(self):
        b = SleeveBroker(lambda s: (0.08, 0.10), fill=lambda o: False)
        book, log = self.cycle(b, 10, 0, self.specs[:1])
        self.assertEqual(len([o for o in b.orders.values() if o["side"] == "buy"]), 2)
        self.assertEqual(len(b.cancelled), 2)
        self.assertEqual(book.s("spy0dte-500")["open"], [])
        self.assertEqual(book.s("spy0dte-500")["cash"], 279.0)

    def test_time_exit_cancels_the_take_and_sells_only_its_own_contracts(self):
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.cycle(b, 10, 0)
        b.quotes = lambda s: (0.02, 0.03)
        book, log = self.cycle(b, 15, 30)
        sells = [o for o in b.orders.values() if o["side"] == "sell" and o["type"] == "market"]
        self.assertEqual(sorted(int(o["qty"]) for o in sells), [12, 45])
        self.assertEqual(len(b.cancelled), 2)                                        # both takes first
        self.assertEqual(book.s("spy0dte-500")["cash"], round(279 - 132 + 12 * 2, 2))
        self.assertTrue(all(not s["open"] for s in book.d["sleeves"].values()))

    def test_a_vanished_position_whose_sell_the_broker_filled_is_booked_at_the_fill(self):
        # 10-30: the MRVL put's 15:30 sell filled at $23.10; the 15:40 cycle could not read the order, saw no position
        # and booked "expired worthless". The journal's fills (recorded each cycle) say what really happened.
        from datetime import datetime
        from hero import sleeve_rules, sleeves
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.cycle(b, 10, 0, self.specs[:1])
        sym = next(iter(b.pos))
        for o in b.orders.values():
            if o["side"] == "sell":
                o["status"] = "expired"
        b.quotes = lambda s: (0.05, 0.06)
        real = b.submit_order

        def unconfirmed(**o):                                                        # the sell goes out but never confirms
            if o["side"] == "sell" and o["type"] == "market":
                oid = f"id{len(b.orders)}"
                b.orders[o["client_order_id"]] = {**o, "id": oid, "status": "new", "filled_qty": "0", "filled_avg_price": None}
                return {"id": oid}
            return real(**o)
        b.submit_order = unconfirmed
        book, log = self.cycle(b, 15, 30, self.specs[:1])                            # the time exit goes out
        sell = [o for o in b.orders.values() if o["side"] == "sell" and o["type"] == "market"][-1]
        sell["status"] = None                                                        # the next cycle cannot read it...
        b.pos[sym] = 0                                                               # ...and the position is gone
        (self.root / "fills.jsonl").write_text(json.dumps({"symbol": sym, "side": "sell", "qty": "12", "price": "0.07",
                                                            "transaction_time": "2026-10-09T19:30:39Z", "type": "fill"}) + "\n")
        book = sleeves.Book(self.root / "sleeves.json", self.specs[:1])
        sleeves.Runner(b, Journal(self.root), self.cfg, self.specs[:1], book, sleeve_rules.RULES, datetime(2026, 10, 9, 15, 40),
                       date(2026, 10, 9), sleep=lambda s: None).run()
        s = book.s("spy0dte-500")
        self.assertEqual(s["open"], [])
        self.assertEqual(s["closed"][-1]["proceeds"], round(12 * 0.07 * 100, 2))
        self.assertIn("按券商成交记录", s["closed"][-1]["how"])

    def broker_sold_first(self, b, sym, own=None):
        """The broker sells the contract itself at 15:30 on expiry day, before our sell: market sells are refused,
        except the quantity `own` (a ledger whose own sell did go through, at the bid)."""
        real = b.submit_order

        def refused(**o):
            if o["side"] == "sell" and o["type"] == "market":
                if own is not None and o["qty"] == own:
                    return real(**o)
                b.pos[sym] = 0
                raise RuntimeError("403: account not eligible to trade uncovered option contracts")
            return real(**o)
        b.submit_order = refused

    def next_morning(self, b):
        from datetime import datetime
        from hero import sleeve_rules, sleeves
        book = sleeves.Book(self.root / "sleeves.json", self.specs)
        sleeves.Runner(b, Journal(self.root), self.cfg, self.specs, book, sleeve_rules.RULES, datetime(2026, 10, 9, 9, 30),
                       date(2026, 10, 9), sleep=lambda s: None).run()
        return book

    def test_a_contract_the_broker_sold_at_1530_is_booked_at_that_fill_the_next_morning(self):
        # 11-10: Alpaca sells an in-the-money contract itself at 15:30 on expiry day, a second before our sell. The
        # bounce ledgers' own 15:50 sell was refused, the next cycle was the next morning, "today's" fills were empty
        # and two AVGO calls sold at $4.75 were booked as expired worthless (-100% instead of +230%).
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.cycle(b, 10, 0)                                                         # 12 and 45 contracts, two ledgers
        sym = next(iter(b.pos))
        for o in b.orders.values():
            if o["side"] == "sell":
                o["status"] = "expired"
        b.quotes = lambda s: (0.05, 0.06)
        self.broker_sold_first(b, sym)
        (self.root / "fills.jsonl").write_text(json.dumps({"symbol": sym, "side": "sell", "qty": "57", "price": "0.07",
                                                            "transaction_time": "2026-10-08T19:30:35Z", "type": "fill"}) + "\n")
        book, log = self.cycle(b, 15, 30)                                            # both sells are refused
        self.assertEqual(len([e for e in log if e["kind"] == "order_error"]), 2)
        self.assertTrue(all(s["open"] for s in book.d["sleeves"].values()))
        book = self.next_morning(b)
        for sid, qty in (("spy0dte-500", 12), ("spy0dte-1000", 45)):
            done = book.s(sid)["closed"][-1]
            self.assertEqual((book.s(sid)["open"], done["proceeds"]), ([], round(qty * 0.07 * 100, 2)))
            self.assertIn("按券商成交记录", done["how"])

    def test_the_broker_fill_is_not_blended_with_a_sale_another_ledger_already_booked(self):
        # Two ledgers, one contract: the first sold its own 12 at $0.20 and booked them; the broker had sold the other
        # 45 at $0.07. The second ledger gets $0.07, not the average of all 57.
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.cycle(b, 10, 0)
        sym = next(iter(b.pos))
        for o in b.orders.values():
            if o["side"] == "sell":
                o["status"] = "expired"
        b.quotes = lambda s: (0.20, 0.22)
        self.broker_sold_first(b, sym, own="12")
        (self.root / "fills.jsonl").write_text("".join(json.dumps(f) + "\n" for f in (
            {"symbol": sym, "side": "sell", "qty": "45", "price": "0.07", "transaction_time": "2026-10-08T19:30:35Z", "type": "fill"},
            {"symbol": sym, "side": "sell", "qty": "12", "price": "0.20", "transaction_time": "2026-10-08T19:30:36Z", "type": "fill"})))
        book, log = self.cycle(b, 15, 30)
        self.assertEqual((book.s("spy0dte-500")["open"], book.s("spy0dte-500")["closed"][-1]["exit_price"]), ([], 0.2))
        self.assertTrue(book.s("spy0dte-1000")["open"])
        book = self.next_morning(b)
        done = book.s("spy0dte-1000")["closed"][-1]
        self.assertEqual((book.s("spy0dte-1000")["open"], done["exit_price"], done["proceeds"]), ([], 0.07, 315.0))

    def test_a_ticket_booked_at_the_wrong_price_is_rebooked_and_only_the_cash_moves(self):
        from hero import sleeves
        book = sleeves.Book(self.root / "sleeves.json", self.specs)
        s = book.s("spy0dte-1000")
        t = {"tid": "t1", "kind": "zdte", "sym": "AVGO261109C00317500", "asset": "option", "und": "AVGO", "qty": 2, "cost": 1.43,
             "paid": 286.0, "opened": "2026-11-09 10:00"}
        book.open_ticket("spy0dte-1000", t)
        book.close_ticket("spy0dte-1000", t, 0.0, "券商已无持仓（到期作废）", "2026-11-10 09:32")
        self.assertEqual(s["cash"], 714.0)
        done = book.rebook_ticket("spy0dte-1000", "t1", 4.75, "到期日 15:30 券商平仓（按券商成交记录）")
        self.assertEqual((s["cash"], s["best"], done["proceeds"], done["ret"], done["closed"]), (1664.0, 1664.0, 950.0, 2.322, "2026-11-10 09:32"))
        self.assertEqual(len(s["closed"]), 1)
        s["round_from"] = 1                                                          # the round has ended since: history
        self.assertIsNone(book.rebook_ticket("spy0dte-1000", "t1", 1.0, "x"))
        self.assertEqual(s["cash"], 1664.0)

    def test_with_no_bid_the_sell_is_a_one_cent_limit_then_booked_at_zero_once_expired(self):
        from datetime import datetime
        from hero import sleeve_rules, sleeves
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.cycle(b, 10, 0, self.specs[:1])
        sym = next(iter(b.pos))
        for o in b.orders.values():
            if o["side"] == "sell":
                o["status"] = "expired"                                              # the day's take never filled
        b.quotes = lambda s: (0.0, 0.03)
        real = b.submit_order

        def no_quote(**o):
            if o["side"] == "sell" and o["type"] == "market":
                raise RuntimeError("403: order has been rejected due to no available quote for symbol")
            return real(**o)
        b.submit_order = no_quote
        book, log = self.cycle(b, 15, 30, self.specs[:1])
        book, log = self.cycle(b, 15, 40, self.specs[:1])
        sells = [o for o in b.orders.values() if o["side"] == "sell" and o["status"] == "new"]
        self.assertEqual([(o["type"], o["limit_price"], o["qty"]) for o in sells], [("limit", "0.01", "12")])  # once, not again
        self.assertEqual([e for e in log if e["kind"] == "order_error"], [])
        self.assertIn("挂 $0.01 限价卖", [e for e in log if e["kind"] == "sleeve_exit"][-1]["why"])
        b.pos[sym] = 0                                                               # expired worthless overnight
        sells[0]["status"] = "expired"
        book = sleeves.Book(self.root / "sleeves.json", self.specs[:1])
        sleeves.Runner(b, Journal(self.root), self.cfg, self.specs[:1], book, sleeve_rules.RULES, datetime(2026, 10, 9, 9, 30),
                       date(2026, 10, 9), sleep=lambda s: None).run()
        s = book.s("spy0dte-500")
        self.assertEqual((s["open"], s["closed"][-1]["proceeds"], s["closed"][-1]["how"]), ([], 0.0, "券商已无持仓（到期作废）"))
        self.assertEqual(s["cash"], round(279 - 12 * 11, 2))

    def test_a_one_cent_sell_that_fills_is_booked_at_a_cent(self):
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.cycle(b, 10, 0, self.specs[:1])
        for o in b.orders.values():
            if o["side"] == "sell":
                o["status"] = "expired"
        b.quotes = lambda s: (0.0, 0.03)
        b.fill = lambda o: o["side"] == "buy" or o.get("limit_price") == "0.01"     # someone takes the cent
        book, log = self.cycle(b, 15, 30, self.specs[:1])
        s = book.s("spy0dte-500")
        self.assertEqual((s["open"], s["closed"][-1]["proceeds"]), ([], 12.0))       # 12 contracts x $0.01 x 100

    def test_half_take_splits_into_a_take_ticket_and_a_trailing_runner(self):
        spec = [{**self.specs[0], "half_take": True}]
        b = SleeveBroker(lambda s: (0.08, 0.10))
        book, log = self.cycle(b, 10, 0, spec)
        s = book.s("spy0dte-500")
        self.assertEqual(sorted((t["qty"], bool(t.get("take_cid")), t["trail"]) for t in s["open"]), [(6, False, True), (6, True, False)])
        self.assertEqual(round(sum(t["paid"] for t in s["open"]), 2), 132.0)
        self.assertEqual([int(o["qty"]) for o in b.orders.values() if o["side"] == "sell"], [6])   # the take covers its half only
        self.assertIn("另 6 张翻倍后回撤 40% 卖", [e for e in log if e["kind"] == "sleeve_fill"][-1]["why"])
        b.quotes = lambda s: (0.30, 0.31)                                            # the runner's best bid: 0.30 > 2 x 0.11
        book, log = self.cycle(b, 11, 0, spec)
        b.quotes = lambda s: (0.15, 0.16)                                            # 50% off the best: the runner goes
        book, log = self.cycle(b, 11, 10, spec)
        s = book.s("spy0dte-500")
        self.assertEqual([(t["qty"], t["trail"]) for t in s["open"]], [(6, False)])  # the take half still rests
        self.assertEqual(s["closed"][-1]["proceeds"], 90.0)                           # 6 x $0.15 x 100

    def test_one_shot_goes_all_in_without_a_take_and_holds_to_1555(self):
        spec = [{"id": "oneshot-500", "kind": "oneshot", "start": 500, "und": "SPY", "offset": 0.01, "fraction": 1.0}]
        b = SleeveBroker(lambda s: (0.08, 0.10))
        book, log = self.cycle(b, 10, 0, spec)
        s = book.s("oneshot-500")
        self.assertEqual([(t["qty"], bool(t.get("take_cid")), t["expiry_out"]) for t in s["open"]], [(45, False, "15:55")])
        self.assertTrue(s["open"][0]["sym"].endswith("C710"))                         # 702 x 1.01 = 709.0 -> 710
        self.assertIn("全仓、不止盈，拿到 15:55", s["open"][0]["why"])
        book, _ = self.cycle(b, 15, 30, spec)
        self.assertEqual(len(book.s("oneshot-500")["open"]), 1)                      # still held at 15:30
        book, _ = self.cycle(b, 15, 55, spec)
        self.assertEqual(book.s("oneshot-500")["open"], [])

    def test_a_round_ends_below_ten_percent_and_restarts(self):
        b = SleeveBroker(lambda s: (0.08, 0.10))
        book, _ = self.cycle(b, 10, 0, self.specs[:1])
        book.s("spy0dte-500")["cash"] = 20.0
        b.quotes = lambda s: (0.01, 0.02)                                            # sold 12 at $0.01: $32 < $50
        book.save()
        book, log = self.cycle(b, 15, 30, self.specs[:1])
        s = book.s("spy0dte-500")
        self.assertEqual((s["round"], s["zeros"], s["cash"]), (2, 1, 500.0))
        self.assertIn("归零", [e for e in log if e["kind"] == "sleeve_round"][-1]["why"])

    def test_cannot_afford_one_contract_skips(self):
        # a contract dearer than a whole fresh ledger: no restart would help (10-23), so it is skipped as before
        b = SleeveBroker(lambda s: (5.00, 6.00))                                      # $600 a contract on a $500 ledger
        book, log = self.cycle(b, 10, 0, self.specs[:1])
        self.assertEqual([o for o in b.orders.values()], [])
        self.assertEqual([e for e in log if e["kind"] == "sleeve_round"], [])
        self.assertIn("超过这笔可用", [e for e in log if e["kind"] == "sleeve_skip"][-1]["why"])
        from hero import research_plan_review as r                                   # owner, 10-19: follow it anyway
        skip = [e for e in log if e["kind"] == "sleeve_skip"]
        got = r.picks(skip, skip[-1]["ts"][:10])
        self.assertEqual((got[0]["qty"], got[0]["limit"], got[0]["shadow"]), (1, 6.0, "买不起一张"))

    def test_half_cannot_buy_one_but_the_ledger_can_goes_all_in_for_one(self):
        # owner, 10-22 (「不要把自己越改越保守了」): QQQ 0DTE sat out from 10-14 on -- half its ledger was below one contract
        b = SleeveBroker(lambda s: (1.50, 2.00))                                       # $201 a contract; half of $279 is $139.50
        book, log = self.cycle(b, 10, 0, self.specs[:1])
        buys = [o for o in b.orders.values() if o["side"] == "buy"]
        self.assertEqual([int(o["qty"]) for o in buys], [1])
        self.assertIn("押上账本买 1 张", [e for e in log if e["kind"] == "sleeve_buy"][-1]["why"])
        self.assertLess(book.s("spy0dte-500")["cash"], 279 - 139.5)                    # more than half went in
        from hero import sleeves
        self.assertEqual(sleeves.units(139.5, 279.0, 201.0), (1, True))
        self.assertEqual(sleeves.units(139.5, 200.0, 201.0), (0, False))               # not even the whole ledger: no trade
        self.assertEqual(sleeves.units(500.0, 1000.0, 201.0), (2, False))              # the half buys two: unchanged

    def test_a_flat_ledger_that_cannot_buy_one_contract_is_a_zero_and_restarts_at_once(self):
        # owner, 10-23 (「改」): QQQ 0DTE sat at $127 with a $175 contract -- above the zero line, below one contract, no samples
        from hero import sleeves
        b = SleeveBroker(lambda s: (2.50, 3.00))                                       # $301 a contract; the ledger has $279
        book, log = self.cycle(b, 10, 0, self.specs[:1])
        rounds = [e for e in log if e["kind"] == "sleeve_round"]
        self.assertEqual(len(rounds), 1)
        self.assertIn("连一张 $300.00 都买不起，算归零，从 $500 重开第 2 轮", rounds[0]["why"])   # $3.01 ticks to $3.00
        self.assertFalse(rounds[0]["dry_run"])
        buys = [o for o in b.orders.values() if o["side"] == "buy"]
        self.assertEqual([int(o["qty"]) for o in buys], [1])                          # half of the fresh $500 cannot: all in
        s = book.s("spy0dte-500")
        self.assertEqual((s["round"], s["zeros"], s["cash"], book.d["topups"]), (2, 1, 200.0, 221.0))
        self.assertIn("押上账本买 1 张", [e for e in log if e["kind"] == "sleeve_buy"][-1]["why"])
        # not flat, affordable, or dearer than a whole fresh ledger: no restart
        other = sleeves.Book(self.root / "b.json", self.specs, {"spy0dte-500": 279.0})
        self.assertIsNone(other.dead_zone_restart("spy0dte-500", 250.0))
        self.assertIsNone(other.dead_zone_restart("spy0dte-500", 501.0))
        other.s("spy0dte-500")["open"].append({"tid": "x", "paid": 10.0})
        self.assertIsNone(other.dead_zone_restart("spy0dte-500", 300.0))

    def test_every_round_is_kept_with_its_peak_and_length(self):
        from hero import sleeves
        book = sleeves.Book(self.root / "r.json", self.specs, {"spy0dte-500": 30.0})
        s = book.s("spy0dte-500")
        s["best"], s["closed"] = 900.0, [{"tid": "a"}, {"tid": "b"}, {"tid": "c"}]
        self.assertIn("归零", book.round_check("spy0dte-500", {"zero_line": 0.1, "target": 10000}, "2026-10-23"))
        self.assertEqual(s["rounds"], [{"round": 1, "end": "zero", "cash": 30.0, "peak": 900.0, "trades": 3, "day": "2026-10-23"}])
        self.assertEqual((s["round"], s["round_from"], s["cash"]), (2, 3, 500.0))
        s["cash"], s["best"] = 120.0, 500.0
        s["closed"].append({"tid": "d"})
        self.assertIn("算归零", book.dead_zone_restart("spy0dte-500", 300.0, "2026-10-26"))
        self.assertEqual(s["rounds"][-1], {"round": 2, "end": "zero", "cash": 120.0, "peak": 500.0, "trades": 1, "day": "2026-10-26"})
        s["cash"] = 10400.0
        self.assertIn("成功", book.round_check("spy0dte-500", {"zero_line": 0.1, "target": 10000}, "2026-10-27"))
        self.assertEqual((s["rounds"][-1]["end"], s["rounds"][-1]["peak"], s["heroes"]), ("hero", 10400.0, 1))

    def test_a_plan_ledger_in_the_dead_zone_restarts_the_same_way(self):
        from datetime import datetime
        from hero import sleeve_rules, sleeves
        b = SleeveBroker(lambda s: (2.50, 3.00))
        specs = [{**self.specs[0], "id": "x-500"}]
        book = sleeves.Book(self.root / "plan.json", specs, {"x-500": 279.0})
        sleeves.Runner(b, Journal(self.root), self.cfg, specs, book, sleeve_rules.RULES, datetime(2026, 10, 8, 10, 0),
                       date(2026, 10, 8), sleep=lambda s: None).plan()
        log = [json.loads(l) for l in (self.root / "trades.jsonl").read_text().splitlines()]
        rounds = [e for e in log if e["kind"] == "sleeve_round"]
        self.assertEqual(len(rounds), 1)
        self.assertTrue(rounds[0]["dry_run"] and rounds[0]["why"].endswith("重开第 2 轮（演算）"))
        s = book.s("x-500")
        self.assertEqual((s["round"], s["zeros"], s["open"][0]["qty"], s["cash"]), (2, 1, 1, 200.0))   # booked at the $3.00 ask
        self.assertEqual(b.orders, {})

    def test_plan_scales_a_share_pick(self):
        # a 3x inverse fund takes a third of the notional (hero.sleeve_rules.Peer)
        from datetime import datetime
        from hero import sleeves
        b = SleeveBroker(lambda s: (0.08, 0.10))
        b.snaps = {"SOXS": {"dailyBar": {"o": 50.0}, "latestTrade": {"p": 50.0}, "prevDailyBar": {"c": 45.0}}}
        rule = type("R", (), {"entries": lambda self, run, spec, s: ("2026-10-08", [
            {"sym": "SOXS", "asset": "stock", "und": "SMH", "ask": 50.0, "whole": False, "scale": 1 / 3, "exit_at": "15:50", "why": "x"}])})()
        spec = {"id": "p-900", "kind": "peer", "start": 900, "fraction": 1.0}
        book = sleeves.Book(self.root / "plan.json", [spec])
        sleeves.Runner(b, Journal(self.root), self.cfg, [spec], book, {"peer": rule}, datetime(2026, 10, 8, 9, 40),
                       date(2026, 10, 8), sleep=lambda s: None).plan()
        t = book.s("p-900")["open"][0]
        self.assertEqual((t["sym"], t["qty"], t["paid"]), ("SOXS", 6.0, 300.0))        # 900 / 3 = $300 at $50

    def test_plan_goes_all_in_the_same_way(self):
        b = SleeveBroker(lambda s: (2.00, 3.00))                                       # $301 a contract; half of $500 is $250
        book, log = self.plan_cycle(b, 10, 0, [{**self.specs[0], "id": "x-500"}])
        s = book.s("x-500")
        self.assertEqual(s["open"][0]["qty"], 1)
        self.assertIn("押上账本", [e for e in log if e["kind"] == "sleeve_plan"][-1]["why"])
        self.assertEqual(b.orders, {})

    def test_a_plan_ledger_sits_out_a_ticket_over_a_report_as_a_live_one_does(self):
        """12-27: the real ledgers have not held an option over a report since 10-19, but their paper stand-ins had no such
        gate, and a restore line reads the stand-in's record. The two kinds that study exactly that keep doing it."""
        from datetime import datetime
        from hero import sleeves
        pk = {"sym": "AAA261113C00100000", "asset": "option", "und": "AAA", "ask": 0.5, "expiry": "2026-11-13", "exit_day": "2026-11-11", "exit_at": "15:50", "why": "x"}
        rule = type("R", (), {"entries": lambda self, run, spec, s: ("2026-11-04", [pk])})()
        def cycle(kind, report, live=False):
            for f in ("plan.json", "trades.jsonl"):
                (self.root / f).unlink(missing_ok=True)
            b = SleeveBroker(lambda s: (0.45, 0.50))
            spec = {"id": "x-500", "kind": kind, "start": 500, "fraction": 0.5}
            book = sleeves.Book(self.root / "plan.json", [spec])
            run = sleeves.Runner(b, Journal(self.root), self.cfg, [spec], book, {kind: rule}, datetime(2026, 11, 4, 15, 50), date(2026, 11, 4), sleep=lambda s: None)
            run._cal = {"AAA": [{"date": report, "time": "post-market"}]}
            run.enter() if live else run.plan()
            log = [json.loads(l) for l in (self.root / "trades.jsonl").read_text().splitlines()]
            return [e for e in log if e["kind"] == "sleeve_skip"], len(book.s("x-500")["open"])
        skips, held = cycle("dipweek", "2026-11-10")                                       # after the close on 11-10: the ticket is still open on 11-11
        self.assertEqual((held, [e["reason"] for e in skips], skips[0]["dry_run"]), (0, ["report"], True))
        self.assertIn("x-500（演算）：AAA 2026-11-10盘后发财报，这张期权会拿过财报", skips[0]["why"])
        self.assertEqual([e["why"].split("：", 1)[1] for e in cycle("dipweek", "2026-11-10", live=True)[0]], [skips[0]["why"].split("：", 1)[1]])   # the live words
        self.assertEqual(cycle("dipweek", "2026-11-11"), ([], 1))                             # it is sold before that report's reaction
        self.assertEqual([cycle(k, "2026-11-10") for k in sleeves.HOLDS_REPORTS], [([], 1), ([], 1)])

    def test_an_old_calendar_buys_no_option_on_a_stock_and_leaves_the_funds_alone(self):
        # 2027-01-01: the calendar came back empty; the main account would have stopped after three days, these ledgers never
        from unittest import mock
        from hero import sleeves
        (self.root / "data").mkdir()
        (self.root / "data" / "universe.json").write_text(json.dumps({"stocks": ["AAA"], "etfs": ["SPY"]}))
        def words(cal, und="AAA", asset="option"):
            path = self.root / "data" / "earnings.json"
            path.unlink(missing_ok=True) if cal is None else path.write_text(json.dumps({"fetched_on": "2026-11-04", "symbols": ["AAA", "SPY"], "reports": {}, **cal}))
            run = sleeves.Runner.__new__(sleeves.Runner)
            run.today = date(2026, 11, 4)
            with mock.patch.object(sleeves, "ROOT", self.root):
                return run.over_a_report({"asset": asset, "und": und, "expiry": "2026-11-13"})
        self.assertIsNone(words({}))                                                            # whole today
        self.assertIsNone(words({"whole_on": "2026-11-01"}))                                    # three days old
        self.assertIn("不知道 AAA 这几天发不发财报", words({"whole_on": "2026-10-31"}))              # four
        self.assertIn("不知道 AAA", words(None))                                                  # no file at all
        self.assertEqual([words({"whole_on": "2026-10-31"}, und="SPY"), words({"whole_on": "2026-10-31"}, asset="stock")], [None, None])

    def test_plan_only_logs_what_it_would_buy_and_sends_nothing(self):
        from datetime import datetime
        from hero import sleeve_rules, sleeves
        b = SleeveBroker(lambda s: (0.08, 0.10))
        book = sleeves.Book(self.root / "plan.json", self.specs)
        sleeves.Runner(b, Journal(self.root), self.cfg, self.specs, book, sleeve_rules.RULES, datetime(2026, 10, 8, 10, 0),
                       date(2026, 10, 8), sleep=lambda s: None).plan()
        self.assertEqual(b.orders, {})
        log = [json.loads(l) for l in (self.root / "trades.jsonl").read_text().splitlines()]
        self.assertEqual([e["kind"] for e in log], ["sleeve_plan", "sleeve_plan_fill", "sleeve_plan", "sleeve_plan_fill"])
        self.assertIn("45 张 × $0.11", log[-2]["why"])
        self.assertTrue(all(e["dry_run"] for e in log))

    def plan_cycle(self, broker, hh, mm, specs, day=None):
        from datetime import datetime
        from hero import sleeve_rules, sleeves
        day = day or date(2026, 10, 8)
        book = sleeves.Book(self.root / "plan.json", specs)
        sleeves.Runner(broker, Journal(self.root), self.cfg, specs, book, sleeve_rules.RULES,
                       datetime(day.year, day.month, day.day, hh, mm), day, sleep=lambda s: None).plan()
        book.save()
        log = [json.loads(l) for l in (self.root / "trades.jsonl").read_text().splitlines()] if (self.root / "trades.jsonl").exists() else []
        return book, log

    def test_plan_books_the_pick_at_the_ask_and_takes_profit_once_the_bid_gets_there(self):
        # owner, 10-21: a stopped rule must still show what it would have made
        b = SleeveBroker(lambda s: (0.08, 0.10))
        spec = [self.specs[1]]                                                          # $1,000, 0.6% out, 3x take
        book, log = self.plan_cycle(b, 10, 0, spec)
        s = book.s("spy0dte-1000")
        t = s["open"][0]
        self.assertEqual((t["qty"], t["cost"], t["paid"], t["take"], t["sim"]), (45, 0.10, 450.0, 0.30, True))  # sized at the limit, booked at the ask
        self.assertEqual(s["cash"], 550.0)
        self.assertEqual(b.orders, {})
        self.assertIn("按卖价 $0.10 记作买进 45 张", [e for e in log if e["kind"] == "sleeve_plan_fill"][-1]["why"])
        b.quotes = lambda sym: (0.30, 0.32)                                              # the bid reaches the take
        book, log = self.plan_cycle(b, 10, 10, spec)
        s = book.s("spy0dte-1000")
        self.assertEqual((s["open"], s["closed"][-1]["proceeds"], s["closed"][-1]["ret"], s["cash"]), ([], 1350.0, 2.0, 1900.0))
        res = [e for e in log if e["kind"] == "sleeve_plan_result"]
        self.assertEqual(len(res), 1)
        self.assertIn("3 倍止盈", res[0]["why"])
        self.assertTrue(res[0]["dry_run"])
        self.assertEqual(b.orders, {})                                                 # never an order
        self.assertEqual(len([e for e in log if e["kind"] == "sleeve_plan_fill"]), 1)  # one try a day

    def test_plan_lottery_sample_books_one_contract_a_find_and_alerts_once(self):
        # owner, 10-21「先大胆点 取样本」: every find a fixed 1 contract; the alert goes to the trade feed
        b = SleeveBroker(lambda s: (0.08, 0.10))
        b.snaps["SPY"] = {"dailyBar": {"o": 700.0, "l": 699.0}, "latestTrade": {"p": 702.0}, "prevDailyBar": {"c": 660.0}}  # +6%, above open
        b.most_actives = lambda top: []
        spec = [{"id": "fadelotto-plan", "kind": "fadelotto", "start": 10000, "gap": 0.03, "max_ask": 1.0, "scan_from": "10:00",
                 "scan_until": "15:00", "watch": ["SPY"], "every": True, "qty": 1, "alert": True, "alert_gap": 0.05,
                 "alert_max_ask": 0.5, "zero_line": 0, "target": 1000000000, "plan_only": True}]
        book, log = self.plan_cycle(b, 10, 30, spec)
        s = book.s("fadelotto-plan")
        self.assertEqual([(t["qty"], t["cost"], t["sym"][-4:], t.get("take")) for t in s["open"]], [(1, 0.10, "P700", 0.3)])
        self.assertEqual(s["cash"], 9990.0)
        kinds = [e["kind"] for e in log]
        self.assertEqual(kinds.count("lotto_alert"), 1)
        self.assertFalse([e for e in log if e["kind"] == "lotto_alert"][0]["dry_run"])   # pushed to Discord
        self.assertNotIn("alert_error", kinds)
        self.assertEqual(b.orders, {})
        book, log = self.plan_cycle(b, 10, 40, spec)
        self.assertEqual(len(book.s("fadelotto-plan")["open"]), 1)                       # SPY already taken today
        self.assertEqual([e["kind"] for e in log].count("lotto_alert"), 1)
        self.assertEqual((book.s("fadelotto-plan")["round"], book.s("fadelotto-plan")["keep"]), (1, 1000))

    def test_plan_runner_half_trails_and_the_take_half_leaves_at_its_time(self):
        b = SleeveBroker(lambda s: (0.08, 0.10))
        spec = [{**self.specs[0], "half_take": True}]                                    # $500: 22 contracts at $0.10
        book, _ = self.plan_cycle(b, 10, 0, spec)
        self.assertEqual(sorted((t["qty"], t["trail"], t.get("take")) for t in book.s("spy0dte-500")["open"]),
                         [(11, False, 0.30), (11, True, None)])                    # the runner has no take, as live
        b.quotes = lambda sym: (0.25, 0.26)                                              # runner armed (2x), take not reached
        book, _ = self.plan_cycle(b, 11, 0, spec)
        self.assertEqual([t["bid"] for t in book.s("spy0dte-500")["open"]], [0.25, 0.25])   # 2027-01-01: the last bid seen stays on the ticket (hero.frozen)
        b.quotes = lambda sym: (0.14, 0.15)                                              # 44% off the best: the runner goes
        book, log = self.plan_cycle(b, 11, 10, spec)
        s = book.s("spy0dte-500")
        self.assertEqual([(t["qty"], t["trail"]) for t in s["open"]], [(11, False)])
        self.assertEqual(s["closed"][-1]["proceeds"], 154.0)                             # 11 x $0.14
        b.quotes = lambda sym: (0.05, 0.06)
        book, log = self.plan_cycle(b, 15, 30, spec)
        s = book.s("spy0dte-500")
        self.assertEqual((s["open"], s["closed"][-1]["proceeds"], s["cash"]), ([], 55.0, 489.0))   # 500 - 220 + 154 + 55
        self.assertIn("到时卖出", [e for e in log if e["kind"] == "sleeve_plan_result"][-1]["why"])

    def test_plan_one_shot_sells_at_the_last_cycle_of_its_expiry_day(self):
        # no cycle runs after 15:50, so a 15:55 exit would never come and an in-the-money ticket would be booked at $0
        spec = [{"id": "oneshot-500", "kind": "oneshot", "start": 500, "und": "SPY", "offset": 0.01, "fraction": 1.0}]
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.plan_cycle(b, 10, 0, spec)
        b.quotes = lambda sym: (1.20, 1.25)
        book, _ = self.plan_cycle(b, 15, 40, spec)
        self.assertEqual(len(book.s("oneshot-500")["open"]), 1)                           # still held at 15:40
        book, log = self.plan_cycle(b, 15, 50, spec)
        s = book.s("oneshot-500")
        self.assertEqual((s["open"], s["closed"][-1]["proceeds"]), ([], 45 * 120.0))      # 45 contracts at the 15:50 bid
        self.assertIn("到期日最后一轮", s["closed"][-1]["how"])

    def test_plan_waits_out_a_missing_quote_and_books_an_expired_contract_at_zero(self):
        b = SleeveBroker(lambda s: (0.08, 0.10))
        spec = [self.specs[1]]
        self.plan_cycle(b, 10, 0, spec)
        b.option_snapshots = lambda syms: {}                                              # the quote call came back empty
        book, log = self.plan_cycle(b, 15, 30, spec)
        self.assertEqual(len(book.s("spy0dte-1000")["open"]), 1)                           # not sold at $0 on a missing quote
        book, log = self.plan_cycle(b, 9, 40, spec, day=date(2026, 10, 9))                 # the next day it has expired
        s = book.s("spy0dte-1000")
        self.assertEqual((s["open"], s["closed"][-1]["proceeds"], s["closed"][-1]["how"]), ([], 0.0, "到期作废"))

    def test_finished_entries_count_a_buy_with_its_runner_once_and_skip_open_ones(self):
        from hero import sleeves
        s = {"open": [{"tid": "c1r"}], "closed": [
            {"tid": "a1", "paid": 100.0, "proceeds": 0.0},
            {"tid": "b1", "paid": 100.0, "proceeds": 150.0}, {"tid": "b1r", "paid": 100.0, "proceeds": 20.0},
            {"tid": "c1", "paid": 50.0, "proceeds": 500.0},                                 # its runner is still open
            {"tid": "d1s", "paid": 10.0, "proceeds": 5.0}]}                                 # a recovered sold part
        self.assertEqual(sleeves.finished_entries(s), (3, -135.0))

    def test_stop_if_losing_after_n_finished_entries_buys_nothing_new(self):
        from hero import sleeves
        spec = [{**self.specs[0], "stop_if_losing": {"after": 2, "twin": "spy0dte-plan-500"}}]

        def ledger(closed, open_=()):
            if (self.root / "sleeves.json").exists():
                (self.root / "sleeves.json").unlink()
            book = sleeves.Book(self.root / "sleeves.json", spec)
            book.s("spy0dte-500").update(closed=closed, open=list(open_))
            book.save()
        lost = [{"tid": "a1", "paid": 100.0, "proceeds": 0.0}, {"tid": "b1", "paid": 100.0, "proceeds": 150.0},
                {"tid": "b1r", "paid": 100.0, "proceeds": 20.0}]                               # two entries, -$130
        ledger(lost)
        b = SleeveBroker(lambda s: (0.08, 0.10))
        book, log = self.cycle(b, 10, 0, spec)
        self.assertEqual(b.orders, {})
        stop = [e for e in log if e["kind"] == "sleeve_skip"]
        self.assertEqual(len(stop), 1)
        self.assertIn("已做完 2 次，合计亏 $130.00", stop[0]["why"])
        self.assertIn("spy0dte-plan-500 照常演算", stop[0]["why"])
        book, log = self.cycle(b, 10, 10, spec)
        self.assertEqual(len([e for e in log if e["kind"] == "sleeve_skip"]), 1)       # logged once a day
        self.assertEqual(b.orders, {})
        (self.root / "trades.jsonl").unlink()
        ledger(lost[:1])                                                                   # one finished entry: keeps buying
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.cycle(b, 10, 0, spec)
        self.assertTrue([o for o in b.orders.values() if o["side"] == "buy"])
        ledger([{"tid": "a1", "paid": 100.0, "proceeds": 0.0}, {"tid": "b1", "paid": 100.0, "proceeds": 260.0}])  # +$60
        b = SleeveBroker(lambda s: (0.08, 0.10))
        self.cycle(b, 10, 0, spec)
        self.assertTrue([o for o in b.orders.values() if o["side"] == "buy"])          # ahead after 2: keeps going

    def test_letf_holds_above_its_average_and_sells_below(self):
        spec = [{"id": "tqqq-500", "kind": "letf", "start": 500, "sym": "TQQQ", "ma": 20, "fraction": 1.0}]
        b = SleeveBroker(lambda s: (100.0, 100.0))
        b.bars["TQQQ"] = [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": 90.0} for d in range(1, 30)]
        b.snaps["TQQQ"] = {"dailyBar": {"o": 99}, "latestTrade": {"p": 100.0}, "latestQuote": {"bp": 100.0, "ap": 100.0}}
        book, log = self.cycle(b, 15, 50, spec)
        s = book.s("tqqq-500")
        self.assertEqual((s["open"][0]["qty"], s["cash"]), (5.0, 0.0))                 # $500 of shares at $100
        b.snaps["TQQQ"]["latestTrade"]["p"] = 80.0
        b.snaps["TQQQ"]["latestQuote"] = {"bp": 80.0, "ap": 80.0}
        b.quotes = lambda s: (80.0, 80.0)
        from datetime import datetime
        from hero import sleeve_rules, sleeves
        book = sleeves.Book(self.root / "sleeves.json", spec)
        sleeves.Runner(b, Journal(self.root), self.cfg, spec, book, sleeve_rules.RULES, datetime(2026, 10, 9, 15, 50),
                       date(2026, 10, 9), sleep=lambda s: None).run()
        self.assertEqual(book.s("tqqq-500")["cash"], 400.0)                           # sold 5 at $80


class EarningsShares(unittest.TestCase):
    """Owner, 10-19: earnings only in shares or 2x funds; no option held through a report."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "data").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def calendar(self, reports):
        (self.root / "data" / "earnings.json").write_text(json.dumps({"reports": reports}))

    def run_rule(self, broker, day, hh, mm, pool, spec):
        from types import SimpleNamespace
        from unittest import mock
        from hero import sleeve_rules as sr
        events = []
        r = SimpleNamespace(c=broker, today=day, hhmm=f"{hh:02d}:{mm:02d}", specs=[], cache={"pool": list(pool)},
                            j=SimpleNamespace(event=lambda kind, **k: events.append((kind, k))))
        with mock.patch.object(sr, "ROOT", self.root):
            got = sr.EarningsLotto().entries(r, spec, {"slots": {}})
        return got, events

    def broker(self):
        b = SleeveBroker(lambda s: (0.95, 1.05))
        b.snaps = {s: {"dailyBar": {"o": 100.0}, "latestTrade": {"p": p}, "prevDailyBar": {"c": p}}
                   for s, p in (("NVDA", 180.0), ("NVDL", 30.0), ("AAA", 100.0), ("BBB", 50.0))}
        b.option_contracts = lambda und, **kw: [
            {"symbol": f"{und}X{t[0].upper()}{k}", "strike_price": str(k), "expiration_date": kw["expiration_date_lte"], "type": t}
            for k in range(20, 260, 5) for t in ("call", "put")]
        b.option_snapshots = lambda syms: {s: {"latestQuote": {"ap": 2.0, "bp": 1.9}} for s in syms}
        return b

    def test_2x_fund_when_tradable_else_shares_and_unverified_dates_skipped(self):
        self.calendar({"NVDA": [{"date": "2026-10-08", "time": "post-market", "confirmed": True}],
                       "AAA": [{"date": "2026-10-09", "time": "pre-market"}],
                       "BBB": [{"date": "2026-10-08", "time": "post-market", "disputed": True}]})
        b = self.broker()
        (slot, picks), ev = self.run_rule(b, date(2026, 10, 8), 15, 45, ("NVDA", "AAA", "BBB"), {"id": "earn-500", "n": 3})
        got = {p["und"]: p for p in picks}
        self.assertEqual(set(got), {"NVDA", "AAA"})                                    # BBB's date is disputed
        self.assertEqual((got["NVDA"]["sym"], got["NVDA"]["ask"], got["NVDA"]["asset"]), ("NVDL", 30.0, "stock"))
        self.assertEqual((got["AAA"]["sym"], got["NVDA"]["exit_day"], got["NVDA"]["exit_at"]), ("AAA", "2026-10-09", "09:35"))
        self.assertIn("两倍 ETF NVDL", got["NVDA"]["why"])
        self.assertTrue(any(k == "sleeve_skip" and "没核实" in e["why"] and e["symbol"] == "BBB" for k, e in ev))
        b.untradable.add("NVDL")                                                       # not on Alpaca: the stock
        b.whole_only.add("NVDA")
        (slot, picks), ev = self.run_rule(b, date(2026, 10, 8), 15, 45, ("NVDA",), {"id": "earn-500", "n": 3})
        self.assertEqual((picks[0]["sym"], picks[0]["whole"]), ("NVDA", True))

    def test_the_old_call_lottery_comes_back_only_for_its_plan_twin(self):
        # owner, 10-21: what would the stopped option version have made? (its plan twin records it)
        self.calendar({"NVDA": [{"date": "2026-10-08", "time": "post-market", "confirmed": True}]})
        (slot, picks), ev = self.run_rule(self.broker(), date(2026, 10, 8), 15, 45, ("NVDA",),
                                          {"id": "earn-opt-plan-500", "n": 3, "instrument": "option", "plan_only": True})
        p = picks[0]
        self.assertEqual((p["asset"], p["sym"], p["exit_day"], p["exit_at"]), ("option", "NVDAXC190", "2026-10-09", "09:35"))  # 180 x (1 + 2 x 2.2%) -> 190
        self.assertIn("10-19 前的财报彩票", p["why"])

    def runner(self, broker, specs, rules, now, day):
        from hero import sleeves
        book = sleeves.Book(self.root / "sleeves.json", specs)
        j = Journal(self.root)
        sleeves.Runner(broker, j, {"sleeves": {"enabled": True, "fill_wait_s": 0}}, specs, book, rules, now, day,
                       sleep=lambda s: None).run()
        book.save()
        log = [json.loads(l) for l in (self.root / "trades.jsonl").read_text().splitlines()] if (self.root / "trades.jsonl").exists() else []
        return book, log

    def test_whole_shares_bought_at_the_close_and_sold_at_the_next_0935(self):
        from datetime import datetime
        from unittest import mock
        from hero import sleeves

        class Rule:
            def entries(self, run, spec, s):
                if s["slots"]:
                    return None
                return ("d1", [{"sym": "NVDL", "asset": "stock", "und": "NVDA", "ask": 30.0, "whole": True,
                                "exit_day": "2026-10-09", "exit_at": "09:35", "why": "NVDA 财报"}])
        b = self.broker()
        specs = [{"id": "earn-500", "kind": "fake", "start": 500, "fraction": 0.5}]
        self.calendar({})
        with mock.patch.object(sleeves, "ROOT", self.root):
            book, log = self.runner(b, specs, {"fake": Rule()}, datetime(2026, 10, 8, 15, 45), date(2026, 10, 8))
            buy = [o for o in b.orders.values() if o["side"] == "buy"][0]
            self.assertEqual((buy["symbol"], buy.get("qty"), buy.get("notional")), ("NVDL", "8", None))   # $250 // $30
            t = book.s("earn-500")["open"][0]
            self.assertEqual((t["exit_day"], t["exit_at"], t["und"]), ("2026-10-09", "09:35", "NVDA"))
            book, log = self.runner(b, specs, {"fake": Rule()}, datetime(2026, 10, 8, 15, 55), date(2026, 10, 8))
            self.assertFalse([o for o in b.orders.values() if o["side"] == "sell"])                # not the same day
            book, log = self.runner(b, specs, {"fake": Rule()}, datetime(2026, 10, 9, 9, 40), date(2026, 10, 9))
            sells = [o for o in b.orders.values() if o["side"] == "sell"]
            self.assertEqual((sells[0]["symbol"], sells[0]["qty"]), ("NVDL", "8"))

    def test_no_option_held_through_a_report(self):
        from datetime import datetime
        from unittest import mock
        from hero import sleeves

        class Rule:
            def __init__(self, exit_day):
                self.exit_day = exit_day
            def entries(self, run, spec, s):
                if s["slots"]:
                    return None
                return ("d1", [{"sym": "AAA261009C00105000", "asset": "option", "und": "AAA", "ask": 1.0,
                                "expiry": "2026-10-09", "exit_day": self.exit_day, "exit_at": "15:30", "why": "x"}])
        specs = [{"id": "snipe-500", "kind": "fake", "start": 500}]
        self.calendar({"AAA": [{"date": "2026-10-08", "time": "post-market"}]})       # reacts 10-09
        with mock.patch.object(sleeves, "ROOT", self.root):
            b = self.broker()
            book, log = self.runner(b, specs, {"fake": Rule("2026-10-09")}, datetime(2026, 10, 8, 10, 0), date(2026, 10, 8))
            self.assertFalse(b.orders)
            self.assertTrue(any(e["kind"] == "sleeve_skip" and "财报前不拿期权" in e["why"] for e in log))
            (self.root / "sleeves.json").unlink()
            (self.root / "trades.jsonl").unlink()
            b = self.broker()                                                          # sold the same day: allowed
            book, log = self.runner(b, specs, {"fake": Rule("2026-10-08")}, datetime(2026, 10, 8, 10, 0), date(2026, 10, 8))
            self.assertTrue([o for o in b.orders.values() if o["side"] == "buy"])


class SleeveRules(unittest.TestCase):
    """Each rule's picks on a fake market (what to buy, when); the order handling is tested in Sleeves."""

    def run_at(self, day, hh, mm, broker, pool=("AAA", "BBB", "CCC")):
        from datetime import datetime
        from types import SimpleNamespace
        r = SimpleNamespace(c=broker, today=day, hhmm=f"{hh:02d}:{mm:02d}", j=SimpleNamespace(event=lambda *a, **k: None),
                            specs=[], cache={"pool": list(pool)})
        return r

    def broker(self):
        b = SleeveBroker(lambda s: (0.40, 0.50))
        b.snaps = {"AAA": {"dailyBar": {"o": 97.0, "l": 95.0}, "latestTrade": {"p": 100.0}, "prevDailyBar": {"c": 100.0}},
                   "BBB": {"dailyBar": {"o": 100.0, "l": 99.5}, "latestTrade": {"p": 100.0}, "prevDailyBar": {"c": 100.0}},
                   "CCC": {"dailyBar": {"o": 100.0, "l": 99.9}, "latestTrade": {"p": 100.0}, "prevDailyBar": {"c": 100.0}},
                   "NVDA": {"dailyBar": {"o": 100.0, "l": 97.0}, "latestTrade": {"p": 98.0}, "prevDailyBar": {"c": 99.0}}}
        b.option_contracts = lambda und, **kw: [
            {"symbol": f"{und}{kw['expiration_date_lte']}{t[0].upper()}{k}", "strike_price": str(k),
             "expiration_date": kw["expiration_date_lte"], "type": t}
            for k in range(70, 131) for t in (["call", "put"] if "type" not in kw else [kw["type"]])]
        rising = [{"t": f"2026-0{m}-{d:02d}T04:00:00Z", "c": 50.0 + m * 5 + d * 0.1} for m in (6, 7, 8, 9) for d in range(1, 29)]
        b.bars = {"AAA": rising, "BBB": rising[::-1], "CCC": [{**x, "c": 60.0} for x in rising]}
        return b

    def test_gap_picks_the_gap_down_with_a_trailing_call(self):
        from hero import sleeve_rules as sr
        r = self.run_at(date(2026, 10, 8), 9, 50, self.broker())
        slot, picks = sr.Gap().entries(r, {"n": 2}, {"slots": {}, "cash": 500.0})
        self.assertEqual([p["und"] for p in picks], ["AAA"])                         # 97 / 100: -3%
        self.assertTrue(picks[0]["trail"] and picks[0]["sym"].endswith("C101"))
        self.assertIsNone(sr.Gap().entries(r, {"n": 2}, {"slots": {slot: "x"}, "cash": 500.0}))       # once a day

    def test_gap_skips_a_contract_the_sleeve_cannot_afford(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        b.snaps["CCC"]["dailyBar"]["o"] = 98.0                                         # a smaller gap, -2%
        b.option_snapshots = lambda syms: {x: {"latestQuote": {"bp": 1, "ap": 6.0 if x.startswith("AAA") else 0.5}} for x in syms}
        r = self.run_at(date(2026, 10, 8), 9, 50, b)
        slot, picks = sr.Gap().entries(r, {"n": 1}, {"slots": {}, "cash": 500.0})      # AAA's $600 is more than the whole ledger
        self.assertEqual([p["und"] for p in picks], ["CCC"])
        # owner, 10-22: a contract above half the ledger but within all of it is no longer passed over (the runner goes all in)
        b.option_snapshots = lambda syms: {x: {"latestQuote": {"bp": 1, "ap": 5.0 if x.startswith("AAA") else 0.5}} for x in syms}
        slot, picks = sr.Gap().entries(self.run_at(date(2026, 10, 8), 9, 50, b), {"n": 1}, {"slots": {}, "cash": 500.0})
        self.assertEqual([p["und"] for p in picks], ["AAA"])

    def test_sniper_plan_twins_follow_the_second_and_third_candidates(self):
        # owner, 10-22 (samples too slow): rank 2 / 3 plan ledgers, on the sniper's page
        from hero import notify, sleeve_rules as sr
        b = self.broker()
        with tempfile.TemporaryDirectory() as d:
            Path(d, "2026-10-08.json").write_text(json.dumps({
                "sniper": {"symbol": "AAA", "direction": "call", "catalyst": "x", "confidence": 0.3},
                "candidates": [{"rank": 1, "symbol": "AAA", "direction": "call", "confidence": 0.3, "why": "a"},
                               {"rank": 2, "symbol": "BBB", "direction": "put", "confidence": 0.2, "why": "second"}]}))
            r = self.run_at(date(2026, 10, 8), 9, 40, b)
            slot, picks = sr.Sniper().entries(r, {"id": "sniper-500", "dir": d}, {"slots": {}})
            self.assertEqual((slot, picks[0]["und"]), ("2026-10-08", "AAA"))
            slot, picks = sr.Sniper().entries(r, {"id": "sniper-r2-plan-500", "dir": d, "rank": 2}, {"slots": {}})
            self.assertEqual(picks[0]["und"], "BBB")
            self.assertTrue(picks[0]["sym"].endswith("P100") or "P" in picks[0]["sym"])
            self.assertIn("候选第 2 名：second", picks[0]["why"])
            self.assertEqual(sr.Sniper().entries(r, {"id": "sniper-r3-plan-500", "dir": d, "rank": 3}, {"slots": {}}), ("2026-10-08", []))
        self.assertEqual(notify.direction("sniper-r2-plan-500"), "sniper")
        self.assertEqual(notify.direction("amd0dte-plan-500"), "amd0dte")

    def test_peer_follows_claude_c_legs_in_shares_with_inverse_funds(self):
        # owner, 10-22 (「C 的大盘方向好像都很准」「按你的来」): what the peer's three-leg call is worth, plan only
        from types import SimpleNamespace
        from hero import sleeve_rules as sr
        b = self.broker()
        b.snaps.update({"SPY": {"dailyBar": {"o": 766.0}, "latestTrade": {"p": 765.0}, "prevDailyBar": {"c": 773.0}},
                        "SH": {"dailyBar": {"o": 40.0}, "latestTrade": {"p": 40.2}, "prevDailyBar": {"c": 39.8}},
                        "SOXS": {"dailyBar": {"o": 50.0}, "latestTrade": {"p": 55.0}, "prevDailyBar": {"c": 45.0}},
                        "XLP": {"dailyBar": {"o": 88.0}, "latestTrade": {"p": 88.5}, "prevDailyBar": {"c": 87.1}}})
        with tempfile.TemporaryDirectory() as d:
            spec = {"id": "peerc-500", "kind": "peer", "exchange_dir": d}
            r = self.run_at(date(2026, 10, 22), 9, 40, b)
            self.assertIsNone(sr.Peer().entries(r, spec, {"slots": {}}))              # file not archived yet: wait
            Path(d, "2026-10-22.morning.json").write_text(json.dumps({"direction_call": {"legs": [
                {"symbol": "SPY", "side": "看跌", "falsifier": "收盘高于 773.09 即错"},
                {"symbol": "SMH", "side": "BEARISH", "falsifier": "close above 556.70"},
                {"symbol": "XLP", "side": "看涨", "falsifier": "收盘低于 87.11 即错"},
                {"symbol": "XLE", "side": "中性"}]}}))
            seen = []
            r.j = SimpleNamespace(event=lambda kind, **k: seen.append((kind, k)))
            slot, picks = sr.Peer().entries(r, spec, {"slots": {}})
            self.assertTrue(all((p["exit_day"], p["exit_at"]) == ("2026-10-22", "15:50") for p in picks))   # 10-23: sold the same day
            self.assertEqual(slot, "2026-10-22")
            self.assertEqual([(p["sym"], p["und"], p["scale"], p["asset"]) for p in picks],
                             [("SH", "SPY", 1, "stock"), ("SOXS", "SMH", 1 / 3, "stock"), ("XLP", "XLP", 1, "stock")])
            self.assertEqual(picks[0]["exit_at"], "15:50")
            self.assertIn("它的证伪线：收盘高于 773.09 即错", picks[0]["why"])
            self.assertIn("反向 ETF SOXS（3 倍，只用 1/3 的钱）", picks[1]["why"])
            self.assertEqual(seen, [])                                                   # XLE 中性 is simply not a leg
            Path(d, "2026-10-22.morning.json").write_text(json.dumps({"direction_call": {"legs": [{"symbol": "XLP", "side": "看跌"}]}}))
            self.assertEqual(sr.Peer().entries(r, spec, {"slots": {}}), ("2026-10-22", []))  # no inverse fund for XLP
            self.assertIn("没有反向 ETF", seen[-1][1]["why"])
            self.assertIsNone(sr.Peer().entries(self.run_at(date(2026, 10, 22), 10, 40, b), spec, {"slots": {}}))  # past the cutoff

    def test_dip_call_only_the_day_after_a_one_percent_drop(self):
        from hero import sleeve_rules as sr
        spec = {"und": "SPY", "offset": 0.006, "take": 3, "side": "call", "after_drop": -0.01}
        b = self.broker()
        b.snaps["SPY"] = {"dailyBar": {"o": 100.0, "l": 99.0}, "latestTrade": {"p": 99.5}, "prevDailyBar": {"c": 100.0}}
        b.bars["SPY"] = [{"t": "2026-10-06T04:00:00Z", "c": 102.0}, {"t": "2026-10-07T04:00:00Z", "c": 100.5}]   # -1.5%
        slot, picks = sr.ZeroDTE().entries(self.run_at(date(2026, 10, 8), 10, 0, b), spec, {"slots": {}})
        self.assertEqual(slot, "2026-10-08")
        self.assertTrue(picks[0]["sym"].endswith("C101"))           # a call although SPY is under its open; 99.5 x 1.006
        self.assertIn("昨天 SPY 收跌 -1.5%", picks[0]["why"])
        b.bars["SPY"][-1]["c"] = 101.5                               # only -0.5%: sit the day out
        self.assertEqual(sr.ZeroDTE().entries(self.run_at(date(2026, 10, 8), 10, 0, b), spec, {"slots": {}}), ("2026-10-08", []))

    def test_zdte_min_move_sits_out_a_quiet_open(self):
        from types import SimpleNamespace
        from hero import sleeve_rules as sr
        spec = {"id": "spy0dte-500", "und": "SPY", "offset": 0.003, "take": 3, "min_move": 0.005}
        b = self.broker()
        b.snaps["SPY"] = {"dailyBar": {"o": 100.0, "l": 99.8}, "latestTrade": {"p": 100.25}, "prevDailyBar": {"c": 100.1}}
        r = self.run_at(date(2026, 10, 20), 10, 0, b)
        seen = []
        r.j = SimpleNamespace(event=lambda kind, **k: seen.append((kind, k)))
        self.assertEqual(sr.ZeroDTE().entries(r, spec, {"slots": {}}), ("2026-10-20", []))     # like 10-20: +0.25%, sat out
        self.assertEqual(seen[0][0], "sleeve_skip")
        self.assertIn("离开盘 +0.25%，不到 0.5%，今天不做", seen[0][1]["why"])
        b.snaps["SPY"]["latestTrade"]["p"] = 100.6                                             # +0.6%: a call
        slot, picks = sr.ZeroDTE().entries(self.run_at(date(2026, 10, 20), 10, 0, b), spec, {"slots": {}})
        self.assertTrue(picks[0]["sym"].endswith("C101"))                                     # 100.6 x 1.003 = 100.9 -> 101
        b.snaps["SPY"]["latestTrade"]["p"] = 99.4                                              # -0.6%: a put
        slot, picks = sr.ZeroDTE().entries(self.run_at(date(2026, 10, 20), 10, 0, b), spec, {"slots": {}})
        self.assertTrue(picks[0]["sym"].endswith("P99"))                                      # 99.4 x 0.997 = 99.1 -> 99
        del spec["min_move"]                                                                   # without it, +0.25% trades
        b.snaps["SPY"]["latestTrade"]["p"] = 100.25
        self.assertEqual(len(sr.ZeroDTE().entries(self.run_at(date(2026, 10, 20), 10, 0, b), spec, {"slots": {}})[1]), 1)

    def test_zdte_below_avg_trades_only_after_a_close_under_the_twenty_day_average_and_the_twin_takes_the_other_days(self):
        from datetime import timedelta
        from types import SimpleNamespace
        from hero import sleeve_rules as sr
        live = {"id": "spy0dte-near-500", "und": "SPY", "offset": 0.003, "take": 3, "below_avg": 20}
        twin = {"id": "spy0dte-near-off-plan-500", "und": "SPY", "offset": 0.003, "take": 3, "above_avg": 20, "plan_only": True}
        b = self.broker()
        b.snaps["SPY"] = {"dailyBar": {"o": 100.0, "l": 99.0}, "latestTrade": {"p": 99.4}, "prevDailyBar": {"c": 99.0}}

        def bars(last):   # 19 closes at 100, then yesterday's; today's own bar must not count
            days = [date(2026, 11, 16) - timedelta(days=k) for k in range(1, 21)][::-1]
            return ([{"t": f"{x.isoformat()}T05:00:00Z", "c": 100.0} for x in days[:-1]]
                    + [{"t": f"{days[-1].isoformat()}T05:00:00Z", "c": last}, {"t": "2026-11-16T05:00:00Z", "c": 50.0}])

        def go(spec):
            r = self.run_at(date(2026, 11, 16), 10, 0, b)
            seen = []
            r.j = SimpleNamespace(event=lambda kind, **k: seen.append((kind, k)))
            return sr.ZeroDTE().entries(r, spec, {"slots": {}}), seen

        b.bars["SPY"] = bars(99.0)                                    # yesterday 99.00 under the average 99.95: the light is on
        (slot, picks), seen = go(live)
        self.assertEqual((slot, len(picks), seen), ("2026-11-16", 1, []))
        self.assertIn("SPY 昨收 $99.00，低于 20 日均线 $99.95", picks[0]["why"])
        got, seen = go(twin)                                          # the twin sits such a day out
        self.assertEqual(got, ("2026-11-16", []))
        self.assertEqual((seen[0][0], seen[0][1]["dry_run"]), ("sleeve_skip", True))
        self.assertIn("只在昨收不低于均线的日子做，今天不做", seen[0][1]["why"])
        b.bars["SPY"] = bars(101.0)                                   # yesterday 101.00 above the average 100.05: the light is off
        got, seen = go(live)
        self.assertEqual(got, ("2026-11-16", []))
        self.assertEqual((seen[0][0], seen[0][1]["dry_run"]), ("sleeve_skip", False))
        self.assertIn("SPY 昨收 $101.00，不低于 20 日均线 $100.05，这个账本只在昨收低于均线的日子做，今天不做", seen[0][1]["why"])
        (slot, picks), seen = go(twin)                                # and the twin records what the live ledger would have done
        self.assertEqual((len(picks), seen), (1, []))
        b.bars["SPY"] = [{"t": f"2026-11-{k:02d}T05:00:00Z", "c": 100.0} for k in range(1, 16)] * 2   # exactly at the average
        self.assertEqual(go(live)[0], ("2026-11-16", []))             # at the average is not below it
        self.assertEqual(len(go(twin)[0][1]), 1)
        b.bars["SPY"] = bars(99.0)[-11:]                              # ten completed closes: no average, no trade, try again
        self.assertIsNone(go(live)[0])
        self.assertIsNone(go(twin)[0])

    def test_zdte_takes_the_nearest_expiry_when_there_is_none_today_and_still_sells_at_half_past_three(self):
        from hero import sleeve_rules as sr
        spec = {"und": "NVDA", "offset": 0.006, "take": 3}
        b = self.broker()
        listed = {"NVDA": ["2026-10-15", "2026-10-17"]}                                # Tuesday: no same-day NVDA expiry

        def contracts(und, **kw):
            exps = [e for e in listed[und] if kw["expiration_date_gte"] <= e <= kw["expiration_date_lte"]]
            return [{"symbol": f"{und}{e}P{k}", "strike_price": str(k), "expiration_date": e, "type": "put"} for e in exps for k in range(90, 100)]
        b.option_contracts = contracts
        slot, picks = sr.ZeroDTE().entries(self.run_at(date(2026, 10, 13), 10, 0, b), spec, {"slots": {}})
        self.assertEqual(picks[0]["sym"], "NVDA2026-10-15P97")                         # 98 x 0.994 = 97.4 -> 97
        self.assertEqual((picks[0]["expiry"], picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-10-15", "2026-10-13", "15:30"))
        self.assertIn("最近到期（10-15", picks[0]["why"])
        listed["NVDA"] = ["2026-10-13", "2026-10-15"]                                  # a same-day expiry wins when there is one
        slot, picks = sr.ZeroDTE().entries(self.run_at(date(2026, 10, 13), 10, 0, b), spec, {"slots": {}})
        self.assertEqual((picks[0]["expiry"], "当天到期" in picks[0]["why"]), ("2026-10-13", True))

    def test_breakgap_buys_an_unusual_gap_beyond_the_20_day_high_and_holds_one_night(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        quiet = [{"t": f"2026-09-{d:02d}T04:00:00Z", "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0 + (0.5 if d % 2 else -0.5)}
                 for d in range(1, 29)] + [{"t": "2026-10-12T04:00:00Z", "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0}]
        b.bars = {"AAA": quiet, "BBB": quiet, "CCC": quiet}                                  # ~1% a day, 20-day high 101
        b.snaps["AAA"] = {"dailyBar": {"o": 104.0, "l": 103.5}, "latestTrade": {"p": 104.5}, "prevDailyBar": {"c": 100.0}}  # +4%: 4 swings, above 101
        b.snaps["BBB"] = {"dailyBar": {"o": 102.0, "l": 101.5}, "latestTrade": {"p": 102.5}, "prevDailyBar": {"c": 100.0}}  # +2%: only 2 swings
        b.snaps["CCC"] = {"dailyBar": {"o": 105.0, "l": 103.0}, "latestTrade": {"p": 103.5}, "prevDailyBar": {"c": 100.0}}  # +5% but fading
        r = lambda hh, mm: self.run_at(date(2026, 10, 13), hh, mm, b)
        self.assertIsNone(sr.BreakGap().entries(r(9, 30), {}, {"slots": {}, "cash": 500.0}))
        slot, picks = sr.BreakGap().entries(r(9, 40), {}, {"slots": {}, "cash": 500.0})
        self.assertEqual([p["und"] for p in picks], ["AAA"])
        self.assertTrue(picks[0]["sym"].endswith("C106"))                                     # 104.5 x 1.006 = 105.1 -> 106
        self.assertEqual((picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-10-14", "15:50"))
        self.assertIn("平时一天波动的 4.1 倍", picks[0]["why"])

    def test_dipweek_buys_the_biggest_gap_down_a_call_3pct_out_for_a_week(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        b.snaps["AAA"] = {"dailyBar": {"o": 97.0, "l": 95.5}, "latestTrade": {"p": 96.0}, "prevDailyBar": {"c": 100.0}}   # -3%, still below
        b.snaps["BBB"] = {"dailyBar": {"o": 97.5, "l": 97.0}, "latestTrade": {"p": 98.0}, "prevDailyBar": {"c": 100.0}}   # -2.5%, back above
        b.snaps["CCC"] = {"dailyBar": {"o": 99.0, "l": 98.5}, "latestTrade": {"p": 99.0}, "prevDailyBar": {"c": 100.0}}   # -1%: no gap
        r = lambda hh, mm: self.run_at(date(2026, 10, 16), hh, mm, b)
        s = {"slots": {}, "cash": 500.0, "open": []}
        self.assertIsNone(sr.DipWeek().entries(r(10, 0), {}, s))                                   # 15:45 to 15:58 only
        slot, picks = sr.DipWeek().entries(r(15, 50), {}, s)
        self.assertEqual([p["und"] for p in picks], ["AAA"])
        self.assertTrue(picks[0]["sym"].endswith("C99") and picks[0]["trail"])                     # 96 x 1.03 = 98.9 -> 99
        self.assertEqual((picks[0]["expiry"], picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-10-28", "2026-10-23", "15:50"))
        self.assertIn("买价 $0.40 / 卖价 $0.50（价差占中间价 22%）", picks[0]["why"])
        self.assertIn("收盘前仍低于开盘", picks[0]["why"])
        s["open"] = [{"und": "AAA"}]
        self.assertEqual(sr.DipWeek().entries(r(15, 50), {}, s)[1][0]["und"], "BBB")               # AAA already held

    def test_the_weekend_news_rule_says_which_kind_of_nothing_it_found(self):
        """12-28: on the first Monday of its paper ledgers the log said only 没有要买的 -- no news, or no answer?"""
        from hero import sleeve_rules as sr
        def names(articles):
            run, log = self.run_at(date(2026, 10, 19), 10, 0, self.broker()), []
            run.j.event = lambda kind, **kw: log.append((kind, kw))
            run.c.news_range = lambda syms, start, end: iter([{"headline": "AAA shares surge", "symbols": ["AAA"]}] * articles)
            return sr.Weekly().names(run, {"id": "wk-news-plan-500", "mode": "news"}), log
        got, log = names(2)
        self.assertEqual((got, [(k, e["reason"], e["dry_run"]) for k, e in log]), ([], [("sleeve_skip", "no_news", True)]))
        self.assertIn("股票池里周末有新闻的 1 只，最多的一只 AAA 2 篇", log[0][1]["why"])
        self.assertIn("周末有新闻的 0 只，最多的一只 — 0 篇", names(0)[1][0][1]["why"])
        got, log = names(3)
        self.assertEqual(([(x, k) for x, k, _ in got], log), ([("AAA", "C")], []))

    def test_dipweek_exit_variants_and_the_spread_cap(self):
        # owner, 10-23 (docs/hero-plan.md): hold to the fifth close / all out at 2x, and skip quotes wider than the cap
        from hero import sleeve_rules as sr
        b = self.broker()
        b.snaps["AAA"] = {"dailyBar": {"o": 97.0, "l": 95.5}, "latestTrade": {"p": 96.0}, "prevDailyBar": {"c": 100.0}}
        b.snaps["BBB"] = {"dailyBar": {"o": 97.5, "l": 97.0}, "latestTrade": {"p": 98.0}, "prevDailyBar": {"c": 100.0}}
        r = lambda: self.run_at(date(2026, 10, 16), 15, 50, b)
        s = {"slots": {}, "cash": 500.0, "open": []}
        slot, picks = sr.DipWeek().entries(r(), {"exit": "hold"}, s)
        self.assertEqual((picks[0]["trail"], picks[0].get("take"), picks[0]["exit_day"]), (False, None, "2026-10-23"))
        self.assertIn("拿到 10-23 15:50 卖", picks[0]["why"])
        slot, picks = sr.DipWeek().entries(r(), {"exit": "take2"}, s)
        self.assertEqual((picks[0]["trail"], picks[0]["take"]), (False, 2))
        self.assertIn("2 倍止盈，否则 10-23 15:50 卖", picks[0]["why"])
        slot, picks = sr.DipWeek().entries(r(), {}, s)
        self.assertTrue(picks[0]["trail"] and "take" not in picks[0])                            # the default is unchanged
        self.assertEqual(sr.DipWeek().entries(r(), {"max_spread": 0.10}, s), ("2026-10-16", []))   # 0.40 / 0.50 is 22% wide: both skipped
        b.option_snapshots = lambda syms: {x: {"latestQuote": {"bp": 0.48, "ap": 0.50}} for x in syms}
        slot, picks = sr.DipWeek().entries(r(), {"max_spread": 0.10}, s)
        self.assertEqual(picks[0]["und"], "AAA")                                                 # 4% wide: taken

    def test_dipweek_sits_out_a_calm_market_and_overnight_shares_the_spread_cap(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        b.snaps["AAA"] = {"dailyBar": {"o": 97.0, "l": 95.5}, "latestTrade": {"p": 96.0}, "prevDailyBar": {"c": 100.0}}
        quiet = [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": 100.0 + (0.1 if d % 2 else 0.0)} for d in range(1, 29)]          # ~1% vol
        wild = [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": 100.0 * (1.03 if d % 2 else 1.0)} for d in range(1, 29)]          # ~45% vol
        s = {"slots": {}, "cash": 500.0, "open": []}
        b.bars["SPY"] = quiet
        r = lambda: self.run_at(date(2026, 10, 16), 15, 50, b)
        self.assertEqual(sr.DipWeek().entries(r(), {"min_vol": 0.103}, s), ("2026-10-16", []))      # calm: sits out
        self.assertEqual(sr.DipWeek().entries(r(), {}, s)[1][0]["und"], "AAA")                       # no gate: trades
        b.bars["SPY"] = wild
        self.assertEqual(sr.DipWeek().entries(r(), {"min_vol": 0.103}, s)[1][0]["und"], "AAA")      # moving: trades
        b.bars["SPY"] = []
        self.assertEqual(sr.DipWeek().entries(r(), {"min_vol": 0.103}, s)[1][0]["und"], "AAA")      # no data: trades
        # overnight momentum: the same cap
        b.snaps["AAA"] = {"dailyBar": {"o": 100.0, "l": 99.0, "h": 103.2}, "latestTrade": {"p": 103.0}, "prevDailyBar": {"c": 100.0}}
        b.bars["AAA"] = [{"t": f"2026-0{m}-{d:02d}T04:00:00Z", "c": 50.0 + m * 5 + d * 0.1} for m in (6, 7, 8, 9) for d in range(1, 29)]
        self.assertEqual(sr.Overnight().entries(r(), {"max_spread": 0.10}, s), ("2026-10-16", []))  # 0.40 / 0.50: 22% wide
        slot, picks = sr.Overnight().entries(r(), {}, s)
        self.assertEqual(picks[0]["und"], "AAA")
        b.option_snapshots = lambda syms: {x: {"latestQuote": {"bp": 0.48, "ap": 0.50}} for x in syms}
        self.assertEqual(sr.Overnight().entries(r(), {"max_spread": 0.10}, s)[1][0]["und"], "AAA")
        self.assertIn("买价 $0.48 / 卖价 $0.50", sr.Overnight().entries(r(), {"max_spread": 0.10}, s)[1][0]["why"])

    def test_pullback_buys_the_deepest_pullback_of_a_strong_stock_with_a_call_8_to_12_days_out(self):
        # owner, 10-23 (「能从中找出那个最强的吗」, then 「我人不在 你自己决定」): research/2026-10-23-pullback.md's strongest cut
        from hero import sleeve_rules as sr
        b = self.broker()

        def tape(level, mom, hi):
            # 60 completed bars: 40 flat at `level`, then 20 rising to `level` x (1 + mom), one high of `hi` among the last 20
            bs = [{"t": f"2026-0{m}-{d:02d}T04:00:00Z", "c": level, "h": level} for m in (7, 8) for d in range(1, 21)]
            bs += [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": level * (1 + mom * d / 20), "h": level * (1 + mom * d / 20)} for d in range(1, 21)]
            bs[-5]["h"] = hi
            return bs
        b.bars["AAA"] = tape(100.0, 0.25, 130.0)                                                   # +25% in 20 sessions, 20-day high 130
        b.bars["BBB"] = tape(100.0, 0.10, 115.0)                                                   # +10%: not strong enough
        b.bars["CCC"] = tape(100.0, 0.30, 150.0)                                                   # +30%, but 20% under its high: too deep
        b.snaps["AAA"] = {"dailyBar": {"o": 124.0, "l": 119.0}, "latestTrade": {"p": 120.0}, "prevDailyBar": {"c": 125.0}}   # 7.7% under 130, a down day
        b.snaps["BBB"] = {"dailyBar": {"o": 110.0, "l": 108.0}, "latestTrade": {"p": 108.0}, "prevDailyBar": {"c": 110.0}}
        b.snaps["CCC"] = {"dailyBar": {"o": 125.0, "l": 119.0}, "latestTrade": {"p": 120.0}, "prevDailyBar": {"c": 130.0}}
        r = lambda hh, mm: self.run_at(date(2026, 10, 16), hh, mm, b)
        fresh = lambda: {"slots": {}, "cash": 500.0, "open": []}
        self.assertIsNone(sr.Pullback().entries(r(10, 0), {}, fresh()))                           # 15:45 to 15:58 only
        slot, picks = sr.Pullback().entries(r(15, 50), {}, fresh())
        self.assertEqual([p["und"] for p in picks], ["AAA"])
        self.assertTrue(picks[0]["sym"].endswith("C120") and picks[0]["trail"])                   # at the money, trailing exit
        self.assertEqual((picks[0]["expiry"], picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-10-28", "2026-10-23", "15:50"))
        self.assertIn("前 20 天 +25%", picks[0]["why"])
        self.assertIn("20 日最高下方 7.7%、收阴", picks[0]["why"])
        self.assertIn("买价 $0.40 / 卖价 $0.50", picks[0]["why"])
        self.assertEqual(sr.Pullback().entries(r(15, 50), {}, {"slots": {}, "cash": 500.0, "open": [{"und": "AAA"}]}), ("2026-10-16", []))  # held: nothing else qualifies
        b.snaps["AAA"]["prevDailyBar"]["c"] = 119.0                                                 # an up day: not taken
        self.assertEqual(sr.Pullback().entries(r(15, 50), {}, fresh()), ("2026-10-16", []))
        self.assertEqual(sr.Pullback().entries(r(15, 50), {"down_day": False}, fresh())[1][0]["und"], "AAA")
        b.snaps["AAA"]["prevDailyBar"]["c"] = 125.0
        b.bars["SPY"] = [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": 100.0 + (0.1 if d % 2 else 0.0)} for d in range(1, 29)]   # ~1% vol
        self.assertEqual(sr.Pullback().entries(r(15, 50), {"min_vol": 0.103}, fresh()), ("2026-10-16", []))   # calm: sits out, like dip-week
        self.assertEqual(sr.Pullback().entries(r(15, 50), {"max_spread": 0.10}, fresh()), ("2026-10-16", []))   # 0.40 / 0.50 is 22% wide
        # 12-27: a contract the ledger cannot pay for, or none listed, used to be passed over without a word
        log = []
        def spy(cash, listed=True):
            run = r(15, 50)
            run.j.event = lambda kind, **kw: log.append((kind, kw))
            if not listed:
                run.c.option_contracts = lambda und, **kw: []
            return sr.Pullback().entries(run, {"id": "pullback-500"}, {"slots": {}, "cash": cash, "open": []})
        self.assertEqual((spy(50.0)[1][0]["und"], log), ("AAA", []))                               # exactly affordable: bought, nothing to explain
        self.assertEqual(spy(49.0), ("2026-10-16", []))
        self.assertEqual([(k, e["reason"], e["dry_run"]) for k, e in log], [("sleeve_skip", "over_budget", True)])   # dry_run: a line in the log, not a push
        self.assertIn("一张 $50.00，账本只剩 $49.00，买不起，换下一只", log[0][1]["why"])
        self.assertEqual(spy(500.0, listed=False), ("2026-10-16", []))
        self.assertEqual((log[-1][1]["reason"], log[-1][1]["symbol"], len(log)), ("no_contract", "AAA", 2))
        # 12-27 (item 38): a ledger sized by the account reaches as far as its stake, not its own cash
        del b.option_contracts                                                                      # the empty list above
        staked = {"id": "pullback-wide-plan-500", "equity_stake": 0.02}
        def reach(equity, cash):
            run = r(15, 50)
            run.j.event = lambda kind, **kw: log.append((kind, kw))
            run.stake = lambda spec: round(spec["equity_stake"] * equity, 2)
            return sr.Pullback().entries(run, staked, {"slots": {}, "cash": cash, "open": []})[1]
        self.assertEqual([p["und"] for p in reach(2500, -300.0)], ["AAA"])                          # 2% of $2,500 is exactly the $50 contract
        self.assertEqual(reach(2400, 5000.0), [])
        self.assertIn("一张 $50.00，这一笔最多押 $48.00（账户净值的 2.00%），买不起，换下一只", log[-1][1]["why"])

    def test_bottom_buys_the_first_index_etf_on_its_third_straight_down_close(self):
        # owner, 10-26 (「抄底 我需要个抄底时机 这也是一个 hero 方式」): research/2026-10-26-bottom.md, the one signal that beat the control
        from hero import sleeve_rules as sr
        b = self.broker()

        def tape(*last):
            # 40 completed bars: flat at 100, then the given closes (oldest first)
            cs = [100.0] * (40 - len(last)) + list(last)
            return [{"t": f"2026-{8 + i // 28:02d}-{i % 28 + 1:02d}T04:00:00Z", "c": c, "h": c} for i, c in enumerate(cs)]
        b.bars["SMH"] = tape(99.5, 100.0, 99.0, 98.0)                                             # up, down, down: today would be the third
        b.bars["QQQ"] = tape(101.0, 100.0, 99.0, 98.0)                                            # down, down, down: today would be the fourth
        b.bars["SPY"] = tape(100.0, 100.0, 99.0, 98.0)                                            # flat, down, down: the third
        b.bars["IWM"] = tape(100.0, 99.0, 98.0, 97.0)                                             # fourth
        b.snaps["SMH"] = {"dailyBar": {"o": 98.0, "l": 96.5}, "latestTrade": {"p": 97.0}, "prevDailyBar": {"c": 98.0}}   # under yesterday
        b.snaps["QQQ"] = {"dailyBar": {"o": 98.0, "l": 96.5}, "latestTrade": {"p": 97.0}, "prevDailyBar": {"c": 98.0}}
        b.snaps["SPY"] = {"dailyBar": {"o": 98.0, "l": 96.5}, "latestTrade": {"p": 97.0}, "prevDailyBar": {"c": 98.0}}
        b.snaps["IWM"] = {"dailyBar": {"o": 98.0, "l": 96.5}, "latestTrade": {"p": 96.0}, "prevDailyBar": {"c": 97.0}}
        r = lambda hh, mm: self.run_at(date(2026, 10, 16), hh, mm, b)
        fresh = lambda: {"slots": {}, "cash": 500.0, "open": []}
        self.assertIsNone(sr.Streak().entries(r(10, 0), {}, fresh()))                             # 15:45 to 15:58 only
        slot, picks = sr.Streak().entries(r(15, 50), {}, fresh())
        self.assertEqual((slot, [p["und"] for p in picks]), ("2026-10-16", ["SMH"]))             # SMH before SPY; QQQ and IWM are on day four
        self.assertTrue(picks[0]["sym"].endswith("C97") and picks[0]["trail"])                    # at the money, trailing exit
        self.assertEqual((picks[0]["expiry"], picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-10-28", "2026-10-23", "15:50"))
        self.assertIn("SMH 连跌第 3 天（100.00 → 99.00 → 98.00 → 现价 97.00，三天 -3.0%）", picks[0]["why"])
        self.assertIn("买价 $0.40 / 卖价 $0.50", picks[0]["why"])
        held = sr.Streak().entries(r(15, 50), {}, {"slots": {}, "cash": 500.0, "open": [{"und": "SMH"}]})
        self.assertEqual([p["und"] for p in held[1]], ["SPY"])                                    # SMH held: the next in line
        self.assertEqual(sr.Streak().entries(r(15, 50), {"unds": ["QQQ", "IWM"]}, fresh()), ("2026-10-16", []))   # day four is not bought
        hold = sr.Streak().entries(r(15, 50), {"exit": "hold"}, fresh())[1][0]
        self.assertFalse(hold["trail"])
        self.assertIn("拿到 10-23 15:50 卖", hold["why"])
        b.snaps["SMH"]["latestTrade"]["p"] = 98.5                                                 # SMH up on the day: SPY instead
        self.assertEqual([p["und"] for p in sr.Streak().entries(r(15, 50), {}, fresh())[1]], ["SPY"])
        b.snaps["SMH"]["latestTrade"]["p"] = 97.0
        self.assertEqual(sr.Streak().entries(r(15, 50), {"max_spread": 0.10}, fresh()), ("2026-10-16", []))   # 0.40 / 0.50 is 22% wide
        b.bars["SPY"] = [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": 100.0 + (0.1 if d % 2 else 0.0)} for d in range(1, 29)]   # ~1% vol
        self.assertEqual(sr.Streak().entries(r(15, 50), {"min_vol": 0.103}, fresh()), ("2026-10-16", []))   # calm: sits out, like dip-week

    def test_bottom_long_window_and_the_first_green_close(self):
        # owner, 10-26 (「抄底是可以选择呆久一点的 可以模拟用 2000 抄底 回测」): research/2026-10-26-bottom-long.md
        from hero import sleeve_rules as sr
        from hero import notify, feature_pages
        b = self.broker()

        def tape(*last):
            cs = [100.0] * (40 - len(last)) + list(last)
            return [{"t": f"2026-{8 + i // 28:02d}-{i % 28 + 1:02d}T04:00:00Z", "c": c, "h": c} for i, c in enumerate(cs)]
        b.bars["SMH"] = tape(99.5, 100.0, 99.0, 98.0)                                             # today would be the third down day
        b.snaps["SMH"] = {"dailyBar": {"o": 98.0, "l": 96.5}, "latestTrade": {"p": 97.0}, "prevDailyBar": {"c": 98.0}}
        r = lambda hh, mm: self.run_at(date(2026, 10, 16), hh, mm, b)
        fresh = lambda: {"slots": {}, "cash": 2000.0, "open": []}
        spec = {"unds": ["SMH"], "dte": [20, 45], "hold": 10}
        slot, picks = sr.Streak().entries(r(15, 50), spec, fresh())
        self.assertEqual([p["und"] for p in picks], ["SMH"])
        self.assertEqual((picks[0]["expiry"], picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-11-30", "2026-10-30", "15:50"))   # 20-45 days out, ten sessions
        self.assertIn("连跌第 3 天", picks[0]["why"])
        green = {**spec, "green": True, "offset": 0.05}
        self.assertEqual(sr.Streak().entries(r(15, 50), green, fresh()), ("2026-10-16", []))      # a down day is not the first green close
        b.bars["SMH"] = tape(101.0, 100.0, 99.0, 98.0)                                            # three down closes behind
        b.snaps["SMH"]["latestTrade"]["p"] = 99.0                                                 # up today: the first green close
        slot, picks = sr.Streak().entries(r(15, 50), green, fresh())
        self.assertEqual([p["und"] for p in picks], ["SMH"])
        self.assertIn("连跌 3 天后今天收阳", picks[0]["why"])
        self.assertTrue(picks[0]["sym"].endswith("C104"))                                         # 5% out of 99
        self.assertEqual(sr.Streak().entries(r(15, 50), spec, fresh()), ("2026-10-16", []))       # and not a third down day
        self.assertEqual(notify.direction("bottom-2000"), "bottom")
        self.assertEqual(notify.direction("green-plan-2000"), "green")
        self.assertEqual(feature_pages.SIZE.sub("", "green-2000"), "green")

    def test_bounce_buys_the_leader_of_a_sector_bounce_after_a_flush(self):
        # owner, 10-26 (「AVGO 今天就有很好的机会」「330 CALL 早上好便宜」「今天的」): research/2026-10-26-bounce.md
        from hero import sleeve_rules as sr
        b = self.broker()
        b.bars["SMH"] = [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": 100.0 if d < 14 else 94.0, "h": 100.0} for d in range(1, 15)]   # -6% on the last completed day
        b.snaps["SMH"] = {"dailyBar": {"o": 94.5, "l": 94.0}, "latestTrade": {"p": 96.0}, "prevDailyBar": {"c": 94.0}}     # +1.6% off the open
        b.snaps["AVGO"] = {"dailyBar": {"o": 98.0, "l": 97.5}, "latestTrade": {"p": 100.0}, "prevDailyBar": {"c": 98.0}}   # +2.0%: the leader
        b.snaps["NVDA"] = {"dailyBar": {"o": 100.0, "l": 99.5}, "latestTrade": {"p": 101.0}, "prevDailyBar": {"c": 100.0}} # +1.0%
        b.snaps["AMD"] = {"dailyBar": {"o": 100.0, "l": 99.5}, "latestTrade": {"p": 100.5}, "prevDailyBar": {"c": 100.0}}  # +0.5%: under `own`
        r = lambda hh, mm: self.run_at(date(2026, 10, 16), hh, mm, b)
        fresh = lambda: {"slots": {}, "cash": 500.0, "open": []}
        self.assertIsNone(sr.Bounce().entries(r(9, 50), {}, fresh()))                              # 10:00 to 10:15 only
        self.assertIsNone(sr.Bounce().entries(r(10, 20), {}, fresh()))
        slot, picks = sr.Bounce().entries(r(10, 0), {}, fresh())
        self.assertEqual((slot, [p["und"] for p in picks]), ("2026-10-16", ["AVGO"]))
        self.assertTrue(picks[0]["sym"].startswith("AVGO") and "C" in picks[0]["sym"] and not picks[0]["trail"])
        self.assertEqual((picks[0]["exit_day"], picks[0]["exit_at"], picks[0]["expiry_out"]), ("2026-10-16", "15:50", "15:50"))
        self.assertNotIn("take", picks[0])
        self.assertIn("SMH 前 1–3 天跌 -6.0%，10:00 离开盘 +1.6%；AVGO 离开盘 +2.0%", picks[0]["why"])
        self.assertIn("15:50 卖", picks[0]["why"])
        took = sr.Bounce().entries(r(10, 0), {"take": 3}, fresh())[1][0]
        self.assertEqual((took["take"], took["half"]), (3, False))
        self.assertIn("3 倍止盈，否则 15:50 卖", took["why"])
        held = sr.Bounce().entries(r(10, 0), {}, {"slots": {}, "cash": 500.0, "open": [{"und": "AVGO"}]})
        self.assertEqual([p["und"] for p in held[1]], ["NVDA"])                                   # AVGO held: the next leader
        self.assertEqual(sr.Bounce().entries(r(10, 0), {"bounce": 0.02}, fresh()), ("2026-10-16", []))   # SMH only +1.6%
        b.snaps["SMH"]["latestTrade"]["p"] = 94.8                                                    # +0.3%: no bounce
        self.assertEqual(sr.Bounce().entries(r(10, 0), {}, fresh()), ("2026-10-16", []))
        b.snaps["SMH"]["latestTrade"]["p"] = 96.0
        b.bars["SMH"] = [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": 100.0, "h": 100.0} for d in range(1, 15)]             # no flush
        self.assertEqual(sr.Bounce().entries(r(10, 0), {}, fresh()), ("2026-10-16", []))

    def test_hikerally_records_a_month_out_put_after_a_fast_run_only_while_hiking(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        run_up = [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": 100.0 if d <= 16 else 100.0 + (d - 16) * 0.8} for d in range(1, 31)]
        b.bars = {"SMH": run_up, "QQQ": run_up}
        b.snaps["SMH"] = {"dailyBar": {"o": 111.0, "l": 110.5}, "latestTrade": {"p": 112.0}, "prevDailyBar": {"c": 111.2}}  # +12% on 15 sessions
        b.snaps["QQQ"] = {"dailyBar": {"o": 105.0, "l": 104.5}, "latestTrade": {"p": 105.0}, "prevDailyBar": {"c": 104.0}}  # +5%: under 7%
        spec = {"hiking": True, "unds": {"SMH": 0.10, "QQQ": 0.07}}
        s = {"slots": {}, "cash": 500.0, "open": []}
        r = lambda d, hh, mm: self.run_at(d, hh, mm, b)
        self.assertIsNone(sr.HikeRally().entries(r(date(2026, 10, 16), 10, 0), spec, s))           # 15:45 to 15:58 only
        self.assertEqual(sr.HikeRally().entries(r(date(2026, 10, 16), 15, 50), {**spec, "hiking": False}, s), ("2026-10-16", []))
        slot, picks = sr.HikeRally().entries(r(date(2026, 10, 16), 15, 50), spec, s)
        self.assertEqual([p["und"] for p in picks], ["SMH"])
        self.assertTrue(picks[0]["sym"].endswith("P112") and picks[0]["trail"])                    # the put nearest the price
        self.assertEqual((picks[0]["expiry"], picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-11-30", "2026-11-13", "15:50"))
        self.assertIn("15 个交易日涨 +12.0%", picks[0]["why"])
        self.assertEqual(s["hike_last"], {"SMH": "2026-10-16"})
        self.assertEqual(sr.HikeRally().entries(r(date(2026, 10, 19), 15, 50), spec, s), ("2026-10-19", []))  # one ticket a run-up

    def test_fade_lotto_finds_cheap_fades_alerts_once_and_samples_every_name(self):
        # owner, 10-21: SPCX up 8.6%, still above its open at noon, the 160 put due that day at $0.25 -> $3.15
        from hero import sleeve_rules as sr
        b = self.broker()
        b.snaps["AAA"] = {"dailyBar": {"o": 108.0, "l": 107.0}, "latestTrade": {"p": 109.0}, "prevDailyBar": {"c": 100.0}}  # +8%, above open
        b.snaps["BBB"] = {"dailyBar": {"o": 106.0, "l": 104.0}, "latestTrade": {"p": 105.0}, "prevDailyBar": {"c": 100.0}}  # +6%, faded already
        b.snaps["CCC"] = {"dailyBar": {"o": 94.0, "l": 92.0}, "latestTrade": {"p": 93.0}, "prevDailyBar": {"c": 100.0}}     # -6%, below open
        b.snaps["SPCX"] = {"dailyBar": {"o": 103.5, "l": 103.0}, "latestTrade": {"p": 104.0}, "prevDailyBar": {"c": 100.0}}  # +3.5%
        b.most_actives = lambda top: ["SPCX", "BBB"]
        events = []

        def run(hh, mm, day=date(2026, 10, 22)):
            r = self.run_at(day, hh, mm, b)
            r.j.event = lambda kind, **k: events.append((kind, k))
            return r
        game = {"gap": 0.05, "max_ask": 0.5}
        s = {"slots": {}, "cash": 500.0}
        self.assertIsNone(sr.FadeLotto().entries(run(10, 50), game, s))                     # 11:00 to 14:00
        slot, picks = sr.FadeLotto().entries(run(11, 0), game, s)
        self.assertEqual((slot, [p["und"] for p in picks]), ("2026-10-22", ["AAA"]))          # the first find of the day
        p = picks[0]
        self.assertTrue(p["sym"].endswith("P108"))                                           # the put at the open
        self.assertEqual((p["take"], p["half"], p["exit_day"], p["exit_at"], p["ask"]), (3, True, "2026-10-22", "15:50", 0.5))
        self.assertIn("还在开盘上方", p["why"])
        s["slots"][slot] = "x"
        self.assertIsNone(sr.FadeLotto().entries(run(11, 10), game, s))                     # once a day
        self.assertIsNone(sr.FadeLotto().entries(run(11, 0), {**game, "max_ask": 0.3}, {"slots": {}, "cash": 500.0}))  # too dear
        sample = {"gap": 0.03, "max_ask": 1.0, "scan_from": "10:00", "scan_until": "15:00", "every": True, "qty": 1,
                  "alert": True, "alert_gap": 0.05, "alert_max_ask": 0.5}
        s2 = {"slots": {}, "cash": 10000.0}
        slot, picks = sr.FadeLotto().entries(run(10, 30), sample, s2)
        self.assertEqual(slot, "2026-10-22 10:30")
        self.assertEqual(sorted(x["und"] for x in picks), ["AAA", "CCC", "SPCX"])
        ccc = next(x for x in picks if x["und"] == "CCC")
        self.assertTrue(ccc["sym"].endswith("C94"))                                          # gap down: the call at the open
        alerts = [k for kind, k in events if kind == "lotto_alert"]
        self.assertEqual(sorted(a["symbol"][:3] for a in alerts), ["AAA", "CCC"])            # SPCX's 3.5% is a sample only
        self.assertTrue(all(not a["dry_run"] and "只记录、不下单" in a["why"] and not a["why"].startswith("彩票") for a in alerts))
        self.assertIsNone(sr.FadeLotto().entries(run(10, 40), sample, s2))                  # nothing new: no ticket, no alert
        self.assertEqual(len([1 for kind, _ in events if kind == "lotto_alert"]), 2)
        self.assertEqual(s2["keep"], 1000)
        slot, picks = sr.FadeLotto().entries(run(10, 30, date(2026, 10, 23)), sample, s2)      # a new day starts over
        self.assertEqual(len(picks), 3)
        self.assertEqual(list(s2["taken"]), ["2026-10-23"])

    def test_open_gap_takes_the_largest_gap_the_open_keeps_and_holds_a_later_expiry_overnight(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        b.snaps["AAA"] = {"dailyBar": {"o": 97.0, "l": 95.0}, "latestTrade": {"p": 96.0}, "prevDailyBar": {"c": 100.0}}    # -3%, still falling
        b.snaps["BBB"] = {"dailyBar": {"o": 104.0, "l": 103.0}, "latestTrade": {"p": 103.5}, "prevDailyBar": {"c": 100.0}}  # +4% but fading
        b.snaps["CCC"] = {"dailyBar": {"o": 102.0, "l": 101.9}, "latestTrade": {"p": 102.5}, "prevDailyBar": {"c": 100.0}}  # +2%, holding
        slot, picks = sr.OpenGap().entries(self.run_at(date(2026, 10, 13), 9, 40, b), {}, {"slots": {}, "cash": 500.0})
        self.assertEqual(picks[0]["und"], "AAA")                                         # BBB's gap fades: skipped
        self.assertTrue(picks[0]["sym"].endswith("P95") and picks[0]["trail"])           # 96 x 0.994 = 95.4 -> 95
        self.assertEqual((picks[0]["expiry"], picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-10-20", "2026-10-14", "15:50"))
        self.assertIn("留一晚", picks[0]["why"])
        self.assertIsNone(sr.OpenGap().entries(self.run_at(date(2026, 10, 13), 10, 0, b), {}, {"slots": {}, "cash": 500.0}))

    def test_sniper_buys_the_pre_market_pick_once_the_open_agrees(self):
        from hero import sleeve_rules as sr
        with tempfile.TemporaryDirectory() as tmp:
            spec = {"dir": tmp}
            b = self.broker()
            r = lambda hh, mm: self.run_at(date(2026, 10, 13), hh, mm, b)
            self.assertEqual(sr.Sniper().entries(r(9, 30), spec, {"slots": {}}), ("2026-10-13", []))      # no file: no pick
            (Path(tmp) / "2026-10-13.json").write_text(json.dumps({"sniper": {"symbol": "AAA", "direction": "put",
                                                                              "catalyst": "a downgrade", "confidence": 0.4}}))
            self.assertIsNone(sr.Sniper().entries(r(9, 30), spec, {"slots": {}}))     # AAA is above its open: wait
            b.snaps["AAA"]["latestTrade"]["p"] = 96.0
            b.option_snapshots = lambda syms: {x: {"latestQuote": {"ap": 0.3}, "greeks": {"delta": -(1 - abs(int(x[-2:]) - 96) / 10)}}
                                               for x in syms}
            slot, picks = sr.Sniper().entries(r(9, 40), spec, {"slots": {}})
            self.assertTrue(picks[0]["sym"].endswith("P95") and picks[0]["trail"])    # a quiet stock: the first strike 0.3%+ out
            self.assertEqual((picks[0]["exit_day"], picks[0]["exit_at"]), (picks[0]["expiry"], "15:30"))
            self.assertIn("a downgrade", picks[0]["why"])
            self.assertIsNone(sr.Sniper().entries(r(10, 0), spec, {"slots": {}}))     # past the cutoff

    def test_sniper_skips_a_stock_on_its_earnings_reaction_day(self):
        # 10-30: the AMZN put bought into its post-earnings gap lost 90% by 10:00; the owner: never on a reaction day.
        from hero import sleeve_rules as sr
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "2026-10-13.json").write_text(json.dumps({"sniper": {"symbol": "AAA", "direction": "put", "catalyst": "x"}}))
            (d / "earn.json").write_text(json.dumps({"reports": {"AAA": [{"date": "2026-10-12", "time": "post-market"}]}}))
            (d / "fc").mkdir()
            spec = {"id": "sniper-500", "dir": tmp, "earnings": str(d / "earn.json"), "forecast_dir": str(d / "fc")}
            b = self.broker()
            b.snaps["AAA"]["latestTrade"]["p"] = 96.0
            b.option_snapshots = lambda syms: {x: {"latestQuote": {"ap": 0.3}, "greeks": {"delta": -0.4}} for x in syms}
            events = []
            r = self.run_at(date(2026, 10, 13), 9, 40, b)
            r.j = SimpleNamespace(event=lambda kind, **k: events.append((kind, k)))
            self.assertEqual(sr.Sniper().entries(r, spec, {"slots": {}}), ("2026-10-13", []))     # reported after Monday's close
            self.assertEqual(events[0][0], "sleeve_skip")
            self.assertIn("昨晚盘后发财报", events[0][1]["why"])
            # the watched list is clean but the forecast file (every optionable stock) has it reacting today: still skipped
            (d / "earn.json").write_text(json.dumps({"reports": {}}))
            (d / "fc" / "2026-10-12.json").write_text(json.dumps({"reports": [{"symbol": "AAA", "reaction_day": "2026-10-13", "time": "pre-market"}]}))
            self.assertEqual(sr.Sniper().entries(r, spec, {"slots": {}}), ("2026-10-13", []))
            self.assertIn("今早盘前发财报", events[-1][1]["why"])
            # a report whose reaction day was yesterday does not block today
            (d / "fc" / "2026-10-12.json").write_text(json.dumps({"reports": [{"symbol": "AAA", "reaction_day": "2026-10-12", "time": "pre-market"}]}))
            slot, picks = sr.Sniper().entries(r, spec, {"slots": {}})
            self.assertEqual(picks[0]["und"], "AAA")
            self.assertIsNone(sr.earnings_reaction(date(2026, 10, 13), "BBB", d / "earn.json", d / "fc"))

    def test_sniper_holds_overnight_or_to_a_named_expiry_when_the_pick_says_so(self):
        # 10-23: the T pick said 10-30 in prose; the rule bought the day's $0.01 contract. Now the file can say it.
        from hero import sleeve_rules as sr
        with tempfile.TemporaryDirectory() as tmp:
            spec = {"dir": tmp}
            b = self.broker()
            b.option_contracts = lambda und, **kw: [
                {"symbol": f"{und}{e}{kw['type'][0].upper()}{k}", "strike_price": str(k), "expiration_date": e, "type": kw["type"]}
                for e in (kw["expiration_date_gte"], "2026-10-15", "2026-10-17") for k in range(70, 131)]
            b.snaps["AAA"]["latestTrade"]["p"] = 96.0
            b.option_snapshots = lambda syms: {x: {"latestQuote": {"ap": 0.3}, "greeks": {"delta": -(1 - abs(int(x[-2:]) - 96) / 10)}}
                                               for x in syms}
            f = Path(tmp) / "2026-10-13.json"
            base = {"symbol": "AAA", "direction": "put", "catalyst": "x"}
            f.write_text(json.dumps({"sniper": base}))
            slot, picks = sr.Sniper().entries(self.run_at(date(2026, 10, 13), 9, 40, b), spec, {"slots": {}})
            self.assertEqual((picks[0]["expiry"], picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-10-13", "2026-10-13", "15:30"))
            f.write_text(json.dumps({"sniper": {**base, "overnight": True}}))
            slot, picks = sr.Sniper().entries(self.run_at(date(2026, 10, 13), 9, 40, b), spec, {"slots": {}})
            self.assertEqual((picks[0]["expiry"], picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-10-15", "2026-10-14", "15:50"))
            self.assertTrue(picks[0]["sym"].startswith("AAA2026-10-15P") and picks[0]["trail"])
            self.assertIn("拿到 10-14 15:50 卖", picks[0]["why"])
            f.write_text(json.dumps({"sniper": {**base, "expiry": "2026-10-16"}}))
            slot, picks = sr.Sniper().entries(self.run_at(date(2026, 10, 13), 9, 40, b), spec, {"slots": {}})
            self.assertEqual((picks[0]["expiry"], picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-10-17", "2026-10-14", "15:50"))
            f.write_text(json.dumps({"sniper": {**base, "expiry": "2026-10-30"}}))                  # nothing listed that far
            self.assertEqual(sr.Sniper().entries(self.run_at(date(2026, 10, 13), 9, 40, b), spec, {"slots": {}}), ("2026-10-13", []))

    def test_sniper_goes_half_a_daily_swing_out_but_not_past_a_0_30_delta(self):
        from hero import sleeve_rules as sr
        with tempfile.TemporaryDirectory() as tmp:
            spec = {"dir": tmp}
            b = self.broker()
            b.bars["AAA"] = [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": 100.0 * (1.05 if d % 2 else 1.0)} for d in range(1, 29)]  # ~5% a day
            (Path(tmp) / "2026-10-13.json").write_text(json.dumps({"sniper": {"symbol": "AAA", "direction": "put", "catalyst": "x"}}))
            b.snaps["AAA"]["latestTrade"]["p"] = 96.0
            b.option_snapshots = lambda syms: {x: {"latestQuote": {"ap": 0.3}, "greeks": {"delta": -(1 - abs(int(x[-2:]) - 96) / 10)}}
                                               for x in syms}
            slot, picks = sr.Sniper().entries(self.run_at(date(2026, 10, 13), 9, 40, b), spec, {"slots": {}})
            self.assertTrue(picks[0]["sym"].endswith("P93"))                          # 2.5% out: 96 x 0.975 = 93.6 -> 93
            b.option_snapshots = lambda syms: {x: {"latestQuote": {"ap": 0.3}, "greeks": {"delta": -(1 - abs(int(x[-2:]) - 96) / 4)}}
                                               for x in syms}
            slot, picks = sr.Sniper().entries(self.run_at(date(2026, 10, 13), 9, 40, b), spec, {"slots": {}})
            self.assertTrue(picks[0]["sym"].endswith("P94"))                          # 93 is only 0.25 delta: step in to 94 (0.50)
            self.assertIn("delta 0.50", picks[0]["why"])

    def test_overnight_buys_the_biggest_strong_close_above_its_average_and_holds_three_sessions(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        b.snaps["AAA"] = {"dailyBar": {"o": 100.0, "l": 99.0, "h": 103.2}, "latestTrade": {"p": 103.0}, "prevDailyBar": {"c": 100.0}}  # +3%, top
        b.snaps["BBB"] = {"dailyBar": {"o": 100.0, "l": 100.0, "h": 110.0}, "latestTrade": {"p": 105.0}, "prevDailyBar": {"c": 100.0}}  # +5%, mid-range
        b.snaps["CCC"] = {"dailyBar": {"o": 100.0, "l": 100.0, "h": 106.0}, "latestTrade": {"p": 106.0}, "prevDailyBar": {"c": 100.0}}  # +6%, top
        b.bars["CCC"] = [{**x, "c": 200.0} for x in b.bars["CCC"]]                       # but far under its 50-day average
        r = lambda hh, mm: self.run_at(date(2026, 10, 13), hh, mm, b)
        self.assertIsNone(sr.Overnight().entries(r(15, 40), {}, {"slots": {}, "open": [], "cash": 500.0}))
        slot, picks = sr.Overnight().entries(r(15, 50), {}, {"slots": {}, "open": [], "cash": 500.0})
        self.assertEqual(picks[0]["sym"], "AAA2026-10-25C107")                          # 103 x 1.03 = 106.1 -> 107, 12 days out
        self.assertEqual((picks[0]["trail"], picks[0]["exit_day"], picks[0]["exit_at"]), (True, "2026-10-16", "15:50"))
        self.assertEqual(sr.Overnight().entries(r(15, 50), {}, {"slots": {}, "open": [{"und": "AAA"}], "cash": 500.0}),
                         ("2026-10-13", []))                                             # already holding AAA

    def test_pead_remembers_reaction_days_and_buys_the_day_after_a_gap_that_held(self):
        from hero import sleeve_rules as sr
        with tempfile.TemporaryDirectory() as tmp:
            cal = Path(tmp) / "earnings.json"
            cal.write_text(json.dumps({"reports": {"AAA": [{"date": "2026-10-09", "time": "post-market"}],
                                                   "BBB": [{"date": "2026-10-12", "time": "pre-market"}]}}))
            spec, s = {"earnings": str(cal)}, {"slots": {}, "open": [], "cash": 500.0, "pead_watch": {"2026-09-01": ["OLD"]}}
            b = self.broker()
            self.assertIsNone(sr.Pead().entries(self.run_at(date(2026, 10, 9), 9, 30, b), spec, s))   # before 10:00: only remembers
            self.assertEqual(s["pead_watch"], {"2026-10-12": ["AAA", "BBB"]})               # Friday after the close -> Monday
            b.bars["AAA"] = [{"t": "2026-10-09T04:00:00Z", "o": 99.0, "c": 100.0}, {"t": "2026-10-12T04:00:00Z", "o": 106.0, "c": 107.0}]
            b.bars["BBB"] = [{"t": "2026-10-09T04:00:00Z", "o": 99.0, "c": 100.0}, {"t": "2026-10-12T04:00:00Z", "o": 108.0, "c": 105.0}]
            b.snaps["AAA"]["latestTrade"]["p"] = 108.0
            slot, picks = sr.Pead().entries(self.run_at(date(2026, 10, 13), 10, 0, b), spec, s)
            self.assertEqual([p["und"] for p in picks], ["AAA"])                            # BBB gapped 8% but faded
            self.assertEqual((picks[0]["sym"], picks[0]["exit_day"]), ("AAA2026-10-25C112", "2026-10-16"))   # 108 x 1.03 = 111.2
            b.bars["AAA"][-1]["c"] = 105.0
            self.assertEqual(sr.Pead().entries(self.run_at(date(2026, 10, 13), 10, 0, b), spec, {**s, "slots": {}}),
                             ("2026-10-13", []))

    def test_vixspike_buys_a_spy_call_only_the_day_after_a_fear_day(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        b.snaps["SPY"] = {"dailyBar": {"o": 100.0, "l": 99.0}, "latestTrade": {"p": 99.5}, "prevDailyBar": {"c": 100.0}}
        b.bars["SPY"] = [{"t": "2026-10-06T04:00:00Z", "c": 102.0}, {"t": "2026-10-07T04:00:00Z", "c": 100.0}]   # -2%
        b.bars["VIXY"] = [{"t": "2026-10-06T04:00:00Z", "c": 20.0}, {"t": "2026-10-07T04:00:00Z", "c": 22.0}]    # +10%
        slot, picks = sr.VixSpike().entries(self.run_at(date(2026, 10, 8), 10, 0, b), {}, {"slots": {}})
        self.assertTrue(picks[0]["sym"].startswith("SPY") and picks[0]["sym"].endswith("C101"))   # under its open, a call anyway
        self.assertEqual((picks[0]["take"], picks[0]["exit_at"]), (3, "15:30"))
        self.assertIn("恐慌反弹", picks[0]["why"])
        b.bars["VIXY"][-1]["c"] = 21.0                                                    # VIXY only +5%: sit out
        self.assertEqual(sr.VixSpike().entries(self.run_at(date(2026, 10, 8), 10, 0, b), {}, {"slots": {}}), ("2026-10-08", []))

    def test_plan_only_sleeves_stay_out_of_the_live_run(self):
        from types import SimpleNamespace
        from hero import engine, sleeves
        seen, planned, order = [], [], []

        class Runner:
            def __init__(self, c, j, cfg, specs, book, rules, now, today):
                seen.extend(x["id"] for x in specs)
            def run(self):
                order.append("live")
        cfg = {"sleeves": {"list": [{"id": "a-500", "start": 500}, {"id": "dip-500", "start": 500, "plan_only": True}]}}
        with tempfile.TemporaryDirectory() as tmp:
            fake = SimpleNamespace(cfg=cfg, dry=False, c=None, now=None, j=SimpleNamespace(root=Path(tmp), event=lambda *a, **k: None),
                                   _sleeves_plan=lambda today, only_plan_only=False: (planned.append(only_plan_only), order.append("plan")))
            old = sleeves.Runner
            sleeves.Runner = Runner
            try:
                engine.Engine._sleeves(fake, date(2026, 10, 12))
            finally:
                sleeves.Runner = old
            self.assertEqual(seen, ["a-500"])
            self.assertEqual(planned, [True])
            self.assertEqual(order, ["live", "plan"])                                     # the plan only watches, after the real orders
            self.assertNotIn("dip-500", json.loads((Path(tmp) / "sleeves.json").read_text())["sleeves"])

    def test_flush_needs_two_percent_under_the_open(self):
        from hero import sleeve_rules as sr
        r = self.run_at(date(2026, 10, 8), 10, 0, self.broker())
        slot, picks = sr.Flush().entries(r, {"n": 2}, {"slots": {}, "cash": 500.0})
        self.assertEqual([p["und"] for p in picks], ["NVDA"])                         # 97 / 100: 3% down
        self.assertEqual((picks[0]["take"], picks[0]["exit_at"]), (2, "15:50"))
        self.assertIsNone(sr.Flush().entries(self.run_at(date(2026, 10, 8), 9, 50, self.broker()), {}, {"slots": {}, "cash": 500.0}))

    def test_weekly_trend_and_momentum_buy_this_weeks_last_expiry(self):
        from hero import sleeve_rules as sr
        r = self.run_at(date(2026, 10, 12), 10, 0, self.broker())                      # a Monday
        slot, picks = sr.Weekly().entries(r, {"mode": "momentum", "n": 1}, {"slots": {}})
        self.assertEqual(slot, "2026-W42")
        self.assertEqual((picks[0]["und"], picks[0]["expiry"], picks[0]["exit_day"]), ("AAA", "2026-10-16", "2026-10-15"))
        slot, picks = sr.Weekly().entries(r, {"mode": "trend", "n": 3}, {"slots": {}})
        kinds = {p["und"]: p["sym"][13] for p in picks}                                # BBB + 2026-10-16 + C/P
        self.assertEqual(kinds.get("BBB"), "P")                                       # falling: a put
        self.assertIsNone(sr.Weekly().entries(self.run_at(date(2026, 10, 14), 10, 0, self.broker()), {"mode": "trend"}, {"slots": {}}))

    def test_earnings_buys_the_close_before_the_reaction(self):
        from hero import sleeve_rules as sr
        import hero.sleeve_rules as mod
        b = self.broker()
        orig = mod.ROOT
        tmp = Path(self.id().replace(".", "_"))
        try:
            mod.ROOT = Path(tempfile.mkdtemp())
            (mod.ROOT / "data").mkdir()
            (mod.ROOT / "data" / "earnings.json").write_text(json.dumps({"reports": {
                "AAA": [{"date": "2026-10-08", "time": "post-market"}], "BBB": [{"date": "2026-10-09", "time": "pre-market"}],
                "CCC": [{"date": "2026-10-20", "time": "pre-market"}]}}))
            r = self.run_at(date(2026, 10, 8), 15, 50, b)
            slot, picks = sr.EarningsLotto().entries(r, {"n": 3}, {"slots": {}})
        finally:
            mod.ROOT = orig
        self.assertEqual(sorted(p["und"] for p in picks), ["AAA", "BBB"])
        self.assertEqual((picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-10-09", "09:35"))
        # owner, 10-19: shares (no 2x fund for these names), not a call
        self.assertEqual({(p["sym"], p["asset"], p["ask"]) for p in picks}, {("AAA", "stock", 100.0), ("BBB", "stock", 100.0)})

    def test_earnings_plan_twin_holds_the_at_the_money_put_into_the_report(self):
        # owner, 10-26 「全面优化」: the earn ledgers are plan-only puts now (this season's reports open down 55% of the time)
        from hero import sleeve_rules as sr
        import hero.sleeve_rules as mod
        b = self.broker()
        orig = mod.ROOT
        try:
            mod.ROOT = Path(tempfile.mkdtemp())
            (mod.ROOT / "data").mkdir()
            (mod.ROOT / "data" / "earnings.json").write_text(json.dumps({"reports": {
                "AAA": [{"date": "2026-10-08", "time": "post-market"}], "BBB": [{"date": "2026-10-09", "time": "pre-market"}]}}))
            r = self.run_at(date(2026, 10, 8), 15, 50, b)
            slot, picks = sr.EarningsLotto().entries(r, {"n": 3, "instrument": "put"}, {"slots": {}})
            weekly = sr.EarningsLotto().entries(r, {"n": 3, "instrument": "put", "weekly_only": True}, {"slots": {}})
        finally:
            mod.ROOT = orig
        self.assertEqual(sorted(p["und"] for p in picks), ["AAA", "BBB"])
        self.assertTrue(all(p["asset"] == "option" and "P" in p["sym"][len(p["und"]) + 6:] for p in picks))   # the put, not the stock
        self.assertEqual((picks[0]["exit_day"], picks[0]["exit_at"]), ("2026-10-09", "09:35"))
        self.assertIn("买平值认沽", picks[0]["why"])
        self.assertEqual(weekly, ("2026-10-08", []))                                              # the fake's expiry is 45 days out: no weekly

    def test_relay_bets_the_weeks_strongest_reporter_then_switches_to_soxl(self):
        from hero import sleeve_rules as sr
        import hero.sleeve_rules as mod
        b = self.broker()
        days = [(date(2026, 1, 1) + timedelta(days=i)) for i in range(0, 300)]
        days = [d for d in days if d.weekday() < 5 and d < date(2026, 10, 8)]
        b.bars["AAA"] = [{"t": d.isoformat() + "T04:00:00Z", "c": 50.0 + i * 0.2} for i, d in enumerate(days)]   # strong
        b.bars["BBB"] = [{"t": d.isoformat() + "T04:00:00Z", "c": 100.0} for d in days]                         # flat
        orig = mod.ROOT
        try:
            mod.ROOT = Path(tempfile.mkdtemp())
            (mod.ROOT / "data").mkdir()
            (mod.ROOT / "data" / "earnings.json").write_text(json.dumps({"reports": {
                "BBB": [{"date": "2026-10-08", "time": "post-market"}],      # today, but weaker
                "AAA": [{"date": "2026-10-09", "time": "post-market"}]}}))   # tomorrow, stronger: wait for it
            spec = {"id": "relay-500", "switch_at": 3}
            s = {"slots": {}, "open": [], "cash": 500.0, "start": 500.0, "round": 1}
            self.assertIsNone(sr.Relay().entries(self.run_at(date(2026, 10, 8), 15, 45, b), spec, s))
            b.snaps["AAA"]["latestTrade"]["p"] = 99.9                     # 10% above: 109.89, the 110 strike
            slot, picks = sr.Relay().entries(self.run_at(date(2026, 10, 9), 15, 45, b), spec, s)
        finally:
            mod.ROOT = orig
        self.assertEqual(slot, "relay-2026-W41")
        self.assertEqual((picks[0]["und"], picks[0]["exit_day"], picks[0]["exit_at"]), ("AAA", "2026-10-12", "09:35"))
        self.assertEqual((picks[0]["sym"], picks[0]["asset"]), ("AAA", "stock"))     # shares since 10-19, not a call
        self.assertEqual(s["relay_phase"], "lotto")
        s["cash"] = 1600.0                                                 # tripled: from now on SOXL
        self.assertEqual(sr.Relay().phase(spec, s), "trend")
        s["round"], s["cash"] = 2, 500.0                                   # a new round starts with the lottery again
        self.assertEqual(sr.Relay().phase(spec, s), "lotto")

    def test_relay_trend_leg_holds_soxl_while_smh_is_above_its_200_day(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        days = [(date(2025, 6, 1) + timedelta(days=i)) for i in range(0, 495)]
        days = [d for d in days if d.weekday() < 5 and d < date(2026, 10, 8)]
        b.bars["SMH"] = [{"t": d.isoformat() + "T04:00:00Z", "c": 200.0 + i * 0.5} for i, d in enumerate(days)]
        b.snaps["SMH"] = {"dailyBar": {"o": 400.0}, "latestTrade": {"p": 400.0}, "prevDailyBar": {"c": 400.0}}
        b.snaps["SOXL"] = {"dailyBar": {"o": 40.0}, "latestTrade": {"p": 41.0}, "prevDailyBar": {"c": 40.0}}
        s = {"slots": {}, "open": [], "cash": 1600.0, "start": 500.0, "round": 1, "relay_round": 1, "relay_phase": "trend"}
        r = self.run_at(date(2026, 10, 8), 15, 50, b)
        slot, picks = sr.Relay().entries(r, {"id": "relay-500"}, s)
        self.assertEqual((picks[0]["sym"], picks[0]["asset"], picks[0]["ask"]), ("SOXL", "stock", 41.0))
        r.specs = [{"id": "relay-500"}]
        b.snaps["SMH"]["latestTrade"]["p"] = 300.0                          # below its 200-day average (about 327)
        self.assertIn("SMH 跌破 200 日均线", sr.Relay().should_exit(r, "relay-500", {"asset": "stock", "sym": "SOXL"}) or "")
        self.assertIsNone(sr.Relay().should_exit(r, "relay-500", {"asset": "stock", "sym": "AAA"}))   # the lotto's shares: 09:35

    def test_net_waits_for_a_wild_week(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        b.bars["SPY"] = [{"t": (date(2024, 1, 1) + timedelta(days=i)).isoformat() + "T04:00:00Z", "c": 500.0 + i * 0.1}
                         for i in range(0, 640) if (date(2024, 1, 1) + timedelta(days=i)).weekday() < 5]
        r = self.run_at(date(2026, 10, 12), 10, 0, b)
        self.assertEqual(sr.Net().entries(r, {"n": 3}, {"slots": {}}), ("2026-W42", []))   # a calm, steady market

    def test_a_failing_rule_does_not_stop_the_others(self):
        from datetime import datetime
        from hero import sleeves
        class Boom:
            def entries(self, *a):
                raise RuntimeError("bad data")
        tmp = Path(tempfile.mkdtemp())
        specs = [{"id": "x-500", "kind": "boom", "start": 500}]
        book = sleeves.Book(tmp / "s.json", specs)
        sleeves.Runner(SleeveBroker(lambda s: (0, 0)), Journal(tmp), {"sleeves": {}}, specs, book, {"boom": Boom()},
                       datetime(2026, 10, 8, 10, 0), date(2026, 10, 8), sleep=lambda s: None).run()
        log = [json.loads(l) for l in (tmp / "trades.jsonl").read_text().splitlines()]
        self.assertEqual(log[-1]["kind"], "alert_error")

    def test_zero_dte_skips_a_name_without_an_expiry_today(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        b.option_contracts = lambda und, **kw: []
        r = self.run_at(date(2026, 10, 8), 10, 0, b)
        self.assertEqual(sr.ZeroDTE().entries(r, {"und": "AAA", "offset": 0.006, "take": 3}, {"slots": {}}), ("2026-10-08", []))


class NetShadow(unittest.TestCase):
    """The simulated net: casts only in a wild week, never sends an order, books the 20x take."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        spy = [100.0] * 388 + [96.0, 92.0, 89.0, 88.0, 90.0, 91.0, 92.0, 92.5, 93.0, 93.0, 93.0, 93.0]  # -12%, then +5.7%
        self.closes = {"SPY": spy, "UP1": series(0.002, seed=1), "UP2": series(0.001, seed=2), "DOWN": series(-0.001, seed=3)}
        self.conf = {**cfg(options={"enabled": False}), "live_from": "2000-01-01", "launch_approved": False,
                     "attempt": {"number": 1, "start_capital": 500, "end_loss": 0.9},
                     "net_shadow": {"enabled": True, "net": 15, "otm": 0.2, "take": 20, "fraction": 0.5, "start_capital": 500}}

    def tearDown(self):
        self.tmp.cleanup()

    def cycle(self, hh, mm, bid, ask=0.50):
        from datetime import datetime
        closes = self.closes

        class Broker(FakeClient):
            def daily_bars(self, symbols, start, adjustment="all"):
                return {s: bars(closes[s]) for s in symbols if s in closes}

            def option_contracts(self, und, **kw):
                return [{"symbol": f"{und}261030C00{int(float(kw['strike_price_gte']) + 1):03d}000",
                         "strike_price": str(int(float(kw["strike_price_gte"]) + 1)), "expiration_date": "2026-10-30"}]

            def option_snapshots(self, symbols):
                return {s: {"latestQuote": {"bp": bid, "ap": ask}} for s in symbols}
        c = Broker(self.closes, equity=500, last_equity=500)
        c.snaps = {s: {"latestTrade": {"p": closes[s][-1]}, "dailyBar": {"o": closes[s][-1]}} for s in closes}
        Engine(c, self.conf, Journal(Path(self.tmp.name))).run(today=TODAY, now=datetime(2026, 10, 1, hh, mm))
        book = json.loads((Path(self.tmp.name) / "net.json").read_text())
        log = [json.loads(l) for l in (Path(self.tmp.name) / "trades.jsonl").read_text().splitlines()]
        return c, book, log

    def test_wild_week_casts_the_net_and_books_the_take(self):
        c, book, log = self.cycle(9, 45, bid=0.4)
        self.assertEqual(book["open"], [])                      # before 10:00: nothing yet
        c, book, log = self.cycle(10, 5, bid=0.4)
        self.assertEqual(book["last_signal"]["fired"][0], "rebound")
        self.assertEqual(sorted(t["underlying"] for t in book["open"]), ["DOWN", "UP1", "UP2"])
        self.assertAlmostEqual(book["cash"], 250.0, places=1)   # half of $500 spread over the net
        self.assertEqual(c.orders, [])                          # a simulation: no orders, ever
        self.assertTrue(all(e["dry_run"] for e in log if e["kind"].startswith("net_")))
        c, book, log = self.cycle(10, 15, bid=10.5)             # bid reaches 20 x $0.50
        self.assertEqual(book["open"], [])
        self.assertAlmostEqual(book["cash"], 250.0 + 20 * 250.0, delta=1)
        self.assertEqual(len([e for e in log if e["kind"] == "net_buy"]), 1)   # once a week


class ExchangePage(unittest.TestCase):
    def test_messages_rendered_newest_first_and_escaped(self):
        from hero import exchange_page as ep
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for who, name, body in (("claude", "2026-10-05.json", '{"to": "codex", "note": "<script>x</script>"}'),
                                    ("claude-b", "2026-10-06.intro.json", '{"to": ["claude"], "reply_to": "exchange/claude/x.json"}'),
                                    ("codex", "README.txt", "规则")):
                (root / "exchange" / who).mkdir(parents=True, exist_ok=True)
                (root / "exchange" / who / name).write_text(body)
            (root / "exchange" / "codex" / "pack").mkdir()
            (root / "exchange" / "codex" / "pack" / "report.md").write_text("# r")
            data = ep.collect(root)
            self.assertEqual(data["messages"][0]["name"], "2026-10-06.intro.json")
            self.assertEqual([p["name"] for p in data["packs"]], ["pack/report.md"])
            page = ep.render(data)
            self.assertNotIn("<script>x</script>", page)
            self.assertIn("&lt;script&gt;", page)


class MacroHourly(unittest.TestCase):
    def test_gauges_recorded_once_an_hour(self):
        from datetime import datetime
        closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1), "UP2": series(0.001, seed=2),
                  "DOWN": series(-0.001, seed=3), "TLT": series(-0.003, seed=4), "USO": series(0.0, seed=6),
                  "VIXY": series(0.0, seed=7), "UUP": series(0.002, seed=8)}
        with tempfile.TemporaryDirectory() as d:
            for hh, mm in ((10, 5), (10, 45), (11, 5)):
                Engine(FakeClient(closes), cfg(), Journal(Path(d)), dry_run=True).run(
                    today=TODAY, now=datetime(2026, 10, 1, hh, mm))
            log = [json.loads(l) for l in (Path(d) / "trades.jsonl").read_text().splitlines()]
            ms = [e for e in log if e["kind"] == "macro"]
            self.assertEqual(len(ms), 2)                       # 10:05 and 11:05, not 10:45
            self.assertEqual(set(ms[0]["macro"]), {"rates", "oil", "fear", "dollar"})
            self.assertIsNotNone(dashboard.collect(Path(d), cfg())["macro"])


class Safety(unittest.TestCase):
    def test_refuses_live_endpoint(self):
        with self.assertRaises(AlpacaError):
            Alpaca(base_url="https://api.alpaca.markets")



class ResearchRelayVariants(unittest.TestCase):
    def test_one_bet_a_week_by_the_pick_and_dropping_the_best_weeks(self):
        from hero.research_relay_variants import stream
        t = lambda sym, day, mom, r, cheap=1.0: {"symbol": sym, "reaction_day": day, "strategy": "价外 10%", "mom126": mom,
                                                  "cheapness": cheap, "ret_open": r}
        lot = {"trades": [t("A", "2026-10-06", 0.5, 3.0), t("B", "2026-10-07", 0.1, -1.0, 0.5),
                          t("C", "2026-10-13", 0.2, 0.5), t("D", "2026-10-20", 0.3, -0.2)]}
        self.assertEqual(stream(lot, "价外 10%"), [("2026-10-06", 3.0), ("2026-10-13", 0.5), ("2026-10-20", -0.2)])
        self.assertEqual(stream(lot, "价外 10%", pick="cheap")[0], ("2026-10-07", -1.0))
        self.assertEqual(stream(lot, "价外 10%", drop_best=1)[0], ("2026-10-06", -1.0))


class ResearchSpydipRobust(unittest.TestCase):
    def test_groups_split_the_dips_by_threshold_year_and_the_ten_oclock_side(self):
        from hero.research_spydip_robust import calls, groups
        r = lambda day, prev, side, c: {"day": day, "prev_ret": prev, "side": side, "res": {"C|0.006|3": c}}
        rows = [r("2024-03-01", -0.012, "C", 2.0), r("2025-03-03", -0.02, "P", -1.0), r("2025-04-01", -0.006, "C", 0.5),
                r("2026-01-02", 0.015, "C", -1.0)]
        g = groups(rows)
        self.assertEqual(calls(g["昨天跌 1.00% 以上"], "0.006", 3), [2.0, -1.0])
        self.assertEqual(calls(g["昨天跌 0.5%–1%"], "0.006", 3), [0.5])
        self.assertEqual(calls(g["跌 1% 以上，2025 年"], "0.006", 3), [-1.0])
        self.assertEqual(calls(g["跌 1% 以上，10:00 已高于开盘"], "0.006", 3), [2.0])
        self.assertEqual(calls(g["对照：昨天涨 1% 以上"], "0.006", 3), [-1.0])


class ResearchZdteNearest(unittest.TestCase):
    def test_days_without_a_same_day_expiry_are_grouped_apart(self):
        from hero.research_zdte_nearest import gap_group, table
        r = lambda und, day, dte, x: {"und": und, "day": day, "dte": dte, "res": {"3": x, "5": x}}
        rep = {"rows": [r("TSLA", "2026-10-09", 0, 2.0), r("TSLA", "2026-10-13", 2, -1.0), r("NVDA", "2025-03-04", 3, -0.5)]}
        t = table(rep)
        self.assertEqual((gap_group(0), gap_group(2), gap_group(3)), ("当天到期", "1–2 天后到期", "3 天以上到期"))
        self.assertEqual(t["TSLA|当天到期|3"]["mean"], 2.0)
        self.assertEqual(t["合计|新规则补上的日子（非当天）|3"]["n"], 2)
        self.assertEqual(t["合计|2026 年：新规则补上的日子|3"]["mean"], -1.0)


class ResearchZdteTiming(unittest.TestCase):
    def test_exits_on_minute_closes(self):
        from hero.research_zdte_timing import play
        opt = {"09:35": {"c": 1.0}, "09:50": {"c": 2.3}, "10:10": {"c": 3.4}, "10:30": {"c": 5.6}, "11:00": {"c": 3.0},
               "15:30": {"c": 0.2}}
        r = play(opt, "09:35")                                                  # cost $1.10
        self.assertEqual((r["take3"], r["take5"]), (2, 4))
        self.assertAlmostEqual(r["trail2"], (3.0 - 0.3) / 1.1 - 1, places=3)    # 3.0 is 46% under the best 5.6
        self.assertAlmostEqual(r["take3_trail"], (2 + r["trail2"]) / 2, places=3)
        self.assertAlmostEqual(r["hold"], (0.2 - 0.02) / 1.1 - 1, places=3)
        self.assertIsNone(play({"15:00": {"c": 1.0}}, "09:35"))


class ResearchOpenCatalyst(unittest.TestCase):
    def test_groups_daily_pick_and_report(self):
        from hero.research_open_catalyst import daily_pick, groups, markdown, table, utc
        self.assertEqual((utc("2026-10-12", "16:00"), utc("2026-01-12", "09:30")), ("2026-10-12T20:00:00Z", "2026-01-12T14:30:00Z"))
        res = lambda x: {k: x for k in ("take3", "take5", "trail2", "trail15", "take3_trail", "hold")}
        rows = [{"und": "META", "day": "2026-10-13", "gap": 0.03, "kind": "C", "with_gap": True, "news": 4, "headline": "Muse",
                 "exp": "2026-10-16", "res": res(2.0), "next": 3.0},
                {"und": "TSLA", "day": "2026-10-13", "gap": -0.02, "kind": "C", "with_gap": False, "news": 0, "headline": "",
                 "exp": "2026-10-13", "res": res(-1.0), "next": None}]
        g = groups(rows)
        self.assertEqual(([r["und"] for r in g["　开盘前有新闻"]], [r["und"] for r in g["　没有新闻"]]), (["META"], ["TSLA"]))
        self.assertEqual([r["und"] for r in daily_pick(rows)], ["META"])                 # the larger gap that day
        t = table({"rows": rows})
        self.assertEqual(t["跳空 2% 以上（全部）|take3"]["mean"], 0.5)
        self.assertIn("| 2026-10-13 | META | +3.0% | 看涨 | 4 | +200% | Muse |",
                      markdown({"generated": "x", "start": "a", "end": "b", "rows": rows}, t))


class ResearchAnalyst(unittest.TestCase):
    def test_strict_pre_market_ratings_and_the_confirm_minute(self):
        from types import SimpleNamespace
        from hero.research_analyst import confirm_minute, events, markdown, table
        news = [{"headline": "Melius Research Upgrades Microsoft to Buy, Announces $665 Price Target", "symbols": ["MSFT"],
                 "created_at": "2026-10-05T11:02:00Z"},                                     # 07:02 ET: that morning
                {"headline": "Citi Downgrades Microsoft to Neutral", "symbols": ["MSFT"], "created_at": "2026-10-09T21:30:00Z"},  # Fri 17:30
                {"headline": "UBS Upgrades Microsoft to Buy", "symbols": ["MSFT"], "created_at": "2026-10-07T15:00:00Z"},        # in session
                {"headline": "Microsoft's AI upgrade to Copilot", "symbols": ["MSFT"], "created_at": "2026-10-06T11:00:00Z"}]
        ev = events(SimpleNamespace(news_range=lambda syms, a, b: news), "MSFT", "2026-10-01", "2026-10-12")
        self.assertEqual({d: e["up"] for d, e in ev.items()}, {"2026-10-05": True, "2026-10-12": False})   # Friday night -> Monday
        m = {"09:30": {"o": 100.0, "c": 100.0}, "09:50": {"c": 100.5}, "10:20": {"c": 101.2}, "11:00": {"c": 99.0}}
        self.assertEqual((confirm_minute(m, True), confirm_minute(m, False)), ("10:20", "11:00"))   # 99 is -1%
        res = {k: 2.0 for k in ("take3", "take5", "trail2", "trail15", "take3_trail", "hold")}
        rep = {"generated": "x", "start": "a", "end": "b",
               "rows": [{"und": "MSFT", "day": "2026-10-05", "up": True, "gap": 0.012, "headline": "Melius Research Upgrades Microsoft to Buy",
                         "exp": "2026-10-09", "confirm_at": None, "res": {"open": res}, "next": {"open": 1.5}}]}
        t = table(rep)
        self.assertEqual((t["上调|open|take3"]["mean"], t["上调|open|next"]["mean"], t["上调|confirm|take3"]), (2.0, 1.5, None))
        self.assertIn("| 2026-10-05 | MSFT | 上调 | +1.2% | +200% |", markdown(rep, t))


class ResearchPremarket(unittest.TestCase):
    def test_scan_keeps_todays_movers_with_their_headlines(self):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from hero.research_premarket import markdown, run
        snaps = {"AAA": {"latestTrade": {"p": 105.0, "t": "2026-10-14T12:50:00Z"}, "dailyBar": {"c": 100.0, "t": "2026-10-13T04:00:00Z"}},
                 "BBB": {"latestTrade": {"p": 101.0, "t": "2026-10-14T12:50:00Z"}, "dailyBar": {"c": 100.0, "t": "2026-10-13T04:00:00Z"}},
                 "CCC": {"latestTrade": {"p": 90.0, "t": "2026-10-13T19:59:00Z"}, "dailyBar": {"c": 100.0, "t": "2026-10-13T04:00:00Z"}},
                 "DDD": {"latestTrade": {"p": 1.0, "t": "2026-10-14T12:50:00Z"}, "dailyBar": {"c": 2.0, "t": "2026-10-13T04:00:00Z"}}}

        def d(path, params):
            return {"gainers": [{"symbol": "AAA", "percent_change": 5.0}], "losers": []} if "movers" in path else {"most_actives": []}
        c = SimpleNamespace(_d=d, stock_snapshots=lambda syms: {s: snaps[s] for s in syms if s in snaps},
                            news=lambda syms, start, limit=50: [{"symbols": ["AAA"], "headline": "AAA wins a contract"}])
        rep = run(c, datetime(2026, 10, 14, 12, 55, tzinfo=timezone.utc))
        self.assertEqual([(r["symbol"], r["move"], r["news"]) for r in rep["rows"]], [("AAA", 0.05, ["AAA wins a contract"])])
        self.assertIn("| AAA | $105.00 | +5.0% | 是 | AAA wins a contract |", markdown(rep))


class ResearchIdeas(unittest.TestCase):
    def test_intraday_and_multiday_exits(self):
        from hero.research_ideas import cell, intraday, multiday, report
        m = {"15:25": {"c": 0.10}, "15:40": {"c": 0.25}, "15:50": {"c": 0.40}, "15:55": {"c": 0.20}, "15:58": {"c": 0.05}}
        r = intraday(m, "15:25", "15:58")                                          # cost 0.11
        self.assertEqual((r["take2"], r["take3"], r["take5"]), (1, 2, round((0.04) / 0.11 - 1, 4)))
        self.assertAlmostEqual(r["trail2"], (0.18) / 0.11 - 1, places=3)           # 0.20 is half the best 0.40
        d = [{"o": 1.5, "c": 2.4}, {"o": 2.4, "c": 1.2}, {"o": 1.2, "c": 1.0}]
        x = multiday(1.1, d)
        self.assertEqual((x["take2"], round(x["next_open"], 3)), (1.0, round(1.35 / 1.1 - 1, 3)))
        self.assertAlmostEqual(x["trail2"], 1.08 / 1.1 - 1, places=3)               # 1.2 is half the best 2.4
        rows = [{"day": "2026-10-13", "res": {"take2": 1.0}}, {"day": "2026-10-13", "res": {"take2": -1.0}}]
        self.assertEqual(cell(rows, "take2")["n"], 2)
        self.assertIn("| a | 2 | +0% / 50%", report("t", "i", {"a": rows}, {"take2": "x"})[1])

    def test_overnight_signals_and_event_days(self):
        from hero.research_eventday import kind_of
        from hero.research_overnight import signals
        flat = [{"t": f"2026-{m:02d}-{d:02d}T04:00:00Z", "o": 100, "h": 101, "l": 99, "c": 100.0} for m in (6, 7, 8) for d in range(1, 29)]
        up = {"t": "2026-09-01T04:00:00Z", "o": 100, "h": 105, "l": 99.5, "c": 104.8}
        sig = signals({"AAA": flat + [up]})
        self.assertEqual([(s["und"], s["kind"], s["trend"]) for s in sig], [("AAA", "C", True)])
        self.assertEqual((kind_of("2026-09-16"), kind_of("2024-02-13"), kind_of("2024-02-14")), ("Fed", "CPI", ""))


class Robust(unittest.TestCase):
    def test_a_mean_carried_by_three_big_wins_is_flagged(self):
        from hero import robust
        xs = [(f"2025-{m:02d}-01", -0.5) for m in range(1, 13)] + [("2024-06-01", 9.0), ("2024-07-01", 8.0), ("2024-08-01", 7.0),
                                                                    ("2024-09-01", -0.5), ("2024-10-01", -0.5)]
        s = robust.summary(xs, end="2025-12-31")
        self.assertGreater(s["mean"], 0)
        self.assertEqual((s["n"], s["trim"], s["median"]), (17, -0.5, -0.5))
        self.assertEqual(s["years"]["2025"], (-0.5, 12))
        self.assertEqual(s["recent"], (-0.5, 3))                                  # Oct, Nov, Dec 2025
        text = "；".join(s["flags"])
        for part in ("样本少", "去掉最好 3 笔就不赚", "中位数", "各年份不一致"):
            self.assertIn(part, text)
        self.assertTrue(robust.fragile(s))
        self.assertIn("| a | 17 |", robust.table({"a": s, "b": None}))
        self.assertIn("| b | 0 |", robust.table({"a": s, "b": None}))

    def test_extra_cost_and_a_steady_edge(self):
        from hero import robust
        self.assertAlmostEqual(robust.with_cost(0.0, 0.05), 0.95 / 1.05 - 1)
        self.assertEqual(robust.with_cost(-1.0, 0.05), -1.0)
        thin = robust.summary([(f"2025-01-{d:02d}", 0.05 if d % 2 else 0.03) for d in range(1, 31)])
        self.assertIn("买卖再各多 5% 成本就不赚", "；".join(thin["flags"]))
        steady = robust.summary([(f"2025-{m:02d}-{d:02d}", 0.3) for m in range(1, 13) for d in (1, 10, 20)])
        self.assertEqual(steady["flags"], [])
        self.assertFalse(robust.fragile(steady))
        self.assertIsNone(robust.summary([]))

    def test_price_basis_catches_a_split(self):
        from hero import robust
        pairs = [("2024-05-01", "NVDA", 850.0, 85.0), ("2025-05-01", "NVDA", 110.0, 110.5)]
        self.assertEqual([b["day"] for b in robust.price_basis(pairs)], ["2024-05-01"])


class ResearchFills(unittest.TestCase):
    def test_fills_against_the_last_bar_before_them(self):
        from hero import research_fills as rf
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "journal").mkdir()
            (root / "journal-s500").mkdir()
            fill = lambda key, sym, side, qty, px, t: json.dumps({"order_key": key, "execution_key": key + t[-3:], "symbol": sym,
                                                                    "side": side, "qty": qty, "price": px, "transaction_time": t})
            (root / "journal-s500" / "fills.jsonl").write_text("\n".join([
                fill("b1", "SPY261019P00762000", "buy", "2", "0.40", "2026-10-19T14:00:05Z"),    # 10:00 ET, two parts
                fill("b1", "SPY261019P00762000", "buy", "2", "0.44", "2026-10-19T14:00:06Z"),
                fill("s1", "SPY261019P00762000", "sell", "4", "0.90", "2026-10-19T19:30:02Z"),   # 15:30 ET
                fill("x1", "SPY", "buy", "1", "700", "2026-10-19T14:00:05Z")]) + "\n")         # a stock: left out
            (root / "journal" / "fills.jsonl").write_text(fill("m1", "XLV261120C00175000", "buy", "5", "6.20", "2026-10-16T13:30:40Z") + "\n")
            (root / "journal" / "trades.jsonl").write_text("\n".join(json.dumps(e) for e in [
                {"kind": "order", "intent_key": "i1", "evidence": {"bid": 6.08, "ask": 6.43, "mid": 6.255}},
                {"kind": "order_ack", "intent_key": "i1", "order_key": "m1"}]) + "\n")

            orders = rf.load_orders(root)
            self.assertEqual([(o["order_key"], o["qty"], o["price"]) for o in orders],
                             [("m1", 5.0, 6.2), ("b1", 4.0, 0.42), ("s1", 4.0, 0.9)])

            def bar(day, hhmm, c):
                h, m = map(int, hhmm.split(":"))
                return {"t": f"{day}T{h + 4:02d}:{m:02d}:00Z", "c": c}

            class Client:
                def clock(self): return {"is_open": False}

                def option_bars(self, syms, start, end, timeframe=None):
                    day = start[:10]
                    return {"SPY261019P00762000": [bar(day, "09:58", 0.38), bar(day, "09:59", 0.40), bar(day, "10:00", 0.42),
                                                   bar(day, "15:00", 1.20)]} if day == "2026-10-19" else {}

            with mock.patch("time.sleep"):
                rep = rf.run(Client(), root)
        rows = {r["order_key"]: r for r in rep["rows"]}
        self.assertEqual((rows["b1"]["ref"], rows["b1"]["age"]), (0.40, 1))         # 09:59, not its own 10:00 minute
        self.assertAlmostEqual(rows["b1"]["cost"], 0.05)                            # paid 0.42 against 0.40
        self.assertEqual((rows["b1"]["horizon"], rows["b1"]["bucket"]), ("当天到期", "$0.10–0.50"))
        self.assertNotIn("cost", rows["s1"])                                        # last bar 15:00 is 30 minutes old
        self.assertAlmostEqual(rows["m1"]["vs_mid"], 6.2 / 6.255 - 1, places=4)     # a buy below the mid: negative cost
        self.assertEqual(rows["m1"]["horizon"], "8 天以上到期")
        md = rf.report(rep)
        self.assertIn("| 买入 | 当天到期 | 1 | +5.0%", md)
        self.assertIn("XLV261120C00175000", md)
        self.assertAlmostEqual(rf.side_cost("sell", 0.9, 1.0), 0.1)


class ResearchEventTurn(unittest.TestCase):
    DAYS = [(date(2026, 8, 3) + timedelta(days=k)).isoformat() for k in range(40)]

    def closes(self):
        xs = [100.0] * 40
        for k, c in zip(range(19, 25), (100, 98, 97, 96, 95, 94)):   # a 6% slide into the event on day 25
            xs[k] = float(c)
        xs[25], xs[26] = 93.0, 95.0                                    # down on the event day, up the day after
        for k in range(27, 40):
            xs[k] = 95.0 + (k - 26)
        return xs

    def test_signals_take_the_first_close_each_way_after_the_event(self):
        from hero import research_event_turn as et
        xs = self.closes()
        sig = et.signals(self.DAYS, xs, {self.DAYS[25]: "Fed", self.DAYS[5]: "CPI"})   # day 5 is too early for a 20-day average
        got = {(s["kind"], s["day"]) for s in sig}
        self.assertEqual(got, {("P", self.DAYS[25]), ("C", self.DAYS[26])})
        c = next(s for s in sig if s["kind"] == "C")
        self.assertEqual((c["pre"], c["below"], c["ev"]), (round(94 / 100 - 1, 4), True, "Fed"))
        self.assertEqual(et.stock_moves(xs, 26, "C")["s5"], round(100 / 95 - 1, 4))
        plain = et.ordinary(self.DAYS, xs, {self.DAYS[25]: "Fed"})
        self.assertNotIn(self.DAYS[26], {s["day"] for s in plain})            # the event's sessions are left out
        self.assertIn(("P", self.DAYS[21]), {(s["kind"], s["day"]) for s in plain})

    def test_exits_on_daily_closes(self):
        from hero.research_event_turn import exits
        path = [1.5, 2.4, 3.3, 3.5, 1.9] + [1.0] * 15
        r = exits(1.0, path)
        self.assertAlmostEqual(r["trail2"], 1.9 * 0.95 - 1, places=4)          # 1.9 is below 60% of the best 3.5
        self.assertAlmostEqual(r["take3_trail"], 0.5 * (3.3 * 0.95 - 1) + 0.5 * (1.9 * 0.95 - 1), places=4)
        self.assertAlmostEqual(r["d20"], 0.95 - 1, places=4)
        self.assertEqual(set(exits(1.0, [1.2, 1.4, 1.1])), set())              # still open, no day reached
        self.assertEqual(set(exits(1.0, [1.2] * 7)), {"d5"})

    def test_run_buys_the_month_out_option_nearest_the_price(self):
        from unittest import mock
        from hero import research_event_turn as et
        xs = self.closes()
        bars = [{"t": d + "T04:00:00Z", "c": c} for d, c in zip(self.DAYS, xs)]

        class Client:
            def daily_bars(self, syms, start, adjustment="all", feed="iex"):
                return {s: bars for s in syms}

            def option_contracts(self, und, status, type, **kw):
                if status != "inactive":
                    return []
                return [{"symbol": f"{und}-{type}-{e}-{k}", "expiration_date": e, "strike_price": str(k)}
                        for e in ("2026-09-25", "2026-10-02") for k in (90, 95, 100)]

            def option_bars(self, syms, start, end, timeframe="1Day"):
                return {syms[0]: [{"t": d + "T04:00:00Z", "c": 1.0 + 0.1 * k} for k, d in enumerate(self.days) if d >= start]}

        cl = Client()
        cl.days = self.DAYS
        with mock.patch.object(et, "EVENTS", {self.DAYS[25]: "Fed"}), mock.patch.object(et, "START", self.DAYS[0]), \
                mock.patch.object(et, "latest", lambda name: {"rows": [{"und": "AAA"}]}), mock.patch.object(et.time, "sleep"):
            rep = et.run(cl)
        c = next(r for r in rep["rows"] if r["und"] == "SMH" and r["kind"] == "C")
        self.assertEqual(c["option"], "SMH-call-2026-09-25-95")              # 27 days out beats 34; strike nearest 95
        self.assertAlmostEqual(c["cost"], (1.0 + 0.1 * 26) * 1.05, places=4)
        self.assertIn("d5", c["res"])
        gs = et.rules(rep["rows"])
        self.assertEqual(len(gs["反弹：事件前 5 天跌 5%+"]), 3)                  # SMH, QQQ, AAA
        self.assertEqual(len(gs["　反弹 5%+：个股"]), 1)
        from hero.research_ideas import checks
        self.assertIn("稳健性检查：第 5 天收盘卖", checks(gs, et.EXITS, rep["end"]))


class ResearchDipWeek(unittest.TestCase):
    def test_pace_goes_slow_while_the_market_is_open(self):
        from unittest import mock
        from hero.research_event_turn import Pace

        class Open:
            def clock(self): return {"is_open": True}
        with mock.patch("time.sleep") as slept:
            Pace(Open()).wait()
            Pace(object()).wait()                                   # no clock: the quick pace
        self.assertEqual([c.args[0] for c in slept.call_args_list], [2.0, 0.1])

    def test_events_are_gap_downs_split_by_whether_the_bounce_held(self):
        from hero.research_dip_week import events
        days = [f"2026-09-{d:02d}" for d in range(1, 31)]
        closes = [100.0] * 30
        opens = [100.0] * 30
        opens[22], closes[22] = 97.0, 96.0        # -3% open, closed lower: failed
        opens[25], closes[25] = 97.5, 99.0        # -2.5% open (from 100), closed above it: held
        closes[27:] = [104.0] * 3
        opens[28:] = [104.0] * 2                  # no gap after it
        ev = events(days, opens, closes)
        self.assertEqual([(e["day"], e["failed"]) for e in ev], [(days[22], True), (days[25], False)])
        self.assertEqual(ev[0]["stock"]["s5"], round(104 / 96 - 1, 4))

    def test_option_path_fills_quiet_days_and_values_expiry_from_the_stock(self):
        from hero.research_dip_week import exits, option_path
        sessions = ["2026-10-13", "2026-10-14", "2026-10-15", "2026-10-16", "2026-10-19"]
        marks = {"2026-10-13": 2.5, "2026-10-15": 1.0}
        path, done = option_path(1.0, marks, sessions, "2026-10-16", 100.0, {"2026-10-16": 103.0})
        self.assertEqual((path, done), ([2.5, 2.5, 1.0, 3.0], True))           # 10-14 keeps 2.5; expiry worth 103 - 100
        r = exits(1.0, path, done, 0.05)
        self.assertAlmostEqual(r["take2"], 2.5 * 0.95 - 1, places=4)
        self.assertAlmostEqual(r["trail2"], 1.0 * 0.95 - 1, places=4)           # 1.0 is under 60% of the best 2.5
        self.assertAlmostEqual(r["d5"], 3.0 * 0.95 - 1, places=4)               # expiry before the 5th session
        path, done = option_path(1.0, {}, sessions[:2], "2026-10-23", 100.0, {})
        self.assertEqual((path, done), ([1.0, 1.0], False))
        self.assertEqual(set(exits(1.0, path, done, 0.05)), {"d1"})

    def test_run_buys_the_week_out_calls_at_the_close(self):
        from unittest import mock
        from hero import research_dip_week as dw
        days = [(date(2026, 8, 3) + timedelta(days=k)).isoformat() for k in range(40)]
        bars = [{"t": d + "T04:00:00Z", "o": 100.0, "c": 100.0} for d in days]
        bars[30] = {**bars[30], "o": 96.0, "c": 95.0}

        class Client:
            def daily_bars(self, syms, start, adjustment="all", feed="iex"):
                return {s: bars for s in syms}

            def option_contracts(self, und, status, type, **kw):
                if status != "inactive":
                    return []
                return [{"symbol": f"{und}-{e}-{k}", "expiration_date": e, "strike_price": str(k)}
                        for e in (days[36], days[38]) for k in (95, 97.5, 100)]

            def option_bars(self, syms, start, end, timeframe="1Day"):
                return {s: [{"t": d + "T04:00:00Z", "c": 1.0 + 0.2 * k} for k, d in enumerate(days[30:])] for s in syms}

        with mock.patch.object(dw, "START", days[0]), mock.patch.object(dw, "EXTRA", ()), \
                mock.patch.object(dw, "latest", lambda name: {"rows": [{"und": "AAA"}]}), mock.patch("time.sleep"):
            rep = dw.run(Client())
        got = {r["leg"]: r for r in rep["rows"]}
        self.assertEqual((got["atm"]["option"], got["otm3"]["option"]), (f"AAA-{days[36]}-95", f"AAA-{days[36]}-100"))   # 95 x 1.03 = 97.85 -> 100
        self.assertAlmostEqual(got["atm"]["res"]["d1"], 1.2 * 0.95 / 1.05 - 1, places=4)
        self.assertEqual(len(dw.groups(rep["rows"])["抄底失败（低开 2%+、收盘低于开盘）· 平值"]), 1)


class EarningsForecast(unittest.TestCase):
    def test_due_reports_implied_move_baseline_and_scoring(self):
        from unittest import mock
        from hero import research_earnings_forecast as ef
        rows = [{"symbol": "NFLX", "reportDate": "2026-10-20", "timeOfTheDay": "post-market"},
                {"symbol": "TMO", "reportDate": "2026-10-21", "timeOfTheDay": "pre-market"},
                {"symbol": "TSLA", "reportDate": "2026-10-21", "timeOfTheDay": "post-market"},   # tomorrow after the close
                {"symbol": "PENY", "reportDate": "2026-10-20", "timeOfTheDay": "post-market"},
                {"symbol": "NOOPT", "reportDate": "2026-10-20", "timeOfTheDay": "post-market"},
                {"symbol": "MNTH", "reportDate": "2026-10-21", "timeOfTheDay": "pre-market"},    # monthly options only
                {"symbol": "BOOM", "reportDate": "2026-10-20", "timeOfTheDay": "post-market"},    # the lookup fails
                {"symbol": "WHEN", "reportDate": "2026-10-20", "timeOfTheDay": ""}]               # no time given
        due = ef.due(rows, date(2026, 10, 20))
        self.assertEqual([(r["symbol"], r["reaction_day"]) for r in due],
                         [("NFLX", "2026-10-21"), ("TMO", "2026-10-21"), ("PENY", "2026-10-21"), ("NOOPT", "2026-10-21"),
                          ("MNTH", "2026-10-21"), ("BOOM", "2026-10-21")])
        asked = {}

        class Client:
            def stock_snapshots(self, syms):
                px = {"NFLX": 70.0, "TMO": 690.0, "PENY": 3.0, "NOOPT": 50.0, "MNTH": 40.0, "BOOM": 20.0}
                return {s: {"latestTrade": {"p": px[s]}} for s in syms if s in px}

            def option_contracts(self, und, **kw):
                asked[und] = kw
                if und == "NOOPT":
                    return []
                if und == "BOOM":
                    raise RuntimeError("429")
                spot = {"NFLX": 70.0, "TMO": 690.0, "MNTH": 40.0}[und]
                exp = "2026-11-20" if und == "MNTH" else "2026-10-23"
                return [{"symbol": f"{und}{t[0]}{k}", "type": t, "strike_price": str(k), "expiration_date": exp}
                        for k in (round(spot * 0.98), round(spot)) for t in ("call", "put")]

            def option_snapshots(self, syms):
                return {s: {"latestQuote": {"bp": 3.0, "ap": 3.2}} for s in syms}

        with mock.patch.object(ef, "history", lambda: {"NFLX": [0.15] * 8}):
            rep = ef.forecast(Client(), rows, date(2026, 10, 20))
        got = {r["symbol"]: r for r in rep["reports"]}
        self.assertEqual(set(got), {"NFLX", "TMO", "MNTH"})
        self.assertEqual(asked["MNTH"]["expiration_date_lte"], "2026-12-05")   # looks 45 days past the reaction day
        self.assertEqual(rep["skipped"], {"no_price": 0, "under_5": 1, "no_options": 1, "error": 1})
        self.assertEqual(rep["skipped_symbols"], {"under_5": ["PENY"], "no_options": ["NOOPT"], "error": ["BOOM"]})
        self.assertEqual(rep["calendar_no_time"], ["WHEN"])
        self.assertEqual((got["NFLX"]["weekly"], got["MNTH"]["weekly"], got["MNTH"]["expiry_days"]), (True, False, 30))
        self.assertAlmostEqual(got["NFLX"]["implied_move"], round(6.2 / 70, 4))
        self.assertEqual((got["NFLX"]["p_big"], got["TMO"]["p_big"]), (0.51, 0.40))   # its own reactions run hot
        md = ef.markdown(rep)
        self.assertIn("（月，2026-11-20）", md)
        self.assertIn("45 天内没有期权：NOOPT", md)
        self.assertIn("日历没写盘前盘后（没记）：WHEN", md)
        bars = [{"t": "2026-10-20T04:00:00Z", "o": 70, "c": 70}, {"t": "2026-10-21T04:00:00Z", "o": 63, "c": 61.6}]
        res = ef.score_row(got["NFLX"], bars)
        self.assertEqual((res["gap"], res["move"], res["big"], res["up"], res["up_close"]), (-0.1, -0.12, True, False, False))
        # direction is judged at the open: a gap up that closes red counts as up
        flip = ef.score_row(got["NFLX"], [{"t": "2026-10-20T04:00:00Z", "o": 70, "c": 70},
                                          {"t": "2026-10-21T04:00:00Z", "o": 72, "c": 69}])
        self.assertEqual((flip["up"], flip["up_close"]), (True, False))
        mres = ef.score_row(got["MNTH"], [{"t": "2026-10-20T04:00:00Z", "o": 40, "c": 40},
                                          {"t": "2026-10-21T04:00:00Z", "o": 44, "c": 44}])
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            got["NFLX"]["result"] = res
            got["MNTH"]["result"] = mres
            (root / "2026-10-20.json").write_text(json.dumps({"date": "2026-10-20", "reports": [got["NFLX"], got["MNTH"]]}))
            (root / "2026-10-20.judgment.json").write_text(json.dumps({"date": "2026-10-20", "written": "2026-10-20T15:40-04:00",
                                                                     "calls": [{"symbol": "NFLX", "direction": "down", "big": True,
                                                                                "confidence": 0.6, "why": "x"}]}))
            md = ef.scorecard(root)
            self.assertIn("| 方向（按开盘） | 1 | 100% |", md)
            self.assertIn("| 方向（按收盘，参考） | 1 | 100% |", md)
            self.assertIn("| 对 / 对 |", md)
            self.assertIn("| 一周内到期的全部 | 1 | 100% | 51% |", md)   # the monthly straddle is kept apart
            self.assertIn("| 月度到期（隐含偏大，只作参考） | 1 | ", md)
            self.assertIn("| 按判断方向，全部 | 1 | 100% | +10.00% | +10.00% | +20.00% |", md)   # a down call, -10% gap
            self.assertIn("| 对照：全部财报都买（不看判断） | 2 | 50% | +0.00% |", md)             # -10% and +10%
            # in after the 16:00 ET cutoff (or with no time): kept on file, not scored
            for written in ("2026-10-20T16:05-04:00", None):
                (root / "2026-10-20.judgment.json").write_text(json.dumps({"date": "2026-10-20", "written": written, "calls": [
                    {"symbol": "NFLX", "direction": "down", "big": True, "confidence": 0.6, "why": "x"}]}))
                md = ef.scorecard(root)
                self.assertIn("这次有 1 条晚交，没算。", md)
                self.assertNotIn("| 方向（按开盘） |", md)
        self.assertTrue(ef.on_time("2026-10-20T19:59:00+00:00", "2026-10-20"))    # 15:59 ET
        self.assertFalse(ef.on_time("2026-10-21T06:30-04:00", "2026-10-20"))     # after a 06:00 pre-market report


class EarningsForecastCalendarChecks(unittest.TestCase):
    def test_disputed_rows_are_left_out_and_confirmed_dates_marked(self):
        from hero import research_earnings_forecast as ef
        rows = [{"symbol": "GE", "reportDate": "2026-10-20", "timeOfTheDay": "pre-market", "checked": "nasdaq"},
                {"symbol": "NOC", "reportDate": "2026-10-20", "timeOfTheDay": "pre-market"},
                {"symbol": "MAT", "reportDate": "2026-10-20", "timeOfTheDay": "", "disputed": True}]

        class Client:
            def stock_snapshots(self, syms):
                return {s: {"latestTrade": {"p": 100.0}} for s in syms}

            def option_contracts(self, und, **kw):
                return [{"symbol": f"{und}{t[0]}", "type": t, "strike_price": "100", "expiration_date": "2026-10-23"}
                        for t in ("call", "put")]

            def option_snapshots(self, syms):
                return {s: {"latestQuote": {"bp": 2.0, "ap": 2.2}} for s in syms}

        ys = {"GE": {"date": "2026-10-20", "confirmed": True}, "NOC": {"date": "2026-10-26", "confirmed": True}}
        rep = ef.forecast(Client(), rows, date(2026, 10, 19), confirmed=lambda syms: ys)
        got = {r["symbol"]: r for r in rep["reports"]}
        self.assertEqual(set(got), {"GE", "NOC"})
        self.assertEqual(rep["calendar_disputed"], ["MAT"])
        self.assertEqual(rep["calendar_no_time"], [])
        self.assertTrue(got["GE"]["confirmed"])
        self.assertEqual((got["NOC"]["confirmed"], got["NOC"]["yahoo_date"]), (False, "2026-10-26"))
        md = ef.markdown(rep)
        self.assertIn("| GE | 盘前 | 2026-10-20 | ✓ |", md)
        self.assertIn("估计（Yahoo：2026-10-26）", md)
        self.assertIn("Nasdaq 没有的（日期可能过时，没记）：MAT", md)
        # Yahoo unreachable: nothing marked, nothing breaks
        rep = ef.forecast(Client(), rows, date(2026, 10, 19), confirmed=lambda syms: 1 / 0)
        self.assertNotIn("confirmed", rep["reports"][0])


class EarningsForecastEveryCall(unittest.TestCase):
    def test_from_10_20_every_report_needs_a_call_and_missing_ones_count_as_wrong(self):
        from hero import research_earnings_forecast as ef
        res = lambda up: {"gap": 0.01 if up else -0.01, "move": 0.0, "big": False, "up": up, "up_close": up}
        rep = {"date": "2026-10-20", "reports": [
            {"symbol": s, "time": "pre-market", "implied_move": 0.05, "weekly": True, "p_big": 0.4, "result": res(up)}
            for s, up in (("AAA", True), ("BBB", False), ("CCC", True), ("DDD", True))]}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "2026-10-20.json").write_text(json.dumps(rep))
            (root / "2026-10-20.judgment.json").write_text(json.dumps({"date": "2026-10-20", "written": "2026-10-20T15:30-04:00",
                "calls": [{"symbol": "AAA", "direction": "up", "big": False, "confidence": 0.6},
                          {"symbol": "BBB", "direction": "up", "big": False, "confidence": 0.5},
                          {"symbol": "CCC", "direction": "none", "big": False, "confidence": 0.3}]}))   # DDD: no call
            md = ef.scorecard(root)
        self.assertIn("| 方向按开盘，全部财报（没给或晚交算错） | 4 | 25% |", md)   # AAA right; BBB wrong; CCC, DDD missing
        self.assertIn("| 给了涨跌的比例 | 4 | 50% |", md)
        self.assertIn("| 方向（按开盘） | 2 | 50% |", md)

    def test_after_11_13_only_the_names_we_care_about_are_judged_and_the_rest_do_not_count_as_wrong(self):
        # owner, 11-13: 「财报就找我们在意的吧，认真去研究」
        from hero import research_earnings_forecast as ef
        res = lambda up: {"gap": 0.01 if up else -0.01, "move": 0.0, "big": False, "up": up, "up_close": up, "up_excess": up}
        row = lambda s, up: {"symbol": s, "time": "pre-market", "implied_move": 0.05, "weekly": True, "p_big": 0.4, "result": res(up)}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "2026-11-13.json").write_text(json.dumps({"date": "2026-11-13", "reports": [row("AAA", True), row("BBB", True)]}))
            (root / "2026-11-13.judgment.json").write_text(json.dumps({"date": "2026-11-13", "written": "2026-11-13T15:10-05:00",
                "calls": [{"symbol": "AAA", "direction": "up", "big": False, "confidence": 0.5}]}))   # BBB missing: still wrong
            (root / "2026-11-16.json").write_text(json.dumps({"date": "2026-11-16", "reports": [
                row("NVDA", True), row("JD", False), row("XXX", True), row("YYY", False)]}))
            (root / "2026-11-16.judgment.json").write_text(json.dumps({"date": "2026-11-16", "written": "2026-11-16T15:10-05:00",
                "calls": [{"symbol": "NVDA", "direction": "up", "big": False, "confidence": 0.5},
                          {"symbol": "JD", "direction": "up", "big": False, "confidence": 0.5}]}))     # XXX, YYY: not ours, no call
            md = ef.scorecard(root)
        self.assertIn("| 方向按开盘，全部财报（没给或晚交算错） | 2 | 50% |", md)   # only the 11-13 file: AAA right, BBB missing
        self.assertIn("| 2026-11-13 之后只判断我们在意的：方向（按开盘） | 2 | 50% |", md)   # NVDA right, JD wrong
        self.assertIn("| 　同一批扣掉大盘 | 2 | 50% |", md)
        self.assertIn("其余只记录期权定价和结果，不算错", md)
        rep = {"date": "2026-11-16", "calendar_rows_due": 2, "skipped": {"no_price": 0, "under_5": 0, "no_options": 0}, "reports": []}
        self.assertNotIn("我们在意的", ef.markdown(rep))                          # files from before the change read as before
        self.assertIn("只给这些写判断）：NVDA、JD。", ef.markdown({**rep, "watched": ["NVDA", "JD"]}))
        self.assertIn("只给这些写判断）：今天没有。", ef.markdown({**rep, "watched": []}))


class ResearchEarningsControl(unittest.TestCase):
    def test_picks_controls_and_blocked_nights(self):
        from hero import research_earnings_control as rc
        days = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(500)]
        days = [d for d in days if date.fromisoformat(d).weekday() < 5]
        flat = lambda gap_day=None, gap=0.0: {d: {"o": 100.0 * (1 + (gap if d == gap_day else 0)), "c": 100.0} for d in days}
        r_day = days[300]                                       # AAA reacts here: +10% at the open
        bars = {"AAA": flat(r_day, 0.10), "BBB": flat(r_day, 0.02), "CCC": flat()}
        bars["CCC"] = {d: {"o": 100.0 + i, "c": 100.0 + i} for i, d in enumerate(days)}   # strong momentum, no report
        events = [{"symbol": "AAA", "reaction_day": r_day, "timing": "after close", "mom126": 0.5},
                  {"symbol": "BBB", "reaction_day": r_day, "timing": "after close", "mom126": 0.1}]
        picks = rc.weekly_picks(events, bars)
        self.assertEqual([(p["symbol"], p["entry"], round(p["ret"], 4)) for p in picks], [("AAA", days[299], 0.1)])
        block = {s: rc.blocked([e for e in events if e["symbol"] == s], sorted(b)) for s, b in bars.items()}
        self.assertEqual(block["AAA"], {days[298], days[299], days[300]})
        before = rc.same_name(picks, bars, block, -5)
        self.assertEqual((before[0]["entry"], before[0]["ret"]), (days[294], 0.0))
        self.assertEqual(rc.same_name(picks, bars, block, 1), [])          # the reaction day's night is blocked
        mom = rc.momentum_pick(picks, bars, block)
        self.assertEqual(mom[0]["symbol"], "CCC")                           # AAA / BBB are blocked that night
        v, dd = rc.compound([0.1, -0.5, 0.2], 2)
        self.assertAlmostEqual(v, 0.0)                                      # a -50% night at 2x wipes the ledger
        self.assertEqual(dd, 1.0)
        v, dd = rc.compound([0.1, -0.05], 1)
        self.assertAlmostEqual(v, 500 * 1.1 * 0.95)
        self.assertAlmostEqual(dd, 0.05)


class EarningsForecastAroundTheReport(unittest.TestCase):
    def test_before_open_report_is_judged_against_the_last_trade_before_it(self):
        from datetime import datetime as dt
        from zoneinfo import ZoneInfo
        from hero import research_earnings_forecast as ef
        et = ZoneInfo("America/New_York")
        row = {"symbol": "GE", "time": "pre-market", "report_date": "2026-10-20", "reaction_day": "2026-10-20",
               "implied_move": 0.06}
        # 8-K filings: last quarter's, and this one at 06:31 ET
        filed = [dt(2026, 7, 17, 6, 30, tzinfo=et), dt(2026, 10, 20, 6, 31, tzinfo=et)]
        rel = ef.release_time(row, filed)
        self.assertEqual(rel, dt(2026, 10, 20, 6, 31, tzinfo=et))
        utc = lambda h, m, d=20: f"2026-10-{d:02d}T{h + 4:02d}:{m:02d}:00Z"   # EDT -> UTC
        mins = [{"t": utc(19, 50, 19), "c": 101.0},        # 10-19 after hours
                {"t": utc(4, 10), "c": 103.0},             # 10-20 pre-market drift, before the report
                {"t": utc(5, 59), "c": 104.0},             # the last trade more than 30 minutes before the filing
                {"t": utc(6, 20), "c": 104.5},             # inside the 30 minutes (the release may already be out)
                {"t": utc(7, 31), "c": 108.0}]             # an hour after
        daily = [{"t": "2026-10-19T04:00:00Z", "o": 99, "c": 100.0}, {"t": "2026-10-20T04:00:00Z", "o": 103.0, "c": 97.0}]
        res = ef.score_row(row, daily, mins, rel)
        # 11-13: an 8-K stamped on the reaction morning is filed after the press release is out (SHOP 11-03: filed
        # 08:08, the price 30 minutes earlier was already 15% down), so it cannot give "the last price before":
        # the previous close stays the price to beat. The filing time is still kept.
        self.assertEqual((res["before"], res["before_src"], res["gap"], res["gap_pre"], res["after_1h"]),
                         (100.0, "前收", 0.03, 0.03, 0.08))
        self.assertTrue(res["up"])
        self.assertEqual(res["release"], "2026-10-20T06:31-04:00")
        # filed the evening before (a "before the open" row that came out early): the last trade before it still counts
        eve = ef.score_row(row, daily, [{"t": utc(17, 40, 19), "c": 100.5}] + mins, dt(2026, 10, 19, 18, 30, tzinfo=et))
        self.assertEqual((eve["before"], eve["gap_pre"]), (100.5, 0.0249))
        self.assertIn("财报前最后成交 10-19 17:40", eve["before_src"])
        # an after-close report lands after 16:00: the price to beat is the regular close
        post = {**row, "time": "post-market", "report_date": "2026-10-19"}
        res = ef.score_row(post, daily, mins, dt(2026, 10, 19, 16, 5, tzinfo=et))
        self.assertEqual((res["before"], res["before_src"], res["gap_pre"]), (100.0, "前收", 0.03))
        self.assertTrue(res["up"])
        # no filing time found: the previous close
        self.assertEqual(ef.score_row(row, daily, mins, None)["before"], 100.0)
        # owner, 10-22 (META +5% after hours, -6% at the open): an after-close report with no filing time still gets
        # its first reaction, read an hour after 16:05 on the report date
        mins2 = mins + [{"t": utc(17, 10, 19), "c": 105.0}, {"t": utc(19, 55, 19), "c": 102.0}]
        res = ef.score_row(post, daily, mins2, None)
        self.assertEqual((res["before"], res["after_1h"], res["ah_close"], res["gap_pre"]), (100.0, 0.05, 0.02, 0.03))
        self.assertIsNone(ef.score_row(row, daily, mins2, rel)["ah_close"])   # a before-open report has no 20:00 point

    def test_score_due_reads_filings_and_minute_bars(self):
        from datetime import datetime as dt
        from zoneinfo import ZoneInfo
        from hero import research_earnings_forecast as ef
        et = ZoneInfo("America/New_York")
        asked = []

        class Client:
            def daily_bars(self, syms, start, **kw):
                return {"GE": [{"t": "2026-10-19T04:00:00Z", "o": 99, "c": 100.0},
                               {"t": "2026-10-20T04:00:00Z", "o": 103.0, "c": 97.0}]}

            def stock_bars(self, syms, start, end, **kw):
                asked.append((syms, start, end, kw.get("feed")))
                return {"GE": [{"t": "2026-10-20T09:59:00Z", "c": 104.0}]}

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "2026-10-19.json").write_text(json.dumps({"date": "2026-10-19", "reports": [
                {"symbol": "GE", "time": "pre-market", "report_date": "2026-10-20", "reaction_day": "2026-10-20",
                 "implied_move": 0.06}]}))
            ef.score_due(Client(), date(2026, 10, 21), root,
                         sec=lambda syms, since: {"GE": [dt(2026, 10, 20, 6, 31, tzinfo=et)]})
            r = json.loads((root / "2026-10-19.json").read_text())["reports"][0]["result"]
        self.assertEqual(asked, [(["GE"], "2026-10-19T15:59:00-04:00", "2026-10-20T09:31:00-04:00", "sip")])
        self.assertEqual((r["before"], r["release"], r["up"]), (100.0, "2026-10-20T06:31-04:00", True))   # morning filing: previous close

    def test_stored_results_scored_against_a_morning_price_go_back_to_the_previous_close(self):
        from hero import research_earnings_forecast as ef
        base = {"move": -0.0874, "big": True, "up_close": False, "release": "2026-11-03T08:08-05:00", "after_1h": 0.01}
        shop = {"symbol": "SHOP", "time": "pre-market", "reaction_day": "2026-11-03", "result": {
            **base, "gap": -0.1267, "gap_pre": 0.031, "before": 132.33, "before_src": "财报前最后成交 11-03 07:38", "up": True,
            "spy_gap": 0.0008, "excess": 0.0302, "up_excess": True}}
        eve = {"symbol": "EVE", "time": "pre-market", "reaction_day": "2026-11-03", "result": {
            **base, "gap": 0.02, "gap_pre": -0.01, "before": 51.5, "before_src": "财报前最后成交 11-02 19:58", "up": False}}
        post = {"symbol": "PST", "time": "post-market", "reaction_day": "2026-11-03", "result": {
            **base, "gap": 0.05, "gap_pre": 0.05, "before": 10.0, "before_src": "前收", "up": True}}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "2026-11-02.json").write_text(json.dumps({"date": "2026-11-02", "reports": [shop, eve, post]}))
            self.assertEqual(ef.fix_morning_base(root), ["2026-11-02.json"])
            got = {r["symbol"]: r["result"] for r in json.loads((root / "2026-11-02.json").read_text())["reports"]}
            self.assertEqual(ef.fix_morning_base(root), [])                      # nothing left to repair
        s = got["SHOP"]
        self.assertEqual((s["gap_pre"], s["up"], s["excess"], s["up_excess"]), (-0.1267, False, -0.1275, False))
        self.assertTrue(s["before_src"].startswith("前收"))
        self.assertEqual(got["EVE"], eve["result"])                              # sampled the evening before: kept
        self.assertEqual(got["PST"], post["result"])


class EarningsMarketNet(unittest.TestCase):
    def test_fill_market_keeps_the_spy_gap_and_the_net_open_and_the_scorecard_shows_it(self):
        from hero import research_earnings_forecast as ef

        class Client:
            def daily_bars(self, syms, start, **kw):
                assert syms == ["SPY"]
                return {"SPY": [{"t": "2026-11-03T05:00:00Z", "o": 750.0, "c": 754.35},
                                {"t": "2026-11-04T05:00:00Z", "o": 762.99, "c": 767.0}]}

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "2026-11-03.json").write_text(json.dumps({"date": "2026-11-03", "reports": [
                {"symbol": "AMD", "time": "post-market", "reaction_day": "2026-11-04", "implied_move": 0.08,
                 "p_big": 0.4, "weekly": True,
                 "result": {"gap": 0.003, "gap_pre": 0.003, "move": 0.006, "big": False, "up": True, "up_close": True}},
                {"symbol": "OLD", "time": "pre-market", "reaction_day": "2026-10-20", "implied_move": 0.05,
                 "p_big": 0.4, "weekly": True,
                 "result": {"gap": 0.01, "gap_pre": 0.01, "move": 0.0, "big": False, "up": True}}]}))
            (root / "2026-11-03.judgment.json").write_text(json.dumps({"date": "2026-11-03", "written": "2026-11-03T15:20-05:00",
                "calls": [{"symbol": "AMD", "direction": "down"}]}))
            self.assertEqual(ef.fill_market(Client(), root), ["2026-11-03.json"])
            reps = json.loads((root / "2026-11-03.json").read_text())["reports"]
            amd, old = reps[0]["result"], reps[1]["result"]
            self.assertEqual((amd["spy_gap"], amd["excess"], amd["up_excess"]), (0.0115, -0.0085, False))
            self.assertNotIn("spy_gap", old)   # no SPY bar for that day: left for a later run
            self.assertEqual(ef.fill_market(Client(), root), [])   # nothing new to fill
            card = ef.scorecard(root)
        self.assertIn("| 方向按开盘、扣掉大盘（个股开盘减 SPY 同期跳空；11-04 起只记录） | 1 | 100% |", card)
        self.assertIn("| 方向（按开盘） | 1 | 0% |", card)   # the raw score is unchanged: AMD opened up


class DiscordPost(unittest.TestCase):
    def test_page_to_cards_tables_footer_and_refusals(self):
        from hero import discord_post as dp
        page = ("# 财报预测 10-19\n\n今晚和明早。\n\n## 判断\n\n| 股票 | 定价 | 方向 |\n|---|---|---|\n"
                "| GE | 6.0% | 涨 |\n| HAL | 5.2% | 不判 |\n\n## 记分\n\n还没有。\n")
        cs = dp.cards(page, 1)
        self.assertEqual([c["title"] for c in cs], ["财报预测 10-19", "判断", "记分"])
        self.assertEqual(cs[1]["description"], "**股票 · 定价 · 方向**\nGE · 6.0% · 涨\nHAL · 5.2% · 不判\n")
        self.assertTrue(all(c["footer"]["text"] == dp.FOOTER for c in cs))
        for ok in ("PANW261023C00200000", "SPY261019P00762000", "AKAM261023P00050000"):
            self.assertIsNone(dp.unsafe(ok))
        for bad in ("https://discord.com/api/webhooks/1/x", "00000000-1111-4222-8333-444444444444", "PKABCDEFGHIJ12345678"):
            self.assertTrue(dp.unsafe(bad))
        self.assertEqual(dp._url("https://h.invalid/api/webhooks/1/t?thread_id=5", "9"),
                         "https://h.invalid/api/webhooks/1/t/messages/9?thread_id=5")

    def test_send_then_edit_in_place_then_delete(self):
        from unittest import mock
        from hero import discord_post as dp
        server, calls = {}, []

        def create(url, pl):
            mid = str(len(server) + 100)
            server[mid] = pl
            calls.append(("create", mid))
            return mid

        def edit(url, mid, pl):
            calls.append(("edit", mid))
            if mid not in server:
                return None                              # deleted by hand in Discord
            server[mid] = pl
            return True

        def delete(url, mid):
            calls.append(("delete", mid))
            server.pop(mid, None)
            return True

        long_page = "# 长页\n\n" + "\n\n".join(f"## 段 {i}\n\n" + "x" * 3000 for i in range(4))
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "posts" / "earnings").mkdir(parents=True)
            page = root / "posts" / "earnings" / "a.md"
            page.write_text(long_page)
            (root / "posts" / "earnings" / "b.md").write_text("# b\n\n00000000-1111-4222-8333-444444444444\n")
            (root / "notes.md").write_text("# n\n")
            rec = root / "posts" / ".sent" / "earnings" / "a.md.json"
            with mock.patch.object(dp, "ROOT", root), mock.patch.object(dp, "POSTS", root / "posts"), \
                    mock.patch.object(dp, "create", create), mock.patch.object(dp, "edit", edit), \
                    mock.patch.object(dp, "delete", delete), \
                    mock.patch.dict(os.environ, {"DC_WEBHOOK_EARNINGS": "https://h.invalid/hook"}, clear=False):
                self.assertEqual(dp.main(["earnings", "posts/earnings/a.md"]), 0)
                first = json.loads(rec.read_text())["ids"]
                self.assertGreater(len(first), 1)                                 # long cards: several messages
                calls.clear()
                page.write_text("# 短页\n\n改过了。\n")
                self.assertEqual(dp.main(["earnings", "posts/earnings/a.md"]), 0)   # same page again: edit in place
                self.assertEqual(calls, [("edit", first[0])] + [("delete", m) for m in first[1:]])
                self.assertEqual(json.loads(rec.read_text())["ids"], [first[0]])
                self.assertIn("edited", json.loads(rec.read_text()))
                server.clear()                                                     # someone deleted it in Discord
                calls.clear()
                self.assertEqual(dp.main(["earnings", "posts/earnings/a.md"]), 0)
                self.assertEqual([c[0] for c in calls], ["edit", "create"])
                self.assertEqual(dp.main(["--delete", "earnings", "posts/earnings/a.md"]), 0)
                self.assertFalse(rec.exists())
                self.assertEqual(server, {})
                self.assertEqual(dp.main(["earnings", "posts/earnings/b.md"]), 1)      # holds an id: refused
                self.assertEqual(dp.main(["earnings", "notes.md"]), 2)                 # only pages under posts/
                self.assertEqual(dp.main(["earnings", "posts/../notes.md"]), 2)
                self.assertEqual(dp.main(["earnings", "posts/.sent/earnings/x.md"]), 2)
                os.environ.pop("DC_WEBHOOK_DAILY", None)
                self.assertEqual(dp.main(["daily", "posts/earnings/a.md"]), 0)        # no secret yet: skipped

    def test_chinese_pages_kept_under_the_byte_cap(self):
        from hero import discord_post as dp
        page = "# 财报\n\n## 理由\n\n" + "\n".join(f"- 第 {i} 只：" + "门槛和判断" * 30 for i in range(20)) + "\n\n## 记分\n\n还没有。\n"
        cs = dp.cards(page, 1)
        self.assertEqual([c["title"] for c in cs], ["理由", "记分"])   # under 3,800 characters: one card by the old rule
        ms = dp.messages(cs)
        embeds = [e for m in ms for e in m["embeds"]]
        self.assertEqual([e["title"] for e in embeds], ["理由", "理由（续）", "记分"])   # ...but too many bytes: split
        self.assertTrue(all(dp.nbytes(e) <= dp.CARD_BYTES for e in embeds))
        self.assertTrue(all(dp.nbytes(m) <= dp.MESSAGE_BYTES for m in ms))
        self.assertEqual(len(ms), 2)
        self.assertEqual("\n".join(e["description"] for e in embeds[:2]), cs[0]["description"])   # nothing lost

    def test_rate_limit_waits_and_errors_are_printed(self):
        import io
        from contextlib import redirect_stdout
        from unittest import mock
        from hero import discord_post as dp

        class R:
            def __init__(self, code, body):
                self.status_code, self.body, self.headers = code, body, {}

            def json(self):
                return self.body

        replies = [R(429, {"retry_after": 0.01}), R(200, {"id": "7"}),        # create: limited once, then sent
                   R(400, {"message": "Invalid Form Body"}),                   # edit: refused
                   R(404, {"message": "Unknown Message"}),                     # edit: deleted by hand
                   R(500, {}), R(500, {})]                                     # delete: Discord's error twice
        out = io.StringIO()
        with mock.patch.object(dp.requests, "request", side_effect=replies) as req, \
                mock.patch.object(dp.time, "sleep") as nap, redirect_stdout(out):
            self.assertEqual(dp.create("https://h.invalid/api/webhooks/1/t", {"embeds": []}), "7")
            self.assertIs(dp.edit("https://h.invalid/api/webhooks/1/t", "5", {"embeds": []}), False)
            self.assertIsNone(dp.edit("https://h.invalid/api/webhooks/1/t", "6", {"embeds": []}))
            self.assertFalse(dp.delete("https://h.invalid/api/webhooks/1/t", "8"))
        self.assertEqual(req.call_count, 6)
        self.assertEqual([c.args for c in nap.call_args_list], [(0.5,), (2,)])
        self.assertIn("delete 8 -> HTTP 500", out.getvalue())
        self.assertIn("edit 5 -> HTTP 400 Invalid Form Body", out.getvalue())
        self.assertNotIn("webhooks", out.getvalue())                             # the address never printed


class FeaturePages(unittest.TestCase):
    def test_one_page_per_direction_with_ledgers_trades_and_why(self):
        from hero import feature_pages as fp
        self.assertEqual([fp.family(x) for x in ("spy0dte-500", "spy0dte-old-plan-1000", "gap-plan-500", "earn-opt-plan-500",
                                                 "spy0dte-near-1000", "oneshot-500")],
                         ["spy0dte", "spy0dte", "gap", "earn", "spy0dte-near", "oneshot"])
        specs = [{"id": "spy0dte-500", "kind": "zdte", "start": 500, "name": "SPY 末日单", "offset": 0.003},
                 {"id": "spy0dte-1000", "kind": "zdte", "start": 1000, "name": "SPY 末日单", "offset": 0.003},
                 {"id": "spy0dte-old-plan-500", "kind": "zdte", "start": 500, "name": "旧规则（只演算）", "plan_only": True},
                 {"id": "gap-500", "kind": "gap", "start": 500, "name": "低开反弹；停开新仓", "stop_entries": True},
                 {"id": "sniper-500", "kind": "sniper", "start": 500, "name": "狙击", "stop_if_losing": {"after": 2}},
                 {"id": "oneshot-500", "kind": "oneshot", "start": 500, "name": "一把到（只演算）", "plan_only": True}]
        closed = {"tid": "t1", "sym": "SPY261020C00773000", "asset": "option", "qty": 4, "cost": 0.11, "paid": 44.0,
                  "opened": "2026-10-20 10:00", "closed": "2026-10-20 10:20", "proceeds": 132.0, "ret": 2.0,
                  "why": "顺势买看涨 773", "how": "3 倍止盈", "sell_cid": "sl-secret-cid"}
        held = {"tid": "t2", "sym": "SPY261021C00778000", "asset": "option", "qty": 2, "cost": 0.10, "paid": 20.0,
                "opened": "2026-10-21 10:00", "why": "又买"}
        lost = lambda tid: {"tid": tid, "sym": "CLF261023C00014500", "asset": "option", "qty": 1, "cost": 1.0, "paid": 100.0,
                            "opened": "2026-10-1" + tid[-1] + " 09:30", "closed": "2026-10-1" + tid[-1] + " 15:00",
                            "proceeds": 10.0, "ret": -0.9}
        live = {"sleeves": {"spy0dte-500": {"start": 500, "cash": 568.0, "round": 1, "open": [held], "closed": [closed]},
                            "gap-500": {"start": 500, "cash": 500, "open": [], "closed": []},
                            "sniper-500": {"start": 500, "cash": 320, "open": [], "closed": [lost("s5"), lost("s6")]}}}
        plan = {"sleeves": {"spy0dte-old-plan-500": {"start": 500, "cash": 450.0, "open": [],
                                                     "closed": [dict(closed, sim=True, proceeds=-0.0, ret=-1.0)]}}}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for sub in ("config", "journal-s500", "research"):
                (root / sub).mkdir()
            (root / "config" / "s500.json").write_text(json.dumps({"sleeves": {"list": specs, "fraction": 0.5, "zero_line": 0.1}}))
            j = root / "journal-s500"
            (j / "sleeves.json").write_text(json.dumps(live))
            (j / "sleeves_plan.json").write_text(json.dumps(plan))
            (j / "snapshot.json").write_text(json.dumps({"ts": "2026-10-21T19:30:00+00:00", "positions": [
                {"symbol": "SPY261021C00778000", "current_price": "0.30"}]}))
            (j / "trades.jsonl").write_text("\n".join(json.dumps(e) for e in [
                {"kind": "sleeve_skip", "sleeve": "spy0dte-500", "ts": "2026-10-21T14:00:00+00:00", "why": "离开盘不到 0.5%，不做"},
                {"kind": "sleeve_plan", "dry_run": True, "sleeve": "oneshot-500", "ts": "2026-10-21T14:00:00+00:00",
                 "why": "oneshot-500（演算）：QQQ 看涨 731"},
                {"kind": "order", "symbol": "SPY", "ts": "2026-10-21T14:00:00+00:00"}]) + "\n")
            (root / "research" / "2026-10-21-plan-results.json").write_text(json.dumps({"rows": [
                {"day": "2026-10-14", "at": "10:00", "sleeve": "oneshot-500", "sym": "QQQ261014C00700000", "qty": 10,
                 "paid": 500.0, "got": 0.0, "pnl": -500.0, "ret": -1.0, "how": "到期作废", "src": "backfill"},
                {"day": "2026-10-15", "at": "10:00", "sleeve": "oneshot-500", "sym": "QQQ261015C00700000", "qty": 10,
                 "paid": 500.0, "got": 5000.0, "pnl": 4500.0, "ret": 9.0, "how": "15:50 卖", "src": "backfill"},
                {"day": "2026-10-21", "sleeve": "oneshot-500", "sym": "X", "src": "engine"}],
                "ledgers": {"oneshot-500": {"n": 2, "pnl": -463.0, "cash": 500.0, "zeros": 1, "heroes": 0, "topups": 463.0, "skipped": 0}}}))
            data = fp.collect(root)
            fam = data["families"]
            self.assertEqual(set(fam), {"spy0dte", "gap", "sniper", "oneshot"})
            spy = fam["spy0dte"]
            self.assertEqual([r["id"] for r in spy["ledgers"]], ["spy0dte-500", "spy0dte-1000", "spy0dte-old-plan-500"])
            l500 = spy["ledgers"][0]
            self.assertAlmostEqual(l500["now"], 60.0)                     # 2 contracts x $0.30 x 100
            self.assertAlmostEqual(l500["value"], 628.0)
            self.assertEqual((l500["realized"], l500["trades"], l500["wins"], l500["open"]), (88.0, 1, 1, 1))
            self.assertEqual(spy["ledgers"][1]["value"], 1000)             # no ledger yet: its starting state
            self.assertEqual(spy["ledgers"][2]["realized"], -44.0)         # plan twin: only sim trades
            self.assertEqual((spy["status"], fam["gap"]["status"], fam["oneshot"]["status"]),
                             ("实盘", "实盘已停开新仓", "只演算（不下单）"))
            self.assertEqual(fam["sniper"]["tone"], "stopped")             # 2 finished, net -$180
            self.assertEqual(spy["curve"]["spy0dte-500"], [("2026-10-20", 88.0)])
            self.assertEqual([e["why"] for e in spy["events"]], ["离开盘不到 0.5%，不做"])
            self.assertEqual(len(fam["oneshot"]["backfill"]), 2)            # engine rows are not backfill
            paths = fp.write(root / "site" / "f", root)
            names = sorted(p.name for p in paths)
            self.assertEqual(names, ["gap.html", "index.html", "oneshot.html", "sniper.html", "spy0dte.html"])
            index = (root / "site" / "f" / "index.html").read_text()
            page = (root / "site" / "f" / "spy0dte.html").read_text()
            one = (root / "site" / "f" / "oneshot.html").read_text()
        self.assertIn('href="spy0dte.html"', index)
        self.assertIn("2 笔赚 1", index)                                    # backfill as counts, never a summed $
        self.assertIn("按账本", index)                                       # ...and the ledger played in order
        self.assertIn("-$463</span>（归零 1）", index)
        self.assertIn("SPY 10/20 773C", page)
        self.assertIn("顺势买看涨 773", page)
        self.assertIn("持有中", page)
        self.assertIn("离开盘不到 0.5%，不做", page)
        self.assertIn('href="../s500.html"', page)
        self.assertNotIn("sl-secret-cid", page)                            # client order ids stay out of the page
        self.assertIn("中位收益", one)
        self.assertIn("归零 1 次", one)
        self.assertIn("QQQ 看涨 731", one)

    def test_every_round_counts_and_the_ledgers_reconcile_with_the_account(self):
        # 11-09 (owner: 「为什么别人看你多账本只有 46000」): a ledger that reached $10,000 handed $9,500 back to the pool
        # and restarted, another went to zero and was refilled; "this round" shows neither, and the ledgers sum to far
        # less than the account. Every round is counted, and the note says where the rest of the account is.
        from hero import feature_pages as fp
        specs = [{"id": "spy0dte-near-500", "kind": "zdte", "start": 500, "name": "SPY 末日单，离现价 0.3%"},
                 {"id": "spy0dte-near-1000", "kind": "zdte", "start": 1000, "name": "SPY 末日单，离现价 0.3%"},
                 {"id": "gap-500", "kind": "gap", "start": 500, "name": "低开反弹"}]
        win = {"tid": "w", "sym": "SPY261105P00757000", "asset": "option", "qty": 10, "cost": 0.5, "paid": 500.0,
               "opened": "2026-11-05 09:40", "closed": "2026-11-05 15:30", "proceeds": 10000.0, "ret": 19.0}
        loss = {"tid": "l", "sym": "SPY261104C00771000", "asset": "option", "qty": 4, "cost": 1.2, "paid": 480.0,
                "opened": "2026-11-04 10:00", "closed": "2026-11-04 15:30", "proceeds": 0.0, "ret": -1.0}
        held = {"tid": "h", "sym": "AMD261109C00490000", "asset": "option", "qty": 1, "cost": 4.0, "paid": 400.0,
                "opened": "2026-11-09 09:30", "why": "开盘狙击"}
        book = {"topups": -9020.0, "sleeves": {
            "spy0dte-near-1000": {"start": 1000, "cash": 600.0, "round": 2, "heroes": 1, "zeros": 0, "open": [held],
                                  "closed": [win], "rounds": [{"round": 1, "end": "hero", "cash": 10500.0}]},
            "spy0dte-near-500": {"start": 500, "cash": 500.0, "round": 2, "heroes": 0, "zeros": 1, "open": [],
                                 "closed": [loss], "rounds": [{"round": 1, "end": "zero", "cash": 20.0}]},
            "gap-500": {"start": 500, "cash": 500.0, "round": 1, "heroes": 0, "zeros": 0, "open": [], "closed": []}}}
        snap = {"ts": "2026-11-09T21:00:00+00:00", "account": {"equity": "11750", "cash": "11150"},
                "positions": [{"symbol": "AMD261109C00490000", "current_price": "6.00"}]}
        rec = fp.reconcile(book, snap, 2500.0)
        self.assertEqual((rec["n"], rec["start"], rec["cash"], rec["cost"], rec["at_cost"]), (3, 2000.0, 1600.0, 400.0, 2000.0))
        self.assertEqual((rec["market"], rec["equity"], rec["pool"]), (600.0, 11750.0, 9550.0))   # 1,600 + 600 + 9,550 = 11,750
        self.assertEqual((rec["unassigned"], rec["back"], rec["heroes"], rec["refills"], rec["zeros"], rec["other"]),
                         (500.0, 9500.0, 1, 480.0, 1, 30.0))                                      # 500 + 9,500 - 480 + 30 = 9,550
        self.assertEqual(rec["life"], {"spy0dte-near-1000": 9700.0, "spy0dte-near-500": -480.0, "gap-500": 0.0})
        self.assertEqual(rec["life_total"], 9220.0)
        for words in ("各个账本加起来不是账户净值", "3 个账本合计 $2,000", "账户净值 $11,750", "公共资金 $9,550",
                      "1 次做到 $10,000 的账本交回的 $9,500", "1 次归零的账本重开的 $480", "历轮累计（归零、成功重开之前的轮次也算）+$9,220"):
            self.assertIn(words, rec["html"])
        self.assertIsNone(fp.reconcile(book, {"account": {}}, 2500.0))        # no broker figures: nothing to reconcile
        self.assertIsNone(fp.reconcile({"sleeves": {}}, snap, 2500.0))
        self.assertIsNone(fp.reconcile(book, snap, None)["other"])              # no equity history: the pool is not split
        # once Book.save has trimmed the sold tickets, the finished rounds' end cash stands in for them
        trimmed = fp.ledger_row({"id": "x-1000"}, {"start": 1000, "cash": 600.0, "round": 2, "keep": 1, "open": [],
                                                   "closed": [dict(loss, paid=400.0)],
                                                   "rounds": [{"round": 1, "end": "hero", "cash": 10500.0}]}, False, {})
        self.assertEqual((trimmed["realized"], trimmed["life"], trimmed["restarted"]), (-400.0, 9100.0, True))
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for sub in ("config", "journal-s500", "research"):
                (root / sub).mkdir()
            (root / "config" / "s500.json").write_text(json.dumps({"sleeves": {"list": specs, "fraction": 0.5, "zero_line": 0.1,
                                                                                "target": 10000}}))
            j = root / "journal-s500"
            (j / "sleeves.json").write_text(json.dumps(book))
            (j / "snapshot.json").write_text(json.dumps(snap))
            (j / "equity.csv").write_text("date,equity,cash,generation,benchmark,as_of\n2026-10-08,2500.00,2500.00,0,600.00\n"
                                          "2026-11-09,11750.00,11150.00,0,750.00\n")
            data = fp.collect(root)
            near, gap = data["families"]["spy0dte-near"], data["families"]["gap"]
            self.assertEqual((near["live_pl"], near["live_life"]), (200.0, 9220.0))   # this round +$200, every round +$9,220
            self.assertIsNone(gap["live_life"])                                       # never restarted: one number is enough
            self.assertEqual(data["reconcile"]["pool"], 9550.0)
            fp.write(root / "site" / "f", root)
            index = (root / "site" / "f" / "index.html").read_text()
            page = (root / "site" / "f" / "spy0dte-near.html").read_text()
        self.assertIn("账本和账户净值", index)
        self.assertIn("公共资金 $9,550", index)
        self.assertIn('<span>历轮累计</span><span class="up">+$9,220</span>', index)
        self.assertEqual(index.count("<span>历轮累计</span>"), 1)                      # only on the restarted direction's card
        self.assertIn("历轮累计", page)
        self.assertIn('<span class="up">+$9,700.00</span>', page)
        self.assertIn('<span class="down">-$480.00</span>', page)


class EarningsPage(unittest.TestCase):
    def test_calendar_forecast_and_holdings(self):
        from hero import earnings_page as ep
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for sub in ("data", "journal", "journal-s500", "research/earnings-forecast"):
                (root / sub).mkdir(parents=True)
            (root / "data" / "earnings.json").write_text(json.dumps({"fetched_at": "2026-10-19T09:00", "reports": {
                "META": [{"date": "2026-10-21", "time": "post-market", "confirmed": True}],
                "GE": [{"date": "2026-10-20", "time": "pre-market", "disputed": True}],
                "AMZN": [{"date": "2026-10-29", "time": "unknown"}], "OLD": [{"date": "2026-10-01", "time": "post-market"}],
                "FAR": [{"date": "2026-12-20", "time": "post-market"}]}}))
            (root / "journal" / "snapshot.json").write_text(json.dumps({"positions": [{"symbol": "META"}]}))
            (root / "journal-s500" / "snapshot.json").write_text(json.dumps({"positions": [{"symbol": "GE261023C00320000"}]}))
            fc = root / "research" / "earnings-forecast"
            (fc / "2026-10-19.json").write_text(json.dumps({"date": "2026-10-19", "reports": [
                {"symbol": "GE", "time": "pre-market", "report_date": "2026-10-20", "reaction_day": "2026-10-20", "spot": 313.2,
                 "implied_move": 0.06, "weekly": True, "prior_avg_abs": 0.053, "p_big": 0.4,
                 "result": {"gap": 0.03, "gap_pre": -0.01, "move": -0.02, "big": False, "up": False}},
                {"symbol": "CBSH", "time": "pre-market", "report_date": "2026-10-20", "reaction_day": "2026-10-20", "spot": 55.2,
                 "implied_move": None, "weekly": False, "prior_avg_abs": None, "p_big": 0.4}]}))
            (fc / "2026-10-19.judgment.json").write_text(json.dumps({"date": "2026-10-19", "calls": [
                {"symbol": "GE", "direction": "up", "big": False, "confidence": 0.5}]}))
            (fc / "scorecard.md").write_text("# 记分卡\n\n| 组 | 次数 |\n|---|---|\n| 全部 | 1 |\n")
            data = ep.collect(root, date(2026, 10, 19))
            self.assertEqual(data["hold"], {"META": ["主账户"], "GE": ["多账本"]})
            self.assertEqual([r["date"] for r in data["pool"]], ["2026-10-20", "2026-10-21", "2026-10-29"])
            page = ep.render(data)
        self.assertIn("META✓★", page)                                  # confirmed and held
        self.assertIn("GE⚠★", page)
        self.assertIn("10-20 周二", page)
        self.assertIn("涨 · 超过定价不会 · 信心 0.50", page)
        self.assertIn("开盘 -1.0% · 收盘 -2.0% · 方向错", page)       # judged at the open against the price before
        self.assertNotIn("—（月）", page)
        self.assertIn("<td>全部</td>", page)
        self.assertIn("还没有写好的研究页", page)                     # no watch-list files here: the block says so

    def test_the_watch_list_block_names_who_gets_a_judgment_and_links_each_page(self):
        from hero import earnings_page as ep
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for sub in ("data", "journal", "journal-s500", "research/earnings-forecast/deep"):
                (root / sub).mkdir(parents=True)
            (root / "data" / "universe.json").write_text(json.dumps({"stocks": ["HD", "TJX", "NVDA"]}))
            (root / "journal" / "snapshot.json").write_text(json.dumps({"positions": [{"symbol": "NVDA261120C00180000"}]}))
            fc = root / "research" / "earnings-forecast"
            (fc / "extra_watch.json").write_text(json.dumps({"symbols": ["DIS", "BRK.B"]}))
            (fc / "companies.json").write_text(json.dumps({"DIS": {"bar": "门槛：2027 财年 <增速> ≥ 12%"}, "HD": {}}))
            for name in ("README.md", "DIS-2026-11-17.md", "HD-2026-11-17.md", "NVDA-2026-11-17.md", "CSCO-2026-11-12.md",
                         "OLD-2026-10-01.md"):
                (fc / "deep" / name).write_text("# x\n")
            data = ep.collect(root, date(2026, 11, 16))
            w = data["watch"]
            self.assertEqual((w["pool_n"], w["extra"]), (3, ["DIS", "BRK.B"]))
            self.assertEqual([(r["symbol"], r["date"]) for r in w["pages"]],
                             [("CSCO", "2026-11-12"), ("DIS", "2026-11-17"), ("HD", "2026-11-17"), ("NVDA", "2026-11-17")])
            page = ep.render(data)
        self.assertIn("关注名单（只给这些写判断）", page)
        self.assertIn("股票池 3 只", page)
        self.assertIn("BRK.B", page)
        self.assertIn("门槛：2027 财年 &lt;增速&gt; ≥ 12%", page)        # the bar, escaped
        self.assertIn("<b>NVDA</b>★", page)                           # held through an option
        self.assertIn("research/earnings-forecast/deep/DIS-2026-11-17.md", page)
        self.assertIn("还没写", page)                                 # HD has a page but no bar yet
        self.assertLess(page.index("接下来要发的"), page.index("最近发过的"))
        self.assertLess(page.index("最近发过的"), page.index("CSCO"))
        self.assertNotIn("OLD", page)                                 # more than ten days back


class ResearchSniperFactors(unittest.TestCase):
    def test_breakout_compares_the_open_on_the_split_adjusted_scale(self):
        from hero.research_sniper_factors2 import tag
        st = {"swing20": 0.02, "swing120": 0.02, "adv20": 1e6, "ma50": 95.0, "hi20": 104.0, "lo20": 90.0,
              "prev_close": 100.0, "prev_day": "2024-03-04"}
        # a 10:1 split comes later: the raw minute open is ten times the adjusted daily scale
        mins = {"09:30": {"o": 970.0, "c": 975.0, "v": 1000}, "09:34": {"o": 975.0, "c": 980.0, "v": 1000}}
        row = {"und": "AAA", "day": "2024-03-05", "gap": -0.03, "kind": "C", "res": {}}
        self.assertFalse(tag(row, st, mins, [], None)["breakout"])                      # 97 adjusted, below the high
        self.assertTrue(tag(dict(row, gap=0.05), st, mins, [], None)["breakout"])       # 105 > 104
        self.assertTrue(tag(dict(row, gap=-0.12, kind="P"), st, mins, [], None)["breakout"])   # 88 < 90


class ResearchCpiOpex(unittest.TestCase):
    def test_expiry_is_the_third_friday_or_the_day_before_a_holiday(self):
        from hero.research_cpi_opex import expiries
        days = [d.isoformat() for d in (date(2025, 4, 1) + timedelta(days=k) for k in range(80))
                if d.weekday() < 5 and d.isoformat() not in ("2025-04-18", "2025-05-26", "2025-06-19")]
        self.assertEqual(expiries(days), ["2025-04-17", "2025-05-16"])        # Good Friday -> Thursday
        self.assertEqual(expiries(days + ["2025-06-20"]), ["2025-04-17", "2025-05-16", "2025-06-20"])
        # data ending 2025-06-18: June's expiry (the 20th) has not come, so no Thursday stands in for it
        self.assertNotIn("2025-06-18", expiries(days))

    def test_cpi_week_rows_and_groups(self):
        from hero import research_cpi_opex as co
        self.assertEqual(co.cpi_in_week("2024-02-16", ["2024-02-13", "2024-03-12"]), "2024-02-13")
        self.assertIsNone(co.cpi_in_week("2024-01-19", ["2024-01-11"]))           # the week before
        days = [d for d in (date(2024, 1, 1) + timedelta(days=k) for k in range(70)) if d.weekday() < 5]
        bars = {d.isoformat(): {"o": 100.0, "c": 100.0 + (-1 if d.isoformat() == "2024-02-16" else 0.5) * (k % 2),
                                "div": 0.0} for k, d in enumerate(days)}
        rows = co.rows_for(bars, ["2024-02-13", "2024-03-12"], "2024-03-10")
        g = co.groups(rows)
        self.assertEqual([r["day"] for r in g["CPI 周的到期日：全部"]], ["2024-02-16"])
        self.assertEqual([r["day"] for r in g["对照：其他到期日"]], ["2024-01-19"])   # March's expiry is past "today"
        self.assertAlmostEqual(co.binom_tail(8, 13, 0.5), sum(math.comb(13, j) for j in range(8, 14)) / 2 ** 13)
        self.assertEqual(co.binom_tail(0, 4000, 0.45), 1.0)


class ResearchZdteMinMove(unittest.TestCase):
    def test_run_records_the_move_and_groups_by_it(self):
        from unittest import mock
        from hero import research_zdte_minmove as mm

        def minute(day, hhmm, px):   # an ET minute on a 2026-10 day (EDT, UTC-4)
            h, m = map(int, hhmm.split(":"))
            return {"t": f"{day}T{h + 4:02d}:{m:02d}:00Z", "o": px, "h": px, "l": px, "c": px, "v": 100}

        class Client:
            def clock(self): return {"is_open": False}

            def stock_bars(self, syms, start, end, feed=None):
                out = {}
                for s, day, ten in (("NVDA", "2026-10-14", 99.88), ("NVDA", "2026-10-15", 101.0)):
                    if start[:10] <= day < end[:10] and s in syms:
                        out.setdefault(s, []).extend([minute(day, "09:30", 100.0), minute(day, "09:35", ten),
                                                      minute(day, "10:00", ten), minute(day, "15:30", ten)])
                return out

            def option_contracts(self, und, status, expiration_date_gte, **kw):
                return [{"symbol": f"{und}{expiration_date_gte}{t}{k}", "expiration_date": expiration_date_gte,
                         "strike_price": str(k), "type": t} for k in (97, 98, 99, 100, 101, 102, 103) for t in ("call", "put")]

            def option_bars(self, syms, start, end, timeframe=None):
                day = start[:10]
                path = [("09:35", 1.0), ("10:00", 1.0), ("10:30", 4.0), ("11:00", 2.0), ("15:30", 1.5)]
                return {s: [minute(day, t, px) for t, px in path] for s in syms}

        with mock.patch.object(mm, "START", "2026-10-01"), mock.patch.object(mm, "NAMES", ("NVDA",)), \
                mock.patch("time.sleep"):
            rep = mm.run(Client())
        got = {r["day"]: r for r in rep["rows"]}
        self.assertAlmostEqual(got["2026-10-14"]["move"]["10:00"], -0.0012, places=5)   # like 10-16: 0.12% below
        r = got["2026-10-14"]["res"]["10:00|0.006"]
        self.assertAlmostEqual(r["take3"], 2.0)
        self.assertAlmostEqual(r["take5_trail"], r["trail2"])          # 5x never came: all on the trail
        self.assertEqual(mm.with_take5({"take5": 4, "trail2": 1.0})["take5_trail"], 2.5)
        g = mm.groups(rep["rows"], "NVDA", "10:00", 0.006, "take3_trail")
        self.assertEqual(len(g["现行：每天都做"]), 2)
        self.assertEqual([d for d, _ in g["不到 0.5% 就不做"]], ["2026-10-15"])    # 1.0% up
        self.assertEqual([d for d, _ in g["　开盘到 10:00 走了 0.1%–0.2%"]], ["2026-10-14"])
        table, md = mm.report(rep)
        self.assertIn("NVDA 末日单", md)


class ResearchZdteCost(unittest.TestCase):
    def minute(self, day, hhmm, px):   # an ET minute on a 2026-10 day (EDT, UTC-4)
        h, m = map(int, hhmm.split(":"))
        return {"t": f"{day}T{h + 4:02d}:{m:02d}:00Z", "o": px, "h": px, "l": px, "c": px, "v": 100}

    def test_play_cost_prices_both_sides(self):
        from hero.research_0dte import et_minutes
        from hero.research_zdte_cost import play_cost
        day = "2026-10-20"
        # 10:00 at $0.50, up to $3.00 (6x), back to $1.20 (40% off the best), then $0.10 at 15:30.
        opt = et_minutes([self.minute(day, t, px) for t, px in
                          (("10:00", 0.5), ("10:20", 3.0), ("11:10", 1.7), ("11:12", 1.2), ("15:30", 0.1))])
        free = play_cost(opt, "10:00", 0.0, 0.0)
        self.assertAlmostEqual(free["take3"], 2.0)                    # 3x on the half
        self.assertAlmostEqual(free["take3_trail"], (2.0 + (1.7 / 0.5 - 1)) / 2)   # 1.70 <= 0.6 x 3.00
        self.assertAlmostEqual(free["hold"], 0.1 / 0.5 - 1)
        dear = play_cost(opt, "10:00", 0.10, 0.10)                    # in at 0.55, out 10% under
        self.assertAlmostEqual(dear["take3_trail"], (2.0 + (1.7 * 0.9 / 0.55 - 1)) / 2, places=4)
        self.assertLess(dear["take3_trail"], free["take3_trail"])
        cheap = et_minutes([self.minute(day, t, px) for t, px in (("10:00", 0.05), ("15:30", 0.05))])
        self.assertAlmostEqual(play_cost(cheap, "10:00", 0.10, 0.10)["hold"], 0.04 / 0.06 - 1, places=4)   # a cent each way

    def test_minutes_by_day_keeps_the_current_month(self):
        from hero.research_0dte_names import minutes_by_day
        minute = self.minute

        class Client:     # like SIP: a request that runs past "now" (10-20) is refused
            def stock_bars(self, syms, start, end, feed=None):
                if end[:10] > "2026-10-20":
                    raise RuntimeError("subscription does not permit querying recent SIP data")
                return {"SPY": [minute(d, "10:00", 1.0) for d in ("2026-09-30", "2026-10-19") if start[:10] <= d < end[:10]]}

        got = minutes_by_day(Client(), "SPY", "2026-09-01", "2026-10-19")
        self.assertEqual(sorted(got), ["2026-09-30", "2026-10-19"])

    def test_run_and_report_with_live_trades(self):
        import tempfile
        from unittest import mock
        from hero import research_zdte_cost as zc
        minute = self.minute

        class Client:
            def stock_bars(self, syms, start, end, feed=None):
                day = "2026-10-16"
                if not (start[:10] <= day < end[:10]):
                    return {}
                return {"SPY": [minute(day, "09:30", 765.67), minute(day, "10:00", 767.58), minute(day, "15:30", 769.0)]}

            def option_contracts(self, und, status, expiration_date_gte, **kw):
                return [{"symbol": f"SPY{k}{t[0].upper()}", "expiration_date": expiration_date_gte, "strike_price": str(k), "type": t}
                        for k in range(760, 776) for t in ("call", "put")]

            def option_bars(self, syms, start, end, timeframe=None):
                path = [("10:00", 0.5), ("10:20", 1.6), ("11:00", 0.9), ("15:30", 0.2)]
                return {s: [minute(start[:10], t, px) for t, px in path] for s in syms}

        with mock.patch.object(zc, "START", "2026-10-01"), mock.patch("time.sleep"):
            rep = zc.run(Client())
        self.assertEqual(len(rep["rows"]), 1)
        r = rep["rows"][0]
        self.assertEqual(r["kind"], "C")
        self.assertEqual(r["syms"][0.003], "SPY770C")                 # first strike 0.3% above 767.58
        self.assertEqual(r["syms"][0.006], "SPY773C")
        self.assertEqual(set(r["res"]["0.003"]), {"0.1/0.1", "0.05/0.05", "0/0.1", "0/0"})
        g = zc.groups(rep["rows"], 0.003, "0/0")
        self.assertEqual(len(g["10:00 离开盘 0.2%–0.3%"]), 1)
        self.assertEqual(len(g["不到 0.5% 就不做"]), 0)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "journal-s500").mkdir()
            (Path(d) / "journal-s500" / "sleeves.json").write_text(json.dumps({"sleeves": {"spy0dte-near-1000": {"closed": [
                {"kind": "zdte", "opened": "2026-10-16 10:00", "paid": 260.0, "ret": 2.0},
                {"kind": "zdte", "opened": "2026-10-16 10:00", "paid": 260.0, "ret": 1.38}]}}}))
            self.assertAlmostEqual(zc.live_trades(Path(d), "spy0dte-near-1000")["2026-10-16"], 1.69)
            table, md = zc.report(json.loads(json.dumps(rep)), Path(d))
        self.assertIn("SPY 末日单 0.3%", md)
        self.assertIn("| 2026-10-16 | +0.25% | SPY770C | +169% |", md)

    def test_lines_light_is_yesterdays_close_under_the_average_of_the_last_twenty(self):
        from hero import research_zdte_lines as zl
        closes = {f"2026-10-{d:02d}": 100.0 for d in range(1, 21)}
        closes["2026-10-20"] = 99.0                                   # the 20th close dips: average 99.95
        closes["2026-10-21"], closes["2026-10-22"] = 101.0, 100.0     # then back above
        lit = zl.lights(closes)
        self.assertEqual(sorted(lit), ["2026-10-21", "2026-10-22"])   # the first twenty days have no average yet
        self.assertTrue(lit["2026-10-21"])                            # 99.00 under 99.95
        self.assertFalse(lit["2026-10-22"])                           # 101.00 above 100.00; the day's own close never counts
        self.assertEqual(zl.rounds([2.5, 2.5, -0.95, 9.0]), (2, 1))   # 1000 -> 12,250 hero; 3500 -> 175... then 10x
        self.assertEqual(zl.cost_per_hero([2.5, 2.5, -0.95, 9.0]), 1500.0)
        self.assertIsNone(zl.cost_per_hero([-0.5, 0.1]))

    def test_lines_verdict_needs_the_gap_in_both_halves_and_without_the_three_best_days(self):
        from hero import research_zdte_lines as zl
        days = [f"2026-{m:02d}-{d:02d}" for m in (1, 2, 3, 4, 5, 6) for d in range(1, 29)]   # 168 days
        on = [(d, 0.30) for d in days[::2]]                           # 84 signal days, steadily better
        off = [(d, -0.10) for d in days[1::2]]
        v = zl.verdict(on, off)
        self.assertTrue(v["pass"])
        self.assertAlmostEqual(v["diff"], 0.40)
        self.assertEqual((v["on_n"], v["off_n"]), (84, 84))
        late = [(d, (0.90 if d < "2026-04" else -0.30)) for d, _ in on]   # all of it in the first half: +0.40 on average still
        v = zl.verdict(late, off)
        self.assertAlmostEqual(v["diff"], 0.40)
        self.assertLess(v["halves"][1], 0)
        self.assertFalse(v["pass"])
        three = [(d, 12.0 if i < 3 else -0.12) for i, (d, _) in enumerate(on)]    # three days carry it
        v = zl.verdict(three, off)
        self.assertGreater(v["diff"], 0.15)
        self.assertLess(v["minus3"], 0)
        self.assertFalse(v["pass"])
        self.assertFalse(zl.verdict(on[:40], off)["pass"])            # under 60 signal days
        self.assertIsNone(zl.verdict([], off))

    def test_lines_run_and_report_on_another_index(self):
        from unittest import mock
        from hero import research_zdte_lines as zl
        minute = self.minute
        days = [f"2026-09-{d:02d}" for d in range(1, 31)] + ["2026-10-16"]

        class Client:
            def stock_bars(self, syms, start, end, feed=None):
                out = []
                for i, day in enumerate(days):
                    if start[:10] <= day < end[:10]:
                        last = 600.0 if day < "2026-09-30" else 590.0          # the last September close drops under the average
                        out += [minute(day, "09:30", 600.0), minute(day, "10:00", 596.0), minute(day, "15:30", 595.0),
                                minute(day, "15:59", last)]
                return {syms[0]: out}

            def option_contracts(self, und, status, expiration_date_gte, **kw):
                return [{"symbol": f"{und}{k}{t[0].upper()}", "expiration_date": expiration_date_gte, "strike_price": str(k), "type": t}
                        for k in range(585, 610) for t in ("call", "put")]

            def option_bars(self, syms, start, end, timeframe=None):
                return {s: [minute(start[:10], t, px) for t, px in (("10:00", 0.5), ("10:20", 1.6), ("11:00", 0.9), ("15:30", 0.2))]
                        for s in syms}

        with mock.patch.object(zl, "START", "2026-10-01"), mock.patch.object(zl, "LEAD", "2026-09-01"), mock.patch("time.sleep"):
            rep = zl.run(Client(), unds=("QQQ",))
        self.assertEqual(len(rep["rows"]), 1)
        r = rep["rows"][0]
        self.assertEqual((r["und"], r["day"], r["kind"], r["sym"], r["dte"]), ("QQQ", "2026-10-16", "P", "QQQ594P", 0))   # 596 x 0.997
        self.assertTrue(r["lit"])                                      # 590 under the twenty-day average
        self.assertAlmostEqual(r["move"], 596 / 600 - 1, places=5)     # -0.67%: past the half percent
        self.assertEqual(set(r["res"]), {"0.05/0.05", "0/0"})
        on, off = zl.split(rep["rows"], "QQQ", "moved", "0/0")
        self.assertEqual((len(on), len(off)), (1, 0))
        table, md = zl.report(rep)
        self.assertIn("## QQQ", md)
        self.assertIn("0 条线过了 0 条", md)                             # one day: nothing to compare

    def test_times_takes_the_first_later_look_only_on_days_ten_oclock_sat_out(self):
        from unittest import mock
        from hero import research_zdte_times as zt
        minute = self.minute

        class Client:   # 10-16: flat at 10:00, down 0.8% by 10:30 and further by 11:00; 10-19: already down 0.7% at 10:00
            def stock_bars(self, syms, start, end, feed=None):
                paths = {"2026-10-16": (("09:30", 600.0), ("09:45", 600.3), ("10:00", 600.6), ("10:30", 595.2), ("11:00", 594.0),
                                        ("12:00", 593.0), ("15:30", 592.0)),
                         "2026-10-19": (("09:30", 600.0), ("09:45", 598.0), ("10:00", 595.8), ("10:30", 595.0), ("11:00", 594.0),
                                        ("12:00", 594.5), ("15:30", 596.0))}
                return {"SPY": [minute(d, t, px) for d, p in paths.items() if start[:10] <= d < end[:10] for t, px in p]}

            def option_contracts(self, und, status, expiration_date_gte, **kw):
                return [{"symbol": f"SPY{k}{t[0].upper()}", "expiration_date": expiration_date_gte, "strike_price": str(k), "type": t}
                        for k in range(585, 610) for t in ("call", "put")]

            def option_bars(self, syms, start, end, timeframe=None):
                path = [("09:45", 1.0), ("10:00", 1.0), ("10:30", 1.0), ("11:00", 1.5), ("12:00", 2.0), ("15:30", 2.5)]
                return {s: [minute(start[:10], t, px) for t, px in path] for s in syms}

        with mock.patch.object(zt, "START", "2026-10-01"), mock.patch("time.sleep"):
            rep = zt.run(Client())
        by = {(r["day"], r["t"]): r for r in rep["rows"]}
        self.assertEqual(len(rep["rows"]), 10)                         # two days, five looks each
        self.assertEqual((by[("2026-10-16", "10:00")]["kind"], by[("2026-10-16", "10:00")]["sym"]), ("C", "SPY603C"))   # 600.6 x 1.003
        self.assertEqual((by[("2026-10-16", "10:30")]["kind"], by[("2026-10-16", "10:30")]["sym"]), ("P", "SPY593P"))   # 595.2 x 0.997
        got = zt.later_first(rep["rows"], "0/0")
        self.assertEqual([d for d, _ in got], ["2026-10-16"])          # 10-19 showed the move at 10:00 already: not a later day
        self.assertAlmostEqual(got[0][1], 2.5 / 1.0 - 1)               # bought at 10:30 for 1.00, never 3x, doubled without a 40% fall
        self.assertFalse(zt.later_verdict(got)["pass"])                # one day is not forty
        self.assertIsNone(zt.later_verdict([]))
        table, md = zt.report(rep)
        self.assertIn("10:00 没亮的日子，之后第一次亮", md)
        good = [(f"2026-{m:02d}-{d:02d}", 0.2) for m in (1, 2, 3) for d in range(1, 21)]      # sixty steady days pass
        self.assertTrue(zt.later_verdict(good)["pass"])
        self.assertFalse(zt.later_verdict([(d, 9.0 if i < 3 else -0.1) for i, (d, _) in enumerate(good)])["pass"])   # three days carry it

    def test_flow_open_reads_the_put_share_against_the_underlyings_own_last_twenty_days(self):
        from hero import research_flow_open as fo
        days = [f"2026-09-{d:02d}" for d in range(1, 23)]
        rows = [{"day": d, "calls": 700, "puts": 300, "call_usd": 100.0, "put_usd": 100.0} for d in days]
        rows[20].update(puts=700, calls=300)                           # 70% puts against a usual 30%: more puts than usual
        rows[21].update(puts=100, calls=900, put_usd=300.0)            # by contracts more calls, by dollars more puts
        self.assertEqual(fo.flows(rows, "n"), {"2026-09-21": -1, "2026-09-22": 1})
        self.assertEqual(fo.flows(rows, "usd"), {"2026-09-22": -1})    # 09-21's dollars sit on the median: no reading
        self.assertEqual(fo.flows(rows[:20], "n"), {})                 # twenty days of its own first
        self.assertEqual(fo.utc("2026-10-16", "09:30"), "2026-10-16T13:30:00Z")
        self.assertEqual(fo.utc("2026-11-18", "09:30"), "2026-11-18T14:30:00Z")     # winter time

    def test_flow_open_direction_line_needs_the_hit_rate_both_halves_and_more_than_three_days(self):
        from hero import research_flow_open as fo
        days = [f"2026-{m:02d}-{d:02d}" for m in (1, 2, 3, 4, 5) for d in range(1, 21)]
        steady = [(d, 0.004 if i % 5 < 3 else -0.003) for i, d in enumerate(days)]          # right three days in five
        got = fo.direction(steady)
        self.assertTrue(got["pass"])
        self.assertAlmostEqual(got["hit"], 0.6)
        self.assertFalse(fo.direction([(d, 0.004 if i % 2 else -0.003) for i, d in enumerate(days)])["pass"])     # 50%: a coin
        early = [(d, (0.004 if i % 5 < 4 else -0.003) if i < 50 else (0.001 if i % 5 < 3 else -0.004)) for i, d in enumerate(days)]
        self.assertFalse(fo.direction(early)["pass"])                  # the second half loses
        self.assertFalse(fo.direction([(d, 0.5 if i < 3 else (0.0001 if i % 5 < 3 else -0.001)) for i, d in enumerate(days)])["pass"])
        self.assertFalse(fo.direction(steady[:50])["pass"])            # under sixty days
        self.assertIsNone(fo.direction([]))

    def test_flow_open_counts_only_the_first_half_hour_and_trades_the_ten_oclock_rule(self):
        from unittest import mock
        from hero import research_flow_open as fo
        minute = self.minute
        asked = []

        class Client:   # 10-16 (a Friday): down 0.7% at 10:00, 594 by 15:30
            def clock(self): return {"is_open": False}

            def stock_bars(self, syms, start, end, feed=None):
                path = (("09:30", 600.0), ("10:00", 595.8), ("15:30", 594.0))
                return {syms[0]: [minute("2026-10-16", t, px) for t, px in path if start[:10] <= "2026-10-16" < end[:10]]}

            def option_contracts(self, und, status, **kw):
                asked.append((status, kw["expiration_date_gte"], kw["expiration_date_lte"]))
                if status == "active":
                    return []
                return [{"symbol": f"SPY{exp[-2:]}{k}{t[0].upper()}", "expiration_date": exp, "strike_price": str(k), "type": t}
                        for exp in ("2026-10-14", "2026-10-16", "2026-10-19") for k in range(570, 631) for t in ("call", "put")]

            def option_bars(self, syms, start, end, timeframe=None):
                if len(syms) > 1:                                       # the half hour: three minutes a contract, one after 10:00
                    assert (start, end) == ("2026-10-16T13:30:00Z", "2026-10-16T14:00:00Z")
                    return {s: [dict(minute("2026-10-16", t, 2.0), v=(30 if s.endswith("P") else 10), vw=(1.0 if s.endswith("P") else 4.0))
                                for t in ("09:31", "09:59", "10:05")] for s in syms}
                return {s: [minute("2026-10-16", t, px) for t, px in (("10:00", 0.5), ("10:20", 1.6), ("11:00", 0.9), ("15:30", 0.2))]
                        for s in syms}

        with mock.patch.object(fo, "START", "2026-10-01"), mock.patch("time.sleep"):
            rep = fo.run(Client(), ("SPY",))
        self.assertEqual(asked, [("inactive", "2026-10-12", "2026-10-23"), ("active", "2026-10-12", "2026-10-23")])    # once a week
        self.assertEqual(len(rep["rows"]), 1)
        r = rep["rows"][0]
        self.assertEqual((r["und"], r["day"], r["dte"], r["kind"], r["sym"]), ("SPY", "2026-10-16", 0, "P", "SPY16594P"))   # 595.8 x 0.997
        # strikes 594..606 (1% of 600) of the 10-16 expiry: 13 calls and 13 puts, two counted minutes each
        self.assertEqual((r["calls"], r["puts"]), (13 * 2 * 10, 13 * 2 * 30))
        self.assertEqual((r["call_usd"], r["put_usd"]), (13 * 2 * 10 * 4.0 * 100, 13 * 2 * 30 * 1.0 * 100))
        self.assertAlmostEqual(r["ret"], 594 / 595.8 - 1, places=5)
        self.assertEqual(set(r["res"]), {"0.05/0.05", "0/0"})
        table, md = fo.report(rep)
        self.assertIn("## SPY", md)
        self.assertIn("0 条线过了 0 条", md)                             # one day has no twenty days behind it
        # twenty-five more days: the last five trade more puts than usual and fall, the option trade wins on those days
        rows = [dict(r, day=f"2026-09-{d:02d}", calls=700, puts=300, move=-0.007, ret=0.002, res={"0/0": -0.5, "0.05/0.05": -0.6})
                for d in range(1, 21)]
        rows += [dict(r, day=f"2026-10-{d:02d}", calls=300, puts=700, move=-0.007, ret=-0.004, res={"0/0": 1.0, "0.05/0.05": 0.8})
                 for d in range(1, 4)]
        rows += [dict(r, day=f"2026-10-{d:02d}", calls=900, puts=100, move=-0.007, ret=-0.004, res={"0/0": -0.5, "0.05/0.05": -0.6})
                 for d in range(5, 7)]
        got = fo.lines(rows, "SPY")["n"]
        self.assertEqual(got["dir"]["n"], 5)
        self.assertAlmostEqual(got["dir"]["hit"], 3 / 5)               # short on the three put days (right), long on the two call days
        self.assertAlmostEqual(got["price"]["hit"], 1.0)               # going with the price (short) was right all five days
        self.assertAlmostEqual(got["agree"], 3 / 5)
        v = got["trade"]["0/0"]
        self.assertEqual((v["on_n"], v["off_n"]), (3, 2))
        self.assertAlmostEqual(v["diff"], 1.0 - -0.5)
        self.assertFalse(v["pass"])                                    # three days are not sixty
        from hero import research_flow_open_mag7 as m7
        self.assertEqual(len(m7.MAG7), 7)

    def weekdays(self, start, n):
        from datetime import date, timedelta
        out, d = [], date.fromisoformat(start)
        while len(out) < n:
            if d.weekday() < 5:
                out.append(d.isoformat())
            d += timedelta(days=1)
        return out

    def test_flow_daily_marks_a_surge_against_the_stocks_own_last_twenty_days(self):
        from unittest import mock
        from hero import research_flow_daily as fd
        days = self.weekdays("2026-08-03", 27)
        adj = [100.0] * 27
        vol = {d: {"call": 100.0, "put": 100.0} for d in days}
        vol[days[22]]["put"] = 400.0                                   # four times the usual, the stock up 1%: the quiet kind too
        adj[22] = 101.0
        vol[days[23]]["put"] = 400.0                                   # the average is now 115: 400 is still a surge; the stock fell 5%
        adj[23] = 95.95
        vol[days[24]]["call"] = 300.0                                  # calls at three times, a 20-day closing high
        adj[24] = 102.0
        vol[days[25]]["call"] = 400.0                                  # calls again (the average is 110), under the high
        adj[25] = 101.0
        vol[days[26]]["put"] = 250.0                                   # under three times the average
        with mock.patch.object(fd, "START", days[0]):
            got = fd.events(days, adj, vol)
        self.assertEqual(sorted(got), list(range(20, 27)))             # the first twenty days only fill the window
        self.assertEqual(got[22], {"put_surge", "put_surge_flat"})
        self.assertEqual(got[23], {"put_surge"})
        self.assertEqual(got[24], {"call_surge_break"})
        self.assertEqual(got[25], {"call_surge_quiet"})
        self.assertEqual(got[26], set())
        with mock.patch.object(fd, "START", days[3]):                  # three days of the window fall before the data starts
            self.assertEqual(min(fd.events(days, adj, vol)), 23)

    def test_flow_daily_line_compares_signal_days_with_the_other_days_in_the_expected_direction(self):
        from hero import research_flow_daily as fd
        days = self.weekdays("2026-01-05", 200)
        row = lambda d, sig, f5: {"sym": "AAA", "day": d, "sig": sig, "fwd": {"1": f5 / 5, "5": f5}}
        rows = [row(d, ["put_surge"] if i % 2 == 0 else [], -0.01 if i % 2 == 0 else 0.0) for i, d in enumerate(days)]
        got = fd.line(rows, "put_surge", 5)                            # the stock lags SPY by 1% after a put surge: as expected
        self.assertEqual((got["n"], got["off_n"], got["stocks"]), (100, 100, 1))
        self.assertAlmostEqual(got["on"], 0.01)                        # signed the way the believers expect
        self.assertAlmostEqual(got["diff"], 0.01)
        self.assertEqual((got["hit_on"], got["hit_off"]), (1.0, 0.0))
        self.assertTrue(got["pass"])
        self.assertTrue(fd.line(rows, "put_surge", 1)["pass"])         # 0.2% in one day, just at the line
        self.assertFalse(fd.line(rows[:150], "put_surge", 5)["pass"])  # 75 signal days are not 100
        late = [row(r["day"], r["sig"], (0.03 if i < 100 else -0.05) if r["sig"] else 0.0) for i, r in enumerate(rows)]
        self.assertFalse(fd.line(late, "put_surge", 5)["pass"])        # the first half goes the other way
        self.assertFalse(fd.line([row(r["day"], r["sig"], -0.004 if r["sig"] else 0.0) for r in rows], "put_surge", 5)["pass"])   # 0.4% < 0.5%
        self.assertIsNone(fd.line(rows, "call_surge_quiet", 5))        # no such days
        mixed = ([row(d, ["put_surge"], -0.01) for d in days[:10]] + [row(d, ["call_surge_quiet"], -0.008) for d in days[10:20]]
                 + [row(d, ["put_surge", "call_surge_break"], 0.5) for d in days[20:22]] + [row(d, [], 0.005) for d in days[22:40]])
        got = fd.puts_vs_calls(mixed, 5)                               # both kinds of busy day lag the quiet days; the side adds 0.2%
        self.assertEqual((got["put_n"], got["call_n"]), (10, 10))      # days when both surged are left out
        self.assertAlmostEqual(got["put"], -0.01)
        self.assertAlmostEqual(got["quiet"], 0.005)
        self.assertAlmostEqual(got["gap"], 0.002)
        self.assertIsNone(fd.puts_vs_calls(rows, 5))                   # no call days to compare with
        calls = [row(d, ["call_surge_quiet"] if i % 2 == 0 else [], -0.01 if i % 2 == 0 else 0.0) for i, d in enumerate(days)]
        self.assertFalse(fd.line(calls, "call_surge_quiet", 5)["pass"])     # calls surged and the stock lagged: the wrong way

    def test_flow_daily_counts_near_dated_contracts_and_drops_a_stock_with_a_hole(self):
        from unittest import mock
        from hero import research_flow_daily as fd
        days = self.weekdays("2026-08-03", 60)                         # August to late October
        asked = []

        class Client:
            def clock(self): return {"is_open": False}

            def daily_bars(self, symbols, start, adjustment="all", feed="iex"):
                return {s: [{"t": f"{d}T04:00:00Z", "c": 50.0 if s == "SPY" else 100.0} for d in days] for s in symbols}

            def option_contracts(self, und, status, **kw):
                asked.append((und, status, kw["expiration_date_gte"], kw["strike_price_gte"], kw["strike_price_lte"]))
                if status == "active":
                    return []
                m0 = kw["expiration_date_gte"]
                odd = [{"symbol": f"1{und}260820P00100000", "expiration_date": m0[:8] + "20", "strike_price": "100", "type": "put"},
                       {"symbol": f"{und}1260820P00100000", "expiration_date": m0[:8] + "20", "strike_price": "100", "type": "put"}]
                return odd + [{"symbol": f"{und}{exp[2:4]}{exp[5:7]}{exp[8:]}{t[0].upper()}{k * 1000:08d}", "expiration_date": exp,
                               "strike_price": str(k), "type": t}
                              for k in (95, 105, 115) for t in ("call", "put")  # 115 is listed but 15% away: never counted
                              for exp in (m0[:8] + "20", "2027-01-15")]         # one near expiry, one far

            def option_bars(self, syms, start, end, timeframe="1Day"):
                assert not [s for s in syms if s[0] == "1" or s[3] == "1"], syms      # the odd symbols are never asked for
                if syms[0].startswith("BAD") and start.startswith("2026-10"):
                    raise RuntimeError("429")
                if syms[0].startswith("LATE") and start.startswith("2026-10"):      # the newest month of the 10-24 run below
                    raise RuntimeError("403")
                assert start.endswith("T00:00:00Z") and end.endswith("T23:59:59Z"), (start, end)   # never a bare date
                mine = [d for d in days if start[:10] <= d <= end[:10]]
                surge = lambda s, d: 40 if (s[9] == "P" and s[3:9] == "261020" and d == days[45]) else 10
                return {s: [{"t": f"{d}T04:00:00Z", "c": 1.0, "v": surge(s, d)} for d in mine] for s in syms}

        ticks = iter([0, 1, 2, 10 ** 6])                                # the third stock starts after the budget is gone
        with mock.patch.object(fd, "START", "2026-08-01"), mock.patch.object(fd, "LEAD", "2026-08-01"), mock.patch("time.sleep"):
            rep = fd.run(Client(), ["AAA", "BAD", "ZZZ"], clock=lambda: next(ticks))
        self.assertEqual((rep["stocks"], rep["dropped"], rep["not_reached"]), (["AAA"], ["BAD"], ["ZZZ"]))
        self.assertEqual(asked[0], ("AAA", "inactive", "2026-08-01", "80.00", "120.00"))     # listed 20% either side, counted within 10%
        by = {r["day"]: r for r in rep["rows"]}
        # two strikes of near-dated puts: 10 each on a usual day, 40 each on the surge day; the far expiry never counts,
        # and the near one stops counting after it expires on the 20th (so those days have no volume and no signal)
        self.assertEqual(by[days[45]]["sig"], ["put_surge", "put_surge_flat"])
        self.assertEqual(sum(bool(r["sig"]) for r in rep["rows"]), 1)
        self.assertEqual(by[days[45]]["fwd"], {"1": 0.0, "5": 0.0})
        self.assertNotIn(days[-1], by)                                  # no day after it to measure
        table, md = fd.report(rep)
        self.assertIn("实际跑了 1 只", md)
        self.assertIn("时间不够没跑到的 1 只", md)
        self.assertIn("数据取不全、整只去掉的 1 只：BAD", md)
        self.assertIn("请求失败的原因（最后几条）：`option_bars(['BAD261020C00095000', '): RuntimeError: 429`", md)
        with mock.patch.object(fd, "START", "2026-08-01"), mock.patch.object(fd, "LEAD", "2026-08-01"), mock.patch("time.sleep"):
            none = fd.run(Client(), ["BAD", "BADB", "BADC", "AAA", "ZZZ"])        # three in a row with nothing done: stop and say why
        self.assertEqual((none["stocks"], none["dropped"], none["not_reached"]), ([], ["BAD", "BADB", "BADC"], ["AAA", "ZZZ"]))
        self.assertIn("条线过了 0 条", md)
        from datetime import date as real_date

        class Oct(real_date):                                           # a run on 10-24: October is its newest month
            @classmethod
            def today(cls): return real_date(2026, 10, 24)
        with mock.patch.object(fd, "START", "2026-08-01"), mock.patch.object(fd, "LEAD", "2026-08-01"), mock.patch("time.sleep"), \
                mock.patch.object(fd, "date", Oct):
            late = fd.run(Client(), ["LATE"])
        self.assertEqual((late["stocks"], late["dropped"]), (["LATE"], []))     # kept: only its newest month is missing
        self.assertEqual(max(r["day"] for r in late["rows"]), "2026-09-30")     # and it ends a month earlier
        packed = fd.pack(rep["rows"])
        self.assertEqual([r for r in packed if r[2]], [["AAA", days[45], 3, 0, 0]])          # bits: put_surge and put_surge_flat
        self.assertEqual(fd.unpack(packed), rep["rows"])
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "x-flow-daily-a.json", Path(d) / "x-flow-daily-b.json"
            a.write_text(json.dumps({**rep, "rows": packed}))
            b.write_text(json.dumps({**rep, "stocks": ["CCC"], "dropped": [], "not_reached": [],
                                     "rows": [["CCC", days[30], 4, -1200, None]]}))
            both = fd.combine([a, b])
        self.assertEqual((both["stocks"], both["dropped"], both["not_reached"]), (["AAA", "CCC"], ["BAD"], ["ZZZ"]))
        self.assertEqual(both["rows"][-1], {"sym": "CCC", "day": days[30], "sig": ["call_surge_quiet"], "fwd": {"1": -0.012}})
        with mock.patch.object(fd, "pool", lambda: list("ABCDEFG")):
            self.assertEqual([fd.part_of(p) for p in "abc"], [["A", "D", "G"], ["B", "E"], ["C", "F"]])
        from hero import research_flow_daily_b, research_flow_daily_c  # noqa: F401  (the workflow runs them by name)


class EarningsReasons(unittest.TestCase):
    def test_tally_joins_results_and_finds_usable_signs(self):
        from unittest import mock
        from hero import earnings_reasons as er
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            reports, calls, lines = [], [], []
            for i in range(6):
                sym = f"S{i}"
                gap = 0.03 if i < 4 else -0.02                   # S0-S3 open up, S4-S5 down
                res = {"gap_pre": gap, "move": gap * 2, "up": gap > 0} if i < 5 else None   # S5 not scored yet
                reports.append({"symbol": sym, "implied_move": 0.05, **({"result": res} if res else {})})
                calls.append({"symbol": sym, "direction": "up", "confidence": 0.55})
                lines.append({"date": "2026-10-19", "symbol": sym, "last_guide": "raise" if i < 4 else "cut",
                              "run20": -0.08 if i < 3 else 0.06, "eps": "beat", "guide": "raise" if i < 4 else "cut",
                              "tags": ["成本"] if i == 4 else [], "reason": f"r{i}"})
            (folder / "2026-10-19.json").write_text(json.dumps({"date": "2026-10-19", "reports": reports}))
            (folder / "2026-10-19.judgment.json").write_text(json.dumps({"date": "2026-10-19", "calls": calls}))
            lines.append({**lines[0], "reason": "corrected"})           # a later line replaces the earlier one
            (folder / "reasons.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
            got = er.outcomes(folder)[("2026-10-19", "S4")]
            self.assertFalse(got["up"])
            self.assertFalse(got["right"])
            rows = [{**r, **er.outcomes(folder).get((r["date"], r["symbol"]), {})} for r in er.load_reasons(folder)]
            self.assertEqual(len(rows), 6)
            t = dict((v, (n, up)) for v, n, up, _, _ in er.tally([r for r in rows if r.get("gap") is not None], "last_guide"))
            self.assertEqual(t["上调"], (4, 1.0))
            self.assertEqual(t["下调"], (1, 0.0))
            with mock.patch.object(er, "MIN_N", 4):
                rules = er.usable([r for r in rows if r.get("gap") is not None])
            self.assertTrue(any("上次指引「上调」" in x and "判涨" in x for x in rules))
            md = er.render(folder)
            self.assertIn("超预期 + 指引上调", md)
            self.assertIn("| 2026-10-19 | S5 | 涨 | 待记分 |", md)
            self.assertIn("corrected", md)
            self.assertIn("| 成本 | 1 | 0% |", md)


class EarningsReasonsEvolve(unittest.TestCase):
    def test_backtest_vetoes_hindsight_signs_and_guide_calls_are_scored(self):
        from unittest import mock
        from hero import earnings_reasons as er
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            feats = [{"gap": 0.01 if i % 10 < 6 else -0.01, "run20": -0.08, "peers": None} for i in range(40)]     # 60% up
            feats += [{"gap": 0.01 if i % 2 else -0.01, "run20": 0.0, "peers": "down"} for i in range(40)]           # 50% up
            (folder / "bt.json").write_text(json.dumps({"features": feats}))
            bt = er.backtest(folder / "bt.json")
            self.assertEqual(bt["run20"]["跌了 5% 以上"], (40, 0.6))
            self.assertEqual(bt["_base"]["all"], (80, 0.55))
            rows = [{"date": "2026-10-30", "symbol": f"S{i}", "run20": -0.08, "last_guide": "keep", "gap": -0.02, "up": False}
                    for i in range(4)]
            with mock.patch.object(er, "MIN_N", 4):
                rules, no = er.usable(rows, bt), er.not_supported(rows, bt)
            self.assertFalse(any("进财报前 20 天" in x for x in rules))        # 0% up here, 60% over five years: vetoed
            self.assertTrue(any("上次指引「维持」" in x and "判跌" in x for x in rules))   # no backtest for it: still listed
            self.assertTrue(any("进财报前 20 天「跌了 5% 以上」" in x and "60%" in x for x in no))
            reports = [{"symbol": s, "result": {"gap_pre": g, "move": g}} for s, g in (("A", -0.05), ("B", 0.03), ("C", 0.01))]
            calls = [{"symbol": "A", "direction": "down", "evidence": "profile", "guide_call": "below"},
                     {"symbol": "B", "direction": "down", "evidence": "profile", "guide_call": "below"},
                     {"symbol": "C", "direction": "up", "evidence": "default"}]
            (folder / "2026-10-30.json").write_text(json.dumps({"date": "2026-10-30", "reports": reports}))
            (folder / "2026-10-30.judgment.json").write_text(json.dumps({"date": "2026-10-30", "calls": calls}))
            lines = [{"date": "2026-10-30", "symbol": "A", "guide_vs_est": "below", "reason": "a"},
                     {"date": "2026-10-30", "symbol": "B", "guide_vs_est": "above", "reason": "b"},
                     {"date": "2026-10-30", "symbol": "C", "guide_vs_est": "inline", "reason": "c"}]
            (folder / "reasons.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
            res = er.outcomes(folder)
            joined = [{**r, **res.get((r["date"], r["symbol"]), {})} for r in er.load_reasons(folder)]
            n, right, table = er.guide_calls(joined)
            self.assertEqual((n, right), (2, 1))                              # C made no guide call
            self.assertTrue(table[0].startswith("| 2026-10-30 | B | 低于预期 | 高于预期 | ✗ | +3.0% |"))
            md = er.render(folder)
            self.assertIn("2 次里猜对 1 次（50%）", md)


class ResearchOptionSleeve(unittest.TestCase):
    def test_pool_and_packing(self):
        from hero import research_option_sleeve as os_
        day = lambda i: f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}"                                      # noqa: E731
        bar = lambda i, c, v: {"t": day(i) + "T05:00:00Z", "c": c, "v": v}                                # noqa: E731
        bars = {"BIG": [bar(i, 10, 100) for i in range(300)], "LATE": [bar(i, 10, 900) for i in range(200, 300)],
                "OURS": [bar(i, 10, 999) for i in range(300)], "SMALL": [bar(i, 1, 5) for i in range(300)],
                "AFTER": [bar(i, 10, 1 if i < 250 else 9999) for i in range(300)]}                         # busy only later on
        self.assertEqual(os_.busiest(bars, day(250), {"OURS"}, n=3), ["BIG", "AFTER", "SMALL"])
        self.assertEqual(os_.busiest(bars, day(250), {"OURS"}, n=1), ["BIG"])
        days = ["2025-01-02", "2025-01-03", "2025-01-06"]
        res = {"pnl": [1.234, -5.0], "open": [{}], "skips": {"over_budget": 2},
               "trades": [{"in": days[0], "out": days[2], "und": "XLE", "call": True, "strike": 45.0, "qty": 3, "entry": 2.0,
                           "exit": 3.0, "pnl": 280.0, "reason": "stop_loss", "delta": 0.7, "stale": 1}]}
        got = os_.pack(res, days, ["SPY", "XLE"])
        self.assertEqual(got["pnl"], [123, -500])
        self.assertEqual(got["trades"], [[0, 2, 1, 1, 45.0, 3, 2.0, 3.0, 280.0, 1, 0.7, 1]])
        cfg = json.loads(Path("config/strategy.json").read_text())
        self.assertEqual(len(os_.settings(cfg)), 487)
        self.assertEqual({len(s) for s in os_.settings(cfg)[1:]}, {7})


class ResearchEvolveOptions(unittest.TestCase):
    def test_black_scholes_round_trip_and_calendar_helpers(self):
        from hero import research_evolve_options as eo
        px = eo.bs_price(100, 105, 45 / 365, 0.35, True)
        iv = eo.implied_vol(px, 100, 105, 45 / 365, True)
        self.assertAlmostEqual(iv, 0.35, places=3)
        self.assertTrue(0.3 < eo.bs_delta(100, 105, 45 / 365, 0.35, True) < 0.5)
        self.assertIsNone(eo.implied_vol(0.5, 100, 105, 45 / 365, False))          # under intrinsic
        sessions = ["2024-03-25", "2024-03-26", "2024-03-27", "2024-03-28", "2024-04-01", "2024-04-05", "2024-04-12"]
        self.assertEqual(eo.friday_expiry(sessions, date(2024, 3, 25), date(2024, 4, 20)), "2024-03-28")   # Good Friday: Thursday
        self.assertEqual(eo.friday_expiry(sessions, date(2024, 3, 30), date(2024, 4, 20)), "2024-04-05")
        self.assertIsNone(eo.friday_expiry(sessions, date(2024, 4, 13), date(2024, 4, 18)))
        # past the last session (an entry late in the sample) the calendar supplies the Fridays, holidays moved to Thursday
        self.assertEqual(eo.friday_expiries(sessions, date(2026, 12, 20), date(2027, 1, 3)), ["2026-12-24", "2026-12-31"])
        self.assertEqual(eo.friday_expiries(sessions, date(2024, 4, 13), date(2024, 5, 3)), ["2024-04-19", "2024-04-26", "2024-05-03"])
        reps = [("2024-04-25", "post"), ("2024-07-30", "pre")]
        self.assertEqual(eo.last_safe_expiry(reps, "2024-04-01"), "2024-04-25")
        self.assertEqual(eo.last_safe_expiry(reps, "2024-05-01"), "2024-07-29")
        self.assertIsNone(eo.last_safe_expiry([], "2024-05-01"))
        # splits: the broker's file on top of the two kept in the module (12-26: the sector ETFs of 2025-12-05 were missing)
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "corporate.json"
            f.write_text(json.dumps({"splits": [{"symbol": "XLE", "day": "2025-12-05", "ratio": 2.0}, {"symbol": "NVDA", "day": "2021-07-20", "ratio": 4.0}]}))
            sp = eo.split_days(f)
            self.assertEqual((sp["XLE"], sp["NVDA"], sp["AVGO"]), (["2025-12-05"], ["2021-07-20", "2024-06-10"], ["2024-07-15"]))
            self.assertEqual(eo.split_days(Path(tmp) / "none.json"), eo.SPLITS)
        self.assertTrue(eo.crosses_split(sp, "XLE", "2025-11-20", "2025-12-26"))
        self.assertTrue(eo.crosses_split(sp, "XLE", "2025-12-04", "2025-12-05"))
        self.assertFalse(eo.crosses_split(sp, "XLE", "2025-12-05", "2026-01-16"))   # bought after the split
        self.assertFalse(eo.crosses_split(sp, "XLE", "2025-11-20", "2025-11-28"))
        self.assertFalse(eo.crosses_split(sp, "XLF", "2025-11-20", "2025-12-26"))
        self.assertIn("2025-12-05", eo.split_days()["XLE"])                         # the real file
        # reports: the old file, the calendar kept shortly before each report, the scored ones, and what is ahead
        with tempfile.TemporaryDirectory() as tmp:
            t_, w = Path(tmp), lambda f, x: (f.parent.mkdir(exist_ok=True), f.write_text(json.dumps(x)))   # noqa: E731
            w(t_ / "events.json", {"events": [{"symbol": "AAPL", "accepted": "2026-07-30T16:30:00"}]})
            w(t_ / "kept" / "2026-10-28.json", {"fetched_on": "2026-10-28", "reports": {"AAPL": [{"date": "2026-10-30", "time": "post-market"}, {"date": "2027-01-28", "time": "unknown"}]}})
            w(t_ / "scored" / "2026-12-09.json", {"reports": [{"symbol": "ADBE", "report_date": "2026-12-09", "time": "post-market", "result": {"gap": 0.01}},
                                                             {"symbol": "XYZ", "report_date": "2026-12-09", "time": "pre-market"}]})
            w(t_ / "ahead.json", {"reports": {"AAPL": [{"date": "2027-02-04", "time": "post-market"}]}})
            rc = eo.report_calendar(t_ / "events.json", t_ / "ahead.json", t_ / "kept", t_ / "scored")
            self.assertEqual(rc, {"AAPL": [("2026-07-30", "post"), ("2026-10-30", "post"), ("2027-02-04", "post")], "ADBE": [("2026-12-09", "post")]})

    def test_a_chain_still_trading_is_fetched_again_by_the_next_run(self):
        from hero import research_evolve_options as eo
        from datetime import timedelta
        today = date.today()
        ahead, past = (today + timedelta(days=30)).isoformat(), (today - timedelta(days=30)).isoformat()

        class Fake:
            calls, prices, down = 0, {}, False

            def option_contracts(self, und, **kw):
                return [{"symbol": f"{und}C10", "strike_price": "10"}] if kw["status"] == "active" else []

            def option_bars(self, syms, start, end, timeframe="1Day"):
                self.calls += 1
                if self.down:
                    raise RuntimeError("429")
                return {s: [{"t": d, "c": c} for d, c in self.prices.items()] for s in syms}

        c = Fake()
        c.prices = {"2026-11-05": 1.0, "2026-11-06": 1.1}
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "c.json.gz"
            one = eo.Chains(c, path=f)
            one.chain("AAA", ahead, "call", 10.0), one.chain("AAA", ahead, "call", 10.0), one.chain("AAA", past, "call", 10.0)
            self.assertEqual((c.calls, one.newest()), (2, "2026-11-06"))                 # once per run
            one.save()
            c.prices["2026-12-24"] = 2.0
            two = eo.Chains(c, path=f)                                                    # the next Saturday
            self.assertEqual(two.chain("AAA", ahead, "call", 10.0)["10"]["bars"]["2026-12-24"], 2.0)
            self.assertNotIn("2026-12-24", two.chain("AAA", past, "call", 10.0)["10"]["bars"])   # expired: kept
            self.assertEqual((c.calls, two.newest()), (3, "2026-12-24"))
            c.down = True                                                                 # a failed request is not kept as "no trades"
            two.chain("BBB", past, "call", 10.0)
            two.save()
            c.down = False
            three = eo.Chains(c, path=f)
            self.assertTrue(three.chain("BBB", past, "call", 10.0)["10"]["bars"])
            self.assertEqual((two.failed, three.failed), (1, 0))
        # which strikes a day can choose from depends on that day's price, not on who asked for the chain first
        class Wide(Fake):
            asked = []

            def option_contracts(self, und, **kw):
                if kw["status"] != "active":
                    return []
                lo, hi = float(kw["strike_price_gte"]), float(kw["strike_price_lte"])
                self.asked.append((lo, hi))
                return [{"symbol": f"{und}C{k}", "strike_price": str(k)} for k in range(50, 200, 5) if lo <= k <= hi]

        with tempfile.TemporaryDirectory() as tmp:
            w = Wide()
            w.prices, w.asked = {"2026-10-01": 9.0}, []
            strikes = lambda ch: sorted(float(k) for k in ch if not k.startswith("_"))                    # noqa: E731
            four = eo.Chains(w, path=Path(tmp) / "w.json.gz")
            first = strikes(four.chain("AAA", past, "call", 100.0))
            self.assertTrue(first[0] <= 80 and first[-1] >= 120)
            four.chain("AAA", past, "call", 101.0)
            self.assertEqual(len(w.asked), 1)                                                          # still inside: not asked again
            later = strikes(four.chain("AAA", past, "call", 140.0))
            self.assertTrue(later[0] == first[0] and later[-1] >= 165)                                  # wider, nothing lost
            four.chain("AAA", past, "call", 100.0)
            self.assertEqual(len(w.asked), 2)
            four.save()
            five = eo.Chains(w, path=Path(tmp) / "w.json.gz")
            five.chain("AAA", past, "call", 120.0)
            self.assertEqual(len(w.asked), 2)                                                          # the range is kept with the chain
        px = lambda k: round(eo.bs_price(100.0, k, 60 / 365, 0.3, True), 4)                              # noqa: E731
        near = {f"{k}": {"bars": {"2026-10-01": px(k)}} for k in (95, 100, 105)}
        far = {**near, "70": {"bars": {"2026-10-01": px(70)}}, "_range": {"bars": {}}}
        self.assertEqual(eo.pick_strike(far, "2026-10-01", 100.0, "2026-11-30", True, 0.95, 0.12), eo.pick_strike(near, "2026-10-01", 100.0, "2026-11-30", True, 0.95, 0.12))
        self.assertEqual((eo.band_of("XLE"), eo.band_of("NVDA")), (0.12, 0.22))
        # old option prices decide nothing, whatever the scores say
        days = ["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"]
        cur, best = {"score": 0.5}, {"score": 0.9}
        self.assertEqual(eo.decide(cur, best, True, "2026-12-24", days), (True, True))
        self.assertEqual(eo.decide(cur, best, True, "2026-11-06", days), (False, False))
        self.assertEqual(eo.decide(cur, best, False, "2026-12-24", days), (False, True))
        self.assertEqual(eo.decide(cur, {"score": 0.6}, True, "2026-12-24", days), (False, True))
        self.assertEqual(eo.decide(cur, best, True, "2026-12-24", days, failed=3, chains=100), (False, False))
        self.assertEqual(eo.decide(cur, best, True, "2026-12-24", days, failed=2, chains=100), (True, True))

    def test_replay_buys_the_target_delta_call_and_takes_profit(self):
        from hero import research_evolve_options as eo
        from datetime import timedelta
        d0, days = date(2024, 1, 2), []
        while len(days) < 300:
            if d0.weekday() < 5:
                days.append(d0.isoformat())
            d0 += timedelta(days=1)
        import random
        rnd, aaa, spy = random.Random(1), [100.0], [400.0]
        for _ in range(299):                                        # a drifting random walk: up, but with down days (RSI < 80)
            aaa.append(aaa[-1] * (1 + 0.004 + 0.012 * rnd.gauss(0, 1)))
            spy.append(spy[-1] * (1 + 0.001 + 0.006 * rnd.gauss(0, 1)))
        adj = {"AAA": aaa, "SPY": spy}
        px_of = {d: x for d, x in zip(days, aaa)}

        class Fake:
            def option_contracts(self, und, **kw):
                exp = kw["expiration_date_gte"]
                spot = px_of[[d for d in days if d <= exp][-1]]
                return [{"symbol": f"{und}{exp}C{k}", "strike_price": str(k), "expiration_date": exp}
                        for k in range(int(spot * 0.85), int(spot * 1.15) + 1, 2)]

            def option_bars(self, syms, start, end, timeframe="1Day"):
                out = {}
                for s in syms:
                    exp, k = s[3:13], float(s[14:])
                    out[s] = [{"t": d, "c": eo.bs_price(px_of[d], k, max((date.fromisoformat(exp) - date.fromisoformat(d)).days, 0) / 365, 0.3, True)}
                              for d in days if start[:10] <= d <= exp]
                return out

        cfg = {"regime_symbol": "SPY", "universe": ["AAA", "SPY"],
               "stocks": {"momentum_lookback": 63, "trend_sma": 50, "top_n": 8, "rsi_max": 80, "gross_exposure": 0.8,
                          "rebalance_drift": 0.25, "rsi_applies_to_holdings": False, "macro_scale": 1.0},
               "risk": {"max_position_pct": 0.2},
               "options": {"allocation": 0.1, "max_positions": 3, "min_dte": 30, "max_dte": 60, "target_delta": 0.5,
                           "take_profit": 0.6, "stop_loss": -0.4, "exit_dte": 7}}
        with tempfile.TemporaryDirectory() as tmp:
            chains = eo.Chains(Fake(), path=Path(tmp) / "c.json.gz")
            opt = {**cfg["options"], "dte": (30, 60)}
            res = eo.simulate(opt, cfg, days, adj, adj, chains, {}, 210, len(days))
            self.assertTrue(res["trades"], "a climbing stock above its lines should get a call")
            first = res["trades"][0]
            self.assertEqual((first["und"], first["call"], first["reason"]), ("AAA", True, "take_profit"))
            self.assertGreater(first["pnl"], 0)
            # a day's stock return (close to the next close) goes with the option book's change on that next day
            stock = eo.stock_returns(adj, cfg["stocks"], cfg, 210, len(days))
            self.assertEqual(len(res["combined"]), len(days) - 2 - 210)
            for i in (0, 7, len(res["combined"]) - 1):
                self.assertAlmostEqual(res["combined"][i], stock[i] + res["pnl"][i + 1] / eo.EQUITY)
            self.assertEqual(res["stock_rets"], stock[:len(res["combined"])])
            closed = sum(x["pnl"] for x in res["trades"])
            self.assertGreater(sum(res["pnl"]), 0)                                   # closed wins plus whatever is still open
            self.assertLess(abs(sum(res["pnl"]) - closed), max(50.0, 0.5 * abs(closed)) + 20_000)   # open marks may remain
            sc = eo.score({**res, "val_from": days[270]}, 60)
            self.assertIn("score", sc)
            self.assertEqual({x["stale"] for x in res["trades"]}, {0})               # every sale priced on that day's trade
            # the stock splits in the middle: nothing bought before that day is still alive on it
            cut = days[250]
            split = eo.simulate(opt, cfg, days, adj, adj, chains, {}, 210, len(days), splits={"AAA": [cut]})
            self.assertTrue(any(x["in"] < cut for x in res["trades"] if x["expiry"] >= cut))
            self.assertFalse([x for x in split["trades"] if x["in"] < cut <= x["expiry"]])
            self.assertTrue([x for x in split["trades"] if x["in"] >= cut])
            # a report inside every window: no entry at all
            reps = {"AAA": [(d, "pre") for d in days[211::5]]}
            self.assertEqual(eo.simulate(opt, cfg, days, adj, adj, chains, reps, 210, len(days))["trades"], [])
            chains.save()
            self.assertTrue((Path(tmp) / "c.json.gz").exists())
            self.assertEqual(len(eo.Chains(Fake(), path=Path(tmp) / "c.json.gz").data), len(chains.data))


    def test_the_paper_record_while_the_sleeve_is_paused(self):
        from hero import research_evolve_options as eo
        x = lambda day, pnl: {"in": day, "pnl": pnl}                                                      # noqa: E731
        self.assertIsNone(eo.paused({"trades_list": [x("2027-01-04", 5.0)]}, None))
        old = [x("2026-12-24", 9999.0)]                                                                   # bought before the stop: not counted
        few = eo.paused({"trades_list": old + [x("2026-12-28", 100.0)] * 19}, "2026-12-28")
        self.assertEqual((few["closed"], few["total"], few["without_best3"], few["met"]), (19, 1900.0, 1600.0, False))
        self.assertTrue(eo.paused({"trades_list": [x("2026-12-28", 100.0)] * 20}, "2026-12-28")["met"])
        lucky = eo.paused({"trades_list": [x("2026-12-28", 1000.0)] * 3 + [x("2027-02-01", -50.0)] * 20}, "2026-12-28")
        self.assertEqual((lucky["total"], lucky["without_best3"], lucky["met"]), (2000.0, -1000.0, False))
        self.assertIn("已平掉 23 笔，合计 +2,000 美元，去掉最好 3 笔 -1,000", eo.paused_line(lucky))
        self.assertIn("还不够", eo.paused_line(lucky))
        self.assertEqual(eo.paused({"trades_list": None}, "2026-12-28")["closed"], 0)

    def test_the_replay_decides_the_same_with_the_future_cut_off(self):
        """Run the replay again on data that ends on some day: everything it did before that day must come out the same.
        (12-26, after freqtrade's lookahead-analysis; it needs no knowledge of the code, so it finds what reading misses.)"""
        import random
        import zlib
        from datetime import timedelta
        from hero import daybook
        from hero import research_evolve_options as eo
        # the expiry list, on every real session of the replay
        real = [c["day"] for c in daybook.load()]
        for t in range(real.index("2024-10-31"), len(real)):
            d = date.fromisoformat(real[t])
            for lo, hi in ((30, 60), (45, 90), (60, 120)):
                w = (d + timedelta(days=lo), d + timedelta(days=hi))
                self.assertEqual(eo.friday_expiries(real[:t + 1], *w), eo.friday_expiries(real, *w), (real[t], lo, hi))
        # the replay itself, on made-up prices: a contract skips a day in five, and lists only the strikes asked for
        d0, days = date(2024, 1, 2), []
        while len(days) < 302:
            if d0.weekday() < 5:
                days.append(d0.isoformat())
            d0 += timedelta(days=1)
        rnd, adj = random.Random(7), {"SPY": [400.0], "AAA": [100.0], "XLE": [90.0]}
        for i in range(len(days) - 1):
            dip = -0.016 if 272 <= i < 288 else 0.0                 # the regime turns late on: a put as well
            for s, up, vol in (("SPY", 0.0008, 0.007), ("AAA", 0.006, 0.018), ("XLE", 0.006, 0.012)):
                adj[s].append(adj[s][-1] * (1 + up + dip + vol * rnd.gauss(0, 1)))
        price = {s: dict(zip(days, xs)) for s, xs in adj.items()}
        step = {"SPY": 10, "AAA": 8, "XLE": 5}

        class Fake:
            def __init__(self, end):
                self.end = end

            def option_contracts(self, und, **kw):
                lo, hi = float(kw["strike_price_gte"]), float(kw["strike_price_lte"])
                return [{"symbol": f"{und}|{kw['expiration_date_gte']}|{kw['type']}|{k}", "strike_price": str(k)}
                        for k in range(step[und] * 4, 1200, step[und]) if lo <= k <= hi] if kw["status"] == "inactive" else []

            def option_bars(self, syms, start, end, timeframe="1Day"):
                out = {}
                for s in syms:
                    und, exp, kind, k = s.split("|")
                    out[s] = [{"t": d, "c": round(eo.bs_price(price[und][d], float(k), (date.fromisoformat(exp) - date.fromisoformat(d)).days / 365, 0.3, kind == "call"), 2)}
                              for d in days if start <= d <= min(exp, self.end) and zlib.crc32((s + d).encode()) % 5]
                return out

        cfg = {"regime_symbol": "SPY", "risk": {"max_position_pct": 0.2},
               "stocks": {"momentum_lookback": 63, "trend_sma": 50, "top_n": 8, "rsi_max": 95, "gross_exposure": 0.8,
                          "rebalance_drift": 0.25, "rsi_applies_to_holdings": False, "macro_scale": 1.0}}
        sets = [{"target_delta": 0.5, "dte": (30, 60), "take_profit": 0.6, "stop_loss": -0.4, "exit_dte": 7, "allocation": 0.15, "max_positions": 2},
                {"target_delta": 0.7, "dte": (90, 125), "take_profit": 0.4, "stop_loss": -0.3, "exit_dte": 14, "allocation": 0.3, "max_positions": 3}]
        reports = {"AAA": [(days[214], "post"), (days[262], "pre"), (days[301], "pre")]}
        same = ("und", "call", "in", "expiry", "strike", "qty", "entry")
        with tempfile.TemporaryDirectory() as tmp:
            def play(opt, last, cache):
                """Act up to and including days[last]; no option price after that day, and nonsense for the shares' next close."""
                chains = eo.Chains(Fake(days[last]), path=Path(tmp) / cache)
                px = {s: [*xs[:last + 1], 1e9] for s, xs in adj.items()}
                res = eo.simulate(opt, cfg, days[:last + 2], px, px, chains, reports, 210, last + 2, stock=[0.0] * (last + 1 - 210), splits={})
                chains.save()
                return res
            end, puts = len(days) - 2, 0
            for n, opt in enumerate(sets):
                whole = play(opt, end, f"whole{n}.gz")
                self.assertGreater(len(whole["trades"]), 3)
                puts += sum(not x["call"] for x in whole["trades"])
                # the strikes the other set has already asked for change nothing
                play(sets[1 - n], end, f"shared{n}.gz")
                shared = play(opt, end, f"shared{n}.gz")
                both = set(eo.Chains(None, path=Path(tmp) / f"whole{n}.gz").data) & set(eo.Chains(None, path=Path(tmp) / f"whole{1 - n}.gz").data) if n else {1}
                self.assertTrue(both, "the two settings never look at the same chain: nothing is tested")
                self.assertEqual((shared["trades"], shared["pnl"]), (whole["trades"], whole["pnl"]))
                # days something was bought or sold, with nothing after them
                acted = sorted({d for x in whole["trades"] for d in (x["in"], x["out"])})
                for day in acted[::max(1, len(acted) // 5)]:
                    part = play(opt, days.index(day), f"cut{n}{day}.gz")
                    self.assertEqual(part["trades"], [x for x in whole["trades"] if x["out"] <= day], day)
                    self.assertEqual(part["pnl"], whole["pnl"][:len(part["pnl"])], day)
                    alive = [x for x in whole["trades"] + whole["open"] if x["in"] <= day < x.get("out", "9")]
                    self.assertEqual(sorted([x[k] for k in same] for x in part["open"]), sorted([x[k] for k in same] for x in alive), day)
            self.assertGreater(puts, 0)


class EarningsFillMissing(unittest.TestCase):
    def test_yahoo_adds_what_both_calendars_missed(self):
        from hero import earnings as earn
        self.assertEqual(earn.yahoo_time(1792526400), "post-market")       # 2026-10-20 20:00 UTC = 16:00 ET
        self.assertEqual(earn.yahoo_time(1792585800), "pre-market")        # 2026-10-21 12:30 UTC = 08:30 ET
        self.assertEqual(earn.yahoo_time(None), "")
        rows = [{"symbol": "NFLX", "reportDate": "2026-10-20", "timeOfTheDay": "post-market"}]
        asked = []
        look = lambda syms: asked.extend(syms) or {"SPCX": {"date": "2026-10-20", "ts": 1792526400, "confirmed": True},
                                                    "LATE": {"date": "2026-11-20", "ts": 1795200000}}
        out, added = earn.fill_missing(rows, date(2026, 10, 20), ["NFLX", "SPCX", "LATE", "SPCX"], lookup=look)
        self.assertEqual(asked, ["LATE", "SPCX"])                          # NFLX is already in the calendar
        self.assertEqual(added, ["SPCX"])                                  # LATE reports outside the window
        self.assertEqual(out[-1], {"symbol": "SPCX", "reportDate": "2026-10-20", "timeOfTheDay": "post-market", "estimate": None,
                                   "fiscalDateEnding": None, "checked": "yahoo", "confirmed": True})

    def test_big_names_for_the_forecast(self):
        from unittest import mock
        from hero import research_earnings_forecast as ef
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "data").mkdir()
            (root / "data" / "universe.json").write_text(json.dumps({"stocks": ["NVDA", "MU"]}))
            (root / "journal").mkdir()
            (root / "journal" / "snapshot.json").write_text(json.dumps({"positions": [{"symbol": "META"}, {"symbol": "XLE261113C00066500"}]}))
            (root / "out").mkdir()
            (root / "out" / "extra_watch.json").write_text(json.dumps({"symbols": ["SPCX"]}))
            client = type("C", (), {"most_actives": lambda self, n: ["TSLA", "BRK.B"]})()
            with mock.patch.object(ef, "OUT", root / "out"):
                got = ef.big_names(client, root)
        self.assertEqual(got, ["META", "MU", "NVDA", "SPCX", "TSLA", "XLE"])     # BRK.B left out (Yahoo symbol differs)


class EarningsProfiles(unittest.TestCase):
    def test_page_joins_the_history_scored_reports_and_notes(self):
        from hero import earnings_profiles as ep
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "research" / "earnings-forecast").mkdir(parents=True)
            ev = [{"symbol": "NFLX", "reaction_day": day, "timing": "after close", "gap": g, "move": g / 2, "implied_move": 0.08}
                  for day, g in (("2026-01-21", -0.054), ("2026-04-17", -0.106), ("2026-07-17", -0.125), ("2025-10-22", 0.03))]
            (root / "research" / "2026-10-02-earnings-reactions.json").write_text(json.dumps({"events": ev}))
            (root / "research" / "earnings-forecast" / "2026-10-20.json").write_text(json.dumps({"date": "2026-10-20", "reports": [
                {"symbol": "NFLX", "time": "post-market", "reaction_day": "2026-10-21", "implied_move": 0.096,
                 "result": {"gap_pre": -0.04, "move": -0.05}},
                {"symbol": "ISRG", "time": "post-market", "reaction_day": "2026-10-21", "implied_move": 0.076}]}))
            (root / "research" / "earnings-forecast" / "companies.json").write_text(json.dumps(
                {"NFLX": {"watch": "收入对自己的预测", "habit": "常常只是符合", "notes": [{"date": "10-20", "text": "x"}]}}, ensure_ascii=False))
            (root / "research" / "earnings-forecast" / "reasons.jsonl").write_text(
                json.dumps({"date": "2026-10-20", "symbol": "NFLX", "reason": "全年落在下沿"}, ensure_ascii=False) + "\n")
            self.assertEqual(ep.top_symbols("2026-10-20", root), ["NFLX", "ISRG"])
            md = ep.render(["NFLX", "ISRG"], "2026-10-21", root)
        self.assertIn("市场盯什么：收入对自己的预测", md)
        self.assertIn("最近 5 次：开盘涨 1 次、跌 4 次；最近连续 4 次跌", md)       # the scored 10-21 report joins the history
        self.assertIn("| 2026-10-21 | 盘后 | -4.0% | -5.0% | 9.6% |", md)
        self.assertIn("复盘 2026-10-20：全年落在下沿", md)
        self.assertIn("还没有手写的档案", md.split("## ISRG")[1])
        self.assertIn("没有过去的反应数据", md.split("## ISRG")[1])

    def test_ahead_takes_the_largest_and_the_ones_we_watch(self):
        from types import SimpleNamespace
        from hero import earnings_profiles as ep
        self.assertEqual(ep.weekdays_after(date(2026, 10, 23), 2), ["2026-10-26", "2026-10-27"])     # Friday -> Mon, Tue

        def get(url, params=None, headers=None, timeout=None):
            rows = [{"symbol": f"S{i}", "time": "time-after-hours", "marketCap": f"${(100 - i) * 1e9:,.0f}"} for i in range(30)]
            rows.append({"symbol": "IREN", "time": "time-pre-market", "marketCap": "$1,000,000"})
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": {"rows": rows}})
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "journal-s500").mkdir()
            (root / "journal-s500" / "snapshot.json").write_text(json.dumps({"positions": [{"symbol": "IREN261023P00027500"}]}))
            (root / "research" / "earnings-forecast").mkdir(parents=True)
            (root / "research" / "earnings-forecast" / "extra_watch.json").write_text(json.dumps({"symbols": ["SPCX"]}))
            asked = []
            yahoo = lambda syms: asked.extend(syms) or {"SPCX": {"date": "2026-10-21", "ts": 1792612800}}   # 10-21 16:00 ET
            got = ep.ahead(1, date(2026, 10, 20), root, get, top=3, lookup=yahoo)
        self.assertEqual(asked, ["SPCX"])                                                        # IREN was listed
        self.assertEqual([r["symbol"] for r in got["2026-10-21"]], ["S0", "S1", "S2", "IREN", "SPCX"])   # + a holding, + Yahoo
        self.assertEqual(got["2026-10-21"][-1]["time"], "post-market")
        got["2026-10-21"].pop()
        self.assertEqual(got["2026-10-21"][-1]["time"], "pre-market")
        md = ep.page("NVDA", [], {"bar": "超预期还不够，要指引比买方期待高"}, [])
        self.assertIn("本季门槛：超预期还不够", md)


class ResearchZdteConfirm(unittest.TestCase):
    def test_gauges_are_signed_by_spy_and_split_in_and_out_of_sample(self):
        from unittest import mock
        from hero import research_zdte_confirm as zc

        def minute(day, hhmm, px):
            h, m = map(int, hhmm.split(":"))
            return {"t": f"{day}T{h + 4:02d}:{m:02d}:00Z", "o": px, "h": px, "l": px, "c": px, "v": 100}

        days = [f"2025-06-{d:02d}" for d in range(2, 28)] + [f"2026-06-{d:02d}" for d in range(1, 11)]
        rows = []
        for i, d in enumerate(days):
            kind = "C" if i % 2 == 0 else "P"
            win = 2.0 if i % 3 == 0 else -0.9
            rows.append({"day": d, "move": 0.003 if kind == "C" else -0.003, "kind": kind,
                         "res": {"0.003": {"0/0": {"take3_trail": win}, "0/0.1": {"take3_trail": win - 0.05}}}})

        class Client:      # IWM goes with SPY on the winning days, against it otherwise; the rest stay flat
            def stock_bars(self, syms, start, end, feed=None):
                sym, out = syms[0], []
                for i, d in enumerate(days):
                    if not (start[:10] <= d < end[:10]):
                        continue
                    up = (i % 2 == 0) == (i % 3 == 0) if sym == "IWM" else None
                    ten = 100.0 if up is None else (100.5 if up else 99.5)
                    out += [minute(d, "09:30", 100.0), minute(d, "10:00", ten)]
                return {sym: out}

        with mock.patch.object(zc, "latest_replay", lambda: {"start": "2025-06-01", "end": "2026-06-30", "rows": rows}):
            data = zc.run(Client())
        self.assertEqual(len(data["days"]), len(days))
        d0 = data["days"][0]                         # a call day that won: IWM +0.5% -> same direction
        self.assertAlmostEqual(d0["g"]["IWM"], 0.005)
        self.assertEqual(zc.bucket(d0["g"]["SMH"]), "持平")
        d1 = data["days"][1]                         # a put day that lost: IWM up 0.5% while SPY fell -> against
        self.assertAlmostEqual(d1["g"]["IWM"], -0.005)
        g = zc.groups(data["days"])
        self.assertTrue(all(d["main"] == 2.0 for d in g["小盘 IWM 同向"]))
        table, md = zc.report(data["days"], data["end"])
        self.assertEqual(table["小盘 IWM 同向"]["verdict"], "笔数太少，不下结论")   # 9 found, 3 to check
        self.assertIn("| 每天都做 | 36 |", md)
        self.assertEqual(zc.verdict((0.3, 40), (0.2, 10), (0.0, 400), (0.0, 100), 0.1), "样本内外都更好，去掉最好 3 笔也赚：值得实盘小试")
        self.assertEqual(zc.verdict((0.3, 40), (-0.1, 10), (0.0, 400), (0.0, 100), 0.1), "只在 2024–25 更好，2026 没重现")


class AfterEarnings(unittest.TestCase):
    """hero.research_after_earnings: the arithmetic the 12-24 answer rests on."""
    DAYS = [f"2026-11-{d:02d}" for d in (2, 3, 4, 5, 6, 9, 10)]

    def test_ahead_is_the_stock_less_the_market_over_the_same_sessions(self):
        from hero import research_after_earnings as R
        spy = {d: 100.0 for d in self.DAYS} | {"2026-11-05": 110.0}
        px = {d: 50.0 for d in self.DAYS} | {"2026-11-05": 60.0}
        self.assertAlmostEqual(R.ahead(px, spy, self.DAYS, "2026-11-02", 0, 3), 0.20 - 0.10)
        self.assertIsNone(R.ahead(px, spy, self.DAYS, "2026-11-02", 0, 7))                 # not that many sessions yet
        self.assertIsNone(R.ahead({"2026-11-02": 50.0}, spy, self.DAYS, "2026-11-02", 0, 3))   # no price: counted as lost, not as zero
        self.assertIsNone(R.ahead(px, spy, self.DAYS, "2026-11-01", 0, 3))                 # not a session

    def test_the_error_counts_days_not_names(self):
        from hero import research_after_earnings as R
        one = R.stats([("d1", 0.1), ("d2", -0.1), ("d3", 0.1), ("d4", -0.1)])
        crowd = R.stats([(d, v) for d, v in (("d1", 0.1), ("d2", -0.1), ("d3", 0.1), ("d4", -0.1)) for _ in range(25)])
        self.assertAlmostEqual(one["se"], crowd["se"])                                    # 100 names on 4 days say no more than 4 names
        self.assertAlmostEqual(R.stats([("a", 0.5), ("b", 0.5), ("c", 0.5), ("d", 0.01), ("e", 0.03)])["trim3"], 0.02)

    def test_a_close_beyond_the_open_is_signed_by_the_jump(self):
        from hero import research_after_earnings as R
        up = {"day": "d1", "gap_pre": 0.06, "gap": 0.06, "move": 0.10}                       # opened +6%, closed +10%: went further
        down = {"day": "d2", "gap_pre": -0.06, "gap": -0.06, "move": -0.02}                  # opened -6%, closed -2%: came back
        s = R.further([up, down])
        self.assertEqual((s["n"], s["further"]), (2, 0.5))
        self.assertAlmostEqual(s["mean"], ((1.10 / 1.06 - 1) - (0.98 / 0.94 - 1)) / 2)

    def test_same_day_takes_the_day_out(self):
        from hero import research_after_earnings as R
        px = {"SPY": {d: 100.0 for d in self.DAYS}, "UP": {d: 10.0 for d in self.DAYS} | {"2026-11-03": 11.0, "2026-11-04": 11.0},
              "FLAT": {d: 10.0 for d in self.DAYS} | {"2026-11-03": 10.6, "2026-11-04": 10.6}}
        rs = [{"symbol": "UP", "day": d, "gap": 0.07} for d in ("2026-11-02", "2026-11-03")] + \
             [{"symbol": "FLAT", "day": d, "gap": 0.0} for d in ("2026-11-02", "2026-11-03")]
        s = R.same_day(rs, lambda r: r["gap"] >= 0.05, px, "SPY", 1)
        self.assertEqual((s["n"], s["days"]), (2, 2))
        self.assertAlmostEqual(s["mean"], ((0.10 - 0.06) + (0.0 - 0.0)) / 2)


class MainUnfilled(unittest.TestCase):
    """hero.research_main_unfilled: which of the main account's option buys lapsed, and what their underlyings did."""

    def test_an_order_without_a_fill_that_day_counts_as_lapsed(self):
        from hero import research_main_unfilled as U
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            order = lambda ts, sym, side="buy", **kw: json.dumps({"ts": ts, "kind": "order", "side": side, "symbol": sym, "qty": "2",
                                                                  "limit_price": "4.40", **kw})
            (root / "trades.jsonl").write_text("\n".join([
                order("2026-12-21T14:30:00+00:00", "XLE270331C00057000"),
                order("2026-12-21T15:30:00+00:00", "XLE270331C00057000"),              # asked for again the same day: one contract, once
                order("2026-12-21T14:30:00+00:00", "XLY270219C00114000"),
                order("2026-12-21T14:30:00+00:00", "XLF", qty2="1"),                    # a stock
                order("2026-12-21T14:30:00+00:00", "XLY270219C00114000", side="sell"),
                order("2026-12-22T14:30:00+00:00", "XLY270219C00114000", dry_run=True)]) + "\n")
            (root / "fills.jsonl").write_text(json.dumps({"side": "buy", "symbol": "XLY270219C00114000", "qty": "2",
                                                          "transaction_time": "2026-12-21T18:15:13.032873Z"}) + "\n")
            rows = U.orders(root)
        self.assertEqual([(o["und"], o["day"], o["filled"]) for o in rows], [("XLE", "2026-12-21", 0.0), ("XLY", "2026-12-21", 2.0)])

    def test_moves_start_at_the_open_and_wait_for_the_session(self):
        from hero import research_main_unfilled as U
        bars = {f"2026-11-{d:02d}": (100.0, 100.0 + d) for d in range(2, 9)}
        got = U.moves({"day": "2026-11-02"}, bars)
        self.assertAlmostEqual(got[0], 0.02)
        self.assertAlmostEqual(got[1], 0.07)
        self.assertIsNone(got[2])                                                       # the 10th session is not there yet
        self.assertEqual(U.moves({"day": "2026-10-01"}, bars), [None, None, None])

    def test_the_line_needs_thirty_lapsed_orders_and_both_horizons(self):
        from hero import research_main_unfilled as U
        rows = lambda n, five, ten: [{"filled": 1.0, "moves": [0.0, 0.0, 0.0]}] + [{"filled": 0.0, "moves": [0.0, five, ten]}] * n
        self.assertIn("还不够", U.verdict(U.table(rows(29, 0.05, 0.05))))
        self.assertIn("没过线", U.verdict(U.table(rows(30, 0.05, 0.005))))
        self.assertTrue(U.verdict(U.table(rows(30, 0.02, 0.011))).startswith("过线"))


if __name__ == "__main__":
    unittest.main()


class ResearchVerdict(unittest.TestCase):
    """Owner, 10-23 (「想加快进度」): each ledger against the backtest that already answers it, plus a 10-trade stop line."""

    def docs(self):
        days = [f"2026-{m:02d}-{d:02d}" for m in (7, 8, 9) for d in (1, 8, 15, 22)]
        mm = {"rows": [{"und": "SPY", "day": d, "dte": 0, "move": {"09:35": 0.001, "10:00": 0.006 if i % 2 else 0.001},
                        "res": {"10:00|0.003": {"take3_trail": 2.0 if i % 3 == 0 else -0.9, "take5_trail": -0.5},
                                "09:35|0.003": {"take3_trail": -0.8}}} for i, d in enumerate(days)]}
        nm = {"trades": {"IWM|0.003|3": [[d, -0.9] for d in days]}}
        st = {"rows": [{"day": d, "symbol": "SPY", "prev_ret": -0.02 if i % 2 else 0.01, "side": "C", "res": {"C|0.003|3": 0.5, "C|0.006|3": -0.2}}
                       for i, d in enumerate(days)]}
        dw = {"rows": [{"day": d, "leg": "otm3", "res": {"trail2": 0.3}} for d in days] + [{"day": days[0], "leg": None, "res": {}}]}
        pd_ = {"rows": [{"day": d, "gap": 0.12 if i % 2 else 0.06, "held": 0.01, "res": {"trail2": 0.4}} for i, d in enumerate(days)]}
        return {"minmove": mm, "names": nm, "streak": st, "dipweek": dw, "pead": pd_}

    def test_each_ledger_maps_to_its_series(self):
        from hero import research_verdict as v
        led = v.ledgers(self.docs())
        self.assertEqual(len(led["spy0dte-near-500"][1]), 12)                       # every day
        self.assertEqual(len(led["spy0dte-500"][1]), 6)                             # only 10:00 moves of 0.5%+
        self.assertEqual([r for _, r in led["spy0dte-near-1000"][1]][:2], [-0.8, -0.8])   # the 09:35 entry
        self.assertEqual(len(led["spydip-500"][1]), 6)                              # after a 1%+ drop
        self.assertEqual(len(led["dipweek-500"][1]), 12)                            # the otm3 leg, the empty row dropped
        self.assertEqual((len(led["pead-500"][1]), len(led["pead-1000"][1])), (6, 12))
        self.assertIsNone(led["dia0dte-plan-500"][1])

    def test_stop_line_is_the_20th_percentile_of_ten_trade_sums(self):
        from hero import research_verdict as v
        xs = [(f"2026-01-{i + 1:02d}", r) for i, r in enumerate([-1.0] * 10 + [2.0] * 10)]
        line = v.stop_line(xs)
        self.assertEqual((line["windows"], line["worst"], line["best"]), (11, -10.0, 20.0))
        self.assertEqual(line["p20"], -4.0)                                          # sums go -10, -7, -4, ... 20
        self.assertIsNone(v.stop_line(xs[:5]))

    def test_live_trades_join_the_take_and_trail_halves(self):
        from hero import research_verdict as v
        book = {"sleeves": {"x-500": {"closed": [
            {"tid": "20261010-aa", "paid": 100.0, "proceeds": 300.0, "closed": "2026-10-10 10:20"},
            {"tid": "20261010-aar", "paid": 100.0, "proceeds": 10.0, "closed": "2026-10-10 15:30"},
            {"tid": "20261011-bb", "paid": 200.0, "proceeds": 0.0, "closed": "2026-10-11 15:30"}]}}}
        live = v.live_stats(book, "x-500")
        self.assertEqual((live["n"], live["pnl"]), (2, -90.0))                        # 310 - 200 and 0 - 200
        self.assertAlmostEqual(live["mean"], (0.55 - 1.0) / 2)                        # (310/200 - 1) and -1
        self.assertIsNone(v.live_stats(book, "none"))

    def test_verdict_wording_and_the_table(self):
        from hero import research_verdict as v
        s = {"trim": -0.2, "recent": (-0.1, 20)}
        self.assertEqual(v.verdict(s, (0.3, 5), {"p20": -4.0}, {"n": 10, "last_sum": -5.0}), "回测就不行；最近一个月 +30%（5 笔）；实盘低于停止线")
        self.assertEqual(v.verdict({"trim": 0.1, "recent": (0.2, 9)}, None, {"p20": -4.0}, {"n": 3, "last_sum": 1.0}), "回测可以；实盘 3/10 笔")
        self.assertEqual(v.verdict({"trim": 0.1, "recent": (-0.2, 9)}, None, None, None), "回测分歧")
        self.assertEqual(v.verdict(None, None, None, None), "没有回测")
        rows, md = v.build(self.docs(), {"sleeves": {}}, "2026-10-23")
        self.assertIn("| spy0dte-near-500 |", md)
        self.assertIn("| dia0dte-plan-500 | 没有回测：DIA 没算过 | 0 |", md)
        self.assertEqual(next(r for r in rows if r["id"] == "iwm0dte-plan-500")["verdict"], "回测就不行；最近一个月 -90%（4 笔）")


class ResearchSharesSignals(unittest.TestCase):
    """Owner, 10-23 (「那你现在做？」): the signal rules in shares, on a fake tape."""

    def tape(self):
        from datetime import date, timedelta
        days, d = [], date(2026, 1, 5)
        while len(days) < 40:
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        flat = {s: [[100.0, 100.5, 100.0] for _ in days] for s in ("AAA", "BBB", "SPY", "QQQ")}   # open, high, close
        flat["SSO"] = [[50.0, 50.2, 50.0] for _ in days]
        flat["QLD"] = [[40.0, 40.2, 40.0] for _ in days]
        for i in range(25, 30):
            flat["AAA"][i] = [97.0, 97.5, 97.0]                   # day 25: a 3% gap down, closes there and stays
        flat["AAA"][30] = [97.5, 107.5, 107.0]                   # five sessions on: back to 107 within the day, no gap
        flat["AAA"][31] = [107.0, 107.5, 107.0]
        for i in range(0, 28):
            flat["BBB"][i] = [100.0, 100.5, 100.0 + (0.1 if i % 2 else 0.0)]   # a 0.1% daily wiggle: the 20-day swing
        flat["AAA"][32] = [118.0, 119.5, 119.0]                   # +10.3% over the 107 close, closes above its open
        for i in range(33, 40):
            flat["AAA"][i] = [120.0, 122.5, 122.0]                # the next open is 120, that close 122
        flat["BBB"][28] = [105.0, 106.5, 106.0]                   # +5% open over a 20-day high of 100.5, closes 106
        for i in range(29, 40):
            flat["BBB"][i] = [107.0, 108.5, 108.0]
        flat["SPY"][26] = [100.0, 100.5, 98.9]                    # closes 1.1% down
        flat["SPY"][27] = [99.0, 100.5, 100.0]
        for i in range(27, 40):
            flat["SSO"][i] = [50.0, 51.5, 51.0]
        bars = {s: [{"t": f"{days[i]}T05:00:00Z", "o": x[0], "h": x[1], "c": x[2], "v": 1000} for i, x in enumerate(v)] for s, v in flat.items()}
        return days, bars

    def test_signals_and_their_returns(self):
        from hero import research_shares_signals as ss
        days, bars = self.tape()
        dates, o, h, c, dv = ss.align(bars)
        rows = ss.signals(dates, o, h, c, lambda t: ["AAA", "BBB"], 21)
        dip = next(r for r in rows if r["sig"] == "dip2")
        self.assertEqual((dip["sym"], dip["day"], dip["gap"]), ("AAA", days[25], -0.03))
        self.assertAlmostEqual(dip["res"]["hold5"], 107 / 97 - 1 - 0.001)
        self.assertEqual([r["sym"] for r in rows if r["sig"] == "dip5"], [])
        bg = next(r for r in rows if r["sig"] == "breakgap")
        self.assertEqual((bg["sym"], bg["day"]), ("BBB", days[28]))
        self.assertAlmostEqual(bg["res"]["same_close"], 106 / 105 - 1 - 0.001)
        self.assertAlmostEqual(bg["res"]["next_close"], 108 / 105 - 1 - 0.001)
        big = next(r for r in rows if r["sig"] == "bigup")
        self.assertEqual((big["sym"], big["day"]), ("AAA", days[33]))                     # bought the next open
        self.assertAlmostEqual(big["res"]["close1"], 122 / 120 - 1 - 0.001)
        sd = next(r for r in rows if r["sig"] == "spydip_SPY")
        self.assertEqual(sd["day"], days[27])
        self.assertAlmostEqual(sd["res"]["SPY"], 100 / 99 - 1 - 0.001)
        self.assertAlmostEqual(sd["res"]["SSO"], 51 / 50 - 1 - 0.001)
        self.assertEqual([r for r in rows if r["sig"] == "spydip_QQQ"], [])
        base = ss.baseline(dates, c, lambda t: ["AAA", "BBB"], 21)
        self.assertEqual(len(base), len(dates) - 5 - 21)
        self.assertEqual(ss.day_series(rows, "dip2", "hold5"), [(days[25], dip["res"]["hold5"])])
        table = ss.evaluate(rows, base, dates[-1])
        self.assertIn("dip2|hold5", table)
        self.assertEqual(table["dip2|hold5"]["rows"], 1)
        md = ss.markdown(table, {"generated": "2026-10-23", "start": days[21], "end": days[-1], "candidates": 2})
        self.assertIn("突破大跳空", md)
        self.assertIn("| 第 5 天 | 1（1） | +10.2% |", md)

    def test_growth_compounds_in_sequence(self):
        from hero import research_shares_signals as ss
        g = ss.growth([("d1", 0.10), ("d2", -0.05), ("d3", 0.0)])
        self.assertAlmostEqual(g["multiple"], 1.1 * 0.95)
        self.assertAlmostEqual(g["drawdown"], 0.05)
        self.assertAlmostEqual(g["g100"], (math.log(1.1) + math.log(0.95)) / 3)
        self.assertEqual((g["worst"], g["best"]), (-0.05, 0.10))


class ResearchHeroGame(unittest.TestCase):
    """Owner, 10-23 (「出方案」): rounds from $500 to 20x or under 10%, replayed on a per-trade series."""

    def test_rounds_heroes_and_zeros(self):
        from hero import research_hero_game as hg
        g = hg.game([2.0, 2.0, 2.0, -1.0, -0.5, -0.5, -0.5, -0.5, 1.0], 1.0)
        self.assertEqual((g["rounds"], g["heroes"], g["zeros"]), (3, 1, 2))            # 27x, then -100%, then 4 halvings
        self.assertEqual(g["trades_per_round"], 8 / 3)
        self.assertAlmostEqual(g["p_hero"], 1 / 3)
        self.assertEqual((g["peak_max"], g["cost_per_hero"]), (27.0, 1500.0))
        self.assertEqual(g["open_peak"], 2.0)                                           # the last trade is still open
        half = hg.game([2.0] * 5, 0.5)                                                  # x2 a trade: 32x on the fifth
        self.assertEqual((half["heroes"], half["trades_per_round"]), (1, 5))
        self.assertIsNone(hg.game([], 1.0)["p_hero"])

    def test_live_rounds_from_the_ledgers(self):
        from hero import research_hero_game as hg
        book = {"sleeves": {"x-500": {"start": 500.0, "cash": 620.0, "best": 700.0, "round": 3, "closed": [{}] * 7, "round_from": 5,
                                      "rounds": [{"round": 1, "end": "zero", "cash": 40.0, "peak": 1100.0, "trades": 3, "day": "2026-10-20"},
                                                 {"round": 2, "end": "hero", "cash": 10400.0, "peak": 10400.0, "trades": 2, "day": "2026-10-22"}]},
                            "y-500": {"start": 500.0, "cash": 500.0, "best": 500.0, "round": 1, "closed": []}}}
        rows = hg.live_rounds(book, "实盘")
        x = next(r for r in rows if r["id"] == "x-500")
        self.assertEqual((x["rounds"], x["heroes"], x["zeros"], x["x2_rounds"], x["trades_per_round"], x["cost_per_hero"]), (2, 1, 1, 1.0, 2.5, 1000.0))
        self.assertEqual(x["now"], {"round": 3, "cash": 1.24, "peak": 1.4, "trades": 2})
        self.assertEqual((x["trades"], x["x2"], x["x5"]), (0, None, None))                # the fake closed tickets carry no money
        y = next(r for r in rows if r["id"] == "y-500")
        self.assertEqual((y["rounds"], y["cost_per_hero"], y["now"]["trades"]), (0, None, 0))
        self.assertIn("| x-500 | 实盘 | 0 | — | — | 2 | 1 | 1 | 100.0% | 2 | $1,000 | 第 3 轮 · 1.24 / 1.40 · 2 |", hg.live_markdown(rows))
        book["sleeves"]["y-500"]["closed"] = [{"tid": "a", "paid": 100.0, "proceeds": 300.0}, {"tid": "ar", "paid": 100.0, "proceeds": 900.0},
                                              {"tid": "b", "paid": 200.0, "proceeds": 0.0}]
        y = next(r for r in hg.live_rounds(book, "实盘") if r["id"] == "y-500")
        self.assertEqual((y["trades"], y["x2"], y["x5"]), (2, 0.5, 0.5))                 # a: 1200 / 200 = 6x; b: -100%

    def test_series_and_markdown(self):
        from hero import research_hero_game as hg
        docs = {"lotto": {"rows": [{"symbol": "SPY", "best_x": 25.0, "hold": 3.0}, {"symbol": "AAA", "best_x": 1.5, "hold": -0.9}]},
                "dipweek": {"rows": [{"day": "2026-01-02", "leg": "atm", "gap": -0.03, "res": {"d5": 0.5}},
                                     {"day": "2026-01-02", "leg": "atm", "gap": -0.06, "res": {"d5": -0.9}}]}}
        s = hg.series(docs)
        self.assertEqual(s["一分钱末日彩票 全部（单张 20 倍止盈）"], [19.0, -0.9])
        self.assertEqual(s["抄底给一周 平值 d5"], [-0.9])                                 # the biggest gap-down of the day
        md = hg.markdown(hg.table(docs), "2026-10-23")
        self.assertIn("| 一分钱末日彩票 全部（单张 20 倍止盈） | 2 | 押一半 |", md)


class ResearchPeerSignals(unittest.TestCase):
    """Owner, 10-23 (「C 上传了一个东西」): a signal group's sheet replayed on daily bars; aggregates only."""

    def test_parse_replay_and_summary(self):
        import openpyxl
        from hero import research_peer_signals as ps
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sheet1"
        ws.append(["日期", "标的", "入场价", "最高TP/止损", "到达TP数"])
        ws.append([datetime(2026, 4, 10), "aaa", 110.5, 0.08, 2])
        ws.append([datetime(2026, 4, 12), "BBB", 50.0, "/", "/"])            # no sheet return yet
        ws.append(["note", None, None, None, None])
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "s.xlsx"
            wb.save(f)
            sigs = ps.parse(f)
        self.assertEqual(sigs, [{"day": "2026-04-10", "sym": "AAA", "entry": 110.5, "sheet_tp": 0.08, "ntp": 2},
                                {"day": "2026-04-12", "sym": "BBB", "entry": 50.0, "sheet_tp": None, "ntp": None}])
        bars = [{"t": f"2026-04-{d:02d}T04:00:00Z", "o": 100.0 + d, "h": 102.0 + d, "l": 99.0 + d, "c": 101.0 + d} for d in range(1, 30)]
        bench = {"SMH": [{"t": b["t"], "c": 200.0 + i} for i, b in enumerate(bars)]}
        r = ps.replay(sigs[0], bars, bench)
        self.assertEqual((r["how"], r["first"]), ("当天按表价", "target"))                   # 110.5 inside the 10th's 109-112 range
        self.assertAlmostEqual(r["res"]["c5"], 116 / 110.5 - 1 - 0.001)                      # the 15th closes at 116
        self.assertAlmostEqual(r["mfe10"], 122 / 110.5 - 1)                                  # the 20th's high
        self.assertAlmostEqual(r["bench"]["SMH"]["c5"], 214 / 209 - 1)
        late = ps.replay({**sigs[0], "entry": 50.0}, bars, bench)                            # not traded through: next open
        self.assertEqual((late["how"], late["res"]["c1"]), ("第二天开盘", (113 / 111) - 1 - 0.001))
        self.assertIsNone(ps.replay({**sigs[0], "day": "2026-05-01"}, bars, bench))
        s = ps.summarise([r, late])
        self.assertEqual(s["entry"], {"当天按表价": 1, "第二天开盘": 1})
        self.assertAlmostEqual(s["first"]["target"], 1.0)
        self.assertIn("2026-04", s["months"])
        md = ps.markdown(s, {"generated": "2026-10-23", "title": "t", "signals": 2, "first": "2026-04-10", "last": "2026-04-12",
                             "sheet_mean": 0.08, "sheet_wins": 1.0, "replayed": 2}, [0.1, -0.05])
        self.assertIn("先到 +5% 的 +100.0%", md)
        self.assertAlmostEqual(ps.momentum_at("2026-04-25", bars), 125 / 105 - 1)
        f = ps.setup("2026-04-25", [{**b, "v": 1000 if b["t"] < "2026-04-25" else 3000} for b in bars])
        self.assertAlmostEqual(f["mom20"], 125 / 105 - 1)
        self.assertAlmostEqual(f["from_high"], 126 / 126 - 1)                                 # closes at the 20-day high
        self.assertAlmostEqual(f["vol"], 3.0)
        r["setup"], late["setup"] = {"mom20": 0.2, "from_high": 0.0, "day": 0.01, "gap": 0.0, "vol": 1.0}, {"mom20": -0.1, "from_high": -0.15, "day": -0.03, "gap": 0.0, "vol": 2.5}
        g = ps.buckets([r, late])
        self.assertEqual((g["信号前 20 天涨 10% 以上（追强势）"]["n"], g["信号前 20 天在跌（抄底）"]["n"], g["当天成交量是平时 2 倍以上"]["n"]), (1, 1, 1))
        self.assertIsNone(ps.setup("2026-04-05", bars))
        up = [{"t": f"d{d}", "o": 100.0 + d, "h": 101.0 + d, "l": 99.5 + d, "c": 100.5 + d} for d in range(1, 25)]   # +1 a day
        g = ps.ladder(100.0, up)
        self.assertEqual(g["levels"], 5)                                                        # every level trades on the way up
        self.assertAlmostEqual(g["ret"], sum(max(l, 0) for l in (0.012, 0.025, 0.04, 0.06, 0.10)) / 5 - 0.001, places=2)
        down = [{"t": f"d{d}", "o": 100.0 - 2 * d, "h": 100.5 - 2 * d, "l": 99.0 - 2 * d, "c": 99.5 - 2 * d} for d in range(1, 25)]
        g = ps.ladder(100.0, down)
        self.assertEqual((g["levels"], g["days"]), (0, 3))                                      # the stop on day 3 (low 93 <= 94)
        self.assertAlmostEqual(g["ret"], 94 / 100 - 1 - 0.001)
        flat = [{"t": f"d{d}", "o": 100.0, "h": 100.5, "l": 99.5, "c": 100.0} for d in range(1, 25)]
        self.assertEqual(ps.ladder(100.0, flat), {"ret": -0.001, "days": 20, "levels": 0})      # nothing trades: out at the horizon
        be = [{"t": "d1", "o": 100.0, "h": 101.5, "l": 99.8, "c": 101.0}] + [{"t": f"d{d}", "o": 100.5, "h": 100.8, "l": 97.0, "c": 98.0} for d in range(2, 25)]
        g = ps.ladder(100.0, be)
        self.assertEqual(g["levels"], 1)                                                        # first level, then the breakeven stop
        self.assertAlmostEqual(g["ret"], 0.2 * 0.012 + 0.8 * 0.0 - 0.001)






class HeroPlanConfig(unittest.TestCase):
    """docs/hero-plan.md, approved 10-23: what config/s500.json must say."""

    def test_the_ledgers_follow_the_plan(self):
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "s500.json").read_text())
        by = {s["id"]: s for s in cfg["sleeves"]["list"]}
        self.assertEqual(len(by), len(cfg["sleeves"]["list"]))
        near = [by[sid] for sid in ("spy0dte-near-500", "spy0dte-near-1000")]            # owner, 12-08: 「为赚钱，改成每天押净值 1%」
        self.assertTrue(all("fraction" not in s for s in near))
        self.assertAlmostEqual(sum(s["equity_stake"] for s in near), 0.008)              # the two together: 1% of the account a day (owner, 12-08), 0.8% since 12-27 (the ten o'clock one 0.3%)
        drive = [by[sid] for sid in ("spy0dte-500", "spy0dte-1000")]                     # owner, 12-09: 「改」 -- no longer all in
        self.assertTrue(all("fraction" not in s and s["equity_stake"] == 0.005 for s in drive))
        self.assertEqual([s["min_move"] for s in drive], [0.005, 0.005])                 # the trigger and the takes stay as they were
        self.assertEqual([s["take"] for s in drive], [3, 5])
        self.assertAlmostEqual(sum(s.get("equity_stake", 0) for s in by.values() if not s.get("plan_only")), 0.018)  # the four real SPY ledgers
        for sid in ("nvda0dte-500", "nvda0dte-1000", "tsla0dte-5x-500", "tsla0dte-5x-1000", "spydip-500", "spydip-1000", "pead-1000",
                    "qqq0dte-500", "qqq0dte-1000", "tsla0dte-500", "tsla0dte-1000"):
            self.assertTrue(by[sid].get("stop_entries"), sid)                             # not hero candidates (or too dear): no new entries
            self.assertNotEqual(by[sid].get("fraction"), 1.0, sid)
        for sid in ("nvda0dte-plan-500", "tsla0dte-5x-plan-500", "spydip-plan-500", "pead-plan-1000", "qqq0dte-plan-500", "tsla0dte-plan-500"):
            self.assertTrue(by[sid].get("plan_only"), sid)                                # their plan twins keep the record
        for sid in ("overnight-500", "overnight-1000"):                                   # momentum calls: the spread cap stays
            self.assertEqual(by[sid].get("max_spread"), 0.10, sid)
        self.assertTrue(by["overnight-500"].get("stop_entries") and by["overnight-plan-500"].get("plan_only"))  # 12-16: over the loss line
        self.assertTrue(by["overnight-1000"].get("stop_entries") and by["overnight-plan-1000"].get("plan_only"))
        dip = {sid: s for sid, s in by.items() if s["kind"] == "dipweek" and not s.get("plan_only")}
        self.assertEqual(sorted(dip), ["dipweek-1000", "dipweek-500", "dipweek-hold-1000", "dipweek-hold-500", "dipweek-take-1000", "dipweek-take-500"])
        self.assertTrue(all(s.get("max_spread") == 0.10 and s.get("fraction") == 0.5 and s.get("min_vol") == 0.103 for s in dip.values()))
        self.assertEqual({(s.get("exit", "trail"), s["offset"]) for s in dip.values()},
                         {("trail", 0.03), ("trail", 0.0), ("hold", 0.03), ("hold", 0.0), ("take2", 0.0), ("take2", 0.03)})
        for sid in ("iwm0dte-plan-500", "amd0dte-plan-500", "amzn0dte-plan-500", "meta0dte-plan-500", "msft0dte-plan-500"):
            self.assertNotIn(sid, by)                                                    # answered by the backtests already
        self.assertIn("dia0dte-plan-500", by)

    def test_the_ledgers_stopped_on_12_09_keep_a_plan_twin_with_the_same_rule(self):
        """Owner, 12-09 (「改」「都可以按你的建议改」, after research/2026-12-08-ledger-stop.md): wk-trend and the seven thin
        methods open no new real tickets; a plan-only ledger goes on recording the same rule."""
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "s500.json").read_text())
        by = {s["id"]: s for s in cfg["sleeves"]["list"]}
        own_twin = ("wk-trend", "wk-momo", "relay", "net", "breakgap", "tqqq")
        for base in own_twin:
            for size in ("500", "1000"):
                live, twin = by[f"{base}-{size}"], by[f"{base}-plan-{size}"]
                self.assertTrue(live.get("stop_entries"), live["id"])
                self.assertTrue(twin.get("plan_only") and not twin.get("stop_entries"), twin["id"])
                rule = lambda s: {k: v for k, v in s.items() if k not in ("id", "name", "note", "variant", "stop_entries", "plan_only")}
                self.assertEqual(rule(live), rule(twin), twin["id"])                      # the same rule, to the last setting
        for sid in ("bottom-500", "bottom-1000", "bottom-2000", "green-2000"):            # these had plan ledgers of their kind already
            self.assertTrue(by[sid].get("stop_entries"), sid)
        self.assertTrue(all(by[sid].get("plan_only") for sid in ("bottom-plan-500", "bottom-plan-1000", "bottom-plan-2000", "green-plan-2000")))
        self.assertEqual(sorted(x for x, s in by.items() if not s.get("plan_only") and not s.get("stop_entries")),
                         ["spy0dte-near-1000", "spy0dte-near-500"])                       # still opening real tickets after 12-31

    def test_the_seat_check_of_12_27_stops_the_weekend_news_ledgers_and_shrinks_the_ten_o_clock_one(self):
        """12-27, Sunday second pass (research/2026-12-27-seat.md, the line written in notes/experiments.md 待做 37 before the
        numbers): wk-news loses on its long history at the spreads we actually paid, so it goes on on paper; near at 10:00
        cannot be told apart from nothing, so at most 0.3% of the account a trade, with a paper twin at the old 0.5%."""
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "s500.json").read_text())
        by = {s["id"]: s for s in cfg["sleeves"]["list"]}
        rule = lambda s: {k: v for k, v in s.items() if k not in ("id", "name", "note", "variant", "stop_entries", "plan_only")}
        for size in ("500", "1000"):
            live, twin = by[f"wk-news-{size}"], by[f"wk-news-plan-{size}"]
            self.assertTrue(live.get("stop_entries") and twin.get("plan_only") and not twin.get("stop_entries"), size)
            self.assertEqual(rule(live), rule(twin), size)
        near, twin = by["spy0dte-near-500"], by["spy0dte-near-plan-500"]
        self.assertEqual((near["equity_stake"], twin["equity_stake"], by["spy0dte-near-1000"]["equity_stake"]), (0.003, 0.005, 0.005))
        self.assertEqual({**rule(near), "equity_stake": 0}, {**rule(twin), "equity_stake": 0})
        self.assertTrue(twin.get("plan_only"))

    def test_every_ledger_has_a_title_and_a_group_on_the_pages(self):
        """12-27: five directions (bounce-hold, the era pair and the two new ones) showed up under 其他 by their bare ids."""
        from hero import feature_pages as fp, goal
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "s500.json").read_text())
        grouped = {d for _, ds in fp.GROUPS for d in ds}
        ds = {fp.direction(s["id"]) for s in cfg["sleeves"]["list"]}
        self.assertEqual(sorted(d for d in ds if d not in grouped or d not in fp.TITLE), [])
        self.assertEqual(goal.title(goal.method("pullback-wide-plan-500")), "强势股回调（放宽两道门，只演算）")

    def test_the_wider_gates_of_12_27_are_tried_on_paper_only(self):
        """12-27, nightly experiment 24 (research/2026-12-27-two-gates.md, lines written before the prices were fetched): the
        looser money gate (2% of the account) and spread cap (20%) go to paper ledgers; the real ones keep theirs."""
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "s500.json").read_text())
        by = {s["id"]: s for s in cfg["sleeves"]["list"]}
        rule = lambda s: {k: v for k, v in s.items() if k not in ("id", "name", "note", "variant", "stop_entries", "plan_only", "fraction", "equity_stake", "max_spread")}
        for live, wide in (("pullback-500", "pullback-wide-plan-500"), ("pullback-1000", "pullback-wide-plan-1000"), ("pead-500", "pead-wide-plan-500")):
            self.assertEqual(rule(by[live]), rule(by[wide]), wide)                         # the same rule but for the gates
            self.assertTrue(by[wide].get("plan_only") and by[wide]["equity_stake"] == 0.02 and "fraction" not in by[wide], wide)
            self.assertNotIn("equity_stake", by[live])
        self.assertEqual([by[x].get("max_spread") for x in ("pullback-500", "pullback-1000", "pullback-wide-plan-500", "pullback-wide-plan-1000")], [0.1, 0.1, 0.2, 0.2])

    def test_the_after_earnings_ledger_stops_on_12_28_and_goes_on_on_paper(self):
        """12-28, nightly experiment 25 (research/2026-12-28-report-drift.md, the line pushed before the numbers): outside the
        98 names its option history came from, a stock that opened 10%+ on a report and held does not go on rising."""
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "s500.json").read_text())
        by = {s["id"]: s for s in cfg["sleeves"]["list"]}
        self.assertTrue(by["pead-500"].get("stop_entries") and not by["pead-500"].get("plan_only"))
        for sid, gap in (("pead-wide-plan-500", 0.1), ("pead-plan-1000", 0.05)):
            self.assertEqual((by[sid]["kind"], by[sid]["gap"], by[sid].get("plan_only"), by[sid].get("stop_entries")), ("pead", gap, True, None), sid)

    def test_the_pullback_ledgers_stop_on_12_31_and_go_on_on_paper(self):
        """12-31, nightly experiment 29 (research/2026-12-31-pullback-shares.md; the line of to-do 41 was pushed before the
        numbers): on the index members of the time a strong stock's small pullback is worth nothing after costs."""
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "s500.json").read_text())
        by = {s["id"]: s for s in cfg["sleeves"]["list"]}
        for size, offset in (("500", 0.0), ("1000", 0.03)):
            live = by[f"pullback-{size}"]
            self.assertTrue(live.get("stop_entries") and not live.get("plan_only"), size)
            for sid in (f"pullback-wide-plan-{size}", f"pullback-plan-{size}"):                # the same rule goes on without orders
                self.assertEqual((by[sid]["kind"], by[sid]["offset"], by[sid]["mom"], by[sid]["hold"], by[sid].get("plan_only"), by[sid].get("stop_entries")),
                                 ("pullback", offset, 0.2, 5, True, None), sid)

    def test_the_drift_reading_of_12_28_counts_a_held_day_by_its_number(self):
        """`held` in the stored file is close over open - 1, a number: read as a flag it takes twice the events (3,997 for
        1,942). One made-up report each way, the index over the same three sessions taken off, the cost once."""
        import contextlib
        import io
        import hero.research_report_drift_read as rd
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(rd.selftest(), 0)
        self.assertIn("全部通过", said.getvalue())

    def test_the_loss_line_of_12_16_stops_the_old_ledgers_and_keeps_a_twin(self):
        """Owner, 12-16 (「老账本加止损线」): a 做法 whose real orders have lost $1,000 in total opens no new real tickets
        (the line the test- ledgers have had since 12-08); a plan-only ledger goes on recording the same rule. On 12-16
        that was spy0dte, the three dipweek kinds and overnight (hero/loss_line.py prints where each one stands)."""
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "s500.json").read_text())
        by = {s["id"]: s for s in cfg["sleeves"]["list"]}
        rule = lambda s: {k: v for k, v in s.items() if k not in ("id", "name", "note", "variant", "stop_entries", "plan_only", "carry")}
        for base in ("spy0dte", "dipweek", "dipweek-hold", "dipweek-take"):
            for size in ("500", "1000"):
                live, twin = by[f"{base}-{size}"], by[f"{base}-plan-{size}"]
                self.assertTrue(live.get("stop_entries"), live["id"])
                self.assertTrue(twin.get("plan_only") and not twin.get("stop_entries") and "carry" not in twin, twin["id"])
                self.assertEqual(rule(live), rule(twin), twin["id"])                      # the same rule, to the last setting
        for size in ("500", "1000"):                                                      # 12-23: bounce went over the line (-$1,363);
            live, twin = by[f"bounce-{size}"], by[f"bounce-hold-plan-{size}"]             # bounce-plan-* are its two older variants
            self.assertTrue(live.get("stop_entries") and twin.get("plan_only") and not twin.get("stop_entries"), live["id"])
            self.assertEqual(rule(live), rule(twin), twin["id"])
        for sid in ("sniper-500", "sniper-1000"):                                         # stopped by their own line since November
            self.assertTrue(by[sid].get("stop_entries") and by[sid].get("stop_if_losing"), sid)
        from hero import loss_line
        self.assertEqual(loss_line.LINE, 1000.0)
        self.assertEqual([loss_line.family(x) for x in ("dipweek-take-1000", "bottom-2000", "spy0dte-near-500")],
                         ["dipweek-take", "bottom", "spy0dte-near"])


class WeekendStudies(unittest.TestCase):
    """Owner, 10-23 (「改，推完排上」): the three weekend studies' pure parts."""

    def test_the_since_fetch_marks_the_same_days_as_the_study_and_keeps_the_path(self):
        """12-27 (item 38): hero.research_since stores prices for the sessions after the pullback study ended. Its `first`
        marks must be the study's own events, and a leg must carry its contract's closes, not a result."""
        import random
        from hero import research_pullback as rp, research_since as rs
        rng, c = random.Random(1), [100.0]
        for _ in range(500):
            c.append(c[-1] * (1 + rng.gauss(0.002, 0.03)))
        days, highs = [f"d{i:04d}" for i in range(len(c))], [x * 1.01 for x in c]
        study = [e["day"] for e in rp.events(days, highs, c) if e["mom"] >= rs.CELL_MOM and not e["up_day"]]
        mine = rs.cell_days(days, highs, c)
        self.assertTrue(study and len(mine) > len(study))
        self.assertEqual([e["day"] for e in mine if e["first"]], study)
        cut = rs.cell_days(days[:300], highs[:300], c[:300])                              # what comes later changes no earlier day
        self.assertEqual([(e["day"], e["mom"], e["from_high"], e["first"]) for e in cut],
                         [(e["day"], e["mom"], e["from_high"], e["first"]) for e in mine if e["i"] < 300])

        class Fake:
            def option_contracts(self, und, **kw):
                self.window = (kw["expiration_date_gte"], kw["expiration_date_lte"])
                return [{"symbol": f"AAA{k}", "strike_price": str(k), "expiration_date": "2026-11-13"} for k in (95, 100, 104, 107)] if kw["status"] == "inactive" else []

            def option_bars(self, syms, start, end, timeframe="1Day"):
                return {s: [{"t": f"2026-11-{d:02d}T05:00:00Z", "c": x} for d, x in ((4, 2.0), (5, 3.0), (6, 4.5), (9, 2.5))] for s in syms}
        f = Fake()
        got = rs.legs(f, "AAA", "2026-11-04", 100.4, ["2026-11-05", "2026-11-06", "2026-11-09", "2026-11-10", "2026-11-11"], {})
        self.assertEqual(f.window, ("2026-11-12", "2026-11-16"))                           # 8 to 12 days out, as the live rule asks
        self.assertEqual({k: v["option"] for k, v in got.items()}, {"atm": "AAA100", "otm3": "AAA104"})
        self.assertEqual((got["atm"]["px"], got["atm"]["path"], got["atm"]["done"]), (2.0, [3.0, 4.5, 2.5, 2.5, 2.5], True))   # no trade: the last close
        self.assertEqual(got["atm"]["traded"], [True, True, True, False, False])           # and which days those were

    def test_the_report_drift_fetch_dates_the_reaction_and_only_looks_ahead_where_it_says(self):
        """12-27 (item 40): hero.research_report_drift stores what a stock did around each release since 2022."""
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from hero import research_report_drift as rd
        S = [f"2022-01-{x:02d}" for x in (3, 4, 5, 6, 7, 10, 11, 12, 13, 14, 18, 19, 20, 21, 24, 25, 26, 27, 28, 31)]
        at = lambda d, h, m: datetime(2022, 1, d, h, m, tzinfo=ZoneInfo("America/New_York"))
        got = [rd.session_of(S, at(*x)) for x in ((19, 7, 0), (19, 9, 30), (19, 15, 59), (19, 16, 0), (17, 11, 0), (21, 17, 0), (31, 16, 0))]
        self.assertEqual(got, [(11, "pre"), None, None, (12, "post"), (10, "pre"), (14, "post"), None])      # 1-17 is a holiday; the last has no session after it
        bars = {d: {"o": 10.0 + i, "c": 10.5 + i, "v": 100} for i, d in enumerate(S)}
        row = dict(zip(rd.COLS, rd.rows_of("AAA", [at(19, 7, 0), at(20, 7, 0)], S, bars)[0]))                # the filing a day later is the same report
        self.assertEqual(len(rd.rows_of("AAA", [at(19, 7, 0), at(20, 7, 0)], S, bars)), 1)
        self.assertEqual((row["day"], row["gap"], row["held"]), ("2022-01-19", round(21 / 20.5 - 1, 4), round(21.5 / 21 - 1, 4)))
        self.assertEqual((row["night"], row["d1"], row["d3"], row["d5"]), tuple(round(x - 1, 4) for x in (22 / 21.5, 22.5 / 22, 24.5 / 22, 26.5 / 22)))
        self.assertEqual(row["adv"], round(sum((10.5 + i) * 100 for i in range(1, 11)) / 10))                # the ten sessions before the reaction
        later = {**bars, S[12]: {"o": 50.0, "c": 60.0, "v": 1}}                                               # what comes after changes no entry condition
        self.assertEqual(rd.rows_of("AAA", [at(19, 7, 0)], S, later)[0][:6], rd.rows_of("AAA", [at(19, 7, 0)], S, bars)[0][:6])
        self.assertEqual(rd.rows_of("AAA", [at(19, 7, 0)], S, {d: b for d, b in bars.items() if d != S[14]}), [])   # a missing price: no row

    def test_pullback_events(self):
        from hero import research_pullback as pb
        n = 120
        closes = [100.0 * (1.01 ** i) for i in range(n)]            # a steady climb: +22% over 20 sessions
        highs = [c * 1.001 for c in closes]
        days = [f"d{i:03d}" for i in range(n)]
        self.assertEqual(pb.events(days, highs, closes), [])      # never 3% under its 20-day high
        closes[100] = closes[99] * 0.95                             # a 5% drop under the high
        for i in range(101, n):
            closes[i] = closes[100]
        highs = [c * 1.001 for c in closes]
        ev = pb.events(days, highs, closes)
        self.assertEqual([e["day"] for e in ev], ["d100", "d105"])   # again five sessions on while the run still counts, then the momentum fades
        e = ev[0]
        self.assertTrue(-0.10 <= e["from_high"] <= -0.03 and e["mom"] >= 0.10 and not e["up_day"])
        self.assertAlmostEqual(e["stock"]["s5"], 0.0)
        rows = [{"day": "d1", "leg": "atm", "from_high": -0.05, "res": {"d5": 0.3}}, {"day": "d1", "leg": "atm", "from_high": -0.08, "res": {"d5": -0.5}},
                {"day": "d2", "leg": "atm", "from_high": -0.04, "res": {"d5": 1.5}}]
        self.assertEqual(pb.pick_series(rows, "atm", "d5"), [-0.5, 1.5])   # the deeper pullback is the day's pick
        self.assertEqual(set(pb.groups(rows)), {"强势股回调 3–10% · 平值", "强势股回调 3–10% · 价外 3%", "　回调 3–6% · 平值", "　回调 6–10% · 平值",
                                                "　前 20 天涨 20% 以上 · 平值", "　当天收阳 · 平值", "　当天收阴 · 平值"})

    def test_earnings_reason_tables_score_calls_against_the_no_skill_controls(self):
        # 10-26: the scorecard's new block, from the three sub-agents' rebuttal of the earnings review
        from hero import research_earnings_forecast as ef
        res = lambda g, up: {"gap": g, "up": up, "move": g, "big": False}
        rows = [{"day": "d1", "symbol": "AAA", "dollar_volume": 9, "result": res(0.05, True), "judgment": {"direction": "up", "confidence": 0.55, "evidence": "profile", "tags": ["profile_bar"]}},
                {"day": "d1", "symbol": "BBB", "dollar_volume": 8, "result": res(-0.06, False), "judgment": {"direction": "up", "confidence": 0.5, "evidence": "default", "tags": ["default"]}},
                {"day": "d1", "symbol": "CCC", "dollar_volume": 7, "result": res(-0.01, False), "judgment": {"direction": "down", "confidence": 0.5, "evidence": "default", "tags": ["default"]}},
                {"day": "d1", "symbol": "DDD", "dollar_volume": 6, "result": res(0.02, True), "judgment": None}]
        jr = [r for r in rows if r["judgment"]]
        md = "\n".join(ef.reason_tables(rows, jr))
        self.assertIn("| 对照：全部判跌 | 4 | 50% | 50% | +0.00% | +0% |", md)
        self.assertIn("| 我们的判断，全部 | 3 | 67% | 33% | +0.00% | +0% |", md)        # AAA +5%, BBB -6%, CCC +1%
        self.assertIn("| 　证据：档案（门槛写清） | 1 | 100% | 100% | +5.00% | +5% |", md)
        self.assertIn("| 　信心 0.5（默认 / 机械） | 2 | 50% | 0% | -2.50% | -5% |", md)
        self.assertIn("| 　开盘动 5% 以上（尾部） | 2 | 50% | 50% | -0.50% | -1% |", md)
        self.assertIn("| default · 涨 | 1 | 0% | 0% | -6.00% | -6% | 再攒 14 次 |", md)
        self.assertEqual(ef.reason_tables(rows, []), [])

    def test_bottom_signals_on_a_synthetic_tape(self):
        # owner, 10-26 (「抄底 我需要个抄底时机 这也是一个 hero 方式」): the market-level dip signals, each once per five sessions
        from hero import research_bottom as rb
        n = 60
        closes = [100.0 + (0.2 if i % 2 else 0.0) for i in range(n)]          # a flat, wiggly tape
        opens = list(closes)
        for k, c in enumerate((99.0, 98.0, 97.0, 96.0)):                        # four straight down closes at 40-43
            closes[40 + k] = c
        closes[44] = 97.5                                                       # the first up close
        for i in range(45, n):
            closes[i] = 97.5
        closes[50] = 94.0                                                       # 3.6% in a day, 6.2% under the 20-session high: dd3 and dd5 cross, bigdown, drop2d
        for i in range(51, n):
            closes[i] = 94.0
        opens = list(closes)
        opens[52] = 92.5                                                        # opens 1.6% under, closes above the open: reclaim
        days = [f"d{i:02d}" for i in range(n)]
        vix = {d: 20.0 for d in days}
        vix["d55"] = 26.0                                                       # 30% above its 10-session low
        got = {(e["day"], e["sig"]) for e in rb.signals(days, opens, closes, "SPY", vix)}
        for want in (("d42", "down3"), ("d43", "down4"), ("d44", "green1"), ("d50", "dd3"), ("d50", "dd5"), ("d50", "bigdown"),
                     ("d50", "drop2d"), ("d52", "reclaim"), ("d55", "vix25"), ("d55", "vix30"), ("d25", "every5")):
            self.assertIn(want, got)
        self.assertNotIn(("d51", "bigdown"), got)                               # flat after the drop
        self.assertNotIn(("d50", "dd8"), got)                                   # 6.2% under the high is not 8%
        self.assertEqual([d for d, s in got if s == "down3"], ["d42"])          # once, not again on d43
        rows = [{"day": "d1", "sig": "dd5", "und": "SPY", "leg": "atm", "res": {"d5": 0.5, "trail2": 0.4}, "res10": {"d5": 0.3, "trail2": 0.2}},
                {"day": "d2", "sig": "dd5", "und": "QQQ", "leg": "atm", "res": {"d5": -0.5, "trail2": -0.5}, "res10": {"d5": -0.6, "trail2": -0.6}}]
        self.assertEqual(rb.series(rows, "dd5", "atm", "d5"), [("d1", 0.5), ("d2", -0.5)])
        self.assertEqual(rb.series(rows, "dd5", "atm", "d5", und="QQQ"), [("d2", -0.5)])
        self.assertIn("跌到 20 日高点下 5% · 平值", rb.groups(rows))
        self.assertIn("　跌到 20 日高点下 5% · SPY · 平值", rb.groups(rows))

    def test_dip_week_broad_pick_and_names(self):
        from hero import research_dip_week_broad as db
        rows = [{"day": "d1", "und": "AAA", "leg": "otm3", "gap": -0.03, "res": {"d5": 0.3}, "res10": {"d5": 0.1}},
                {"day": "d1", "und": "BBB", "leg": "otm3", "gap": -0.06, "res": {"d5": -0.9}, "res10": {"d5": -0.95}},
                {"day": "d2", "und": "AAA", "leg": "otm3", "gap": -0.02, "res": {"d5": 2.0}, "res10": {"d5": 1.6}}]
        self.assertEqual(db.pick_series(rows, "otm3", "d5"), [-0.9, 2.0])
        self.assertEqual(db.pick_series(rows, "otm3", "d5", "res10", {"AAA"}), [0.1, 1.6])   # only the old names
        self.assertTrue(len(db.names()) >= 28)

    def test_vol_regime_split(self):
        from hero import research_vol_regime as vr
        bars = [{"t": f"2026-01-{d:02d}T05:00:00Z", "c": 100.0 * (1.03 if d % 2 else 1.0)} for d in range(1, 31)]
        vol = vr.realised(bars)
        self.assertEqual(len(vol), 10)                                 # 30 bars, 20 moves each
        self.assertTrue(all(v > 0.3 for v in vol.values()))            # 3% swings every day: a wild tape
        f = vr.regime_of(vol, 0.10, 0.136)
        self.assertEqual(f("2026-01-30"), "high")
        self.assertIsNone(f("2026-01-02"))                             # nothing known before it
        xs = [(f"2026-01-{d:02d}", 0.5 if d % 2 else -0.9) for d in range(22, 31)]
        s = vr.split(xs, vol, 0.10, 0.136)
        self.assertIn("high", s)
        self.assertEqual(s["high"]["n"], 9)
        self.assertIn("vol≥15.0%", s)


class ResearchBounce(unittest.TestCase):
    # owner, 10-26 (「AVGO 今天就有很好的机会」「330 CALL 早上好便宜」「今天的」): the sector-bounce day study
    def test_signals_tag_flush_bounces_plain_bounces_and_the_control(self):
        from hero import research_bounce as rb
        n = 30
        days = [f"2026-09-{d:02d}" for d in range(1, n + 1)]
        closes = [100.0] * n
        closes[10], closes[11] = 96.0, 94.0                 # a 6% flush over two sessions (d10, d11)
        opens = list(closes)
        ten = {d: c for d, c in zip(days, closes)}
        ten[days[12]] = closes[12] * 1.015                  # d12: 1.5% above its open after the flush -> bounce1 only
        ten[days[20]] = closes[20] * 1.025                  # d20: 2.5% without a flush -> plain1 (and every10)
        got = {e["day"]: e for e in rb.signals(days, opens, closes, ten)}
        self.assertEqual(got[days[12]]["groups"], ["bounce1"])
        self.assertAlmostEqual(got[days[12]]["drop"], -0.06)
        self.assertEqual(got[days[20]]["groups"], ["plain1", "every10"])
        self.assertEqual(got[days[10]]["groups"], ["every10"])
        self.assertNotIn(days[13], got)                     # flat day: in no group

    def test_exits_take_the_multiple_or_the_close(self):
        from hero import research_bounce as rb
        bars = [{"t": f"2026-10-26T{13 + (m // 60):02d}:{m % 60:02d}:00Z", "c": 1.0, "h": 1.0} for m in range(30, 410)]   # 09:30-15:49 ET in EDT
        for b in bars:
            hhmm = rb.et(b["t"])
            if hhmm >= "11:00":
                b["h"], b["c"] = 2.5, 2.4
            if hhmm >= "15:00":
                b["h"], b["c"] = 1.2, 1.1
        r = rb.exits(1.0, bars, 0.05)
        self.assertAlmostEqual(r["d0"], 1.1 * 0.95 / 1.05 - 1, places=4)   # the 15:50 close
        self.assertAlmostEqual(r["take2"], 2 * 0.95 - 1, places=4)         # 2.5 >= 2 x 1.05: took the double
        self.assertAlmostEqual(r["take3"], r["d0"], places=4)              # never 3 x 1.05
        self.assertEqual(rb.exits(1.0, [], 0.05), {})
        rows = [{"day": "d1", "und": "AVGO", "u10": 0.02, "leg": "otm06", "groups": ["bounce1"], "res": {"d0": 3.0}, "dte": 0},
                {"day": "d1", "und": "NVDA", "u10": 0.01, "leg": "otm06", "groups": ["bounce1"], "res": {"d0": 0.5}, "dte": 0},
                {"day": "d2", "und": "AVGO", "u10": 0.0, "leg": "otm06", "groups": ["plain1"], "res": {"d0": -0.9}, "dte": 4}]
        self.assertEqual(rb.series(rows, "bounce1", "otm06", "d0"), [("d1", 3.0)])            # the leader of the bounce
        gs = rb.groups(rows)
        self.assertEqual(len(gs["板块被砸后的反弹日（10:00 离开盘 ≥1%） · 价外 0.6%"]), 2)
        self.assertEqual(len(gs["　被砸后反弹（≥1%）· 当天到期 · 价外 0.6%"]), 2)
        self.assertIn("| 板块被砸后的反弹日（10:00 离开盘 ≥1%） | 2 | +175% | 1 | 0 | 0 | 0 |", rb.multiples(rows))


class ResearchBottomLong(unittest.TestCase):
    # owner, 10-26 (「抄底是可以选择呆久一点的 可以模拟用 2000 抄底 回测」): the bottom signals held weeks, $2,000 to 5x
    def test_exits_over_twenty_sessions_and_the_five_x_hero_game(self):
        from hero import research_bottom_long as bl
        path = [1.0] * 4 + [1.5] + [1.0] * 4 + [2.2] + [3.3] + [1.9] + [1.0] * 8      # 20 sessions: 2x on day 10, 3x on day 11, then down
        r = bl.exits(1.0, path, True, 0.0)
        self.assertEqual((r["d5"], r["d10"], r["d20"]), (0.5, 1.2, 0.0))
        self.assertEqual((r["take2"], r["take3"]), (1.2, 2.3))                        # the first close at or over the multiple
        self.assertAlmostEqual(r["trail2"], 0.9)                                       # armed at 2.2, best 3.3, out at 1.9 (<= 60% of best)
        short = bl.exits(1.0, [1.0, 1.1, 1.2], False, 0.0)                              # not done: only what is known
        self.assertEqual(short, {})
        self.assertEqual(bl.exits(1.0, [1.0] * 6, True, 0.05)["d5"], round(0.95 - 1, 4))
        closes = [100.0] * 5 + [110.0] * 10 + [120.0] * 10
        self.assertEqual(bl.letf_hold(closes, 4), {"d10": 0.1, "d20": 0.2})
        self.assertEqual(bl.letf_hold(closes, 20), {})                                # not enough sessions after it
        rows = [{"day": f"d{i:02d}", "und": "SMH", "sig": "down3", "leg": "atm", "res": {"d20": 4.0 if i % 2 else -0.5}} for i in range(20)]
        self.assertEqual(len(bl.series(rows, "down3", "atm", "d20")), 20)
        out, md = bl.hero_table(rows)
        self.assertIn("$2,000 起步、到 $10,000（5 倍）", md)
        self.assertTrue(any(v["full"]["heroes"] >= 1 for v in out.values()))         # +400% trades all in reach 5x at once


class ResearchBottomDeep(unittest.TestCase):
    # owner, 10-26 (「你回测吧 这需要更多的回测 因为不知道真正的底 所以时间要久一点」)
    def test_events_tag_streaks_depth_and_the_ladder(self):
        from hero import research_bottom_deep as bd
        n = 320
        closes = [100.0 + (0.2 if i % 2 else 0.0) for i in range(n)]
        for k, c in enumerate((99.0, 98.0, 97.0, 96.0, 95.0, 94.0)):          # six straight down closes at 270-275
            closes[270 + k] = c
        for i, c in zip(range(276, 280), (93.5, 93.0, 92.5, 92.0)):          # the slide goes on to 92
            closes[i] = c
        closes[280] = 93.0                                                    # the first up close after the slide
        for i in range(281, n):
            closes[i] = 100.0
        lev = [c * 3 - 200.0 for c in closes]                                 # a crude 3x: 100 -> 100, 94 -> 82 (-18%)
        days = [f"d{i:03d}" for i in range(n)]
        got = {e["day"]: e for e in bd.events(days, closes, lev)}
        self.assertIn("day3", got["d272"]["tags"]); self.assertIn("day4", got["d273"]["tags"]); self.assertIn("day5", got["d274"]["tags"])
        self.assertIn("day6p", got["d275"]["tags"])
        self.assertNotIn("day3deep", got["d272"]["tags"])                     # only 3% under the 20-session high
        self.assertIn("green1", got["d280"]["tags"])
        e = got["d272"]
        self.assertAlmostEqual(e["mae20"], 92.0 / 97.0 - 1, places=4)          # the slide went on to 92
        self.assertEqual(e["days_to_low"], 7)
        self.assertAlmostEqual(e["f20"], 100.0 / 97.0 - 1, places=4)
        self.assertEqual(e["ladder_spent"], 1.0)                              # the ladder is on the 3x fund: 91 -> 82 -> 76, both levels came
        self.assertGreater(e["ladder20"], e["l20"])                           # averaging down beat buying all at the signal
        self.assertIn("every5", got["d260"]["tags"])
        self.assertEqual(bd.ladder_option({"entry": 1.0, "path": [1.0] * 19 + [2.0]}, None, 2), round((2.0 * 0.95 / 1.05 - 1) / 2, 4))
        self.assertIsNone(bd.ladder_option({"entry": 1.0, "path": [1.0] * 5}, None, 2))
        r = bd.exits(1.0, [1.0] * 9 + [2.5] + [1.5] * 20, True, 0.0)
        self.assertEqual((r["d10"], r["d20"], r["d30"]), (1.5, 0.5, 0.5))
        self.assertAlmostEqual(r["trail2"], 0.5)                              # armed at 2.5, out at 1.5 (<= 60% of 2.5)



class ResearchBottomTwoMonths(unittest.TestCase):
    # owner, 10-27 (「回测下低点 买期权拿两个月」)
    def test_events_add_the_two_month_path_and_the_control(self):
        from hero import research_bottom_2m as b2
        n = 360
        closes = [100.0 + (0.2 if i % 2 else 0.0) for i in range(n)]
        for k, c in enumerate((99.0, 98.0, 97.0)):                            # three straight down closes at 270-272
            closes[270 + k] = c
        for i, c in zip(range(273, 280), (96.0, 95.0, 94.0, 93.5, 93.0, 92.5, 92.0)):   # the slide goes on to 92 (day 10)
            closes[i] = c
        for i in range(280, n):
            closes[i] = 100.0 + (i - 280) * 0.1                               # then a slow climb
        lev = [c * 3 - 200.0 for c in closes]
        days = [f"d{i:03d}" for i in range(n)]
        got = {e["day"]: e for e in b2.events(days, closes, lev)}
        e = got["d272"]
        self.assertIn("day3", e["tags"])
        self.assertAlmostEqual(e["mae42"], 92.0 / 97.0 - 1, places=4)          # the two-month window finds the real low
        self.assertEqual(e["days_to_low42"], 7)
        self.assertAlmostEqual(e["f42"], closes[272 + 42] / 97.0 - 1, places=4)
        self.assertAlmostEqual(e["f63"], closes[272 + 63] / 97.0 - 1, places=4)
        self.assertAlmostEqual(e["l42"], lev[272 + 42] / lev[272] - 1, places=4)
        self.assertIn("every10", got["d260"]["tags"]); self.assertNotIn("every10", got["d265"]["tags"])

    def test_monthlies_and_exits(self):
        from hero import research_bottom_2m as b2
        self.assertEqual(b2.monthlies("2026-10-27"), ["2027-01-15", "2027-02-19"])        # 80 and 115 days out
        self.assertEqual(b2.monthlies("2024-04-01"), ["2024-06-21", "2024-07-19"])
        self.assertEqual(b2.monthlies("2024-04-01", 20, 40), [])                           # no third Friday in a short window
        r = b2.exits(1.05, [1.0] * 20 + [2.5] + [1.4] * 21 + [3.3] * 21, True, 0.05)
        self.assertAlmostEqual(r["d21"], 2.5 * 0.95 / 1.05 - 1, places=4)
        self.assertAlmostEqual(r["d42"], 1.4 * 0.95 / 1.05 - 1, places=4)
        self.assertAlmostEqual(r["d63"], 3.3 * 0.95 / 1.05 - 1, places=4)                  # the third month is where it paid
        self.assertAlmostEqual(r["trail42"], r["d42"], places=4)                           # armed at 2.5, out at 1.4 (<= 60% of 2.5)
        self.assertAlmostEqual(r["take3_42"], r["d42"], places=4)                          # 3x never came within 42 sessions
        r = b2.exits(1.05, [1.0] * 5 + [3.2] + [0.5] * 60, True, 0.05)
        self.assertAlmostEqual(r["take3_42"], 3 * 0.95 - 1, places=4)                      # the 3x limit fills on session 6
        self.assertEqual(b2.exits(1.05, [1.0] * 10, False, 0.05), {})                     # an unfinished path has no exits yet
        path, done = b2.option_path(1.0, {"d1": 1.2, "d3": 0.0}, ["d1", "d2", "d3", "d4"], "d3", 100.0, {"d3": 101.0})
        self.assertEqual((path, done), ([1.2, 1.2, 0.0], True))                           # held to expiry, the bar wins over intrinsic

    def test_legs_prefer_the_monthly_with_a_bar_and_cache_lookups(self):
        from hero import research_bottom_2m as b2

        class Client:
            def __init__(self):
                self.calls = []

            def option_contracts(self, und, **p):
                self.calls.append(("contracts", p["expiration_date_lte"]))
                exp = p["expiration_date_lte"]
                return [{"symbol": f"{und}{exp}C{k}", "strike_price": str(k), "expiration_date": exp} for k in range(90, 125, 5)]

            def option_bars(self, syms, start, end, timeframe="1Day"):
                self.calls.append(("bars", tuple(syms)))
                out = {}
                for s in syms:
                    if "2024-06-21" in s:
                        continue                                              # the June monthly never traded that day
                    out[s] = [{"t": f"2024-04-0{d}T00:00:00Z", "c": 2.0 + d} for d in range(1, 8)]
                return out

            def clock(self):
                return {"is_open": False}

        c, misses, cache = Client(), {}, {}
        sessions = [f"2024-04-0{d}" for d in range(2, 8)]
        got = b2.legs(c, "SPY", "2024-04-01", 100.0, "2024-04-07", sessions, {}, b2.Pace(c), misses, cache)
        self.assertEqual(set(got), {"atm", "otm5", "otm10"})
        self.assertTrue(all(v["expiry"] == "2024-07-19" for v in got.values()))           # fell through to the July monthly
        self.assertEqual((got["atm"]["option"], got["otm5"]["option"], got["otm10"]["option"]),
                         ("SPY2024-07-19C100", "SPY2024-07-19C105", "SPY2024-07-19C110"))
        self.assertEqual(got["atm"]["entry"], 3.0)
        self.assertEqual(misses, {})
        n = len(c.calls)
        again = b2.legs(c, "SPY", "2024-04-01", 100.0, "2024-04-07", sessions, {}, b2.Pace(c), misses, cache)
        self.assertEqual(len(c.calls), n)                                                 # contracts and bars came from the cache
        self.assertEqual(again["atm"]["option"], got["atm"]["option"])


class ResearchBottomSemi(unittest.TestCase):
    # owner, 10-27 (「你可以拿半导体的知名股票做下回测」)
    def test_depth_tags_fire_once_per_level_and_the_controls(self):
        from hero import research_bottom_semi as bs
        n = 360
        closes = [100.0 + (0.3 if i % 2 else 0.0) for i in range(n)]
        slide = (97.0, 94.0, 91.0, 88.0, 86.0, 83.0, 81.0, 79.0, 78.0, 80.0)            # -3% a day from 100.3 to 78, then green
        for k, c in enumerate(slide):
            closes[270 + k] = c
        for i in range(280, n):
            closes[i] = 90.0 + (i - 280) * 0.5
        days = [f"d{i:03d}" for i in range(n)]
        got = {e["day"]: e for e in bs.events(days, closes)}
        self.assertIn("dd8", got["d272"]["tags"]); self.assertNotIn("dd8", got.get("d273", {"tags": []})["tags"])   # 91 is the first close 8% under 100.3
        self.assertIn("day3", got["d272"]["tags"]); self.assertIn("day3deep", got["d272"]["tags"])
        self.assertNotIn("day3deep15", got["d272"]["tags"])
        self.assertIn("dd15", got["d275"]["tags"]); self.assertNotIn("dd15", got.get("d274", {"tags": []})["tags"])   # 83 is the first 15% under (85.26)
        self.assertIn("dd20", got["d277"]["tags"])                                                 # 79 is the first 20% under (80.24)
        self.assertNotIn("dd20", got.get("d278", {"tags": []})["tags"])
        self.assertIn("green1", got["d279"]["tags"])
        e = got["d272"]
        self.assertAlmostEqual(e["mae42"], 78.0 / 91.0 - 1, places=4)
        self.assertEqual(e["days_to_low42"], 6)
        self.assertAlmostEqual(e["f42"], closes[272 + 42] / 91.0 - 1, places=4)
        self.assertIn("every20", got["d260"]["tags"]); self.assertIn("every5", got["d260"]["tags"])
        self.assertNotIn("every20", got["d265"]["tags"])

    def test_cost_table_and_series_take_one_name_a_day(self):
        from hero import research_bottom_semi as bs
        rows = [{"und": "NVDA", "leg": "atm", "tags": ["dd8"], "day": "2025-01-02", "cost": 1800.0, "res": {"d42": 0.5}},
                {"und": "NVDA", "leg": "atm", "tags": ["dd8"], "day": "2025-03-02", "cost": 2400.0, "res": {"d42": -0.5}},
                {"und": "NVDA", "leg": "otm5", "tags": ["dd8"], "day": "2025-01-02", "cost": 1200.0, "res": {"d42": 0.9}},
                {"und": "MU", "leg": "atm", "tags": ["dd8"], "day": "2025-01-02", "cost": 9000.0, "res": {"d42": 2.0}}]
        md = bs.cost_table(rows)
        self.assertIn("| NVDA | 2 | $2,100 | $1,200 | — | 50% |", md)
        self.assertIn("| MU | 1 | $9,000 | — | — | 0% |", md)
        self.assertEqual(bs.series(rows, "dd8", "atm", "d42"), [0.5, -0.5])                      # NVDA comes before MU on the same day


class ResearchBottomSpread(unittest.TestCase):
    # owner, 10-27 (「再开另一个回测 垂直价差 5 的距离」)
    def test_spread_path_caps_at_the_width_and_settles_at_expiry(self):
        from hero import research_bottom_spread as sp
        long = {"d1": 6.0, "d2": 9.0, "d4": 12.0}
        short = {"d1": 4.0, "d2": 5.0, "d3": 5.5}
        path, done = sp.spread_path(2.0, long, short, ["d1", "d2", "d3", "d4", "d5"], "d5", 100.0, {"d5": 103.0})
        self.assertEqual(path, [2.0, 4.0, 3.5, 5.0, 3.0])                      # d3 keeps the long's last close; d4 capped at $5; d5 intrinsic 3
        self.assertTrue(done)
        path, done = sp.spread_path(2.0, {"d1": 1.0}, {"d1": 0.4}, ["d1", "d2"], "d9", 100.0, {})
        self.assertEqual((path, done), ([0.6, 0.6], False))
        r = sp.exits(2.1, [2.0] * 20 + [3.0] + [4.2] * 21 + [2.5] * 21, True, 0.05)
        self.assertAlmostEqual(r["d21"], 3.0 * 0.95 / 2.1 - 1, places=4)
        self.assertAlmostEqual(r["d42"], 4.2 * 0.95 / 2.1 - 1, places=4)
        self.assertAlmostEqual(r["d63"], 2.5 * 0.95 / 2.1 - 1, places=4)
        self.assertAlmostEqual(r["take80"], 4.0 * 0.95 / 2.1 - 1, places=4)   # sold at $4 the first time the spread got there
        self.assertEqual(sp.exits(2.1, [2.0] * 5, False, 0.05), {})

    def test_legs_need_the_exact_five_dollar_step_and_both_bars(self):
        from hero import research_bottom_spread as sp

        class Client:
            def __init__(self):
                self.calls = []

            def option_contracts(self, und, **p):
                exp = p["expiration_date_lte"]
                step = 5 if exp == "2024-07-19" else 10                       # June's grid has no $5 step
                return [{"symbol": f"{und}{exp}C{k}", "strike_price": str(k), "expiration_date": exp} for k in range(80, 131, step)]

            def option_bars(self, syms, start, end, timeframe="1Day"):
                self.calls.append(tuple(syms))
                px = {"C100": 7.0, "C105": 4.5, "C110": 2.5, "C115": 1.3}
                return {s: [{"t": "2024-04-01T00:00:00Z", "c": px[s[-4:]]}, {"t": "2024-04-02T00:00:00Z", "c": px[s[-4:]] * 1.5}]
                        for s in syms if s[-4:] in px}

            def clock(self):
                return {"is_open": False}

        c, misses, cache = Client(), {}, {}
        got = sp.legs(c, "NVDA", "2024-04-01", 100.0, "2024-04-03", ["2024-04-02", "2024-04-03"], {}, sp.Pace(c), misses, cache)
        self.assertEqual(set(got), {"atm5", "otm5"})
        self.assertEqual((got["atm5"]["k1"], got["atm5"]["k2"], got["atm5"]["expiry"]), (100.0, 105.0, "2024-07-19"))
        self.assertEqual((got["otm5"]["k1"], got["otm5"]["k2"]), (105.0, 110.0))
        self.assertAlmostEqual(got["atm5"]["entry"], 2.5); self.assertEqual(got["atm5"]["max_x"], 2.0)
        self.assertEqual(got["atm5"]["path"][0], 3.75)                          # both legs x1.5 the next day: 10.5 - 6.75
        self.assertEqual(misses.get("no_width"), 2)                             # June's $10 grid was skipped for both spreads
        self.assertEqual(len(c.calls), 1)                                       # one bars call for the four legs


class ResearchBottomLedger(unittest.TestCase):
    # owner, 10-27 (「回测下1000 开局 最终会是多少钱」)
    def test_replay_skips_what_it_cannot_afford_and_one_bet_per_name(self):
        from hero import research_bottom_ledger as bl
        rows = [{"day": "2024-03-01", "und": "SMH", "tags": ["dd8"], "leg": "atm", "entry": 4.0, "expiry": "2024-07-19", "res": {"d63": 1.0}},
                {"day": "2024-03-05", "und": "SMH", "tags": ["dd8"], "leg": "atm", "entry": 4.0, "expiry": "2024-07-19", "res": {"d63": 5.0}},   # SMH already held: skipped
                {"day": "2024-03-06", "und": "QQQ", "tags": ["dd8"], "leg": "atm", "entry": 9.0, "expiry": "2024-07-19", "res": {"d63": 1.0}},   # $945 > $580 left: unaffordable
                {"day": "2024-07-01", "und": "SMH", "tags": ["dd8"], "leg": "atm", "entry": 4.0, "expiry": "2024-10-18", "res": {"d63": -0.5}},
                {"day": "2024-03-06", "und": "QQQ", "tags": ["day3"], "leg": "atm", "entry": 1.0, "expiry": "2024-07-19", "res": {"d63": 0.1}}]
        trs = bl.trades(rows, ("atm",), "dd8", "d63", ("SMH", "QQQ"))
        self.assertEqual([t["und"] for t in trs], ["SMH", "SMH", "QQQ", "SMH"])
        self.assertEqual(trs[0]["cost"], 420.0); self.assertEqual(trs[0]["back"], "2024-05-31")          # 91 days, before the expiry
        r = bl.replay(trs, 1000.0, 1.0)
        self.assertEqual((r["taken"], r["skipped"]), (2, 1))
        self.assertEqual(r["final"], 1000.0 - 840.0 + 1680.0 - 1680.0 + 840.0)                             # 2 x $420 doubled, then 4 x $420 halved
        self.assertEqual((r["years"], r["peak"]), ({"2024": 1000.0}, 1840.0))                                   # the year ends where the last exit left it
        self.assertEqual(r["best"], (840.0, "SMH", "2024-03-01")); self.assertEqual(r["worst"], (-840.0, "SMH", "2024-07-01"))
        self.assertEqual(bl.slots(trs), 2)                                                                  # the two SMH trades do not overlap, the rest do
        h = bl.replay(trs, 1000.0, 0.5)
        self.assertEqual((h["taken"], h["skipped"], h["final"]), (2, 1, 1210.0))                               # half of $580 does not buy a $945 QQQ call either; one lot each way
        s = bl.resample(trs, 1000.0, 1.0, sims=50)
        self.assertEqual((s["rounds"], s["pool"]), (2, 4))
        self.assertTrue(s["p10"] <= s["median"] <= s["p90"])

    def test_price_replay_compounds_without_overlap(self):
        from hero import research_bottom_ledger as bl
        evs = [{"day": "2017-02-01", "und": "SMH", "tags": ["dd8"], "l63": 0.5}, {"day": "2017-03-01", "und": "SMH", "tags": ["dd8"], "l63": 9.0},
               {"day": "2017-08-01", "und": "SMH", "tags": ["dd8"], "l63": -0.5}, {"day": "2017-08-01", "und": "QQQ", "tags": ["dd8"], "l63": 9.0}]
        p = bl.price_replay(evs, "SMH", "dd8", "l63", 1000.0)
        self.assertEqual((p["taken"], p["final"]), (2, 750.0))                                              # March's signal fell inside February's hold
        self.assertEqual(p["max_dd"], -0.5)


class ResearchEarningsOvershoot(unittest.TestCase):
    # owner, 10-28 (「所以同时买还是会赚的」「明天开盘会继续跌吗」「自己选个大研究去做」)
    def test_straddle_floor_and_groups(self):
        from hero import research_earnings_overshoot as eo
        evs = [{"symbol": "NVDA", "reaction_day": "2024-02-22", "gap": 0.12, "move": 0.16, "implied_move": 0.08, "cheapness": 0.9,
                "mom126": 0.5, "timing": "after close", "expiry": "2024-02-23"},
               {"symbol": "JPM", "reaction_day": "2024-04-12", "gap": -0.01, "move": 0.02, "implied_move": 0.04, "cheapness": 1.5,
                "mom126": -0.1, "timing": "before open", "expiry": "2024-04-12"},
               {"symbol": "KO", "reaction_day": "2024-04-30", "gap": 0.01, "move": 0.01}]                  # no straddle priced
        rows = eo.straddle_rows(evs)
        self.assertEqual([r["symbol"] for r in rows], ["NVDA", "JPM"])
        self.assertAlmostEqual(rows[0]["open"], 0.5); self.assertAlmostEqual(rows[0]["close"], 1.0)        # |12%| / 8% - 1, |16%| / 8% - 1
        self.assertAlmostEqual(rows[1]["open"], -0.75); self.assertAlmostEqual(rows[1]["close"], -0.5)
        self.assertEqual((rows[0]["group"], rows[0]["same_day"], rows[1]["same_day"]), ("芯片", False, True))
        self.assertEqual(eo.ratio_label(0.4), "没超过定价"); self.assertEqual(eo.ratio_label(1.7), "定价的 1.5–2 倍")
        self.assertEqual(eo.ratio_label(3.0), "定价的 2 倍以上"); self.assertIsNone(eo.ratio_label(None))

    def test_forward_is_from_the_reaction_close_and_net_of_spy(self):
        from hero import research_earnings_overshoot as eo
        days = ["2024-02-21", "2024-02-22", "2024-02-23", "2024-02-26"]
        bars = {"NVDA": {d: {"o": o, "c": c} for d, o, c in zip(days, (90, 110, 116, 120), (100, 116, 118, 124))},
                "SPY": {d: {"o": 1, "c": c} for d, c in zip(days, (500, 500, 505, 510))}}
        evs = [{"symbol": "NVDA", "reaction_day": "2024-02-22", "gap": 0.10, "move": 0.16, "implied_move": 0.08},
               {"symbol": "NVDA", "reaction_day": "2024-03-01", "gap": 0.01, "move": 0.01}]                    # no bar that day: dropped
        fw = eo.forward(evs, bars, horizons=(1, 2, 5))
        self.assertEqual(len(fw), 1)
        r = fw[0]
        self.assertTrue(r["held"])                                                                          # closed 116 above its 110 open, in the move's direction
        self.assertAlmostEqual(r["ratio"], 2.0)
        self.assertAlmostEqual(r["fwd"][1], 118 / 116 - 1); self.assertAlmostEqual(r["exc"][1], 118 / 116 - 1 - 0.01)
        self.assertAlmostEqual(r["exc"][2], 124 / 116 - 1 - 0.02)
        self.assertNotIn(5, r["fwd"])                                                                       # not enough days yet
        down = eo.forward([{"symbol": "NVDA", "reaction_day": "2024-02-23", "gap": -0.05, "move": -0.04}], bars, horizons=(1,))[0]
        self.assertEqual(down["sign"], -1); self.assertFalse(down["held"])                                  # fell, but closed above its open


class ResearchBeatDrift(unittest.TestCase):
    # owner, 10-28 (「自己选个大研究去做」): the option version of the chip / AI-hardware beat drift
    def test_events_tags_and_groups(self):
        from hero import research_beat_drift as bd
        rep = {"events": [
            {"symbol": "NVDA", "reaction_day": "2024-02-22", "move": 0.16, "implied_move": 0.08},    # 2x up, chips
            {"symbol": "NVDA", "reaction_day": "2023-11-22", "move": 0.16, "implied_move": 0.08},    # before options data
            {"symbol": "JPM", "reaction_day": "2024-04-12", "move": 0.07, "implied_move": 0.04},     # 1.75x up, banks
            {"symbol": "MU", "reaction_day": "2024-06-27", "move": -0.07, "implied_move": 0.04},     # 1.75x down, chips
            {"symbol": "AMD", "reaction_day": "2024-07-31", "move": 0.03, "implied_move": 0.06},     # under the price: dropped
            {"symbol": "KO", "reaction_day": "2024-07-23", "move": 0.03}]}                           # no straddle: dropped
        evs = bd.events(rep)
        self.assertEqual([(e["und"], e["kind"], e["ratio"], e["group"]) for e in evs],
                         [("NVDA", "C", 2.0, "芯片"), ("JPM", "C", 1.75, "银行 / 支付"), ("MU", "P", 1.75, "芯片")])
        rows = [{**e, "leg": leg, "day": "x", "res": {}} for e in evs for leg in ("atm", "otm5")]
        g = bd.groups(rows)
        self.assertEqual([r["und"] for r in g["芯片 / AI 硬件 涨超定价 1.5 倍 · 平值看涨"]], ["NVDA"])
        self.assertEqual([r["und"] for r in g["　其中 2 倍以上 · 价外 5%"]], ["NVDA"])
        self.assertEqual([r["und"] for r in g["对照：其他板块 涨超定价 1.5 倍 · 平值看涨"]], ["JPM"])
        self.assertEqual([r["und"] for r in g["对照：芯片 / AI 硬件 跌超定价 1.5 倍 · 平值看跌"]], ["MU"])

    def test_exits_hold_twenty_sessions_and_report_the_tenth(self):
        from hero import research_beat_drift as bd
        days = [{"o": 1.0, "c": 1.0 + 0.05 * i} for i in range(25)]                                  # creeps up 5c a day
        res = bd.exits(1.0, days)
        self.assertAlmostEqual(res["close_d10"], round(1.45 * 0.9 - 1, 4))                           # 10th close 1.45, sold 10% under
        self.assertAlmostEqual(res["close_d20"], round(1.95 * 0.9 - 1, 4))                           # 20th close 1.95, never 2x
        self.assertEqual(res["take2"], res["close_d20"])
        self.assertIsNone(bd.exits(1.0, []))

    def test_monthly_expiry_and_a_later_entry(self):
        from datetime import date as _d
        from hero import research_beat_drift as bd
        self.assertTrue(bd.third_friday(_d(2024, 3, 15))); self.assertFalse(bd.third_friday(_d(2024, 3, 22)))
        mins = {"10:41": {"c": 2.0}, "11:30": {"c": 3.0}}
        self.assertEqual(bd.entry(mins)[0], "10:41")                                                     # the first trade within the hour
        self.assertIsNone(bd.entry({"11:30": {"c": 3.0}}))


class ResearchLowIv(unittest.TestCase):
    # owner, 10-29 (「做个测试 iv 低是机会吗」)
    def test_rows_price_the_options_off_vix_and_rank_it(self):
        import math
        from hero import research_low_iv as li
        days = [f"2000-{1 + k // 28:02d}-{1 + k % 28:02d}" for k in range(330)]
        spx = {d: 100.0 for d in days}
        vix = {d: 20.0 for d in days}
        vix[days[280]] = 10.0                                                                              # the lowest of the year
        spx[days[280 + li.H]] = 110.0                                                                      # +10% over the 21 sessions
        rs = li.rows(spx, vix, start="1900-01-01")
        r = next(x for x in rs if x["day"] == days[280])
        self.assertEqual(r["rank"], 0.0)
        cost = 0.8 * 0.10 * math.sqrt(30 / 365)
        self.assertAlmostEqual(r["straddle"], 0.10 / cost - 1)
        self.assertAlmostEqual(r["call"], 0.10 / (cost / 2) - 1); self.assertAlmostEqual(r["put"], -1.0)
        self.assertEqual(len(li.monthly(rs)), len(range(0, len(rs), li.H)))                               # one sample every 21 sessions


class ResearchMag7Iv(unittest.TestCase):
    # owner, 10-29 (「但如果是mag7 iv 低呢」)
    def test_pick_pair_prefers_the_monthly_and_a_strike_with_both_legs(self):
        from hero import research_mag7_iv as m7
        cs = [{"expiration_date": "2024-03-08", "type": "call", "strike_price": "100", "symbol": "W100C"},
              {"expiration_date": "2024-03-08", "type": "put", "strike_price": "100", "symbol": "W100P"},
              {"expiration_date": "2024-03-15", "type": "call", "strike_price": "100", "symbol": "M100C"},     # no put at 100
              {"expiration_date": "2024-03-15", "type": "call", "strike_price": "102.5", "symbol": "M102C"},
              {"expiration_date": "2024-03-15", "type": "put", "strike_price": "102.5", "symbol": "M102P"}]
        self.assertEqual(m7.pick_pair(cs, 100.4), ("M102C", "M102P", "2024-03-15", 102.5))
        self.assertIsNone(m7.pick_pair([], 100.0))

    def test_trade_and_ranks(self):
        from hero import research_mag7_iv as m7
        c = [{"t": f"2024-03-{d:02d}T00:00:00Z", "c": v} for d, v in ((1, 2.0), (4, 3.0), (5, 4.0))]
        p = [{"t": f"2024-03-{d:02d}T00:00:00Z", "c": v} for d, v in ((1, 2.0), (4, 1.0), (5, 0.5))]
        t = m7.trade(c, p, "2024-03-01", hold=2)
        self.assertEqual(t["out"], "2024-03-05")
        self.assertAlmostEqual(t["straddle"], (4.0 * 0.98 + 0.5 * 0.98) / (2.04 + 2.04) - 1)                # sold 2% under, bought 2% over
        self.assertAlmostEqual(t["call"], 3.92 / 2.04 - 1); self.assertEqual(t["mid"], 4.0)
        self.assertIsNone(m7.trade(c, p, "2024-02-28"))
        rows = [{"und": "AAPL", "day": f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}", "iv": 0.2 + 0.01 * i} for i in range(30)]
        m7.ranks(rows, n=50)
        self.assertIsNone(rows[10]["rank"]); self.assertEqual(rows[25]["rank"], 1.0)                       # higher than all 25 before it
        self.assertEqual((rows[0]["tercile"], rows[15]["tercile"], rows[29]["tercile"]), ("低", "中", "高"))


class EarningsSignals(unittest.TestCase):
    def test_beat_and_held(self):
        from hero.earnings_signals import markdown, signals
        rep = {"reports": [
            {"symbol": "MU", "reaction_day": "2026-10-29", "implied_move": 0.08, "weekly": True,
             "result": {"gap": 0.06, "move": 0.13}},                      # chip, 1.6x implied: beat
            {"symbol": "KO", "reaction_day": "2026-10-29", "implied_move": 0.03, "weekly": True,
             "result": {"gap": 0.11, "move": 0.12}},                      # opened +11%, closed above the open: held
            {"symbol": "XYZ", "reaction_day": "2026-10-29", "implied_move": 0.05, "weekly": False,
             "result": {"gap": 0.12, "move": 0.08}},                      # gave back part of the gap: nothing
            {"symbol": "AMD", "reaction_day": "2026-10-29", "implied_move": 0.10, "weekly": True,
             "result": {"gap": 0.05, "move": 0.12}},                      # chip but only 1.2x: nothing
            {"symbol": "NVDA", "reaction_day": "2026-10-30", "implied_move": 0.07}]}   # not scored yet
        rows = signals(rep)
        self.assertEqual([r["symbol"] for r in rows], ["MU", "KO"])
        self.assertEqual(rows[0]["signals"], ["beat"])
        self.assertEqual(rows[1]["signals"], ["held"])
        self.assertIn("1.6×", markdown(rows))
        self.assertIn("没有符合条件", markdown([]))


class ResearchSupport(unittest.TestCase):
    # owner, 10-29 (「那要研究下」: do support levels hold?)
    @staticmethod
    def bar(d, o, h, l, c, v=100):
        return {"d": d, "o": o, "h": h, "l": l, "c": c, "v": v}

    def test_pivots_and_stop(self):
        from hero import research_support as rs
        ls = [10, 9, 8, 7, 6, 5, 6, 7, 8, 9, 10, 11]
        bars = [self.bar(f"2020-01-{i + 1:02d}", x + 1, x + 2, x, x + 1) for i, x in enumerate(ls)]
        self.assertEqual(rs.pivots(bars), [5])
        flat = [self.bar(f"2020-02-{i + 1:02d}", 100, 101, 99, 100) for i in range(25)]
        flat[0] = self.bar("2020-02-01", 100, 101, 94, 100)     # buy at 98 (limit); low 94 < stop 93.1? no -> held
        res = rs.outcome(flat, 0, 98)
        self.assertTrue(res["held"])
        self.assertAlmostEqual(res["r20"], 100 / 98 - 1)
        flat[3] = self.bar("2020-02-04", 90, 91, 89, 90)        # gaps under the stop: out at the open
        self.assertAlmostEqual(rs.outcome(flat, 0, 98)["stop20"], 90 / 98 - 1)
        flat[0] = self.bar("2020-02-01", 96, 101, 90, 95)       # opened below the level: bought at 96, stopped the same day
        res = rs.outcome(flat, 0, 98)
        self.assertFalse(res["held"])
        self.assertAlmostEqual(res["stop20"], -rs.STOP)

    def test_scan_finds_a_touch_and_a_control(self):
        from hero import research_support as rs
        bars = []
        for i in range(400):
            px = 100 + (i % 40 if (i // 40) % 2 == 0 else 40 - i % 40) * 0.5     # a zigzag: swing lows near 100
            bars.append(self.bar(f"d{i:04d}", px, px + 1, px - 1, px))
        events, control = rs.scan("XYZ", bars)
        self.assertTrue(any(e["type"] == "pivot" for e in events))
        e = next(e for e in events if e["type"] == "pivot")
        self.assertGreaterEqual(e["depth"], rs.APPROACH * 0.99)
        rs.attach_control(events, {"XYZ": control})
        self.assertTrue(all("ctrl" in x for x in events))

    def test_long_holds_only_when_the_bars_reach(self):
        from hero import research_support as rs
        bars = [self.bar(f"d{i:04d}", 100 + i, 101 + i, 99 + i, 100 + i) for i in range(80)]
        res = rs.outcome(bars, 5, 104)
        self.assertAlmostEqual(res["r60"], bars[65]["c"] / 104 - 1)
        self.assertIsNone(res["r120"])
        base = rs.baseline({"X": [self.bar(f"d{i:04d}", 100, 101, 99, 100 + i) for i in range(rs.WARM + 300)]})
        self.assertGreater(base["r250"], base["r20"])


class ResearchWeeklyTrail(unittest.TestCase):
    # owner, 10-29 (「今天都有机会」: the DDOG weekly call doubled, then expired near zero)
    def test_trail_sells_after_a_double_gives_back_40pct(self):
        from hero import research_weekly as w
        m = {"2026-01-05 10:00": {"c": 1.0}, "2026-01-06 11:00": {"c": 2.5, "h": 2.6},     # cost 1.10; a 2.5 close arms it
             "2026-01-07 11:00": {"c": 1.4}, "2026-01-08 15:50": {"c": 0.2}}              # 1.4 <= 0.6 x 2.5: out at 1.4
        self.assertAlmostEqual(w.buy_trade(m, None, "2026-01-08 15:50", 0.4), (1.4 - 0.14) / 1.1 - 1)
        self.assertAlmostEqual(w.buy_trade(m, 3, "2026-01-08 15:50", 0.4), (1.4 - 0.14) / 1.1 - 1)   # 2.6 < 3.3: no take
        self.assertAlmostEqual(w.buy_trade(m, 3, "2026-01-08 15:50"), (0.2 - 0.02) / 1.1 - 1)        # no trail: rides to 0.2
        flat = {"2026-01-05 10:00": {"c": 1.0}, "2026-01-06 11:00": {"c": 1.8}, "2026-01-08 15:50": {"c": 0.5}}
        self.assertAlmostEqual(w.buy_trade(flat, None, "2026-01-08 15:50", 0.4), (0.5 - 0.05) / 1.1 - 1)  # never armed


class ResearchChipBeat(unittest.TestCase):
    # owner, 10-29 (「跑吧 扩大版回测」: the chip / AI-hardware beat drift on a wider list)
    def test_events_ratio_and_new_sample(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from hero import research_chip_beat as cb
        et = ZoneInfo("America/New_York")
        bars = [{"t": f"2026-10-{d:02d}T04:00:00Z", "o": 100.0, "c": c} for d, c in ((26, 100.0), (27, 100.0), (28, 112.0))]
        rel = [datetime(2026, 10, 27, 16, 5, tzinfo=et)]                    # after the close: reacts 10-28
        got = cb.build_events("TER", bars, {"2026-10-27": 100.0}, rel, lambda spot, on, react: {"implied_move": 0.08})
        self.assertEqual(len(got), 1)
        e = got[0]
        self.assertEqual(e["reaction_day"], "2026-10-28")
        self.assertAlmostEqual(e["ratio"], 1.5)                             # +12% over 8%
        self.assertTrue(cb.is_new(e))                                       # TER is outside the original groups
        self.assertFalse(cb.is_new({"symbol": "NVDA", "reaction_day": "2025-05-29"}))
        self.assertTrue(cb.is_new({"symbol": "NVDA", "reaction_day": "2026-11-19"}))

    def test_forward_and_groups(self):
        from hero import research_chip_beat as cb
        days = [f"2026-01-{d:02d}" for d in range(1, 31)]
        closes = {"MU": {d: 100.0 + i for i, d in enumerate(days)}}
        spy = {d: 100.0 for d in days}
        ev = [{"symbol": "MU", "reaction_day": days[0], "move": 0.2, "ratio": 2.0, "group": "核心"},
              {"symbol": "MU", "reaction_day": days[1], "move": 0.05, "ratio": 1.2, "group": "核心"},
              {"symbol": "MU", "reaction_day": days[2], "move": 0.05, "group": "核心"}]       # no straddle price: no ratio
        fw = cb.forward(ev, closes, spy)
        self.assertAlmostEqual(fw[0]["exc"][20], 120 / 100 - 1)
        g = cb.stock_groups(fw)
        self.assertEqual(len(g["全部 · 涨超定价 1.5 倍"]), 1)
        self.assertEqual(len(g["全部 · 对照：涨 1–1.5 倍"]), 1)
        self.assertEqual(len(g["新样本（扩展名单 + 10-02 之后） · 涨超定价 1.5 倍"]), 0)   # MU in January: seen before
        og = cb.option_groups([{"symbol": "TER", "reaction_day": "2025-01-30", "ratio": 1.8, "leg": "atm", "day": "2025-01-31", "res": {}}])
        self.assertEqual(len(og["　扩展名单 · 涨超 1.5 倍 · 平值"]), 1)

    def test_foreign_earnings_6k_titles(self):
        from hero import research_chip_beat as cb
        yes = ["HSINCHU, Taiwan, Oct. 15, 2026 -- TSMC (NYSE: TSM) today announced consolidated revenue of NT$1.2 trillion, "
               "net income and diluted EPS of NT$20 for the third quarter ended September 30, 2026.",
               "FOR IMMEDIATE RELEASE CAMTEK ANNOUNCES RECORD RESULTS FOR THE THIRD QUARTER OF 2025",
               "ASML reports €7.5 billion total net sales and €2.1 billion net income in Q3 2026",
               "GlobalFoundries Reports Second Quarter 2026 Financial Results Malta, New York, August 5, 2026 - GLOBALFOUNDRIES Inc. "
               "today announced preliminary financial results for the second quarter ended June 30, 2026."]
        no = ["FOR IMMEDIATE RELEASE CAMTEK PRE-ANNOUNCES RECORD Q3 REVENUES ABOVE GUIDANCE; results will be reported with the "
              "Company's quarterly results announcement expected in early November.",
              "TSMC September 2026 Revenue Report: TSMC today announced net revenue for September 2026.",
              "Nova to announce third quarter 2026 financial results on November 5.",
              "XYZ announces preliminary third quarter 2026 revenue below its outlook.",
              "The system delivers faster time to results for process control."]
        for t in yes:
            self.assertIsNotNone(cb.earnings_title(t), t)
        for t in no:
            self.assertIsNone(cb.earnings_title(t), t)
        order = cb.exhibit_order(["a.htm", "R1.htm", "pressreleasefinancialresul.htm", "x-index.html", "logo.jpg"], "a.htm")
        self.assertEqual(order, ["pressreleasefinancialresul.htm"])

    def test_spaced_releases(self):
        from datetime import datetime
        from hero import research_chip_beat as cb
        ts = [datetime(2025, 8, 7, 7, 30), datetime(2025, 9, 2, 7, 1), datetime(2025, 11, 6, 7, 30), datetime(2025, 11, 6, 7, 35)]
        self.assertEqual(cb.spaced(ts), [ts[0], ts[2]])


class ResearchRunup(unittest.TestCase):
    # owner, 10-29 (「会利好出尽吗」「研究下」: stocks that ran into their report)
    def test_features_and_groups(self):
        from hero import research_runup as ru
        days = [f"d{i:03d}" for i in range(110)]
        stock = {d: {"o": 100 + i, "c": 100 + i} for i, d in enumerate(days)}       # +1 a day
        stock["d080"] = {"o": 170.0, "c": 175.0}                                    # reaction day: gap down from 179
        spy = {d: {"o": 100.0, "c": 100.0} for d in days}
        sec = {d: {"o": 100.0, "c": 100.0 + i * 0.5} for i, d in enumerate(days)}
        self.assertEqual(ru.pre_index(days, "d080"), 79)
        r = ru.features({"symbol": "X", "reaction_day": "d080", "implied_move": 0.05}, stock, sec, spy)
        self.assertAlmostEqual(r["run"], 179 / 159 - 1)
        self.assertTrue(r["near_high"])
        self.assertAlmostEqual(r["gap"], 170 / 179 - 1)
        self.assertAlmostEqual(r["sector"], (100 + 79 * 0.5) / (100 + 59 * 0.5) - 1)
        self.assertAlmostEqual(r["after"], 200 / 175 - 1)                          # 20 sessions on, SPY flat
        g = ru.groups([r])
        self.assertEqual(len(g["财报前 20 天涨 10% 以上"]), 1)
        self.assertEqual(len(g["　板块推上去的（板块同期也涨 5% 以上）"]), 1)     # sector +14%
        self.assertEqual(len(g["　个股自己涨的（板块同期不到 3%）"]), 0)


class ResearchFundamentals(unittest.TestCase):
    # owner, 10-29 (「财报后续要怎么看 基本面 没坏都可以」)
    def test_quarters_growth_and_label(self):
        from datetime import date
        from hero import research_fundamentals as fu
        facts = []
        for y, base in ((2024, 100.0), (2025, 120.0)):
            for k, (s, e) in enumerate(((f"{y}-01-01", f"{y}-03-31"), (f"{y}-04-01", f"{y}-06-30"), (f"{y}-07-01", f"{y}-09-30"))):
                facts.append({"start": s, "end": e, "val": base + k * 10, "filed": f"{y}-11-01"})
            facts.append({"start": f"{y}-01-01", "end": f"{y}-12-31", "val": 4 * base + 60, "filed": f"{y + 1}-02-01"})  # Q4 = base + 30
        q = fu.quarterly(facts)
        self.assertAlmostEqual(q["2025-12-31"], 150.0)                        # the year less three quarters
        gr = fu.growth(q, date(2026, 1, 28))                                   # reports Q4 2025
        self.assertAlmostEqual(gr["growth"], 150 / 130 - 1)
        self.assertAlmostEqual(gr["prev"], 140 / 120 - 1)                      # Q3 against Q3
        self.assertEqual(fu.label(gr), "intact")                               # +15.4% after +16.7%
        self.assertEqual(fu.label({"growth": 0.10, "change": -0.08}), "slowing")
        self.assertEqual(fu.label({"growth": -0.02, "change": 0.01}), "shrinking")
        self.assertIsNone(fu.growth(q, date(2023, 5, 1)))                      # no quarter before it


class ResearchChain(unittest.TestCase):
    def events(self):
        from hero import research_chain as rc
        ev = [
            {"symbol": "GOOGL", "reaction_day": "2026-10-29", "gap": -0.12, "move": -0.126},   # leader, 大型互联网
            {"symbol": "META", "reaction_day": "2026-10-22", "gap": -0.03, "move": -0.07},     # leader: open -3%, close -7%
            {"symbol": "NFLX", "reaction_day": "2026-10-21", "gap": -0.07, "move": -0.06},     # leader
            {"symbol": "AMZN", "reaction_day": "2026-10-30", "gap": -0.046, "move": -0.014},   # follower, same group
            {"symbol": "INTC", "reaction_day": "2026-10-30", "gap": -0.26, "move": -0.29},     # receiver group 芯片
            {"symbol": "ALAB", "reaction_day": "2026-11-10", "gap": 0.02, "move": 0.01},       # 芯片, outside 7 days
            {"symbol": "UBER", "reaction_day": "2026-10-20", "gap": -0.06, "move": -0.05},     # not a leader
        ]
        for e in ev:
            e["group"] = rc.GROUP.get(e["symbol"])
        return rc, ev

    def test_shocks_respect_order_window_leaders_and_cross_chains(self):
        rc, ev = self.events()
        amzn = next(e for e in ev if e["symbol"] == "AMZN")
        intc = next(e for e in ev if e["symbol"] == "INTC")
        alab = next(e for e in ev if e["symbol"] == "ALAB")
        self.assertEqual([g["symbol"] for g in rc.shocks(ev, amzn, -0.05, 7, True, False)], ["GOOGL"])   # META only -3% at the open
        self.assertEqual(sorted(g["symbol"] for g in rc.shocks(ev, amzn, -0.05, 14, True, False, "move")), ["GOOGL", "META", "NFLX"])
        self.assertEqual([g["symbol"] for g in rc.shocks(ev, amzn, -0.05, 14, False, False)], ["NFLX", "GOOGL", "UBER"] if False else
                         [g["symbol"] for g in ev if g["symbol"] in ("NFLX", "GOOGL", "UBER")])  # any member, sorted by input order
        self.assertEqual(rc.shocks(ev, intc, -0.05, 7, True, False), [])                                   # no chip leader before it
        self.assertEqual([g["symbol"] for g in rc.shocks(ev, intc, -0.05, 7, True, True)], ["GOOGL"])    # cloud -> chips
        self.assertEqual(rc.shocks(ev, alab, -0.05, 7, True, True), [])                                    # 12 days later: outside
        self.assertEqual([g["symbol"] for g in rc.shocks(ev, alab, -0.05, 14, True, True)], ["GOOGL"])
        self.assertEqual([g["symbol"] for g in rc.shocks(ev, amzn, 0.05, 7, True, False)], [])            # mirror: no up shocks
        hit, quiet, rest = rc.split_by(ev, -0.05, 7, True, False)
        self.assertEqual([f["symbol"] for f in hit], ["META", "AMZN"])      # META after NFLX -7%, AMZN after GOOGL
        self.assertIn("GOOGL", [f["symbol"] for f in quiet])              # META reported 7 days before, only -3% open
        s = rc.stat(hit)
        self.assertEqual(s["n"], 2)
        self.assertEqual(s["up"], 0.0)
        self.assertEqual(s["big_down"], 0.0)
        self.assertIsNone(rc.boot_diff(hit, rest))                          # too few to resample


class EarningsQuestionScoring(unittest.TestCase):
    def test_question_and_answer_are_scored_apart_from_direction(self):
        from hero import earnings_reasons as er
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            reports = [{"symbol": s, "result": {"gap_pre": g, "move": g}} for s, g in (("A", -0.05), ("B", 0.03), ("C", -0.02), ("D", 0.04))]
            calls = [{"symbol": "A", "direction": "down", "evidence": "profile", "question": "四季度指引对预期", "expect": "no"},
                     {"symbol": "B", "direction": "up", "evidence": "news", "question": "毛利率守不守 47%", "expect": "yes"},
                     {"symbol": "C", "direction": "up", "evidence": "profile", "question": "AWS 增速", "expect": "yes"},
                     {"symbol": "D", "direction": "up", "evidence": "default"}]
            (folder / "2026-11-02.json").write_text(json.dumps({"date": "2026-11-02", "reports": reports}))
            (folder / "2026-11-02.judgment.json").write_text(json.dumps({"date": "2026-11-02", "calls": calls}))
            lines = [{"date": "2026-11-02", "symbol": "A", "answer": "no", "question_hit": True, "reason": "a"},     # asked right, answered right, open down: all right
                     {"date": "2026-11-02", "symbol": "B", "answer": "yes", "question_hit": False, "reason": "b"},   # answered right, but the open turned on something else
                     {"date": "2026-11-02", "symbol": "C", "answer": "no", "question_hit": True, "reason": "c"},     # asked right, answered wrong, direction wrong
                     {"date": "2026-11-02", "symbol": "D", "answer": "yes", "question_hit": True, "reason": "d"}]    # no question written: not scored
            (folder / "reasons.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
            res = er.outcomes(folder)
            rows = [{**r, **res.get((r["date"], r["symbol"]), {})} for r in er.load_reasons(folder)]
            t, table = er.questions(rows)
            self.assertEqual((t["n"], t["asked"], t["answered"], t["both_n"], t["both_right"]), (3, 2, 2, 1, 1))
            self.assertEqual(len(table), 3)
            self.assertIn("| A | 四季度指引对预期 | 过不了 | 过不了 | ✓ | ✓ | -5.0% |", table[-1])
            md = er.render(folder)
            self.assertIn("## 前因记分", md)
            self.assertIn("3 次：问对 2 次（67%", md)


class ZdteStop(unittest.TestCase):
    """hero/research_zdte_stop: every variant on one synthetic same-day ticket."""

    def test_play_all_variants(self):
        from hero import research_zdte_stop as zs
        und = {f"{h:02d}:{m:02d}": {"c": 100 + (0.5 if h < 12 else -0.5) if h >= 10 else 100.3, "o": 100.3}
               for h in range(9, 16) for m in range(0, 60, 5) if "09:30" <= f"{h:02d}:{m:02d}" <= "15:55"}
        und["09:30"] = {"c": 100.3, "o": 100.0}
        # the option: 1.00 at 10:00, down to 0.40 by 10:30, 3.50 at 11:00, 0.20 at 15:30
        opt = {"10:00": {"c": 1.0}, "10:15": {"c": 0.7}, "10:30": {"c": 0.4}, "11:00": {"c": 3.5}, "12:00": {"c": 0.9},
               "13:00": {"c": 0.8}, "15:30": {"c": 0.2}}
        r = zs.play_all(opt, und, "C", 100.0)
        cost = 1.0 * (1 + zs.SLIP)
        self.assertEqual(r["res"]["take3"], 2.0)                                          # 3.5 >= 3x: the take
        self.assertEqual(r["why"]["take3"], "take")
        self.assertAlmostEqual(r["res"]["stop50"], round(zs.out_px(0.4) / cost - 1, 4))    # stopped at 10:30
        self.assertEqual(r["why"]["stop50"], "stop")
        self.assertAlmostEqual(r["res"]["stop30"], round(zs.out_px(0.7) / cost - 1, 4))    # stopped at 10:15
        self.assertEqual(r["res"]["stop70"], 2.0)                                          # never 70% under
        self.assertEqual(r["why"]["back_entry"], "back")                                   # und at 10:15 is back at the 10:00 price
        self.assertEqual(r["res"]["back_open"], 2.0)                                       # und never back to 100.0 before 11:00
        self.assertEqual(r["why"]["time12"], "take")                                       # the take came first
        trail = zs.out_px(0.9) / cost - 1                                                  # armed at 11:00 (3.5 >= 2x), out at 12:00 (0.9 <= 60% of 3.5)
        self.assertAlmostEqual(r["res"]["take3_trail"], (2.0 + trail) / 2, places=3)
        self.assertEqual(r["why"]["take3_trail"], "half")
        self.assertLess(r["min_ratio"], 0.5)
        # a ticket that never recovers: time stops and the close
        flat = {"10:00": {"c": 1.0}, "11:00": {"c": 0.9}, "12:00": {"c": 0.8}, "13:00": {"c": 0.6}, "15:30": {"c": 0.1}}
        r = zs.play_all(flat, und, "C", 100.0)
        self.assertEqual(r["why"]["time12"], "time")
        self.assertAlmostEqual(r["res"]["time12"], round(zs.out_px(0.8) / cost - 1, 4))
        self.assertEqual(r["why"]["take3"], "close")
        self.assertAlmostEqual(r["res"]["take3"], round(zs.out_px(0.1) / cost - 1, 4))
        self.assertIsNone(zs.play_all({"09:45": {"c": 1.0}}, und, "C", 100.0))              # no bar at or after 10:00

    def test_run_and_markdown(self):
        from hero import research_zdte_stop as zs
        rows = []
        for i in range(40):
            und, off = ("SPY", "QQQ", "TSLA", "NVDA", "META")[i % 5], (0.003, 0.006)[i % 2]
            res = {v: (2.0 if i % 7 == 0 else -0.6 - 0.01 * (i % 4)) for v in zs.VARIANTS}
            why = {v: ("take" if i % 7 == 0 else ("stop" if v.startswith("stop") else "close")) for v in zs.VARIANTS}
            rows.append({"und": und, "day": f"2025-{1 + i % 12:02d}-{1 + i % 27:02d}", "off": off, "kind": "C",
                         "res": res, "why": why, "cost": 0.5, "min_ratio": 0.3, "max_ratio": 3.2})
        rep = zs.run(rows, today=date(2026, 11, 2))
        self.assertEqual(rep["n_rows"], 40)
        c = rep["table"]["0.003|全部|stop50"]
        self.assertEqual(c["n"], 20)
        self.assertGreater(c["fired"], 0)
        md = zs.markdown(rep)
        for key in ("离现价 0.3%", "离现价 0.6%", "稳健性检查", "读法", "现行"):
            self.assertIn(key, md)


class BounceFailAndVix(unittest.TestCase):
    """hero/research_bounce_fail and hero/research_vix_divergence on synthetic minute days."""

    @staticmethod
    def day(open_px, c1030, c1130, c1530, close, hi1130=None):
        m = {}
        for h in range(9, 16):
            for mi in range(0, 60, 5):
                k = f"{h:02d}:{mi:02d}"
                if "09:30" <= k <= "15:55":
                    px = c1030 if k <= "10:30" else c1130 if k <= "11:30" else c1530 if k <= "15:30" else close
                    m[k] = {"o": px, "h": max(px, hi1130 or px) if k <= "11:30" else px, "l": px, "c": px}
        m["09:30"] = {"o": open_px, "h": max(open_px, hi1130 or open_px), "l": open_px, "c": open_px}
        return m

    def test_bounce_fail_features(self):
        from hero import research_bounce_fail as bf
        days = {}
        base = date(2026, 1, 5)
        px = 100.0
        for i in range(8):                               # six flat days, a down week, then the twin
            d = (base + timedelta(days=i)).isoformat()
            if i < 6:
                px = 100.0 - i * 0.7                      # drifts down 3.5% over the window
                days[d] = self.day(px, px, px, px, px)
            elif i == 6:
                days[d] = self.day(px * 1.01, px * 0.995, px * 0.99, px * 0.98, px * 0.975, hi1130=px * 1.012)   # twin: gap up, back under, falls
            else:
                days[d] = self.day(px * 1.01, px * 1.02, px * 1.025, px * 1.03, px * 1.03)                    # held
        vix = {d: self.day(20, 19.0, 19.8, 20.5, 20.6) for d in days}   # VIXY 10:00 low 19.0, 11:30 19.8: +4.2%
        rows = bf.features(days, vix, "SMH")
        groups = {r["day"]: r["group"] for r in rows}
        twin = (base + timedelta(days=6)).isoformat()
        self.assertEqual(groups[twin], "twin")
        self.assertEqual(groups[(base + timedelta(days=7)).isoformat()], "held")
        r = next(x for x in rows if x["day"] == twin)
        self.assertLess(r["week"], -0.03)
        self.assertAlmostEqual(r["gap"], 0.01, places=3)
        self.assertTrue(r["fail"])
        self.assertLess(r["pm"], 0)
        self.assertAlmostEqual(r["vix_div"], 19.8 / 19.0 - 1, places=3)
        self.assertEqual(bf.classify(-0.01, 0.01, True, "SMH"), "fail_any")
        self.assertEqual(bf.classify(-0.04, 0.001, True, "SMH"), "other")
        rep = bf.run(rows, today=date(2026, 11, 2))
        self.assertEqual(rep["stock"]["SMH"]["twin"]["n"], 1)
        self.assertIn(twin, [x["day"] for x in rep["twins"]])
        md = bf.markdown(rep)
        for key in ("孪生日名单", "股票层面", "期权层面", "读法"):
            self.assertIn(key, md)

    def test_vix_divergence(self):
        from hero import research_vix_divergence as vd
        d1, d2 = "2026-01-05", "2026-01-06"
        days = {d1: self.day(100, 100.5, 100.9, 99.5, 99.0, hi1130=101.0),   # near its high at 11:30, falls
                d2: self.day(100, 100.5, 99.0, 99.2, 99.3, hi1130=101.0)}    # not near the high
        vix = {d1: self.day(20, 19.0, 19.8, 20.5, 20.6), d2: self.day(20, 19.0, 19.8, 20.5, 20.6)}
        rows = vd.features(days, vix)
        self.assertEqual(len(rows), 2)
        r1 = next(r for r in rows if r["day"] == d1)
        self.assertTrue(r1["near_high"])
        self.assertEqual(vd.classify(r1, 0.03), "signal")
        self.assertEqual(vd.classify(r1, 0.05), "high_only")
        r2 = next(r for r in rows if r["day"] == d2)
        self.assertEqual(vd.classify(r2, 0.03), "div_only")
        self.assertEqual(vd.classify(r2, 0.03, 0.01), "div_only")                       # 99.0 is 2% off the 101 high
        rep = vd.run(rows, today=date(2026, 11, 2))
        self.assertEqual(rep["stock"]["0.003|0.03"]["signal"]["n"], 1)
        self.assertEqual(rep["stock"]["0.01|0.03"]["signal"]["n"], 1)
        self.assertLess(rep["stock"]["0.003|0.03"]["signal"]["mean"], 0)
        md = vd.markdown(rep)
        for key in ("股票层面", "期权层面", "最近 25 个信号日", "读法"):
            self.assertIn(key, md)


class Signals(unittest.TestCase):
    """hero/research_signals on synthetic minute days: features, buckets, votes, the report."""

    def test_signals_end_to_end(self):
        from hero import research_signals as sg
        rng = random.Random(3)
        mk = BounceFailAndVix.day
        spy, others = {}, {s: {} for s in sg.OTHERS}
        d = date(2024, 6, 3)
        px = 500.0
        n = 0
        while n < 160:
            if d.weekday() < 5:
                o = px * (1 + rng.gauss(0, 0.004))
                c1030 = o * (1 + rng.gauss(0, 0.003)); c1130 = c1030 * (1 + rng.gauss(0, 0.002))
                c1530 = c1130 * (1 + rng.gauss(0, 0.004)); close = c1530 * (1 + rng.gauss(0, 0.001))
                spy[d.isoformat()] = mk(o, c1030, c1130, c1530, close, hi1130=max(o, c1030, c1130) * 1.001)
                for s_ in sg.OTHERS:
                    base = 20.0 if s_ == sg.VIX_PROXY else 100.0
                    oo = base * (1 + rng.gauss(0, 0.005))
                    others[s_][d.isoformat()] = mk(oo, oo * (1 + rng.gauss(0, 0.01)), oo * (1 + rng.gauss(0, 0.01)), oo, oo)
                px = close
                n += 1
            d += timedelta(days=1)
        rows = sg.features(spy, others)
        self.assertGreater(len(rows), 120)
        r = rows[-1]
        for k in sg.SIGNALS:
            self.assertIn(k, r)
        self.assertIn(r["monday"], (True, False))
        train = [x for x in rows if x["day"] <= sg.TRAIN_UNTIL]
        val = [x for x in rows if x["day"] > sg.TRAIN_UNTIL]
        self.assertTrue(train and val)
        ranked = sg.rank(train, val)
        self.assertEqual(set(ranked), set(sg.SIGNALS))
        self.assertIn(ranked["gap"]["bear"], ("low", "mid", "high", None))
        for x in rows:
            x["vote"] = sg.vote(x, ranked)
        self.assertTrue(all(isinstance(x["vote"], int) for x in rows))
        rep = sg.run({"rows": rows, "ranked": ranked, "spy_days": len(spy)}, today=date(2026, 11, 2))
        self.assertEqual(rep["n_train"] + rep["n_val"], len(rows))
        self.assertIn("≤ −3（偏空）", rep["by_vote"])
        md = sg.markdown(rep)
        for key in ("单个信号", "投票", "两两组合", "期权层面", "最后一天", "读法"):
            self.assertIn(key, md)
        self.assertTrue(sg.opex_day("2026-10-16") and not sg.opex_day("2026-10-09"))


class YearEnd(unittest.TestCase):
    """hero/research_yearend on synthetic daily bars: the calendar helpers, one year's windows, the slices."""

    @staticmethod
    def bars(start, days, step=0.001, dips=None):
        from datetime import timedelta
        out, px, d = [], 100.0, start
        n = 0
        while n < days:
            if d.weekday() < 5:
                px *= 1 + step + (dips or {}).get(d.isoformat(), 0.0)
                out.append({"d": d.isoformat(), "c": round(px, 4)})
                n += 1
            d += timedelta(days=1)
        return out

    def test_calendar_and_windows(self):
        from hero import research_yearend as ye
        self.assertEqual(ye.thanksgiving(2026).isoformat(), "2026-11-26")
        self.assertEqual(ye.thanksgiving(2024).isoformat(), "2024-11-28")
        self.assertTrue(ye.is_midterm(2026) and ye.is_midterm(2022) and not ye.is_midterm(2024))
        bars = self.bars(date(2019, 1, 2), 800)        # into 2022
        i, c = ye.close_on_or_before(bars, "2020-11-02")
        self.assertEqual(bars[i]["d"], "2020-11-02")
        self.assertIsNone(ye.close_on_or_before(bars, "2018-12-31"))
        w = ye.windows(2020)
        self.assertEqual(w["nov_dec"], ("2020-11-02", "2020-12-31"))
        self.assertEqual(w["jan"], ("2020-12-31", "2021-01-31"))
        r = ye.ret(bars, "2020-11-02", "2020-12-31")
        self.assertAlmostEqual(r, 1.001 ** 43 - 1, places=6)   # 43 weekdays Nov 3 - Dec 31 (no holidays in the synthetic calendar)
        self.assertIsNone(ye.ret(bars, "2022-11-02", "2022-12-31"))  # the data ends before the window does
        row = ye.year_row(bars, 2020)
        self.assertAlmostEqual(row["nov_dec"], r)
        self.assertGreater(row["ytd"], 0)
        self.assertAlmostEqual(row["dd20"], 0.0, places=6)      # a steady climb sits at its 20-day high
        self.assertIsNone(ye.year_row(bars, 2018))

    def test_slices_and_stats(self):
        from hero import research_yearend as ye
        rows = [{"year": y, "nov_dec": 0.02 if y % 2 else -0.01, "nov": 0.01, "dec_1h": 0.0, "dec_2h": 0.0, "tg_week": 0.0, "jan": 0.0,
                 "dip": -0.03, "ytd": 0.15 if y % 4 == 2 else 0.05, "oct": -0.01, "dd20": -0.06 if y == 2022 else 0.0, "r5": 0.0}
                for y in range(2010, 2026)]
        this = {"year": 2026, "ytd": 0.10, "oct": -0.009, "dd20": -0.035, "r5": -0.017}
        cs = ye.conditions(rows + [{**this, "nov_dec": None}], this)
        by = {c["name"]: c for c in cs}
        self.assertEqual(by["中期选举年"]["years"], [2010, 2014, 2018, 2022])
        self.assertTrue(by["中期选举年"]["this_year"] and by["到 11-02 今年涨 ≥10%"]["this_year"])
        self.assertFalse(by["11-02 离 20 日高点 ≥5%"]["this_year"])
        self.assertEqual(by["11-02 离 20 日高点 ≥5%"]["years"], [2022])
        s = by["全部年份"]["nov_dec"]
        self.assertEqual(s["n"], 16)
        self.assertAlmostEqual(s["up"], 0.5)
        self.assertEqual(ye.stats([None, None]), None)
        se = ye.seasonal(rows)
        self.assertAlmostEqual(se["dip"]["mean"], -0.03)

    def test_momentum_and_vix(self):
        from hero import research_yearend as ye
        bars = {s: self.bars(date(2018, 1, 2), 800, step=0.0005 * (k + 1)) for k, s in enumerate(ye.MOMENTUM)}
        m = ye.momentum_yearend(bars, range(2019, 2021))
        self.assertEqual([r["year"] for r in m["years"]], [2019, 2020])
        self.assertEqual(len(m["years"][0]["picks"]), 8)
        self.assertGreater(m["years"][0]["top"], m["years"][0]["bottom"])   # the fastest climbers keep climbing
        self.assertEqual(m["top_beats_ew"], 1.0)
        vix = [{"d": d["d"], "c": 20 + (i % 7)} for i, d in enumerate(self.bars(date(2018, 1, 2), 800))]
        v = ye.vix_yearend(vix, range(2019, 2021))
        self.assertEqual(len(v["years"]), 2)
        self.assertIn("≥ 20", v["by_start"])


class YearEndPlan(unittest.TestCase):
    """hero/research_yearend_plan on synthetic bars: the depth events, the SPY gate, the second batch, the tables."""

    def test_events_gate_and_second_batch(self):
        from hero import research_yearend_plan as yp
        from datetime import timedelta
        days, etf, spy = [], [], {}
        d, px = date(2024, 1, 2), 100.0
        n = 0
        while n < 160:
            if d.weekday() < 5:
                # a climb, then a 20% slide over sessions 60-80 (each close a new low: the second batch), then a slow recovery
                px *= 0.988 if 60 <= n < 80 else 1.003
                days.append(d.isoformat()); etf.append(round(px, 4))
                spy[d.isoformat()] = 100 + n * 0.1            # SPY keeps climbing: always healthy
                n += 1
            d += timedelta(days=1)
        evs = yp.events(days, etf, spy, {"MU": {k: v * 2 for k, v in zip(days, etf)}})
        tags = [t for e in evs for t in e["tags"]]
        self.assertEqual(tags.count("dd10"), 1)
        self.assertEqual(tags.count("dd15"), 1)
        self.assertEqual(tags.count("dd20"), 1)
        e15 = next(e for e in evs if "dd15" in e["tags"])
        self.assertTrue(e15["healthy"])
        self.assertIsNotNone(e15["batch2"])               # the slide keeps making new lows while SPY is fine
        self.assertLess(e15["batch2"]["px"], 0)
        self.assertAlmostEqual(e15["MU_f42"], e15["f42"], places=6)   # MU is twice the ETF here, same returns
        self.assertLessEqual(e15["mae42"], e15["batch2"]["px"])
        t = yp.price_tables(evs)
        self.assertIn("dd15|healthy", t)
        self.assertEqual(t["dd15|healthy"]["n"], 1)
        self.assertEqual(t["dd15|healthy"]["batch2_rate"], 1.0)
        self.assertNotIn("dd15|sick", t)
        eras = yp.era_tables(evs)
        self.assertIn("2010 起|dd15|all", eras)
        md = yp.markdown({"price": {"events": evs, "tables": t, "eras": eras, "px_from": days[21], "px_to": days[-1]}, "options": None})
        self.assertIn("本机没有券商钥匙", md)


class EraRule(unittest.TestCase):
    """hero/sleeve_rules.Era: the 2019 side buys the 3x fund's call on SMH's 15% drawdown, the 2000 side buys a put on a
    bounce inside the slide; cooldown, depth and bounce gates."""

    def setUp(self):
        self.sr_tests = SleeveRules()
        self.sr_tests.setUp() if hasattr(self.sr_tests, "setUp") else None

    def broker(self, smh_high=600.0, smh=500.0, smh_prev=505.0):
        b = self.sr_tests.broker()                                      # its option chain lists strikes 70-130
        b.bars["SMH"] = [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": smh_high} for d in range(1, 29)]     # a flat 20-day high
        b.snaps["SMH"] = {"dailyBar": {"o": smh, "l": smh}, "latestTrade": {"p": smh}, "prevDailyBar": {"c": smh_prev}}
        b.snaps["SOXL"] = {"dailyBar": {"o": 100.0, "l": 99.0}, "latestTrade": {"p": 100.0}, "prevDailyBar": {"c": 101.0}}
        b.bars["MRVL"] = [{"t": f"2026-09-{d:02d}T04:00:00Z", "c": 140.0} for d in range(1, 29)]
        b.snaps["MRVL"] = {"dailyBar": {"o": 97.0, "l": 96.0}, "latestTrade": {"p": 100.0}, "prevDailyBar": {"c": 96.0}}   # +4.2%
        return b

    def test_long_side_buys_the_3x_fund_call_on_smh_drawdown(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        r = lambda hh, mm: self.sr_tests.run_at(date(2026, 10, 16), hh, mm, b)
        spec = {"side": "call", "unds": ["SOXL"], "signal": "SMH", "dte": [60, 95], "hold": 42}
        s = {"slots": {}, "cash": 2000.0, "open": [], "closed": []}
        self.assertIsNone(sr.Era().entries(r(10, 0), spec, s))
        slot, picks = sr.Era().entries(r(15, 50), spec, s)
        p = picks[0]
        self.assertEqual((p["und"], p["asset"], p["trail"]), ("SOXL", "option", True))
        self.assertTrue(p["sym"].endswith("C100"))                                                 # at the money on the fund
        self.assertEqual(p["expiry"], "2027-01-19")                                                # the fake lists the window's far end
        self.assertEqual((p["exit_day"], p["exit_at"]), (sr.business_days_after(date(2026, 10, 16), 42).isoformat(), "15:50"))
        self.assertIn("年代之赌·2019 那边：SMH 在 20 日高点下 16.7%（买 SOXL）", p["why"])                # 500 / 600
        self.assertIn("翻倍后回撤 40% 卖", p["why"])
        # not deep enough: 500 under a 560 high is 11%
        b2 = self.broker(smh_high=560.0)
        r2 = self.sr_tests.run_at(date(2026, 10, 16), 15, 50, b2)
        self.assertEqual(sr.Era().entries(r2, spec, {"slots": {}, "cash": 2000.0, "open": [], "closed": []}), ("2026-10-16", []))
        # held or recently exited: no second ticket
        self.assertEqual(sr.Era().entries(r(15, 50), spec, {"slots": {}, "cash": 2000.0, "open": [{"und": "SOXL"}], "closed": []}), ("2026-10-16", []))
        self.assertEqual(sr.Era().entries(r(15, 50), spec, {"slots": {}, "cash": 2000.0, "open": [], "closed": [{"und": "SOXL", "closed": "2026-10-01T19:50:00Z"}]}), ("2026-10-16", []))
        slot, picks = sr.Era().entries(r(15, 50), spec, {"slots": {}, "cash": 2000.0, "open": [], "closed": [{"und": "SOXL", "closed": "2026-09-01T19:50:00Z"}]})
        self.assertEqual(picks[0]["und"], "SOXL")                                                   # the cooldown has passed

    def test_short_side_needs_the_bounce_inside_the_slide(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        r = self.sr_tests.run_at(date(2026, 10, 16), 15, 50, b)
        spec = {"side": "put", "unds": ["MRVL"], "dte": [30, 60], "hold": 15, "bounce": 0.03}
        slot, picks = sr.Era().entries(r, spec, {"slots": {}, "cash": 2000.0, "open": [], "closed": []})
        p = picks[0]
        self.assertEqual(p["und"], "MRVL")
        self.assertTrue(p["sym"].endswith("P100") and p["trail"])
        self.assertEqual(p["expiry"], "2026-12-15")
        self.assertEqual(p["exit_day"], sr.business_days_after(date(2026, 10, 16), 15).isoformat())
        self.assertIn("年代之赌·2000 那边：MRVL 在 20 日高点下 28.6%、今天反弹 +4.2%", p["why"])      # 100 / 140
        b.snaps["MRVL"]["prevDailyBar"]["c"] = 99.5                                                # +0.5%: no bounce
        self.assertEqual(sr.Era().entries(r, spec, {"slots": {}, "cash": 2000.0, "open": [], "closed": []}), ("2026-10-16", []))


class FirstCycleTodayBar(unittest.TestCase):
    """hero/engine.with_today and the first cycle after the open (11-03 AAPL: ranked on yesterday's close at 09:30,
    sold at 09:40 once today's bar arrived)."""

    def test_with_today_fills_only_a_regular_session_trade_from_today(self):
        from hero.engine import with_today
        day = date(2026, 11, 3)
        b = {"AAA": [{"t": "2026-11-02T05:00:00Z", "c": 100.0}],
             "BBB": [{"t": "2026-11-02T05:00:00Z", "c": 50.0}],
             "CCC": [{"t": "2026-11-02T05:00:00Z", "c": 20.0}],
             "DDD": [{"t": "2026-11-02T05:00:00Z", "c": 30.0}, {"t": "2026-11-03T05:00:00Z", "c": 31.0}],
             "EEE": []}
        snaps = {"AAA": {"latestTrade": {"p": 96.2, "t": "2026-11-03T14:30:21.123456789Z"}},   # 09:30:21 ET: filled
                 "BBB": {"latestTrade": {"p": 48.0, "t": "2026-11-03T13:15:00Z"}},              # 08:15 ET, pre-market: no
                 "CCC": {"latestTrade": {"p": 19.0, "t": "2026-11-02T20:59:00Z"}},              # yesterday: no
                 "DDD": {"latestTrade": {"p": 29.0, "t": "2026-11-03T15:00:00Z"}},              # today's bar exists: no
                 "EEE": {"latestTrade": {"p": 5.0, "t": "2026-11-03T15:00:00Z"}}}               # no history: no
        out, filled = with_today(b, snaps, day)
        self.assertEqual(filled, ["AAA"])
        self.assertEqual(out["AAA"][-1], {"t": "2026-11-03T05:00:00Z", "c": 96.2, "provisional": True})
        self.assertEqual(len(b["AAA"]), 1)                                  # the input is not changed
        for s in ("BBB", "CCC", "DDD", "EEE"):
            self.assertIs(out[s], b[s])
        self.assertEqual(with_today(b, {}, day), (b, []))
        bad = {"AAA": {"latestTrade": {"p": 96.2, "t": "not a time at all, no"}}}
        self.assertEqual(with_today(b, bad, day)[1], [])

    def test_first_cycle_ranks_on_the_open_not_yesterdays_close(self):
        with tempfile.TemporaryDirectory() as d:
            closes = {"SPY": series(0.001, seed=5), "UP1": series(0.002, seed=1),
                      "UP2": series(0.0015, seed=2), "DOWN": series(-0.002, seed=3)}
            gap = closes["UP1"][-1] * 0.80                              # a 20% gap down on the open: under its 50-day line
            c = FakeClient(closes)
            c.snaps = {"UP1": {"latestTrade": {"p": gap, "t": f"{TODAY.isoformat()}T13:31:00Z"}}}   # 09:31 ET (EDT)
            j = Journal(Path(d))
            eng = Engine(c, cfg(stocks={"rsi_max": 101}), j)
            eng.run(today=TODAY)
            self.assertAlmostEqual(eng.rank_closes["UP1"][-1], gap)
            self.assertNotIn("UP1", mom.rank(eng.rank_closes, {**CFG["stocks"], "rsi_max": 101}))
            self.assertNotIn("UP1", {o["symbol"] for o in c.orders if o["type"] == "market"})
            self.assertFalse(any(o["symbol"].startswith("UP1") for o in c.orders if o["type"] == "limit"))
            logged = [json.loads(l) for l in (Path(d) / "trades.jsonl").read_text().splitlines()]
            ev = next(e for e in logged if e["kind"] == "today_bar")
            self.assertEqual(ev["symbols"], ["UP1"])
            # without a trade from today's session nothing changes: yesterday's close, UP1 ranks and is bought
            c2 = FakeClient(closes)
            eng2 = Engine(c2, cfg(stocks={"rsi_max": 101}), Journal(Path(d) / "b"))
            eng2.run(today=TODAY)
            self.assertEqual(eng2.rank_closes["UP1"][-1], closes["UP1"][-1])
            self.assertIn("UP1", {o["symbol"] for o in c2.orders if o["type"] == "market"})


class ReportInside(unittest.TestCase):
    """hero/sleeves.Runner.report_inside: an option ticket is skipped when a report's reaction falls inside its
    holding period; a report with no known time counts both ways (before the open or after the close)."""

    def check(self, today, until, rows):
        from types import SimpleNamespace
        from hero import sleeves
        me = SimpleNamespace(today=today, _cal={"AAA": rows})
        return sleeves.Runner.report_inside(me, "AAA", until)

    def test_known_and_unknown_times(self):
        mon, tue, wed = date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 4)
        post_today = [{"date": tue.isoformat(), "time": "post-market"}]
        pre_tomorrow = [{"date": wed.isoformat(), "time": "pre-market"}]
        unknown_today = [{"date": tue.isoformat(), "time": "unknown"}]
        unknown_tomorrow = [{"date": wed.isoformat(), "time": ""}]
        self.assertIsNotNone(self.check(tue, "2026-11-06", post_today))        # reacts Wednesday: inside
        self.assertIsNone(self.check(tue, "2026-11-03", post_today))            # sold today before it reacts
        self.assertIsNotNone(self.check(tue, "2026-11-04", pre_tomorrow))
        self.assertIsNotNone(self.check(tue, "2026-11-06", unknown_today))     # was missed before: could be after the close
        self.assertIsNotNone(self.check(tue, "2026-11-04", unknown_tomorrow))  # could be before tomorrow's open
        self.assertIsNone(self.check(wed, "2026-11-06", [{"date": mon.isoformat(), "time": "unknown"}]))   # already out
        fri = [{"date": "2026-11-06", "time": "post-market"}]
        self.assertIsNotNone(self.check(wed, "2026-11-09", fri))              # Friday after the close reacts Monday
        self.assertIsNone(self.check(wed, "2026-11-06", fri))


class ResearchSniperStop(unittest.TestCase):
    def bars(self):
        def minute(day, hhmm, px, o=None):
            hh, mm = map(int, hhmm.split(":"))
            return {"t": f"{day}T{hh + 4:02d}:{mm:02d}:00Z", "o": o if o is not None else px, "h": px, "l": px, "c": px, "v": 100}
        d1, d2 = "2026-10-14", "2026-10-15"
        und1 = {k: minute(d1, k, px, o) for k, px, o in (("09:30", 100.5, 100.0), ("09:35", 101.0, None), ("10:30", 101.0, None),
                                                          ("11:00", 102.0, None), ("12:00", 99.8, None), ("15:59", 99.0, None))}
        mins1 = {k: minute(d1, k, px) for k, px in (("09:35", 1.0), ("10:30", 1.5), ("11:00", 2.5), ("12:00", 2.0), ("15:59", 1.8))}
        mins2 = {k: minute(d2, k, px) for k, px in (("09:30", 3.0), ("10:00", 4.0), ("11:00", 2.2), ("15:50", 2.5), ("15:59", 2.6))}
        return und1, mins1, mins2

    def test_play_every_exit(self):
        from hero import research_sniper_stop as ss
        und1, mins1, mins2 = self.bars()
        res = ss.play(mins1, mins2, und1, "C", 100.0)
        cost = 1.1  # 1.0 paid 10% over
        self.assertAlmostEqual(res["next1550"], 2.5 * 0.9 / cost - 1, places=3)          # day 2, 15:50
        self.assertAlmostEqual(res["stop_back"], 2.0 * 0.9 / cost - 1, places=3)         # 12:00 the stock is back under 100
        self.assertAlmostEqual(res["d2_trail2"], 2.2 * 0.9 / cost - 1, places=3)         # high 4.0 on day 2, 2.2 is a 45% giveback
        self.assertAlmostEqual(res["d2_take3_trail"], (2.0 + 2.2 * 0.9 / cost - 1) / 2, places=3)  # half at 3x (10:00), rest the trail
        self.assertAlmostEqual(res["d2_half2"], (1.0 + 2.5 * 0.9 / cost - 1) / 2, places=3)       # half at 2x (09:30), rest 15:50
        self.assertEqual(res["both_trail2"], res["stop_back"])
        self.assertEqual(res["both_take3_trail"], res["stop_back"])
        # a put: the stock never closes back above its open on day 1, so the stop never fires
        put = ss.play(mins1, mins2, und1, "P", 103.0)
        self.assertEqual(put["stop_back"], put["next1550"])
        self.assertEqual(put["both_trail2"], put["d2_trail2"])
        self.assertIsNone(ss.play(mins1, {}, und1, "C", 100.0))

    def test_sample_and_run(self):
        from hero import research_sniper_stop as ss
        rows = [{"und": "ACME", "day": "2026-10-14", "kind": "C", "gap": 0.05, "gap_z": 3.5, "exp": "2026-10-16", "breakout": True,
                 "with_gap": True, "headline": "deal", "res": {"next": 0.9}},
                {"und": "ACME", "day": "2026-10-14", "kind": "C", "gap": 0.05, "gap_z": 1.0, "exp": "2026-10-14", "breakout": True, "with_gap": True},
                {"und": "ACME", "day": "2026-10-14", "kind": "C", "gap": 0.05, "gap_z": 5.0, "exp": "2026-10-16", "breakout": False, "with_gap": True}]
        g = ss.sample(rows)
        self.assertEqual([len(g[ss.BIG]), len(g[ss.BASE])], [1, 1])
        und1, mins1, mins2 = self.bars()

        class Client:
            def stock_bars(self, syms, start, end, feed=None):
                out = []
                if start[:10] <= "2026-10-14" < end[:10]:
                    out += list(und1.values())
                if start[:10] <= "2026-10-15" < end[:10]:
                    out += [{**b, "t": b["t"].replace("2026-10-14", "2026-10-15")} for b in und1.values()]
                return {"ACME": out}

            def option_contracts(self, und, status, type, expiration_date_gte, expiration_date_lte, **kw):
                return [{"symbol": f"ACME261016C{k}", "expiration_date": "2026-10-16", "strike_price": str(k), "type": "call"}
                        for k in (100, 101, 102, 103)] if status == "active" else []

            def option_bars(self, syms, start, end, timeframe=None):
                return {s: list((mins1 if start[:10] == "2026-10-14" else mins2).values()) for s in syms}

        rep = ss.run(Client(), rows=rows[:1], pace=0, end="2026-10-16")
        self.assertEqual(len(rep["rows"]), 1)
        r = rep["rows"][0]
        self.assertEqual((r["sym"], r["day2"], r["next_old"]), ("ACME261016C102", "2026-10-15", 0.9))  # 101 * 1.006 -> 102
        table, md = ss.markdown(rep)
        self.assertIn("稳健性检查", md)
        self.assertIn("校验", md)


class ResearchZdteLogic(unittest.TestCase):
    def test_signal_tables_and_both_option_legs(self):
        from unittest import mock
        from hero import research_zdte_logic as zl

        def minute(day, hhmm, px, h=None, lo=None):   # an ET minute on a 2026-10 day (EDT, UTC-4)
            hh, mm = map(int, hhmm.split(":"))
            return {"t": f"{day}T{hh + 4:02d}:{mm:02d}:00Z", "o": px, "h": h or px, "l": lo or px, "c": px, "v": 100}

        class Client:
            def clock(self): return {"is_open": False}

            def stock_bars(self, syms, start, end, feed=None):
                out = {}
                # 10-14: down 0.6% by 10:00 and it keeps falling to 15:30; 10-15: up 0.1%, drifts back
                for day, ten, low_after, close in (("2026-10-14", 99.4, 98.0, 98.5), ("2026-10-15", 100.1, 99.9, 99.95)):
                    if start[:10] <= day < end[:10]:
                        out.setdefault("SPY", []).extend([minute(day, "09:30", 100.0), minute(day, "10:00", ten),
                                                          minute(day, "12:00", close, lo=low_after), minute(day, "15:30", close),
                                                          minute(day, "15:59", close)])
                return out

            def option_contracts(self, und, status, expiration_date_gte, **kw):
                return [{"symbol": f"{und}{expiration_date_gte}{t[0].upper()}{k}", "expiration_date": expiration_date_gte,
                         "strike_price": str(k), "type": t} for k in (97, 98, 99, 100, 101, 102) for t in ("call", "put")]

            def option_bars(self, syms, start, end, timeframe=None):
                day = start[:10]
                return {s: [minute(day, "10:00", 1.0), minute(day, "12:00", 4.0 if "P" in s[-4:] else 0.3),
                            minute(day, "15:30", 3.5 if "P" in s[-4:] else 0.1)] for s in syms}

        with mock.patch.object(zl, "START", "2026-10-01"), mock.patch.object(zl, "OPT_START", "2026-10-01"), mock.patch("time.sleep"):
            rows = zl.shares(Client())
            opt = zl.options(Client(), rows)
        self.assertEqual([r["day"] for r in rows], ["2026-10-14", "2026-10-15"])
        s = zl.signal(rows[0])
        self.assertEqual(s["side"], "down")
        self.assertAlmostEqual(s["move"], -0.006, places=5)
        self.assertAlmostEqual(s["cont"], 1 - 98.5 / 99.4, places=5)      # fell further: positive, in the move's direction
        self.assertAlmostEqual(s["run"], 1 - 98.0 / 99.4, places=5)
        t = zl.shares_table(rows)
        self.assertEqual(t["bands"]["0.5%–0.75%|down"]["n"], 1)
        self.assertEqual(t["bands"]["0.5%–0.75%|down"]["cont"], 1.0)
        self.assertEqual(t["years"]["2026"]["n"], 1)
        self.assertEqual(len(opt), 1)                                          # only the 0.6% day has both legs
        self.assertTrue(opt[0]["syms"]["same"].endswith("P99"))               # put 0.3% under 99.4 -> strike 99
        self.assertTrue(opt[0]["syms"]["opp"].endswith("C100"))               # call 0.3% over -> 100
        self.assertAlmostEqual(opt[0]["res"]["same"]["take3"], 2.0)
        lt = zl.legs_table(opt)
        self.assertEqual(lt["down|take3_trail|same"]["n"], 1)
        self.assertLess(lt["down|take3_trail|opp"]["mean"], 0)
        md = zl.markdown({"generated": "2026-11-05", "start": "2026-10-01", "end": "2026-10-15", "shares": rows,
                          "shares_table": t, "options": opt, "legs_table": lt})
        self.assertIn("| 0.5%–0.75% | 低开走低（买看跌） | 1 | 100% |", md)
        self.assertIn("两边各一半", md)


class ResearchZdteSynth(unittest.TestCase):
    def test_model_prices_the_card_and_checks_against_the_tape(self):
        from unittest import mock
        from hero import research_zdte_synth as zs

        def minute(day, hhmm, px):
            h, m = map(int, hhmm.split(":"))
            return {"t": f"{day}T{h + 4:02d}:{m:02d}:00Z", "o": px, "h": px, "l": px, "c": px, "v": 100}

        class Client:
            def clock(self): return {"is_open": False}

            def stock_bars(self, syms, start, end, feed=None):
                out = {}
                # 10-14: down 0.6% by 10:00 and on to -2% (a put pays); 10-15: up 0.1% then flat (no trigger)
                for day, ten, close in (("2026-10-14", 99.4, 98.0), ("2026-10-15", 100.1, 100.1)):
                    if start[:10] <= day < end[:10]:
                        path = [("09:30", 100.0), ("10:00", ten), ("11:00", (ten + close) / 2), ("13:00", close), ("15:30", close), ("15:59", close)]
                        out.setdefault("SPY", []).extend(minute(day, t, px) for t, px in path)
                return out

        vix = {"2026-10-14": {"o": 20.0, "c": 26.0}, "2026-10-15": {"o": 18.0, "c": 17.0}}
        real = {"2026-10-14": {"kind": "P", "spot": 99.4, "prem": 0.30, "res": {"take3_trail": 1.5, "take3": 2.0, "hold": 3.0}}}
        with mock.patch.object(zs, "START", "2026-10-01"), mock.patch("time.sleep"):
            rep = zs.run(Client(), vix=vix, real=real)
        self.assertEqual(len(rep["rows"]), 2)
        r = {x["day"]: x for x in rep["rows"]}["2026-10-14"]
        self.assertEqual(r["kind"], "P")
        self.assertEqual(r["strike"], 99.0)                      # floor(99.4 * 0.997) = 99
        self.assertGreater(r["res"]["hold"], 0)                   # SPY ended 1% under the strike: the put paid
        self.assertAlmostEqual(rep["k"]["P"]["k"] * zs.synth({"10:00": {"c": 99.4}}, "P", 99.0, 20.0, 26.0, 1.0)["10:00"]["c"], 0.30, places=2)
        self.assertGreater(zs.bs(100, 100, "C", 0.5 / 252, 0.2), zs.bs(100, 101, "C", 0.5 / 252, 0.2))
        self.assertEqual(zs.bs(100, 99, "C", 0, 0.2), 1.0)
        md = zs.markdown(rep)
        self.assertIn("## 校准", md)
        self.assertIn("2026-10-14 | 看跌 | -0.60%", md)


class ResearchShock(unittest.TestCase):
    """hero/research_shock.py: a stock 5% away in half an hour on heavy volume, and what it did next."""

    def days(self, start, n):
        from datetime import date, timedelta
        out, d = [], date.fromisoformat(start)
        while len(out) < n:
            if d.weekday() < 5:
                out.append(d.isoformat())
            d += timedelta(days=1)
        return out

    def client(self, days, paths, daily, short=()):
        """paths: {(symbol, day): minute -> (price, volume)}; every other session is flat at 100 on 100 shares a minute."""
        from hero import research_shock as sh
        from hero.research_flow_open import utc

        class Fake:
            calls = 0

            def daily_bars(self, symbols, start, adjustment="all", feed="iex"):
                return {s: [{"t": f"{d}T05:00:00Z", "c": daily.get((s, d), 100.0)} for d in days] for s in symbols}

            def stock_bars(self, symbols, start, end, timeframe="1Min", feed="iex"):
                Fake.calls += 1
                d = next(x for x in days if utc(x, "09:30") == start)
                out = {}
                for s in symbols:
                    f = paths.get((s, d), lambda i: (100.0, 100))
                    bars, prev = [], f(0)[0]
                    for i in range(210 if d in short else sh.SESSION):
                        px, v = f(i)
                        bars.append({"t": utc(d, sh.hhmm(i)), "o": prev, "c": px, "v": v})
                        prev = px
                    out[s] = bars
                return out
        return Fake()

    def drop(self, i):
        """From 11:00 down 0.35 a minute for twenty minutes on twenty times the volume, then flat at 93, 95 from 15:00."""
        from hero import research_shock as sh
        a = sh.idx("11:00")
        if i <= a:
            return 100.0, 100
        if i <= a + 20:
            return round(100 - 0.35 * (i - a), 2), 2000
        return (95.0, 100) if i >= sh.idx("15:00") else (93.0, 100)

    def test_shock_finds_the_first_minute_and_measures_in_its_direction(self):
        from hero import research_shock as sh
        days = self.days("2024-01-02", 34)
        first, ev = days[23], days[26]
        daily = {("AAA", ev): 50.0, ("AAA", days[27]): 51.0, ("AAA", days[31]): 45.0}   # split-adjusted: half the raw price
        c = self.client(days, {("AAA", ev): self.drop}, daily)
        wait = type("P", (), {"wait": lambda self: None})()
        rep = sh.run(c, ["AAA", "BBB"], first, "9999-12-31", pace=wait)
        self.assertEqual([(r["sym"], r["day"], r["at"], r["thr"]) for r in rep["rows"]], [("AAA", ev, "11:15", 0.05)])   # 7% never makes the 8% tier
        r = rep["rows"][0]
        self.assertAlmostEqual(r["move"], 94.75 / 100 - 1, places=4)
        self.assertEqual(r["entry_at"], "11:16")
        self.assertAlmostEqual(r["volx"], (15 * 2000 + 15 * 100) / 3000, places=1)
        entry = 94.75                                                     # the open of 11:16 is the close of 11:15
        self.assertAlmostEqual(r["g"]["5m"], -(93.0 / entry - 1), places=4)       # still falling: right to go with it
        self.assertAlmostEqual(r["g"]["close"], -(95.0 / entry - 1), places=4)    # back above the entry by the close
        self.assertAlmostEqual(r["g"]["1d"], -(95.0 / entry * 51 / 50 - 1), places=4)   # the overnight leg on the daily bars' own basis
        self.assertAlmostEqual(r["g"]["5d"], -(95.0 / entry * 45 / 50 - 1), places=4)
        self.assertEqual(rep["basis"], {"checked": 1, "off": 1, "symbols": ["AAA"]})
        self.assertEqual((rep["days"], rep["skipped"], rep["stopped_at"]), (len(days) - 23, [], None))

    def test_shock_needs_volume_a_quiet_spy_twenty_sessions_and_a_full_day(self):
        from hero import research_shock as sh
        days = self.days("2024-01-02", 30)
        first, ev = days[23], days[26]
        wait = type("P", (), {"wait": lambda self: None})()
        quiet = lambda i: (self.drop(i)[0], 100)                          # the same fall on ordinary volume
        spy = lambda i: (100 - 0.1 * min(max(i - sh.idx("11:00"), 0), 50), 100)   # the market fell with it, for fifty minutes
        cases = {"volume": {("AAA", ev): quiet}, "spy": {("AAA", ev): self.drop, ("SPY", ev): spy}}
        for name, paths in cases.items():
            rep = sh.run(self.client(days, paths, {}), ["AAA"], first, "9999-12-31", pace=wait)
            self.assertEqual(rep["rows"], [], name)
        rep = sh.run(self.client(days, {("AAA", ev): self.drop}, {}), ["AAA"], days[5], "9999-12-31", pace=wait)
        self.assertEqual(len(rep["rows"]), 1)                             # twenty sessions before it by then
        rep = sh.run(self.client(days[20:], {("AAA", ev): self.drop}, {}), ["AAA"], days[23], "9999-12-31", pace=wait)
        self.assertEqual(rep["rows"], [])                                 # only six sessions of usual volume
        rep = sh.run(self.client(days, {("AAA", ev): self.drop}, {}, short={ev}), ["AAA"], first, "9999-12-31", pace=wait)
        self.assertEqual((rep["rows"], rep["short_days"]), ([], [ev]))    # a half day is left out

        class Down:
            def daily_bars(self, symbols, start, adjustment="all", feed="iex"):
                return {s: [{"t": f"{d}T05:00:00Z", "c": 100.0} for d in days] for s in symbols}

            def stock_bars(self, *a, **k):
                raise RuntimeError("403 not allowed")
        import hero.research_flow_daily as fd
        from unittest import mock
        with mock.patch.object(fd.time, "sleep", lambda s: None):
            rep = sh.run(Down(), ["AAA"], first, "9999-12-31", pace=wait)
        self.assertEqual(len(rep["skipped"]), 3)                          # three days fail and none worked: stop
        self.assertIn("403 not allowed", rep["errors"][-1])
        ticks = iter(range(0, 10 ** 9, sh.BUDGET // 2 + 1))
        rep = sh.run(self.client(days, {}, {}), ["AAA"], first, "9999-12-31", clock=lambda: next(ticks), pace=wait)
        self.assertEqual(rep["stopped_at"], days[1])                      # out of time before the second day's request

    def test_shock_line_report_and_combine(self):
        from hero import research_shock as sh
        import json, tempfile
        from pathlib import Path
        mk = lambda k, g, move=-0.06: {"sym": f"S{k % 7}", "day": f"2024-{1 + k // 28:02d}-{1 + k % 28:02d}", "at": "11:15", "thr": 0.05,
                                        "move": move, "volx": 8.0, "entry_at": "11:16", "g": {"5m": g, "close": -g}}
        rows = [mk(k, 0.01 if k % 3 else -0.005) for k in range(90)]      # two in three keep going for five minutes
        go, back = sh.line(rows, "5m", 1), sh.line(rows, "5m", -1)
        self.assertEqual((go["n"], go["stocks"], go["pass"], back["pass"]), (90, 7, True, False))
        self.assertAlmostEqual(go["hit"], 2 / 3, places=2)
        self.assertAlmostEqual(go["mean"], (60 * 0.01 - 30 * 0.005) / 90 - sh.COST, places=5)
        self.assertTrue(sh.line(rows, "close", -1)["pass"])               # and the same events faded to the close
        self.assertFalse(sh.line(rows[:50], "5m", 1)["pass"])             # under sixty events
        late = [mk(k, -0.01 if k < 45 else 0.03) for k in range(90)]      # all of it from the second half
        self.assertFalse(sh.line(late, "5m", 1)["pass"])
        self.assertIsNone(sh.line(rows, "1d", 1))
        rep = {"generated": "2026-11-19", "start": "2024-02-01", "end": "2024-04-30", "feed": "sip", "stocks": 7, "days": 60,
               "short_days": [], "skipped": [], "stopped_at": None, "errors": [], "basis": {"checked": 90, "off": 0, "symbols": []},
               "rows": rows + [mk(k, 0.02, move=0.09) | {"thr": 0.08} for k in range(5)]}
        table, md = sh.report(rep)
        self.assertTrue(table["0.05|涨跌合起来|5m"]["with"]["pass"])
        self.assertIn("主线（5% 一档、涨跌合起来）4 条过了 2 条；全部 16 条过了 4 条", md)
        self.assertIn("| 急跌 | 5 分钟后 | 90 |", md)
        self.assertIn("只有 5 笔，样本少", md)
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.json", Path(tmp) / "b.json"
            a.write_text(json.dumps({**rep, "rows": rows[:40], "end": "2024-03-15"}))
            b.write_text(json.dumps({**rep, "rows": rows[40:], "start": "2024-03-16", "stopped_at": "2024-04-20", "skipped": ["2024-04-01"]}))
            both = sh.combine([b, a])
        self.assertEqual((both["start"], both["end"], len(both["rows"]), both["days"]), ("2024-02-01", "2024-04-30", 90, 120))
        self.assertEqual((both["stopped_at"], both["skipped"], both["basis"]["checked"]), ("2024-04-20", ["2024-04-01"], 180))
        self.assertEqual(sh.PARTS["a"][0], sh.START)


class ResearchFillAudit(unittest.TestCase):
    """hero/research_fill_audit.py: the SPY same-day fills against what the contract really traded."""

    def test_fill_audit_flags_a_fill_at_yesterdays_quote_and_counts_the_money(self):
        import json, tempfile
        from datetime import datetime, timezone
        from pathlib import Path
        from hero import research_fill_audit as fa
        put, call = "SPY261119P00733000", "SPY261119C00740000"
        fills = [{"symbol": put, "side": "buy", "qty": "1", "price": "5.61", "transaction_time": "2026-11-19T14:40:34Z", "order_key": "k1", "execution_key": "e1"},
                 {"symbol": put, "side": "sell", "qty": "1", "price": "12.40", "transaction_time": "2026-11-19T17:20:10Z", "order_key": "k2", "execution_key": "e2"},
                 {"symbol": call, "side": "buy", "qty": "2", "price": "0.50", "transaction_time": "2026-11-19T15:00:40Z", "order_key": "k3", "execution_key": "e3"},
                 {"symbol": call, "side": "buy", "qty": "1", "price": "0.52", "transaction_time": "2026-11-19T15:00:41Z", "order_key": "k3", "execution_key": "e4"},
                 {"symbol": "SPY261120P00730000", "side": "buy", "qty": "1", "price": "3.00", "transaction_time": "2026-11-19T15:00:41Z", "order_key": "k4", "execution_key": "e5"},
                 {"symbol": "SPY261009P00771000", "side": "buy", "qty": "1", "price": "0.20", "transaction_time": "2026-10-09T14:00:41Z", "order_key": "k5", "execution_key": "e6"}]
        trades = [{"kind": "sleeve_fill", "sleeve": "spy0dte-near-1000", "symbol": put, "ts": "2026-11-19T14:40:39+00:00", "price": 5.61, "qty": 1},
                  {"kind": "sleeve_plan_fill", "sleeve": "spy0dte-old-plan-500", "symbol": "SPY261119P00731000", "ts": "2026-11-19T15:00:25+00:00", "price": 4.58, "qty": 1},
                  {"kind": "sleeve_plan_fill", "sleeve": "sniper-plan-500", "symbol": "INTC261120C00059000", "ts": "2026-11-19T14:30:25+00:00", "price": 0.9, "qty": 1}]
        bar = lambda t, l, h, c, v=10, vw=None: {"t": t, "o": c, "h": h, "l": l, "c": c, "v": v, **({"vw": vw} if vw else {})}
        market = {put: [bar("2026-11-18T20:59:00Z", 5.5, 5.7, 5.60), bar("2026-11-19T14:39:00Z", 1.63, 1.92, 1.89, 10, 1.80), bar("2026-11-19T14:40:00Z", 1.82, 2.31, 1.82, 30, 2.00),
                        bar("2026-11-19T17:20:00Z", 12.0, 12.6, 12.5, 5, 12.3)],
                  call: [bar("2026-11-19T15:02:00Z", 0.48, 0.55, 0.50)],                     # nothing in the minute itself: three minutes each side
                  "SPY261119P00731000": [bar("2026-11-18T20:58:00Z", 4.4, 4.5, 4.49), bar("2026-11-19T15:00:00Z", 1.18, 1.35, 1.30)]}

        class Fake:
            asked = []

            def option_bars(self, symbols, start, end, timeframe="1Day"):
                Fake.asked.append((symbols, start, end, timeframe))
                return {s: market[s] for s in symbols if s in market}
        wait = type("P", (), {"wait": lambda self: None})()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "journal-s500").mkdir()
            (root / "journal-s500" / "fills.jsonl").write_text("\n".join(json.dumps(f) for f in fills) + "\n")
            (root / "journal-s500" / "trades.jsonl").write_text("\n".join(json.dumps(t) for t in trades) + "\n")
            rep = fa.run(Fake(), root, now=datetime(2026, 11, 19, 17, 50, tzinfo=timezone.utc), pace=wait)
        self.assertEqual(Fake.asked, [([call, "SPY261119P00731000", put], "2026-11-14T13:00:00Z", "2026-11-19T17:30:00Z", "1Min")])   # not the newest minutes
        self.assertNotIn("order_key", json.dumps(rep))                               # a public repository
        buy, two, sell = rep["real"]                                                 # in time order; next-day expiry and the day before SINCE are not in
        self.assertEqual((buy["verdict"], buy["stale"], buy["prior"], buy["sleeves"]), ("high", True, 5.60, ["spy0dte-near-1000"]))
        self.assertAlmostEqual(buy["market"]["vw"], (1.80 * 10 + 2.00 * 30) / 40)
        self.assertAlmostEqual(buy["flatter"], (1.95 - 5.61) * 100, places=2)        # the books are short by this much
        self.assertEqual((sell["verdict"], sell["stale"]), ("ok", False))
        self.assertAlmostEqual(sell["flatter"], (12.40 - 12.3) * 100, places=2)
        self.assertEqual((two["qty"], two["verdict"], two["market"]["span"]), (3.0, "ok", fa.WIDE))
        self.assertAlmostEqual(two["price"], (2 * 0.50 + 0.52) / 3, places=4)
        (plan,) = rep["plan"]
        self.assertEqual((plan["symbol"][-9:], plan["verdict"], plan["stale"]), ("P00731000", "high", True))
        md = fa.report(rep)
        self.assertIn("| 买入 | 2 | 1 | 1 | 0 | 0 | 1 | −$368 |", md)
        self.assertIn("| 11-19 09:40 | near-1000 | 261119P00733000 | 买入 | 1 | $5.61 | $1.63–2.31，$1.95 | $5.60 | −$366 | 是 |", md)
        self.assertIn("这些订单账面合计 +$527", md)                                    # 1,240 - 561 - 152
        self.assertEqual(fa.verdict(0.01, {"lo": 0.03, "hi": 0.03}), "ok")          # two cents of slack on a cheap contract
        self.assertEqual(fa.judge({"hhmm": "10:00", "side": "buy", "price": 1.0, "qty": 1}, {}, None)["verdict"], "none")


class Daybook(unittest.TestCase):
    """hero/daybook.py: every past session as a card, and a day read against the earlier days that looked the same."""

    def test_daybook_card_holds_what_the_morning_knew(self):
        from hero import daybook as db
        up = [(f"d{i:02d}", 100 + i, 101 + i, 99 + i, 100.0 + i) for i in range(21)]          # twenty closes up in a row
        today = ("d21", 121.2, 123.0, 119.0, 118.0)
        (c,) = db.cards(up + [today], {"d21": {"m10": -0.006, "p1000": 120.47, "p1530": 118.5}})
        self.assertEqual((c["pc"], c["streak"], c["above20"]), (120.0, 20, True))
        self.assertAlmostEqual(c["gap"], 0.01)
        lab = db.labels(c)
        self.assertEqual((lab["gap"], lab["streak"], lab["trend"], lab["m10"]), ("高开 1% 以上", "连涨 3 天以上", "20 日均线上方", "10:00 跌 0.5% 以上"))
        self.assertEqual(lab["vol"], "波动 10% 以下")
        ask = lambda q: db.OUTCOMES[q][1](c)
        self.assertEqual((ask("up"), ask("big"), ask("against"), ask("cont"), ask("far"), ask("move10")), (False, True, True, True, True, True))
        down = up[:18] + [("d18", 0, 0, 0, 117.0), ("d19", 0, 0, 0, 116.0), ("d20", 0, 0, 0, 115.0)]
        (c,) = db.cards(down + [("d21", 115.0, 115.5, 114.5, 115.2)], {})
        self.assertEqual((c["streak"], c["above20"], db.labels(c)["gap"]), (-3, True, "平开"))
        self.assertNotIn("m10", db.labels(c))
        self.assertIsNone(db.OUTCOMES["against"][1](c))                    # a flat open has no gap to go against
        self.assertIsNone(db.OUTCOMES["cont"][1]({**c, "m10": -0.001, "p1000": 115.0}))   # the "10:00 持平" label: no direction asked
        self.assertEqual(db.bucket(-0.001, db.M10S), "10:00 持平")

    def test_daybook_reads_only_earlier_days_and_scores_against_the_base_rate(self):
        from hero import daybook as db
        from unittest import mock

        def card(i, wild):
            pc = 100.0
            c = pc * (1.02 if i % 2 else 0.98) if wild else pc * (1.001 if i % 2 else 0.999)
            return {"day": f"2020-{1 + i // 28:02d}-{1 + i % 28:02d}", "o": pc, "h": max(pc, c), "l": min(pc, c), "c": round(c, 2), "pc": pc,
                    "gap": 0.0, "streak": 1, "above20": True, "rv20": 0.25 if wild else 0.08,
                    "m10": 0.002 if i % 2 else -0.002, "p1000": pc * (1.002 if i % 2 else 0.998), "p1530": c}
        cs = [card(i, wild=i % 5 < 2) for i in range(200)]                 # two days in five are wild, and volatility says which
        book = db.Book(cs)
        wild = db.labels(cs[0])
        idx, kept = book.alike(wild, "open", 200)
        self.assertEqual((len(idx), kept), (80, ("gap", "vol", "streak", "trend")))
        self.assertTrue(all(i < 50 for i in book.alike(wild, "open", 50)[0]))          # only the days before it
        idx, kept = book.alike(wild, "open", 50)
        self.assertEqual((len(idx), kept), (50, ("gap",)))                 # twenty wild days so far: conditions dropped until thirty match
        r = book.read(wild, "open", 200)
        self.assertEqual((r["q"]["big"]["k"], r["q"]["big"]["n"], r["q"]["big"]["base"]), (80, 80, 0.4))
        self.assertAlmostEqual(r["q"]["big"]["p"], (80 + db.PRIOR * 0.4) / (80 + db.PRIOR), places=4)
        self.assertEqual(r["q"]["against"]["n"], 0)                        # flat opens: not asked
        with mock.patch.object(db, "WARM", 100):
            sc = db.score(book)
            md = db.report(book, sc)
        self.assertTrue(sc["open|big"]["pass"])
        self.assertGreater(sc["open|big"]["skill"], 0.5)
        self.assertFalse(sc["open|up"]["pass"])                            # up and down alternate whatever the labels say
        self.assertEqual(sc["open|big"]["n"], 100)
        self.assertNotIn("open|against", sc)
        self.assertIn("| 开盘 | 收盘对昨收超过 1% | 100 | 40% |", md)
        self.assertIn("过去同样的日子", md)
        self.assertNotIn("反着缺口走） | 0 / 0", md)                         # questions that do not apply are left out of the read


class DaybookReplay(unittest.TestCase):
    def test_replay_reads_each_day_from_the_days_before_and_splits_the_follow_trade_by_flag(self):
        from hero import daybook as db
        from hero import research_daybook_replay as rp

        def card(i, wild):
            pc = 100.0
            c = pc * (1.02 if i % 2 else 0.98) if wild else pc * (1.001 if i % 2 else 0.999)
            return {"day": f"2020-{1 + i // 28:02d}-{1 + i % 28:02d}", "o": pc, "h": max(pc, c), "l": min(pc, c), "c": round(c, 2), "pc": pc,
                    "gap": 0.0, "streak": 1, "above20": True, "rv20": 0.25 if wild else 0.08,
                    "m10": 0.002 if i % 2 else -0.002, "p1000": pc * (1.002 if i % 2 else 0.998), "p1530": c}
        cs = [card(i, wild=i % 5 < 2) for i in range(200)]
        book = db.Book(cs)
        rows = rp.walk(book, cs[150]["day"])
        self.assertEqual((len(rows), rows[0]["day"]), (50, cs[150]["day"]))
        first = rows[0]                                                    # day 150 is a wild one: sixty wild days before it, all big
        self.assertAlmostEqual(first["open"]["big"][0], (60 + db.PRIOR * 0.4) / (60 + db.PRIOR), places=3)
        self.assertEqual((first["open"]["big"][1], first["open_days"], first["y"]["big"]), (0.4, 60, True))
        t = rp.tally(rows, "open", "big", rp.FLAG_OPEN)
        self.assertEqual((t["on"], t["off"]), ((20, 20), (0, 30)))         # every flagged day was big and no other day was
        self.assertLess(t["brier"], t["brier_base"])
        fl = {r["day"]: {"kind": "C", "ret": 1.0 if r["y"]["big"] else -0.9} for r in rows[:40]}
        self.assertEqual(len(rp.trade(rows, fl, lambda r: True)), 40)
        flagged = rp.trade(rows, fl, lambda r: r["open"]["big"][0] >= rp.FLAG_OPEN)
        self.assertEqual((len(flagged), {r for _, r in flagged}), (16, {1.0}))
        md, verdicts = rp.report({"generated": "2026-11-19", "since": cs[150]["day"], "rows": rows, "follow": fl})
        self.assertIn("| 开盘时：今天收盘对昨收会超过 1% | 20 / 20（100%） | 0 / 30（0%） |", md)
        self.assertIn("只有档案 10:00 点名", md)
        self.assertEqual(rp.other_indexes(rows, lambda r: True, rp.ROOT / "research" / "no-such-file.json"), {})


class DaybookLong(unittest.TestCase):
    """hero/research_daybook_long.py: the daybook's days with month-out and quarter-out options."""

    def test_long_contract_is_the_monthly_expiry_and_the_nearest_five_dollar_strike(self):
        from datetime import date
        from hero import research_daybook_long as dl
        self.assertEqual(dl.third_friday(2026, 12), date(2026, 12, 18))
        open_days = {"2025-03-10", "2025-04-17", "2025-04-21", "2025-06-30"}       # Good Friday 04-18 is not a session
        self.assertEqual(dl.expiry("2025-03-10", 25, open_days), "2025-04-17")
        self.assertEqual(dl.expiry("2025-03-10", 80, open_days), "2025-06-20")
        self.assertEqual(dl.expiry("2026-11-19", 25, {"2026-11-19"}), "2026-12-18")  # a date the cards do not reach yet is taken as it is
        lg = dl.legs("2026-11-19", 736.54, {"2026-11-19"})
        self.assertEqual((lg["1m"]["strike"], lg["1m"]["C"], lg["3m"]["P"]), (735, "SPY261218C00735000", "SPY270219P00735000"))

    def test_long_run_prices_each_leg_and_the_line_asks_for_profit_after_costs(self):
        from datetime import datetime, timezone
        from hero import research_daybook_long as dl
        days = ["2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13", "2026-11-16", "2026-11-17", "2026-11-18"]
        cards = [{"day": d, "p1000": 736.54, "m10": -0.002 if i == 0 else 0.004} for i, d in enumerate(days)]

        class Fake:
            asked = []

            def option_bars(self, symbols, start, end, timeframe="1Day"):
                Fake.asked.append((start, end, timeframe))
                if timeframe == "1Min":
                    return {s: [{"t": start[:17] + "01Z", "c": 99.0}, {"t": start, "c": 10.0 if "C0" in s else 12.0}] for s in symbols if "1218" in s}
                return {s: [{"t": f"{d}T05:00:00Z", "c": (10.0 if "C0" in s else 12.0) + k * (1 if "P0" in s else -1)} for k, d in enumerate(days)]
                        for s in symbols if "1218" in s}
        wait = type("P", (), {"wait": lambda self: None})()
        rep = dl.run(Fake(), cards, pace=wait, now=datetime(2026, 11, 19, 21, 0, tzinfo=timezone.utc))
        self.assertEqual((len(rep["rows"]), rep["skipped"], rep["stopped_at"]), (7, [], None))
        self.assertEqual(Fake.asked[0], ("2026-11-10T15:00:00Z", "2026-11-10T15:30:00Z", "1Min"))
        self.assertEqual(Fake.asked[1], ("2026-11-10T00:00:00Z", "2026-11-17T23:59:59Z", "1Day"))
        first = rep["rows"][0]
        self.assertEqual((first["kind"], first["legs"]["1m"]["in"], first["legs"]["3m"]["in"]), ("P", {"C": 10.0, "P": 12.0}, {"C": None, "P": None}))
        self.assertEqual(first["legs"]["1m"]["out"]["5d"], {"C": 5.0, "P": 17.0})
        leg = first["legs"]["1m"]
        self.assertAlmostEqual(dl.result(leg, "P", "with", "5d", 0.05), 17 * 0.95 / (12 * 1.05) - 1)
        self.assertAlmostEqual(dl.result(leg, "P", "both", "5d", 0.0), 22 / 22 - 1)       # the call lost what the put made
        self.assertIsNone(dl.result(first["legs"]["3m"], "P", "with", "5d", 0.05))       # nothing traded: left out
        self.assertIsNone(dl.result(rep["rows"][-1]["legs"]["1m"], "C", "with", "5d", 0.05))   # five sessions on is not here yet
        on = [(f"2026-01-{k + 1:02d}", 0.05) for k in range(60)]
        off = [(f"2026-01-{k + 1:02d}", -0.02) for k in range(60)]
        self.assertTrue(dl.judge(on, off)["pass"])
        self.assertFalse(dl.judge(on[:59], off)["pass"])                               # fifty-nine days
        self.assertFalse(dl.judge([(d, -0.01) for d, _ in on], off)["pass"])           # better than the other days, but a loss
        lucky = [(d, 3.0 if k < 3 else -0.01) for k, (d, _) in enumerate(on)]
        self.assertFalse(dl.judge(lucky, off)["pass"])                                 # three days carry it
        reads = {d: {"m10": 0.006, "open": {"big": (0.5, 0.24)}, "1000": {"move10": (0.6, 0.35)}} for d in days[:4]} | \
                {d: {"m10": 0.001, "open": {"big": (0.1, 0.24)}, "1000": {"move10": (0.2, 0.35)}} for d in days[4:]}
        table, md = dl.report(rep, reads)
        self.assertIn("## 一个月到期，顺着方向买一张", md)
        self.assertEqual(table["1m|with|close|cond"]["n"], 4)
        self.assertNotIn("3m|with|close|cond", {k for k, v in table.items() if v})     # no quarter-out prices in this fake
        self.assertIn("条线过了 0 条", md)

    def test_long_line_on_other_underlyings_needs_every_check_at_both_costs(self):
        from datetime import datetime, timezone
        from hero import research_daybook_long as dl
        days = [f"2026-{m:02d}-{d:02d}" for m in (1, 2, 3, 4) for d in range(1, 29)]
        pos = {d: i for i, d in enumerate(days)}
        self.assertEqual(dl.stretches([(days[0], 0.1), (days[3], 0.3), (days[20], -0.1)], pos), [0.2, -0.1])   # under five sessions apart: one stretch
        spread = [days[k] for k in range(0, 100, 2)]                               # fifty days, each its own run of stretches
        good = {c: [(d, 0.05 - c) for d in spread] for c in dl.LINE_COSTS}
        self.assertTrue(dl.line(good, pos)["pass"])
        thin = {0.01: [(d, 0.015) for d in spread], 0.02: [(d, -0.005) for d in spread]}
        self.assertFalse(dl.line(thin, pos)["pass"])                               # gone at the higher cost
        self.assertFalse(dl.line({c: xs[:39] for c, xs in good.items()}, pos)["pass"])   # thirty-nine days
        lumpy = {c: [(d, 0.6 if k < 3 else -0.01) for k, d in enumerate(spread)] for c in dl.LINE_COSTS}
        self.assertFalse(dl.line(lumpy, pos)["pass"])                              # three days carry it
        one = {c: [(days[k], 0.09 if k < 30 else -0.03) for k in range(64)] for c in dl.LINE_COSTS}
        v = dl.line(one, pos)
        self.assertEqual((v["costs"]["0.01"]["stretches"], v["pass"]), (1, False))   # one long stretch, and its second half lost
        self.assertIsNone(dl.line({0.01: [], 0.02: []}, pos))
        cards = [{"day": d, "p1000": 700.0, "m10": 0.001} for d in days]
        reads = {d: {"m10": 0.001, "1000": {"move10": (0.6 if k in (30, 31) else 0.2, 0.35)}} for k, d in enumerate(days)}

        class Fake:
            def stock_bars(self, symbols, start, end, timeframe="1Min", feed="iex"):
                return {s: [{"t": start, "c": 652.0 if s == "QQQ" else 148.0}] for s in symbols}

            def option_bars(self, symbols, start, end, timeframe="1Day"):
                if timeframe == "1Min":
                    return {s: [{"t": start, "c": 10.0}] for s in symbols}
                return {s: [{"t": f"{d}T05:00:00Z", "c": 14.0 if s.startswith("QQQ") and "C0" in s else 9.0} for d in days] for s in symbols}
        wait = type("P", (), {"wait": lambda self: None})()
        rep = dl.run_others(Fake(), cards, reads, unds=("QQQ", "NVDA"), pace=wait, now=datetime(2026, 6, 1, tzinfo=timezone.utc))
        self.assertEqual((rep["flag_days"], rep["control_days"]), ([days[30], days[31]], 11))   # every tenth session, less the flagged one
        q = next(r for r in rep["rows"] if r["und"] == "QQQ" and r["day"] == days[30])
        self.assertEqual((q["group"], q["strike"], q["in"], q["out"]), ("flag", 650, {"C": 10.0, "P": 10.0}, {"C": 14.0, "P": 9.0}))
        self.assertAlmostEqual(dl.both(q, 0.01), 23 * 0.99 / (20 * 1.01) - 1)
        n = next(r for r in rep["rows"] if r["und"] == "NVDA" and r["day"] == days[30])
        self.assertEqual(n["strike"], 150)
        table, md = dl.report_others(rep, pos)
        self.assertFalse(table["verdict"]["indexes"])                              # two days are not forty
        self.assertIn("| QQQ | 2 |", md)
        self.assertIn("**指数：不过。个股：不过（7 只里过了 0 只）。**", md)


class ResearchVertical(unittest.TestCase):
    """hero/research_vertical.py: three-month vertical spreads, per $1 at risk."""

    def test_vertical_spread_pays_per_dollar_at_risk_under_each_exit(self):
        from hero import research_vertical as v
        s = [("d0", 2.0), ("d1", 2.5), ("d2", 3.6), ("d3", 0.9)]
        self.assertEqual(v.spread("C", 100, 105, s, 104, 0.0, True), {"expiry": 1.0, "tp": 0.8, "tp_sl": 0.8})       # bull call: 4 back on 2 paid
        self.assertEqual(v.spread("P", 95, 100, s, 104, 0.0, True)["expiry"], -1.0)                                  # bear put: worthless above 100
        credit = v.spread("P", 95, 100, s, 104, 0.0, False)                                                          # bull put: 2 received, 3 at risk
        self.assertEqual((credit["expiry"], credit["tp"], credit["tp_sl"]), (0.6667, 0.3667, -0.5333))               # the stop comes before the gain
        self.assertEqual(v.spread("C", 100, 105, s, 104, 0.0, False)["expiry"], -0.6667)                             # bear call: owes 4
        self.assertAlmostEqual(v.spread("C", 100, 105, s, 104, 0.05, True)["expiry"], 4 / 2.1 - 1, places=4)         # costs on the way in, none at expiry
        self.assertAlmostEqual(v.spread("P", 95, 100, s, 104, 0.05, False)["expiry"], 1.9 / 3.1, places=4)
        self.assertIsNone(v.spread("C", 100, 105, [("d0", 5.2)], 104, 0.0, True))                                    # dearer than its width: a stale print
        self.assertIsNone(v.spread("C", 100, 100, s, 104, 0.0, True))
        wild = [("d0", 2.0), ("d1", -1.5), ("d2", 7.0)]                         # legs printed at different moments
        self.assertEqual(v.spread("C", 100, 105, wild, 104, 0.0, True)["tp_sl"], -1.0)      # never worse than losing what was paid
        self.assertEqual(v.spread("P", 95, 100, [("d0", 2.0), ("d1", 7.0)], 104, 0.0, False)["tp_sl"], -1.0)   # nor more than the width less the credit
        self.assertEqual((v.strike(736.54, 1.05), v.strike(128.0, 0.95)), (775.0, 120.0))
        up = [100.0 + k * 0.1 for k in range(260)]
        t = v.day_types(up, 259, True)
        self.assertEqual((t["above50"], t["below50"], t["streak3"], t["big_drop"], t["dd10"]), (True, False, False, False, False))
        down = up[:256] + [118.0, 115.0, 112.0, 100.0]
        t = v.day_types(down, 259, False)
        self.assertEqual((t["below50"], t["streak3"], t["big_drop"], t["dd10"]), (True, True, True, True))
        self.assertIsNone(v.day_types(up, 100, True))
        self.assertTrue(v.split_inside([1200.0, 120.0], [120.0, 120.0], 0, 1))
        self.assertFalse(v.split_inside([100.0, 104.0], [99.0, 104.0], 0, 1))

    def test_vertical_run_prices_every_structure_and_the_report_splits_by_trend(self):
        from datetime import date, datetime, timedelta, timezone
        from hero import research_vertical as v
        days, d = [], date(2023, 1, 3)
        while d <= date(2024, 7, 31):
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        close = {x: 500.0 + k * 0.2 for k, x in enumerate(days)}

        class Fake:
            asked = 0

            def daily_bars(self, symbols, start, adjustment="all", feed="iex"):
                return {s: [{"t": f"{x}T05:00:00Z", "c": close[x]} for x in days] for s in symbols}

            def option_bars(self, symbols, start, end, timeframe="1Day"):
                Fake.asked += 1
                out = {}
                for sym in symbols:
                    k, call = int(sym[-8:]) / 1000, sym[-9] == "C"
                    m = lambda x: close[x] - k if call else k - close[x]                    # a smooth hinge: worth more the further in the money
                    out[sym] = [{"t": f"{x}T05:00:00Z", "c": 0.5 * (m(x) + (m(x) ** 2 + 900) ** 0.5)} for x in days if start[:10] <= x <= end[:10]]
                return out
        wait = type("P", (), {"wait": lambda self: None})()
        with unittest.mock.patch.object(v, "START", "2024-02-01"):
            rep = v.run(Fake(), unds=("SPY",), pace=wait, now=datetime(2024, 8, 1, tzinfo=timezone.utc), big_days={"2024-02-01"})
        rows = rep["rows"]
        self.assertEqual((rows[0]["day"], rows[0]["exp"], rows[0]["types"]["daybook"], rows[1]["types"]["daybook"]), ("2024-02-01", "2024-05-17", True, False))
        self.assertTrue(all(r["exp"] <= "2024-07-31" for r in rows))                 # only trades that have expired
        self.assertEqual(Fake.asked, len(rows))
        first = rows[0]["res"]
        self.assertEqual(set(first), set(v.STRUCTS))
        self.assertGreater(first["call_atm_5"]["0.05"]["expiry"], 0)                 # a steady rise: the bull call pays
        self.assertEqual(first["bear_put_atm_5"]["0.05"]["expiry"], -1.0)            # and the bear put expires worthless
        self.assertGreater(first["put_otm5_5"]["0.02"]["expiry"], first["put_otm5_5"]["0.05"]["expiry"])
        self.assertEqual(set(rows[0]["legs"]), {"C0.95", "C1.00", "C1.05", "C1.10", "P0.85", "P0.90", "P0.95", "P1.00"})   # every leg's entry price is kept
        self.assertEqual(rows[0]["strikes"]["1.00"], v.strike(rows[0]["spot"], 1.0))
        table, md = v.report(rep)
        self.assertIn("## 指数（SPY、QQQ）：全貌", md)
        self.assertIn("顺着选（均线上方看涨、下方看跌）", md)
        key = next(k for k in table if "trend" in k and "顺着选" in k and "付钱" in k)
        self.assertEqual(table[key]["n"], len(rows))
        always = next(k for k in table if "trend" in k and "一直做看涨" in k and "付钱" in k)
        self.assertAlmostEqual(table[key]["mean"], table[always]["mean"])            # above its average every day: the same choice


class DataGuard(unittest.TestCase):
    """A split day (11-20: SNDK 8-for-1) must not read as an 87% crash: the name is skipped and the reason is noted once."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.j = Journal(Path(self.tmp.name))

    def run_at(self, broker, day=date(2026, 11, 20), hhmm="09:50", pool=("SPLT", "REAL", "CALM")):
        from types import SimpleNamespace
        return SimpleNamespace(c=broker, today=day, hhmm=hhmm, j=self.j, specs=[], cache={"pool": list(pool)})

    def broker(self):
        b = SleeveBroker(lambda s: (0.40, 0.50))
        snap = lambda o, p, prev: {"dailyBar": {"o": o, "l": min(o, p)}, "latestTrade": {"p": p}, "prevDailyBar": {"c": prev}}
        b.snaps = {"SPLT": snap(97.0, 100.0, 800.0),      # 8-for-1 today: the broker's last close is still the old shares
                   "REAL": snap(68.0, 70.0, 100.0),       # a real 30% fall
                   "CALM": snap(100.0, 100.0, 100.0)}
        b.option_contracts = lambda und, **kw: [
            {"symbol": f"{und}{kw['expiration_date_lte']}C{k}", "strike_price": str(k), "expiration_date": kw["expiration_date_lte"],
             "type": "call"} for k in range(60, 131)]
        b.asked = []
        bars = b.daily_bars
        def daily_bars(syms, start, adjustment="all"):
            b.asked.append(adjustment)
            return bars(syms, start, adjustment)
        b.daily_bars = daily_bars
        return b

    def notes(self):
        path = Path(self.tmp.name) / "trades.jsonl"
        rows = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
        return [r for r in rows if r["kind"] == "data_guard"]

    def test_what_reads_as_a_split(self):
        from hero import sleeve_rules as sr
        self.assertTrue(sr.odd(800.0, 100.0) and sr.odd(100.0, 50.5) and sr.odd(100.0, 200.0) and sr.odd(100.0, 54.9))
        self.assertFalse(sr.odd(100.0, 56.0) or sr.odd(100.0, 150.0) or sr.odd(100.0, 179.0))   # big, but moves
        self.assertFalse(sr.odd(0.0, 100.0) or sr.odd(100.0, 0.0))                              # no price: not this guard

    def test_a_split_day_snapshot_is_left_out_and_noted_once_a_day(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        got = sr.snaps(self.run_at(b), ["SPLT", "REAL", "CALM"])
        self.assertEqual(sorted(got), ["CALM", "REAL"])
        note = self.notes()
        self.assertEqual((len(note), note[0]["symbol"]), (1, "SPLT"))
        self.assertIn("现价 $100.00 对昨收 $800.00 是 -88%", note[0]["why"])
        self.assertIn("今天所有规则跳过它", note[0]["why"])
        r = self.run_at(b, hhmm="10:05")                                    # the next cycle: a new process, the same day
        self.assertNotIn("SPLT", sr.snaps(r, ["SPLT"]))
        self.assertNotIn("SPLT", sr.snaps(r, ["SPLT", "CALM"]))             # and again from this cycle's own cache
        self.assertEqual(len(self.notes()), 1)
        self.assertEqual(self.j.alerts()["data_guard"], {"SPLT": "2026-11-20"})
        sr.snaps(self.run_at(b, day=date(2026, 11, 23)), ["SPLT"])         # still odd the next session: said again
        self.assertEqual(len(self.notes()), 2)

    def test_the_gap_rule_does_not_buy_the_split(self):
        from hero import sleeve_rules as sr
        slot, picks = sr.Gap().entries(self.run_at(self.broker()), {"n": 2}, {"slots": {}, "cash": 500.0})
        self.assertEqual([p["und"] for p in picks], ["REAL"])               # 97 / 800 would have been the biggest "gap"

    def test_daily_history_is_split_adjusted_and_an_unadjusted_split_is_left_out(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        days = [date(2026, 9, 1) + timedelta(days=i) for i in range(80)]
        days = [d for d in days if d.weekday() < 5 and d < date(2026, 11, 20)]
        bar = lambda d, c: {"t": d.isoformat() + "T04:00:00Z", "o": c, "h": c, "l": c, "c": c}
        b.bars = {"SPLT": [bar(d, 800.0) for d in days[:-1]] + [bar(days[-1], 100.0)],                   # not adjusted yet
                  "REAL": [bar(d, 100.0) for d in days[:20]] + [bar(d, 300.0) for d in days[20:]],       # tripled in September
                  "CALM": [bar(d, 100.0) for d in days]}
        r = self.run_at(b)
        cl = sr.closes(r, ["SPLT", "REAL", "CALM"], 120)
        self.assertEqual(sorted(cl), ["CALM", "REAL"])                      # an old jump is a move; a fresh one is not trusted
        self.assertEqual(sorted(sr.history(r, ["SPLT", "CALM"], 120)), ["CALM"])
        self.assertEqual(set(b.asked), {"split"})
        note = self.notes()
        self.assertEqual((len(note), note[0]["symbol"]), (1, "SPLT"))
        self.assertIn("$800.00 → $100.00（-88%）", note[0]["why"])

    def test_the_rules_that_read_bars_themselves_ask_for_adjusted_ones(self):
        from hero import sleeve_rules as sr
        b = self.broker()
        r = self.run_at(b, hhmm="09:40")
        sr.BreakGap().entries(r, {"id": "breakgap-500"}, {"slots": {}, "cash": 500.0})
        r = self.run_at(b, hhmm="10:05")
        sr.Pead().entries(r, {"id": "pead-500"}, {"slots": {}, "cash": 500.0, "pead_watch": {"2026-11-19": ["CALM"]}})
        self.assertEqual((len(b.asked) >= 2, set(b.asked)), (True, {"split"}))


class ResearchTools(unittest.TestCase):
    """The arithmetic under the tools-by-environment page: option values, each tool's result at expiry, the volatility fit."""

    def test_black_scholes_keeps_parity_and_implied_gives_the_volatility_back(self):
        from hero import research_tools as rt
        s, k, t, r, q, v = 100.0, 105.0, 0.25, 0.04, 0.01, 0.3
        c, p = rt.bs(s, k, t, r, q, v, "C"), rt.bs(s, k, t, r, q, v, "P")
        self.assertAlmostEqual(c - p, s * math.exp(-q * t) - k * math.exp(-r * t), places=9)      # put-call parity
        self.assertAlmostEqual(rt.implied(c, s, k, t, r, q, "C"), v, places=6)
        self.assertAlmostEqual(rt.implied(p, s, k, t, r, q, "P"), v, places=6)
        self.assertIsNone(rt.implied(0.0, s, k, t, r, q, "C"))
        self.assertIsNone(rt.implied(200.0, s, k, t, r, q, "C"))                                  # dearer than any volatility gives
        self.assertEqual((rt.bs(110.0, 100.0, 0.0, r, q, v, "C"), rt.bs(110.0, 100.0, 0.0, r, q, v, "P")), (10.0, 0.0))

    def test_each_tool_at_expiry(self):
        from hero import research_tools as rt
        k = {"0.85": 85.0, "0.90": 90.0, "0.95": 95.0, "1.00": 100.0, "1.05": 105.0, "1.10": 110.0}
        leg = {"C0.95": 8.0, "C1.00": 5.0, "C1.05": 3.0, "C1.10": 1.5, "P1.00": 4.0, "P0.95": 2.0, "P0.90": 1.0, "P0.85": 0.5}
        up = rt.tools(100.0, 108.0, k, leg, cost=0.0)                      # the stock ends 8% higher
        self.assertEqual(up["call_atm"], (3.0, 5.0))                       # 8 of value for 5
        self.assertEqual(up["call_otm"], (0.0, 3.0))                       # 3 of value for 3
        self.assertEqual(up["bull_call"], (3.0, 2.0))                      # the 5-wide spread is worth 5, cost 2
        self.assertEqual(up["bull_put"], (1.0, 4.0))                       # keeps the 1 it was paid; 4 could have been lost
        self.assertEqual(up["csp_atm"], (4.0, 96.0))
        self.assertEqual(up["csp_otm"], (2.0, 93.0))
        self.assertEqual(up["covered"], (8.0, 97.0))                       # capped at 105: 5 on the shares + 3 received
        self.assertEqual(up["straddle"], (-1.0, 9.0))                      # moved 8, paid 9
        self.assertEqual(up["put_atm"], (-4.0, 4.0))
        self.assertEqual(up["bear_put"], (-2.0, 2.0))
        self.assertEqual(up["bear_call"], (-1.5, 3.5))                     # sold for 1.5, ends 3 in the money
        self.assertAlmostEqual(up["shares"][0], 8.0 - 0.104, places=6)     # 0.05% each way
        down = rt.tools(100.0, 88.0, k, leg, cost=0.0)                     # the stock ends 12% lower
        self.assertEqual((down["call_atm"], down["bull_call"]), ((-5.0, 5.0), (-2.0, 2.0)))
        self.assertEqual(down["bull_put"], (-4.0, 4.0))                    # through both strikes: the whole risk
        self.assertEqual(down["csp_otm"], (-5.0, 93.0))                    # 95 - 88 = 7 lost, 2 received
        self.assertEqual(down["covered"], (-9.0, 97.0))
        self.assertEqual((down["put_atm"], down["bear_put"], down["bear_call"]), ((8.0, 4.0), (3.0, 2.0), (1.5, 3.5)))
        self.assertEqual(down["straddle"], (3.0, 9.0))
        dear = rt.tools(100.0, 108.0, k, leg, cost=0.05)                   # buying pays 5% more, selling gets 5% less
        self.assertAlmostEqual(dear["call_atm"][1], 5.25)
        self.assertAlmostEqual(dear["bull_put"][0], 0.95)
        self.assertAlmostEqual(dear["bull_put"][1], 4.05)
        self.assertNotIn("bull_call", rt.tools(100.0, 108.0, k, {**leg, "C1.05": 5.5}, cost=0.0))   # legs that make no sense
        self.assertNotIn("call_atm", rt.tools(100.0, 108.0, k, {**leg, "C1.00": None}, cost=0.0))

    def test_a_row_carries_both_ways_of_counting(self):
        from hero import research_tools as rt
        k = {"0.85": 85.0, "0.90": 90.0, "0.95": 95.0, "1.00": 100.0, "1.05": 105.0, "1.10": 110.0}
        leg = {"C0.95": 8.0, "C1.00": 5.0, "C1.05": 3.0, "C1.10": 1.5, "P1.00": 4.0, "P0.95": 2.0, "P0.90": 1.0, "P0.85": 0.5}
        types = {"above50": False, "below50": True, "dd10": True, "big_drop": False, "streak3": False}
        r = rt.row("AAA", "2022-05-02", "2022-08-19", 100.0, 88.0, types, k, leg)
        self.assertEqual((r["env"], r["below_short_put"], r["above_short_call"]), ("down", True, False))
        self.assertAlmostEqual(r["risk"]["bull_call"], -1.0)               # paid 2.1 with costs, worth nothing
        self.assertAlmostEqual(r["stock"]["bull_call"], -0.021)            # $210 on $10,000 of stock
        self.assertAlmostEqual(r["stock"]["shares"], -0.12094, places=5)   # $1,209 on the same shares (12 down, 0.05% each way)

    def test_the_volatility_fit_and_the_days_since_a_crossing(self):
        from hero import research_tools as rt
        a, b = [0.2, 0.3, 0.5, 0.25], [0.15, 0.2, 0.3, 0.4]
        p, q = rt.fit2(a, b, [0.4 * x + 1.1 * z for x, z in zip(a, b)])
        self.assertAlmostEqual(p, 0.4, places=9)
        self.assertAlmostEqual(q, 1.1, places=9)
        obs = {"AAA": [{"day": f"2025-01-{d:02d}", "atm": 0.4 * rv + 1.1 * v3, "rv": rv, "v3": v3,
                        "skew": {"P0.90": 1.2, "P0.95": 1.1, "C1.05": 0.95, "C1.10": 0.9}}
                       for d, (rv, v3) in enumerate([(0.2 + 0.01 * (i % 7), 0.15 + 0.005 * (i % 5)) for i in range(28)], 1)]}
        f = rt.fit(obs)["AAA"]
        self.assertAlmostEqual(f["p"], 0.4, places=6)
        self.assertAlmostEqual(f["miss"], 0.0, places=6)
        self.assertEqual((f["skew"]["0.90"], f["skew"]["1.10"], f["skew"]["0.85"], f["skew"]["1.00"]), (1.2, 0.9, 1.0, 1.0))
        k, leg = rt.model_legs(100.0, 0.25, 0.04, 0.0, 0.3, f["skew"])
        self.assertAlmostEqual(leg["P0.90"], rt.bs(100.0, 90.0, 0.25, 0.04, 0.0, 0.36, "P"))    # 0.3 x 1.2
        self.assertEqual(k["1.05"], 105.0)
        closes = [100.0] * 60 + [90.0] * 5 + [120.0] * 3                   # under its average for 5 sessions, then over it
        self.assertEqual((rt.crossed(closes, 64), rt.crossed(closes, 65), rt.crossed(closes, 67)), (5, 1, 3))


class Scout(unittest.TestCase):
    """Our own scout: where things stand, whether today is a big drop day, and the list its fixed lines let through."""

    def name(self, **kw):
        base = {"dd": -0.40, "traded": 900e6, "ten": -0.12, "group": "SMH", "group_ten": -0.10, "move": -0.05, "with": 0.6, "env": "down"}
        return {**base, **kw}

    def test_where_a_series_stands(self):
        from hero import scout
        flat = [100.0] * 252
        self.assertIsNone(scout.state(flat, 250))                                  # not a year of prices yet
        self.assertEqual(scout.state(flat, 251)["env"], "up")
        self.assertEqual(scout.state(flat + [95.0], 252)["env"], "pullback")       # under its average, 5% off the high
        self.assertEqual(scout.state(flat + [85.0], 252)["env"], "down")           # under its average, 15% off
        low = [100.0] * 200 + [70.0] * 51 + [80.0]
        s = scout.state(low, 251)
        self.assertEqual((s["env"], round(s["dd"], 2)), ("rebound", -0.2))         # back over its average, still 20% off

    def test_the_big_drop_day_lines(self):
        from hero import scout
        self.assertEqual(scout.big_drop({"SPY": -0.014, "QQQ": -0.019, "SMH": -0.029}), [])
        self.assertEqual(scout.big_drop({"SPY": -0.015, "QQQ": -0.01}), ["标普 500 -1.5%"])
        self.assertEqual(scout.big_drop({"SPY": -0.004, "QQQ": -0.021, "SMH": -0.05, "XLV": 0.01}), ["纳指 100 -2.1%", "芯片 -5.0%"])

    def test_a_stock_is_put_with_the_fund_it_moves_with(self):
        from hero import scout
        rnd = random.Random(7)
        spy = [rnd.gauss(0, 0.01) for _ in range(120)]
        chips = [m + rnd.gauss(0, 0.02) for m in spy]
        banks = [m + rnd.gauss(0, 0.01) for m in spy]
        stock = [c + rnd.gauss(0, 0.004) for c in chips]                            # the chip fund plus a little of its own
        fund, c = scout.moves_with(stock, {"SMH": chips, "XLF": banks}, spy)
        self.assertEqual(fund, "SMH")
        self.assertGreater(c, 0.9)
        alone = [m + rnd.gauss(0, 0.03) for m in spy]
        self.assertEqual(scout.moves_with(alone, {"SMH": chips, "XLF": banks}, spy), (None, 0.0))

    def test_the_list_and_why_each_name_was_left_out(self):
        from hero import scout
        good = {"date": "2026-11-12", "guide": "raise", "guide_vs_est": "above", "tags": ["指引高于预期"]}
        names = {"AAA": self.name(**{"with": 0.9}), "BBB": self.name(**{"with": 0.8}), "CCC": self.name(group="XLK", **{"with": 0.7}),   # chips and technology: one bet
                 "DDD": self.name(group="XLV"), "OWN1": self.name(group=None), "OWN2": self.name(group=None), "OWN3": self.name(group=None),
                 "SHAL": self.name(dd=-0.20), "NOREC": self.name(), "CUT": self.name(), "MEH": self.name(), "THIN": self.name(traded=100e6),
                 "SICK": self.name(ten=-0.25), "SOON": self.name(group="XLF")}
        records = {s: good for s in names if s not in ("NOREC", "CUT", "MEH")}
        records["CUT"] = {**good, "guide": "cut"}
        records["MEH"] = {**good, "guide_vs_est": None}
        kept, left = scout.screen(names, records, {"SOON": "2026-11-24", "AAA": "2027-02-10"}, "2026-11-20")
        self.assertEqual([c["symbol"] for c in kept], ["AAA", "BBB", "DDD", "OWN1", "OWN2", "OWN3"])   # by group; three own-way names all stay
        why = {c["symbol"]: c["why"] for c in left}
        self.assertNotIn("SHAL", why)                                               # not deep: never a candidate
        self.assertEqual(why["NOREC"], "没有上次财报的记录")
        self.assertEqual(why["CUT"], "上次指引下调或低于预期")
        self.assertEqual(why["MEH"], "上次指引没有高于预期")
        self.assertTrue(why["THIN"].startswith("成交太小"))
        self.assertIn("多跌 15%", why["SICK"])
        self.assertEqual(why["SOON"], "11-24 发财报")
        self.assertEqual(why["CCC"], "同一组（科技和芯片）已经有两只更像这一组的")

    def test_what_followed_days_like_today(self):
        from hero import scout
        # a fund that falls 30% and comes back, twice: once while the market holds, once with the market falling too
        up, fall, back = [100.0] * 260, [100 - i for i in range(1, 31)], [70 + i * 0.5 for i in range(1, 121)]
        fund = up + fall + back + [130.0] * 300 + [130 - i * 1.3 for i in range(1, 31)] + [91 + i * 0.4 for i in range(1, 400)]
        market = [100.0] * len(fund)
        market[len(up) + len(fall) + len(back) + 300:] = [100 - min(i, 30) * 0.5 for i in range(len(fund) - (len(up) + len(fall) + len(back) + 300))]
        days = [(date(2001, 1, 1) + timedelta(days=i)).isoformat() for i in range(len(fund))]
        rows = scout.past(list(zip(days, fund)), list(zip(days, market)))
        alone = [r for r in rows if r["env"] == "down" and not r["market_down"]]
        together = [r for r in rows if r["env"] == "down" and r["market_down"]]
        self.assertTrue(alone and together)
        got = scout.like_now(rows, {"env": "down", "dd": -0.28}, market_down=False)
        self.assertEqual((got["days"], got["stretches"]), (len(alone), 2))        # the first fall, and the start of the second before the market was down too
        self.assertGreater(got["m3"]["mean"], 0)                                   # it came back
        self.assertIn("deep_other", got)                                           # 28% off its high: the deep cut is shown
        self.assertNotIn("deep_bear", scout.like_now(rows, {"env": "down", "dd": -0.12}, market_down=True))
        self.assertIsNone(scout.summary([0.1] * 19))
        self.assertEqual(scout.stretches(["2020-01-02", "2020-01-10", "2020-06-01"]), 2)

    def test_past_drop_days_are_counted_by_the_same_lines(self):
        from hero import scout
        days = [(date(2001, 1, 1) + timedelta(days=i)).isoformat() for i in range(400)]
        row = lambda d, env="up", dd=-0.02, m3=0.05, y1=0.1: {"day": d, "env": env, "dd": dd, "above50": True, "market_down": False, "m3": m3, "y1": y1}   # noqa: E731
        spy = [row(d) for d in days]
        spy[100].update(env="down", m3=-0.1, y1=-0.2)
        rows = {"SPY": spy, "XLK": [row(d, dd=-0.3, m3=0.2, y1=0.4) for d in days], "XLF": [row(d, dd=-0.05, m3=-0.3, y1=-0.3) for d in days[50:]]}
        quiet = {d: 0.001 for d in days}
        moves = {"SPY": {**quiet, days[100]: -0.02, days[399]: -0.03}, "QQQ": dict(quiet), "XLK": {**quiet, days[200]: -0.031}, "XLF": dict(quiet)}
        h = scout.drop_history(rows, moves, days[399], "down")
        self.assertEqual((h["since"], h["usual"]["days"]), (days[0], 399))          # today itself is not history
        self.assertEqual((h["all"]["days"], h["index"]["days"], h["sector"]["days"]), (2, 1, 1))   # SPY -2% once, a sector -3.1% once
        self.assertEqual((h["all"]["stretches"], h["same"]["days"]), (2, 1))        # 100 days apart; one of them with SPY in a decline
        self.assertIsNone(h["all"]["m3"])                                           # two days: too few to average
        self.assertEqual((h["bear"]["days"], h["other"]["days"]), (2, 0))           # both fall inside the 2000-02 bear market
        many = {"SPY": {d: -0.02 for d in days}, "XLK": dict(quiet)}
        full = scout.drop_history(rows, many, days[399], "up")
        self.assertEqual(full["all"]["days"], 399)
        self.assertAlmostEqual(full["centre"]["m3"]["mean"], 0.2)                   # the fund farthest under its high that day: XLK, not XLF
        self.assertAlmostEqual(full["all"]["m3"]["mean"], (398 * 0.05 - 0.1) / 399)
        funds = {"SPY": {"env": "up", "dd": -0.02, "move": -0.02, "market_down": False,
                         "like": {"days": 40, "stretches": 3, "m3": None, "y1": None, "usual_m3": None}}}
        text = scout.page("2002-02-05", funds, {}, ["标普 500 -2.0%"], [], [], "SPY", full)
        self.assertIn("按同样的线回头数（2001 年以来", text)
        self.assertIn("| 所有大跌日 | 399 | 1 | ", text)
        self.assertIn("| 那一天的震中板块自己（不是标普） | 399 | 1 | +20.0%，涨 100%", text)
        self.assertIn("research/2026-11-21-scout-past.md", text)
        self.assertIn("两条没有历史，没测", text)

    def test_is_this_a_bear_market_is_read_from_how_deep_past_declines_went(self):
        from hero import scout

        def path(lows, last=None):
            """A series that makes a new high, falls to each low in turn and recovers; `last` leaves a decline open."""
            out, level = [100.0], 100.0
            for low in lows:
                out += [level * (1 + low / 2), level * (1 + low), level * (1 + low / 2), level * 1.01]
                level *= 1.01
            if last is not None:
                out += [level * (1 + last)]
            return [((date(2000, 1, 3) + timedelta(days=i)).isoformat(), x) for i, x in enumerate(out)]

        lows = [-0.06, -0.11, -0.25, -0.03, -0.12, -0.30, -0.08, -0.22, -0.14, -0.07]
        done, cur, peak, _ = scout.declines(path(lows))
        self.assertEqual([round(e["low"], 2) for e in done], [-0.06, -0.11, -0.25, -0.12, -0.30, -0.08, -0.22, -0.14, -0.07])   # the 3% dip is not a decline
        self.assertIsNone(cur)
        near = scout.bear_reading(path(lows, last=-0.02))
        self.assertEqual((near["verdict"], round(near["now"], 2)), ("near_high", -0.02))
        mid = scout.bear_reading(path(lows, last=-0.10))
        self.assertEqual((mid["verdict"], mid["n"], mid["bears"]), ("unsure", 6, 3))    # six past declines got to 10%: three became bear markets
        self.assertAlmostEqual(mid["median_low"], -0.18)
        deep = scout.bear_reading(path(lows, last=-0.15))
        self.assertEqual((deep["verdict"], deep["n"], deep["bears"]), ("likely", 3, 3))
        shallow = scout.bear_reading(path(lows, last=-0.05))
        self.assertEqual((shallow["verdict"], shallow["n"], shallow["bears"], shallow["declines"], shallow["bears_all"]), ("unsure", 9, 3, 9, 3))
        self.assertEqual(scout.bear_reading(path([-0.06, -0.07, -0.08, -0.09], last=-0.06))["verdict"], "unlikely")
        self.assertEqual(scout.bear_reading(path(lows, last=-0.21))["verdict"], "bear")
        self.assertEqual(scout.bear_reading(path([-0.06], last=-0.10))["verdict"], "unknown")   # nothing that deep before
        # the look-back: with eight earlier declines on file, the ninth and tenth are read at each depth they reached
        many = [{"low": x} for x in (-0.06, -0.25, -0.07, -0.30, -0.08, -0.22, -0.06, -0.09, -0.26, -0.06)]
        chk = scout.bear_check(many)
        self.assertEqual(chk["n"], 2)                                                   # only the 5% depth has eight earlier cases
        self.assertAlmostEqual(chk["error"], ((3 / 8 - 1) ** 2 + (4 / 9 - 0) ** 2) / 2)
        self.assertAlmostEqual(chk["flat"], chk["error"])                               # at the shallowest depth the reading is the base rate
        self.assertIsNone(scout.bear_check(many[:5]))
        funds = {"SPY": {"env": "down", "dd": -0.1, "move": -0.02, "market_down": True,
                         "like": {"days": 40, "stretches": 3, "m3": None, "y1": None, "usual_m3": None}}}
        text = scout.page("2026-11-20", funds, {}, [], [], [], "SPY", None, {"^GSPC": {**mid, "high_day": "2026-10-06", "days": 45}})
        self.assertIn("## 是不是熊市（按写死的线读）", text)
        self.assertIn("| 标普 500 | -10.0% | -10.0% | 2026-10-06（45 天前） | **说不准** | 6 次里 3 次跌到了 20%（50%） | -18% |", text)
        self.assertLess(text.index("## 是不是熊市"), text.index("## 二、今天是不是大跌日"))

    def test_the_page_on_a_quiet_day_and_on_a_drop_day(self):
        from hero import scout
        like = {"days": 40, "stretches": 3, "m3": {"n": 40, "mean": 0.03, "up": 0.7, "bad": -0.1}, "y1": None, "usual_m3": None}
        funds = {"SPY": {"env": "up", "dd": -0.02, "move": -0.004, "market_down": False, "like": like},
                 "SMH": {"env": "down", "dd": -0.3, "move": -0.05, "market_down": False,
                         "like": {**like, "deep_bear": {"n": 30, "mean": 0.05, "up": 0.5, "bad": -0.4}, "deep_other": None}}}
        watch = {"NVDA": {"env": "down", "dd": -0.4, "move": -0.03, "group": "SMH", "with": 0.55}}
        quiet = scout.page("2026-11-20", funds, watch, [], [], [], "SMH")
        self.assertIn("**不是**", quiet)
        self.assertNotIn("## 三、清单", quiet)
        self.assertIn("震中（离一年高点最远的板块）：**芯片**，-30%", quiet)
        kept = [{"symbol": "AAA", **self.name(), "record": {"date": "2026-11-12", "tags": ["指引高于预期", "被板块带走", "别的"]}}]
        left = [{"symbol": "SICK", "why": "十天里比同组多跌 10% 以上，像是有它自己的事（多跌 15%）"}, {"symbol": "SOON", "why": "11-24 发财报"}]
        drop = scout.page("2026-11-20", funds, watch, ["芯片 -5.0%"], kept, left, "SMH")
        self.assertIn("**是**：芯片 -5.0%。", drop)
        self.assertIn("| AAA | -5.0% | -40% | 科技和芯片 | 是 | 11-12 指引高于预期、被板块带走 |", drop)
        self.assertIn("- 十天里比同组多跌 10% 以上，像是有它自己的事：SICK（1 只）", drop)
        self.assertIn("- 一周内发财报：SOON（1 只）", drop)


class YahooDays(unittest.TestCase):
    """hero/yahoo_days.py: on 12-23 Yahoo sent 12-22 without prices, two days read as one, and the scout called a big drop day."""

    BARS = {"2026-12-22": (480.0, 481.0, 442.0, 444.0, 9e6), "2026-12-18": (470.0, 475.0, 468.0, 472.0, 5e6)}

    def test_which_recent_sessions_are_not_there(self):
        from hero import yahoo_days as yd
        self.assertEqual(yd.missing(["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-23"]), ["2026-12-22"])
        self.assertEqual(yd.missing(["2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28"]), [])                # Christmas is no hole
        self.assertEqual(yd.missing(["2026-12-14", "2026-12-23"]), ["2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"])
        self.assertEqual(yd.missing(["2026-12-23"]), [])                                                            # nothing before it to miss

    def test_a_missing_day_is_put_back_and_the_move_is_one_day_again(self):
        from hero import yahoo_days as yd
        rows = [("2026-12-17", 465.0, 460.0, 1.0), ("2026-12-21", 469.0, 464.0, 1.0), ("2026-12-23", 452.0, 451.0, 1.0)]
        got = yd.fill(rows, "SMH", lambda day, b, nxt: (day, b[3], b[3] * nxt[2] / nxt[1], b[4]), bar=lambda s, d: self.BARS.get(d))
        self.assertEqual([r[0] for r in got], ["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23"])
        self.assertAlmostEqual(got[-1][2] / got[-2][2] - 1, 452 / 444 - 1)                                           # up 1.8%, not down 3.6%
        self.assertEqual(got[1][:2], ("2026-12-18", 472.0))
        self.assertEqual(yd.fill(got, "SMH", None, bar=None), got)                                                  # whole: nothing is asked for

    def test_the_newest_day_can_be_the_empty_one(self):
        from hero import yahoo_days as yd
        at = lambda s: datetime.fromisoformat(s).replace(tzinfo=yd.ET)   # noqa: E731
        self.assertEqual(yd.last_due(at("2026-12-23 20:40")), "2026-12-23")
        self.assertEqual((yd.last_due(at("2026-12-23 15:40")), yd.last_due(at("2026-12-23 15:40"), closed=False)), ("2026-12-22", "2026-12-23"))
        self.assertEqual((yd.last_due(at("2026-12-23 08:35"), closed=False), yd.last_due(at("2026-12-26 11:19"))), ("2026-12-22", "2026-12-24"))
        days = ["2026-12-21", "2026-12-22"]
        self.assertEqual(yd.missing(days, through="2026-12-23"), ["2026-12-23"])
        self.assertEqual(yd.missing(days, through="2026-12-22"), [])
        self.assertEqual(yd.missing(["2020-03-02", "2020-03-03"], through="2026-12-23"), [])                          # delisted, not a hole
        got = yd.fill([("2026-12-18", 472.0, 470.0), ("2026-12-21", 469.0, 469.0)], "SMH", lambda d, b, n: (d, b[3], b[3] * yd.ratio(n)),
                      bar=lambda s, d: self.BARS.get(d), through="2026-12-22")
        self.assertEqual(got[-1], ("2026-12-22", 444.0, 444.0))

    def test_a_day_that_cannot_be_rebuilt_stops_the_reading(self):
        from hero import yahoo_days as yd
        with self.assertRaises(RuntimeError):
            yd.fill([("2026-12-21", 1.0), ("2026-12-23", 1.0)], "SMH", lambda *a: a, bar=lambda s, d: None)


class ScoutLedger(unittest.TestCase):
    """The scout's structures at real quotes and its plan ledger: what is recorded, what is refused, how it is settled."""

    def chain(self, und, expiries=("2027-02-12", "2027-02-19", "2027-03-19")):
        return [{"symbol": f"{und}{e.replace('-', '')[2:]}{t[0].upper()}{k:05d}", "strike_price": str(k), "expiration_date": e, "type": t}
                for e in expiries for t in ("call", "put") for k in range(60, 141, 5)]

    def client(self, quote_day="2026-11-20", spots=None):
        from types import SimpleNamespace
        chain = self.chain
        def contracts(und, **kw):
            lo, hi = kw["expiration_date_gte"], kw["expiration_date_lte"]
            far = ("2027-10-15", "2027-11-19") if lo > "2027-06" else ("2027-02-12", "2027-02-19", "2027-03-19")
            return [c for c in chain(und, far) if lo <= c["expiration_date"] <= hi]
        def snaps(syms):
            out = {}
            for s in syms:
                k, call = int(s[-5:]), s[-6] == "C"
                mid = max(100 - k, 0) + 6 if call else max(k - 100, 0) + 5
                out[s] = {"latestQuote": {"bp": mid - 0.2, "ap": mid + 0.2, "t": quote_day + "T20:40:01Z"}}
            return out
        return SimpleNamespace(option_contracts=contracts, option_snapshots=snaps,
                               stock_snapshots=lambda syms: {s: {"latestTrade": {"p": (spots or {}).get(s, 100.0)}} for s in syms},
                               daily_bars=lambda syms, start, adjustment="all": {})

    def test_the_legs_of_each_structure(self):
        from hero import scout_ledger as sl
        chain = self.chain("AAA")
        self.assertEqual(sl.pick_expiry(chain), "2027-02-19")                      # the monthly, not the weekly before it
        self.assertEqual(sl.pick_expiry([c for c in chain if c["expiration_date"] == "2027-02-12"]), "2027-02-12")
        got = sl.legs("spread3m", 100.0, False, chain)
        self.assertEqual([(x["side"], x["type"], x["strike"]) for x in got], [("buy", "C", 100.0), ("sell", "C", 110.0)])
        self.assertEqual([x["strike"] for x in sl.legs("spread3m", 100.0, True, chain)], [100.0, 105.0])      # a fund: 5% higher
        self.assertEqual([x["strike"] for x in sl.legs("spread1y", 100.0, False, chain)], [100.0, 120.0])
        self.assertEqual([(x["side"], x["type"], x["strike"]) for x in sl.legs("csp3m", 100.0, False, chain)], [("sell", "P", 90.0)])
        self.assertEqual(sl.legs("spread3m", 100.0, False, []), "这段时间没有挂牌的到期日")
        self.assertEqual(sl.legs("spread3m", 300.0, False, chain), "没有两个不同的看涨行权价")   # both ends land on the top strike

    def test_prices_take_the_worse_side_and_refuse_an_old_quote(self):
        from hero import scout_ledger as sl
        ls = sl.legs("spread3m", 100.0, False, self.chain("AAA"))
        snaps = self.client().option_snapshots([x["occ"] for x in ls])
        got = sl.priced(ls, snaps, "2026-11-20")
        self.assertEqual([x["price"] for x in got], [6.2, 5.8])                    # buy at the ask, sell at the bid
        e = sl.entry("2026-11-20", "AAA", "spread3m", 100.0, got)
        self.assertEqual((e["debit"], e["risk"], e["gain"], e["breakeven"], e["cash"]), (0.4, 0.4, 9.6, 100.4, 40.0))
        self.assertEqual(sl.priced(ls, snaps, "2026-11-21"), "报价不是今天的（2026-11-20）")
        snaps[ls[1]["occ"]]["latestQuote"]["bp"] = 0
        self.assertIn("没有买价", sl.priced(ls, snaps, "2026-11-20"))
        csp = sl.entry("2026-11-20", "AAA", "csp3m", 100.0, [{"occ": "X", "side": "sell", "type": "P", "strike": 90.0, "expiry": "2027-02-19", "price": 3.0}])
        self.assertEqual((csp["credit"], csp["risk"], csp["breakeven"], csp["cash"]), (3.0, 87.0, 87.0, 8700.0))
        crossed = [{**got[0], "price": 5.0}, {**got[1], "price": 5.5}]
        self.assertIn("对不上", sl.entry("2026-11-20", "AAA", "spread3m", 100.0, crossed))

    def test_a_wide_quote_is_recorded_and_named(self):
        from hero import scout_ledger as sl
        ls = sl.legs("spread3m", 100.0, False, self.chain("AAA"))
        tight = sl.priced(ls, self.client().option_snapshots([x["occ"] for x in ls]), "2026-11-20")
        self.assertEqual([(x["bid"], x["ask"]) for x in tight], [(5.8, 6.2), (5.8, 6.2)])
        loose = [{**tight[0], "price": 7.0, "bid": 5.0, "ask": 7.0}, {**tight[1], "price": 3.0, "bid": 3.0, "ask": 4.0}]
        e = sl.entry("2026-11-20", "AAA", "spread3m", 100.0, loose)
        self.assertEqual((e["debit"], e["mid"]), (4.0, 2.5))                         # 6.0 - 3.5 at the middle
        self.assertTrue(sl.wide(e))
        near = sl.entry("2026-11-20", "AAA", "spread3m", 100.0, [{**loose[0], "price": 6.1, "bid": 5.9, "ask": 6.1}, {**loose[1], "price": 3.4, "bid": 3.4, "ask": 3.6}])
        self.assertEqual((near["debit"], near["mid"]), (2.7, 2.5))
        self.assertFalse(sl.wide(near))                                              # 8% over the middle
        put = {"occ": "X", "side": "sell", "type": "P", "strike": 90.0, "expiry": "2027-02-19", "price": 2.0, "bid": 2.0, "ask": 3.2}
        csp = sl.entry("2026-11-20", "AAA", "csp3m", 100.0, [put])
        self.assertEqual(csp["mid"], 2.6)
        self.assertTrue(sl.wide(csp))                                                # sold for 23% under the middle
        self.assertIsNone(sl.entry("2026-11-20", "AAA", "csp3m", 100.0, [{**put, "ask": 0}])["mid"])
        self.assertFalse(sl.wide({"debit": 1.0, "mid": None}))
        text = sl.section("2026-11-20", [{**e, "symbol": "AAA"}, {**near, "symbol": "BBB"}], [], [])
        self.assertIn("报价很宽的", text)
        self.assertIn("AAA 的三个月看涨价差（现在 $400，中间价 $250）", text)
        self.assertNotIn("BBB 的", text)

    def test_settling_at_expiry_and_after_a_split(self):
        from hero import scout_ledger as sl
        spread = {"kind": "spread3m", "debit": 4.0, "risk": 4.0, "legs": [{"strike": 100.0}, {"strike": 110.0}], "status": "open"}
        self.assertEqual(sl.settle(spread, 112.0)["result"], 1.5)                  # worth 10 for 4
        self.assertEqual(sl.settle(spread, 104.0)["result"], 0.0)
        self.assertEqual(sl.settle(spread, 95.0)["result"], -1.0)
        self.assertEqual(sl.settle(spread, 52.0, factor=2.0)["result"], 0.0)       # 2-for-1 after entry: strikes 50 / 55, paid 2
        csp = {"kind": "csp3m", "credit": 3.0, "risk": 87.0, "legs": [{"strike": 90.0}], "status": "open"}
        self.assertAlmostEqual(sl.settle(csp, 95.0)["result"], 3 / 87, places=4)
        self.assertAlmostEqual(sl.settle(csp, 80.0)["result"], -7 / 87, places=4)

    def test_a_run_records_each_structure_once_with_spy_beside_it_and_scores_the_closed_ones(self):
        from unittest import mock
        from hero import scout_ledger as sl
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "2026-11-20.json").write_text(json.dumps({"day": "2026-11-20", "drop": ["芯片 -5.0%"], "kept": [{"symbol": "AAA", "group": "SMH"}]}))
            (out / "2026-11-20.md").write_text("# 侦察\n\n## 三、清单\n")
            with mock.patch.object(sl, "OUT", out):
                got = sl.run(self.client(), "2026-11-20")
                self.assertEqual((got["added"], got["skipped"], got["open"]), (6, 0, 6))    # three structures for the pick, three for SPY
                again = sl.run(self.client(), "2026-11-20")
                self.assertEqual((again["added"], again["open"]), (0, 6))                    # the same day twice: nothing doubled
                ledger = json.loads((out / "ledger.json").read_text())
                self.assertEqual(sorted({e["symbol"] for e in ledger}), ["AAA", "SPY"])
                self.assertEqual({e["group"] for e in ledger}, {"科技和芯片", "对照"})
                md = (out / "2026-11-20.md").read_text()
                self.assertEqual(md.count("## 四、"), 1)
                self.assertIn("| AAA | 三个月看涨价差 | 2027-02-19 | 100 / 110 | $40.00 | $40.00 | $960 | $100.40（+0.4%） |", md)
                self.assertIn("| 三个月看涨价差 | 1 | 0 | — | — | — |", md)
                dry = sl.run(self.client(quote_day="2026-11-19"), "2026-11-20", write=False)     # nothing new, nothing written
                self.assertEqual(dry["added"], 0)
                # the three-month entries come due: AAA ended at 112, SPY at 101
                c = self.client()
                bars = {"AAA": [{"t": "2026-11-20T05:00:00Z", "c": 100.0}, {"t": "2027-02-19T05:00:00Z", "c": 112.0}],
                        "SPY": [{"t": "2026-11-20T05:00:00Z", "c": 100.0}, {"t": "2027-02-19T05:00:00Z", "c": 101.0}]}
                c.daily_bars = lambda syms, start, adjustment="all": {s: bars[s] for s in syms}
                (out / "2027-02-22.json").write_text(json.dumps({"day": "2027-02-22", "drop": [], "kept": []}))
                (out / "2027-02-22.md").write_text("# 侦察\n")
                sl.run(c, "2027-02-22")
                board = sl.scoreboard(json.loads((out / "ledger.json").read_text()))
                self.assertEqual((board["spread3m"]["closed"], board["spread3m"]["open"], board["spread1y"]["open"]), (1, 0, 1))
                self.assertAlmostEqual(board["spread3m"]["picks"], (10 - 0.4) / 0.4, places=3)
                self.assertAlmostEqual(board["spread3m"]["spy"], (1 - 0.4) / 0.4, places=3)
                self.assertIn("今天没有新记的", (out / "2027-02-22.md").read_text())

    def test_open_entries_are_marked_each_day_at_what_closing_them_would_bring(self):
        from unittest import mock
        from hero import scout_ledger as sl
        q = lambda bid, ask, day="2026-11-23": {"latestQuote": {"bp": bid, "ap": ask, "t": day + "T20:40:00Z"}}   # noqa: E731
        spread = {"kind": "spread3m", "debit": 4.0, "risk": 4.0, "status": "open", "baseline": False, "day": "2026-11-20",
                  "legs": [{"occ": "L", "side": "buy", "strike": 100.0}, {"occ": "S", "side": "sell", "strike": 110.0}]}
        m = sl.mark(spread, {"L": q(7.8, 8.2), "S": q(2.9, 3.1)}, "2026-11-23")
        self.assertEqual(m, {"day": "2026-11-23", "value": 4.7, "mid": 5.0})         # sell the long at 7.8, buy the short back at 3.1
        self.assertAlmostEqual(sl.marked({**spread, "mark": m}), 0.175)
        self.assertAlmostEqual(sl.marked({**spread, "mark": m}, "mid"), 0.25)
        self.assertEqual(sl.mark(spread, {"L": q(0.0, 0.1), "S": q(0.3, 0.5)}, "2026-11-23")["value"], 0.0)   # never worth less than nothing
        self.assertIsNone(sl.mark(spread, {"L": q(7.8, 8.2), "S": q(2.9, 3.1, "2026-11-20")}, "2026-11-23"))  # one leg quoted on another day
        self.assertIsNone(sl.mark(spread, {"L": q(7.8, 8.2)}, "2026-11-23"))
        put = {"kind": "csp3m", "credit": 3.0, "risk": 87.0, "status": "open", "baseline": False, "day": "2026-11-20",
               "legs": [{"occ": "P", "side": "sell", "strike": 90.0}]}
        pm = sl.mark(put, {"P": q(1.8, 2.0)}, "2026-11-23")
        self.assertEqual((pm["value"], pm["mid"]), (-2.0, -1.9))                     # what buying the put back costs
        self.assertAlmostEqual(sl.marked({**put, "mark": pm}), 1.0 / 87.0)
        self.assertIsNone(sl.marked(put))
        book = [{**spread, "mark": m}, {**spread, "baseline": True, "mark": {"day": "2026-11-23", "value": 3.0, "mid": 3.4}},
                {**spread, "baseline": True, "day": "2026-11-19", "mark": m}, {**put}]
        got = sl.marks(book)
        self.assertEqual((got["spread3m"]["n"], got["spread3m"]["as_of"], got["csp3m"]["n"]), (1, "2026-11-23", 0))
        self.assertAlmostEqual(got["spread3m"]["spy"], -0.25)                        # SPY from the same entry day only
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "2026-11-20.json").write_text(json.dumps({"day": "2026-11-20", "drop": ["x"], "kept": [{"symbol": "AAA", "group": None}]}))
            (out / "2026-11-20.md").write_text("# 侦察\n")
            with mock.patch.object(sl, "OUT", out):
                sl.run(self.client(), "2026-11-20")
                first = json.loads((out / "ledger.json").read_text())
                self.assertTrue(all(e["mark"]["day"] == "2026-11-20" for e in first))    # marked the day they were entered
                self.assertIn("没到期的仓现在值多少", (out / "2026-11-20.md").read_text())
                (out / "2026-11-23.json").write_text(json.dumps({"day": "2026-11-23", "drop": [], "kept": []}))
                (out / "2026-11-23.md").write_text("# 侦察\n")
                sl.run(self.client(quote_day="2026-11-20"), "2026-11-23")               # no quote made that day: the old mark stays
                self.assertTrue(all(e["mark"]["day"] == "2026-11-20" for e in json.loads((out / "ledger.json").read_text())))
                sl.run(self.client(quote_day="2026-11-23"), "2026-11-23")
                later = json.loads((out / "ledger.json").read_text())
                self.assertTrue(all(e["mark"]["day"] == "2026-11-23" for e in later))
                md = (out / "2026-11-23.md").read_text()
                self.assertIn("今天没有新记的", md)
                self.assertIn("| 三个月看涨价差 | 1 | -100% | -100% | -100% | -100% |", md)   # the test quotes do not move: the spread's cost is the bid-ask gap
                self.assertIn("笔数不等于仓位", md)

    def test_a_stale_quote_is_left_out_with_its_reason(self):
        from unittest import mock
        from hero import scout_ledger as sl
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "2026-11-20.json").write_text(json.dumps({"day": "2026-11-20", "drop": ["x"], "kept": [{"symbol": "AAA", "group": None}]}))
            (out / "2026-11-20.md").write_text("# 侦察\n")
            with mock.patch.object(sl, "OUT", out):
                got = sl.run(self.client(quote_day="2026-11-19"), "2026-11-20")
                self.assertEqual((got["added"], got["skipped"]), (0, 6))
                self.assertIn("报价不是今天的（2026-11-19）", (out / "2026-11-20.md").read_text())


class Goal(unittest.TestCase):
    """The goal book: which methods it may use, how the stake and the loss line work, what it records and when."""

    def t(self, method, day, paid, got):
        return {"method": method, "day": day, "paid": float(paid), "got": float(got), "plan": False}

    def steady(self, name="steady", weeks=("2026-10-05", "2026-10-12", "2026-10-19"), got=150):
        return [self.t(name, (date.fromisoformat(w) + timedelta(days=i)).isoformat(), 100, got) for w in weeks for i in range(4)]

    def test_a_method_is_a_rule_whatever_the_size_or_the_plan_mark(self):
        from hero import goal
        self.assertEqual([goal.method(x) for x in ("spy0dte-near-1000", "sniper-r2-plan-500", "fadelotto-plan", "green-plan-2000", "earn-500")],
                         ["spy0dte-near", "sniper-r2", "fadelotto", "green", "earn"])
        self.assertEqual(goal.title("spy0dte-near"), "SPY 末日单（离现价 0.3%）")
        self.assertEqual(goal.title("spy0dte-old"), "SPY 末日单（旧规则）")
        self.assertEqual(goal.title("sniper-r2"), "开盘狙击（第 2 名）")
        self.assertEqual(goal.title("unknown"), "unknown")
        self.assertEqual(goal.monday("2026-11-20"), "2026-11-16")

    def test_only_a_record_that_stands_without_its_best_week_is_eligible(self):
        from hero import goal
        lucky = [self.t("lucky", d, 100, g) for d, g in (("2026-10-05", 80), ("2026-10-06", 80), ("2026-10-12", 80), ("2026-10-13", 80),
                                                         ("2026-10-19", 900), ("2026-10-20", 80), ("2026-10-21", 80), ("2026-10-22", 80),
                                                         ("2026-10-23", 80), ("2026-10-07", 80))]
        short = self.steady("short", weeks=("2026-10-12", "2026-10-19"), got=300)       # two weeks only
        few = [self.t("few", d, 100, 300) for d in ("2026-10-05", "2026-10-12", "2026-10-19")]   # three trades only
        trades = self.steady() + lucky + short + few
        st = goal.standing(trades, "2026-10-26")
        self.assertAlmostEqual(st["steady"]["per"], 0.5)
        self.assertAlmostEqual(st["steady"]["rest"], 0.5)
        self.assertGreater(st["lucky"]["pnl"], 0)                                      # a profit in all,
        self.assertLess(st["lucky"]["rest_pnl"], 0)                                    # carried by one week
        self.assertEqual([goal.eligible(st[m]) for m in ("steady", "lucky", "short", "few")], [True, False, False, False])
        self.assertEqual(goal.pick(trades, "2026-10-26"), ["steady"])
        self.assertEqual(goal.pick(trades, "2026-10-19"), [])                          # a week earlier nobody has three weeks
        self.assertEqual(goal.pick(self.steady("a", got=150) + self.steady("b", got=200) + self.steady("c", got=120) + self.steady("d", got=110), "2026-10-26"),
                         ["b", "a", "c"])                                               # the best three, best first

    def test_the_stake_is_shared_by_the_picked_methods_that_trade_and_the_loss_line_holds(self):
        from hero import goal
        hist = self.steady("a") + self.steady("b")
        wk = [self.t("a", "2026-10-26", 200, 400), self.t("b", "2026-10-26", 100, 50), self.t("z", "2026-10-26", 100, 0),
              self.t("a", "2026-10-27", 200, 100), self.t("z", "2026-10-28", 100, 300)]
        rows = goal.walk(hist + wk, ["2026-10-26", "2026-10-27", "2026-10-28"])
        self.assertEqual(rows[0]["picks"], ["b", "a"])
        self.assertAlmostEqual(rows[0]["result"], 250 * 1.0 + 250 * -0.5)              # $500 over the two that traded
        self.assertAlmostEqual(rows[0]["every"], 500 * (1.0 - 0.5 - 1.0) / 3)          # not choosing: all three, z included
        self.assertAlmostEqual(rows[1]["result"], 500 * -0.5)                          # only a traded: it takes the whole stake
        self.assertEqual((rows[2]["used"], rows[2]["stake"], rows[2]["result"]), ([], 0.0, 0.0))    # neither traded: nothing staked
        self.assertAlmostEqual(rows[2]["month"], -125.0)
        # the loss line: eleven wipe-outs in a month cannot lose more than $5,000, and then the book is flat
        days = [f"2026-11-{d:02d}" for d in (2, 3, 4, 5, 6, 9, 10, 11, 12, 13, 16, 17)]
        losing = goal.walk(hist + [self.t("a", d, 100, 0) for d in days] + [self.t("a", "2026-12-01", 100, 200)], days + ["2026-12-01"],
                           decided={goal.monday(d): ["a"] for d in days + ["2026-12-01"]})
        self.assertEqual([r["stake"] for r in losing[:11]], [500.0] * 10 + [0.0])
        self.assertAlmostEqual(losing[11]["month"], -5000.0)
        self.assertTrue(losing[10]["stopped"] and losing[11]["stopped"])
        self.assertEqual((losing[12]["stake"], losing[12]["result"]), (500.0, 500.0))  # a new month starts again
        self.assertEqual(goal.weeks_of(losing)[0]["result"], -2500.0)

    def test_the_second_version_wants_the_longer_history_to_agree(self):
        from unittest import mock
        from hero import goal
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for d in ("journal", "journal-s500", "research"):
                (root / d).mkdir()
            days = [f"2025-03-{d:02d}" for d in range(3, 29)]
            rows = [{"day": d, "t": t, "move": 0.001, "res": {"0.05/0.05": -0.3, "0/0": -0.2}} for d in days for t in ("09:45", "10:00", "11:00")]
            rows += [{"day": d, "t": "10:00", "move": -0.006, "res": {"0.05/0.05": 0.4, "0/0": 0.5}} for d in days[:5]]
            (root / "research" / "2026-11-17-zdte-times.json").write_text(json.dumps({"start": "2025-03-03", "end": "2025-03-28", "rows": rows}))
            prior = goal.priors(root)
            self.assertEqual(sorted(prior), ["spy0dte", "spy0dte-near"])                # no QQQ file: no QQQ history
            self.assertEqual((prior["spy0dte"]["n"], round(prior["spy0dte"]["mean"], 2)), (5, 0.4))    # only the days 0.5% away at 10:00
            self.assertEqual(prior["spy0dte-near"]["n"], 26 * 2 + 5)                    # 09:45 and 10:00, every day; not 11:00
            self.assertLess(prior["spy0dte-near"]["mean"], 0)
            trades = self.steady("spy0dte-near", got=200) + self.steady("spy0dte", got=150) + self.steady("gap", got=120)
            self.assertEqual(goal.pick(trades, "2026-10-26"), ["spy0dte-near", "spy0dte", "gap"])
            self.assertEqual(goal.pick(trades, "2026-10-26", prior), ["spy0dte", "gap"])   # a losing long history is out; no history is let through
            wk = [self.t("spy0dte-near", "2026-10-26", 100, 300), self.t("gap", "2026-10-26", 100, 50)]
            v1 = goal.walk(trades + wk, ["2026-10-26"])
            v2 = goal.walk(trades + wk, ["2026-10-26"], None, prior)
            self.assertEqual((v1[0]["result"], v2[0]["result"]), (250 * 2.0 + 250 * -0.5, 500 * -0.5))
            closed = lambda got: [{"closed": f"{t['day']} 15:30", "paid": 100.0, "proceeds": got} for t in self.steady()]   # noqa: E731
            (root / "journal-s500" / "sleeves.json").write_text(json.dumps({"sleeves": {"spy0dte-near-500": {"closed": closed(200.0), "open": []}}}))
            (root / "journal-s500" / "equity.csv").write_text("date,equity,cash,generation,benchmark,as_of\n2026-10-30,50000,0,0,,x\n")
            with mock.patch.object(goal, "OUT", root / "research" / "goal"):
                got = goal.run("2026-10-31", root=root)
            self.assertEqual((got["next"]["picks"], got["next"]["picks2"]), (["spy0dte-near"], []))
            self.assertEqual(json.loads((root / "research" / "goal" / "ledger.json").read_text())["decisions"][0]["picks2"], [])
            self.assertIn("第一版：**SPY 末日单（离现价 0.3%）**；第二版：**空仓（没有够格的）**", got["page"])
            self.assertIn("| 够 | −24%（57 笔，2025-03 起；去掉最好 3 笔 −27%） |", got["page"])
            self.assertEqual(got["priors"]["spy0dte-near"]["n"], 57)
            # a recorded choice of nothing stays nothing
            self.assertEqual(goal.walk(trades + wk, ["2026-10-26"], {"2026-10-26": []})[0]["picks"], [])

    def test_a_history_kept_another_way_and_a_choice_recorded_before_it_was_attached(self):
        from unittest import mock
        from hero import goal
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for d in ("journal", "journal-s500", "research", "research/goal"):
                (root / d).mkdir()
            weeks = [f"2025-0{m}-0{d}" for m in (3, 4, 5) for d in (3, 7)]
            rows = [{"week": w, "way": "sentiment", "symbol": "CAT", "side": 1, "r2": -0.2, "r3": 0.5} for w in weeks]
            rows += [{"week": w, "way": "hot", "symbol": "CAT", "side": 1, "r2": 0.9, "r3": 0.9} for w in weeks] + [{"week": weeks[0], "way": "sentiment", "r2": None}]
            (root / "research" / "2026-10-07-weekly-news.json").write_text(json.dumps({"start": "2025-03-03", "end": "2025-05-09", "rows": rows}))
            prior = goal.priors(root)
            self.assertEqual(sorted(prior), ["wk-news"])
            self.assertEqual((prior["wk-news"]["n"], round(prior["wk-news"]["mean"], 2), prior["wk-news"]["cost"]), (6, -0.2, "买入多付 10%、卖出少拿 10%"))   # the ledger's own way and take only
            trades = self.steady("wk-news", got=200)
            self.assertEqual((goal.pick(trades, "2026-10-26"), goal.pick(trades, "2026-10-26", prior)), (["wk-news"], []))
            closed = [{"closed": f"{x['day']} 15:30", "paid": 100.0, "proceeds": 200.0} for x in self.steady()]
            (root / "journal-s500" / "sleeves.json").write_text(json.dumps({"sleeves": {"wk-news-500": {"closed": closed, "open": []}}}))
            (root / "research" / "goal" / "ledger.json").write_text(json.dumps({"decisions": [{"week": "2026-11-02", "decided": "2026-10-31", "picks": ["wk-news"], "picks2": ["wk-news"]}]}))
            with mock.patch.object(goal, "OUT", root / "research" / "goal"):
                got = goal.run("2026-10-31", root=root)
            self.assertEqual(got["next"]["picks2"], ["wk-news"])                         # what was written down stays
            self.assertIn("记下的选择里，按现在手里的记录已经不够格的：第二版 周内新闻。", got["page"])
            self.assertIn("按现在的记录会选的是第一版 周内新闻、第二版 空仓（没有够格的）。", got["page"])
            self.assertIn("出入：买入多付 10%、卖出少拿 10%", got["page"])
            self.assertEqual(len(json.loads((root / "research" / "goal" / "ledger.json").read_text())["decisions"]), 1)

    def test_histories_read_the_trades_each_ledger_would_have_made(self):
        from hero import goal
        dip = {"start": "2025-03-03", "end": "2025-03-05", "rows": [
            {"day": "2025-03-03", "und": "AAA", "gap": -0.03, "leg": "otm3", "res": {"d5": 0.5, "trail2": 0.4, "take2": 1.0}},
            {"day": "2025-03-03", "und": "BBB", "gap": -0.06, "leg": "otm3", "res": {"d5": -0.9, "trail2": -0.8, "take2": -0.7}},     # the day's biggest gap-down
            {"day": "2025-03-03", "und": "BBB", "gap": -0.06, "leg": "atm", "res": {"d5": -0.5, "trail2": -0.4, "take2": -0.3}},
            {"day": "2025-03-04", "und": "AAA", "gap": -0.02, "leg": "otm3", "res": {"d5": 0.2, "trail2": None, "take2": 0.1}},
            {"day": "2025-03-04", "und": "CCC", "gap": -0.09, "leg": None, "res": None}]}                                               # no contract that day
        self.assertEqual(goal._dip(("otm3", "trail2"), ("atm", "trail2"))(dip), [("2025-03-03", -0.8), ("2025-03-03", -0.4)])     # both ledgers' strikes, the pick of the day
        self.assertEqual(goal._dip(("otm3", "d5"))(dip), [("2025-03-03", -0.9), ("2025-03-04", 0.2)])
        night = {"rows": [{"day": "2025-03-03", "kind": "C", "trend": True, "ret": 0.04, "res": {"trail2": 0.3}},
                          {"day": "2025-03-03", "kind": "C", "trend": True, "ret": 0.07, "res": {"trail2": -0.6}},                     # the strongest one
                          {"day": "2025-03-03", "kind": "C", "trend": False, "ret": 0.20, "res": {"trail2": 9.0}},                     # under its 50-day average
                          {"day": "2025-03-04", "kind": "P", "trend": True, "ret": -0.09, "res": {"trail2": 2.0}}]}
        self.assertEqual(goal.PRIORS["overnight"][1](night), [("2025-03-03", -0.6)])
        same = {"rows": [{"und": "TSLA", "day": "2025-03-03", "res": {"10:00|0.006": {"take3_trail": 0.5, "take5_trail": 0.7}, "09:35|0.006": {"take3_trail": -1.0},
                                                                     "10:00|0.003": {"take5_trail": 0.1}}},
                         {"und": "NVDA", "day": "2025-03-03", "res": {"10:00|0.006": {"take3_trail": -0.2, "take5_trail": -0.3}}}]}
        self.assertEqual(goal.PRIORS["tsla0dte"][1](same), [("2025-03-03", 0.5), ("2025-03-03", -1.0)])                               # 10:00 and the 09:35 variant
        self.assertEqual(goal.PRIORS["tsla0dte-5x"][1](same), [("2025-03-03", 0.7), ("2025-03-03", 0.1)])
        self.assertEqual(goal.PRIORS["nvda0dte"][1](same), [("2025-03-03", -0.2), ("2025-03-03", -0.3)])
        drift = {"rows": [{"day": "2025-03-03", "kind": "C", "gap": 0.12, "res": {"trail2": 0.9}}, {"day": "2025-03-04", "kind": "C", "gap": 0.06, "res": {"trail2": -0.5}},
                          {"day": "2025-03-05", "kind": "P", "gap": -0.2, "res": {"trail2": 3.0}}, {"day": "2025-03-06", "kind": "C", "gap": 0.03, "res": {"trail2": 3.0}}]}
        self.assertEqual(goal.PRIORS["pead"][1](drift), [("2025-03-03", 0.9), ("2025-03-03", 0.9), ("2025-03-04", -0.5)])               # 10% up is in both ledgers
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "research").mkdir()
            (root / "research" / "2026-10-23-dip-week-broad.json").write_text(json.dumps(dip))
            (root / "research" / "2026-10-13-overnight.json").write_text(json.dumps(night))
            prior = goal.priors(root)
        self.assertEqual(sorted(prior), ["dipweek", "dipweek-hold", "dipweek-take", "overnight"])
        self.assertEqual((prior["dipweek"]["n"], prior["dipweek-hold"]["n"], prior["overnight"]["start"]), (2, 3, "2025-03-03"))         # no start in the file: the first trade
        self.assertIn("没有波动门槛", prior["dipweek"]["cost"])
        self.assertTrue(all(len(v) == 3 for v in goal.PRIORS.values()))
        self.assertTrue(set(goal.NO_PRIOR).isdisjoint(goal.PRIORS))

    def test_an_option_past_its_expiry_and_still_listed_open_counts_as_lost(self):
        from hero import goal
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = {"sleeves": {"spy0dte-500": {"closed": [{"closed": "2026-11-16 15:40", "paid": 500.0, "proceeds": 1300.0}],
                                                "open": [{"sym": "SPY261120C00721000", "paid": 1159.55, "expiry": "2026-11-20"},       # no bid at 15:30: expired worthless
                                                         {"sym": "SPY261127C00700000", "paid": 300.0, "expiry": "2026-11-27"},          # still alive
                                                         {"sym": "AAPL", "paid": 900.0}]}}}                                            # shares: no expiry
            (root / "sleeves.json").write_text(json.dumps(book))
            self.assertEqual(len(goal.load(root)), 1)                                   # without a date: only what the ledger has written down
            got = goal.load(root, "2026-11-21")
            self.assertEqual([(x["day"], x["paid"], x["got"]) for x in got], [("2026-11-16", 500.0, 1300.0), ("2026-11-20", 1159.55, 0.0)])
            self.assertTrue(got[1]["expired"])
            self.assertEqual(len(goal.load(root, "2026-11-20")), 1)                     # on the expiry day itself it may still be sold

    def test_a_run_writes_the_page_and_records_next_weeks_choice_only_at_the_weekend(self):
        from unittest import mock
        from hero import goal
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "journal").mkdir()
            (root / "journal-s500").mkdir()
            closed = [{"closed": f"{d} 15:30", "paid": 100.0, "proceeds": 150.0} for d in
                      ("2026-10-05", "2026-10-06", "2026-10-07", "2026-10-08", "2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15",
                       "2026-10-19", "2026-10-20", "2026-10-21", "2026-10-22", "2026-10-26", "2026-10-27")]
            (root / "journal-s500" / "sleeves.json").write_text(json.dumps({"sleeves": {
                "spy0dte-near-500": {"closed": closed, "open": [{"paid": 230.0}]},
                "gap-500": {"closed": [{"closed": "2026-10-27 15:30", "paid": 100.0, "proceeds": 0.0}], "open": []}}, "topups": 0}))
            (root / "journal-s500" / "sleeves_plan.json").write_text(json.dumps({"sleeves": {
                "spy0dte-near-plan-1000": {"closed": [{"closed": "2026-10-28 15:30", "paid": 200.0, "proceeds": 500.0, "sim": True}], "open": []}}}))
            head = "date,equity,cash,generation,benchmark,as_of\n"
            (root / "journal" / "equity.csv").write_text(head + "2026-10-23,100000,0,0,700.00,x\n2026-10-28,101000,0,0,707.00,x\n")
            (root / "journal-s500" / "equity.csv").write_text(head + "2026-10-23,50000,0,0,,x\n2026-10-28,50800,0,0,,x\n")
            out = root / "research" / "goal"
            with mock.patch.object(goal, "OUT", out):
                dry = goal.run("2026-10-28", write=False, root=root)
                self.assertFalse(out.exists())
                self.assertEqual(dry["next"], {"week": "2026-11-02", "picks": ["spy0dte-near"], "picks2": ["spy0dte-near"], "recorded": False})
                got = goal.run("2026-10-28", root=root)                                 # a Wednesday: nothing is recorded for next week
                self.assertEqual(json.loads((out / "ledger.json").read_text()), {"decisions": []})
                self.assertAlmostEqual(got["total"], 250 + 250 + 750)                   # 26th, 27th at +50%, the plan trade on the 28th at +150%
                md = (out / "2026-10-28.md").read_text()
                self.assertIn("| 10-26 | SPY 末日单（离现价 0.3%） | $1,500 | +$1,250 | −$250 | +$1,250 |", md)
                self.assertIn("| +$1,000 | +$1,000 | +$800 |", md)                       # SPY and the main account on $100k, the multi account as it was
                self.assertIn("暂定", md)
                self.assertIn("还开着、没算进上表的仓（按花的钱）：SPY 末日单（离现价 0.3%） $230。", md)
                self.assertIn("| SPY 末日单（离现价 0.3%） | 15 | 4 |", md)
                self.assertIn("稳健性检查", md)
                goal.run("2026-10-31", root=root)                                       # Saturday: next week's choice goes on record
                led = json.loads((out / "ledger.json").read_text())
                self.assertEqual(led["decisions"], [{"week": "2026-11-02", "decided": "2026-10-31", "data_to": "2026-10-28", "picks": ["spy0dte-near"], "picks2": ["spy0dte-near"]}])
                self.assertIn("选的时候账本记录到 2026-10-28。", (out / "2026-10-31.md").read_text())
                self.assertIn("已记进账本", (out / "2026-10-31.md").read_text())
                goal.run("2026-11-01", root=root)                                       # Sunday: not recorded twice
                self.assertEqual(len(json.loads((out / "ledger.json").read_text())["decisions"]), 1)
                # what was recorded stands, whatever the journals say later
                led["decisions"][0]["picks"] = ["gap"]
                (out / "ledger.json").write_text(json.dumps(led))
                book = json.loads((root / "journal-s500" / "sleeves.json").read_text())
                book["sleeves"]["gap-500"]["closed"].append({"closed": "2026-11-02 15:30", "paid": 100.0, "proceeds": 300.0})
                book["sleeves"]["spy0dte-near-500"]["closed"].append({"closed": "2026-11-02 15:30", "paid": 100.0, "proceeds": 0.0})
                (root / "journal-s500" / "sleeves.json").write_text(json.dumps(book))
                later = goal.run("2026-11-03", root=root)
                self.assertEqual((later["weeks"][-1]["week"], later["weeks"][-1]["picks"], later["weeks"][-1]["result"]), ("2026-11-02", ["gap"], 1000.0))
                # 2027-01-01: the journals stopped on 10-28, seven sessions before this Saturday: last week's choice stays, and the page says so
                goal.run("2026-11-07", root=root)
                kept = json.loads((out / "ledger.json").read_text())["decisions"][-1]
                self.assertEqual((kept["week"], kept["picks"], kept["picks2"]), ("2026-11-09", ["gap"], ["spy0dte-near"]))
                self.assertIn("账本的记录只到 2026-10-28", kept["kept"])
                self.assertIn("这周不换，照上一周记下的", (out / "2026-11-07.md").read_text())


class ZdteFlip(unittest.TestCase):
    """The mid-session change study: what counts as a flip, which days a feature marks, and the pass line."""

    def row(self, day, t, move, res):
        return {"day": day, "t": t, "move": move, "res": {"0.05/0.05": res, "0/0": res + 0.1}}

    def day(self, day, moves, results=None):
        results = results or {}
        return {t: self.row(day, t, m, results.get(t, -0.5)) for t, m in moves.items()}

    def test_a_flip_is_the_first_later_entry_on_the_other_side_of_the_open(self):
        from hero import research_zdte_flip as zf
        up = self.day("2026-11-20", {"09:45": -0.001, "10:00": 0.0051, "10:30": -0.004, "11:00": -0.008, "12:00": -0.013}, {"10:30": 4.0, "11:00": 2.0})
        self.assertEqual((zf.flip(up)["t"], zf.flip(up)["res"]["0.05/0.05"]), ("10:30", 4.0))      # the first one, not the best one
        held = self.day("2026-11-19", {"10:00": -0.004, "10:30": -0.006, "11:00": -0.002, "12:00": -0.01})
        self.assertIsNone(zf.flip(held))
        self.assertIsNone(zf.flip(self.day("2026-11-18", {"10:00": 0.0, "10:30": -0.004})))      # flat at 10:00: no side to flip from
        late = self.day("2026-11-17", {"10:00": 0.002, "10:30": 0.001, "11:00": 0.0, "12:00": -0.001})
        self.assertEqual(zf.flip(late)["t"], "12:00")
        days = {"2026-11-20": up, "2026-11-19": held, "2026-11-17": late}
        self.assertEqual(zf.traded(days, lit=False), ["2026-11-17", "2026-11-19", "2026-11-20"])
        self.assertEqual(zf.traded(days, lit=True), ["2026-11-20"])                                # only 0.5% or more from the open
        self.assertEqual(zf.flip_rates(days, zf.traded(days, False)), {"n": 3, "10:30": 1, "11:00": 1, "12:00": 2})
        self.assertEqual(zf.change(days, zf.traded(days, False), "flip"), [("2026-11-17", -0.5), ("2026-11-20", 4.0)])
        self.assertEqual(zf.change(days, zf.traded(days, False), "add"), [("2026-11-19", -0.5)])   # same side at 12:00 and farther out
        self.assertEqual([d for d, _ in zf.change(days, zf.traded(days, False), "wait")], ["2026-11-19", "2026-11-20"])   # 11-17 is flat at 11:00
        g = zf.disagree(days)
        self.assertEqual((g["n"], g["early"], g["late"]), (1, -0.5, -0.5))

    def test_the_features_seen_at_ten_and_the_pass_line(self):
        from hero import research_zdte_flip as zf
        ts = self.day("2026-11-20", {"10:00": 0.0051})
        got = zf.features("2026-11-20", ts, {"gap": -0.0032, "prev_move": -0.02})
        self.assertEqual(got, {"gap_against": True, "just_over": True, "after_drop": True, "opex": True})   # today: all four
        calm = zf.features("2026-11-12", self.day("2026-11-12", {"10:00": 0.009}), {"gap": 0.004, "prev_move": 0.003})
        self.assertEqual(calm, {"gap_against": False, "just_over": False, "after_drop": False, "opex": False})
        self.assertFalse(zf.features("2026-11-12", self.day("2026-11-12", {"10:00": 0.009}), {"gap": -0.001, "prev_move": None})["gap_against"])   # too small a gap
        days = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(40)]
        good = [(d, 0.3) for d in days]
        self.assertTrue(zf.verdict(good)["pass"])
        self.assertEqual(zf.verdict(good[:29])["why"], "只有 29 笔，不到 30 笔")
        lucky = [(d, -0.2) for d in days[:37]] + [(d, 9.0) for d in days[37:]]                      # a profit on average, from three days
        v = zf.verdict(lucky)
        self.assertFalse(v["pass"])
        self.assertIn("前半段是亏的", v["why"])
        self.assertIn("去掉最好 3 天是亏的", v["why"])

    def test_a_feature_needs_the_gap_in_both_halves_and_without_the_best_days(self):
        from hero import research_zdte_flip as zf
        days, cards = {}, {}
        for i in range(120):
            d = (date(2025, 1, 6) + timedelta(days=i)).isoformat()
            on = i % 2 == 0
            days[d] = self.day(d, {"10:00": 0.006 if on else 0.009, "12:00": 0.01}, {"10:00": 0.4 if on else 0.0})
            cards[d] = {"gap": 0.0, "prev_move": 0.0}
        row = zf.feature_row(days, cards, sorted(days), "just_over")
        self.assertEqual((row["on_n"], row["off_n"], row["verdict"]), (60, 60, "算数"))
        self.assertAlmostEqual(row["diff"], 0.4)
        for d in sorted(days)[60:]:                                                              # the second half: the gap is gone
            days[d]["10:00"]["res"]["0.05/0.05"] = 0.0
        self.assertEqual(zf.feature_row(days, cards, sorted(days), "just_over")["verdict"], "不算数")
        self.assertEqual(zf.feature_row(days, cards, sorted(days)[:40], "just_over")["verdict"], "样本不够")


class ResearchSectors(unittest.TestCase):
    """The sector study: one entry a stretch, the market's own state, and which funds were a bear market's epicentre."""

    def r(self, day, env="down", dd=-0.12, market_down=False, m3=0.05, y1=0.1):
        return {"day": day, "env": env, "dd": dd, "above50": False, "market_down": market_down, "m3": m3, "y1": y1}

    def test_a_stretch_counts_once(self):
        from hero import research_sectors as rs
        rows = [self.r("2001-03-01", y1=-0.3), self.r("2001-03-02", y1=-0.2), self.r("2001-04-10", y1=-0.1),     # one stretch: under 45 days apart
                self.r("2010-06-01", y1=0.4), self.r("2010-06-02", y1=0.5), self.r("2015-08-24", y1=0.2), self.r("2015-08-25", y1=None)]
        self.assertEqual([x["day"] for x in rs.firsts(rows)], ["2001-03-01", "2010-06-01", "2015-08-24"])
        b = rs.brief(rows, "y1")
        self.assertEqual((b["days"], b["stretches"], b["first_n"]), (6, 3, 3))                  # the day without a year ahead is left out
        self.assertAlmostEqual(b["mean"], 0.5 / 6)
        self.assertAlmostEqual(b["first_mean"], (-0.3 + 0.4 + 0.2) / 3)                         # one entry a stretch
        self.assertAlmostEqual(b["first_up"], 2 / 3)
        self.assertIsNone(rs.brief(rows[:3], "y1")["first_mean"])                               # one stretch: no per-stretch average
        self.assertEqual((rs.era("2001-05-01"), rs.era("2008-10-10"), rs.era("2022-06-01"), rs.era("2015-08-24")), ("2000-02", "2008", "2022", None))

    def test_falling_alone_is_kept_apart_from_falling_with_the_market(self):
        from hero import research_sectors as rs
        rows = {"XLK": [self.r("2001-03-01", market_down=False, y1=-0.4), self.r("2001-03-02", market_down=True, y1=0.3),
                        self.r("2012-05-01", market_down=False, y1=0.2), self.r("2012-05-02", env="up", dd=-0.01, y1=0.1)]}
        d = rs.declines(rows)["XLK"]
        self.assertEqual((d["down"]["y1"]["days"], d["with"]["y1"]["days"], d["alone"]["y1"]["days"], d["any"]["y1"]["days"]), (3, 1, 2, 4))
        self.assertAlmostEqual(d["alone"]["y1"]["mean"], -0.1)
        ta = rs.tech_alone(rows)
        self.assertEqual((ta["2000-02"]["y1"]["days"], ta["since"]["y1"]["days"]), (1, 1))      # the same state, two eras
        self.assertAlmostEqual(ta["2000-02"]["y1"]["mean"], -0.4)

    def test_the_epicentre_is_the_sector_funds_deepest_under_their_highs(self):
        from hero import research_sectors as rs
        rows = {"SPY": [self.r("2008-10-10", dd=-0.40)], "XLF": [self.r("2008-10-10", dd=-0.70, y1=-0.2), self.r("2013-01-02", dd=-0.30, y1=0.5)],
                "KRE": [self.r("2008-10-10", dd=-0.55, y1=-0.1)], "XLB": [self.r("2008-10-10", dd=-0.50, y1=0.4)], "XLP": [self.r("2008-10-10", dd=-0.20)]}
        depth = rs.depths(rows)
        self.assertEqual(depth["2008"]["XLF"], -0.70)
        self.assertEqual(rs.epicentres(depth)["2008"], ["XLF", "KRE", "XLB"])                   # sector funds only: SPY is not one
        self.assertEqual(rs.epicentres(depth)["2022"], [])
        d = rs.deep(rows)
        self.assertNotIn("XLP", d)                                                              # never 25% under its high
        self.assertEqual((d["XLF"]["2008"]["days"], d["XLF"]["other"]["days"], d["XLF"]["2022"]["days"]), (1, 1, 0))
        self.assertAlmostEqual(d["XLF"]["other"]["mean"], 0.5)
        self.assertEqual(rs.cell(d["XLF"]["2022"]), "—")

    def test_the_report_is_built_from_a_run(self):
        from hero import research_sectors as rs
        days = [(date(2000, 1, 3) + timedelta(days=i)).isoformat() for i in range(900)]
        flat = [100.0] * 900
        fall = [100.0] * 300 + [100 - min(i, 40) for i in range(600)]                          # 40% down and stays there
        rep = rs.run({"SPY": list(zip(days, flat)), "XLK": list(zip(days, fall)), "XLF": list(zip(days, flat))})
        self.assertGreater(rep["declines"]["XLK"]["alone"]["m3"]["days"], 0)                    # the market never fell: all of it is "alone"
        self.assertEqual(rep["declines"]["XLK"]["with"]["m3"]["days"], 0)
        self.assertEqual(rep["epicentre"]["2000-02"][0], "XLK")
        text = rs.report(rep)
        self.assertIn("## 二、「跟着大盘跌」和「自己跌」要分开", text)
        self.assertIn("科技 −40%", text)
        self.assertIn("稳健性检查", text)


def rt_bs(spot, strike, t, rate, vol):
    from hero import research_tools as rt
    return rt.bs(spot, strike, t, rate, rt.YIELD.get("SPY", 0.0), vol, "C")


class ResearchExpiries(unittest.TestCase):
    """The same bullish structures at three expiries: what each pays, how the longer ones are priced, one entry a month."""

    def test_the_term_ratio(self):
        from hero import research_expiries as re_
        self.assertEqual(re_.term(20.0, 22.0, None), 1.0)                          # three months: the fitted level itself
        self.assertAlmostEqual(re_.term(20.0, 22.0, 1.0), 1.1)
        self.assertAlmostEqual(re_.term(20.0, 22.0, 1.5), 1.1 ** 1.5)              # a year: half a step further, a guess
        self.assertIsNone(re_.term(20.0, None, 1.0))                               # no VIX6M that day: no longer expiries

    def test_what_each_structure_pays_at_expiry(self):
        from hero import research_expiries as re_
        from hero import research_tools as rt
        vol = lambda m: 0.25                                                       # noqa: E731
        c100 = rt.bs(100, 100, 0.25, 0.03, 0.0, 0.25, "C")
        c110 = rt.bs(100, 110, 0.25, 0.03, 0.0, 0.25, "C")
        p95 = rt.bs(100, 95, 0.25, 0.03, 0.0, 0.25, "P")
        up = re_.structures(100.0, 125.0, 0.25, 0.03, 0.0, vol)
        self.assertEqual(up["shares"], (25.0, 100.0))
        self.assertAlmostEqual(up["call"][0], 25 - c100 * 1.05)
        self.assertAlmostEqual(up["spread"][0], 10 - (c100 - c110) * 1.05)         # capped at the 10% width
        self.assertAlmostEqual(up["spread"][1], (c100 - c110) * 1.05)
        self.assertAlmostEqual(up["csp"][0], p95 * 0.95)                           # keeps the premium
        self.assertAlmostEqual(up["csp"][1], 95 - p95 * 0.95)                      # the cash set aside, less what was received
        down = re_.structures(100.0, 80.0, 0.25, 0.03, 0.0, vol)
        self.assertAlmostEqual(down["call"][0] / down["call"][1], -1.0)
        self.assertAlmostEqual(down["spread"][0] / down["spread"][1], -1.0)
        self.assertAlmostEqual(down["csp"][0], p95 * 0.95 - 15)                    # assigned at 95, shares worth 80
        self.assertNotIn("spread", re_.structures(100.0, 100.0, 0.25, 0.03, 0.0, lambda m: 0.25 if m < 1.05 else 0.9))   # an upper leg dearer than the lower: no spread

    def test_one_entry_a_month_and_the_tables(self):
        from hero import research_expiries as re_
        r = lambda und, day, hor, spread, env="down": {"und": und, "day": day, "hor": hor, "env": env, "move": 0.0, "atm": 0.04,   # noqa: E731
                                                         "risk": {"shares": 0.0, "call": spread, "spread": spread, "csp": 0.01}}
        xs = [r("SPY", "2022-03-01", "3m", -1.0), r("SPY", "2022-03-02", "3m", -0.9), r("SPY", "2022-04-01", "3m", 0.5),
              r("QQQ", "2022-03-01", "3m", -1.0), r("SPY", "2022-03-01", "1y", 0.2), r("AAPL", "2023-05-01", "3m", 0.8, env="pullback")]
        self.assertEqual([(x["und"], x["day"], x["hor"]) for x in re_.monthly(xs)],
                         [("SPY", "2022-03-01", "3m"), ("QQQ", "2022-03-01", "3m"), ("SPY", "2022-03-01", "1y"), ("SPY", "2022-04-01", "3m"), ("AAPL", "2023-05-01", "3m")])
        t = re_.tables(xs)
        c = t["指数"]["y2022"]["spread|3m"]
        self.assertEqual((c["daily"]["n"], c["monthly"]["n"]), (4, 3))             # four days, three month-entries
        self.assertAlmostEqual(c["daily"]["mean"], (-1.0 - 0.9 + 0.5 - 1.0) / 4)
        self.assertAlmostEqual(c["daily"]["lost"], 0.5)                            # two of four lost 95% or more
        self.assertEqual(t["指数"]["env"]["down|spread|1y"]["all"]["n"], 1)
        self.assertIsNone(t["指数"]["env"]["pullback|spread|3m"]["all"])
        self.assertEqual(t["个股"]["env"]["pullback|spread|3m"]["other"]["n"], 1)
        self.assertEqual(len(t["指数"]["monthly"]["3m"]), 3)
        self.assertEqual(re_.cell(None), "—")

    def test_the_estimate_against_a_real_quote(self):
        from hero import research_expiries as re_
        skew = {"0.95": 1.2, "1.00": 1.0, "1.10": 0.8}
        self.assertAlmostEqual(re_.skew_at(skew, 1.05), 0.9)                       # a straight line between the fitted points
        self.assertEqual((re_.skew_at(skew, 0.80), re_.skew_at(skew, 1.30)), (1.2, 0.8))   # flat beyond them
        days = [(date(2025, 1, 1) + timedelta(days=k)).isoformat() for k in range(300)]
        closes = [100 + (k % 7) * 0.3 for k in range(300)]
        hist = {"days": days, "closes": {"SPY": closes}, "index": {"SPY": {x: k for k, x in enumerate(days)}},
                "vix3m": {x: 20.0 for x in days}, "rate": {x: 0.03 for x in days}}
        fits = {"SPY": {"p": 0.0, "q": 1.0, "skew": {"1.00": 1.0, "1.10": 1.0}}}
        day = days[-1]
        e = lambda kind, expiry, mid, **more: {"symbol": "SPY", "day": day, "kind": kind, "spot": 100.0, "expiry": expiry, "mid": mid, "debit": (mid or 0.0) + 0.2,   # noqa: E731
                                               "legs": [{"strike": 110.0, "side": "sell"}, {"strike": 100.0, "side": "buy"}]} | more
        year = (date.fromisoformat(day) + timedelta(days=365)).isoformat()
        got = re_.against_real([e("spread1y", year, 4.0), e("csp3m", year, 4.0), e("spread3m", year, 4.0, symbol="XYZ"), e("spread1y", year, None)],
                               hist, fits, {day: 22.0})
        self.assertEqual(len(got), 1)                                              # only call spreads on names the study has a fit for, with a mid
        t_, vol = 1.0, 0.20 * 1.1 ** 1.5
        want = rt_bs(100, 100, t_, 0.03, vol) - rt_bs(100, 110, t_, 0.03, vol)
        self.assertAlmostEqual(got[0]["model"], want)
        self.assertEqual((got[0]["strikes"], got[0]["width"], got[0]["now"]), ([100.0, 110.0], 10.0, 4.2))
        self.assertEqual(re_.against_real([e("spread1y", year, 4.0)], hist, fits, {}), [])   # no VIX6M that day: nothing to compare
        text = "\n".join(re_.real_lines(got))
        self.assertIn("和真实报价对一下", text)
        self.assertIn("便宜" if want < 4.0 else "贵", text)
        self.assertEqual(re_.real_lines([]), [])

    def test_rows_take_only_expiries_that_have_passed(self):
        from hero import research_expiries as re_
        days, d = [], date(2014, 1, 2)
        while len(days) < 900:
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        closes = [100 + i * 0.05 for i in range(900)]
        hist = {"days": days, "closes": {"SPY": closes}, "index": {"SPY": {x: i for i, x in enumerate(days)}},
                "vix3m": {x: 20.0 for x in days}, "rate": {x: 0.02 for x in days}}
        fits = {"SPY": {"p": 0.5, "q": 0.5, "skew": {"0.95": 1.1, "1.00": 1.0, "1.10": 0.9}}}
        got = re_.rows(hist, fits, {x: 21.0 for x in days}, start=days[300])
        self.assertTrue(got)
        self.assertEqual({r["hor"] for r in got}, {"3m", "6m", "1y"})
        last = {h: max(r["day"] for r in got if r["hor"] == h) for h in ("3m", "6m", "1y")}
        self.assertTrue(last["1y"] < last["6m"] < last["3m"] < days[-1])           # the longer the expiry, the earlier the last usable entry
        self.assertTrue(all(r["env"] in ("up", "rebound", "pullback", "down") and "csp" in r["risk"] for r in got))
        self.assertEqual(re_.rows(hist, fits, {}, start=days[300])[0]["hor"], "3m")    # no VIX6M: only the three-month rows


class ResearchShockPit(unittest.TestCase):
    """hero/research_shock_pit.py: the flush line of the shock study on each month's own pool."""

    def days(self, start, n):
        out, d = [], date.fromisoformat(start)
        while len(out) < n:
            if d.weekday() < 5:
                out.append(d.isoformat())
            d += timedelta(days=1)
        return out

    def drop(self, i):
        """From 11:00 down 0.35 a minute for twenty minutes on twenty times the volume, then flat at 93, 95 from 15:00."""
        from hero import research_shock as sh
        a = sh.idx("11:00")
        if i <= a:
            return 100.0, 100
        if i <= a + 20:
            return round(100 - 0.35 * (i - a), 2), 2000
        return (95.0, 100) if i >= sh.idx("15:00") else (93.0, 100)

    def client(self, days, shares, born, died, closes, paths, refuse=()):
        """shares: {symbol: shares a day}; born / died: {symbol: first / last day index}; closes: {(symbol, day): close}."""
        from hero import research_shock as sh
        from hero.research_flow_open import utc

        class Fake:
            minute_calls = []

            def assets(self):
                return [{"symbol": s, "name": f"{s} Corp", "tradable": True, "marginable": True, "shortable": True, "fractionable": True,
                         "exchange": "NYSE"} for s in shares if s not in died]

            def _t(self, method, path, params=None):
                return [{"symbol": s, "name": f"{s} Corp", "exchange": "NASDAQ"} for s in list(died) + ["ZZZ"]] + [{"symbol": "OLDF", "name": "Old ETF Fund", "exchange": "NYSE"}]

            def daily_bars(self, symbols, start, adjustment="all", feed="iex"):
                if set(symbols) & set(refuse):
                    raise RuntimeError("invalid symbol")
                out = {}
                for s in symbols:
                    if s == "SPY" or s in shares:
                        lo, hi = born.get(s, 0), died.get(s, len(days) - 1)
                        out[s] = [{"t": f"{d}T05:00:00Z", "c": closes.get((s, d), 100.0), "v": shares.get(s, 1e7)} for k, d in enumerate(days) if lo <= k <= hi]
                return out

            def stock_bars(self, symbols, start, end, timeframe="1Min", feed="iex"):
                d = next(x for x in days if utc(x, "09:30") == start)
                Fake.minute_calls.append((d, tuple(symbols)))
                out = {}
                for s in symbols:
                    f = paths.get((s, d), lambda i: (100.0, 100))
                    bars, prev = [], f(0)[0]
                    for i in range(sh.SESSION):
                        px, v = f(i)
                        bars.append({"t": utc(d, sh.hhmm(i)), "o": prev, "c": px, "v": v})
                        prev = px
                    out[s] = bars
                return out
        return Fake()

    def test_small_pieces(self):
        from hero import research_shock_pit as pit
        at = {"2024-01-02": 0, "2024-01-03": 1, "2024-01-04": 2, "2024-01-05": 3}
        c, v, last = pit.series([{"t": "2024-01-03T05:00:00Z", "c": 10.0, "v": 5}, {"t": "2024-01-04T05:00:00Z", "c": 11.0, "v": 2},
                                 {"t": "2023-12-29T05:00:00Z", "c": 9.0, "v": 1}], at, 4)
        self.assertEqual((c, v, last), ([None, 10.0, 11.0, 11.0], [0.0, 50.0, 22.0, 0.0], 2))        # carried forward, but the last real day is known
        self.assertEqual(pit.series([], at, 4)[2], None)
        self.assertAlmostEqual(pit.best_volume([0.0] * 10 + [63.0] * 63 + [0.0] * 10), 63.0)
        self.assertEqual(pit.best_volume([5.0] * 10), 0.0)                                           # too short to rank
        self.assertEqual(pit.months_from("2025-11", 2), ["2025-11", "2025-12", "2026-01"])
        self.assertEqual(pit.wanted({"2025-11": ["B", "A"], "2025-12": ["C"], "2026-01": ["A", "D"], "2026-02": ["E"]}, "2025-11"), ["A", "B", "C", "D"])
        dates = ["2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02", "2024-02-05", "2024-02-06", "2024-02-07"]
        closes = [50.0, 80.0, 100.0, 100.0, 110.0, 121.0, 121.0]
        self.assertAlmostEqual(pit.usual(closes, dates, 6, k=2), ((110 / 100 - 1) + (121 / 100 - 1) + (121 / 110 - 1)) / 3)   # from START on, every day it traded
        self.assertAlmostEqual(pit.usual(closes, dates, 4, k=2), 0.10)                               # nothing past its last day
        self.assertIsNone(pit.usual(closes, dates, 2, k=2))

    def test_the_line(self):
        from hero import research_shock_pit as pit
        row = lambda k, ret, **more: {"sym": f"S{k % 7}", "day": f"2024-{1 + k // 28:02d}-{1 + k % 28:02d}", "ret": ret, "usual": 0.005, "active": True, "listed": True} | more   # noqa: E731
        good = [row(k, 0.03 if k % 3 else -0.02) for k in range(66)]
        v = pit.verdict(good)
        self.assertTrue(v["pass"])
        self.assertEqual((v["n"], v["stocks"], v["checks"]), (66, 7, {"excess": True, "hit": True, "halves": True, "trim": True, "n": True}))
        self.assertAlmostEqual(v["mean"], (44 * 0.03 - 22 * 0.02) / 66, places=5)
        self.assertAlmostEqual(v["excess"], v["mean"] - 0.005, places=5)
        self.assertEqual(pit.verdict(good[:59])["checks"]["n"], False)                               # 59 trades: one short
        self.assertFalse(pit.verdict([r | {"usual": 0.02} for r in good])["checks"]["excess"])        # these stocks usually do better than that
        late = [row(k, 0.05) for k in range(33)] + [row(k + 33, -0.01) for k in range(33)]
        self.assertEqual(pit.verdict(late)["checks"], {"excess": True, "hit": False, "halves": False, "trim": True, "n": True})
        lucky = [row(k, -0.001) for k in range(63)] + [row(63 + k, 0.5) for k in range(3)]
        self.assertFalse(pit.verdict(lucky)["checks"]["trim"])                                       # three trades made it
        self.assertIsNone(pit.verdict([]))

    def test_only_the_pool_of_the_month_counts(self):
        from hero import research_shock_pit as pit
        days = self.days("2023-01-02", 320)
        feb = next(k for k, d in enumerate(days) if d >= "2024-02-01")
        mar = next(k for k, d in enumerate(days) if d >= "2024-03-01")
        shares = {"AAA": 4e6, "BBB": 2e6, "DDD": 3e6, "EEE": 5e6, "CCC": 1e3}     # x $100 a share; CCC never trades enough to matter
        born = {"EEE": mar - 255}                                                 # a year of history by March, not by February
        died = {"DDD": feb + 6}                                                   # leaves the tape three sessions after its flush
        ev_feb, ev_mar = days[feb + 3], days[mar + 3]
        closes = {("AAA", days[feb + 8]): 110.0, ("EEE", days[mar + 8]): 90.0}
        paths = {(s, d): self.drop for s, d in (("AAA", ev_feb), ("EEE", ev_feb), ("DDD", ev_feb), ("CCC", ev_feb), ("EEE", ev_mar), ("BBB", ev_mar))}
        c = self.client(days, shares, born, died, closes, paths, refuse=("ZZZ",))
        wait = type("P", (), {"wait": lambda self: None})()
        from unittest import mock
        with mock.patch.object(pit, "SIZE", 3), mock.patch.object(pit, "fetch", lambda pace, call, *a, **kw: call(*a, **kw)):
            rep = pit.run(c, "2024-02-01", "9999-12-31", pace=wait, listed=["AAA", "BBB"])
        p = rep["pools"]
        self.assertEqual((rep["candidates"], rep["inactive_candidates"], rep["inactive_error"]), (6, 2, None))   # the fund is not a company
        self.assertEqual((p["months"], p["names"], p["gone"], p["not_today"]), (2, 4, ["DDD"], ["DDD", "EEE"]))
        self.assertEqual((p["gone_served"], p["gone_refused"], p["floor_ok"]), (1, 1, True))          # ZZZ refused on its own, DDD still served
        self.assertEqual([(r["sym"], r["day"]) for r in rep["rows"]], [("AAA", ev_feb), ("EEE", ev_mar)])
        # EEE in February: too young for that pool. BBB in March: pushed out by EEE. CCC: never in. DDD: no close five sessions on.
        self.assertEqual(rep["no_5d"], [["DDD", ev_feb]])
        a, e = rep["rows"]
        self.assertEqual((a["at"], a["entry_at"], a["active"], a["listed"], e["listed"]), ("11:15", "11:16", True, True, False))
        self.assertAlmostEqual(a["ret"], 95.0 / 94.75 * 110 / 100 - 1 - 0.0005, places=4)            # the buyer's side, after the cost
        self.assertAlmostEqual(e["ret"], 95.0 / 94.75 * 90 / 100 - 1 - 0.0005, places=4)
        self.assertGreater(a["usual"], 0)                                                            # AAA's own usual five sessions (one +10% step)
        asked = dict(c.minute_calls)
        self.assertEqual(asked[days[feb - 5]], ("SPY", "AAA", "BBB", "DDD", "EEE"))                  # EEE's minutes from before its first pool: its usual volume
        self.assertNotIn("CCC", {s for syms in asked.values() for s in syms})
        self.assertEqual((rep["days"], rep["skipped"], rep["stopped_at"]), (len(days) - feb, [], None))

    def test_report_and_combine(self):
        import tempfile
        from hero import research_shock_pit as pit
        row = lambda k, ret, **more: {"sym": f"S{k % 7}", "day": f"2024-{1 + k // 28:02d}-{1 + k % 28:02d}", "ret": ret, "usual": 0.005, "active": True, "listed": True,   # noqa: E731
                                      "move": -0.06, "volx": 6.0, "at": "11:15", "entry_at": "11:16"} | more
        pools = {"months": 3, "names": 120, "gone": ["DDD"], "not_today": ["DDD", "EEE"], "cut_min": 5e8, "floor_ok": True, "dropped": 4000, "gone_served": 30, "gone_refused": 2}
        part = lambda start, rows, **more: {"generated": "2026-11-21", "start": start, "end": "2024-06-30", "days": 100, "rows": rows, "pools": pools, "candidates": 5000,   # noqa: E731
                                            "inactive_candidates": 900, "inactive_error": None, "short_days": [], "skipped": [], "stopped_at": None, "errors": [], "no_5d": []} | more
        good = [row(k, 0.03 if k % 3 else -0.02, listed=bool(k % 2)) for k in range(66)]
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.json", Path(tmp) / "b.json"
            a.write_text(json.dumps(part("2024-02-01", good[:30])))
            b.write_text(json.dumps(part("2025-01-01", good[30:], no_5d=[["DDD", "2025-02-03"]])))
            rep = pit.combine([b, a])
        self.assertEqual((rep["start"], rep["days"], len(rep["rows"]), rep["no_5d"]), ("2024-02-01", 200, 66, [["DDD", "2025-02-03"]]))
        table, md = pit.report(rep, old=[{"sym": "S1", "day": "2024-01-02", "ret": 0.04}, {"sym": "XX", "day": "2024-03-05", "ret": 0.10}])
        self.assertTrue(table["全部"]["pass"])
        self.assertEqual((table["今天名单里的"]["n"], table["不在今天名单里的"]["n"], table["已经不在交易的"]), (33, 33, None))
        self.assertIn("结论：过了线", md)
        self.assertIn("两次都有的：1 次", md)
        self.assertIn("只在今天的名单里有、当时不在池子里的：1 次，平均 +10.00%", md)
        self.assertIn("DDD 2025-02-03", md)
        _, bad = pit.report({**rep, "rows": [r | {"ret": -0.01} for r in good], "stopped_at": "2025-03-03"}, old=[])
        self.assertIn("结论：没过线", bad)
        self.assertIn("是池子造成的，这条线到此结束", bad)
        self.assertIn("只跑到 2025-03-03 之前", bad)
        self.assertIn("没有事件", pit.report({**rep, "rows": []}, old=[])[1])
        self.assertIn("结果不能用", pit.report({**rep, "pools": pools | {"floor_ok": False}}, old=[])[1])


class ResearchScoutTools(unittest.TestCase):
    """hero/research_scout_tools.py: the scout's three structures on the drop days of the past, estimated prices."""

    def test_drop_days_and_stretches(self):
        from hero import research_scout_tools as st
        moves = {"SPY": {"2024-08-05": -0.03, "2024-08-06": 0.01, "2024-08-07": -0.014}, "QQQ": {"2024-08-07": -0.021, "2024-08-08": -0.019},
                 "SMH": {"2024-08-08": -0.031, "2024-08-09": -0.029}, "IWM": {"2024-08-09": -0.08}}
        got = st.drop_days(moves)
        self.assertEqual(sorted(got), ["2024-08-05", "2024-08-07", "2024-08-08"])          # the scout's own lines; small caps are not one of them
        self.assertEqual(len(got["2024-08-05"]), 1)
        self.assertEqual(st.first_days(["2024-10-01", "2024-08-05", "2024-08-07", "2024-09-20", "2024-11-16"]), ["2024-08-05", "2024-11-16"])
        self.assertEqual(st.first_days(["2024-08-05", "2024-09-20"]), ["2024-08-05", "2024-09-20"])    # 46 days: a new stretch
        self.assertEqual(st.first_days([]), [])

    def test_what_each_structure_pays(self):
        from hero import research_scout_tools as st
        from hero import research_tools as rt
        vol = lambda m: 0.30                                                                # noqa: E731
        c = lambda k, t: rt.bs(100, k, t, 0.03, 0.0, 0.30, "C")                              # noqa: E731
        p = lambda k, t: rt.bs(100, k, t, 0.03, 0.0, 0.30, "P")                              # noqa: E731
        debit = c(100, 0.25) * 1.05 - c(110, 0.25) * 0.95                                   # every leg 5% worse
        profit, risk = st.structure("spread3m", 100.0, 130.0, 0.25, 0.03, 0.0, vol, False)
        self.assertAlmostEqual(risk, debit)
        self.assertAlmostEqual(profit, 10 - debit)                                          # capped at the 10% width
        profit, risk = st.structure("spread3m", 100.0, 104.0, 0.25, 0.03, 0.0, vol, True)   # an index: the short call 5% higher
        self.assertAlmostEqual(risk, c(100, 0.25) * 1.05 - c(105, 0.25) * 0.95)
        self.assertAlmostEqual(profit, 4 - risk)
        profit, risk = st.structure("spread1y", 100.0, 90.0, 1.0, 0.03, 0.0, vol, False)    # a year: 20% higher
        self.assertAlmostEqual(risk, c(100, 1.0) * 1.05 - c(120, 1.0) * 0.95)
        self.assertAlmostEqual(profit / risk, -1.0)
        got = p(90, 0.25) * 0.95
        self.assertEqual(st.structure("csp3m", 100.0, 95.0, 0.25, 0.03, 0.0, vol, False), (got, 90 - got))    # above the strike: keeps the premium
        profit, risk = st.structure("csp3m", 100.0, 80.0, 0.25, 0.03, 0.0, vol, False)
        self.assertAlmostEqual(profit, got - 10)                                            # assigned at 90, worth 80
        self.assertAlmostEqual(st.structure("csp3m", 100.0, 80.0, 0.25, 0.03, 0.0, vol, True)[1], 95 - p(95, 0.25) * 0.95)
        self.assertIsNone(st.structure("spread3m", 100.0, 120.0, 0.25, 0.03, 0.0, lambda m: 0.01 if m == 1.0 else 3.0, False))   # the far call dearer than the near one

    def test_rows_tables_and_report(self):
        from hero import research_scout_tools as st
        days, d = [], date(2014, 1, 2)
        while len(days) < 900:
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        closes = [100 + i * 0.05 for i in range(900)]
        hist = {"days": days, "closes": {"SPY": closes, "AAPL": closes}, "index": {u: {x: i for i, x in enumerate(days)} for u in ("SPY", "AAPL")},
                "vix3m": {x: 20.0 for x in days}, "rate": {x: 0.02 for x in days}}
        fit = {"p": 0.5, "q": 0.5, "skew": {"0.90": 1.2, "0.95": 1.1, "1.00": 1.0, "1.05": 0.95, "1.10": 0.9}}
        drops = {days[320], days[321], days[322], days[420]}
        got = st.rows(hist, {"SPY": fit, "AAPL": fit}, {x: 21.0 for x in days}, drops, start=days[300])
        self.assertEqual({r["und"] for r in got}, {"SPY", "AAPL"})
        one = next(r for r in got if r["und"] == "AAPL" and r["day"] == days[320])
        self.assertTrue(one["drop"])
        self.assertEqual(set(one["risk"]), {"spread3m", "spread1y", "csp3m"})
        last = {k: max(r["day"] for r in got if k in r["risk"]) for k in ("spread3m", "spread1y")}
        self.assertLess(last["spread1y"], last["spread3m"])                                 # a year needs a year of prices after it
        self.assertEqual(set(st.rows(hist, {"SPY": fit}, {}, drops, start=days[300])[0]["risk"]), {"spread3m", "csp3m"})   # no VIX6M: no one-year column
        t = st.tables(got)
        c = t["指数"]["spread3m"]
        self.assertEqual((c["drop"]["n"], c["stretches"], [d for d, _ in c["entries"]]), (4, 2, [days[320], days[420]]))   # four days, two stretches
        self.assertGreater(c["all"]["n"], 300)
        self.assertEqual(len(t["个股"]["csp3m"]["entries"]), 2)
        text = st.report(t, {x: ["标普 500 -2.0%"] for x in drops}, {"SPY": fit, "AAPL": fit}, days[300], days[-1])
        self.assertIn("大跌日一共 4 天，连着的算一段是 2 段", text)
        self.assertIn("| 三个月看涨价差 |", text)
        self.assertIn("稳健性检查（个股，每只每段大跌日只算第一天）", text)
        self.assertEqual(st.cell(None), "—")


class ResearchScoutPast(unittest.TestCase):
    """hero/research_scout_past.py: the scout's price lines on past drop days, on the pool of the time."""

    def series(self, t, rets, high=None):
        """Closes up to index t ending at 100: flat (or at `high`) until the last len(rets) days, then the given returns."""
        tail = [100.0]
        for r in reversed(rets):
            tail.append(tail[-1] / (1 + r))
        tail.reverse()
        return [high or tail[0]] * (t + 1 - len(tail)) + tail

    def test_the_lines_step_by_step(self):
        from hero import research_scout_past as sp
        from hero import scout
        t, n = 290, scout.MOVES_DAYS
        a = [0.01 if k % 2 else -0.01 for k in range(n)]                 # technology's own wiggle
        b = [0.01 if k % 4 < 2 else -0.01 for k in range(n)]             # something else
        own = [0.012 if k % 5 == 0 else -0.003 for k in range(n)]
        mix = lambda w: [x + w * y for x, y in zip(a, b)]                # noqa: E731
        slide = [x - (0.016 if k >= n - 10 else 0.0) for k, x in enumerate(a)]      # sixteen points behind the group in ten days
        funds = {"SPY": [100.0] * (t + 1), "XLK": self.series(t, a), "XLF": self.series(t, [-x for x in b]), "XLC": [None] * (t + 1)}
        closes = {"AAA": self.series(t, a, 200), "BBB": self.series(t, mix(0.6), 200), "CCC": self.series(t, mix(1.5), 200), "DDD": self.series(t, a),
                  "EEE": self.series(t, a, 200), "FFF": self.series(t, slide, 200), "GGG": self.series(t, own, 200), "HHH": self.series(t, a, 200)}
        d = {"closes": closes, "dvol": {s: [2e8 if s == "EEE" else 5e8] * (t + 1) for s in closes}, "last": {s: t - 3 if s == "HHH" else t for s in closes}}
        got = sp.picks(t, list(closes), d, funds)
        self.assertEqual(got["pool"], ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"])     # HHH no longer trades
        self.assertEqual(got["deep"], ["AAA", "BBB", "CCC", "EEE", "FFF", "GGG"])            # DDD is at its high
        self.assertEqual(got["lines"], ["AAA", "BBB", "CCC", "GGG"])                         # EEE too thinly traded, FFF has a trouble of its own
        self.assertEqual(got["list"], ["AAA", "BBB", "GGG"])                                 # two a group, the ones most like it; GGG goes its own way

    def test_held_to_the_last_close(self):
        from hero import research_scout_past as sp
        c = [100.0, 110.0, 121.0, 60.0, 60.0, 60.0, 60.0, 60.0, 60.0, 60.0, 60.0, 60.0]
        r, full = sp.ahead(c, 11, 0, 2)
        self.assertAlmostEqual(r, 0.21)
        self.assertTrue(full)
        r, full = sp.ahead(c, 3, 0, 5)                                                       # left the tape at 60: that is the result
        self.assertAlmostEqual(r, -0.4)
        self.assertFalse(full)
        self.assertIsNone(sp.ahead(c, 11, 8, 5))                                             # simply not there yet
        self.assertIsNone(sp.ahead(c, 9, 8, 5))                                              # a gap in the last few sessions is not a delisting

    def test_run_and_report(self):
        from unittest import mock
        from hero import research_scout_past as sp
        from hero import research_shock_pit as pit
        days, d0 = [], date(2016, 1, 4)
        while len(days) < 420:
            if d0.weekday() < 5:
                days.append(d0.isoformat())
            d0 += timedelta(days=1)
        ev = 340
        path = {"SPY": lambda k: 100 * (0.98 if k >= ev else 1.0) * (1.001 ** max(0, k - ev)),
                "AAA": lambda k: 200.0 if k < 200 else 100.0 + 0.2 * max(0, k - ev), "BBB": lambda k: 100.0 + 0.01 * k}

        class Fake:
            def assets(self):
                return [{"symbol": s, "name": f"{s} Corp", "tradable": True, "marginable": True, "shortable": True, "fractionable": True, "exchange": "NYSE"} for s in ("AAA", "BBB")]

            def _t(self, method, path_, params=None):
                return []

            def daily_bars(self, symbols, start, adjustment="all", feed="iex"):
                return {s: [{"t": f"{x}T05:00:00Z", "c": path.get(s, lambda k: 50.0)(k), "v": 1e7} for k, x in enumerate(days)] for s in symbols if s in path or s in ("QQQ", "XLK")}
        direct = lambda pace, call, *a, **kw: call(*a, **kw)                                 # noqa: E731
        wait = type("P", (), {"wait": lambda self: None})()
        with mock.patch.object(pit, "fetch", direct), mock.patch.object(sp, "fetch", direct):
            rep = sp.run(Fake(), pace=wait, first=days[320])
        self.assertEqual((rep["drop_days"], rep["stretches"], rep["pools"]["names"], rep["pools"]["floor_ok"]), (1, 1, 2, True))
        self.assertEqual(rep["lists"], {days[ev]: ["AAA"]})                                  # half off its high; BBB is at its high
        rows = {(r["h"], r["step"]): r for r in rep["rows"]}
        self.assertEqual(sorted(rows), [("3m", "deep"), ("3m", "lines"), ("3m", "list"), ("3m", "pool")])    # a year on is past the end of the data
        want = (100 + 0.2 * 63) / 100 - 1
        self.assertAlmostEqual(rows[("3m", "list")]["ret"], want, places=4)
        self.assertAlmostEqual(rows[("3m", "list")]["ex"], want - (1.001 ** 63 - 1), places=4)
        self.assertEqual((rows[("3m", "pool")]["n"], rows[("3m", "list")]["n"], rep["left_early"]), (2, 1, 0))
        table, md = sp.report(rep)
        self.assertEqual(table["3m|list"]["all"]["days"], 1)
        self.assertIsNone(table["1y|list"]["all"])
        self.assertIn("一共 1 天，连着的算一段是 1 段", md)
        self.assertIn("**没测**", md)
        self.assertIn("| 清单（同一组只留两只） | 1 | 1.0 |", md)
        many = [{"day": f"2022-0{1 + k // 3}-{10 + k % 3}", "h": "3m", "step": "list", "n": 4, "ret": -0.1, "spy": -0.05, "ex": -0.05} for k in range(9)]
        self.assertEqual([r["day"] for r in sp.first_of_month(many)], ["2022-01-10", "2022-02-10", "2022-03-10"])
        t2 = sp.tables(many + [{"day": "2023-05-02", "h": "3m", "step": "list", "n": 2, "ret": 0.2, "spy": 0.05, "ex": 0.15}])
        self.assertAlmostEqual(t2["3m|list"]["y2022"]["ex"], -0.05)
        self.assertAlmostEqual(t2["3m|list"]["other"]["ex"], 0.15)
        self.assertEqual((t2["3m|list"]["monthly"]["n"], t2["3m|list"]["all"]["days"]), (4, 10))


class Weekbook(unittest.TestCase):
    """hero/weekbook.py: every past SPY week as a card, the coming week read against the weeks like it."""

    def cards(self, n_weeks=520, seed=7):
        """Day cards on real New York trading days: calm stretches and wild ones, the direction a coin toss."""
        import random
        from hero import weekbook as wb
        rnd, out, px, mon = random.Random(seed), [], 100.0, date(2015, 1, 5)
        for k in range(n_weeks):
            wild = (k // 26) % 3 == 2                                  # every third half-year is wild
            for d in wb.sessions(mon):
                step = rnd.choice((-1, 1)) * (0.025 if wild else 0.002)
                o = px * (1 + rnd.choice((-1, 1)) * 0.001)
                c = px * (1 + step)
                out.append({"day": d.isoformat(), "o": round(o, 4), "h": round(max(o, c) * 1.001, 4), "l": round(min(o, c) * 0.999, 4), "c": round(c, 4), "pc": round(px, 4)})
                px = c
            mon += timedelta(days=7)
        return out

    def test_the_calendar(self):
        from hero import weekbook as wb
        h26 = wb.holidays(2026)
        for d in ("2026-01-01", "2026-04-03", "2026-06-19", "2026-07-03", "2026-11-26", "2026-12-25"):
            self.assertIn(date.fromisoformat(d), h26)                 # Good Friday, Juneteenth, the 4th observed on Friday
        self.assertNotIn(date(2021, 6, 18), wb.holidays(2021))        # Juneteenth only from 2022
        self.assertEqual(wb.easter(2025), date(2025, 4, 20))
        self.assertEqual([d.day for d in wb.sessions(date(2026, 11, 23))], [23, 24, 25, 27])
        self.assertTrue(wb.opex(date(2026, 11, 16)))
        self.assertFalse(wb.opex(date(2026, 11, 23)))
        self.assertTrue(wb.opex(date(2025, 4, 14)))                   # the third Friday was Good Friday: still the expiry week
        self.assertEqual(wb.target(date(2026, 11, 23)), date(2026, 11, 23))
        self.assertEqual(wb.target(date(2026, 11, 21)), date(2026, 11, 23))    # a Saturday reads the next week

    def test_a_week_card_knows_only_the_closes_before_it(self):
        from hero import weekbook as wb
        cs = self.cards(80)
        vix = {c["day"]: 20.0 for c in cs}
        ws = wb.weeks(cs, vix)
        w = ws[3]
        days = [i for i, c in enumerate(cs) if wb.monday_of(c["day"]).isoformat() == w["week"]]
        pre = days[0] - 1
        self.assertEqual((w["pc"], w["o"], w["c"]), (cs[pre]["c"], cs[days[0]]["o"], cs[days[-1]]["c"]))
        self.assertEqual((w["h"], w["l"]), (max(cs[i]["h"] for i in days), min(cs[i]["l"] for i in days)))
        import statistics
        closes = [c["c"] for c in cs]
        self.assertAlmostEqual(w["dd"], closes[pre] / max(closes[pre - 251:pre + 1]) - 1, places=4)
        self.assertEqual(w["above20"], closes[pre] >= statistics.mean(closes[pre - 19:pre + 1]))
        prev = [i for i, c in enumerate(cs) if wb.monday_of(c["day"]).isoformat() == ws[2]["week"]]
        self.assertAlmostEqual(w["last"], closes[pre] / closes[prev[0] - 1] - 1, places=4)
        self.assertEqual(w["vix_pre"], 20.0)
        self.assertTrue(all(x["complete"] for x in ws))
        lab = wb.labels(w)
        self.assertEqual(set(lab), set(wb.KEYS))
        self.assertEqual(wb.bucket(0.12, wb.VOLS), "波动 12–18%")
        self.assertEqual(wb.bucket(-0.03, wb.LAST), "上周跌 1–3%")
        self.assertEqual(wb.labels({**w, "vix_pre": None, "last": None}).keys() & {"vix", "last"}, set())

    def test_size_can_be_learnt_and_direction_cannot(self):
        from hero import weekbook as wb
        cs = self.cards()
        ws = wb.weeks(cs, {c["day"]: 20.0 for c in cs})
        book = wb.Book(ws)
        sc = book and wb.score(book)
        self.assertTrue(sc["big"]["pass"])                             # wild weeks follow wild weeks
        self.assertTrue(sc["range"]["pass"])
        self.assertFalse(sc["up"]["pass"])                             # a coin toss stays a coin toss
        self.assertFalse(sc["vix_down"]["pass"])                       # a flat VIX never falls: nothing to learn
        r = book.read(book.labels[-1], len(ws))
        self.assertGreaterEqual(r["weeks"], wb.MIN_WEEKS)
        self.assertEqual(r["kept"][0], "vol")

    def test_a_run_reads_the_coming_week_and_writes_it_down_once(self):
        import tempfile
        from hero import weekbook as wb
        cs = self.cards()
        vix = {c["day"]: 18.0 for c in cs}
        last = date.fromisoformat(cs[-1]["day"])
        sat = last + timedelta(days=(5 - last.weekday()) % 7)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            got = wb.run(sat, cs, vix, out_dir=out)
            mon = (sat + timedelta(days=2)).isoformat()
            self.assertEqual(got["week"], mon)
            self.assertTrue((out / f"{mon}.md").exists())
            self.assertIn("这一周的标签", got["page"])
            self.assertIn("过线", got["page"])
            wb.run(sat, cs, vix, out_dir=out)
            reads = json.loads((out / "ledger.json").read_text())["reads"]
            self.assertEqual([x["week"] for x in reads], [mon])        # the second run does not write the week down again
            self.assertEqual(set(reads[0]["p"]), set(wb.OUTCOMES))
            self.assertEqual(set(reads[0]["p_vix"]), set(wb.OUTCOMES))   # the rival's read is written down with it
            self.assertIn("只看 VIX 的读数", got["page"])
            # an entry from before 12-26 has no rival's read: it is added before the week, never once the week runs
            old = {k: v for k, v in reads[0].items() if k != "p_vix"}
            (out / "ledger.json").write_text(json.dumps({"reads": [old]}))
            wb.run(sat + timedelta(days=2), cs, vix, out_dir=out)
            self.assertNotIn("p_vix", json.loads((out / "ledger.json").read_text())["reads"][0])
            wb.run(sat, cs, vix, out_dir=out)
            self.assertEqual(json.loads((out / "ledger.json").read_text())["reads"][0], reads[0])

    def test_the_rival_reads_the_weeks_with_the_closest_vix(self):
        from hero import weekbook as wb
        w = lambda v, big, done=True: {"vix_pre": v, "complete": done, "pc": 100.0, "c": 103.0 if big else 100.0}   # noqa: E731
        ws = [w(12, False)] * 60 + [w(40, True)] * 60 + [w(None, True), w(12, True, done=False)]
        self.assertAlmostEqual(wb.by_vix(ws, "big", 13.0, len(ws)), (0 + 10 * 0.5) / 70, places=4)
        self.assertAlmostEqual(wb.by_vix(ws, "big", 35.0, len(ws)), (60 + 10 * 0.5) / 70, places=4)
        self.assertAlmostEqual(wb.by_vix(ws, "big", 35.0, 60), 0.0)      # only the weeks before: none of the wild ones yet
        self.assertIsNone(wb.by_vix(ws, "big", None, len(ws)))
        self.assertIsNone(wb.by_vix(ws, "big", 20.0, 0))


# Feature tests kept in their own files (built in parallel on 11-23) run with this suite, so the pre-push hook sees them.
from tests.test_calendar_week import TestCalendarWeek  # noqa: E402,F401
from tests.test_horizonbook import Inputs, QuarterBook, WeekBook, Run  # noqa: E402,F401
from tests.test_scoreboard import AgainstGap, Tomorrow, Follow, PmDir, Network, Build, MainVs, Quiet, Sources  # noqa: E402,F401
from tests.test_broker_read import TestAuctions, TestActivities, TestHistoryLevelsQuotes, TestCorporateAndRun  # noqa: E402,F401
from tests.test_session import TestSessionClock  # noqa: E402,F401
