"""Which value of each stock knob is bad (or good) everywhere? (daily experiment 9, 12-13 evening; notes/experiments.md)

Since 12-13 the weekly search no longer switches the main account's stock parameters: the account sits on
"generation 5" because that is where the search happened to stop, not because the set was chosen. Here the 324 sets of
experiment 8 (research_evolve_persist.combos: six knobs, macro_scale fixed at 1.0) are grouped by the value of one
knob at a time and compared in four cells: two universes (the live one, and 19 other symbols + SPY) x two halves
(returns realized 2018-01-08 .. 2021-12-31 and 2022-01-03 .. 2026-11-27).

  series   each set's continuous daily returns from day WARMUP, exactly research_evolve_persist.series (backtest.run's
           loop, COST x turnover). R[g] is close g -> close g + 1 and is realized on dates[g + 1]. A cell is a slice
           of that one run: nothing restarts from cash at the start of a half. Nothing here is an approximation.
  cells    first half = R[b0] .. R[e1 - 1] (b0 = the first decision day, 2018-01-05; e1 = 2021-12-31), second half =
           R[e1] .. R[e2 - 1] (e2 = 2026-11-27). The return into the last price day (2026-11-30, not a closing price)
           is in no cell.
  reading  READING below, copied from notes/experiments.md where it was pushed before this ran: per knob value and
           cell, the median Sharpe over the sets having that value; a value is "avoid" when it is the worst of its
           knob in all four cells by >= 0.05 each time, "preferable" when it is the best in all four by >= 0.05.
  the rest pairs, calendar years, 3x cost (backtest.COST patched while the series are rebuilt), where generations 5
           and 4 rank, and the 11-02 per-knob table quoted side by side: description, no verdict.

Exploration grade, record only: no orders, no config, no network.

Run: python3 -m hero.research_evolve_knobs             recompute, write research/2026-12-14-evolve-knobs.{json,md}
     python3 -m hero.research_evolve_knobs --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_evolve_knobs --selftest  offline checks on made-up inputs
     (--procs N: worker processes, default min(4, cpus); the numbers do not depend on it)
"""

from __future__ import annotations

import bisect
import contextlib
import itertools
import json
import os
import statistics
import sys
import time
from datetime import date, timedelta
from pathlib import Path

from hero import backtest
from hero import research_evolve_persist as R
from hero.indicators import sharpe
from hero.research_evolve_replay import PREVIOUS

DAY, NAME = "2026-12-14", "evolve-knobs"        # the page's date is fixed, so a rerun writes the same bytes
PATH = R.ROOT / "research" / f"{DAY}-{NAME}.json"
REPLAY = R.ROOT / "research" / "2026-12-13-evolve-replay.json"      # experiment 8: the same two sets held throughout
FIXES = R.ROOT / "research" / "2026-11-02-momentum-fixes.md"
NOTES = R.ROOT / "notes" / "experiments.md"

KNOBS = ("momentum_lookback", "trend_sma", "top_n", "rsi_applies_to_holdings", "rank_buffer", "group_cap")
FIRST_END, SECOND_START, LAST = "2021-12-31", "2022-01-03", "2026-11-27"    # by the day a return is realized on
MARGIN = 0.05
EPS = 1e-12                 # float slack on the margin only (0.15 - 0.10 is 0.04999999999999999 in binary)
COST3 = 0.0015              # three times backtest.COST, the sensitivity column
GEN5, GEN4 = R.LIVE, PREVIOUS
CELLS = (("main_1", "main", "1"), ("main_2", "main", "2"), ("alt_1", "alt", "1"), ("alt_2", "alt", "2"))
CELL_KEYS = [c for c, _, _ in CELLS]
CELL_NAME = {"main_1": "主·前半", "main_2": "主·后半", "alt_1": "另·前半", "alt_2": "另·后半"}
UNI_NAME = {"main": "主账户股票池", "alt": "另一批标的"}
AVOID, PREFER, UNCLEAR = "该避开", "可取", "分不出"
KNOB_NAME = {"momentum_lookback": "动量回看", "trend_sma": "趋势线", "top_n": "持仓数",
             "rsi_applies_to_holdings": "RSI 对不对持仓算", "rank_buffer": "排名缓冲", "group_cap": "同组上限"}

# notes/experiments.md, the 12-13 evening row, "读法" column, verbatim (selftest compares it with the file)
READING = ("事先写死，不看结果改。分前半段（2018-01-05 到 2021-12-31）和后半段（2022-01-03 到 2026-11-27）、两批标的，一共四格。"
           "六个旋钮（动量回看、趋势线、持仓数、RSI 对不对持仓算、排名缓冲、同组上限）每个取值，在每一格里算「取这个值的所有组」的夏普中位数。"
           "**该避开** = 这个取值在四格里都是本旋钮里最差的，而且每一格都比次差的那个低 ≥0.05；"
           "**可取** = 四格里都是最好的，而且每一格都比次好的高 ≥0.05；并列不算最差也不算最好；其余**分不出**。"
           "（「低 ≥0.05」这一条是今晚跑之前加的，待做 19 原来没写幅度——不加的话 0.01 的差别也会被当成结论。"
           "同组上限在另一批标的上不起作用，那两格必然并列，所以它最多是「分不出」。）"
           "只作描述、不设线：同一旋钮两两配对（其余五个旋钮相同）谁赢的比例；各年份；3 倍成本下四格的中位数；"
           "第 5 代和上一代那两组在四格里各排第几；和 `research/2026-11-02-momentum-fixes.md` 那张按旋钮的表（三年、实盘时点）并排。"
           "**照实写一条**：写这条读法之前，我已经在实验 8 的结果里看过整段夏普最好和最差的各一组"
           "（最好那组 RSI 只管进场、缓冲 4；最差那组 RSI 对持仓也算、缓冲 0），也看过第 5 代和上一代两组整段的数；"
           "所以对这两个旋钮我不是完全不知情。线没有因此调过。")
NEXT = ("第 5 代那组里有「该避开」的取值 → 提出只换那一个旋钮（多于一个就先换四格里平均差得最多的那个）；主账户一次只改一样，"
        "今天已经改了进化的规则，所以先并排记 20 个交易日「换了会怎么做」的演算，到期再定，不在今晚改。"
        "没有 → 第 5 代不动，下个季度末（2027-03 最后一个周六）再看一次。"
        "六个旋钮全是「分不出」→ 写「固定哪一组都差不多」，不再为选正股参数花时间，待做 18 也降到最后。")
DISCLOSURE = ("写读法之前，出题的人已经在实验 8 的结果里看过整段夏普最好和最差的各一组（最好那组 RSI 只管进场、缓冲 4；"
              "最差那组 RSI 对持仓也算、缓冲 0），也看过第 5 代和上一代两组整段的数；线没有因此调过。")

# research/2026-11-02-momentum-fixes.md, quoted (not recomputed). "每个旋钮单独看": 3-year score live timing,
# full-period score live timing, yearly turnover, 3-year score backtest timing. Section 三: one configuration with
# the cap changed, live timing: 3-year score, full-period score, yearly turnover.
FIXES_KNOB = {"rank_buffer": {"0": [0.72, 0.90, 30.2, 0.68], "2": [0.76, 0.81, 17.6, 0.92], "4": [0.90, 0.94, 13.4, 1.23]}}
FIXES_CAP = {"0": [1.00, 1.05, 37.6], "2": [1.20, 1.14, 29.7], "3": [1.12, 1.02, 29.7], "4": [1.16, 0.97, 32.6]}
FIXES_LINES = ("| rank_buffer | 0 | 0.72 | 0.90 | 30.2x | 0.68 |", "| rank_buffer | 2 | 0.76 | 0.81 | 17.6x | 0.92 |",
               "| rank_buffer | 4 | 0.90 | 0.94 | 13.4x | 1.23 |",
               "| 实盘时点，同组最多 不限 | 1.00 | 1.25 / 1.00 | +42% | -11% | 37.6x | 368 | 1.05 |",
               "| 实盘时点，同组最多 2 | 1.20 | 1.20 / 2.13 | +44% | -7% | 29.7x | 246 | 1.14 |",
               "| 实盘时点，同组最多 3 | 1.12 | 1.12 / 1.15 | +34% | -7% | 29.7x | 268 | 1.02 |",
               "| 实盘时点，同组最多 4 | 1.16 | 1.16 / 1.24 | +38% | -8% | 32.6x | 305 | 0.97 |")


