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

The second part asks the questions on that file, offline (nothing fetched, the same bytes every run):

  jia   keep the sleeve? Second pool only. The 18 settings with delta 0.7, 60-120 days, 5%: how many made money
        (sum of the daily option changes > 0, what is still held marked at the last day), and for the setting the
        account runs now (CHOSEN): both halves of the daily series, and the closed trades without the best three.
  yi    keep the automatic switch? Both pools. From the first Saturday with 252 sessions of the replay behind it,
        every Saturday scores the 486 grid settings the way research_evolve_options.run does on the sessions before
        that Saturday and switches when its gate says so, starting from October's setting (ORIGINAL); a switch
        counts from the next session's option change. Against it: each of the 487 settings held over the same days.
  described only: each trade against the same exposure in shares, halves, the 18 settings one by one, entries
        skipped because one contract cost more than the budget, what the 12-26 fixes did to the two scores, and
        exits priced under intrinsic value repriced at it.

stock[i] (close of day start + i to the next close) belongs with pnl[i + 1] (the option book up to that next close).
The lines (KEEP_WINS, STOP_WINS, DROP, WARM, EDGE, BEATEN) are the reading in notes/experiments.md, 待做 34.
Record only: no order, no config, no trading code.

     python3 -m hero.research_option_sleeve --analyze    write research/2026-12-27-option-sleeve.{json,md}
     python3 -m hero.research_option_sleeve --check      recompute and compare with the two files, write nothing
     python3 -m hero.research_option_sleeve --selftest   made-up data
