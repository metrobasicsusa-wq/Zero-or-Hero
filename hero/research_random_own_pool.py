"""Same days, same number of names, same weights, other names: how much of our stock rule's result is the names?
(follow-up to daily experiment 20, 12-24 evening; notes/experiments.md, 待做 31; also the one extra number 待做 28 reports)

Experiment 20 put our pools on a general ruler: five of the 150 most traded, held for 60 trading days. That ruler
differs from our rule in everything at once -- pool, exposure, holding time, cost. Here only the names differ.

The rule runs as it is on experiment 15's point-in-time pools (research_pit_pool.walk: generation 5, the engine
untouched) and its weights are recorded day by day. A dart-thrower keeps the whole schedule -- the day a slot opens,
the slot's weight every day, the day it closes, the gate -- and only puts another name in the slot: when the rule
opens a slot, the dart-thrower draws one of that day's candidates of the same pool, each equally likely, not one it
held yesterday and not one it already holds today. So its turnover, and its cost, is the rule's to the cent. A name
that stops being a candidate while its slot is open is replaced the same day by a new draw (that extra turnover is
charged; counted). N dart-throwers per run, the seed fixed. `same` / `late` are experiment 14's two versions: the
weights of day t earn close t -> t + 1, or the day after.

Beside them, SPY twice: at the rule's own total exposure day by day (same cost expression), and at the window's
average exposure held flat (no cost; the average is only known afterwards). A year of the rule is then the sum of
  SPY flat  +  timing (SPY at the rule's exposure - SPY flat)
            +  pool, a handful of names, switching (median dart - SPY at the rule's exposure)
            +  names (rule - median dart).

A second kind, the lazy dart-thrower, drops the schedule as well: on the first trading day of each month it draws
five new names from the same pool (`lazy_schedule`: all five slots change, so it pays a full turn a month), always
80% invested, no gate. That is what the pool gives to someone who knows nothing and hardly trades.

What it cannot say: the dart-throwers share one market and one schedule, so a rank is a place on a ruler, not a
p-value. On 2018-2026 the numbers were looked at after a rougher version had been seen (no line, description only).
On the earlier years 待做 28 reports the same number, worked out by this module as it stands: `compare`.

Run: python3 -m hero.research_random_own_pool             recompute, write research/2026-12-25-random-own-pool.{json,md}
     python3 -m hero.research_random_own_pool --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_random_own_pool --selftest  made-up data
     numpy is needed; under an interpreter without it the module re-runs itself with /usr/bin/python3.13.
"""

from __future__ import annotations

import bisect
import json
import math
import os
import sys
import time

from hero import backtest
from hero import research_evolve_knobs as K
from hero import research_evolve_persist as R
from hero import research_pit_pool as P
from hero import research_random_pool as Q
from hero.strategies import momentum

DAY, NAME = "2026-12-25", "random-own-pool"     # the page's date is fixed, so a rerun writes the same bytes
PATH = R.ROOT / "research" / f"{DAY}-{NAME}.json"
N, SEED = 10_000, 20261225
POOLS = ("p2", "p3", "p4")
LINES = (("jia", "设闸"), ("yi", "不设闸"))
VERSIONS = (("same", "当天收盘"), ("late", "晚一天"))
QS = (0.05, 0.25, 0.5, 0.75, 0.95)
SAMPLE = 3                                      # dart-throwers recomputed the slow way, by name


# ---- the rule's schedule ----
def recorded(pool: P.Pool, start: int, end: int, bear: list[bool] | None) -> dict:
    """research_pit_pool.walk with the engine's weights kept: weights[i] is what it wants after the close of day start + i."""
    log, real = [], momentum.target_weights

    def keep(*a, **k):
        w = real(*a, **k)
        log.append(dict(w))
        return w

    momentum.target_weights = keep
    try:
        run = P.walk(pool, P.GEN5, R.REGIME, R.MAX_POS, start, end, bear=bear)
    finally:
        momentum.target_weights = real
    return {"weights": log, "same": run["same"], "late": run["late"], "turn": run["turn"], "start": start}


_CTX: dict = {}


def _job(job: tuple) -> dict:
    key, line, start, end = job
    return recorded(_CTX["pools"][key], start, end, None if line == "jia" else _CTX["off"])