# ---- cells ----
def halves(dates: list[str], b0: int, first_end: str = FIRST_END, second_start: str = SECOND_START,
           last: str = LAST) -> dict[str, tuple[int, int]]:
    """(g0, g1) for R.cut per half, by the day a return is realized on (R[g] is realized on dates[g + 1]):
    first = dates[b0 + 1] .. the last trading day <= first_end; second = the first trading day >= second_start ..
    the last trading day <= last. The two must be back to back, and `last` must be inside the data."""
    e1 = bisect.bisect_right(dates, first_end) - 1
    s2 = bisect.bisect_left(dates, second_start)
    e2 = bisect.bisect_right(dates, last) - 1
    if not b0 < e1 < e2 or s2 != e1 + 1 or last > dates[-1]:
        raise ValueError(f"halves: {dates[b0]} / {first_end} / {second_start} / {last} do not make two back-to-back halves")
    return {"1": (b0, e1), "2": (e1, e2)}


# ---- the grid, one knob at a time ----
def values(grid: list[dict], knob: str) -> list:
    out = []
    for c in grid:
        if c[knob] not in out:
            out.append(c[knob])
    return out


def members(grid: list[dict], knob: str) -> dict[str, list[int]]:
    """Value (as text) -> the sets having it."""
    return {str(v): [i for i, c in enumerate(grid) if c[knob] == v] for v in values(grid, knob)}


def pairings(grid: list[dict], knob: str) -> list[tuple]:
    """For every two values a, b of `knob` (grid order): the index pairs (set with a, set with b) that are identical
    in every other key."""
    by_rest: dict[tuple, dict] = {}
    for i, c in enumerate(grid):
        by_rest.setdefault(tuple((k, c[k]) for k in sorted(c) if k != knob), {})[c[knob]] = i
    return [(a, b, [(m[a], m[b]) for m in by_rest.values() if a in m and b in m])
            for a, b in itertools.combinations(values(grid, knob), 2)]


# ---- the reading ----
def judge(med: dict[str, dict[str, float]], cells: list[str], margin: float = MARGIN) -> dict[str, dict]:
    """med[value][cell] -> per value: how far below the next-worst it is in each cell (None unless it is strictly
    the lowest), how far above the next-best (None unless strictly the highest), and the label. A tie with any other
    value is neither worst nor best. The margin is checked on the unrounded medians."""
    out = {}
    for v, row in med.items():
        low, high = {}, {}
        for c in cells:
            others = [med[u][c] for u in med if u != v]
            low[c] = min(others) - row[c] if others and row[c] < min(others) else None
            high[c] = row[c] - max(others) if others and row[c] > max(others) else None
        low_ok = {c: low[c] is not None and low[c] >= margin - EPS for c in cells}
        high_ok = {c: high[c] is not None and high[c] >= margin - EPS for c in cells}
        all_low, all_high = all(x is not None for x in low.values()), all(x is not None for x in high.values())
        label = UNCLEAR
        if cells and all(low_ok.values()):
            label = AVOID
        elif cells and all(high_ok.values()):
            label = PREFER
        out[v] = {"low": low, "high": high, "low_ok": low_ok, "high_ok": high_ok,
                  "worst_cells": sum(x is not None for x in low.values()),
                  "best_cells": sum(x is not None for x in high.values()),
                  "shortfall": statistics.mean(low.values()) if cells and all_low else None,
                  "lead": statistics.mean(high.values()) if cells and all_high else None, "label": label}
    return out


def knob_table(grid: list[dict], sh: dict[str, list[float]], cells: list[str], margin: float = MARGIN) -> dict:
    """sh[cell][i] = set i's Sharpe in that cell. Per knob: each value's median per cell, judged."""
    out = {}
    for k in KNOBS:
        mem = members(grid, k)
        med = {v: {c: statistics.median(sh[c][i] for i in idx) for c in cells} for v, idx in mem.items()}
        vals = {v: {"n": len(mem[v]), "median": med[v], **j} for v, j in judge(med, cells, margin).items()}
        out[k] = {"values": vals,
                  "avoid": [v for v, s in vals.items() if s["label"] == AVOID],
                  "prefer": [v for v, s in vals.items() if s["label"] == PREFER]}
    return out


def verdict(knobs: dict, gen5: dict, gen4: dict) -> dict:
    avoid = [[k, v] for k in KNOBS for v in knobs[k]["avoid"]]
    prefer = [[k, v] for k in KNOBS for v in knobs[k]["prefer"]]

    def has(p: dict, label: str, gap: str) -> list:
        return [[k, str(p[k]), knobs[k]["values"][str(p[k])][gap]] for k in KNOBS
                if knobs[k]["values"].get(str(p[k]), {}).get("label") == label]

    g5 = has(gen5, AVOID, "shortfall")
    first = max(g5, key=lambda x: x[2])[:2] if g5 else None     # the largest average shortfall; knob order breaks ties
    return {"avoid": avoid, "prefer": prefer, "all_unclear": not avoid and not prefer,
            "gen5_avoid": g5, "gen5_first": first, "gen5_prefer": has(gen5, PREFER, "lead"),
            "gen5_missing_prefer": [[k, v] for k, v in prefer if str(gen5[k]) != v],
            "gen4_avoid": has(gen4, AVOID, "shortfall"), "gen4_prefer": has(gen4, PREFER, "lead")}


# ---- description ----
def pair_stats(grid: list[dict], sh: dict[str, list[float]], cells: list[str]) -> dict:
    out = {}
    for k in KNOBS:
        rows = []
        for a, b, ps in pairings(grid, k):
            per = {}
            for c in cells:
                wa = sum(sh[c][i] > sh[c][j] for i, j in ps)
                wb = sum(sh[c][i] < sh[c][j] for i, j in ps)
                per[c] = {"a": wa, "b": wb, "ties": len(ps) - wa - wb, "share": wa / (wa + wb) if wa + wb else None}
            rows.append({"a": str(a), "b": str(b), "n": len(ps), "cells": per})
        out[k] = rows
    return out


def year_medians(grid: list[dict], years: list[dict[str, float]]) -> dict:
    """years[i] = set i's compounded return per calendar year -> the median per knob value, and over all sets."""
    ys = sorted(years[0])
    out = {k: {v: {y: statistics.median(years[i][y] for i in idx) for y in ys} for v, idx in members(grid, k).items()}
           for k in KNOBS}
    out["all"] = {y: statistics.median(x[y] for x in years) for y in ys}
    return out


def place(xs: list[float], i: int) -> dict:
    return {"sharpe": xs[i], "rank": 1 + sum(x > xs[i] for x in xs), "beats": sum(x < xs[i] for x in xs), "of": len(xs)}


# ---- series ----
def _job(i: int) -> list[float]:
    c = R._CTX
    return R.series(c["closes"], {**R.BASE, **c["grid"][i]}, R.REGIME, R.MAX_POS, R.WARMUP, c["n_days"])


def all_series(symbols: list[str], dates: list[str], prices: dict, grid: list[dict], procs: int) -> list[list[float]]:
    """Every set's continuous series (research_evolve_replay.prepare without the scoring). The pool is forked here,
    after any patch of backtest.COST, so the workers charge the patched cost."""
    R._CTX.clear()
    R._CTX.update({"closes": {s: prices[s] for s in symbols}, "grid": grid, "n_days": len(dates)})
    return R.pmap(_job, list(range(len(grid))), procs)


@contextlib.contextmanager
def cost(x: float):
    old = backtest.COST
    backtest.COST = x
    try:
        yield
    finally:
        backtest.COST = old


