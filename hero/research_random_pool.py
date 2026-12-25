"""Pick five stocks at random: how often does that beat the S&P 500, and how good must a stock-picking scheme be
before it stops looking like the best of many tries?
(daily experiment 20, 12-24 evening; notes/experiments.md, 待做 31)

The ruler. Rebuild days: 2018-01-02 is number 0, then every 60 trading days, up to 2026-11-27. On a rebuild day t0,
from data up to t0 - 1 and the S&P 500 list of day t0 - 1: the 150 names with the largest average dollar volume
over their last 63 real bars (a real close on t0 - 1, at least 63 real closes, one share class per company, no
price floor) -- `pool_at`, written after research_pit_pool.ranked / pick. One random portfolio: on every rebuild day
five of the 150, equal chance, without replacement, equal weight, traded at the close of t0 and held to the close
of the next rebuild day with no rebalancing in between; 0.1% a side on the turnover actually traded (the first
purchase included). A name whose series ends inside a holding period stays at its last price until the next
rebuild (counted and listed). 20,000 portfolios, seed 20261224.

The draw: for every portfolio and rebuild day one random order of that day's 150 (the argsort of 150 uniform
numbers from numpy's PCG64 generator, rebuild days in order); the portfolio holds the first five. "Without MU,
TSLA, NVDA" is the same order with those three skipped: a slot that drew one of them goes to the next name of
the same order that was not drawn.

Per portfolio: annualized return, annualized daily volatility, return / volatility (hero.indicators.sharpe's
expression), deepest drawdown, calendar years. Controls: SPY held (adjusted close, research/blackbox/prices.json,
the series of experiment 15's spy_hold) and the 150 at equal weight (same rebuild days, same cost expression).
Two ends: 2026-11-27 (the main one) and 2026-11-04 (Codex's last day, only for the comparison with Codex).

Prices and the list are experiment 15's (research_pit_pool.real_world): Series.adj is Yahoo's adjusted close
(returns), Series.close x Series.vol is dollars traded (both split-adjusted, the product is not). Nothing is
fetched: a symbol without a cached file has no price.

The method and the reading were fixed in notes/experiments.md before any number (METHOD and READING below,
copied; the run stops if they are no longer in that file) and are applied mechanically to unrounded numbers.
Exploration grade, record only: no orders, no config, no trading code changed.

Run: python3 -m hero.research_random_pool             recompute, write research/2026-12-25-random-pool.{json,md}
     python3 -m hero.research_random_pool --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_random_pool --selftest  made-up data
     numpy is needed for the draw; under an interpreter without it the module re-runs itself with
     /usr/bin/python3.13 (the module itself imports without numpy).
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
import os
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path

from hero import research_evolve_persist as R
from hero import research_pit_pool as P
from hero.indicators import max_drawdown, sharpe

DAY, NAME = "2026-12-25", "random-pool"         # the page's date is fixed, so a rerun writes the same bytes
PATH = R.ROOT / "research" / f"{DAY}-{NAME}.json"
NOTES = R.ROOT / "notes" / "experiments.md"
EXP15 = R.ROOT / "research" / "2026-12-20-pit-pool.json"
CODEX_DIR = R.ROOT / "exchange" / "codex" / "research" / "2026-12-18"
CODEX_FILES = ("leaders150-b0-cash", "leaders150-b0-efgh", "leaders150-b0-ijkl", "leaders150-b0-mnop",
               "leaders150-b0-qrst", "dynamic-pools")
CODEX_SPY_FILE, CODEX_SPY_CAGR = "leaders150-b0-efgh", 0.143166582
NUMPY_PYTHON = "/usr/bin/python3.13"

START, END, END_CODEX = "2018-01-02", "2026-11-27", "2026-11-04"
STEP, SIZE, LOOKBACK, MIN_BARS, PICKS = 60, 150, 63, 63, 5
COST = 0.001                                    # a side, on turnover = sum |new weight - old weight|
N, SEED = 20000, 20261224
EXCLUDE = ("MU", "TSLA", "NVDA")
SPLIT = "2023-12-22"                            # "both halves": returns booked up to this day / after it
EXP15_FROM = "2018-01-08"                       # experiment 15's first return day
QS = (0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99, 0.999)
TRIALS = (1, 5, 20, 80, 108, 324)
CODEX_TRIALS = 108
RESAMPLES = 4000                                # "the best of N": N of the 20,000 drawn without replacement, this many times
SAMPLE = (0, N // 2, N - 1)                     # the three portfolios recomputed the slow way
TOL = 1e-9
SPY_EXP15 = {"ann": 0.133634, "mdd": -0.337173, "sharpe": 0.752517}    # research/2026-12-20-pit-pool.json, spy_hold.all

# notes/experiments.md, the 12-24 evening row, "做法" and "读法" columns, verbatim (the run compares them with the file)
METHOD = ("随便选五只股票，跑赢标普的机会有多大；一个选股方案要好到什么程度，才不像是试多了碰出来的（待做 31；起因：Codex 在「当时成交额最大的 150 只」这一条线上试了 108 个版本，最好的每年比标普多 7 个点；我们自己的选股放到当时的名单上跑不赢标普。两件事都缺一把「什么都不会的人能选成什么样」的尺子）。**做法写死**：名单和价格用实验 15 的（`hero/research_pit_pool.py` 的 `real_world`，不取新价格）。2018-01-02 起每 60 个交易日重建一次：用前一天为止的数据，当天名单里前 63 根日线日均成交额最大的 150 只（至少 63 根真实收盘，同一家公司只留一只，不设价格下限）；等概率抽 5 只等权，重建那天收盘换仓，中间不动，每边成本 0.1%；中途没有价了就停在最后的价、到下次重建换掉，数出来。2 万个组合，随机种子 20261224。结束在 2026-11-27（手上价格到这天）；和 Codex 比的那一份截到 2026-11-04（它的最后一天）。每个组合算：年化、日波动年化、收益 ÷ 波动（`hero.indicators.sharpe`）、最深回撤、逐年收益；对照是 SPY 复权价一直拿着，和这 150 只等权（同样日子重建、同样成本）。另抽一份剔掉 MU、TSLA、NVDA 的")
READING = ("**① 对数**：转来的七个数逐个核（SPY 年化 13.6% ±0.5 个点、最深回撤 34% ±1、150 只等权 12.3% ±1、跑赢 SPY 的占 32% ±5、四条全过的占 4.1% ±2、80 个里最好那个的中位数多 10.1 个点 ±1.5、拿不到价的最差 17% ±2），对不上的以我们的为准。四条 = 跑赢 SPY、回撤更浅、剔掉那三只仍赢、前后两段（2023-12-22 切开）都赢；剔三只的那一条 = 同一次抽签里抽到那三只的位置换成同一天名单里没抽到的下一只。**② 门槛**：试过 N 个版本，要排进随机结果的前 1/(20×N)；N = 1、5、20、80、108、324 各给一个「每年比 SPY 多几个点」和「收益 ÷ 波动」的数，带误差。**③ Codex 最好的那个**（全部的、剔三只的各一个，按它自己报的年化减它自己的 SPY，N = 108）：超额和「收益 ÷ 波动」都过门槛 →「运气解释不了」；都没过 →「运气就能给出来」；过一样 →「说不准」。**④ 我们自己的**（实验 15 存的池二、池三、池四，设闸和不设闸各一行）：只按「收益 ÷ 波动」排名次（仓位不一样，这一项不受影响）：前 5% →「选股里可能有东西」；5%–50% →「比随便选好一点，分不开」；后一半 →「不如随便选」。只描述，不当 p 值。**⑤ 逐年**：每年随机组合跑赢 SPY 的比例、中位数差几个点。不许看了结果再调")

# the seven forwarded numbers of reading item 1: key, name, their number, tolerance (both as fractions)
FORWARDED = (("spy_ann", "SPY 年化", 0.136, 0.005), ("spy_mdd", "SPY 最深回撤", 0.34, 0.01),
             ("ew_ann", "150 只等权的年化", 0.123, 0.01), ("beat", "跑赢 SPY 的占比", 0.32, 0.05),
             ("four", "四条全过的占比", 0.041, 0.02), ("best80", "80 个里最好那个的中位数比 SPY 多", 0.101, 0.015),
             ("missing", "拿不到价的最差占比", 0.17, 0.02))
V_NOT_LUCK, V_LUCK, V_UNSURE = "运气解释不了", "运气就能给出来", "说不准"
V_TOP, V_MID, V_LOW = "选股里可能有东西", "比随便选好一点，分不开", "不如随便选"
MATCH, NO_MATCH = "对得上", "对不上"


def numpy_or_none():
    try:
        import numpy
        return numpy
    except ImportError:
        return None


# ---- the pool on a rebuild day ----
def rebuild_days(dates: list[str], start: str, end: str, step: int) -> list[int]:
    """Day `start`, then every `step` trading days, while a holding period still follows before `end`."""
    ix = {d: i for i, d in enumerate(dates)}
    return list(range(ix[start], ix[end], step))


def pool_at(world: P.World, t0: int, size: int = SIZE, lookback: int = LOOKBACK, min_bars: int = MIN_BARS,
            list_on_t0: bool = False) -> dict:
    """Built for day t0 from data up to t0 - 1 only: the members on day t0 - 1 with a real close that day and at
    least `min_bars` real closes, by average dollar volume (close x volume) over their last `lookback` real bars,
    largest first; one name per company; the first `size`. No price floor, so no split factor is ever asked for.
    `list_on_t0` reads the list of day t0 instead (only to count how often the two readings differ)."""
    tp = t0 - 1
    day = world.dates[tp]
    mem = world.members.at(world.dates[t0] if list_on_t0 else day)
    rows, seen, no_close, short = [], set(), [], []
    need = max(min_bars, lookback)
    for m in sorted(mem):
        y = world.resolve(m, day)
        sr = world.series(y) if y is not None else None
        if sr is None or sr.close[tp] is None:
            no_close.append(m)
            continue
        if sr.cnt[tp + 1] < need:
            short.append(m)
            continue
        if y in seen:
            continue
        seen.add(y)
        tot, k, i = 0.0, 0, tp
        while k < lookback:
            if sr.close[i] is not None:
                tot += sr.close[i] * sr.vol[i]
                k += 1
            i -= 1
        rows.append((tot / lookback, y))
    rows.sort(reverse=True)
    names, companies = [], set()
    for _, y in rows:
        c = world.same.get(y, y)
        if c in companies:
            continue
        companies.add(c)
        names.append(y)
        if len(names) == size:
            break
    return {"names": names, "members": len(mem), "no_close": no_close, "short": short, "ranked": len(rows)}


def price(sr: P.Series, t: int) -> float:
    """Adjusted close on day t, the last one once the series has ended."""
    return sr.adj[t if t <= sr.last else sr.last]


def prepare(world: P.World, start: str, end: str, step: int = STEP, size: int = SIZE, lookback: int = LOOKBACK,
            min_bars: int = MIN_BARS) -> dict:
    """Everything the draw needs, in plain lists: per rebuild day the pool, each name's price path relative to the
    close of t0 (rel[i][j]: day t0 + i, name j), and the names whose series ends before the next rebuild."""
    dates = world.dates
    days = rebuild_days(dates, start, end, step)
    last = dates.index(end)
    ids: dict[str, int] = {}
    periods = []
    for k, t0 in enumerate(days):
        t1 = days[k + 1] if k + 1 < len(days) else last
        pool = pool_at(world, t0, size, lookback, min_bars)
        alt = pool_at(world, t0, size, lookback, min_bars, list_on_t0=True)
        srs = [world.series(y) for y in pool["names"]]
        base = [price(sr, t0) for sr in srs]
        rel = [[price(sr, t) / b for sr, b in zip(srs, base)] for t in range(t0, t1 + 1)]
        dead = [[y, dates[sr.last]] for y, sr in zip(pool["names"], srs) if sr.last < t1]
        for y in pool["names"]:
            ids.setdefault(y, len(ids))
        periods.append({"t0": t0, "t1": t1, "names": pool["names"], "rel": rel, "dead": dead,
                        "members": pool["members"], "no_close": pool["no_close"], "short": pool["short"],
                        "ranked": pool["ranked"], "alt_differs": alt["names"] != pool["names"],
                        "alt_set_differs": sorted(set(alt["names"]) ^ set(pool["names"]))})
    return {"t_start": days[0], "end": last, "days": days, "periods": periods, "ids": ids,
            "dates": dates[days[0] + 1: last + 1]}


# ---- the draw (numpy) ----
def orders(np, rng, n: int, size: int):
    """n random orders of range(size): the argsort of uniform numbers."""
    return np.argsort(rng.random((n, size)), axis=1, kind="stable")


def first_allowed(np, order, banned: list[int], m: int):
    """The first m entries of each row of `order` that are not in `banned`, in the row's order."""
    if not banned:
        return order[:, :m].copy()
    bad = np.isin(order, np.array(banned))
    pos = np.argsort(bad, axis=1, kind="stable")[:, :m]         # the allowed positions come first, in order
    return np.take_along_axis(order, pos, axis=1)