# ---- the dart-throwers ----
def darts(np, pool: P.Pool, run: dict, n: int = N, seed=SEED, cost: float = backtest.COST, choose=None, keep: int = 0) -> dict:
    """(n, days) returns of n dart-throwers on one recorded run. `choose(i, slot)` -> a name replaces the draw (tests);
    `keep`: remember the names of the first `keep` of them, day by day."""
    start, weights, T = run["start"], run["weights"], len(run["weights"])
    cands = [pool.cand(start + i) for i in range(T)]
    names = sorted({s for c in cands for s in c})
    col = {s: j for j, s in enumerate(names)}
    ret = np.full((len(names), T), np.nan)
    for s, j in col.items():
        sr = pool.get(s)
        for i in range(max(0, sr.first - start), T):
            ret[j, i] = P.step(sr, start + i)
    rng = np.random.Generator(np.random.PCG64(seed))
    same, late = np.zeros((n, T)), np.zeros((n, T))
    held: dict = {}                             # slot (the rule's name) -> what each dart-thrower has in it
    w_prev: dict = {}
    paid_prev = np.zeros(n)
    replaced = opened = 0
    log = []

    def draw(todo, c, taken, i, slot):
        """One candidate for each dart-thrower in `todo`, none of its own `taken`."""
        y = np.full(n, -1, dtype=np.int64)
        if choose is not None:
            y[todo] = col[choose(i, slot)]
            return y
        if len(c) <= len(taken):
            raise RuntimeError(f"day {start + i}: {len(c)} candidates and {len(taken)} names already taken")
        while len(todo):
            y[todo] = c[rng.integers(0, len(c), len(todo))]
            clash = np.zeros(len(todo), dtype=bool)
            for other in taken:
                clash |= other[todo] == y[todo]
            todo = todo[clash]
        return y

    for i, w in enumerate(weights):
        c = np.array([col[s] for s in cands[i]], dtype=np.int64)
        allowed = np.zeros(len(names), dtype=bool)
        allowed[c] = True
        yesterday = list(held.values())
        now: dict = {}
        extra = np.zeros(n)
        lost: dict = {}
        for s in w:
            if s in held:
                y = held[s].copy()
                gone = ~allowed[y]
                if gone.any():
                    lost[s] = np.flatnonzero(gone)
                    y[gone] = -1
                    extra[gone] += 2 * min(w[s], w_prev[s])
                    replaced += int(gone.sum())
                now[s] = y
        for s, who in lost.items():
            fresh = draw(who, c, yesterday + list(now.values()), i, s)
            now[s][who] = fresh[who]
        for s in w:
            if s not in held:
                now[s] = draw(np.arange(n), c, yesterday + list(now.values()), i, s)
                opened += 1
        turn = sum(abs(w.get(s, 0) - w_prev.get(s, 0)) for s in sorted(set(w) | set(w_prev)))
        paid = cost * (turn + extra)
        for s in w:
            same[:, i] += w[s] * ret[now[s], i]
        for s in w_prev:
            late[:, i] += w_prev[s] * ret[held[s], i]
        same[:, i] -= paid
        late[:, i] -= paid_prev
        if keep:
            log.append([{names[int(now[s][k])]: w[s] for s in w} for k in range(keep)])
        held, w_prev, paid_prev = now, w, paid
    if np.isnan(same).any() or np.isnan(late).any():
        raise RuntimeError("a dart-thrower held a name before its first price")
    return {"same": same, "late": late, "opened": opened, "replaced": replaced / n, "log": log}


def slow(pool: P.Pool, start: int, held: list[dict], cost: float = backtest.COST) -> dict:
    """One dart-thrower again from its names and weights, by name in plain Python: turnover = sum |new - old|."""
    out: dict = {"same": [], "late": []}
    before, paid_before = {}, 0.0
    for i, w in enumerate(held):
        paid = cost * sum(abs(w.get(s, 0) - before.get(s, 0)) for s in set(w) | set(before))
        out["same"].append(sum(x * P.step(pool.get(s), start + i) for s, x in w.items()) - paid)
        out["late"].append(sum(x * P.step(pool.get(s), start + i) for s, x in before.items()) - paid_before)
        before, paid_before = w, paid
    return out


def lazy_schedule(dates: list[str], start: int, days: int, gross: float = P.GEN5["gross_exposure"], names: int = P.GEN5["top_n"]) -> dict:
    """A recorded run without a rule: `names` new slots at the start and on the first trading day of every month.
    A new draw leaves out last month's names, so the pool must be well above 2 x `names`: with exactly ten names it
    only swaps a set for its complement (12-25, experiment 22's ten ETFs), and the spread means nothing."""
    weights, tag = [], dates[start][:7]
    for t in range(start, start + days):
        tag = dates[t][:7]
        weights.append({f"{tag}#{j}": gross / names for j in range(names)})
    turn = [0.0] * days
    for i in range(days):
        turn[i] = gross if i == 0 else 0.0 if weights[i].keys() == weights[i - 1].keys() else 2 * gross
    return {"weights": weights, "start": start, "turn": turn}