"""

from __future__ import annotations

import bisect
import gzip
import itertools
import json
import math
import statistics
import sys
from datetime import date, timedelta
from pathlib import Path

from hero import backtest, robust
from hero import research_evolve_options as reo
from hero.indicators import sharpe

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


# ---------------------------------------------------------------- the questions, offline (--analyze / --check / --selftest)
PAGE = ROOT / "research" / "2026-12-27-option-sleeve"
BEFORE = ROOT / "research" / "2026-12-26-evolve-options.json"   # the search as it ran on the morning of 12-26, before the fixes
CENTS = 100 * reo.EQUITY          # a day's option change in cents -> a return on the fixed $100k
CHOSEN = {"target_delta": 0.7, "dte": [60, 120], "take_profit": 0.6, "stop_loss": -0.6, "exit_dte": 7, "allocation": 0.05}    # config, since 12-26
PREVIOUS = {"target_delta": 0.7, "dte": [60, 120], "take_profit": 1.0, "stop_loss": -0.3, "exit_dte": 14, "allocation": 0.05}  # config, 11-21 to 12-26
ORIGINAL = {"target_delta": 0.5, "dte": [30, 60], "take_profit": 0.6, "stop_loss": -0.4, "exit_dte": 7, "allocation": 0.10}    # config in October
FAMILY = {"target_delta": 0.7, "dte": [60, 120], "allocation": 0.05}   # jia's 18 settings
KEEP_WINS, STOP_WINS, DROP = 12, 6, 3     # jia: keep from 12 of 18 in profit, stop at 6 or fewer; without the best 3 trades
WARM = 252                                # yi: sessions of the replay behind the first Saturday
EDGE, BEATEN = 0.10, 0.6                  # yi: Sharpe above the median of the settings held, share of them beaten
EXPIRY = REASONS.index("expiry")
T_IN, T_OUT, T_SYM, T_CALL, T_STRIKE, T_QTY, T_ENTRY, T_EXIT, T_PROFIT, T_REASON, T_DELTA, T_STALE = range(12)   # a trade row (pack)


def key(p: dict) -> tuple:
    return tuple(tuple(p[k]) if k == "dte" else p[k] for k in reo.GRID)


def find(sets: list[dict], want: dict) -> int:
    """The grid row (never row 0, the live setting replayed once more) with these parameters."""
    return next(i for i in range(1, len(sets)) if key(sets[i]["params"]) == key(want))


def in_family(p: dict) -> bool:
    return key({**p, **FAMILY}) == key(p)


def combined(stock: list[float], pnl: list[int]) -> list[float]:
    """Stock plus options, day by day: stock[i] with pnl[i + 1] (research_evolve_options.simulate, since 12-26)."""
    return [s + o / CENTS for s, o in zip(stock, pnl[1:])]


def halves(xs: list) -> tuple:
    """The series cut in the middle; with an odd number of days the middle one goes to the second half."""
    m = len(xs) // 2
    return sum(xs[:m]), sum(xs[m:])


def without_best(profits: list[float], k: int = DROP) -> float | None:
    """The sum without the k largest; None when there are no more than k trades (nothing is left to judge)."""
    return sum(sorted(profits)[:-k]) if len(profits) > k else None


def judge_keep(wins: int, total: float, first: float, second: float, trimmed: float | None) -> str:
    """jia. "keep": at least KEEP_WINS settings in profit and the chosen one in profit in both halves and without its
    best trades. "stop": at most STOP_WINS in profit, or the chosen one not in profit. Otherwise "unclear"."""
    if wins <= STOP_WINS or total <= 0:
        return "stop"
    if wins >= KEEP_WINS and first > 0 and second > 0 and trimmed is not None and trimmed > 0:
        return "keep"
    return "unclear"


def intrinsic_gain(pool: dict, t: list, stale_only: bool = False) -> float:
    """What a sale under intrinsic value would have brought more, sold at intrinsic value instead (still less the 2%).
    Nothing for a settlement, or when the price was not under it."""
    if t[T_REASON] == EXPIRY or (stale_only and t[T_STALE] < 1):
        return 0.0
    spot = pool["raw"][pool["symbols"][t[T_SYM]]][t[T_OUT] - pool["start"]]
    worth = max(spot - t[T_STRIKE], 0.0) if t[T_CALL] else max(t[T_STRIKE] - spot, 0.0)
    return (worth - t[T_EXIT]) * (1 - reo.SLIP) * 100 * t[T_QTY] if t[T_EXIT] < worth else 0.0


def set_row(pool: dict, i: int) -> dict:
    s = pool["sets"][i]
    total, (a, b) = sum(s["pnl"]) / 100, halves(s["pnl"])
    profits = [t[T_PROFIT] for t in s["trades"]]
    gains = [intrinsic_gain(pool, t) for t in s["trades"]]
    stale = [intrinsic_gain(pool, t, True) for t in s["trades"]]
    best = sum(sorted(profits)[-DROP:])
    return {"set": i, "params": s["params"], "total": total, "first": a / 100, "second": b / 100, "trades": len(profits),
            "won": sum(x > 0 for x in profits), "closed": sum(profits), "trimmed": without_best(profits),
            "trimmed_marked": total - best if len(profits) > DROP else None, "open": s["open"],
            "under": sum(g > 0 for g in gains), "under_stale": sum(g > 0 for g in stale),
            "total_intrinsic": total + sum(gains), "total_intrinsic_stale": total + sum(stale), "skips": s["skips"]}


def keep_question(pool: dict) -> dict:
    sets = pool["sets"]
    rows = [set_row(pool, i) for i in range(1, len(sets)) if in_family(sets[i]["params"])]
    me = next(r for r in rows if r["set"] == find(sets, CHOSEN))
    wins = sum(r["total"] > 0 for r in rows)
    return {"rows": rows, "wins": wins, "chosen": me["set"], "half_from": pool["days"][pool["start"] + len(sets[0]["pnl"]) // 2],
            "both_halves": sum(r["first"] > 0 and r["second"] > 0 for r in rows),
            "wins_intrinsic": sum(r["total_intrinsic"] > 0 for r in rows), "wins_intrinsic_stale": sum(r["total_intrinsic_stale"] > 0 for r in rows),
            "verdict": judge_keep(wins, me["total"], me["first"], me["second"], me["trimmed"])}


def saturdays(days: list[str], start: int, warm: int = WARM) -> list[tuple[str, int]]:
    """(Saturday, n) for every Saturday from the first with `warm` sessions of the replay behind it (n - start >= warm)
    to the one after the last session; n = the sessions before that Saturday, all it can see."""
    out, d, last = [], date.fromisoformat(days[start]), date.fromisoformat(days[-1])
    d += timedelta(days=(5 - d.weekday()) % 7)
    while True:
        n = bisect.bisect_left(days, d.isoformat())
        if n - start >= warm:
            out.append((d.isoformat(), n))
        if d > last:
            return out
        d += timedelta(days=7)


def scores(start: int, comb: list[list[float]], outs: list[list[int]], n: int) -> list[tuple[float, int]]:
    """(score, validation trades) of every setting as research_evolve_options.run would have it with the first n
    sessions: the replay stops a day short (it needs the next close), so n - 2 - start combined days, the first
    `split - start` of them training; a trade counts for validation when it left on days[split] .. days[n - 2]."""
    split = start + int((n - start) * reo.TRAIN_FRACTION)
    k, m = split - start, n - 2 - start
    return [(min(sharpe(c[:k]), sharpe(c[k:m])), bisect.bisect_right(o, n - 2) - bisect.bisect_left(o, split)) for c, o in zip(comb, outs)]


def choose(cur: float, scored: list[tuple[float, int]], days: list[str]) -> tuple[int, bool]:
    """(the best grid setting, switch to it?): research_evolve_options.run's pick (only among those with enough
    validation trades when there are any; row 0 is not a candidate) and its gate, prices taken as fresh."""
    grid = range(1, len(scored))
    qual = [i for i in grid if scored[i][1] >= reo.MIN_VAL_TRADES]
    best = max(qual or grid, key=lambda i: scored[i][0])
    return best, reo.decide({"score": cur}, {"score": scored[best][0]}, bool(qual), days[-1], days)[0]


def walk(pool: dict, origin: int, warm: int = WARM) -> tuple[list[dict], list[int]]:
    """The rule, Saturday by Saturday. Returns the weeks and, for every day of the option series, the setting whose
    book counts that day: a switch decided with n sessions seen counts from pnl[n - start], the next session."""
    sets, start, days = pool["sets"], pool["start"], pool["days"]
    comb = [combined(pool["stock"], s["pnl"]) for s in sets]
    outs = [sorted(t[T_OUT] for t in s["trades"]) for s in sets]
    owner, cur, weeks = [origin] * len(sets[0]["pnl"]), origin, []
    for sat, n in saturdays(days, start, warm):
        sc = scores(start, comb, outs, n)
        best, switch = choose(sc[cur][0], sc, days)
        weeks.append({"saturday": sat, "n": n, "seen_to": days[n - 1], "val_from": days[start + int((n - start) * reo.TRAIN_FRACTION)],
                      "held": cur, "held_score": sc[cur][0], "best": best, "best_score": sc[best][0], "best_val_trades": sc[best][1],
                      "enough_trades": sum(x[1] >= reo.MIN_VAL_TRADES for x in sc[1:]), "switch": switch,
                      "counts_from": days[n] if switch and n < len(days) else None})
        if switch:
            cur = best
            owner[n - start:] = [cur] * len(owner[n - start:])
    return weeks, owner


def compare(pool: dict, weeks: list[dict], owner: list[int]) -> dict:
    """The rule's path against every setting held, on the days from the first Saturday's next session on."""
    sets, stock, start = pool["sets"], pool["stock"], pool["start"]
    j0, m = weeks[0]["n"] - start, len(owner)
    span = range(j0, m)
    rule = sharpe([stock[j - 1] + sets[owner[j]]["pnl"][j] / CENTS for j in span])
    held = [sharpe([stock[j - 1] + s["pnl"][j] / CENTS for j in span]) for s in sets]
    money = [sum(s["pnl"][j] for j in span) / 100 for s in sets]
    alone = sharpe([stock[j - 1] for j in span])
    med, beaten = statistics.median(held), sum(rule > h for h in held) / len(held)
    return {"from": pool["days"][start + j0], "to": pool["days"][start + m - 1], "days": len(span), "rule": rule, "median": med,
            "edge": rule - med, "beaten": beaten, "pass": rule - med >= EDGE and beaten >= BEATEN,
            "best": max(held), "worst": min(held), "stock_only": alone, "above_stock_only": sum(h > alone for h in held),
            "rule_money": sum(sets[owner[j]]["pnl"][j] for j in span) / 100, "median_money": statistics.median(money),
            "money_made": sum(x > 0 for x in money), "settings": len(held), "beaten_n": sum(rule > h for h in held),
            "held": held, "switches": sum(w["switch"] for w in weeks), "weeks": len(weeks)}


def switch_question(pool: dict) -> dict:
    sets = pool["sets"]
    weeks, owner = walk(pool, find(sets, ORIGINAL))
    res = compare(pool, weeks, owner)
    held = res.pop("held")
    ends = weeks[-1]["best"] if weeks[-1]["switch"] else weeks[-1]["held"]
    seen = sorted({w[k] for w in weeks for k in ("held", "best")})
    return {**res, "original": held[find(sets, ORIGINAL)], "chosen": held[find(sets, CHOSEN)], "previous": held[find(sets, PREVIOUS)],
            "ends_on": ends, "ends_on_chosen": ends == find(sets, CHOSEN), "first_saturday": weeks[0]["saturday"],
            "first_saturday_other_count": saturdays(pool["days"], pool["start"], WARM + 2)[0][0],
            "named": [{"set": i, "params": sets[i]["params"]} for i in seen], "log": weeks}


def judge_switch(passes: list[bool]) -> str:
    """yi: "useful" only when every pool passes."""
    return "useful" if passes and all(passes) else "not"


def mean_se(xs: list[float]) -> dict:
    n = len(xs)
    return {"n": n, "mean": statistics.mean(xs) if n else None, "se": statistics.stdev(xs) / math.sqrt(n) if n > 1 else None}


def versus_shares(pool: dict, s: dict) -> dict:
    """Every closed trade against delta x 100 x contracts shares over the same two closes (for a put: short them).
    Raw closes: a trade never spans a split here, a dividend is not counted for the shares."""
    start, rows = pool["start"], []
    for t in s["trades"]:
        px = pool["raw"][pool["symbols"][t[T_SYM]]]
        move = px[t[T_OUT] - start] - px[t[T_IN] - start]
        rows.append((t[T_CALL], t[T_PROFIT], (1 if t[T_CALL] else -1) * t[T_DELTA] * 100 * t[T_QTY] * move))
    out = {}
    for name, pick in (("all", rows), ("calls", [r for r in rows if r[0]]), ("puts", [r for r in rows if not r[0]])):
        gap = [o - e for _, o, e in pick]
        out[name] = {**mean_se(gap), "option": statistics.mean(o for _, o, _ in pick) if pick else None,
                     "shares": statistics.mean(e for _, _, e in pick) if pick else None, "better": sum(g > 0 for g in gap)}
    return out


def per_dollar(pool: dict, s: dict) -> list[tuple[str, float]]:
    """(exit day, return per $1 paid) for hero.robust."""
    return [(pool["days"][t[T_OUT]], t[T_PROFIT] / (t[T_ENTRY] * (1 + reo.SLIP) * 100 * t[T_QTY])) for t in s["trades"]]


def search_score(pool: dict, s: dict, aligned: bool = True) -> dict:
    """The weekly search's score on the whole replay; aligned=False adds stock[i] to pnl[i], as it did until 12-26."""
    start, n = pool["start"], len(pool["days"])
    k = int((n - start) * reo.TRAIN_FRACTION)
    c = combined(pool["stock"], s["pnl"]) if aligned else [a + b / CENTS for a, b in zip(pool["stock"], s["pnl"])]
    return {"train": sharpe(c[:k]), "val": sharpe(c[k:]), "score": min(sharpe(c[:k]), sharpe(c[k:]))}


