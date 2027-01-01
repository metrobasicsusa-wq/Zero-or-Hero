"""CLI: python -m hero {run,status,evolve,backtest}"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

from hero import backtest, dashboard, earnings, evolve, fresh, macro, market, patrol, review, universe
from hero.alpaca import Alpaca, AlpacaError
from hero.engine import Engine
from hero.journal import Journal
from hero.strategies import options as opt

ROOT = Path(__file__).resolve().parent.parent
CFG_PATH = ROOT / "config" / "strategy.json"
JOURNAL = ROOT / "journal"
EARNINGS = ROOT / "data" / "earnings.json"
MARKET = ROOT / "data" / "market.json"
UNIVERSE = ROOT / "data" / "universe.json"


def apply_dynamic_universe(cfg: dict) -> dict:
    """Swap in this month's dynamic universe; keep the static list if the file is missing."""
    dyn = cfg.get("dynamic_universe")
    data = universe.load(UNIVERSE) if dyn else None
    if data and data["size"] == dyn["size"]:
        cfg = {**cfg, "universe": universe.symbols(data), "universe_month": data["month"]}
    return cfg
EVOLVE_HISTORY_DAYS = 3 * 365


def et_today() -> str:
    return datetime.now(ZoneInfo("America/New_York")).date().isoformat()


