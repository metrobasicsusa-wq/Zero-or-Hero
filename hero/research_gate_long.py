"""The main account's gate (SPY closes at or below its 200-day average -> total exposure x 0.3), put on the S&P 500
index itself since 1950: at the same volatility, does it keep the drawdowns shallower?
(daily experiment 16, 12-20 evening; notes/experiments.md, 待做 27 的 A)

One series only: the S&P 500 index's daily close (Yahoo ^GSPC, hero.scout.fetch from 1948-01-01 so the 200-day
average has its look-back by 1950). Only the close is used; the index carries no dividends. No stock picking.

  below[t]  close[t] <= the simple average of the 200 closes up to and including day t: the engine's own test,
            `not momentum.is_bullish(closes[t - 199: t + 1])` (strictly above the average is "above the line").
  e[t]      the exposure decided at close t: momentum.BEAR_EXPOSURE_SCALE (0.3) when below[t], else 1.0.
  jia       the gate, one day late: e[t] earns close t + 1 -> close t + 2. By the day a return is realized on,
            jia[j] = e[j - 2] x r[j] - COST x |e[j - 2] - e[j - 3]|          (r[j] = close[j] / close[j - 1] - 1)
            so the cost of a change is charged on the first day the new exposure earns. COST = backtest.COST (0.05%
            per unit of change). Cash earns nothing.
  same      the same exposures on the close they are decided at, description only:
            same[j] = e[j - 1] x r[j] - COST x |e[j - 1] - e[j - 2]|
  ji        no timing, same volatility: k x r[j], k = sd(jia) / sd(r) over exactly the days of that slice (sample
            standard deviations; one k per slice and per version). No cost. k is computed after the fact from the
            whole slice: a yardstick, not a rule one could have followed.

Eight slices by the date a return is realized on: 1950-01-01 .. 1959-12-31, ..., 2010s, 2020-01-01 .. the last
close. Each slice starts its own equity at 1 and has its own deepest drawdown (hero.indicators.max_drawdown on
[1, 1 x (1 + r1), ...]), total, annualized (252 days a year), Sharpe (hero.indicators.sharpe) and annual volatility.
A whole row (1950 on) gets its own k.

The reading was fixed in notes/experiments.md before any number (READING below, copied word for word; the run
refuses to write if the file no longer has it) and is applied mechanically on unrounded numbers: a slice counts when
jia's deepest drawdown minus ji's is >= +0.05 (drawdowns are negative, so this is jia shallower by 5 points or more;
no float slack on the gate's side). Only the one-day-late version is judged.

Reported only, no line: slices where jia's total beats ji's (both versions); how many round trips the gate made
(a close below the line after one above it, then a close above it again), the buy-back price against the sell price
under the late fill (close t + 1 of each crossing day), by decade of the sell; the share of closes below the line;
1,000 cyclic shifts of jia's exposure path (whole, late; fixed seed; the shifted path's costs counted cyclically so
the days below and the number of changes stay the same) and where the real drawdown and total rank among them; a
version where the cash part (1 - exposure, and 1 - k for ji) earns Yahoo's ^IRX (13-week bill yield, percent a year)
/ 100 / 252 a day, the latest value on or before that day, 0 before the first one (k stays the no-interest one).

Data are fetched once and cached raw in research/pit-cache/ (git-ignored): gspc.json, irx.json. A later run reads
the cache; it fetches only what is missing. A failed ^IRX fetch is cached as a failure and reported, not retried
from another source. Record only: no orders, no config, no trading code changed.

Run: python3 -m hero.research_gate_long             recompute, write research/2026-12-21-gate-long.{json,md}
     python3 -m hero.research_gate_long --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_gate_long --selftest  checks on made-up prices, then the checks on the cached data
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
import random
import statistics
import sys
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from hero import backtest
from hero.indicators import max_drawdown, sharpe
from hero.strategies import momentum

ROOT = Path(__file__).resolve().parent.parent
DAY, NAME = "2026-12-21", "gate-long"           # the page's date is fixed, so a rerun writes the same bytes
PATH = ROOT / "research" / f"{DAY}-{NAME}.json"
NOTES = ROOT / "notes" / "experiments.md"
CACHE = ROOT / "research" / "pit-cache"
ET = ZoneInfo("America/New_York")

SYMBOL, IRX = "^GSPC", "^IRX"
SINCE = "1948-01-01"
SMA = momentum.REGIME_SMA                       # 200
SCALE = momentum.BEAR_EXPOSURE_SCALE            # 0.3
COST = backtest.COST                            # 0.0005 per unit of exposure changed
LINE = 0.05                                     # jia's deepest drawdown minus ji's, >= this counts
KEEP_AT, SWAP_BELOW = 5, 3                      # >= 5 slices: insurance; < 3: swap; 3-4: cannot tell
START = "1950-01-01"
SLICES = [(f"{y}s", f"{y}-01-01", f"{y + 9}-12-31") for y in range(1950, 2020, 10)] + [("2020s", "2020-01-01", "9999-12-31")]
SLICE_NAME = {k: f"{k[:4]} 年代" for k, _, _ in SLICES} | {"all": "全段"}
SHIFTS, SEED = 1000, 20261220
SHORT_TRIP = 5                                  # a round trip of <= 5 closes below the line, description only
VERSIONS = (("late", "晚一天成交"), ("same", "当天收盘成交"))
KEEP, CANT_TELL, SWAP = "闸是保险，值它的价", "分不出来", "提出把闸换成同样波动的固定仓位"
CHECK_FROM = "2018-01-02"                       # research_regime_gate.below_line on the same closes, from here
CHECK_YEAR = "2026"
TOL = 2e-6

# notes/experiments.md, the 12-20 evening row (每日实验 16), "事先写的读法" column, verbatim (the checks compare it with the file)
READING = ('照待做 27 在 12-18 写死的，一个字不改：**八段里甲的最深回撤比己浅 5 个点以上的 ≥5 段 →「闸是保险，值它的价」，留着，以后不再拿 2018–2026 的收益差来'
           '回判；<3 段 → 提出把闸换成同样波动的固定仓位，照 12-08 主账户试验的规矩试（一次只试一样、并排记原规则、最长 60 个交易日、落后 $2,000 就停），试之前告诉用户'
           '；3–4 段 → 记「分不出来」，不动。**开跑前补清楚的两处（取对闸不利的那边）：「浅 5 个点以上」= 甲的最深回撤减己的 ≥ +5.0 个百分点，差 4.99 不算；判定只看'
           '晚一天成交的那一版，当天收盘成交的并排报、不进线。只报、不设线的（都是 12-18、12-19 写进待做 27 的）：八段里甲累计高于己的段数；闸一共来回多少次、每次的代价（这一行'
           '我 12-19 晚已经数过，照实记了）；把甲的仓位序列整体挪到随机起点 1,000 次（在线下几天、换了几次档都不变），甲真实的最深回撤和累计各排在第几；现金计息的版本——FRED'
           ' 的国库券利率今晚试了取不到（403），改试 Yahoo 的 13 周国库券收益率 `^IRX`（1960 年起），取得到就并排报一版（甲、己的现金部分都计息，没有数据的年份按 0'
           '），取不到就写取不到。另报全段（1950 至今）一行、每段甲在线下的天数占比。不许看了结果再改。提醒照旧：指数不含分红；0.3 是我们现在的数，不另搜；1950 年代的日线可能有缺'
           '；八段只是八个数。')


# ---- data ----
def load(sym: str, name: str, fetch=None) -> dict:
    """The cached raw rows, or one fetch (hero.scout.fetch) written to the cache. A failed fetch is cached as
    {"error": ...} so it is not tried again."""
    path = CACHE / f"{name}.json"
    if path.exists():
        return json.loads(path.read_text())
    if fetch is None:
        from hero.scout import fetch
    now = datetime.now(ET).isoformat(timespec="seconds")
    try:
        rows = [list(r) for r in fetch(sym, SINCE)]
        obj = {"symbol": sym, "since": SINCE, "fetched_at": now, "rows": rows}
    except Exception as e:                        # noqa: BLE001 -- any failure is "could not get it"
        obj = {"symbol": sym, "since": SINCE, "fetched_at": now, "error": f"{type(e).__name__}: {e}"[:300]}
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))
    return obj


def usable(obj: dict) -> list[list]:
    """Rows in date order, a bar dated the fetch day dropped if fetched before 16:30 ET (it may be intraday)."""
    when = datetime.fromisoformat(obj["fetched_at"])
    cut = when.date().isoformat()
    rows = sorted(obj["rows"], key=lambda r: r[0])
    if (when.hour, when.minute) < (16, 30):
        rows = [r for r in rows if r[0] < cut]
    return rows


def rows_sha(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj["rows"]).encode()).hexdigest()


def quality(dates: list[str], closes: list[float]) -> dict:
    """What a reader should know about the series: rows a year, weekend rows, long gaps, repeated closes."""
    years: dict[str, int] = {}
    for d in dates:
        years[d[:4]] = years.get(d[:4], 0) + 1
    full = {y: n for y, n in years.items() if dates[0][:4] < y < dates[-1][:4]}
    lo = min(full, key=lambda y: (full[y], y))
    hi = max(full, key=lambda y: (full[y], y))
    ds = [date.fromisoformat(d) for d in dates]
    gaps = sorted(((ds[i] - ds[i - 1]).days, dates[i - 1], dates[i]) for i in range(1, len(ds)))[::-1][:6]
    flat: dict[str, int] = {}
    for i in range(1, len(closes)):
        if closes[i] == closes[i - 1]:
            k = dates[i][:3] + "0s"
            flat[k] = flat.get(k, 0) + 1
    return {"rows": len(dates), "first": dates[0], "last": dates[-1],
            "dupes": len(dates) - len(set(dates)), "sorted": dates == sorted(dates),
            "weekend_rows": [d for d, x in zip(dates, ds) if x.weekday() >= 5][:10],
            "weekend_count": sum(x.weekday() >= 5 for x in ds),
            "rows_per_year": years, "fewest_year": [lo, full[lo]], "most_year": [hi, full[hi]],
            "longest_gaps": [[g, a, b] for g, a, b in gaps],
            "unchanged_closes": dict(sorted(flat.items())),
            "nonpositive": sum(c <= 0 for c in closes)}


# ---- the gate ----
def below_line(closes: list[float]) -> list[bool | None]:
    """below[t] reads closes[: t + 1] only; None before there are SMA closes."""
    return [None if t < SMA - 1 else not momentum.is_bullish(closes[t - SMA + 1: t + 1]) for t in range(len(closes))]


def exposure(below: list[bool | None]) -> list[float | None]:
    return [None if b is None else (SCALE if b else 1.0) for b in below]


def daily(closes: list[float], e: list[float | None], lag: int) -> list[float | None]:
    """lag 2 = one day late (jia), lag 1 = on the close it is decided at. out[j] is realized on day j."""
    out: list[float | None] = [None] * len(closes)
    for j in range(lag + 1, len(closes)):
        a, b = e[j - lag], e[j - lag - 1]
        if a is None or b is None:
            continue
        out[j] = a * (closes[j] / closes[j - 1] - 1) - COST * abs(a - b)
    return out


def index_returns(closes: list[float]) -> list[float | None]:
    return [None] + [closes[j] / closes[j - 1] - 1 for j in range(1, len(closes))]


def sd(xs: list[float]) -> float:
    """Sample standard deviation, the one hero.indicators.sharpe divides by."""
    mu = sum(xs) / len(xs)
    return math.sqrt(sum((x - mu) ** 2 for x in xs) / (len(xs) - 1))


def line(rets: list[float]) -> dict:
    eq = [1.0]
    for r in rets:
        eq.append(eq[-1] * (1 + r))
    return {"days": len(rets), "total": eq[-1] - 1, "ann": eq[-1] ** (252 / len(rets)) - 1 if eq[-1] > 0 else -1.0,
            "sharpe": sharpe(rets), "mdd": max_drawdown(eq), "vol": sd(rets) * math.sqrt(252)}


def passes(diff: float) -> bool:
    """jia's deepest drawdown minus ji's, unrounded; 0.0499 does not count, no slack on the gate's side."""
    return diff >= LINE


