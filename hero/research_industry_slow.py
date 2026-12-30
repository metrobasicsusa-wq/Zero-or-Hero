"""Daily experiment 27 (12-29 evening, item 45 of notes/experiments.md; the lines were written 12-29 20:44 ET and the
open choices (1)-(6) were pushed in the record row at 21:37 ET, before any of the less-frequent versions was
computed): the main account's stock rule picks its five names again every day and turns the book over about fifty
times a year. On Ken French's 49 industry portfolios, July 1926 to October 2026 (experiment 26's data), is it
better after costs when it switches less often?

Four ways, generation 5 parameters, `momentum.target_weights` called unchanged for every pick, held = yesterday's
weights:
  jia   picks every day: experiment 26's rule (research_industry_rule.walk as it is)
  yi    picks every 5th trading day, the 5 starting offsets all run
  bing  picks every 21st trading day, the 21 starting offsets all run
  ding  picks every day with the engine's own `rank_buffer` = 4 (a held name stays while it is in the top 9 of the
        names that qualify; one that no longer qualifies is sold that day, as before)

yi / bing (`spaced`): day t of the file is a picking day when t >= offset and (t - offset) % every == 0; nothing is
held before the first pick. On a picking day the engine gives the names and their number m. On the days between
the names stay and each weighs min(gross_t / m, 0.2), gross_t = 0.8, or 0.24 on a day the market closes under its
200-day average: the engine's own expression, so every = 1 is the daily walk (asserted). A pick day on which
nothing qualifies leaves the book empty until the next pick. A held industry without a value on a day is sold that
day; its share stays empty until the next pick and the other weights do not move.

Everything else is experiment 26's, imported from hero.research_industry_rule and not copied: the data and the
candidates (1), the price lines and the engine call (2), the two timings and the turnover (3), the spans by the day
a return lands on (5), Newey-West with 21 lags (6).

The daily difference = the net return of a less-frequent way minus the net return of jia, both paying turnover x
0.0149% (the cost measured on the main account's own fills, research/2026-12-30-main-fillcost.md); 0.05% is
reported beside it and decides nothing.

The lines (item 45), for each of yi, bing, ding, on the counted days (first trading day of 1928 .. 2026-10-30):
  1  the full-sample mean difference > 0 with t >= 2.4
  2  at least four of the five spans > 0 and the last span > 0
  3  the deepest drawdown of the way's own net line is not 3 points or more deeper than jia's, in both timings
Every statistic: first the median over the starting offsets (each statistic on its own), then the worse of the
two timings. One or more pass -> the one that switches least among them (bing, then yi, then ding) is written up
as a second choice beside "the market with the same gate"; none passes -> dropped.

Described only, never part of the verdict: each way against the same total exposure held in the market (experiment
26's control, on the way's own exposure); turnover, days a name is held, exposure; best / median / worst offset;
the literature's standard version (12-month gain skipping the last month, monthly, top ten); where the difference
comes from (cost saved against gross return given up or gained).

Offline (the three files sit in research/french-cache/, git-ignored). No order, no config, no trading code.

Run: python3 -m hero.research_industry_slow             write research/2026-12-29-industry-slow.{json,md}
     python3 -m hero.research_industry_slow --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_industry_slow --selftest  made-up data first, then jia against experiment 26's page
     options: --procs <n>
"""

from __future__ import annotations

import json
import math
import os
import statistics
import sys
import time
from pathlib import Path

from hero import backtest
from hero import research_industry_rule as R
from hero.strategies import momentum

ROOT = R.ROOT
PAGE = ROOT / "research" / "2026-12-29-industry-slow"
EXP26 = R.PAGE.with_suffix(".json")
MKT, GEN5, MAX_POS, TAIL = R.MKT, R.GEN5, R.MAX_POS, R.TAIL
EVERY = {"yi": 5, "bing": 21}
RANK_BUFFER = 4
COST_LINE, COST_SIDE = R.MEASURED, backtest.COST          # 0.0149% decides, 0.05% is reported beside it
COSTS = (("m", COST_LINE), ("c5", COST_SIDE), ("c0", 0.0))
COST_NAME = {"m": "0.0149%（量到的，线里用的）", "c5": "0.05%（只并排）", "c0": "不算成本"}
T_MIN, MIN_SPANS, DD_LINE = 2.4, 4, 0.03
ORDER = ("bing", "yi", "ding")                           # the one that switches least first
SLOW = ("yi", "bing", "ding")
WAYS = (("jia", "甲", "每天重新挑"), ("yi", "乙", "每 5 个交易日挑一次"), ("bing", "丙", "每 21 个交易日挑一次"),
        ("ding", "丁", "每天挑，掉出前 9 名才卖"))
CN = {k: a for k, a, _ in WAYS}
CLASSIC = {"look": 252, "skip": 21, "every": 21, "top": 10, "total": 0.8}
PUBLISHED = 0.05                                         # someone else's number on this data: about 5 points a year
TOL26 = 1e-9                                             # jia against experiment 26's written numbers
SECOND, DROPPED = "写成第二个选择", "放下"


# ---- the ways ----
def spaced(data: R.Data, p: dict, regime: str | None, every: int, offset: int = 0, max_pos: float = MAX_POS,
           end: int | None = None) -> dict:
    """Weights after the close of each day 0 .. end - 1 for a way that picks only every `every`-th day, first on
    day `offset`. `sold`: [day, name] of names dropped between picks because they had no value that day."""
    if every < 1 or not 0 <= offset < every:
        raise ValueError(f"every {every}, offset {offset}")
    if p.get("macro_scale", 1.0) < 1.0:
        raise ValueError("the days between picks do not apply the macro scale")
    n = len(data.dates) if end is None else end
    px, ret = data.px, data.ret
    out, sold, picks, names, m, prev = [], [], 0, [], 0, {}
    for t in range(n):
        lo = max(0, t + 1 - TAIL)
        if t >= offset and (t - offset) % every == 0:
            closes = {s: px[s][lo: t + 1] for s in data.cands(t)}
            w = dict(momentum.target_weights(closes, p, regime, max_pos, held=frozenset(prev), macro_closes=None))
            names, m = list(w), len(w)
            picks += 1
        else:
            gone = [s for s in names if ret[s][t] is None]
            if gone:
                sold += [[t, s] for s in gone]
                names = [s for s in names if s not in gone]
            w = {}
            if names:
                gross = p["gross_exposure"]                  # momentum.target_weights's own three lines
                if regime is not None and not momentum.is_bullish(px[regime][lo: t + 1]):
                    gross *= momentum.BEAR_EXPOSURE_SCALE
                each = min(gross / m, max_pos)
                w = {s: each for s in names}
        out.append(w)
        prev = w
    return {"weights": out, "sold": sold, "picks": picks}


def classic(data: R.Data, bear: list[bool] | None, offset: int = 0, every: int = CLASSIC["every"],
            top: int = CLASSIC["top"], total: float = CLASSIC["total"], look: int = CLASSIC["look"],
            skip: int = CLASSIC["skip"], end: int | None = None) -> dict:
    """The literature's standard version: on a picking day rank experiment 26's candidates by px[t - skip] /
    px[t - look] - 1 (both prices must be there), no other filter, keep the `top` strongest (ties by name). Each
    name weighs gross_t / top every day, gross_t = total, x 0.3 on the days `bear` is true (bear None: no gate).
    Fewer than `top` names leaves the rest in cash; a held name without a value is sold as in `spaced`."""
    if not 0 <= offset < every:
        raise ValueError(f"every {every}, offset {offset}")
    n = len(data.dates) if end is None else end
    px, ret = data.px, data.ret
    out, sold, names = [], [], []
    for t in range(n):
        if t >= offset and (t - offset) % every == 0:
            scored = []
            if t >= look:
                for s in data.cands(t):
                    a, b = px[s][t - look], px[s][t - skip]
                    if a is not None and b is not None:
                        scored.append((b / a - 1, s))
            names = [s for _, s in sorted(scored, reverse=True)[:top]]
        else:
            gone = [s for s in names if ret[s][t] is None]
            if gone:
                sold += [[t, s] for s in gone]
                names = [s for s in names if s not in gone]
        gross = total * (momentum.BEAR_EXPOSURE_SCALE if bear is not None and bear[t] else 1.0)
        out.append({s: gross / top for s in names})
    return {"weights": out, "sold": sold}


# ---- a second reading of the same ways, without the engine (for cross-checking) ----
def under_line(px: list[float], n: int = momentum.REGIME_SMA) -> list[bool]:
    """True on the days the market closes at or under its own n-day average (from the n-th day on)."""
    return [t + 1 >= n and not px[t] > sum(px[t - n + 1: t + 1]) / n for t in range(len(px))]


def quick_ranked(data: R.Data, p: dict, end: int | None = None) -> list[list[str]]:
    """Every name that passes the rule's filters, strongest first, per day: research_industry_rule.quick_weights
    (its own reading of the rule, no call into hero.strategies) asked for all of them."""
    return [list(w) for w in R.quick_weights(data, dict(p, top_n=10 ** 9), False, end=end)]


def quick_spaced(data: R.Data, ranked: list[list[str]], p: dict, every: int, offset: int,
                 max_pos: float = MAX_POS) -> list[dict]:
    """`spaced` written block by block from the ranked lists: the first top_n on the picking day, then the block's
    days one after the other."""
    n = len(ranked)
    low, ret = under_line(data.px[MKT][:n]), data.ret
    out: list[dict] = [{} for _ in range(min(offset, n))]
    for t0 in range(offset, n, every):
        alive = list(ranked[t0][: p["top_n"]])
        m = len(alive)
        for t in range(t0, min(t0 + every, n)):
            if t > t0:
                alive = [s for s in alive if ret[s][t] is not None]
            gross = p["gross_exposure"] * (momentum.BEAR_EXPOSURE_SCALE if low[t] else 1.0)
            out.append({s: min(gross / m, max_pos) for s in alive})
    return out


def quick_buffered(data: R.Data, ranked: list[list[str]], p: dict, buffer: int, max_pos: float = MAX_POS) -> list[dict]:
    """ding from the ranked lists: yesterday's names that are still within the first top_n + buffer stay, the
    free places go to the strongest of the rest; the dict is in rank order, as the engine returns it."""
    low, top = under_line(data.px[MKT][: len(ranked)]), p["top_n"]
    out, prev = [], set()
    for t, rk in enumerate(ranked):
        keep = [s for i, s in enumerate(rk) if s in prev and i < top + buffer][:top]
        new = [s for s in rk if s not in keep][: top - len(keep)]
        picks = [s for s in rk if s in keep or s in new]
        gross = p["gross_exposure"] * (momentum.BEAR_EXPOSURE_SCALE if low[t] else 1.0)
        w = {s: min(gross / len(picks), max_pos) for s in picks}
        out.append(w)
        prev = set(w)
    return out


