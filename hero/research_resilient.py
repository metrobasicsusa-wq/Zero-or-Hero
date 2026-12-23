"""On days when SPY falls 1% or more, are the stocks that held up best stronger afterwards than the average stock
in the index at that time? (daily experiment 18, 12-22 evening; notes/experiments.md, 待做 29)

Lists and prices are experiment 15's (hero/research_pit_pool.py: the S&P 500 members of each day that have a Yahoo
price, one share class per company); nothing is fetched. Index t is on the calendar of `World.dates`.

  A (one day)    every day t from 2018-01-02 with SPY down 1% or more. Pool: the members of day t with real closes on
                 t-1, t, t+1 and a price at t-21. Resilient = the best tenth by the return of day t. Momentum = the
                 best tenth by adj[t] / adj[t-21] - 1. Buy the close of t+1, hold 20 trading days (5: reported only).
  B (one month)  every first trading day m of a month. D = the days in m-21 .. m-1 with SPY down 1% or more; fewer
                 than 2: the month is skipped. Pool: the members of day m with a real close on m+1, a price at m-22
                 and real closes on u-1 and u for every u in D. Resilient = the best tenth by the sum of the returns
                 of the days in D. Momentum = the best tenth by adj[m-1] / adj[m-22] - 1. Buy the close of m+1, sell
                 the close of the second trading day of the next month.

Difference = mean return of the group - mean return of the whole pool: one number per down day (A) or month (B). A
name whose prices end inside the window is valued at its last price. No costs. Last usable close: 2026-11-27.

The reading, fixed in notes/experiments.md before any number and applied to unrounded numbers. Four cells: A 20 days
and B, each up to 2021-12-31 and from 2022-01-01 (by t or m).
  holds       in all four cells: mean >= +0.3 points; > 0 without the best 3 samples; (A) > 0 without the best 3
              months after averaging the samples of a month into one; above the momentum group's mean; > 0 after the
              name that contributed most is taken out of the pool everywhere and the rest is ranked again.
  fails       any of the four means is negative.
  undecided   anything else.
Exploration grade, record only: no orders, no config, no trading code changed.

Run: python3 -m hero.research_resilient             recompute, write research/2026-12-23-resilient.{json,md}
     python3 -m hero.research_resilient --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_resilient --selftest  checks on made-up data
"""

from __future__ import annotations

import bisect
import hashlib
import json
import random
import statistics
import sys
import time
from datetime import date, timedelta
from itertools import accumulate

from hero import research_pit_pool as P
from hero import robust
from hero.research_evolve_persist import ROOT, rounded

PATH = ROOT / "research" / "2026-12-23-resilient.json"
FIRST, LAST = "2018-01-02", "2026-11-27"        # the stock cache ends on LAST
SPLIT = "2021-12-31"                            # last day of the first half
DROP = -0.01                                    # a down day: SPY close to close, unrounded
HOLD, SHORT = 20, 5
BACK = 21                                       # momentum look-back, and B's window
MIN_DOWN = 2                                    # B: down days a window needs
LINE = 0.003                                    # +0.3 points
BEST = 3
VOL_DAYS, VOL_X = 63, 3                         # "loud": volume >= 3 x the median of the previous 63 days with volume
BETA_DAYS, BETA_MIN = 252, 126
EXTRA = 0.0005                                  # robust: 0.05% more on each side
CELLS = (("a1", "a", 1), ("a2", "a", 2), ("b1", "b", 1), ("b2", "b", 2))
CELL_NAME = {"a1": "单日·2018–2021", "a2": "单日·2022–2026", "b1": "一个月·2018–2021", "b2": "一个月·2022–2026"}
HOLDS, FAILS, UNDECIDED = "成立", "不成立", "分不出来"

mean = statistics.fmean


# ---- samples ----
def down_days(w) -> list[bool]:
    spy = w.prices["SPY"]
    return [False] + [spy[i] / spy[i - 1] - 1 <= DROP for i in range(1, w.n)]


def loud(sr, u: int) -> bool:
    """Volume on day u >= VOL_X x the median of the previous VOL_DAYS days that had volume (fewer if fewer exist)."""
    past, i = [], u - 1
    while i >= sr.first and len(past) < VOL_DAYS:
        if sr.vol[i]:
            past.append(sr.vol[i])
        i -= 1
    return bool(past) and bool(sr.vol[u]) and sr.vol[u] >= VOL_X * statistics.median(past)