def verdict(n: int) -> str:
    return KEEP if n >= KEEP_AT else (SWAP if n < SWAP_BELOW else CANT_TELL)


def windows(dates: list[str], first_j: int) -> dict[str, tuple[int, int]]:
    """Each slice as [j0, j1): the days a return is realized on; day j needs e[j - 3], so j >= first_j."""
    out = {}
    for key, lo, hi in SLICES + [("all", START, "9999-12-31")]:
        j0 = bisect.bisect_left(dates, lo)
        j1 = bisect.bisect_right(dates, hi)
        if j0 < first_j:
            raise ValueError(f"{key}: the 200-day average has no look-back for {dates[j0]}")
        out[key] = (j0, j1)
    return out


def cell(jia: list[float], idx: list[float], extra: tuple[list[float], list[float]] | None = None) -> dict:
    """One slice of one version: k, the three lines (jia, ji, the index itself), the reading's difference."""
    k = sd(jia) / sd(idx)
    ji = [k * x for x in idx]
    out = {"k": k, "jia": line(jia), "ji": line(ji), "index": line(idx), "sd_gap": abs(sd(ji) - sd(jia))}
    out["diff"] = out["jia"]["mdd"] - out["ji"]["mdd"]
    out["pass"] = passes(out["diff"])
    out["higher"] = out["jia"]["total"] > out["ji"]["total"]
    return out