# ---- the whole page ----
def build(dates: list[str], prices: dict, main: list[str], grid: list[dict], procs: int, first_end: str = FIRST_END,
          second_start: str = SECOND_START, last: str = LAST, replay: Path | None = REPLAY) -> dict:
    unis = {"main": main, "alt": R.alt_universe(prices, main)}
    b0 = R.decision_days(dates)[0]
    hv = halves(dates, b0, first_end, second_start, last)
    end = hv["2"][1]
    base = backtest.COST
    S1 = {u: all_series(syms, dates, prices, grid, procs) for u, syms in unis.items()}
    with cost(COST3):
        S3 = {u: all_series(syms, dates, prices, grid, procs) for u, syms in unis.items()}
    if backtest.COST != base:
        raise RuntimeError("backtest.COST was not restored")

    def cell_sharpes(S: dict) -> dict[str, list[float]]:
        return {c: [sharpe(R.cut(s, *hv[h])) for s in S[u]] for c, u, h in CELLS}

    sh1, sh3 = cell_sharpes(S1), cell_sharpes(S3)
    whole = {u: [sharpe(R.cut(s, b0, end)) for s in S1[u]] for u in unis}
    days = dates[b0 + 1: end + 1]
    years = {u: [R.metrics(R.cut(s, b0, end), days)["years"] for s in S1[u]] for u in unis}

    # the two builds differ only by 2 x base x turnover per day, so the patch is visible in every set that trades
    extra = COST3 - base
    cheaper = sum(y > x + 1e-12 for u in unis for a, b in zip(S1[u], S3[u]) for x, y in zip(a, b))
    turn = {u: [sum(x - y for x, y in zip(R.cut(a, b0, end), R.cut(b, b0, end))) / extra / (end - b0) * 252
                for a, b in zip(S1[u], S3[u])] for u in unis}
    if cheaper or min(min(t) for t in turn.values()) <= 0:
        raise RuntimeError("the 3x-cost series are not the 1x series minus extra cost: the patch did not reach the workers")

    k1, k3 = knob_table(grid, sh1, CELL_KEYS), knob_table(grid, sh3, CELL_KEYS)
    v1, v3 = verdict(k1, GEN5, GEN4), verdict(k3, GEN5, GEN4)
    changed = [[k, v, k1[k]["values"][v]["label"], k3[k]["values"][v]["label"]] for k in KNOBS for v in k1[k]["values"]
               if k1[k]["values"][v]["label"] != k3[k]["values"][v]["label"]]
    ranks = {}
    for name, p in (("gen5", GEN5), ("gen4", GEN4)):
        if p in grid:
            i = grid.index(p)
            ranks[name] = {"set": R.label(p), "cells": {c: place(sh1[c], i) for c in CELL_KEYS},
                           "whole": {u: place(whole[u], i) for u in unis},
                           "cells_3x": {c: place(sh3[c], i) for c in CELL_KEYS}}
        else:
            ranks[name] = None
    cross = None
    if replay is not None and replay.exists():      # experiment 8 measured the same two sets through the last price day
        old = json.loads(replay.read_text())
        cross = {u: {name: [sharpe(R.cut(S1[u][grid.index(p)], b0, len(dates) - 1)), old[u]["held"][key]["sharpe"]]
                     for name, key, p in (("gen5", "live", GEN5), ("gen4", "previous", GEN4)) if p in grid}
                 for u in unis}
    rep = {"day": DAY,
           "prices": {"file": "research/blackbox/prices.json", "from": dates[0], "to": dates[-1], "days": len(dates),
                      "last_used": dates[end], "unused_days": len(dates) - 1 - end,
                      "digest": R.digest(dates, prices, sorted(set(unis["main"]) | set(unis["alt"])))},
           "params": {"warmup": R.WARMUP, "warmup_day": dates[R.WARMUP], "cost": base, "cost_3x": COST3, "margin": MARGIN,
                      "sets": len(grid), "base": R.BASE, "regime": R.REGIME, "max_pos": R.MAX_POS,
                      "first_decision_day": dates[b0], "first_end": first_end, "second_start": second_start, "last": last},
           "reading": READING, "next": NEXT, "disclosure": DISCLOSURE,
           "universes": {u: {"name": UNI_NAME[u], "symbols": syms, "distinct_series": len({tuple(s) for s in S1[u]})}
                         for u, syms in unis.items()},
           "cells": {c: {"universe": u, "half": h, "first": dates[hv[h][0] + 1], "last": dates[hv[h][1]],
                         "days": hv[h][1] - hv[h][0], "median_all": statistics.median(sh1[c])} for c, u, h in CELLS},
           "knobs": k1, "verdict": v1,
           "pairs": pair_stats(grid, sh1, CELL_KEYS),
           "years": {u: year_medians(grid, years[u]) for u in unis},
           "cost3": {"knobs": k3, "verdict": v3, "changed": changed,
                     "median_all": {c: statistics.median(sh3[c]) for c in CELL_KEYS},
                     "turnover": {k: {v: {u: statistics.median(turn[u][i] for i in idx) for u in unis}
                                      for v, idx in members(grid, k).items()} for k in KNOBS},
                     "turnover_all": {u: statistics.median(turn[u]) for u in unis}},
           "ranks": ranks, "crosscheck": cross,
           "fixes": {"file": "research/2026-11-02-momentum-fixes.md", "knob": FIXES_KNOB, "cap": FIXES_CAP}}
    return R.rounded(rep)


# ---- report ----
def vtext(knob: str, v: str) -> str:
    if knob == "rsi_applies_to_holdings":
        return "对持仓也算" if v == "True" else "只管进场"
    if knob == "group_cap":
        return "不限" if v == "0" else v
    if knob in ("momentum_lookback", "trend_sma"):
        return f"{v} 日"
    if knob == "top_n":
        return f"前 {v}"
    return v


def kv(k: str, v: str) -> str:
    return f"{KNOB_NAME[k]}「{vtext(k, v)}」"


def n3(x) -> str:
    return "—" if x is None else f"{x:.3f}"


def cell_text(st: dict, c: str) -> str:
    t = n3(st["median"][c])
    if st["low"][c] is not None:
        t += f" ▼{n3(st['low'][c])}"
    elif st["high"][c] is not None:
        t += f" ▲{n3(st['high'][c])}"
    return f"**{t}**" if st["low_ok"][c] or st["high_ok"][c] else t


def tags(k: str, v: str) -> str:
    out = [name for name, p in (("第 5 代", GEN5), ("上一代", GEN4)) if str(p[k]) == v]
    return "、".join(out) or ""


def knob_line(k: str, kn: dict) -> str:
    """One sentence per knob for the verdict list."""
    vals = kn["values"]
    if kn["avoid"] or kn["prefer"]:
        bits = []
        for v in kn["avoid"]:
            s = vals[v]
            bits.append(f"**该避开 {vtext(k, v)}**（四格都最差，比次差的低 " + " / ".join(n3(s["low"][c]) for c in CELL_KEYS)
                        + f"，平均 {n3(s['shortfall'])}）")
        for v in kn["prefer"]:
            s = vals[v]
            bits.append(f"**可取 {vtext(k, v)}**（四格都最好，比次好的高 " + " / ".join(n3(s["high"][c]) for c in CELL_KEYS)
                        + f"，平均 {n3(s['lead'])}）")
        tail = "。只有两个取值，这是同一件事说两遍" if len(vals) == 2 and kn["avoid"] and kn["prefer"] else ""
        return f"- {KNOB_NAME[k]}：" + "；".join(bits) + tail + "。"
    if len(vals) < 2:
        return f"- {KNOB_NAME[k]}：**分不出**（只有一个取值）。"
    lo = max(vals, key=lambda v: (vals[v]["worst_cells"], min([x for x in vals[v]["low"].values() if x is not None], default=0)))
    hi = max(vals, key=lambda v: (vals[v]["best_cells"], min([x for x in vals[v]["high"].values() if x is not None], default=0)))

    def near(v: str, n: str, gap: str, word: str) -> str:
        gs = [x for x in vals[v][gap].values() if x is not None]
        if not gs:
            return f"没有哪个取值在任何一格单独{word}"
        span = n3(gs[0]) if len(gs) == 1 else f"{n3(min(gs))} 到 {n3(max(gs))}"
        return f"{vtext(k, v)} 在 {vals[v][n]}/{len(CELL_KEYS)} 格{word}（差 {span}）"

    return (f"- {KNOB_NAME[k]}：**分不出**。最差那头：{near(lo, 'worst_cells', 'low', '最差')}；"
            f"最好那头：{near(hi, 'best_cells', 'high', '最好')}。")