def make_sample(w, t: int, down: list[int], known: int, buy: int, sell: int) -> dict:
    """Candidates of day t, scored on the days in `down` with nothing later than day `known`; bought at `buy`, sold
    at `sell`. rows: name -> {score, mom, ret, short, loud, ended}."""
    rows = {}
    for y in w.day(t)["cands"]:
        sr = w.series(y)
        if known < BACK or sr.adj[known - BACK] is None or sr.close[buy] is None:
            continue
        if any(sr.close[u] is None or sr.close[u - 1] is None for u in down):
            continue
        rows[y] = {"score": sum(sr.adj[u] / sr.adj[u - 1] - 1 for u in down),
                   "mom": sr.adj[known] / sr.adj[known - BACK] - 1,
                   "ret": sr.adj[min(sr.last, sell)] / sr.adj[buy] - 1,
                   "short": sr.adj[min(sr.last, buy + SHORT)] / sr.adj[buy] - 1,
                   "loud": any(loud(sr, u) for u in down), "ended": sr.last < sell}
    for drop, keep in w.same.items():           # two share classes of one company: keep one
        if drop in rows and keep in rows:
            del rows[drop]
    spy, listed = w.prices["SPY"], w.day(t)
    return {"day": w.dates[t], "t": t, "down": down, "known": known, "buy": buy, "sell": sell, "rows": rows,
            "spy": spy[sell] / spy[buy] - 1, "no_price": len(listed["missing"]) / listed["n"]}


def samples_a(w, first: str = FIRST, last: str = LAST) -> list[dict]:
    down, end = down_days(w), w.ix[last]
    return [make_sample(w, t, [t], t, t + 1, t + 1 + HOLD)
            for t in range(bisect.bisect_left(w.dates, first), w.n) if down[t] and t + 1 + HOLD <= end]


def samples_b(w, first: str = FIRST, last: str = LAST) -> tuple[list[dict], list[str]]:
    """The samples, and the months skipped for having fewer than MIN_DOWN down days."""
    down, end = down_days(w), w.ix[last]
    starts = P.month_starts(w.dates, bisect.bisect_left(w.dates, first), w.n)
    out, skipped = [], []
    for m, nxt in zip(starts, starts[1:]):
        if nxt + 1 > end:
            break
        ds = [u for u in range(m - BACK, m) if down[u]]
        if len(ds) < MIN_DOWN:
            skipped.append(w.dates[m][:7])
        else:
            out.append(make_sample(w, m, ds, m - 1, m + 1, nxt + 1))
    return out, skipped


# ---- groups and numbers ----
def groups(s: dict, without: str | None = None, quiet: bool = False) -> dict:
    """Names of the pool, the most and the least resilient tenth and the momentum tenth; ties by name."""
    rows = s["rows"]
    pool = sorted(y for y in rows if y != without and not (quiet and rows[y]["loud"]))
    n = len(pool) // 10
    return {"pool": pool, "top": sorted(pool, key=lambda y: (-rows[y]["score"], y))[:n],
            "low": sorted(pool, key=lambda y: (rows[y]["score"], y))[:n],
            "mom": sorted(pool, key=lambda y: (-rows[y]["mom"], y))[:n]}


def diffs(samples: list[dict], group: str = "top", ret: str = "ret", **kw) -> list[tuple[str, float]]:
    """(day, group mean - pool mean), one per sample."""
    out = []
    for s in samples:
        g, rows = groups(s, **kw), s["rows"]
        out.append((s["day"], mean(rows[y][ret] for y in g[group]) - mean(rows[y][ret] for y in g["pool"])))
    return out


def without_best(xs: list[float], k: int = BEST) -> float | None:
    return mean(sorted(xs)[:-k]) if len(xs) > k else None


def by_month(pairs: list[tuple[str, float]]) -> list[float]:
    m: dict[str, list[float]] = {}
    for d, x in pairs:
        m.setdefault(d[:7], []).append(x)
    return [mean(xs) for _, xs in sorted(m.items())]


def biggest_name(samples: list[dict], ret: str = "ret", quiet: bool = False) -> tuple[str, float]:
    """The name that added most to the mean difference, and how much it added."""
    c: dict[str, float] = {}
    for s in samples:
        g, rows = groups(s, quiet=quiet), s["rows"]
        base = mean(rows[y][ret] for y in g["pool"])
        for y in g["top"]:
            c[y] = c.get(y, 0.0) + (rows[y][ret] - base) / len(g["top"])
    y = min(c, key=lambda k: (-c[k], k))
    return y, c[y] / len(samples)


def cell(samples: list[dict], kind: str, ret: str = "ret", quiet: bool = False) -> dict:
    """Every number the reading uses."""
    pairs = diffs(samples, ret=ret, quiet=quiet)
    xs = [x for _, x in pairs]
    name, part = biggest_name(samples, ret, quiet)
    months = by_month(pairs)
    return {"n": len(xs), "mean": mean(xs), "trim": without_best(xs),
            "months": len(months) if kind == "a" else None, "trim_months": without_best(months) if kind == "a" else None,
            "momentum": mean(x for _, x in diffs(samples, "mom", ret, quiet=quiet)),
            "biggest": name, "biggest_part": part,
            "without_biggest": mean(x for _, x in diffs(samples, ret=ret, without=name, quiet=quiet))}