def simulate(np, prep: dict, picks: list, cost: float = COST) -> dict:
    """picks[k]: (n, m) indices into period k's pool. Returns the daily returns (n, T) and the turnover (K, n).

      value path of a period   B[i] = mean over the m names of rel[i]          (bought equal at the close of t0)
      daily return             B[i] / B[i - 1] - 1, the first day less cost x turnover
      turnover                 sum over names |new weight - weight drifted to the close of t0|, 1.0 the first time"""
    T = prep["end"] - prep["t_start"]
    n = picks[0].shape[0]
    out = np.empty((n, T))
    turn = np.empty((len(picks), n))
    gid = [np.array([prep["ids"][y] for y in pd["names"]]) for pd in prep["periods"]]
    w_old = ids_old = None
    col = 0
    for k, pd in enumerate(prep["periods"]):
        rel = np.array(pd["rel"])
        pk = picks[k]
        m = pk.shape[1]
        ids_new = gid[k][pk]
        if w_old is None:
            to = np.ones(n)
        else:
            eq = ids_old[:, :, None] == ids_new[:, None, :]
            kept_old, kept_new = eq.any(axis=2), eq.any(axis=1)
            to = (np.where(kept_old, np.abs(1.0 / m - w_old), w_old).sum(axis=1) + (~kept_new).sum(axis=1) / m)
        held = rel[:, pk]                                       # (L + 1, n, m)
        B = held.mean(axis=2)
        r = B[1:] / B[:-1] - 1
        r[0] -= cost * to
        L = r.shape[0]
        out[:, col: col + L] = r.T
        turn[k] = to
        col += L
        w_old, ids_old = held[-1] / (m * B[-1][:, None]), ids_new
    if col != T:
        raise RuntimeError(f"the periods cover {col} days, the stretch has {T}")
    return {"rets": out, "turn": turn}


def draw(np, prep: dict, n: int = N, seed: int = SEED, m: int = PICKS, exclude: tuple = EXCLUDE,
         cost: float = COST) -> dict:
    rng = np.random.Generator(np.random.PCG64(seed))
    base, ex, dead_hits, dead_names, changed = [], [], 0, 0, 0
    for pd in prep["periods"]:
        size = len(pd["names"])
        order = orders(np, rng, n, size)
        banned = [j for j, y in enumerate(pd["names"]) if y in exclude]
        b, e = first_allowed(np, order, [], m), first_allowed(np, order, banned, m)
        base.append(b)
        ex.append(e)
        changed += int((b != e).any(axis=1).sum())
        mask = np.zeros(size, dtype=bool)
        mask[np.array([pd["names"].index(y) for y, _ in pd["dead"]], dtype=int)] = True
        dead_hits += int(mask[b].any(axis=1).sum())
        dead_names += int(mask[b].sum())
    everyone = [np.arange(len(pd["names"]))[None, :] for pd in prep["periods"]]
    sb, se, sw = simulate(np, prep, base, cost), simulate(np, prep, ex, cost), simulate(np, prep, everyone, cost)
    return {"picks": base, "picks_ex": ex, "rets": sb["rets"], "rets_ex": se["rets"], "turn": sb["turn"],
            "ew": sw["rets"][0], "turn_ew": sw["turn"][:, 0], "dead_hits": dead_hits, "dead_names": dead_names,
            "ex_changed": changed, "banned_in_pool": sum(any(y in exclude for y in pd["names"]) for pd in prep["periods"])}


def slow_one(world: P.World, days: list[int], last: int, held: list[list[str]], cost: float = COST) -> list[float]:
    """One portfolio the other way: shares, day by day. held[k]: the names of holding period k."""
    shares: dict[str, float] = {}
    value, rets = 1.0, []
    for k, t0 in enumerate(days):
        t1 = days[k + 1] if k + 1 < len(days) else last
        px = {y: price(world.series(y), t0) for y in set(shares) | set(held[k])}
        cur = {y: q * px[y] for y, q in shares.items()}
        tgt = {y: value / len(held[k]) for y in held[k]}
        fee = cost * sum(abs(tgt.get(y, 0.0) - cur.get(y, 0.0)) for y in px)
        shares = {y: tgt[y] / px[y] for y in held[k]}
        for t in range(t0 + 1, t1 + 1):
            v = sum(q * price(world.series(y), t) for y, q in shares.items())
            if t == t0 + 1:
                shares = {y: q * (v - fee) / v for y, q in shares.items()}
                v -= fee
            rets.append(v / value - 1)
            value = v
    return rets


# ---- numbers ----
def plain(rets: list[float], days: list[str]) -> dict:
    m = R.metrics(rets, days)
    mu = sum(rets) / len(rets)
    sd = math.sqrt(sum((r - mu) ** 2 for r in rets) / (len(rets) - 1))
    return {"days": m["days"], "total": m["total"], "ann": m["ann"], "sharpe": m["sharpe"], "mdd": m["mdd"],
            "vol": sd * math.sqrt(252), "years": m["years"]}


def stats(np, rets) -> dict:
    """R.metrics's expressions on every row of (n, T)."""
    T = rets.shape[1]
    eq = np.cumprod(1 + rets, axis=1)
    peak = np.maximum.accumulate(np.maximum(eq, 1.0), axis=1)
    mdd = np.minimum((eq / peak - 1).min(axis=1), 0.0)
    sd = rets.std(axis=1, ddof=1)
    return {"total": eq[:, -1] - 1, "ann": eq[:, -1] ** (252 / T) - 1, "vol": sd * math.sqrt(252),
            "sharpe": rets.mean(axis=1) / sd * math.sqrt(252), "mdd": mdd}


def year_cols(days: list[str]) -> dict[str, tuple[int, int]]:
    out: dict[str, list[int]] = {}
    for i, d in enumerate(days):
        out.setdefault(d[:4], [i, i])[1] = i + 1
    return {y: (a, b) for y, (a, b) in sorted(out.items())}


def quantiles(np, x) -> dict:
    return {f"{q:g}": float(np.quantile(x, q)) for q in QS}


def ahead(np, x, v: float) -> float:
    """Share of the random results strictly above v: v sits in the top `ahead` of them."""
    return float((x > v).mean())


def binom_cdf(n: int, q: float, upto: int) -> list[float]:
    """P(J <= j) for j = 0 .. upto, J ~ Binomial(n, q)."""
    out, acc = [], 0.0
    lq, l1 = math.log(q), math.log1p(-q)
    for j in range(min(upto, n) + 1):
        acc += math.exp(math.lgamma(n + 1) - math.lgamma(j + 1) - math.lgamma(n - j + 1) + j * lq + (n - j) * l1)
        out.append(min(acc, 1.0))
    return out


def tail_interval(n: int, tail: float, level: float = 0.95) -> tuple[int, int]:
    """The number J of n draws above the true top-`tail` cut is Binomial(n, tail). Returns (ju, jl): with probability
    at least `level` the cut lies between the (jl + 1)-th largest draw (below) and the (ju + 1)-th largest (above);
    ju = -1 means even the largest draw is not a 97.5% upper bound."""
    a = (1 - level) / 2
    cdf = binom_cdf(n, tail, n)
    ju = max((j for j, c in enumerate(cdf) if c <= a), default=-1)
    jl = next(j for j, c in enumerate(cdf) if c >= 1 - a)
    return ju, jl


def subsets(np, n: int, size: int, reps: int, rng):
    """reps x size indices: `size` of range(n) without replacement, each row its own draw."""
    if size >= n:
        return np.tile(np.arange(n), (reps, 1))
    out = []
    for a in range(0, reps, 250):
        u = rng.random((min(250, reps - a), n))
        out.append(np.argpartition(u, size - 1, axis=1)[:, :size] if size > 1 else np.argmin(u, axis=1)[:, None])
    return np.concatenate(out)


def threshold_table(np, excess, sh, trials: tuple, idx: dict) -> dict:
    """Per number of versions tried N: the top 1 / (20 N) cut of the random results (yearly excess over SPY and
    return / volatility), its 95% order-statistic interval, how many results lie above it, and the median of the
    best of N (by the quantile 0.5 ** (1 / N), and by drawing N of them `RESAMPLES` times)."""
    n = len(excess)
    out = {}
    for t in trials:
        tail = 1 / (20 * t)
        ju, jl = tail_interval(n, tail)
        row = {"tail": tail, "expected_above": n * tail, "rank_low": jl + 1, "rank_high": ju + 1 if ju >= 0 else None}
        for key, x in (("excess", excess), ("sharpe", sh)):
            desc = np.sort(x)[::-1]
            cut = float(np.quantile(x, 1 - tail))
            row[key] = {"cut": cut, "low": float(desc[min(jl, n - 1)]), "high": float(desc[ju]) if ju >= 0 else None,
                        "above": int((x > cut).sum()), "max": float(desc[0]),
                        "best_median_quantile": float(np.quantile(x, 0.5 ** (1 / t))),
                        "best_median_resampled": float(np.median(x[idx[t]].max(axis=1)))}
        out[str(t)] = row
    return out