def cell_table(kn: dict, with_tags: bool = True) -> list[str]:
    L = ["| 旋钮 | 取值 | 组数 | " + " | ".join(CELL_NAME[c] for c in CELL_KEYS) + " | 判定 |" + (" 哪一代用的 |" if with_tags else ""),
         "|---|---|---|" + "---|" * len(CELL_KEYS) + "---|" + ("---|" if with_tags else "")]
    for k in KNOBS:
        for v, st in kn[k]["values"].items():
            lab = f"**{st['label']}**" if st["label"] != UNCLEAR else st["label"]
            L.append(f"| {KNOB_NAME[k]} | {vtext(k, v)} | {st['n']} | " + " | ".join(cell_text(st, c) for c in CELL_KEYS)
                     + f" | {lab} |" + (f" {tags(k, v)} |" if with_tags else ""))
    return L


def report(rep: dict) -> str:
    P, V, K, C, X = rep["params"], rep["verdict"], rep["knobs"], rep["cells"], rep["cost3"]
    g5, g4 = rep["ranks"]["gen5"], rep["ranks"]["gen4"]
    L = [f"# 主账户正股固定在哪一组：六个旋钮里有没有「在哪儿都差」的取值（每日实验 9，{DAY}）", "",
         "探索档，结果是**线索**，只记录：不下单、不改 `config/`、不改 `hero/evolve.py`。"
         "这一页没有用近似：每组的逐日收益就是 `backtest.run` 那个循环从头连续跑出来的，四格的夏普直接从这条收益上切。", "",
         "## 结论（按事先写的读法）", ""]
    L += [knob_line(k, K[k]) for k in KNOBS]
    L.append("")
    if V["gen5_avoid"]:
        names = "、".join(f"{kv(k, v)}（四格平均比次差的低 {n3(s)}）" for k, v, s in V["gen5_avoid"])
        line = f"- **第 5 代（{R.label(GEN5)}）里「该避开」的取值：{names}。**"
        if len(V["gen5_avoid"]) > 1:
            line += f"多于一个，四格平均差得最多的是 **{kv(*V['gen5_first'])}**。"
        L.append(line)
    else:
        L.append(f"- **第 5 代（{R.label(GEN5)}）里没有「该避开」的取值。**")
    if V["gen5_prefer"] or V["gen5_missing_prefer"]:
        L.append("- 「可取」的取值里，第 5 代已经取到的："
                 + ("、".join(kv(k, v) for k, v, _ in V["gen5_prefer"]) or "没有") + "；没取到的："
                 + ("、".join(kv(k, v) for k, v in V["gen5_missing_prefer"]) or "没有") + "。")
    L.append("- **六个旋钮是不是全「分不出」：" + ("是——按读法写「固定哪一组都差不多」。**" if V["all_unclear"] else "不是。**"))
    same = not X["changed"]
    x5 = "、".join(f"{kv(k, v)}（四格平均比次差的低 {n3(s)}）" for k, v, s in X["verdict"]["gen5_avoid"])
    L.append("- 成本乘 3 再算一遍（灵敏度，不是判定；读法的判定按引擎的 1 倍成本）：" + ("十六个取值的判定一个都没变。" if same else
             "判定会变的有 " + "、".join(f"{kv(k, v)}（{a} → {b}）" for k, v, a, b in X["changed"]) + "。")
             + f"那样算的话，第 5 代里「该避开」的是：{x5 or '没有'}。")
    L += ["- 上一代（" + R.label(GEN4) + "）里「该避开」的取值："
          + ("、".join(kv(k, v) for k, v, _ in V["gen4_avoid"]) or "没有") + "。",
          "- 事先写的去向（`notes/experiments.md` 12-13 晚那一行，原样）：" + rep["next"] + "这次对上的是"
          + "和".join((["第一条（第 5 代里有「该避开」的取值）"] if V["gen5_avoid"] else ["第二条（没有 → 第 5 代不动）"])
                     + (["第三条（六个旋钮全是「分不出」）"] if V["all_unclear"] else [])) + "。这一页只出数，不改规则。",
          "- 照实写一条：「" + rep["disclosure"] + "」", "",
          "## 做法", "",
          f"- 数据：`research/blackbox/prices.json` 的日线收盘（Yahoo 调整价），{rep['prices']['from']} 到 {rep['prices']['to']} 共 {rep['prices']['days']:,} 天，不取新数据。"
          f"最后用到的一天是 {rep['prices']['last_used']}；之后的 {rep['prices']['unused_days']} 天（{rep['prices']['to']}，不是收盘价）不进任何一格。",
          f"- {P['sets']} 组 = 六个旋钮所有取值的组合（`macro_scale` 固定 1.0，和实验 8 同一批、同一个顺序）。每组从第 {P['warmup']} 天（{P['warmup_day']}）起连续跑一遍"
          f"（`hero/research_evolve_persist.py` 的 `series`，就是 `backtest.run` 的循环，扣 {P['cost']:.2%} × 换手），不在每一格的开头清仓重来。",
          "- 四格（按收益落在哪一天分）："
          + "；".join(f"{CELL_NAME[c]} {C[c]['first']} 到 {C[c]['last']}（{C[c]['days']:,} 天，{P['sets']} 组夏普中位数 {R.num(C[c]['median_all'])}）" for c in CELL_KEYS) + "。"
          f"第一个决定日是 {P['first_decision_day']}，前半段的第一笔收益落在它的下一个交易日。",
          "- 每一格里每组的夏普 = `hero.indicators.sharpe`（那一格的逐日收益）。每个取值的数 = 取这个值的所有组的夏普中位数。",
          f"- 另一批标的：{'、'.join(rep['universes']['alt']['symbols'])}。只有 SPY 在 `momentum.GROUPS` 里，同组上限在这批上不起作用："
          f"{P['sets']} 组里逐日收益不同的只有 {rep['universes']['alt']['distinct_series']} 组（主账户股票池 {rep['universes']['main']['distinct_series']} 组），"
          "所以同组上限的三个取值在「另」的两格必然并列，它最多是「分不出」——照读法办，没有另外处理。"]
    if rep["crosscheck"]:
        cx = rep["crosscheck"]
        worst = max(abs(a - b) for u in cx.values() for a, b in u.values())
        L.append("- 对实验 8：第 5 代和上一代两组从第一个决定日拿到价格最后一天（含 11-30）的夏普，这里重算是 "
                 + "；".join(f"{UNI_NAME[u]} {R.num(cx[u]['gen5'][0])} / {R.num(cx[u]['gen4'][0])}" for u in cx)
                 + f"，和 `research/2026-12-13-evolve-replay.json` 里存的最多差 {worst:.6f}——是同一批收益。")
    L += ["- 读法里要我自己定的地方，都按最不容易得出结论的那边定："
          "① 「低 ≥0.05」用没有四舍五入的中位数比（表里给三位小数，方便对）；"
          "② 「最差」要比同一旋钮其余每个取值都严格低，和任何一个打平就不算（「最好」同理）；"
          "③ 只有两个取值的旋钮，「次差的」就是另一个取值，所以一个「该避开」必然带出另一个「可取」，算一件事；"
          "④ 中位数照读法对「取这个值的所有组」取，另一批标的里重复的组不去重（去不去重，另外五个旋钮的中位数都一样）。",
          "- 这里没有一笔一笔的成交，只有逐日收益，`hero/robust.py` 用不上；各年份见下面第 2 条。", "",
          "## 读法（`notes/experiments.md` 12-13 晚那一行，原样）", "", "> " + rep["reading"], "",
          "## 四格表：每个取值的夏普中位数", "",
          f"▼ = 这个取值在这一格里是本旋钮最差的，后面的数是比次差的低多少；▲ = 最好的，后面是比次好的高多少；加粗 = 差 ≥{MARGIN}；没有记号 = 居中或并列。"
          "「该避开」要四格都是加粗的 ▼，「可取」要四格都是加粗的 ▲。", ""]
    L += cell_table(K)
    L += ["", "## 只描述（下面几条都不设线、不下判定）", "", "### 1. 两两配对", "",
          "同一旋钮的两个取值 A、B，其余五个旋钮完全相同的两组配成一对，看这一格里谁的夏普高。格子里是「A 赢的比例（A 赢 / B 赢，平几对）」，平的不进分母。", "",
          "| 旋钮 | A 对 B | 对数 | " + " | ".join(CELL_NAME[c] for c in CELL_KEYS) + " |", "|---|---|---|" + "---|" * len(CELL_KEYS)]
    for k in KNOBS:
        for row in rep["pairs"][k]:
            cs = [f"{R.share(row['cells'][c]['share'])}（{row['cells'][c]['a']} / {row['cells'][c]['b']}，平 {row['cells'][c]['ties']}）" for c in CELL_KEYS]
            L.append(f"| {KNOB_NAME[k]} | {vtext(k, row['a'])} 对 {vtext(k, row['b'])} | {row['n']} | " + " | ".join(cs) + " |")
    t3 = next((r for r in rep["pairs"]["group_cap"] if {r["a"], r["b"]} == {"0", "3"}), None)
    L += ["", "配对之间不是独立的：同一个取值的一百多组大部分时间拿着差不多的票，赢就一起赢。"
          + (f"同组上限「不限 对 3」在主账户股票池上平的 {t3['cells']['main_1']['ties']} 对，是只拿 3 只的那些组：最多 3 只的时候「同组最多 3 只」不可能起作用。"
             if t3 and t3["cells"]["main_1"]["ties"] else ""), "",
          "### 2. 各年份", "",
          "每组每年的复利收益，对取这个值的所有组取中位数。"]
    for u in ("main", "alt"):
        Y = rep["years"][u]
        ys = sorted(Y["all"])
        L += ["", f"{UNI_NAME[u]}（{ys[0]} 从 {C[u + '_1']['first']} 起，{ys[-1]} 到 {C[u + '_2']['last']}）：", "",
              "| 旋钮 | 取值 | " + " | ".join(ys) + " |", "|---|---|" + "---|" * len(ys)]
        for k in KNOBS:
            for v, row in Y[k].items():
                L.append(f"| {KNOB_NAME[k]} | {vtext(k, v)} | " + " | ".join(R.pct(row[y]) for y in ys) + " |")
        L.append(f"| 全部 {P['sets']} 组 | | " + " | ".join(R.pct(Y["all"][y]) for y in ys) + " |")
    L += ["", f"### 3. 成本乘 3（每单位换手 {P['cost_3x']:.2%}，灵敏度）", "",
          f"重建逐日收益时把 `backtest.COST` 临时改成 {P['cost_3x']}，算完改回。格子里是 3 倍成本下的中位数，括号里是比 1 倍成本时变了多少；"
          "最后一列是这个取值的年换手中位数（倍，主账户股票池 / 另一批），从两遍收益的差直接算出来的（差 = 多付的成本 = 换手 × 0.10%）。", "",
          "| 旋钮 | 取值 | " + " | ".join(CELL_NAME[c] for c in CELL_KEYS) + " | 3 倍成本下的判定 | 1 倍时的判定 | 年换手（主 / 另） |",
          "|---|---|" + "---|" * len(CELL_KEYS) + "---|---|---|"]
    for k in KNOBS:
        for v, st in X["knobs"][k]["values"].items():
            one = K[k]["values"][v]
            cs = []
            for c in CELL_KEYS:
                t = f"{n3(st['median'][c])}（{st['median'][c] - one['median'][c]:+.3f}）"
                mark = "▼" if st["low"][c] is not None else "▲" if st["high"][c] is not None else ""
                t = f"{t} {mark}" if mark else t
                cs.append(f"**{t}**" if st["low_ok"][c] or st["high_ok"][c] else t)
            tn = X["turnover"][k][v]
            L.append(f"| {KNOB_NAME[k]} | {vtext(k, v)} | " + " | ".join(cs) + f" | {st['label']} | {one['label']} | {tn['main']:.1f} / {tn['alt']:.1f} |")
    L += ["", f"全部 {P['sets']} 组的年换手中位数：主账户股票池 {X['turnover_all']['main']:.1f} 倍、另一批 {X['turnover_all']['alt']:.1f} 倍；"
          "3 倍成本下四格的夏普中位数 " + " / ".join(R.num(X["median_all"][c]) for c in CELL_KEYS)
          + "（1 倍时 " + " / ".join(R.num(C[c]["median_all"]) for c in CELL_KEYS) + "）。"
          + ("判定一个都没变。" if same else "判定变了的：" + "、".join(f"{kv(k, v)}（{a} → {b}）" for k, v, a, b in X["changed"]) + "。"),
          "", "### 4. 第 5 代和上一代在四格里排第几", "",
          f"{P['sets']} 组里按夏普排，第 1 是最高；格子里是「夏普（第几名）」。「整段」= {C['main_1']['first']} 到 {C['main_2']['last']}。", "",
          "| 组 | " + " | ".join(CELL_NAME[c] for c in CELL_KEYS) + " | 主·整段 | 另·整段 |", "|---|" + "---|" * (len(CELL_KEYS) + 2)]
    for name, g in (("第 5 代", g5), ("上一代", g4)):
        if g:
            L.append(f"| {name}（{g['set']}） | " + " | ".join(f"{R.num(g['cells'][c]['sharpe'])}（第 {g['cells'][c]['rank']}）" for c in CELL_KEYS)
                     + " | " + " | ".join(f"{R.num(g['whole'][u]['sharpe'])}（第 {g['whole'][u]['rank']}）" for u in ("main", "alt")) + " |")
    L += ["", "另一批标的里每组重复三遍（同组上限不起作用），名次是三个三个并列的。这两组都是事后才知道的，排得靠前靠后不是证据"
          "（第 5 代是 12-12 用最近三年选出来的，和后半段重叠）。", "",
          "### 5. 和 11-02 那张按旋钮的表并排", "",
          "`research/2026-11-02-momentum-fixes.md`「每个旋钮单独看」那张表（数是从那一页抄的，没有重算）量的是 exit_buffer、exit_confirm、rank_buffer 三个；"
          "这次的六个旋钮里它只盖到**排名缓冲**一个（它的取值 2 不在进化的格子里）：", "",
          "| 排名缓冲 | 11-02：3 年分数（实盘时点） | 11-02：全期分数（实盘时点） | 11-02：3 年分数（回测时点） | 11-02：年换手 | 这里：四格夏普中位数（" + " / ".join(CELL_NAME[c] for c in CELL_KEYS) + "） | 这里：年换手中位数（主 / 另） |",
          "|---|---|---|---|---|---|---|"]
    rb = K["rank_buffer"]["values"]
    for v, (a, b, t, d) in rep["fixes"]["knob"]["rank_buffer"].items():
        here = " / ".join(n3(rb[v]["median"][c]) for c in CELL_KEYS) if v in rb else "—（不在格子里）"
        tn = f"{X['turnover']['rank_buffer'][v]['main']:.1f} / {X['turnover']['rank_buffer'][v]['alt']:.1f}" if v in rb else "—"
        L.append(f"| {v} | {a:.2f} | {b:.2f} | {d:.2f} | {t:.1f} 倍 | {here} | {tn} |")
    if "0" in rb and "4" in rb:
        up = [c for c in CELL_KEYS if rb["4"]["median"][c] > rb["0"]["median"][c]]
        gaps = " / ".join(f"{rb['4']['median'][c] - rb['0']['median'][c]:+.3f}" for c in CELL_KEYS)
        pr = next(r for r in rep["pairs"]["rank_buffer"] if {r["a"], r["b"]} == {"0", "4"})
        win4 = " / ".join(R.share(1 - pr["cells"][c]["share"] if pr["a"] == "0" else pr["cells"][c]["share"])
                          if pr["cells"][c]["share"] is not None else "—" for c in CELL_KEYS)
        agree = ("方向一致" if len(up) == len(CELL_KEYS) else "方向相反" if not up else
                 "只在 " + "、".join(CELL_NAME[c] for c in up) + " 一致，其余相反")
        L += ["", f"那张表里缓冲 4 每一列都比 0 高（0.90 对 0.72、0.94 对 0.90、回测时点 1.23 对 0.68），换手从 30.2 倍降到 13.4 倍。"
              f"这里缓冲 4 减缓冲 0 的中位数差是 {gaps}（{' / '.join(CELL_NAME[c] for c in CELL_KEYS)}），{len(up)}/{len(CELL_KEYS)} 格是 4 高；"
              f"配对里缓冲 4 赢的比例 {win4}。**{agree}**；按读法这个旋钮是「{'、'.join([AVOID + ' ' + v for v in K['rank_buffer']['avoid']] + [PREFER + ' ' + v for v in K['rank_buffer']['prefer']]) or UNCLEAR}」。"
              + "换手：那一页 30.2 → 13.4 倍；这里 " + "、".join(
                  f"{X['turnover']['rank_buffer']['0'][u]:.1f} → {X['turnover']['rank_buffer']['4'][u]:.1f} 倍（{UNI_NAME[u]}）" for u in ("main", "alt"))
              + ("，都是缓冲 4 低。" if all(X["turnover"]["rank_buffer"]["4"][u] < X["turnover"]["rank_buffer"]["0"][u] for u in ("main", "alt")) else "，方向不都一样。")
              + "（这里的年换手 = 一年里买卖合计占净值的倍数；那一页的算法没有去对，可能不是同一个口径。）",
              "两边量的不是同一个东西：那张表是 63 / 50 / 前 8 一组规则上，对 exit_buffer、exit_confirm 取平均，分数是训练 / 验证两段夏普里低的，"
              "带实盘的「偏离 25% 内不动」，只有主账户股票池、最近 3 年（2024-09 起，和这里的后半段重叠）或 2019-10 起全期；"
              "这里是 162 组的中位数、收盘口径、两批标的、两段各四五年。"]
    cap = K["group_cap"]["values"]
    fc = rep["fixes"]["cap"]
    L += ["", "同组上限不在那张表里，在同一页的第三节（一组规则只改上限，实盘时点；3 年分数 / 全期分数）："
          + "、".join(f"{vtext('group_cap', v)} {fc[v][0]:.2f} / {fc[v][1]:.2f}" for v in fc if v in cap)
          + f"（它还试了 4：{fc['4'][0]:.2f} / {fc['4'][1]:.2f}）。这里主账户股票池两格的中位数："
          + "、".join(f"{vtext('group_cap', v)} {n3(cap[v]['median']['main_1'])} / {n3(cap[v]['median']['main_2'])}" for v in cap) + "。"]
    best = {c: [v for v in cap if cap[v]["high"][c] is not None] for c in ("main_1", "main_2")}
    L += ["那一页上限 2 两个分数都最高；这里" + "，".join(
        f"{CELL_NAME[c]} 最高的是「{vtext('group_cap', best[c][0])}」" if best[c] else f"{CELL_NAME[c]} 并列" for c in ("main_1", "main_2"))
        + "（另一批标的上三个取值没有差别）。",
        "动量回看、趋势线、持仓数、RSI 对不对持仓算四个旋钮，那一页没有按旋钮的表，没得并排。", "",
        "## 不足", "",
        "- **两批标的都是今天的名单**：主账户股票池是今天在用的 20 只，另一批是 `prices.json` 里 2015 年起就有的大公司按字母取的 19 只加 SPY。"
        "两批都是事后看还在、还大的名字（幸存者偏差，股票池本身也是挑过的），动量在这种名单上天然好看；「换一批标的」不等于「换一个世界」。",
        "- **一种策略、一段历史**：只有趋势过滤的截面动量，2018–2026，大型科技一路领涨。某个取值在这段里好，可能只是它更贴这一件事。",
        f"- **前后两半只是两个时期**，不是很多次独立的检验。「四格都一样」听着像四次，其实是两个时期 × 两批相关的标的（SPY 两边都有，另一批里也有不少科技和半导体）。",
        f"- **中位数底下的组不是独立样本**：同一个取值的 108 / 162 组大部分时间拿着差不多的票，它们的夏普是一起动的；配对比例里的「对数」同理，不能当成一百多次独立的输赢。",
        "- **0.05 的线相对噪声很小**：四五年一段的夏普，自己的抽样误差按常用的近似大约是 ±0.5；同一批票上两个取值之差的误差会小得多，但这里没有量。"
        "所以「该避开 / 可取」过线只说明方向在四格里一致，不说明差别有多可靠；没过线也不说明没有差别。",
        f"- **{P['sets']} 组不是引擎搜的 648 组**：没有宏观四只的历史，`macro_scale` 0.5 的一半没测。",
        "- **价格是 Yahoo 的调整价，不是券商那一份**（引擎每周六取的是券商 `adjustment=all` 的日线）；分红调整两家会有小差别，没有对过。口径核对见 `research/2026-12-13-evolve-persist.md`「价格口径」。",
        "- **同组上限只有主账户股票池两格能看**：另一批标的里它不起作用，所以这个旋钮按读法永远过不了线；主账户那两格里它怎么样，看四格表和配对，自己不成判定。",
        "- **一次只看一个旋钮**：中位数把其余五个旋钮揉在一起。一个取值可能只在和某个别的取值搭配时才差（比如 RSI 对持仓也算 + 缓冲 0），这里看不出来；第 5 代是一组具体的搭配，不是六个中位数的和。",
        "- **夏普是收盘口径、从头连续跑的**：实盘在开盘后换仓、带「偏离 25% 内不动」，这里都没有（11-02 那一页量过成交时点，差 0.1 左右）。成本按每单位换手 0.05%，3 倍那一列只是灵敏度。",
        "- **判定对成本的假设敏感**：" + ("3 倍成本下十六个取值的判定都没变。" if same else
            "按 0.05% 算和按 0.15% 算，判定不一样的有 " + "、".join(f"{kv(k, v)}（{a} → {b}）" for k, v, a, b in X["changed"])
            + "。") + "0.05% 本身是引擎里估的数，实盘正股的滑点这一页没有量；换手高的取值（见第 3 条最后一列）吃亏多少，全看这个数。",
        f"- 两半不一样长（{C['main_1']['days']:,} 天对 {C['main_2']['days']:,} 天），各算各的夏普，没有加权。"
        f"主账户股票池上也有重复：只拿 3 只的时候「同组最多 3 只」和「不限」是同一条收益，{P['sets']} 组里不同的是 {rep['universes']['main']['distinct_series']} 组。",
        "- **线是看过一部分结果的人写的**（见上面「照实写一条」）；「低 ≥0.05」这个幅度也是跑之前当晚才加的。",
        "- 总仓位（`gross_exposure` 0.8）、RSI 上限 80、单只上限 20% 都固定，没有当旋钮；持仓数 3 的时候单只上限 20% 会把总仓位压到 60%（夏普不受仓位大小影响，年份收益受影响）。", "",
        "## 重算", "",
        "`python3 -m hero.research_evolve_knobs`（四核约三分钟：两批标的各跑两遍 324 组）；`--check` 重算后和本页的 json、md 比对；"
        "`--selftest` 用造的数验四格的切法（每格第一天、最后一天，最后一个价格日不进）、按取值分组的组数、判定的线（0.05、并列）、配对只差一个旋钮、成本补丁进了子进程。", ""]
    return "\n".join(L)


