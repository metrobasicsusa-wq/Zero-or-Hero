"""Should the main account keep its option sleeve, and should the weekly search keep switching its settings by itself?
(daily experiment 23, 12-26; notes/experiments.md 待做 34. The reading was committed there before this file fetched
anything.)

This part only fetches. It replays all 487 option settings of the weekly search (hero/research_evolve_options.py,
`simulate` unchanged: fills at the close, 2% of the premium each way, a fixed $100k, the live stock settings) on two
pools of symbols and stores every day's option profit and every trade, so that the questions can be asked offline:

  as_run  the twenty symbols the main account trades, with the split list the search used until 12-26 (NVDA and AVGO
          only): this morning's own numbers again, to show the pipeline is the same
  main    the same twenty with every split known (the five sector ETFs of 2025-12-05 were missing)
  second  SPY (the gate, and a candidate like any other), nine ETFs outside the main pool, and the ten stocks outside
          it with the largest average dollar volume over the 63 sessions before the replay starts, among the names we
          have report dates for (picked by code from what was known then, not by hand)

It prints counts only, never a profit, so that running it shows nothing of the answer.

Run (GitHub Actions, research.yml study option_sleeve; needs the Alpaca keys): python -m hero.research_option_sleeve
"""

from __future__ import annotations

import gzip
import itertools
import json
import statistics
import sys
from datetime import date
from pathlib import Path

from hero import backtest
from hero import research_evolve_options as reo

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "research" / "2026-12-27-option-sleeve-data.json.gz"
SECOND_ETFS = ["XLP", "XLU", "XLB", "XLC", "SMH", "IGV", "XBI", "KRE", "EEM"]
N_STOCKS, VOLUME_DAYS = 10, 63
REASONS = ["take_profit", "stop_loss", "exit_dte", "earnings", "expiry"]
END = "2026-12-24"            # the last session the reading was written for


def busiest(bars: dict[str, list[dict]], before: str, exclude: set[str], n: int = N_STOCKS, days: int = VOLUME_DAYS,
            warmup: int = 210) -> list[str]:
    """The n symbols with the largest average close x volume over the `days` sessions before `before`; a symbol needs
    `warmup` sessions of history by then (the replay needs them too)."""
    out = []
    for s, bs in bars.items():
        if s in exclude:
            continue
        old = [b for b in bs if b["t"][:10] < before]
        if len(old) < warmup:
            continue
        out.append((statistics.mean(float(b["c"]) * float(b["v"]) for b in old[-days:]), s))
    return [s for _, s in sorted(out, reverse=True)[:n]]


def pack(res: dict, days: list[str], unds: list[str]) -> dict:
    """One replayed setting, small: the day's option profit in cents and the trades as rows
    [in, out, symbol, call, strike, contracts, entry, exit, profit, reason, delta, stale] (in / out index into `days`;
    stale = sessions since the contract last traded when it was sold)."""
    di, ui = {d: i for i, d in enumerate(days)}, {u: i for i, u in enumerate(unds)}
    return {"pnl": [round(x * 100) for x in res["pnl"]],
            "trades": [[di[x["in"]], di[x["out"]], ui[x["und"]], int(x["call"]), x["strike"], x["qty"], x["entry"], x["exit"],
                        x["pnl"], REASONS.index(x["reason"]), x["delta"], x["stale"]] for x in res["trades"]],
            "open": len(res["open"]), "skips": res["skips"]}


def settings(cfg: dict) -> list[dict]:
    """The live setting first, then the 486 of the weekly grid, in the grid's order."""
    live = {**cfg["options"], "dte": (cfg["options"]["min_dte"], cfg["options"]["max_dte"])}
    top = cfg["options"]["max_positions"]
    return [live] + [dict(zip(reo.GRID, c), max_positions=top) for c in itertools.product(*reo.GRID.values())]


def replay(client, cfg: dict, universe: list[str], chains: reo.Chains, reports: dict, splits: dict[str, list[str]]) -> dict:
    adj_bars = client.daily_bars(universe, reo.HISTORY_START, adjustment="all")
    raw_bars = client.daily_bars(universe, reo.HISTORY_START, adjustment="raw")
    regime = cfg["regime_symbol"]
    cut = lambda bs: {s: [b for b in xs if b["t"][:10] <= END] for s, xs in bs.items()}   # noqa: E731
    days, adj = backtest.align(cut(adj_bars), regime)
    _, raw = backtest.align(cut(raw_bars), regime)
    adj = {s: xs for s, xs in adj.items() if s in raw}
    n = len(days)
    start = max(next(i for i, d in enumerate(days) if d >= reo.OPTIONS_START), 210)
    stock = reo.stock_returns(adj, cfg["stocks"], cfg, start, n)
    unds, sets = sorted(adj), []
    for i, opt in enumerate(settings(cfg)):
        res = reo.simulate(opt, cfg, days, adj, raw, chains, reports, start, n, stock=stock, splits=splits)
        sets.append({"params": {k: opt[k] for k in reo.GRID}, **pack(res, days, unds)})
        if i % 50 == 0:
            print(f"  {i + 1} settings, {len(res['trades'])} trades in this one, {len(chains.data)} chains", flush=True)
    chains.save()
    return {"universe": universe, "symbols": unds, "splits": {s: d for s, d in splits.items() if s in unds}, "days": days, "start": start, "stock": [round(x, 8) for x in stock],
            "raw": {s: [round(x, 4) for x in raw[s][start:]] for s in unds}, "sets": sets}


def main() -> int:
    from hero import broker_read
    from hero.alpaca import Alpaca
    from hero.research_event_turn import Pace
    cfg = json.loads((ROOT / "config" / "strategy.json").read_text())
    client = Alpaca()
    pace = Pace(client)
    reports = reo.report_calendar()
    chains = reo.Chains(client, pace=pace)
    known = reo.split_days()
    as_run = replay(client, cfg, list(cfg["universe"]), chains, reports, reo.SPLITS)
    first = replay(client, cfg, list(cfg["universe"]), chains, reports, known)
    begin = first["days"][first["start"]]
    names = sorted({e["symbol"] for e in json.loads(reo.EVENTS.read_text())["events"]})
    stocks = busiest(client.daily_bars(names, reo.HISTORY_START, adjustment="raw"), begin, set(cfg["universe"]))
    pool = [cfg["regime_symbol"], *SECOND_ETFS, *stocks]
    found = broker_read.splits(broker_read.corporate(client, pool, reo.HISTORY_START, END))
    second = replay(client, cfg, pool, chains, reports,
                    {s: sorted({x["day"] for x in found if x["symbol"] == s} | set(known.get(s, []))) for s in pool})
    rep = {"generated": date.today().isoformat(), "end": END, "prices_to": chains.newest(), "chains": len(chains.data),
           "failed": chains.failed, "options": cfg["options"], "stocks": cfg["stocks"],
           "reasons": REASONS, "pools": {"as_run": as_run, "main": first, "second": second}}
    with gzip.open(DATA, "wt", compresslevel=9) as f:
        json.dump(rep, f, separators=(",", ":"))
    print("second pool:", " ".join(second["universe"]), "| splits", {s: d for s, d in second["splits"].items() if d})
    print("days", begin, "to", first["days"][-1], "| settings", len(first["sets"]), len(second["sets"]),
          "| bytes", DATA.stat().st_size, "| option prices to", chains.newest(), "| chains", len(chains.data), "failed", chains.failed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