def spy_same_exposure(run: dict, spy: list[float], cost: float = backtest.COST) -> dict:
    out: dict = {"same": [], "late": []}
    e_prev, paid_prev = 0.0, 0.0
    for i, w in enumerate(run["weights"]):
        t = run["start"] + i
        r, e = spy[t + 1] / spy[t] - 1, sum(w.values())
        paid = cost * abs(e - e_prev)
        out["same"].append(e * r - paid)
        out["late"].append(e_prev * r - paid_prev)
        e_prev, paid_prev = e, paid
    return out


# ---- the comparison (待做 28 calls this on the earlier years, unchanged) ----
def compare(np, pool: P.Pool, run: dict, spy: list[float], dates: list[str], win: dict[str, tuple[int, int]],
            n: int = N, seed=SEED) -> dict:
    """win: name -> (g0, g1), decision days as in research_pit_pool.cut. Returns, per version and window, the rule,
    SPY at the same exposure, the dart-throwers' quantiles and the share of them above the rule."""
    s0 = run["start"]
    d = darts(np, pool, run, n, seed, keep=SAMPLE)
    worst = 0.0
    for k in range(SAMPLE):
        chk = slow(pool, s0, [day[k] for day in d["log"]])
        for v, _ in VERSIONS:
            worst = max(worst, float(np.abs(np.array(chk[v]) - d[v][k]).max()))
    if worst > 1e-12:
        raise RuntimeError(f"the slow way disagrees by {worst}")
    ctl = spy_same_exposure(run, spy)
    move = [spy[s0 + i + 1] / spy[s0 + i] - 1 for i in range(len(run["weights"]))]
    out: dict = {"windows": {}, "opened": d["opened"], "replaced_per_dart": d["replaced"], "slow_gap": worst}
    for sl, (g0, g1) in win.items():
        a, b = g0 - s0, g1 - s0
        days = dates[g0 + 1: g1 + 1]
        W = run["weights"][a:b]
        cell: dict = {"exposure": sum(sum(w.values()) for w in W) / len(W), "names": sum(len(w) for w in W) / len(W),
                      "turnover_year": sum(run["turn"][a:b]) / len(W) * 252, "first": days[0], "last": days[-1], "days": len(days)}
        for v, _ in VERSIONS:
            rule, base = Q.plain(run[v][a:b], days), Q.plain(ctl[v][a:b], days)
            x = Q.stats(np, d[v][:, a:b])
            flat = Q.plain([cell["exposure"] * r for r in move[a:b]], days)
            row = {"rule": {k: rule[k] for k in ("ann", "sharpe", "vol", "mdd")},
                   "spy": {k: base[k] for k in ("ann", "sharpe", "vol", "mdd")},
                   "spy_flat": {k: flat[k] for k in ("ann", "sharpe", "vol", "mdd")},
                   "darts": {m: {f"{q:g}": float(np.quantile(x[m], q)) for q in QS} for m in ("ann", "sharpe", "vol", "mdd")},
                   "ahead": {m: Q.ahead(np, x[m], rule[m]) for m in ("ann", "sharpe")}}
            mid = row["darts"]["ann"]["0.5"]
            row["parts"] = {"flat": flat["ann"], "timing": base["ann"] - flat["ann"], "pool": mid - base["ann"], "names": rule["ann"] - mid}
            if sl == "all":
                yr = {}
                for y, (i0, i1) in Q.year_cols(days).items():
                    tot = np.prod(1 + d[v][:, a:b][:, i0:i1], axis=1) - 1
                    yr[y] = {"rule": rule["years"][y], "darts": float(np.median(tot)), "spy": base["years"][y],
                             "ahead": Q.ahead(np, tot, rule["years"][y])}
                row["years"] = yr
            cell[v] = row
        out["windows"][sl] = cell
    return out