def tests(c: dict) -> dict[str, bool]:
    out = {"mean": c["mean"] >= LINE, "trim": c["trim"] is not None and c["trim"] > 0}
    if c["months"] is not None:
        out["trim_months"] = c["trim_months"] is not None and c["trim_months"] > 0
    out["momentum"] = c["mean"] > c["momentum"]
    out["without_biggest"] = c["without_biggest"] > 0
    return out


def judge(cells: dict[str, dict]) -> str:
    if any(c["mean"] < 0 for c in cells.values()):
        return FAILS
    return HOLDS if all(all(tests(c).values()) for c in cells.values()) else UNDECIDED


# ---- reported only ----
def beta_of(w, memo: dict, y: str, t: int) -> float | None:
    """OLS slope of the name's daily returns on SPY's over the BETA_DAYS days up to t (days with two real closes)."""
    if y not in memo:
        sr, spy = w.series(y), w.prices["SPY"]
        cols = [[0.0] * w.n for _ in range(5)]
        for i in range(max(1, sr.first + 1), sr.last + 1):
            if sr.close[i] is not None and sr.close[i - 1] is not None:
                a, b = spy[i] / spy[i - 1] - 1, sr.adj[i] / sr.adj[i - 1] - 1
                for c, v in zip(cols, (1.0, a, b, a * a, a * b)):
                    c[i] = v
        memo[y] = [list(accumulate(c, initial=0.0)) for c in cols]
    lo = max(0, t + 1 - BETA_DAYS)
    n, a, b, aa, ab = (c[t + 1] - c[lo] for c in memo[y])
    return (ab - a * b / n) / (aa - a * a / n) if n >= BETA_MIN else None


def extras(w, samples: list[dict], memo: dict) -> dict:
    """The reported-only numbers of one cell that need nothing but the samples."""
    med, spy, b_top, b_pool, held_ended, names_ended = [], [], [], [], 0, set()
    for s in samples:
        g, rows = groups(s), s["rows"]
        med.append(statistics.median(rows[y]["ret"] for y in g["top"]) - statistics.median(rows[y]["ret"] for y in g["pool"]))
        spy.append(mean(rows[y]["ret"] for y in g["top"]) - s["spy"])
        betas = {y: beta_of(w, memo, y, s["known"]) for y in g["pool"]}
        b_top.append(mean(b for y in g["top"] if (b := betas[y]) is not None))
        b_pool.append(mean(b for b in betas.values() if b is not None))
        out = [y for y in g["top"] if rows[y]["ended"]]
        held_ended += len(out)
        names_ended.update(out)
    return {"median": mean(med), "least": mean(x for _, x in diffs(samples, "low")), "vs_spy": mean(spy),
            "beta_top": mean(b_top), "beta_pool": mean(b_pool),
            "pool": mean(len(s["rows"]) for s in samples), "held": mean(len(groups(s)["top"]) for s in samples),
            "ended": held_ended, "ended_names": sorted(names_ended),
            "no_price": mean(s["no_price"] for s in samples),
            "loud": mean(sum(r["loud"] for r in s["rows"].values()) for s in samples)}


def years(pairs: list[tuple[str, float]]) -> dict:
    out: dict[str, list[float]] = {}
    for d, x in pairs:
        out.setdefault(d[:4], []).append(x)
    return {y: {"n": len(xs), "mean": mean(xs)} for y, xs in sorted(out.items())}


def half(samples: list[dict], h: int) -> list[dict]:
    return [s for s in samples if (s["day"] <= SPLIT) == (h == 1)]


def analyse(w, a: list[dict], b: list[dict], skipped: list[str]) -> dict:
    cut = {k: half(a if kind == "a" else b, h) for k, kind, h in CELLS}
    kinds = {k: kind for k, kind, _ in CELLS}
    cells = {k: cell(cut[k], kinds[k]) for k in cut}
    quiet = {k: cell(cut[k], kinds[k], quiet=True) for k in cut}
    memo: dict = {}
    da, db = diffs(a), diffs(b)
    split = {}
    for k, ss in (("all", a), ("a1", cut["a1"]), ("a2", cut["a2"])):
        d = [x for _, x in diffs(ss)]
        up = [x for s, x in zip(ss, d) if s["spy"] > 0]
        dn = [x for s, x in zip(ss, d) if s["spy"] <= 0]
        split[k] = {"up": {"n": len(up), "mean": mean(up)}, "down": {"n": len(dn), "mean": mean(dn)}}
    return {"verdict": judge(cells), "cells": cells, "tests": {k: tests(c) for k, c in cells.items()},
            "days5": {k: cell(cut[k], "a", ret="short") for k in ("a1", "a2")},
            "quiet": quiet, "quiet_verdict": judge(quiet),
            "extras": {k: extras(w, cut[k], memo) for k in cut}, "spy_split": split,
            "years": {"a": years(da), "b": years(db)},
            "robust": {"a": robust.summary(da, extra_cost=EXTRA), "b": robust.summary(db, extra_cost=EXTRA)},
            "skipped_months": skipped,
            "samples": {k: [[s["day"], len(s["rows"]), x, m, s["spy"]] for s, (_, x), (_, m) in zip(ss, d, diffs(ss, "mom"))]
                        for k, ss, d in (("a", a, da), ("b", b, db))}}