# ---- reported only ----
def round_trips(dates: list[str], closes: list[float], below: list[bool | None]) -> dict:
    """A trip: the first close below the line after one above it (t), then the first close above it again (u).
    Late fill: sold at close t + 1, bought back at close u + 1. Counted when the sell falls on or after START;
    a trip still open at the end, or whose buy-back has no next close yet, is reported apart."""
    trips, early, open_ = [], 0, None
    t = None
    for i in range(SMA, len(closes)):
        if below[i] and not below[i - 1]:
            t = i
        elif t is not None and not below[i] and below[i - 1]:
            u = i
            if u + 1 >= len(closes):
                open_ = {"down": dates[t], "up": dates[u], "note": "buy-back close not in the data yet"}
            elif dates[t + 1] < START:
                early += 1
            else:
                trips.append({"down": dates[t], "sell_day": dates[t + 1], "up": dates[u], "buy_day": dates[u + 1],
                              "closes_below": u - t, "change": closes[u + 1] / closes[t + 1] - 1})
            t = None
    if t is not None and open_ is None:
        open_ = {"down": dates[t], "sell_day": dates[t + 1] if t + 1 < len(dates) else None,
                 "since_sell": closes[-1] / closes[t + 1] - 1 if t + 1 < len(closes) else None}
    ch = [x["change"] for x in trips]

    def summary(xs: list[dict]) -> dict:
        c = [x["change"] for x in xs]
        up = [v for v in c if v > 0]
        return {"n": len(xs), "higher": sum(v > 0 for v in c), "lower": sum(v < 0 for v in c),
                "median": statistics.median(c) if c else None, "mean": statistics.mean(c) if c else None,
                "median_of_higher": statistics.median(up) if up else None}

    by = {}
    for key, lo, hi in SLICES:
        by[key] = summary([x for x in trips if lo <= x["sell_day"] <= hi])
    short = [x for x in trips if x["closes_below"] <= SHORT_TRIP]
    worst = sorted(trips, key=lambda x: (-x["change"], x["sell_day"]))[:5]
    best = sorted(trips, key=lambda x: (x["change"], x["sell_day"]))[:5]
    return {"all": summary(trips), "by_decade": by, "short": summary(short), "early_excluded": early, "open": open_,
            "median_closes_below": statistics.median([x["closes_below"] for x in trips]) if trips else None,
            "dearest": worst, "cheapest": best, "list_changes_sha": hashlib.sha256(json.dumps(ch).encode()).hexdigest()[:16]}


def crossings(dates: list[str], closes: list[float], below: list[bool | None], year: str) -> list[dict]:
    out = []
    for i in range(SMA, len(closes)):
        if dates[i][:4] == year and below[i] != below[i - 1]:
            out.append({"day": dates[i], "to": "下" if below[i] else "上", "close": closes[i],
                        "sma": sum(closes[i - SMA + 1: i + 1]) / SMA})
    return out


def shifted(pos: list[float], r: list[float], s: int) -> tuple[float, float]:
    """(total, deepest drawdown) of the exposure path rotated right by s days (pos[-s:] + pos[:-s]) on the same
    returns; the cost of day i is COST x |p[i] - p[i - 1]| with p[-1] the path's last day (cyclic), so every
    rotation has the same days below and the same number of changes."""
    n = len(pos)
    p = pos[n - s:] + pos[: n - s] if s else list(pos)
    eq, peak, mdd, prev = 1.0, 1.0, 0.0, p[-1]
    for x, ri in zip(p, r):
        eq *= 1 + x * ri - COST * abs(x - prev)
        prev = x
        if eq > peak:
            peak = eq
        elif eq / peak - 1 < mdd:
            mdd = eq / peak - 1
    return eq - 1, mdd


def cyclic_changes(p: list[float]) -> int:
    return sum(p[i] != p[i - 1] for i in range(len(p)))


def shift_test(pos: list[float], r: list[float], real_total: float, real_mdd: float) -> dict:
    rng = random.Random(SEED)
    n = len(pos)
    ss = [rng.randrange(1, n) for _ in range(SHIFTS)]
    got = [shifted(pos, r, s) for s in ss]
    tot, dd = [g[0] for g in got], [g[1] for g in got]
    zero = shifted(pos, r, 0)

    def q(xs: list[float], f: float) -> float:
        ys = sorted(xs)
        return ys[min(len(ys) - 1, int(f * len(ys)))]

    return {"n": SHIFTS, "seed": SEED, "days": n, "below_days": sum(x == SCALE for x in pos),
            "changes_cyclic": cyclic_changes(pos),
            "real_total": real_total, "real_mdd": real_mdd,
            "zero_shift_total": zero[0], "zero_shift_mdd": zero[1],
            "mdd_better_than": sum(d < real_mdd for d in dd), "mdd_ties": sum(d == real_mdd for d in dd),
            "total_better_than": sum(t < real_total for t in tot),
            "mdd_q": {"p05": q(dd, 0.05), "median": statistics.median(dd), "p95": q(dd, 0.95)},
            "total_q": {"p05": q(tot, 0.05), "median": statistics.median(tot), "p95": q(tot, 0.95)},
            "shifts_sha": hashlib.sha256(json.dumps(ss).encode()).hexdigest()[:16]}


def rate_path(dates: list[str], irx_rows: list[list]) -> list[float]:
    """The latest ^IRX close on or before each day (percent a year), 0 before the first one."""
    ds = [r[0] for r in irx_rows]
    vs = [r[1] for r in irx_rows]
    out = []
    for d in dates:
        i = bisect.bisect_right(ds, d) - 1
        out.append(vs[i] if i >= 0 else 0.0)
    return out