def corr(a: list[float], b: list[float]) -> float:
    ma, mb = statistics.mean(a), statistics.mean(b)
    va, vb = sum((x - ma) ** 2 for x in a), sum((y - mb) ** 2 for y in b)
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb) if va and vb else 0.0


def same_day(pool: dict, s: dict) -> dict:
    """Which option day moves with stock[i]: the next one (right) or the same index (a day early)."""
    st, o = pool["stock"], s["pnl"]
    return {"next": corr(st[:-1], o[1:]), "same_index": corr(st[:-1], o[:-1]), "two_on": corr(st[:-2], o[2:])}


def fixes(pools: dict, before: dict | None) -> list[dict]:
    """The two settings' scores as the fixes come in, one at a time where the file lets them be told apart."""
    out = []
    for name, want in (("previous", PREVIOUS), ("chosen", CHOSEN)):
        old = next((r for r in (before or {}).get("results", [])[1:] if key(r["params"]) == key(want)), None)
        row = {"set": name, "params": want, "before": {k: old[k] for k in ("train", "val", "score")} if old else None}
        for step, pool, aligned in (("as_run_unaligned", "as_run", False), ("main_unaligned", "main", False), ("main_aligned", "main", True)):
            row[step] = search_score(pools[pool], pools[pool]["sets"][find(pools[pool]["sets"], want)], aligned)
        out.append(row)
    return out


def spread(gaps: list[dict], side: str) -> dict:
    """Per-setting mean gaps put side by side (the settings share most of their trades: not independent)."""
    xs = [g[side] for g in gaps if g[side]["n"]]
    means = sorted(x["mean"] for x in xs)
    return {"sets": len(xs), "trades": sum(x["n"] for x in xs), "low": means[0] if xs else None,
            "median": statistics.median(means) if xs else None, "high": means[-1] if xs else None, "option_better": sum(m > 0 for m in means)}


def describe(pool: dict) -> dict:
    sets = pool["sets"]
    grid, me = sets[1:], sets[find(sets, CHOSEN)]
    fam = [s for s in grid if in_family(s["params"])]
    every = [t for s in grid for t in s["trades"]]
    near = [abs(t[T_DELTA] - s["params"]["target_delta"]) <= 0.05 for s in grid for t in s["trades"]]
    gaps = [versus_shares(pool, s) for s in grid]
    fam_gaps = [versus_shares(pool, s) for s in fam]
    money = [sum(s["pnl"]) / 100 for s in grid]
    fixed = [m + sum(intrinsic_gain(pool, t) for t in s["trades"]) for m, s in zip(money, grid)]
    return {"versus_shares": versus_shares(pool, me),
            "versus_shares_family": {side: spread(fam_gaps, side) for side in ("all", "calls", "puts")},
            "versus_shares_grid": {side: spread(gaps, side) for side in ("all", "calls", "puts")},
            "skips": me["skips"], "family_over_budget": sorted(s["skips"].get("over_budget", 0) for s in fam),
            "robust": robust.summary(per_dollar(pool, me), pool["days"][-1]), "same_day": same_day(pool, me),
            "grid_trades": len(every), "under_intrinsic": sum(intrinsic_gain(pool, t) > 0 for t in every),
            "under_intrinsic_stale": sum(intrinsic_gain(pool, t, True) > 0 for t in every),
            "stale_5": sum(t[T_STALE] >= reo.STALE for t in every), "delta_near": sum(near) / len(near) if near else None,
            "grid_made_money": sum(m > 0 for m in money), "grid_median": statistics.median(money),
            "grid_made_money_intrinsic": sum(m > 0 for m in fixed), "grid_median_intrinsic": statistics.median(fixed)}


def load() -> dict:
    with gzip.open(DATA, "rt") as f:
        return json.load(f)


def analyze(data: dict, before: dict | None) -> dict:
    pools = data["pools"]
    for name, pool in pools.items():      # the file is what the reading says it is, or nothing is computed
        grid = [dict(zip(reo.GRID, c)) for c in itertools.product(*reo.GRID.values())]
        assert [key(s["params"]) for s in pool["sets"][1:]] == [key(g) for g in grid], f"{name}: not the grid's order"
        assert key(pool["sets"][0]["params"]) == key(CHOSEN), f"{name}: row 0 is not the setting chosen on 12-26"
        assert all(len(s["pnl"]) == len(pool["stock"]) == len(pool["days"]) - 1 - pool["start"] for s in pool["sets"]), name
        assert all(len(x) == len(pool["days"]) - pool["start"] for x in pool["raw"].values()), name
    assert key({**data["options"], "dte": [data["options"]["min_dte"], data["options"]["max_dte"]]}) == key(CHOSEN)
    first = pools["main"]
    jia = {name: keep_question(pools[name]) for name in ("second", "main")}
    yi = {name: switch_question(pools[name]) for name in ("main", "second")}
    return {"experiment": 23, "data": {"file": DATA.name, "fetched": data["generated"], "prices_to": data["prices_to"],
                                       "chains": data["chains"], "chains_failed": data["failed"], "days": [first["days"][first["start"]], first["days"][-1]],
                                       "last_option_day": first["days"][-2], "sessions": len(first["stock"]), "settings": len(first["sets"]),
                                       "universe": {name: pools[name]["universe"] for name in ("main", "second")}},
            "lines": {"keep_wins": KEEP_WINS, "stop_wins": STOP_WINS, "drop_best": DROP, "warm": WARM, "edge": EDGE, "beaten": BEATEN,
                      "min_improvement": reo.MIN_IMPROVEMENT, "min_val_trades": reo.MIN_VAL_TRADES, "train_fraction": reo.TRAIN_FRACTION},
            "chosen": CHOSEN, "previous": PREVIOUS, "original": ORIGINAL,
            "jia": {**jia, "verdict": jia["second"]["verdict"]},
            "yi": {**yi, "verdict": judge_switch([yi[name]["pass"] for name in ("main", "second")])},
            "described": {**{name: describe(pools[name]) for name in ("main", "second")}, "fixes": fixes(pools, before)}}


# ---------------------------------------------------------------- the page
WORD = {"keep": "留", "stop": "停", "unclear": "分不出来", "useful": "有用，照旧", "not": "不过"}
POOL = {"main": "主账户那批", "second": "第二批"}


def usd(x: float | None) -> str:
    return "—" if x is None else f"{'-' if x < 0 else '+'}${abs(x):,.0f}"


def sh(x: float | None) -> str:
    return "—" if x is None else f"{x:.2f}"


def knobs(p: dict) -> str:
    return f"{p['take_profit']:+.0%} / {p['stop_loss']:+.0%} / {p['exit_dte']} 天"


def label(p: dict) -> str:
    return f"delta {p['target_delta']}、{p['dte'][0]}–{p['dte'][1]} 天、{knobs(p)}、{p['allocation']:.0%}"


def pm(x: dict) -> str:
    """A mean with its standard error and its count: never the mean alone."""
    if not x["n"]:
        return "没有成交"
    return f"{usd(x['mean'])} ± {abs(x['se']):,.0f}（{x['n']} 笔）" if x["se"] is not None else f"{usd(x['mean'])}（{x['n']} 笔）"


def next_monday(day: str) -> str:
    d = date.fromisoformat(day) + timedelta(days=1)
    return (d + timedelta(days=(7 - d.weekday()) % 7)).isoformat()