def block(np, rets, rets_ex, ew, spy_r: list[float], days: list[str], split: str, idx: dict, trials: tuple = TRIALS) -> tuple[dict, dict]:
    """Everything read off one stretch (the returns booked on `days`). Returns (numbers for the page, arrays)."""
    st, sx = stats(np, rets), stats(np, rets_ex)
    spy, eq = plain(spy_r, days), plain([float(x) for x in ew], days)
    c = bisect.bisect_right(days, split)
    halves = None
    if 0 < c < len(days):
        h1 = np.prod(1 + rets[:, :c], axis=1) > 1 + R.compound(spy_r[:c])
        h2 = np.prod(1 + rets[:, c:], axis=1) > 1 + R.compound(spy_r[c:])
        halves = h1 & h2
    beat, beat_sh = st["ann"] > spy["ann"], st["sharpe"] > spy["sharpe"]
    shallow, ex_beat = st["mdd"] > spy["mdd"], sx["ann"] > spy["ann"]
    four = {"beat": float(beat.mean()), "shallower": float(shallow.mean()), "ex_beat": float(ex_beat.mean()),
            "halves": None if halves is None else float(halves.mean()),
            "all": None if halves is None else float((beat & shallow & ex_beat & halves).mean())}
    years = {}
    for y, (a, b) in year_cols(days).items():
        yr = np.prod(1 + rets[:, a:b], axis=1) - 1
        s, e = R.compound(spy_r[a:b]), R.compound([float(x) for x in ew[a:b]])
        years[y] = {"days": b - a, "spy": s, "ew": e, "median": float(np.median(yr)), "beat": float((yr > s).mean()),
                    "median_gap": float(np.median(yr)) - s, "ew_gap": e - s}
    arrays = {"ann": st["ann"], "sharpe": st["sharpe"], "ann_ex": sx["ann"], "sharpe_ex": sx["sharpe"], "mdd": st["mdd"],
              "spy": spy, "ew": eq}
    out = {"first": days[0], "last": days[-1], "days": len(days),
           "spy": spy, "ew": eq,
           "dist": {k: {**quantiles(np, st[k]), "mean": float(st[k].mean())} for k in ("ann", "vol", "sharpe", "mdd")},
           "dist_ex": {k: {**quantiles(np, sx[k]), "mean": float(sx[k].mean())} for k in ("ann", "vol", "sharpe", "mdd")},
           "beat": {"ann": float(beat.mean()), "sharpe": float(beat_sh.mean()), "both": float((beat & beat_sh).mean())},
           "beat_ex": {"ann": float(ex_beat.mean()), "sharpe": float((sx["sharpe"] > spy["sharpe"]).mean()),
                       "both": float((ex_beat & (sx["sharpe"] > spy["sharpe"])).mean())},
           "rank": {"spy": {"ann": ahead(np, st["ann"], spy["ann"]), "sharpe": ahead(np, st["sharpe"], spy["sharpe"])},
                    "ew": {"ann": ahead(np, st["ann"], eq["ann"]), "sharpe": ahead(np, st["sharpe"], eq["sharpe"])}},
           "four": four, "years": years,
           "thresholds": threshold_table(np, st["ann"] - spy["ann"], st["sharpe"], trials, idx),
           "thresholds_ex": threshold_table(np, sx["ann"] - spy["ann"], sx["sharpe"], trials, idx)}
    return out, arrays


def luck(excess_pass: bool, sharpe_pass: bool) -> str:
    return V_NOT_LUCK if excess_pass and sharpe_pass else V_LUCK if not excess_pass and not sharpe_pass else V_UNSURE


def place(share: float) -> str:
    """Reading item 4: where a return / volatility sits among the random ones (share of them strictly above it)."""
    return V_TOP if share <= 0.05 else V_MID if share <= 0.5 else V_LOW


def read_codex(folder: Path = CODEX_DIR) -> dict:
    rows = []
    for name in CODEX_FILES:
        d = json.loads((folder / f"{name}-v1.json").read_text())
        for c in d["candidates"]:
            rows.append({"file": name, "case": c.get("case") or c.get("key"), "exclude": bool(c.get("exclude", c.get("excluded"))),
                         "cagr": c["cagr"], "sharpe": c["sharpe"], "dd": c["dd"], "total": c["total"], "vs_spy": c["vs_spy"]})
        if name == CODEX_SPY_FILE:
            spy = {k: v for k, v in d["performance"]["fixed_SPY"].items() if not isinstance(v, list)}
            cov = d["source"]["coverage"]
            stretch = {"first": cov["test_start"], "last": cov["test_end"], "days": cov["days"]}
    if abs(spy["cagr"] - CODEX_SPY_CAGR) > 1e-12:
        raise RuntimeError(f"Codex's SPY is {spy['cagr']} in the file, {CODEX_SPY_CAGR} here")
    return {"rows": rows, "spy": spy, "stretch": stretch}


def versus_codex(np, codex: dict, arrays: dict, table: dict, table_ex: dict, trials: int = CODEX_TRIALS) -> dict:
    out = {"spy": {k: codex["spy"][k] for k in ("cagr", "sharpe", "dd", "total")}, "stretch": codex["stretch"],
           "our_spy": {k: arrays["spy"][k] for k in ("ann", "sharpe", "mdd", "total")},
           "candidates": len(codex["rows"]), "trials": trials,
           "candidates_leaders150": sum("leaders150" in r["case"] for r in codex["rows"])}
    spy_ann = arrays["spy"]["ann"]
    for key, flag, a_key, s_key, tab in (("all", False, "ann", "sharpe", table), ("ex3", True, "ann_ex", "sharpe_ex", table_ex)):
        rows = [r for r in codex["rows"] if r["exclude"] is flag]
        excess, sh = arrays[a_key] - spy_ann, arrays[s_key]
        cut = tab[str(trials)]
        group = {"n": len(rows), "cut": cut}
        for pick, by in (("best_cagr", "cagr"), ("best_sharpe", "sharpe")):
            r = max(rows, key=lambda x: x[by])                  # the first in file order when two files repeat a run
            e = r["cagr"] - CODEX_SPY_CAGR
            ep, sp = e > cut["excess"]["cut"], r["sharpe"] > cut["sharpe"]["cut"]
            group[pick] = {**r, "excess": e, "excess_pass": bool(ep), "sharpe_pass": bool(sp), "verdict": luck(ep, sp),
                           "excess_ahead": ahead(np, excess, e), "excess_ahead_n": int((excess > e).sum()),
                           "sharpe_ahead": ahead(np, sh, r["sharpe"]), "sharpe_ahead_n": int((sh > r["sharpe"]).sum()),
                           "sharpe_gap_own_spy": r["sharpe"] - codex["spy"]["sharpe"],
                           "sharpe_gap_ahead": ahead(np, sh - arrays["spy"]["sharpe"], r["sharpe"] - codex["spy"]["sharpe"])}
        out[key] = group
    return out


def versus_ours(np, exp15: dict, sh15, spy15: dict) -> dict:
    """Experiment 15's pools 2, 3, 4, gate on (jia) and off (yi), same close and one day late: where each return /
    volatility sits among the random ones over the same days. The less favourable of the two versions is read."""
    out = {"spy": {"sharpe": spy15["sharpe"], "ahead": ahead(np, sh15, spy15["sharpe"])}, "rows": []}
    for pk in ("p2", "p3", "p4"):
        pool = exp15["pools"][pk]
        for line, name in (("jia", "设闸"), ("yi", "不设闸")):
            row = {"pool": pk, "name": pool["name"], "line": line, "line_name": name}
            for v in ("same", "late"):
                s = pool["table"]["all"][v]["sharpe"] if line == "jia" else pool["gate"]["all"][v]["yi"]["sharpe"]
                row[v] = {"sharpe": s, "ahead": ahead(np, sh15, s)}
            row["ahead_read"] = max(row["same"]["ahead"], row["late"]["ahead"])
            row["verdict"] = place(row["ahead_read"])
            out["rows"].append(row)
    return out