def main() -> None:
    ap = argparse.ArgumentParser(prog="hero")
    ap.add_argument("--config", default=str(CFG_PATH), help="strategy config (one per experiment)")
    ap.add_argument("--journal", default=str(JOURNAL), help="journal directory (one per experiment)")
    ap.add_argument("--exchange", default=str(ROOT / "exchange" / "claude"), help="where daily exchange files go")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="one trading cycle")
    r.add_argument("--dry-run", action="store_true", help="log orders without sending them")
    r.add_argument("--force", action="store_true", help="run even if the market is closed")
    sub.add_parser("status", help="account and positions")
    sub.add_parser("evolve", help="search parameters and maybe adopt a new generation")
    sub.add_parser("backtest", help="backtest the current config")
    d = sub.add_parser("dashboard", help="render the monitoring page from the journal")
    d.add_argument("--out", default=str(ROOT / "site" / "index.html"))
    rv = sub.add_parser("review", help="print the post-market fact sheet for a day")
    rv.add_argument("--date", default=et_today())
    rv.add_argument("--write", action="store_true", help="save to journal/reviews/DATE.md instead of printing facts")
    sub.add_parser("patrol", help="health checks; prints problems, one per line")
    sub.add_parser("snapshot", help="refresh account/positions/orders snapshot and today's fills from the broker")
    e = sub.add_parser("earnings", help="refresh the earnings calendar (at most one API call per ET day)")
    e.add_argument("--configs", nargs="+", default=[str(CFG_PATH), str(ROOT / "config" / "s500.json")])
    u = sub.add_parser("universe", help="rebuild the monthly dynamic universe (once per ET month)")
    u.add_argument("--size", type=int, default=100)
    m = sub.add_parser("market", help="refresh yields and oil (Alpha Vantage) and news sentiment (Alpaca), once per ET day")
    m.add_argument("--configs", nargs="+", default=[str(CFG_PATH), str(ROOT / "config" / "s500.json")])
    args = ap.parse_args()

    cfg_path, jdir = Path(args.config), Path(args.journal)
    cfg = apply_dynamic_universe(json.loads(cfg_path.read_text()))
    journal = Journal(jdir)
    if args.cmd == "dashboard":
        dashboard.write(jdir, cfg, Path(args.out))
        return
    if args.cmd == "review":
        if not args.write:
            print(review.facts(jdir, cfg, args.date) or f"NO_TRADING_DAY {args.date}")
            return
        text = review.report(jdir, cfg, args.date)
        if text is None:
            print(f"NO_TRADING_DAY {args.date}")
            return
        out = jdir / "reviews" / f"{args.date}.md"
        out.parent.mkdir(exist_ok=True)
        out.write_text(text)
        exchange = Path(args.exchange) / f"{args.date}.json"
        exchange.parent.mkdir(parents=True, exist_ok=True)
        exchange.write_text(json.dumps(review.export(jdir, cfg, args.date), indent=2, ensure_ascii=False) + "\n")
        print(out)
        print("FINAL" if review.is_final(jdir, args.date) else "PRELIMINARY")
        return
    if args.cmd in ("earnings", "market"):
        import os
        symbols = set().union(*(json.loads(Path(c).read_text())["universe"] for c in args.configs),
                              universe.symbols(universe.load(UNIVERSE)))
        now = datetime.now(ZoneInfo("America/New_York"))
        if args.cmd == "earnings":
            print(earnings.refresh(EARNINGS, symbols, os.environ["ALPHAVANTAGE_API_KEY"], now))
        else:
            news_client = Alpaca() if os.getenv("ALPACA_API_KEY") or os.getenv("APCA_API_KEY_ID") else None
            print(market.refresh(MARKET, symbols, os.environ["ALPHAVANTAGE_API_KEY"], now, news_client))
        return
    client = Alpaca()
    if args.cmd == "universe":
        print(universe.refresh(UNIVERSE, client, args.size, datetime.now(ZoneInfo("America/New_York"))))
        return

    if args.cmd == "patrol":
        for problem in patrol.check(patrol.load(jdir), bool(client.clock().get("is_open"))):
            print(problem)
        return

    if args.cmd in ("run", "snapshot"):
        if args.cmd == "run":
            cal = earnings.load(EARNINGS)
            print(json.dumps(Engine(client, cfg, journal, args.dry_run, earnings=cal).run(force=args.force)))
        # 10-06 17:40: after the cycle had traded, a 429 on open orders (four tries) failed this step, so the
        # second account's cycle and the journal commit after it were skipped. A snapshot is a record: on a
        # broker error keep the last one, say so in the journal, and let the run go on.
        try:
            positions = client.positions()
            try:
                # The broker's after-close mark on an option is sometimes impossible (10-15, 10-20, 10-27);
                # keep it, and record next to it the price a decision would use (see opt.fair_mark).
                marks = opt.fair_marks(client, positions)
                for p in positions:
                    if p["symbol"] in marks:
                        p["fair_price"], p["mark_source"] = round(marks[p["symbol"]][0], 4), marks[p["symbol"]][1]
            except AlpacaError as e:
                journal.event("option_mark", why=f"期权报价取不到（{str(e)[:80]}），快照只有券商估值")
            journal.snapshot({"account": client.account(), "positions": positions,
                              "open_orders": client.open_orders(),
                              "benchmark": review.benchmark_quote(client, cfg["regime_symbol"])})
            print(f"fills: {journal.record_fills(client.fill_activities(et_today()))} new")
        except AlpacaError as e:
            journal.event("alert_error", source="snapshot", error=str(e)[:200])
            print(f"snapshot skipped: {str(e)[:200]}")
    elif args.cmd == "status":
        a = client.account()
        print(f"equity {a['equity']}  cash {a['cash']}  buying power {a['buying_power']}")
        for p in client.positions():
            print(f"{p['symbol']:<24}{p['qty']:>8}  mv {p['market_value']:>12}  pl {float(p['unrealized_plpc']):+.1%}")
    else:
        start = (date.today() - timedelta(days=EVOLVE_HISTORY_DAYS)).isoformat()
        macro_syms = [s for s in macro.SYMBOLS.values() if s not in cfg["universe"]]
        bars = client.daily_bars(cfg["universe"] + macro_syms, start)
        _, aligned = backtest.align(bars, cfg["regime_symbol"])
        closes = {s: xs for s, xs in aligned.items() if s in cfg["universe"]}
        macro_closes = {s: aligned[s] for s in macro.SYMBOLS.values() if s in aligned} or None
        if args.cmd == "backtest":
            n = min(len(xs) for xs in closes.values())
            print(json.dumps(evolve.evaluate(closes, cfg["stocks"], cfg, n, macro_closes), indent=2))
        else:
            # align() carries a name's last price forward, so the day that counts is the oldest "newest day" in the pool
            newest = min((bars[s][-1]["t"][:10] if bars.get(s) else "" for s in cfg["universe"]), default="")
            now = datetime.now(ZoneInfo("America/New_York"))
            old = not fresh.usable(newest, now)
            new, report = evolve.evolve(cfg, closes, journal.equity_curve(), date.today(), macro_closes, old_data=old)
            report += (f"- data to {newest or 'nowhere (a name came back empty)'}"
                       + (f", {fresh.behind(newest, now)} sessions behind: nothing is switched, live or shadow\n" if old else "\n"))
            if cfg["options"].get("enabled") or cfg["options"].get("paused_since"):   # paused: the search goes on as the paper record
                # 11-02: the options sleeve searches its own six knobs on real option bars (research_evolve_options),
                # under the same gate. The stock decision above is saved whatever happens here.
                try:
                    from hero import research_evolve_options as reo
                    from hero.research_event_turn import Pace
                    from hero.research_ideas import save as save_research
                    rep = reo.run(client, new, pace=Pace(client))
                    new, opt_report = evolve.evolve_options(new, rep, old_data=old)
                    save_research("evolve-options", rep, reo.markdown(rep))
                except Exception as e:
                    opt_report = f"- options: search failed ({type(e).__name__}: {str(e)[:160]}); options unchanged\n"
                report += opt_report
            # one generation per week, whether stocks, options or both changed
            new["generation"] = cfg["generation"] + ((new["stocks"], new["options"]) != (cfg["stocks"], cfg["options"]))
            report += evolve.briefing_accuracy(ROOT / "macro" / "briefings" / "scores.csv")
            evolve.save(new, report, cfg_path, jdir / "evolution.md")
            print(report)


if __name__ == "__main__":
    main()