# ---- booking ----
def books(data: R.Data, W: list[dict]) -> dict:
    """research_industry_rule.book before costs, both timings, with the turnover that the costs are charged on."""
    turn, expo, dexpo = R.turnover(W)
    out: dict = {"turn": turn, "expo": expo, "dexpo": dexpo}
    for key, _, lag in R.TIMINGS:
        bk = R.book(data, W, 0.0, lag)
        out[key] = {"gross": bk["rule"], "ctrl": bk["ctrl"], "gaps": bk["gaps"]}
    return out


def net(bks: dict, key: str, lag: int, cost: float) -> tuple[list[float], list[float]]:
    """(the way, its control) after costs: research_industry_rule.book's two expressions, to the last bit."""
    g, c, turn, dexpo = bks[key]["gross"], bks[key]["ctrl"], bks["turn"], bks["dexpo"]
    n = len(g)
    rule, ctrl = [0.0] * n, [0.0] * n
    for d in range(lag, n):
        rule[d] = g[d] - cost * turn[d - lag]
        ctrl[d] = c[d] - cost * dexpo[d - lag]
    return rule, ctrl


def pack(bks: dict) -> dict:
    """What a comparison with this way needs: its net line per cost and timing, its gross lines, its turnover."""
    return {"net": {ck: {key: net(bks, key, lag, cost)[0] for key, _, lag in R.TIMINGS} for ck, cost in COSTS},
            "gross": {key: bks[key]["gross"] for key, _, _ in R.TIMINGS}, "turn": bks["turn"]}


def versus(rule: list[float], bks: dict, base: dict, ck: str, cost: float, key: str, lag: int, a: int, b: int) -> dict:
    """The daily difference to `base` (jia) over the return days a .. b - 1: mean, Newey-West t, and the split
    ann = gross + saved (gross return gained or given up, cost saved; all three per year, x 252)."""
    nw = R.nw_mean([x - y for x, y in zip(rule[a:b], base["net"][ck][key][a:b])])
    gross = (math.fsum(bks[key]["gross"][a:b]) - math.fsum(base["gross"][key][a:b])) / (b - a) * 252
    saved = cost * (math.fsum(base["turn"][a - lag: b - lag]) - math.fsum(bks["turn"][a - lag: b - lag])) / (b - a) * 252
    return {"mean": nw["mean"], "ann": nw["mean"] * 252, "se": nw["se"], "t": nw["t"], "gross": gross, "saved": saved}


def describe(W: list[dict], bks: dict, bounds: list, sold: list) -> dict:
    """How a way was positioned on the decision days whose same-close return is counted. A holding = the days in
    a row one name is in the book (cut at the two ends of the count)."""
    d0, d1 = bounds[0][1], bounds[-1][2]
    lo, hi = d0 - 1, d1 - 1
    n = hi - lo
    spells, start, prev = [], {}, set()
    for t in range(lo, hi):
        now = set(W[t])
        for s in prev - now:
            spells.append(t - start.pop(s))
        for s in now - prev:
            start[s] = t
        prev = now
    spells += [hi - a for a in start.values()]
    turn, expo, dexpo = bks["turn"], bks["expo"], bks["dexpo"]
    return {"decision_days": n, "names_avg": sum(len(W[t]) for t in range(lo, hi)) / n,
            "empty_share": sum(1 for t in range(lo, hi) if not W[t]) / n,
            "exposure_avg": math.fsum(expo[lo:hi]) / n, "turnover_year": math.fsum(turn[lo:hi]) / n * 252,
            "exposure_turnover_year": math.fsum(dexpo[lo:hi]) / n * 252,
            "holdings": len(spells), "hold_mean": sum(spells) / len(spells) if spells else 0.0,
            "hold_median": statistics.median(spells) if spells else 0.0,
            "sold_between": sum(1 for t, _ in sold if lo <= t < hi),
            "spans": [{"span": name, "turnover_year": math.fsum(turn[a - 1: b - 1]) / (b - a) * 252,
                       "exposure_avg": math.fsum(expo[a - 1: b - 1]) / (b - a)} for name, a, b in bounds]}


def summarize(data: R.Data, W: list[dict], bounds: list, sold: list = (), base: dict | None = None,
              bks: dict | None = None) -> dict:
    """Every number reported for one list of weights: per cost and timing, research_industry_rule.cell (the way
    against the market at its own exposure) for the whole count and for each span, with `vs` (against jia) when
    `base` is given."""
    d0, d1 = bounds[0][1], bounds[-1][2]
    bks = books(data, W) if bks is None else bks
    wins = [("全段", d0, d1)] + list(bounds)
    out: dict = {"cells": {}, "describe": describe(W, bks, bounds, list(sold))}
    for ck, cost in COSTS:
        out["cells"][ck] = {}
        for key, _, lag in R.TIMINGS:
            rule, ctrl = net(bks, key, lag, cost)
            rows = []
            for name, a, b in wins:
                c = dict(R.cell({"rule": rule, "ctrl": ctrl}, a, b), span=name)
                if base is not None:
                    c["vs"] = versus(rule, bks, base, ck, cost, key, lag, a, b)
                rows.append(c)
            out["cells"][ck][key] = {"all": rows[0], "spans": rows[1:],
                                     "gaps": sum(1 for d, _ in bks[key]["gaps"] if d0 <= d < d1)}
    return out


def tree(items: list, f):
    """f over the same leaf of every item (dicts and lists walked; anything that is not a number is passed on)."""
    x = items[0]
    if isinstance(x, dict):
        return {k: tree([i[k] for i in items], f) for k in x}
    if isinstance(x, list):
        return [tree([i[j] for i in items], f) for j in range(len(x))]
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return f(items)
    return x


def mean_of(xs: list) -> float:
    return math.fsum(xs) / len(xs)


# ---- the lines ----
def judge(way: dict, jia: dict) -> dict:
    """Item 45's three lines for one way at one cost. way, jia: timing -> {"all", "spans"} cells; for yi / bing the
    cells are already the medians over the offsets. Every number takes the worse of the two timings; a span counts
    as positive only when its worse timing is (stricter than counting each timing on its own)."""
    keys = [k for k, _, _ in R.TIMINGS]
    ann = {k: way[k]["all"]["vs"]["ann"] for k in keys}
    t = {k: way[k]["all"]["vs"]["t"] for k in keys}
    spans = [min(way[k]["spans"][i]["vs"]["ann"] for k in keys) for i in range(len(way[keys[0]]["spans"]))]
    mdd = {k: way[k]["all"]["rule"]["mdd"] for k in keys}
    base = {k: jia[k]["all"]["rule"]["mdd"] for k in keys}
    gap = {k: mdd[k] - base[k] for k in keys}                 # below 0: deeper than jia in the same timing
    positive = sum(1 for x in spans if x > 0)
    out = {"ann": ann, "t": t, "mean": min(ann.values()), "t_worse": min(t.values()), "spans": spans,
           "positive": positive, "last": spans[-1], "mdd": mdd, "mdd_jia": base, "dd_gap": gap,
           "dd_gap_worse": min(gap.values()),
           "dd_gap_cross": min(mdd.values()) - max(base.values()),   # the hardest pairing, reported only
           "pass_mean": min(ann.values()) > 0, "pass_t": min(t.values()) >= T_MIN,
           "pass_spans": positive >= MIN_SPANS, "pass_last": spans[-1] > 0,
           "pass_dd": all(g > -DD_LINE for g in gap.values())}
    out["pass_1"] = out["pass_mean"] and out["pass_t"]
    out["pass_2"] = out["pass_spans"] and out["pass_last"]
    out["pass_3"] = out["pass_dd"]
    out["passed"] = out["pass_1"] and out["pass_2"] and out["pass_3"]
    return out


def decide(lines: dict) -> dict:
    """Item 45: of the ways that pass, the one that switches least; none -> dropped."""
    passed = [w for w in ORDER if lines[w]["passed"]]
    return {"passed": passed, "choice": passed[0] if passed else None, "outcome": SECOND if passed else DROPPED}


# ---- the whole page ----
_CTX: dict = {}


def _first_job(kind: str):
    data = _CTX["data"]
    return R.walk(data, GEN5, MKT) if kind == "walk" else quick_ranked(data, GEN5)


def run_way(data: R.Data, kind: str, arg, bear: list[bool] | None = None) -> dict:
    """The weights of one way: ("ding", None), ("yi" | "bing", offset), ("classic" | "classic_full", offset)."""
    if kind == "ding":
        return {"weights": R.walk(data, dict(GEN5, rank_buffer=RANK_BUFFER), MKT), "sold": []}
    if kind in EVERY:
        return spaced(data, GEN5, MKT, EVERY[kind], arg)
    if kind == "classic":
        return classic(data, R.gate_days(data) if bear is None else bear, arg)
    if kind == "classic_full":
        return classic(data, None, arg, total=1.0)
    raise ValueError(kind)


def _job(job: tuple) -> dict:
    kind, arg = job
    data, bounds, base = _CTX["data"], _CTX["bounds"], _CTX["base"]
    run = run_way(data, kind, arg, _CTX["bear"])
    W = run["weights"]
    out = summarize(data, W, bounds, run["sold"], base)
    ranked, jia = _CTX.get("ranked"), _CTX["jia"]
    chk: dict = {}
    if kind in EVERY:
        k = EVERY[kind]
        chk["pick_days_differ_from_jia"] = sum(1 for t in range(arg, len(W), k) if W[t] != jia[t])
        chk["names_changed_between_picks"] = sum(
            1 for t in range(len(W)) if not (t >= arg and (t - arg) % k == 0) and not set(W[t]) <= set(W[t - 1] if t else {}))
        if ranked is not None:
            chk["second_reading_differs"] = sum(1 for x, y in zip(W, quick_spaced(data, ranked, GEN5, k, arg)) if x != y)
    elif kind == "ding" and ranked is not None:
        q = quick_buffered(data, ranked, GEN5, RANK_BUFFER)
        chk["second_reading_differs"] = sum(1 for x, y in zip(W, q) if x != y)
    out["check"] = chk
    out["first_weight_day"] = next((t for t, w in enumerate(W) if w), None)
    return out


def offsets_table(runs: list[dict]) -> list[dict]:
    """Per starting offset, at each cost: the difference to jia (per year, t), the way's own drawdown, its excess
    over the market, and its turnover."""
    out = []
    for o, r in enumerate(runs):
        row = {"offset": o, "turnover_year": r["describe"]["turnover_year"], "exposure_avg": r["describe"]["exposure_avg"]}
        for ck, _ in COSTS:
            row[ck] = {key: {"ann": r["cells"][ck][key]["all"]["vs"]["ann"], "t": r["cells"][ck][key]["all"]["vs"]["t"],
                             "mdd": r["cells"][ck][key]["all"]["rule"]["mdd"],
                             "excess": r["cells"][ck][key]["all"]["ann_excess"]} for key, _, _ in R.TIMINGS}
        out.append(row)
    return out


