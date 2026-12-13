"""The weekly stock-parameter search (hero/evolve.py): does "the best set" stay good, and does switching to it under
the 0.15 gate beat never switching? (daily experiment 8, 12-12 evening; notes/experiments.md, 待做 17 的甲)

Every Saturday evolve.evolve scores every combination of seven knobs on three years of daily closes (210 warm-up
days, then 70% train / 30% validation, score = the lower of the two Sharpe ratios) and adopts the best one when it
beats the live set by MIN_IMPROVEMENT. Here that rule is walked forward week by week on stored prices.

  series    each of the 324 sets (the macro_scale 0.5 half is skipped, as the engine does without macro history) is
            run once over the whole history from day WARMUP, exactly as backtest.run does it (momentum.target_weights,
            held = yesterday's names, COST x turnover). R[g] is the return from close g to close g + 1 with the
            weights decided at close g.
  decision  T = the last trading day of each week, from the first week with three calendar years behind it. The
            window is every trading day within 3 x 365 calendar days before T, T included: a .. b, n = b - a + 1,
            split = WARMUP + int((n - WARMUP) * TRAIN_FRACTION). backtest.run(closes, p, .., start, end) books
            t -> t + 1 for t in start .. end - 2, so train = R[a + WARMUP .. a + split - 2] and
            val = R[a + split .. b - 1]; the last return a score reads ends at the close of T. What is held after T
            starts at R[b] (T -> T + 1).
  engine    on a few decision days all 324 sets also go through the real evolve.evaluate on the window's closes. The
            two differ only where a run starts: the engine starts flat at the window's day 210 and again at the split
            (a first-day turnover charge, and a different held-set for rank_buffer / rsi_applies_to_holdings).
  A         every fourth decision day (no overlap): the top-scoring set's next four weeks minus the median of the 324
            sets' next four weeks.
  B         walked forward from the first decision day: the live rule (+0.15), a +0.35 gate, "top two weeks running
            and +0.15 both times", switch every week, and never switching (each of the 324 sets held throughout).
            Every switch costs SWITCH_COST on the day after.
  again     the same on 19 other symbols (alphabetical, full history, not in the main universe) plus SPY.

The reading was fixed in notes/experiments.md before any number (READING below, copied) and is applied mechanically.
Everything else on the page is description. Exploration grade, record only: no orders, no config, no network.

Run: python3 -m hero.research_evolve_persist             recompute, write research/2026-12-13-evolve-persist.{json,md}
     python3 -m hero.research_evolve_persist --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_evolve_persist --selftest  offline checks on made-up prices
     (--procs N: worker processes, default min(4, cpus); the numbers do not depend on it)
"""

from __future__ import annotations

import bisect
import hashlib
import itertools
import json
import multiprocessing
import os
import random
import statistics
import sys
import time
from datetime import date, timedelta
from pathlib import Path

from hero import backtest, evolve, robust
from hero.evolve import GRID, MIN_IMPROVEMENT, TRAIN_FRACTION, WARMUP
from hero.indicators import max_drawdown, sharpe
from hero.strategies import momentum

ROOT = Path(__file__).resolve().parent.parent
DAY, NAME = "2026-12-13", "evolve-persist"      # the page's date is fixed, so a rerun writes the same bytes
PATH = ROOT / "research" / f"{DAY}-{NAME}.json"
PRICES = ROOT / "research" / "blackbox" / "prices.json"
AUCTIONS = ROOT / "data" / "broker" / "auctions.json"
CORPORATE = ROOT / "data" / "broker" / "corporate.json"
DAYBOOK = ROOT / "data" / "daybook" / "spy.json"
START, END = "2015-01-02", "2026-11-30"         # the stretch of prices.json this page reads, whatever is added later

# config/strategy.json as of 2026-12-13, pinned so the page does not move when the engine adopts a new set
UNIVERSE = ["SPY", "QQQ", "IWM", "DIA", "XLK", "XLF", "XLE", "XLV", "XLY", "XLI",
            "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AMD", "AVGO", "JPM"]
REGIME = "SPY"
MAX_POS = 0.2
BASE = {"rsi_max": 80, "gross_exposure": 0.8}   # the stock keys the search does not touch (rebalance_drift is live-only)
LIVE = {"momentum_lookback": 126, "trend_sma": 200, "top_n": 5, "rsi_applies_to_holdings": True, "macro_scale": 1.0,
        "rank_buffer": 0, "group_cap": 2}       # generation 5, the set in the config today (description only)

HISTORY_DAYS = 3 * 365      # hero/__main__.py EVOLVE_HISTORY_DAYS
MIN_DAYS = WARMUP + 120     # evolve.evolve refuses shorter windows
TAIL = 260                  # closes handed to the strategy each day; its longest look-back is 200 (asserted in selftest)
STEP = 4                    # A: every fourth decision day, four weeks ahead
SWITCH_COST = 0.0008        # B: charged once per switch, on the first day after (turnover 1.6 x COST, the worst case)
N_ALT = 19
ENGINE_DAYS = (5, 2)        # decision days put through evolve.evaluate: main universe, second universe
DROP = 3
JIA_WIN, JIA_MEAN = 0.60, 0.005
YI_GAP, YI_BEAT = 0.10, 0.60
RULES = (("now", "现在的规则（+0.15）", MIN_IMPROVEMENT, False),
         ("gate35", "门槛 0.35", 0.35, False),
         ("twice", "连续两周（+0.15）", MIN_IMPROVEMENT, True),
         ("always", "每周都换成最高分", 0.0, False))
READING = ("事先写死，不看结果改。**甲（「最好」留不留得住）**：每隔四周取一个决定日（互不重叠，约 115 个），看分数最高的那组之后 4 周的收益，"
           "对 324 组之后 4 周收益的中位数。跑赢中位数的次数 ≥60% 且平均每 4 周多 ≥0.5 个点 → 留得住；否则留不住。"
           "**乙（规则本身）**：逐周往前走，并排五种：现在的规则（最好一组比手上这组高 0.15 就换）、门槛 0.35、"
           "同一组连续两周都最好且都高出 0.15 才换、每周都换成最好的、不换（324 组各自一直拿着，看分布）。"
           "每换一次按最不利的算，扣 8 个基点（换手 1.6 × 引擎的成本 0.05%）。"
           "现在的规则的夏普比「不换」的 324 组的中位数高 ≥0.10，并且跑赢其中至少 60% 的组 → 每周换有用；否则没用。"
           "另外三种里哪种比现在的规则夏普高 ≥0.10 且换的次数更少，记为候选；没有就写「门槛不是问题所在」。"
           "**换一批标的再验**：`prices.json` 里从 2015 年起就有、不在股票池里的，按字母顺序取前 19 只加 SPY，同样跑一遍；"
           "两批结论一样才算数，不一样就写「不一致」。")
KEEPS, FADES = "留得住", "留不住"
USEFUL, USELESS = "每周换有用", "没用"
NO_CANDIDATE = "门槛不是问题所在"
MIXED = "不一致"


# ---- the grid ----
def combos() -> list[dict]:
    """The sets the engine scores without macro history, in its own order (itertools.product over GRID)."""
    out = []
    for combo in itertools.product(*GRID.values()):
        d = dict(zip(GRID, combo))
        if d["macro_scale"] < 1.0:
            continue        # evolve.evolve: "cannot test a macro rule without macro history"
        out.append(d)
    return out


def memoryless(c: dict) -> bool:
    """True when yesterday's holdings cannot change today's picks: the RSI cap also applies to held names, no rank
    buffer, and no group cap (with a cap, held names take their group's slots first)."""
    return bool(c["rsi_applies_to_holdings"]) and not c["rank_buffer"] and not c["group_cap"]


def label(c: dict) -> str:
    return (f"{c['momentum_lookback']}/{c['trend_sma']}/top{c['top_n']}/"
            f"{'rsi全' if c['rsi_applies_to_holdings'] else 'rsi进'}/buf{c['rank_buffer']}/cap{c['group_cap']}")


# ---- one set, the whole history ----
def series(closes: dict[str, list[float]], p: dict, regime: str, max_pos: float, start: int, end: int,
           tail: int | None = TAIL) -> list[float]:
    """backtest.run's loop, keeping every day's return: out[i] is close start + i -> start + i + 1, with the weights
    decided at close start + i. `tail` only shortens the slices handed to the strategy (same numbers, less copying)."""
    rets, w_prev = [], {}
    for t in range(start, end - 1):
        lo = 0 if tail is None else max(0, t + 1 - tail)
        w = momentum.target_weights({s: xs[lo: t + 1] for s, xs in closes.items()}, p, regime, max_pos,
                                    held=frozenset(w_prev), macro_closes=None)
        turnover = sum(abs(w.get(s, 0) - w_prev.get(s, 0)) for s in set(w) | set(w_prev))
        rets.append(sum(wt * (closes[s][t + 1] / closes[s][t] - 1) for s, wt in w.items()) - backtest.COST * turnover)
        w_prev = w
    return rets


