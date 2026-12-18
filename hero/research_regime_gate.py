"""The main account's regime gate: SPY closes at or below its 200-day average -> total exposure x 0.3. Is it worth
having at the same risk, and is looking once a month no worse than looking every day?
(daily experiment 13, 12-17 evening; notes/experiments.md, 待做 12 的 ①)

Six lines side by side, generation 5 parameters, the two universes and two halves of experiments 8 and 9 (four cells:
returns realized 2018-01-08 .. 2021-12-31 and 2022-01-03 .. 2026-11-27):

  jia   the gate as it trades: every day, `momentum.is_bullish` false -> x 0.3. This is research_evolve_persist.series
        with the engine untouched.
  yi    no gate: never scaled.
  bing  looked at only on the last trading day of each month; the answer holds for the whole next month.
  ding  three closes in a row at or below the line to scale down, three in a row above it to scale back up.
  wu    scaled while SPY's 50-day average is below its 200-day average.
  ji    no timing, same risk: yi's daily returns times one constant k per cell, k = sd(jia) / sd(yi) in that cell.

How a line is run: `gated_series` is research_evolve_persist.series (backtest.run's loop) with the engine's
`momentum.is_bullish` swapped, for the length of the run only, for "not bear[t]", where bear[t] is that line's state
at close t. Ranking, selection, the per-name cap and the 0.3 itself stay the engine's own code
(momentum.target_weights). The swap lives in memory and is undone in a `finally`; no file under hero/ is written.
bear[t] reads SPY closes up to and including day t only. As in the engine, the weights decided at close t earn the
return from close t to close t + 1 (R[t], realized on dates[t + 1]) and the day's turnover costs backtest.COST.
The one piece of calendar knowledge bing uses is that day t is the last trading day of its month (the next trading
day falls in another month): the exchange calendar, known in advance, not a price.

The reading was fixed in notes/experiments.md before any number (READING below, copied) and is applied mechanically
on unrounded numbers. Everything else on the page is description. Exploration grade, record only: no orders, no
config, no trading code changed, no network.

Run: python3 -m hero.research_regime_gate             recompute, write research/2026-12-18-regime-gate.{json,md}
     python3 -m hero.research_regime_gate --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_regime_gate --selftest  offline checks on made-up prices, then the checks on real prices
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
import sys
import time
from pathlib import Path

from hero import backtest
from hero import research_evolve_knobs as K
from hero import research_evolve_persist as R
from hero.indicators import max_drawdown, sharpe, sma
from hero.strategies import momentum

DAY, NAME = "2026-12-18", "regime-gate"         # the page's date is fixed, so a rerun writes the same bytes
PATH = R.ROOT / "research" / f"{DAY}-{NAME}.json"
NOTES = R.ROOT / "notes" / "experiments.md"
ENGINE_FILES = ("hero/strategies/momentum.py", "hero/backtest.py", "hero/indicators.py")

GEN5 = {**R.BASE, **K.GEN5}                     # config/strategy.json `stocks` (rebalance_drift is live-only)
FAST, CONFIRM = 50, 3                           # wu's fast average; ding's run length
MDD_VALUE, MDD_WORSE = 0.05, 0.03               # the two drawdown lines of the reading, in return points
MIN_CELLS = 3
EPS = 1e-12                                     # float slack on the two drawdown margins only
TOP = 20

LINES = (("jia", "甲", "现在的闸（每天看）"), ("yi", "乙", "不设闸"), ("bing", "丙", "每月最后一个交易日才看"),
         ("ding", "丁", f"连续 {CONFIRM} 天"), ("wu", "戊", f"{FAST} / {momentum.REGIME_SMA} 交叉"),
         ("ji", "己", "同样风险的固定仓位"))
LINE_NAME = {k: f"{c} {n}" for k, c, n in LINES}
GATED = ("jia", "bing", "ding", "wu")           # the lines that have a state to switch
SLICES = ("1", "2", "all")
SLICE_NAME = {"1": "前半", "2": "后半", "all": "全段"}
WORTH, WORTHLESS, UNCLEAR = "同样风险下闸是值的", "同样风险下也不赚、也不护", "说不清"
TRIAL, WAIT, NOT_JUDGED = "可以写「闸改成每月看一次」的主账户试验方案", "不动，等更长的历史", "不判"

# notes/experiments.md, the 12-17 evening row, "读法" column, verbatim (the checks compare it with the file)
READING = ("事先写死，不看结果改。先说清这一段的局限：2018–2026 只有 2022 一次拖得久的下跌，别人的长回测说这道闸在 2010 年代起步的十年里没赢过满仓、"
           "赢在大熊市——所以**这一段不拿来判「该不该拆闸」**，只判两件事。**第一件：同样风险下闸值不值**——比甲和己：四格里至少三格甲的总收益高于己，"
           "或者至少三格甲的最深回撤比己浅 5 个点以上 →「同样风险下闸是值的」，不动；四格里至少三格甲的总收益低于己、而且最深回撤没有比己浅 5 个点 →"
           "「同样风险下也不赚、也不护」；其余 →「说不清」，不动。**第二件：只在第一件是「也不赚、也不护」时才看**——慢一点的看法（丙，每月看一次）是不是不比现在差："
           "四格里至少三格丙的总收益 ≥ 甲，而且没有一格丙的最深回撤比甲深 3 个点以上 → 写一份主账户的试验方案「闸改成每月最后一个交易日才看」"
           "（照 12-08 定的主账户试验规矩：一次一样、并排记原规则的演算、最长 60 个交易日、落后 $2,000 就停；下一个交易日收盘后上，上之前告诉用户），今晚不改代码；"
           "不满足 → 不动，记线索，等更长的历史再看。无论哪种结果，今晚都不拆闸、不改 `BEAR_EXPOSURE_SCALE`。不许看了结果再挪线（三格、5 个点、3 个点）。")


# ---- the gate's state, one flag per day (True = scaled to x 0.3 for the weights decided at that close) ----
def below_line(spy: list[float]) -> list[bool]:
    """jia: the engine's own test, day by day. below[t] reads spy[: t + 1] only."""
    return [not momentum.is_bullish(spy[max(0, t + 1 - R.TAIL): t + 1]) for t in range(len(spy))]


def monthly(dates: list[str], below: list[bool]) -> list[bool]:
    """bing: the state changes only at the close of the last trading day of a month, to what jia reads that day, and
    then holds through every close of the next month. Not scaled before the first month end. The last day of the
    data is never treated as a month end (the day after it is unknown); no weight is ever decided on it."""
    out, cur = [], False
    for t in range(len(dates)):
        if t + 1 < len(dates) and dates[t + 1][:7] != dates[t][:7]:
            cur = below[t]
        out.append(cur)
    return out


def confirmed(below: list[bool], k: int = CONFIRM) -> list[bool]:
    """ding: scaled once the last k closes (today included) were all at or below the line; back to full once the last
    k were all above it; unchanged otherwise. Starts unscaled."""
    out, cur = [], False
    for t in range(len(below)):
        if t >= k - 1:
            last = below[t - k + 1: t + 1]
            if all(last):
                cur = True
            elif not any(last):
                cur = False
        out.append(cur)
    return out


def crossed(spy: list[float], fast: int = FAST, slow: int = momentum.REGIME_SMA) -> list[bool]:
    """wu: the fast average is strictly below the slow one at today's close. Not scaled while the slow one is short
    of history (the engine's rule for its own line)."""
    out = []
    for t in range(len(spy)):
        xs = spy[max(0, t + 1 - slow): t + 1]
        f, s = sma(xs, fast), sma(xs, slow)
        out.append(f is not None and s is not None and f < s)
    return out


def states(dates: list[str], spy: list[float]) -> dict[str, list[bool]]:
    below = below_line(spy)
    return {"jia": below, "yi": [False] * len(spy), "bing": monthly(dates, below), "ding": confirmed(below),
            "wu": crossed(spy)}