def spread(runs: list[dict]) -> dict:
    """A way with several offsets: the median of every number on its own, the mean of the split against jia (so
    that it adds up), and the best and the worst offset of the two numbers the page shows."""
    vs = [{ck: {key: {"all": r["cells"][ck][key]["all"]["vs"], "spans": [c["vs"] for c in r["cells"][ck][key]["spans"]]}
                for key, _, _ in R.TIMINGS} for ck, _ in COSTS} for r in runs]
    table = offsets_table(runs)
    edge = {ck: {key: {m: {"best": max(x[ck][key][m] for x in table), "worst": min(x[ck][key][m] for x in table)}
                       for m in ("ann", "t", "mdd", "excess")} for key, _, _ in R.TIMINGS} for ck, _ in COSTS}
    return {"offsets": len(runs), "cells": tree([r["cells"] for r in runs], statistics.median),
            "describe": tree([r["describe"] for r in runs], statistics.median), "vs_mean": tree(vs, mean_of),
            "edge": edge, "table": table,
            "check": {k: sum(r["check"][k] for r in runs) for k in runs[0]["check"]}}


def against_exp26(jia_cells: dict, old: dict) -> float:
    """The largest gap between jia here and experiment 26's written numbers, at 0.05%, at zero cost and at the
    measured cost: excess, t, and the yearly return, Sharpe and drawdown of rule and control, every span."""
    gap = 0.0
    for v, ck in (("main", "c5"), ("cost0", "c0"), ("measured", "m")):
        for key, _, _ in R.TIMINGS:
            mine, theirs = jia_cells[ck][key], old["variants"][v][key]
            pairs = [(mine["all"], theirs["all"])] + list(zip(mine["spans"], theirs["spans"]))
            if len(mine["spans"]) != len(theirs["spans"]):
                return float("inf")
            for a, b in pairs:
                gap = max(gap, abs(a["days"] - b["days"]), abs(a["ann_excess"] - b["ann_excess"]), abs(a["t"] - b["t"]))
                for side in ("rule", "ctrl"):
                    gap = max(gap, max(abs(a[side][m] - b[side][m]) for m in ("ann", "sharpe", "mdd")))
    return gap


def build(data: R.Data, procs: int = 1, spans=R.SPANS, count_from: str = R.COUNT_FROM, cross: bool = True,
          exp26: dict | None = None) -> dict:
    """Every number of the page from a Data. The engine is checked before and after: nothing in it is changed."""
    engine = (momentum.is_bullish, momentum.target_weights, momentum.select, momentum.rank, backtest.COST,
              dict(momentum.GROUP_OF))
    clash = sorted(s for s in data.names if s in momentum.GROUP_OF)
    if clash:
        raise ValueError(f"industry names that the engine would put in one of its groups: {clash}")
    bounds = R.span_bounds(data.dates, spans, count_from)
    d0, d1 = bounds[0][1], bounds[-1][2]
    if d0 < 2:
        raise ValueError("the first counted day needs two days before it")
    _CTX.clear()
    _CTX["data"] = data
    first = R.pmap(_first_job, ["walk", "quick"] if cross else ["walk"], procs)
    jia_w = first[0]
    ranked = first[1] if cross else None
    bear = R.gate_days(data)
    jia_b = books(data, jia_w)
    base = pack(jia_b)
    jia = summarize(data, jia_w, bounds, [], None, jia_b)
    itself = summarize(data, jia_w, bounds, [], base, jia_b)
    _CTX.update(bounds=bounds, base=base, bear=bear, ranked=ranked, jia=jia_w)
    jobs = [("ding", None)] + [(k, o) for k, n in EVERY.items() for o in range(n)]
    jobs += [(k, o) for k in ("classic", "classic_full") for o in range(CLASSIC["every"])]
    got = dict(zip(jobs, R.pmap(_job, jobs, procs)))
    _CTX.clear()
    ways = {"jia": {"offsets": 1, "cells": jia["cells"], "describe": jia["describe"]},
            "ding": {"offsets": 1, "cells": got[("ding", None)]["cells"], "describe": got[("ding", None)]["describe"],
                     "check": got[("ding", None)]["check"]}}
    for k, n in EVERY.items():
        ways[k] = dict(spread([got[(k, o)] for o in range(n)]), every=n)
    lines = {ck: {w: judge(ways[w]["cells"][ck], ways["jia"]["cells"][ck]) for w in SLOW} for ck, _ in COSTS if ck != "c0"}
    cl = {k: spread([got[(k, o)] for o in range(CLASSIC["every"])]) for k in ("classic", "classic_full")}
    checks = {"jia_minus_jia": max(abs(itself["cells"][ck][key]["all"]["vs"][m]) for ck, _ in COSTS for key, _, _ in R.TIMINGS
                                   for m in ("ann", "t", "gross", "saved")),
              "split_adds_up": max(abs(c["vs"]["gross"] + c["vs"]["saved"] - c["vs"]["ann"])
                                   for job in jobs for ck, _ in COSTS for key, _, _ in R.TIMINGS
                                   for c in [got[job]["cells"][ck][key]["all"]] + got[job]["cells"][ck][key]["spans"]),
              "gate_two_readings_differ": sum(1 for x, y in zip(bear, under_line(data.px[MKT])) if x != y),
              "pick_days_differ_from_jia": sum(ways[k]["check"]["pick_days_differ_from_jia"] for k in EVERY),
              "names_changed_between_picks": sum(ways[k]["check"]["names_changed_between_picks"] for k in EVERY)}
    if cross:
        checks["second_reading_differs"] = {"jia": sum(1 for w, rk in zip(jia_w, ranked) if list(w) != rk[: GEN5["top_n"]]),
                                            **{k: ways[k]["check"]["second_reading_differs"] for k in SLOW}}
    if exp26 is not None:
        checks["exp26_gap"] = against_exp26(jia["cells"], exp26)
    bad = [k for k in ("jia_minus_jia", "split_adds_up") if checks[k] > 1e-12]
    bad += [k for k in ("gate_two_readings_differ", "pick_days_differ_from_jia", "names_changed_between_picks") if checks[k]]
    bad += [f"second reading: {k}" for k, v in checks.get("second_reading_differs", {}).items() if v]
    if checks.get("exp26_gap", 0.0) > TOL26:
        bad.append(f"jia is not experiment 26's: off by {checks['exp26_gap']}")
    if bad:
        raise AssertionError(f"checks failed: {bad}")
    if engine != (momentum.is_bullish, momentum.target_weights, momentum.select, momentum.rank, backtest.COST,
                  dict(momentum.GROUP_OF)):
        raise AssertionError("the engine was changed during the run")
    return {"days": {"first": data.dates[d0], "last": data.dates[d1 - 1], "counted": d1 - d0, "file_days": len(data.dates),
                     "bounds": [[name, data.dates[a], data.dates[b - 1], b - a] for name, a, b in bounds],
                     "gate_share": sum(1 for t in range(d0 - 1, d1 - 1) if bear[t]) / (d1 - d0)},
            "params": {"gen5": GEN5, "max_position_pct": MAX_POS, "every": EVERY, "rank_buffer": RANK_BUFFER,
                       "cost_line": COST_LINE, "cost_side": COST_SIDE, "lags": R.LAGS, "t_min": T_MIN,
                       "min_spans": MIN_SPANS, "dd_line": DD_LINE, "order": list(ORDER), "classic": CLASSIC,
                       "bear_scale": momentum.BEAR_EXPOSURE_SCALE, "min_run": R.MIN_RUN},
            "ways": ways, "lines": lines["m"], "lines_side": lines["c5"], "verdict": decide(lines["m"]),
            "verdict_side": decide(lines["c5"]), "classic": cl, "checks": checks}


CHOICES = [
    "起始日从文件第一天（1926-07-01）数起：第 t 天是挑的日子，要 t ≥ 起始日、而且 (t − 起始日) 能被间隔整除；第一次挑之前空着。"
    "乙的 5 个、丙的 21 个起始日全跑了，所以从哪天数起只影响起始日叫几号，不影响中位数。计入的第一天（1928-01-03）之前，"
    "每个起始日都已经挑过很多次。",
    "「先取中位数」是每个统计量各取各的：全段的平均、t、五段各自的平均、最深回撤，各自在起始日里取中位数（5 个和 21 个都是单数，"
    "中位数就是其中一个起始日的数，但不同统计量可能来自不同的起始日）。再在两种成交时刻里取差的。",
    "「五段里至少四段 > 0」：每一段先取两种成交时刻里差的那个，再数有几段是正的（照实验 26 的做法，比两种时刻各数各的更严）。",
    "第 ③ 条照记录表里的 (6)：同一种成交时刻里比，换得少的那条净值线的最深回撤减甲的，两种时刻都要比 −3 个点浅；"
    "正好深 3 个点算没过。更严的一种比法（换得少的取两种时刻里深的，甲取两种时刻里浅的）也算了，列在表下面，不进判词。",
    "最深回撤 = 计入期内、从 1928 年第一个交易日的净值 1 起算、扣完成本的净值线从最高点往下掉得最深的一次（引擎自己的算法）。",
    "拿着的行业「没数了」= 那一天它的收益是空的。它当天收盘从仓位里拿掉；那一天它的收益记 0（和实验 26 一样，数了出来）。"
    "空出来的那一份到下次挑之前一直空着，别的行业的份额不变（份额的分母是挑的那天的只数）。",
    "挑的那天一只都不合格就空着，到下一个挑的日子再看；中间哪怕有行业变合格了也不买。",
    "每次挑都原样调用引擎的 `target_weights`，「手上拿着的」传的是前一天的仓位。第 5 代参数下（`rank_buffer` 0、RSI 对持仓也算），"
    "引擎挑谁和手上拿着什么无关，所以乙、丙在挑的那天的仓位和甲那天的一模一样（程序里逐天对过）。丁把 `rank_buffer` 改成 4，别的不动。",
    "「每年多赚」「每年的差」= 每天的差的平均 × 252。t 的算法和实验 26 一样（Newey-West，21 天，不加小样本修正）。",
    "「差从哪来」那张表，乙、丙用的是各起始日的平均（平均才加得起来）；线里用的是中位数，两个数差一点，都列了。",
    "文献里的标准做法：涨幅 = 第 t−21 天的价 ÷ 第 t−252 天的价 − 1，两个价都要有（所以一个行业要连着 253 天有数才排得进去，"
    "比实验 26 的候选晚一天）；并列时按名字；不足十个就少拿，每个仍是总仓位的十分之一；中间没数了当天卖、空着。"
    "「满仓、不设闸」那一行是为了和别人的数对口径多算的：每个 10%，对照是同样仓位的大盘。",
    "「平均拿几天」：一个行业连着在仓位里的交易日数算一次持有，计入期两头截断；乙、丙是各起始日的中位数。",
]