def family_table(q: dict) -> list[str]:
    md = ["| 止盈 / 止损 / 剩几天平 | 合计 | 前半 | 后半 | 已平仓笔数（赚的） | 已平仓合计 | 去掉最好 3 笔 | 期末还拿着 | 低于内在价值卖的笔数 | 改按内在价值卖以后的合计 |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in q["rows"]:
        name = knobs(r["params"]) + ("（现在用的）" if r["set"] == q["chosen"] else "")
        b = "**" if r["set"] == q["chosen"] else ""
        md.append(f"| {b}{name}{b} | {b}{usd(r['total'])}{b} | {usd(r['first'])} | {usd(r['second'])} | {r['trades']}（{r['won']}） | {usd(r['closed'])} | "
                  f"{usd(r['trimmed'])} | {r['open']} 个仓 | {r['under']} | {usd(r['total_intrinsic'])} |")
    return md


def markdown(rep: dict) -> str:
    jia, yi, des, d, L = rep["jia"], rep["yi"], rep["described"], rep["data"], rep["lines"]
    js, jm = jia["second"], jia["main"]
    me = next(r for r in js["rows"] if r["set"] == js["chosen"])
    me_main = next(r for r in jm["rows"] if r["set"] == jm["chosen"])
    ym, ys = yi["main"], yi["second"]
    monday = next_monday(d["days"][1])
    passed = lambda y: "过了线" if y["pass"] else "没过线"                                             # noqa: E731
    line = lambda y: (f"规矩这条路的夏普 {sh(y['rule'])}，487 组不换的中位数 {sh(y['median'])}，差 {y['edge']:+.2f}，"       # noqa: E731
                      f"跑赢 {y['beaten']:.0%}")
    md = ["# 主账户那 5% 的期权该不该留；「高出 0.15 就自动换」要不要停（每日实验 23）", ""]

    # ---- the conclusion and where it goes, then the numbers behind each
    if jia["verdict"] == "keep":
        go_jia = "期权不动。"
    else:
        go_jia = (f"照事先写好的去向，主账户从周一（{monday[5:]}）起不再开新的期权仓（`options.enabled` 改成 false），手上的照现在的出场规矩走完；"
                  "每周六的搜索照跑、当演算；从停的那天起，演算平掉满 20 笔、合计赚、去掉最好 3 笔还赚才恢复。")
    go_yi = "这条规矩照旧，不动。" if yi["verdict"] == "useful" else "期权那一半也改成只搜、只报、不自动换（和 12-13 正股那一半同一条线）。"
    only = "只有" if js["wins"] <= L["stop_wins"] else "有"
    md += [f"**结论和去向。** 甲（那 5% 的期权留不留）：**{WORD[jia['verdict']]}**——{go_jia}"
           f"乙（「最好的一组高出 0.15 就自动换」要不要停）：**{WORD[yi['verdict']]}**——{go_yi}"
           "去向都是读法里事先写好的；这个脚本只算数，`config/` 和交易代码一个字没动。", "",
           f"**甲的数。** 在没看过的第二批标的上，delta 0.7、60–120 天、5% 的 18 组里{only} {js['wins']} 组两年下来是赚的"
           f"（线：至少 {L['keep_wins']} 组才算「留」，至多 {L['stop_wins']} 组就是「停」）；现在用的这一组（止盈 / 止损 / 剩几天平 = {knobs(rep['chosen'])}）合计 {usd(me['total'])}，"
           f"前半 {usd(me['first'])}、后半 {usd(me['second'])}，去掉最好 3 笔 {usd(me['trimmed'])}。", "",
           f"**乙的数。** 读法要两批标的都过线（正股加期权的夏普比不换的中位数高 {L['edge']:.2f} 以上，而且跑赢至少六成的组）："
           f"主账户那批{passed(ym)}（{line(ym)}），第二批{passed(ys)}（{line(ys)}）。"
           + (f"主账户那批过的是「比别的组一直拿着不换强」，不是「赚了」：同一段日子只拿正股的夏普是 {sh(ym['stock_only'])}，规矩这条路上期权合计 {usd(ym['rule_money'])}，"
              f"487 组里加上期权以后比只拿正股高的只有 {ym['above_stock_only']} 组。" if ym["pass"] else ""), "",
           "验证档。读法 12-26 中午写进 `notes/experiments.md`（待做 34）、取数据之前推上去，这里照做，判定用没四舍五入的数。"
           f"数字由 `python3 -m hero.research_option_sleeve --analyze` 从 `research/{d['file']}` 算出（不联网），`--check` 重算逐字核对。", "",
           f"**怎么做的。** 数据是每周搜索用的同一个重放（`hero/research_evolve_options.py` 的 `simulate`，12-26 修好五处毛病以后的）：{d['days'][0]} 到 {d['days'][1]}，"
           f"{d['sessions']} 天的逐日期权盈亏（期权那一边算到 {d['last_option_day']}），{d['settings']} 组参数（网格 486 组加线上那组再放一遍），"
           f"当天收盘成交、每边付权利金 2%、固定 $100k、第 5 代正股参数。期权价格最新到 {d['prices_to']}，{d['chains']:,} 条期权链里 {d['chains_failed']} 条没取到。"
           "两批标的：主账户那 20 只（12-26 中午看过合计，不能再当证据）；第二批 = SPY 加九只 ETF 加十只股票（"
           + "、".join(d["universe"]["second"]) + "），到这次跑之前一个盈亏数都没看过。", ""]

    # ---- jia
    md += ["## 甲：留不留（判定只看第二批）", "",
           "「赚钱」= 那一组整段逐日期权盈亏加起来大于 0，期末还拿着的按最后一天的估值算在内。"
           f"前后两半 = 逐日盈亏从中间切开（后半从 {js['half_from']} 起）。「去掉最好 3 笔」用已平仓的逐笔盈亏。", "",
           "| | 线 | 第二批（判定用） | 主账户那批（看过，只对照） |", "|---|---|---:|---:|",
           f"| 18 组里赚钱的 | 留：至少 {L['keep_wins']} 组；停：至多 {L['stop_wins']} 组 | {js['wins']} 组 | {jm['wins']} 组 |",
           f"| 现在用的这组，合计 | 停：亏 | {usd(me['total'])} | {usd(me_main['total'])} |",
           f"| 前半 / 后半 | 留：都赚 | {usd(me['first'])} / {usd(me['second'])} | {usd(me_main['first'])} / {usd(me_main['second'])} |",
           f"| 去掉最好 3 笔 | 留：还赚 | {usd(me['trimmed'])} | {usd(me_main['trimmed'])} |",
           f"| 18 组里前后两半都赚的 | 只描述 | {js['both_halves']} 组 | {jm['both_halves']} 组 |",
           f"| 判定 | | **{WORD[js['verdict']]}** | 照同一条线是「{WORD[jm['verdict']]}」，不算数 |", "",
           "第二批，18 组每一组：", "", *family_table(js), ""]

    # ---- yi
    md += ["## 乙：自动换这条规矩（两批都看）", "",
           f"从 {ym['first_saturday']} 那个周六起（重放开始以来满 {L['warm']} 个交易日的第一个周六），每个周六只用那天之前的交易日，照每周搜索现在的代码打分："
           f"前 70% 训练、后 30% 验证，正股加期权的日收益各算一次夏普、取低的；验证期平仓满 {L['min_val_trades']} 笔的组里分数最高的，比手上的高 {L['min_improvement']} 以上就换。"
           f"从 10 月的原始那组（{label(rep['original'])}）起步，换了以后从下一个交易日起算新那组的账，不另扣成本。"
           "对照是 487 组各自在同一段日子里一直拿着不换。", "",
           "| | 主账户那批 | 第二批 |", "|---|---:|---:|",
           f"| 比的日子 | {ym['from']} 到 {ym['to']}，{ym['days']} 天 | {ys['from']} 到 {ys['to']}，{ys['days']} 天 |",
           f"| 周六数 / 换了几次 | {ym['weeks']} / {ym['switches']} | {ys['weeks']} / {ys['switches']} |",
           f"| 规矩这条路的夏普（正股加期权） | {sh(ym['rule'])} | {sh(ys['rule'])} |",
           f"| 487 组不换的中位数 | {sh(ym['median'])} | {sh(ys['median'])} |",
           f"| 差（线：高 {L['edge']:.2f} 以上） | {ym['edge']:+.2f} | {ys['edge']:+.2f} |",
           f"| 跑赢几成（线：至少六成） | {ym['beaten']:.1%}（{ym['beaten_n']} / {ym['settings']}） | {ys['beaten']:.1%}（{ys['beaten_n']} / {ys['settings']}） |",
           f"| 过没过 | **{'过' if ym['pass'] else '没过'}** | **{'过' if ys['pass'] else '没过'}** |",
           "| *以下只描述* | | |",
           f"| 只拿正股的夏普 | {sh(ym['stock_only'])} | {sh(ys['stock_only'])} |",
           f"| 487 组里加上期权比只拿正股高的 | {ym['above_stock_only']} 组 | {ys['above_stock_only']} 组 |",
           f"| 487 组不换：最好 / 最差 | {sh(ym['best'])} / {sh(ym['worst'])} | {sh(ys['best'])} / {sh(ys['worst'])} |",
           f"| 规矩这条路的期权盈亏 | {usd(ym['rule_money'])} | {usd(ys['rule_money'])} |",
           f"| 487 组不换的期权盈亏：中位数 / 赚钱的组数 | {usd(ym['median_money'])} / {ym['money_made']} | {usd(ys['median_money'])} / {ys['money_made']} |",
           f"| 一直拿 10 月原始那组 | {sh(ym['original'])} | {sh(ys['original'])} |",
           f"| 一直拿 12-26 换下的那组（{knobs(rep['previous'])}） | {sh(ym['previous'])} | {sh(ys['previous'])} |",
           f"| 一直拿现在用的这组（{knobs(rep['chosen'])}） | {sh(ym['chosen'])} | {sh(ys['chosen'])} |", "",
           f"合起来按读法：**{WORD[yi['verdict']]}**（要两批都过）。", ""]
    for name in ("main", "second"):
        y = yi[name]
        md += [f"{POOL[name]}，换的那几个周六（{y['weeks']} 个周六里 {y['switches']} 次）：", "",
               "| 周六 | 手上的那组 | 分数 | 换成 | 分数 | 验证期笔数 | 高出 |", "|---|---|---:|---|---:|---:|---:|"]
        sets = {r["set"]: r["params"] for r in y["named"]}
        for w in y["log"]:
            if w["switch"]:
                md.append(f"| {w['saturday']} | {label(sets[w['held']])} | {sh(w['held_score'])} | {label(sets[w['best']])} | {sh(w['best_score'])} | "
                          f"{w['best_val_trades']} | {w['best_score'] - w['held_score']:+.2f} |")
        last = y["log"][-1]
        md += ["", f"走到最后一个周六（{last['saturday']}，看得到 {last['seen_to']}）手上是 {label(sets[y['ends_on']])}"
               + ("，和 12-26 修好以后定下的是同一组" if y["ends_on_chosen"] else "") + f"，分数 {sh(last['best_score'] if last['switch'] else last['held_score'])}。", ""]

    # ---- described only
    md += ["## 只描述（不影响判定）", "",
           "### 每笔期权对「同样敞口直接拿正股」", "",
           "正股那一边 = 进场 delta × 100 × 张数 × 股价变化（进场那天收盘到卖出那天收盘，没调过拆股和分红的原始收盘价；看跌是做空这么多股）。"
           "期权的盈亏已经扣了每边 2%，正股那一边没扣成本。进场只对冲一次的比法，平均数大致可信但很散（Eberbach 等 2025），所以每个平均数都带标准误和笔数。", "",
           "| 批 | 哪些单 | 期权平均每笔 | 同样敞口的正股平均每笔 | 期权多赚（平均 ± 标准误，笔数） | 期权赚得多的笔数 |", "|---|---|---:|---:|---|---:|"]
    for name in ("second", "main"):
        v = des[name]["versus_shares"]
        for side, word in (("calls", "看涨"), ("puts", "看跌")):
            x = v[side]
            md.append(f"| {POOL[name]} | 现在用的这组，{word} | {usd(x['option'])} | {usd(x['shares'])} | {pm(x)} | {x['better'] if x['n'] else '—'} |")
    md += ["", "换一组参数还是不是这样（各组的成交大半是同一批单，不是独立的样本，只看方向）：", "",
           "| 批 | 哪些组 | 方向 | 有成交的组数（合计笔数） | 每组「期权多赚」的平均：最低 / 中位 / 最高 | 期权多赚的组数 |", "|---|---|---|---:|---|---:|"]
    for name in ("second", "main"):
        for which, word in (("versus_shares_family", "那 18 组"), ("versus_shares_grid", "网格 486 组")):
            for side, sword in (("calls", "看涨"), ("puts", "看跌")):
                x = des[name][which][side]
                rng = f"{usd(x['low'])} / {usd(x['median'])} / {usd(x['high'])}" if x["sets"] else "—"
                md.append(f"| {POOL[name]} | {word} | {sword} | {x['sets']}（{x['trades']:,}） | {rng} | {x['option_better'] if x['sets'] else '—'} |")
    md += ["", "### 前后两半、18 组每组的合计", "",
           f"第二批的在上面甲的表里（{js['both_halves']} 组前后两半都赚）。主账户那批（看过，只对照；{jm['wins']} 组赚，{jm['both_halves']} 组前后两半都赚）：", "",
           *family_table(jm), "",
           f"放到整个网格：486 组里整段赚钱的，主账户那批 {des['main']['grid_made_money']} 组（中位数 {usd(des['main']['grid_median'])}），"
           f"第二批 {des['second']['grid_made_money']} 组（中位数 {usd(des['second']['grid_median'])}）。", "",
           "### 一张太贵买不起跳过的", "",
           "每份预算 = 5% × $100k ÷ 3 个仓 ≈ $1,667；一张比它贵就不买，记一次（同一个候选第二天还买不起再记一次，所以是「次」不是「只」）。", "",
           "| 批 | 现在用的这组：太贵跳过 | 财报挡住 | 当天没有成交的行权价 | 没有合适的到期日 | 那 18 组的太贵跳过：最少 / 中位 / 最多 |", "|---|---:|---:|---:|---:|---|"]
    for name in ("second", "main"):
        k, fo = des[name]["skips"], des[name]["family_over_budget"]
        md.append(f"| {POOL[name]} | {k.get('over_budget', 0)} 次 | {k.get('earnings_guard', 0)} | {k.get('no_traded_strike', 0)} | {k.get('no_expiry', 0)} | "
                  f"{fo[0]} / {statistics.median(fo):g} / {fo[-1]} |")
    fx = {f["set"]: f for f in des["fixes"]}
    steps = [("before", "修之前（12-26 早上那次搜索）"), ("as_run_unaligned", "修了价格停在 11-06、行权价、财报日历三处"), ("main_unaligned", "再补上漏掉的拆股"),
             ("main_aligned", "再把正股和期权对齐到同一天（现在）")]
    md += ["", "### 修好以后，两组的分数各变了多少", "",
           "分数 = 训练期和验证期夏普里低的那个，主账户那批、整段。这份数据里能分开看的只有拆股和对齐两处；前三处已经修在数据里，「修之前」取自 `research/2026-12-26-evolve-options.json`。", "",
           "| | " + " | ".join(w for _, w in steps) + " |", "|---|" + "---:|" * len(steps)]
    for name, word in (("previous", f"12-26 换下的那组（{knobs(rep['previous'])}）"), ("chosen", f"12-26 换上的、现在用的（{knobs(rep['chosen'])}）")):
        md.append(f"| {word} | " + " | ".join(sh(fx[name][k]["score"]) if fx[name][k] else "—" for k, _ in steps) + " |")
    md.append("| 换上的比换下的高 | " + " | ".join(f"{fx['chosen'][k]['score'] - fx['previous'][k]['score']:+.2f}" if fx["chosen"][k] and fx["previous"][k] else "—"
                                             for k, _ in steps) + " |")
    md += ["", f"对齐查过一遍：现在用的这组，正股那天的收益和下一格期权盈亏的相关是 {des['main']['same_day']['next']:.2f}（主账户那批）/ {des['second']['same_day']['next']:.2f}（第二批），"
           f"和同一格的相关是 {des['main']['same_day']['same_index']:.2f} / {des['second']['same_day']['same_index']:.2f}——同一天的是下一格。", "",
           "### 卖出价低于内在价值的单子", "",
           "合约没成交时账上的价是旧的，卖出价会低于当天收盘算的内在价值，对期权不利。把这些单子改按内在价值卖（照旧扣 2%），只改盈亏、不改路径（止盈止损哪天触发照旧），判定照原数：", "",
           "| | 主账户那批 | 第二批 |", "|---|---:|---:|"]
    dm, ds = des["main"], des["second"]
    md += [f"| 网格 486 组的全部成交里，卖出价低于内在价值的 | {dm['under_intrinsic']:,} / {dm['grid_trades']:,}（{dm['under_intrinsic'] / dm['grid_trades']:.1%}） | "
           f"{ds['under_intrinsic']:,} / {ds['grid_trades']:,}（{ds['under_intrinsic'] / ds['grid_trades']:.1%}） |",
           f"| 其中卖出当天合约没有成交的 | {dm['under_intrinsic_stale']:,}（{dm['under_intrinsic_stale'] / dm['grid_trades']:.1%}） | "
           f"{ds['under_intrinsic_stale']:,}（{ds['under_intrinsic_stale'] / ds['grid_trades']:.1%}） |",
           f"| 那 18 组里赚钱的：原数 → 改了以后 | {jm['wins']} → {jm['wins_intrinsic']} 组 | {js['wins']} → {js['wins_intrinsic']} 组 |",
           f"| 只改当天没成交的那些 | {jm['wins']} → {jm['wins_intrinsic_stale']} 组 | {js['wins']} → {js['wins_intrinsic_stale']} 组 |",
           f"| 现在用的这组合计：原数 → 改了以后 | {usd(me_main['total'])} → {usd(me_main['total_intrinsic'])} | {usd(me['total'])} → {usd(me['total_intrinsic'])} |",
           f"| 网格 486 组里赚钱的：原数 → 改了以后 | {dm['grid_made_money']} → {dm['grid_made_money_intrinsic']} 组 | {ds['grid_made_money']} → {ds['grid_made_money_intrinsic']} 组 |", "",
           "12-26 白天查数据质量时数的是 0.8% / 1.4%：那次只数低得明显的（比内在价值的 97% 再低 5 分以上），所以比第一行少。期末还拿着的仓估值也可能是旧价，没改。", "",
           "#" + robust.table({f"{POOL[name]}：现在用的这组": des[name]["robust"] for name in ("second", "main")}, "稳健性检查（现在用的这组，已平仓的每一笔，按买入成本算每 $1）"),
           f"进场 delta 离目标 0.05 以内的成交：主账户那批 {dm['delta_near']:.0%}，第二批 {ds['delta_near']:.0%}（网格 486 组合计）。"
           f"卖出时合约已经 5 天以上没成交的：{dm['stale_5']:,} / {ds['stale_5']:,} 笔。", ""]

    # ---- where the reading was silent
    other = "是同一个周六" if ym["first_saturday_other_count"] == ym["first_saturday"] else f"会是 {ym['first_saturday_other_count']}"
    agree = "两种算法同号" if (me["trimmed"] or 0) * (me["trimmed_marked"] or 0) > 0 else "**两种算法不同号**"
    md += ["## 读法没说清、按对「留」和「有用」不利的那边算的地方", "",
           "- 「赚钱」要合计严格大于 0；「合计亏」把正好 0 也算亏。",
           f"- 「去掉最好 3 笔」只算已平仓的逐笔盈亏，期末还拿着的仓不算进去，平仓不到 4 笔算没过。另一种算法（整段合计减去最好 3 笔）第二批现在这组是 {usd(me['trimmed_marked'])}，{agree}。",
           f"- 「满 {L['warm']} 个交易日」= 那个周六之前、重放开始（{d['days'][0]}）以来的交易日数够 {L['warm']}（每周搜索页面上写的「N 个交易日」那个数）；"
           f"照「够 {L['warm']} 个合计日收益」数{other}。",
           "- 「跑赢」要严格高于，并列不算。487 组里线上那组和网格里现在用的这组是同一组，照读法写的 487 算了两次。",
           f"- 「高 {L['edge']:.2f} 以上」含正好 {L['edge']:.2f}；「至少六成」含正好六成。",
           "- 前后两半：天数是奇数时中间那天归后半（这次 538 天，两半各 269 天）。",
           "- 最后一个周六的决定后面没有交易日，记了，不影响夏普。", "",
           "偏向规矩的几处（读法写明的，或者没法不这样）：换的那一刻直接接着算新那组的账，旧仓不用平、新仓不用付钱；「价格够新才换」那道闸当它每个周六都过"
           "（当时 11-14 起价格其实是停住的），每个周六看到的是今天这次重放截到那个周五为止的部分（照代码，重放要用下一天的收盘，期权盈亏只算到周四）。", "",
           "## 核对", "",
           "- 数据先对过才算：每批 487 组、网格顺序和 `settings()` 一样、第 0 组就是现在用的这组（它写死在脚本里，和数据文件里存的线上参数、和 `config/strategy.json` 都对过）、"
           "逐日盈亏和正股收益各 538 个数、原始价 539 个数；对不上就停，不出数。",
           "- 乙另用每周搜索自己的 `score()` 和 `decide()` 把 60 个周六从头走了一遍（一次性的核对，没留在脚本里）：两批每个周六手上的、最好的、换不换都一样，夏普、中位数、跑赢的组数也一样。",
           f"- 对得上白天「零」那一步：主账户那批、对齐以后，现在用的这组 {sh(fx['chosen']['main_aligned']['score'])} 分，换下的那组 {sh(fx['previous']['main_aligned']['score'])} 分；"
           + (f"乙走到 {ym['log'][-1]['saturday']} 那个周六，手上正是这一组，分数也是 {sh(ym['log'][-1]['held_score'])}。" if ym["ends_on_chosen"] and not ym["log"][-1]["switch"] else ""),
           "- `--selftest`（编的数据）：正股和期权差一天会被抓到；满 252 天的第一个周六（含周五休市）；比手上高 0.15 才换；验证期 20 笔的线；周六只用当时看得到的数；"
           "换完从下一个交易日起算新的那组；并列不算跑赢；去掉最好 3 笔；前后两半的切法；甲的三个分支、乙要两批都过；看跌按做空算；按内在价值重估只动该动的单。",
           "- `--check`：重算一遍，和这一页、同名的 json 逐字相同。", "",
           "## 不足", "",
           "- 主账户那一批 12-26 中午看过合计，甲不拿它判；乙读法写的是两批都看，主账户那批是看过合计以后才走的路径。",
           "- 18 组只差止盈、止损、提前几天平，买的大半是同一批单，不是 18 个独立的样本；「18 组里几组赚」更像同一件事数了 18 遍。",
           "- 按当天收盘价挑合约、又按同一个收盘价成交；实盘是第二天早上才下单。正股那边晚一天成交夏普低 0.04 到 0.14（实验 14），期权没量过。",
           "- 成本按每边权利金的 2% 算，没有用真实的买卖报价量过。",
           "- 第二批的股票是从今天有财报记录的 98 只里、按 2024-10 的成交额挑的：名单本身是今天定的。",
           f"- 第二批的进场 delta 离目标 0.05 以内的只有 {ds['delta_near']:.0%}（主账户那批 {dm['delta_near']:.0%}），买到的合约离想买的更远。",
           f"- 只有两年（{d['days'][0]} 到 {d['days'][1]}），乙能比的只有 {ym['days']} 个交易日、{ym['weeks']} 个周六，一种行情。",
           "- 同一批数据上试过 486 组参数；乙里规矩每周都是从这 486 组里挑。", ""]
    return "\n".join(md)


def tidy(x):
    """Floats to six places for the file (3.12 sums floats differently in the last bits); verdicts are made before this."""
    if isinstance(x, float):
        return round(x, 6)
    if isinstance(x, dict):
        return {k: tidy(v) for k, v in x.items()}
    return [tidy(v) for v in x] if isinstance(x, (list, tuple)) else x


def render() -> tuple[str, str, dict]:
    rep = analyze(load(), json.loads(BEFORE.read_text()) if BEFORE.exists() else None)
    return json.dumps(tidy(rep), ensure_ascii=False, indent=1) + "\n", markdown(rep), rep


def write() -> int:
    js, md, rep = render()
    PAGE.with_suffix(".json").write_text(js)
    PAGE.with_suffix(".md").write_text(md)
    cfg = json.loads((ROOT / "config" / "strategy.json").read_text())["options"]
    if key({**cfg, "dte": [cfg["min_dte"], cfg["max_dte"]]}) != key(CHOSEN):
        print("note: config/strategy.json's options are no longer the setting this page calls the chosen one")
    print(f"jia: {rep['jia']['verdict']} ({rep['jia']['second']['wins']} of 18 in profit on the second pool) | yi: {rep['yi']['verdict']} "
          f"(main {'pass' if rep['yi']['main']['pass'] else 'fail'}, second {'pass' if rep['yi']['second']['pass'] else 'fail'}) | wrote {PAGE.name}.json, .md")
    return 0


def check() -> int:
    js, md, _ = render()
    bad = 0
    for text, path in ((js, PAGE.with_suffix(".json")), (md, PAGE.with_suffix(".md"))):
        have = path.read_text() if path.exists() else None
        if have != text:
            bad += 1
            a, b = (have or "").split("\n"), text.split("\n")
            at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            print(f"check: {path.name} differs" + (f" from line {at + 1}" if have is not None else " (missing)"))
        else:
            print(f"check: {path.name} identical ({len(text.encode()):,} bytes)")
    print("check " + ("ok" if not bad else f"FAILED ({bad} file(s))"))
    return 1 if bad else 0


# ---------------------------------------------------------------- made-up data
def _weekdays(first: str, n: int, shut: tuple[str, ...] = ()) -> list[str]:
    out, d = [], date.fromisoformat(first)
    while len(out) < n:
        if d.weekday() < 5 and d.isoformat() not in shut:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _set(params: dict, pnl: list[int], outs: list[int] = (), profits: list[float] = ()) -> dict:
    """A setting with trades that only carry what the questions read: the exit day, or the profit."""
    rows = [[0, o, 0, 1, 0.0, 1, 1.0, 1.0, 0.0, 0, 0.5, 0] for o in outs] + [[0, 0, 0, 1, 0.0, 1, 1.0, 1.0, x, 0, 0.5, 0] for x in profits]
    return {"params": params, "pnl": list(pnl), "trades": rows, "open": 0, "skips": {}}


def selftest() -> int:
    fails: list[str] = []

    def ok(name: str, cond: bool, note="") -> None:
        print(("ok    " if cond else "FAIL  ") + name + (f"  [{note}]" if note and not cond else ""))
        if not cond:
            fails.append(name)

    near = lambda a, b: abs(a - b) < 1e-12                                                            # noqa: E731

    # 1. stock[i] belongs with pnl[i + 1]
    stock, pnl = [0.01, -0.02, 0.03, 0.0], [50_000_000, 100_000, -200_000, 300_000]
    c = combined(stock, pnl)
    ok("alignment: stock[i] is added to pnl[i + 1], the first option day is not used", len(c) == 3 and all(near(x, y) for x, y in zip(c, [0.02, -0.04, 0.06])), c)
    early = [s + o / CENTS for s, o in zip(stock, pnl)]
    ok("alignment: a day early gives other numbers (this check would catch it)", not near(early[0], c[0]) and len(early) != len(c))
    wave = [((i * 37) % 11 - 5) / 1000 for i in range(60)]
    echo = [0] + [round(x * CENTS) for x in wave[:-1]]              # the option book repeats the stock's day, one index later
    sd = same_day({"stock": wave}, {"pnl": echo})
    ok("alignment: the same-day check finds the next index", sd["next"] > 0.999 and abs(sd["same_index"]) < 0.5, sd)
    world = {"start": 2, "days": [f"d{i:03d}" for i in range(63)], "stock": wave}
    ok("alignment: the search's score differs when a day apart", not near(search_score(world, {"pnl": echo})["score"], search_score(world, {"pnl": echo}, aligned=False)["score"]))

    # 2. the first Saturday with `warm` sessions behind it
    days = _weekdays("2024-01-01", 30)                              # Mon 01-01 .. Fri 02-09, no holiday
    ok("saturday: exactly `warm` sessions counts", saturdays(days, 3, 7)[0] == ("2024-01-13", 10), saturdays(days, 3, 7)[:1])
    ok("saturday: one short waits a week", saturdays(days, 3, 8)[0] == ("2024-01-20", 15))
    ok("saturday: every week after, the last one sees everything, once", [n for _, n in saturdays(days, 3, 7)] == [10, 15, 20, 25, 30])
    shut = _weekdays("2024-01-01", 29, shut=("2024-01-12",))
    ok("saturday: a Friday holiday is one session fewer", saturdays(shut, 3, 7)[0] == ("2024-01-20", 14), saturdays(shut, 3, 7)[:1])
    ok("saturday: all of them are Saturdays", all(date.fromisoformat(s).weekday() == 5 for s, _ in saturdays(days, 3, 1)))

    # 3. the gate: 0.15 above what is held, and enough validation trades
    cal = ["a", "b", "c", "d", "e"]
    ok("gate: exactly 0.15 above switches", choose(0.0, [(9.9, 99), (0.15, 20), (0.1, 50)], cal) == (1, True))
    ok("gate: just under 0.15 does not", choose(0.0, [(9.9, 99), (0.1499, 20), (0.1, 50)], cal) == (1, False))
    ok("gate: row 0 is never a candidate", choose(0.0, [(9.9, 99), (0.2, 20)], cal)[0] == 1)
    ok("gate: 19 validation trades is not enough, 20 is", choose(0.0, [(0.0, 0), (0.9, 19), (0.5, 20), (0.4, 30)], cal) == (2, True))
    ok("gate: nobody with 20 trades, nothing is switched", choose(0.0, [(0.0, 0), (0.9, 19), (0.5, 3)], cal) == (1, False))
    ok("gate: a tie goes to the first in grid order", choose(0.0, [(0.0, 0), (0.5, 20), (0.5, 20)], cal)[0] == 1)

    # 4. what a Saturday sees
    comb = [[((i * 7) % 5 - 1) / 100 for i in range(60)]]
    outs = [[29, 30, 30, 39, 40, 41, 55]]
    got = scores(2, comb, outs, 42)                                 # split = 2 + int(40 x 0.7) = 30; 38 combined days
    want = min(sharpe(comb[0][:28]), sharpe(comb[0][28:38]))
    ok("saturday's score: 70% training, the rest up to two days back", near(got[0][0], want), got)
    ok("saturday's validation trades: exits on days[split] .. days[n - 2]", got[0][1] == 4, got)
    later = [comb[0][:38] + [9.0] * 22]
    ok("saturday's score: nothing after that week is read", scores(2, later, [[29, 30, 30, 39, 40, 41, 99]], 42) == got)

    # 5. the walk: the switch counts from the next session
    days = _weekdays("2024-01-01", 80)
    start = 5
    m = len(days) - 1 - start
    bad = [-300 if j % 2 else -100 for j in range(m)]
    good = [300 if j % 2 else 100 for j in range(m)]
    thin = [310 if j % 2 else 300 for j in range(m)]                # the best score, but hardly a trade
    busy = [start + j for j in range(m) for _ in range(3)]
    A, B, C = ({**ORIGINAL, "exit_dte": x} for x in (1, 2, 3))
    pool = {"days": days, "start": start, "stock": [0.0] * m, "sets": [_set(B, good, busy), _set(A, bad, busy), _set(B, good, busy), _set(C, thin, [start + 1])]}
    weeks, owner = walk(pool, 1, warm=30)
    n0 = weeks[0]["n"]
    ok("walk: starts on the first Saturday with 30 sessions", n0 - start >= 30 and n0 - 5 - start < 30 and weeks[0]["held"] == 1, weeks[0])
    ok("walk: switches to the best setting with enough trades, not the thin one", weeks[0]["switch"] and weeks[0]["best"] == 2)
    ok("walk: the old setting up to that Friday, the new one from the next session", set(owner[:n0 - start]) == {1} and set(owner[n0 - start:]) == {2} and weeks[0]["counts_from"] == days[n0])
    ok("walk: no second switch once it holds the best", [w["switch"] for w in weeks[1:]] == [False] * (len(weeks) - 1) and all(w["held"] == 2 for w in weeks[1:]))
    res = compare(pool, weeks, owner)
    ok("compare: from the first Saturday's next session to the last option day", res["from"] == days[n0] and res["to"] == days[-2] and res["days"] == m - (n0 - start))
    ok("compare: the rule equals the setting it holds; a tie is not a win", near(res["rule"], res["held"][2]) and res["beaten_n"] == 1 and res["settings"] == 4, res["beaten_n"])
    ok("compare: median, edge and the two lines", near(res["median"], statistics.median(res["held"])) and near(res["edge"], res["rule"] - res["median"]) and not res["pass"])
    cut = n0 - start + 7
    mixed = [1] * cut + [2] * (m - cut)
    res2 = compare(pool, weeks, mixed)
    ok("compare: a path is the old setting's days, then the new one's", near(res2["rule_money"], (sum(bad[n0 - start:cut]) + sum(good[cut:])) / 100), res2["rule_money"])
    lone = compare({**pool, "sets": [_set(A, bad), _set(A, bad), _set(B, good), _set(C, bad)]}, weeks, [2] * m)
    ok("compare: beating three of four by a wide margin passes", lone["pass"] and lone["beaten_n"] == 3 and lone["edge"] >= EDGE)

    # 6. jia's pieces
    ok("without the best 3", without_best([5, 4, 3, 2, -1]) == 1 and without_best([9, 9, 9, -4]) == -4)
    ok("without the best 3: three trades or fewer leave nothing", without_best([5, 4, 3]) is None and without_best([]) is None)
    ok("halves: cut in the middle, an odd day goes to the second", halves([1, 2, 3, 4]) == (3, 7) and halves([1, 2, 3, 4, 5]) == (3, 12))
    ok("judge: keep", judge_keep(12, 10, 1, 1, 1) == "keep")
    ok("judge: stop at six in profit, or the chosen one not in profit", judge_keep(6, 10, 1, 1, 1) == "stop" and judge_keep(18, -1, 5, -6, 1) == "stop" and judge_keep(18, 0, 1, -1, 1) == "stop")
    ok("judge: unclear in between", judge_keep(11, 10, 1, 1, 1) == "unclear" and judge_keep(7, 10, 1, 1, 1) == "unclear")
    ok("judge: twelve but a losing half, or losing without the best 3, is unclear",
       judge_keep(12, 10, -1, 11, 1) == "unclear" and judge_keep(12, 10, 11, -1, 1) == "unclear" and judge_keep(12, 10, 1, 1, -1) == "unclear"
       and judge_keep(12, 10, 1, 1, None) == "unclear" and judge_keep(12, 10, 1, 1, 0) == "unclear")
    ok("judge: the switch is useful only when both pools pass", judge_switch([True, True]) == "useful" and judge_switch([True, False]) == "not" and judge_switch([]) == "not")
    fam = [dict(zip(reo.GRID, c)) for c in itertools.product(*reo.GRID.values()) if in_family(dict(zip(reo.GRID, c)))]
    other = {**CHOSEN, "target_delta": 0.3}

    def family(winners: int, mine: list[int], profits: list[float]) -> dict:
        sets = [_set(CHOSEN, mine, profits=profits), _set(other, [900, 900, 900, 900])]
        rest = [p for p in fam if key(p) != key(CHOSEN)]
        sets += [_set(p, [50, 50, 50, 50] if i < winners - 1 else [-50, -50, -50, -50]) for i, p in enumerate(rest)] + [_set(CHOSEN, mine, profits=profits)]
        return keep_question({"days": [f"d{i}" for i in range(5)], "start": 0, "symbols": ["X"], "raw": {"X": [1.0] * 5}, "sets": sets})

    q = family(12, [100, 100, 100, 100], [5, 4, 3, 2, 1, 1])
    ok("jia on a made-up file: 18 settings, the one outside the family is not counted", len(q["rows"]) == 18 and q["wins"] == 12 and q["verdict"] == "keep", (len(q["rows"]), q["wins"], q["verdict"]))
    ok("jia: a losing first half makes it unclear", family(12, [-100, -100, 300, 300], [5, 4, 3, 2, 1, 1])["verdict"] == "unclear")
    ok("jia: only the best three made the money: unclear", family(12, [100, 100, 100, 100], [50, 40, 30, -1, 1])["verdict"] == "unclear")
    ok("jia: six in profit is stop", family(6, [100, 100, 100, 100], [5, 4, 3, 2, 1, 1])["verdict"] == "stop")
    ok("jia: the chosen one in the red is stop whatever the others did", family(13, [100, 100, -300, 50], [5, 4, 3, 2, 1, 1])["verdict"] == "stop")

    # 7. described only
    world = {"start": 10, "symbols": ["X"], "raw": {"X": [10.0, 12.0, 9.0]}, "days": [f"d{i:02d}" for i in range(13)]}
    call = [10, 11, 0, 1, 10.0, 2, 1.0, 1.5, 96.0, 1, 0.5, 2]
    put = [10, 12, 0, 0, 10.0, 1, 1.0, 0.4, -62.0, 1, 0.4, 0]
    v = versus_shares(world, {"trades": [call, put]})
    ok("shares: a call is long delta x 100 x contracts", near(v["calls"]["shares"], 200.0) and near(v["calls"]["mean"], -104.0), v["calls"])
    ok("shares: a put is short them", near(v["puts"]["shares"], 40.0) and near(v["puts"]["mean"], -102.0), v["puts"])
    ok("shares: the mean comes with its count and standard error", v["all"]["n"] == 2 and near(v["all"]["se"], 1.0) and v["calls"]["se"] is None, v["all"])
    ok("intrinsic: sold under it, the difference less 2%", near(intrinsic_gain(world, call), 0.5 * 0.98 * 100 * 2))
    ok("intrinsic: a put, and only when the contract had not traded", near(intrinsic_gain(world, put), 0.6 * 0.98 * 100) and intrinsic_gain(world, put, True) == 0.0
       and near(intrinsic_gain(world, call, True), 98.0))
    ok("intrinsic: nothing for a settlement or a fair price", intrinsic_gain(world, [*call[:9], EXPIRY, *call[10:]]) == 0.0 and intrinsic_gain(world, [*call[:7], 2.5, *call[8:]]) == 0.0)
    ok("per $1: profit over what was paid with the 2%", near(per_dollar(world, {"trades": [call]})[0][1], 96.0 / (1.0 * 1.02 * 100 * 2)) and per_dollar(world, {"trades": [call]})[0][0] == "d11")
    ok("find: the grid row, never row 0", find([{"params": CHOSEN}, {"params": other}, {"params": {**CHOSEN, "dte": (60, 120)}}], CHOSEN) == 2)
    print("selftest " + ("ok" if not fails else f"{len(fails)} FAILED"))
    return 1 if fails else 0


def cli(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--selftest" in args:
        return selftest()
    if "--check" in args:
        return check()
    if "--analyze" in args:
        return write()
    return main()          # no argument: the fetch, as research.yml runs it


if __name__ == "__main__":
    sys.exit(cli())
