"""The stock backtest fills at the close it computes its weights from; the live account rebalances the next morning.
How much of the backtest's result is that one day? (daily experiment 14, 12-18 evening; notes/experiments.md, 待做 24)

Two versions of the same run, generation 5 and the 324 sets of experiment 8, the two universes and the stretch of
experiments 8, 9 and 13 (returns realized 2018-01-08 .. 2026-11-27, halves split at 2021-12-31 / 2022-01-03):

  same  backtest.run as it is: the weights w_t computed at close t earn close t -> close t + 1.
  late  the same weights, one day late: w_t earns close t + 1 -> close t + 2.

The weight path is not touched: every day's weights still come from the closes up to and including that day, with
`held` = the names the previous day's weights held. Only the return they are paid changes. Turnover and cost are
the engine's (backtest.COST x sum |w_t - w_{t-1}|) and stay with the weights that caused them. Put by the day a return
is realized on, day t -> t + 1 pays

  same[t] = w_t     . r_t - COST x turnover_t
  late[t] = w_{t-1} . r_t - COST x turnover_{t-1}            (r_t = close t + 1 / close t - 1, per name)

so the two versions differ only on the days the weights changed, and every cell compares the same return days. On
the whole series the late version is in cash on its first day (there are no weights from the day before) and never
uses the last day's weights; both ends lie outside every cell.

prices.json has closes only. "One day late" is therefore an upper bound on the delay, not the 09:40 rebalance: the
live account gives up close t -> 09:40 on day t + 1, the late version gives up the whole of day t + 1.

The third item redoes experiment 13's first question (the gate as it trades against a fixed exposure of the same
volatility, four cells) on the late returns, with that module's own same_risk / line_metrics / first_question.

The reading was fixed in notes/experiments.md before any number (READING below, copied) and is applied mechanically
on unrounded numbers. Exploration grade, record only: no orders, no config, no trading code changed, no network.

Run: python3 -m hero.research_fill_lag             recompute, write research/2026-12-19-fill-lag.{json,md}
     python3 -m hero.research_fill_lag --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_fill_lag --selftest  checks on made-up prices, then the checks on real prices
"""

from __future__ import annotations

import hashlib
import json
import os
import statistics
import sys
import time

from hero import backtest
from hero import research_evolve_knobs as K
from hero import research_evolve_persist as R
from hero import research_regime_gate as G
from hero.indicators import sharpe
from hero.strategies import momentum

DAY, NAME = "2026-12-19", "fill-lag"            # the page's date is fixed, so a rerun writes the same bytes
PATH = R.ROOT / "research" / f"{DAY}-{NAME}.json"
NOTES = R.ROOT / "notes" / "experiments.md"
GATE_JSON = R.ROOT / "research" / "2026-12-18-regime-gate.json"     # experiment 13: the same-close four cells
KNOBS_JSON = R.ROOT / "research" / "2026-12-14-evolve-knobs.json"   # experiment 9: generation 5 among the 324, same close

GEN5 = G.GEN5                                   # {**R.BASE, **K.GEN5}: config/strategy.json `stocks` as pinned there
DROP_LINE, RHO_LINE, SMALL_LINE = 0.15, 0.8, 0.03
MIN_CELLS = 3
TOP_DAYS = 8                                    # description: the days the two versions differ most on
EPS = 1e-12                                     # float slack on the three lines only
TOL = 2e-6                                      # the earlier pages keep 6 decimals
VERSIONS = (("same", "原样"), ("late", "晚一天"))
SLICES = ("all", "1", "2")
SLICE_NAME = {"all": "全段", "1": "前半", "2": "后半"}
OPTIMISTIC, ABOUT_SAME, UNIMPORTANT = "回测偏乐观、而且会挑错组", "差不多", "隔夜那一段对这套规则不重要"
SEVERITY = {UNIMPORTANT: 0, ABOUT_SAME: 1, OPTIMISTIC: 2}       # higher = less favourable
GATE_REVISIT, GATE_KEEP = "回头重看那道闸", "实验 13 的结论不变"

# notes/experiments.md, the 12-18 evening row, "读法" column, verbatim (the checks compare it with the file)
READING = ("照待做 24 事先写的，不改：**第 5 代的夏普晚一天版比原样低 ≥0.15，或者 324 组两版的排名相关（斯皮尔曼）< 0.8** →「回测偏乐观、而且会挑错组」，"
           "以后进化报告并排给晚一天版，`evolve_shadow` 满 20 周那次复查也用晚一天版；**低不到 0.15 而且排名相关 ≥0.8** →「差不多」，只在进化报告的「不足」里写一句；"
           "**两版夏普差 < 0.03** →「隔夜那一段对这套规则不重要」，这条没用。夏普看全段、主账户股票池那一批为准，另一批并排报；两批给出不同档的，按更不利的那一档记。"
           "闸那一项：晚一天版里「现在的闸」对「波动一样的固定仓位」四格里赢不到 3 格 → 回头重看那道闸（排进验证档）；仍赢 3 格以上 → 实验 13 的结论不变。"
           "不许看了结果再改。提醒：晚一天是上界——实盘是第二天 09:40 换，不是第二天收盘；两批标的都是今天定的名单（12-18 晚查的：100 只里 37 只 2018 年初不在标普里），"
           "这个偏差两版都有、不影响两版之间的差，但收益数本身不能当成能拿到的数。")


# ---- one set, the whole history, both versions in one pass ----
def both(closes: dict[str, list[float]], p: dict, regime: str, max_pos: float, start: int, end: int,
         bear: list[bool] | None = None, tail: int | None = R.TAIL) -> dict[str, list[float]]:
    """backtest.run's loop (research_evolve_persist.series), keeping for every day t = start + i:

      same[i]    w_t . r_t - COST x turnover_t                the engine's own return, the same expression
      late[i]    w_{t-1} . r_t - COST x turnover_{t-1}        yesterday's weights on the same day; 0.0 on the first day
      turn[i]    turnover_t = sum |w_t - w_{t-1}|
      g_same[i], g_late[i]                                    the two returns before cost
      buy[i], sell[i]                                         sum of dw x r over the names whose weight went up / down
      w_buy[i], w_sell[i]                                     the weight that went up / down (they add up to turn[i])

    so g_same - g_late = buy - sell: what the part bought at close t made on its first day, less what the part sold
    made on the day after it was sold. With `bear`, the engine's regime test answers `not bear[t]` for the length of
    the call (research_regime_gate.gated_series' swap, in memory, put back in `finally`)."""
    if bear is not None and regime not in closes:
        raise ValueError(f"{regime} is not in this universe: the engine would never apply the gate")
    out: dict[str, list[float]] = {k: [] for k in ("same", "late", "turn", "g_same", "g_late", "buy", "sell", "w_buy", "w_sell")}
    flag = [False]
    old = momentum.is_bullish
    if bear is not None:
        momentum.is_bullish = lambda xs: not flag[0]
    try:
        w_prev, turn_prev = {}, 0.0
        for t in range(start, end - 1):
            if bear is not None:
                flag[0] = bear[t]
            lo = 0 if tail is None else max(0, t + 1 - tail)
            w = momentum.target_weights({s: xs[lo: t + 1] for s, xs in closes.items()}, p, regime, max_pos,
                                        held=frozenset(w_prev), macro_closes=None)
            turnover = sum(abs(w.get(s, 0) - w_prev.get(s, 0)) for s in set(w) | set(w_prev))
            g_same = sum(wt * (closes[s][t + 1] / closes[s][t] - 1) for s, wt in w.items())
            g_late = sum(wt * (closes[s][t + 1] / closes[s][t] - 1) for s, wt in w_prev.items())
            buy = sell = w_buy = w_sell = 0.0
            for s in sorted(set(w) | set(w_prev)):
                d = w.get(s, 0) - w_prev.get(s, 0)
                if d > 0:
                    buy += d * (closes[s][t + 1] / closes[s][t] - 1)
                    w_buy += d
                elif d < 0:
                    sell -= d * (closes[s][t + 1] / closes[s][t] - 1)
                    w_sell -= d
            for k, v in (("same", g_same - backtest.COST * turnover), ("late", g_late - backtest.COST * turn_prev),
                         ("turn", turnover), ("g_same", g_same), ("g_late", g_late), ("buy", buy), ("sell", sell),
                         ("w_buy", w_buy), ("w_sell", w_sell)):
                out[k].append(v)
            w_prev, turn_prev = w, turnover
    finally:
        momentum.is_bullish = old
    return out


def mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def first_day(d: dict[str, list[float]], g0: int, g1: int, dates: list[str] | None = None) -> dict:
    """Where the two versions part inside R[g0 .. g1 - 1], description only. A day "moved" when the weights computed
    at its opening close differ from the day before's (turnover > 0); on every other day the two versions hold the
    same thing. Returns are before cost; the two cost lines are what each version is charged inside the window.
    `top` = the TOP_DAYS days with the largest difference either way, by the day the return is realized on."""
    W = R.WARMUP
    days = range(g0, g1)
    moved = [t for t in days if d["turn"][t - W] > 0]
    still = [t for t in days if d["turn"][t - W] == 0]
    nxt = [t for t in moved if t + 1 < g1]              # the new weights' second day, kept inside the window
    w_buy, w_sell = sum(d["w_buy"][t - W] for t in moved), sum(d["w_sell"][t - W] for t in moved)
    buy, sell = sum(d["buy"][t - W] for t in moved), sum(d["sell"][t - W] for t in moved)
    edge = sum(d["g_same"][t - W] - d["g_late"][t - W] for t in days)
    big = sorted(moved, key=lambda t: (-abs(d["g_same"][t - W] - d["g_late"][t - W]), t))[:TOP_DAYS]
    top = [[dates[t + 1] if dates else str(t + 1), d["g_same"][t - W] - d["g_late"][t - W]] for t in big]
    return {"top": top, "top_sum": sum(x for _, x in top), "days": g1 - g0, "moved": len(moved), "moved_share": len(moved) / (g1 - g0),
            "new_first": mean([d["g_same"][t - W] for t in moved]),       # same-close earns this, late does not
            "old_same_day": mean([d["g_late"][t - W] for t in moved]),    # late earns this instead
            "new_second": mean([d["g_late"][t + 1 - W] for t in nxt]), "new_second_n": len(nxt),
            "rest": mean([d["g_same"][t - W] for t in still]),            # the weights did not change
            "mean_same": mean([d["g_same"][t - W] for t in days]), "mean_late": mean([d["g_late"][t - W] for t in days]),
            "edge_sum": edge, "edge_year": edge / (g1 - g0) * 252,
            "buy_sum": buy, "sell_sum": sell,
            "buy_per_weight": buy / w_buy if w_buy else None, "sell_per_weight": sell / w_sell if w_sell else None,
            "cost_same": backtest.COST * sum(d["turn"][t - W] for t in days),
            "cost_late": backtest.COST * sum(d["turn"][t - 1 - W] for t in days if t - 1 >= W),
            "turnover_year": sum(d["turn"][t - W] for t in days) / (g1 - g0) * 252}


def numbers(rets: list[float], days: list[str]) -> dict:
    """research_evolve_persist.metrics (hero.indicators' sharpe and max_drawdown), without the years."""
    m = R.metrics(rets, days)
    return {k: m[k] for k in ("days", "sharpe", "total", "mdd", "ann")}


# ---- the 324 sets ----
def _job(i: int) -> dict:
    c = R._CTX
    d = both(c["closes"], {**R.BASE, **c["grid"][i]}, R.REGIME, R.MAX_POS, R.WARMUP, c["n_days"])
    a, b = R.cut(d["same"], *c["win"]), R.cut(d["late"], *c["win"])
    return {"same": sharpe(a), "late": sharpe(b), "total_same": R.compound(a), "total_late": R.compound(b),
            "key": hashlib.sha256(repr((a, b)).encode()).hexdigest()[:16]}


def all_sets(symbols: list[str], dates: list[str], prices: dict, grid: list[dict], win: tuple[int, int],
             procs: int) -> list[dict]:
    """Every set's whole-stretch Sharpe in both versions (research_evolve_knobs.all_series' pool, same context)."""
    R._CTX.clear()
    R._CTX.update({"closes": {s: prices[s] for s in symbols}, "grid": grid, "n_days": len(dates), "win": win})
    return R.pmap(_job, list(range(len(grid))), procs)


def set_table(grid: list[dict], got: list[dict], gen5: dict, label=R.label) -> dict:
    same, late = [g["same"] for g in got], [g["late"] for g in got]
    first: dict = {}
    rep = [first.setdefault(g["key"], i) for i, g in enumerate(got)]     # sets with the same daily returns, both versions
    distinct = sorted(set(rep))
    drop = [a - b for a, b in zip(same, late)]
    n_top = max(1, round(len(grid) / 10))

    def head(xs: list[float]) -> set[int]:
        return set(sorted(range(len(xs)), key=lambda i: (-xs[i], i))[:n_top])

    def row(i: int) -> dict:
        return {"set": label(grid[i]), "same": K.place(same, i), "late": K.place(late, i)}

    return {"n": len(grid), "distinct": len(distinct),
            "rho": R.spearman(same, late),
            "rho_distinct": R.spearman([same[i] for i in distinct], [late[i] for i in distinct]) if len(distinct) > 1 else None,
            "median_same": statistics.median(same), "median_late": statistics.median(late),
            "drop": R.quart(drop), "drop_mean": statistics.mean(drop),
            "drop_ge_line": sum(x >= DROP_LINE - EPS for x in drop), "late_higher": sum(x < 0 for x in drop),
            "top_same": row(R.top(same)), "top_late": row(R.top(late)),
            "gen5": row(grid.index(gen5)) if gen5 in grid else None,
            "top_decile": {"n": n_top, "overlap": len(head(same) & head(late))},
            "sharpe_same": same, "sharpe_late": late}       # in the grid's order (research_evolve_persist.combos)


# ---- the reading ----
def tier(drop: float, rho: float | None) -> str:
    """drop = generation 5's whole-stretch Sharpe, same close minus one day late; rho = Spearman over the sets."""
    if rho is None:
        raise ValueError("no rank correlation: every set has the same Sharpe in one of the versions")
    if drop >= DROP_LINE - EPS or rho < RHO_LINE - EPS:
        return OPTIMISTIC
    if abs(drop) < SMALL_LINE - EPS:
        return UNIMPORTANT
    return ABOUT_SAME


def worse(a: str, b: str) -> str:
    return a if SEVERITY[a] >= SEVERITY[b] else b


def gate_verdict(higher: int) -> str:
    return GATE_KEEP if higher >= MIN_CELLS else GATE_REVISIT