# ---- one line, the whole history ----
def gated_series(closes: dict[str, list[float]], p: dict, regime: str, max_pos: float, start: int, end: int,
                 bear: list[bool], tail: int | None = R.TAIL) -> list[float]:
    """research_evolve_persist.series with one thing replaced: on day t the engine's regime test answers
    `not bear[t]`. momentum.is_bullish is swapped in memory for the length of this call and put back in `finally`."""
    if regime not in closes:
        raise ValueError(f"{regime} is not in this universe: the engine would never apply the gate")
    flag = [False]
    old = momentum.is_bullish
    momentum.is_bullish = lambda xs: not flag[0]
    try:
        rets, w_prev = [], {}
        for t in range(start, end - 1):
            flag[0] = bear[t]
            lo = 0 if tail is None else max(0, t + 1 - tail)
            w = momentum.target_weights({s: xs[lo: t + 1] for s, xs in closes.items()}, p, regime, max_pos,
                                        held=frozenset(w_prev), macro_closes=None)
            turnover = sum(abs(w.get(s, 0) - w_prev.get(s, 0)) for s in set(w) | set(w_prev))
            rets.append(sum(wt * (closes[s][t + 1] / closes[s][t] - 1) for s, wt in w.items())
                        - backtest.COST * turnover)
            w_prev = w
    finally:
        momentum.is_bullish = old
    return rets


def sd(xs: list[float]) -> float:
    """Sample standard deviation, the one hero.indicators.sharpe divides by."""
    mu = sum(xs) / len(xs)
    return math.sqrt(sum((x - mu) ** 2 for x in xs) / (len(xs) - 1))


def same_risk(jia: list[float], yi: list[float]) -> tuple[float, list[float]]:
    """ji: (k, k x yi) with k = sd(jia) / sd(yi) over exactly these days. Costs are scaled along with the rest."""
    k = sd(jia) / sd(yi)
    return k, [k * r for r in yi]


# ---- numbers ----
def line_metrics(rets: list[float], bear: list[bool] | None, g0: int, g1: int) -> dict:
    """rets = R[g0 .. g1 - 1]. A switch is counted on the first close that decides weights under the new state
    (bear[t] != bear[t - 1], g0 <= t < g1), so the two halves add up to the whole."""
    eq = [1.0]
    for r in rets:
        eq.append(eq[-1] * (1 + r))
    out = {"days": len(rets), "total": eq[-1] - 1, "sharpe": sharpe(rets), "mdd": max_drawdown(eq),
           "vol": sd(rets) * math.sqrt(252), "switches": 0, "bear_days": 0}
    if bear is not None:
        out["switches"] = sum(bear[t] != bear[t - 1] for t in range(g0, g1))
        out["bear_days"] = sum(bear[g0: g1])
    return out


def episodes(below: list[bool], jia: list[float], yi: list[float], g0: int, g1: int, dates: list[str],
             spy: list[float]) -> list[dict]:
    """Each stretch below the line inside R[g0 .. g1 - 1]: closes t0 .. t1 decide scaled weights, the close t1 + 1
    scales back up. `diff` = jia's compounded return minus yi's over R[t0 .. t1 + 1]: the scaled days plus the day
    that carries the cost of scaling back (on that day the two hold the same weights and differ only by that cost).
    jia and yi are whole series from day WARMUP. A stretch cut by either end of the window is marked."""
    out, t = [], g0
    while t < g1:
        if not below[t]:
            t += 1
            continue
        t0 = t
        while t < g1 and below[t]:
            t += 1
        t1 = t - 1
        last = min(t1 + 1, g1 - 1)                      # the last return counted (R[last])
        a, b = R.cut(jia, t0, last + 1), R.cut(yi, t0, last + 1)
        out.append({"from": dates[t0], "to": dates[t1], "back": dates[t1 + 1] if t1 + 1 < g1 else None,
                    "days": t1 - t0 + 1, "jia": R.compound(a), "yi": R.compound(b),
                    "diff": R.compound(a) - R.compound(b), "spy": spy[last + 1] / spy[t0] - 1,
                    "clipped": bool(t0 == g0 and below[g0 - 1]) or t1 + 1 >= g1})
    return out


def by_state(rets: list[float], bear: list[bool], g0: int) -> dict:
    """rets[i] is R[g0 + i]; it is filed under the state its weights were decided in (bear[g0 + i], the close before
    the day the return is realized on)."""
    out = {}
    for key, want in (("below", True), ("above", False)):
        xs = [r for i, r in enumerate(rets) if bear[g0 + i] is want]
        out[key] = {"days": len(xs), "share": len(xs) / len(rets),
                    "vol": sd(xs) * math.sqrt(252) if len(xs) > 1 else None,
                    "mean_ann": statistics.mean(xs) * 252 if xs else None}
    return out


def extremes(rets: list[float], bear: list[bool], g0: int, dates: list[str], n: int = TOP) -> dict:
    """The n best and n worst days of a series (ties broken by date), and how many were decided below the line."""
    order = sorted(range(len(rets)), key=lambda i: (rets[i], i))
    out = {}
    for key, idx in (("up", order[::-1][:n]), ("down", order[:n])):
        out[key] = {"n": len(idx), "below": sum(bear[g0 + i] for i in idx),
                    "days": [[dates[g0 + i + 1], rets[i], bool(bear[g0 + i])] for i in idx]}
    return out


# ---- the reading ----
def first_question(cells: dict[str, dict]) -> dict:
    """cells[c] = {"jia": metrics, "ji": metrics}. Drawdowns are negative: shallower by 5 points = larger by 0.05."""
    rows = {}
    for c, m in cells.items():
        gap = m["jia"]["mdd"] - m["ji"]["mdd"]
        rows[c] = {"total_jia": m["jia"]["total"], "total_ji": m["ji"]["total"],
                   "mdd_jia": m["jia"]["mdd"], "mdd_ji": m["ji"]["mdd"], "mdd_gap": gap,
                   "higher": m["jia"]["total"] > m["ji"]["total"], "lower": m["jia"]["total"] < m["ji"]["total"],
                   "shallower": gap >= MDD_VALUE - EPS}
    higher = sum(r["higher"] for r in rows.values())
    lower = sum(r["lower"] for r in rows.values())
    shallower = sum(r["shallower"] for r in rows.values())
    lower_unprotected = sum(r["lower"] and not r["shallower"] for r in rows.values())
    worth = higher >= MIN_CELLS or shallower >= MIN_CELLS

    def verdict(worthless: bool) -> str:
        return WORTH if worth else WORTHLESS if worthless else UNCLEAR

    # the second branch as the task spells it out: the cells that are lower must themselves be unprotected
    used = verdict(lower_unprotected >= MIN_CELLS)
    # two other ways the sentence in the notes can be read; reported, not used
    alt = {"三格收益低，且回撤浅 5 个点的格不到三格": verdict(lower >= MIN_CELLS and shallower < MIN_CELLS),
           "三格收益低，且没有一格回撤浅 5 个点": verdict(lower >= MIN_CELLS and shallower == 0)}
    return {"cells": rows, "higher": higher, "lower": lower, "shallower": shallower,
            "lower_unprotected": lower_unprotected, "verdict": used, "other_readings": alt,
            "readings_agree": all(v == used for v in alt.values())}


def second_question(cells: dict[str, dict], first: str) -> dict:
    """cells[c] = {"jia": metrics, "bing": metrics}. Judged only when the first answer is WORTHLESS."""
    rows = {}
    for c, m in cells.items():
        gap = m["bing"]["mdd"] - m["jia"]["mdd"]            # negative = bing's drawdown is the deeper one
        rows[c] = {"total_bing": m["bing"]["total"], "total_jia": m["jia"]["total"],
                   "mdd_bing": m["bing"]["mdd"], "mdd_jia": m["jia"]["mdd"], "mdd_gap": gap,
                   "not_lower": m["bing"]["total"] >= m["jia"]["total"], "deeper": -gap >= MDD_WORSE - EPS}
    not_lower = sum(r["not_lower"] for r in rows.values())
    deeper = sum(r["deeper"] for r in rows.values())
    holds = not_lower >= MIN_CELLS and deeper == 0
    return {"cells": rows, "not_lower": not_lower, "deeper": deeper, "judged": first == WORTHLESS,
            "condition_holds": holds, "verdict": (TRIAL if holds else WAIT) if first == WORTHLESS else NOT_JUDGED}


