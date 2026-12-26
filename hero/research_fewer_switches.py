"""The main account's stock rule picks again every day. Is it better, after costs, when it picks less often?
(daily experiment 22, 12-25 evening; notes/experiments.md, 待做 33; validation grade)

Experiment 20's follow-up left one loose end: on the same pool, a dart-thrower on our rule's schedule makes 9.4% a
year and one that draws once a month, always 80% invested, 14.0%; the rule turns its book over 38 times a year and
pays 1.9 points for it. Four ways of picking, generation 5 parameters, the engine's own functions untouched:

  jia   picks every day (research_pit_pool.walk as it is: the rule today)
  yi    picks every 5th trading day      bing  picks every 21st trading day
  ding  picks every day with the engine's own `rank_buffer` = 4 (a held name is sold once it leaves the top 9)

yi / bing (`spaced`): counted from the run's first day, day i is a picking day when (i - offset) % every == 0; all 5
and all 21 offsets are run, flat before the first pick. On a picking day momentum.target_weights (held = the names
in hand) gives the names and their number m. On the days between, the names stay and each weighs
min(gross x g / m, cap), g the engine's gate that day (1 with SPY above its 200-day mean, else 0.3): the engine's
own expression, so every == 1 is research_pit_pool.walk day by day (asserted on every pool, both fills). A name in
hand with no price that day (its series over, or research_pit_pool.has_price false) is sold that day; its slot
stays empty until the next picking day and the other weights do not move. A name that only left the candidate
list (pool four: out of the index or out of the month's ten) but still has a price is kept until the next pick.
Returns, turnover and the two fills are research_pit_pool.walk's expressions (`book`): same = w_t . r_t - cost x
turnover_t, late = w_{t-1} . r_t - cost x turnover_{t-1}. Cost 0.05% a side decides; 0.15% is reported beside it.

Two stretches:
  seg1  not looked at before: ETFs, Yahoo adjusted daily closes, returns realized 2000-01-03 .. 2017-12-29, halves
        split at 2008-12-31. E10 = the main account's ten ETFs; E13 = the nine sector funds of 1998 plus SPY, QQQ,
        IWM, DIA. Each is a candidate from the day it has a price; the run starts on the first day all nine sector
        funds have 200 closes (autumn 1999). Calendar = SPY's trading days. Raw responses are kept in
        research/pit-cache/yahoo-etf/ (not in the repository; 13 requests, once).
  seg2  2018-01-08 .. 2026-11-27, experiment 15's pool four (research_random_own_pool.pools_of), run from
        2017-01-03, nothing fetched. jia has been seen there; it must reproduce experiment 15's numbers.

Beside them, reported only: SPY with the same gate at 0.8 (the side question's yardstick), SPY held, SPY at 80%,
and on seg1 the dart-throwers of research_random_own_pool (`compare`, `compare_lazy`, defaults); seg2's darts are
copied from research/2026-12-25-random-own-pool.json.

The reading was fixed in notes/experiments.md before any number (METHOD / READING below, copied; a run stops when
they are no longer in that file) and is applied mechanically on unrounded numbers. Record only: no orders, no
config, no trading code changed.

Run: python3 -m hero.research_fewer_switches             recompute, write research/2026-12-26-fewer-switches.{json,md}
     python3 -m hero.research_fewer_switches --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_fewer_switches --selftest  made-up data
     options: --procs <n>.  numpy is needed for the darts; under an interpreter without it the module re-runs
     itself with /usr/bin/python3.13.
"""

from __future__ import annotations

import bisect
import json
import os
import random
import statistics
import subprocess
import sys
import time
from datetime import date, timedelta

from hero import backtest
from hero import research_evolve_knobs as K
from hero import research_evolve_persist as R
from hero import research_pit_pool as P
from hero import research_random_own_pool as O
from hero import research_random_pool as Q
from hero.strategies import momentum

DAY, NAME = "2026-12-26", "fewer-switches"      # the page's date is fixed, so a rerun writes the same bytes
PATH = R.ROOT / "research" / f"{DAY}-{NAME}.json"
NOTES = R.ROOT / "notes" / "experiments.md"
ETF_CACHE = R.ROOT / "research" / "pit-cache" / "yahoo-etf"     # raw Yahoo chart responses, not in the repository
GSPC = R.ROOT / "research" / "pit-cache" / "gspc.json"
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&period1=725846400&period2=1515801600"   # 1993-01-01 .. 2018-01-13

E10 = list(R.UNIVERSE[:10])                     # SPY QQQ IWM DIA XLK XLF XLE XLV XLY XLI
SECTORS = ["XLK", "XLF", "XLE", "XLV", "XLY", "XLI", "XLB", "XLP", "XLU"]
E13 = E10 + ["XLB", "XLP", "XLU"]
FIRST1, LAST1, SPLIT1 = "2000-01-03", "2017-12-29", "2008-12-31"    # seg1, by the day a return is realized on
MIN_BARS = 200                                  # seg1 starts when every sector fund has this many closes
EVERY = {"yi": 5, "bing": 21}
RANK_BUFFER = 4
COST, COST3 = backtest.COST, 3 * backtest.COST
COSTS = (("c1", COST), ("c3", COST3))
ANN_LINE, DD_LINE, SIDE_DD = 0.01, 0.03, 0.05   # the reading's three numbers
JUMP = 0.12                                     # one-day moves above this are listed, not removed
SLOW = {"jia": 0, "yi": 2, "bing": 10}          # the lines recomputed the other way, and the offset used
TIGHT = 1e-12
VERSIONS = (("same", "当天收盘"), ("late", "晚一天"))
SLICES = (("all", "全段"), ("1", "前半"), ("2", "后半"))
LINES = (("jia", "甲", "每天重新挑"), ("yi", "乙", "每 5 个交易日挑一次"), ("bing", "丙", "每 21 个交易日挑一次"),
         ("ding", "丁", "每天挑，掉出前 9 名才卖"))
LINE_NAME = {k: a for k, a, _ in LINES}
NEW = ("yi", "bing", "ding")
POOL_NAME = {"E10": "E10（主账户那 10 只 ETF）", "E13": "E13（九个行业基金加 SPY、QQQ、IWM、DIA）", "p4": "池四（10 只 ETF 加当时成交额最大的 10 只）"}
SEG_NAME = {"seg1": "段①", "seg2": "段②"}
PROPOSE, LEAD, NOT_IT = "提出主账户试", "记线索，不动", "换得勤不是问题"
SIDE_NONE, SIDE_PLUS, SIDE_DEPTH = "ETF 这一半，没看过的十八年里也没显示出挑比拿着 SPY 好", "加分", "换来的是浅一点的回撤"

# notes/experiments.md, the 12-25 evening row of experiment 22, columns "问题" and "事先写的读法", verbatim
METHOD = ("主账户正股换得少一点，扣完成本是不是更好（待做 33，验证档；起因：同一个池子、一样不会选的人，照我们规则的日程表走年化中位数 9.4%，每月只抽一次、一直八成的 14.0%；规则一年换手 38 倍，成本 1.9 个点）。**四种**：甲 = 每天重新挑（现在的）；乙 = 每 5 个交易日挑一次；丙 = 每 21 个交易日挑一次；丁 = 每天挑，但拿着的掉出前 9 名才卖（`rank_buffer` 4）。第 5 代参数、引擎的选股函数不动。乙、丙中间名字不动，每只的份额每天照引擎的公式按当天的闸重算（SPY 收在 200 日线下方总仓位 0.8 变 0.24）；拿着的没有价了当天卖掉、空着等下次。乙的 5 种、丙的 21 种起始日全跑。每边成本 0.05%（另报 0.15%）。当天收盘成交、晚一天成交各一遍。**两段**：① 没看过的——ETF，雅虎复权日线，2000-01-03 到 2017-12-29，两个池子：E10 = 主账户那 10 只 ETF；E13 = 1998 年就有的九个行业基金加 SPY、QQQ、IWM、DIA。② 2018-01-08 到 2026-11-27，实验 15 的池四（甲看过，乙丙丁没看过）")
READING = ("**跑之前写死（22:20）**：**主问**——乙、丙用全部起始日的中位数。一种做法在一个池子上「过」= 两种成交里都是年化比甲高 1 个点以上，而且最深回撤没有比甲深 3 个点以上。段①要 E10、E13 都过才算过，段②看池四。同一种做法两段都过 → 提出主账户试（先告诉用户，一次一样、并排记甲的演算、最长 60 个交易日、落后 $2,000 就停）；只过一段 → 记线索，不动；乙丙丁都一段不过 →「换得勤不是问题」，不再为它排实验。**副问**（只说 ETF 这一半，不拿来当待做 28 的答案）——甲在 E10 上 2000–2017 对「SPY 加同一道闸、总仓位 0.8」，两种成交取对甲不利的：年化低、夏普低、最深回撤也没有浅 5 个点以上 →「ETF 这一半，没看过的十八年里也没显示出挑比拿着 SPY 好」；年化或夏普有一样高 →「加分」；只有回撤浅 5 个点以上 →「换来的是浅一点的回撤」。并排只报：SPY 一直拿着、SPY 拿八成、照日程表扔飞镖和懒飞镖、逐年、前后两半、每个起始日的最好最差、三倍成本。不许看了结果再调")


def require_notes() -> None:
    text = NOTES.read_text()
    if METHOD not in text or READING not in text:
        raise SystemExit("notes/experiments.md 里找不到这一页抄下来的做法 / 读法原文：先对上再跑")


# ---- seg1: the ETFs ----
def _curl(url: str, path) -> bool:
    """research_pit_pool._curl, 0.3 s apart."""
    tmp = path.with_suffix(".tmp")
    try:
        subprocess.run(["curl", "-sL", "-m", "60", "-A", "Mozilla/5.0", url, "-o", str(tmp)], check=True, timeout=90)
        json.loads(tmp.read_text())["chart"]
        tmp.replace(path)
        return True
    except Exception:
        tmp.unlink(missing_ok=True)
        return False
    finally:
        time.sleep(0.3)


def etf_rows(sym: str, fetched: list) -> tuple[list, str | None]:
    """(day, close, volume, adjusted close) rows from the cached raw response; one request when it is not cached."""
    ETF_CACHE.mkdir(parents=True, exist_ok=True)
    path = ETF_CACHE / f"{sym}.json"
    if not path.exists():
        if not _curl(URL.format(sym=sym), path):
            raise SystemExit(f"取不到 {sym} 的雅虎日线（research/pit-cache/yahoo-etf/ 里也没有）")
        fetched.append(sym)
    rows, name = P.yahoo_rows(sym, ETF_CACHE)
    if not rows:
        raise SystemExit(f"{path} 里没有行情")
    return rows, name


def blank_world(dates: list[str]) -> P.World:
    """A calendar and nothing else: the fixed pools bring their own series."""
    return P.World(dates, {}, P.Members([]), rows_of=lambda y: (None, None), splits_of=lambda y: [])