# ---- the whole page ----
def build(dates: list[str], prices: dict, main: list[str], grid: list[dict], procs: int,
          first_end: str = K.FIRST_END, second_start: str = K.SECOND_START, last: str = K.LAST,
          cross: bool = True) -> dict:
    before = G.file_hashes()
    engine_fn, engine_cost = momentum.is_bullish, backtest.COST
    unis = {"main": main, "alt": R.alt_universe(prices, main)}
    b0 = R.decision_days(dates)[0]
    hv = K.halves(dates, b0, first_end, second_start, last)
    end = hv["2"][1]
    win = {"all": (b0, end), "1": hv["1"], "2": hv["2"]}
    n, W = len(dates), R.WARMUP
    check: dict = {}

    # 1. generation 5, and the same run with the gate off (for the third item)
    D: dict[str, dict[str, dict]] = {}
    for u, syms in unis.items():
        closes = {s: prices[s] for s in syms}
        D[u] = {"jia": both(closes, GEN5, R.REGIME, R.MAX_POS, W, n),
                "yi": both(closes, GEN5, R.REGIME, R.MAX_POS, W, n, bear=[False] * n)}
        if D[u]["jia"]["same"] != R.series(closes, GEN5, R.REGIME, R.MAX_POS, W, n):
            raise RuntimeError(f"{u}: the same-close version is not research_evolve_persist.series day by day")
        if D[u]["yi"]["same"] != G.gated_series(closes, GEN5, R.REGIME, R.MAX_POS, W, n, [False] * n):
            raise RuntimeError(f"{u}: the gate-off same-close version is not research_regime_gate.gated_series")
        for ln in ("jia", "yi"):
            d = D[u][ln]
            if d["late"][0] != 0.0 or any(abs(d["late"][i] - (d["g_late"][i] - backtest.COST * d["turn"][i - 1])) > 0
                                          for i in range(1, len(d["late"]))):
                raise RuntimeError(f"{u}/{ln}: late is not yesterday's weights less yesterday's cost")
            # where the weights did not change the two versions hold the same thing (the sum order may differ)
            if any(abs(d["g_same"][i] - d["g_late"][i]) > 1e-12 for i in range(len(d["turn"])) if d["turn"][i] == 0):
                raise RuntimeError(f"{u}/{ln}: the versions differ on a day the weights did not change")
            if any(abs(d["g_same"][i] - d["g_late"][i] - (d["buy"][i] - d["sell"][i])) > 1e-12 for i in range(len(d["turn"]))):
                raise RuntimeError(f"{u}/{ln}: the bought and sold legs do not add up to the difference")
    check["same_is_engine_series"] = True
    check["late_first_day"] = dates[W + 1]
    check["last_weights_unused_by_late"] = dates[n - 2]

    gen5: dict = {}
    years: dict = {}
    for u in unis:
        gen5[u] = {}
        for sl, (g0, g1) in win.items():
            days = dates[g0 + 1: g1 + 1]
            row = {v: numbers(R.cut(D[u]["jia"][v], g0, g1), days) for v, _ in VERSIONS}
            row["sharpe_drop"] = row["same"]["sharpe"] - row["late"]["sharpe"]
            row["total_drop"] = row["same"]["total"] - row["late"]["total"]
            row["ann_drop"] = row["same"]["ann"] - row["late"]["ann"]
            row["first_day"] = first_day(D[u]["jia"], g0, g1, dates)
            gen5[u][sl] = row
        ys = {v: R.metrics(R.cut(D[u]["jia"][v], b0, end), dates[b0 + 1: end + 1])["years"] for v, _ in VERSIONS}
        years[u] = {y: {"same": ys["same"][y], "late": ys["late"][y], "diff": ys["same"][y] - ys["late"][y]} for y in ys["same"]}

    # 2. the sets of experiment 8, whole stretch
    sets = {}
    for u, syms in unis.items():
        got = all_sets(syms, dates, prices, grid, win["all"], procs)
        sets[u] = set_table(grid, got, K.GEN5)
        if K.GEN5 in grid:
            i = grid.index(K.GEN5)
            if got[i]["same"] != sharpe(R.cut(D[u]["jia"]["same"], b0, end)) or got[i]["late"] != sharpe(R.cut(D[u]["jia"]["late"], b0, end)):
                raise RuntimeError(f"{u}: generation 5 inside the pool is not generation 5 outside it")

    # 3. the gate against a fixed exposure of the same volatility, both versions
    gate_table: dict = {}
    sd_gap = 0.0
    for u in unis:
        gate_table[u] = {}
        for sl, (g0, g1) in win.items():
            gate_table[u][sl] = {}
            for v, _ in VERSIONS:
                jia, yi = R.cut(D[u]["jia"][v], g0, g1), R.cut(D[u]["yi"][v], g0, g1)
                k, ji = G.same_risk(jia, yi)
                sd_gap = max(sd_gap, abs(G.sd(ji) - G.sd(jia)))
                gate_table[u][sl][v] = {"k": k, **{ln: {m: x for m, x in G.line_metrics(xs, None, g0, g1).items()
                                                        if m in ("days", "total", "sharpe", "mdd", "vol")}
                                                   for ln, xs in (("jia", jia), ("yi", yi), ("ji", ji))}}
    if sd_gap > 1e-12:
        raise RuntimeError(f"ji's daily volatility is not jia's ({sd_gap})")
    check["ji_sd_gap"] = sd_gap
    gate_off = {u: {sl: first_day(D[u]["yi"], g0, g1, dates) for sl, (g0, g1) in win.items()} for u in unis}
    q = {v: G.first_question({c: {"jia": gate_table[u][h][v]["jia"], "ji": gate_table[u][h][v]["ji"]}
                              for c, u, h in K.CELLS}) for v, _ in VERSIONS}

    # the earlier pages, where they measured the same thing (same close)
    check["exp13_same_cells"] = check["exp9_gen5_rank"] = None
    exp13 = None
    if cross and GATE_JSON.exists():
        old = json.loads(GATE_JSON.read_text())
        for u in unis:
            for sl in SLICES:
                for ln in ("jia", "yi", "ji"):
                    for m in ("total", "sharpe", "mdd", "vol"):
                        a, b = gate_table[u][sl]["same"][ln][m], old["table"][u][sl][ln][m]
                        if abs(a - b) > TOL:
                            raise RuntimeError(f"experiment 13 has {u}/{sl}/{ln}/{m} = {b}, this run {a}")
        exp13 = {c: {"total_jia": r["total_jia"], "total_ji": r["total_ji"], "higher": r["higher"]}
                 for c, r in old["first"]["cells"].items()}
        exp13["verdict"], exp13["higher"] = old["first"]["verdict"], old["first"]["higher"]
        check["exp13_same_cells"] = True
    if cross and KNOBS_JSON.exists():
        old = json.loads(KNOBS_JSON.read_text())
        if old["params"]["sets"] == len(grid) and old["ranks"]["gen5"]:
            for u in unis:
                a, b = sets[u]["gen5"]["same"], old["ranks"]["gen5"]["whole"][u]
                if abs(a["sharpe"] - b["sharpe"]) > TOL or a["rank"] != b["rank"] or a["of"] != b["of"]:
                    raise RuntimeError(f"experiment 9 has generation 5 at {b} in {u}, this run {a}")
            check["exp9_gen5_rank"] = True

    if momentum.is_bullish is not engine_fn or backtest.COST != engine_cost or G.file_hashes() != before:
        raise RuntimeError("the engine was not left as it was found")
    check["engine_files_sha256"] = {f: h[:16] for f, h in before.items()}
    check["reading_in_notes"] = READING in NOTES.read_text() if NOTES.exists() else None
    if check["reading_in_notes"] is False:
        raise RuntimeError("READING is no longer the text in notes/experiments.md")

    drop = {u: gen5[u]["all"]["sharpe_drop"] for u in unis}
    rho = {u: sets[u]["rho"] for u in unis}
    each = {u: tier(drop[u], rho[u]) for u in unis}
    verdict = {"each": each, "recorded": worse(each["main"], each["alt"]), "agree": each["main"] == each["alt"],
               "drop": drop, "rho": rho,
               "why": {u: {"drop_ge_line": drop[u] >= DROP_LINE - EPS, "rho_below_line": rho[u] < RHO_LINE - EPS,
                           "gap_below_small": abs(drop[u]) < SMALL_LINE - EPS} for u in unis},
               "gate": gate_verdict(q["late"]["higher"]), "gate_higher_late": q["late"]["higher"],
               "gate_higher_same": q["same"]["higher"]}

    rep = {"day": DAY,
           "prices": {"file": "research/blackbox/prices.json", "from": dates[0], "to": dates[-1], "days": n,
                      "last_used": dates[end], "unused_days": n - 1 - end,
                      "digest": R.digest(dates, prices, sorted(set(unis["main"]) | set(unis["alt"])))},
           "params": {"set": R.label(K.GEN5), "stocks": GEN5, "regime": R.REGIME, "max_pos": R.MAX_POS,
                      "cost": backtest.COST, "warmup": W, "warmup_day": dates[W], "first_decision_day": dates[b0],
                      "first_end": first_end, "second_start": second_start, "last": last, "sets": len(grid),
                      "drop_line": DROP_LINE, "rho_line": RHO_LINE, "small_line": SMALL_LINE, "min_cells": MIN_CELLS,
                      "bear_scale": momentum.BEAR_EXPOSURE_SCALE, "regime_sma": momentum.REGIME_SMA},
           "reading": READING,
           "universes": {u: {"name": K.UNI_NAME[u], "symbols": syms} for u, syms in unis.items()},
           "slices": {sl: {"first": dates[g0 + 1], "last": dates[g1], "days": g1 - g0} for sl, (g0, g1) in win.items()},
           "gen5": gen5, "years": years, "sets": sets,
           "gate": {"table": gate_table, "same": q["same"], "late": q["late"], "exp13": exp13, "off_first_day": gate_off},
           "verdict": verdict, "selfcheck": check}
    return R.rounded(rep)