# ---- checks on the real run (raise: nothing is written when one fails) ----
def file_hashes() -> dict[str, str]:
    return {f: hashlib.sha256((R.ROOT / f).read_bytes()).hexdigest() for f in ENGINE_FILES}


def no_peek(dates: list[str], spy: list[float], st: dict[str, list[bool]], at: list[int]) -> int:
    """Prices after day T tripled: every line's state up to and including T must not move. Returns the days compared."""
    seen = 0
    for T in at:
        bent = spy[: T + 1] + [x * 3 for x in spy[T + 1:]]
        alt = states(dates, bent)
        for k, xs in st.items():
            if alt[k][: T + 1] != xs[: T + 1]:
                raise RuntimeError(f"{k}: the state up to {dates[T]} changes with prices after it")
            seen += T + 1
    return seen


# ---- the whole page ----
def build(dates: list[str], prices: dict, main: list[str], first_end: str = K.FIRST_END,
          second_start: str = K.SECOND_START, last: str = K.LAST) -> dict:
    before = file_hashes()
    engine_fn, engine_scale = momentum.is_bullish, momentum.BEAR_EXPOSURE_SCALE
    unis = {"main": main, "alt": R.alt_universe(prices, main)}
    b0 = R.decision_days(dates)[0]
    hv = K.halves(dates, b0, first_end, second_start, last)
    end = hv["2"][1]
    win = {"1": hv["1"], "2": hv["2"], "all": (b0, end)}
    n = len(dates)
    spy = prices[R.REGIME]
    st = states(dates, spy)
    below = st["jia"]

    S: dict[str, dict[str, list[float]]] = {}
    check = {"jia_is_engine": True, "yi_differs_on": {}, "yi_same_on": {}}
    for u, syms in unis.items():
        closes = {s: prices[s] for s in syms}
        engine = R.series(closes, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, n)       # the engine, nothing swapped
        S[u] = {k: gated_series(closes, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, n, st[k]) for k in GATED + ("yi",)}
        if S[u]["jia"] != engine:
            raise RuntimeError(f"{u}: the gated run with jia's state is not the engine's own series")
        S[u]["jia"] = engine
        # yi and jia hold the same names always; they differ only while scaled, and on the day after (cost of
        # scaling back). Everywhere else they must be identical to the last bit.
        quiet = [t for t in range(R.WARMUP + 1, n - 1) if not below[t] and not below[t - 1]]
        loud = [t for t in range(R.WARMUP + 1, n - 1) if below[t] or below[t - 1]]
        if any(S[u]["yi"][t - R.WARMUP] != engine[t - R.WARMUP] for t in quiet):
            raise RuntimeError(f"{u}: yi differs from jia on a day the gate was not involved")
        check["yi_same_on"][u] = len(quiet)
        check["yi_differs_on"][u] = sum(S[u]["yi"][t - R.WARMUP] != engine[t - R.WARMUP] for t in loud)
        if not check["yi_differs_on"][u]:
            raise RuntimeError(f"{u}: yi never differs from jia: the swap did nothing")
    if momentum.is_bullish is not engine_fn or momentum.BEAR_EXPOSURE_SCALE != engine_scale or file_hashes() != before:
        raise RuntimeError("the engine was not left as it was found")
    check["states_no_peek_days"] = no_peek(dates, spy, st, [b0, (b0 + end) // 2, end - 1])
    check["engine_files_sha256"] = {f: h[:16] for f, h in before.items()}
    check["reading_in_notes"] = READING in NOTES.read_text() if NOTES.exists() else None
    if check["reading_in_notes"] is False:
        raise RuntimeError("READING is no longer the text in notes/experiments.md")

    table: dict[str, dict] = {}
    ks: dict[str, dict] = {}
    sd_gap = 0.0
    for u in unis:
        table[u], ks[u] = {}, {}
        for sl, (g0, g1) in win.items():
            jia, yi = R.cut(S[u]["jia"], g0, g1), R.cut(S[u]["yi"], g0, g1)
            k, ji = same_risk(jia, yi)
            sd_gap = max(sd_gap, abs(sd(ji) - sd(jia)))
            row = {ln: line_metrics(R.cut(S[u][ln], g0, g1), st[ln], g0, g1) for ln in GATED + ("yi",)}
            row["ji"] = line_metrics(ji, None, g0, g1)
            table[u][sl] = {ln: row[ln] for ln, _, _ in LINES}
            ks[u][sl] = {"k": k, "sd_jia": sd(jia), "sd_yi": sd(yi), "exposure": k * GEN5["gross_exposure"]}
    if sd_gap > 1e-12:
        raise RuntimeError(f"ji's daily volatility is not jia's ({sd_gap})")
    check["ji_sd_gap"] = sd_gap

    cells = {c: table[u][h] for c, u, h in K.CELLS}
    q1 = first_question({c: {"jia": m["jia"], "ji": m["ji"]} for c, m in cells.items()})
    q2 = second_question({c: {"jia": m["jia"], "bing": m["bing"]} for c, m in cells.items()}, q1["verdict"])

    days = dates[b0 + 1: end + 1]
    eps, years, state, ext, rob = {}, {}, {}, {}, {}
    for u in unis:
        e = episodes(below, S[u]["jia"], S[u]["yi"], b0, end, dates, spy)
        saved = [x for x in e if x["diff"] > 0]
        eps[u] = {"n": len(e), "saved": len(saved), "lost": sum(x["diff"] < 0 for x in e),
                  "median_days": statistics.median(x["days"] for x in e) if e else None,
                  "sum_diff": sum(x["diff"] for x in e), "sum_saved": sum(x["diff"] for x in saved),
                  "sum_lost": sum(x["diff"] for x in e if x["diff"] < 0),
                  "one_day": sum(x["days"] == 1 for x in e), "week_or_less": sum(x["days"] <= 5 for x in e),
                  "list": e}
        yj = R.metrics(R.cut(S[u]["jia"], b0, end), days)["years"]
        yy = R.metrics(R.cut(S[u]["yi"], b0, end), days)["years"]
        years[u] = {y: {"jia": yj[y], "yi": yy[y], "diff": yj[y] - yy[y],
                        "episodes": sum(x["from"][:4] == y for x in e),
                        "saved": sum(x["from"][:4] == y and x["diff"] > 0 for x in e),
                        "bear_days": sum(below[t] for t in range(b0, end) if dates[t + 1][:4] == y)} for y in yj}
        yi_all = R.cut(S[u]["yi"], b0, end)
        state[u] = by_state(yi_all, below, b0)
        ext[u] = extremes(yi_all, below, b0, dates)
        rob[u] = R.robust_row([(x["from"], x["diff"]) for x in e], dates[end], 0.0) if e else None
    spy_rets = [spy[t + 1] / spy[t] - 1 for t in range(b0, end)]
    state["spy"] = by_state(spy_rets, below, b0)
    ext["spy"] = extremes(spy_rets, below, b0, dates)

    rep = {"day": DAY,
           "prices": {"file": "research/blackbox/prices.json", "from": dates[0], "to": dates[-1], "days": n,
                      "last_used": dates[end], "unused_days": n - 1 - end,
                      "digest": R.digest(dates, prices, sorted(set(unis["main"]) | set(unis["alt"])))},
           "params": {"set": R.label(K.GEN5), "stocks": GEN5, "regime": R.REGIME, "max_pos": R.MAX_POS,
                      "regime_sma": momentum.REGIME_SMA, "bear_scale": momentum.BEAR_EXPOSURE_SCALE,
                      "fast": FAST, "confirm": CONFIRM, "cost": backtest.COST, "warmup": R.WARMUP,
                      "warmup_day": dates[R.WARMUP], "first_decision_day": dates[b0],
                      "first_end": first_end, "second_start": second_start, "last": last,
                      "mdd_value": MDD_VALUE, "mdd_worse": MDD_WORSE, "min_cells": MIN_CELLS},
           "reading": READING,
           "universes": {u: {"name": K.UNI_NAME[u], "symbols": syms} for u, syms in unis.items()},
           "slices": {sl: {"first": dates[g0 + 1], "last": dates[g1], "days": g1 - g0} for sl, (g0, g1) in win.items()},
           "lines": {k: n_ for k, n_ in LINE_NAME.items()},
           "table": table, "same_risk": ks, "first": q1, "second": q2,
           "episodes": eps, "years": years, "by_state": state, "extremes": ext, "robust": rob,
           "gate_now": {k: bool(st[k][end]) for k in GATED},        # the state at the last close used (description)
           "selfcheck": check}
    return R.rounded(rep)


# ---- report ----
pct, num, share = R.pct, R.num, R.share


def report(rep: dict) -> str:
    P, T, Q1, Q2, SL = rep["params"], rep["table"], rep["first"], rep["second"], rep["slices"]
    cols = [(u, sl) for u in ("main", "alt") for sl in SLICES]
    head = " | ".join(f"{'主' if u == 'main' else '另'}·{SLICE_NAME[sl]}" for u, sl in cols)
    sep = "|---|" + "---|" * len(cols)
    L = [f"# 主账户那道闸——SPY 收在 200 日均线下方，总仓位乘 0.3——同样风险下值不值（每日实验 13，{DAY}）", "",
         "探索档，结果是**线索**，只记录：不下单、不改 `config/`、不改任何交易代码（闸只在研究脚本的内存里换）。", "",
         "## 结论（按事先写的读法）", "",
         f"- **第一件（同样风险下闸值不值，甲对己）：{Q1['verdict']}。**四格里甲的总收益高于己的 {Q1['higher']} 格、低于己的 {Q1['lower']} 格；"
         f"甲的最深回撤比己浅 5 个点以上的 {Q1['shallower']} 格；「收益低、回撤也没浅 5 个点」的 {Q1['lower_unprotected']} 格（线都是至少 {P['min_cells']} 格）。"]
    if Q1["readings_agree"]:
        L.append("  读法第二句的另外两种读法（见「第一件」一节）给出同一个结果。")
    else:
        L.append("  **读法第二句有别的读法，结果不一样**：" + "；".join(f"「{k}」→ {v}" for k, v in Q1["other_readings"].items()) + "。用的是出题时展开的那一种（见「第一件」一节）。")
    if Q2["judged"]:
        L.append(f"- **第二件（丙是不是不比甲差）：{Q2['verdict']}。**四格里丙的总收益 ≥ 甲的 {Q2['not_lower']} 格（线 ≥{P['min_cells']}），丙的最深回撤比甲深 3 个点以上的 {Q2['deeper']} 格（线 0）。")
    else:
        L.append(f"- **第二件（丙是不是不比甲差）：{NOT_JUDGED}**（第一件不是「也不赚、也不护」）。数照报：四格里丙的总收益 ≥ 甲的 {Q2['not_lower']} 格，丙的最深回撤比甲深 3 个点以上的 {Q2['deeper']} 格。")
    gaps = "、".join(f"{K.CELL_NAME[c]} {(Q1['cells'][c]['total_jia'] - Q1['cells'][c]['total_ji']) * 100:+.1f} 点" for c in K.CELL_KEYS)
    whole = "、".join(f"{'主' if u == 'main' else '另'} {(T[u]['all']['jia']['total'] - T[u]['all']['ji']['total']) * 100:+.1f} 点" for u in ("main", "alt"))
    slow = "、".join(f"{LINE_NAME[ln].split()[0]} {sum(T[u][h][ln]['total'] >= T[u][h]['jia']['total'] for _, u, h in K.CELLS)} 格" for ln in ("bing", "ding", "wu"))
    L += [f"- 这个「值」有多厚（只描述）：四格里甲减己的总收益是 {gaps}；全段（另算一个 k）{whole}。"
          "也就是主账户股票池上差得清楚，另一批标的上一格薄、一格反过来、全段合起来是己高——而第 5 代参数是带着这道闸、用主账户股票池这一段最后三年的价格搜出来的（见「不足」）。",
          f"- 慢一点的三种看法（只描述）：四格里总收益不低于甲的，{slow}。这一段里「每天看」没有输给慢的看法，和读到的长回测的说法不一样；"
          "但回测当天收盘就成交，换档最勤的甲受这个简化影响的日子最多（没量，见「不足」），又只有这一段。",
          "- 这一段（2018–2026）只有 2022 一次拖得久的下跌，读法事先写明**不拿它判「该不该拆闸」**；今晚不改交易代码、不改 `BEAR_EXPOSURE_SCALE`。", "",
          "## 读法（`notes/experiments.md` 12-17 晚那一行，原样）", "", "> " + rep["reading"], "",
          "## 做法", "",
          f"- 数据：`research/blackbox/prices.json` 的日线收盘（Yahoo 调整价），{rep['prices']['from']} 到 {rep['prices']['to']} 共 {rep['prices']['days']:,} 天，不取新数据。"
          f"最后用到的一天是 {rep['prices']['last_used']}；之后的 {rep['prices']['unused_days']} 天（不是收盘价）不进任何一格。只用这一份价格，没有和原始价、分钟线混着比。",
          f"- 参数：第 5 代（{P['set']}，`gross_exposure` {P['stocks']['gross_exposure']}、每只上限 {P['max_pos']:.0%}），`macro_closes=None`。"
          f"每条从第 {P['warmup']} 天（{P['warmup_day']}）起连续跑一遍，就是 `hero/research_evolve_persist.py` 的 `series`（`backtest.run` 的循环，扣 {P['cost']:.2%} × 换手），四格从这条收益上切，不在每格开头清仓重来。",
          f"- 四格（按收益落在哪一天分）：前半 {SL['1']['first']} 到 {SL['1']['last']}（{SL['1']['days']:,} 天），后半 {SL['2']['first']} 到 {SL['2']['last']}（{SL['2']['days']:,} 天）；"
          f"两批标的 = 主账户股票池、另一批（{'、'.join(rep['universes']['alt']['symbols'])}）。全段 = {SL['all']['first']} 到 {SL['all']['last']}（{SL['all']['days']:,} 天）。",
          f"- 六条怎么换：选股、排名、每只上限、乘 {P['bear_scale']} 都是引擎自己的代码（`momentum.target_weights`），只把它问「SPY 在不在线上」的那一下（`momentum.is_bullish`）在脚本的内存里换成各条自己的判断，跑完还原。"
          "每一天的判断只读到当天收盘为止的 SPY；和引擎一样，第 t 天收盘定的仓位吃第 t 到 t+1 天的收益。",
          f"  - 甲：引擎原样（SPY 收盘 ≤ {P['regime_sma']} 日均线 → ×{P['bear_scale']}）。乙：从不乘。",
          "  - 丙：只在每月最后一个交易日收盘看一次甲那个判断，结果从那天收盘起管到下个月最后一个交易日收盘之前（也就是下个月每一天的收益）。「今天是不是本月最后一个交易日」用的是交易日历，不是价格。",
          f"  - 丁：连续 {P['confirm']} 个收盘（含当天）都在线下才降，连续 {P['confirm']} 个都在线上才恢复，其余不变；起点不降。",
          f"  - 戊：SPY 的 {P['fast']} 日均线严格低于 {P['regime_sma']} 日均线时降。",
          "  - 己：把乙那一格的逐日收益整条乘常数 k，k = 甲那一格逐日收益的标准差 ÷ 乙那一格的；每一格各算各的，全段那两列另算一个 k（不是前后两半接起来）。己的夏普必然等于乙的。",
          "- 换档次数 = 那一格里状态变了几次（降一次、恢复一次各算一次），记在新状态第一次定仓位的那天。", "",
          "## 六条并排", "", "总收益：", "", "| | " + head + " |", sep]

    def grid(fmt) -> list[str]:
        return [f"| {LINE_NAME[ln]} | " + " | ".join(fmt(T[u][sl][ln]) for u, sl in cols) + " |" for ln, _, _ in LINES]

    L += grid(lambda m: pct(m["total"]))
    L += ["", "夏普（`hero.indicators.sharpe`）：", "", "| | " + head + " |", sep] + grid(lambda m: num(m["sharpe"]))
    L += ["", "最深回撤（`hero.indicators.max_drawdown`，每一格从 1 起算）：", "", "| | " + head + " |", sep] + grid(lambda m: pct(m["mdd"]))
    L += ["", "年化波动：", "", "| | " + head + " |", sep] + grid(lambda m: share(m["vol"], 1))
    L += ["", "换档次数（括号里是 ×0.3 的天数）：", "", "| | " + head + " |", sep]
    L += [f"| {LINE_NAME[ln]} | " + " | ".join(f"{T[u][sl][ln]['switches']}（{T[u][sl][ln]['bear_days']}）" for u, sl in cols) + " |" for ln in GATED]
    now = "、".join(f"{LINE_NAME[k].split()[0]}{'降着' if v else '没降'}" for k, v in rep["gate_now"].items())
    L += ["", f"换档只看 SPY，所以两批标的一样。最后用到的那个收盘（{rep['prices']['last_used']}）各条的状态：{now}。", "",
          "## 第一件：甲对己（四格）", "",
          "| 格 | 甲 总收益 | 己 总收益 | 甲高 / 低 | 甲 最深回撤 | 己 最深回撤 | 甲浅多少 | 浅 ≥5 个点 |", "|---|---|---|---|---|---|---|---|"]
    for c in K.CELL_KEYS:
        r = Q1["cells"][c]
        L.append(f"| {K.CELL_NAME[c]} | {pct(r['total_jia'])} | {pct(r['total_ji'])} | {'高' if r['higher'] else '低' if r['lower'] else '平'} | "
                 f"{pct(r['mdd_jia'])} | {pct(r['mdd_ji'])} | {r['mdd_gap'] * 100:+.1f} 点 | {'是' if r['shallower'] else '否'} |")
    L += ["", f"- 「值」那一支：甲高于己 {Q1['higher']} 格，或者回撤浅 5 个点以上 {Q1['shallower']} 格——要有一个 ≥{P['min_cells']}。",
          f"- 「也不赚、也不护」那一支，照出题时展开的读法（收益低的那些格自己也没浅 5 个点，这样的格 ≥{P['min_cells']}）：{Q1['lower_unprotected']} 格。",
          "- 记录表里那一句还能读成另外两种，一并算了，不挑：" + "；".join(f"「{k}」→ {v}" for k, v in Q1["other_readings"].items()) + "。",
          f"- 按用的读法：**{Q1['verdict']}**。", "",
          "## 第二件：丙对甲（四格）" + ("" if Q2["judged"] else "——不判，数照报"), "",
          "| 格 | 丙 总收益 | 甲 总收益 | 丙 ≥ 甲 | 丙 最深回撤 | 甲 最深回撤 | 丙比甲 | 深 ≥3 个点 |", "|---|---|---|---|---|---|---|---|"]
    for c in K.CELL_KEYS:
        r = Q2["cells"][c]
        L.append(f"| {K.CELL_NAME[c]} | {pct(r['total_bing'])} | {pct(r['total_jia'])} | {'是' if r['not_lower'] else '否'} | "
                 f"{pct(r['mdd_bing'])} | {pct(r['mdd_jia'])} | {r['mdd_gap'] * 100:+.1f} 点 | {'是' if r['deeper'] else '否'} |")
    L += ["", f"丙 ≥ 甲 {Q2['not_lower']} 格（线 ≥{P['min_cells']}），丙的回撤深 3 个点以上 {Q2['deeper']} 格（线 0）"
          + (f" → **{Q2['verdict']}**。" if Q2["judged"] else f"。第一件不是「也不赚、也不护」，这一件**{NOT_JUDGED}**。"), "",
          "## 甲的每一段线下行情（甲减乙）", "",
          "一段 = 从降到 ×0.3 的那个收盘，到恢复满仓之后第一个交易日的收盘；差 = 这一段里甲的累计收益减乙的累计收益。"
          "多带的最后那一天两条仓位一样，只差甲加回仓位的成本（引擎把换仓成本记在换仓之后那一天的收益里）。正 = 闸省了，负 = 闸亏了。「天数」只数 ×0.3 的收盘。", "",
          "| 标的 | 段数 | 省的 | 亏的 | 每段天数（中位） | 只有 1 天的 | 不超过 5 天的 | 省的合计 | 亏的合计 | 各段相加 |", "|---|---|---|---|---|---|---|---|---|---|"]
    for u in ("main", "alt"):
        e = rep["episodes"][u]
        L.append(f"| {K.UNI_NAME[u]} | {e['n']} | {e['saved']} | {e['lost']} | {num(e['median_days'], 1)} | {e['one_day']} | {e['week_or_less']} | "
                 f"{pct(e['sum_saved'])} | {pct(e['sum_lost'])} | {pct(e['sum_diff'])} |")
    L += ["", "逐段（SPY 一列是同一段日子里 SPY 自己的涨跌。闸是 SPY 涨回线上才恢复的，所以这一列多半是正的——这是切法带来的，不是发现）：", "",
          "| 降 | 最后一个线下收盘 | 天数 | SPY | 主：甲 | 主：乙 | 主：甲减乙 | 另：甲 | 另：乙 | 另：甲减乙 |", "|---|---|---|---|---|---|---|---|---|---|"]
    for a, b in zip(rep["episodes"]["main"]["list"], rep["episodes"]["alt"]["list"]):
        L.append(f"| {a['from']} | {a['to']}{'（被窗口截断）' if a['clipped'] else ''} | {a['days']} | {pct(a['spy'])} | {pct(a['jia'], 2)} | {pct(a['yi'], 2)} | {pct(a['diff'], 2)} | "
                 f"{pct(b['jia'], 2)} | {pct(b['yi'], 2)} | {pct(b['diff'], 2)} |")
    yrs = sorted(rep["years"]["main"])
    L += ["", "按年份（甲、乙各自按年复利，差 = 甲减乙；段数按降的那天算）：", "",
          "| 年 | 线下天数 | 段数（省的） | 主：甲 | 主：乙 | 主：差 | 另：甲 | 另：乙 | 另：差 |", "|---|---|---|---|---|---|---|---|---|"]
    for y in yrs:
        m, a = rep["years"]["main"][y], rep["years"]["alt"][y]
        L.append(f"| {y} | {m['bear_days']} | {m['episodes']}（主 {m['saved']} / 另 {a['saved']}） | {pct(m['jia'])} | {pct(m['yi'])} | {pct(m['diff'])} | "
                 f"{pct(a['jia'])} | {pct(a['yi'])} | {pct(a['diff'])} |")
    L += ["", "各段交给 `hero/robust.py`（一段当一笔，日期 = 降的那天，值 = 甲减乙，不另加成本）：", "",
          f"| 标的 | 段数 | 平均 | 去掉最好 {R.DROP} 段 | 中位数 | 省的比例 | 最近 3 个月（段数） | 提醒 |", "|---|---|---|---|---|---|---|---|"]
    for u in ("main", "alt"):
        s = rep["robust"][u]
        if s:
            rec = f"{pct(s['recent'][0], 2)}（{s['recent'][1]}）" if s["recent"] else "—"
            L.append(f"| {K.UNI_NAME[u]} | {s['n']} | {pct(s['mean'], 2)} | {pct(s['trim'], 2)} | {pct(s['median'], 2)} | {share(s['win'])} | {rec} | {'；'.join(s['flags']) or '—'} |")
    L += ["", "`robust.py` 的提醒线是为期权那种一笔几十个点的收益定的，这里一段只差零点几到几个点，「提醒」空着不等于没问题——看「去掉最好 3 段」和年份表。", "",
          "## 只描述、不设线的三样", "",
          "**1. 线下、线上的日子**（按定仓位那个收盘的状态分，也就是收益落地前一天收盘 SPY 在线的哪边；全段）：", "",
          "| | 线下：天数（占比） | 线下：年化波动 | 线下：平均日涨跌 × 252 | 线上：天数（占比） | 线上：年化波动 | 线上：平均日涨跌 × 252 |", "|---|---|---|---|---|---|---|"]
    for u, nm in (("main", "乙·主账户股票池"), ("alt", "乙·另一批标的"), ("spy", "SPY 拿着不动（参考）")):
        b, a = rep["by_state"][u]["below"], rep["by_state"][u]["above"]
        L.append(f"| {nm} | {b['days']}（{share(b['share'])}） | {share(b['vol'], 1)} | {pct(b['mean_ann'])} | {a['days']}（{share(a['share'])}） | {share(a['vol'], 1)} | {pct(a['mean_ann'])} |")
    L += ["", f"**2. 涨得最多、跌得最多的各 {TOP} 天**落在线下的有几天（全段；同上，按前一天收盘的状态）：", "",
          f"| | 涨得最多的 {TOP} 天里线下的 | 跌得最多的 {TOP} 天里线下的 | 线下的日子占全部的 |", "|---|---|---|---|"]
    for u, nm in (("main", "乙·主账户股票池"), ("alt", "乙·另一批标的"), ("spy", "SPY 拿着不动（参考）")):
        x = rep["extremes"][u]
        L.append(f"| {nm} | {x['up']['below']} | {x['down']['below']} | {share(rep['by_state'][u]['below']['share'])} |")
    L += ["", "**3. 己（同样风险的固定仓位）**：", "",
          "| 格 | k | 相当于总仓位 | 己 总收益 | 甲 总收益 | 己 最深回撤 | 甲 最深回撤 | 己 夏普（= 乙） | 甲 夏普 |", "|---|---|---|---|---|---|---|---|---|"]
    for u, sl in cols:
        k, m = rep["same_risk"][u][sl], T[u][sl]
        L.append(f"| {'主' if u == 'main' else '另'}·{SLICE_NAME[sl]} | {num(k['k'], 3)} | {share(k['exposure'], 1)} | {pct(m['ji']['total'])} | {pct(m['jia']['total'])} | "
                 f"{pct(m['ji']['mdd'])} | {pct(m['jia']['mdd'])} | {num(m['ji']['sharpe'])} | {num(m['jia']['sharpe'])} |")
    C = rep["selfcheck"]
    L += ["", f"「相当于总仓位」= k × `gross_exposure` {P['stocks']['gross_exposure']}：不择时、一直按这个比例拿着，日波动就和带闸的一样。", "",
          "## 自检（每次重算都跑，不过就不写文件）", "",
          "- 甲：用「换判断」的那套办法、喂甲自己的状态跑出来的逐日收益，和 `research_evolve_persist.series`（引擎一点没动）跑出来的**逐日完全相同**（两批标的）。",
          f"- 乙：闸没掺和的日子（当天和前一天 SPY 都在线上）和甲逐日完全相同（主 {C['yi_same_on']['main']:,} 天、另 {C['yi_same_on']['alt']:,} 天）；"
          f"其余日子里不同的有 主 {C['yi_differs_on']['main']} 天、另 {C['yi_differs_on']['alt']} 天。",
          f"- 不偷看：把某一天之后的 SPY 价格全乘 3，五条的状态到那一天为止一个都不变（三个截点，共比了 {C['states_no_peek_days']:,} 个状态）。",
          "- 己在每一格（和全段）的逐日标准差和甲的差不超过 1e-12。",
          "- 跑完 `momentum.is_bullish` 是原来那个函数、`BEAR_EXPOSURE_SCALE` 还是 0.3，`hero/strategies/momentum.py`、`hero/backtest.py`、`hero/indicators.py` 三个文件的哈希前后一样。",
          "- 读法那一段和 `notes/experiments.md` 里的逐字一致。", "",
          "## 不足", "",
          "- **只有 2018–2026 这一段、一次拖得久的下跌（2022）**。别人的长回测说这类闸赢在大熊市；这一段判不了「该不该拆闸」，读法也没让它判。",
          "- **回测是「当天收盘算、当天收盘成交」**，实盘第二天 09:40 才换仓。闸切换那天尤其受影响：线下行情多半从一根大阴线开始，回测当天收盘就降了仓，实盘要多挨一夜；恢复那天同理。这页六条都带同一个简化，甲换档最多、受影响的日子也最多；差多少这页没量（待做 24 那条量的就是这个）。",
          "- **第 5 代参数本身是在这一段里搜出来的**（每周进化带着甲这道闸、用主账户股票池最近三年的价格搜的），所以主账户股票池那两格的绝对水平偏乐观，而且偏向甲；另一批标的没有参与搜。",
          "- **己是近似**：整条收益乘 k，成本也跟着乘了 k（真的按 k 倍仓位拿，成本大致也是 k 倍，但每只 20% 的上限在仓位高的时候会咬人，这里没算）；k 是用整格的波动事后算的，实盘做不到事先知道。它只是「同样风险」的尺子，不是一条能照做的规则。",
          f"- `prices.json` 到 {rep['prices']['to']} 为止，**12 月的不在里面**（起因的 12-17 那天没有）。" + (
              f"数据里 SPY 从 {rep['episodes']['main']['list'][-1]['from']} 起收在线下，到最后用到的 {rep['prices']['last_used']} 还没回来："
              "这一段只进了开头几天，表里标了「被窗口截断」，没有恢复那一天的成本，它后来怎么走这页不知道。"
              if rep["gate_now"]["jia"] and rep["episodes"]["main"]["list"] else ""),
          "- 丙、丁、戊各只有一种写法（月末看一次、3 天、50 / 200），没有试别的数；「离线几个点才动」按事先说的没试。丙在第一个月末之前不降。",
          "- 每一格的最深回撤从那一格第一天起算，跨格的回撤（2021 年底到 2022 年）前半格看不到，全段那两列看得到。",
          "- 另一批标的是今天还在名单上的大公司，有幸存者偏差；两批都含 SPY，闸看的也是 SPY。",
          "- 线下行情的「段」按甲每天的状态切，一共没几段拖得久的，多数只有几天；各段相加不等于甲、乙总收益的差（复利，而且仓位基数不同）。", "",
          "## 重算", "",
          "`python3 -m hero.research_regime_gate`（十几秒）；`--check` 重算后和本页的 json 逐数比对；`--selftest` 用造的价格验各条的状态、不偷看、己的缩放和读法的判定。", ""]
    return "\n".join(L)


def compute() -> tuple[dict, str, str]:
    dates, prices = R.load_prices()
    missing = [s for s in R.UNIVERSE if s not in prices]
    if missing:
        raise SystemExit(f"prices.json 里缺：{missing}")
    cfg = json.loads((R.ROOT / "config" / "strategy.json").read_text())
    live = {k: v for k, v in cfg["stocks"].items() if k != "rebalance_drift"}
    if live != GEN5 or cfg["universe"] != R.UNIVERSE or cfg["regime_symbol"] != R.REGIME:
        print("注：config/strategy.json 现在的正股参数或股票池已经不是本页钉住的第 5 代那一组；本页照钉住的算")
    rep = build(dates, prices, R.UNIVERSE)
    return rep, json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n", report(rep)


# ---- selftest ----
def selftest() -> int:
    fails = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + note if note and not cond else ''}")
        if not cond:
            fails.append(name)

    # a line that creeps up from 100, dips to 90 twice (3 closes, then 40), comes back: states on known inputs
    n = 400
    spy = [100.0 + 0.01 * i for i in range(250)] + [90.0] * 3 + [103.0] * 2 + [90.0] * 40 + [104.0] * (n - 295)
    dates, _ = R.synth(n_days=n)
    below = below_line(spy)
    ok("a. jia's state is the engine's test day by day: at or below the 200-day average, never before 200 closes",
       below[:250] == [False] * 250 and below[250:253] == [True] * 3 and below[253:255] == [False] * 2
       and all(below[255:295]) and not any(below[295:]) and below_line([100.0] * 198 + [1.0]) == [False] * 199
       and below_line([100.0] * 199 + [1.0])[-1] is True and below_line([100.0] * 200)[-1] is True)
    mon = monthly(dates, below)
    ends = [t for t in range(n - 1) if dates[t + 1][:7] != dates[t][:7]]
    flips = [t for t in range(1, n) if mon[t] != mon[t - 1]]
    ok("b. bing changes only on the last trading day of a month, to jia's state that day, and holds through the next "
       "month; the last day of the data is never a month end",
       flips and all(t in ends for t in flips) and all(mon[t] == below[e] for e, e2 in zip(ends, ends[1:] + [n])
                                                        for t in range(e, e2))
       and not any(mon[: ends[0]]) and monthly(dates[:ends[3] + 1], below[:ends[3] + 1])[-1] == mon[ends[3] - 1],
       str(flips))
    ding = confirmed(below)
    ok("c. ding: down on the third close in a row below, up on the third in a row above, unchanged in between",
       ding[:252] == [False] * 252 and ding[252] is True and ding[253:255] == [True] * 2      # two closes above: stays down
       and all(ding[255:297]) and ding[297] is False and not any(ding[297:])
       and confirmed([True, True, False, True, True, True, False, False, True, False, False, False])
       == [False, False, False, False, False, True, True, True, True, True, True, False])
    wu = crossed(spy)
    first_cross = next(t for t in range(n) if wu[t])
    ok("d. wu: scaled exactly while the 50-day average is below the 200-day average",
       all(wu[t] == (sum(spy[t - 49: t + 1]) / 50 < sum(spy[t - 199: t + 1]) / 200) for t in range(199, n))
       and not any(wu[:199]) and first_cross > 250 and any(wu) and not wu[-1])

    # the swap, on made-up prices with a regime symbol that does go below its line
    sd_dates, prices = R.synth()
    m = len(sd_dates)
    st = states(sd_dates, prices[R.REGIME])
    engine_fn = momentum.is_bullish
    eng = R.series(prices, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, m)
    jia = gated_series(prices, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, m, st["jia"])
    yi = gated_series(prices, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, m, st["yi"])
    bl = st["jia"]
    quiet = [t for t in range(R.WARMUP + 1, m - 1) if not bl[t] and not bl[t - 1]]
    ok("e. the gated run fed jia's state is the engine's series to the last bit; the engine's function is put back",
       jia == eng and momentum.is_bullish is engine_fn and 20 < sum(bl[R.WARMUP:]) < m - R.WARMUP - 20,
       f"{sum(bl[R.WARMUP:])} days below")
    ok("e. yi is jia wherever the gate was not involved (today and yesterday above the line) and differs elsewhere",
       all(yi[t - R.WARMUP] == eng[t - R.WARMUP] for t in quiet) and yi != eng and len(quiet) > 100)
    scale = momentum.BEAR_EXPOSURE_SCALE
    momentum.BEAR_EXPOSURE_SCALE = 1.0
    try:
        unscaled = R.series(prices, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, m)
    finally:
        momentum.BEAR_EXPOSURE_SCALE = scale
    ok("e. yi is also what the engine does with BEAR_EXPOSURE_SCALE set to 1.0 (the other way to take the gate out)",
       unscaled == yi and momentum.BEAR_EXPOSURE_SCALE == 0.3)
    flat = {s: [100.0 + i * 0.01 for i in range(m)] if s == R.REGIME else xs for s, xs in prices.items()}
    ok("e. a regime symbol that never closes below its line: the two are the same series",
       gated_series(flat, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, m, [False] * m)
       == R.series(flat, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, m) and not any(below_line(flat[R.REGIME])))
    try:
        gated_series({s: xs for s, xs in prices.items() if s != R.REGIME}, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, m, bl)
        refused = False
    except ValueError:
        refused = momentum.is_bullish is engine_fn
    ok("e. a universe without the regime symbol is refused (the engine would silently skip the gate)", refused)

    # no peeking
    T = 700
    bent = {s: xs[: T + 1] + [x * 3 for x in xs[T + 1:]] for s, xs in prices.items()}
    st_bent = states(sd_dates, bent[R.REGIME])
    same = all(st_bent[k][: T + 1] == st[k][: T + 1] for k in st)
    moved = True
    for k in GATED:
        a = gated_series(prices, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, T + 6, st[k])
        b = gated_series(bent, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, T + 6, st_bent[k])
        same = same and R.cut(a, R.WARMUP, T) == R.cut(b, R.WARMUP, T)      # R[WARMUP .. T - 1], the last ends at close T
        moved = moved and a[T - R.WARMUP] != b[T - R.WARMUP]                # R[T] does read the close of T + 1
    ok("f. no peeking: prices after day T change no state up to T and no return up to R[T - 1], and do change R[T]",
       same and moved and no_peek(sd_dates, prices[R.REGIME], st, [300, T, m - 2]) > 0)

    # ji and the numbers
    a, b = R.cut(jia, 400, 900), R.cut(yi, 400, 900)
    k, ji = same_risk(a, b)
    ok("g. ji: k = sd(jia) / sd(yi) on the same days; its volatility is jia's, its Sharpe is yi's",
       abs(sd(ji) - sd(a)) < 1e-15 and abs(sharpe(ji) - sharpe(b)) < 1e-9 and 0 < k < 1
       and abs(sd([1.0, 2.0, 3.0, 4.0]) - statistics.stdev([1.0, 2.0, 3.0, 4.0])) < 1e-15)
    fb = [False, False, True, True, False, True, False, False]
    lm = line_metrics([0.1, -0.5, 0.2], fb, 2, 5)
    ok("g. metrics: total, drawdown from 1.0, switches counted on the first close under the new state, halves add up",
       abs(lm["total"] - (1.1 * 0.5 * 1.2 - 1)) < 1e-12 and abs(lm["mdd"] + 0.5) < 1e-12 and lm["switches"] == 2
       and lm["bear_days"] == 2 and line_metrics([0.0] * 6, fb, 1, 7)["switches"] == 4
       == line_metrics([0.0] * 3, fb, 1, 4)["switches"] + line_metrics([0.0] * 3, fb, 4, 7)["switches"])

    # episodes: one stretch of three scaled closes, the cost of scaling back on the day after
    W = R.WARMUP
    L = 30
    bl2 = [False] * (W + L)
    for t in (W + 5, W + 6, W + 7, W + 20):
        bl2[t] = True
    ja, yb = [0.0] * L, [0.0] * L
    for i, (x, y) in {5: (-0.003, -0.01), 6: (0.003, 0.01), 7: (-0.006, -0.02), 8: (0.0097, 0.01), 20: (0.003, 0.01), 21: (-0.0003, 0.0)}.items():
        ja[i], yb[i] = x, y
    d2 = [f"d{t:04d}" for t in range(W + L + 1)]
    ep = episodes(bl2, ja, yb, W, W + L, d2, [100.0] * (W + L + 1))
    want = (0.997 * 1.003 * 0.994 * 1.0097 - 1) - (0.99 * 1.01 * 0.98 * 1.01 - 1)
    ok("h. episodes: the scaled closes plus the day that scales back; saved when jia lost less; clipping is marked",
       len(ep) == 2 and ep[0]["from"] == d2[W + 5] and ep[0]["to"] == d2[W + 7] and ep[0]["back"] == d2[W + 8]
       and ep[0]["days"] == 3 and abs(ep[0]["diff"] - want) < 1e-12 and ep[0]["diff"] > 0 and not ep[0]["clipped"]
       and ep[1]["days"] == 1 and abs(ep[1]["diff"] - ((1.003 * 0.9997 - 1) - 0.01)) < 1e-12
       and episodes(bl2, ja, yb, W + 6, W + L, d2, [100.0] * (W + L + 1))[0]["clipped"]
       and episodes(bl2, ja, yb, W, W + 7, d2, [100.0] * (W + L + 1))[0]["clipped"])
    bs = by_state([0.01, -0.01, 0.03, -0.03, 0.02], [True, True, False, False, False], 0)
    ex = extremes([0.01, -0.01, 0.03, -0.03, 0.02], [True, True, False, False, False], 0, [f"d{i}" for i in range(6)], n=2)
    ok("h. by state: a return is filed under the state at the close that decided it; the extremes carry their day",
       bs["below"]["days"] == 2 and bs["above"]["days"] == 3 and abs(bs["below"]["mean_ann"]) < 1e-12
       and abs(bs["above"]["mean_ann"] - 0.02 / 3 * 252) < 1e-12 and ex["up"]["below"] == 0 and ex["down"]["below"] == 1
       and ex["up"]["days"][0][0] == "d3" and ex["down"]["days"][0][0] == "d4")

    # the reading, on made-up cells
    def cell(tj, ti, mj, mi):
        return {"jia": {"total": tj, "mdd": mj}, "ji": {"total": ti, "mdd": mi}}

    def q1(*cs):
        return first_question({f"c{i}": cell(*c) for i, c in enumerate(cs)})

    hi, lo, lo_safe = (0.5, 0.4, -0.2, -0.2), (0.3, 0.4, -0.2, -0.2), (0.3, 0.4, -0.10, -0.15)
    ok("i. first question: three cells higher -> worth; three cells shallower by >= 5 points -> worth, even when lower",
       q1(hi, hi, hi, lo)["verdict"] == WORTH and q1(lo_safe, lo_safe, lo_safe, lo)["verdict"] == WORTH
       and q1((0.3, 0.4, -0.10, -0.1499), lo, lo, lo)["cells"]["c0"]["shallower"] is False
       and q1((0.3, 0.4, -0.10, -0.1500), lo, lo, lo)["cells"]["c0"]["shallower"] is True)
    two = q1(lo, lo, lo_safe, lo_safe)
    ok("i. first question: three cells lower and unprotected -> worthless; two and two -> unclear; a tie is neither; "
       "the other readings are reported when they disagree",
       q1(lo, lo, lo, hi)["verdict"] == WORTHLESS and q1(lo, lo, hi, hi)["verdict"] == UNCLEAR
       and q1((0.4, 0.4, -0.2, -0.2), lo, lo, hi)["verdict"] == UNCLEAR
       and two["verdict"] == UNCLEAR and two["lower"] == 4 and two["lower_unprotected"] == 2
       and two["other_readings"]["三格收益低，且回撤浅 5 个点的格不到三格"] == WORTHLESS and not two["readings_agree"]
       and q1(lo, lo, lo, lo_safe)["other_readings"]["三格收益低，且没有一格回撤浅 5 个点"] == UNCLEAR)

    def q2(first, *cs):
        return second_question({f"c{i}": {"bing": {"total": c[0], "mdd": c[2]}, "jia": {"total": c[1], "mdd": c[3]}}
                                for i, c in enumerate(cs)}, first)

    good, tie, deep, low = (0.5, 0.4, -0.2, -0.2), (0.4, 0.4, -0.229, -0.2), (0.5, 0.4, -0.23, -0.2), (0.3, 0.4, -0.2, -0.2)
    ok("i. second question: judged only after 'worthless'; >= counts a tie; one cell 3 points deeper is enough to fail",
       q2(WORTHLESS, good, good, tie, low)["verdict"] == TRIAL and q2(WORTHLESS, good, good, low, low)["verdict"] == WAIT
       and q2(WORTHLESS, good, good, good, deep)["verdict"] == WAIT and q2(UNCLEAR, good, good, good, good)["verdict"] == NOT_JUDGED
       and q2(WORTH, good, good, good, good)["condition_holds"] is True and q2(WORTH, low, low, low, low)["verdict"] == NOT_JUDGED)

    # end to end on made-up prices, twice
    h = file_hashes()
    r1 = build(sd_dates, prices, [R.REGIME, "S01", "S02", "S03"], "2018-09-28", "2018-10-01", sd_dates[-2])
    r2 = build(sd_dates, prices, [R.REGIME, "S01", "S02", "S03"], "2018-09-28", "2018-10-01", sd_dates[-2])
    t1 = r1["table"]["main"]
    ok("j. end to end twice: identical, serializable, the page renders; the halves' switches and days add up to the "
       "whole; nothing on disk or in the engine moved",
       r1 == r2 and json.loads(json.dumps(r1)) == r1 and len(report(r1)) > 3000
       and all(t1["1"][k]["switches"] + t1["2"][k]["switches"] == t1["all"][k]["switches"] for k in GATED)
       and t1["1"]["jia"]["days"] + t1["2"]["jia"]["days"] == t1["all"]["jia"]["days"]
       and t1["all"]["yi"]["switches"] == 0 and t1["all"]["ji"]["switches"] == 0
       and abs(t1["all"]["ji"]["sharpe"] - t1["all"]["yi"]["sharpe"]) < 1e-5
       and r1["first"]["verdict"] in (WORTH, WORTHLESS, UNCLEAR) and r1["second"]["verdict"] in (TRIAL, WAIT, NOT_JUDGED)
       and file_hashes() == h and momentum.is_bullish is engine_fn and momentum.BEAR_EXPOSURE_SCALE == 0.3)
    ok("k. the reading is the text in notes/experiments.md, word for word; generation 5 is what the config trades",
       READING in NOTES.read_text()
       and {k: v for k, v in json.loads((R.ROOT / "config" / "strategy.json").read_text())["stocks"].items()
            if k != "rebalance_drift"} == GEN5)

    # the same checks build() makes on the real prices (it raises when one fails)
    try:
        dates_r, prices_r = R.load_prices()
        rep = build(dates_r, prices_r, R.UNIVERSE)
        c = rep["selfcheck"]
        closes_r = {s: prices_r[s] for s in R.UNIVERSE}
        momentum.BEAR_EXPOSURE_SCALE = 1.0
        try:
            unscaled_r = R.series(closes_r, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, len(dates_r))
        finally:
            momentum.BEAR_EXPOSURE_SCALE = scale
        yi_r = gated_series(closes_r, GEN5, R.REGIME, R.MAX_POS, R.WARMUP, len(dates_r), [False] * len(dates_r))
        ok("l. real prices: yi is the engine's own series with BEAR_EXPOSURE_SCALE set to 1.0, to the last bit",
           yi_r == unscaled_r and momentum.BEAR_EXPOSURE_SCALE == 0.3)
        ok("l. real prices: jia is the engine's series, yi is jia off the gate's days, states do not peek, ji has jia's "
           "volatility, the engine is left as found",
           c["jia_is_engine"] and min(c["yi_same_on"].values()) > 1000 and min(c["yi_differs_on"].values()) > 0
           and c["ji_sd_gap"] <= 1e-12 and rep["params"]["first_decision_day"] == "2018-01-05"
           and rep["slices"]["1"]["first"] == "2018-01-08" and rep["slices"]["2"]["last"] == "2026-11-27")
    except RuntimeError as e:
        ok("l. real prices: the checks inside build()", False, str(e))

    print("selftest:", "OK" if not fails else f"{len(fails)} FAILED")
    return 1 if fails else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--selftest" in args:
        return selftest()
    t0 = time.monotonic()
    rep, text, md = compute()
    took = time.monotonic() - t0
    md_path = PATH.with_suffix(".md")
    if "--check" in args:
        if not PATH.exists() or not md_path.exists():
            print(f"没有 {PATH.name} / {md_path.name}，先不带参数跑一遍")
            return 1
        bad = R.diff_leaves(json.loads(PATH.read_text()), rep)
        if bad or md_path.read_text() != md:
            print(f"不一致：json 里 {len(bad)} 处" + ("" if md_path.read_text() == md else "，md 也不同"))
            for x in bad[:20]:
                print("  " + x)
            return 1
        print(f"OK（{took:.0f} 秒）")
        return 0
    PATH.write_text(text)
    md_path.write_text(md)
    for c in K.CELL_KEYS:
        r = rep["first"]["cells"][c]
        print(f"{K.CELL_NAME[c]}: 甲 {r['total_jia']:+.1%} / 回撤 {r['mdd_jia']:+.1%}；己 {r['total_ji']:+.1%} / 回撤 {r['mdd_ji']:+.1%}")
    print(f"第一件: {rep['first']['verdict']}；第二件: {rep['second']['verdict']}")
    print(f"wrote {PATH.relative_to(R.ROOT)} and {md_path.relative_to(R.ROOT)}（{took:.0f} 秒）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