def compute() -> dict:
    need = [y for y in sorted(P.FETCHABLE) if not (P.CACHE / f"{y}.json").exists()]
    if need:                                    # research_pit_pool would ask Yahoo for these
        raise SystemExit(f"价格缓存里缺 {need}，这个脚本不联网取价")
    fetched = {"prices": [], "splits": []}
    w = P.real_world(P.MEMBERS_CSV, fetched)
    aud = P.audit(w, bisect.bisect_left(w.dates, P.RUN_FROM), w.ix[LAST])
    down = down_days(w)
    a = samples_a(w)
    b, skipped = samples_b(w)
    rep = analyse(w, a, b, skipped)
    if fetched["prices"] or fetched["splits"]:
        raise SystemExit(f"不该联网，却新取了：{fetched}")
    rep["down_days"] = sum(down[w.ix[FIRST]: w.ix[LAST] + 1])
    rep["sources"] = {"members_sha256": hashlib.sha256(P.MEMBERS_CSV.read_bytes()).hexdigest()[:16],
                      "members_last_row": w.members.days[-1], "renames_refused": aud["renames_refused"],
                      "series_with_rows": sum(sr is not None for sr in w._yh.values()),
                      "series_ending_early": sum(sr is not None and sr.last < w.ix[LAST] for sr in w._yh.values())}
    return rounded(rep)


# ---- report ----
def pts(x: float | None) -> str:
    if x is None:
        return "—"
    out = f"{100 * x:+.1f}"
    return "0.0" if out in ("-0.0", "+0.0") else out


def cell_rows(cells: dict[str, dict]) -> list[str]:
    return [f"| {CELL_NAME[k]} | {c['n']} | {pts(c['mean'])} | {pts(c['trim'])} | {pts(c['trim_months'])} | {pts(c['momentum'])} | "
            f"{pts(c['without_biggest'])}（{c['biggest']}） |" for k, c in cells.items()]