def build(world: P.World, np, exp15: dict, codex: dict) -> dict:
    prep = prepare(world, START, END)
    sim = draw(np, prep)
    dates, days, t_s = world.dates, prep["dates"], prep["t_start"]
    n = sim["rets"].shape[0]
    spy = world.prices[R.REGIME]
    spy_r = [spy[t + 1] / spy[t] - 1 for t in range(t_s, prep["end"])]
    rng2 = np.random.Generator(np.random.PCG64(SEED + 1))
    idx = {t: subsets(np, n, t, RESAMPLES, rng2) for t in TRIALS}
    T2 = bisect.bisect_right(days, END_CODEX)
    main, arr = block(np, sim["rets"], sim["rets_ex"], sim["ew"], spy_r, days, SPLIT, idx)
    cx, arr2 = block(np, sim["rets"][:, :T2], sim["rets_ex"][:, :T2], sim["ew"][:T2], spy_r[:T2], days[:T2], SPLIT, idx)
    check: dict = {}

    # experiment 15's stretch: SPY must be the stored one, then the random results over the same days
    c0 = days.index(EXP15_FROM)
    sl = exp15["slices"]["all"]
    if (sl["first"], sl["last"], sl["days"]) != (EXP15_FROM, END, len(days) - c0):
        raise RuntimeError(f"experiment 15's stretch is {sl}, not {EXP15_FROM} .. {END}")
    spy15 = plain(spy_r[c0:], days[c0:])
    for k, v in SPY_EXP15.items():
        if abs(spy15[k] - v) > P.TOL or abs(exp15["spy_hold"]["all"][k] - v) > P.TOL:
            raise RuntimeError(f"SPY from {EXP15_FROM}: {k} is {spy15[k]} here, {v} in experiment 15")
    check["spy_is_exp15"] = True
    st15 = stats(np, sim["rets"][:, c0:])
    ours = versus_ours(np, exp15, st15["sharpe"], spy15)
    ours["shift"] = {"first_days_dropped": c0, "beat_sharpe_from_start": main["beat"]["sharpe"],
                     "beat_sharpe_from_exp15": float((st15["sharpe"] > spy15["sharpe"]).mean()),
                     "median_sharpe_from_start": main["dist"]["sharpe"]["0.5"], "median_sharpe_from_exp15": float(np.median(st15["sharpe"]))}

    # three portfolios, the equal-weight 150 and the three without MU / TSLA / NVDA, recomputed share by share
    worst = {"daily": 0.0, "ann": 0.0, "mdd": 0.0, "sharpe": 0.0}
    samples = []
    stm, stx = stats(np, sim["rets"]), stats(np, sim["rets_ex"])
    for i in SAMPLE:
        for tag, picks, rets, st in (("base", sim["picks"], sim["rets"], stm), ("ex3", sim["picks_ex"], sim["rets_ex"], stx)):
            held = [[pd["names"][j] for j in pk[i]] for pd, pk in zip(prep["periods"], picks)]
            slow = slow_one(world, prep["days"], prep["end"], held)
            m = plain(slow, days)
            eq = [1.0]
            for r in slow:
                eq.append(eq[-1] * (1 + r))
            gaps = {"daily": max(abs(a - float(b)) for a, b in zip(slow, rets[i])), "ann": abs(m["ann"] - float(st["ann"][i])),
                    "mdd": abs(max_drawdown(eq) - float(st["mdd"][i])), "sharpe": abs(sharpe(slow) - float(st["sharpe"][i]))}
            worst = {k: max(worst[k], gaps[k]) for k in worst}
            if tag == "base":
                samples.append({"portfolio": i, "ann": m["ann"], "mdd": m["mdd"], "sharpe": m["sharpe"],
                                "first": held[0], "last": held[-1]})
    slow = slow_one(world, prep["days"], prep["end"], [pd["names"] for pd in prep["periods"]])
    worst["ew_daily"] = max(abs(a - float(b)) for a, b in zip(slow, sim["ew"]))
    if max(worst.values()) > TOL:
        raise RuntimeError(f"the share-by-share recomputation differs: {worst}")
    check["slow_recompute"] = {"portfolios": list(SAMPLE), "within": TOL, "samples": samples}

    # who has no price on t0 - 1
    miss = [{"day": dates[pd["t0"]], "list_day": dates[pd["t0"] - 1], "members": pd["members"], "no_close": len(pd["no_close"]),
             "short": len(pd["short"]), "share": len(pd["no_close"]) / pd["members"],
             "share_not_eligible": (len(pd["no_close"]) + len(pd["short"])) / pd["members"], "ranked": pd["ranked"],
             "pool": len(pd["names"])} for pd in prep["periods"]]
    worst_m = max(miss, key=lambda r: (r["share"], r["day"]))
    missing = {"worst": worst_m, "mean": sum(r["share"] for r in miss) / len(miss),
               "worst_not_eligible": max(r["share_not_eligible"] for r in miss),
               "mean_not_eligible": sum(r["share_not_eligible"] for r in miss) / len(miss), "by_rebuild": miss}

    dead = [[dates[pd["t0"]], y, d] for pd in prep["periods"] for y, d in pd["dead"]]
    lists = {dates[pd["t0"]]: pd["names"] for pd in prep["periods"]}
    K = len(prep["periods"])
    forwarded = []
    ours_now = {"spy_ann": main["spy"]["ann"], "spy_mdd": -main["spy"]["mdd"], "ew_ann": main["ew"]["ann"],
                "beat": main["beat"]["ann"], "four": main["four"]["all"],
                "best80": main["thresholds"]["80"]["excess"]["best_median_resampled"], "missing": worst_m["share"]}
    ours_cx = {"spy_ann": cx["spy"]["ann"], "spy_mdd": -cx["spy"]["mdd"], "ew_ann": cx["ew"]["ann"],
               "beat": cx["beat"]["ann"], "four": cx["four"]["all"],
               "best80": cx["thresholds"]["80"]["excess"]["best_median_resampled"], "missing": worst_m["share"]}
    for key, name, theirs, tol in FORWARDED:
        forwarded.append({"key": key, "name": name, "theirs": theirs, "tol": tol, "ours": ours_now[key],
                          "ours_codex_end": ours_cx[key], "verdict": MATCH if abs(ours_now[key] - theirs) <= tol else NO_MATCH})
    forwarded[5]["ours_by_quantile"] = main["thresholds"]["80"]["excess"]["best_median_quantile"]

    notes = NOTES.read_text() if NOTES.exists() else None
    check["method_in_notes"] = None if notes is None else METHOD in notes
    check["reading_in_notes"] = None if notes is None else READING in notes
    if check["method_in_notes"] is False or check["reading_in_notes"] is False:
        raise RuntimeError("METHOD / READING is no longer the text in notes/experiments.md")
    check["digest"] = {k: hashlib.sha256(np.round(v, 9).tobytes()).hexdigest()[:16]
                       for k, v in (("ann", arr["ann"]), ("ann_ex", arr["ann_ex"]), ("sharpe", arr["sharpe"]))}

    rep = {"day": DAY, "method": METHOD, "reading": READING,
           "params": {"start": START, "end": END, "end_codex": END_CODEX, "step": STEP, "size": SIZE, "lookback": LOOKBACK,
                      "min_bars": MIN_BARS, "picks": PICKS, "cost_per_side": COST, "portfolios": n, "seed": SEED,
                      "exclude": list(EXCLUDE), "split": SPLIT, "exp15_from": EXP15_FROM, "resamples": RESAMPLES,
                      "resample_seed": SEED + 1, "trials": list(TRIALS), "codex_trials": CODEX_TRIALS},
           "rebuilds": {"n": K, "days": [dates[t] for t in prep["days"]], "names_ever": len(prep["ids"]),
                        "pool_min": min(len(pd["names"]) for pd in prep["periods"]),
                        "digest": hashlib.sha256(json.dumps(lists, sort_keys=True).encode()).hexdigest()[:16],
                        "top5": {d: v[:5] for d, v in lists.items()},
                        "list_of_t0_differs": [{"day": dates[pd["t0"]], "names": pd["alt_set_differs"]}
                                               for pd in prep["periods"] if pd["alt_differs"]],
                        "with_excluded_name": sim["banned_in_pool"],
                        "excluded_in_pool": {y: sum(y in pd["names"] for pd in prep["periods"]) for y in EXCLUDE}},
           "missing": missing,
           "dead": {"pool": dead, "names": sorted({y for _, y, _ in dead}), "portfolio_periods": sim["dead_hits"],
                    "pool_series_ending_before_end": sum(world.series(y).last < prep["end"] for y in prep["ids"]),
                    "share_of_portfolio_periods": sim["dead_hits"] / (n * K), "name_slots": sim["dead_names"]},
           "turnover": {"mean": float(sim["turn"][1:].mean()), "ew_mean": float(sim["turn_ew"][1:].mean()),
                        "cost_per_year": float(sim["turn"].sum(axis=0).mean()) * COST / (len(days) / 252),
                        "ew_cost_per_year": float(sim["turn_ew"].sum()) * COST / (len(days) / 252)},
           "ex3": {"portfolio_periods_changed": sim["ex_changed"], "share": sim["ex_changed"] / (n * K),
                   "portfolios_changed": int((sim["rets"] != sim["rets_ex"]).any(axis=1).sum())},
           "main": main, "codex_end": cx, "forwarded": forwarded,
           "codex": versus_codex(np, codex, arr2, cx["thresholds"], cx["thresholds_ex"]),
           "ours": ours, "selfcheck": check}
    return R.rounded(rep)


def compute(np) -> tuple[dict, str, str]:
    world = P.real_world(P.MEMBERS_CSV, {"prices": [], "splits": []})
    # nothing is fetched tonight: a symbol without a cached file has no rows
    world.rows_of = lambda y: P.yahoo_rows(y, P.CACHE, None) if (P.CACHE / f"{y}.json").exists() else (None, None)
    dates = world.dates
    aud = P.audit(world, bisect.bisect_left(dates, P.RUN_FROM), dates.index(END))
    rep = build(world, np, json.loads(EXP15.read_text()), read_codex())
    rep["selfcheck"]["audit"] = aud
    rep["sources"] = {"members": {**P.MEMBERS_SOURCE, "sha256": hashlib.sha256(P.MEMBERS_CSV.read_bytes()).hexdigest()[:16],
                                  "last_row": world.members.days[-1]},
                      "yahoo_cache": {"folder": "research/pit-cache/yahoo", **P.file_digest(P.CACHE)},
                      "prices_json": {"file": "research/blackbox/prices.json", "from": dates[0], "to": dates[-1]},
                      "exp15": EXP15.name, "codex": [f"{f}-v1.json" for f in CODEX_FILES], "numpy": np.__version__}
    return rep, json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n", report(rep)


# ---- report ----
def pc(x, d: int = 1) -> str:
    return "—" if x is None else f"{x * 100:.{d}f}%"


def sg(x, d: int = 1) -> str:
    return "—" if x is None else f"{x * 100:+.{d}f}%"


def pts(x, d: int = 1) -> str:
    return "—" if x is None else f"{x * 100:+.{d}f} 个点"


def nm(x, d: int = 2) -> str:
    return "—" if x is None else f"{x:.{d}f}"


def top(x) -> str:
    """A share of the random results that lie above something: 'the top x%'."""
    return f"前 {x * 100:.2f}%" if x < 0.01 else f"前 {x * 100:.1f}%"


def span(row: dict, fmt) -> str:
    if row["high"] is None:
        return f"{fmt(row['cut'])}（{fmt(row['low'])} 以上，上界超出抽到的最大值 {fmt(row['max'])}）"
    return f"{fmt(row['cut'])}（{fmt(row['low'])} 到 {fmt(row['high'])}）"