LIMITS = [
    "行业组合不是股票，也买不到：它是把一个行业里所有上市公司按市值合起来算的收益，每年 6 月底重编一次。"
    "主账户那 20 只里一部分是单只股票，这一页答的是「同一套挑法放到行业上换得少一点」，不是主账户本身。",
    "成本 0.0149% 是在模拟盘上量的，只有一个季度（2026 年 10 月到 12 月），大半是大基金和最大的几家公司；真钱的成本没量过。",
    "早年的成本远不止这个数：1975 年以前的佣金比 0.05% 还高得多，1998 年以前没有行业基金。成本越高对换得少越有利，"
    "所以早年几段的差如果按当时的真实成本算，只会更偏向换得少的；这里全段用同一个小成本，是对换得少不利的那一边。",
    "主账户的止损和单日亏损停手不在回测里（和以前的回测一样）。",
    "这不是一道没看过答案的题：实验 22 已经在另外三批标的上看到换得少的略好（18 个格子全比每天挑高，只是没有一种两段都过线），"
    "线是看过那个结果以后写的。没看过的只是这份九十八年的数据上换得少的那几种。",
    "三种做法一起试，t 的门槛从 2 抬到了 2.4；五段不是互相独立的五次试验（同一套规则、同一批行业）。",
    "现金两边都不计息。「对大盘」那几张表里，对照拿的是每种做法自己的仓位，所以只回答「挑哪几个、多久挑一次」，不回答闸值不值。",
    "收益按收盘到收盘算，早年不少行业只有几家公司、成交稀，当天收盘价未必成交得到——所以另算了晚一天成交，取差的。",
    "「只描述」那几张表是算完以后看的，不拿来当规则；文献里的标准做法只算了一格，没有为它写线。",
]


def compute(procs: int, cache: Path = R.CACHE) -> tuple[dict, str, str]:
    data, info = R.load(cache)
    for k, v in R.EXPECT.items():
        if info[k] != v:
            raise ValueError(f"the files are not the ones the lines were written for: {k} = {info[k]}, expected {v}")
    if not EXP26.exists():
        raise SystemExit(f"没有 {EXP26.name}：先跑 python3 -m hero.research_industry_rule")
    rep = build(data, procs, exp26=json.loads(EXP26.read_text()))
    rep = dict({"question": "主账户那套挑法换得少一点（每 5 天、每 21 天、掉出前 9 才卖），放到 Ken French 的 49 个行业组合加大盘上，"
                            "扣完成本是不是比每天重新挑好",
                "written": "notes/experiments.md 待做 45（线，12-29 20:44）和记录表 12-29 晚每日实验 27 那一行（口径，21:37），"
                           "都在算换得少的几种之前",
                "files": {k: v for k, v in info.items() if k != "names"}}, **rep)
    rep["choices"], rep["limits"] = CHOICES, LIMITS
    rep = json.loads(json.dumps(R.rounded(rep, 12), ensure_ascii=False))
    text = json.dumps(rep, ensure_ascii=False, indent=1) + "\n"
    return rep, text, report(rep)


# ---- the page ----
pts, pc, num, day, yes = R.pts, R.pc, R.num, R.day, R.yes
KEYS = [k for k, _, _ in R.TIMINGS]


def two(a: float, b: float, f=pts, *args) -> str:
    return f"{f(a, *args)} / {f(b, *args)}"


def depth(gap: float, nd: int = 1) -> str:
    """A drawdown difference to jia: shallower when the gap is positive."""
    return f"{'浅' if gap >= 0 else '深'} {abs(gap) * 100:.{nd}f} 个点"


def listing(xs: list[str]) -> str:
    return "、".join(xs)