def report(rep: dict) -> str:
    if rep["verdict"] != FAILS:                 # the sentences below were written for this outcome
        raise SystemExit(f"读法的结果是「{rep['verdict']}」，页面上的文字是照「{FAILS}」写的，先改文字")
    C, X, S5, Q = rep["cells"], rep["extras"], rep["days5"], rep["quiet"]
    sp, Y, B = rep["spy_split"], rep["years"], rep["robust"]
    head = ["| 哪一格 | 样本 | 平均差 | 去掉最好 3 个样本 | 按月并成一个、再去掉最好 3 个月 | 对照：前 21 天涨得最多的那组 | 拿掉贡献最大的一只再排 |",
            "|---|---|---|---|---|---|---|"]
    out = ["# 大跌日里最抗跌的票，之后是不是更强（每日实验 18，待做 29）2026-12-23", "",
           "**线索，只记录**；不改规则、不下单。问题和读法是跑数之前写死的（`notes/experiments.md`「记录」12-22 晚那一行），这里照着读，没有改。", "",
           "## 问的是什么", "",
           "有一种说法是「抄底先抄最抗跌的」：大盘大跌那天跌得最少的票，之后会更强。用当时就在标普 500 里的票查了两种：", "",
           f"- **单日**：SPY 一天跌 1% 以上（2018 年以来 {rep['down_days']} 天，后面够 20 个交易日的有 {rep['robust']['a']['n']} 天），"
           "挑当天表现最好的十分之一，第二天收盘买，拿 20 个交易日。",
           "- **一个月**：每月第一个交易日，回头看前 21 个交易日里 SPY 跌 1% 以上的那几天，把每只票那几天的涨跌加起来，挑最好的十分之一，"
           f"下一个交易日收盘买，拿到下个月第二个交易日。这样的日子不到 2 天的月份跳过（跳过 {len(rep['skipped_months'])} 个月，剩 {rep['robust']['b']['n']} 个月）。", "",
           f"每次挑出四十几只（全部候选平均 {X['a1']['pool']:.0f} 到 {X['b2']['pool']:.0f} 只）。「差」= 挑出来那组的平均收益，减去同一天全部候选的平均收益，单位是个点。", "",
           "## 结论", "",
           f"**{rep['verdict']}。** 事先写的线是：四格里有任何一格是负的，就算不成立。实际四格全是负的（{'、'.join(pts(c['mean']) for c in C.values())} 个点）。"
           "大跌日里最抗跌的那批票，之后没有比平均更强。", "",
           "也不要反过来读成「抗跌的一定更差」：2022 年以后的两格只差 0.1、0.2 个点，离零很近。事先猜的是「分不出来」，按线读出来是「不成立」。", "",
           "照事先写的：侦察的清单和主账户都不加「当天抗跌」这一条。", "",
           "## 四格", "", *head, *cell_rows(C), "",
           "要成立，每一格都得：平均差至少 +0.3，其余几列还是正的，并且高过「前 21 天涨得最多」那组。四格里没有一格做到，"
           "唯一过的一项是「单日·2022–2026」比那组高（两个都是负的）。每格贡献最大的一只票也只贡献不到 0.1 个点，拿掉它不改变正负。", "",
           "## 帮着看懂的几个数（只报，不进结论）", "",
           "| 哪一格 | 组内中位数减全部中位数 | 最不抗跌的十分之一减全部平均 | 抗跌组减同期 SPY | 抗跌组的 beta | 全部候选的 beta |", "|---|---|---|---|---|---|",
           *(f"| {CELL_NAME[k]} | {pts(x['median'])} | {pts(x['least'])} | {pts(x['vs_spy'])} | {x['beta_top']:.2f} | {x['beta_pool']:.2f} |" for k, x in X.items()), "",
           "beta 是「大盘动 1%，这只票平均跟着动百分之几」，用之前 252 个交易日算。", "",
           "- **抗跌的看起来主要是动得少。** 它们的 beta 比平均低。之后 20 天 SPY 涨的时候（"
           f"{sp['all']['up']['n']} 次），它们比平均少赚 {abs(100 * sp['all']['up']['mean']):.1f} 个点；SPY 跌的时候（{sp['all']['down']['n']} 次），"
           f"比平均好 {100 * sp['all']['down']['mean']:.1f} 个点。前后两半都是这样。大盘涨的次数多，合起来就落后。",
           f"- **跌得最狠的那十分之一，之后平均反而更高**（四格 {'、'.join(pts(x['least']) for x in X.values())}）。这也不是买它们的理由："
           "这一条没有事先写线，这几年大跌之后多半涨了回来，而且倒掉的公司不在数据里，这个数多半偏好看。",
           f"- **只拿 5 天**：前半 {pts(S5['a1']['mean'])}，后半 {pts(S5['a2']['mean'])}（去掉最好 3 个样本 {pts(S5['a2']['trim'])}）。",
           f"- **把当天成交量在平时 3 倍以上的票剔掉再算**：{'、'.join(pts(c['mean']) for c in Q.values())}，还是「{rep['quiet_verdict']}」。", "",
           "逐年的平均差（括号里是样本数）：", "", "| | " + " | ".join(Y["a"]) + " |", "|---" * (len(Y["a"]) + 1) + "|",
           *(f"| {n} | " + " | ".join(f"{pts(v['mean'])}（{v['n']}）" for v in Y[k].values()) + " |" for k, n in (("a", "单日"), ("b", "一个月"))), "",
           "单日那一种只有 2022 年明显是正的（那年大盘是跌的），2023 年是零，其余七年是负的。", "",
           "## 稳健性检查", "",
           "用的是仓库通用的检查（`hero/robust.py`），每个样本的「差」当一笔。这里多付的成本按买卖每边 0.05% 算。单位是个点。", "",
           "| 情况 | 样本 | 平均 | 去掉最好 3 个 | 中位数 | 差为正的比例 | 最近 3 个月 | 多付成本后 | 提醒 |", "|---|---|---|---|---|---|---|---|---|",
           *(f"| {n} | {B[k]['n']} | {pts(B[k]['mean'])} | {pts(B[k]['trim'])} | {pts(B[k]['median'])} | {B[k]['win']:.0%} | "
             f"{pts(B[k]['recent'][0])}（{B[k]['recent'][1]}） | {pts(B[k]['costly'])} | {'；'.join(B[k]['flags']) or '没有'} |"
             for k, n in (("a", "单日，拿 20 天"), ("b", "一个月"))), "",
           "「提醒」空着不代表稳：这套提醒是查「赚钱的结果靠不靠得住」的，平均已经是负的，它就没什么可提醒。"
           "一个月那种有一半多一点的月份是赢的，中位数也是正的，平均数是被少数几个输得多的月份拖下去的。", "",
           "## 不足", "",
           "- 名单用的是每一天当时的标普 500 成分，不是今天的。名单文件的最后一行是 "
           f"{rep['sources']['members_last_row']}，之后沿用那一行。",
           f"- 拿不到价的票不在里面，多数是后来被买走或倒掉的：前半平均缺 {X['a1']['no_price']:.0%}，后半缺 {X['a2']['no_price']:.0%}。"
           f"留下的票里，价格在 {LAST} 以前就到头的有 {rep['sources']['series_ending_early']} 只，挑出来的票在持有期里价格到头的有 {sum(x['ended'] for x in X.values())} 次。"
           "也就是说，算到的全是今天还在的公司。缺的这些会把结果往哪边推，不知道。",
           f"- 样本远没有看上去那么多。大跌日扎堆，20 天的窗口大半重叠：{B['a']['n']} 个大跌日只落在 {C['a1']['months'] + C['a2']['months']} 个月里。"
           f"一个月那种只有 {C['b1']['n']} 个和 {C['b2']['n']} 个样本。",
           "- 没算成本。比的是两组的差；真去买，还要再扣买卖的成本。",
           "- 只有 2018 到 2026 这一段，大盘总体是涨的。长熊市里会不会不一样，这里看不出来。",
           "- 只查了「跌 1% 以上」「前十分之一」「拿 20 天或一个月」这一种切法，没有换别的数去试。", "",
           "## 重跑", "",
           "`python3 -m hero.research_resilient`（半分钟左右，不联网，要用本地的价格缓存 `research/pit-cache/`）；`--check` 重算后和本页、json 比对；`--selftest` 用造的数据检查代码。", ""]
    return "\n".join(out)