def compare_lazy(np, pool: P.Pool, dates: list[str], start: int, win: tuple[int, int], rules: dict[str, dict], n: int = N, seed=SEED) -> dict:
    """The lazy dart-throwers over the window, and the share of them above each rule run. `rules`: line -> recorded run."""
    T = len(next(iter(rules.values()))["weights"])
    run = lazy_schedule(dates, start, T)
    a, b = win[0] - start, win[1] - start
    x = Q.stats(np, darts(np, pool, run, n, seed)["same"][:, a:b])
    days = dates[win[0] + 1: win[1] + 1]
    return {"darts": {m: {f"{q:g}": float(np.quantile(x[m], q)) for q in QS} for m in ("ann", "sharpe", "vol", "mdd")},
            "turnover_year": sum(run["turn"][a:b]) / (b - a) * 252,
            "ahead": {ln: {v: {m: Q.ahead(np, x[m], Q.plain(r[v][a:b], days)[m]) for m in ("ann", "sharpe")} for v, _ in VERSIONS}
                      for ln, r in rules.items()}}


def read_place(cell: dict) -> tuple[float, str]:
    """The less favourable of the two versions by return / volatility, in experiment 20's words (reading item 4)."""
    a = max(cell[v]["ahead"]["sharpe"] for v, _ in VERSIONS)
    return a, Q.place(a)


# ---- the page ----
def pools_of(world: P.World, s0: int, end: int) -> dict[str, P.Pool]:
    """Pools two, three and four the way experiment 15 makes them."""
    monthly = P.monthly_pools(world, s0, end)
    etfs = R.UNIVERSE[:10]
    own = {R.REGIME: world.fixed[R.REGIME]}
    return {"p2": P.Pool(world, "members", own=own), "p3": P.Pool(world, "monthly", own=own, monthly=monthly),
            "p4": P.Pool(world, "monthly", own={s: world.fixed[s] for s in etfs}, monthly=monthly, top=P.SIZE4, etfs=etfs)}


def build(world: P.World, np, exp15: dict | None, win: dict[str, tuple[int, int]], s0: int, end: int, procs: int = 4) -> dict:
    pools = pools_of(world, s0, end)
    for t in range(s0, end + 1):
        world.day(t)                            # every series is loaded before the workers fork
    _CTX.clear()
    _CTX.update({"pools": pools, "off": [False] * world.n})
    jobs = [(k, ln, s0, end + 1) for k in POOLS for ln, _ in LINES]
    runs = R.pmap(_job, jobs, procs)
    gap, rows = 0.0, []
    for (key, line, _, _), run in zip(jobs, runs):
        idx = [POOLS.index(key), [ln for ln, _ in LINES].index(line)]
        got = compare(np, pools[key], run, world.prices[R.REGIME], world.dates, win, seed=[SEED, *idx])
        if exp15 is not None:                   # the rule here must be experiment 15's, number for number
            old = exp15["pools"][key]["gate"]
            for sl in win:
                for v, _ in VERSIONS:
                    for m in ("sharpe", "mdd", "vol"):
                        gap = max(gap, abs(old[sl][v][line][m] - got["windows"][sl][v]["rule"][m]))
        share, verdict = read_place(got["windows"]["all"])
        rows.append({"pool": key, "name": P.POOL_NAME[key], "line": line, "ahead_read": share, "place": verdict, **got})
    if gap > P.TOL:
        raise RuntimeError(f"the rule is not experiment 15's: off by {gap}")
    lazy = {k: {"name": P.POOL_NAME[k], **compare_lazy(np, pools[k], world.dates, s0, win["all"],
                {ln: runs[jobs.index((k, ln, s0, end + 1))] for ln, _ in LINES}, seed=[SEED, POOLS.index(k), len(LINES)])} for k in POOLS}
    return R.rounded({"day": DAY, "n": N, "seed": SEED, "cost": backtest.COST, "params": P.GEN5, "max_pos": R.MAX_POS,
                      "run_from": world.dates[s0], "rows": rows, "lazy": lazy, "gap_to_exp15": gap if exp15 is not None else None})


def compute(np) -> tuple[dict, str, str]:
    world = P.real_world(P.MEMBERS_CSV, {"prices": [], "splits": []})
    world.rows_of = lambda y: P.yahoo_rows(y, P.CACHE, None) if (P.CACHE / f"{y}.json").exists() else (None, None)
    dates = world.dates
    b0 = R.decision_days(dates)[0]
    hv = K.halves(dates, b0)
    end = hv["2"][1]
    s0 = bisect.bisect_left(dates, P.RUN_FROM)
    rep = build(world, np, json.loads(P.PATH.read_text()), {"all": (b0, end), "1": hv["1"], "2": hv["2"]}, s0, end)
    return rep, json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n", report(rep)


# ---- report ----
pc, nm, top = Q.pc, Q.nm, Q.top