def cut(s: list[float], g0: int, g1: int) -> list[float]:
    """Returns booked at closes g0 .. g1 - 1 (each one g -> g + 1) from a series that starts at day WARMUP."""
    if g0 < WARMUP or g1 < g0:
        raise ValueError(f"cut({g0}, {g1}) reaches before day {WARMUP}")
    return s[g0 - WARMUP: g1 - WARMUP]


# ---- decision days and windows ----
def week_ends(dates: list[str]) -> list[int]:
    """Index of the last trading day of each ISO week. The last day of the data never counts: its week may not be
    over, and nothing is held after it."""
    wk = [date.fromisoformat(d).isocalendar()[:2] for d in dates]
    return [i for i in range(len(dates) - 1) if wk[i + 1] != wk[i]]


def window(dates: list[str], b: int, history_days: int = HISTORY_DAYS) -> tuple[int, int, int]:
    """(a, n, split) for decision day b: the window is dates[a .. b], n days, evolve.evaluate's split inside it."""
    lo = (date.fromisoformat(dates[b]) - timedelta(days=history_days)).isoformat()
    a = bisect.bisect_left(dates, lo, 0, b + 1)
    n = b - a + 1
    return a, n, WARMUP + int((n - WARMUP) * TRAIN_FRACTION)


def decision_days(dates: list[str], history_days: int = HISTORY_DAYS) -> list[int]:
    first = (date.fromisoformat(dates[0]) + timedelta(days=history_days)).isoformat()
    return [b for b in week_ends(dates) if dates[b] >= first and window(dates, b, history_days)[1] >= MIN_DAYS]


def score_at(s: list[float], win: tuple[int, int, int], b: int) -> float:
    """evolve.evaluate's score from a whole-history series: min(train Sharpe, validation Sharpe). Reads nothing after
    R[b - 1], the return that ends at the close of the decision day."""
    a, _, split = win
    return min(sharpe(cut(s, a + WARMUP, a + split - 1)), sharpe(cut(s, a + split, b)))


# ---- the rule ----
def top(row: list[float], current: int | None = None) -> int:
    """evolve.evolve's loop: start from the live set, walk the grid in order, replace only on a strictly higher score.
    Without a live set this is the first of the highest scores."""
    best = current
    for i, x in enumerate(row):
        if best is None or x > row[best]:
            best = i
    return best


def walk(rows: list[list[float]], gate: float, twice: bool = False) -> tuple[list[int], list[int]]:
    """Held set at each decision day, and the decision days where it changed. Day 0 takes the top set. After that the
    top set replaces the held one when its score is >= the held set's + gate; with `twice`, only when the same was
    also true one decision day earlier (same top set against the same held set)."""
    held = top(rows[0])
    path, switches = [held], []
    for k in range(1, len(rows)):
        row = rows[k]
        cand = top(row, held)
        go = cand != held and row[cand] >= row[held] + gate
        if go and twice:
            prev = rows[k - 1]
            go = top(prev, held) == cand and prev[cand] >= prev[held] + gate
        if go:
            held = cand
            switches.append(k)
        path.append(held)
    return path, switches


def rule_returns(S: list[list[float]], dec: list[int], path: list[int], switches: list[int], n_days: int,
                 cost: float = SWITCH_COST) -> tuple[list[float], list[list[float]]]:
    """Daily returns of holding path[k] from decision day k to the next one (R[b_k] .. R[b_k+1 - 1]); a switch takes
    `cost` off the first of them. Also the same returns grouped by week."""
    sw = set(switches)
    rets, weeks = [], []
    for k, b in enumerate(dec):
        e = dec[k + 1] if k + 1 < len(dec) else n_days - 1
        seg = list(cut(S[path[k]], b, e))
        if k in sw:
            seg[0] -= cost
        rets += seg
        weeks.append(seg)
    return rets, weeks


# ---- numbers ----
def compound(rs: list[float]) -> float:
    x = 1.0
    for r in rs:
        x *= 1 + r
    return x - 1


def metrics(rets: list[float], days: list[str]) -> dict:
    """days[i] is the date rets[i] is realized on. Years are compounded within the calendar year."""
    eq = [1.0]
    for r in rets:
        eq.append(eq[-1] * (1 + r))
    years: dict[str, float] = {}
    for d, r in zip(days, rets):
        years[d[:4]] = (1 + years.get(d[:4], 0.0)) * (1 + r) - 1
    return {"days": len(rets), "ann": eq[-1] ** (252 / len(rets)) - 1 if rets and eq[-1] > 0 else -1.0,
            "sharpe": sharpe(rets), "mdd": max_drawdown(eq), "total": eq[-1] - 1, "years": dict(sorted(years.items()))}