# ---- selftest ----
def weekdays(first: str, n: int) -> list[str]:
    d, out = date.fromisoformat(first), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def made_up(dates: list[str], spy: list[float], px: dict[str, list], vol: dict[str, list] | None = None, same: dict | None = None):
    """A World with every name in the list on every day; px[name][i] None = no bar that day."""
    rows = {y: [(d, x, vol[y][i] if vol else 1000.0, x) for i, (d, x) in enumerate(zip(dates, xs)) if x is not None] for y, xs in px.items()}
    return P.World(dates, {"SPY": spy}, P.Members([(dates[0], frozenset(px))]), rows_of=lambda y: (rows.get(y), y),
                   splits_of=lambda y: [], renames={}, unusable={}, same=same or {})


def path(steps: list[float]) -> list[float]:
    """Prices from daily returns; steps[0] is not used."""
    return [100 * x for x in accumulate([1.0] + [1 + r for r in steps[1:]], lambda a, b: a * b)]


def planted(kind: str, effect: float):
    """60 names. On a down day six of them (another six each time) lose 0.5% and the rest 2%; the six then gain
    `effect` over the holding window. A: one down day every 45 days, and six other names jump 10% five days before
    it. B: the 8th and 12th trading day of every month."""
    dates = weekdays("2017-06-01", 1700)
    n, names = len(dates), [f"N{i:02d}" for i in range(60)]
    r, spy = {y: [0.0] * n for y in names}, [0.0005] * n
    six = lambda k: {names[(6 * k + j) % 60] for j in range(6)}
    starts = P.month_starts(dates, 1, n)
    if kind == "a":
        events = [([t], [t + 2 + i for i in range(20)]) for t in range(60, n - 30, 45)]
    else:
        events = [([m + 7, m + 11], [min(nxt + 5, n - 1)]) for m, nxt in zip(starts, starts[1:])]
    for k, (down, gain) in enumerate(events):
        for u in down:
            spy[u] = -0.02
            for y in names:
                r[y][u] = -0.005 if y in six(k) else -0.02
        for y in six(k):
            for u in gain:
                r[y][u] = (1 + effect) ** (1 / len(gain)) - 1
        if kind == "a":
            for y in six(k + 5):
                r[y][down[0] - 5] = 0.10
    return made_up(dates, path(spy), {y: path(x) for y, x in r.items()})


def noisy(seed: int = 5, bend_from: int | None = None):
    """60 names of random prices and volumes, some days missing. With bend_from every price and volume from that day
    on is multiplied by its own random number."""
    rng, bend = random.Random(seed), random.Random(99)
    dates = weekdays("2017-06-01", 700)
    n, px, vol = len(dates), {}, {}
    mkt = [rng.gauss(0.0003, 0.011) for _ in range(n)]
    for i in range(60):
        b = rng.uniform(0.4, 1.6)
        xs = path([b * m + rng.gauss(0, 0.015) for m in mkt])
        px[f"N{i:02d}"] = [None if rng.random() < 0.003 else x for x in xs]
        vol[f"N{i:02d}"] = [rng.uniform(500, 1500) * (5 if rng.random() < 0.04 else 1) for _ in range(n)]
    spy = path(mkt)
    if bend_from is not None:
        for k in range(bend_from, n):
            spy[k] *= bend.uniform(0.7, 1.4)
            for y in px:
                px[y][k] = px[y][k] and px[y][k] * bend.uniform(0.7, 1.4)
                vol[y][k] *= bend.uniform(0.1, 10)
    return made_up(dates, spy, px, vol)