# ---- the whole page ----
def build(dates: list[str], closes: list[float], irx: dict | None, check_against_engine: bool = True) -> dict:
    below = below_line(closes)
    e = exposure(below)
    r = index_returns(closes)
    ser = {"late": daily(closes, e, 2), "same": daily(closes, e, 1)}
    first_j = SMA - 1 + 3
    win = windows(dates, first_j)
    for j in range(win["all"][0], len(dates)):
        if ser["late"][j] is None or ser["same"][j] is None:
            raise RuntimeError(f"no return on {dates[j]}")
    keys = [k for k, _, _ in SLICES]
    if any(win[a][1] != win[b][0] for a, b in zip(keys, keys[1:])) or win[keys[0]][0] != win["all"][0] \
            or not (win[keys[-1]][1] == win["all"][1] == len(dates)) or any(win[k][0] >= win[k][1] for k in keys):
        raise RuntimeError("the slices do not tile the whole")

    table: dict = {v: {} for v, _ in VERSIONS}
    for v, _ in VERSIONS:
        for k, (j0, j1) in win.items():
            table[v][k] = cell(ser[v][j0:j1], r[j0:j1])
            if table[v][k]["sd_gap"] > 1e-12:
                raise RuntimeError(f"{v}/{k}: ji's volatility is not jia's")
    share = {}
    for k, (j0, j1) in win.items():
        bs = [below[t] for t in range(j0, j1)]
        share[k] = {"closes": len(bs), "below": sum(bs), "share": sum(bs) / len(bs),
                    "avg_exposure_late": sum(e[j - 2] for j in range(j0, j1)) / (j1 - j0)}

    n_pass = sum(table["late"][k]["pass"] for k in keys)
    rep_verdict = {"slices_passed": n_pass, "verdict": verdict(n_pass),
                   "passed": [k for k in keys if table["late"][k]["pass"]],
                   "diff": {k: table["late"][k]["diff"] for k in keys},
                   "to_line": {k: table["late"][k]["diff"] - LINE for k in keys},
                   "same_passed": sum(table["same"][k]["pass"] for k in keys),
                   "higher_late": sum(table["late"][k]["higher"] for k in keys),
                   "higher_same": sum(table["same"][k]["higher"] for k in keys)}

    j0, j1 = win["all"]
    pos = [e[j - 2] for j in range(j0, j1)]
    switches = sum(pos[i] != pos[i - 1] for i in range(1, len(pos))) + (pos[0] != e[j0 - 3])
    shifts = shift_test(pos, r[j0:j1], table["late"]["all"]["jia"]["total"], table["late"]["all"]["jia"]["mdd"])
    trips = round_trips(dates, closes, below)

    cash: dict = {"got": False}
    if irx and irx.get("rows"):
        rows = usable(irx)
        rate = rate_path(dates, rows)
        cash = {"got": True, "rows": len(rows), "first": rows[0][0], "last": rows[-1][0], "sha256": rows_sha(irx),
                "fetched_at": irx["fetched_at"], "table": {}}
        for k, (a, b) in win.items():
            k_late = table["late"][k]["k"]
            jia = [ser["late"][j] + (1 - e[j - 2]) * rate[j] / 100 / 252 for j in range(a, b)]
            ji = [k_late * r[j] + (1 - k_late) * rate[j] / 100 / 252 for j in range(a, b)]
            lj, li = line(jia), line(ji)
            cash["table"][k] = {"k": k_late, "jia": lj, "ji": li, "diff": lj["mdd"] - li["mdd"],
                                "pass": passes(lj["mdd"] - li["mdd"]), "higher": lj["total"] > li["total"],
                                "rate_days": sum(rate[j] != 0 for j in range(a, b)), "days": b - a}
        cash["passed"] = sum(cash["table"][k]["pass"] for k in keys)
        cash["higher"] = sum(cash["table"][k]["higher"] for k in keys)
    elif irx:
        cash = {"got": False, "error": irx.get("error"), "fetched_at": irx.get("fetched_at")}

    check: dict = {"reading_in_notes": READING in NOTES.read_text() if NOTES.exists() else None}
    if check["reading_in_notes"] is False:
        raise RuntimeError("READING is no longer the text in notes/experiments.md")
    if check_against_engine:
        from hero import research_regime_gate as G
        theirs = G.below_line(closes)
        f = bisect.bisect_left(dates, CHECK_FROM)
        bad = [dates[t] for t in range(f, len(dates)) if theirs[t] != below[t]]
        check["regime_gate_below_line"] = {"from": dates[f], "days": len(dates) - f, "mismatches": bad[:10]}
        if bad:
            raise RuntimeError(f"research_regime_gate.below_line differs on {bad[:3]}")
    check["first_decision_day_used"] = dates[j0 - 3]
    check["first_return_day"] = dates[j0]
    check["sd_gap_max"] = max(table[v][k]["sd_gap"] for v, _ in VERSIONS for k in win)
    check["late_formula"] = all(
        abs((ser["late"][j] + COST * abs(e[j - 2] - e[j - 3])) - (e[j - 2] * r[j])) < 1e-15 for j in range(j0, j1))

    return {"day": DAY, "reading": READING,
            "params": {"symbol": SYMBOL, "since": SINCE, "sma": SMA, "scale": SCALE, "cost": COST, "line": LINE,
                       "keep_at": KEEP_AT, "swap_below": SWAP_BELOW, "start": START,
                       "slices": {k: {"first": dates[a], "last": dates[b - 1], "days": b - a} for k, (a, b) in win.items()}},
            "table": table, "below_share": share, "verdict": rep_verdict,
            "switches": switches, "trips": trips, "shifts": shifts, "cash": cash,
            "crossings": crossings(dates, closes, below, CHECK_YEAR), "selfcheck": check}


