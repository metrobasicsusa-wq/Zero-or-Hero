"""Daily experiment 28 (12-30 evening, item 46 of notes/experiments.md; the lines were written 12-29 21:56 ET and the
open choices (1)-(8) were pushed in the record row at 20:41 ET on 12-30, before the textbook version had been
computed on any of the three lists): the main account's stock rule (126-day momentum, 200-day filter, RSI cap,
five names, picked again every day) has never beaten a plain index holding convincingly. Would the textbook
version of momentum do better on lists it has never been computed on?

Two ways, on each of three pools:
  jia   the rule as it is: generation 5 parameters, momentum.target_weights untouched, picked every day
        (research_fewer_switches.daily = research_pit_pool.walk with the weights kept)
  shu   the textbook version (`textbook`): on a picking day the names that have a price that day
        (research_pit_pool.has_price) and whose own adjusted series had begun 252 trading days earlier are ranked by
        adj[t - 21] / adj[t - 252] - 1, no other filter, a negative gain is taken too, ties by name. The number
        taken (`how_many`) is a fifth of the rankable names, rounded half up, at least 4, at most 20, never more
        than there are. Each name weighs min(gross_t / m, 0.2), m the number taken on the picking day, gross_t =
        0.8, or 0.24 on a day SPY closes at or under its 200-day mean (research_fewer_switches.gross_on: the
        engine's is_bullish), recomputed every day. Between picks the names stay; a held name without a price is
        sold that day and its share stays empty until the next pick; a name that only left the list is kept until
        the next pick. Picking days are the run's start day + k + 21 j, all 21 k are run, flat before the first.

Pools (calendar, prices and "has a price" as in the earlier experiments, nothing fetched):
  E13   research_fewer_switches.segment_one: nine sector funds of 1998 plus SPY, QQQ, IWM, DIA, Yahoo adjusted
        closes, run from the first day all nine sector funds have 200 closes, counted 2000-01-03 .. 2017-12-29
  p3    experiment 15's pool three (research_random_own_pool.pools_of): each month the 100 most traded S&P 500
        members of the time; SPY is only the gate there and is not ranked. Run from 2017-01-03, counted
        2018-01-08 .. 2026-11-27
  p4    research_fewer_switches.segment_two: ten ETFs plus the ten most traded members of the time; same days

Returns, turnover and the two timings are research_fewer_switches.book / net (research_pit_pool.walk's
expressions): same = w_t . r_t - cost x turnover_t, late = w_{t-1} . r_t - cost x turnover_{t-1}, turnover = the
sum of |change of target weight|. Cost 0.0149% a side decides (research_industry_rule.MEASURED, the main account's
own fills); 0.05% (backtest.COST) is reported beside it. The drift of weights between two days is not traded and
not charged, for either way.

The lines (item 46), on unrounded numbers:
  (a) on all three pools and in both timings: the median over the 21 offsets of shu's annual return minus jia's
      >= 1 point, and the median deepest drawdown not 3 points or more deeper than jia's
  (b) on at least two of the three pools: the mean daily difference between shu and the same total exposure held
      in SPY (research_random_own_pool.spy_same_exposure: exposure x SPY's return - cost x |change of exposure|),
      x 252, median over the offsets, the smaller of the two timings, > 0
Both -> "second choice"; exactly one -> "lead"; none -> "dropped".

Described only, never part of the verdict: jia against the same exposure in SPY; jia with only its look-back
swapped for "252 to 21 days ago" (`daily_lookback`: the indicator the engine calls is swapped in memory for the
length of the run, everything else of the engine as it is); pool three with a tenth and with three tenths of the
list; the same exposure in MTUM; Newey-West t values (21 lags, research_industry_rule.nw_mean); Sharpe,
volatility, turnover, exposure; the offsets; calendar years; the result without the best year; the halves; both
lines at 0.05%; on pool four the names that carried shu.

Research only: no order, no config, no trading code changed. Nothing is fetched.

Run: python3 -m hero.research_textbook_momentum             write research/2026-12-30-textbook-momentum.{json,md}
     python3 -m hero.research_textbook_momentum --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_textbook_momentum --selftest  made-up data first, then the checks on the real pools
     options: --procs <n>
"""

from __future__ import annotations

import json
import os
import random
import statistics
import sys
import time

from hero import backtest
from hero import research_evolve_persist as R
from hero import research_fewer_switches as W
from hero import research_industry_rule as I
from hero import research_pit_pool as P
from hero import research_random_own_pool as O
from hero import research_random_pool as Q
from hero.strategies import momentum

DAY, NAME = "2026-12-30", "textbook-momentum"   # the page's date is fixed, so a rerun writes the same bytes
PATH = R.ROOT / "research" / f"{DAY}-{NAME}.json"
NOTES = R.ROOT / "notes" / "experiments.md"
EXP22 = W.PATH                                  # research/2026-12-26-fewer-switches.json: jia on E13 and pool four
EXP15 = P.PATH                                  # research/2026-12-20-pit-pool.json: jia on pool three
REGIME, GEN5 = R.REGIME, P.GEN5
LOOK, SKIP, EVERY = 252, 21, 21
TENTHS, LEAST, MOST = 2, 4, 20                  # a fifth of the rankable names, at least 4, at most 20
TOTAL, CAP = GEN5["gross_exposure"], R.MAX_POS  # 0.8 in all, 0.2 a name
COSTS = (("m", I.MEASURED), ("c5", backtest.COST))
COST_NAME = {"m": "0.0149%（量到的，线里用的）", "c5": "0.05%（只并排）"}
ANN_LINE, DD_LINE, NEED_B = 0.01, 0.03, 2
VERSIONS = W.VERSIONS                           # ("same", 当天收盘), ("late", 晚一天)
SLICES = W.SLICES                               # all, 1, 2
WIDTHS = (("top10", 1, 10), ("top30", 3, 30))   # pool three only: a tenth (at most 10), three tenths (at most 30)
TO25 = "2025-12-31"                             # descriptive, added after the numbers were seen: pools three and four without 2026
MTUM_FROM = "2013-05-01"                        # E13: the first day a return against MTUM is counted
SLOW_OFFSET = {"E13": 10, "p3": 4, "p4": 17}    # the offset recomputed the other way on each real pool
POOLS = (("E13", "E13", "九个行业基金加 SPY、QQQ、IWM、DIA，共 13 只"), ("p3", "池三", "当时成交额最大的 100 只标普成分股"),
         ("p4", "池四", "10 只 ETF 加当时成交额最大的 10 只"))
SHORT = {k: a for k, a, _ in POOLS}
LONG = {k: c for k, _, c in POOLS}
TIGHT = 1e-12
SECOND, LEAD, DROPPED = "第二个选择", "线索", "放下"

# notes/experiments.md, the record row of experiment 28, column "事先写的读法", verbatim up to the description list
CHOICES_ROW = ("**线照待做 46，一个字不改。开算之前把含糊的地方写死（20:41）**：(1) 三个名单、日历、价格、哪天算有价，全照旧：E13 = 实验 22 的 `segment_one`，池四 = 实验 22 的 `segment_two`，池三 = 实验 15 的 `p3`；E13 从 2000-01-03 数到 2017-12-29，池三、池四从 2018-01-08 数到 2026-11-27。(2) 能排名的 = 挑的那天有价、252 个交易日前也有价的；涨幅 = 21 个交易日前的复权价 ÷ 252 个交易日前的复权价 − 1，不加别的筛选，涨幅是负的也照拿；一样高的按名字排。池三里 SPY 只管闸、不参加排名（它不在那 100 只里）；E13、池四里 SPY 本来就在名单里，照常排。(3) 只数 = 能排名的只数 × 0.2 四舍五入，最少 4、最多 20；能排名的不够 4 只就有几只拿几只。(4) 每只 = 当天的总仓位 ÷ 挑的那天的只数，上限 0.2；总仓位 0.8，SPY 收在 200 日均线下方是 0.24（引擎的 `is_bullish`）；两次挑之间名字不动，份额每天照当天的闸重算；拿着的没价了当天卖掉、空着等下次；只是离开名单、还有价的留到下次挑。(5) 换仓日 = 从各自的起跑日（E13 是九个行业基金都满 200 天那天，池三、池四是 2017-01-03）数起第 k、k+21、k+42… 天，k = 0 到 20 全跑，头一次挑之前空仓。(6) 成本 = 目标份额变化的绝对值之和 × 0.0149%（判定用），0.05% 并排；两种成交时刻和以前一样；现在的规则用同一份名单、同一个成本。(7) (a) 每种成交时刻各比一次：起始日年化的中位数 − 现在规则的年化 ≥ 1 个点，而且最深回撤的中位数不比现在规则深 3 个点以上；三个名单、两种成交时刻都要过。(8) (b) 每天的差 = 净收益 −（当天总仓位 × SPY 收益 − 总仓位变化 × 成本），平均 × 252，起始日取中位数，两种成交时刻取小的，> 0 算过；三个名单至少过两个。")
# item 46 as it stood when the row was written (commits 403f11d0 and 7133700c); the item is rewritten once done, so
# this copy is kept for the page and is not looked up again
LINES46 = ("**线**：(a) 三个名单上，年化都比现在的规则（同一个名单、同样成本）高 1 个点以上，最深回撤不深 3 个点以上；(b) 三个名单里至少两个，每年比同样仓位拿 SPY 多 > 0。(a)(b) 都过 → 和「大盘加同一道闸」并排，当第二个选择给用户，由用户定；只过一条 → 线索；都不过 → 放下，不再为换选股规则排实验。")


def require_notes() -> None:
    if CHOICES_ROW not in NOTES.read_text():
        raise SystemExit("notes/experiments.md 里找不到这一页抄下来的口径原文（记录表每日实验 28 那一行）：先对上再跑")