def report(rep: dict) -> str:
    M, C, X, O, par = rep["main"], rep["codex_end"], rep["codex"], rep["ours"], rep["params"]
    RB, MS, DD = rep["rebuilds"], rep["missing"], rep["dead"]
    th = M["thresholds"]
    ok7 = [f for f in rep["forwarded"] if f["verdict"] == MATCH]
    bad7 = [f for f in rep["forwarded"] if f["verdict"] != MATCH]
    yrs = M["years"]
    lag = [y for y, v in yrs.items() if v["median_gap"] < 0]
    xa, xe = X["all"]["best_cagr"], X["ex3"]["best_cagr"]
    verdicts = sorted({r["verdict"] for r in O["rows"]}, key=(V_TOP, V_MID, V_LOW).index)
    L = [f"# 随便选五只股票，能选成什么样（每日实验 20）", "",
         f"探索档，只记录，不改规则；没有下单、没有改 `config/`。数字都由 `hero/research_random_pool.py` 算出，"
         f"`--check` 逐项重算核对。做法和读法在跑之前写死在 `notes/experiments.md`（12-24 晚那一行），下面每一条都把写死的读法和结果并排放。", "",
         f"**结论。** 从 {RB['days'][0]} 收盘到 {M['last']}，每 {par['step']} 个交易日从当时成交额最大的 {par['size']} 只标普成分股里随便抽 {par['picks']} 只、"
         f"等权拿着，{par['portfolios']:,} 个这样的组合年化收益的中位数是 {pc(M['dist']['ann']['0.5'])}，同期 SPY 一直拿着是 {pc(M['spy']['ann'])}，"
         f"这 {par['size']} 只等权是 {pc(M['ew']['ann'])}。按年化收益跑赢 SPY 的随机组合占 {pc(M['beat']['ann'])}；"
         f"按「收益 ÷ 波动」跑赢的只占 {pc(M['beat']['sharpe'])}，两样都赢的占 {pc(M['beat']['both'])}。"
         f"① 转来的七个数有 {len(ok7)} 个对得上" + (f"，对不上的是{'、'.join(f['name'] for f in bad7)}，以我们的为准。" if bad7 else "。")
         + f"② 门槛：只试过 1 个版本，要比 SPY 每年多 {pts(th['1']['excess']['cut'])}、「收益 ÷ 波动」到 {nm(th['1']['sharpe']['cut'])}，"
         f"才排得进随机结果的前 5%；试过 108 个版本，要多 {pts(th['108']['excess']['cut'])}、「收益 ÷ 波动」到 {nm(th['108']['sharpe']['cut'])}。"
         f"③ Codex 最好的那个（全部股票）自己报每年比它的 SPY 多 {pts(xa['excess'])}、「收益 ÷ 波动」{nm(xa['sharpe'])}，"
         f"按读法是「{xa['verdict']}」；剔掉 MU、TSLA、NVDA 的那个多 {pts(xe['excess'])}、{nm(xe['sharpe'])}，是「{xe['verdict']}」。"
         f"④ 我们自己的池二、池三、池四（设闸、不设闸共六行）按「收益 ÷ 波动」排在随机组合的{top(min(r['ahead_read'] for r in O['rows']))}"
         f"到{top(max(r['ahead_read'] for r in O['rows']))}之间，读法是" + "、".join(f"「{v}」{sum(r['verdict'] == v for r in O['rows'])} 行" for v in verdicts) + "。"
         f"⑤ {len(yrs)} 个年份里有 {len(lag)} 年随机组合的中位数不如 SPY。"
         f"这把尺子只描述「什么都不会的人能选成什么样」，名次不是检验的 p 值。", ""]

    L += ["## 做法（照 notes 那一行，没有看了结果再改）", "",
          f"- 重建日：{RB['days'][0]} 起每 {par['step']} 个交易日一个，共 {RB['n']} 个，最后一个是 {RB['days'][-1]}。"
          f"每个重建日用前一个交易日为止的数据：前一个交易日名单里、那天有真实收盘、至少 {par['min_bars']} 根真实收盘的，"
          f"按前 {par['lookback']} 根日线的日均成交额（收盘 × 成交量，`research_pit_pool.ranked()` 的口径）取前 {par['size']} 只，同一家公司只留一只，不设价格下限。"
          f"{RB['n']} 个重建日一共出现过 {RB['names_ever']} 只。",
          f"- 一个随机组合：每个重建日给这 {par['size']} 只排一个随机顺序（{par['size']} 个均匀随机数的排序，numpy 的 PCG64，种子 {par['seed']}），拿前 {par['picks']} 只，等权；"
          f"在重建日收盘换仓，拿到下一个重建日收盘，中间不动。每边成本 {pc(par['cost_per_side'], 1)}，按实际换手算（新旧重合的只算权重差），第一次建仓也算。"
          f"平均每次重建换手 {nm(rep['turnover']['mean'])}（满换是 2），成本合每年约 {pc(rep['turnover']['cost_per_year'], 2)}；"
          f"{par['size']} 只等权平均每次换手 {nm(rep['turnover']['ew_mean'])}，成本每年约 {pc(rep['turnover']['ew_cost_per_year'], 2)}。",
          f"- 剔掉 {'、'.join(par['exclude'])}：同一个随机顺序里跳过这三只往后取，所以只有抽到它们的位置换了人。"
          f"{RB['n']} 个重建日里有 {RB['with_excluded_name']} 个的名单里有这三只中的至少一只；"
          f"{par['portfolios']:,} 个组合里有 {rep['ex3']['portfolios_changed']:,} 个至少被换过一次（按「组合 × 持有期」算是 {pc(rep['ex3']['share'])}）。",
          f"- 两个结束日：{par['end']}（主要的，{M['days']} 个交易日）；{par['end_codex']}（只用来和 Codex 比，{C['days']} 个交易日，SPY 也截到这天）。",
          f"- 收益用复权收盘（Yahoo 的 adjusted close，含分红）；SPY 是 `research/blackbox/prices.json` 的复权价，从 {par['exp15_from']} 起算和实验 15 存的 "
          f"`spy_hold` 一致（年化 {pc(SPY_EXP15['ann'], 2)}、最深回撤 {pc(-SPY_EXP15['mdd'], 1)}、收益 ÷ 波动 {nm(SPY_EXP15['sharpe'], 4)}，脚本里逐项核对）。", "",
          "和任务说明对不齐的地方（以 notes 那一行为准，拿不准的取不偷看、对我们不利的那边）：", "",
          f"- notes 写「用前一天为止的数据，当天名单里……」，「当天名单」可以读成重建日当天的名单，也可以读成前一天的。我按前一天的名单做（重建日当天才生效的调入调出不用）。"
          f"两种读法下 {par['size']} 只不一样的重建日有 {len(RB['list_of_t0_differs'])} 个"
          + (f"（{'；'.join(r['day'] + ' 差 ' + '、'.join(r['names']) for r in RB['list_of_t0_differs'])}）。" if RB["list_of_t0_differs"] else "。"),
          "- notes 的 ④ 没写「晚一天成交」；任务说明补了「当天收盘和晚一天各排一次，取对我们不利的」，照做，两个都列出来。",
          "- 任务说明里说 `Series.close` 是复权收盘。实际上 `close` 是 Yahoo 只按拆股调过的收盘（乘同样调过的成交量才是成交额），算收益用的是 `adj`（含分红的复权价）。排序照 `ranked()` 用 `close × vol`，收益用 `adj`。",
          f"- 「拿不到价的」notes 没写怎么数。我数的是：重建日前一个交易日的名单里，那天没有真实收盘的代码占多少；另外并排给「没有真实收盘或不足 {par['min_bars']} 根」的占比。", ""]

    L += ["## A. 随机组合的分布（结束日 " + M["last"] + "）", "",
          "| | " + " | ".join(f"{q * 100:g}% 分位" for q in QS) + f" | SPY | {par['size']} 只等权 |", "|---|" + "---:|" * (len(QS) + 2)]
    for key, name, fmt in (("ann", "年化收益", pc), ("vol", "日波动年化", pc), ("sharpe", "收益 ÷ 波动", nm), ("mdd", "最深回撤", pc)):
        L.append(f"| {name} | " + " | ".join(fmt(M["dist"][key][f"{q:g}"]) for q in QS) + f" | {fmt(M['spy'][key])} | {fmt(M['ew'][key])} |")
    L += ["", "（最深回撤是负数，1% 分位是跌得最深的那一头。）", "",
          f"- 跑赢 SPY 的随机组合：按年化收益 {pc(M['beat']['ann'])}，按「收益 ÷ 波动」{pc(M['beat']['sharpe'])}，两样都赢 {pc(M['beat']['both'])}。"
          f"也就是说 SPY 自己按年化排在随机组合的{top(M['rank']['spy']['ann'])}，按「收益 ÷ 波动」排在{top(M['rank']['spy']['sharpe'])}。",
          f"- {par['size']} 只等权：按年化排在随机组合的{top(M['rank']['ew']['ann'])}，按「收益 ÷ 波动」排在{top(M['rank']['ew']['sharpe'])}。",
          f"- 剔掉三只以后：年化中位数 {pc(M['dist_ex']['ann']['0.5'])}（不剔是 {pc(M['dist']['ann']['0.5'])}），跑赢 SPY 的占 {pc(M['beat_ex']['ann'])}（按年化）、{pc(M['beat_ex']['sharpe'])}（按收益 ÷ 波动）。",
          f"- 截到 {C['last']}：SPY 年化 {pc(C['spy']['ann'])}，随机组合中位数 {pc(C['dist']['ann']['0.5'])}，跑赢 SPY 的占 {pc(C['beat']['ann'])}（按年化）、{pc(C['beat']['sharpe'])}（按收益 ÷ 波动）。", ""]

    L += ["## ① 对数", "", "读法：转来的七个数逐个核，对不上的以我们的为准。", "",
          "| 哪个数 | 转来的 | 容差 | 我们的 | 结果 | 截到 " + C["last"] + " 的 |", "|---|---:|---:|---:|---|---:|"]
    for f in rep["forwarded"]:
        L.append(f"| {f['name']} | {pc(f['theirs'])} | ±{f['tol'] * 100:g} 个点 | {pc(f['ours'], 2)} | {f['verdict']} | {pc(f['ours_codex_end'], 2)} |")
    b80 = rep["forwarded"][5]
    F4 = M["four"]
    L += ["", f"- 「80 个里最好那个的中位数」：从 {par['portfolios']:,} 个里不放回抽 80 个取年化超额最大的，重复 {par['resamples']:,} 次取中位数，是 {pts(b80['ours'], 2)}；"
          f"用分位数 0.5^(1/80) 直接算是 {pts(b80['ours_by_quantile'], 2)}。",
          f"- 四条各自过的占比：跑赢 SPY {pc(F4['beat'])}、回撤比 SPY 浅 {pc(F4['shallower'])}、剔掉那三只仍赢 {pc(F4['ex_beat'])}、"
          f"前后两段（{par['split']} 切开）都赢 {pc(F4['halves'])}；四条全过 {pc(F4['all'], 2)}。",
          f"- 拿不到价的：最差的是 {MS['worst']['day']} 这个重建日（看的是 {MS['worst']['list_day']} 的名单，{MS['worst']['members']} 个代码里 {MS['worst']['no_close']} 个那天没有真实收盘），"
          f"{pc(MS['worst']['share'], 2)}；{RB['n']} 个重建日平均 {pc(MS['mean'], 2)}。把「不足 {par['min_bars']} 根」的也算上，最差 {pc(MS['worst_not_eligible'], 2)}、平均 {pc(MS['mean_not_eligible'], 2)}。", ""]

    L += ["## ② 门槛：试过 N 个版本，要好到什么程度", "",
          "读法：试过 N 个版本，要排进随机结果的前 1/(20×N)。括号里是 95% 区间（次序统计量：真正的那条线有 95% 的把握落在这两个随机结果之间）。", "",
          "| 试过几个 N | 要排进前 | 2 万个里该有几个在线上 | 每年比 SPY 多（95% 区间） | 收益 ÷ 波动（95% 区间） | N 个里最好那个的中位数：超额 | 同上：收益 ÷ 波动 |",
          "|---:|---:|---:|---|---|---|---|"]
    for t in par["trials"]:
        r = th[str(t)]
        L.append(f"| {t} | {pc(r['tail'], 3)} | {r['expected_above']:.1f} | {span(r['excess'], pts)} | {span(r['sharpe'], nm)} | "
                 f"{pts(r['excess']['best_median_resampled'])}（分位数法 {pts(r['excess']['best_median_quantile'])}） | "
                 f"{nm(r['sharpe']['best_median_resampled'])}（{nm(r['sharpe']['best_median_quantile'])}） |")
    t324 = th["324"]
    L += ["", f"- N 大的时候线上只有几个组合：N = 80 时 {th['80']['expected_above']:.1f} 个，N = 108 时 {th['108']['expected_above']:.1f} 个，N = 324 时 {t324['expected_above']:.1f} 个，"
          f"门槛的数本身就不稳，看区间。N = 324 那一行" + ("上界超出了抽到的最大值，只能给下界。" if t324["excess"]["high"] is None else "的区间最宽。"),
          "- 「N 个里最好那个的中位数」是另一种说法：什么都不会的人试 N 次、报最好的那次，一半的时候能报出这个数。它比门槛低得多——门槛要求的是「试 N 次还只有 5% 的机会碰到」。",
          f"- 剔掉三只的随机组合的门槛：N = 1 是 {pts(M['thresholds_ex']['1']['excess']['cut'])}、{nm(M['thresholds_ex']['1']['sharpe']['cut'])}，"
          f"N = 108 是 {pts(M['thresholds_ex']['108']['excess']['cut'])}、{nm(M['thresholds_ex']['108']['sharpe']['cut'])}。", ""]

    L += ["## ③ Codex 最好的那个", "",
          f"读法：全部的、剔三只的各取它自己报的年化最高的一个，超额 = 它的年化 − 它自己的 SPY（{pc(X['spy']['cagr'], 2)}），N = {X['trials']}，"
          f"和截到 {C['last']} 的随机组合比（剔三只的和剔三只的随机组合比）。超额和「收益 ÷ 波动」都过门槛 →「{V_NOT_LUCK}」；都没过 →「{V_LUCK}」；过一样 →「{V_UNSURE}」。", "",
          "| | 哪个版本 | 它报的年化 | 比它的 SPY 多 | 门槛（95% 区间） | 过没过 | 它报的收益 ÷ 波动 | 门槛（95% 区间） | 过没过 | 读法 |",
          "|---|---|---:|---:|---|---|---:|---|---|---|"]
    for key, name in (("all", "全部股票"), ("ex3", "剔掉三只")):
        g = X[key]
        b = g["best_cagr"]
        L.append(f"| {name}（{g['n']} 个里年化最高的） | `{b['case']}` | {pc(b['cagr'], 2)} | {pts(b['excess'], 2)} | {span(g['cut']['excess'], pts)} | "
                 f"{'过' if b['excess_pass'] else '没过'} | {nm(b['sharpe'], 3)} | {span(g['cut']['sharpe'], nm)} | {'过' if b['sharpe_pass'] else '没过'} | **{b['verdict']}** |")
    L.append("")
    for key, name in (("all", "全部股票"), ("ex3", "剔掉三只")):
        b, s = X[key]["best_cagr"], X[key]["best_sharpe"]
        L.append(f"- {name}：年化最高的 `{b['case']}` 的超额排在随机组合的{top(b['excess_ahead'])}（{par['portfolios']:,} 个里有 {b['excess_ahead_n']:,} 个比它高），"
                 f"「收益 ÷ 波动」排在{top(b['sharpe_ahead'])}（{b['sharpe_ahead_n']:,} 个比它高），它报的最深回撤 {pc(b['dd'])}。"
                 f"只报、不进读法：「收益 ÷ 波动」最高的是 `{s['case']}`（{nm(s['sharpe'], 3)}，年化 {pc(s['cagr'], 2)}，比它的 SPY {pts(s['excess'], 2)}，最深回撤 {pc(s['dd'])}），"
                 f"「收益 ÷ 波动」排在随机组合的{top(s['sharpe_ahead'])}（{s['sharpe_ahead_n']:,} 个比它高），超额排在{top(s['excess_ahead'])}；"
                 f"门槛是同一个，超额{'过' if s['excess_pass'] else '没过'}、收益 ÷ 波动{'过' if s['sharpe_pass'] else '没过'}。")
    c108, c108x = C["thresholds"][str(X["trials"])], C["thresholds_ex"][str(X["trials"])]
    L += [f"- 并排看（不进读法）：从随机组合里取 {X['trials']} 个、报最好的那个，中位数是比 SPY 多 {pts(c108['excess']['best_median_resampled'])}、"
          f"「收益 ÷ 波动」{nm(c108['sharpe']['best_median_resampled'])}（两项各取各的最好）；剔三只的随机组合是 {pts(c108x['excess']['best_median_resampled'])}、{nm(c108x['sharpe']['best_median_resampled'])}。",
          f"- 不可比的地方：Codex 的方案有大盘的闸、止损，空仓时拿 SPY 或现金，仓位不是一直满的，所以它的回撤和波动天生比「一直满仓五只」小，"
          f"「收益 ÷ 波动」这一项对它有利；它的收益是自己报的、扣过它自己的成本，数据没公开，没法重算；它的「收益 ÷ 波动」怎么算的没写（有没有减利率、按什么年化），可能和我们的不一样；"
          f"它的 SPY 年化 {pc(X['spy']['cagr'], 2)}、收益 ÷ 波动 {nm(X['spy']['sharpe'], 3)}，我们截到同一天的 SPY 是 {pc(X['our_spy']['ann'], 2)}、{nm(X['our_spy']['sharpe'], 3)}"
          f"（它在第一天开盘买、整数股；我们从第一天收盘算起）。按读法超额用的是它自己的 SPY。",
          f"- 试过几个：六个文件里一共 {X['candidates']} 个候选，名字里带 leaders150 的 {X['candidates_leaders150']} 个；读法写死的是 N = {X['trials']}，照它用。"
          f"如果按 {X['candidates']} 个算，门槛只会更高。", ""]

    L += ["## ④ 我们自己的选股（实验 15 存的池二、池三、池四）", "",
          f"读法：只按「收益 ÷ 波动」排名次。前 5% →「{V_TOP}」；5%–50% →「{V_MID}」；后一半 →「{V_LOW}」。当天收盘成交和晚一天成交各排一次，取对我们不利的那个。"
          f"两边的日子对齐了：随机组合也只算 {par['exp15_from']} 到 {M['last']} 这 {M['days'] - O['shift']['first_days_dropped']} 天的收益"
          f"（去掉头 {O['shift']['first_days_dropped']} 天，随机组合「收益 ÷ 波动」的中位数从 {nm(O['shift']['median_sharpe_from_start'], 3)} 变成 {nm(O['shift']['median_sharpe_from_exp15'], 3)}）。"
          f"同一段里 SPY 的「收益 ÷ 波动」是 {nm(O['spy']['sharpe'], 3)}，排在随机组合的{top(O['spy']['ahead'])}。", "",
          "| 池子 | 哪一行 | 收益 ÷ 波动（当天收盘） | 排在随机组合的 | 收益 ÷ 波动（晚一天） | 排在随机组合的 | 取不利的 | 读法 |", "|---|---|---:|---:|---:|---:|---:|---|"]
    for r in O["rows"]:
        L.append(f"| {r['name']} | {r['line_name']} | {nm(r['same']['sharpe'], 3)} | {top(r['same']['ahead'])} | {nm(r['late']['sharpe'], 3)} | "
                 f"{top(r['late']['ahead'])} | {top(r['ahead_read'])} | {r['verdict']} |")
    L += ["", "- 「不设闸」是实验 15 里的「乙」（同一套规则、把大盘那道闸关掉）。池子的规则总仓位最多八成、设闸时更低，随机组合一直满仓；「收益 ÷ 波动」不受仓位大小影响，所以只比这一项。", ""]

    L += ["## ⑤ 逐年", "", "读法：每年随机组合跑赢 SPY 的比例、中位数差几个点（只描述）。", "",
          f"| 年份 | 交易日 | SPY | 随机组合中位数 | 中位数比 SPY | 跑赢 SPY 的占比 | {par['size']} 只等权 | 等权比 SPY |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for y, v in yrs.items():
        L.append(f"| {y}{'（不足一年）' if v['days'] < 240 else ''} | {v['days']} | {sg(v['spy'])} | {sg(v['median'])} | {pts(v['median_gap'])} | {pc(v['beat'])} | {sg(v['ew'])} | {pts(v['ew_gap'])} |")
    best_y, worst_y = max(yrs, key=lambda y: yrs[y]["beat"]), min(yrs, key=lambda y: yrs[y]["beat"])
    L += ["", f"- 跑赢比例最高的是 {best_y} 年（{pc(yrs[best_y]['beat'])}），最低的是 {worst_y} 年（{pc(yrs[worst_y]['beat'])}）；"
          f"随机组合中位数不如 SPY 的年份：{'、'.join(lag) if lag else '没有'}。", ""]

    L += ["## 不足", "",
          f"- **拿不到价的**：每个重建日前一天的名单里，平均 {pc(MS['mean'], 1)}、最差 {pc(MS['worst']['share'], 1)}（{MS['worst']['day']}）的代码在手上没有价（多半是后来被买走或退市、Yahoo 不再提供的），它们进不了这 {par['size']} 只。"
          f"被买走的通常带溢价、倒掉的归零，两头都漏了，方向说不死；第一个重建日漏 {pc(MS['by_rebuild'][0]['share'], 1)}，最后一个漏 {pc(MS['by_rebuild'][-1]['share'], 1)}。持有期间中途没价的另数："
          + (f"{len(DD['pool'])} 次（{'；'.join(f'{d} 那一期的 {y}，最后一个价在 {last}' for d, y, last in DD['pool'])}），"
             f"按规则停在最后的价、下次重建换掉；{par['portfolios']:,} × {RB['n']} 个「组合 × 持有期」里有 {DD['portfolio_periods']:,} 个拿到过这样的票（{pc(DD['share_of_portfolio_periods'], 2)}）。"
             if DD["pool"] else f"0 次——{RB['names_ever']} 只进过名单的票里，价格在 {M['last']} 之前结束的有 {DD['pool_series_ending_before_end']} 只。"
             "这不是因为没有退市的，而是手上的价格只有今天还查得到的代码，退市、被买走的从头就拿不到（就是上面那一类）。")
          + "停在最后的价对被现金收购的大体公道，对之后还在跌的偏乐观。",
          "- **名次不是 p 值**：随机组合之间高度相关（同一段行情、同一批 150 只、每次只拿 5 只），「前百分之几」只是在这把尺子上的位置；"
          "「1/(20×N)」把试过的 N 个版本当成互相独立，实际的版本之间很像，这样算偏严；反过来，没登记的试验没算进 N，又偏松。",
          f"- **只有一段行情**：{RB['days'][0]} 到 {M['last']}，随机组合年化的中位数比 SPY {pts(M['dist']['ann']['0.5'] - M['spy']['ann'])}、比 {par['size']} 只等权 {pts(M['dist']['ann']['0.5'] - M['ew']['ann'])}；换一段行情这把尺子的刻度会变。门槛的数不能搬到别的时段用。",
          f"- **这批股票是哪天定的**：每个重建日用它前一个交易日的名单和成交额现定，没有用今天的名单；名单来自 fja05680/sp500（最后一行 {rep['sources']['members']['last_row']}，之后沿用）。",
          "- **和被比的方案不一样的地方**：随机组合一直满仓 5 只、60 个交易日换一次、每边成本 0.1%；Codex 的方案有闸、有止损、空仓拿 SPY，成本和成交价是它自己的算法，起点是 2018-01-02 开盘；"
          "我们的池子规则仓位不满、每天可以换、成本每边 0.05%，池二是整个标普 500、池四一半是 ETF，都不是「150 只里拿 5 只」。所以 ③ 的超额那一项和 ④ 只当位置看。",
          f"- **门槛的误差**：N ≥ 80 时线上只有十来个甚至三个组合；要把 N = 324 的门槛量准，得抽几十万个组合。今晚按写死的 {par['portfolios']:,} 个做，没有加抽。",
          "- 成交额排序用的是 Yahoo 按后来拆股调过的收盘 × 调过的成交量，乘积等于当时的成交额；没有设价格下限，所以不需要把价格乘回去。", ""]

    sc = rep["selfcheck"]
    L += ["## 核对", "",
          f"- `python3 -m hero.research_random_pool --selftest`：造出来的小数据上查——名单和排序只用到重建日前一天为止的数据（改掉重建日当天和以后的价格、成交量、名单，结果不变）、"
          "成本和换手、中途没价、同一个种子两次一样、所有股票收益相同时组合收益等于那个收益减成本、剔三只的换法、分位数区间。",
          f"- 抽了第 {'、'.join(str(i) for i in sc['slow_recompute']['portfolios'])} 号三个组合（各带剔三只的版本）和 {par['size']} 只等权，用另一种写法（按股数逐日算市值）重算："
          f"逐日收益、年化、最深回撤、收益 ÷ 波动都对上（差都在 {sc['slow_recompute']['within']:g} 以内，对不上脚本就停）。",
          f"- SPY 从 {par['exp15_from']} 起的年化、最深回撤、收益 ÷ 波动和实验 15 存的一致；做法和读法两段文字和 notes 里的一字不差（脚本里比对）。",
          f"- 同一份代码再跑一遍一模一样：`--check` 重算后逐项比（年化数组的摘要 {sc['digest']['ann']}）。", "",
          f"数据：`research/{DAY}-{NAME}.json`。", ""]
    return "\n".join(L)


# ---- selftest (made-up data) ----
def synth_world(n_days: int = 260, n_names: int = 24, seed: int = 5, same: dict | None = None, flat: float | None = None,
                edit=None, member_rows=None) -> tuple[P.World, dict]:
    """Made-up names N00 .. on a made-up weekday calendar; adjusted close differs from close unless `flat`."""
    rnd = random.Random(seed)
    dates, d = [], date(2020, 1, 1)
    while len(dates) < n_days:
        if d.weekday() < 5:
            dates.append(d.isoformat())
        d += timedelta(days=1)
    spy, x = [], 100.0
    for _ in dates:
        x *= 1 + rnd.gauss(0.0004, 0.01)
        spy.append(x)
    rows = {}
    for j in range(n_names):
        p, out = 5.0 + 3 * j, []
        for i, dd in enumerate(dates):
            p *= 1 + (flat if flat is not None else rnd.gauss(0.0004, 0.02))
            v = 1e5 * (1 + j % 5) * (0.5 + rnd.random())
            out.append((dd, p, v, p if flat is not None else p * (0.7 + 0.3 * i / n_days)))
        rows[f"N{j:02d}"] = out
    if edit:
        edit(rows, dates)
    mem = member_rows(dates, sorted(rows)) if member_rows else [(dates[0], frozenset(rows))]
    world = P.World(dates, {R.REGIME: spy}, P.Members(mem), rows_of=lambda y: (rows.get(y), y), splits_of=lambda y: [],
                    renames={}, unusable={}, same=same or {})
    return world, rows


def selftest() -> int:
    np = numpy_or_none()
    fails = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + note if note and not cond else ''}")
        if not cond:
            fails.append(name)

    kw = {"size": 8, "lookback": 10, "min_bars": 10}

    # a. rebuild days
    w, _ = synth_world()
    d = w.dates
    ok("a. rebuild days: the start, then every `step` days, only while a holding period still follows",
       rebuild_days(d, d[60], d[259], 20) == list(range(60, 259, 20)) and rebuild_days(d, d[60], d[100], 20) == [60, 80]
       and rebuild_days(d, d[60], d[101], 20) == [60, 80, 100])

    # b. the pool reads nothing from day t0 on
    base = pool_at(w, 100, **kw)

    def future(rows, dates):
        for j, s in enumerate(sorted(rows)):
            rows[s] = [(dd, c * 3, v * (j + 1) * 7, a * 0.5) if dd >= dates[100] else (dd, c, v, a) for dd, c, v, a in rows[s]]

    def list_changes(dates, names):
        return [(dates[0], frozenset(names)), (dates[100], (frozenset(names) - set(base["names"][:3])) | {"NEW"})]

    w2, _ = synth_world(edit=future, member_rows=list_changes)
    ok("b. prices, volumes and the list changed from day t0 on: the same 8 names in the same order",
       pool_at(w2, 100, **kw)["names"] == base["names"] and len(base["names"]) == 8 and base["members"] == 24)
    ok("b. read with the list of day t0 instead, the pool is another one (the alternative reading is really different)",
       pool_at(w2, 100, **kw, list_on_t0=True)["names"] != base["names"]
       and not set(pool_at(w2, 100, **kw, list_on_t0=True)["names"]) & set(base["names"][:3]))
    outsider = next(f"N{j:02d}" for j in range(24) if f"N{j:02d}" not in base["names"])

    def loud(rows, dates):
        rows[outsider] = [(dd, c, v * 1e6, a) if dd == dates[99] else (dd, c, v, a) for dd, c, v, a in rows[outsider]]

    w3, _ = synth_world(edit=loud)
    ok("b. a volume changed on day t0 - 1 does change the pool (the check has teeth)", pool_at(w3, 100, **kw)["names"][0] == outsider)

    def left_before(dates, names):
        return [(dates[0], frozenset(names)), (dates[99], frozenset(names) - {base["names"][0]})]

    w4, _ = synth_world(member_rows=left_before)
    ok("b. a name that left the list on day t0 - 1 is not in the pool; it still is for the rebuild a day earlier",
       base["names"][0] not in pool_at(w4, 100, **kw)["names"] and base["names"][0] in pool_at(w4, 99, **kw)["names"])

    # c. who is eligible
    def odd(rows, dates):
        rows["N00"] = [r for r in rows["N00"] if r[0] >= dates[38]]            # 62 real closes up to day 99
        rows["N01"] = [r for r in rows["N01"] if r[0] >= dates[37]]            # 63
        rows["N02"] = [r for r in rows["N02"] if r[0] != dates[99]]            # no close on day t0 - 1
        rows["N03"] = [(dd, c * 0.001, v * 1e9, a) for dd, c, v, a in rows["N03"]]     # a cent stock, huge volume
        rows["N04"] = [(dd, c, v * 1e3, a) for dd, c, v, a in rows["N04"]]
        rows["N05"] = [(dd, c, v * 1e2, a) for dd, c, v, a in rows["N05"]]

    w5, _ = synth_world(edit=odd, same={"N05": "N04"})
    p5 = pool_at(w5, 100, size=30, lookback=63, min_bars=63)
    ok("c. 62 real closes: out; 63: in; no close on day t0 - 1: out (counted as no price); no price floor",
       "N00" not in p5["names"] and p5["short"] == ["N00"] and "N01" in p5["names"] and p5["no_close"] == ["N02"]
       and p5["names"][0] == "N03" and w5.series("N03").close[99] < 1)
    ok("c. two share classes of one company: only the one with the larger dollar volume stays",
       "N04" in p5["names"] and "N05" not in p5["names"] and len(p5["names"]) == 24 - 3)

    if np is None:
        print("没有 numpy，抽样那几项没查（用 /usr/bin/python3.13 跑）")
        return 1

    # d. cost and turnover by hand
    prep = {"t_start": 0, "end": 3, "ids": {"A": 0, "B": 1, "C": 2},
            "periods": [{"names": ["A", "B", "C"], "rel": [[1, 1, 1], [1.5, 1, 1], [2, 1, 1]]},
                        {"names": ["C", "A", "B"], "rel": [[1, 1, 1], [1.1, 0.9, 1.0]]}]}
    s1 = simulate(np, prep, [np.array([[0, 1]]), np.array([[1, 0]])], 0.001)
    s2 = simulate(np, prep, [np.array([[0, 1]]), np.array([[1, 2]])], 0.001)
    ok("d. by hand: first purchase costs 0.1%; A doubled so it is 2/3 of the book; A kept, B out, C in is a turnover of 1",
       np.allclose(s1["rets"][0], [0.25 - 0.001, 0.2, -0.001], atol=1e-15) and np.allclose(s1["turn"][:, 0], [1.0, 1.0], atol=1e-15))
    ok("d. by hand: both names kept, only the drift is traded back: turnover 1/3",
       np.allclose(s2["turn"][:, 0], [1.0, 1 / 3], atol=1e-15) and abs(s2["rets"][0][2] - (-0.05 - 0.001 / 3)) < 1e-15)

    # e. a series that ends inside a holding period
    def ends(rows, dates):
        rows["N20"] = [(dd, c, v * 1e3, a) for dd, c, v, a in rows["N20"] if dd <= dates[110]]
        rows["N21"] = [(dd, c, v * 1e3, a) for dd, c, v, a in rows["N21"] if dd <= dates[99]]

    w6, _ = synth_world(edit=ends)
    pr6 = prepare(w6, w6.dates[100], w6.dates[150], 20, **kw)
    p0, p1 = pr6["periods"][0], pr6["periods"][1]
    j20, j21 = p0["names"].index("N20"), p0["names"].index("N21")
    ok("e. a series ending on day t0 + 10 stays at its last price to the next rebuild; one ending on t0 - 1 is bought and stays flat; both listed",
       sorted(p0["dead"]) == [["N20", w6.dates[110]], ["N21", w6.dates[99]]] and p0["rel"][10][j20] == p0["rel"][20][j20] != p0["rel"][9][j20]
       and all(r[j21] == 1.0 for r in p0["rel"]) and "N20" not in p1["names"] and "N21" not in p1["names"] and not p1["dead"])
    others = [j for j in range(8) if j not in (j20, j21)]
    pk = [np.array([[j20, j21, others[0]]]), np.array([[0, 1, 2]]), np.array([[0, 1, 2]])]
    s6 = simulate(np, pr6, pk, 0.001)
    slow = slow_one(w6, pr6["days"], pr6["end"], [[pd["names"][j] for j in q[0]] for pd, q in zip(pr6["periods"], pk)], 0.001)
    ok("e. the same book share by share, day by day: the same daily returns; the dead names are sold at the next rebuild",
       max(abs(a - float(b)) for a, b in zip(slow, s6["rets"][0])) < 1e-12 and len(slow) == 50 and s6["turn"][1, 0] > 1.3)

    # f. the draw
    w7, _ = synth_world(n_days=400, n_names=30, seed=11)
    pr7 = prepare(w7, w7.dates[100], w7.dates[399], 20, size=12, lookback=10, min_bars=10)
    ban = tuple(pr7["periods"][0]["names"][:3])
    a = draw(np, pr7, n=300, seed=7, m=5, exclude=ban)
    b = draw(np, pr7, n=300, seed=7, m=5, exclude=ban)
    c = draw(np, pr7, n=300, seed=8, m=5, exclude=ban)
    ok("f. the same seed twice: the same picks and the same returns to the last bit; another seed: other picks",
       all((x == y).all() for x, y in zip(a["picks"], b["picks"])) and (a["rets"] == b["rets"]).all()
       and (a["rets_ex"] == b["rets_ex"]).all() and not all((x == y).all() for x, y in zip(a["picks"], c["picks"])))
    ok("f. five different names each time, each name drawn about equally often",
       all(len(set(row)) == 5 for pk_ in a["picks"] for row in pk_.tolist())
       and max(abs(np.bincount(np.concatenate([q.ravel() for q in a["picks"]]), minlength=12) / (300 * 5 * len(a["picks"])) - 1 / 12)) < 0.01)
    w8, _ = synth_world(n_days=400, n_names=30, seed=11, edit=lambda rows, dates: rows.update(
        {s: [(dd, c * (1 + (i % 7) / 50), v, a * (1 + (i % 5) / 40)) for i, (dd, c, v, a) in enumerate(r)] for s, r in rows.items()}))
    pr8 = prepare(w8, w8.dates[100], w8.dates[399], 20, size=12, lookback=10, min_bars=10)
    ok("f. the picks depend on the seed only, not on prices",
       all((x == y).all() for x, y in zip(a["picks"], draw(np, pr8, n=300, seed=7, m=5, exclude=ban)["picks"])) and pr8["periods"][3]["rel"] != pr7["periods"][3]["rel"])
    sl_gap = 0.0
    for i in range(12):
        for picks, rets in ((a["picks"], a["rets"]), (a["picks_ex"], a["rets_ex"])):
            held = [[pd["names"][j] for j in q[i]] for pd, q in zip(pr7["periods"], picks)]
            sl_gap = max(sl_gap, max(abs(x - float(y)) for x, y in zip(slow_one(w7, pr7["days"], pr7["end"], held), rets[i])))
    ew_slow = slow_one(w7, pr7["days"], pr7["end"], [pd["names"] for pd in pr7["periods"]])
    ok("f. twelve random books, with and without the excluded names, and the equal-weight pool: share by share gives the same daily returns",
       sl_gap < 1e-12 and max(abs(x - float(y)) for x, y in zip(ew_slow, a["ew"])) < 1e-12, f"{sl_gap}")
    st = stats(np, a["rets"])
    pl = plain([float(x) for x in a["rets"][3]], pr7["dates"])
    eq = [1.0]
    for r in a["rets"][3]:
        eq.append(eq[-1] * (1 + float(r)))
    ok("f. the array numbers are hero.indicators' sharpe and max_drawdown and research_evolve_persist.metrics' annualized return",
       abs(float(st["sharpe"][3]) - sharpe([float(x) for x in a["rets"][3]])) < 1e-12 and abs(float(st["mdd"][3]) - max_drawdown(eq)) < 1e-12
       and abs(float(st["ann"][3]) - pl["ann"]) < 1e-12 and abs(float(st["vol"][3]) - pl["vol"]) < 1e-12 and len(pr7["dates"]) == a["rets"].shape[1] == 299)

    # g. without the three names
    rng = np.random.Generator(np.random.PCG64(3))
    order = orders(np, rng, 500, 12)
    banned = [3, 7, 9]
    ex = first_allowed(np, order, banned, 5)
    want = [[x for x in row if x not in banned][:5] for row in order.tolist()]
    clean = [i for i, row in enumerate(order.tolist()) if not set(row[:5]) & set(banned)]
    ok("g. excluded names: each row is its own order with the three skipped; rows that drew none of them are untouched; the others keep their other names",
       ex.tolist() == want and 0 < len(clean) < 500 and all(ex[i].tolist() == order[i, :5].tolist() for i in clean)
       and all(set(order[i, :5].tolist()) - set(banned) <= set(ex[i].tolist()) for i in range(500))
       and sorted(order[0].tolist()) == list(range(12)))
    ban_ix = [[j for j, y in enumerate(pd["names"]) if y in ban] for pd in pr7["periods"]]
    ok("g. in the draw: no excluded name is ever held; where the base book held none the two books are the same",
       all(not np.isin(q, np.array(bx)).any() for q, bx in zip(a["picks_ex"], ban_ix) if bx)
       and all(((q == e).all(axis=1) | np.isin(q, np.array(bx + [-1])).any(axis=1)).all() for q, e, bx in zip(a["picks"], a["picks_ex"], ban_ix))
       and a["ex_changed"] > 0 and a["banned_in_pool"] >= 1)

    # h. every stock earns the same: the book earns that, less cost
    g = 0.001
    w9, _ = synth_world(n_days=400, n_names=30, seed=11, flat=g)
    pr9 = prepare(w9, w9.dates[100], w9.dates[399], 20, size=12, lookback=10, min_bars=10)
    f = draw(np, pr9, n=200, seed=7, m=5, exclude=())
    worst = 0.0
    for i in range(200):
        tot, prev = 1.0, None
        for k, (pd, q) in enumerate(zip(pr9["periods"], f["picks"])):
            names = {pd["names"][j] for j in q[i]}
            turn = 1.0 if prev is None else 2 * len(names - prev) / 5
            worst = max(worst, abs(turn - float(f["turn"][k, i])))
            L = len(pd["rel"]) - 1
            tot *= (1 + g - 0.001 * turn) * (1 + g) ** (L - 1)
            prev = names
        worst = max(worst, abs(tot - float(np.prod(1 + f["rets"][i]))))
    plain_ann = (1 + g) ** 252 - 1
    ok("h. all stocks earn 0.1% a day: turnover is 2 x (names replaced) / 5, and the book's growth is that return less 0.1% x turnover on each rebuild",
       worst < 1e-10 and (stats(np, f["rets"])["ann"] < plain_ann).all() and float(stats(np, f["rets"])["ann"].min()) > plain_ann - 0.04, f"{worst}")
    ok("h. the equal-weight pool: nothing to trade while the pool is the same, so only the names that changed cost",
       all(abs(float(f["turn_ew"][k]) - (1.0 if k == 0 else 2 * len(set(pd["names"]) - set(pr9["periods"][k - 1]["names"])) / 12)) < 1e-10
           for k, pd in enumerate(pr9["periods"])))

    # i. thresholds
    ju, jl = tail_interval(50, 0.1)
    cdf = [sum(math.comb(50, j) * 0.1 ** j * 0.9 ** (50 - j) for j in range(k + 1)) for k in range(51)]
    ok("i. the order-statistic interval is the binomial one (n = 50 by direct sums), and covers at least 95%",
       max(abs(x - y) for x, y in zip(binom_cdf(50, 0.1, 50), cdf)) < 1e-12 and cdf[ju] <= 0.025 < cdf[ju + 1]
       and cdf[jl] >= 0.975 > cdf[jl - 1] and cdf[jl] - cdf[ju] >= 0.95)
    ok("i. 20,000 draws: the top 1 / 6480 cut has no upper bound in the sample, the top 5% cut has one",
       tail_interval(20000, 1 / 6480)[0] == -1 and tail_interval(20000, 0.05)[0] > 900 and tail_interval(20000, 0.05)[1] < 1100)
    x = np.random.Generator(np.random.PCG64(1)).permutation(20000) / 20000.0
    rng2 = np.random.Generator(np.random.PCG64(2))
    idx = {t: subsets(np, 20000, t, 2000, rng2) for t in (1, 80)}
    tab = threshold_table(np, x, x, (1, 80), idx)
    ok("i. on 0 .. 1 in 20,000 steps: the top-5% cut is 0.95 with 1,000 above, between the 5% bounds (12.5 expected above the top 1 / 1600 cut, 13 found); subsets hold different entries",
       abs(tab["1"]["excess"]["cut"] - 0.95) < 1e-4 and tab["1"]["excess"]["above"] == 1000 and tab["1"]["excess"]["low"] < 0.95 < tab["1"]["excess"]["high"]
       and tab["80"]["excess"]["above"] == 13 and all(len(set(r)) == 80 for r in idx[80][:50].tolist()) and idx[1].shape == (2000, 1))
    ok("i. the median of the best of 80 is the 0.5 ** (1 / 80) quantile, by drawing as well",
       abs(tab["80"]["excess"]["best_median_quantile"] - 0.5 ** (1 / 80)) < 1e-4
       and abs(tab["80"]["excess"]["best_median_resampled"] - 0.5 ** (1 / 80)) < 0.002 and abs(tab["1"]["excess"]["best_median_resampled"] - 0.5) < 0.03)

    # j. the readings
    ok("j. reading 3: both pass / neither / one; reading 4: top 5% / 5% .. 50% / lower half",
       (luck(True, True), luck(False, False), luck(True, False), luck(False, True)) == (V_NOT_LUCK, V_LUCK, V_UNSURE, V_UNSURE)
       and (place(0.05), place(0.0501), place(0.5), place(0.5001)) == (V_TOP, V_MID, V_MID, V_LOW))
    blk, _ = block(np, a["rets"], a["rets_ex"], a["ew"], [0.0005] * 299, pr7["dates"], pr7["dates"][150], {1: subsets(np, 300, 1, 50, rng2)}, trials=(1,))
    ok("j. a block: shares between 0 and 1, the four conditions together no more frequent than any one of them, years add up",
       0 <= blk["four"]["all"] <= min(blk["four"][k] for k in ("beat", "shallower", "ex_beat", "halves")) <= 1
       and sum(v["days"] for v in blk["years"].values()) == 299 and abs(blk["beat"]["ann"] - blk["rank"]["spy"]["ann"]) < 1e-15)
    notes = NOTES.read_text() if NOTES.exists() else ""
    ok("j. METHOD and READING are the text of notes/experiments.md", METHOD in notes and READING in notes)

    print(f"{len(fails)} failed" if fails else "all ok")
    return 1 if fails else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    np = numpy_or_none()
    if np is None and os.path.exists(NUMPY_PYTHON) and os.path.realpath(sys.executable) != os.path.realpath(NUMPY_PYTHON):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(x for x in (str(R.ROOT), os.environ.get("PYTHONPATH")) if x)}
        os.execve(NUMPY_PYTHON, [NUMPY_PYTHON, "-m", "hero.research_random_pool", *args], env)
    if "--selftest" in args:
        return selftest()
    if np is None:
        raise SystemExit(f"抽样要 numpy；这台机器上 {NUMPY_PYTHON} 有")
    t0 = time.monotonic()
    rep, text, md = compute(np)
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
    M, X = rep["main"], rep["codex"]
    print(f"随机组合年化中位数 {M['dist']['ann']['0.5']:.2%}，SPY {M['spy']['ann']:.2%}，{SIZE} 只等权 {M['ew']['ann']:.2%}；"
          f"跑赢 SPY 的占 {M['beat']['ann']:.1%}（按收益 ÷ 波动 {M['beat']['sharpe']:.1%}）")
    print("① " + "；".join(f"{f['name']} {f['ours']:.2%}（转来 {f['theirs']:.1%}）{f['verdict']}" for f in rep["forwarded"]))
    print("② " + "；".join(f"N={t}: {M['thresholds'][str(t)]['excess']['cut']:+.1%} / {M['thresholds'][str(t)]['sharpe']['cut']:.2f}" for t in TRIALS))
    print(f"③ 全部：{X['all']['best_cagr']['verdict']}；剔三只：{X['ex3']['best_cagr']['verdict']}")
    print("④ " + "；".join(f"{r['pool']} {r['line_name']} 前 {r['ahead_read']:.1%} {r['verdict']}" for r in rep["ours"]["rows"]))
    print(f"wrote {PATH.relative_to(R.ROOT)} and {md_path.relative_to(R.ROOT)}（{took:.0f} 秒）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