def rounded(x, nd: int = 6):
    if isinstance(x, float):
        return round(x, nd)
    if isinstance(x, dict):
        return {k: rounded(v, nd) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [rounded(v, nd) for v in x]
    return x


# ---- report ----
def pct(x, d: int = 1) -> str:
    return "—" if x is None else f"{x * 100:+.{d}f}%"


def pts(x, d: int = 1) -> str:
    return "—" if x is None else f"{x * 100:+.{d}f} 点"


def share_(x, d: int = 0) -> str:
    return f"{x * 100:.{d}f}%"


def report(rep: dict) -> str:
    T, V, P, D, S, C, TR = rep["table"], rep["verdict"], rep["params"], rep["data"], rep["shifts"], rep["cash"], rep["trips"]
    keys = [k for k, _, _ in SLICES]
    SL = P["slices"]
    lt = T["late"]
    far = "、".join(f"{SLICE_NAME[k]} {pts(lt[k]['diff'], 2)}（{'过' if lt[k]['pass'] else '没过'}）" for k in keys)
    n = V["slices_passed"]
    if n >= KEEP_AT:
        dist = f"比「≥{KEEP_AT} 段」多 {n - KEEP_AT} 段"
    elif n < SWAP_BELOW:
        dist = f"离「3–4 段 分不出来」还差 {SWAP_BELOW - n} 段，离「≥{KEEP_AT} 段」差 {KEEP_AT - n} 段"
    else:
        dist = f"离「≥{KEEP_AT} 段」差 {KEEP_AT - n} 段；再少 {n - SWAP_BELOW + 1} 段就落到「<{SWAP_BELOW} 段」"
    near = sorted(keys, key=lambda k: abs(lt[k]["diff"] - LINE))[:2]
    L = [f"# 那道闸放到 1950 年以来的标普 500 指数上：同样波动下护不护得住回撤（每日实验 16，{DAY}）", "",
         "验证档的研究，今晚只算数、只记录：不下单、不改 `config/`、不改任何交易代码。只拿指数本身，不选股。", "",
         "## 结论（按事先写的读法，机械地判）", "",
         f"- **{n} 段过线 → 「{V['verdict']}」。**判定只看晚一天成交的那一版：八段里甲（闸）的最深回撤比己（同样波动的固定仓位）浅 5 个点以上（甲减己 ≥ +5.00 个百分点）的段数，"
         f"≥{KEEP_AT} 段是「{KEEP}」、<{SWAP_BELOW} 段是「{SWAP}」、3–4 段是「{CANT_TELL}」。{dist}。",
         f"- 每段甲的最深回撤减己的（正 = 甲浅）：{far}。离 +5 点那条线最近的两段：" +
         "、".join(f"{SLICE_NAME[k]}（差线 {pts(lt[k]['diff'] - LINE, 2)}）" for k in near) + "。",
         f"- 只报、不进线：当天收盘成交那一版有 {V['same_passed']} 段过 5 个点；甲的累计高于己的，晚一天版 {V['higher_late']} 段、当天收盘版 {V['higher_same']} 段。"
         f"全段（{SL['all']['first']} 到 {SL['all']['last']}，另算一个 k = {lt['all']['k']:.3f}）：甲最深回撤 {pct(lt['all']['jia']['mdd'])}、己 {pct(lt['all']['ji']['mdd'])}，"
         f"累计 {pct(lt['all']['jia']['total'], 0)} 对 {pct(lt['all']['ji']['total'], 0)}，年化 {pct(lt['all']['jia']['ann'], 2)} 对 {pct(lt['all']['ji']['ann'], 2)}。",
         f"- 提醒：指数不含分红、现金不计息——这两件事对闸有利还是不利，要看甲平均仓位和 k 谁大（本页 {sum(rep['below_share'][k]['avg_exposure_late'] > lt[k]['k'] for k in keys)} 段甲平均仓位比 k 高：这些段不含分红对闸不利、不计息对闸有利，见「不足」）；"
         "己是事后用整段波动算的尺子；0.3 和 200 是我们现在的数，没搜别的；八段只是八个数。", "",
         "## 读法（`notes/experiments.md` 12-20 晚那一行「事先写的读法」，原样）", "", "> " + rep["reading"], "",
         "## 做法", "",
         f"- 数据：标普 500 指数日收盘（Yahoo `{P['symbol']}`，`hero/scout.py` 的 `fetch`，从 {P['since']} 取，只用收盘；指数不含分红），取一次、原样缓存在 `research/pit-cache/gspc.json`（不进仓库）。"
         f"共 {D['rows']:,} 行，{D['first']} 到 {D['last']}；行的 sha256 `{D['sha256'][:16]}…`（全文在 json），取的时间 {D['fetched_at']}（美东）。",
         f"- 200 日均线：到第 t 天为止（含第 t 天）{P['sma']} 个收盘的简单平均，直接调 `momentum.is_bullish`（收盘 > 均线算线上，等于或小于算线下）。第一个用到的判定日 {rep['selfcheck']['first_decision_day_used']}，第一个收益日 {rep['selfcheck']['first_return_day']}。",
         f"- **甲（闸，晚一天成交）**：第 t 天收盘在线下仓位 {P['scale']}、否则 1.0；第 t 天定的仓位吃第 t+1 天收盘到第 t+2 天收盘。换仓扣 {P['cost']:.2%} × 仓位变动，记在新仓位开始吃收益的那一天（第 t+2 天）。现金不计息。",
         "- **当天收盘成交**（只报）：同一串仓位，第 t 天定的吃第 t 天收盘到第 t+1 天收盘，成本记在第 t+1 天。",
         "- **己（同样波动的固定仓位）**：指数逐日涨跌 × 常数 k，k = 甲在那一段的逐日收益的样本标准差 ÷ 指数在那一段的逐日涨跌的样本标准差；每段、每版各算一个 k，全段一行另算。不扣成本。",
         "- 分段按收益落在哪一天：1950-01-01 到 1959-12-31、……、2010 年代、2020-01-01 到最后一个收盘。每段各自从 1 起算净值，各自算最深回撤（`hero.indicators.max_drawdown`，净值序列从 1 开始）、累计、年化（一年按 252 天）、夏普（`hero.indicators.sharpe`）、年波动。"
         "每段第一天的仓位接着上一段的走（不在段首重新建仓、不在段首扣成本，除非那天本来就换档）。",
         f"- 判定：甲的最深回撤减己的，用没四舍五入的数，≥ {LINE} 才算（不留浮点余量，取对闸不利的那边）。",
         "- 我定的几处（拿不准的取对闸不利的那边，都不进线）：① 「在线下的天数占比」= 这一段里收益日对应的那些收盘（第 j 天的收盘）中在线下的比例。"
         "② 来回：第 t 天收盘第一次在线下（前一天在线上）算出去，之后第一次收回线上（第 u 天）算回来；按晚一天成交，卖在第 t+1 天收盘、买回在第 u+1 天收盘；按卖出那天归到哪个十年；卖出在 1950 年以前的不算，最后还没收回的单列。"
         "③ 随机平移：甲全段（晚一天版）每个收益日用的仓位排成一串，整体循环右移 1 到 天数−1 之间的随机天数（`random.Random({})`，1,000 次），每次在同一串指数涨跌上重算全段的累计和最深回撤；"
         "成本按平移后的序列算，第一天的前一天取序列最后一天（循环），所以每次在线下的天数和换档次数都不变；真实的那条用表里的数（成本按真实的前一天算，和「平移 0 天」差得很小，数在 json）。".format(SEED) +
         "④ 现金计息版：甲的现金部分（1 − 仓位）、己的现金部分（1 − k）每天按当天（没有就取之前最近一天）的 ^IRX ÷ 100 ÷ 252 计息，^IRX 第一天之前按 0；k 用不计息那一版的 k，不重算。", "",
         "## 一、晚一天成交（判定用这一版）", "",
         "| 段 | 收益日 | 在线下的天数占比 | 甲平均仓位 | k | 甲 累计 | 己 累计 | 甲 年化 | 己 年化 | 甲 最深回撤 | 己 最深回撤 | 回撤差（甲减己） | 过 5 个点 | 甲累计更高 | 甲 夏普 | 己 夏普 | 甲 年波动 | 指数本身 累计 / 最深回撤 |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for k in keys + ["all"]:
        c = lt[k]
        L.append(f"| {SLICE_NAME[k]} | {c['jia']['days']:,} | {share_(rep['below_share'][k]['share'])} | {rep['below_share'][k]['avg_exposure_late']:.3f} | {c['k']:.3f} | {pct(c['jia']['total'], 0)} | {pct(c['ji']['total'], 0)} | "
                 f"{pct(c['jia']['ann'], 2)} | {pct(c['ji']['ann'], 2)} | {pct(c['jia']['mdd'])} | {pct(c['ji']['mdd'])} | {pts(c['diff'], 2)} | "
                 f"{'过' if c['pass'] else '没过'} | {'是' if c['higher'] else '否'} | {c['jia']['sharpe']:.2f} | {c['ji']['sharpe']:.2f} | {share_(c['jia']['vol'], 1)} | "
                 f"{pct(c['index']['total'], 0)} / {pct(c['index']['mdd'])} |")
    L += ["", f"全段那一行另算一个 k，不进线。八段过 5 个点的 {n} 段，甲累计更高的 {V['higher_late']} 段。"
          "「甲平均仓位」= 这一段每个收益日甲用的仓位的平均；它比 k 高的段，甲平均拿着的指数比己多（不计分红、不计息这两件事对谁有利，就看这一列和 k 谁大，见「不足」）。", "",
          "## 二、当天收盘成交（只报，不进线）", "",
          "| 段 | k | 甲 累计 | 己 累计 | 甲 最深回撤 | 己 最深回撤 | 回撤差 | 过 5 个点 | 甲累计更高 |", "|---|---|---|---|---|---|---|---|---|"]
    for k in keys + ["all"]:
        c = T["same"][k]
        L.append(f"| {SLICE_NAME[k]} | {c['k']:.3f} | {pct(c['jia']['total'], 0)} | {pct(c['ji']['total'], 0)} | {pct(c['jia']['mdd'])} | {pct(c['ji']['mdd'])} | "
                 f"{pts(c['diff'], 2)} | {'过' if c['pass'] else '没过'} | {'是' if c['higher'] else '否'} |")
    L += ["", f"当天收盘版过 5 个点的 {V['same_passed']} 段，甲累计更高的 {V['higher_same']} 段。", "", "## 三、只报的几样", ""]
    a = TR["all"]
    L.append(f"- **来回多少次**：1950 年起（按卖出那天）完整来回 {a['n']} 次（另有 {TR['early_excluded']} 次卖在 1950 年以前、没算）；全段换档 {rep['switches']} 次（每个收益日用的仓位和前一天不同的次数）。"
             f"按晚一天成交，买回的价比卖出的价高的 {a['higher']} 次（{share_(a['higher'] / a['n'])}）、低的 {a['lower']} 次；买回对卖出的涨跌中位数 {pct(a['median'], 2)}、平均 {pct(a['mean'], 2)}。"
             f"每次在线下的收盘数中位 {TR['median_closes_below']:g} 天；{SHORT_TRIP} 天以内就收回的 {TR['short']['n']} 次，其中买回更贵的 {TR['short']['higher']} 次、中位 {pct(TR['short']['median'], 2)}。")
    L.append("  - 各十年：" + "；".join(f"{SLICE_NAME[k]} {TR['by_decade'][k]['n']} 次、买回更贵 {TR['by_decade'][k]['higher']} 次、中位 {pct(TR['by_decade'][k]['median'], 2)}" for k in keys) + "。")
    L.append("  - 买回最贵的五次：" + "；".join(f"{x['sell_day']} 卖 → {x['buy_day']} 买回 {pct(x['change'])}" for x in TR["dearest"])
             + "。最便宜的五次：" + "；".join(f"{x['sell_day']} 卖 → {x['buy_day']} 买回 {pct(x['change'])}" for x in TR["cheapest"]) + "。")
    if TR["open"]:
        o = TR["open"]
        L.append(f"  - 还没收回的一次：{o.get('down')} 收到线下" + (f"，按晚一天 {o['sell_day']} 卖出，到最后一个收盘指数 {pct(o['since_sell'], 2)}" if o.get("since_sell") is not None else "") + "。")
    L.append("  - 12-19 晚用同一份指数数过一遍（记在待做 27）：227 次、74% 买回更贵、中位贵 1.4%。和这里的差别见「核对」。")
    L.append(f"- **在线下的天数占比**：全段 {share_(rep['below_share']['all']['share'])}；各段见第一张表。")
    L.append(f"- **随机平移**（全段、晚一天版，{S['n']:,} 次，种子 {S['seed']}；{S['days']:,} 个收益日里在线下 {S['below_days']:,} 天、循环算换档 {S['changes_cyclic']} 次，每次平移都不变）："
             f"甲真实的最深回撤 {pct(S['real_mdd'])}，比 {S['mdd_better_than']} 次平移的浅（平移的中位 {pct(S['mdd_q']['median'])}，5% 到 95% 是 {pct(S['mdd_q']['p05'])} 到 {pct(S['mdd_q']['p95'])}）；"
             f"真实的累计 {pct(S['real_total'], 0)}，比 {S['total_better_than']} 次平移的高（平移的中位 {pct(S['total_q']['median'], 0)}，5% 到 95% 是 {pct(S['total_q']['p05'], 0)} 到 {pct(S['total_q']['p95'], 0)}）。"
             f"「平移 0 天」用循环成本算是 {pct(S['zero_shift_mdd'], 3)} / {pct(S['zero_shift_total'], 2)}，和真实的差在成本的一两笔。")
    if C["got"]:
        ct = C["table"]
        L += [f"- **现金计息版**（^IRX 取到了：{C['rows']:,} 行，{C['first']} 到 {C['last']}，sha256 `{C['sha256'][:16]}…`；不进线）：八段里回撤浅 5 个点以上的 {C['passed']} 段，甲累计更高的 {C['higher']} 段。", "",
              "| 段 | 有利率的天数 | 甲 累计 | 己 累计 | 甲 最深回撤 | 己 最深回撤 | 回撤差 | 过 5 个点 | 甲累计更高 |", "|---|---|---|---|---|---|---|---|---|"]
        for k in keys + ["all"]:
            c = ct[k]
            L.append(f"| {SLICE_NAME[k]} | {c['rate_days']:,} / {c['days']:,} | {pct(c['jia']['total'], 0)} | {pct(c['ji']['total'], 0)} | {pct(c['jia']['mdd'])} | {pct(c['ji']['mdd'])} | "
                     f"{pts(c['diff'], 2)} | {'过' if c['pass'] else '没过'} | {'是' if c['higher'] else '否'} |")
        L.append("")
    else:
        L.append(f"- **现金计息版：取不到**（Yahoo `^IRX`：{C.get('error')}），没换别的来源。")
    Q = D["quality"]
    gc = rep["selfcheck"].get("regime_gate_below_line")
    cr = "、".join(f"{x['day']} 穿{x['to']}（收 {x['close']:,.2f}，均线 {x['sma']:,.2f}）" for x in rep["crossings"])
    L += ["", "## 核对", "",
          "- 定义：`hero/research_regime_gate.py` 的 `below_line` 是 `not momentum.is_bullish(spy[t−259 : t+1])`，`is_bullish` 只看最后 200 个收盘的平均、收盘 > 均线算线上——和这里同一个函数、同一个口径。"
          + (f"把它套在同一条 ^GSPC 上，{gc['from']} 起 {gc['days']:,} 天逐日相同（不同 {len(gc['mismatches'])} 天）。" if gc else ""),
          f"- 2026 年的穿线（按收盘）：{cr}。你数的是 03-19 穿下、04-08 穿回、11-17 穿下、12-01 穿回、12-04 穿下。" + rep["crossing_note"],
          f"- 来回次数和 12-19 晚的 227 次：{rep['trips_note']}",
          f"- 数据：{Q['rows']:,} 行，{Q['first']} 到 {Q['last']}；日期重复 {Q['dupes']} 行、周末的行 {Q['weekend_count']} 行、收盘 ≤0 的 {Q['nonpositive']} 行。"
          f"整年里行数最少的 {Q['fewest_year'][0]} 年 {Q['fewest_year'][1]} 行、最多的 {Q['most_year'][0]} 年 {Q['most_year'][1]} 行。"
          "最长的几个日历空档：" + "、".join(f"{a} → {b}（{g} 天）" for g, a, b in Q["longest_gaps"]) + "。"
          "收盘和前一天一模一样的天数（按十年）：" + "、".join(f"{k} {v}" for k, v in Q["unchanged_closes"].items()) + "。" + rep["quality_note"],
          f"- 自检（每次重算都跑）：己的逐日标准差和甲的差最大 {rep['selfcheck']['sd_gap_max']:.1e}（≤1e-12 才写文件）；八段首尾相接、和全段一样长；晚一天版每天 = 前两天收盘定的仓位 × 当天涨跌 − 成本；读法和 `notes/experiments.md` 逐字一致。"
          "`--selftest` 另验：均线只用到当天为止的数（改掉之后的价，之前的仓位不变）；晚一天版和当天收盘版错开一天；成本记在新仓位开始吃收益那天；k 让己的波动等于甲的；回撤和「浅 5 个点」的判定、三档的段数在造的数上对；随机平移不改在线下的天数和换档次数；^IRX 往后填、之前按 0。", "",
          "## 不足", "",
          "- **指数不含分红。**对一直满仓来说，线下那 0.7 少拿的分红没算，对闸有利。但这页比的是己（一直拿 k 倍）：甲平均仓位比 k 高的段（见第一张表那一列），甲少算的分红比己多，"
          "这时不含分红反而对闸不利；比 k 低的段对闸有利。分红主要影响累计，对最深回撤影响小（跌的那几个月少几个点的分红）。1950 年代分红率 3%–6%，影响比现在大。",
          "- **现金不计息**（判定那一版）：同样看平均仓位和 k——甲平均仓位比 k 低的段，甲的现金更多，不计息对闸不利；比 k 高的段反过来。计息版并排给了（过 5 个点的段数一样），不进线。",
          "- **己是事后算的尺子**：k 用整段的波动事后算，当时没人知道这一段的波动是多少，不是能照做的规则；全段一行的 k 和各段的 k 不一样。",
          "- **每段从 1 起算**，跨十年的回撤被切开了：1973–74、2000–02、2007–09 都在一段里，但 1968 年底到 1970 年中那一次被切成 1960、1970 年代两半；最深回撤只算段内。",
          "- **1950 年代的指数是后来回填的**，日线可能有缺：1952 年以前周六也开市，这里没有周六的行；1950 年代收盘和前一天一模一样的有 67 天，比后来多得多（可能是回填时的缺值被前一天顶上）；"
          "1968 年只有 226 行，是那年下半年交易所每周三休市（文书积压），不是缺数据。",
          "- **0.3 和 200 是我们现在的数**，没搜别的；换一个数结论可能变。",
          "- **八段只是八个数。**没过线的五段里，1950、1990、2010 年代指数本身段内最深的回撤都只在 −20% 上下（第一张表最后一列），闸能少跌的本来就不多；"
          "1980、2020 年代指数跌过 −33%（1987 年秋、2020 年春，都是几周内的快跌），闸也只浅 4.4、1.8 个点。2000 年代只比线多 0.16 个点，换一点口径就可能掉到线下。",
          "- **这是指数，不是我们的选股**：实验 15 在当时的名单上四格只赢一格；主账户的仓位还有选股、每只上限、0.8 的总仓位，这页都没有。",
          "- **晚一天是收盘到收盘**，实盘是第二天 09:40 换；09:40 离收盘那一段这里算成拿不到。",
          "- 成本只按 0.05% × 变动算，指数本身不能直接买（实际要买 SPY 之类，还有管理费）。", "",
          "## 重算", "",
          "`python3 -m hero.research_gate_long`（读 `research/pit-cache/` 的缓存，没有才取；十几秒）；`--check` 重算后和本页的 json、md 比对、不写文件；`--selftest` 跑造价格的检查和缓存数据上的核对。", ""]
    return "\n".join(L)


def notes(rep: dict) -> None:
    """Two plain-language notes the page needs (written from the numbers, not edited by hand)."""
    mine = [(x["day"][5:], x["to"]) for x in rep["crossings"]]
    theirs = [("03-19", "下"), ("04-08", "上"), ("11-17", "下"), ("12-01", "上"), ("12-04", "下")]
    if mine == theirs:
        rep["crossing_note"] = "对上了。"
    else:
        rep["crossing_note"] = (f"对不上：这里是 {'、'.join(f'{d} 穿{t}' for d, t in mine)}。原因见上面每次的收盘和均线（差很小的穿线，"
                                "用 SPY 还是指数、用复权价还是原始价都可能让某一天落到另一边）。")
    a = rep["trips"]["all"]
    rep["trips_note"] = (f"这里 {a['n']} 次、买回更贵 {share_(a['higher'] / a['n'])}，次数和比例对上了；中位数这里是 {pct(a['median'], 2)}（全部 {a['n']} 次），"
                         f"只看买回更贵的那 {a['higher']} 次中位是 {pct(a['median_of_higher'], 2)}——12-19 晚记的「中位贵 1.4%」多半是后一个口径（那次的数法没记下来，这是我对出来的，不是确认）。")
    Q = rep["data"]["quality"]
    rep["quality_note"] = ("" if Q["weekend_count"] == 0 and Q["dupes"] == 0 else " 有周末或重复的行，见 json。")


def compute(fetch=None) -> tuple[dict, str, str]:
    g = load(SYMBOL, "gspc", fetch)
    if "rows" not in g:
        raise SystemExit(f"取不到 {SYMBOL}：{g.get('error')}（缓存 {CACHE / 'gspc.json'}；删掉它才会再取）")
    rows = usable(g)
    dates = [r[0] for r in rows]
    closes = [float(r[1]) for r in rows]
    irx = load(IRX, "irx", fetch)
    rep = build(dates, closes, irx)
    rep["data"] = {"rows": len(rows), "raw_rows": len(g["rows"]), "first": dates[0], "last": dates[-1],
                   "sha256": rows_sha(g), "fetched_at": g["fetched_at"], "quality": quality(dates, closes)}
    notes(rep)
    rep = rounded(rep)
    return rep, json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n", report(rep)


# ---- selftest ----
def selftest() -> int:
    fails = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + note if note and not cond else ''}")
        if not cond:
            fails.append(name)

    rng = random.Random(7)
    n = 900
    px = [100.0]
    for i in range(1, n):
        px.append(px[-1] * (1 + rng.gauss(0.0003, 0.012)))
    b = below_line(px)
    e = exposure(b)

    # 1. the average reads up to day t only
    X = 600
    bent = px[: X + 1] + [x * (0.5 if i % 2 else 2.0) for i, x in enumerate(px[X + 1:])]
    ok("a. no peeking: changing every close after day X leaves below[] and the exposures up to X unchanged",
       below_line(bent)[: X + 1] == b[: X + 1] and below_line(bent) != b and b[: SMA - 1] == [None] * (SMA - 1))
    ok("a. the line is momentum.is_bullish: strictly above the 200-close average is above; equal is below",
       below_line([1.0] * 200) == [None] * 199 + [True] and below_line([1.0] * 199 + [1.0000001]) == [None] * 199 + [False])

    # 2. late vs same, and where the cost goes, on a path that crosses once
    up = [100.0 + 0.1 * i for i in range(300)]
    T = 260
    path = up[:T] + [50.0 * (1 + 0.01 * ((i % 3) - 1)) for i in range(40)]
    bb = below_line(path)
    ee = exposure(bb)
    late, same = daily(path, ee, 2), daily(path, ee, 1)
    r = index_returns(path)
    ok("b. the made-up drop: above the line through close T - 1, below at close T",
       bb[T - 1] is False and bb[T] is True and ee[T] == SCALE and ee[T - 1] == 1.0)
    ok("b. same close: the new 0.3 earns T -> T + 1, its cost on T + 1; one day late: it earns T + 1 -> T + 2, cost on T + 2; "
       "the drop day itself (T - 1 -> T) is full in both",
       abs(same[T + 1] - (SCALE * r[T + 1] - COST * 0.7)) < 1e-15 and abs(late[T + 1] - r[T + 1]) < 1e-15
       and abs(late[T + 2] - (SCALE * r[T + 2] - COST * 0.7)) < 1e-15 and abs(same[T] - r[T]) < 1e-15 and abs(late[T] - r[T]) < 1e-15)
    lp, sp, rp_ = daily(px, e, 2), daily(px, e, 1), index_returns(px)
    sh = all(abs((lp[j] + COST * abs(e[j - 2] - e[j - 3])) / rp_[j] - (sp[j - 1] + COST * abs(e[j - 2] - e[j - 3])) / rp_[j - 1]) < 1e-9
             for j in range(SMA + 2, len(px)))
    ok("b. on random prices the late version's exposure on day j is the same-close version's on day j - 1, every day; "
       "late starts a day after same",
       all(lp[j] is None or abs(lp[j] - (e[j - 2] * rp_[j] - COST * abs(e[j - 2] - e[j - 3]))) < 1e-15 for j in range(len(px)))
       and sh and sum(lp[j] != sp[j] for j in range(SMA + 2, len(px))) > 10
       and lp[SMA + 2] is not None and lp[SMA + 1] is None and sp[SMA + 1] is not None and sp[SMA] is None)

    # 3. k, drawdown, the reading
    jia = [x for x in daily(px, e, 2)[SMA + 2:]]
    idx = index_returns(px)[SMA + 2:]
    c = cell(jia, idx)
    ok("c. k makes ji's volatility jia's; k <= 1 when jia is never above full",
       c["sd_gap"] < 1e-15 and 0 < c["k"] <= 1 and abs(c["ji"]["vol"] - c["jia"]["vol"]) < 1e-12)
    ok("c. drawdown: equity 1 -> 1.2 -> 0.9 -> 1.0 is -25%; a slice starts at 1, so a first-day loss counts",
       abs(line([0.2, -0.25, 1 / 0.9 - 1])["mdd"] + 0.25) < 1e-12 and abs(line([-0.1, 0.5])["mdd"] + 0.1) < 1e-12)
    ok("c. five points: +0.05 passes, +0.0499 does not, a deeper jia never passes",
       passes(0.05) and not passes(0.0499) and not passes(-0.2) and passes(-0.125 - -0.1875))
    ok("c. the three tiers: 8, 5 -> insurance; 4, 3 -> cannot tell; 2, 0 -> swap",
       [verdict(k) for k in (8, 5, 4, 3, 2, 0)] == [KEEP, KEEP, CANT_TELL, CANT_TELL, SWAP, SWAP])

    # 4. shifts
    pos = [e[j - 2] for j in range(SMA + 2, n)]
    rr = index_returns(px)[SMA + 2:]
    base_changes, base_below = cyclic_changes(pos), sum(x == SCALE for x in pos)
    rot = [pos[len(pos) - s:] + pos[: len(pos) - s] for s in (1, 17, 300, len(pos) - 1)]
    ok("d. a cyclic shift keeps the days below and the number of changes; shift 0 is the path itself",
       all(cyclic_changes(p) == base_changes and sum(x == SCALE for x in p) == base_below for p in rot)
       and base_changes > 2 and base_below > 10)
    eqv = 1.0
    for i, (x, ri) in enumerate(zip(pos, rr)):
        eqv *= 1 + x * ri - COST * abs(x - pos[i - 1])
    ok("d. shifted() on shift 0 is the same arithmetic as the path compounded with cyclic costs",
       abs(shifted(pos, rr, 0)[0] - (eqv - 1)) < 1e-12 and shifted(pos, rr, 5) != shifted(pos, rr, 0))

    # 5. ^IRX path and the slices
    rp = rate_path(["1959-12-31", "1960-01-04", "1960-01-05", "1960-01-07"], [["1960-01-04", 4.0], ["1960-01-06", 4.5]])
    ok("e. ^IRX: 0 before its first day, the latest value carried forward", rp == [0.0, 4.0, 4.0, 4.5])
    ds = []
    d0 = date(1948, 1, 2)
    while len(ds) < 20000:
        if d0.weekday() < 5:
            ds.append(d0.isoformat())
        d0 = date.fromordinal(d0.toordinal() + 1)
    ds = [d for d in ds if d <= "2026-12-18"]
    w = windows(ds, SMA + 2)
    keys = [k for k, _, _ in SLICES]
    ok("e. the eight slices tile the whole, each in its decade, the last ending on the last day",
       all(w[a][1] == w[b2][0] for a, b2 in zip(keys, keys[1:])) and w[keys[0]][0] == w["all"][0]
       and w[keys[-1]][1] == w["all"][1] == len(ds) and ds[w["1950s"][0]] == "1950-01-02" and ds[w["2010s"][1] - 1] == "2019-12-31")

    # 6. end to end on made-up prices, then the reading against the file
    cl = [100.0]
    for i in range(1, len(ds)):
        cl.append(cl[-1] * (1 + rng.gauss(0.0003, 0.01)))
    r1 = build(ds, cl, None, check_against_engine=False)
    r2 = build(ds, cl, None, check_against_engine=False)
    r1["data"] = r2["data"] = {"rows": len(ds), "raw_rows": len(ds), "first": ds[0], "last": ds[-1], "sha256": "0" * 64,
                               "fetched_at": "x", "quality": quality(ds, cl)}
    notes(r1)
    notes(r2)
    ok("f. end to end twice: identical, serializable, the page renders with the reading in it, the verdict follows the count",
       rounded(r1) == rounded(r2) and json.loads(json.dumps(rounded(r1))) == rounded(r1) and READING in report(rounded(r1))
       and r1["verdict"]["verdict"] == verdict(r1["verdict"]["slices_passed"])
       and sum(r1["table"]["late"][k]["jia"]["days"] for k in keys) == r1["table"]["late"]["all"]["jia"]["days"])
    ok("g. READING is the text in notes/experiments.md, word for word", READING in NOTES.read_text())

    # 7. the cached data, if there
    if (CACHE / "gspc.json").exists() and (CACHE / "irx.json").exists():
        try:
            rep, _, _ = compute(fetch=lambda *a: (_ for _ in ()).throw(RuntimeError("selftest does not fetch")))
            c = rep["selfcheck"]
            ok("h. cached ^GSPC: research_regime_gate.below_line gives the same state every day from 2018; ji's volatility is jia's",
               c["regime_gate_below_line"]["mismatches"] == [] and c["sd_gap_max"] <= 1e-12 and c["late_formula"])
        except RuntimeError as ex:
            ok("h. cached ^GSPC: the checks inside build()", False, str(ex))
    else:
        print("skip h. no cached ^GSPC / ^IRX yet (the selftest never fetches)")

    print("selftest:", "OK" if not fails else f"{len(fails)} FAILED")
    return 1 if fails else 0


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
        bad = diff_leaves(json.loads(PATH.read_text()), rep)
        if bad or md_path.read_text() != md:
            print(f"不一致：json 里 {len(bad)} 处" + ("" if md_path.read_text() == md else "，md 也不同"))
            for x in bad[:20]:
                print("  " + x)
            return 1
        print(f"OK（{took:.0f} 秒）")
        return 0
    PATH.write_text(text)
    md_path.write_text(md)
    V = rep["verdict"]
    print("回撤差（晚一天，甲减己）: " + ", ".join(f"{k} {v * 100:+.2f}" for k, v in V["diff"].items()))
    print(f"{V['slices_passed']} 段过线 -> {V['verdict']}；当天收盘版 {V['same_passed']} 段；甲累计更高 {V['higher_late']} / {V['higher_same']} 段")
    print(f"wrote {PATH.relative_to(ROOT)} and {md_path.relative_to(ROOT)}（{took:.0f} 秒）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