def ranks(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    out, i = [0.0] * len(xs), 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2 + 1     # ties share the average rank
        i = j + 1
    return out


def spearman(a: list[float], b: list[float]) -> float | None:
    ra, rb = ranks(a), ranks(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    va, vb = sum((x - ma) ** 2 for x in ra), sum((y - mb) ** 2 for y in rb)
    if va == 0 or vb == 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(ra, rb)) / (va * vb) ** 0.5


def quart(xs: list[float]) -> dict:
    q = statistics.quantiles(xs, n=4, method="inclusive")
    return {"min": min(xs), "q1": q[0], "median": statistics.median(xs), "q3": q[2], "max": max(xs)}


def robust_row(xs: list[tuple[str, float]], end: str, extra_cost: float) -> dict:
    s = robust.summary(xs, end=end, extra_cost=extra_cost)
    return {"n": s["n"], "mean": s["mean"], "trim": s["trim"], "median": s["median"], "win": s["win"],
            "years": {y: [m, n] for y, (m, n) in s["years"].items()},
            "recent": list(s["recent"]) if s["recent"] else None, "flags": s["flags"]}


# ---- A: does the top set stay good ----
def part_a(S: list[list[float]], rows: list[list[float]], dec: list[int], dates: list[str]) -> dict:
    pts = []
    for k in range(0, len(dec) - STEP, STEP):
        b, e = dec[k], dec[k + STEP]
        fwd = [compound(cut(s, b, e)) for s in S]           # R[b] .. R[e - 1]: realized on T + 1 .. the 4th week end
        best = top(rows[k])
        med = statistics.median(fwd)
        later = score_at(S[best], window(dates, e), e)      # description: the same set's score four weeks on
        pts.append({"day": dates[b], "to": dates[e], "best": best, "score": rows[k][best], "score_later": later,
                    "best_fwd": fwd[best], "median_fwd": med, "diff": fwd[best] - med,
                    "rho": spearman(rows[k], fwd)})
    diffs = [p["diff"] for p in pts]
    wins = sum(d > 0 for d in diffs)                        # a tie with the median is not a win
    rob = robust_row([(p["day"], p["diff"]) for p in pts], dates[-1], 0.0)
    rhos = [p["rho"] for p in pts if p["rho"] is not None]
    years: dict[str, dict] = {}
    for p in pts:
        y = years.setdefault(p["day"][:4], {"n": 0, "wins": 0, "sum": 0.0})
        y["n"] += 1
        y["wins"] += p["diff"] > 0
        y["sum"] += p["diff"]
    out = {"n": len(pts), "wins": wins, "win_share": wins / len(pts), "mean_diff": statistics.mean(diffs),
           "median_diff": statistics.median(diffs), "trim_diff": rob["trim"], "recent": rob["recent"],
           "flags": rob["flags"],
           "years": {y: {"n": v["n"], "wins": v["wins"], "mean_diff": v["sum"] / v["n"]} for y, v in sorted(years.items())},
           "rho": {"n": len(rhos), "mean": statistics.mean(rhos) if rhos else None,
                   "positive_share": sum(r > 0 for r in rhos) / len(rhos) if rhos else None},
           "score": {"median_at_pick": statistics.median(p["score"] for p in pts),
                     "median_4w_later": statistics.median(p["score_later"] for p in pts)},
           "points": pts}
    out["verdict"] = KEEPS if out["win_share"] >= JIA_WIN and out["mean_diff"] >= JIA_MEAN else FADES
    return out


# ---- B: the rule, walked forward ----
def part_b(S: list[list[float]], rows: list[list[float]], dec: list[int], dates: list[str], grid: list[dict],
           regime_closes: list[float]) -> dict:
    n_days, b0 = len(dates), dec[0]
    days = dates[b0 + 1:]                                   # R[g] is realized on dates[g + 1]
    week_end = [dates[dec[k + 1]] if k + 1 < len(dec) else dates[-1] for k in range(len(dec))]
    rules, weekly = {}, {}
    for key, name, gate, twice in RULES:
        path, switches = walk(rows, gate, twice)
        rets, weeks = rule_returns(S, dec, path, switches, n_days)
        m = metrics(rets, days)
        m.update({"name": name, "gate": gate, "twice": twice, "switches": len(switches), "start": label(grid[path[0]]),
                  "end": label(grid[path[-1]]), "sets_used": len(set(path)),
                  "switch_log": [[dates[dec[k]], label(grid[path[k]])] for k in switches]})
        rules[key] = m
        weekly[key] = list(zip(week_end, (compound(w) for w in weeks)))
    hold = [metrics(cut(s, b0, n_days - 1), days) for s in S]
    sh = [h["sharpe"] for h in hold]
    order = sorted(range(len(S)), key=lambda i: (sh[i], i))
    mid, lo, hi = order[(len(order) - 1) // 2], order[0], order[-1]
    yrs = sorted(hold[0]["years"])

    def named(i: int) -> dict:
        return {"set": label(grid[i]), **{k: hold[i][k] for k in ("ann", "sharpe", "mdd", "years")}}

    static = {"n": len(S), "distinct_series": len({tuple(s) for s in S}),
              "sharpe": quart(sh), "ann": quart([h["ann"] for h in hold]), "mdd": quart([h["mdd"] for h in hold]),
              "years_median": {y: statistics.median(h["years"][y] for h in hold) for y in yrs},
              "best": named(hi), "worst": named(lo), "middle": named(mid)}
    weekly["hold_mid"] = list(zip(week_end, (compound(cut(S[mid], b, dec[k + 1] if k + 1 < len(dec) else n_days - 1))
                                             for k, b in enumerate(dec))))
    now = rules["now"]["sharpe"]
    beat = sum(x < now for x in sh)
    out = {"from": dates[b0], "to": dates[-1], "weeks": len(dec), "rules": rules, "static": static,
           "now_vs_static": {"gap_to_median": now - static["sharpe"]["median"], "beats": beat,
                             "beat_share": beat / len(sh), "rank": 1 + sum(x > now for x in sh)},
           "robust": {k: robust_row(v, dates[-1], backtest.COST) for k, v in weekly.items()},
           "regime_hold": {k: v for k, v in metrics([regime_closes[g + 1] / regime_closes[g] - 1
                                                     for g in range(b0, n_days - 1)], days).items() if k != "days"}}
    cands = [k for k, *_ in RULES[1:]
             if rules[k]["sharpe"] >= now + YI_GAP and rules[k]["switches"] < rules["now"]["switches"]]
    out["verdict"] = (USEFUL if out["now_vs_static"]["gap_to_median"] >= YI_GAP
                      and out["now_vs_static"]["beat_share"] >= YI_BEAT else USELESS)
    out["candidates"] = cands
    return out


def side_notes(S: list[list[float]], rows: list[list[float]], dec: list[int], dates: list[str], grid: list[dict]) -> dict:
    """Description only: how often the top set changes, and the set in today's config held throughout."""
    tops = [top(r) for r in rows]
    same = sum(a == b for a, b in zip(tops, tops[1:]))
    out = {"top_same_as_last_week": same, "top_pairs": len(tops) - 1, "top_same_share": same / (len(tops) - 1),
           "distinct_tops": len(set(tops))}
    if LIVE in grid:
        i = grid.index(LIVE)
        sh = [sharpe(cut(s, dec[0], len(dates) - 1)) for s in S]
        out["live_set"] = {"set": label(LIVE), "sharpe": sh[i], "beats": sum(x < sh[i] for x in sh), "of": len(sh),
                           "weeks_on_top": tops.count(i)}
    return out


# ---- workers (fork: the context is inherited, results come back in order) ----
_CTX: dict = {}


def _series_job(i: int) -> tuple[list[float], list[float]]:
    c = _CTX
    s = series(c["closes"], {**BASE, **c["grid"][i]}, REGIME, MAX_POS, WARMUP, c["n_days"])
    return s, [score_at(s, w, b) for w, b in zip(c["wins"], c["dec"])]


def _engine_job(job: tuple[int, int]) -> float:
    k, i = job
    c = _CTX
    a, n, _ = c["wins"][k]
    b = c["dec"][k]
    win_closes = {s: xs[a: b + 1] for s, xs in c["closes"].items()}
    cfg = {"regime_symbol": REGIME, "risk": {"max_position_pct": MAX_POS}}
    return evolve.evaluate(win_closes, {**BASE, **c["grid"][i]}, cfg, n, None)["score"]


def pmap(fn, jobs: list, procs: int) -> list:
    if procs <= 1 or "fork" not in multiprocessing.get_all_start_methods():
        return [fn(j) for j in jobs]
    with multiprocessing.get_context("fork").Pool(procs) as pool:
        return pool.map(fn, jobs, chunksize=max(1, len(jobs) // (procs * 8)))


def engine_check(rows: list[list[float]], dec: list[int], dates: list[str], grid: list[dict], wins: list,
                 how_many: int, procs: int) -> dict:
    K = len(dec)
    picks = sorted({round(j * (K - 1) / (how_many - 1)) for j in range(how_many)}) if how_many > 1 else [0]
    eng = pmap(_engine_job, [(k, i) for k in picks for i in range(len(grid))], procs)
    free = [i for i, c in enumerate(grid) if memoryless(c)]
    out, gaps_all, free_all = [], [], []
    for j, k in enumerate(picks):
        e = eng[j * len(grid): (j + 1) * len(grid)]
        gaps = [abs(x - y) for x, y in zip(e, rows[k])]
        gaps_all += gaps
        free_all += [gaps[i] for i in free]
        te, ts = top(e), top(rows[k])
        out.append({"day": dates[dec[k]], "window_days": wins[k][1], "split": wins[k][2],
                    "max_gap": max(gaps), "median_gap": statistics.median(gaps), "over_0.05": sum(g > 0.05 for g in gaps),
                    "memoryless_max_gap": max((gaps[i] for i in free), default=None),
                    "same_top": te == ts, "engine_top": label(grid[te]), "engine_top_score": e[te],
                    "slice_top": label(grid[ts]), "slice_top_score": rows[k][ts],
                    "slice_top_engine_score": e[ts],          # how far the slice pick is from the engine's best, on the engine's scores
                    "rho": spearman(e, rows[k])})
    return {"days": out, "max_gap": max(gaps_all), "median_gap": statistics.median(gaps_all),
            "memoryless_sets": len(free), "memoryless_max_gap": max(free_all, default=None),
            "same_top": sum(d["same_top"] for d in out), "of": len(out)}


# ---- one universe ----
def study(name: str, symbols: list[str], prices: dict, dates: list[str], grid: list[dict], engine_days: int,
          procs: int, history_days: int = HISTORY_DAYS) -> dict:
    closes = {s: prices[s] for s in symbols}
    dec = decision_days(dates, history_days)
    wins = [window(dates, b, history_days) for b in dec]
    _CTX.clear()
    _CTX.update({"closes": closes, "grid": grid, "n_days": len(dates), "dec": dec, "wins": wins})
    got = pmap(_series_job, list(range(len(grid))), procs)
    S = [g[0] for g in got]
    rows = [[g[1][k] for g in got] for k in range(len(dec))]    # rows[k][i]: set i's score on decision day k
    return {"name": name, "symbols": symbols, "sets": len(grid),
            "decisions": {"n": len(dec), "first": dates[dec[0]], "last": dates[dec[-1]],
                          "window_days": [min(w[1] for w in wins), max(w[1] for w in wins)]},
            "engine": engine_check(rows, dec, dates, grid, wins, engine_days, procs),
            "a": part_a(S, rows, dec, dates),
            "b": part_b(S, rows, dec, dates, grid, closes[REGIME]),
            "notes": side_notes(S, rows, dec, dates, grid)}


# ---- prices ----
def load_prices(path: Path = PRICES) -> tuple[list[str], dict[str, list[float]]]:
    """Symbols with a close on every day START .. END, on the regime symbol's calendar."""
    raw = json.loads(path.read_text())
    cal = [d for d in raw[REGIME]["d"] if START <= d <= END]
    out = {}
    for s, v in raw.items():
        m = dict(zip(v["d"], v["c"]))
        xs = [m.get(d) for d in cal]
        if all(x is not None and x > 0 for x in xs):
            out[s] = [float(x) for x in xs]
    return cal, out


def alt_universe(prices: dict, main: list[str], n: int = N_ALT) -> list[str]:
    return sorted(s for s in prices if s not in main)[:n] + [REGIME]


def digest(dates: list[str], prices: dict, symbols: list[str]) -> str:
    h = hashlib.sha256(json.dumps([dates, {s: prices[s] for s in sorted(symbols)}]).encode())
    return h.hexdigest()[:16]


def basis(dates: list[str], prices: dict, symbols: list[str]) -> dict:
    """What kind of prices these are, checked with robust.price_basis against the raw prices already in the repo:
    official closing-auction prices (recent weeks), the day book's raw SPY closes (2015-12 on), and the days a stock
    split (a raw series drops by the split ratio that day)."""
    idx = {d: i for i, d in enumerate(dates)}
    out: dict = {}
    if AUCTIONS.exists():
        auc = json.loads(AUCTIONS.read_text())
        pairs = [(d, s, float(v["close"]), prices[s][idx[d]]) for s in symbols if isinstance(auc.get(s), dict)
                 for d, v in auc[s].items() if d in idx and isinstance(v, dict) and v.get("close")]
        bad = robust.price_basis(pairs)
        near = robust.price_basis(pairs, tol=0.01)
        out["auction"] = {"pairs": len(pairs), "symbols": len({p[1] for p in pairs}), "off": len(bad),
                          "off_1pct": len(near), "off_1pct_days": sorted({x["day"] for x in near}),
                          "worst": max(([abs(x["ratio"] - 1), x["symbol"], x["day"]] for x in near), default=None),
                          "from": min((p[0] for p in pairs), default=None), "to": max((p[0] for p in pairs), default=None),
                          "max_gap": max((abs(p[2] / p[3] - 1) for p in pairs), default=None)}
    if DAYBOOK.exists():
        cards = json.loads(DAYBOOK.read_text()).get("cards", [])
        pairs = [(c["day"], REGIME, float(c["c"]), prices[REGIME][idx[c["day"]]]) for c in cards if c["day"] in idx]
        bad = robust.price_basis(pairs)
        out["spy_raw"] = {"pairs": len(pairs), "off": len(bad), "first_day": pairs[0][0] if pairs else None,
                          "first_ratio": pairs[0][2] / pairs[0][3] if pairs else None,
                          "last_off_day": max((b["day"] for b in bad), default=None)}
    if CORPORATE.exists():
        splits = [x for x in json.loads(CORPORATE.read_text()).get("splits", [])
                  if x["symbol"] in symbols and idx.get(x["day"], 0) > 0]
        pairs = [(x["day"], x["symbol"], prices[x["symbol"]][idx[x["day"]] - 1], prices[x["symbol"]][idx[x["day"]]])
                 for x in splits]
        bad = robust.price_basis(pairs, tol=0.25)
        out["splits"] = {"n": len(pairs), "jumps": len(bad),
                         "max_move": max((abs(p[3] / p[2] - 1) for p in pairs), default=None)}
    return out


# ---- the whole page ----
def rounded(x, nd: int = 6):
    if isinstance(x, float):
        return round(x, nd)
    if isinstance(x, dict):
        return {k: rounded(v, nd) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [rounded(v, nd) for v in x]
    return x


def combine(main: dict, alt: dict) -> dict:
    a_same = main["a"]["verdict"] == alt["a"]["verdict"]
    b_same = main["b"]["verdict"] == alt["b"]["verdict"]
    names = {k: nm for k, nm, *_ in RULES}
    each = ["候选：" + "、".join(names[k] for k in u["b"]["candidates"]) if u["b"]["candidates"] else NO_CANDIDATE
            for u in (main, alt)]
    return {"a": main["a"]["verdict"] if a_same else MIXED, "b": main["b"]["verdict"] if b_same else MIXED,
            "a_each": [main["a"]["verdict"], alt["a"]["verdict"]], "b_each": [main["b"]["verdict"], alt["b"]["verdict"]],
            "candidates_each": [main["b"]["candidates"], alt["b"]["candidates"]], "gate_each": each,
            "gate": each[0] if sorted(main["b"]["candidates"]) == sorted(alt["b"]["candidates"]) else MIXED}


def build(dates: list[str], prices: dict, main: list[str], grid: list[dict], procs: int,
          engine_days: tuple[int, int] = ENGINE_DAYS, history_days: int = HISTORY_DAYS, with_basis: bool = True) -> dict:
    alt = alt_universe(prices, main)
    rep = {"day": DAY, "prices": {"file": "research/blackbox/prices.json", "from": dates[0], "to": dates[-1],
                                  "days": len(dates), "digest": digest(dates, prices, sorted(set(main) | set(alt)))},
           "basis": basis(dates, prices, sorted(set(main) | set(alt))) if with_basis else {},
           "params": {"warmup": WARMUP, "train_fraction": TRAIN_FRACTION, "min_improvement": MIN_IMPROVEMENT,
                      "history_days": history_days, "cost": backtest.COST, "switch_cost": SWITCH_COST, "step": STEP,
                      "base": BASE, "regime": REGIME, "max_pos": MAX_POS, "sets": len(grid),
                      "jia": [JIA_WIN, JIA_MEAN], "yi": [YI_GAP, YI_BEAT]},
           "reading": READING,
           "main": study("主账户股票池", main, prices, dates, grid, engine_days[0], procs, history_days),
           "alt": study("另一批标的", alt, prices, dates, grid, engine_days[1], procs, history_days)}
    rep["verdict"] = combine(rep["main"], rep["alt"])
    return rounded(rep)


# ---- report ----
def pct(x, d: int = 1) -> str:
    return "—" if x is None else f"{x * 100:+.{d}f}%"


def share(x, d: int = 0) -> str:
    return "—" if x is None else f"{x * 100:.{d}f}%"


def num(x, d: int = 2) -> str:
    return "—" if x is None else f"{x:.{d}f}"


def report(rep: dict) -> str:
    M, A, V, P, B = rep["main"], rep["alt"], rep["verdict"], rep["params"], rep["basis"]
    both = (M, A)
    L = [f"# 进化每周从几百组参数里取「最好的一组」——这件事本身有没有用（每日实验 8，{DAY}）", "",
         "探索档，结果是**线索**，只记录：不下单、不改 `config/`、不改 `hero/evolve.py`。", "",
         "## 结论（按事先写的读法）", ""]
    L += [f"- **甲（「最好」留不留得住）：{V['a']}**（主账户股票池：{V['a_each'][0]}；另一批标的：{V['a_each'][1]}）。",
          f"- **乙（规则本身）：{V['b']}**（主账户股票池：{V['b_each'][0]}；另一批标的：{V['b_each'][1]}）。",
          f"- **换一种门槛：{V['gate']}**（主账户股票池：{V['gate_each'][0]}；另一批标的：{V['gate_each'][1]}）。",
          f"- 先说一条要紧的不足：这里的「最高分」是从一条连续收益上切出来的分数，抽查的 {M['engine']['of'] + A['engine']['of']} 个决定日里，"
          f"和引擎真正会选的是同一组的只有 {M['engine']['same_top'] + A['engine']['same_top']} 个（见「对引擎那一遍」）。"
          "所以这页量的是「这一类规则」，不是引擎逐周的原样重放。", ""]
    for u in both:
        a, b = u["a"], u["b"]
        nv, now = b["now_vs_static"], b["rules"]["now"]
        L.append(f"- {u['name']}：最高分那组之后 4 周跑赢 {u['sets']} 组中位数 {a['wins']}/{a['n']} 次（{share(a['win_share'])}，线 ≥60%），"
                 f"平均每 4 周 {pct(a['mean_diff'], 2)}（线 ≥+0.5 个点），中位 {pct(a['median_diff'], 2)}，去掉最好 {DROP} 次 {pct(a['trim_diff'], 2)}。"
                 f"现在的规则夏普 {num(now['sharpe'])}，「不换」的 {b['static']['n']} 组中位数 {num(b['static']['sharpe']['median'])}，"
                 f"差 {nv['gap_to_median']:+.2f}（线 ≥+0.10）；跑赢其中 {nv['beats']} 组（{share(nv['beat_share'])}，线 ≥60%），排第 {nv['rank']}。")
    L += ["", "## 做法", "",
          f"- 数据：`research/blackbox/prices.json` 的日线收盘，{rep['prices']['from']} 到 {rep['prices']['to']} 共 {rep['prices']['days']:,} 天，不取新数据。"
          f"没有宏观四只的历史，`macro_scale` 0.5 的一半和引擎一样跳过，所以是 {P['sets']} 组（`itertools.product` 的顺序）。",
          f"- 每组先在整段历史上跑一遍（从第 {P['warmup']} 天起，照 `backtest.run`：`momentum.target_weights` 给权重、`held` = 前一天持有的、扣 {P['cost']:.2%} × 换手），存下逐日收益。",
          f"- 决定日 = 每周最后一个交易日，{M['decisions']['first']} 到 {M['decisions']['last']} 共 {M['decisions']['n']} 个；"
          f"窗口 = 决定日之前 {P['history_days']} 个日历日内的交易日（含当天，{M['decisions']['window_days'][0]}–{M['decisions']['window_days'][1]} 天），"
          f"前 {P['warmup']} 天预热，其余 {P['train_fraction']:.0%} 训练、剩下验证，分数 = 两段夏普里低的（`hero.indicators.sharpe`），从逐日收益切片算。"
          "打分只用到决定日当天收盘为止的收益，之后拿的收益从下一个交易日起。",
          f"- 甲：每隔 {P['step']} 周取一个决定日，最高分那组（并列取顺序靠前的）之后 {P['step']} 周的累计收益，减去全部组同一段累计收益的中位数；平了不算赢。",
          f"- 乙：从第一个决定日起逐周走，起点都是那天的最高分组。每换一次在换的第二天扣 {P['switch_cost'] * 1e4:.0f} 个基点。"
          "「最高分」照引擎的写法：从手上这组起，按顺序严格大于才替换。「连续两周」= 这周和上周对手上这组都是同一组最高、且两次都高出 0.15。",
          f"- 另一批标的：`prices.json` 里整段都有、不在股票池里的，按字母顺序前 {N_ALT} 只加 SPY：{'、'.join(A['symbols'])}。", "",
          "## 价格口径", ""]
    if B.get("spy_raw"):
        s = B["spy_raw"]
        L.append(f"- 用 `robust.price_basis` 对仓库里已有的原始价：每日档案的 SPY 原始收盘（{s['first_day']} 起 {s['pairs']:,} 天）里有 {s['off']:,} 天和这份价格差 3% 以上"
                 f"（第一天原始价是它的 {num(s['first_ratio'], 3)} 倍，最后一个超线的日子 {s['last_off_day']}）——越早差得越多，是分红往回调过的价。")
    if B.get("splits"):
        s = B["splits"]
        L.append(f"- 拆股日（`data/broker/corporate.json`，两批标的里 {s['n']} 次）当天对前一天变动超过 25% 的有 {s['jumps']} 次（最大 {share(s['max_move'], 1)}）——拆股也调过。")
    if B.get("auction"):
        s = B["auction"]
        w = s["worst"]
        L.append(f"- 最近一段（{s['from']} 到 {s['to']}，{s['symbols']} 只 {s['pairs']:,} 个）对官方收盘竞价价：差 3% 以上的 {s['off']} 个、差 1% 以上的 {s['off_1pct']} 个"
                 + (f"，全在 {'、'.join(s['off_1pct_days'])}（最大 {w[1]} {share(w[0], 1)}）。**这份价格的最后一天不是收盘价**（像是盘中取的）；"
                    "它只进乙的最后一天收益，不进任何一次打分，也不进甲。" if w else "。"))
    L += ["- 所以这份是拆股和分红都调过的收盘价（`hero/blackbox.py` 写的是 Yahoo 调整价）；引擎每周六取的是券商 `adjustment=all` 的日线，同一类口径、不是同一家。"
          "本页只用这一份价格，没有和原始价、分钟线混着比。", "",
          "## 读法（`notes/experiments.md` 12-12 晚那一行，原样）", "", "> " + rep["reading"], "",
          "## 对引擎那一遍", "",
          "抽几个决定日，全部组逐组调用真正的 `evolve.evaluate`（传窗口里的收盘价），和切片算的分数比（差 = 分数差的绝对值）。", "",
          "| 标的 | 决定日 | 窗口天数 | 最大差 | 中位差 | 差 >0.05 的组数 | 没有记忆的组最大差 | 两边分数的秩相关 | 最高分是不是同一组 | 引擎的最高分 | 切片的最高分（它在引擎里的分） |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for u in both:
        for d in u["engine"]["days"]:
            L.append(f"| {u['name']} | {d['day']} | {d['window_days']} | {num(d['max_gap'], 3)} | {num(d['median_gap'], 3)} | {d['over_0.05']} | {num(d['memoryless_max_gap'], 3)} | {num(d['rho'], 3)} | "
                     f"{'是' if d['same_top'] else '否'} | {d['engine_top']} {num(d['engine_top_score'])} | "
                     f"{d['slice_top']} {num(d['slice_top_score'])}（{num(d['slice_top_engine_score'])}） |")
    L += ["", f"合起来：主账户股票池 {M['engine']['of']} 个决定日里最高分同一组 {M['engine']['same_top']} 个，最大差 {num(M['engine']['max_gap'], 3)}、中位差 {num(M['engine']['median_gap'], 3)}；"
          f"另一批 {A['engine']['of']} 个里 {A['engine']['same_top']} 个，最大差 {num(A['engine']['max_gap'], 3)}、中位差 {num(A['engine']['median_gap'], 3)}。"
          "**差得不小，最高分多半不是同一组。**下标没错位：没有记忆的那些组（RSI 上限对持有的也算、`rank_buffer` 0、`group_cap` 0，"
          f"共 {M['engine']['memoryless_sets']} 组）最大只差 {num(M['engine']['memoryless_max_gap'], 3)}（另一批 {num(A['engine']['memoryless_max_gap'], 3)}），就是起跑那天多的一笔进场成本。"
          "差别全在有记忆的组：引擎在窗口第 210 天和切分点各从空仓起跑一次，RSI 只管进场的组在起跑那天买不进正热的票（连续跑的那条是早就拿着的），"
          "`rank_buffer` 和 `group_cap` 也都先照顾已经持有的；验证段只有 160 多天，起跑差一步，夏普能差出 0.5 到 1。", "",
          "## 甲：最高分那组之后 4 周", "",
          f"| 标的 | 次数 | 跑赢中位数 | 平均差 | 中位差 | 去掉最好 {DROP} 次 | 最近 3 个月（次数） | 秩相关平均 | 秩相关为正 | 最高分当时 → 4 周后（中位） | 判定 |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for u in both:
        a = u["a"]
        rec = f"{pct(a['recent'][0], 2)}（{a['recent'][1]}）" if a["recent"] else "—"
        L.append(f"| {u['name']} | {a['n']} | {a['wins']}（{share(a['win_share'])}） | {pct(a['mean_diff'], 2)} | {pct(a['median_diff'], 2)} | {pct(a['trim_diff'], 2)} | {rec} | "
                 f"{a['rho']['mean']:+.3f} | {share(a['rho']['positive_share'])} | {num(a['score']['median_at_pick'])} → {num(a['score']['median_4w_later'])} | **{a['verdict']}** |")
    yrs = sorted(set(M["a"]["years"]) | set(A["a"]["years"]))
    L += ["", "各年份（次数 / 跑赢 / 平均差）：", "", "| 标的 | " + " | ".join(yrs) + " |", "|---|" + "---|" * len(yrs)]
    for u in both:
        cells = [f"{v['n']} / {v['wins']} / {pct(v['mean_diff'], 2)}" if (v := u["a"]["years"].get(y)) else "—" for y in yrs]
        L.append(f"| {u['name']} | " + " | ".join(cells) + " |")
    L += ["", "秩相关 = 同一个决定日上，各组的分数和它之后 4 周收益的排名相关（只描述，不设线）。"
          "「最高分当时 → 4 周后」是同一组隔 4 周再打一次的分（只描述）。", ""]
    for u in both:
        b = u["b"]
        st = b["static"]
        yrs = sorted(b["rules"]["now"]["years"])
        L += [f"## 乙：逐周往前走——{u['name']}（{b['from']} 到 {b['to']}，{b['weeks']} 周）", "",
              "| 做法 | 年化 | 夏普 | 最大回撤 | 换了几次 | " + " | ".join(yrs) + " |", "|---|---|---|---|---|" + "---|" * len(yrs)]
        for key, name, *_ in RULES:
            r = b["rules"][key]
            L.append(f"| {name} | {pct(r['ann'])} | {num(r['sharpe'])} | {pct(r['mdd'])} | {r['switches']} | " + " | ".join(pct(r["years"][y], 0) for y in yrs) + " |")
        L.append(f"| 不换：{st['n']} 组的中位数 | {pct(st['ann']['median'])} | {num(st['sharpe']['median'])} | {pct(st['mdd']['median'])} | 0 | "
                 + " | ".join(pct(st["years_median"][y], 0) for y in yrs) + " |")
        L.append(f"| 不换：四分位（下 / 上） | {pct(st['ann']['q1'])} / {pct(st['ann']['q3'])} | {num(st['sharpe']['q1'])} / {num(st['sharpe']['q3'])} | "
                 f"{pct(st['mdd']['q1'])} / {pct(st['mdd']['q3'])} | 0 | " + " | ".join("" for _ in yrs) + " |")
        for nm, k in (("最好", "best"), ("最差", "worst")):
            r = st[k]
            L.append(f"| 不换：夏普{nm}的一组（{r['set']}） | {pct(r['ann'])} | {num(r['sharpe'])} | {pct(r['mdd'])} | 0 | " + " | ".join(pct(r["years"][y], 0) for y in yrs) + " |")
        r = b["regime_hold"]
        L.append(f"| 对照：SPY 拿着不动 | {pct(r['ann'])} | {num(r['sharpe'])} | {pct(r['mdd'])} | 0 | " + " | ".join(pct(r["years"][y], 0) for y in yrs) + " |")
        nv, now = b["now_vs_static"], b["rules"]["now"]
        cand = "、".join(dict((k, n) for k, n, *_ in RULES)[c] for c in b["candidates"]) or "没有"
        L += ["", f"现在的规则夏普 {num(now['sharpe'])}，比「不换」的中位数 {nv['gap_to_median']:+.2f}，跑赢 {st['n']} 组里的 {nv['beats']} 组（{share(nv['beat_share'])}），排第 {nv['rank']} → **{b['verdict']}**。"
              f"候选（夏普比现在的规则高 ≥0.10 且换得更少）：{cand}。"
              f"现在的规则一共用过 {now['sets_used']} 组，起点 {now['start']}，最后拿着 {now['end']}。"
              f"四分位每一列各取各的，不是同一组；{st['n']} 组里逐日收益不同的有 {st['distinct_series']} 组。{yrs[0]} 从第一个决定日算起，{yrs[-1]} 到 {b['to']}。", ""]
    L += ["## 稳健性（乙的逐周收益交给 `hero/robust.py`）", "",
          f"| 标的 | 做法 | 周数 | 平均每周 | 去掉最好 {DROP} 周 | 中位数 | 赚钱的周 | 最近 3 个月（周数） | 提醒 |", "|---|---|---|---|---|---|---|---|---|"]
    names = {k: n for k, n, *_ in RULES} | {"hold_mid": "不换（夏普居中的一组）"}
    for u in both:
        for k, nm in names.items():
            s = u["b"]["robust"][k]
            rec = f"{pct(s['recent'][0], 2)}（{s['recent'][1]}）" if s["recent"] else "—"
            L.append(f"| {u['name']} | {nm} | {s['n']} | {pct(s['mean'], 2)} | {pct(s['trim'], 2)} | {pct(s['median'], 2)} | {share(s['win'])} | {rec} | {'；'.join(s['flags']) or '—'} |")
    L += ["", f"各年份见上面两张表（按年复利）。`robust.py` 的「多付成本」这里按每周来回各多 {P['cost']:.2%} 传的；它「各年份不一致」「最近 3 个月相反」两条提醒的线是 5 个点，"
          "为期权那种一笔几十个点的收益定的，周收益碰不到，所以「提醒」一列空着不等于没问题——年份之间的差别看上面的表。", "",
          "## 顺带（只描述，不下结论）", ""]
    for u in both:
        n = u["notes"]
        line = (f"- {u['name']}：最高分那组和上一周是同一组的有 {n['top_same_as_last_week']}/{n['top_pairs']} 周（{share(n['top_same_share'])}），"
                f"{u['decisions']['n']} 周里当过最高分的一共 {n['distinct_tops']} 组。")
        if n.get("live_set"):
            v = n["live_set"]
            line += f"配置里现在这组（{v['set']}）从头拿到尾夏普 {num(v['sharpe'])}，跑赢 {v['of']} 组里的 {v['beats']} 组，当过 {v['weeks_on_top']} 周最高分。"
        L.append(line)
    L += ["", "## 不足", "",
          f"- 价格到 {rep['prices']['to']} 为止：最近两次换参数（12-05、12-12 两个周六）不在里面，起因的那次「验证分一周 1.03 → 0.03」这里看不到。"
          "最后一天的价不是收盘价（见「价格口径」），只影响乙的最后一天。",
          f"- {P['sets']} 组不是引擎实际搜的 648 组：没有宏观四只的历史，`macro_scale` 0.5 的一半没测。",
          f"- **逐日收益切片是近似，而且差得不小**：引擎在每个窗口里从空仓起跑两次，这里是一条从头跑到尾的收益。抽查的 {M['engine']['of'] + A['engine']['of']} 个决定日里最高分是同一组的只有 "
          f"{M['engine']['same_top'] + A['engine']['same_top']} 个，有记忆的组分数最多差 {num(max(M['engine']['max_gap'], A['engine']['max_gap']), 2)}。"
          "所以甲、乙里「最高分那组」经常不是引擎那一周真会选的组；这页的结论是对「用连续收益打分的同一条规则」下的，没有为此改做法。"
          f"要原样重放，得每个决定日对 {P['sets']} 组都调一次 `evolve.evaluate`（只做甲的 {M['a']['n']} 个决定日四核约一刻钟，乙的全部 {M['decisions']['n']} 周约一小时），这次没做——12-13 另外补做了，见 `research/2026-12-13-evolve-replay.md`（`hero/research_evolve_replay.py`）。",
          f"- 每换一次扣 {P['switch_cost'] * 1e4:.0f} 个基点是估的（换手 1.6 × {P['cost']:.2%}，最不利）；真实的换手多半更小，所以这一项对「换」偏严。",
          "- 只有一种策略（趋势过滤的截面动量）、2018–2026 一段历史；这段里大型科技一路领涨，「不换」里靠前的组吃的是同一件事。",
          f"- 甲的 4 周窗口只有 {M['a']['n']} 个，互不重叠但前后相关；起点换一周，数会动。",
          f"- 另一批标的里只有 SPY 在 `momentum.GROUPS` 里，`group_cap` 不起作用：{A['sets']} 组里逐日收益不同的只有 {A['b']['static']['distinct_series']} 组，等于每组重复三遍；百分比不受影响，「组数」要除以三看。"
          "这批是今天还在名单上的大公司，有幸存者偏差。",
          "- 价格是 Yahoo 的调整价，引擎用的是券商的调整价；两家的分红调整会有小差别，没有对过。",
          "- 引擎周六跑、窗口从周六往回数 1,095 天；这里从决定日（多半是周五）往回数，窗口起点可能差一个交易日。",
          "- 「连续两周」的写法是我按读法那一句定的（上周和这周都对着手上这一组比）；别的写法没试。", "",
          "## 重算", "",
          "`python3 -m hero.research_evolve_persist`（四核两分多钟）；`--check` 重算后和本页的 json 逐数比对；`--selftest` 用造的价格验下标、分数、换的规则、成本和不偷看。", ""]
    return "\n".join(L)


def compute(procs: int) -> tuple[dict, str, str]:
    dates, prices = load_prices()
    missing = [s for s in UNIVERSE if s not in prices]
    if missing:
        raise SystemExit(f"prices.json 里缺：{missing}")
    rep = build(dates, prices, UNIVERSE, combos(), procs)
    return rep, json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n", report(rep)


def diff_leaves(a, b, path: str = "", out: list | None = None, tol: float = 1e-9) -> list[str]:
    out = [] if out is None else out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append(f"{path}/{k}: 只有一边有")
            else:
                diff_leaves(a[k], b[k], f"{path}/{k}", out, tol)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: 长度 {len(a)} != {len(b)}")
        else:
            for i, (x, y) in enumerate(zip(a, b)):
                diff_leaves(x, y, f"{path}[{i}]", out, tol)
    elif isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        if abs(a - b) > tol:
            out.append(f"{path}: {a} != {b}")
    elif a != b:
        out.append(f"{path}: {a!r} != {b!r}")
    return out


# ---- selftest ----
def synth(n_days: int = 1150, n_syms: int = 8, seed: int = 7) -> tuple[list[str], dict[str, list[float]]]:
    """Made-up prices on a made-up calendar (weekdays, a few holidays, one of them a Friday). Fixed seed."""
    rng = random.Random(seed)
    skip = {"2015-04-03", "2015-07-03", "2016-03-25", "2016-11-24", "2017-04-14", "2018-03-30"}
    dates, d = [], date(2015, 1, 2)
    while len(dates) < n_days:
        if d.weekday() < 5 and d.isoformat() not in skip:
            dates.append(d.isoformat())
        d += timedelta(days=1)
    prices = {}
    for j in range(n_syms):
        x, xs = 50.0 + 10 * j, []
        drift, vol = 0.0002 + 0.0001 * j, 0.008 + 0.002 * (j % 4)
        for i in range(n_days):
            wave = 0.0015 * (1 if (i // (90 + 15 * j)) % 2 == 0 else -1)
            x *= 1 + drift + wave + rng.gauss(0, vol)
            xs.append(round(x, 4))
        prices[REGIME if j == 0 else f"S{j:02d}"] = xs
    return dates, prices


def selftest() -> int:
    fails = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + note if note and not cond else ''}")
        if not cond:
            fails.append(name)

    grid = combos()
    ok("a. 324 sets, in the engine's order, none with macro_scale 0.5; today's config is one of them",
       len(grid) == 324 and all(c["macro_scale"] == 1.0 for c in grid) and LIVE in grid
       and grid[0] == dict(zip(GRID, [v[0] for v in GRID.values()])) | {"macro_scale": 1.0}
       and max(max(GRID["momentum_lookback"]) + 1, max(GRID["trend_sma"]), momentum.REGIME_SMA) < TAIL)

    dates, prices = synth()
    n = len(dates)
    free = {**BASE, **LIVE}                                             # no memory: held never changes the picks
    sticky = {**BASE, **LIVE, "rank_buffer": 4, "rsi_applies_to_holdings": False, "top_n": 3}
    for nm, p in (("state-free", free), ("sticky", sticky)):
        s = series(prices, p, REGIME, MAX_POS, WARMUP, n)
        full = series(prices, p, REGIME, MAX_POS, WARMUP, n, tail=None)
        r = backtest.run(prices, p, REGIME, MAX_POS, WARMUP, n)
        ok(f"b. series() is backtest.run day by day ({nm}): same days, same Sharpe to the last bit; the short tail changes nothing",
           len(s) == r["days"] == n - 1 - WARMUP and sharpe(s) == r["sharpe"] and s == full
           and abs(compound(s) - r["total_return"]) < 1e-12)

    dec = decision_days(dates)
    we = week_ends(dates)
    iso = [date.fromisoformat(d).isocalendar()[:2] for d in dates]
    ok("c. decision days: the last trading day of each week (a Thursday before a made-up Friday holiday), never the last "
       "day of the data, the first one three calendar years in",
       all(iso[i] != iso[i + 1] for i in we) and len(we) == len(set(iso)) - 1 and n - 1 not in we
       and dates.index("2016-03-24") in we and dates.index("2016-03-28") not in we
       and (date.fromisoformat(dates[dec[0]]) - date.fromisoformat(dates[0])).days >= HISTORY_DAYS
       and we[we.index(dec[0]) - 1] not in dec and dec == sorted(dec) and len(dec) > 20)

    b = dec[5]
    a, wn, split = window(dates, b)
    lo_day = (date.fromisoformat(dates[b]) - timedelta(days=HISTORY_DAYS)).isoformat()
    ok("d. window: every trading day within 3 x 365 calendar days before T, T included; the split is evolve.evaluate's",
       dates[a] >= lo_day and (a == 0 or dates[a - 1] < lo_day) and wn == b - a + 1
       and split == WARMUP + int((wn - WARMUP) * TRAIN_FRACTION) and WARMUP < split < wn)

    # index alignment against the real engine: with a state-free set the engine's two runs differ from the slices
    # only in their first day (the entry turnover), so day 2 on must match to the last bit
    wc = {s: xs[a: b + 1] for s, xs in prices.items()}
    s_free = series(prices, free, REGIME, MAX_POS, WARMUP, n)
    tr_e = series(wc, free, REGIME, MAX_POS, WARMUP, split)             # what backtest.run(.., WARMUP, split) books
    va_e = series(wc, free, REGIME, MAX_POS, split, wn)                 # what backtest.run(.., split, n) books
    tr_s, va_s = cut(s_free, a + WARMUP, a + split - 1), cut(s_free, a + split, b)
    cfg = {"regime_symbol": REGIME, "risk": {"max_position_pct": MAX_POS}}
    ev = evolve.evaluate(wc, free, cfg, wn, None)
    ok("e. slices line up with the engine's two runs: same lengths, identical from the second day on, the first day "
       "differs by at most the entry cost; the day split - 1 -> split is in neither",
       len(tr_s) == len(tr_e) == ev["train"]["days"] and len(va_s) == len(va_e) == ev["val"]["days"]
       and tr_s[1:] == tr_e[1:] and va_s[1:] == va_e[1:]
       and 0 <= tr_s[0] - tr_e[0] <= backtest.COST * 1.0 + 1e-15 and 0 <= va_s[0] - va_e[0] <= backtest.COST * 1.0 + 1e-15
       and len(tr_s) + len(va_s) == wn - WARMUP - 2
       and sharpe(tr_e) == ev["train"]["sharpe"] and sharpe(va_e) == ev["val"]["sharpe"],
       f"{len(tr_s)} {ev['train']['days']} {len(va_s)} {ev['val']['days']}")
    ok("f. score = min(train Sharpe, validation Sharpe), and it is the engine's score up to the two entry days",
       score_at(s_free, (a, wn, split), b) == min(sharpe(tr_s), sharpe(va_s))
       and ev["score"] == min(ev["train"]["sharpe"], ev["val"]["sharpe"])
       and abs(score_at(s_free, (a, wn, split), b) - ev["score"]) < 0.05,
       f"{score_at(s_free, (a, wn, split), b)} vs {ev['score']}")
    fake = [float(i) for i in range(n - 1 - WARMUP)]                    # fake[g - WARMUP] = g - WARMUP
    ok("f. cut() is indexed by the day the return starts on, and refuses to reach before the warm-up",
       cut(fake, WARMUP, WARMUP + 3) == [0.0, 1.0, 2.0] and cut(fake, b - 1, b) == [float(b - 1 - WARMUP)]
       and _raises(lambda: cut(fake, WARMUP - 1, WARMUP + 3)))

    # no peeking
    s0 = score_at(s_free, (a, wn, split), b)
    after = list(s_free)
    for g in range(b, n - 1):
        after[g - WARMUP] = 9.0
    before = list(s_free)
    before[b - 1 - WARMUP] += 0.05
    ok("g. no peeking: a score at T ignores every return from R[b] on (T -> T + 1 and later) and does read R[b - 1], "
       "the return that ends at T's close",
       score_at(after, (a, wn, split), b) == s0 and score_at(before, (a, wn, split), b) != s0)
    bent = {s: xs[: b + 1] + [x * 3 for x in xs[b + 1:]] for s, xs in prices.items()}
    s_bent = series(bent, sticky, REGIME, MAX_POS, WARMUP, n)
    s_stk = series(prices, sticky, REGIME, MAX_POS, WARMUP, n)
    ok("g. no peeking in the series: prices after T change nothing up to R[b - 1], and do change R[b]",
       cut(s_bent, WARMUP, b) == cut(s_stk, WARMUP, b) and s_bent[b - WARMUP] != s_stk[b - WARMUP])
    S2 = [[0.0] * (n - 1 - WARMUP), [0.0] * (n - 1 - WARMUP)]
    S2[0][dec[0] - WARMUP] = 0.5                                        # T -> T + 1 for the first decision day
    S2[0][dec[0] - 1 - WARMUP] = -0.9                                   # the day that ends at T: not part of "after"
    S2[0][dec[STEP] - WARMUP] = 0.7                                     # belongs to the next four weeks
    rows2 = [[1.0, 0.0] for _ in dec]
    pa = part_a(S2, rows2, dec, dates)
    ok("g. A: the four weeks after T start at T + 1 and stop at the fourth week end",
       abs(pa["points"][0]["best_fwd"] - 0.5) < 1e-12 and abs(pa["points"][1]["best_fwd"] - 0.7) < 1e-12
       and pa["points"][0]["day"] == dates[dec[0]] and pa["points"][0]["to"] == dates[dec[STEP]]
       and pa["n"] == len(range(0, len(dec) - STEP, STEP)))
    L = n - 1 - WARMUP
    r3 = [[1.0, 0.5, 0.0] for _ in dec]
    big, thin = part_a([[0.001] * L, [0.0] * L, [-0.001] * L], r3, dec, dates), part_a([[0.0001] * L, [0.0] * L, [-0.0001] * L], r3, dec, dates)
    ok("g. A: a tie with the median is not a win; the verdict needs both lines (>=60% of the times and >=0.5 points)",
       part_a([[0.0] * L] * 3, [[1.0, 1.0, 1.0] for _ in dec], dec, dates)["wins"] == 0
       and pa["wins"] == 2 and pa["verdict"] == FADES and pa["mean_diff"] >= JIA_MEAN
       and big["win_share"] == 1 and big["mean_diff"] >= JIA_MEAN and big["verdict"] == KEEPS
       and thin["win_share"] == 1 and 0 < thin["mean_diff"] < JIA_MEAN and thin["verdict"] == FADES
       and abs(big["rho"]["mean"] - 1) < 1e-12 and big["rho"]["positive_share"] == 1)

    # the rule
    ok("h. top(): the first of equal scores; a tie never replaces the live set; strictly higher does",
       top([1.0, 1.0, 0.5]) == 0 and top([0.5, 2.0, 2.0]) == 1 and top([1.0, 1.0], current=1) == 1
       and top([1.0, 1.0 + 1e-12], current=0) == 1 and top([3.0, 1.0, 2.0], current=2) == 0)
    rows = [[1.0, 0.0, 0.0], [1.0, 1.1, 0.0], [1.0, 1.15, 0.0], [1.0, 1.2, 1.2], [0.0, 1.2, 1.35], [0.0, 1.2, 1.36]]
    ok("h. walk(): starts on the top set; switches only at >= held + gate; a tie keeps the held set",
       walk(rows, 0.15) == ([0, 0, 1, 1, 2, 2], [2, 4]) and walk(rows, 0.35) == ([0, 0, 0, 0, 2, 2], [4])
       and walk(rows, 0.0) == ([0, 1, 1, 1, 2, 2], [1, 4]) and walk([[1.0, 1.0]] * 4, 0.0) == ([0, 0, 0, 0], []))
    rows_t = [[1.0, 0.0, 0.0], [1.0, 1.2, 0.0], [1.0, 0.0, 1.2], [1.0, 0.0, 1.2], [1.0, 1.1, 1.2], [1.0, 1.3, 0.0], [1.0, 1.3, 0.0]]
    ok("h. two weeks running: the same top set, +gate both times, against the set held now",
       walk(rows_t, 0.15, twice=True) == ([0, 0, 0, 2, 2, 2, 1], [3, 6])
       and walk([[1.0, 0.0], [1.0, 1.1], [1.0, 1.2]], 0.15, twice=True) == ([0, 0, 0], []))

    # the cost of a switch
    flat = [[0.0] * (n - 1 - WARMUP) for _ in range(3)]
    path, sw = walk(rows + [rows[-1]] * (len(dec) - len(rows)), 0.15)
    rets, weeks = rule_returns(flat, dec, path, sw, n)
    ok("i. one switch, one charge, on the first day after the decision day; nothing else moves",
       len(rets) == n - 1 - dec[0] and [i for i, r in enumerate(rets) if r != 0] == [dec[k] - dec[0] for k in sw]
       and all(rets[dec[k] - dec[0]] == -SWITCH_COST for k in sw)
       and abs(compound(rets) - ((1 - SWITCH_COST) ** 2 - 1)) < 1e-15 and len(weeks) == len(dec)
       and sum(len(w) for w in weeks) == len(rets) and rule_returns(flat, dec, [0] * len(dec), [], n)[0] == [0.0] * len(rets))
    two = [[0.01] * (n - 1 - WARMUP), [-0.02] * (n - 1 - WARMUP)]
    rets2, _ = rule_returns(two, dec, [0, 1] + [0] * (len(dec) - 2), [1, 2], n, cost=0.0)
    ok("i. the held set's returns run from R[b_k] to R[b_k+1 - 1]",
       rets2[: dec[1] - dec[0]] == [0.01] * (dec[1] - dec[0]) and rets2[dec[1] - dec[0]: dec[2] - dec[0]] == [-0.02] * (dec[2] - dec[1])
       and rets2[dec[2] - dec[0]] == 0.01)

    m = metrics([0.1, -0.1, 0.2], ["2020-12-30", "2020-12-31", "2021-01-04"])
    ok("j. metrics: years compound inside the calendar year; ranks share ties; Spearman on known vectors",
       abs(m["years"]["2020"] - (1.1 * 0.9 - 1)) < 1e-12 and abs(m["years"]["2021"] - 0.2) < 1e-12
       and abs(m["mdd"] + 0.1) < 1e-12 and abs(m["total"] - (1.1 * 0.9 * 1.2 - 1)) < 1e-12
       and ranks([3.0, 1.0, 3.0, 2.0]) == [3.5, 1.0, 3.5, 2.0]
       and abs(spearman([1, 2, 3, 4], [10, 20, 30, 40]) - 1) < 1e-12 and abs(spearman([1, 2, 3, 4], [4, 3, 2, 1]) + 1) < 1e-12
       and spearman([1, 1, 1], [1, 2, 3]) is None)

    # end to end on made-up prices, a small grid, one process and two
    small = [c for c in grid if c["momentum_lookback"] == 63 and c["trend_sma"] == 50 and c["group_cap"] == 0]
    t0 = time.monotonic()
    r1 = build(dates, prices, [REGIME, "S01", "S02", "S03"], small, 1, engine_days=(3, 2), with_basis=False)
    r2 = build(dates, prices, [REGIME, "S01", "S02", "S03"], small, 2, engine_days=(3, 2), with_basis=False)
    ok("k. end to end twice (1 process, 2 processes): identical; the page renders; the second universe is the first "
       "others in alphabetical order plus the regime symbol",
       r1 == r2 and json.loads(json.dumps(r1)) == r1 and len(report(r1)) > 2000
       and r1["alt"]["symbols"] == ["S04", "S05", "S06", "S07", REGIME] and r1["main"]["sets"] == len(small) == 12
       and r1["main"]["a"]["n"] == len(range(0, len(dec) - STEP, STEP)) and r1["main"]["b"]["weeks"] == len(dec)
       and r1["main"]["engine"]["of"] == 3 and r1["alt"]["engine"]["of"] == 2
       and r1["verdict"]["a"] in (KEEPS, FADES, MIXED) and r1["verdict"]["b"] in (USEFUL, USELESS, MIXED),
       f"{time.monotonic() - t0:.1f}s")
    st = {"a": {"verdict": FADES}, "b": {"verdict": USELESS, "candidates": ["gate35"]}}
    st2 = {"a": {"verdict": KEEPS}, "b": {"verdict": USELESS, "candidates": []}}
    ok("l. the two universes must agree, verdict by verdict: different -> 不一致, the candidate question included",
       combine(st, st2)["a"] == MIXED and combine(st, st2)["b"] == USELESS and combine(st, st2)["gate"] == MIXED
       and combine(st, st2)["gate_each"] == ["候选：门槛 0.35", NO_CANDIDATE]
       and combine(st, st)["a"] == FADES and combine(st, st)["gate"] == "候选：门槛 0.35"
       and combine(st2, st2)["gate"] == NO_CANDIDATE and combine(st2, st2)["a"] == KEEPS)
    ok("m. --check's comparison sees a changed number, a missing key and a changed word",
       diff_leaves({"a": [1.0, 2.0], "b": "x"}, {"a": [1.0, 2.0], "b": "x"}) == []
       and len(diff_leaves({"a": [1.0, 2.0], "b": "x", "c": 1}, {"a": [1.0, 2.1], "b": "y"})) == 3)

    print("selftest:", "OK" if not fails else f"{len(fails)} FAILED")
    return 1 if fails else 0


def _raises(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--selftest" in args:
        return selftest()
    procs = min(4, os.cpu_count() or 1)
    if "--procs" in args:
        procs = int(args[args.index("--procs") + 1])
    t0 = time.monotonic()
    rep, text, md = compute(procs)
    took = time.monotonic() - t0
    md_path = PATH.with_suffix(".md")
    if "--check" in args:
        if not PATH.exists() or not md_path.exists():
            print(f"没有 {PATH.name} / {md_path.name}，先不带参数跑一遍")
            return 1
        old = json.loads(PATH.read_text())
        notes = []
        if old.get("basis") != rep["basis"]:
            # the raw prices the basis check reads (data/broker, data/daybook) are refreshed daily
            notes.append("口径核对读的原始价文件（data/broker、data/daybook）更新过，这一块沿用报告里存的")
            rep["basis"] = old.get("basis", {})
            md = report(rep)
        bad = diff_leaves(old, rep)
        if old.get("prices", {}).get("digest") != rep["prices"]["digest"]:
            notes.append("prices.json 在这段日期里的数变了（哈希不同），差异多半来自数据")
        for x in notes:
            print("注：" + x)
        if bad or md_path.read_text() != md:
            print(f"不一致：json 里 {len(bad)} 处" + ("" if md_path.read_text() == md else "，md 也不同"))
            for x in bad[:20]:
                print("  " + x)
            return 1
        print(f"OK（{took:.0f} 秒，{procs} 个进程）")
        return 0
    PATH.write_text(text)
    md_path.write_text(md)
    for u in (rep["main"], rep["alt"]):
        a, b = u["a"], u["b"]
        print(f"{u['name']}: 甲 {a['wins']}/{a['n']} ({a['win_share']:.0%}), 平均差 {a['mean_diff']:+.2%} -> {a['verdict']}; "
              f"乙 现在的规则夏普 {b['rules']['now']['sharpe']:.2f} 对不换中位数 {b['static']['sharpe']['median']:.2f}, "
              f"跑赢 {b['now_vs_static']['beat_share']:.0%} -> {b['verdict']}; 对引擎最大差 {u['engine']['max_gap']:.3f}")
    print(f"合起来: 甲 {rep['verdict']['a']}; 乙 {rep['verdict']['b']}; 换一种门槛 {rep['verdict']['gate']}（{' / '.join(rep['verdict']['gate_each'])}）")
    print(f"wrote {PATH.relative_to(ROOT)} and {md_path.relative_to(ROOT)}（{took:.0f} 秒，{procs} 个进程）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