# ---- the textbook version ----
def how_many(n: int, tenths: int = TENTHS, least: int = LEAST, most: int = MOST) -> int:
    """(3): n x tenths / 10 rounded half up (whole numbers only, so no float decides a tie), at least `least`, at
    most `most`, and never more than the n there are."""
    if n < 0 or not 0 < tenths <= 10 or least > most:
        raise ValueError(f"how_many({n}, {tenths}, {least}, {most})")
    return min(n, max(least, min(most, (2 * n * tenths + 10) // 20)))


def regime_listed(pool: P.Pool, regime: str = REGIME) -> bool:
    """SPY is ranked where it is one of the pool's own names (E13, pool four), not where it only feeds the gate."""
    return regime in pool.names or regime in pool.etfs


def rankable(pool: P.Pool, t: int, look: int = LOOK, skip: int = SKIP, regime: str = REGIME) -> list[tuple[float, str]]:
    """(2): (gain, name) for the day's candidates that have a price on day t and whose own series had begun by day
    t - look (inside a series gaps are forward-filled, so adj[t - look] and adj[t - skip] are both there)."""
    out, listed = [], regime_listed(pool, regime)
    for s in pool.cand(t):
        if s == regime and not listed:
            continue
        sr = pool.get(s)
        if not P.has_price(sr, t) or t - look < 0 or sr.adj[t - look] is None:
            continue
        out.append((sr.adj[t - skip] / sr.adj[t - look] - 1, s))
    return out


def textbook(pool: P.Pool, start: int, end: int, offset: int = 0, every: int = EVERY, look: int = LOOK, skip: int = SKIP,
             tenths: int = TENTHS, least: int = LEAST, most: int = MOST, total: float = TOTAL, cap: float = CAP,
             regime: str = REGIME) -> dict:
    """Weights after the close of each day start .. end - 2. `picks`: [day, rankable names, names taken, tie at the
    cut]; `sold`: [day, name] of names dropped between picks because they had no price."""
    picking = set(W.pick_days(start, end, every, offset))
    p = {"gross_exposure": total}
    weights, sold, picks, names, m = [], [], [], [], 0
    for t in range(start, end - 1):
        if t in picking:
            scored = sorted(rankable(pool, t, look, skip, regime), key=lambda x: (-x[0], x[1]))
            m = how_many(len(scored), tenths, least, most)
            names = [s for _, s in scored[:m]]
            picks.append([t, len(scored), m, bool(0 < m < len(scored) and scored[m - 1][0] == scored[m][0])])
        else:
            gone = [s for s in names if not P.has_price(pool.get(s), t)]
            if gone:
                sold += [[t, s] for s in gone]
                names = [s for s in names if s not in gone]
        each = min(W.gross_on(pool, p, regime, t) / m, cap) if m else 0.0
        weights.append({s: each for s in names})
    return {"weights": weights, "sold": sold, "picks": picks, "start": start}


def slow(pool: P.Pool, start: int, end: int, offset: int, cost: float, tenths: int = TENTHS, least: int = LEAST,
         most: int = MOST) -> dict:
    """The same thing written another way, name by name: its own gate (the whole SPY history), its own price test,
    the ranking by taking the largest left one at a time, its own rounding, weights, turnover and both timings."""
    spy = pool.get(REGIME)
    listed = REGIME in list(pool.names) + list(pool.etfs)
    same, late, held, m, before, paid_before = [], [], [], 0, {}, 0.0
    for t in range(start, end - 1):
        xs = spy.adj[spy.first: t + 1]
        bull = len(xs) < 200 or xs[-1] > sum(xs[-200:]) / 200
        i = t - start
        if i >= offset and (i - offset) % 21 == 0:
            left = {}
            for s in pool.cand(t):
                sr = pool.get(s)
                if (s == REGIME and not listed) or sr.close[t] is None or sr.cnt[t] < P.MIN_PRIOR or sr.first > t - 252:
                    continue
                left[s] = sr.adj[t - 21] / sr.adj[t - 252] - 1
            whole, rest = divmod(len(left) * tenths, 10)
            want = max(least, min(most, whole + (1 if rest >= 5 else 0)))
            held = []
            while left and len(held) < want:
                top = max(left.values())
                held.append(min(s for s, g in left.items() if g == top))
                del left[held[-1]]
            m = len(held)
        else:
            held = [s for s in held if pool.get(s).close[t] is not None and pool.get(s).cnt[t] >= P.MIN_PRIOR]
        each = min(0.8 * (1.0 if bull else 0.3) / m, 0.2) if m else 0.0
        now = {s: each for s in held}

        def move(s: str) -> float:
            a = pool.get(s).adj
            return a[t + 1] / a[t] - 1 if a[t + 1] is not None else 0.0

        paid = cost * sum(abs(now.get(s, 0.0) - before.get(s, 0.0)) for s in sorted(set(now) | set(before)))
        same.append(sum(x * move(s) for s, x in now.items()) - paid)
        late.append(sum(x * move(s) for s, x in before.items()) - paid_before)
        before, paid_before = now, paid
    return {"same": same, "late": late}


# ---- jia with only the look-back swapped (described only) ----
def lookback(look: int = LOOK, skip: int = SKIP):
    """hero.indicators.momentum with the window moved: the close `skip` days ago over the close `look` days ago."""
    def gain(xs: list[float], n: int) -> float | None:
        return xs[-1 - skip] / xs[-1 - look] - 1 if len(xs) > look else None
    return gain


def daily_lookback(pool: P.Pool, p: dict, start: int, end: int, look: int = LOOK, skip: int = SKIP) -> dict:
    """research_fewer_switches.daily while the indicator the engine's `check` calls reads `look` to `skip` days ago.
    Swapped in memory for the length of the run and put back; the 200-day line, the RSI cap, "gain > 0", top_n, the
    group cap and the gate are the engine's own."""
    if R.TAIL <= look:
        raise ValueError(f"the engine is handed {R.TAIL} closes a day: a look-back of {look} does not fit")
    real = momentum.momentum
    momentum.momentum = lookback(look, skip)
    try:
        return W.daily(pool, p, start, end)
    finally:
        momentum.momentum = real


# ---- numbers ----
def gap_stat(a: list[float], b: list[float], days: list[str]) -> dict:
    """The daily difference a - b: mean x 252, its Newey-West t (21 lags), and the mean x 252 again with the
    calendar year that added most taken out."""
    d = [x - y for x, y in zip(a, b)]
    s = I.nw_mean(d)
    by: dict[str, float] = {}
    for day, x in zip(days, d):
        by[day[:4]] = by.get(day[:4], 0.0) + x
    best = max(sorted(by), key=lambda y: by[y])
    rest = [x for day, x in zip(days, d) if day[:4] != best]
    return {"ann": s["mean"] * 252, "t": s["t"], "ex_best": sum(rest) / len(rest) * 252 if rest else 0.0, "years": dict(sorted(by.items()))}


def ex_best_gap(x: list[float], j: list[float], days: list[str]) -> float:
    """Line (a)'s difference of annual returns with the calendar year in which x led j by most taken out of both."""
    yx, yj = R.metrics(x, days)["years"], R.metrics(j, days)["years"]
    best = max(sorted(yx), key=lambda y: yx[y] - yj[y])

    def ann(rs: list[float]) -> float:
        rest = [r for r, d in zip(rs, days) if d[:4] != best]
        tot = R.compound(rest)
        return (1 + tot) ** (252 / len(rest)) - 1 if rest and tot > -1 else -1.0

    return ann(x) - ann(j)


def finish(pool: P.Pool, run: dict, spy: list[float]) -> dict:
    """A run's weights booked: gross legs and turnover (research_fewer_switches.book), the net returns at both
    costs, and the same total exposure held in SPY at both costs."""
    b = W.book(pool, run["start"], run["weights"])
    return {**run, "turn": b["turn"], "gs": b["gs"], "gl": b["gl"], "net": {ck: W.net(b, c) for ck, c in COSTS},
            "spy": {ck: O.spy_same_exposure(run, spy, c) for ck, c in COSTS}}


def cell(run: dict, ck: str, dates: list[str], g0: int, g1: int, jia: dict | None = None, full: bool = False) -> dict:
    """One run at one cost over the returns booked at closes g0 .. g1 - 1 (they land on dates[g0 + 1 .. g1])."""
    s = run["start"]
    a, b = g0 - s, g1 - s
    if a < 0 or b <= a or b > len(run["turn"]):
        raise ValueError(f"({g0}, {g1}) is outside a run that covers {s} .. {s + len(run['turn'])}")
    days, Wt = dates[g0 + 1: g1 + 1], run["weights"][a:b]
    out: dict = {"turnover_year": sum(run["turn"][a:b]) / (b - a) * 252, "exposure": sum(sum(w.values()) for w in Wt) / (b - a),
                 "names": sum(len(w) for w in Wt) / (b - a)}
    out["cost_year"] = out["turnover_year"] * dict(COSTS)[ck]
    for v, _ in VERSIONS:
        rs = run["net"][ck][v][a:b]
        m = Q.plain(rs, days)
        c = {k: m[k] for k in ("ann", "sharpe", "mdd", "vol", "total")}
        c["vs_spy"] = gap_stat(rs, run["spy"][ck][v][a:b], days)
        if jia is not None:
            js = jia["net"][ck][v][a:b]
            c["vs_jia"] = gap_stat(rs, js, days)
            if full:
                c["gap_ex_best"] = ex_best_gap(rs, js, days)
        if full:
            c["years"] = m["years"]
            c["ex_best"] = P.without_best_year(rs, days)["ann"]
        else:
            c["vs_spy"].pop("years")
            if jia is not None:
                c["vs_jia"].pop("years")
        out[v] = c
    return out


def episode(run: dict, ck: str, v: str, dates: list[str], g0: int, g1: int) -> dict:
    """The deepest drawdown of a run inside the window: the day of the high, the day of the low, and what was held
    on the days in between (the names, and the smallest total weight)."""
    s = run["start"]
    eq = peak = 1.0
    at = best = (0.0, g0, g0)
    for t in range(g0, g1):
        eq *= 1 + run["net"][ck][v][t - s]
        if eq > peak:
            peak, at = eq, (0.0, t + 1, t + 1)
        if eq / peak - 1 < best[0]:
            best = (eq / peak - 1, at[1], t + 1)
    lag = 1 if v == "late" else 0               # the weights that earn the return landing on day d are those of day d - 1 (- 1)
    held = [run["weights"][d - 1 - lag - s] for d in range(best[1] + 1, best[2] + 1) if d - 1 - lag - s >= 0]
    return {"mdd": best[0], "peak": dates[best[1]], "trough": dates[best[2]], "names": sorted({x for w in held for x in w}),
            "least_exposure": min((sum(w.values()) for w in held), default=0.0)}


def common_episode(eps: list[dict]) -> dict:
    """Over the offsets: the high-to-low stretch most of them share, how many share it, and what those held."""
    count: dict[tuple, int] = {}
    for e in eps:
        count[(e["peak"], e["trough"])] = count.get((e["peak"], e["trough"]), 0) + 1
    key = max(sorted(count), key=lambda k: count[k])
    same = [e for e in eps if (e["peak"], e["trough"]) == key]
    return {"peak": key[0], "trough": key[1], "offsets": len(same), "of": len(eps), "names": sorted({x for e in same for x in e["names"]}),
            "least_exposure": min(e["least_exposure"] for e in same), "mdd": statistics.median(e["mdd"] for e in same)}


def tree(items: list, f):
    """f over the same leaf of every item (numbers only; anything else must agree)."""
    x = items[0]
    if isinstance(x, dict):
        return {k: tree([i[k] for i in items], f) for k in x}
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        if any(i != x for i in items):
            raise ValueError(f"leaves differ: {items[:3]}")
        return x
    return f(items)


def spread(cells: list[dict]) -> dict:
    """Over the offsets, each number on its own: the median, the largest, the smallest."""
    return {"median": tree(cells, statistics.median), "max": tree(cells, max), "min": tree(cells, min)}


def flat(rets: dict, dates: list[str], start: int, g0: int, g1: int, full: bool) -> dict:
    out = {}
    for v, _ in VERSIONS:
        rs, days = rets[v][g0 - start: g1 - start], dates[g0 + 1: g1 + 1]
        m = Q.plain(rs, days)
        out[v] = {k: m[k] for k in ("ann", "sharpe", "mdd", "vol", "total")}
        if full:
            out[v]["years"] = m["years"]
            out[v]["ex_best"] = P.without_best_year(rs, days)["ann"]
    return out


def gate_line(pool: P.Pool, start: int, end: int) -> list[float]:
    """The engine's total weight each day start .. end - 2: 0.8, or 0.24 under the line."""
    return [W.gross_on(pool, GEN5, REGIME, t) for t in range(start, end - 1)]


def priced(adj: list, g0: int, g1: int) -> list[float]:
    """A series that starts inside the calendar, made safe to index: before its first close it stands still (those
    days must lie outside the window that is read)."""
    if adj[g0] is None or adj[g1] is None:
        raise ValueError("the fund has no price at the ends of the window")
    first = next(x for x in adj if x is not None)
    return [first if x is None else x for x in adj]


def versus_fund(run: dict, px: list[float], dates: list[str], g0: int, g1: int) -> dict:
    """A run against its own total exposure held in another fund (same expression as against SPY), both costs."""
    s, days, out = run["start"], dates[g0 + 1: g1 + 1], {}
    for ck, c in COSTS:
        ref = O.spy_same_exposure(run, px, c)
        out[ck] = {}
        for v, _ in VERSIONS:
            g = gap_stat(run["net"][ck][v][g0 - s: g1 - s], ref[v][g0 - s: g1 - s], days)
            out[ck][v] = {"ann": g["ann"], "t": g["t"], "fund_ann": Q.plain(ref[v][g0 - s: g1 - s], days)["ann"]}
    return out


def carriers(pool: P.Pool, runs: list[dict], g0: int, g1: int, top: int = 5) -> dict:
    """Which names made the result, same-close timing before costs, averaged over the runs: the days a name was
    held and the sum of weight x its return on those days."""
    held: dict[str, float] = {}
    made: dict[str, float] = {}
    for run in runs:
        s = run["start"]
        for i in range(g0 - s, g1 - s):
            for name, w in run["weights"][i].items():
                held[name] = held.get(name, 0.0) + 1 / len(runs)
                made[name] = made.get(name, 0.0) + w * P.step(pool.get(name), s + i) / len(runs)
    order = sorted(made, key=lambda x: (-made[x], x))
    total = sum(made.values())
    return {"names": len(made), "total": total, "days": g1 - g0,
            "top": [{"name": x, "days": held[x], "made": made[x], "share": made[x] / total if total else 0.0} for x in order[:top]],
            "bottom": [{"name": x, "days": held[x], "made": made[x]} for x in order[-2:]],
            "top_share": sum(made[x] for x in order[:top]) / total if total else 0.0}


# ---- the lines, mechanically ----
def line_a(shu: dict, jia: dict) -> dict:
    """(7): research_fewer_switches.passes on shu's medians over the offsets: in each timing the annual return a
    point or more above jia's and the drawdown not three points or more deeper; both timings."""
    if (W.ANN_LINE, W.DD_LINE) != (ANN_LINE, DD_LINE):
        raise RuntimeError("research_fewer_switches.passes no longer carries item 46's two numbers")
    return W.passes({v: {"ann": shu[v]["ann"], "mdd": shu[v]["mdd"]} for v, _ in VERSIONS},
                    {v: {"ann": jia[v]["ann"], "mdd": jia[v]["mdd"]} for v, _ in VERSIONS})


def line_b(shu: dict) -> dict:
    """(8): the median over the offsets of the mean daily difference to the same exposure in SPY x 252, the smaller
    of the two timings, above zero."""
    out = {v: shu[v]["vs_spy"]["ann"] for v, _ in VERSIONS}
    out["worse"] = min(out[v] for v, _ in VERSIONS)
    out["ok"] = out["worse"] > 0
    return out


def decide(a: dict[str, bool], b: dict[str, bool]) -> dict:
    """a, b: pool -> passed. (a) needs every pool, (b) at least NEED_B of them."""
    pa, pb = all(a.values()), sum(b.values()) >= NEED_B
    return {"a": pa, "b": pb, "a_pools": dict(a), "b_pools": dict(b), "b_count": sum(b.values()),
            "reading": SECOND if pa and pb else LEAD if pa or pb else DROPPED}


# ---- the old pages ----
def against_old(pools: dict, old22: dict, old15: dict) -> dict:
    """jia at 0.05% must be the earlier pages' number for number: E13 and pool four in experiment 22's file, pool
    three in experiment 15's."""
    gaps = {}
    for pk, sk in (("E13", "seg1"), ("p4", "seg2")):
        g = 0.0
        for sl, _ in SLICES:
            mine, old = pools[pk]["jia"]["windows"][sl]["c5"], old22["segments"][sk]["pools"][pk]["lines"]["jia"]["windows"][sl]["c1"]
            g = max([g] + [abs(mine[k] - old[k]) for k in ("turnover_year", "exposure", "names", "cost_year")]
                    + [abs(mine[v][k] - old[v][k]) for v, _ in VERSIONS for k in ("ann", "sharpe", "mdd", "vol", "total")])
        gaps[pk] = g
    g = 0.0
    for sl, _ in SLICES:
        mine, old = pools["p3"]["jia"]["windows"][sl]["c5"], old15["pools"]["p3"]["table"][sl]
        g = max([g, abs(mine["turnover_year"] - old["turnover_year"])]
                + [abs(mine[v][k] - old[v][k]) for v, _ in VERSIONS for k in ("ann", "sharpe", "mdd", "vol", "total")])
    gaps["p3"] = g
    bad = {k: x for k, x in gaps.items() if x > P.TOL}
    if bad:
        raise RuntimeError(f"jia is not the earlier pages' jia: off by {bad}")
    return gaps


# ---- one pool ----
_CTX: dict = {}


def _job(job: tuple) -> dict:
    pk, kind, arg = job
    pool, start, end, spy = _CTX[pk]
    if kind == "jia":
        run = W.daily(pool, GEN5, start, end)
        out = finish(pool, {"weights": run["weights"], "start": start}, spy)
        out["walk"] = {"same": run["same"], "late": run["late"], "turn": run["turn"]}
        out["dead"] = run["dead"]
        return out
    if kind == "lb":
        return finish(pool, {"weights": daily_lookback(pool, GEN5, start, end)["weights"], "start": start}, spy)
    if kind == "slow":
        return slow(pool, start, end, arg, I.MEASURED)
    tenths, most = {"shu": (TENTHS, MOST), **{k: (a, b) for k, a, b in WIDTHS}}[kind]
    return finish(pool, textbook(pool, start, end, arg, tenths=tenths, most=most), spy)


def load_pools(fetched: list | None = None) -> dict:
    """The three pools on their calendars, with MTUM beside them. Nothing is fetched."""
    fetched = [] if fetched is None else fetched
    seg1 = W.segment_one(fetched)
    seg2 = W.segment_two()
    if fetched:
        raise SystemExit(f"这一页不向外取数，却取了 {fetched}")
    p3 = O.pools_of(seg2["world"], seg2["start"], seg2["end"])["p3"]
    rows, _ = P.yahoo_rows("MTUM", W.ETF_CACHE)
    if not rows:
        raise SystemExit("research/pit-cache/yahoo-etf/MTUM.json 里没有行情")
    out = {}
    for pk, seg, pool in (("E13", seg1, seg1["pools"]["E13"]), ("p3", seg2, p3), ("p4", seg2, seg2["pools"]["p4"])):
        dates = seg["dates"]
        mt = P.make_series(len(dates), {d: i for i, d in enumerate(dates)}, rows)
        win = dict(seg["win"])
        if pk != "E13":
            win["to25"] = (win["all"][0], dates.index(TO25))
        g0m = max(win["all"][0], dates.index(MTUM_FROM) - 1) if pk == "E13" else win["all"][0]
        out[pk] = {"pool": pool, "dates": dates, "start": seg["start"], "end": seg["end"], "win": win,
                   "mtum": priced(mt.adj, g0m, win["all"][1]), "mtum_win": (g0m, win["all"][1])}
    return out


def study(pk: str, ctx: dict, got: dict) -> dict:
    """One pool's numbers from its finished runs. got: (kind, arg) -> run."""
    pool, dates, start, win = ctx["pool"], ctx["dates"], ctx["start"], ctx["win"]
    end = ctx["end"] + 1
    spy = pool.get(REGIME).adj
    jia, lb = got[("jia", 0)], got[("lb", 0)]
    chk = {"book_is_walk": max([abs(x - y) for v, _ in VERSIONS for x, y in zip(jia["net"]["c5"][v], jia["walk"][v])]
                               + [abs(x - y) for x, y in zip(jia["turn"], jia["walk"]["turn"])])}
    kinds = ["shu"] + ([k for k, _, _ in WIDTHS] if pk == "p3" else [])
    runs = {k: [got[(k, o)] for o in range(EVERY)] for k in kinds}
    main = runs["shu"][SLOW_OFFSET[pk]]
    chk["slow"] = W.worst_gap(got[("slow", SLOW_OFFSET[pk])], main["net"]["m"])
    chk["slow_offset"] = SLOW_OFFSET[pk]
    for k, x in chk.items():
        if k != "slow_offset" and x > TIGHT:
            raise RuntimeError(f"{pk}: check {k} failed ({x})")
    g0, g1 = win["all"]
    out: dict = {"name": f"{SHORT[pk]}（{LONG[pk]}）", "first": dates[g0 + 1], "last": dates[g1],
                 "run_from": dates[start], "split": dates[win["1"][1]], "days": g1 - g0, "check": chk}

    def windows(run: dict, base: dict | None) -> dict:
        return {sl: {ck: cell(run, ck, dates, a, b, base, full=(sl == "all")) for ck, _ in COSTS} for sl, (a, b) in win.items()}

    out["jia"] = {"windows": windows(jia, None), "dead": [[dates[t], s] for t, s in jia["dead"]],
                  "episode": {v: episode(jia, "m", v, dates, g0, g1) for v, _ in VERSIONS}}
    out["lb"] = {"windows": windows(lb, jia)}
    for k in kinds:
        cells = [windows(r, jia) for r in runs[k]]
        counted = [p for r in runs[k] for p in r["picks"] if g0 <= p[0] < g1]
        sold = sorted({(dates[t], s) for r in runs[k] for t, s in r["sold"]})
        early = [p for r in runs[k] for p in r["picks"] if p[0] < g0]
        out[k] = {"windows": {sl: {ck: spread([c[sl][ck] for c in cells]) for ck, _ in COSTS} for sl in win},
                  "offsets": [{"offset": o, "sold": len(r["sold"]), "picks_counted": sum(g0 <= p[0] < g1 for p in r["picks"]),
                               **{v: {"ann": c["all"]["m"][v]["ann"], "sharpe": c["all"]["m"][v]["sharpe"], "mdd": c["all"]["m"][v]["mdd"],
                                      "vs_spy": c["all"]["m"][v]["vs_spy"]["ann"], "vs_jia": c["all"]["m"][v]["vs_jia"]["ann"]}
                                  for v, _ in VERSIONS}} for o, (r, c) in enumerate(zip(runs[k], cells))],
                  "picks": {"counted": len(counted), "rankable_min": min(p[1] for p in counted), "rankable_max": max(p[1] for p in counted),
                            "rankable_median": statistics.median(p[1] for p in counted), "taken_min": min(p[2] for p in counted),
                            "taken_max": max(p[2] for p in counted), "ties_at_cut": sum(p[3] for p in counted),
                            "before_window": len(early), "before_window_short": sum(p[2] < LEAST for p in early),
                            "short_in_window": sum(p[2] < LEAST for p in counted),
                            "offsets_short_on_first_day": sum(len(r["weights"][g0 - start]) < LEAST for r in runs[k])},
                  "sold_days": len(sold), "sold_sample": [list(x) for x in sold[:8]],
                  "episode": {v: common_episode([episode(r, "m", v, dates, g0, g1) for r in runs[k]]) for v, _ in VERSIONS}}
    gate = gate_line(pool, start, end)
    ctl = {ck: O.spy_same_exposure({"weights": [{REGIME: g} for g in gate], "start": start}, spy, c) for ck, c in COSTS}
    out["spy_gate"] = {"windows": {sl: {ck: flat(ctl[ck], dates, start, a, b, sl == "all") for ck, _ in COSTS} for sl, (a, b) in win.items()},
                       "shut_share": sum(g < TOTAL for g in gate[g0 - start: g1 - start]) / (g1 - g0),
                       "turnover_year": sum(abs(gate[i] - gate[i - 1]) for i in range(g0 - start, g1 - start)) / (g1 - g0) * 252}
    hold = [spy[t + 1] / spy[t] - 1 for t in range(start, end - 1)]
    out["spy_hold"] = flat({"same": hold, "late": hold}, dates, start, g0, g1, True)["same"]
    m0, m1 = ctx["mtum_win"]
    out["mtum"] = {"first": dates[m0 + 1], "last": dates[m1], "days": m1 - m0,
                   "jia": versus_fund(jia, ctx["mtum"], dates, m0, m1),
                   "shu": tree([versus_fund(r, ctx["mtum"], dates, m0, m1) for r in runs["shu"]], statistics.median)}
    base = out["jia"]["windows"]
    out["a"] = {ck: line_a(out["shu"]["windows"]["all"][ck]["median"], base["all"][ck]) for ck, _ in COSTS}
    out["b"] = {ck: line_b(out["shu"]["windows"]["all"][ck]["median"]) for ck, _ in COSTS}
    out["halves"] = {sl: {ck: {"a": line_a(out["shu"]["windows"][sl][ck]["median"], base[sl][ck]),
                               "b": line_b(out["shu"]["windows"][sl][ck]["median"])} for ck, _ in COSTS} for sl in ("1", "2")}
    if pk == "p4":
        out["carriers"] = {"shu": carriers(pool, runs["shu"], g0, g1), "jia": carriers(pool, [jia], g0, g1)}
    return out


def build(ctxs: dict, procs: int = 1) -> dict:
    """Every run on every pool, the numbers, the two lines."""
    _CTX.clear()
    heavy, light = [], []
    for pk, c in ctxs.items():
        pool, start, end = c["pool"], c["start"], c["end"] + 1
        for t in range(start, end - 1):
            pool.cand(t)                        # memo filled before the workers fork
        _CTX[pk] = (pool, start, end, pool.get(REGIME).adj)
        heavy += [(pk, "jia", 0), (pk, "lb", 0)]
        light += [(pk, "slow", SLOW_OFFSET[pk])] + [(pk, "shu", o) for o in range(EVERY)]
        if pk == "p3":
            light += [(pk, k, o) for k, _, _ in WIDTHS for o in range(EVERY)]
    engine = momentum.momentum, momentum.target_weights, momentum.is_bullish
    got = dict(zip(heavy + light, R.pmap(_job, heavy, min(procs, len(heavy))) + R.pmap(_job, light, procs)))
    if engine != (momentum.momentum, momentum.target_weights, momentum.is_bullish):
        raise RuntimeError("the engine was not left as it was found")
    pools = {pk: study(pk, ctxs[pk], {(k, a): r for (p, k, a), r in got.items() if p == pk}) for pk in ctxs}
    verdict = {ck: decide({pk: pools[pk]["a"][ck]["ok"] for pk in pools}, {pk: pools[pk]["b"][ck]["ok"] for pk in pools}) for ck, _ in COSTS}
    return {"pools": pools, "verdict": verdict["m"], "verdict_at_005": verdict["c5"]}


CHOICES = [
    "「252 个交易日前也有价」= 这只自己的复权价序列那时已经开始（序列中间缺的天用前一天的价顶上）。E13 的起跑日是 1999-10-07，九个行业基金 1998-12-22 才上市，"
    "到 1999-12-22 才排得进：在那之前挑的日子，能排名的只有 SPY 和 DIA 两只，照 (3)「不够 4 只就有几只拿几只」各拿两成、一共四成仓。"
    "计入的第一天（2000-01-03）手上不足 4 只的起始日有几个，写在「自查」里；它们最晚到 2000 年 1 月的下一次挑就补齐。",
    "「四舍五入」用整数算（只数 × 2 ÷ 10，余数满 5 进一）；能排名的只数 × 0.2 的小数只会是 .0 .2 .4 .6 .8，碰不到正好一半。",
    "「一样高的按名字排」= 涨幅完全相等时字母靠前的排前面。三个名单上，第末名和下一名涨幅完全相等的情况一次也没有。",
    "「每只上限 0.2」只在不足 4 只时起作用（4 只时正好每只两成）。拿着的没价了卖掉以后，剩下的每只份额不变（分母还是挑的那天的只数）。"
    "这条规矩在三个名单上一次也没用上，只在造的数据上查过。",
    "(a) 的「中位数」是年化、最深回撤各自在 21 个起始日上取中位数，两个数可以来自不同的起始日；甲只有一条线。同一种成交时刻里比。",
    "(b)「同样仓位拿 SPY」拿的是书自己每天的总仓位（几乎每天都等于闸：八成或 24%），换仓位时收同样的成本；晚一天成交那一版，对照也晚一天。"
    "每个起始日先算「每天的差的平均 × 252」，再取中位数，再在两种成交时刻里取小的。E13 的 SPY 用雅虎复权价，池三、池四用仓库里那份价格文件的 SPY（和实验 15、22 一样）。",
    "最深回撤 = 计入期内、从计入第一天的净值 1 起算、扣完成本的净值线从最高点往下掉得最深的一次（引擎自己的算法）。",
    "「甲只换回看」：把引擎算涨幅的那一个函数在内存里换成「21 天前的价 ÷ 252 天前的价 − 1」，跑完换回去；别的全是引擎原样"
    "（200 日均线、RSI、取五只、同组最多两只、每天挑），所以「涨幅要大于 0」这一条也跟着改看新的涨幅，一只要有 253 根收盘才排得进。",
    "池三拿 10 只 / 30 只：能排名的只数 × 0.1（最多 10）/ × 0.3（最多 30），最少 4，同样四舍五入；每只 = 总仓位 ÷ 只数。",
    "对 MTUM：和对 SPY 同一个式子，只把 SPY 的收益换成 MTUM 的复权收益（基金自己的管理费已经在价里）。E13 只数 2013-05-01 以后落地的收益，池三、池四是全段。",
    "t = 每天的差的平均 ÷ 它的误差（Newey-West，21 天，和实验 26、27 同一个函数）；书的 t 是 21 个起始日各算各的、再取中位数。",
    "「去掉最好的一年」：(b) 是每个起始日去掉「每天的差」加起来最多的那个日历年，剩下的平均 × 252，再取中位数；"
    "(a) 是去掉书比甲多得最多的那一年（两边都去掉同一年），剩下的各自折成年化再相减，再取中位数。",
    "夏普 = 每天收益的平均 ÷ 波动 × √252，不减无风险利率；波动 = 每天收益的标准差 × √252。现金不计息。",
    "池四「是哪几只带出来的」：按当天收盘成交、不扣成本，每只每天的份额 × 它当天的涨跌，在计入期里加起来，21 个起始日取平均；「拿了几天」也是平均。",
]

LIMITS = [
    "E13 只有 13 只基金、拿 4 只，而且九个行业基金之间本来就连得紧：这一段答的是「在行业基金里轮换」，不是选股。",
    "池三、池四只盖 2018 年到 2026 年这一段九年，是同一段行情、同一份名单来源的两种切法，不是两次独立的检验；池四的 4 只里大半时间是同一批大型科技股。",
    "两次调仓之间份额会随涨跌漂开，回测里每天按目标份额算，漂开的那一点不买卖、也不收成本——甲、书都一样。",
    "价格是今天看到的复权价（按后来的拆股、分红调过）；当时的成分股里现在拿不到价的那些不在名单里（实验 15 数过，数字抄在「自查」里），结果偏乐观。"
    "池三、池四的名单每月月初按前一天为止的数据定，历年成分名单读自仓库外的一份公开数据（fja05680/sp500）。",
    "成本 0.0149% 是在模拟盘上量的，只有一个季度（2026 年 10 月到 12 月），大半是大基金和最大的几家公司；真钱的成本没量过。全段用的是同一个数；成本越高对换得少的书越有利（0.05% 那一版并排列了）。",
    "主账户的止损和单日亏损停手不在回测里（和以前的回测一样）。",
    "参数是文献里的老样子，不是在这三个名单上挑的；但文献看过这些年份，尤其是 2018 年以前——「没看过」说的只是这套做法没在这三个名单上算过。",
    "甲的第 5 代参数是 2026-12-12 每周搜索换上的，搜的价格包含池三、池四这几年：甲在这两个名单上沾了回头看的光，书没有。g 小节后面有一张只数到 2025 年底的表。",
    "(b) 量的是每天的差的平均，不扣波动的拖累：波动大的做法在这个数上占便宜。夏普、最深回撤、按复利算的年化都并排列了，要一起看。",
    "「只描述」的表是算完以后看的，不拿来当规则；书的 t 都不大，三个名单也不是三次独立的试验。",
]


def assemble(built: dict, gaps: dict, data: dict) -> dict:
    return {"day": DAY,
            "question": "主账户的选股换成教科书动量（看 252 到 21 个交易日前的涨幅、每 21 个交易日挑一次、拿前两成），在三个没用它算过的名单上比不比得过现在的规则",
            "written": "notes/experiments.md 待做 46（线，12-29 21:56）和记录表每日实验 28 那一行（口径 (1)–(8)，12-30 20:41），都在算教科书这一版之前",
            "lines46": LINES46, "choices_row": CHOICES_ROW,
            "params": {"jia": GEN5, "max_pos": CAP, "look": LOOK, "skip": SKIP, "every": EVERY, "tenths": TENTHS, "least": LEAST, "most": MOST,
                       "total": TOTAL, "bear_scale": momentum.BEAR_EXPOSURE_SCALE, "regime_sma": momentum.REGIME_SMA,
                       "costs": dict(COSTS), "widths": {k: [a, b] for k, a, b in WIDTHS}, "mtum_from": MTUM_FROM, "nw_lags": I.LAGS},
            "lines": {"ann": ANN_LINE, "mdd": DD_LINE, "need_b": NEED_B},
            **built,
            "selfcheck": {"jia_gap_to_old_pages": gaps, "tolerance": P.TOL, "old_pages": {"E13": EXP22.name, "p4": EXP22.name, "p3": EXP15.name}},
            "data": data, "choices": CHOICES, "limits": LIMITS}


def compute(procs: int) -> tuple[dict, str, str]:
    require_notes()
    for f in (EXP22, EXP15):
        if not f.exists():
            raise SystemExit(f"没有 {f.name}：甲要先对上那一页")
    ctxs = load_pools()
    built = build(ctxs, procs)
    old15 = json.loads(EXP15.read_text())
    gaps = against_old(built["pools"], json.loads(EXP22.read_text()), old15)
    data = {"missing_worst_exp15": old15["missing"]["worst"], "etf_cache": {"folder": "research/pit-cache/yahoo-etf", **P.file_digest(W.ETF_CACHE)},
            "yahoo_cache": {"folder": "research/pit-cache/yahoo", **P.file_digest(P.CACHE)},
            "prices_json": "research/blackbox/prices.json", "members": {**P.MEMBERS_SOURCE, "file": P.MEMBERS_CSV.name}}
    rep = json.loads(json.dumps(R.rounded(assemble(built, gaps, data), 10), ensure_ascii=False))
    return rep, json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n", report(rep)


# ---- the page ----


def _num(x: float, fmt: str) -> str:
    """A number for the page: a real minus sign, and never a negative zero."""
    t = format(x, fmt)
    if float(t) == 0:
        t = format(0.0, fmt)
    return t.replace("-", "−")


def p2(x: float, d: int = 2) -> str:
    """A difference in points, signed."""
    return _num(x * 100, f"+.{d}f")


def pc(x: float, d: int = 1) -> str:
    return _num(x * 100, f".{d}f") + "%"


def sg(x: float, d: int = 1) -> str:
    return _num(x * 100, f"+.{d}f") + "%"


def nm(x: float, d: int = 2) -> str:
    return _num(x, f".{d}f")


def n3(x: float) -> str:
    return nm(x, 3)


def two(a, b, f=p2) -> str:
    return f"{f(a)} / {f(b)}"


def depth(x: float, d: int = 2) -> str:
    """A gap between two drawdowns in words (negative = deeper)."""
    return f"深 {abs(x) * 100:.{d}f} 个点" if x < 0 else f"浅 {x * 100:.{d}f} 个点"


def yes(b: bool) -> str:
    return "过" if b else "没过"


def tiny(x: float) -> str:
    return f"不到 {TIGHT:g}" if x <= TIGHT else f"{x:.1e}"


def why_a(g: dict) -> str:
    """Which cells of line (a) fail on one pool, in words."""
    bits = []
    for v, vn in VERSIONS:
        if not g[v]["ann_ok"]:
            bits.append(f"{vn}成交年化只多 {abs(g[v]['ann_gap']) * 100:.2f} 个点" if g[v]["ann_gap"] > 0 else f"{vn}成交年化反而少 {abs(g[v]['ann_gap']) * 100:.2f} 个点")
        if not g[v]["dd_ok"]:
            bits.append(f"{vn}成交回撤{depth(g[v]['dd_gap'])}")
    return "，".join(bits)


def summary(rep: dict) -> str:
    Pn, V = rep["pools"], rep["verdict"]
    which = "只过了 (b)" if V["b"] else "只过了 (a)"
    head = {SECOND: "(a)、(b) 两条线都过了，照事先写的办：和「大盘加同一道闸」并排，当第二个选择，由用户定；主账户现在不动。",
            LEAD: f"两条线{which}，照事先写的办：记线索，不当第二个选择；主账户不动。",
            DROPPED: "(a)、(b) 两条线都没过，照事先写的办：放下，不再为换选股规则排实验；主账户不动。"}[V["reading"]]
    a_bits, b_bits, ts = [], [], []
    for pk, short, _ in POOLS:
        g = Pn[pk]["a"]["m"]
        a_bits.append(f"- {short}：年化比甲 {two(g['same']['ann_gap'], g['late']['ann_gap'])} 个点，最深回撤比甲{depth(g['same']['dd_gap'])} / {depth(g['late']['dd_gap'])}。"
                      + ("过。" if g["ok"] else f"没过：{why_a(g)}。"))
        b_bits.append(f"{short} {p2(Pn[pk]['b']['m']['worse'])}")
        ts += [Pn[pk]["shu"]["windows"]["all"]["m"]["median"][v]["vs_spy"]["t"] for v, _ in VERSIONS]
    out = [f"**结论：{head}**", "",
           f"**(a) 比现在的规则（甲）：{yes(V['a'])}。**线是三个名单、两种成交时刻，年化都要比甲高 1 个点以上，最深回撤不比甲深 3 个点以上。"
           f"三个名单过了 {sum(V['a_pools'].values())} 个。每格两个数 = 当天收盘成交 / 晚一天成交：", ""] + a_bits + ["",
           f"**(b) 比同样仓位拿 SPY：{yes(V['b'])}。**线是三个名单里至少两个每年多 > 0，两种成交时刻取小的。过了 {V['b_count']} 个：每年多 " + "、".join(b_bits) + " 个点。"
           f"这几个差都不稳：t（平均数除以它自己的误差，到 2 才算和 0 分得开）在 {nm(min(ts))} 到 {nm(max(ts))} 之间" + ("，没有一个到 2。" if max(ts) < 2 else "。")]
    return "\n".join(out)


def trade_off(rep: dict) -> str:
    """What one gets and gives up, in one paragraph, from the numbers."""
    Pn = rep["pools"]
    sh, dd, higher, deeper = [], [], 0, 0
    for pk, short, _ in POOLS:
        s, g = Pn[pk]["shu"]["windows"]["all"]["m"]["median"], Pn[pk]["spy_gate"]["windows"]["all"]["m"]
        higher += all(s[v]["sharpe"] > g[v]["sharpe"] for v, _ in VERSIONS)
        deeper += all(s[v]["mdd"] < g[v]["mdd"] for v, _ in VERSIONS)
        sh.append(f"{short} {two(s['same']['sharpe'], s['late']['sharpe'], n3)} 对 {two(g['same']['sharpe'], g['late']['sharpe'], n3)}")
        dd.append(f"{short} {two(s['same']['mdd'], s['late']['mdd'], pc)} 对 {two(g['same']['mdd'], g['late']['mdd'], pc)}")
    s4, g4, c4 = Pn["p4"]["shu"]["windows"]["all"]["m"]["median"]["same"], Pn["p4"]["spy_gate"]["windows"]["all"]["m"]["same"], Pn["p4"]["carriers"]["shu"]
    return ("**换来什么、丢掉什么。**(b) 那条线量的是多赚多少，不管颠簸。和「SPY 加同一道闸、总仓位八成」（一直拿 SPY，只照闸调仓位）并排，书在前、它在后，每格 = 当天收盘 / 晚一天："
            f"夏普 {'；'.join(sh)}——两种成交时刻都高过它的名单有 {higher} 个。最深回撤 {'；'.join(dd)}——两种成交时刻都比它深的名单有 {deeper} 个。"
            f"池四上书的年化高出一大截（当天收盘成交 {pc(s4['ann'])} 对 {pc(g4['ann'])}），是拿更大的颠簸换的：波动 {pc(s4['vol'])} 对 {pc(g4['vol'])}，"
            f"而且只拿 4 只，收益的 {c4['top_share']:.0%} 来自 " + "、".join(r["name"] for r in c4["top"]) + " 这五只（j 小节）。"
            "(b) 用的「每年多」是每天的差的平均，不扣波动的拖累，波动大的做法在这个数上占便宜，所以要和按复利算的年化、夏普、回撤一起看。")


def report(rep: dict) -> str:
    Pn, V, V5 = rep["pools"], rep["verdict"], rep["verdict_at_005"]
    cm, c5 = rep["params"]["costs"]["m"], rep["params"]["costs"]["c5"]

    def J(pk, ck="m", sl="all"):
        return Pn[pk]["jia"]["windows"][sl][ck]

    def S(pk, ck="m", sl="all", k="shu", which="median"):
        return Pn[pk][k]["windows"][sl][ck][which]

    def Lb(pk, ck="m", sl="all"):
        return Pn[pk]["lb"]["windows"][sl][ck]

    def G(pk, ck="m", sl="all"):
        return Pn[pk]["spy_gate"]["windows"][sl][ck]

    L = ["# 主账户的选股换成教科书动量，放到三个没用它算过的名单上，比不比得过现在的规则（12-30 晚，每日实验 28）", "",
         summary(rep), "", trade_off(rep), ""]
    same5 = V5["reading"] == V["reading"]
    L += [f"**成本换成 0.05%（只并排，不进判词）**：(a) {yes(V5['a'])}（过了 {sum(V5['a_pools'].values())} 个名单："
          + "、".join(f"{SHORT[pk]} {yes(V5['a_pools'][pk])}" for pk, _, _ in POOLS) + f"），(b) {yes(V5['b'])}（过了 {V5['b_count']} 个）→「{V5['reading']}」，"
          + ("和上面同一个去向。" if same5 else "和上面不是同一个去向——判词只认 0.0149% 那一版。")
          + "书换得少（一年换手：" + "、".join(f"{SHORT[pk]} 书 {S(pk)['turnover_year']:.1f} 倍对甲 {J(pk)['turnover_year']:.1f} 倍" for pk, _, _ in POOLS) + "），成本算得越高它越占便宜。", "",
          "查的是什么：两种挑法放在同一个名单上比。**甲** = 主账户现在的规则（引擎原样、第 5 代参数：看前 126 个交易日的涨幅，要收在自己 200 日均线上方、"
          "14 天 RSI 不到 80，取涨得最多的五只，同一组最多两只，每天重新挑）。**书** = 教科书上的动量：涨幅看「252 个交易日前到 21 个交易日前」"
          "（过去 12 个月、跳过最近一个月），不加别的筛选，涨幅是负的也照拿；每 21 个交易日挑一次，拿名单的前两成（最少 4 只、最多 20 只），每只一样多、单只不超过两成仓。"
          "两种的总仓位一样：八成；SPY 收在自己 200 日均线下方的日子降到 24%，每天看（下面叫「闸」）。书从哪一天数起有 21 种（起始日），全跑，每个数取中位数。", "",
          "三个名单：" + "；".join(f"**{Pn[pk]['name']}**，从 {Pn[pk]['run_from']} 起跑，计入 {Pn[pk]['first']} 到 {Pn[pk]['last']}（{Pn[pk]['days']:,} 个交易日）" for pk, _, _ in POOLS)
          + "。E13 不是我们挑的名单；池三每月按当时的成交额重排（SPY 在那里只管闸、不参加排名）；池四的形状和主账户自己的名单一样。"
          f"成本每边 {cm:.4%}（主账户真单量到的，判定用），{c5:.2%} 并排。「当天收盘」= 当天收盘算完、当天收盘成交；「晚一天」= 第二天收盘才成交。", "",
          "怎么读这几个数：「年化」是按复利折成一年的收益。「最深回撤」是净值从最高点往下掉得最深的一次。「夏普」是每天收益的平均除以它的波动、再折成一年，"
          "同样的颠簸换来的收益越多它越高（这里不减无风险利率）。「同样仓位拿 SPY」= 每天拿和这种做法一样多的仓位、全放 SPY，仓位变的时候收同样的成本。"
          "「每年多」= 每天的差的平均 × 252。「t」= 平均数除以它自己的误差（每天的差前后有牵连，误差按 21 天的牵连修正过），到 2 才算和 0 分得开。「个点」是百分点。", "",
          f"去向（事先写的）：(a)(b) 都过 → 和「大盘加同一道闸」并排，当第二个选择；只过一条 → 线索；都不过 → 放下，不再为换选股规则排实验。这次是「**{V['reading']}**」。", "",
          "事先写的线在 `notes/experiments.md` 待做 46，口径在记录表每日实验 28 那一行的 (1)–(8)，都是在这三个名单上算书之前写的，照做没有改。"
          "事先写的预感是「(a) 在池三、池四上不好说（2018 年以后动量基金和 SPY 差不多），E13 只有 13 只、拿 4 只，散得厉害」。实际 (a)："
          + "、".join(f"{SHORT[pk]} {yes(V['a_pools'][pk])}" for pk, _, _ in POOLS) + "。只研究：不下单，不改配置，不改交易代码。", ""]

    # (a)
    L += ["## (a) 书对现在的规则", "",
          f"线：年化差 ≥ +1.00 个点，而且最深回撤不比甲深 3.00 个点以上；三个名单、两种成交时刻都要过。书是 21 个起始日的中位数。成本每边 {cm:.4%}。", "",
          "| 名单 | 成交时刻 | 书：年化 | 甲：年化 | 差（个点） | 书：最深回撤 | 甲：最深回撤 | 回撤比甲 | 这一格 | 这个名单 |", "|---|---|---:|---:|---:|---:|---:|---|---|---|"]
    for pk, short, _ in POOLS:
        g = Pn[pk]["a"]["m"]
        for v, vn in VERSIONS:
            L.append(f"| {short} | {vn} | {pc(g[v]['ann'], 2)} | {pc(J(pk)[v]['ann'], 2)} | {p2(g[v]['ann_gap'], 4)} | {pc(g[v]['mdd'], 2)} | {pc(J(pk)[v]['mdd'], 2)} | "
                     f"{depth(g[v]['dd_gap'])} | {yes(g[v]['ok'])} | {yes(g['ok'])} |")
    L += ["", f"判：(a) **{yes(V['a'])}**。同一张表，成本换成 {c5:.2%}（只并排）：", "",
          "| 名单 | 年化差（当天收盘 / 晚一天，个点） | 回撤比甲（当天收盘 / 晚一天） | 这个名单 |", "|---|---|---|---|"]
    for pk, short, _ in POOLS:
        g = Pn[pk]["a"]["c5"]
        L.append(f"| {short} | {two(g['same']['ann_gap'], g['late']['ann_gap'])} | {depth(g['same']['dd_gap'])} / {depth(g['late']['dd_gap'])} | {yes(g['ok'])} |")

    # (b)
    L += ["", "## (b) 书对同样仓位拿 SPY", "",
          f"线：每年多（每天的差的平均 × 252，起始日取中位数，两种成交时刻取小的）> 0；三个名单至少过两个。单位是个点。", "",
          "| 成本 | 名单 | 当天收盘 | 晚一天 | 取小的 | t（当天收盘 / 晚一天） | 去掉最好的一年（当天收盘 / 晚一天） | 过没过 |", "|---|---|---:|---:|---:|---|---|---|"]
    for ck, _ in COSTS:
        for pk, short, _ in POOLS:
            b, s = Pn[pk]["b"][ck], S(pk, ck)
            L.append(f"| {COST_NAME[ck]} | {short} | {p2(b['same'], 4)} | {p2(b['late'], 4)} | {p2(b['worse'], 4)} | {two(s['same']['vs_spy']['t'], s['late']['vs_spy']['t'], nm)} | "
                     f"{two(s['same']['vs_spy']['ex_best'], s['late']['vs_spy']['ex_best'])} | {yes(b['ok'])} |")
    L += ["", f"判（成本 {cm:.4%}）：(b) **{yes(V['b'])}**（{V['b_count']} 个名单 > 0）。合起来：(a) {yes(V['a'])}、(b) {yes(V['b'])} →「**{V['reading']}**」。"
          "「去掉最好的一年」只描述：每个起始日去掉差加起来最多的那个日历年，看剩下的还是不是正的。", ""]

    # the trade-off table
    L += ["## 换来什么、丢掉什么（全段，成本每边 0.0149%）", "",
          "每格两个数 = 当天收盘成交 / 晚一天成交。书是 21 个起始日的中位数。「甲只换回看」见下面 b 小节。", "",
          "| 名单 | 做法 | 年化 | 夏普 | 波动 | 最深回撤 | 一年换手 | 一年成本 | 平均仓位 | 平均只数 |", "|---|---|---|---|---|---|---:|---:|---:|---:|"]
    for pk, short, _ in POOLS:
        rows = [("书（中位数）", S(pk)), ("甲", J(pk)), ("甲只换回看", Lb(pk))]
        for name, x in rows:
            L.append(f"| {short} | {name} | {two(x['same']['ann'], x['late']['ann'], pc)} | {two(x['same']['sharpe'], x['late']['sharpe'], nm)} | {two(x['same']['vol'], x['late']['vol'], pc)} | "
                     f"{two(x['same']['mdd'], x['late']['mdd'], pc)} | {x['turnover_year']:.1f} 倍 | {x['cost_year'] * 100:.2f} 个点 | {x['exposure']:.1%} | {x['names']:.1f} |")
        g, h = G(pk), Pn[pk]["spy_hold"]
        L.append(f"| {short} | SPY 加同一道闸、八成 | {two(g['same']['ann'], g['late']['ann'], pc)} | {two(g['same']['sharpe'], g['late']['sharpe'], nm)} | {two(g['same']['vol'], g['late']['vol'], pc)} | "
                 f"{two(g['same']['mdd'], g['late']['mdd'], pc)} | {Pn[pk]['spy_gate']['turnover_year']:.1f} 倍 | — | — | 1 |")
        L.append(f"| {short} | SPY 一直拿着、满仓 | {pc(h['ann'])} | {nm(h['sharpe'])} | {pc(h['vol'])} | {pc(h['mdd'])} | 0 | — | 100% | 1 |")
    L += ["", "闸关着的日子占：" + "，".join(f"{SHORT[pk]} {Pn[pk]['spy_gate']['shut_share']:.0%}" for pk in ("E13", "p3")) + "（池四和池三是同一段）。", ""]

    # described only
    L += ["## 只描述（不进判词）", "", "### a. 甲对同样仓位拿 SPY", "",
          "| 名单 | 成本 | 每年多（当天收盘 / 晚一天，个点） | t |", "|---|---|---|---|"]
    for pk, short, _ in POOLS:
        for ck, _ in COSTS:
            j = J(pk, ck)
            L.append(f"| {short} | {COST_NAME[ck]} | {two(j['same']['vs_spy']['ann'], j['late']['vs_spy']['ann'])} | {two(j['same']['vs_spy']['t'], j['late']['vs_spy']['t'], nm)} |")
    L += ["", "### b. 甲只把回看换成「252 到 21 个交易日前」（别的筛选照旧，每天挑）", "",
          f"成本每边 {cm:.4%}。「每年比甲多」= 每天的差的平均 × 252。", "",
          "| 名单 | 年化 | 甲的年化 | 年化差（个点） | 每年比甲多（个点） | t | 最深回撤 | 回撤比甲 | 对同样仓位拿 SPY 每年多 | 一年换手 |", "|---|---|---|---|---|---|---|---|---|---:|"]
    for pk, short, _ in POOLS:
        x, j = Lb(pk), J(pk)
        L.append(f"| {short} | {two(x['same']['ann'], x['late']['ann'], pc)} | {two(j['same']['ann'], j['late']['ann'], pc)} | "
                 f"{two(x['same']['ann'] - j['same']['ann'], x['late']['ann'] - j['late']['ann'])} | {two(x['same']['vs_jia']['ann'], x['late']['vs_jia']['ann'])} | "
                 f"{two(x['same']['vs_jia']['t'], x['late']['vs_jia']['t'], nm)} | {two(x['same']['mdd'], x['late']['mdd'], pc)} | "
                 f"{depth(x['same']['mdd'] - j['same']['mdd'], 1)} / {depth(x['late']['mdd'] - j['late']['mdd'], 1)} | {two(x['same']['vs_spy']['ann'], x['late']['vs_spy']['ann'])} | {x['turnover_year']:.1f} 倍 |")
    L += ["", "### c. 池三拿 10 只、20 只、30 只", "",
          f"成本每边 {cm:.4%}，各 21 个起始日的中位数。「同两条线」是把 (a)(b) 原样套在这一行上，只看个大概。", "",
          "| 拿几只 | 年化 | 年化比甲（个点） | 最深回撤 | 回撤比甲 | 夏普 | 对同样仓位拿 SPY 每年多（个点） | 同两条线：(a) / (b) |", "|---|---|---|---|---|---|---|---|"]
    for k, name in (("top10", "10 只（前一成）"), ("shu", "20 只（前两成，线里用的）"), ("top30", "30 只（前三成）")):
        x, j = S("p3", k=k), J("p3")
        a, b = line_a(x, j), line_b(x)
        L.append(f"| {name} | {two(x['same']['ann'], x['late']['ann'], pc)} | {two(a['same']['ann_gap'], a['late']['ann_gap'])} | {two(x['same']['mdd'], x['late']['mdd'], pc)} | "
                 f"{depth(a['same']['dd_gap'], 1)} / {depth(a['late']['dd_gap'], 1)} | {two(x['same']['sharpe'], x['late']['sharpe'], nm)} | {two(b['same'], b['late'])} | {yes(a['ok'])} / {yes(b['ok'])} |")
    L += ["", "### d. 对动量基金 MTUM（同样仓位拿 MTUM）", "",
          f"MTUM 是一只照动量选股的现成基金。成本每边 {cm:.4%}；每格 = 当天收盘 / 晚一天。", "",
          "| 名单 | 数哪一段 | 书每年多（个点） | t | 甲每年多（个点） | t | 同样仓位拿 MTUM 的年化（书的仓位） |", "|---|---|---|---|---|---|---|"]
    for pk, short, _ in POOLS:
        m = Pn[pk]["mtum"]
        s, j = m["shu"]["m"], m["jia"]["m"]
        L.append(f"| {short} | {m['first']} 到 {m['last']}（{m['days']:,} 天） | {two(s['same']['ann'], s['late']['ann'])} | {two(s['same']['t'], s['late']['t'], nm)} | "
                 f"{two(j['same']['ann'], j['late']['ann'])} | {two(j['same']['t'], j['late']['t'], nm)} | {two(s['same']['fund_ann'], s['late']['fund_ann'], pc)} |")
    L += ["", "### e. 每天的差：书减甲、书减同样仓位的 SPY", "",
          "每年多（个点）和它的 t，起始日的中位数；每格 = 当天收盘 / 晚一天。书减甲的「每年多」是每天的差的平均，和 (a) 里按复利算的年化差不是同一个数。", "",
          "| 名单 | 成本 | 书减甲：每年多 | t | 书减同样仓位的 SPY：每年多 | t |", "|---|---|---|---|---|---|"]
    for pk, short, _ in POOLS:
        for ck, _ in COSTS:
            s = S(pk, ck)
            L.append(f"| {short} | {COST_NAME[ck]} | {two(s['same']['vs_jia']['ann'], s['late']['vs_jia']['ann'])} | {two(s['same']['vs_jia']['t'], s['late']['vs_jia']['t'], nm)} | "
                     f"{two(s['same']['vs_spy']['ann'], s['late']['vs_spy']['ann'])} | {two(s['same']['vs_spy']['t'], s['late']['vs_spy']['t'], nm)} |")
    L += ["", "### f. 21 个起始日：最好 / 中位 / 最差", "",
          f"同一套做法，只是从哪一天数起不一样。成本每边 {cm:.4%}。", "",
          "| 名单 | 成交时刻 | 年化 | 甲 | 夏普 | 甲 | 最深回撤（最浅 / 中位 / 最深） | 甲 | 对同样仓位拿 SPY 每年多（个点） | 年化比甲高 1 个点以上的起始日 | 对 SPY 每年多 > 0 的起始日 |",
          "|---|---|---|---:|---|---:|---|---:|---|---:|---:|"]
    for pk, short, _ in POOLS:
        offs = Pn[pk]["shu"]["offsets"]
        for v, vn in VERSIONS:
            mx, md, mn, j = S(pk, which="max")[v], S(pk)[v], S(pk, which="min")[v], J(pk)[v]
            L.append(f"| {short} | {vn} | {pc(mx['ann'])} / {pc(md['ann'])} / {pc(mn['ann'])} | {pc(j['ann'])} | {nm(mx['sharpe'])} / {nm(md['sharpe'])} / {nm(mn['sharpe'])} | {nm(j['sharpe'])} | "
                     f"{pc(mx['mdd'])} / {pc(md['mdd'])} / {pc(mn['mdd'])} | {pc(j['mdd'])} | {p2(mx['vs_spy']['ann'])} / {p2(md['vs_spy']['ann'])} / {p2(mn['vs_spy']['ann'])} | "
                     f"{sum(o[v]['ann'] - j['ann'] >= ANN_LINE for o in offs)} / {len(offs)} | {sum(o[v]['vs_spy'] > 0 for o in offs)} / {len(offs)} |")
    L += ["", "最深的那一次回撤是哪一段（从最高那天到最低那天；书列的是最多起始日共有的那一段）：", "",
          "| 名单 | 做法 | 成交时刻 | 从 | 到 | 掉了多少（书：这几个起始日的中位数） | 几个起始日是这一段 | 那段时间拿过的 | 那段时间最低的总仓位 |", "|---|---|---|---|---|---:|---:|---|---:|"]
    for pk, short, _ in POOLS:
        for name, eps, many in (("书", Pn[pk]["shu"]["episode"], True), ("甲", Pn[pk]["jia"]["episode"], False)):
            for v, vn in VERSIONS:
                e = eps[v]
                held = "、".join(e["names"][:8]) + (f" 等 {len(e['names'])} 只" if len(e["names"]) > 8 else "")
                L.append(f"| {short} | {name} | {vn} | {e['peak']} | {e['trough']} | {pc(e['mdd'])} | {str(e['offsets']) + ' / ' + str(e['of']) if many else '—'} | {held} | {e['least_exposure']:.0%} |")
    L += ["", "### g. 逐年（当天收盘成交，成本每边 0.0149%；书是各起始日的中位数）", ""]
    for pk, short, _ in POOLS:
        ys, yj, yg = S(pk)["same"]["years"], J(pk)["same"]["years"], G(pk)["same"]["years"]
        L += [f"**{Pn[pk]['name']}**", "", "| 年份 | 书 | 甲 | SPY 加同一道闸 | 书减甲（个点） | 书减 SPY 加闸（个点） |", "|---|---:|---:|---:|---:|---:|"]
        for y in ys:
            L.append(f"| {y} | {sg(ys[y])} | {sg(yj[y])} | {sg(yg[y])} | {p2(ys[y] - yj[y], 1)} | {p2(ys[y] - yg[y], 1)} |")
        L += ["", f"{len(ys)} 年里书比甲高的 {sum(ys[y] > yj[y] for y in ys)} 年，比「SPY 加同一道闸」高的 {sum(ys[y] > yg[y] for y in ys)} 年；甲比「SPY 加同一道闸」高的 {sum(yj[y] > yg[y] for y in ys)} 年。", ""]
    late = [(pk, short) for pk, short, _ in POOLS if "to25" in Pn[pk]["jia"]["windows"]]
    if late:
        L += ["**只数到 2025 年底（这张表是看到上面的数以后加的）。**甲的第 5 代参数是 2026-12-12 在包含这几年的价格上挑出来的，2026 年甲在池三 +71%、在池四 +24%，有多少是参数回头看带来的分不开，所以把 2026 年整年去掉再摆一遍。"
              f"成本每边 {cm:.4%}；每格 = 当天收盘 / 晚一天。", "",
              "| 名单 | 做法 | 年化 | 夏普 | 最深回撤 | 对同样仓位拿 SPY 每年多（个点） |", "|---|---|---|---|---|---|"]
        for pk, short in late:
            s, j, g = S(pk, sl="to25"), J(pk, sl="to25"), G(pk, sl="to25")
            for name, x in (("书（中位数）", s), ("甲", j)):
                L.append(f"| {short} | {name} | {two(x['same']['ann'], x['late']['ann'], pc)} | {two(x['same']['sharpe'], x['late']['sharpe'], nm)} | {two(x['same']['mdd'], x['late']['mdd'], pc)} | "
                         f"{two(x['same']['vs_spy']['ann'], x['late']['vs_spy']['ann'])} |")
            L.append(f"| {short} | SPY 加同一道闸、八成 | {two(g['same']['ann'], g['late']['ann'], pc)} | {two(g['same']['sharpe'], g['late']['sharpe'], nm)} | {two(g['same']['mdd'], g['late']['mdd'], pc)} | — |")
        L.append("")
    L += ["### h. 去掉最好的一年", "",
          f"成本每边 {cm:.4%}；每格 = 当天收盘 / 晚一天。前三栏是各自去掉自己最好的那个日历年以后的年化；后两栏是两条线去掉最好一年以后的样子（口径见「口径里补的几条」）。", "",
          "| 名单 | 书：年化 | 甲：年化 | SPY 加同一道闸：年化 | (a) 的年化差（个点） | (b) 的每年多（个点） |", "|---|---|---|---|---|---|"]
    for pk, short, _ in POOLS:
        s, j, g = S(pk), J(pk), G(pk)
        L.append(f"| {short} | {two(s['same']['ex_best'], s['late']['ex_best'], pc)} | {two(j['same']['ex_best'], j['late']['ex_best'], pc)} | {two(g['same']['ex_best'], g['late']['ex_best'], pc)} | "
                 f"{two(s['same']['gap_ex_best'], s['late']['gap_ex_best'])} | {two(s['same']['vs_spy']['ex_best'], s['late']['vs_spy']['ex_best'])} |")
    L += ["", "### i. 前后两半", "",
          f"成本每边 {cm:.4%}；每格 = 当天收盘 / 晚一天。「同两条线」是把 (a)(b) 原样套在这一半上，只描述。", "",
          "| 名单 | 哪一半 | 书：年化 | 甲：年化 | 年化差（个点） | 回撤比甲 | 对同样仓位拿 SPY 每年多（个点） | 同两条线：(a) / (b) |", "|---|---|---|---|---|---|---|---|"]
    for pk, short, _ in POOLS:
        spans = {"1": f"{Pn[pk]['first'][:4]} 到 {Pn[pk]['split'][:4]}", "2": f"{int(Pn[pk]['split'][:4]) + 1} 到 {Pn[pk]['last'][:7]}"}
        for sl in ("1", "2"):
            h, s, j = Pn[pk]["halves"][sl]["m"], S(pk, sl=sl), J(pk, sl=sl)
            a, b = h["a"], h["b"]
            L.append(f"| {short} | {spans[sl]} | {two(s['same']['ann'], s['late']['ann'], pc)} | {two(j['same']['ann'], j['late']['ann'], pc)} | {two(a['same']['ann_gap'], a['late']['ann_gap'])} | "
                     f"{depth(a['same']['dd_gap'], 1)} / {depth(a['late']['dd_gap'], 1)} | {two(b['same'], b['late'])} | {yes(a['ok'])} / {yes(b['ok'])} |")
    c = Pn["p4"]["carriers"]
    L += ["", "### j. 池四：书是哪几只带出来的", "",
          "池四的形状就是主账户自己的名单，书在这里只拿 4 只、每只两成，是很集中的一本账。按当天收盘成交、不扣成本，每只每天的份额 × 它当天的涨跌，在计入期里加起来（个点，不是复利），21 个起始日取平均。", "",
          "| 做法 | 名次 | 代码 | 平均拿了几天 | 加起来贡献（个点） | 占全部 |", "|---|---:|---|---:|---:|---:|"]
    for k, name in (("shu", "书"), ("jia", "甲")):
        for i, r in enumerate(c[k]["top"], 1):
            L.append(f"| {name} | {i} | {r['name']} | {r['days']:.0f} | {p2(r['made'], 1)} | {r['share']:.0%} |")
    L += ["", "；".join(f"{name}：计入期 {c[k]['days']:,} 天里拿过 {c[k]['names']} 只，全部加起来 {p2(c[k]['total'], 1)} 个点，前五只占 {c[k]['top_share']:.0%}；"
                      f"拖得最多的两只是 " + "、".join(f"{r['name']}（{p2(r['made'], 1)}）" for r in reversed(c[k]["bottom"])) for k, name in (("shu", "书"), ("jia", "甲"))) + "。", ""]

    # choices, checks, limits, rerun
    L += ["## 口径里补的几条（(1)–(8) 没写到的地方）", ""] + [f"- {x}" for x in rep["choices"]]
    g = rep["selfcheck"]["jia_gap_to_old_pages"]
    e = Pn["E13"]["shu"]["picks"]
    mw = rep["data"].get("missing_worst_exp15")
    L += ["", "## 自查", "",
          f"- 甲按 0.05% 算的数和以前两页逐项对得上：E13、池四对 `research/{rep['selfcheck']['old_pages']['E13']}`（全段和前后两半的年化、夏普、波动、最深回撤、总收益、换手、平均仓位、平均只数），"
          f"池三对 `research/{rep['selfcheck']['old_pages']['p3']}`（年化、夏普、波动、最深回撤、总收益、换手）。最大差：E13 {g['E13']:.1e}、池三 {g['p3']:.1e}、池四 {g['p4']:.1e}"
          f"（那两页只留 6 位小数，容差 {rep['selfcheck']['tolerance']:g}）。",
          "- 这一页自己的记账（按份额算收益、换手、两种成交时刻）套在甲的份额上，和引擎那套回测逐日差：" + "、".join(f"{SHORT[pk]} {tiny(Pn[pk]['check']['book_is_walk'])}" for pk, _, _ in POOLS) + "。",
          "- 书另写了一遍（按名字、自己算闸、自己查有没有价、一次取一个最大的、自己四舍五入、自己记两种成交时刻），每个名单拿一个起始日逐日对净收益："
          + "、".join(f"{SHORT[pk]}（起始日 {Pn[pk]['check']['slow_offset']}）最大差{tiny(Pn[pk]['check']['slow'])}" for pk, _, _ in POOLS) + "。",
          "- 每次挑的时候能排名的只数（计入期内，全部起始日合计）：" + "；".join(
              f"{SHORT[pk]} {Pn[pk]['shu']['picks']['rankable_min']} 到 {Pn[pk]['shu']['picks']['rankable_max']} 只、拿 {Pn[pk]['shu']['picks']['taken_min']} 到 {Pn[pk]['shu']['picks']['taken_max']} 只"
              for pk, _, _ in POOLS) + "。并列正好落在第末名上的："
          + "、".join(f"{SHORT[pk]} {Pn[pk]['shu']['picks']['ties_at_cut']} 次" for pk, _, _ in POOLS) + "。",
          f"- E13 起跑早：计入期之前的 {e['before_window']} 个挑的日子里，{e['before_window_short']} 个能排名的不到 4 只（只有 SPY、DIA）；"
          f"计入的第一天手上不足 4 只的起始日有 {e['offsets_short_on_first_day']} 个（共 {EVERY} 个），计入期内每次挑都拿满 4 只（不足的 {e['short_in_window']} 次）。",
          "- 拿着的没价了、当天卖掉的（天 × 名字，全部起始日去重）：" + "、".join(f"{SHORT[pk]} {Pn[pk]['shu']['sold_days']}" for pk, _, _ in POOLS)
          + f"；池三拿 10 只 {Pn['p3']['top10']['sold_days']}、拿 30 只 {Pn['p3']['top30']['sold_days']}。甲拿着的名字价格到头的：" + "、".join(f"{SHORT[pk]} {len(Pn[pk]['jia']['dead'])} 次" for pk, _, _ in POOLS) + "。",
          *([f"- 池三、池四的名单只在拿得到价的成分股里排：实验 15 数过，最差的那个月初（{mw['day']}）当时的 {mw['members']} 只成分股里 {mw['missing']} 只现在拿不到价（{mw['share']:.1%}）；"
             "成交额最大的 100 只里缺几只没有单独数过。"] if mw else []),
          "- `--selftest`（造的数据）：不偷看未来；两次挑之间名字不动、份额每天跟着闸走；只数的算法（13 → 4、20 → 4、100 → 20、3 → 3）；拿着的没价了当天卖掉、空着等下次；"
          "只是离开名单的留到下次挑；埋好答案的数据上挑中该挑的；晚一天那一版等于同样的份额往后挪一天；一种做法减自己是 0；另写的一遍对得上，而且换一个起始日就对不上。",
          "", "## 不足", ""] + [f"- {x}" for x in rep["limits"]]
    L += ["", "## 怎么重跑", "",
          "`python3 -m hero.research_textbook_momentum`（写这一页和同名的 .json）、`--check`（重算、和两个文件逐项对，不写）、`--selftest`（先拿造的数据试，再在真实名单上把甲对回以前两页）。"
          f"不向外取数：价格缓存在 `research/pit-cache/`（不进仓库；ETF {rep['data']['etf_cache']['files']} 个文件，摘要 {rep['data']['etf_cache']['sha256']}；"
          f"个股 {rep['data']['yahoo_cache']['files']} 个，摘要 {rep['data']['yahoo_cache']['sha256']}），历年成分名单读自仓库外的一份克隆。纯 `python3`，四个进程半分钟左右。", ""]
    return "\n".join(L)


# ---- made-up data ----
def planted(n: int = 380, T: int = 300, bend_after: int | None = None) -> dict:
    """Closes on which the answer is known, on a list that changes. Thirteen names and SPY (which only rises, so
    the gate stays open and each of four names weighs 0.2). Ranked on day T by close[T - 21] / close[T - 252]:
      WIN   rises until T - 21, then falls 3% a day      -> first, though its last month is the worst of all
      G1 G2 fall a little                                -> second and third: a negative gain is taken too
      TA TB the same path, a little lower                -> a tie at the cut, TA by name
      G4 .. G9 fall faster; LATE falls fastest until T - 21 and then rises 5% a day: the largest gain over the
            whole year and over the last month, the smallest over "252 to 21 days ago" -> never taken
      NEW   starts on day T - 251: no price 252 days before T, so not ranked on day T; first on day T + 1
    G1 leaves the list on day T + 5 and keeps its price; G2's price ends on day T + 9. On the next picking day,
    T + 21, LATE's rise has moved into the window and it is second behind NEW. With `bend_after` every
    close after that day is changed and LATE's series is cut there."""
    from datetime import date, timedelta
    dates, d = [], date(2001, 1, 1)
    while len(dates) < n:
        if d.weekday() < 5:
            dates.append(d.isoformat())
        d += timedelta(days=1)
    k = T - SKIP
    path = {"WIN": lambda i: 50 * 1.004 ** min(i, k) * 0.97 ** max(0, i - k), "LATE": lambda i: 50 * 0.998 ** min(i, k) * 1.05 ** max(0, i - k),
            "G1": lambda i: 50 * 0.9999 ** i, "G2": lambda i: 50 * 0.9998 ** i, "TA": lambda i: 50 * 0.9995 ** i, "TB": lambda i: 50 * 0.9995 ** i,
            "NEW": lambda i: 20 * 1.01 ** (i - (T - LOOK + 1))}
    for j in range(4, 10):
        path[f"G{j}"] = lambda i, j=j: 50 * (1 - 0.0002 * j) ** i
    rng = random.Random(28)
    rows = {}
    for s, f in path.items():
        lo, hi = (T - LOOK + 1 if s == "NEW" else 0), (T + 10 if s == "G2" else n)
        rows[s] = [(dates[i], f(i), 1e6, f(i)) for i in range(lo, hi)]
        if bend_after is not None:
            rows[s] = [(d_, c, v, a) if d_ <= dates[bend_after] else (d_, c * (x := rng.uniform(0.4, 1.8)), v, a * x) for d_, c, v, a in rows[s]]
    if bend_after is not None:
        rows["LATE"] = [r for r in rows["LATE"] if r[0] <= dates[bend_after]]
    everyone = frozenset(path)
    members = P.Members([(dates[0], everyone), (dates[T + 5], everyone - {"G1"})])
    world = P.World(dates, {REGIME: [100 * 1.0005 ** i for i in range(n)]}, members, rows_of=lambda y: (rows.get(y), y),
                    splits_of=lambda y: [], renames={}, unusable={}, same={})
    return {"world": world, "pool": P.Pool(world, "members", own={REGIME: world.fixed[REGIME]}), "dates": dates, "T": T, "start": T - 2 * EVERY, "end": n}


def synth_ctxs() -> dict:
    """Three made-up pools shaped like the real ones: thirteen funds with SPY among them, a monthly list with SPY
    only as the gate, a monthly list with SPY among its funds."""
    seg = W.synth_segment()
    world, _ = P.synth_world()
    monthly = P.monthly_pools(world, 300, world.n - 1, size=8)
    own = {REGIME: world.fixed[REGIME]}
    n = world.n
    win2 = {"all": (330, n - 2), "1": (330, 700), "2": (700, n - 2)}
    out = {"E13": {"pool": seg["pools"]["E13"], "dates": seg["dates"], "start": seg["start"], "end": seg["end"], "win": dict(seg["win"])},
           "p3": {"pool": P.Pool(world, "monthly", own=own, monthly=monthly), "dates": world.dates, "start": 300, "end": n - 2, "win": win2},
           "p4": {"pool": P.Pool(world, "monthly", own=own, monthly=monthly, top=5, etfs=[REGIME]), "dates": world.dates, "start": 300, "end": n - 2, "win": win2}}
    for c in out.values():
        g0, g1 = c["win"]["all"]
        spy = c["pool"].get(REGIME).adj
        c["mtum"] = priced([None] * (g0 - 5) + [x * 1.0001 ** i for i, x in enumerate(spy[g0 - 5:])], g0, g1)
        c["mtum_win"] = (g0, g1)
    return out


def between_picks(pool: P.Pool, run: dict, start: int, end: int, offset: int, tenths: int = TENTHS, most: int = MOST) -> dict:
    """What (4) and (5) say, read off a run's weights without the function that made them."""
    picking = set(W.pick_days(start, end, EVERY, offset))
    bad = moved = dropped = 0
    m = 0
    for i, w in enumerate(run["weights"]):
        t, prev = start + i, run["weights"][i - 1] if i else {}
        g = W.gross_on(pool, GEN5, REGIME, t)
        if t < start + offset:
            bad += w != {}
            continue
        if t in picking:
            m = len(w)
            bad += m != how_many(len(rankable(pool, t)), tenths, LEAST, most)
        else:
            gone = {s for s in prev if not P.has_price(pool.get(s), t)}
            dropped += len(gone)
            bad += set(w) != set(prev) - gone
            moved += bool(w) and g != W.gross_on(pool, GEN5, REGIME, t - 1)
        bad += any(x != min(g / m, CAP) for x in w.values())
    return {"bad": bad, "gate_moved": moved, "dropped": dropped}


def _raises(fn) -> bool:
    try:
        fn()
    except (ValueError, RuntimeError):
        return True
    return False


def selftest(real: bool = True, procs: int = 1) -> int:
    fails = []

    def ok(name: str, cond: bool, note="") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + str(note) if note != '' and not cond else ''}")
        if not cond:
            fails.append(name)

    # a. the counting rule
    ok("a. a fifth, rounded half up, at least 4, at most 20, never more than there are (13 -> 4, 20 -> 4, 100 -> 20, 3 -> 3)",
       [how_many(n) for n in (13, 20, 100, 3, 0, 4, 22, 23, 27, 28, 97, 98, 101, 500)] == [4, 4, 20, 3, 0, 4, 4, 5, 5, 6, 19, 20, 20, 20]
       and [how_many(n, 1, LEAST, 10) for n in (100, 94, 95, 30, 3)] == [10, 9, 10, 4, 3] and [how_many(n, 3, LEAST, 30) for n in (100, 95, 85, 5)] == [30, 29, 26, 4]
       and _raises(lambda: how_many(-1)) and _raises(lambda: how_many(5, 0)))

    # b. planted data: the true winner, the tie, the late starter, the name that left the list, the price that ended
    pl = planted()
    pool, T, s, e = pl["pool"], pl["T"], pl["start"], pl["end"]
    run = textbook(pool, s, e, 0)
    at = lambda t: run["weights"][t - s]
    gains = dict((n_, g) for g, n_ in rankable(pool, T))
    ok("b. on planted data the names with the largest gain from 252 to 21 days ago are taken, a negative gain too, a tie by name",
       list(at(T)) == ["WIN", "G1", "G2", "TA"] and all(x == 0.2 for x in at(T).values()) and gains["G1"] < 0 and gains["TA"] == gains["TB"]
       and [p for p in run["picks"] if p[0] == T] == [[T, 12, 4, True]] and min(gains, key=gains.get) == "LATE"
       and pool.get("LATE").adj[T] / pool.get("LATE").adj[T - LOOK] == max(pool.get(x).adj[T] / pool.get(x).adj[T - LOOK] for x in gains)
       and pool.get("WIN").adj[T] / pool.get("WIN").adj[T - SKIP] == min(pool.get(x).adj[T] / pool.get(x).adj[T - SKIP] for x in gains), at(T))
    ok("b. a name whose series had not begun 252 days earlier is not ranked that day and is ranked the day after; SPY is not ranked where it is only the gate",
       "NEW" not in gains and REGIME not in gains and REGIME in pool.cand(T) and list(textbook(pool, s, e, 1)["weights"][T + 1 - s])[0] == "NEW")
    ok("c. a name that only left the list is kept until the next pick, then dropped",
       "G1" not in pool.cand(T + 5) and P.has_price(pool.get("G1"), T + 20) and all("G1" in at(t) for t in range(T, T + EVERY)) and "G1" not in at(T + EVERY))
    ok("c. a held name that loses its price is sold that day; its share stays empty until the next pick and the others do not move",
       "G2" in at(T + 9) and all(at(t) == {"WIN": 0.2, "G1": 0.2, "TA": 0.2} for t in range(T + 10, T + EVERY)) and run["sold"] == [[T + 10, "G2"]]
       and list(at(T + EVERY)) == ["NEW", "LATE", "WIN", "TA"] and P.step(pool.get("G2"), T + 9) == 0.0, at(T + 10))
    bent = planted(bend_after=T)
    ok("d. nothing after the day is read (planted data: every later close changed, one series cut off)",
       textbook(bent["pool"], s, e, 0)["weights"][: T - s + 1] == run["weights"][: T - s + 1]
       and textbook(bent["pool"], s, e, 0)["weights"] != run["weights"])

    # d. look-ahead on the thirteen made-up funds
    seg = W.synth_segment()
    dates, start, end = seg["dates"], seg["start"], seg["end"] + 1
    e13 = seg["pools"]["E13"]
    t0 = 600
    rng = random.Random(3)
    d2, rows2 = W.synth_etfs()
    bent_rows = {x: [(d, c, v, a) if d <= dates[t0] else (d, round(c * rng.uniform(0.5, 1.6), 4), v, round(a * rng.uniform(0.5, 1.6), 4)) for d, c, v, a in rs]
                 for x, rs in rows2.items()}
    bent_rows["XLE"] = [r for r in bent_rows["XLE"] if r[0] <= dates[t0]]
    e13b = W.synth_segment(bent_rows, d2)["pools"]["E13"]
    cut = t0 - start + 1
    peek = all(textbook(e13, start, end, o, tenths=a, most=b)["weights"][:cut] == textbook(e13b, start, end, o, tenths=a, most=b)["weights"][:cut]
               for o in (0, 7, 20) for a, b in ((TENTHS, MOST), (1, 10), (3, 30)))
    peek &= daily_lookback(e13, GEN5, start, end)["weights"][:cut] == daily_lookback(e13b, GEN5, start, end)["weights"][:cut]
    ok("d. prices changed after a day (and one series cut off there) leave every earlier weight as it was: shu, the two widths, jia with the look-back swapped",
       peek and textbook(e13, start, end, 0)["weights"] != textbook(e13b, start, end, 0)["weights"])

    # e. between picks
    runs = [textbook(e13, start, end, o) for o in range(EVERY)]
    seen = [between_picks(e13, r, start, end, o) for o, r in enumerate(runs)]
    sold = {x for r in runs for _, x in r["sold"]}
    ok("e. flat before the first pick; between picks the names stay and every weight is min(gross of the day / names picked, 0.2); the gate moved (seen)",
       all(x["bad"] == 0 for x in seen) and sum(x["gate_moved"] for x in seen) > 0, seen[:3])
    ok("e. a series that ends and a gap inside a series both get a held name sold (seen), and nothing else does",
       {"XLP", "XLB"} <= sold and sum(x["dropped"] for x in seen) == sum(len(r["sold"]) for r in runs) > 0, sorted(sold))
    ok("e. the 21 offsets pick on different days, together on every day, and give 21 different runs; SPY is ranked where it is one of the names",
       len({json.dumps(r["weights"], sort_keys=True) for r in runs}) == EVERY and sorted(p[0] for r in runs for p in r["picks"]) == list(range(start, end - 1))
       and regime_listed(e13) and any(REGIME == n_ for _, n_ in rankable(e13, 700)) and not regime_listed(pool))

    # f. the two timings, the cost, the difference of a way with itself
    r0 = runs[5]
    spy = e13.get(REGIME).adj
    fin = finish(e13, r0, spy)
    shifted = W.book(e13, start, [{}] + r0["weights"][:-1])
    c = I.MEASURED
    ok("f. the late version is the same weights one day later, each day's cost staying with the weights that caused it",
       shifted["gs"] == fin["gl"] and fin["net"]["m"]["late"] == [g - c * x for g, x in zip(fin["gl"], [0.0] + fin["turn"][:-1])]
       and fin["net"]["m"]["same"] == [g - c * x for g, x in zip(fin["gs"], fin["turn"])]
       and max(abs(a - b - (backtest.COST - c) * x) for a, b, x in zip(fin["net"]["m"]["same"], fin["net"]["c5"]["same"], fin["turn"])) < 1e-15)
    i = next(i for i in range(1, len(r0["weights"])) if sum(r0["weights"][i].values()) != sum(r0["weights"][i - 1].values()) and r0["weights"][i - 1])
    ex, ex0 = sum(r0["weights"][i].values()), sum(r0["weights"][i - 1].values())
    ok("f. the same exposure in SPY by hand: exposure x SPY's move less cost x the change of exposure, and a day later in the late version",
       abs(fin["spy"]["m"]["same"][i] - (ex * (spy[start + i + 1] / spy[start + i] - 1) - c * abs(ex - ex0))) < 1e-15
       and abs(fin["spy"]["m"]["late"][i + 1] - (ex * (spy[start + i + 2] / spy[start + i + 1] - 1) - c * abs(ex - ex0))) < 1e-15)
    g0, g1 = seg["win"]["all"]
    me = cell(fin, "m", dates, g0, g1, fin, full=True)
    ok("f. the difference of a way with itself is zero",
       all(me[v]["vs_jia"]["ann"] == 0.0 and me[v]["vs_jia"]["t"] == 0.0 and me[v]["gap_ex_best"] == 0.0 for v, _ in VERSIONS))
    gs = gap_stat([0.01, 0.03, -0.01, 0.02], [0.0, 0.01, 0.0, 0.0], ["2001-12-28", "2001-12-31", "2002-01-02", "2002-01-03"])
    ok("f. the daily difference by hand: mean x 252, the years, and the mean without the best year",
       abs(gs["ann"] - 0.04 / 4 * 252) < 1e-12 and abs(gs["years"]["2001"] - 0.03) < 1e-15 and abs(gs["ex_best"] - 0.01 / 2 * 252) < 1e-12)

    # g. the other way of writing it
    ctxs = synth_ctxs()
    worst, bites = 0.0, True
    for pk, cx in ctxs.items():
        for o in (0, SLOW_OFFSET[pk], 20):
            a, b = cx["start"], cx["end"] + 1
            for tenths, most in ((TENTHS, MOST), (3, 30)):
                main = W.net(W.book(cx["pool"], a, textbook(cx["pool"], a, b, o, tenths=tenths, most=most)["weights"]), c)
                worst = max(worst, W.worst_gap(slow(cx["pool"], a, b, o, c, tenths=tenths, most=most), main))
            bites &= W.worst_gap(slow(cx["pool"], a, b, (o + 1) % EVERY, c), main if (tenths, most) == (TENTHS, MOST) else
                                 W.net(W.book(cx["pool"], a, textbook(cx["pool"], a, b, o)["weights"]), c)) > 1e-6
    pmain = W.net(W.book(pool, s, run["weights"]), c)
    worst = max(worst, W.worst_gap(slow(pool, s, e, 0, c), pmain))
    ok("g. written another way, name by name, the same net returns come out (three made-up pools and the planted one), and another offset does not",
       worst <= TIGHT and bites, worst)

    # h. jia with the look-back swapped
    plain = W.daily(e13, GEN5, start, end)
    real_fn = momentum.momentum
    momentum.momentum = lookback(GEN5["momentum_lookback"], 0)
    try:
        again = W.daily(e13, GEN5, start, end)
    finally:
        momentum.momentum = real_fn
    lb = daily_lookback(e13, GEN5, start, end)
    xs = [float(i + 1) for i in range(R.TAIL)]
    ok("h. the swapped indicator with the engine's own window is the engine; with 252 to 21 it is not; the engine is put back",
       again["weights"] == plain["weights"] and lb["weights"] != plain["weights"] and momentum.momentum is real_fn
       and lookback()(xs, 126) == xs[-22] / xs[-253] - 1 and lookback()(xs[:LOOK], 126) is None and W.daily(e13, GEN5, start, end)["weights"] == plain["weights"])

    # i. the lines
    mk = lambda a1, d1, a2, d2_: {"same": {"ann": a1, "mdd": d1}, "late": {"ann": a2, "mdd": d2_}}
    J0 = mk(0.0, 0.0, 0.0, 0.0)
    ok("i. (a): a point or more in both timings and not three points or more deeper in either; exactly a point passes, exactly three points fails",
       line_a(mk(0.01, -0.0299, 0.01, 0.0), J0)["ok"] and not line_a(mk(0.0099, 0.0, 0.05, 0.0), J0)["ok"] and not line_a(mk(0.05, 0.0, 0.0099, 0.0), J0)["ok"]
       and not line_a(mk(0.05, -0.03, 0.05, 0.0), J0)["ok"] and not line_a(mk(0.05, 0.0, 0.05, -0.0301), J0)["ok"] and line_a(mk(0.05, 0.1, 0.05, 0.1), J0)["ok"])
    vb = lambda a, b: {"same": {"vs_spy": {"ann": a}}, "late": {"vs_spy": {"ann": b}}}
    ok("i. (b): the smaller of the two timings must be above zero",
       line_b(vb(0.01, 0.002))["ok"] and line_b(vb(0.01, 0.002))["worse"] == 0.002 and not line_b(vb(0.05, 0.0))["ok"] and not line_b(vb(-0.01, 0.05))["ok"])
    T_, F_ = True, False
    three = lambda *x: dict(zip(("E13", "p3", "p4"), x))
    ok("i. both lines -> second choice; exactly one -> lead; none -> dropped; (a) needs all three pools, (b) two",
       decide(three(T_, T_, T_), three(T_, T_, F_))["reading"] == SECOND and decide(three(T_, T_, T_), three(T_, F_, F_))["reading"] == LEAD
       and decide(three(T_, T_, F_), three(T_, F_, T_))["reading"] == LEAD and decide(three(T_, T_, F_), three(F_, F_, T_))["reading"] == DROPPED
       and decide(three(F_, F_, F_), three(F_, F_, F_))["reading"] == DROPPED and decide(three(T_, F_, T_), three(T_, T_, T_))["b_count"] == 3)

    # j. the page on made-up data, end to end
    built = build(ctxs, 1)
    fake = json.loads(json.dumps(R.rounded(assemble(built, {"E13": 0.0, "p3": 0.0, "p4": 0.0},
                                                    {"etf_cache": {"files": 0, "sha256": "-"}, "yahoo_cache": {"files": 0, "sha256": "-"}}), 10), ensure_ascii=False))
    md = report(fake)
    p3 = built["pools"]["p3"]
    med = p3["shu"]["windows"]["all"]["m"]["median"]
    ok("j. a made-up page end to end: medians are medians over the offsets, the lines read the medians, the page says what the reading says",
       med["same"]["ann"] == statistics.median(o["same"]["ann"] for o in p3["shu"]["offsets"])
       and med["late"]["vs_spy"]["ann"] == statistics.median(o["late"]["vs_spy"] for o in p3["shu"]["offsets"])
       and p3["b"]["m"]["worse"] == min(med["same"]["vs_spy"]["ann"], med["late"]["vs_spy"]["ann"])
       and p3["a"]["m"]["same"]["ann_gap"] == med["same"]["ann"] - p3["jia"]["windows"]["all"]["m"]["same"]["ann"]
       and f"「**{fake['verdict']['reading']}**」" in md and md.count("\n| ") > 100 and all(built["pools"][k]["check"]["slow"] <= TIGHT for k in built["pools"]))
    cr = built["pools"]["p4"]["carriers"]["jia"]
    jrun = finish(ctxs["p4"]["pool"], {"weights": W.daily(ctxs["p4"]["pool"], GEN5, 300, ctxs["p4"]["end"] + 1)["weights"], "start": 300}, ctxs["p4"]["pool"].get(REGIME).adj)
    a4, b4 = ctxs["p4"]["win"]["all"]
    ok("j. the names' contributions add up to the run's return before costs; costs are costs",
       abs(cr["total"] - sum(jrun["gs"][a4 - 300: b4 - 300])) < 1e-12
       and abs(built["pools"]["p4"]["jia"]["windows"]["all"]["c5"]["cost_year"] / built["pools"]["p4"]["jia"]["windows"]["all"]["m"]["cost_year"] - backtest.COST / c) < 1e-9)
    ok("j. a fund that starts inside the calendar is refused when the window reaches before its first price",
       _raises(lambda: priced([None, None, 1.0, 1.1], 1, 3)) and priced([None, 2.0, 2.2], 1, 2) == [2.0, 2.0, 2.2])
    ok("k. the copied wording is in notes/experiments.md (the record row of experiment 28)", (not NOTES.exists()) or CHOICES_ROW in NOTES.read_text())

    # the real pools
    if not real:
        pass
    elif not (W.ETF_CACHE.exists() and P.CACHE.exists() and P.MEMBERS_CSV.exists() and EXP22.exists() and EXP15.exists()):
        print("真实名单那一段没查：这台机器上没有价格缓存或历年成分名单")
    else:
        rb = build(load_pools(), procs)
        gaps = against_old(rb["pools"], json.loads(EXP22.read_text()), json.loads(EXP15.read_text()))
        ok(f"l. real pools: jia at 0.05% is the earlier pages' jia on E13, pool three and pool four (largest gap {max(gaps.values()):.1e})", max(gaps.values()) <= P.TOL)
        ok("l. real pools: the booking is the engine's walk, and the version written another way agrees on one offset per pool",
           all(p["check"]["book_is_walk"] <= TIGHT and p["check"]["slow"] <= TIGHT for p in rb["pools"].values()),
           {k: p["check"] for k, p in rb["pools"].items()})
    print("selftest " + ("ok" if not fails else f"{len(fails)} FAILED"))
    return 1 if fails else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    procs = int(args[args.index("--procs") + 1]) if "--procs" in args else min(4, os.cpu_count() or 1)
    if "--selftest" in args:
        return selftest(procs=procs)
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
    print(f"(a) {yes(V['a'])}（{'、'.join(SHORT[k] + ' ' + yes(x) for k, x in V['a_pools'].items())}）；(b) {yes(V['b'])}（{V['b_count']} 个名单 > 0）-> {V['reading']}")
    print(f"wrote {PATH.relative_to(R.ROOT)} and {md_path.relative_to(R.ROOT)}（{took:.0f} 秒，{procs} 个进程）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