def data_audit(rows: dict[str, list], names: dict, dates: list[str], own: dict[str, P.Series], gspc_days: list[str]) -> dict:
    ix = {d: i for i, d in enumerate(dates)}
    cal = set(dates)
    ref = [d for d in gspc_days if dates[0] <= d <= dates[-1]]
    out: dict = {"calendar": {"first": dates[0], "last": dates[-1], "days": len(dates),
                              "not_in_spy": sorted(set(ref) - cal), "not_in_gspc": sorted(cal - set(ref))}, "etfs": {}}
    for s, rs in rows.items():
        sr = own[s]
        days = [d for d, *_ in rs]
        jumps, prev = [], None
        for d, c, _, a in rs:
            if prev is not None and abs(a / prev - 1) > JUMP:
                jumps.append([d, a / prev - 1])
            prev = a
        out["etfs"][s] = {
            "name": names[s], "rows": len(rs), "first": days[0], "last": days[-1],
            "in_order": days == sorted(set(days)),
            "off_calendar": [d for d in days if d not in cal],
            "missing_inside": [dates[t] for t in range(sr.first, sr.last + 1) if sr.close[t] is None],
            "non_positive": [d for d, c, _, a in rs if c <= 0 or a <= 0],
            "first_candidate": dates[next(t for t in range(len(dates)) if P.has_price(sr, t))],
            "bars_200": dates[bisect.bisect_left(sr.cnt, MIN_BARS) - 1],
            "jumps": jumps}
        if ix.get(days[0]) != sr.first:
            raise RuntimeError(f"{s}: the first row is not on the calendar")
    return out


def segment_one(fetched: list) -> dict:
    rows, names = {}, {}
    for s in E13:
        rows[s], names[s] = etf_rows(s, fetched)
    dates = [d for d, *_ in rows[R.REGIME]]
    if dates != sorted(set(dates)):
        raise RuntimeError("SPY's days are not in strictly increasing order")
    ix = {d: i for i, d in enumerate(dates)}
    own = {s: P.make_series(len(dates), ix, rows[s]) for s in E13}
    gspc = [r[0] for r in json.loads(GSPC.read_text())["rows"]]
    seg = make_segment("seg1", blank_world(dates), {"E10": E10, "E13": E13}, own,
                       start=max(bisect.bisect_left(own[s].cnt, MIN_BARS) - 1 for s in SECTORS),
                       first=FIRST1, last=LAST1, split=SPLIT1)
    seg["audit"] = data_audit(rows, names, dates, own, gspc)
    return seg


def make_segment(key: str, world: P.World, lists: dict[str, list[str]], own: dict[str, P.Series], start: int,
                 first: str, last: str, split: str) -> dict:
    """Fixed pools on one calendar. Returns are counted from `first` to `last` (the days they are realized on)."""
    dates = world.dates
    if first not in world.ix or last not in world.ix:
        raise RuntimeError(f"{first} / {last} are not trading days of this calendar")
    g0 = world.ix[first] - 1
    e1 = bisect.bisect_right(dates, split) - 1
    hv = K.halves(dates, g0, split, dates[e1 + 1], last)
    win = {"all": (g0, hv["2"][1]), "1": hv["1"], "2": hv["2"]}
    if start + max(EVERY.values()) > g0:
        raise RuntimeError("the run starts too late: not every offset has picked before the first counted day")
    pools = {k: P.Pool(world, "fixed", names, {s: own[s] for s in names}) for k, names in lists.items()}
    return {"key": key, "world": world, "dates": dates, "pools": pools, "start": start, "end": win["all"][1], "win": win}


# ---- seg2: experiment 15's pool four, nothing fetched ----
def segment_two() -> dict:
    world = P.real_world(P.MEMBERS_CSV, {"prices": [], "splits": []})
    world.rows_of = lambda y: P.yahoo_rows(y, P.CACHE, None) if (P.CACHE / f"{y}.json").exists() else (None, None)
    world.splits_of = lambda y: P.yahoo_splits(y, P.SPLITS, None) if (P.SPLITS / f"{y}.json").exists() else None
    dates = world.dates
    b0 = R.decision_days(dates)[0]
    hv = K.halves(dates, b0)
    end = hv["2"][1]
    s0 = bisect.bisect_left(dates, P.RUN_FROM)
    pool = O.pools_of(world, s0, end)["p4"]
    if world.splits_failed:
        raise SystemExit(f"拆股缓存里缺 {world.splits_failed}：这一页不向外取，先跑一遍 research_pit_pool")
    for t in range(s0, end + 1):
        world.day(t)                            # every series is loaded before the workers fork
    return {"key": "seg2", "world": world, "dates": dates, "pools": {"p4": pool}, "start": s0, "end": end,
            "win": {"all": (b0, end), "1": hv["1"], "2": hv["2"]}}


# ---- the four ways ----
def daily(pool: P.Pool, p: dict, start: int, end: int) -> dict:
    """research_pit_pool.walk with the engine's weights kept (research_random_own_pool.recorded, parameters passed in)."""
    log, real = [], momentum.target_weights

    def keep(*a, **k):
        w = real(*a, **k)
        log.append(dict(w))
        return w

    momentum.target_weights = keep
    try:
        run = P.walk(pool, p, R.REGIME, R.MAX_POS, start, end)
    finally:
        momentum.target_weights = real
    return {"weights": log, "same": run["same"], "late": run["late"], "turn": run["turn"], "start": start, "dead": run["dead"]}


def pick_days(start: int, end: int, every: int, offset: int) -> list[int]:
    """The days t in start .. end - 2 on which a way that picks every `every` days, first on start + offset, picks."""
    if every < 1 or not 0 <= offset < every:
        raise ValueError(f"every {every}, offset {offset}")
    return list(range(start + offset, end - 1, every))


def gross_on(pool: P.Pool, p: dict, regime: str, t: int, tail: int | None = R.TAIL) -> float:
    """The engine's total weight on day t: momentum.target_weights's lines, on the slice walk hands it."""
    sr = pool.get(regime)
    lo = sr.first if tail is None else max(sr.first, t + 1 - tail)
    gross = p["gross_exposure"]
    if not momentum.is_bullish(sr.adj[lo: t + 1]):
        gross *= momentum.BEAR_EXPOSURE_SCALE
    return gross


def spaced(pool: P.Pool, p: dict, start: int, end: int, every: int, offset: int = 0, regime: str = R.REGIME,
           max_pos: float = R.MAX_POS, tail: int | None = R.TAIL) -> dict:
    """Weights after the close of each day start .. end - 2 for a way that picks only on pick_days. `sold`: [day,
    name] of names dropped between picks because they had no price."""
    if p.get("macro_scale", 1.0) < 1.0:
        raise ValueError("the days between picks do not apply the macro scale")
    picking = set(pick_days(start, end, every, offset))
    weights, sold, names, m = [], [], [], 0
    for t in range(start, end - 1):
        cand = pool.cand(t)
        if regime not in cand:
            raise ValueError(f"{regime} is not a candidate on day {t}: the engine would not apply the gate")
        if t in picking:
            closes = {}
            for s in cand:
                sr = pool.get(s)
                lo = sr.first if tail is None else max(sr.first, t + 1 - tail)
                closes[s] = sr.adj[lo: t + 1]
            w = dict(momentum.target_weights(closes, p, regime, max_pos, held=frozenset(names), macro_closes=None))
            names, m = list(w), len(w)
        else:
            gone = [s for s in names if not P.has_price(pool.get(s), t)]
            for s in gone:
                sold.append([t, s])
            names = [s for s in names if s not in gone]
            each = min(gross_on(pool, p, regime, t, tail) / m, max_pos) if m else 0.0
            w = {s: each for s in names}
        weights.append(w)
    return {"weights": weights, "sold": sold, "picks": len(picking), "start": start}


def book(pool: P.Pool, start: int, weights: list[dict]) -> dict:
    """research_pit_pool.walk's bookkeeping on a list of weights, before costs: gs[i] = w_t . r_t, gl[i] =
    w_{t-1} . r_t, turn[i] = sum |w_t - w_{t-1}|, t = start + i."""
    gs, gl, turn, w_prev = [], [], [], {}
    for i, w in enumerate(weights):
        t = start + i
        turn.append(sum(abs(w.get(s, 0) - w_prev.get(s, 0)) for s in sorted(set(w) | set(w_prev))))
        gs.append(sum(wt * P.step(pool.get(s), t) for s, wt in w.items()))
        gl.append(sum(wt * P.step(pool.get(s), t) for s, wt in w_prev.items()))
        w_prev = w
    return {"gs": gs, "gl": gl, "turn": turn}


def net(b: dict, cost: float) -> dict:
    """walk's two fills: the turnover of day t is paid with the weights that caused it."""
    turn = b["turn"]
    return {"same": [g - cost * x for g, x in zip(b["gs"], turn)],
            "late": [g - cost * (turn[i - 1] if i else 0.0) for i, g in enumerate(b["gl"])]}


def slow(pool: P.Pool, p: dict, start: int, end: int, every: int, offset: int, cost: float = COST,
         regime: str = R.REGIME, max_pos: float = R.MAX_POS) -> dict:
    """The same thing written another way, by name in plain Python: momentum.rank + momentum.select on whole
    histories instead of target_weights on the last 260 closes, the gate, the price test, the weights, the
    turnover and both fills worked out here."""
    same, late, hold, before, paid_before, m = [], [], {}, {}, 0.0, 0
    for t in range(start, end - 1):
        spy = pool.get(regime)
        xs = spy.adj[spy.first: t + 1]
        bull = len(xs) < 200 or xs[-1] > sum(xs[-200:]) / 200
        i = t - start
        if i >= offset and (i - offset) % every == 0:
            px = {s: pool.get(s).adj[pool.get(s).first: t + 1] for s in pool.cand(t)}
            names = momentum.select(momentum.rank(px, p, frozenset(hold)), p, frozenset(hold))
            m = len(names)
        else:
            names = [s for s in hold if pool.get(s).close[t] is not None and pool.get(s).cnt[t] >= P.MIN_PRIOR]
        each = min(p["gross_exposure"] * (1.0 if bull else 0.3) / m, max_pos) if m else 0.0
        hold = {s: each for s in names}

        def move(s: str) -> float:
            a = pool.get(s).adj
            return a[t + 1] / a[t] - 1 if a[t + 1] is not None else 0.0

        paid = cost * sum(abs(hold.get(s, 0.0) - before.get(s, 0.0)) for s in sorted(set(hold) | set(before)))
        same.append(sum(x * move(s) for s, x in hold.items()) - paid)
        late.append(sum(x * move(s) for s, x in before.items()) - paid_before)
        before, paid_before = hold, paid
    return {"same": same, "late": late}


def worst_gap(a: dict, b: dict) -> float:
    if len(a["same"]) != len(b["same"]) or len(a["late"]) != len(b["late"]):
        return float("inf")
    return max([abs(x - y) for v, _ in VERSIONS for x, y in zip(a[v], b[v])] or [0.0])


# ---- numbers ----
def cell(run: dict, c: str, dates: list[str], g0: int, g1: int, years: bool = False) -> dict:
    """One run over the returns booked at closes g0 .. g1 - 1 (research_pit_pool.cut), at cost `c`."""
    s = run["start"]
    a, b = g0 - s, g1 - s
    if a < 0 or b <= a or b > len(run["turn"]):
        raise ValueError(f"({g0}, {g1}) is outside a run that covers {s} .. {s + len(run['turn'])}")
    days, W = dates[g0 + 1: g1 + 1], run["weights"][a:b]
    out = {"turnover_year": sum(run["turn"][a:b]) / (b - a) * 252, "exposure": sum(sum(w.values()) for w in W) / (b - a),
           "names": sum(len(w) for w in W) / (b - a)}
    out["cost_year"] = out["turnover_year"] * dict(COSTS)[c]
    for v, _ in VERSIONS:
        m = Q.plain(run[c][v][a:b], days)
        out[v] = {k: m[k] for k in ("ann", "sharpe", "mdd", "vol", "total")}
        if years:
            out[v]["years"] = m["years"]
    return out