def compute(procs: int) -> tuple[dict, str, str]:
    dates, prices = R.load_prices()
    missing = [s for s in R.UNIVERSE if s not in prices]
    if missing:
        raise SystemExit(f"prices.json 里缺：{missing}")
    rep = build(dates, prices, R.UNIVERSE, R.combos(), procs)
    return rep, json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n", report(rep)


# ---- selftest ----
def weekdays(first: str, last: str) -> list[str]:
    out, d = [], date.fromisoformat(first)
    while d.isoformat() <= last:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def selftest() -> int:
    fails = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + note if note and not cond else ''}")
        if not cond:
            fails.append(name)

    def raises(fn) -> bool:
        try:
            fn()
        except ValueError:
            return True
        return False

    grid = R.combos()
    counts = {k: sorted(len(v) for v in members(grid, k).values()) for k in KNOBS}
    ok("a. 324 sets; every value of a three-valued knob has 108 of them, of a two-valued knob 162; the six knobs are the "
       "engine's grid without macro_scale; generations 5 and 4 are in the grid; 3x cost is 3 x backtest.COST",
       len(grid) == 324 and set(KNOBS) == set(R.GRID) - {"macro_scale"}
       and all(counts[k] == ([108] * 3 if len(R.GRID[k]) == 3 else [162] * 2) for k in KNOBS)
       and all(sorted(i for idx in members(grid, k).values() for i in idx) == list(range(324)) for k in KNOBS)
       and GEN5 in grid and GEN4 in grid and abs(COST3 - 3 * backtest.COST) < 1e-15, str(counts))

    # cells, on a made-up calendar of weekdays (same first decision day and the same boundary days as the real one)
    dates = weekdays("2015-01-02", "2026-11-30")
    n, W = len(dates), R.WARMUP
    b0 = R.decision_days(dates)[0]
    hv = halves(dates, b0)
    fake = [float(g) for g in range(W, n - 1)]          # fake[g - W] = g: a return that carries its own index
    h1, h2 = R.cut(fake, *hv["1"]), R.cut(fake, *hv["2"])
    day = lambda x: dates[int(x) + 1]                   # noqa: E731  the day return g is realized on
    ok("b. first half: the first return is realized on the trading day after the first decision day (2018-01-05), "
       "the last on 2021-12-31",
       dates[b0] == "2018-01-05" and day(h1[0]) == "2018-01-08" and h1[0] == b0 and day(h1[-1]) == "2021-12-31",
       f"{dates[b0]} {day(h1[0])} {day(h1[-1])}")
    ok("b. second half: realized 2022-01-03 .. 2026-11-27; the halves are back to back; the return into the last price "
       "day (2026-11-30) is in neither",
       day(h2[0]) == "2022-01-03" and day(h2[-1]) == "2026-11-27" and h2[0] == h1[-1] + 1
       and len(h1) + len(h2) == n - 2 - b0 and fake[-1] == n - 2 and day(fake[-1]) == "2026-11-30"
       and fake[-1] not in h1 + h2 and h2[-1] == n - 3, f"{day(h2[0])} {day(h2[-1])}")
    ok("b. halves() refuses a trading day that falls between the halves, an end past the data, and an empty half",
       raises(lambda: halves(dates, b0, "2021-12-30", "2022-01-03")) and raises(lambda: halves(dates, b0, last="2026-12-01"))
       and raises(lambda: halves(dates, b0, "2018-01-05", "2018-01-08")) and halves(dates, b0, "2022-01-01", "2022-01-02") == hv)

    # the rule
    c4 = ["p", "q", "r", "s"]
    flat = lambda x: {c: x for c in c4}                 # noqa: E731
    j = judge({"a": flat(0.10), "b": flat(0.15), "c": flat(0.40)}, c4)
    ok("c. worst in all four cells by exactly 0.05 -> avoid; best in all four by more -> preferable; the middle one neither",
       j["a"]["label"] == AVOID and j["c"]["label"] == PREFER and j["b"]["label"] == UNCLEAR
       and abs(j["a"]["shortfall"] - 0.05) < 1e-9 and abs(j["c"]["lead"] - 0.25) < 1e-9
       and j["a"]["worst_cells"] == 4 and j["b"]["worst_cells"] == 0 and j["b"]["best_cells"] == 0)
    near = {"a": {**flat(0.10), "s": 0.1001}, "b": flat(0.15), "c": flat(0.40)}
    j = judge(near, c4)
    ok("c. the margin: one cell short of 0.05 (0.0499) and the value is not 'avoid', though it is still the worst everywhere",
       j["a"]["label"] == UNCLEAR and j["a"]["worst_cells"] == 4 and j["a"]["low_ok"] == {"p": True, "q": True, "r": True, "s": False}
       and j["c"]["label"] == PREFER)
    j = judge({"a": {**flat(0.10), "q": 0.30}, "b": flat(0.20), "c": flat(0.40)}, c4)
    ok("c. worst in three cells only -> neither; next-best is measured against the runner-up of that cell",
       j["a"]["label"] == UNCLEAR and j["a"]["worst_cells"] == 3 and j["b"]["worst_cells"] == 1
       and abs(j["c"]["high"]["q"] - 0.10) < 1e-9 and abs(j["c"]["high"]["p"] - 0.20) < 1e-9)
    j = judge({"a": {**flat(0.10), "r": 0.20}, "b": flat(0.20), "c": flat(0.40)}, c4)
    tie = judge({"a": flat(0.3), "b": flat(0.3), "c": flat(0.3)}, c4)
    ok("c. ties: equal to another value in one cell -> not the worst there, so not 'avoid'; all equal -> nobody is worst or best",
       j["a"]["label"] == UNCLEAR and j["a"]["low"]["r"] is None and j["b"]["low"]["r"] is None and j["a"]["worst_cells"] == 3
       and all(t["label"] == UNCLEAR and t["worst_cells"] == 0 and t["best_cells"] == 0 for t in tie.values()))
    two = judge({"x": flat(0.5), "y": flat(0.7)}, c4)
    half_tie = judge({"x": {**flat(0.5), "r": 0.7, "s": 0.7}, "y": flat(0.7)}, c4)
    ok("c. a two-valued knob: 'avoid' for one is 'preferable' for the other; two tied cells (group_cap on the second "
       "universe) make both 'cannot tell'; a single value is never judged",
       two["x"]["label"] == AVOID and two["y"]["label"] == PREFER
       and half_tie["x"]["label"] == UNCLEAR and half_tie["y"]["label"] == UNCLEAR and half_tie["x"]["worst_cells"] == 2
       and judge({"x": flat(0.5)}, c4)["x"]["label"] == UNCLEAR)

    # grouping, pairing and the verdict on constructed Sharpe ratios: only rank_buffer and top_n matter
    def made(c: dict, cell: str) -> float:
        x = 0.30 if c["rank_buffer"] == 4 else 0.0                              # buffer 4 better by 0.30 everywhere
        x += {3: 0.0, 5: 0.06, 8: 0.20}[c["top_n"]]                             # top 3 worst by 0.06, top 8 best by 0.14 ..
        if cell == "alt_2" and c["top_n"] == 3:
            x += 0.02                                                           # .. but top 3 only 0.04 below top 5 in one cell
        return x + 0.001 * c["group_cap"] * (cell.startswith("main"))           # group_cap: tiny on main, nothing on alt

    sh = {c: [made(s, c) for s in grid] for c in CELL_KEYS}
    kt = knob_table(grid, sh, CELL_KEYS)
    vd = verdict(kt, GEN5, GEN4)
    lab = {k: {v: s["label"] for v, s in kt[k]["values"].items()} for k in KNOBS}
    ok("d. medians by value on constructed Sharpe ratios: counts 108 / 162, the labels follow the rule, group_cap ties on "
       "the second universe and cannot be judged, a 0.04 gap in one cell keeps top 3 out of 'avoid'",
       all(s["n"] == (108 if len(kt[k]["values"]) == 3 else 162) for k in KNOBS for s in kt[k]["values"].values())
       and lab["rank_buffer"] == {"0": AVOID, "4": PREFER} and lab["top_n"] == {"3": UNCLEAR, "5": UNCLEAR, "8": PREFER}
       and kt["top_n"]["values"]["3"]["worst_cells"] == 4 and kt["top_n"]["values"]["3"]["low_ok"]["alt_2"] is False
       and set(lab["group_cap"].values()) == {UNCLEAR} and kt["group_cap"]["values"]["0"]["worst_cells"] == 2
       and kt["group_cap"]["values"]["0"]["low"]["alt_1"] is None
       and set(lab["momentum_lookback"].values()) | set(lab["trend_sma"].values()) | set(lab["rsi_applies_to_holdings"].values()) == {UNCLEAR}
       and abs(kt["rank_buffer"]["values"]["0"]["median"]["main_1"] - 0.062) < 1e-9, str(lab))
    ok("d. the verdict: generation 5 (rank_buffer 0, top 5) has one value to avoid and misses the two preferable ones; "
       "generation 4 (rank_buffer 4) has none to avoid; not all six are 'cannot tell'",
       vd["gen5_avoid"] == [["rank_buffer", "0", kt["rank_buffer"]["values"]["0"]["shortfall"]]]
       and vd["gen5_first"] == ["rank_buffer", "0"] and abs(vd["gen5_avoid"][0][2] - 0.30) < 1e-9
       and vd["gen5_missing_prefer"] == [["top_n", "8"], ["rank_buffer", "4"]] and vd["gen5_prefer"] == []
       and vd["gen4_avoid"] == [] and [x[:2] for x in vd["gen4_prefer"]] == [["rank_buffer", "4"]] and not vd["all_unclear"])
    two_bad = {k: {"values": {str(v): {"label": UNCLEAR, "shortfall": None, "lead": None} for v in R.GRID[k]},
                   "avoid": [], "prefer": []} for k in KNOBS}
    for k, v, s in (("trend_sma", "200", 0.07), ("rank_buffer", "0", 0.11)):
        two_bad[k]["values"][v] = {"label": AVOID, "shortfall": s, "lead": None}
        two_bad[k]["avoid"] = [v]
    none = verdict({k: {"values": {}, "avoid": [], "prefer": []} for k in KNOBS}, GEN5, GEN4)
    ok("d. two values to avoid in generation 5: the one with the larger average shortfall goes first; nothing labelled -> "
       "all six 'cannot tell'",
       verdict(two_bad, GEN5, GEN4)["gen5_first"] == ["rank_buffer", "0"] and len(verdict(two_bad, GEN5, GEN4)["gen5_avoid"]) == 2
       and none["all_unclear"] and none["gen5_avoid"] == [] and none["gen5_first"] is None)

    pr = {k: pairings(grid, k) for k in KNOBS}
    one_knob = all(sum(grid[i][x] != grid[j][x] for x in grid[i]) == 1 and grid[i][k] == a and grid[j][k] == b
                   for k in KNOBS for a, b, ps in pr[k] for i, j in ps)
    ok("e. pairs: the two sets of a pair differ in that knob and nothing else; 108 pairs per two values of a three-valued "
       "knob (three such), 162 for a two-valued knob; no set is used twice in one comparison",
       one_knob and all([len(ps) for _, _, ps in pr[k]] == ([108] * 3 if len(R.GRID[k]) == 3 else [162]) for k in KNOBS)
       and all(len({i for i, _ in ps}) == len(ps) == len({j for _, j in ps}) for k in KNOBS for _, _, ps in pr[k]))
    ps_ = pair_stats(grid, sh, CELL_KEYS)
    rb, cap = ps_["rank_buffer"][0], ps_["group_cap"][0]
    ok("e. pair shares: buffer 0 never beats buffer 4; ties leave the denominator (group_cap on the second universe: all "
       "ties, no share)",
       (rb["a"], rb["b"]) == ("0", "4") and all(rb["cells"][c] == {"a": 0, "b": 162, "ties": 0, "share": 0.0} for c in CELL_KEYS)
       and cap["cells"]["alt_1"] == {"a": 0, "b": 0, "ties": 108, "share": None} and cap["cells"]["main_1"]["share"] == 0.0
       and ps_["trend_sma"][0]["cells"]["main_2"]["ties"] == 108)
    ym = year_medians(grid, [{"2018": 0.1 * c["top_n"], "2019": -0.01} for c in grid])
    ok("f. year medians by value; rank = 1 + the number of sets strictly above",
       abs(ym["top_n"]["8"]["2018"] - 0.8) < 1e-12 and abs(ym["all"]["2018"] - 0.5) < 1e-12 and ym["rank_buffer"]["0"]["2019"] == -0.01
       and place([0.5, 0.9, 0.9, 0.1], 0) == {"sharpe": 0.5, "rank": 3, "beats": 1, "of": 4}
       and place([0.5, 0.9, 0.9, 0.1], 1)["rank"] == 1)

    # the cost patch, on made-up prices
    sd, sp = R.synth()
    small = [c for c in grid if c["momentum_lookback"] in (63, 126) and c["trend_sma"] == 200 and c["top_n"] == 5 and c["group_cap"] in (0, 2)]
    syms = [R.REGIME, "S01", "S02", "S03"]
    base = backtest.COST
    s1 = all_series(syms, sd, sp, small, 2)
    with cost(COST3):
        inside = backtest.COST
        s3, s3_serial = all_series(syms, sd, sp, small, 2), all_series(syms, sd, sp, small, 1)
    try:
        with cost(9.0):
            raise KeyError
    except KeyError:
        pass
    ok("g. 3x cost: the patch reaches the forked workers (same numbers as one process), every day's return is the 1x "
       "return or lower, and backtest.COST is restored afterwards, also after an error",
       inside == COST3 and backtest.COST == base and s3 == s3_serial and s3 != s1 and s1 == all_series(syms, sd, sp, small, 1)
       and all(y <= x + 1e-15 for a, b in zip(s1, s3) for x, y in zip(a, b))
       and all(len(a) == len(sd) - 1 - W for a in s1))

    # end to end on made-up prices, a small grid, one process and two; then the last price day changed
    sb0 = R.decision_days(sd)[0]
    mid = (sb0 + len(sd) - 2) // 2
    kw = {"first_end": sd[mid], "second_start": sd[mid + 1], "last": sd[-2], "replay": None}
    t0 = time.monotonic()
    r1 = build(sd, sp, syms, small, 1, **kw)
    r2 = build(sd, sp, syms, small, 2, **kw)
    bent = {s: xs[:-1] + [xs[-1] * 3] for s, xs in sp.items()}
    r3 = build(sd, bent, syms, small, 2, **kw)
    same = all(r1[k] == r3[k] for k in ("knobs", "verdict", "pairs", "years", "cost3", "ranks", "cells"))
    ok("h. end to end twice (1 process, 2 processes): identical; the page renders with the disclosure and the reading in "
       "it; the cells meet at the split and stop one day before the last price",
       r1 == r2 and json.loads(json.dumps(r1)) == r1 and DISCLOSURE in report(r1) and READING in report(r1)
       and r1["cells"]["main_1"]["first"] == sd[sb0 + 1] and r1["cells"]["main_1"]["last"] == sd[mid]
       and r1["cells"]["alt_2"]["first"] == sd[mid + 1] and r1["cells"]["alt_2"]["last"] == sd[-2]
       and r1["prices"]["unused_days"] == 1 and r1["params"]["sets"] == len(small) == 16
       and r1["ranks"]["gen5"] is not None and r1["ranks"]["gen4"] is None
       and r1["universes"]["alt"]["symbols"] == ["S04", "S05", "S06", "S07", R.REGIME], f"{time.monotonic() - t0:.1f}s")
    ok("h. the last price day is excluded: tripling every symbol's last price changes the digest and nothing else",
       same and r1["prices"]["digest"] != r3["prices"]["digest"])
    ok("i. --check's comparison sees a changed number and a changed label",
       R.diff_leaves(r1, r2) == [] and len(R.diff_leaves({"a": [1.0, "x"]}, {"a": [1.1, "y"]})) == 2)
    if FIXES.exists() and NOTES.exists():
        ft, nt = FIXES.read_text(), NOTES.read_text()
        ok("j. the numbers quoted from the 11-02 page are on that page; the reading and what follows from it are in "
           "notes/experiments.md word for word",
           all(x in ft for x in FIXES_LINES) and "每个旋钮单独看" in ft and READING in nt and NEXT in nt
           and FIXES_KNOB["rank_buffer"]["4"] == [0.90, 0.94, 13.4, 1.23] and FIXES_CAP["2"] == [1.20, 1.14, 29.7])

    print("selftest:", "OK" if not fails else f"{len(fails)} FAILED")
    return 1 if fails else 0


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
        bad = R.diff_leaves(old, rep)
        if old.get("prices", {}).get("digest") != rep["prices"]["digest"]:
            print("注：prices.json 在这段日期里的数变了（哈希不同），差异多半来自数据")
        if bad or md_path.read_text() != md:
            print(f"不一致：json 里 {len(bad)} 处" + ("" if md_path.read_text() == md else "，md 也不同"))
            for x in bad[:20]:
                print("  " + x)
            return 1
        print(f"OK（{took:.0f} 秒，{procs} 个进程）")
        return 0
    PATH.write_text(text)
    md_path.write_text(md)
    for k in KNOBS:
        print(knob_line(k, rep["knobs"][k]))
    v = rep["verdict"]
    print("第 5 代里该避开的：" + ("、".join(f"{kv(k, x)}（平均差 {s:.3f}）" for k, x, s in v["gen5_avoid"]) or "没有")
          + (f"；先换 {kv(*v['gen5_first'])}" if len(v["gen5_avoid"]) > 1 else "")
          + f"；六个旋钮全分不出：{'是' if v['all_unclear'] else '不是'}；3 倍成本下判定变了 {len(rep['cost3']['changed'])} 个")
    print(f"wrote {PATH.relative_to(R.ROOT)} and {md_path.relative_to(R.ROOT)}（{took:.0f} 秒，{procs} 个进程）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