def report(rep: dict) -> str:
    rows = rep["rows"]
    first = rows[0]["windows"]["all"]
    L = ["# 只把名字换成随便抽的，我们的选股还剩多少（每日实验 20 的补充）", "",
         "探索档，只描述，不改规则；没有下单、没有改 `config/`。这一页是看过一版粗的之后才写的，没有事先的线。"
         "数字由 `hero/research_random_own_pool.py` 算出，`--check` 逐项重算核对。待做 28 在没看过的更早那段上报的「随机组合里排第几」，就是这个模块原样算出来的数。", "",
         "**怎么比。** 实验 20 的尺子（150 只里抽 5 只、60 个交易日换一次、一直满仓）和我们的规则什么都不一样。这里只换名字："
         "先让规则在实验 15 的「当时的名单」上照原样跑一遍，记下每天几个位置、每个多大、哪天开、哪天关、闸什么时候压仓位；"
         f"再让 {rep['n']:,} 个「扔飞镖的」照同一张日程表走，规则开一个位置，它就从同一个池子当天的候选里随便抽一只放进去，规则关它就关。"
         "换手和成本因此和规则一分不差。旁边再放一列「同样仓位的 SPY」：每天拿规则那么多总仓位，全放 SPY。", "",
         f"**从 {first['first']} 到 {first['last']}。** " + summary(rows), "",
         "## 全段", "",
         "| 池子 | 哪一行 | 成交 | 平均仓位 | 规则年化 | 飞镖年化中位数 | 同样仓位的 SPY 年化 | 规则收益 ÷ 波动 | 飞镖（5%–95%）中位数 | 同样仓位的 SPY | 规则排在飞镖的 |",
         "|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|"]
    for r in rows:
        c = r["windows"]["all"]
        for v, vn in VERSIONS:
            x = c[v]
            q = x["darts"]["sharpe"]
            L.append(f"| {r['name']} | {dict(LINES)[r['line']]} | {vn} | {pc(c['exposure'], 0)} | {pc(x['rule']['ann'])} | {pc(x['darts']['ann']['0.5'])} | "
                     f"{pc(x['spy']['ann'])} | {nm(x['rule']['sharpe'])} | {nm(q['0.5'])}（{nm(q['0.05'])} 到 {nm(q['0.95'])}） | {nm(x['spy']['sharpe'])} | {top(x['ahead']['sharpe'])} |")
    L += ["", "「排在飞镖的前百分之几」按收益 ÷ 波动，前 50% 就是中间。按实验 20 第 ④ 条的说法、取两种成交里不利的那个："
          + "；".join(f"{r['name'].split('（')[0]}{dict(LINES)[r['line']]} {top(r['ahead_read'])}，{r['place']}" for r in rows) + "。", "",
          "## 规则的一年几个点从哪来", "",
          "四段加起来就是规则的年化：先拿「全段的平均仓位、一直不动」的 SPY，再加时机（规则哪天多拿、哪天少拿），"
          "再加「换成这个池子、只拿几只、来回换」（飞镖中位数减同样仓位的 SPY，里面含成本），最后是名字（规则减飞镖中位数）。", "",
          "| 池子 | 哪一行 | 成交 | SPY 平均仓位不动 | 时机 | 池子、只数、来回换 | 其中成本 | 名字 | 规则 |",
          "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in rows:
        c = r["windows"]["all"]
        for v, vn in VERSIONS:
            z = c[v]["parts"]
            L.append(f"| {r['name']} | {dict(LINES)[r['line']]} | {vn} | {pc(z['flat'])} | {Q.pts(z['timing'])} | {Q.pts(z['pool'])} | "
                     f"{Q.pts(-c['turnover_year'] * rep['cost'])} | {Q.pts(z['names'])} | {pc(c[v]['rule']['ann'])} |")
    L += ["", "一年换手：" + "，".join(f"{r['name'].split('（')[0]}{dict(LINES)[r['line']]} {r['windows']['all']['turnover_year']:.0f} 倍" for r in rows)
          + f"；每边 {rep['cost']:.2%}。平均拿 " + "、".join(f"{r['windows']['all']['names']:.1f}" for r in rows) + " 只。", "",
          "## 懒飞镖：每月月初随便抽五只，一直八成仓位，不看闸", "",
          "| 池子 | 懒飞镖年化（5%–95%）中位数 | 收益 ÷ 波动 | 一年换手 | 规则设闸排在懒飞镖的（当天收盘 / 晚一天，按收益 ÷ 波动） | 规则不设闸排在 |",
          "|---|---|---|---:|---:|---:|"]
    for k, z in rep["lazy"].items():
        a, s, h = z["darts"]["ann"], z["darts"]["sharpe"], z["ahead"]
        L.append(f"| {z['name']} | {pc(a['0.5'])}（{pc(a['0.05'])} 到 {pc(a['0.95'])}） | {nm(s['0.5'])}（{nm(s['0.05'])} 到 {nm(s['0.95'])}） | {z['turnover_year']:.0f} 倍 | "
                 + " | ".join(" / ".join(top(h[ln][v]["sharpe"]) for v, _ in VERSIONS) for ln, _ in LINES) + " |")
    L += ["", "同一个池子、一样是不会选的人，照规则的日程表走和每月只动一次，差的是日程表：来回换的成本、闸和「没几只过线」时少拿的那些天。", "",
          "## 前后两半（收益 ÷ 波动）", "",
          "| 池子 | 哪一行 | 成交 | 前半：规则 / 飞镖中位数 / 同仓位 SPY | 前半排名 | 后半：规则 / 飞镖中位数 / 同仓位 SPY | 后半排名 |",
          "|---|---|---|---|---:|---|---:|"]
    for r in rows:
        for v, vn in VERSIONS:
            a, b = r["windows"]["1"][v], r["windows"]["2"][v]
            f = lambda x: f"{nm(x['rule']['sharpe'])} / {nm(x['darts']['sharpe']['0.5'])} / {nm(x['spy']['sharpe'])}"
            L.append(f"| {r['name']} | {dict(LINES)[r['line']]} | {vn} | {f(a)} | {top(a['ahead']['sharpe'])} | {f(b)} | {top(b['ahead']['sharpe'])} |")
    p4 = next(r for r in rows if r["pool"] == "p4" and r["line"] == "jia")
    y0, y1 = (p4["windows"]["all"][v]["years"] for v, _ in VERSIONS)
    L += ["", "## 池四逐年（主账户那 20 只的「当时版」，设闸）", "",
          "| 年份 | 规则（当天收盘 / 晚一天） | 飞镖中位数 | 同样仓位的 SPY | 规则排在飞镖的（当天收盘 / 晚一天） |", "|---|---:|---:|---:|---:|"]
    for y in y0:
        L.append(f"| {y} | {Q.sg(y0[y]['rule'])} / {Q.sg(y1[y]['rule'])} | {Q.sg(y0[y]['darts'])} / {Q.sg(y1[y]['darts'])} | "
                 f"{Q.sg(y0[y]['spy'])} / {Q.sg(y1[y]['spy'])} | {top(y0[y]['ahead'])} / {top(y1[y]['ahead'])} |")
    L += ["", "## 不足", "",
          "- 看过粗的一版之后才写的，这一段（2018–2026）也早就看过；要算数得看待做 28 那段没看过的年份。",
          "- 第 5 代参数是周六的搜索在最近三年的价格上挑出来的，后一半（2022–2026）有一大块就是它挑参数用的那段，前一半才是它没见过的：后一半的名次要打折看。",
          "- 排名不是 p 值：飞镖共用一段行情、一张日程表；前后两半、六行之间也不独立。",
          "- 日程表是规则自己的：哪天有几只过得了趋势和动量的线，本身就带着规则对行情的判断。这一层看「同样仓位的 SPY」那一列对「一直拿着 SPY」；名字那一层看规则对飞镖。",
          "- 规则同一组最多两只，飞镖没有这条限制；飞镖抽到的名字中途不在候选里了就当天换一只，多出来的换手照扣（平均每个飞镖 "
          + "、".join(f"{r['name'].split('（')[0]}{dict(LINES)[r['line']]} {r['replaced_per_dart']:.1f} 次" for r in rows) + "）。",
          "- 名单和价格的毛病照实验 15：退市、被买走的那些拿不到价，两边一起沾。", "",
          "## 核对", "",
          f"- 规则的收益 ÷ 波动、回撤、波动和实验 15 存的逐项对上（最大差 {rep['gap_to_exp15']:g}）。",
          f"- 每一行抽头 {SAMPLE} 个飞镖，用名字和权重在纯 Python 里重算每一天，差不到 1e-12；飞镖要是抽到规则自己的名字，算出来就是规则自己（`--selftest`）。", "",
          f"数据：`research/{PATH.name}`。"]
    return "\n".join(L) + "\n"


def summary(rows: list[dict]) -> str:
    """The first paragraph, from the numbers."""
    low = [r for r in rows if r["place"] == Q.V_LOW]
    p4 = [r for r in rows if r["pool"] == "p4"]
    bits = []
    for r in p4:
        c = r["windows"]["all"]
        bits.append(f"{dict(LINES)[r['line']]}：规则年化 {pc(c['same']['rule']['ann'])}（晚一天 {pc(c['late']['rule']['ann'])}），飞镖中位数 "
                    f"{pc(c['same']['darts']['ann']['0.5'])}（{pc(c['late']['darts']['ann']['0.5'])}），同样仓位的 SPY {pc(c['same']['spy']['ann'])}（{pc(c['late']['spy']['ann'])}）；"
                    f"收益 ÷ 波动排在飞镖的{top(c['same']['ahead']['sharpe'])}（晚一天{top(c['late']['ahead']['sharpe'])}）")
    return (f"主账户那 20 只的「当时版」（池四），" + "；".join(bits)
            + f"。六行里取不利的那种成交，{len(low)} 行落在飞镖的后一半。")


# ---- made-up data ----
def selftest() -> int:
    np = Q.numpy_or_none()
    if np is None:
        print(f"没有 numpy，没查（用 {Q.NUMPY_PYTHON} 跑）")
        return 1
    fails = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + str(note) if note != '' and not cond else ''}")
        if not cond:
            fails.append(name)

    world, info = P.synth_world()
    dates, n, start = world.dates, world.n, 260
    own = {R.REGIME: world.fixed[R.REGIME]}
    pool = P.Pool(world, "members", own=own)
    real = momentum.target_weights
    run = recorded(pool, start, n, None)
    plain = P.walk(pool, P.GEN5, R.REGIME, R.MAX_POS, start, n)
    ok("a. recording changes nothing: the run is walk's day by day, one set of weights a day, the engine put back",
       run["same"] == plain["same"] and run["late"] == plain["late"] and len(run["weights"]) == len(run["same"]) == n - 1 - start
       and momentum.target_weights is real)
    me = darts(np, pool, run, 2, 1, choose=lambda i, slot: slot)
    gap = max(np.abs(me["same"] - np.array(run["same"])).max(), np.abs(me["late"] - np.array(run["late"])).max())
    ok("b. a dart-thrower that draws the rule's own names is the rule, both versions", gap < 1e-12, gap)
    d = darts(np, pool, run, 400, 7, keep=400)
    worst = 0.0
    for k in (0, 57, 399):
        chk = slow(pool, start, [day[k] for day in d["log"]])
        worst = max(worst, np.abs(np.array(chk["same"]) - d["same"][k]).max(), np.abs(np.array(chk["late"]) - d["late"][k]).max())
    ok("c. by name in plain Python the same numbers come out (turnover counted by name)", worst < 1e-12, worst)
    slots = all(len(day[k]) == len(w) and abs(sum(day[k].values()) - sum(w.values())) < 1e-12
                for day, w in zip(d["log"], run["weights"]) for k in range(0, 400, 37))
    inside = all(set(day[k]) <= set(pool.cand(start + i)) for i, day in enumerate(d["log"]) for k in range(0, 400, 37))
    ok("d. never two slots with one name, the rule's number of names and total weight every day, only that day's candidates", slots and inside)
    left = info["names"][2]                     # leaves the list on day info["leave"]
    after = [left in day[k] for i, day in enumerate(d["log"]) for k in range(400) if start + i >= info["leave"]]
    before = [left in day[k] for i, day in enumerate(d["log"]) for k in range(400) if start + i < info["leave"]]
    ok("e. a name that left the list is out of every hand that day, was there before, and the swap is counted",
       not any(after) and any(before) and d["replaced"] > 0)
    first = next(i for i, w in enumerate(run["weights"]) if w)
    c = pool.cand(start + first)
    seen: dict = {}
    many = darts(np, pool, {**run, "weights": run["weights"][: first + 1]}, 40_000, 3, keep=0)
    big = darts(np, pool, {**run, "weights": run["weights"][: first + 1]}, 6_000, 3, keep=6_000)
    for k in range(6_000):
        for s in big["log"][first][k]:
            seen[s] = seen.get(s, 0) + 1
    m = len(run["weights"][first])
    want = 6_000 * m / len(c)
    ok("f. every candidate is drawn about equally often", set(seen) == set(c) and all(abs(x - want) < 5 * math.sqrt(want) for x in seen.values()), seen)
    ok("g. same seed, same numbers; another seed, others", (darts(np, pool, run, 50, 7)["same"] == darts(np, pool, run, 50, 7)["same"]).all()
       and not (darts(np, pool, run, 50, 7)["same"] == darts(np, pool, run, 50, 8)["same"]).all() and many["same"].shape == (40_000, first + 1))
    spy = world.prices[R.REGIME]
    flat = {"start": start, "weights": [{"x": 0.5, "y": 0.3}] * 10}
    ctl = spy_same_exposure(flat, spy)
    ok("h. SPY at the same exposure: 0.8 of SPY, one purchase paid", abs(ctl["same"][0] - (0.8 * (spy[start + 1] / spy[start] - 1) - backtest.COST * 0.8)) < 1e-15
       and abs(ctl["same"][5] - 0.8 * (spy[start + 6] / spy[start + 5] - 1)) < 1e-15 and ctl["late"][0] == 0.0
       and abs(ctl["late"][1] - (0.8 * (spy[start + 2] / spy[start + 1] - 1) - backtest.COST * 0.8)) < 1e-15)
    lz = lazy_schedule(dates, start, 60)
    turns = [i for i in range(1, 60) if lz["turn"][i]]
    ok("k. the lazy one changes all five names on the first trading day of a month and never else, 80% every day",
       turns == [t - start for t in P.month_starts(dates, start + 1, start + 60)] and all(abs(sum(w.values()) - 0.8) < 1e-12 and len(w) == 5 for w in lz["weights"])
       and all(abs(lz["turn"][i] - 1.6) < 1e-12 for i in turns) and abs(lz["turn"][0] - 0.8) < 1e-12)
    ld = darts(np, P.Pool(world, "members", own=own), {**lz, "weights": lz["weights"][:45]}, 40, 2, keep=40)
    chk = slow(pool, start, [day[11] for day in ld["log"]])
    ok("k. and its numbers are the plain Python ones", np.abs(np.array(chk["same"]) - ld["same"][11]).max() < 1e-12)
    win = {"all": (start + 5, n - 1)}
    got = compare(np, pool, run, spy, dates, win, n=300, seed=5)
    r = got["windows"]["all"]["same"]
    x = Q.stats(np, darts(np, pool, run, 300, 5)["same"][:, 5:])
    ok("i. the share of dart-throwers above the rule is counted on the window's own days",
       r["ahead"]["sharpe"] == float((x["sharpe"] > P.numbers(run["same"][5:], dates[start + 6: n])["sharpe"]).mean())
       and got["windows"]["all"]["days"] == n - 1 - start - 5)
    ok("j. nothing after the day is read: a run cut after 200 days gives the same first 200",
       (darts(np, pool, {**run, "weights": run["weights"][:200]}, 60, 9)["same"] == darts(np, pool, run, 60, 9)["same"][:, :200]).all())
    print("selftest " + ("ok" if not fails else f"{len(fails)} FAILED"))
    return 1 if fails else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    np = Q.numpy_or_none()
    if np is None and os.path.exists(Q.NUMPY_PYTHON) and os.path.realpath(sys.executable) != os.path.realpath(Q.NUMPY_PYTHON):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(x for x in (str(R.ROOT), os.environ.get("PYTHONPATH")) if x)}
        os.execve(Q.NUMPY_PYTHON, [Q.NUMPY_PYTHON, "-m", "hero.research_random_own_pool", *args], env)
    if "--selftest" in args:
        return selftest()
    if np is None:
        raise SystemExit(f"抽样要 numpy；这台机器上 {Q.NUMPY_PYTHON} 有")
    t0 = time.monotonic()
    rep, text, md = compute(np)
    md_path = PATH.with_suffix(".md")
    if "--check" in args:
        same = PATH.exists() and md_path.exists() and not R.diff_leaves(json.loads(PATH.read_text()), rep) and md_path.read_text() == md
        print(f"{'OK' if same else '不一致'}（{time.monotonic() - t0:.0f} 秒）")
        return 0 if same else 1
    PATH.write_text(text)
    md_path.write_text(md)
    for r in rep["rows"]:
        c = r["windows"]["all"]
        print(r["name"], dict(LINES)[r["line"]], "；".join(
            f"{vn} 规则 {c[v]['rule']['ann']:.1%} / {c[v]['rule']['sharpe']:.2f}，飞镖 {c[v]['darts']['ann']['0.5']:.1%} / {c[v]['darts']['sharpe']['0.5']:.2f}，"
            f"同仓 SPY {c[v]['spy']['ann']:.1%} / {c[v]['spy']['sharpe']:.2f}，前 {c[v]['ahead']['sharpe']:.1%}" for v, vn in VERSIONS))
    print(f"wrote {PATH.relative_to(R.ROOT)} and {md_path.relative_to(R.ROOT)}（{time.monotonic() - t0:.0f} 秒）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