def report(rep: dict) -> str:
    W, L, LS, D, V = rep["ways"], rep["lines"], rep["lines_side"], rep["days"], rep["verdict"]
    P, C = rep["params"], rep["classic"]
    n_span = len(D["bounds"])
    last_name = D["bounds"][-1][0]
    name = {k: f"{a}（{b}）" for k, a, b in WAYS}
    jd = W["jia"]["describe"]

    def cells(w: str, ck: str, key: str, i: int | None = None) -> dict:
        c = W[w]["cells"][ck][key]
        return c["all"] if i is None else c["spans"][i]

    def split(w: str, ck: str, key: str, i: int | None = None) -> dict:
        """gross / saved / ann against jia: the mean over the offsets for yi and bing (it adds up), the one run for ding."""
        if "vs_mean" in W[w]:
            c = W[w]["vs_mean"][ck][key]
            return c["all"] if i is None else c["spans"][i]
        return cells(w, ck, key, i)["vs"]

    out = ["# 主账户那套挑法换得少一点，放到 1926 年以来的 49 个行业组合上，扣完成本是不是更好（12-29 晚，每日实验 27）", ""]
    passed = V["passed"]
    each = "；".join(
        f"{CN[w]} {pts(L[w]['mean'])} 个点（当天收盘成交 {pts(L[w]['ann']['same'])}，晚一天成交 {pts(L[w]['ann']['late'])}，取差的；"
        f"t {num(L[w]['t_worse'])}）" for w in SLOW)
    if passed:
        head = (f"**结论：{listing([CN[w] for w in passed])}过了三条线，照事先写的办：取换得最少的{CN[V['choice']]}（{dict((k, b) for k, _, b in WAYS)[V['choice']]}），"
                "和「大盘加同一道闸」并排写成第二个选择；主账户不动。**")
    else:
        head = "**结论：乙、丙、丁三种换得少的做法都没过线，照事先写的办：放下，不再为换仓次数排实验；主账户不动。**"
    fails = []
    for w in SLOW:
        why = []
        if not L[w]["pass_mean"]:
            why.append("全段的差不是正的")
        if not L[w]["pass_t"]:
            why.append(f"t {num(L[w]['t_worse'])} 不到 {T_MIN:g}")
        if not L[w]["pass_spans"]:
            why.append(f"{n_span} 段里正的只有 {L[w]['positive']} 段")
        if not L[w]["pass_last"]:
            why.append(f"最后一段（{last_name}）{pts(L[w]['last'])}")
        if not L[w]["pass_dd"]:
            why.append(f"最深回撤比甲{depth(L[w]['dd_gap_worse'])}")
        fails.append(f"{CN[w]}：{'，'.join(why) if why else '三条都过'}")
    out.append(
        f"{head}{day(D['first'])} 到 {day(D['last'])} 共 {D['counted']:,} 个交易日，成本按主账户量到的每边 {COST_LINE * 100:.4f}% 算，"
        f"换得少的每年比每天重新挑（甲）多：{each}。线是：全段的差 > 0 而且 t ≥ {T_MIN:g}；{n_span} 段里至少 {MIN_SPANS} 段 > 0、"
        f"最后一段 > 0；最深回撤不比甲深 {DD_LINE * 100:g} 个点以上。没过在哪：{'；'.join(fails)}。")
    out.append("")
    side_pass = rep["verdict_side"]["passed"]
    side_each = "；".join(f"{CN[w]} {pts(LS[w]['mean'])}（t {num(LS[w]['t_worse'])}）" for w in SLOW)
    ratio = listing([f"{CN[w]} {L[w]['mean'] / LS[w]['mean'] * 100:.0f}%" for w in SLOW if LS[w]["mean"] > 0])
    side = (f"**成本一换，答案就换。**同一张表把成本换成回测一直用的 0.05%（只并排，不进判词）：{side_each}，"
            f"三条线{'三种都过' if len(side_pass) == len(SLOW) else ('过的是' + listing([CN[w] for w in side_pass]) if side_pass else '也没有一种过')}。"
            f"换得少的好处大半是省成本：成本从 0.05% 降到量到的 {COST_LINE * 100:.4f}%，每年的差只剩原来的（{ratio}）。")
    out.append(side)
    out.append("")
    out.append(
        "查的是什么：主账户挑正股的那套规则（引擎原样、第 5 代参数：看前 126 天的涨幅，要收在自己 200 日均线上方、14 天 RSI 不到 80，"
        "取涨得最多的五个，一共八成仓；大盘收在自己 200 日均线下方的日子仓位乘 0.3，这一条下面叫「闸」），候选是 Ken French 网站的 "
        "49 个行业组合加大盘自己，和实验 26 是同一份数据。四种换法：甲 = 每天重新挑（现在的规则）；乙 = 每 5 个交易日挑一次；"
        "丙 = 每 21 个交易日挑一次；丁 = 每天挑，但手上拿着的要掉出合格名单的前 9 名才卖。乙、丙两次挑之间名字不动，"
        "每只的份额每天照引擎的公式按当天的闸重算（总仓位除以挑的那天的只数，每只最多两成）。乙从哪一天数起有 5 种、丙有 21 种，"
        "全跑，每个数先取各起始日的中位数（排在正中间的那个）。「每年的差」= 换得少的扣完成本的收益减甲扣完成本的收益，"
        "每天一个数，平均以后乘 252。成交算两种：当天收盘定了就成交，和晚一天成交；每个数取对换得少不利的那一种。")
    out.append("")
    out.append(
        f"怎么读这几个数：「t」是平均数除以它自己的误差（每天的差前后有牵连，误差按 {R.LAGS} 天的牵连修正过）。平时 t 到 2 就算和 0 分得开；"
        f"这里三种做法一起试，碰巧有一种好看的机会更大，所以事先把门槛抬到 {T_MIN:g}。「最深回撤」是净值从最高点往下掉得最深的一次。"
        "「夏普」是每天收益的平均除以它的波动、再折成一年，同样的颠簸换来的收益越多它越高；这里不减无风险利率。"
        "「个点」是百分点，「个基点」是万分之一。")
    out.append("")
    turn = "、".join(f"{CN[w]} {W[w]['describe']['turnover_year']:.1f} 倍" for w, _, _ in WAYS)
    sp = {w: [split(w, "m", k) for k in KEYS] for w in SLOW}
    out.append(
        f"差从哪来：一年买卖合计是账户的多少倍（买和卖各算一次）——{turn}。按量到的成本，换得少一年省下的成本是："
        + "；".join(f"{CN[w]} {pts(sp[w][0]['saved'])} 个点" for w in SLOW)
        + "。不扣成本的收益，换得少的比甲多（+）或少（−）（当天收盘成交 / 晚一天成交）："
        + "；".join(f"{CN[w]} {two(sp[w][0]['gross'], sp[w][1]['gross'])}" for w in SLOW)
        + "。两样加起来就是上面的差（乙、丙这里是各起始日的平均，和中位数差一点；细表在「d. 差从哪来」）。")
    out.append("")
    vs_mkt = "；".join(
        f"{CN[w]} {two(cells(w, 'm', 'same')['ann_excess'], cells(w, 'm', 'late')['ann_excess'])}"
        f"（t {two(cells(w, 'm', 'same')['t'], cells(w, 'm', 'late')['t'], num)}，夏普 "
        f"{num(min(cells(w, 'm', k)['rule']['sharpe'] for k in KEYS))} 对 {num(max(cells(w, 'm', k)['ctrl']['sharpe'] for k in KEYS))}）"
        for w, _, _ in WAYS)
    lower = [CN[w] for w, _, _ in WAYS if all(cells(w, "m", k)["rule"]["sharpe"] <= cells(w, "m", k)["ctrl"]["sharpe"] for k in KEYS)]
    out.append(
        "对大盘（只描述，不进判词）：每种做法每天拿多少仓位，对照就拿同样多、全放大盘，换仓收同样的成本。按量到的成本，全段每年比对照多"
        f"（当天收盘成交 / 晚一天成交；夏普是做法两种时刻里低的对对照两种时刻里高的）：{vs_mkt}。"
        + (f"两种成交时刻里夏普都不比对照高的：{listing(lower)}——每年是多赚了，可是同样的颠簸换来的收益并不比直接拿大盘多。" if lower else "")
        + "细表在「对大盘」一节。")
    out.append("")
    cf0, cg0, cgm = C["classic_full"]["cells"]["c0"], C["classic"]["cells"]["c0"], C["classic"]["cells"]["m"]
    full = [cf0[k]["all"]["ann_excess"] for k in KEYS]
    expo = C["classic"]["describe"]["exposure_avg"]
    in_line = all(abs(x - PUBLISHED) <= 0.015 for x in full)
    out.append(
        "文献里的标准做法（只描述，没有为它写线）：看第 252 到第 21 个交易日之前的涨幅（过去 12 个月、跳过最近一个月），不加别的筛选，"
        f"每 21 个交易日换一次，拿前十。满仓、不设闸、不扣成本，每年比大盘 {two(full[0], full[1])} 个点，"
        f"和别人在同一份数据上报的「一年多 5 个点左右」{'对得上' if in_line else '对不上'}。按主账户的仓位（八成、同一道闸，平均仓位 {pc(expo)}）"
        f"不扣成本是 {two(cg0['same']['all']['ann_excess'], cg0['late']['all']['ann_excess'])}，折回满仓 "
        f"{two(cg0['same']['all']['ann_excess'] / expo, cg0['late']['all']['ann_excess'] / expo)}；按量到的成本是 "
        f"{two(cgm['same']['all']['ann_excess'], cgm['late']['all']['ann_excess'])}"
        f"（t {two(cgm['same']['all']['t'], cgm['late']['all']['t'], num)}），夏普 "
        f"{num(min(cgm[k]['all']['rule']['sharpe'] for k in KEYS))} 对 {num(max(cgm[k]['all']['ctrl']['sharpe'] for k in KEYS))}；"
        f"每年比甲多 {two(cgm['same']['all']['vs']['ann'], cgm['late']['all']['vs']['ann'])}"
        f"（t {two(cgm['same']['all']['vs']['t'], cgm['late']['all']['vs']['t'], num)}）。它和甲差的不止换得勤不勤，"
        "看的涨幅、拿几个都不一样，所以不拿来回答这一页的问题。")
    out.append("")
    if passed:
        go = (f"去向（事先写的）：过线的里头取换得最少的，是{name[V['choice']]}。和实验 15、26 那条建议（主账户正股换成「大盘加同一道闸」）"
              "并排写成第二个选择，由用户定；定下来之前主账户不动。")
    else:
        go = ("去向（事先写的）：都不过 → 放下，不再为换仓次数排实验。主账户不动；实验 15、26 那条建议（主账户正股换成「大盘加同一道闸」）"
              "旁边不添第二个选择。")
    out.append(go)
    out.append("")
    guess = ("事先写的预感是「多半过第 ① 条，因为省下的成本是实打实的；要盯的是真实成本如果只有 0.01%，好处就只剩一两成」。"
             + (f"前一半：{listing([CN[w] for w in SLOW if L[w]['pass_1']])}过了第 ① 条。" if any(L[w]["pass_1"] for w in SLOW)
                else "前一半猜错了：第 ① 条三种都没过（差是正的，t 不够）。")
             + f"后一半：量到的成本是 {COST_LINE * 100:.4f}%，差剩下 0.05% 那一版的（{ratio}）。")
    out.append(f"事先写的线在 `notes/experiments.md` 待做 45，口径在记录表 12-29 晚每日实验 27 那一行，都是算换得少的几种之前写的，"
               f"照做没有改。{guess}只研究：不下单，不改配置。")

    # -- the three lines --
    out += ["", "## 三条线", "",
            f"成本每边 {COST_LINE * 100:.4f}%。每个数两种成交时刻各算一遍，取对换得少不利的那个；乙、丙的每个数先取各起始日的中位数。"
            "「每年比甲多」单位是个点。回撤那一栏写的是：这种做法的 / 甲的（差）。", ""]
    for w in SLOW:
        l = L[w]
        pos = {k: sum(1 for i in range(n_span) if cells(w, "m", k, i)["vs"]["ann"] > 0) for k in KEYS}
        out += [f"**{name[w]}**", "",
                "| 线 | 量的是什么 | 当天收盘成交 | 晚一天成交 | 取差的 | 过没过 |", "|---|---|---|---|---|---|",
                f"| ① | 全段每年比甲多 > 0 | {pts(l['ann']['same'], 4)} | {pts(l['ann']['late'], 4)} | {pts(l['mean'], 4)} | {yes(l['pass_mean'])} |",
                f"| ① | 全段的 t ≥ {T_MIN:g} | {num(l['t']['same'], 3)} | {num(l['t']['late'], 3)} | {num(l['t_worse'], 3)} | {yes(l['pass_t'])} |",
                f"| ② | {n_span} 段里至少 {MIN_SPANS} 段 > 0 | {pos['same']} 段 | {pos['late']} 段 | {l['positive']} 段（每段先取差的） | {yes(l['pass_spans'])} |",
                f"| ② | 最后一段（{last_name}）> 0 | {pts(cells(w, 'm', 'same', n_span - 1)['vs']['ann'], 4)} | "
                f"{pts(cells(w, 'm', 'late', n_span - 1)['vs']['ann'], 4)} | {pts(l['last'], 4)} | {yes(l['pass_last'])} |",
                f"| ③ | 最深回撤不比甲深 {DD_LINE * 100:g} 个点以上 | {pc(l['mdd']['same'], 2)} / {pc(l['mdd_jia']['same'], 2)}（{depth(l['dd_gap']['same'], 2)}） | "
                f"{pc(l['mdd']['late'], 2)} / {pc(l['mdd_jia']['late'], 2)}（{depth(l['dd_gap']['late'], 2)}） | {depth(l['dd_gap_worse'], 2)} | {yes(l['pass_dd'])} |",
                ""]
    out += ["合起来（两种成本并排；判词只看第一种）：", "",
            "| 成本 | 做法 | 每年比甲多（当天 / 晚一天） | t（当天 / 晚一天） | 五段取差的 | 正的段数 | 回撤比甲（当天 / 晚一天） | ① | ② | ③ | 三条都过 |",
            "|---|---|---|---|---|---|---|---|---|---|---|"]
    for ck, lines in (("m", L), ("c5", LS)):
        for w in SLOW:
            l = lines[w]
            out.append(f"| {COST_NAME[ck]} | {CN[w]} | {two(l['ann']['same'], l['ann']['late'])} | {two(l['t']['same'], l['t']['late'], num)} | "
                       f"{' / '.join(pts(x) for x in l['spans'])} | {l['positive']} | {depth(l['dd_gap']['same'])} / {depth(l['dd_gap']['late'])} | "
                       f"{yes(l['pass_1'])} | {yes(l['pass_2'])} | {yes(l['pass_3'])} | {yes(l['passed'])} |")
    out += ["", f"判词（成本 {COST_LINE * 100:.4f}%）："
            + (f"{listing([CN[w] for w in passed])}过，取换得最少的{CN[V['choice']]} →「{V['outcome']}」。" if passed
               else f"三种都没过 →「{V['outcome']}」。")
            + "第 ③ 条更严的比法（换得少的取两种时刻里深的，甲取两种时刻里浅的），只列出来："
            + "；".join(f"{CN[w]}{depth(L[w]['dd_gap_cross'], 2)}" for w in SLOW) + "。"]

    # -- the spans --
    out += ["", "## 五段", "",
            f"按收益落在哪天分段，成本每边 {COST_LINE * 100:.4f}%。各段的 t 不在线里，只是给个大小。乙、丙是各起始日的中位数。", ""]
    for w in SLOW:
        out += [f"**{name[w]}：每年比甲多**", "",
                "| 段 | 交易日 | 当天收盘成交 | t | 晚一天成交 | t | 取差的 | 正不正 | 成本 0.05% 时取差的 |", "|---|---|---|---|---|---|---|---|---|"]
        for i in range(n_span + 1):
            a, b = (cells(w, "m", k, None if i == n_span else i) for k in KEYS)
            worse = L[w]["mean"] if i == n_span else L[w]["spans"][i]
            side_worse = LS[w]["mean"] if i == n_span else LS[w]["spans"][i]
            out.append(f"| {'全段' if i == n_span else a['span']} | {a['days']:,} | {pts(a['vs']['ann'], 4)} | {num(a['vs']['t'])} | "
                       f"{pts(b['vs']['ann'], 4)} | {num(b['vs']['t'])} | {pts(worse, 4)} | {'正' if worse > 0 else '负'} | {pts(side_worse, 4)} |")
        out.append("")

    # -- against the market --
    out += ["## 对大盘：每种做法对「同样仓位拿大盘」（只描述）", "",
            "和实验 26 同一种对照：每天拿和这种做法一样多的仓位、全放大盘，总仓位变的时候收同样的成本。「每年多赚」= 做法减对照，"
            "每天一个数，平均 × 252；t 的算法同上。每格两个数 = 当天收盘成交 / 晚一天成交。乙、丙是各起始日的中位数。"
            "甲那几行就是实验 26 的数（逐格对过）。这一节不进判词。", ""]
    for ck in ("m", "c5"):
        out += [f"**成本每边 {COST_NAME[ck]}，全段**", "",
                "| 做法 | 每年多赚 | t | 夏普：做法 | 夏普：对照 | 年化：做法 | 年化：对照 | 最深回撤：做法 | 最深回撤：对照 | 平均仓位 |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        for w, _, _ in WAYS:
            a, b = cells(w, ck, "same"), cells(w, ck, "late")
            out.append(f"| {name[w]} | {two(a['ann_excess'], b['ann_excess'], pts, 4)} | {two(a['t'], b['t'], num)} | "
                       f"{two(a['rule']['sharpe'], b['rule']['sharpe'], num, 3)} | {two(a['ctrl']['sharpe'], b['ctrl']['sharpe'], num, 3)} | "
                       f"{two(a['rule']['ann'], b['rule']['ann'], pc, 2)} | {two(a['ctrl']['ann'], b['ctrl']['ann'], pc, 2)} | "
                       f"{two(a['rule']['mdd'], b['rule']['mdd'], pc)} | {two(a['ctrl']['mdd'], b['ctrl']['mdd'], pc)} | {pc(W[w]['describe']['exposure_avg'])} |")
        out += ["", f"**成本每边 {COST_NAME[ck]}，分段**", "",
                "| 段 | 做法 | 每年多赚 | t | 夏普：做法 | 夏普：对照 |", "|---|---|---|---|---|---|"]
        for i in range(n_span):
            for w, _, _ in WAYS:
                a, b = cells(w, ck, "same", i), cells(w, ck, "late", i)
                out.append(f"| {a['span']} | {CN[w]} | {two(a['ann_excess'], b['ann_excess'])} | {two(a['t'], b['t'], num)} | "
                           f"{two(a['rule']['sharpe'], b['rule']['sharpe'], num, 3)} | {two(a['ctrl']['sharpe'], b['ctrl']['sharpe'], num, 3)} |")
        out.append("")

    # -- described only --
    out += ["## 只描述，不当线", "", "下面每一张都是算完以后看的，不拿来当规则，也不进判词。", "",
            "### a. 换手、拿多久、仓位", "",
            "「一年换手」= 一年买卖合计是账户的多少倍（买和卖各算一次）。「一次持有」= 一个行业连着在仓位里的交易日数。"
            "乙、丙是各起始日的中位数。", "",
            "| 做法 | 一年换手（倍） | 一年成本：0.0149% / 0.05%（个点） | 平均拿几个 | 平均仓位 | 空着的日子 | 一次持有：平均 / 中位（天） | 持有次数 | 两次挑之间没数卖掉 | 拿着的没数记 0（当天 / 晚一天） |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for w, _, _ in WAYS:
        d = W[w]["describe"]
        out.append(f"| {name[w]} | {d['turnover_year']:.2f} | {d['turnover_year'] * COST_LINE * 100:.2f} / {d['turnover_year'] * COST_SIDE * 100:.2f} | "
                   f"{d['names_avg']:.2f} | {pc(d['exposure_avg'])} | {pc(d['empty_share'])} | {d['hold_mean']:.1f} / {d['hold_median']:g} | "
                   f"{d['holdings']:,} | {d['sold_between']:g} 次 | {W[w]['cells']['m']['same']['gaps']:g} / {W[w]['cells']['m']['late']['gaps']:g} 次 |")
    out += ["", f"闸合上（大盘在 200 日线下方）的日子占 {pc(D['gate_share'])}，四种做法一样。各段的一年换手（倍）：", "",
            "| 段 | 甲 | 乙 | 丙 | 丁 |", "|---|---|---|---|---|"]
    for i in range(n_span):
        out.append(f"| {D['bounds'][i][0]} | " + " | ".join(f"{W[w]['describe']['spans'][i]['turnover_year']:.1f}" for w, _, _ in WAYS) + " |")
    out += ["", "### b. 各起始日（乙 5 个、丙 21 个）", "",
            f"成本每边 {COST_LINE * 100:.4f}%，全段。「每年比甲多」和「最深回撤」各取各的最好、中位、最差，不一定是同一个起始日。", "",
            "| 做法 | 成交 | 每年比甲多：最好 / 中位 / 最差 | t：最高 / 中位 / 最低 | 比甲多 > 0 的起始日 | t ≥ 2.4 的起始日 | 最深回撤：最浅 / 中位 / 最深 | 甲的最深回撤 |",
            "|---|---|---|---|---|---|---|---|"]
    for w in EVERY:
        for key, label, _ in R.TIMINGS:
            e, tb = W[w]["edge"]["m"][key], W[w]["table"]
            c = cells(w, "m", key)
            out.append(f"| {CN[w]} | {label} | {pts(e['ann']['best'])} / {pts(c['vs']['ann'])} / {pts(e['ann']['worst'])} | "
                       f"{num(e['t']['best'])} / {num(c['vs']['t'])} / {num(e['t']['worst'])} | "
                       f"{sum(1 for x in tb if x['m'][key]['ann'] > 0)} / {len(tb)} | {sum(1 for x in tb if x['m'][key]['t'] >= T_MIN)} / {len(tb)} | "
                       f"{pc(e['mdd']['best'])} / {pc(c['rule']['mdd'])} / {pc(e['mdd']['worst'])} | {pc(cells('jia', 'm', key)['rule']['mdd'])} |")
    out += ["", "每个起始日（每格两个数 = 当天收盘成交 / 晚一天成交）：", "",
            "| 做法 | 起始日 | 每年比甲多 | t | 最深回撤 | 每年比大盘多 | 一年换手（倍） |", "|---|---|---|---|---|---|---|"]
    for w in EVERY:
        for x in W[w]["table"]:
            s, l = x["m"]["same"], x["m"]["late"]
            out.append(f"| {CN[w]} | {x['offset']} | {two(s['ann'], l['ann'])} | {two(s['t'], l['t'], num)} | {two(s['mdd'], l['mdd'], pc)} | "
                       f"{two(s['excess'], l['excess'])} | {x['turnover_year']:.1f} |")
    out += ["", "### c. 文献里的标准做法", "",
            "涨幅看第 252 到第 21 个交易日之前（跳过最近一个月），不加别的筛选，每 21 个交易日换一次（21 个起始日，取中位数），拿前十，"
            "每个是总仓位的十分之一。候选和实验 26 一样（49 个行业加大盘）。上面一组用主账户的仓位（八成、同一道闸），"
            "最后一行满仓、不设闸，是为了和别人的数对口径。每格两个数 = 当天收盘成交 / 晚一天成交。", "",
            "| 版本 | 成本 | 每年比大盘多 | t | 夏普：做法 | 夏普：对照 | 每年比甲多 | t | 最深回撤 | 平均仓位 | 一年换手（倍） |",
            "|---|---|---|---|---|---|---|---|---|---|---|"]
    for kind, label, cks in (("classic", "八成、同一道闸", ("m", "c5", "c0")), ("classic_full", "满仓、不设闸", ("c0", "m"))):
        for ck in cks:
            a, b = C[kind]["cells"][ck]["same"]["all"], C[kind]["cells"][ck]["late"]["all"]
            d = C[kind]["describe"]
            vs = (f"{two(a['vs']['ann'], b['vs']['ann'])} | {two(a['vs']['t'], b['vs']['t'], num)}" if kind == "classic" else "— | —")
            out.append(f"| {label} | {COST_NAME[ck].split('（')[0]} | {two(a['ann_excess'], b['ann_excess'])} | {two(a['t'], b['t'], num)} | "
                       f"{two(a['rule']['sharpe'], b['rule']['sharpe'], num, 3)} | {two(a['ctrl']['sharpe'], b['ctrl']['sharpe'], num, 3)} | {vs} | "
                       f"{two(a['rule']['mdd'], b['rule']['mdd'], pc)} | {pc(d['exposure_avg'])} | {d['turnover_year']:.1f} |")
    cd = C["classic"]["describe"]
    ce = C["classic"]["edge"]["m"]
    out += ["", f"八成加闸那一版：平均拿 {cd['names_avg']:.2f} 个，一次持有平均 {cd['hold_mean']:.0f} 天（中位 {cd['hold_median']:g} 天）。"
                f"21 个起始日里每年比大盘多（成本 0.0149%）最好 / 最差：当天收盘成交 {pts(ce['same']['excess']['best'])} / {pts(ce['same']['excess']['worst'])}，"
                f"晚一天成交 {pts(ce['late']['excess']['best'])} / {pts(ce['late']['excess']['worst'])}。分段（成本 0.0149%）：", "",
            "| 段 | 每年比大盘多 | t | 夏普：做法 | 夏普：对照 | 每年比甲多 | t |", "|---|---|---|---|---|---|---|"]
    for i in range(n_span):
        a, b = (C["classic"]["cells"]["m"][k]["spans"][i] for k in KEYS)
        out.append(f"| {a['span']} | {two(a['ann_excess'], b['ann_excess'])} | {two(a['t'], b['t'], num)} | {two(a['rule']['sharpe'], b['rule']['sharpe'], num, 3)} | "
                   f"{two(a['ctrl']['sharpe'], b['ctrl']['sharpe'], num, 3)} | {two(a['vs']['ann'], b['vs']['ann'])} | {two(a['vs']['t'], b['vs']['t'], num)} |")
    out += ["", "### d. 差从哪来", "",
            "每年比甲多 = 不扣成本的收益比甲多（+）或少（−）的，加上省下的成本。三栏都是每年、个点；乙、丙是各起始日的平均"
            "（平均才加得起来，所以最后一栏和线里用的中位数差一点，中位数列在旁边）。", "",
            "| 成本 | 做法 | 成交 | 不扣成本的收益比甲 | 省下的成本 | 合起来：每年比甲多 | 线里用的中位数 |", "|---|---|---|---|---|---|---|"]
    for ck in ("m", "c5"):
        for w in SLOW:
            for key, label, _ in R.TIMINGS:
                s = split(w, ck, key)
                out.append(f"| {COST_NAME[ck].split('（')[0]} | {CN[w]} | {label} | {pts(s['gross'], 3)} | {pts(s['saved'], 3)} | {pts(s['ann'], 3)} | "
                           f"{pts(cells(w, ck, key)['vs']['ann'], 3)} |")
    out += ["", f"分段（成本 {COST_LINE * 100:.4f}%；每格三个数 = 不扣成本的收益比甲 / 省下的成本 / 合起来）：", "",
            "| 段 | 乙：当天收盘成交 | 乙：晚一天成交 | 丙：当天收盘成交 | 丙：晚一天成交 | 丁：当天收盘成交 | 丁：晚一天成交 |", "|---|---|---|---|---|---|---|"]
    for i in range(n_span):
        row = []
        for w in SLOW:
            for key in KEYS:
                s = split(w, "m", key, i)
                row.append(f"{pts(s['gross'])} / {pts(s['saved'])} / {pts(s['ann'])}")
        out.append(f"| {D['bounds'][i][0]} | " + " | ".join(row) + " |")
    ck = rep["checks"]
    sr = ck.get("second_reading_differs")
    out += ["", "### e. 核对", "",
            f"- 甲对实验 26 那一页写下的数（成本 0.05%、不算成本、量到的成本；全段和五段；多赚、t、年化、夏普、最深回撤）：逐格对得上"
            f"（最大差{'不到' if ck['exp26_gap'] <= TOL26 else '超过'}十亿分之一，那一页的数只留了 12 位小数）。",
            f"- 乙、丙在挑的那天的仓位和甲那天的仓位：{ck['pick_days_differ_from_jia']} 天不一样（全部起始日合计）。",
            f"- 两次挑之间多出过名字的日子：{ck['names_changed_between_picks']} 天。"]
    if sr:
        out.append(f"- 不调用引擎、另写了一遍四种做法，逐天对仓位（共 {D['file_days']:,} 天，乙丙是全部起始日合计）：甲 {sr['jia']} 天不一样，"
                   f"乙 {sr['yi']} 天，丙 {sr['bing']} 天，丁 {sr['ding']} 天。")
    out.append(f"- 甲减甲自己：差、t 都是 {ck['jia_minus_jia']:g}；「差从哪来」两栏相加和总数的出入{'不到' if ck['split_adds_up'] <= 1e-12 else '超过'}一万亿分之一。")
    out += ["", "## 读法里没写清、照不利的那边定的", ""] + [f"- {x}" for x in rep["choices"]]
    out += ["", "## 不足", ""] + [f"- {x}" for x in rep["limits"]]
    out += ["", "## 怎么重跑", "",
            "`python3 -m hero.research_industry_slow`（写这一页和同名的 .json）、`--check`（重算、和两个文件逐字对，不写）、"
            "`--selftest`（先拿编的数据试：间隔 1 的那套算法等于甲、两次挑之间名字不变而份额每天跟着闸走、不偷看未来、"
            "拿着的行业没数了当天卖掉并空着、`rank_buffer` 0 等于甲、一种做法减自己是 0、晚一天那一版等于仓位挪一天；"
            "再拿真文件对实验 26 写下的甲）。数据、候选、成交和 t 的算法都从 `hero/research_industry_rule.py` 引过来，没有另抄。"
            "数据是 Ken French 网站的三个文件，放在不进仓库的 `research/french-cache/`；文件有版权，仓库里只写结果和统计数。"
            "离线，不下单，不改配置。", ""]
    return "\n".join(out)


# ---- made-up data ----
def holed(data: R.Data, name: str, start: int, stop: int | None = None) -> R.Data:
    """The same data with `name` left without values on the days start .. stop - 1 (to the end when stop is None)."""
    n = len(data.dates)
    stop = n if stop is None else stop
    return R.Data(data.dates, {s: (data.ret[s][:start] + [None] * (stop - start) + data.ret[s][stop:]) if s == name
                               else data.ret[s] for s in data.names}, data.ret[MKT])


def between_picks_ok(data: R.Data, W: list[dict], every: int, offset: int, p: dict = GEN5, max_pos: float = MAX_POS) -> dict:
    """Day by day, by hand: on the days between picks no name is added, a name leaves only when it has no value,
    and every weight is min(gross_t / m, cap) with m the number of names at the last pick. Counts what it saw."""
    low = under_line(data.px[MKT])
    seen = {"bad": 0, "gate_moved": 0, "left": 0, "days": 0}
    m, at_pick = 0, {}
    for t, w in enumerate(W):
        if t >= offset and (t - offset) % every == 0:
            m, at_pick = len(w), w
            continue
        seen["days"] += 1
        before = W[t - 1] if t else {}
        gone = set(before) - set(w)
        seen["left"] += len(gone)
        each = min(p["gross_exposure"] * (momentum.BEAR_EXPOSURE_SCALE if low[t] else 1.0) / m, max_pos) if m else 0.0
        if set(w) - set(before) or any(data.ret[s][t] is not None for s in gone) or any(x != each for x in w.values()):
            seen["bad"] += 1
        if w and at_pick and each != next(iter(at_pick.values())):
            seen["gate_moved"] += 1
    return seen


def planted_classic(n: int = 300) -> R.Data:
    """Twelve industries that drift up by (j + 1) x 0.01% a day until 21 days before the end and then stand still;
    UP gains 1% a day until then and loses 3% a day afterwards; LATE stands still and then gains 5% a day."""
    cut = n - 1 - CLASSIC["skip"]
    ind = {f"N{j:02d}": [(j + 1) * 1e-4 if t <= cut else 0.0 for t in range(n)] for j in range(12)}
    ind["UP"] = [0.01 if t <= cut else -0.03 for t in range(n)]
    ind["LATE"] = [0.0 if t <= cut else 0.05 for t in range(n)]
    return R.Data(R.weekdays(n), ind, [0.0] * n)


def _cells(ann: float, t: float, spans: list[float], mdd: float) -> dict:
    return {"all": {"vs": {"ann": ann, "t": t}, "rule": {"mdd": mdd}}, "spans": [{"vs": {"ann": x}} for x in spans]}


def judge_cases() -> list[tuple]:
    """(what judge / decide gave, what it should give) for the wording of item 45."""
    five = [0.01] * 5
    jia = {k: _cells(0.0, 0.0, five, -0.50) for k in KEYS}

    def J(same: tuple, late: tuple) -> dict:
        return judge({"same": _cells(*same), "late": _cells(*late)}, jia)

    good = (0.02, 3.0, five, -0.50)
    cases = [(J(good, (0.01, 2.4, five, -0.52))["passed"], True),
             (J(good, (0.01, 2.39, five, -0.50))["pass_1"], False),
             (J(good, (-0.01, 3.0, five, -0.50))["pass_1"], False),
             (J(good, (0.01, 3.0, [0.01] * 4 + [-0.01], -0.50))["pass_2"], False),
             (J(good, (0.01, 3.0, [-0.01] + [0.01] * 4, -0.50))["pass_2"], True),
             (J((0.02, 3.0, [-0.01] + [0.01] * 4, -0.50), (0.01, 3.0, [0.01, -0.01, 0.01, 0.01, 0.01], -0.50))["positive"], 3),
             (J(good, (0.01, 3.0, five, -0.53))["pass_3"], False),
             (J(good, (0.01, 3.0, five, -0.5299))["pass_3"], True),
             (J((0.02, 3.0, five, -0.54), (0.01, 3.0, five, -0.40))["pass_3"], False),
             (J(good, (0.01, 3.0, five, -0.52))["dd_gap_cross"] < 0, True)]
    yes_, no_ = {"passed": True}, {"passed": False}
    cases += [(decide({"yi": yes_, "bing": yes_, "ding": yes_})["choice"], "bing"),
              (decide({"yi": yes_, "bing": no_, "ding": yes_})["choice"], "yi"),
              (decide({"yi": no_, "bing": no_, "ding": yes_})["choice"], "ding"),
              (decide({"yi": no_, "bing": no_, "ding": no_}), {"passed": [], "choice": None, "outcome": DROPPED})]
    return cases


def selftest(real: bool = True, cache: Path = R.CACHE) -> int:
    bad: list[str] = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{'  ' + note if note else ''}")
        if not cond:
            bad.append(name)

    data = R.synth(1500, 12, seed=5, vol=0.01)
    n = len(data.dates)
    jia = R.walk(data, GEN5, MKT)
    ranked = quick_ranked(data, GEN5)

    # 1  interval 1 is jia
    one = spaced(data, GEN5, MKT, 1, 0)
    ok("间隔 1、起始日 0：乙丙那套算法逐天等于甲（引擎每天走一遍）", one["weights"] == jia and not one["sold"] and one["picks"] == n and any(jia))

    # 2  between picks: names stay, weights follow the day's gate
    runs = {(k, o): spaced(data, GEN5, MKT, k, o) for k, o in ((5, 0), (5, 3), (21, 0), (21, 7), (21, 20))}
    seen = {key: between_picks_ok(data, r["weights"], *key) for key, r in runs.items()}
    ok("两次挑之间：名字不增不换，份额每天 = 当天的总仓位 ÷ 挑的那天的只数（上限两成）", all(s["bad"] == 0 for s in seen.values()),
       f"查了 {sum(s['days'] for s in seen.values())} 天")
    ok("两次挑之间：闸变了份额当天跟着变（这样的日子确实有）", all(s["gate_moved"] > 0 for s in seen.values()),
       f"{[s['gate_moved'] for s in seen.values()]} 天")
    ok("挑的那天的仓位 = 甲那天的仓位；第一次挑之前空着", all(r["weights"][t] == jia[t] for (k, o), r in runs.items() for t in range(o, n, k))
       and all(not w for (k, o), r in runs.items() for w in r["weights"][:o]))
    ok("另写的一遍（不调用引擎）逐天一样：乙、丙各起始日", all(quick_spaced(data, ranked, GEN5, k, o) == r["weights"] for (k, o), r in runs.items()))

    # 3  no look-ahead
    cut = 900
    short = R.Data(data.dates[: cut + 1], {s: data.ret[s][: cut + 1] for s in data.names}, data.ret[MKT][: cut + 1])
    other = R.synth(1500, 12, seed=77, vol=0.01)
    mixed = R.Data(data.dates, {s: data.ret[s][: cut + 1] + other.ret[s][cut + 1:] for s in data.names},
                   data.ret[MKT][: cut + 1] + other.ret[MKT][cut + 1:])
    ding = R.walk(data, dict(GEN5, rank_buffer=RANK_BUFFER), MKT)
    bear = R.gate_days(data)
    cl = classic(data, bear, 5)["weights"]
    same_cut = (all(spaced(short, GEN5, MKT, k, o)["weights"] == r["weights"][: cut + 1] for (k, o), r in runs.items())
                and R.walk(short, dict(GEN5, rank_buffer=RANK_BUFFER), MKT) == ding[: cut + 1]
                and classic(short, R.gate_days(short), 5)["weights"] == cl[: cut + 1])
    ok("不偷看未来：把数据截到某一天，乙、丙、丁、标准做法到那天为止的仓位一个不变", same_cut)
    later = spaced(mixed, GEN5, MKT, 21, 7)["weights"]
    ok("不偷看未来：把那天以后的数据换掉，到那天为止的不变，之后的变了",
       later[: cut + 1] == runs[(21, 7)]["weights"][: cut + 1] and later != runs[(21, 7)]["weights"]
       and classic(mixed, R.gate_days(mixed), 5)["weights"][: cut + 1] == cl[: cut + 1])

    # 4  a held industry that stops having values is sold that day and its share stays empty
    W7 = runs[(21, 7)]["weights"]
    t0 = next(t for t in range(7 + 21 * 20, n - 30, 21) if len(W7[t]) >= 2)
    x, m = next(iter(W7[t0])), len(W7[t0])
    hd = holed(data, x, t0 + 3)
    hr = spaced(hd, GEN5, MKT, 21, 7)
    Wh = hr["weights"]
    low = under_line(hd.px[MKT])
    each = [min(GEN5["gross_exposure"] * (momentum.BEAR_EXPOSURE_SCALE if low[t] else 1.0) / m, MAX_POS) for t in range(n)]
    ok("拿着的行业没数了：当天卖掉，记了一笔，之前的仓位不变",
       Wh[: t0 + 3] == W7[: t0 + 3] and [t0 + 3, x] in hr["sold"] and x in Wh[t0 + 2] and all(x not in w for w in Wh[t0 + 3:]))
    ok("空出来的那一份到下次挑之前一直空着，别的行业份额不变（分母还是挑的那天的只数）",
       all(set(Wh[t]) == set(W7[t0]) - {x} and all(v == each[t] for v in Wh[t].values())
           and abs(sum(Wh[t].values()) - (m - 1) * each[t]) < 1e-15 for t in range(t0 + 3, t0 + 21)),
       f"挑的那天 {m} 只，第 {t0 + 3} 天起少一只")
    hb = books(hd, Wh)
    ok("没数的那天收益记 0，并且数了出来（两种成交时刻）", [t0 + 3, x] in hb["same"]["gaps"] and [t0 + 3, x] in hb["late"]["gaps"]
       and [t0 + 4, x] in hb["late"]["gaps"] and [t0 + 4, x] not in hb["same"]["gaps"])
    ok("缺数的数据上另写的一遍也逐天一样；间隔 1 仍等于甲", quick_spaced(hd, quick_ranked(hd, GEN5), GEN5, 21, 7) == Wh
       and spaced(hd, GEN5, MKT, 1, 0)["weights"] == R.walk(hd, GEN5, MKT))
    gap = holed(data, x, t0 + 3, t0 + 4)
    Wg = spaced(gap, GEN5, MKT, 21, 7)["weights"]
    ok("只缺一天：这只卖掉以后到下次挑之前不买回来", all(x not in w for w in Wg[t0 + 3: t0 + 21]))

    # 5  rank_buffer
    ok("`rank_buffer` 0 就是甲（引擎和另写的一遍）", R.walk(data, dict(GEN5, rank_buffer=0), MKT) == jia
       and quick_buffered(data, ranked, GEN5, 0) == jia)
    tj, td = sum(R.turnover(jia)[0]), sum(R.turnover(ding)[0])
    ok("丁（`rank_buffer` 4）：另写的一遍逐天一样，和甲不一样，换手比甲少，拿着的都在合格名单前 9",
       quick_buffered(data, ranked, GEN5, RANK_BUFFER) == ding and ding != jia and td < tj
       and all(rk.index(s) < GEN5["top_n"] + RANK_BUFFER for w, rk in zip(ding, ranked) for s in w),
       f"换手合计 甲 {tj:.0f} 丁 {td:.0f}")

    # 6  booking: the same expressions as experiment 26's, the late version, a way minus itself
    bj = books(data, jia)
    exact = True
    for ck, cost in COSTS:
        for key, _, lag in R.TIMINGS:
            ref = R.book(data, jia, cost, lag)
            exact &= net(bj, key, lag, cost) == (ref["rule"], ref["ctrl"])
    ok("扣成本的两条线和实验 26 的记账逐位一样（三种成本、两种成交时刻）", exact)
    moved = books(data, [{}] + runs[(21, 7)]["weights"][:-1])
    b7 = books(data, runs[(21, 7)]["weights"])
    a1, a2 = net(moved, "same", 1, COST_LINE), net(b7, "late", 2, COST_LINE)
    ok("晚一天那一版 = 同样的仓位整体挪后一天", a1[0][2:] == a2[0][2:] and a1[1][2:] == a2[1][2:] and a2[0][:2] == [0.0, 0.0])
    bounds = R.span_bounds(data.dates, R.SYN_SPANS)
    base = pack(bj)
    itself = summarize(data, jia, bounds, [], base, bj)
    zero = max(abs(c["vs"][k]) for ck, _ in COSTS for key in KEYS
               for c in [itself["cells"][ck][key]["all"]] + itself["cells"][ck][key]["spans"] for k in ("ann", "t", "gross", "saved"))
    ok("一种做法减它自己：差、t、两栏拆分都是 0", zero == 0.0)
    s7 = summarize(data, runs[(21, 7)]["weights"], bounds, runs[(21, 7)]["sold"], base)
    adds, by_hand = 0.0, 0.0
    d0, d1 = bounds[0][1], bounds[-1][2]
    for ck, cost in COSTS:
        for key, _, lag in R.TIMINGS:
            v = s7["cells"][ck][key]["all"]["vs"]
            adds = max(adds, abs(v["gross"] + v["saved"] - v["ann"]))
            hand = cost * sum(bj["turn"][d - lag] - b7["turn"][d - lag] for d in range(d0, d1)) / (d1 - d0) * 252
            by_hand = max(by_hand, abs(hand - v["saved"]))
    v = s7["cells"]["m"]["same"]["all"]["vs"]
    ok("差 = 不扣成本的收益差 + 省下的成本（加得起来）；省下的成本和手算的一样，而且是正的",
       adds < 1e-12 and by_hand < 1e-12 and v["saved"] > 0, f"最大出入 {adds:.1e}")
    ok("纯噪音：丙比甲多出来的，和省下的成本分不开（3 个误差以内）", abs(v["ann"] - v["saved"]) < 3 * v["se"] * 252,
       f"差 {v['ann']:+.2%}/年，省下 {v['saved']:+.2%}/年，误差 {v['se'] * 252:.2%}")

    # 7  the medians are taken statistic by statistic
    med = tree([{"a": 1.0, "b": [5.0, {"c": 9.0}], "s": "x"}, {"a": 3.0, "b": [4.0, {"c": 7.0}], "s": "x"},
                {"a": 2.0, "b": [6.0, {"c": 8.0}], "s": "x"}], statistics.median)
    ok("起始日的中位数按每个统计量各取各的", med == {"a": 2.0, "b": [5.0, {"c": 8.0}], "s": "x"})

    # 8  the wording
    cases = judge_cases()
    ok("判词：t 正好 2.4 算过、2.39 不算；每段取差的再数；最后一段要正；回撤正好深 3 个点不算过；几种都过取丙、乙、丁",
       all(a == b for a, b in cases), f"{sum(a == b for a, b in cases)} / {len(cases)}")

    # 9  the literature's version
    pl = planted_classic()
    last = len(pl.dates) - 1
    want = ["UP"] + [f"N{j:02d}" for j in range(11, 2, -1)]
    got = classic(pl, None, offset=last % CLASSIC["every"])["weights"]
    shut = classic(pl, [True] * (last + 1), offset=last % CLASSIC["every"])["weights"]
    ok("标准做法：只看第 252 到第 21 天之前的涨幅（最近一个月的大涨大跌不算），取前十，每个是总仓位的十分之一",
       list(got[last]) == want and all(abs(x - 0.08) < 1e-15 for x in got[last].values())
       and all(abs(x - 0.024) < 1e-15 for x in shut[last].values())
       and list(classic(pl, None, offset=last % CLASSIC["every"], total=1.0)["weights"][last].values()) == [0.1] * 10)
    few = classic(pl, None, offset=last % CLASSIC["every"], top=20)["weights"][last]
    ok("标准做法：不足的时候少拿，每个仍是总仓位除以定好的个数；两次挑之间名字不动",
       len(few) == 15 and all(abs(x - 0.04) < 1e-15 for x in few.values())
       and all(set(a) == set(b) for t, (a, b) in enumerate(zip(cl, cl[1:]), 1) if (t - 5) % CLASSIC["every"]))

    # 10 the whole build on made-up data (its own checks raise when something is off)
    try:
        rep = build(data, 1, spans=R.SYN_SPANS)
        text = report(dict(json.loads(json.dumps(R.rounded(dict(rep, checks=dict(rep["checks"], exp26_gap=0.0)), 12))),
                           choices=CHOICES, limits=LIMITS))
        built = (all(v == 0 for v in rep["checks"]["second_reading_differs"].values()) and set(rep["lines"]) == set(SLOW)
                 and rep["ways"]["yi"]["offsets"] == 5 and rep["ways"]["bing"]["offsets"] == 21 and "## 三条线" in text
                 and all(rep["ways"][w]["describe"]["turnover_year"] < rep["ways"]["jia"]["describe"]["turnover_year"] for w in SLOW))
        note = "换手 " + " ".join(f"{CN[w]} {rep['ways'][w]['describe']['turnover_year']:.0f}" for w, _, _ in WAYS)
    except Exception as e:                                             # a failed inner check is a failed self-test
        built, note = False, repr(e)
    ok("整页在编的数据上算得出来：程序里的核对全过，三种换得少的换手都比甲少", built, note)

    if real:
        try:
            rd, info = R.load(cache)
            old = json.loads(EXP26.read_text())
        except Exception as e:                                         # no files: say so, fail
            ok("真文件和实验 26 那一页读得到", False, repr(e))
            rd = None
        if rd is not None:
            ok("真文件：26,360 行，1926-07-01 到 2026-10-30，49 个行业", all(info[k] == v for k, v in R.EXPECT.items()))
            rb = R.span_bounds(rd.dates)
            Wj = R.walk(rd, GEN5, MKT)
            mine = summarize(rd, Wj, rb)
            gap = against_exp26(mine["cells"], old)
            S, T = mine["cells"]["m"]["same"]["all"], mine["cells"]["m"]["late"]["all"]
            ok("真文件：甲逐格等于实验 26 那一页写下的数（成本 0.05%、不算成本、量到的成本；全段和五段）", gap <= TOL26,
               f"最大差 {gap:.1e}；量到的成本下每年比大盘多 {S['ann_excess']:+.4%} / {T['ann_excess']:+.4%}")
            head = 700
            hk = quick_ranked(rd, GEN5, end=head)
            ok("真文件头 700 天：另写的一遍和引擎逐天一样（乙、丙、丁）",
               quick_spaced(rd, hk, GEN5, 5, 3) == spaced(rd, GEN5, MKT, 5, 3, end=head)["weights"]
               and quick_spaced(rd, hk, GEN5, 21, 11) == spaced(rd, GEN5, MKT, 21, 11, end=head)["weights"]
               and quick_buffered(rd, hk, GEN5, RANK_BUFFER) == R.walk(rd, dict(GEN5, rank_buffer=RANK_BUFFER), MKT, end=head))
    print("selftest " + ("OK" if not bad else f"FAILED: {len(bad)}"))
    return 1 if bad else 0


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
    js, mdp = PAGE.with_suffix(".json"), PAGE.with_suffix(".md")
    if "--check" in args:
        if not js.exists() or not mdp.exists():
            print(f"没有 {js.name} / {mdp.name}，先不带参数跑一遍")
            return 1
        bad = R.diff_leaves(json.loads(js.read_text()), rep)
        if bad or mdp.read_text() != md:
            print(f"不一致：json 里 {len(bad)} 处" + ("" if mdp.read_text() == md else "，md 也不同"))
            for x in bad[:20]:
                print("  " + x)
            return 1
        print(f"OK（{took:.0f} 秒，{procs} 个进程）")
        return 0
    js.write_text(text)
    mdp.write_text(md)
    for w in SLOW:
        l = rep["lines"][w]
        print(f"{CN[w]}：每年比甲多（取差的）{l['mean']:+.4%}，t {l['t_worse']:.3f}；五段里正的 {l['positive']} 段，最后一段 {l['last']:+.4%}；"
              f"回撤比甲 {l['dd_gap_worse']:+.2%} -> ①{yes(l['pass_1'])} ②{yes(l['pass_2'])} ③{yes(l['pass_3'])}")
    print(f"判词：「{rep['verdict']['outcome']}」" + (f"（取{CN[rep['verdict']['choice']]}）" if rep["verdict"]["choice"] else ""))
    if json.loads((ROOT / "config" / "strategy.json").read_text()).get("stocks") != GEN5:
        print("注意：config/strategy.json 的 stocks 已经不是这里写死的第 5 代参数")
    print(f"wrote {js.relative_to(ROOT)} and {mdp.relative_to(ROOT)}（{took:.0f} 秒，{procs} 个进程）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