def spread(cells: list[dict]) -> dict:
    """Over the offsets: the median of each number on its own, with the best and the worst beside it."""
    out: dict = {k: statistics.median(c[k] for c in cells) for k in ("turnover_year", "exposure", "names", "cost_year")}
    out["best"], out["worst"] = {}, {}
    for v, _ in VERSIONS:
        out[v], out["best"][v], out["worst"][v] = {}, {}, {}
        for m in ("ann", "sharpe", "mdd", "vol", "total"):
            xs = [c[v][m] for c in cells]
            out[v][m], out["best"][v][m], out["worst"][v][m] = statistics.median(xs), max(xs), min(xs)
    return out


def flat_cell(rets: dict, dates: list[str], start: int, g0: int, g1: int, years: bool = False) -> dict:
    out = {}
    for v, _ in VERSIONS:
        m = Q.plain(rets[v][g0 - start: g1 - start], dates[g0 + 1: g1 + 1])
        out[v] = {k: m[k] for k in ("ann", "sharpe", "mdd", "vol", "total")}
        if years:
            out[v]["years"] = m["years"]
    return out


def controls(pool: P.Pool, p: dict, start: int, end: int, dates: list[str], win: dict, regime: str = R.REGIME) -> dict:
    """SPY with the engine's gate at the rule's gross (cost on the change of exposure), SPY held, SPY at the gross flat."""
    spy = pool.get(regime).adj
    T = end - start
    gate = [gross_on(pool, p, regime, start + i) for i in range(T)]
    move = [spy[start + i + 1] / spy[start + i] - 1 for i in range(T)]
    sched = {"weights": [{regime: g} for g in gate], "start": start}
    lines = {"spy_gate": {c: O.spy_same_exposure(sched, spy, cost) for c, cost in COSTS},
             "spy_full": {c: {"same": move, "late": move} for c, _ in COSTS},
             "spy_flat": {c: {v: [p["gross_exposure"] * r for r in move] for v, _ in VERSIONS} for c, _ in COSTS}}
    out: dict = {}
    for k, by_cost in lines.items():
        out[k] = {"windows": {sl: {c: flat_cell(by_cost[c], dates, start, g0, g1) for c, _ in COSTS} for sl, (g0, g1) in win.items()},
                  "years": {v: flat_cell(by_cost["c1"], dates, start, *win["all"], years=True)[v]["years"] for v, _ in VERSIONS}}
    a, b = win["all"][0] - start, win["all"][1] - start
    out["gate_shut_share"] = sum(g < p["gross_exposure"] for g in gate[a:b]) / (b - a)
    out["spy_gate"]["turnover_year"] = sum(abs(gate[i] - gate[i - 1]) for i in range(a, b)) / (b - a) * 252
    return out


# ---- the reading, mechanically ----
def passes(x: dict, jia: dict) -> dict:
    """One way on one pool. x, jia: version -> {"ann", "mdd"} (for yi / bing the medians over the offsets)."""
    out: dict = {}
    for v, _ in VERSIONS:
        ann_gap, dd_gap = x[v]["ann"] - jia[v]["ann"], x[v]["mdd"] - jia[v]["mdd"]      # dd_gap < 0: deeper than jia
        out[v] = {"ann": x[v]["ann"], "mdd": x[v]["mdd"], "ann_gap": ann_gap, "dd_gap": dd_gap,
                  "ann_ok": ann_gap >= ANN_LINE, "dd_ok": dd_gap > -DD_LINE}
        out[v]["ok"] = out[v]["ann_ok"] and out[v]["dd_ok"]
    out["ok"] = all(out[v]["ok"] for v, _ in VERSIONS)
    return out


def judge(ok: dict[str, dict[str, bool]]) -> dict:
    """ok[line][pool]. seg1 needs E10 and E13, seg2 is pool four."""
    out: dict = {"lines": {}}
    for ln in NEW:
        s1, s2 = ok[ln]["E10"] and ok[ln]["E13"], ok[ln]["p4"]
        out["lines"][ln] = {"seg1": s1, "seg2": s2, "passed": int(s1) + int(s2),
                            "reading": PROPOSE if s1 and s2 else LEAD if s1 or s2 else "两段都没过"}
    best = max(x["passed"] for x in out["lines"].values())
    out["overall"] = PROPOSE if best == 2 else LEAD if best == 1 else NOT_IT
    out["propose"] = [ln for ln in NEW if out["lines"][ln]["passed"] == 2]
    out["leads"] = [ln for ln in NEW if out["lines"][ln]["passed"] == 1]
    return out


def side_one(jia: dict, ctl: dict) -> dict:
    gaps = {"ann": jia["ann"] - ctl["ann"], "sharpe": jia["sharpe"] - ctl["sharpe"], "shallower": jia["mdd"] - ctl["mdd"]}
    return {**gaps, "reading": side_word(gaps)}


def side_word(g: dict) -> str:
    return SIDE_PLUS if g["ann"] > 0 or g["sharpe"] > 0 else SIDE_DEPTH if g["shallower"] >= SIDE_DD else SIDE_NONE


def side(jia: dict, ctl: dict) -> dict:
    """jia on E10 against SPY with the same gate at 0.8; of the two fills, each number is the one less kind to jia."""
    out: dict = {v: side_one(jia[v], ctl[v]) for v, _ in VERSIONS}
    out["worst"] = {k: min(out[v][k] for v, _ in VERSIONS) for k in ("ann", "sharpe", "shallower")}
    out["reading"] = side_word(out["worst"])
    return out


# ---- one stretch ----
_CTX: dict = {}


def _job(job: tuple) -> dict:
    key, kind, offset = job
    pool, start, end = _CTX[key]
    if kind in ("jia", "ding"):
        run = daily(pool, P.GEN5 if kind == "jia" else {**P.GEN5, "rank_buffer": RANK_BUFFER}, start, end)
        b = book(pool, start, run["weights"])
        run.update({"turn_book": b["turn"], "c1": {"same": run["same"], "late": run["late"]}, "c1_book": net(b, COST), "c3": net(b, COST3)})
        return run
    if kind == "slow":
        ln, off = offset
        return slow(pool, P.GEN5, start, end, 1 if ln == "jia" else EVERY[ln], off)
    run = spaced(pool, P.GEN5, start, end, 1 if kind == "one" else EVERY[kind], offset)
    b = book(pool, start, run["weights"])
    run.update({"turn": b["turn"], "c1": net(b, COST), "c3": net(b, COST3)})
    return run


def study(seg: dict, np, procs: int, n_darts: int | None = None) -> dict:
    """Every way on every pool of a stretch, the controls, the checks, and (with numpy, fixed pools) the darts."""
    dates, start, win = seg["dates"], seg["start"], seg["win"]
    end = seg["end"] + 1                        # walk books t = start .. end - 2
    for key, pool in seg["pools"].items():
        for t in range(start, end - 1):
            pool.cand(t)                        # memo filled before the workers fork
        _CTX[key] = (pool, start, end)
    jobs = []
    for key in seg["pools"]:
        jobs += [(key, "jia", 0), (key, "ding", 0), (key, "one", 0)]
        jobs += [(key, ln, o) for ln, k in EVERY.items() for o in range(k)]
        jobs += [(key, "slow", (ln, o)) for ln, o in SLOW.items()]
    got = dict(zip(jobs, R.pmap(_job, jobs, procs)))
    out: dict = {"first": dates[win["all"][0] + 1], "last": dates[win["all"][1]], "run_from": dates[start],
                 "split": dates[win["1"][1]], "days": win["all"][1] - win["all"][0], "pools": {}}
    chk = {"every1_is_walk": 0.0, "book_is_walk": 0.0, "slow": 0.0, "every1_weights_equal": True}
    first_pool = next(iter(seg["pools"].values()))
    out["controls"] = controls(first_pool, P.GEN5, start, end - 1, dates, win)
    for key, pool in seg["pools"].items():
        jia, ding, one = got[(key, "jia", 0)], got[(key, "ding", 0)], got[(key, "one", 0)]
        chk["every1_is_walk"] = max(chk["every1_is_walk"], worst_gap(one["c1"], jia["c1"]))
        chk["every1_weights_equal"] &= one["weights"] == jia["weights"] and not one["sold"]
        for r in (jia, ding):
            chk["book_is_walk"] = max(chk["book_is_walk"], worst_gap(r["c1_book"], r["c1"]),
                                      max(abs(x - y) for x, y in zip(r["turn_book"], r["turn"])))
        for ln, o in SLOW.items():
            chk["slow"] = max(chk["slow"], worst_gap(got[(key, "slow", (ln, o))], (jia if ln == "jia" else got[(key, ln, o)])["c1"]))
        L: dict = {}
        for ln, run in (("jia", jia), ("ding", ding)):
            L[ln] = {"windows": {sl: {c: cell(run, c, dates, g0, g1) for c, _ in COSTS} for sl, (g0, g1) in win.items()},
                     "years": {v: cell(run, "c1", dates, *win["all"], years=True)[v]["years"] for v, _ in VERSIONS},
                     "dead": [[dates[t], s] for t, s in run["dead"]]}
        for ln, k in EVERY.items():
            runs = [got[(key, ln, o)] for o in range(k)]
            cells = {sl: {c: [cell(r, c, dates, g0, g1, years=(sl == "all" and c == "c1")) for r in runs] for c, _ in COSTS}
                     for sl, (g0, g1) in win.items()}
            first = cells["all"]["c1"]
            sold = sorted({(dates[t], s) for r in runs for t, s in r["sold"]})
            L[ln] = {"every": k, "windows": {sl: {c: spread(cells[sl][c]) for c, _ in COSTS} for sl in win},
                     "years": {v: {y: statistics.median(x[v]["years"][y] for x in first) for y in first[0][v]["years"]} for v, _ in VERSIONS},
                     "offsets": [{"offset": o, "picks_counted": sum(win["all"][0] <= t < win["all"][1] for t in pick_days(start, end, k, o)),
                                  "sold": len(r["sold"]), "turnover_year": x["turnover_year"],
                                  **{v: {m: x[v][m] for m in ("ann", "sharpe", "mdd")} for v, _ in VERSIONS}}
                                 for o, (r, x) in enumerate(zip(runs, first))],
                     "sold_days": len(sold), "sold_sample": [list(x) for x in sold[:12]]}
        base = L["jia"]["windows"]["all"]
        for ln in NEW:
            L[ln]["against_jia"] = {c: passes(L[ln]["windows"]["all"][c], base[c]) for c, _ in COSTS}
        P_out: dict = {"name": POOL_NAME.get(key, key), "lines": L,
                       "candidates": {"first_day": len(pool.cand(win["all"][0])), "last_day": len(pool.cand(win["all"][1] - 1))}}
        if np is not None and n_darts != 0:
            P_out["darts"] = darts_block(np, pool, jia, dates, start, win, n_darts)
        out["pools"][key] = P_out
    for k, v in chk.items():
        if (v is not True) if isinstance(v, bool) else v > TIGHT:
            raise RuntimeError(f"{seg['key']}: check {k} failed ({v})")
    out["check"] = chk
    return out