# ---- report ----
pct, num, share = R.pct, R.num, R.share


def bp(x) -> str:
    """A mean daily return, in percent per day with three decimals."""
    return "—" if x is None else f"{x * 100:+.3f}%"


def report(rep: dict) -> str:
    P, V, S5, ST, GT, SL = rep["params"], rep["verdict"], rep["gen5"], rep["sets"], rep["gate"], rep["slices"]
    US = (("main", "主"), ("alt", "另"))
    m5, a5 = S5["main"]["all"], S5["alt"]["all"]

    def how(u: str) -> str:
        r, s = S5[u]["all"], ST[u]
        d = r["sharpe_drop"]
        return (f"{K.UNI_NAME[u]}：原样 {num(r['same']['sharpe'], 3)} → 晚一天 {num(r['late']['sharpe'], 3)}，"
                f"{'低' if d >= 0 else '高'} {abs(d):.3f}（{'离' if d < P['drop_line'] else '过了'} {P['drop_line']} 的线 {abs(P['drop_line'] - d):.3f}）；{s['n']} 组两版排名的斯皮尔曼相关 {s['rho']:.3f}"
                f"（比 {P['rho_line']} 的线{'高' if s['rho'] >= P['rho_line'] else '低'} {abs(s['rho'] - P['rho_line']):.3f}）→ 单看这一批是「{V['each'][u]}」")

    def tops(u: str) -> str:
        s = ST[u]
        a, b, g = s["top_same"], s["top_late"], s["gen5"]
        if a["set"] == b["set"]:
            t = f"两版夏普最高的是同一组 {a['set']}（原样 {num(a['same']['sharpe'])}、晚一天 {num(a['late']['sharpe'])}）"
        else:
            t = (f"原样版夏普最高的 {a['set']}（{num(a['same']['sharpe'])}）在晚一天版排第 {a['late']['rank']}（{num(a['late']['sharpe'])}），"
                 f"晚一天版最高的 {b['set']}（{num(b['late']['sharpe'])}）在原样版排第 {b['same']['rank']}（{num(b['same']['sharpe'])}）")
        return (f"{K.UNI_NAME[u]}——{t}；" + (f"第 5 代原样第 {g['same']['rank']} → 晚一天第 {g['late']['rank']}；" if g else "")
                + f"夏普中位数 {num(s['median_same'])} → {num(s['median_late'])}，晚一天版低 ≥{P['drop_line']} 的 {s['drop_ge_line']} 组、反而更高的 {s['late_higher']} 组")

    def days(f: dict, k: int = 3) -> str:
        return "、".join(f"{d} {x * 100:+.1f}" for d, x in f["top"][:k])

    def gaps(v: str) -> str:
        c = GT[v]["cells"]
        return "、".join(f"{K.CELL_NAME[k]} {(c[k]['total_jia'] - c[k]['total_ji']) * 100:+.1f} 点" for k in K.CELL_KEYS)

    fd = m5["first_day"]
    L = [f"# 主账户正股的回测「当天收盘算、当天收盘成交」，比晚一天成交乐观多少（每日实验 14，{DAY}）", "",
         "探索档，结果是**线索**，只记录：不下单、不改 `config/`、不改任何交易代码。只有收盘价，量得出的是「晚一天」这一个上界，不是实盘的 09:40。", "",
         "## 结论（按事先写的读法，机械地判）", "",
         f"- **第一项：{V['recorded']}。**第 5 代全段夏普（线：晚一天版低 ≥{P['drop_line']} 或排名相关 <{P['rho_line']} 是第一档；差 <{P['small_line']} 是第三档）——"
         f"{how('main')}；{how('alt')}。"
         + ("两批同一档。" if V["agree"] else "两批不同档，按更不利的那一档记。"),
         f"- **闸那一项：{V['gate']}。**晚一天版里「甲 现在的闸」对「己 波动一样的固定仓位」，四格里甲的累计收益高于己的 {V['gate_higher_late']} 格（线 ≥{P['min_cells']}）；"
         f"原样版是 {V['gate_higher_same']} 格。每格甲减己：晚一天版 {gaps('late')}；原样版 {gaps('same')}。",
         f"- 差在哪（只描述）：两版只在权重变了的日子不一样。主账户股票池全段 {fd['days']:,} 天里权重变了的有 {fd['moved']} 天（{share(fd['moved_share'])}）；"
         f"那些天新权重第一天平均 {bp(fd['new_first'])}（原样版拿到），同一天旧权重平均 {bp(fd['old_same_day'])}（晚一天版拿到的），新权重第二天平均 {bp(fd['new_second'])}；"
         f"权重没变的日子平均 {bp(fd['rest'])}。全段加起来，原样版比晚一天版多拿 {fd['edge_sum'] * 100:+.1f} 个点（扣成本前，逐日相加），折每年 {fd['edge_year'] * 100:+.2f} 个点；"
         f"另一批标的 {a5['first_day']['edge_sum'] * 100:+.1f} 个点、每年 {a5['first_day']['edge_year'] * 100:+.2f} 个点。"
         f"单日的差有正有负：主账户股票池差得最多的 {len(fd['top'])} 天（按绝对值）每天 {min(abs(x) for _, x in fd['top']) * 100:.1f} 到 {max(abs(x) for _, x in fd['top']) * 100:.1f} 个点，"
         f"合起来 {fd['top_sum'] * 100:+.1f} 个点。",
         f"- {P['sets']} 组（只描述）：{tops('main')}。{tops('alt')}。",
         "- 提醒：晚一天是上界——实盘是第二天 09:40 换，不是第二天收盘；两批标的都是今天定的名单，这个偏差两版都有、不影响两版之差，但收益数本身不能当成能拿到的数。", "",
         "## 读法（`notes/experiments.md` 12-18 晚那一行，原样）", "", "> " + rep["reading"], "",
         "## 做法", "",
         f"- 数据：`research/blackbox/prices.json` 的日线收盘（Yahoo 调整价，只有收盘、没有开盘），{rep['prices']['from']} 到 {rep['prices']['to']} 共 {rep['prices']['days']:,} 天，不取新数据。"
         f"最后用到的一天是 {rep['prices']['last_used']}；之后的 {rep['prices']['unused_days']} 天（不是收盘价）两版都不用。",
         f"- 时间段、两批标的、前后两半和实验 8、9、13 一样（同一批函数）：全段 {SL['all']['first']} 到 {SL['all']['last']}（{SL['all']['days']:,} 天），"
         f"前半到 {SL['1']['last']}（{SL['1']['days']:,} 天），后半 {SL['2']['first']} 起（{SL['2']['days']:,} 天）；另一批 = {'、'.join(rep['universes']['alt']['symbols'])}。",
         f"- **原样**：`backtest.run` 的循环（`research_evolve_persist.series`）——第 t 天收盘算出的权重 w_t 吃 close[t]→close[t+1]，扣 {P['cost']:.2%} × 换手。",
         "- **晚一天**：同一串权重（每天照旧用到当天收盘的数据算，`held` 照旧传前一天的权重），w_t 改吃 close[t+1]→close[t+2]；换手和成本不变，跟着产生它的那组权重记在同一天。"
         "按收益落在哪一天看，第 t→t+1 天原样版拿 w_t 的、晚一天版拿 w_{t−1} 的，所以两版只在权重变了的日子不同。",
         f"- 对齐：每一格里两版是**同一批收益日**，逐日一一对应。整条序列从 {P['warmup_day']} 起连续跑：晚一天版的第一天（{rep['selfcheck']['late_first_day']}）没有前一天的权重、记空仓，"
         f"最后一个收盘（{rep['selfcheck']['last_weights_unused_by_late']}）算出的权重它用不上——对不上的这两头各掐掉，都落在每一格之外。",
         f"- 第 5 代 = {P['set']}（`gross_exposure` {P['stocks']['gross_exposure']}、每只上限 {P['max_pos']:.0%}）；{P['sets']} 组 = `research_evolve_persist.combos()`；夏普、回撤是 `hero.indicators` 的。",
         "- 闸那一项：甲 = 引擎原样；乙 = 闸关掉（实验 13 的换法）；己 = 乙那一格的逐日收益乘常数 k，k = 甲的日波动 ÷ 乙的（`research_regime_gate.same_risk`，每格、每版各算一个 k）。"
         "晚一天版里闸的状态还是第 t 天收盘读的，只是那天的权重晚一天才吃到收益。", "",
         "## 一、第 5 代：两版并排", "",
         "| | 原样 夏普 | 晚一天 夏普 | 夏普差 | 原样 累计 | 晚一天 累计 | 原样 年化 | 晚一天 年化 | 原样 最深回撤 | 晚一天 最深回撤 |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for u, nm in US:
        for sl in SLICES:
            r = S5[u][sl]
            L.append(f"| {nm}·{SLICE_NAME[sl]} | {num(r['same']['sharpe'], 3)} | {num(r['late']['sharpe'], 3)} | {r['sharpe_drop']:+.3f} | "
                     f"{pct(r['same']['total'])} | {pct(r['late']['total'])} | {pct(r['same']['ann'])} | {pct(r['late']['ann'])} | "
                     f"{pct(r['same']['mdd'])} | {pct(r['late']['mdd'])} |")
    L += ["", "夏普差 = 原样减晚一天（正 = 原样版更高）。读法看的是「主·全段」和「另·全段」两行。", "",
          "把差拆开（只描述；都是扣成本前的平均日收益，「权重变了」= 那天收盘算出的权重和前一天不同）：", "",
          "| | 权重变了的天数（占比） | 新权重第一天（原样拿到） | 同一天的旧权重（晚一天拿到） | 新权重第二天 | 权重没变的日子 | 原样多拿的合计 | 折每年 | 年换手 |",
          "|---|---|---|---|---|---|---|---|---|"]
    for u, nm in US:
        for sl in SLICES:
            f = S5[u][sl]["first_day"]
            L.append(f"| {nm}·{SLICE_NAME[sl]} | {f['moved']}（{share(f['moved_share'])}） | {bp(f['new_first'])} | {bp(f['old_same_day'])} | {bp(f['new_second'])} | "
                     f"{bp(f['rest'])} | {f['edge_sum'] * 100:+.1f} 点 | {f['edge_year'] * 100:+.2f} 点 | {f['turnover_year']:.1f}x |")
    L += ["", "「原样多拿的合计」= 每个换仓日（新权重 − 旧权重）× 当天涨跌，逐日相加（不是复利）。再按买卖两头分（全段，按权重加权的平均）："
          + "；".join(f"{K.UNI_NAME[u]}——当天收盘算出要加的那部分，第二天平均 {bp(S5[u]['all']['first_day']['buy_per_weight'])}，要减的那部分第二天平均 {bp(S5[u]['all']['first_day']['sell_per_weight'])}"
                      for u, _ in US) + "。", "",
          f"两版差得最多的日子（全段，原样减晚一天，按绝对值取 {TOP_DAYS} 天，点）："
          + "；".join(f"{K.UNI_NAME[u]}——{days(S5[u]['all']['first_day'], TOP_DAYS)}，合计 {S5[u]['all']['first_day']['top_sum'] * 100:+.1f}（全部换仓日合计 {S5[u]['all']['first_day']['edge_sum'] * 100:+.1f}）"
                      for u, _ in US) + "。", "",
          "各年份（第 5 代，按年复利；差 = 原样减晚一天）：", ""]
    yrs = sorted(rep["years"]["main"])
    L += ["| | " + " | ".join(yrs) + " |", "|---|" + "---|" * len(yrs)]
    for u, nm in US:
        for v, vn in VERSIONS:
            L.append(f"| {nm}·{vn} | " + " | ".join(pct(rep["years"][u][y][v], 0) for y in yrs) + " |")
        L.append(f"| {nm}·差 | " + " | ".join(f"{rep['years'][u][y]['diff'] * 100:+.1f} 点" for y in yrs) + " |")
    L += ["", f"## 二、实验 8 的 {P['sets']} 组：两版的全段夏普", "",
          "| | 斯皮尔曼相关 | 只数逐日收益不同的组 | 夏普中位数 原样 → 晚一天 | 夏普差的分布（最小 / 四分之一 / 中位 / 四分之三 / 最大） | 低 ≥0.15 的组 | 晚一天反而高的组 | 两版前一成重合 |",
          "|---|---|---|---|---|---|---|---|"]
    for u, nm in US:
        s = ST[u]
        q = s["drop"]
        L.append(f"| {K.UNI_NAME[u]} | {s['rho']:.3f} | {num(s['rho_distinct'], 3)}（{s['distinct']} 组） | {num(s['median_same'])} → {num(s['median_late'])} | "
                 f"{q['min']:+.2f} / {q['q1']:+.2f} / {q['median']:+.2f} / {q['q3']:+.2f} / {q['max']:+.2f} | {s['drop_ge_line']} | {s['late_higher']} | "
                 f"{s['top_decile']['overlap']} / {s['top_decile']['n']} |")
    L += ["", "| | 哪一组 | 原样 夏普（名次） | 晚一天 夏普（名次） |", "|---|---|---|---|"]
    for u, nm in US:
        s = ST[u]
        for key, what in (("top_same", "原样版第一"), ("top_late", "晚一天版第一"), ("gen5", "第 5 代")):
            r = s[key]
            if r:
                L.append(f"| {nm}·{what} | {r['set']} | {num(r['same']['sharpe'], 3)}（第 {r['same']['rank']}） | {num(r['late']['sharpe'], 3)}（第 {r['late']['rank']}） |")
    L += ["", f"名次 = 夏普比它高的组数 + 1（并列的同名次），{P['sets']} 组里排。很多组的逐日收益完全一样（另一批标的上「同组上限」不起作用），"
          "重复的组会把相关系数略往上推，所以「只数不同的组」那一列并排给了；读法用的是第一列。", "",
          "## 三、实验 13 的闸：甲（现在的闸）对己（波动一样的固定仓位）", "",
          "| 格 | 晚一天：甲 累计 | 晚一天：己 累计 | 晚一天：甲减己 | 原样：甲 累计 | 原样：己 累计 | 原样：甲减己 | 晚一天：甲 / 己 最深回撤 | 晚一天：k | 甲：原样多拿 | 乙：原样多拿 |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for c, u, h in K.CELLS:
        a, b = GT["late"]["cells"][c], GT["same"]["cells"][c]
        L.append(f"| {K.CELL_NAME[c]} | {pct(a['total_jia'])} | {pct(a['total_ji'])} | {(a['total_jia'] - a['total_ji']) * 100:+.1f} 点 | "
                 f"{pct(b['total_jia'])} | {pct(b['total_ji'])} | {(b['total_jia'] - b['total_ji']) * 100:+.1f} 点 | "
                 f"{pct(a['mdd_jia'])} / {pct(a['mdd_ji'])} | {num(GT['table'][u][h]['late']['k'], 3)} | "
                 f"{S5[u][h]['first_day']['edge_sum'] * 100:+.1f} 点 | {GT['off_first_day'][u][h]['edge_sum'] * 100:+.1f} 点 |")
    whole = "、".join(f"{nm} 晚一天 {(GT['table'][u]['all']['late']['jia']['total'] - GT['table'][u]['all']['late']['ji']['total']) * 100:+.1f} 点 / "
                     f"原样 {(GT['table'][u]['all']['same']['jia']['total'] - GT['table'][u]['all']['same']['ji']['total']) * 100:+.1f} 点" for u, nm in US)
    sharpes = "、".join(f"{K.CELL_NAME[c]} {num(GT['table'][u][h]['late']['jia']['sharpe'])} 对 {num(GT['table'][u][h]['late']['ji']['sharpe'])}" for c, u, h in K.CELLS)
    L += ["", f"晚一天版甲高于己 {GT['late']['higher']} 格（线 ≥{P['min_cells']}）→ **{V['gate']}**。原样版 {GT['same']['higher']} 格"
          + ("，四格的数和实验 13 那一页逐格对上了。" if GT["exp13"] else "。")
          + f"全段（另算一个 k）甲减己：{whole}。晚一天版四格的夏普（甲 对 己）：{sharpes}。"
          f"照实验 13 那页读法的原句再判一遍（甲高 ≥3 格，或回撤浅 5 个点以上 ≥3 格），晚一天版得到的是「{GT['late']['verdict']}」（回撤浅 5 个点以上的 {GT['late']['shallower']} 格）。", "",
          "最后两列（只描述）= 那一格里「原样减晚一天」扣成本前逐日相加，甲是带闸的、乙是闸关掉的（己就是乙乘 k）：甲减己从原样版到晚一天版变了多少，要两列一起看——正数是晚一天少拿的，负数是晚一天反而多拿的。"
          f"乙全段差得最多的 {TOP_DAYS} 天（点）："
          + "；".join(f"{K.UNI_NAME[u]}——{days(GT['off_first_day'][u]['all'], TOP_DAYS)}，合计 {GT['off_first_day'][u]['all']['top_sum'] * 100:+.1f}（全部 {GT['off_first_day'][u]['all']['edge_sum'] * 100:+.1f}）"
                      for u, _ in US) + "。", "",
          "## 稳健性", "",
          "这题是逐日净值，没有逐笔成交，`hero/robust.py`（去掉最好 3 笔那一套）不适用；能看的是上面的前后两半、两批标的和各年份。", "",
          "## 自检（每次重算都跑，不过就不写文件）", "",
          "- 原样版和 `research_evolve_persist.series`（`backtest.run` 的循环）逐日完全相同；闸关掉的原样版和 `research_regime_gate.gated_series` 逐日完全相同（两批标的）。",
          "- 晚一天版每一天 = 前一天的权重 × 当天涨跌 − 前一天那次换仓的成本，第一天为 0；权重没变的日子两版扣成本前相同；买、卖两头相加等于两版之差。",
          "- 己的逐日标准差和甲的差不超过 1e-12（每格、每版）。",
          "- " + ("原样版的闸四格（甲、乙、己的累计、夏普、回撤、波动）和实验 13 的 json 对上（差 ≤2e-6）。" if rep["selfcheck"]["exp13_same_cells"] else "实验 13 的 json 没对（不在或没让对）。")
          + ("第 5 代在原样版里的夏普和名次和实验 9 的 json 对上。" if rep["selfcheck"]["exp9_gen5_rank"] else "实验 9 的 json 没对（不在或组数不同）。"),
          "- 跑完 `momentum.is_bullish`、`backtest.COST` 还是原来的，`hero/strategies/momentum.py`、`hero/backtest.py`、`hero/indicators.py` 三个文件的哈希前后一样；读法和 `notes/experiments.md` 逐字一致。",
          "- `--selftest` 另验：造一个只在某一天跳涨的价格，权重在跳涨前一个收盘才算出来——原样版拿到这一跳、晚一天版拿不到（先拿着的两版都拿到）；"
          "原样版和 `backtest.run` 自己的逐日收益完全相同；同样输入两次结果一样。", "",
          "## 不足", "",
          "- **只有收盘价，晚一天是上界，不是 09:40。**实盘第 t+1 天 09:40 换仓：拿不到的是第 t 天收盘到第 t+1 天 09:40（一夜加开盘十分钟），拿得到 09:40 到收盘；"
          "晚一天版把第 t+1 天整天都算成拿不到。那一天的涨跌有多少落在隔夜，这份数据看不出；要量得有开盘价或分钟线。",
          "- **成本没动。**两版都只扣 0.05% × 换手；09:40 的真实成交对开盘、对前收差多少，这页没量。",
          "- **两批标的都是今天定的名单**（幸存者偏差）：两版都有，不影响两版之差，但表里的收益数本身不能当成能拿到的数。",
          f"- **价格到 {rep['prices']['last_used']}**，12 月的不在里面。",
          "- **第 5 代是用原样版的口径在这一段里搜出来的**（每周进化就是按当天收盘成交打分的），挑出来的那一组在原样版里偏高本在意料之中；"
          f"{P['sets']} 组的夏普差分布比第 5 代一组更能说明规则本身，但读法事先定的是看第 5 代，照读法判。",
          "- 己是近似（整条收益乘 k，k 用整格的波动事后算，见实验 13 那页）；晚一天版的 k 是按晚一天的收益另算的。",
          f"- 排名相关算在全段夏普上，{P['sets']} 组里有重复的序列；前后两半各自的排名相关没算（读法没要）。",
          "- **两版之差是许多个有正有负的单日堆出来的**（见「差得最多的日子」和各年份那张表）：换一段历史、换一批标的，大小和符号都可能变，前后两半、两批标的各自的数在第一张表里。闸那一项四格的变化也是这样来的，四格只是这一段历史上的四个数。",
          "- 只有 2018–2026 这一段、一种策略；闸那一项照旧只有 2022 一次拖得久的下跌。", "",
          "## 重算", "",
          "`python3 -m hero.research_fill_lag`（四个进程约一分半）；`--check` 重算后和本页的 json、md 比对；`--selftest` 跑造价格的检查和真实价格上的核对。", ""]
    return "\n".join(L)


def compute(procs: int) -> tuple[dict, str, str]:
    dates, prices = R.load_prices()
    missing = [s for s in R.UNIVERSE if s not in prices]
    if missing:
        raise SystemExit(f"prices.json 里缺：{missing}")
    cfg = json.loads((R.ROOT / "config" / "strategy.json").read_text())
    live = {k: v for k, v in cfg["stocks"].items() if k != "rebalance_drift"}
    if live != GEN5 or cfg["universe"] != R.UNIVERSE or cfg["regime_symbol"] != R.REGIME:
        print("注：config/strategy.json 现在的正股参数或股票池已经不是本页钉住的第 5 代那一组；本页照钉住的算")
    rep = build(dates, prices, R.UNIVERSE, R.combos(), procs)
    return rep, json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n", report(rep)


# ---- selftest ----
def engine_daily(closes: dict[str, list[float]], p: dict, regime: str, max_pos: float, start: int, end: int) -> tuple[list[float], dict]:
    """backtest.run's own daily returns: its call to sharpe() is watched for the length of one run (in memory, put
    back in `finally`; the function it calls is the engine's, unchanged)."""
    seen: list[list[float]] = []
    old = backtest.sharpe

    def watch(rets: list[float]) -> float:
        seen.append(list(rets))
        return old(rets)

    backtest.sharpe = watch
    try:
        out = backtest.run(closes, p, regime, max_pos, start, end)
    finally:
        backtest.sharpe = old
    return seen[0], out


def jump_prices(n: int, at: int, hold: int) -> dict[str, list[float]]:
    """A: flat (100 / 99.5 on alternate days, so its 126-day momentum is exactly zero and it is never picked), then
    100.6 at close `at` (the first close it qualifies on), unchanged for `hold` more closes, then x 1.5 in one day
    and flat for good. B: the same flat pattern throughout."""
    wave = [100.0 if i % 2 == 0 else 99.5 for i in range(n)]
    a = wave[:at] + [100.6] * (hold + 1)
    a += [100.6 * 1.5] * (n - len(a))
    return {"A": a, "B": wave}


def selftest() -> int:
    fails = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + note if note and not cond else ''}")
        if not cond:
            fails.append(name)

    W, C = R.WARMUP, backtest.COST
    h0, engine_fn = G.file_hashes(), momentum.is_bullish

    # 1. a price that jumps on one day only
    T, n = 300, 400
    jp = jump_prices(n, T, 0)                     # weights first appear at close T, the jump is T -> T + 1
    d = both(jp, GEN5, "none", R.MAX_POS, W, n)
    w_before = momentum.target_weights({s: xs[: T] for s, xs in jp.items()}, GEN5, "none", R.MAX_POS)
    w_at = momentum.target_weights({s: xs[: T + 1] for s, xs in jp.items()}, GEN5, "none", R.MAX_POS)
    w_after = momentum.target_weights({s: xs[: T + 2] for s, xs in jp.items()}, GEN5, "none", R.MAX_POS, held=frozenset(w_at))
    i = T - W
    ok("a. the made-up price: nothing is held before close T, A is picked at close T, and dropped the close after the jump",
       w_before == {} and w_at == {"A": 0.2} and w_after == {} and not any(d["turn"][:i]) and d["turn"][i] == 0.2)
    ok("a. same close: the weights computed at close T are paid the jump T -> T + 1",
       abs(d["same"][i] - (0.2 * 0.5 - C * 0.2)) < 1e-12 and abs(R.compound(d["same"]) - ((1 + 0.1 - C * 0.2) * (1 - C * 0.2) - 1)) < 1e-12)
    ok("a. one day late: the same weights are paid T + 1 -> T + 2 (flat); the jump is not in the series anywhere, "
       "only the two costs are",
       d["late"][i] == 0.0 and d["late"][i + 1] == -C * 0.2 and d["late"][i + 2] == -C * 0.2
       and max(d["late"]) == 0.0 and abs(sum(d["late"]) + 2 * C * 0.2) < 1e-15
       and abs(sum(d["same"]) - sum(d["late"]) - 0.1) < 1e-12)
    jh = jump_prices(n, T, 2)                     # picked at close T, still held two closes later, then the jump
    dh = both(jh, GEN5, "none", R.MAX_POS, W, n)
    ok("a. a name already held when it jumps is paid the jump in both versions (late is a delay, not a missing day)",
       dh["turn"][i] == 0.2 and dh["turn"][i + 1] == 0 and dh["turn"][i + 2] == 0
       and abs(dh["same"][i + 2] - 0.1) < 1e-12 and abs(dh["late"][i + 2] - 0.1) < 1e-12
       and abs(sum(dh["same"]) - sum(dh["late"])) < 1e-12)
    fdj = first_day(d, W, n - 1)
    ok("a. the description: two days moved; what the bought part made on its first day is the whole difference",
       fdj["moved"] == 2 and abs(fdj["edge_sum"] - 0.1) < 1e-12 and abs(fdj["buy_per_weight"] - 0.5) < 1e-12
       and abs(fdj["sell_per_weight"]) < 1e-12 and abs(fdj["new_first"] - 0.05) < 1e-12 and fdj["old_same_day"] == 0.0
       and abs(fdj["cost_same"] - 2 * C * 0.2) < 1e-15 and abs(fdj["cost_same"] - fdj["cost_late"]) < 1e-15
       and fdj["top"][0][0] == str(T + 1) and abs(fdj["top_sum"] - 0.1) < 1e-12 and len(fdj["top"]) == 2
       and first_day(d, W, n - 1, [f"d{k}" for k in range(n)])["top"][0][0] == f"d{T + 1}")

    # 2. made-up prices: against backtest.run, and against weights recomputed in a plain loop
    sd, sp = R.synth()
    m = len(sd)
    main = [R.REGIME, "S01", "S02", "S03"]
    closes = {s: sp[s] for s in sp}
    ds = both(closes, GEN5, R.REGIME, R.MAX_POS, W, m)
    daily, agg = engine_daily(closes, GEN5, R.REGIME, R.MAX_POS, W, m)
    plain = backtest.run(closes, GEN5, R.REGIME, R.MAX_POS, W, m)       # nothing watched
    mine = R.metrics(ds["same"], sd[W + 1:])
    ok("b. same close is backtest.run day by day, to the last bit (made-up prices); its Sharpe, total return, "
       "drawdown and day count are the untouched run's; backtest.sharpe is put back",
       ds["same"] == daily and len(daily) == m - 1 - W and agg == plain and backtest.sharpe is sharpe
       and plain["sharpe"] == mine["sharpe"] and plain["total_return"] == mine["total"]
       and plain["max_drawdown"] == mine["mdd"] and plain["days"] == mine["days"])
    ws, w_prev = [], {}
    for t in range(W, m - 1):
        w = momentum.target_weights({s: xs[: t + 1] for s, xs in closes.items()}, GEN5, R.REGIME, R.MAX_POS,
                                    held=frozenset(w_prev))
        ws.append(w)
        w_prev = w
    turn = [sum(abs(a.get(s, 0) - b.get(s, 0)) for s in set(a) | set(b)) for a, b in zip(ws, [{}] + ws[:-1])]
    want = [0.0] + [sum(wt * (closes[s][t + 1] / closes[s][t] - 1) for s, wt in ws[t - 1 - W].items()) - C * turn[t - 1 - W]
                    for t in range(W + 1, m - 1)]
    ok("b. one day late is yesterday's weights (recomputed in a plain loop, whole history each day) on today's return, "
       "less yesterday's cost; the first day is cash",
       len(ds["late"]) == len(want) and max(abs(x - y) for x, y in zip(ds["late"], want)) < 1e-15
       and sum(t > 0 for t in turn) > 50 and ds["late"] != ds["same"])
    quiet = [j for j in range(len(turn)) if turn[j] == 0]
    ok("b. on the days the weights did not change the two versions are paid the same before cost; the bought and sold "
       "legs add up to the difference on every day",
       len(quiet) > 100 and all(abs(ds["g_same"][j] - ds["g_late"][j]) < 1e-15 for j in quiet)
       and all(abs(ds["g_same"][j] - ds["g_late"][j] - ds["buy"][j] + ds["sell"][j]) < 1e-15 for j in range(len(turn)))
       and all(abs(ds["w_buy"][j] + ds["w_sell"][j] - ds["turn"][j]) < 1e-15 for j in range(len(turn))))
    X = 700
    bent = {s: xs[: X + 1] + [x * 3 for x in xs[X + 1:]] for s, xs in closes.items()}
    db = both(bent, GEN5, R.REGIME, R.MAX_POS, W, X + 6)
    da = both(closes, GEN5, R.REGIME, R.MAX_POS, W, X + 6)
    ok("c. no peeking: prices after day X change neither version up to the return that ends at close X",
       R.cut(da["same"], W, X) == R.cut(db["same"], W, X) and R.cut(da["late"], W, X) == R.cut(db["late"], W, X)
       and da["same"][X - W] != db["same"][X - W])
    st = G.states(sd, sp[R.REGIME])
    dj = both(closes, GEN5, R.REGIME, R.MAX_POS, W, m, bear=st["jia"])
    dy = both(closes, GEN5, R.REGIME, R.MAX_POS, W, m, bear=st["yi"])
    try:
        both({s: xs for s, xs in closes.items() if s != R.REGIME}, GEN5, R.REGIME, R.MAX_POS, W, m, bear=st["yi"])
        refused = False
    except ValueError:
        refused = momentum.is_bullish is engine_fn
    ok("d. the gate: fed the engine's own state the run is the engine's; gate off is research_regime_gate's series; "
       "a universe without the regime symbol is refused; the engine's test is put back",
       dj["same"] == ds["same"] and dj["late"] == ds["late"] and dy["same"] != ds["same"]
       and dy["same"] == G.gated_series(closes, GEN5, R.REGIME, R.MAX_POS, W, m, st["yi"]) and refused
       and momentum.is_bullish is engine_fn)

    # 3. the reading on made-up numbers
    ok("e. first line: a drop of 0.15 or a rank correlation under 0.8 -> optimistic",
       tier(0.15, 0.99) == OPTIMISTIC and tier(0.31 - 0.16, 0.99) == OPTIMISTIC and tier(0.1499, 0.99) == ABOUT_SAME
       and tier(0.0, 0.7999) == OPTIMISTIC and tier(0.0, 0.8) == UNIMPORTANT and tier(0.05, 0.8) == ABOUT_SAME)
    ok("e. third line: a gap under 0.03 either way -> unimportant; 0.03 itself, or late higher by more -> about the same",
       tier(0.0299, 0.9) == UNIMPORTANT and tier(0.03, 0.9) == ABOUT_SAME and tier(-0.0299, 0.9) == UNIMPORTANT
       and tier(-0.2, 0.9) == ABOUT_SAME and tier(1.03 - 1.0, 0.9) == ABOUT_SAME and _raises(lambda: tier(0.0, None)))
    ok("e. two universes: the less favourable of the two is recorded",
       worse(ABOUT_SAME, OPTIMISTIC) == OPTIMISTIC and worse(OPTIMISTIC, UNIMPORTANT) == OPTIMISTIC
       and worse(UNIMPORTANT, ABOUT_SAME) == ABOUT_SAME and worse(ABOUT_SAME, ABOUT_SAME) == ABOUT_SAME
       and worse(UNIMPORTANT, UNIMPORTANT) == UNIMPORTANT)
    ok("e. the gate: three of four cells higher keeps experiment 13's answer, two does not",
       gate_verdict(4) == GATE_KEEP and gate_verdict(3) == GATE_KEEP and gate_verdict(2) == GATE_REVISIT and gate_verdict(0) == GATE_REVISIT)
    tiny = [{"x": i} for i in range(5)]
    got = [{"same": s, "late": l, "total_same": 0.0, "total_late": 0.0, "key": k}
           for s, l, k in ((1.0, 0.5, "a"), (0.9, 0.9, "b"), (0.8, 0.7, "c"), (0.8, 0.7, "c"), (0.1, 0.2, "d"))]
    tb = set_table(tiny, got, tiny[2], label=lambda c: f"x{c['x']}")
    ok("f. the table of sets: ranks count the sets strictly above, ties share one; the two tops, generation 5, the "
       "drop and the distinct sets",
       tb["top_same"]["set"] == "x0" and tb["top_same"]["late"]["rank"] == 4 and tb["top_late"]["set"] == "x1"
       and tb["top_late"]["same"]["rank"] == 2 and tb["gen5"]["same"]["rank"] == 3 and tb["gen5"]["late"]["rank"] == 2
       and tb["distinct"] == 4 and tb["drop_ge_line"] == 1 and tb["late_higher"] == 1
       and abs(tb["rho"] - R.spearman([1.0, 0.9, 0.8, 0.8, 0.1], [0.5, 0.9, 0.7, 0.7, 0.2])) < 1e-15
       and abs(tb["rho_distinct"] - R.spearman([1.0, 0.9, 0.8, 0.1], [0.5, 0.9, 0.7, 0.2])) < 1e-15)

    # 4. end to end on made-up prices, twice (one process, two), then the last price changed
    grid = R.combos()
    small = [K.GEN5] + [c for c in grid[::54] if c != K.GEN5]
    kw = {"first_end": "2018-09-28", "second_start": "2018-10-01", "last": sd[-2], "cross": False}
    r1 = build(sd, sp, main, small, 1, **kw)
    r2 = build(sd, sp, main, small, 2, **kw)
    r3 = build(sd, {s: xs[:-1] + [xs[-1] * 3] for s, xs in sp.items()}, main, small, 2, **kw)
    g1 = r1["gen5"]["main"]
    ok("g. end to end twice (1 process, 2 processes): identical, serializable, the page renders with the reading in it",
       r1 == r2 and json.loads(json.dumps(r1)) == r1 and READING in report(r1) and len(report(r1)) > 3000
       and report(r1) == report(r2))
    ok("g. the last price of the data is used by neither version; the halves' days add up; the two versions cover the "
       "same days; generation 5 inside the pool is the one outside",
       all(r1[k] == r3[k] for k in ("gen5", "years", "sets", "gate", "verdict"))
       and g1["1"]["same"]["days"] + g1["2"]["same"]["days"] == g1["all"]["same"]["days"] == g1["all"]["late"]["days"]
       and g1["all"]["first_day"]["moved"] == g1["1"]["first_day"]["moved"] + g1["2"]["first_day"]["moved"]
       and abs(r1["sets"]["main"]["gen5"]["same"]["sharpe"] - g1["all"]["same"]["sharpe"]) < 1e-9
       and abs(r1["sets"]["main"]["gen5"]["late"]["sharpe"] - g1["all"]["late"]["sharpe"]) < 1e-9
       and r1["verdict"]["recorded"] in SEVERITY and r1["verdict"]["gate"] in (GATE_KEEP, GATE_REVISIT)
       and r1["verdict"]["recorded"] == worse(r1["verdict"]["each"]["main"], r1["verdict"]["each"]["alt"])
       and r1["verdict"]["gate"] == gate_verdict(r1["gate"]["late"]["higher"]))
    ok("h. the reading is the text in notes/experiments.md, word for word; nothing on disk or in the engine moved",
       READING in NOTES.read_text() and G.file_hashes() == h0 and momentum.is_bullish is engine_fn and backtest.COST == C
       and backtest.sharpe is sharpe)

    # 5. real prices: backtest.run itself, then build()'s own checks on generation 5 and the gate (two sets only)
    try:
        dates, prices = R.load_prices()
        nr = len(dates)
        b0 = R.decision_days(dates)[0]
        for u, syms in (("main", R.UNIVERSE), ("alt", R.alt_universe(prices, R.UNIVERSE))):
            cl = {s: prices[s] for s in syms}
            dr = both(cl, GEN5, R.REGIME, R.MAX_POS, W, nr)
            daily, agg = engine_daily(cl, GEN5, R.REGIME, R.MAX_POS, W, nr)
            mr = R.metrics(dr["same"], dates[W + 1:])
            ok(f"i. real prices, {u}: same close is backtest.run day by day over all {len(daily):,} days, to the last bit",
               dr["same"] == daily and agg["sharpe"] == mr["sharpe"] and agg["total_return"] == mr["total"]
               and agg["days"] == nr - 1 - W and backtest.sharpe is sharpe)
            ok(f"i. real prices, {u}: one day late starts in cash and equals same close wherever the weights did not "
               "change that day or the day before",
               dr["late"][0] == 0.0 and sum(abs(x - y) < 1e-12 for x, y in zip(dr["same"], dr["late"])) > 100
               and all(abs(dr["same"][j] - dr["late"][j]) < 1e-12 for j in range(1, len(dr["turn"]))
                       if dr["turn"][j] == 0 and dr["turn"][j - 1] == 0))
        rep = build(dates, prices, R.UNIVERSE, [K.GEN5, K.GEN4], 2)
        c = rep["selfcheck"]
        ok("i. real prices: build()'s checks pass; the same-close gate cells are experiment 13's; the windows are "
           "experiment 8's",
           c["same_is_engine_series"] and c["ji_sd_gap"] <= 1e-12 and c["exp13_same_cells"] is True
           and rep["params"]["first_decision_day"] == "2018-01-05" and rep["slices"]["all"]["first"] == "2018-01-08"
           and rep["slices"]["all"]["last"] == "2026-11-27" and rep["slices"]["all"]["days"] == 2235
           and rep["gen5"]["main"]["all"]["late"]["days"] == 2235 and dates[b0] == "2018-01-05")
    except RuntimeError as e:
        ok("i. real prices: the checks inside build()", False, str(e))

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
        bad = R.diff_leaves(json.loads(PATH.read_text()), rep)
        if bad or md_path.read_text() != md:
            print(f"不一致：json 里 {len(bad)} 处" + ("" if md_path.read_text() == md else "，md 也不同"))
            for x in bad[:20]:
                print("  " + x)
            return 1
        print(f"OK（{took:.0f} 秒，{procs} 个进程）")
        return 0
    PATH.write_text(text)
    md_path.write_text(md)
    V = rep["verdict"]
    for u in ("main", "alt"):
        r, s = rep["gen5"][u]["all"], rep["sets"][u]
        print(f"{K.UNI_NAME[u]}: 第 5 代夏普 原样 {r['same']['sharpe']:.3f} / 晚一天 {r['late']['sharpe']:.3f}（差 {r['sharpe_drop']:+.3f}），"
              f"{s['n']} 组排名相关 {s['rho']:.3f} -> {V['each'][u]}")
    print(f"第一项: {V['recorded']}；闸: 晚一天版甲高于己 {V['gate_higher_late']} 格 -> {V['gate']}")
    print(f"wrote {PATH.relative_to(R.ROOT)} and {md_path.relative_to(R.ROOT)}（{took:.0f} 秒，{procs} 个进程）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