def selftest() -> int:
    fails = []

    def ok(name: str, cond: bool) -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}")
        if not cond:
            fails.append(name)

    near = lambda a, b, tol=1e-9: abs(a - b) < tol

    # 1. a planted effect
    end = weekdays("2017-06-01", 1700)[-1]
    res = {}
    for e in (0.04, -0.04):
        wa, wb = planted("a", e), planted("b", e)
        a, (b, _) = samples_a(wa, last=end), samples_b(wb, last=end)
        cells = {k: cell(half(a if kind == "a" else b, h), kind) for k, kind, h in CELLS}
        res[e] = (cells, judge(cells))
        want = {"a": 0.9 * e, "b": 0.98 ** 2 * 0.9 * e - 0.1 * (0.995 ** 2 - 0.98 ** 2)}    # B: next month's six fall less inside the window
        ok(f"planted {e:+.0%}: the mean difference is the planted size in all four cells, {len(a)} and {len(b)} samples",
           all(near(cells[k]["mean"], want[kind]) for k, kind, _ in CELLS) and len(a) > 25 and len(b) > 40)
        ok(f"planted {e:+.0%}: A's momentum group is the six names that jumped, not the resilient ones",
           all(near(cells[k]["momentum"], -0.1 * e) for k in ("a1", "a2")))
    ok("planted +4% reads as 成立, -4% as 不成立", res[0.04][1] == HOLDS and res[-0.04][1] == FAILS)

    # 2. the reading, by hand
    good = {"n": 9, "mean": 0.003, "trim": 0.001, "months": 5, "trim_months": 0.001, "momentum": 0.002, "without_biggest": 0.001}
    four = lambda **kw: {"a1": good, "a2": good, "b1": {**good, "months": None, "trim_months": None}, "b2": {**good, **kw}}
    ok("the reading: +0.3 points is enough, each failed line makes it 分不出来, a negative mean 不成立, zero does not",
       judge(four()) == HOLDS and judge(four(mean=-1e-9)) == FAILS
       and all(judge(four(**kw)) == UNDECIDED for kw in ({"mean": 0.00299}, {"trim": 0.0}, {"trim_months": 0.0}, {"momentum": 0.003},
                                                         {"without_biggest": 0.0}, {"mean": 0.0})))
    ok("without the best 3; samples of one month averaged into one",
       near(without_best([5, 1, 2, 9, 7]), 1.5) and by_month([("2020-03-02", 1.0), ("2020-03-09", 3.0), ("2020-04-01", 5.0)]) == [2.0, 5.0])

    # 3. no look-ahead
    w = noisy()
    a, (b, _) = samples_a(w, last=w.dates[-1]), samples_b(w, last=w.dates[-1])

    def seen(world, s) -> tuple:
        memo: dict = {}
        g, q = groups(s), groups(s, quiet=True)
        return g, q, [beta_of(world, memo, y, s["known"]) for y in g["pool"]], [s["rows"][y]["score"] for y in g["pool"]]

    for name, ss, build in (("A", a, lambda x: samples_a(x, last=x.dates[-1])), ("B", b, lambda x: samples_b(x, last=x.dates[-1])[0])):
        same, moved, returns = True, True, True
        for s in ss[2::max(1, len(ss) // 5)]:
            after, on = noisy(bend_from=s["known"] + 1), noisy(bend_from=s["known"])
            s2 = next(x for x in build(after) if x["day"] == s["day"])
            same &= seen(w, s) == seen(after, s2)
            returns &= any(s["rows"][y]["ret"] != s2["rows"][y]["ret"] for y in s["rows"])
            s3 = make_sample(on, s["t"], s["down"] + [s["known"]] * (s["known"] not in s["down"]), s["known"], s["buy"], s["sell"])
            moved &= groups(s3) != groups(s)
        ok(f"{name}: every price and volume after the last day it may know changed -> same pool, groups, loud names, scores and betas; "
           "the returns do change; changed on that day itself -> other groups", len(ss) > 5 and same and moved and returns)
    ok("the noisy world has loud names and gaps, so the check above covers them",
       any(r["loud"] for s in a for r in s["rows"].values()) and any(len(s["rows"]) < 60 for s in a))

    # 4. a hand-made calendar: down days Thu 1, Fri 2, Wed 7 and Fri 30 March 2018
    dates = weekdays("2018-01-01", 110)
    ix = {d: i for i, d in enumerate(dates)}
    downs = ["2018-03-01", "2018-03-02", "2018-03-07", "2018-03-30"]
    spy = path([-0.02 if d in downs else 0.001 for d in dates])
    px = {f"N{i:02d}": [100.0 + (i + 1) * k for k in range(len(dates))] for i in range(20)}
    px["N03"] = [x if d <= "2018-03-20" else None for d, x in zip(dates, px["N03"])]
    px["N04"][ix["2018-03-08"]] = None                          # nothing to buy at the day after 03-07
    w = made_up(dates, spy, px, same={"N10": "N11"})
    a = {s["day"]: s for s in samples_a(w, last=dates[-1])}
    b, skipped = samples_b(w, last=dates[-1])
    s, r = a["2018-03-07"], a["2018-03-07"]["rows"]
    ok("A: down on Wed 03-07, bought Thu 03-08, sold 20 trading days later, Thu 04-05; 5 days: Thu 03-15",
       (dates[s["buy"]], dates[s["sell"]]) == ("2018-03-08", "2018-04-05") and s["sell"] - s["buy"] == 20
       and near(r["N00"]["ret"], (100 + ix["2018-04-05"]) / (100 + ix["2018-03-08"]) - 1)
       and near(r["N00"]["short"], (100 + ix["2018-03-15"]) / (100 + ix["2018-03-08"]) - 1)
       and near(r["N00"]["mom"], (100 + ix["2018-03-07"]) / (100 + ix["2018-03-07"] - 21) - 1)
       and near(r["N00"]["score"], (100 + ix["2018-03-07"]) / (100 + ix["2018-03-06"]) - 1))
    ok("A: a window that ends on the last usable day counts, one day later it does not",
       "2018-03-07" in {x["day"] for x in samples_a(w, last="2018-04-05")} and "2018-03-07" not in {x["day"] for x in samples_a(w, last="2018-04-04")})
    ok("B: April starts Mon 04-02; its 21 days are 03-02 .. 03-30 (03-01 is out); bought 04-03, sold Wed 05-02",
       [x["day"] for x in b] == ["2018-04-02"] and [dates[u] for u in b[0]["down"]] == downs[1:]
       and (dates[b[0]["buy"]], dates[b[0]["sell"]]) == ("2018-04-03", "2018-05-02")
       and near(b[0]["rows"]["N00"]["ret"], (100 + ix["2018-05-02"]) / (100 + ix["2018-04-03"]) - 1)
       and near(b[0]["rows"]["N00"]["mom"], (100 + ix["2018-03-30"]) / (100 + ix["2018-03-01"]) - 1)
       and skipped == ["2018-02", "2018-03"] and samples_b(w, last="2018-05-01")[0] == [])
    ok("a name whose prices end inside the window stays at its last price and is counted; nothing to buy at: not in the pool",
       r["N03"]["ended"] and near(r["N03"]["ret"], px["N03"][ix["2018-03-20"]] / px["N03"][ix["2018-03-08"]] - 1)
       and not r["N00"]["ended"] and "N04" not in r and "N04" in a["2018-03-02"]["rows"])
    ok("two share classes of one company: only one stays", "N10" not in r and "N11" in r)

    # 5. the small rules
    vols = [100.0] * 80
    v = lambda x: loud(P.make_series(80, ix, [(d, 1.0, y, 1.0) for d, y in zip(dates, vols[:70] + [x] + vols[71:])]), 70)
    ok("loud: 3 x the median of the days before counts, a little less does not", v(300.0) and not v(299.0))
    toy = {"day": "2020-01-02", "rows": {f"N{i:02d}": {"score": -i, "mom": i, "ret": 1.0 if i == 0 else 0.0, "loud": i == 1} for i in range(20)}}
    ok("the biggest name leaves the pool too and the rest is ranked again; loud names leave when asked",
       biggest_name([toy]) == ("N00", (1.0 - 0.05) / 2) and groups(toy, without="N00")["top"] == ["N01"]
       and groups(toy)["top"] == ["N00", "N01"] and groups(toy)["mom"] == ["N19", "N18"] and groups(toy)["low"] == ["N19", "N18"]
       and "N01" not in groups(toy, quiet=True)["pool"] and near(cell([toy], "a")["without_biggest"], 0.0))
    n = 300
    mk = [0.0] + [0.01 * (-1) ** (i // 2) for i in range(1, n)]
    w = made_up(weekdays("2018-01-01", n), path(mk), {"X": path([1.5 * m for m in mk]), "Y": [None] * 180 + path([0.5 * m for m in mk[180:]])})
    ok("beta is the slope; fewer than 126 days: none", near(beta_of(w, {}, "X", n - 1), 1.5) and beta_of(w, {}, "Y", n - 1) is None)

    print("selftest " + ("OK" if not fails else f"FAILED: {len(fails)}"))
    return 1 if fails else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--selftest" in args:
        return selftest()
    t0 = time.monotonic()
    rep = compute()
    files = {PATH: json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n", PATH.with_suffix(".md"): report(rep)}
    took = f"{time.monotonic() - t0:.0f} 秒"
    if "--check" in args:
        bad = [p.name for p, text in files.items() if not p.exists() or p.read_text() != text]
        print(f"不一致：{'、'.join(bad)}" if bad else f"check OK（{took}）")
        return 1 if bad else 0
    for p, text in files.items():
        p.write_text(text)
    for k, c in rep["cells"].items():
        print(f"{CELL_NAME[k]}：{c['n']} 个样本，平均差 {100 * c['mean']:+.2f} 个点")
    print(f"-> {rep['verdict']}（{took}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