def darts_block(np, pool: P.Pool, jia: dict, dates: list[str], start: int, win: dict, n: int | None) -> dict:
    """research_random_own_pool's dart-throwers on jia's schedule, and the lazy ones, as that module computes them."""
    spy = pool.get(R.REGIME).adj
    run = {k: jia[k] for k in ("weights", "same", "late", "turn", "start")}
    kw = {} if n is None else {"n": n}
    def stopped(e: RuntimeError) -> dict:
        word = str(e).split(":")[0].replace("day", "").strip()
        return {"error": str(e), "error_day": dates[int(word)] if word.isdigit() and int(word) < len(dates) else None}

    try:
        cmp = O.compare(np, pool, run, spy, dates, win, **kw)
    except RuntimeError as e:
        cmp = stopped(e)
    try:
        lazy = O.compare_lazy(np, pool, dates, start, win["all"], {"jia": run}, **kw)
    except RuntimeError as e:
        lazy = stopped(e)
    return {"n": O.N if n is None else n, "seed": O.SEED, "schedule": cmp, "lazy": lazy}


def against_exp15(p4: dict, old: dict) -> float:
    """jia on pool four must be experiment 15's, number for number."""
    gap = 0.0
    for sl, _ in SLICES:
        for v, _ in VERSIONS:
            mine = p4["lines"]["jia"]["windows"][sl]["c1"][v]
            for m in ("sharpe", "mdd", "vol", "total"):
                gap = max(gap, abs(mine[m] - old["pools"]["p4"]["gate"][sl][v]["jia"][m]))
            gap = max(gap, abs(mine["ann"] - old["pools"]["p4"]["table"][sl][v]["ann"]))
        gap = max(gap, abs(p4["lines"]["jia"]["windows"][sl]["c1"]["turnover_year"] - old["pools"]["p4"]["table"][sl]["turnover_year"]))
    if gap > P.TOL:
        raise RuntimeError(f"jia on pool four is not experiment 15's: off by {gap}")
    return gap


def copied_darts(src: dict) -> dict:
    row = next(r for r in src["rows"] if r["pool"] == "p4" and r["line"] == "jia")
    c = row["windows"]["all"]
    return {"file": f"research/{O.PATH.name}", "n": src["n"], "first": c["first"], "last": c["last"],
            "schedule": {v: {k: c[v][k] for k in ("rule", "darts", "ahead", "spy")} for v, _ in VERSIONS},
            "lazy": {"darts": src["lazy"]["p4"]["darts"], "turnover_year": src["lazy"]["p4"]["turnover_year"],
                     "ahead": src["lazy"]["p4"]["ahead"]["jia"]}}


def verdict(segs: dict) -> dict:
    where = (("seg1", "E10"), ("seg1", "E13"), ("seg2", "p4"))
    ok = {ln: {pk: segs[sk]["pools"][pk]["lines"][ln]["against_jia"]["c1"]["ok"] for sk, pk in where} for ln in NEW}
    out = judge(ok)
    c3 = judge({ln: {pk: segs[sk]["pools"][pk]["lines"][ln]["against_jia"]["c3"]["ok"] for sk, pk in where} for ln in NEW})
    out["cost3_only_reported"] = {"lines": {ln: {k: c3["lines"][ln][k] for k in ("seg1", "seg2")} for ln in NEW}}      # not a reading
    out["side"] = side(segs["seg1"]["pools"]["E10"]["lines"]["jia"]["windows"]["all"]["c1"], segs["seg1"]["controls"]["spy_gate"]["windows"]["all"]["c1"])
    return out


def compute(np, procs: int) -> tuple[dict, str, str]:
    require_notes()
    fetched: list = []
    seg1 = segment_one(fetched)
    s1 = study(seg1, np, procs)
    seg2 = segment_two()
    s2 = study(seg2, None, procs)
    gap15 = against_exp15(s2["pools"]["p4"], json.loads(P.PATH.read_text()))
    segs = {"seg1": s1, "seg2": s2}
    rep = {"day": DAY, "method": METHOD, "reading": READING, "params": P.GEN5, "max_pos": R.MAX_POS, "cost": COST, "cost3": COST3,
           "every": EVERY, "rank_buffer": RANK_BUFFER, "lines_fixed": {"ann": ANN_LINE, "mdd": DD_LINE, "side_mdd": SIDE_DD},
           "pools": {"E10": E10, "E13": E13}, "segments": segs, "verdict": verdict(segs),
           "darts_copied": copied_darts(json.loads(O.PATH.read_text())),
           "data": {"etf": seg1["audit"], "etf_cache": {"folder": "research/pit-cache/yahoo-etf", **P.file_digest(ETF_CACHE)},
                    "url": URL.format(sym="<代码>"), "seg1_start_rule": f"九个行业基金都有 {MIN_BARS} 根收盘的第一天",
                    "seg2": {"prices_json": "research/blackbox/prices.json", "yahoo_cache": {"folder": "research/pit-cache/yahoo", **P.file_digest(P.CACHE)},
                             "members": {**P.MEMBERS_SOURCE, "file": P.MEMBERS_CSV.name}}},
           "selfcheck": {"gap_to_exp15": gap15, "tolerance_exp15": P.TOL, "slow_lines": SLOW}}
    rep = R.rounded(rep)
    if fetched:
        print(f"注：这次向 Yahoo 新取了 {len(fetched)} 个价格文件（{'、'.join(fetched)}），都存进了 research/pit-cache/yahoo-etf/")
    return rep, json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n", report(rep)


# ---- report ----
pc, sg, pts, nm, top = Q.pc, Q.sg, Q.pts, Q.nm, Q.top


def two(a, b, f=pc) -> str:
    return f"{f(a)} / {f(b)}"


def depth(x: float) -> str:
    """A gap between two drawdowns in words (negative = deeper)."""
    return f"深 {abs(x) * 100:.1f} 个点" if x < 0 else f"浅 {x * 100:.1f} 个点"


def yes(b: bool) -> str:
    return "过" if b else "没过"


def report(rep: dict) -> str:
    S, V = rep["segments"], rep["verdict"]
    where = (("seg1", "E10"), ("seg1", "E13"), ("seg2", "p4"))
    short = {"E10": "E10", "E13": "E13", "p4": "池四"}

    def W(sk, pk, ln, sl="all", c="c1"):
        return S[sk]["pools"][pk]["lines"][ln]["windows"][sl][c]

    def both(sk, pk, ln, m, f=pc, sl="all", c="c1"):
        x = W(sk, pk, ln, sl, c)
        return two(x["same"][m], x["late"][m], f)

    s1, s2 = S["seg1"], S["seg2"]
    L = ["# 主账户正股换得少一点，扣完成本是不是更好（每日实验 22）", "",
         "验证档，只记录：没有下单、没有改 `config/`、没有改交易代码。做法和读法在跑之前写进了 `notes/experiments.md`（12-25 晚那一行），这里照抄、机械地套；"
         "数字由 `hero/research_fewer_switches.py` 算出，`--check` 逐项重算核对。", "",
         "**结论。** " + summary(rep), "",
         "**怎么做的。** 四种做法都用第 5 代参数、引擎自己的选股函数。甲 = 每天重新挑（现在的规则）；乙 = 每 5 个交易日挑一次；丙 = 每 21 个交易日挑一次；"
         f"丁 = 每天挑，但拿着的掉出前 {P.GEN5['top_n'] + RANK_BUFFER} 名才卖。乙、丙两次挑之间名字不动，每只的份额每天照引擎的公式按当天的闸重算；"
         "拿着的那天没有价了就当天卖掉，空出来的那一份等下次再挑。乙从哪一天数起有 5 种、丙有 21 种，全跑，判定用中位数。"
         f"每边成本 {rep['cost']:.2%}；「当天收盘」= 当天收盘算完当天收盘成交，「晚一天」= 第二天收盘才成交。",
         f"段① {s1['first']} 到 {s1['last']}（没看过；ETF，雅虎复权日线，从 {s1['run_from']} 起跑），段② {s2['first']} 到 {s2['last']}（实验 15 的池四，从 {s2['run_from']} 起跑；甲看过）。", "",
         "## 四种做法（全段；每格是「当天收盘 / 晚一天」）", "",
         f"过线 = 两种成交里都是年化比甲高 {ANN_LINE * 100:.0f} 个点以上，而且最深回撤没有比甲深 {DD_LINE * 100:.0f} 个点以上。乙、丙是全部起始日的中位数。", "",
         "| 段 | 池子 | 做法 | 年化 | 收益 ÷ 波动 | 最深回撤 | 一年换手 | 一年成本 | 年化比甲（线 +1.0） | 回撤比甲（线：深不到 3.0） | 过线 |",
         "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for sk, pk in where:
        for ln, a, _ in LINES:
            x = W(sk, pk, ln)
            row = f"| {SEG_NAME[sk]} | {short[pk]} | {a} | {both(sk, pk, ln, 'ann')} | {both(sk, pk, ln, 'sharpe', nm)} | {both(sk, pk, ln, 'mdd')} | {x['turnover_year']:.0f} 倍 | {x['cost_year'] * 100:.1f} 个点 | "
            if ln == "jia":
                row += "— | — | — |"
            else:
                g = S[sk]["pools"][pk]["lines"][ln]["against_jia"]["c1"]
                row += (f"{two(g['same']['ann_gap'], g['late']['ann_gap'], pts)} | {depth(g['same']['dd_gap'])} / {depth(g['late']['dd_gap'])} | "
                        f"{yes(g['ok'])}（{yes(g['same']['ok'])} / {yes(g['late']['ok'])}） |")
            L.append(row)
    L += ["", "| 做法 | E10 | E13 | 段①（两个都过才算） | 段②（池四） | 按读法 |", "|---|---|---|---|---|---|"]
    for ln in NEW:
        g = {pk: S[sk]["pools"][pk]["lines"][ln]["against_jia"]["c1"]["ok"] for sk, pk in where}
        v = V["lines"][ln]
        L.append(f"| {LINE_NAME[ln]} | {yes(g['E10'])} | {yes(g['E13'])} | {yes(v['seg1'])} | {yes(v['seg2'])} | {v['reading']} |")
    close = near_line(rep)
    L += ["", f"合起来按读法：**{V['overall']}**。" + overall_note(V)
          + ("" if not close else "离线很近的格子（年化差离 +1.0 不到 0.2 个点，或回撤差离 3.0 不到 0.5 个点）：" + "；".join(close) + "。"), "",
          "## 每个起始日（乙 5 种、丙 21 种）", "",
          "| 池子 | 做法 | 成交 | 年化：最好 / 中位 / 最差 | 甲 | 收益 ÷ 波动：最好 / 中位 / 最差 | 甲 | 最深回撤：最浅 / 中位 / 最深 | 甲 |", "|---|---|---|---|---:|---|---:|---|---:|"]
    for sk, pk in where:
        for ln in EVERY:
            x, j = W(sk, pk, ln), W(sk, pk, "jia")
            for v, vn in VERSIONS:
                f3 = lambda m, f: f"{f(x['best'][v][m])} / {f(x[v][m])} / {f(x['worst'][v][m])}"
                L.append(f"| {short[pk]} | {LINE_NAME[ln]} | {vn} | {f3('ann', pc)} | {pc(j[v]['ann'])} | {f3('sharpe', nm)} | {nm(j[v]['sharpe'])} | {f3('mdd', pc)} | {pc(j[v]['mdd'])} |")
    L += ["", "同一种做法，只是从哪一天数起不一样，年化就能差出这么多：单看一个起始日的结果不能当数。", "",
          "## 前后两半（年化，「当天收盘 / 晚一天」；括号里是比甲多几个点）", "",
          f"段①在 {s1['split']} 切开，段②在 {s2['split']} 切开。", "",
          "| 池子 | 做法 | 前半 | 后半 |", "|---|---|---|---|"]
    for sk, pk in where:
        for ln, a, _ in LINES:
            cellz = []
            for sl in ("1", "2"):
                x, j = W(sk, pk, ln, sl), W(sk, pk, "jia", sl)
                cellz.append(both(sk, pk, ln, "ann", pc, sl) + ("" if ln == "jia" else f"（{two(x['same']['ann'] - j['same']['ann'], x['late']['ann'] - j['late']['ann'], lambda z: f'{z * 100:+.1f}')}）"))
            L.append(f"| {short[pk]} | {a} | {cellz[0]} | {cellz[1]} |")
    L += ["", "## 逐年（当天收盘成交；乙、丙是各起始日的中位数）", ""]
    for sk, pk in (("seg1", "E10"), ("seg2", "p4")):
        yrs = S[sk]["pools"][pk]["lines"]
        ctl = S[sk]["controls"]
        L += [f"**{POOL_NAME[pk]}**", "", "| 年份 | 甲 | 乙 | 丙 | 丁 | SPY 加同一道闸、八成 | SPY 一直拿着 |", "|---|---:|---:|---:|---:|---:|---:|"]
        for y in yrs["jia"]["years"]["same"]:
            L.append(f"| {y} | " + " | ".join(sg(yrs[ln]["years"]["same"][y]) for ln, _, _ in LINES)
                     + f" | {sg(ctl['spy_gate']['years']['same'][y])} | {sg(ctl['spy_full']['years']['same'][y])} |")
        wins = {ln: sum(yrs[ln]["years"]["same"][y] > yrs["jia"]["years"]["same"][y] for y in yrs["jia"]["years"]["same"]) for ln in NEW}
        L += ["", f"{len(yrs['jia']['years']['same'])} 年里比甲高的年数：" + "，".join(f"{LINE_NAME[ln]} {wins[ln]} 年" for ln in NEW) + "。", ""]
    L += [f"## 成本按三倍算（每边 {rep['cost3']:.2%}，只报）", "",
          "| 池子 | 做法 | 年化 | 一年成本 | 年化比甲 | 回撤比甲 | 同一条线过不过 |", "|---|---|---:|---:|---:|---:|---|"]
    for sk, pk in where:
        for ln, a, _ in LINES:
            x = W(sk, pk, ln, "all", "c3")
            row = f"| {short[pk]} | {a} | {both(sk, pk, ln, 'ann', pc, 'all', 'c3')} | {x['cost_year'] * 100:.1f} 个点 | "
            if ln == "jia":
                row += "— | — | — |"
            else:
                g = S[sk]["pools"][pk]["lines"][ln]["against_jia"]["c3"]
                row += f"{two(g['same']['ann_gap'], g['late']['ann_gap'], pts)} | {depth(g['same']['dd_gap'])} / {depth(g['late']['dd_gap'])} | {yes(g['ok'])} |"
            L.append(row)
    c3 = V["cost3_only_reported"]
    L += ["", "三倍成本下同一条线：" + "；".join(f"{LINE_NAME[ln]} 段①{yes(c3['lines'][ln]['seg1'])}、段②{yes(c3['lines'][ln]['seg2'])}" for ln in NEW) + "。这一节不进判定。", "",
          "## 对照和副问", "",
          "| 段 | 哪一行 | 年化 | 收益 ÷ 波动 | 最深回撤 |", "|---|---|---:|---:|---:|"]
    for sk, pk in (("seg1", "E10"), ("seg1", "E13"), ("seg2", "p4")):
        if pk != "E13":
            ctl = S[sk]["controls"]
            for k, name in (("spy_gate", "SPY 加同一道闸、总仓位 0.8"), ("spy_full", "SPY 一直拿着"), ("spy_flat", "SPY 一直拿八成")):
                x = ctl[k]["windows"]["all"]["c1"]
                one = k != "spy_gate"
                f = (lambda m, fm: fm(x["same"][m])) if one else (lambda m, fm: two(x["same"][m], x["late"][m], fm))
                L.append(f"| {SEG_NAME[sk]} | {name} | {f('ann', pc)} | {f('sharpe', nm)} | {f('mdd', pc)} |")
        L.append(f"| {SEG_NAME[sk]} | 甲，{short[pk]} | {both(sk, pk, 'jia', 'ann')} | {both(sk, pk, 'jia', 'sharpe', nm)} | {both(sk, pk, 'jia', 'mdd')} |")
    sd = V["side"]
    L += ["", f"闸关着的日子：段① {s1['controls']['gate_shut_share']:.0%}，段② {s2['controls']['gate_shut_share']:.0%}。「SPY 加同一道闸」一年换手 "
          f"{s1['controls']['spy_gate']['turnover_year']:.1f} 倍（段①）。", "",
          "**副问**（只说 ETF 这一半，不当待做 28 的答案）：甲在 E10 上对「SPY 加同一道闸、总仓位 0.8」，"
          + "；".join(f"{vn}：年化差 {pts(sd[v]['ann'])}、收益 ÷ 波动差 {sd[v]['sharpe']:+.2f}、最深回撤{depth(sd[v]['shallower'])}" for v, vn in VERSIONS)
          + f"。两种成交每一项都取对甲不利的：年化 {pts(sd['worst']['ann'])}、收益 ÷ 波动 {sd['worst']['sharpe']:+.2f}、回撤{depth(sd['worst']['shallower'])}（线：浅 {SIDE_DD * 100:.0f} 个点以上）"
          f" →「**{sd['reading']}**」。", "",
          "## 飞镖（只报）", "",
          "照日程表扔飞镖 = 照甲每天的位置数、份额、开关仓，只把名字换成同一个池子里随便抽的；懒飞镖 = 每月月初随便抽五只、一直八成、不看闸。"
          f"段①是这次算的（`hero/research_random_own_pool.py` 的 `compare`、`compare_lazy` 原样，各 {O.N:,} 个），池四抄自 `{rep['darts_copied']['file']}`。", "",
          "| 池子 | 成交 | 甲年化 | 飞镖年化中位数 | 甲收益 ÷ 波动 | 飞镖中位数（5%–95%） | 甲排在飞镖的 | 懒飞镖年化 / 收益 ÷ 波动（中位数） | 甲排在懒飞镖的 |", "|---|---|---:|---:|---:|---|---:|---|---:|"]
    notes = []
    for sk, pk in where:
        if sk == "seg1":
            d = S[sk]["pools"][pk].get("darts")
            sch = None if d is None or "error" in d["schedule"] else {v: d["schedule"]["windows"]["all"][v] for v, _ in VERSIONS}
            lz = None if d is None or "error" in d["lazy"] else d["lazy"]
            if d is not None:
                notes += [f"{short[pk]} 的{nm_}算不了" for k, nm_ in (("schedule", "照日程表的飞镖"), ("lazy", "懒飞镖")) if "error" in d[k]]
            lz_ahead = None if lz is None else lz["ahead"]["jia"]
        else:
            sch, lz = rep["darts_copied"]["schedule"], rep["darts_copied"]["lazy"]
            lz_ahead = lz["ahead"]
        for v, vn in VERSIONS:
            j = W(sk, pk, "jia")[v]
            a = "— | — | —" if sch is None else (f"{pc(sch[v]['darts']['ann']['0.5'])} | {nm(j['sharpe'])} | {nm(sch[v]['darts']['sharpe']['0.5'])}（{nm(sch[v]['darts']['sharpe']['0.05'])} 到 {nm(sch[v]['darts']['sharpe']['0.95'])}） | {top(sch[v]['ahead']['sharpe'])}")
            if sch is None:
                a = f"— | {nm(j['sharpe'])} | — | —"
            b = "— | —" if lz is None else f"{pc(lz['darts']['ann']['0.5'])} / {nm(lz['darts']['sharpe']['0.5'])} | {top(lz_ahead[v]['sharpe'])}"
            L.append(f"| {short[pk]} | {vn} | {pc(j['ann'])} | {a} | {b} |")
    L += ["", "「排在前百分之几」按收益 ÷ 波动，前 50% 就是中间；只是尺子上的位置，不是 p 值。懒飞镖只有当天收盘成交一种，两行排的是同一批。"
          + ("" if not notes else "**" + "；".join(notes) + "**——见下面「对不齐」一节。"), "",
          "## 和任务说明对不齐的地方", ""] + misfits(rep) + ["",
          "## 不足", "",
          "- 这几批名字是哪天定的：E10 是主账户今天（2026-12）的 ETF 名单，是今天挑的，回头看沾名单的光；E13 是 12-25 写题目时定的「1998 年底就上市的九个行业基金加四只指数基金」，不看后来的表现，"
          "但 QQQ 1999-03、IWM 2000-05 才上市，早年候选少于十三只；池四的股票那一半每月按当时的成交额定（实验 15）。E13 包着 E10 的十只，段①的两个池子不是两次独立的检验。",
          "- 早年 ETF 的买卖价差比 0.05% 大（这里没有量；行业基金刚上市那几年成交稀），三倍成本那一节可能更接近当时；换得少的做法在那一节占的便宜更多，判定仍按事先写的 0.05%。",
          "- 权重每天拉回固定份额，价格漂移带来的那部分买卖没有扣成本——四种做法都一样，但乙、丙名字不动的日子里这部分占它们换手的比重更大。",
          "- 只看收盘：当天收盘成交是做不到的理想版，晚一天是保守版；盘中的价、开盘的滑点都没有。",
          "- 乙的 5 个、丙的 21 个起始日共用一段行情，彼此不独立；「中位数」不是 5 次或 21 次独立试验的中位数。",
          "- 段②的甲早就看过（实验 15、20），第 5 代参数就是在它后半段的价格上搜出来的；乙丙丁在段②没看过，但对照的那一边是挑过的。",
          "- 实盘还有 25% 的漂移带（份额偏得不多就不动）和保护性止损，这里都没有：实盘里甲的换手和这里算的不是一个数，四种做法的差距往哪边偏没有量。",
          "- 乙、丙卖掉没价的名字后那一份空着，池四里退市、被买走的名字拿不到价的毛病照实验 15。",
          "- 试过几个版本：这一页一次看了 3 种新做法 × 3 个池子 × 2 种成交，线是事先写的；`research/registry.csv` 里由主对话补登记。", "",
          "## 核对", ""] + checks(rep) + ["",
          f"数据：`research/{PATH.name}`；ETF 的雅虎原始返回在 `research/pit-cache/yahoo-etf/`（不进仓库，{rep['data']['etf_cache']['files']} 个文件）。"]
    return "\n".join(L) + "\n"


def overall_note(V: dict) -> str:
    if V["overall"] == PROPOSE:
        return ("两段都过的是" + "、".join(LINE_NAME[ln] for ln in V["propose"]) + "：先告诉用户，由用户定要不要在主账户试（一次一样、并排记甲的演算、最长 60 个交易日、落后 $2,000 就停）。")
    if V["overall"] == LEAD:
        return "只过一段的是" + "、".join(LINE_NAME[ln] for ln in V["leads"]) + "：记进线索，规则不动。"
    return "乙、丙、丁没有一种在任何一段过线，按读法不再为「换得勤」排实验。"


def why(g: dict) -> str:
    """Which half of the line a way missed on a pool, in words."""
    bits = []
    if not all(g[v]["ann_ok"] for v, _ in VERSIONS):
        bits.append("年化只比甲 " + two(g["same"]["ann_gap"], g["late"]["ann_gap"], lambda z: f"{z * 100:+.1f}") + " 个点")
    if not all(g[v]["dd_ok"] for v, _ in VERSIONS):
        bits.append("回撤比甲" + depth(g["same"]["dd_gap"]) + " / " + depth(g["late"]["dd_gap"]))
    return "、".join(bits)


def near_line(rep: dict, ann: float = 0.002, dd: float = 0.005) -> list[str]:
    """The cells that sit close to one of the two lines, to two decimals."""
    out = []
    for sk, pk, short in (("seg1", "E10", "E10"), ("seg1", "E13", "E13"), ("seg2", "p4", "池四")):
        for ln in NEW:
            g = rep["segments"][sk]["pools"][pk]["lines"][ln]["against_jia"]["c1"]
            for v, vn in VERSIONS:
                if abs(g[v]["ann_gap"] - ANN_LINE) < ann:
                    out.append(f"{LINE_NAME[ln]} {short} {vn} 年化比甲 {g[v]['ann_gap'] * 100:+.2f} 个点")
                if abs(g[v]["dd_gap"] + DD_LINE) < dd:
                    out.append(f"{LINE_NAME[ln]} {short} {vn} 回撤比甲{depth(g[v]['dd_gap'])}")
    return out


def summary(rep: dict) -> str:
    """The first paragraph, from the numbers."""
    S, V = rep["segments"], rep["verdict"]
    where = (("seg1", "E10"), ("seg1", "E13"), ("seg2", "p4"))
    short = {"E10": "E10", "E13": "E13", "p4": "池四"}

    def W(sk, pk, ln):
        return S[sk]["pools"][pk]["lines"][ln]["windows"]["all"]["c1"]

    def G(sk, pk, ln):
        return S[sk]["pools"][pk]["lines"][ln]["against_jia"]["c1"]

    only = "、".join(f"{LINE_NAME[ln]}只过了{'段①（没看过的 ETF）' if V['lines'][ln]['seg1'] else '段②（池四）'}" for ln in V["leads"])
    head = {PROPOSE: "换得少过了事先写的线：" + "、".join(LINE_NAME[ln] for ln in V["propose"]) + "两段都过，按读法提出主账户试（由用户定）",
            LEAD: f"没有一种换得少的做法两段都过线：{only}。按读法记线索，规则不动",
            NOT_IT: "换得少没有用：乙、丙、丁没有一种在任何一段过线，按读法是「换得勤不是问题」"}[V["overall"]]
    rows = []
    for ln in NEW:
        v = V["lines"][ln]
        miss = [f"{short[pk]} {why(G(sk, pk, ln))}" for sk, pk in where if not G(sk, pk, ln)["ok"]]
        rows.append(f"{LINE_NAME[ln]}段①{yes(v['seg1'])}、段②{yes(v['seg2'])}" + (f"（{'；'.join(miss)}）" if miss else ""))
    gaps = [G(sk, pk, ln)[v]["ann_gap"] for ln in NEW for sk, pk in where for v, _ in VERSIONS]
    bits = [head + "。",
            f"线是：两种成交里都要年化比甲高 {ANN_LINE * 100:.0f} 个点以上、最深回撤不比甲深 {DD_LINE * 100:.0f} 个点以上，段①要 E10、E13 都过。" + "；".join(rows) + "。",
            f"单看年化，{len(gaps)} 个格子（3 种做法 × 3 个池子 × 2 种成交）里比甲高的有 {sum(g > 0 for g in gaps)} 个（{min(gaps) * 100:+.1f} 到 {max(gaps) * 100:+.1f} 个点），"
            f"高出 1 个点以上的 {sum(g >= ANN_LINE for g in gaps)} 个。"]
    bits.append("换手确实少了很多——一年换手（" + " / ".join(short[pk] for _, pk in where) + "）：" + "；".join(
        f"{a} " + " / ".join(f"{W(sk, pk, ln)['turnover_year']:.0f}" for sk, pk in where) + " 倍" for ln, a, _ in LINES)
        + f"。按每边 {rep['cost']:.2%} 算一年的成本：" + "；".join(
        f"{a} " + " / ".join(f"{W(sk, pk, ln)['cost_year'] * 100:.1f}" for sk, pk in where) + " 个点" for ln, a, _ in LINES) + "。")
    sd = V["side"]
    j, c = W("seg1", "E10", "jia"), S["seg1"]["controls"]["spy_gate"]["windows"]["all"]["c1"]
    bits.append(f"副问（只说 ETF 这一半）：甲在 E10 上 {S['seg1']['first'][:4]}–{S['seg1']['last'][:4]} 年化 {two(j['same']['ann'], j['late']['ann'])}（当天收盘 / 晚一天）、收益 ÷ 波动 {two(j['same']['sharpe'], j['late']['sharpe'], nm)}、最深回撤 {two(j['same']['mdd'], j['late']['mdd'])}；"
                f"「SPY 加同一道闸、总仓位 0.8」是 {two(c['same']['ann'], c['late']['ann'])}、{two(c['same']['sharpe'], c['late']['sharpe'], nm)}、{two(c['same']['mdd'], c['late']['mdd'])} →「{sd['reading']}」。")
    return "".join(bits)


def misfits(rep: dict) -> list[str]:
    S = rep["segments"]
    out = ["- 副问的「两种成交取对甲不利的」：年化、收益 ÷ 波动、回撤三项各自取两种成交里对甲不利的那个数（不是先挑一种成交再读三项）；两种成交各自单读的结果也并排写了。",
           "- 「中位数」是年化、最深回撤各自在全部起始日上取中位数，两个数可以来自不同的起始日。",
           "- 乙、丙两次挑之间，池四里的名字如果只是离开了指数或当月前十、但还有价，照「名字不动」拿到下次再挑；只有没价才当天卖。卖掉以后剩下的每只份额不变（分母还是挑的那天的只数），空出来的不补。",
           f"- 段①从 {S['seg1']['run_from']} 起跑（九个行业基金都满 200 根收盘的第一天）。E13 说的是「1998 年就有的九个行业基金加 SPY、QQQ、IWM、DIA」：QQQ、IWM 上市晚，从有价那天起才是候选，引擎要满 200 根才排得进（IWM 到 2001 年春）。"]
    short = {"E10": "E10", "E13": "E13", "p4": "池四"}
    sold = {short[pk]: {ln: S[sk]["pools"][pk]["lines"][ln]["sold_days"] for ln in EVERY} for sk, pk in (("seg1", "E10"), ("seg1", "E13"), ("seg2", "p4"))}
    out.append("- 乙、丙因为「拿着的那天没有价」卖掉的（天 × 名字，各起始日合起来去重）：" + "；".join(f"{pk} 乙 {v['yi']}、丙 {v['bing']}" for pk, v in sold.items())
               + "。这条规矩在这两段里" + ("一次也没用上" if not any(x for v in sold.values() for x in v.values()) else "用上了")
               + "（ETF 没有缺的交易日；池四里拿着的名字在两次挑之间没有断过价），只在造的数据上查过。")
    for pk in ("E10", "E13"):
        d = S["seg1"]["pools"][pk].get("darts")
        if d is None:
            out.append(f"- {pk} 的飞镖没算（没有 numpy）。")
            continue
        bad = [(name, d[k]) for k, name in (("schedule", "照日程表的飞镖"), ("lazy", "懒飞镖")) if "error" in d[k]]
        if bad:
            out.append(f"- {pk} 的" + "、".join(f"{name}（停在 {x['error_day']}）" for name, x in bad) + "算不了：`research_random_own_pool` 抽名字时要求当天的候选数多于"
                       f"「昨天拿的加今天已经放好的」，{pk} 在 IWM 有价之前只有 {S['seg1']['pools'][pk]['candidates']['first_day']} 只候选，五个位置一换就不够抽，它自己停下（原话：{'；'.join(x['error'] for _, x in bad)}）。"
                       "任务说直接用那个模块、不重写，所以这两格空着，没有改它的抽法、也没有挪起跑日去凑。")
    return out


def checks(rep: dict) -> list[str]:
    A, S = rep["data"]["etf"], rep["segments"]
    cal = A["calendar"]
    out = [f"- 雅虎日线 {len(A['etfs'])} 只，日历用 SPY 的交易日（{cal['first']} 到 {cal['last']}，{cal['days']} 天）。对标普指数（`research/pit-cache/gspc.json`）的交易日："
           f"指数有、SPY 没有的 {len(cal['not_in_spy'])} 天{'（' + '、'.join(cal['not_in_spy'][:8]) + '）' if cal['not_in_spy'] else ''}，"
           f"SPY 有、指数没有的 {len(cal['not_in_gspc'])} 天{'（' + '、'.join(cal['not_in_gspc'][:8]) + '）' if cal['not_in_gspc'] else ''}。",
           "- 每只的第一天 / 最后一天：" + "，".join(f"{s} {e['first']} / {e['last']}" for s, e in A["etfs"].items()) + "。"]
    miss = {s: e["missing_inside"] for s, e in A["etfs"].items() if e["missing_inside"]}
    off = {s: e["off_calendar"] for s, e in A["etfs"].items() if e["off_calendar"]}
    bad = {s: e["non_positive"] for s, e in A["etfs"].items() if e["non_positive"]}
    out.append("- 上市以后缺的交易日：" + ("没有" if not miss else "；".join(f"{s} {len(v)} 天（{'、'.join(v[:6])}{'…' if len(v) > 6 else ''}）" for s, v in miss.items()))
               + "。不在日历上的行：" + ("没有" if not off else "；".join(f"{s} {len(v)} 行" for s, v in off.items()))
               + "。非正的价：" + ("没有" if not bad else "；".join(f"{s} {len(v)} 行" for s, v in bad.items())) + "。")
    jumps = [(d, s, r) for s, e in A["etfs"].items() for d, r in e["jumps"]]
    inside = [x for x in jumps if S["seg1"]["run_from"] <= x[0] <= S["seg1"]["last"]]
    out.append(f"- 单日涨跌超过 {JUMP:.0%} 的（复权收盘对前一根，不删）：一共 {len(jumps)} 次，其中 {len(inside)} 次在起跑以后："
               + ("没有" if not jumps else "、".join(f"{s} {d} {sg(r)}" for d, s, r in sorted(jumps))) + "。")
    out += [f"- 「每 1 个交易日挑一次」和 `research_pit_pool.walk` 逐日一样：权重逐日相等，两种成交的收益逐日差都不到 {TIGHT:g}（E10、E13、池四都查，过不了就不出这一页）。",
            f"- 甲在池四上的收益 ÷ 波动、最深回撤、波动、总收益、年化、换手和实验 15 存的逐项对上（最大差 {rep['selfcheck']['gap_to_exp15']:g}，容差 {rep['selfcheck']['tolerance_exp15']:g}）。",
            f"- 这一页自己的记账（按权重算收益、换手、两种成交）套在甲、丁的权重上，和 `walk` 逐日差不到 {TIGHT:g}。",
            f"- 另一种写法（按名字、纯 Python、用整段历史、闸和份额自己算）重算甲、乙（起始 {SLOW['yi']}）、丙（起始 {SLOW['bing']}），三个池子上逐日差不到 {TIGHT:g}。",
            "- `--selftest`（造的数据）：不偷看（把某天以后的价全改掉、把一只的后半截删掉，那天以前的名字和权重不变）；非重新挑的日子名字只少不多、闸变的那天只有份额变；没价的当天卖掉、到下次重新挑之前空着；"
            "换手和成本手算对上；5 种 / 21 种起始日互不相同、合起来盖住每一天；判定函数的边界。"]
    return out


# ---- made-up data ----
def synth_etfs(n: int = 840, seed: int = 22) -> tuple[list[str], dict[str, list]]:
    """Thirteen made-up funds on a made-up calendar: a market that rises, falls and rises again (so the gate opens
    and shuts), XLU listed late, XLP ending early, XLB with three days missing in the middle."""
    rng = random.Random(seed)
    dates, d = [], date(1999, 1, 4)
    while len(dates) < n:
        if d.weekday() < 5:
            dates.append(d.isoformat())
        d += timedelta(days=1)
    market = []
    for i in range(n):
        up = i < 330 or 450 <= i < 640 or i >= 720
        market.append((0.0011 if up else -0.0022) + rng.gauss(0, 0.007))
    rows = {}
    for j, s in enumerate(E13):
        x, out = 40.0 + 7 * j, []
        beta = 1.0 if s == R.REGIME else 0.6 + 0.07 * j
        for i in range(n):
            own = 0.0 if s == R.REGIME else 0.0012 * (1 if (i // (70 + 11 * j)) % 2 == 0 else -1) + rng.gauss(0, 0.006)
            if (s == "XLP" and 430 <= i < 560) or (s == "XLB" and 380 <= i < 520):
                own += 0.004
            x *= 1 + beta * market[i] + own
            out.append((dates[i], round(x, 4), 1e6, round(x, 4)))
        rows[s] = out
    rows["XLU"] = rows["XLU"][150:]
    rows["XLP"] = rows["XLP"][:560]
    rows["XLB"] = rows["XLB"][:505] + rows["XLB"][508:]
    return dates, rows


def synth_segment(rows: dict[str, list] | None = None, dates: list[str] | None = None) -> dict:
    if rows is None:
        dates, rows = synth_etfs()
    ix = {d: i for i, d in enumerate(dates)}
    own = {s: P.make_series(len(dates), ix, rows[s]) for s in E13}
    return make_segment("seg1", blank_world(dates), {"E10": E10, "E13": E13}, own, start=262, first=dates[290], last=dates[-2], split=dates[560])


def _raises(fn) -> bool:
    try:
        fn()
    except (ValueError, RuntimeError):
        return True
    return False


def selftest() -> int:
    np = Q.numpy_or_none()
    fails = []

    def ok(name: str, cond: bool, note="") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + str(note) if note != '' and not cond else ''}")
        if not cond:
            fails.append(name)

    seg = synth_segment()
    dates, start, end = seg["dates"], seg["start"], seg["end"] + 1
    e10, e13 = seg["pools"]["E10"], seg["pools"]["E13"]
    days = range(start, end - 1)

    # 1. every == 1 is walk, on fixed pools and on pools that change by the day and by the month
    world, info = P.synth_world()
    mem = P.Pool(world, "members", own={R.REGIME: world.fixed[R.REGIME]})
    monthly = P.monthly_pools(world, 300, world.n - 1, size=6)
    mon = P.Pool(world, "monthly", own={R.REGIME: world.fixed[R.REGIME]}, monthly=monthly, top=4, etfs=[R.REGIME])
    gap, same_w = 0.0, True
    for pool, a, b in ((e10, start, end), (e13, start, end), (mem, 260, world.n), (mon, 300, world.n)):
        j = daily(pool, P.GEN5, a, b)
        one = spaced(pool, P.GEN5, a, b, 1)
        gap = max(gap, worst_gap(net(book(pool, a, one["weights"]), COST), j))
        same_w &= one["weights"] == j["weights"] and len(j["weights"]) == b - 1 - a
    ok("a. picking every day is research_pit_pool.walk day by day, both fills (fixed, by-the-day and monthly pools)", gap <= TIGHT and same_w, gap)
    plain = P.walk(e13, P.GEN5, R.REGIME, R.MAX_POS, start, end)
    rec, mine = O.recorded(e13, start, end, None), daily(e13, P.GEN5, start, end)
    ok("a. keeping the weights changes nothing, and the engine is put back", mine["same"] == plain["same"] and mine["late"] == plain["late"]
       and mine["weights"] == rec["weights"] and momentum.target_weights.__name__ == "target_weights")

    # 2. the days between picks
    runs = {(ln, o): spaced(e13, P.GEN5, start, end, k, o) for ln, k in EVERY.items() for o in range(k)}
    names_ok = shares_ok = flat_before = True
    flips = drops = 0
    for (ln, o), r in runs.items():
        picking = set(pick_days(start, end, EVERY[ln], o))
        m = 0
        for i, w in enumerate(r["weights"]):
            t = start + i
            prev = r["weights"][i - 1] if i else {}
            if t < start + o:
                flat_before &= w == {}
            if t in picking:
                m = len(w)
                continue
            gone = {s for s in prev if not P.has_price(e13.get(s), t)}
            names_ok &= set(w) == set(prev) - gone
            drops += len(gone)
            g = gross_on(e13, P.GEN5, R.REGIME, t)
            shares_ok &= all(x == min(g / m, R.MAX_POS) for x in w.values())
            if w and prev and next(iter(w.values())) != next(iter(prev.values())) and set(w) == set(prev):
                flips += 1
                shares_ok &= g != gross_on(e13, P.GEN5, R.REGIME, t - 1)
    ok("b. flat before the first pick; between picks the names only change when one has no price", flat_before and names_ok)
    ok("b. between picks every weight is min(gross x gate / m, cap); the share moves only on days the gate moves (seen)", shares_ok and flips > 0, flips)
    sold = {s for r in runs.values() for _, s in r["sold"]}
    ended = gap_name = True
    for (ln, o), r in runs.items():
        for t, s in r["sold"]:
            i = t - start
            nxt = min([x for x in pick_days(start, end, EVERY[ln], o) if x > t] or [end - 1])
            ended &= s in r["weights"][i - 1] and all(s not in r["weights"][u - start] for u in range(t, nxt))
            ended &= all(len(r["weights"][u - start]) < len(r["weights"][i - 1]) for u in range(t, nxt))
            gap_name &= not P.has_price(e13.get(s), t) and P.has_price(e13.get(s), t - 1)
    ok("c. a name with no price is sold that day and its slot stays empty until the next pick (a series that ends and a gap, both seen)",
       ended and gap_name and {"XLP", "XLB"} <= sold and drops == sum(len(r["sold"]) for r in runs.values()), sorted(sold))
    on_pick = all(w == {s: min(gross_on(e13, P.GEN5, R.REGIME, t) / len(w), R.MAX_POS) for s in w}
                  for (ln, o), r in runs.items() for t in pick_days(start, end, EVERY[ln], o) for w in [r["weights"][t - start]] if w)
    ok("c. on a picking day the engine's weights are the same expression", on_pick)

    # 3. nothing after the day is read
    t0 = 600
    rng = random.Random(3)
    d2, rows2 = synth_etfs()
    bent = {s: [(d, c, v, a) if d <= dates[t0] else (d, round(c * rng.uniform(0.5, 1.6), 4), v, round(a * rng.uniform(0.5, 1.6), 4)) for d, c, v, a in rs]
            for s, rs in rows2.items()}
    bent["XLE"] = [r for r in bent["XLE"] if r[0] <= dates[t0]]
    seg2 = synth_segment(bent, d2)
    cut_at = t0 - start + 1
    peek = True
    for key in ("E10", "E13"):
        p1, p2 = seg["pools"][key], seg2["pools"][key]
        peek &= daily(p1, P.GEN5, start, end)["weights"][:cut_at] == daily(p2, P.GEN5, start, end)["weights"][:cut_at]
        buf = {**P.GEN5, "rank_buffer": RANK_BUFFER}
        peek &= daily(p1, buf, start, end)["weights"][:cut_at] == daily(p2, buf, start, end)["weights"][:cut_at]
        for ln, k in EVERY.items():
            for o in (0, k // 2, k - 1):
                peek &= spaced(p1, P.GEN5, start, end, k, o)["weights"][:cut_at] == spaced(p2, P.GEN5, start, end, k, o)["weights"][:cut_at]
    changed = spaced(e13, P.GEN5, start, end, 5, 0)["weights"] != spaced(seg2["pools"]["E13"], P.GEN5, start, end, 5, 0)["weights"]
    ok("d. prices changed after a day (and one series cut off there) leave every name and weight up to that day as they were", peek and changed)

    # 4. offsets
    for ln, k in EVERY.items():
        sets = [set(pick_days(start, end, k, o)) for o in range(k)]
        apart = all(not (sets[a] & sets[b]) for a in range(k) for b in range(a + 1, k))
        differ = len({json.dumps(runs[(ln, o)]["weights"], sort_keys=True) for o in range(k)}) == k
        ok(f"e. the {k} offsets pick on different days, together on every day, and give {k} different runs",
           apart and set().union(*sets) == set(days) and all(min(s) == start + o for o, s in enumerate(sets)) and differ)
    ok("e. an offset outside 0 .. every - 1 is refused", _raises(lambda: pick_days(0, 50, 5, 5)) and _raises(lambda: pick_days(0, 50, 5, -1)))

    # 5. turnover and cost by hand
    A, B = e13.get("XLK"), e13.get("XLF")
    w3 = [{"XLK": 0.2, "XLF": 0.2}, {"XLK": 0.2}, {"XLK": 0.06}, {}]
    b = book(e13, 400, w3)
    r = lambda sr, t: sr.adj[t + 1] / sr.adj[t] - 1
    hand_turn = [0.4, 0.2, 0.14, 0.06]
    hand_same = [0.2 * r(A, 400) + 0.2 * r(B, 400) - 0.0005 * 0.4, 0.2 * r(A, 401) - 0.0005 * 0.2, 0.06 * r(A, 402) - 0.0005 * 0.14, -0.0005 * 0.06]
    hand_late = [0.0, 0.2 * r(A, 401) + 0.2 * r(B, 401) - 0.0005 * 0.4, 0.2 * r(A, 402) - 0.0005 * 0.2, 0.06 * r(A, 403) - 0.0005 * 0.14]
    n1, n3 = net(b, COST), net(b, COST3)
    ok("f. turnover, cost and both fills on four hand-made days", COST == 0.0005 and max(abs(x - y) for x, y in zip(b["turn"], hand_turn)) < 1e-15
       and max(abs(x - y) for x, y in zip(n1["same"] + n1["late"], hand_same + hand_late)) < 1e-15)
    ok("f. three times the cost takes twice the cost x turnover more, each fill on its own day",
       max(abs(n1["same"][i] - n3["same"][i] - 2 * COST * hand_turn[i]) for i in range(4)) < 1e-15
       and max(abs(n1["late"][i] - n3["late"][i] - 2 * COST * ([0.0] + hand_turn)[i]) for i in range(4)) < 1e-15)
    dead = book(e13, 558, [{"XLP": 0.2}, {"XLP": 0.2}, {"XLP": 0.2}])
    ok("f. a held name earns nothing once its series is over", dead["gs"][0] != 0.0 and dead["gs"][1] == 0.0 and dead["gs"][2] == 0.0 and e13.get("XLP").last == 559)

    # 6. the other way of writing it
    worst = 0.0
    for pool, a, b_ in ((e10, start, end), (e13, start, end), (mon, 300, world.n)):
        for ln, o in SLOW.items():
            k = 1 if ln == "jia" else EVERY[ln]
            main_way = net(book(pool, a, spaced(pool, P.GEN5, a, b_, k, o)["weights"]), COST)
            worst = max(worst, worst_gap(slow(pool, P.GEN5, a, b_, k, o), main_way))
    ok("g. by name in plain Python (whole histories, its own gate, weights and bookkeeping) the same numbers come out", worst <= TIGHT, worst)

    # 7. controls
    ctl = controls(e13, P.GEN5, start, end - 1, dates, seg["win"])
    spy = e13.get(R.REGIME).adj
    g = [gross_on(e13, P.GEN5, R.REGIME, t) for t in days]
    sched = O.spy_same_exposure({"weights": [{R.REGIME: x} for x in g], "start": start}, spy)
    i = next(i for i in range(1, len(g)) if g[i] != g[i - 1])
    by_hand = g[i] * (spy[start + i + 1] / spy[start + i] - 1) - COST * abs(g[i] - g[i - 1])
    g0, g1 = seg["win"]["all"]
    ok("h. SPY with the gate: 0.8 or 0.24 of SPY, the change of exposure paid; SPY held and SPY at 80% beside it",
       set(g) == {0.8, 0.8 * 0.3} and abs(sched["same"][i] - by_hand) < 1e-15
       and abs(ctl["spy_gate"]["windows"]["all"]["c1"]["same"]["total"] - R.compound(sched["same"][g0 - start: g1 - start])) < 1e-12
       and abs(ctl["spy_full"]["windows"]["all"]["c1"]["same"]["total"] - (spy[g1] / spy[g0] - 1)) < 1e-12
       and abs(ctl["spy_flat"]["windows"]["all"]["c1"]["same"]["vol"] - 0.8 * ctl["spy_full"]["windows"]["all"]["c1"]["same"]["vol"]) < 1e-12
       and 0 < ctl["gate_shut_share"] < 1)

    # 8. the reading
    J = {"same": {"ann": 0.10, "mdd": -0.20}, "late": {"ann": 0.09, "mdd": -0.22}}
    mk = lambda a1, d1, a2, d2_: {"same": {"ann": a1, "mdd": d1}, "late": {"ann": a2, "mdd": d2_}}
    ok("i. a way passes only when both fills are a point or more above jia and neither drawdown is three points or more deeper",
       passes(mk(0.1101, -0.2299, 0.1001, -0.2499), J)["ok"] and not passes(mk(0.1099, -0.20, 0.12, -0.20), J)["ok"]
       and not passes(mk(0.13, -0.20, 0.0999, -0.20), J)["ok"] and not passes(mk(0.13, -0.2301, 0.13, -0.20), J)["ok"]
       and not passes(mk(0.13, -0.20, 0.13, -0.2501), J)["ok"] and passes(mk(0.13, -0.10, 0.13, -0.10), J)["ok"])
    T, F = True, False
    tab = lambda yi, bing, ding: {"yi": dict(zip(("E10", "E13", "p4"), yi)), "bing": dict(zip(("E10", "E13", "p4"), bing)), "ding": dict(zip(("E10", "E13", "p4"), ding))}
    j1, j2, j3, j4 = judge(tab((T, T, T), (F, F, F), (F, F, F))), judge(tab((T, F, T), (F, F, F), (F, F, F))), judge(tab((T, F, F), (F, T, F), (F, F, F))), judge(tab((F, F, F), (T, T, F), (F, F, F)))
    ok("i. both stretches -> propose; one -> a lead; none -> not the problem; seg1 needs E10 and E13",
       j1["overall"] == PROPOSE and j1["propose"] == ["yi"] and j2["overall"] == LEAD and j2["lines"]["yi"]["seg1"] is False
       and j3["overall"] == NOT_IT and j4["overall"] == LEAD and j4["leads"] == ["bing"])
    sj = lambda a, s, d: {"ann": a, "sharpe": s, "mdd": d}
    C = {"same": sj(0.05, 0.50, -0.30), "late": sj(0.05, 0.50, -0.30)}
    ok("i. the side question: higher on return or on return / volatility in both fills -> plus; only five points shallower -> depth; else nothing",
       side({"same": sj(0.06, 0.4, -0.3), "late": sj(0.051, 0.4, -0.3)}, C)["reading"] == SIDE_PLUS
       and side({"same": sj(0.06, 0.4, -0.3), "late": sj(0.04, 0.6, -0.3)}, C)["reading"] == SIDE_NONE
       and side({"same": sj(0.04, 0.4, -0.249), "late": sj(0.04, 0.4, -0.24)}, C)["reading"] == SIDE_DEPTH
       and side({"same": sj(0.04, 0.4, -0.20), "late": sj(0.04, 0.4, -0.2501)}, C)["reading"] == SIDE_NONE
       and side({"same": sj(0.05, 0.5, -0.3), "late": sj(0.05, 0.5, -0.3)}, C)["reading"] == SIDE_NONE)

    # 9. the page on made-up data, end to end
    s1 = study(seg, np, 1, n_darts=60)
    lone = P.Pool(seg["world"], "fixed", E13, {s: e13.get(s) for s in E13})
    s2 = study({**seg, "key": "seg2", "pools": {"p4": lone}}, None, 1)
    x13, x4 = s1["pools"]["E13"]["lines"], s2["pools"]["p4"]["lines"]
    one_cell = cell({**spaced(e13, P.GEN5, start, end, 5, 3), "c1": net(book(e13, start, runs[("yi", 3)]["weights"]), COST), "turn": book(e13, start, runs[("yi", 3)]["weights"])["turn"]}, "c1", dates, g0, g1)
    ok("j. a stretch end to end: the same pool gives the same numbers twice; an offset's cell is where it should be; medians are medians",
       x13 == x4 and x13["yi"]["offsets"][3]["same"]["ann"] == one_cell["same"]["ann"]
       and x13["bing"]["windows"]["all"]["c1"]["same"]["ann"] == statistics.median(o["same"]["ann"] for o in x13["bing"]["offsets"])
       and x13["bing"]["windows"]["all"]["c1"]["late"]["mdd"] == statistics.median(o["late"]["mdd"] for o in x13["bing"]["offsets"])
       and x13["yi"]["windows"]["all"]["c1"]["best"]["same"]["ann"] == max(o["same"]["ann"] for o in x13["yi"]["offsets"])
       and s1["days"] == g1 - g0 and s1["first"] == dates[g0 + 1])
    ok("j. picking less often turns the book over less here, and three times the cost costs three times as much",
       x13["bing"]["windows"]["all"]["c1"]["turnover_year"] < x13["yi"]["windows"]["all"]["c1"]["turnover_year"] < x13["jia"]["windows"]["all"]["c1"]["turnover_year"]
       and abs(x13["jia"]["windows"]["all"]["c3"]["cost_year"] - 3 * x13["jia"]["windows"]["all"]["c1"]["cost_year"]) < 1e-15
       and x13["jia"]["windows"]["all"]["c3"]["same"]["ann"] < x13["jia"]["windows"]["all"]["c1"]["same"]["ann"])
    ok("j. the checks of a real run fire: a jia that is not experiment 15's is refused",
       _raises(lambda: against_exp15(s2["pools"]["p4"], {"pools": {"p4": {"gate": {sl: {v: {"jia": {m: 0.0 for m in ("sharpe", "mdd", "vol", "total")}} for v, _ in VERSIONS} for sl, _ in SLICES},
                                                                   "table": {sl: {"same": {"ann": 0.0}, "late": {"ann": 0.0}, "turnover_year": 0.0} for sl, _ in SLICES}}}})))
    if np is None:
        print(f"没有 numpy，飞镖那一段没查（用 {Q.NUMPY_PYTHON} 跑）")
    else:
        d = s1["pools"]["E13"]["darts"]
        ok("k. the darts are research_random_own_pool's: the rule in its table is jia",
           "error" in d["schedule"] or abs(d["schedule"]["windows"]["all"]["same"]["rule"]["ann"] - x13["jia"]["windows"]["all"]["c1"]["same"]["ann"]) < 1e-12)
    segs = {"seg1": s1, "seg2": s2}
    fake = R.rounded({"day": DAY, "cost": COST, "cost3": COST3, "segments": segs, "verdict": verdict(segs),
                      "darts_copied": {"file": "x", "schedule": {v: {"darts": {"ann": {"0.5": 0.1}, "sharpe": {"0.05": 0.1, "0.5": 0.2, "0.95": 0.3}}, "ahead": {"sharpe": 0.5}} for v, _ in VERSIONS},
                                       "lazy": {"darts": {"ann": {"0.5": 0.1}, "sharpe": {"0.5": 0.2}}, "ahead": {v: {"sharpe": 0.5} for v, _ in VERSIONS}}},
                      "data": {"etf": data_audit(synth_etfs()[1], {s: s for s in E13}, dates, {s: e13.get(s) for s in E13}, dates[:-3] + ["1999-01-01"]), "etf_cache": {"files": 0}},
                      "selfcheck": {"gap_to_exp15": 0.0, "tolerance_exp15": P.TOL}})
    A = fake["data"]["etf"]
    ok("l. the data checks see what is wrong with the made-up files: a late start, an early end, three missing days, a calendar that differs",
       A["etfs"]["XLU"]["first"] == dates[150] and A["etfs"]["XLP"]["last"] == dates[559] and A["etfs"]["XLB"]["missing_inside"] == dates[505:508]
       and A["calendar"]["not_in_gspc"] == dates[-3:] and A["calendar"]["not_in_spy"] == [] and A["etfs"]["XLU"]["first_candidate"] == dates[150 + P.MIN_PRIOR]
       and A["etfs"]["SPY"]["bars_200"] == dates[199])
    md = report(fake)
    ok("l. the page is written from the numbers and says what the reading says", f"**{fake['verdict']['overall']}**" in md and fake["verdict"]["side"]["reading"] in md and md.count("\n| ") > 60)
    text = NOTES.read_text() if NOTES.exists() else ""
    ok("m. the method and the reading are the ones in notes/experiments.md", METHOD in text and READING in text)
    print("selftest " + ("ok" if not fails else f"{len(fails)} FAILED"))
    return 1 if fails else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    np = Q.numpy_or_none()
    if np is None and os.path.exists(Q.NUMPY_PYTHON) and os.path.realpath(sys.executable) != os.path.realpath(Q.NUMPY_PYTHON):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(x for x in (str(R.ROOT), os.environ.get("PYTHONPATH")) if x)}
        os.execve(Q.NUMPY_PYTHON, [Q.NUMPY_PYTHON, "-m", "hero.research_fewer_switches", *args], env)
    if "--selftest" in args:
        return selftest()
    if np is None:
        raise SystemExit(f"飞镖那一节要 numpy；这台机器上 {Q.NUMPY_PYTHON} 有")
    procs = int(args[args.index("--procs") + 1]) if "--procs" in args else min(4, os.cpu_count() or 1)
    t0 = time.monotonic()
    rep, text, md = compute(np, procs)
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
    for ln in NEW:
        print(f"{LINE_NAME[ln]}：段①{yes(V['lines'][ln]['seg1'])}、段②{yes(V['lines'][ln]['seg2'])} -> {V['lines'][ln]['reading']}")
    print(f"主问 -> {V['overall']}；副问 -> {V['side']['reading']}")
    print(f"wrote {PATH.relative_to(R.ROOT)} and {md_path.relative_to(R.ROOT)}（{took:.0f} 秒，{procs} 个进程）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
