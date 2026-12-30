"""Daily experiment 26 (12-29, item 42 of notes/experiments.md; lines written 12-28 21:29 ET, the open choices
(1)-(6) written into the record row and pushed 12-29 20:42 ET, before any return was computed): does the main
account's stock-picking rule, the engine as it is with the generation 5 parameters, beat holding the same daily
exposure in the market when it picks among Ken French's 49 industry portfolios, July 1926 to October 2026?

What is fixed (the record row, word for word in spirit):
  (1) candidates on day t = the industries with 252 consecutive trading days of real values up to and including t
      (-99.99 / -999 = no value), plus the market itself, `MKT` = Mkt-RF + RF. MKT stands in for the main account's
      SPY: a candidate, and what the 200-day gate looks at.
  (2) each series' returns are chained into a price line and `momentum.target_weights` is called unchanged
      (generation 5, no macro term, every industry its own group). Stops and the daily loss halt are not modelled,
      as in the earlier backtests.
  (3) weights set at close t earn day t+1 ("same close") or day t+2 ("one day late"). Turnover = sum of absolute
      weight changes, x 0.05%, booked with the weights that caused it. A held name with no value on the day it
      should earn counts 0 that day and is counted.
  (4) control = the same total exposure on the same day and the same timing, all in MKT, paying 0.05% x the absolute
      change of the total exposure. Cash earns nothing on either side. Excess = rule - control, one number a day.
  (5) spans go by the day the return lands on, first trading day of 1928 .. 2026-10-30. The rule runs from the first
      day of the file; nothing before 1928 is counted.
  (6) t = mean daily excess / its Newey-West standard error (21 lags, Bartlett weights). Full-sample mean and t,
      the five span means and the last span's Sharpe are computed for both timings and the worse one counts.
      Sharpe is the engine's `sharpe` (nothing subtracted), the same for rule and control.

The lines (item 42): full sample mean excess > 0 with t >= 2; at least four of the five spans > 0; the last span
> 0 with a Sharpe above the control's.
  all three                        -> 「挑这一层站得住」
  full sample yes, last span no    -> 「以前有、现在没了」
  full sample no                   -> 「没有」
  full sample yes, last span yes, fewer than four spans: the wording does not cover it; counted as not passed.

Described only, never part of the verdict: cost x 3; no gate (rule and control alike); top ten; 1,000 random
versions that copy the rule's schedule, weights and turnover and change only the names; a regression of the daily
excess on Mkt-RF, SMB, HML and the momentum factor.

The three data files sit in research/french-cache/ (git-ignored; they carry a copyright line, so only results,
counts and summary numbers are written into the repository). Offline unless a file is missing. No order, no config.

Run: python3 -m hero.research_industry_rule             write research/2026-12-29-industry-rule.{json,md}
     python3 -m hero.research_industry_rule --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_industry_rule --selftest  made-up data first, then a few checks on the real files
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import multiprocessing
import os
import random
import sys
import time
import urllib.request
import zipfile
from operator import mul
from pathlib import Path

from hero import backtest
from hero.indicators import max_drawdown, sharpe
from hero.strategies import momentum

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "research" / "french-cache"
PAGE = ROOT / "research" / "2026-12-29-industry-rule"
URL = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
F_IND = "49_Industry_Portfolios_daily_CSV.zip"
F_FAC = "F-F_Research_Data_Factors_daily_CSV.zip"
F_MOM = "F-F_Momentum_Factor_daily_CSV.zip"
VW_TITLE = "Average Value Weighted Returns -- Daily"
EW_TITLE = "Average Equal Weighted Returns -- Daily"
EXPECT = {"rows": 26360, "first": "19260701", "last": "20261030", "industries": 49}

MKT = "MKT"
MIN_RUN = 252                       # (1) consecutive real values an industry needs to be a candidate
TAIL = 252                          # closes handed to the engine; it reads the last 200 at most
GEN5 = {"momentum_lookback": 126, "trend_sma": 200, "top_n": 5, "rsi_max": 80, "gross_exposure": 0.8,
        "rebalance_drift": 0.25, "rsi_applies_to_holdings": True, "macro_scale": 1.0, "rank_buffer": 0,
        "group_cap": 2}             # config/strategy.json -> stocks on 12-29 (generation 5)
MAX_POS = 0.2                       # config/strategy.json -> risk.max_position_pct
COUNT_FROM = "19280101"             # (5) the first trading day on or after this date is the first counted return
SPANS = (("1928–1949", "19280101", "19491231"), ("1950–1969", "19500101", "19691231"),
         ("1970–1989", "19700101", "19891231"), ("1990–2005", "19900101", "20051231"),
         ("2006–2026-10", "20060101", "20261231"))
LAGS, T_MIN, MIN_SPANS = 21, 2.0, 4
N_RANDOM, SEED = 1000, 20261229
TOP_HELD = 5
TIMINGS = (("same", "当天收盘成交", 1), ("late", "晚一天成交", 2))
# What the main account really pays per side, measured the same evening but after this page was first written
# (research/2026-12-30-main-fillcost.md). Described only: the lines were written for backtest.COST and stay on it.
MEASURED = 0.000149
VARIANTS = {"main": (GEN5, MKT, 1), "cost0": (GEN5, MKT, 0), "measured": (GEN5, MKT, MEASURED / backtest.COST),
            "cost3": (GEN5, MKT, 3), "nogate": (GEN5, None, 1), "top10": (dict(GEN5, top_n=10), MKT, 1)}
WALKS = {"main": (GEN5, MKT), "nogate": (GEN5, None), "top10": (dict(GEN5, top_n=10), MKT)}
WALK_OF = {"main": "main", "cost0": "main", "measured": "main", "cost3": "main", "nogate": "nogate", "top10": "top10"}
VARIANT_NAME = {"main": "线里用的（成本 0.05%、有闸、取前五）", "cost0": "不算成本",
                "measured": "成本按量到的 0.015%（事后加的）", "cost3": "成本按 3 倍（0.15%）",
                "nogate": "不设闸（规则和对照都不设）", "top10": "取前十（每个 0.08）"}
STANDS, GONE, NONE_, ODD = "挑这一层站得住", "以前有、现在没了", "没有", "原话没写到的一种"


# ---- the data ----
class Data:
    """dates 'YYYYMMDD'; names = the industries in file order; ret / px / run by name (MKT included): the day's
    return (None = no value), the chained price line (None on a day without a value) and the number of consecutive
    real values up to and including the day. fac: the factor columns for the regression, or None."""

    def __init__(self, dates: list[str], ind: dict[str, list], mkt: list[float], fac: dict | None = None):
        n = len(dates)
        if any(len(v) != n for v in ind.values()) or len(mkt) != n:
            raise ValueError("every series must be on the same days")
        if any(r is None for r in mkt):
            raise ValueError("the market has a day without a value")
        if MKT in ind:
            raise ValueError("an industry may not be called MKT")
        self.dates, self.names, self.fac = dates, list(ind), fac
        self.ret = {s: list(v) for s, v in ind.items()}
        self.ret[MKT] = list(mkt)
        self.px, self.run = {}, {}
        for s, rs in self.ret.items():
            p, k, ps, ks = 1.0, 0, [], []
            for r in rs:
                if r is None:
                    ps.append(None)
                    k = 0
                else:
                    p *= 1 + r
                    ps.append(p)
                    k += 1
                ks.append(k)
            self.px[s], self.run[s] = ps, ks

    def cands(self, t: int) -> list[str]:
        """(1): the industries with MIN_RUN consecutive real values up to day t, in file order, then MKT."""
        run = self.run
        return [s for s in self.names if run[s][t] >= MIN_RUN] + [MKT]


def _zip_text(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if len(names) != 1:
            raise ValueError(f"{path.name}: expected one file inside, found {len(names)}")
        return z.read(names[0]).decode("latin-1")


def ensure(name: str, cache: Path = CACHE) -> Path:
    """The cached file; fetched from Ken French's site only when it is not there."""
    path = cache / name
    if not path.exists():
        cache.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(URL + name, timeout=120) as r:
            blob = r.read()
        zipfile.ZipFile(io.BytesIO(blob)).testzip()
        path.write_bytes(blob)
    return path


def _value(x: str) -> float | None:
    v = float(x)
    return None if v <= -99.0 else v / 100.0


def parse_industries(text: str) -> dict:
    """The first block only (value weighted, daily). `next_title` is the first non-blank line after it."""
    lines = text.splitlines()
    at = next((i for i, l in enumerate(lines) if l.strip() == VW_TITLE), None)
    if at is None:
        raise ValueError("the value-weighted daily block is not in the file")
    if any(l.strip() == EW_TITLE for l in lines[:at]):
        raise ValueError("the equal-weighted block comes first: not the file this module expects")
    names = [x.strip() for x in lines[at + 1].split(",")[1:]]
    dates, cols = [], {s: [] for s in names}
    i = at + 2
    while i < len(lines) and lines[i].strip():
        parts = lines[i].split(",")
        if len(parts) != len(names) + 1 or not (len(parts[0].strip()) == 8 and parts[0].strip().isdigit()):
            raise ValueError(f"line {i + 1} of the industry file is not a row of the block")
        dates.append(parts[0].strip())
        for s, x in zip(names, parts[1:]):
            cols[s].append(_value(x))
        i += 1
    while i < len(lines) and not lines[i].strip():
        i += 1
    return {"names": names, "dates": dates, "cols": cols, "next_title": lines[i].strip() if i < len(lines) else ""}


def parse_factors(text: str, columns: tuple[str, ...]) -> tuple[list[str], dict[str, list]]:
    lines = text.splitlines()
    head = ",".join(("",) + columns)
    at = next((i for i, l in enumerate(lines) if l.replace(" ", "") == head), None)
    if at is None:
        raise ValueError(f"no header {head!r} in the factor file")
    dates, cols = [], {c: [] for c in columns}
    for l in lines[at + 1:]:
        if not l.strip():
            break
        parts = l.split(",")
        if len(parts) != len(columns) + 1:
            raise ValueError("a factor row has the wrong number of fields")
        dates.append(parts[0].strip())
        for c, x in zip(columns, parts[1:]):
            cols[c].append(_value(x))
    return dates, cols


def load(cache: Path = CACHE) -> tuple[Data, dict]:
    """The real files as a Data, and what was read (counts and digests only)."""
    paths = {n: ensure(n, cache) for n in (F_IND, F_FAC, F_MOM)}
    ind = parse_industries(_zip_text(paths[F_IND]))
    fdates, f = parse_factors(_zip_text(paths[F_FAC]), ("Mkt-RF", "SMB", "HML", "RF"))
    mdates, m = parse_factors(_zip_text(paths[F_MOM]), ("Mom",))
    if ind["dates"] != fdates:
        raise ValueError("the industry block and the factor file are not on the same days")
    if any(x is None for c in f.values() for x in c):
        raise ValueError("a factor has a day without a value")
    at = {d: x for d, x in zip(mdates, m["Mom"])}
    mkt = [a + b for a, b in zip(f["Mkt-RF"], f["RF"])]
    fac = {"mktrf": f["Mkt-RF"], "smb": f["SMB"], "hml": f["HML"], "mom": [at.get(d) for d in fdates]}
    data = Data(fdates, ind["cols"], mkt, fac)
    info = {"rows": len(fdates), "first": fdates[0], "last": fdates[-1], "industries": len(ind["names"]),
            "names": ind["names"], "next_title": ind["next_title"],
            "missing_values": sum(1 for c in ind["cols"].values() for x in c if x is None),
            "industries_from_day_one": sum(1 for c in ind["cols"].values() if c[0] is not None),
            "mom_rows": len(mdates), "mom_first": mdates[0], "mom_last": mdates[-1],
            "sha256": {n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in paths.items()}}
    return data, info


# ---- the rule ----
def walk(data: Data, p: dict, regime: str | None, max_pos: float = MAX_POS, end: int | None = None) -> list[dict]:
    """The engine's weights for every day 0 .. end - 1: `momentum.target_weights` on the day's candidates, each with
    its last TAIL closes, held = yesterday's weights. regime None: no gate (the engine finds no regime symbol)."""
    n = len(data.dates) if end is None else end
    px, out, prev = data.px, [], {}
    for t in range(n):
        lo = max(0, t + 1 - TAIL)
        closes = {s: px[s][lo: t + 1] for s in data.cands(t)}
        w = momentum.target_weights(closes, p, regime, max_pos, held=frozenset(prev), macro_closes=None)
        out.append(w)
        prev = w
    return out


def quick_weights(data: Data, p: dict, gate: bool, max_pos: float = MAX_POS, end: int | None = None) -> list[dict]:
    """A second, independent reading of the same rule (no call into hero.strategies), for cross-checking `walk`:
    above the 200-day average, 126-day gain > 0, 14-day RSI under the cap, strongest first, ties by name."""
    n = len(data.dates) if end is None else end
    px, look, line, top = data.px, p["momentum_lookback"], p["trend_sma"], p["top_n"]
    out = []
    for t in range(n):
        scored = []
        for s in data.cands(t):
            xs = px[s]
            if t + 1 < line or t < look or (s != MKT and data.run[s][t] < line):
                continue
            avg = sum(xs[t - line + 1: t + 1]) / line
            gain = xs[t] / xs[t - look] - 1
            up = down = 0.0
            for i in range(t - 13, t + 1):
                d = xs[i] - xs[i - 1]
                if d > 0:
                    up += d
                else:
                    down -= d
            heat = 100.0 if down == 0 else 100 - 100 / (1 + up / down)
            if xs[t] / avg - 1 > 0 and gain > 0 and heat < p["rsi_max"]:
                scored.append((round(gain, 4), s))
        picks = [s for _, s in sorted(scored, reverse=True)[:top]]
        if not picks:
            out.append({})
            continue
        gross = p["gross_exposure"]
        if gate and t + 1 >= momentum.REGIME_SMA:
            m = px[MKT]
            if not m[t] > sum(m[t - momentum.REGIME_SMA + 1: t + 1]) / momentum.REGIME_SMA:
                gross *= momentum.BEAR_EXPOSURE_SCALE
        w = min(gross / len(picks), max_pos)
        out.append({s: w for s in picks})
    return out


def gate_days(data: Data) -> list[bool]:
    """True on the days the engine's own regime test says the market is under its 200-day average."""
    px = data.px[MKT]
    return [not momentum.is_bullish(px[max(0, t + 1 - TAIL): t + 1]) for t in range(len(px))]


def turnover(W: list[dict]) -> tuple[list[float], list[float], list[float]]:
    """Per decision day: sum |w_t - w_{t-1}|, the total exposure, and |exposure_t - exposure_{t-1}|."""
    turn, expo, dexpo, prev, e_prev = [], [], [], {}, 0.0
    for w in W:
        turn.append(sum(abs(w.get(s, 0) - prev.get(s, 0)) for s in set(w) | set(prev)))
        e = sum(w.values())
        expo.append(e)
        dexpo.append(abs(e - e_prev))
        prev, e_prev = w, e
    return turn, expo, dexpo


def book(data: Data, W: list[dict], cost: float, lag: int) -> dict:
    """(3), (4): for every return day d >= lag, with t = d - lag,
         rule[d] = sum_s w_t[s] r_d[s] - cost x turnover_t         (a name without a value on d earns 0: `gaps`)
         ctrl[d] = exposure_t x r_d[MKT] - cost x |exposure_t - exposure_{t-1}|
       lag 1 = filled at the same close, lag 2 = one day late."""
    n = len(data.dates)
    turn, expo, dexpo = turnover(W)
    ret, mkt = data.ret, data.ret[MKT]
    rule, ctrl, gaps = [0.0] * n, [0.0] * n, []
    for d in range(lag, n):
        t = d - lag
        g = 0.0
        for s, wt in W[t].items():
            r = ret[s][d]
            if r is None:
                gaps.append([d, s])
            else:
                g += wt * r
        rule[d] = g - cost * turn[t]
        ctrl[d] = expo[t] * mkt[d] - cost * dexpo[t]
    return {"rule": rule, "ctrl": ctrl, "gaps": gaps, "turn": turn, "expo": expo}


# ---- numbers ----
def dot(a: list[float], b: list[float]) -> float:
    return math.fsum(map(mul, a, b))


def nw_mean(xs: list[float], lags: int = LAGS) -> dict:
    """(6): the mean and its Newey-West standard error, Bartlett weights 1 - l / (lags + 1), no small-sample factor:
       se^2 = (sum e_t^2 + 2 sum_{l=1..lags} (1 - l/(lags+1)) sum_t e_t e_{t-l}) / n^2,  e = x - mean."""
    n = len(xs)
    mean = math.fsum(xs) / n
    e = [x - mean for x in xs]
    s = dot(e, e)
    for l in range(1, min(lags, n - 1) + 1):
        s += 2 * (1 - l / (lags + 1)) * dot(e[l:], e)
    se = math.sqrt(max(s, 0.0)) / n
    return {"n": n, "mean": mean, "se": se, "t": mean / se if se > 0 else 0.0}


def solve(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    """a^-1 b by Gauss-Jordan with partial pivoting (a is small and well conditioned here)."""
    k = len(a)
    m = [list(a[i]) + list(b[i]) for i in range(k)]
    for c in range(k):
        piv = max(range(c, k), key=lambda r: abs(m[r][c]))
        if abs(m[piv][c]) < 1e-300:
            raise ValueError("singular matrix")
        m[c], m[piv] = m[piv], m[c]
        d = m[c][c]
        m[c] = [x / d for x in m[c]]
        for r in range(k):
            if r != c and m[r][c]:
                f = m[r][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c])]
    return [row[k:] for row in m]


def ols_hac(y: list[float], cols: list[list[float]], lags: int = LAGS) -> dict:
    """y on a constant and `cols`; Newey-West (Bartlett, `lags`) covariance (X'X)^-1 S (X'X)^-1 with
       S = sum g_t g_t' + sum_l (1 - l/(lags+1)) sum_t (g_t g_{t-l}' + g_{t-l} g_t'),  g_t = x_t e_t."""
    n = len(y)
    X = [[1.0] * n] + [list(c) for c in cols]
    k = len(X)
    xtx = [[dot(X[i], X[j]) for j in range(k)] for i in range(k)]
    beta = [r[0] for r in solve(xtx, [[dot(X[i], y)] for i in range(k)])]
    e = [y[t] - sum(beta[i] * X[i][t] for i in range(k)) for t in range(n)]
    G = [[x * u for x, u in zip(X[i], e)] for i in range(k)]
    S = [[dot(G[i], G[j]) for j in range(k)] for i in range(k)]
    for l in range(1, min(lags, n - 1) + 1):
        w = 1 - l / (lags + 1)
        gam = [[dot(G[i][l:], G[j]) for j in range(k)] for i in range(k)]
        for i in range(k):
            for j in range(k):
                S[i][j] += w * (gam[i][j] + gam[j][i])
    eye = [[1.0 if i == j else 0.0 for j in range(k)] for i in range(k)]
    inv = solve(xtx, eye)
    left = [[sum(inv[i][a] * S[a][j] for a in range(k)) for j in range(k)] for i in range(k)]
    V = [[sum(left[i][a] * inv[a][j] for a in range(k)) for j in range(k)] for i in range(k)]
    se = [math.sqrt(max(V[i][i], 0.0)) for i in range(k)]
    my = math.fsum(y) / n
    tss = math.fsum((v - my) ** 2 for v in y)
    return {"n": n, "beta": beta, "se": se, "t": [b / s if s > 0 else 0.0 for b, s in zip(beta, se)],
            "r2": 1 - dot(e, e) / tss if tss > 0 else 0.0}


def sd(xs: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    m = math.fsum(xs) / n
    return math.sqrt(math.fsum((x - m) ** 2 for x in xs) / (n - 1))


def path(rets: list[float]) -> dict:
    """Compound yearly return (252 days a year), the engine's Sharpe and deepest drawdown of one return line."""
    eq = [1.0]
    for r in rets:
        eq.append(eq[-1] * (1 + r))
    return {"ann": eq[-1] ** (252 / len(rets)) - 1 if eq[-1] > 0 else -1.0, "sharpe": sharpe(rets),
            "mdd": max_drawdown(eq), "total": eq[-1] - 1}


def cell(bk: dict, a: int, b: int) -> dict:
    """Everything reported for the return days a .. b - 1 of one booking."""
    rule, ctrl = bk["rule"][a:b], bk["ctrl"][a:b]
    ex = [x - y for x, y in zip(rule, ctrl)]
    nw = nw_mean(ex)
    return {"days": b - a, "mean": nw["mean"], "ann_excess": nw["mean"] * 252, "se": nw["se"], "t": nw["t"],
            "vol_excess": sd(ex) * math.sqrt(252), "up_share": sum(1 for x in ex if x > 0) / (b - a),
            "rule": path(rule), "ctrl": path(ctrl)}


def span_bounds(dates: list[str], spans=SPANS, count_from: str = COUNT_FROM) -> list[tuple[str, int, int]]:
    """[(name, a, b)]: the return days a .. b - 1 of each span; the first starts at the first counted day."""
    out = []
    for name, lo, hi in spans:
        lo = max(lo, count_from)
        a = next((i for i, d in enumerate(dates) if d >= lo), len(dates))
        b = next((i for i, d in enumerate(dates) if d > hi), len(dates))
        out.append((name, a, b))
    if any(b <= a for _, a, b in out) or any(x[2] != y[1] for x, y in zip(out, out[1:])) or out[-1][2] != len(dates):
        raise ValueError("the spans must tile the counted days up to the last day of the file")
    return out


def judge(rows: dict) -> dict:
    """Item 42's lines on the two timings' numbers; (6): every number takes the worse of the two timings. The last
    span's Sharpe line is read the hard way: the rule's lower Sharpe against the control's higher one."""
    k = [key for key, _, _ in TIMINGS]
    mean = min(rows[x]["all"]["ann_excess"] for x in k)
    t = min(rows[x]["all"]["t"] for x in k)
    spans = [min(rows[x]["spans"][i]["ann_excess"] for x in k) for i in range(len(rows[k[0]]["spans"]))]
    positive = sum(1 for m in spans if m > 0)
    last_rule = min(rows[x]["spans"][-1]["rule"]["sharpe"] for x in k)
    last_ctrl = max(rows[x]["spans"][-1]["ctrl"]["sharpe"] for x in k)
    own_timing = all(rows[x]["spans"][-1]["rule"]["sharpe"] > rows[x]["spans"][-1]["ctrl"]["sharpe"] for x in k)
    full = mean > 0 and t >= T_MIN
    enough = positive >= MIN_SPANS
    last = spans[-1] > 0 and last_rule > last_ctrl
    if not full:
        verdict = NONE_
    elif not last:
        verdict = GONE
    elif enough:
        verdict = STANDS
    else:
        verdict = ODD
    return {"mean": mean, "t": t, "spans": spans, "positive": positive, "last_mean": spans[-1],
            "last_sharpe_rule": last_rule, "last_sharpe_ctrl": last_ctrl, "last_sharpe_own_timing": own_timing,
            "pass_full_mean": mean > 0, "pass_full_t": t >= T_MIN, "pass_full": full, "pass_spans": enough,
            "pass_last_mean": spans[-1] > 0, "pass_last_sharpe": last_rule > last_ctrl, "pass_last": last,
            "passed": verdict == STANDS, "verdict": verdict}


# ---- the random versions ----
def events(W: list[dict]) -> list[tuple[int, tuple, tuple]]:
    """(day, names the rule drops, names it adds) for every day its set of names changes; names sorted."""
    out, prev = [], set()
    for t, w in enumerate(W):
        now = set(w)
        if now != prev:
            out.append((t, tuple(sorted(prev - now)), tuple(sorted(now - prev))))
            prev = now
    return out


def random_setup(data: Data, W: list[dict], bounds: list[tuple[str, int, int]]) -> dict:
    """What a random version needs. Every name the rule holds on a day has the same weight (`wday`), so a holding
    of name q over decision days a .. b - 1 earns ps[q][b] - ps[q][a], with ps the running sum of wday_t x r of the
    day that weight earns (t + lag); 0 outside the counted days and where q has no value."""
    n = len(data.dates)
    wday = []
    for w in W:
        vs = set(w.values())
        if len(vs) > 1:
            raise ValueError("the rule gave unequal weights on one day")
        wday.append(vs.pop() if vs else 0.0)
    d0, d1 = bounds[0][1], bounds[-1][2]
    su = {"n": n, "events": [], "ps": {}, "cuts": {}, "bucket": {}, "names": data.names + [MKT]}
    memo: dict = {}
    for t, outs, ins in events(W):
        c = tuple(data.cands(t)) if ins else ()
        su["events"].append((t, outs, ins, memo.setdefault(c, c)))
    for key, _, lag in TIMINGS:
        ps = {}
        for s in su["names"]:
            rs, acc, run = data.ret[s], [0.0] * (n + 1), 0.0
            for t in range(n):
                d = t + lag
                if d0 <= d < d1 and wday[t] and rs[d] is not None:
                    run += wday[t] * rs[d]
                acc[t + 1] = run
            ps[s] = acc
        cuts = [0] + [max(0, a - lag) for _, a, _ in bounds] + [n]
        bucket = [0] * n
        for k in range(len(cuts) - 1):
            for t in range(cuts[k], cuts[k + 1]):
                bucket[t] = k
        su["ps"][key], su["cuts"][key], su["bucket"][key] = ps, cuts, bucket
    return su


def simulate(su: dict, rng: random.Random | None) -> dict[str, list[float]]:
    """One version: whenever the rule adds a name, draw one uniformly from that day's candidates this version does
    not hold (after the day's drops); it leaves when the rule's name leaves. rng None: keep the rule's own names.
    Returns, per timing, the weighted return sums by bucket (0 = before the first counted day, then the spans)."""
    n = su["n"]
    keys = [key for key, _, _ in TIMINGS]
    acc = {key: [0.0] * (len(su["cuts"][key]) - 1) for key in keys}
    parts = [(su["ps"][key], su["cuts"][key], su["bucket"][key], acc[key]) for key in keys]
    slot, mine = {}, set()

    def close(q: str, a: int, b: int) -> None:
        for ps, cuts, bucket, out in parts:
            line = ps[q]
            k = bucket[a]
            if k == bucket[b - 1]:
                out[k] += line[b] - line[a]
            else:
                for j in range(k, bucket[b - 1] + 1):
                    lo, hi = max(a, cuts[j]), min(b, cuts[j + 1])
                    if lo < hi:
                        out[j] += line[hi] - line[lo]

    for t, outs, ins, cand in su["events"]:
        for s in outs:
            q, a = slot.pop(s)
            mine.discard(q)
            close(q, a, t)
        for s in ins:
            if rng is None:
                q = s
            else:
                m = len(cand)
                while True:
                    q = cand[int(rng.random() * m)]
                    if q not in mine:
                        break
            slot[s] = (q, t)
            mine.add(q)
    for q, a in slot.values():
        close(q, a, n)
    return acc


_CTX: dict = {}


def _walk_job(key: str) -> tuple[str, list[dict]]:
    p, regime = WALKS[key]
    return key, walk(_CTX["data"], p, regime)


def _quick_job(key: str) -> tuple[str, list[dict]]:
    p, regime = WALKS[key]
    return key, quick_weights(_CTX["data"], p, regime is not None)


def _random_job(job: tuple[int, int, int]) -> list[dict]:
    seed, lo, hi = job
    return [simulate(_CTX["su"], random.Random(seed * 100000 + i)) for i in range(lo, hi)]


def pmap(fn, jobs: list, procs: int) -> list:
    """fn over jobs, in forked workers that see _CTX; in this process when procs <= 1 or fork is not there."""
    if procs <= 1 or len(jobs) <= 1 or "fork" not in multiprocessing.get_all_start_methods():
        return [fn(j) for j in jobs]
    with multiprocessing.get_context("fork").Pool(min(procs, len(jobs))) as pool:
        return pool.map(fn, jobs)


def quantile(xs: list[float], q: float) -> float:
    ys = sorted(xs)
    i = q * (len(ys) - 1)
    lo, hi = int(math.floor(i)), int(math.ceil(i))
    return ys[lo] + (ys[hi] - ys[lo]) * (i - lo)


def random_rank(data: Data, W: list[dict], bounds: list, rows: dict, n_random: int, seed: int, procs: int) -> dict:
    """The rule's place among `n_random` versions that differ only in the names, on annualized excess (mean daily
    excess x 252), per timing, for the whole count and for each span. Cost and control are the rule's own, so a
    version's excess = the rule's excess + (its weighted return sum - the rule's) / days."""
    su = random_setup(data, W, bounds)
    own = simulate(su, None)
    _CTX["su"] = su
    step = max(1, math.ceil(n_random / max(1, procs * 4)))
    jobs = [(seed, lo, min(n_random, lo + step)) for lo in range(0, n_random, step)]
    sims = [x for part in pmap(_random_job, jobs, procs) for x in part]
    _CTX.pop("su", None)
    out = {"n": n_random, "seed": seed, "entries": sum(len(e[2]) for e in su["events"]), "own_sum": own}
    for key, _, _ in TIMINGS:
        cells = [("all", rows[key]["all"], None)] + [(name, rows[key]["spans"][i], i + 1)
                                                     for i, (name, _, _) in enumerate(bounds)]
        res = []
        for name, c, k in cells:
            mine = sum(own[key][1:]) if k is None else own[key][k]
            vals = [c["ann_excess"] + ((sum(s[key][1:]) if k is None else s[key][k]) - mine) / c["days"] * 252
                    for s in sims]
            below = sum(1 for v in vals if v < c["ann_excess"])
            res.append({"span": name, "rule": c["ann_excess"], "beaten": below, "tied": sum(1 for v in vals if v == c["ann_excess"]),
                        "top_pct": (n_random - below) / n_random * 100, "median": quantile(vals, 0.5),
                        "p05": quantile(vals, 0.05), "p95": quantile(vals, 0.95), "mean": math.fsum(vals) / len(vals)})
        out[key] = res
    return out


# ---- the whole page ----
def regress(data: Data, bk: dict, a: int, b: int) -> dict:
    """Daily excess on Mkt-RF, SMB, HML and the momentum factor of the same day, return days a .. b - 1 (days where
    the momentum factor has no value are left out and counted)."""
    f = data.fac
    keep = [d for d in range(a, b) if f["mom"][d] is not None]
    y = [bk["rule"][d] - bk["ctrl"][d] for d in keep]
    r = ols_hac(y, [[f[c][d] for d in keep] for c in ("mktrf", "smb", "hml", "mom")])
    return {"days": len(keep), "left_out": b - a - len(keep), "alpha_ann": r["beta"][0] * 252, "alpha_t": r["t"][0],
            "mktrf": r["beta"][1], "smb": r["beta"][2], "hml": r["beta"][3], "mom": r["beta"][4],
            "t_mktrf": r["t"][1], "t_smb": r["t"][2], "t_hml": r["t"][3], "t_mom": r["t"][4], "r2": r["r2"]}


def describe(data: Data, W: list[dict], bk: dict, bounds: list, bear: list[bool]) -> dict:
    """How the rule was positioned on the decision days whose same-close return is counted (d - 1 for d counted)."""
    d0, d1 = bounds[0][1], bounds[-1][2]
    ts = range(d0 - 1, d1 - 1)
    n = len(ts)
    held = [len(W[t]) for t in ts]
    out = {"decision_days": n, "names_avg": sum(held) / n, "empty_share": sum(1 for h in held if h == 0) / n,
           "full_share": sum(1 for t in ts if len(W[t]) == GEN5["top_n"]) / n,
           "exposure_avg": math.fsum(bk["expo"][t] for t in ts) / n,
           "turnover_year": math.fsum(bk["turn"][t] for t in ts) / n * 252,
           "exposure_turnover_year": math.fsum(abs(bk["expo"][t] - (bk["expo"][t - 1] if t else 0.0)) for t in ts) / n * 252,
           "gate_share": sum(1 for t in ts if bear[t]) / n, "mkt_share": sum(1 for t in ts if MKT in W[t]) / n,
           "candidates_avg": sum(len(data.cands(t)) for t in ts) / n,
           "candidates_min": min(len(data.cands(t)) for t in ts), "spans": []}
    for name, a, b in bounds:
        days, count = b - a, {}
        for t in range(a - 1, b - 1):
            for s in W[t]:
                count[s] = count.get(s, 0) + 1
        top = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_HELD]
        out["spans"].append({"span": name, "top": [[s, c / days] for s, c in top], "held_names": len(count),
                             "names_avg": sum(len(W[t]) for t in range(a - 1, b - 1)) / days,
                             "exposure_avg": math.fsum(bk["expo"][t] for t in range(a - 1, b - 1)) / days,
                             "gate_share": sum(1 for t in range(a - 1, b - 1) if bear[t]) / days,
                             "mkt_share": sum(1 for t in range(a - 1, b - 1) if MKT in W[t]) / days,
                             "turnover_year": math.fsum(bk["turn"][t] for t in range(a - 1, b - 1)) / days * 252})
    return out


def first_day(data: Data, W: list[dict], bounds: list) -> list[dict]:
    """Per span, the mean one-day return over MKT of a name on the first day after it was added (what the same-close
    fill earns and the late fill misses), on the first day after it was dropped (what the late fill earns instead),
    and on the other days it was held. By the day the return lands on; a day without a value is left out."""
    ret, mkt, out = data.ret, data.ret[MKT], []
    for name, a, b in bounds:
        sums = {"added": [0.0, 0], "dropped": [0.0, 0], "stayed": [0.0, 0]}
        for d in range(a, b):
            now, before = set(W[d - 1]), set(W[d - 2])
            for key, group in (("added", now - before), ("dropped", before - now), ("stayed", now & before)):
                for s in group:
                    if ret[s][d] is not None:
                        sums[key][0] += ret[s][d] - mkt[d]
                        sums[key][1] += 1
        row = {"span": name}
        for key, (tot, cnt) in sums.items():
            row[key], row[key + "_n"] = (tot / cnt if cnt else 0.0), cnt
        out.append(row)
    return out


def rows_of(data: Data, W: list[dict], cost: float, bounds: list) -> tuple[dict, dict]:
    d0, d1 = bounds[0][1], bounds[-1][2]
    rows, books = {}, {}
    for key, _, lag in TIMINGS:
        bk = book(data, W, cost, lag)
        books[key] = bk
        rows[key] = {"all": cell(bk, d0, d1), "spans": [dict(cell(bk, a, b), span=name) for name, a, b in bounds],
                     "gaps": sum(1 for d, _ in bk["gaps"] if d0 <= d < d1)}
    return rows, books


def build(data: Data, procs: int = 1, n_random: int = N_RANDOM, seed: int = SEED, spans=SPANS,
          count_from: str = COUNT_FROM, cross: bool = True) -> dict:
    """Every number of the page from a Data. Engine state is checked before and after: nothing in it is changed."""
    engine = (momentum.is_bullish, momentum.target_weights, backtest.COST, dict(momentum.GROUP_OF))
    clash = sorted(s for s in data.names if s in momentum.GROUP_OF)
    if clash:
        raise ValueError(f"industry names that the engine would put in one of its groups: {clash}")
    bounds = span_bounds(data.dates, spans, count_from)
    d0, d1 = bounds[0][1], bounds[-1][2]
    if d0 < 2:
        raise ValueError("the first counted day needs two days before it")
    _CTX["data"] = data
    weights = dict(pmap(_walk_job, list(WALKS), procs))
    rep = {"days": {"first": data.dates[d0], "last": data.dates[d1 - 1], "counted": d1 - d0, "file_days": len(data.dates),
                    "first_weight_day": next((data.dates[t] for t, w in enumerate(weights["main"]) if w), None),
                    "bounds": [[name, data.dates[a], data.dates[b - 1], b - a] for name, a, b in bounds]},
           "params": {"gen5": GEN5, "max_position_pct": MAX_POS, "cost": backtest.COST, "min_run": MIN_RUN,
                      "lags": LAGS, "t_min": T_MIN, "min_spans": MIN_SPANS, "bear_scale": momentum.BEAR_EXPOSURE_SCALE},
           "variants": {}}
    books = {}
    for v, (_, _, mult) in VARIANTS.items():
        rows, bks = rows_of(data, weights[WALK_OF[v]], backtest.COST * mult, bounds)
        rep["variants"][v] = dict(rows, read=judge(rows))
        books[v] = bks
    rep["lines"] = rep["variants"]["main"]["read"]
    rep["verdict"] = rep["lines"]["verdict"]
    bear = gate_days(data)
    rep["describe"] = {v: describe(data, weights[WALK_OF[v]], books[v]["same"], bounds, bear)
                       for v in ("main", "nogate", "top10")}
    rep["first_day"] = first_day(data, weights["main"], bounds)
    rep["gaps"] = {key: [[data.dates[d], s] for d, s in books["main"][key]["gaps"] if d0 <= d < d1][:20]
                   for key, _, _ in TIMINGS}
    rep["random"] = random_rank(data, weights["main"], bounds, rep["variants"]["main"], n_random, seed, procs)
    own = rep["random"].pop("own_sum")
    for key, _, lag in TIMINGS:                       # the random machinery, fed the rule's own names, is the rule
        bk = books["main"][key]
        for k, (_, a, b) in enumerate(bounds, 1):
            gross = math.fsum(bk["rule"][d] + backtest.COST * bk["turn"][d - lag] for d in range(a, b))
            if abs(gross - own[key][k]) > 1e-9:
                raise AssertionError(f"random machinery and booking disagree on {key} span {k}: {gross} vs {own[key][k]}")
    if data.fac:
        rep["regress"] = {key: {"all": regress(data, books["main"][key], d0, d1),
                                "spans": [dict(regress(data, books["main"][key], a, b), span=name) for name, a, b in bounds]}
                          for key, _, _ in TIMINGS}
    if cross:
        quick = dict(pmap(_quick_job, list(WALKS), procs))
        rep["cross_check"] = {k: sum(1 for x, y in zip(weights[k], quick[k]) if x != y) for k in WALKS}
    _CTX.pop("data", None)
    if engine != (momentum.is_bullish, momentum.target_weights, backtest.COST, dict(momentum.GROUP_OF)):
        raise AssertionError("the engine was changed during the run")
    rep["_weights"] = weights
    return rep


def rounded(x, nd: int = 10):
    if isinstance(x, float):
        return round(x, nd)
    if isinstance(x, dict):
        return {k: rounded(v, nd) for k, v in x.items() if not str(k).startswith("_")}
    if isinstance(x, (list, tuple)):
        return [rounded(v, nd) for v in x]
    return x


CHOICES = [
    "规则从文件第一天（1926-07-01）跑起，1928 年以前的收益不计。大盘攒够 200 天、行业攒够 252 天之前引擎自己选不出东西；"
    "这套参数下今天的仓位只看到今天为止的价，和昨天拿着什么无关，所以从哪天跑起不影响计入的数。",
    "交给引擎的是每条价格线最近 252 个点（引擎最多往回看 200 个，和全交给它结果一样）。大盘没有缺数，一直是候选；"
    "它自己也要 200 个点才排得进去。数值 ≤ −99 算没有数。",
    "「五段里至少四段 > 0」：每一段先取两种成交时刻里差的那个，再数有几段是正的（比「两种时刻各数一遍、取少的」更严）。",
    "「最后一段夏普比对照高」：规则取两种时刻里低的，对照取两种时刻里高的，拿这两个比（比同一种时刻各比各的更严）；"
    "同一种时刻各比各的结果也列在表里。",
    "t 的误差：Newey-West，21 天，权重 1 − l/22，不加小样本修正。「每年多赚」= 每天多赚的平均 × 252；"
    "规则、对照各自的年化是连乘出来的（一年按 252 天）。",
    "分段按收益落在哪天：晚一天成交那一版，某天的收益用的是两天前收盘定的仓位。",
    "随便抽：同一天先放走规则卖掉的，再给新买的抽；从当天全部候选里抽（过没过规则的筛选都算，大盘也在里面），"
    "抽到手上已有的就重抽；抽到的行业后来没数了，那几天记 0；「赢了几个」= 1,000 个里每年多赚比规则低的个数。种子写死。",
    "不设闸 = 不把大盘告诉引擎当闸用（大盘照旧是候选）；对照拿的是这一版规则自己的仓位。成本 3 倍对规则和对照都乘 3。",
    "回归用收益落在那天的因子值；动量因子从 1926-11-03 才有，计入的日子里不缺。",
    "「不算成本」那一行和「两种成交时刻差在哪」那一张是多加的描述，不在原来的清单里，只用来看成本占了多少、两种时刻为什么不一样。",
    "「成本按量到的 0.015%」那一行和开头的「补」是这一页写完以后加的：当晚量出主账户的真实成本，才知道 0.05% 估高了。线和判词没有动。",
]

LIMITS = [
    "行业组合不是股票，也买不到：它是把一个行业里所有上市公司按市值合起来算的收益，每年 6 月底重编一次。",
    "1975 年以前的佣金比 0.05% 高得多，1998 年以前没有行业 ETF。早年的数只说明这个道理站不站得住，不说明当时赚得到。",
    "主账户的止损和单日亏损停手不在回测里（和以前的回测一样）。",
    "主账户那 20 只里一部分是单只股票，不是行业；这一页答的是「同一套挑法放到行业上」，不是主账户本身。",
    "现金两边都不计息；对照拿的是规则自己的仓位，所以这一页不回答「闸值不值」，只回答「挑哪几个」。",
    "收益按收盘到收盘算，早年不少行业只有几家公司、成交稀，当天收盘价未必成交得到——所以另算了晚一天成交，取差的。",
    "「只描述」那几张表是算完以后看的，不拿来当规则。",
]

CN = {"Agric": "农业", "Food": "食品", "Soda": "汽水糖果", "Beer": "酒", "Smoke": "烟草", "Toys": "玩具", "Fun": "娱乐",
      "Books": "出版", "Hshld": "日用品", "Clths": "服装", "Hlth": "医疗服务", "MedEq": "医疗器械", "Drugs": "药",
      "Chems": "化工", "Rubbr": "橡胶塑料", "Txtls": "纺织", "BldMt": "建材", "Cnstr": "建筑", "Steel": "钢铁",
      "FabPr": "金属加工", "Mach": "机械", "ElcEq": "电气设备", "Autos": "汽车", "Aero": "飞机", "Ships": "造船",
      "Guns": "军工", "Gold": "贵金属", "Mines": "采矿", "Coal": "煤", "Oil": "石油", "Util": "公用事业", "Telcm": "通信",
      "PerSv": "个人服务", "BusSv": "商业服务", "Hardw": "电脑硬件", "Softw": "软件", "Chips": "电子元件",
      "LabEq": "仪器", "Paper": "纸品", "Boxes": "包装", "Trans": "运输", "Whlsl": "批发", "Rtail": "零售",
      "Meals": "餐饮住宿", "Banks": "银行", "Insur": "保险", "RlEst": "房地产", "Fin": "证券", "Other": "其他",
      MKT: "大盘"}


def compute(procs: int, cache: Path = CACHE) -> tuple[dict, str, str]:
    data, info = load(cache)
    for k, v in EXPECT.items():
        if info[k] != v:
            raise ValueError(f"the files are not the ones the lines were written for: {k} = {info[k]}, expected {v}")
    if info["next_title"] != EW_TITLE:
        raise ValueError("the value-weighted block is not followed by the equal-weighted one")
    rep = build(data, procs)
    rep.pop("_weights")
    rep = dict({"question": "主账户那套挑法（引擎原样、第 5 代参数），放到 Ken French 的 49 个行业组合加大盘上，"
                            "比不比得过同样仓位拿大盘", "written": "notes/experiments.md 待做 42（12-28 21:29）和记录表 "
                            "12-29 晚那一行（20:42），都在算之前",
                "files": {k: v for k, v in info.items() if k != "names"}, "names": info["names"]}, **rep)
    rep["choices"], rep["limits"] = CHOICES, LIMITS
    rep = json.loads(json.dumps(rounded(rep, 12), ensure_ascii=False))
    text = json.dumps(rep, ensure_ascii=False, indent=1) + "\n"
    return rep, text, report(rep)


# ---- the page ----
def neg(s: str) -> str:
    return s.replace("-", "−")


def pts(x: float, nd: int = 2) -> str:
    """A yearly difference in points, signed."""
    return neg(f"{x * 100:+.{nd}f}")


def pc(x: float, nd: int = 1) -> str:
    return neg(f"{x * 100:.{nd}f}%")


def num(x: float, nd: int = 2) -> str:
    return neg(f"{x:.{nd}f}")


def day(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


def yes(ok: bool) -> str:
    return "过" if ok else "没过"


def more(x: float, nd: int = 2) -> str:
    return f"{'多' if x >= 0 else '少'} {abs(x) * 100:.{nd}f} 个点"


def bp(x: float) -> str:
    """A one-day difference in basis points, signed; a value that rounds to nothing is shown as 0.0."""
    v = round(x * 1e4, 1)
    return "0.0" if v == 0 else neg(f"{v:+.1f}")


def place(x: dict, n: int) -> str:
    """Where the rule stands among the n random versions."""
    return f"比 {n:,} 个都高" if x["beaten"] == n else f"排在前 {x['top_pct']:.1f}%"


def name_cn(s: str) -> str:
    return f"{CN[s]}（{s}）" if s in CN and s != MKT else CN.get(s, s)


def report(rep: dict) -> str:
    V, L, D = rep["variants"], rep["lines"], rep["days"]
    M, S, T = V["main"], V["main"]["same"], V["main"]["late"]
    desc, verdict = rep["describe"]["main"], rep["verdict"]
    n_span = len(S["spans"])
    last_name = S["spans"][-1]["span"]
    pos = {k: sum(1 for c in M[k]["spans"] if c["ann_excess"] > 0) for k in ("same", "late")}
    out = ["# 主账户那套挑法，放到 1926 年以来的 49 个行业组合上，比不比得过同样仓位拿大盘（12-29 晚，每日实验 26）", ""]
    head = {NONE_: "**结论：全段没过，照事先写的话是「没有」——这套挑法放到行业组合上，扣掉成本以后比不过同样仓位拿大盘。**",
            GONE: "**结论：全段过了，最后一段没过，照事先写的话是「以前有、现在没了」，当没有办。**",
            STANDS: "**结论：三条线都过，照事先写的话是「挑这一层站得住」。**",
            ODD: "**结论：全段过、最后一段也过，但五段里正的不到四段。事先写的三句话没有写到这种情况，按没过算。**"}[verdict]
    out.append(
        f"{head}{day(D['first'])} 到 {day(D['last'])} 共 {D['counted']:,} 个交易日，规则平均每年比对照{more(L['mean'])}"
        f"（当天收盘成交 {pts(S['all']['ann_excess'])}，晚一天成交 {pts(T['all']['ann_excess'])}，取差的），t 是 {num(L['t'])}，"
        f"线是至少 {T_MIN:g}。{n_span} 段里是正的有 {L['positive']} 段，线是至少 {MIN_SPANS} 段。最后一段（{last_name}）每年"
        f"{more(L['last_mean'])}，夏普 {num(L['last_sharpe_rule'])}，对照是 {num(L['last_sharpe_ctrl'])}。")
    out.append("")
    out.append(
        "查的是什么：主账户挑正股的那套规则，引擎原样，第 5 代参数——看前 126 天的涨幅，要收在自己 200 日均线上方、14 天 RSI "
        "不到 80，取涨得最多的五个，一共八成仓。候选是 Ken French 网站的 49 个行业组合，加大盘自己。「闸」是规则里的一条："
        "大盘收在自己 200 日均线下方的日子，仓位乘 0.3。对照是每天拿和规则一样多的仓位、全放大盘，换仓收同样的成本"
        "（每次换手 0.05%），所以比的只是「挑哪几个」，不比仓位。「多赚」= 规则当天的收益减对照当天的收益。成交算两种："
        "当天收盘定了就成交，和晚一天成交；每个数都取对规则不利的那一种。")
    out.append("")
    out.append(
        f"怎么读这几个数：「t」是平均数除以它自己的误差；每天的多赚前后有牵连，误差按 {LAGS} 天的牵连修正过。t 不到 2，"
        "就当这个平均数和 0 分不开。「夏普」是每天收益的平均除以它的波动、再折成一年，越高表示同样的颠簸换来的收益越多；"
        "这里不减无风险利率，规则和对照同一种算法。")
    out.append("")
    c0, rk = V["cost0"], rep["random"]
    cost_year = desc["turnover_year"] * rep["params"]["cost"]
    why = (f"钱去了哪：不算成本，规则每年比对照{more(c0['same']['all']['ann_excess'])}（当天收盘成交）/ "
           f"{more(c0['late']['all']['ann_excess'])}（晚一天成交），{n_span} 段里正的有 {c0['read']['positive']} 段。"
           f"规则一年买卖合计是账户的 {desc['turnover_year']:.0f} 倍（买和卖各算一次），按每次 0.05% 算，每年 "
           f"{cost_year * 100:.2f} 个点；对照只在总仓位变的时候换，一年 {desc['exposure_turnover_year']:.1f} 倍，"
           f"每年 {desc['exposure_turnover_year'] * rep['params']['cost'] * 100:.2f} 个点。"
           f"和「同样的日程、随便抽行业」的 {rk['n']:,} 个版本比，规则{place(rk['same'][0], rk['n'])}"
           f"（当天收盘成交）/ {place(rk['late'][0], rk['n'])}（晚一天成交）。")
    if c0["read"]["mean"] > 0 and not L["pass_full"] and max(rk["same"][0]["top_pct"], rk["late"][0]["top_pct"]) <= 5:
        why += "也就是说：挑出来的行业比随便抽的强，也比大盘强一点，但强出来的那一点不够付它自己的换手。"
    out.append(why)
    out.append("")
    go = {STANDS: "去向（事先写的）：主账户不动，回头查为什么同一套挑法放到当时的个股上不行。",
          GONE: "去向（事先写的）：当没有办。和实验 15（2018–2026 当时的名单，没跑赢 SPY）合起来算两次，写成一条建议——"
                "主账户正股换成「大盘加同一道闸」试 60 个交易日——放进用户回来后的第一份摘要，由用户定。这里不自己换。",
          NONE_: "去向（事先写的）：和实验 15（2018–2026 当时的名单，没跑赢 SPY）合起来算两次，写成一条建议——"
                 "主账户正股换成「大盘加同一道闸」试 60 个交易日——放进用户回来后的第一份摘要，由用户定。这里不自己换。",
          ODD: "去向：按没过算，和「以前有、现在没了」「没有」同样办——和实验 15 合起来写成一条建议，由用户定。这里不自己换。"}[verdict]
    mv = V["measured"]
    out.append(
        f"**补（这一页写完之后量的）：真实成本只有假设的三分之一。**主账户买卖正股，每边真实多付 {MEASURED * 100:.3f}%，不是 0.05%"
        f"（`research/2026-12-30-main-fillcost.md`）。照这个数重算，规则每年比对照{more(mv['same']['all']['ann_excess'])}（当天收盘成交，t {num(mv['same']['all']['t'])}）/ "
        f"{more(mv['late']['all']['ann_excess'])}（晚一天成交，t {num(mv['late']['all']['t'])}），五段里正的有 {mv['read']['positive']} 段，最后一段每年{more(mv['read']['last_mean'])}；"
        f"可是同样的颠簸换来的还是比对照少（最后一段夏普 {num(mv['read']['last_sharpe_rule'])} 对 {num(mv['read']['last_sharpe_ctrl'])}）。"
        f"判词照写线时的 0.05%，不改；照量到的数，t 取差的是 {num(mv['read']['t'])}，也没到 {T_MIN:g}。但「成本全吃光」这句话只在 0.05% 下成立。")
    out.append("")
    out.append(go)
    out.append("")
    guess = ("事先的预感是「全段多半过，最后一段多半过不了」："
             + ("前一半" + ("对了" if L["pass_full"] else "猜错了") + "，后一半" + ("猜错了" if L["pass_last"] else "对了") + "。"))
    out.append(f"事先写的线和口径在 `notes/experiments.md` 待做 42 和记录表 12-29 晚那一行，都是算之前写的，照做没有改。{guess}"
               "只研究：不下单，不改配置。")
    out += ["", "## 三条线", "",
            "每个数两种成交时刻各算一遍，取对规则不利的那个。「每年多赚」= 每天多赚的平均 × 252，单位是个点（百分点）。", "",
            "| 线 | 量的是什么 | 当天收盘成交 | 晚一天成交 | 取差的 | 过没过 |", "|---|---|---|---|---|---|",
            f"| ① | 全段平均每年多赚 > 0 | {pts(S['all']['ann_excess'], 4)} | {pts(T['all']['ann_excess'], 4)} | {pts(L['mean'], 4)} | {yes(L['pass_full_mean'])} |",
            f"| ① | 全段的 t ≥ {T_MIN:g} | {num(S['all']['t'])} | {num(T['all']['t'])} | {num(L['t'])} | {yes(L['pass_full_t'])} |",
            f"| ② | {n_span} 段里至少 {MIN_SPANS} 段多赚 > 0 | {pos['same']} 段 | {pos['late']} 段 | {L['positive']} 段（每段先取差的） | {yes(L['pass_spans'])} |",
            f"| ③ | 最后一段平均每年多赚 > 0 | {pts(S['spans'][-1]['ann_excess'], 4)} | {pts(T['spans'][-1]['ann_excess'], 4)} | {pts(L['last_mean'], 4)} | {yes(L['pass_last_mean'])} |",
            f"| ③ | 最后一段夏普比对照高（规则 / 对照） | {num(S['spans'][-1]['rule']['sharpe'], 3)} / {num(S['spans'][-1]['ctrl']['sharpe'], 3)} | "
            f"{num(T['spans'][-1]['rule']['sharpe'], 3)} / {num(T['spans'][-1]['ctrl']['sharpe'], 3)} | "
            f"{num(L['last_sharpe_rule'], 3)} / {num(L['last_sharpe_ctrl'], 3)} | {yes(L['pass_last_sharpe'])} |", ""]
    out.append(f"判词：{'全段过' if L['pass_full'] else '全段没过'}"
               + ("" if not L["pass_full"] else f"，最后一段{'过' if L['pass_last'] else '没过'}，五段{'够' if L['pass_spans'] else '不够'}四段")
               + f" →「{verdict}」。" + ("全段没过的时候，后面两条不改变判词，照样列出来。" if not L["pass_full"] else ""))
    out += ["", "## 五段", "",
            "按收益落在哪天分段。t 只有全段那一个在线里，各段的 t 只是给个大小。", "",
            "| 段 | 交易日 | 当天收盘成交：每年多赚 | t | 晚一天成交：每年多赚 | t | 取差的 | 正不正 |", "|---|---|---|---|---|---|---|---|"]
    for i in range(n_span):
        a, b = S["spans"][i], T["spans"][i]
        out.append(f"| {a['span']} | {a['days']:,} | {pts(a['ann_excess'], 4)} | {num(a['t'])} | {pts(b['ann_excess'], 4)} | {num(b['t'])} | "
                   f"{pts(L['spans'][i], 4)} | {'正' if L['spans'][i] > 0 else '负'} |")
    out.append(f"| 全段 | {S['all']['days']:,} | {pts(S['all']['ann_excess'], 4)} | {num(S['all']['t'])} | {pts(T['all']['ann_excess'], 4)} | "
               f"{num(T['all']['t'])} | {pts(L['mean'], 4)} | {'正' if L['mean'] > 0 else '负'} |")
    out += ["", "规则和对照各自的样子（年化是连乘出来的；「多赚的波动」是每天多赚的波动折成一年）：", "",
            "| 段 | 成交 | 规则年化 | 对照年化 | 规则夏普 | 对照夏普 | 规则最深回撤 | 对照最深回撤 | 多赚的波动 | 多赚 > 0 的日子 |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for i in range(n_span + 1):
        for key, label, _ in TIMINGS:
            c = M[key]["all"] if i == n_span else M[key]["spans"][i]
            out.append(f"| {'全段' if i == n_span else c['span']} | {label} | {pc(c['rule']['ann'], 2)} | {pc(c['ctrl']['ann'], 2)} | "
                       f"{num(c['rule']['sharpe'], 3)} | {num(c['ctrl']['sharpe'], 3)} | {pc(c['rule']['mdd'])} | {pc(c['ctrl']['mdd'])} | "
                       f"{pc(c['vol_excess'])} | {pc(c['up_share'])} |")
    F = rep["files"]
    out += ["", "## 规则在这份数据上是什么样子", "",
            f"- 数据：{day(F['first'])} 到 {day(F['last'])}，{F['rows']:,} 个交易日，{F['industries']} 个行业（按市值加权那一块）。"
            f"第一天就有数的 {F['industries_from_day_one']} 个，其余的后来才有；全表没有数的格子 {F['missing_values']:,} 个。",
            f"- 计入的第一天 {day(D['first'])}，最后一天 {day(D['last'])}，{D['counted']:,} 个交易日。规则第一次有仓位是 "
            f"{day(D['first_weight_day'])}（那时只有大盘够数）。",
            f"- 候选平均 {desc['candidates_avg']:.1f} 个（最少 {desc['candidates_min']} 个，含大盘）。",
            f"- 平均拿 {desc['names_avg']:.2f} 个；拿满五个的日子 {pc(desc['full_share'])}，一个都没有的日子 {pc(desc['empty_share'])}。",
            f"- 平均仓位 {pc(desc['exposure_avg'])}。闸合上（大盘在 200 日线下方）的日子占 {pc(desc['gate_share'])}。",
            f"- 换手：规则一年买卖合计是账户的 {desc['turnover_year']:.1f} 倍（买和卖各算一次），对照 {desc['exposure_turnover_year']:.2f} 倍。"
            f"规则一共新买进 {rk['entries']:,} 次。",
            f"- 大盘自己被挑中的日子：{pc(desc['mkt_share'], 2)}。",
            f"- 拿着的行业第二天没有数（那天记 0）：当天收盘成交 {S['gaps']} 次，晚一天成交 {T['gaps']} 次。",
            "", "每段里拿得最久的五个（占那一段交易日的比例；行业名是原文件里的缩写）：", "",
            "| 段 | 拿得最久的五个 | 平均拿几个 | 平均仓位 | 闸合上的日子 | 一年换手（倍） |", "|---|---|---|---|---|---|"]
    for s in desc["spans"]:
        out.append(f"| {s['span']} | {'、'.join(f'{name_cn(a)} {pc(b, 0)}' for a, b in s['top'])} | {s['names_avg']:.2f} | "
                   f"{pc(s['exposure_avg'])} | {pc(s['gate_share'])} | {s['turnover_year']:.1f} |")
    out += ["", "## 只描述，不当线", "", "下面每一张都是算完以后看的，只用来看上面的结论靠不靠得住，不拿来当规则，也不进判词。", "",
            "### a. 成本、闸、取几个", "",
            "「取差的」和上面一样：两种成交时刻里对规则不利的那个。不设闸那一行，对照拿的是不设闸的规则自己的仓位。", "",
            "| 做法 | 全段每年多赚（当天 / 晚一天） | t（当天 / 晚一天） | 五段取差的 | 正的段数 | 最后一段夏普（规则 / 对照，取差的） | 平均仓位 | 一年换手（倍） |",
            "|---|---|---|---|---|---|---|---|"]
    for v in VARIANTS:
        R, dd = V[v], rep["describe"][WALK_OF[v] if WALK_OF[v] in rep["describe"] else "main"]
        out.append(f"| {VARIANT_NAME[v]} | {pts(R['same']['all']['ann_excess'])} / {pts(R['late']['all']['ann_excess'])} | "
                   f"{num(R['same']['all']['t'])} / {num(R['late']['all']['t'])} | {' / '.join(pts(x) for x in R['read']['spans'])} | "
                   f"{R['read']['positive']} | {num(R['read']['last_sharpe_rule'], 3)} / {num(R['read']['last_sharpe_ctrl'], 3)} | "
                   f"{pc(dd['exposure_avg'])} | {dd['turnover_year']:.1f} |")
    t10 = rep["describe"]["top10"]
    out += ["", f"取前十那一版平均拿 {t10['names_avg']:.2f} 个，大盘被挑中的日子 {pc(t10['mkt_share'], 2)}，"
                f"拿着的行业第二天没有数 {V['top10']['same']['gaps']} 次（当天收盘成交）/ {V['top10']['late']['gaps']} 次（晚一天成交）。",
            "", "### b. 同样的日程，随便抽行业", "",
            f"{rk['n']:,} 个随机版本：仓位、日程、换手和规则一模一样，只换名字——规则每买进一个新的，就从当天的候选里、手上没有的"
            "里头随便抽一个占它的位置，规则卖它就跟着卖。成本和对照都和规则的一样，所以差别只在名字。"
            "「赢了几个」= 每年多赚比规则低的随机版本有几个。", "",
            "| 段 | 成交 | 规则每年多赚 | 赢了几个 | 排在哪 | 随机版本的中位数 | 随机版本 5%–95% |", "|---|---|---|---|---|---|---|"]
    for i in range(n_span + 1):
        for key, label, _ in TIMINGS:
            x = rk[key][0] if i == n_span else rk[key][i + 1]
            out.append(f"| {'全段' if i == n_span else x['span']} | {label} | {pts(x['rule'])} | {x['beaten']:,} | {place(x, rk['n'])} | "
                       f"{pts(x['median'])} | {pts(x['p05'])} 到 {pts(x['p95'])} |")
    low = [f"{x['span']} {label}（赢了 {x['beaten']:,} 个）" for i in range(1, n_span + 1) for key, label, _ in TIMINGS
           for x in [rk[key][i]] if x["beaten"] < rk["n"] / 2]
    out += ["", "随机版本付和规则一样多的换手成本，只是名字是随便抽的。"
            + (f"规则赢不到一半随机版本的格子：{'、'.join(low)}。" if low else "每一段、两种成交时刻，规则都赢了一半以上的随机版本。")]
    fd = rep["first_day"]
    out += ["", "### c. 两种成交时刻差在哪", "",
            "两种成交时刻拿的是同一串仓位，只差一天：当天收盘成交吃到的是「刚买进的行业第一天」，晚一天成交吃不到这一天，"
            "换成了「刚卖掉的行业后一天」。下面是这两种日子里，那个行业比大盘多涨多少（平均，一天，个基点 = 万分之一；不扣成本）。", "",
            "| 段 | 刚买进的第一天 | 次数 | 刚卖掉的后一天 | 次数 | 一直拿着的日子 | 次数 |", "|---|---|---|---|---|---|---|"]
    for x in fd:
        out.append(f"| {x['span']} | {bp(x['added'])} | {x['added_n']:,} | {bp(x['dropped'])} | {x['dropped_n']:,} | "
                   f"{bp(x['stayed'])} | {x['stayed_n']:,} |")
    if "regress" in rep:
        out += ["", "### d. 和四个公开因子的关系", "",
                "把每天的多赚对四个因子当天的值做回归：大盘（减无风险利率）、大小（小公司减大公司）、便宜（便宜的减贵的）、动量"
                "（过去一年涨得多的减涨得少的），都是 Ken French 网站的日数据。系数 = 因子每涨 1 个点，多赚跟着动多少。"
                "「截距」= 四个因子都解释不了的那一部分，折成每年；它的 t 和上面的 t 同一种算法。", "",
                "| 段 | 成交 | 截距（每年，个点） | 截距的 t | 大盘 | 大小 | 便宜 | 动量 | 动量的 t | 解释了多少（R²） |", "|---|---|---|---|---|---|---|---|---|---|"]
        for i in range(n_span + 1):
            for key, label, _ in TIMINGS:
                x = rep["regress"][key]["all"] if i == n_span else rep["regress"][key]["spans"][i]
                out.append(f"| {'全段' if i == n_span else x['span']} | {label} | {pts(x['alpha_ann'])} | {num(x['alpha_t'])} | {num(x['mktrf'], 3)} | "
                           f"{num(x['smb'], 3)} | {num(x['hml'], 3)} | {num(x['mom'], 3)} | {num(x['t_mom'])} | {pc(x['r2'])} |")
        ra = rep["regress"]
        a1, a2 = ra["same"]["all"], ra["late"]["all"]
        out += ["", f"读法（两个数 = 当天收盘成交 / 晚一天成交）：全段里，多赚对动量因子的系数是 {num(a1['mom'], 2)} / {num(a2['mom'], 2)}"
                    f"（t {num(a1['t_mom'])} / {num(a2['t_mom'])}），对大小 {num(a1['smb'], 2)} / {num(a2['smb'], 2)}"
                    f"（t {num(a1['t_smb'])} / {num(a2['t_smb'])}），对便宜 {num(a1['hml'], 2)} / {num(a2['hml'], 2)}"
                    f"（t {num(a1['t_hml'])} / {num(a2['t_hml'])}），对大盘 {num(a1['mktrf'], 2)} / {num(a2['mktrf'], 2)}"
                    f"（t {num(a1['t_mktrf'])} / {num(a2['t_mktrf'])}）。把这四样拿掉以后剩下的截距是每年 "
                    f"{pts(a1['alpha_ann'])}（t {num(a1['alpha_t'])}）/ {pts(a2['alpha_ann'])}（t {num(a2['alpha_t'])}）。"
                    "因子本身不扣成本，规则扣了。"]
    if "cross_check" in rep:
        cc = rep["cross_check"]
        out += ["", "### e. 另写一遍核对", "",
                f"不调用引擎、另写了一遍同样的规则，逐天对仓位：线里用的那一版 {cc['main']} 天不一样，不设闸 {cc['nogate']} 天，"
                f"取前十 {cc['top10']} 天（共 {F['rows']:,} 天）。随机版本那套算法喂回规则自己的名字，得回规则自己的收益（程序里每次都对）。"]
    out += ["", "## 读法里没写清、照不利的那边定的", ""] + [f"- {x}" for x in rep["choices"]]
    out += ["", "## 不足", ""] + [f"- {x}" for x in rep["limits"]]
    out += ["", "## 怎么重跑", "",
            "`python3 -m hero.research_industry_rule`（写这一页和同名的 .json）、`--check`（重算、和两个文件逐字对，不写）、"
            "`--selftest`（先拿编的数据试：埋一个一直涨的行业要找得到、纯噪音要亏掉成本、不偷看未来、缺数的行业要等满 252 天、"
            "晚一天那一版等于仓位挪一天、手算的 t、对照的仓位和规则一样；再对真文件的行数、日期、分块）。"
            "数据是 Ken French 网站的三个文件，放在不进仓库的 `research/french-cache/`，没有就自己下；文件有版权，"
            "仓库里只写结果和统计数，不写原始的每日数据。离线，不下单，不改配置。", ""]
    return "\n".join(out)


# ---- made-up data ----
def weekdays(n: int, start: str = "19270103") -> list[str]:
    import datetime as dt
    d = dt.date(int(start[:4]), int(start[4:6]), int(start[6:]))
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d += dt.timedelta(days=1)
    return out


def synth(n: int = 1500, k: int = 8, seed: int = 1, vol: float = 0.01, winner: float | None = None,
          winner_vol: float = 0.01, mkt_own: bool = False) -> Data:
    """k industries of pure noise; with `winner`, one more (`WIN`) that drifts up by that much a day with its own
    noise. MKT is the plain average of the industries, or its own noise when mkt_own."""
    rng = random.Random(seed)
    ind = {f"N{j:02d}": [rng.gauss(0.0, vol) for _ in range(n)] for j in range(k)}
    if winner is not None:
        ind["WIN"] = [rng.gauss(winner, winner_vol) for _ in range(n)]
    if mkt_own:
        mkt = [rng.gauss(0.0, vol) for _ in range(n)]
    else:
        mkt = [sum(ind[s][t] for s in ind) / len(ind) for t in range(n)]
    return Data(weekdays(n), ind, mkt)


def slow_random(data: Data, W: list[dict], bounds: list, rng: random.Random) -> dict[str, list[float]]:
    """simulate() the slow way, day by day, for the self-test: the same draws, the sums by plain addition."""
    n = len(data.dates)
    d0, d1 = bounds[0][1], bounds[-1][2]
    acc = {key: [0.0] * (len(bounds) + 1) for key, _, _ in TIMINGS}
    slot, prev = {}, set()
    for t in range(n):
        now = set(W[t])
        for s in sorted(prev - now):
            del slot[s]
        cand = data.cands(t)
        for s in sorted(now - prev):
            mine = set(slot.values())
            while True:
                q = cand[int(rng.random() * len(cand))]
                if q not in mine:
                    break
            slot[s] = q
        prev = now
        if len(set(slot.values())) != len(slot) or set(slot) != now:
            raise AssertionError("a random version held a name twice or lost a slot")
        for key, _, lag in TIMINGS:
            d = t + lag
            if d0 <= d < d1:
                k = next(i for i, (_, a, b) in enumerate(bounds, 1) if a <= d < b)
                for s, q in slot.items():
                    r = data.ret[q][d]
                    if r is not None:
                        acc[key][k] += W[t][s] * r
    return acc


SYN_SPANS = (("一", "19280101", "19281231"), ("二", "19290101", "19291231"), ("三", "19300101", "19301231"),
             ("四", "19310101", "19311231"), ("五", "19320101", "19991231"))


def _row(ann: float, t: float, spans: list[float], sr: float, sc: float) -> dict:
    return {"all": {"ann_excess": ann, "t": t},
            "spans": [{"ann_excess": x, "rule": {"sharpe": sr}, "ctrl": {"sharpe": sc}} for x in spans]}


def selftest(real: bool = True, cache: Path = CACHE) -> int:
    bad: list[str] = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{'  ' + note if note else ''}")
        if not cond:
            bad.append(name)

    # 1  a planted winner is found and pays
    data = synth(1500, 20, seed=3, vol=0.004, winner=0.003)
    rep = build(data, 1, n_random=100, seed=7, spans=SYN_SPANS)
    W = rep["_weights"]["main"]
    d0 = span_bounds(data.dates, SYN_SPANS)[0][1]
    share = sum(1 for w in W[d0:] if "WIN" in w) / (len(W) - d0)
    ex = [rep["variants"]["main"][k]["all"]["ann_excess"] for k in ("same", "late")]
    ok("埋一个一直涨的行业：拿着它的日子超过六成，两种成交时刻多赚都 > 0", share > 0.6 and min(ex) > 0,
       f"拿着 {share:.0%}，每年多赚 {ex[0]:+.1%} / {ex[1]:+.1%}")
    ok("另写的一遍规则和引擎逐天一样（编的数据，三种做法）", all(v == 0 for v in rep["cross_check"].values()),
       str(rep["cross_check"]))
    top = rep["random"]["same"][0]["top_pct"]
    ok("埋了赢家：规则排在随便抽的前 10% 以内", top <= 10, f"前 {top:.0f}%")

    # 2  pure noise loses the cost
    noise = synth(6000, 10, seed=11, vol=0.002, mkt_own=True)
    Wn = walk(noise, GEN5, MKT)
    bn = span_bounds(noise.dates, (("all", "19280101", "20991231"),))
    turn, expo, dexpo = turnover(Wn)
    for key, _, lag in TIMINGS:
        bk = book(noise, Wn, backtest.COST, lag)
        a, b = bn[0][1], bn[0][2]
        nw = nw_mean([bk["rule"][d] - bk["ctrl"][d] for d in range(a, b)])
        drag = backtest.COST * sum(turn[d - lag] - dexpo[d - lag] for d in range(a, b)) / (b - a)
        ok(f"纯噪音（{key}）：多赚的平均在「负的成本」附近（3 个误差以内），而且成本 > 0、平均 < 0",
           abs(nw["mean"] + drag) < 3 * nw["se"] and drag > 0 and nw["mean"] < 0,
           f"平均 {nw['mean'] * 252:+.2%}/年，成本 {-drag * 252:+.2%}/年，误差 {nw['se'] * 252:.2%}")

    # 3  no look-ahead: cut the data at a day, the weights up to that day do not change
    cutd = 900
    cut = Data(data.dates[: cutd + 1], {s: data.ret[s][: cutd + 1] for s in data.names}, data.ret[MKT][: cutd + 1])
    ok("不偷看未来：把数据截到某一天，到那天为止的仓位一个不变", walk(cut, GEN5, MKT) == W[: cutd + 1])
    other = synth(1500, 20, seed=99, vol=0.004, winner=0.003)
    mixed = Data(data.dates, {s: data.ret[s][: cutd + 1] + other.ret[s][cutd + 1:] for s in data.names},
                 data.ret[MKT][: cutd + 1] + other.ret[MKT][cutd + 1:])
    Wm = walk(mixed, GEN5, MKT)
    ok("不偷看未来：把那天以后的数据换掉，到那天为止的仓位一个不变，之后的变了", Wm[: cutd + 1] == W[: cutd + 1] and Wm != W)

    # 4  a missing value keeps an industry out for 252 days, and a held name without a value earns 0 and is counted
    m = next(t for t in range(600, 1200) if "WIN" in W[t - 1] and "WIN" in W[t - 2])
    holed = Data(data.dates, {s: (data.ret[s][:m] + [None] + data.ret[s][m + 1:]) if s == "WIN" else data.ret[s]
                              for s in data.names}, data.ret[MKT])
    Wh = walk(holed, GEN5, MKT)
    out_days = [t for t in range(m, m + MIN_RUN) if "WIN" in holed.cands(t) or "WIN" in Wh[t]]
    ok("缺一天数：这个行业接下来 252 天不是候选，第 253 天回来", not out_days and "WIN" in holed.cands(m + MIN_RUN)
       and "WIN" not in holed.cands(m + MIN_RUN - 1) and Wh[:m] == W[:m])
    g1, g2 = book(holed, Wh, backtest.COST, 1), book(holed, Wh, backtest.COST, 2)
    ok("拿着的行业第二天没有数：那天记 0，并且数了出来（两种成交时刻）", [m, "WIN"] in g1["gaps"] and [m, "WIN"] in g2["gaps"]
       and abs(g1["rule"][m] - (sum(wt * holed.ret[s][m] for s, wt in Wh[m - 1].items() if s != "WIN")
                                - backtest.COST * g1["turn"][m - 1])) < 1e-15)
    short = Data(data.dates, {s: ([None] * 300 + data.ret[s][300:]) if s == "N00" else data.ret[s] for s in data.names},
                 data.ret[MKT])
    ok("晚出现的行业：有数的第 252 天才是候选", "N00" not in short.cands(300 + MIN_RUN - 2) and "N00" in short.cands(300 + MIN_RUN - 1))
    try:
        parse_ok = _value(" -99.99") is None and _value("-999") is None and abs(_value("  -0.07") + 0.0007) < 1e-15
    except ValueError:
        parse_ok = False
    ok("−99.99 和 −999 读成没有数", parse_ok)

    # 5  one day late = the same weights moved one day
    moved = [{}] + W[:-1]
    a1, a2 = book(data, moved, backtest.COST, 1), book(data, W, backtest.COST, 2)
    ok("晚一天那一版 = 同样的仓位整体挪后一天", a1["rule"][2:] == a2["rule"][2:] and a1["ctrl"][2:] == a2["ctrl"][2:]
       and a2["rule"][:2] == [0.0, 0.0])

    # 6  Newey-West by hand: x = 1, 3, 2, 6 -> e = -2, 0, -1, 3; sum e^2 = 14; lag-1 products -3; lag-2 products 2
    h1, h2 = nw_mean([1.0, 3.0, 2.0, 6.0], 1), nw_mean([1.0, 3.0, 2.0, 6.0], 2)
    ok("手算的 Newey-West：滞后 1 → 误差 √11/4，滞后 2 → 误差 √(34/3)/4",
       abs(h1["se"] - math.sqrt(11) / 4) < 1e-12 and abs(h2["se"] - math.sqrt(34 / 3) / 4) < 1e-12
       and abs(h1["t"] - 3 / (math.sqrt(11) / 4)) < 1e-12)
    rng = random.Random(5)
    xs = [rng.gauss(0.1, 1) for _ in range(400)]
    x1, x2 = [rng.gauss(0, 1) for _ in range(400)], [rng.gauss(0, 1) for _ in range(400)]
    o = ols_hac(xs, [])
    exact = ols_hac([1 + 2 * a - 3 * b for a, b in zip(x1, x2)], [x1, x2])
    ok("回归：只有常数项时和上面的平均、误差一样；编好的系数原样找回", abs(o["se"][0] - nw_mean(xs)["se"]) < 1e-12
       and abs(o["beta"][0] - nw_mean(xs)["mean"]) < 1e-12 and max(abs(a - b) for a, b in zip(exact["beta"], [1, 2, -3])) < 1e-9)

    # 7  the control carries exactly the rule's exposure, day by day and for both timings
    worst = 0.0
    for key, _, lag in TIMINGS:
        bk = book(data, W, backtest.COST, lag)
        for d in range(lag, len(data.dates)):
            e = sum(W[d - lag].values())
            e_before = sum(W[d - lag - 1].values()) if d - lag >= 1 else 0.0
            worst = max(worst, abs(bk["ctrl"][d] - (e * data.ret[MKT][d] - backtest.COST * abs(e - e_before))))
    ok("对照每天的仓位和规则一模一样，成本按总仓位的变动收", worst < 1e-15, f"最大差 {worst:.1e}")

    # 8  the engine's own backtest gives the same line (no missing values, from a day when every name is a candidate)
    start = 300
    closes = {s: data.px[s] for s in data.names + [MKT]}
    eng = backtest.run(closes, GEN5, MKT, MAX_POS, start, len(data.dates))
    bk = book(data, W, backtest.COST, 1)
    mine = bk["rule"][start + 1:]
    mine[0] += backtest.COST * (bk["turn"][start] - bk["expo"][start])       # the engine starts from cash on that day
    mine_path = path(mine)
    ok("引擎自带的回测（backtest.run）给出同一条收益线", abs(mine_path["total"] - eng["total_return"]) < 1e-9
       and abs(mine_path["sharpe"] - eng["sharpe"]) < 1e-9 and eng["days"] == len(mine),
       f"总收益 {eng['total_return']:+.4%} 对 {mine_path['total']:+.4%}")

    # 9  the random machinery: the fast sums equal the slow day-by-day ones; fed the rule's own names it is the rule
    bounds = span_bounds(data.dates, SYN_SPANS)
    su = random_setup(data, W, bounds)
    fast, slow = simulate(su, random.Random(123)), slow_random(data, W, bounds, random.Random(123))
    gap = max(abs(fast[k][i] - slow[k][i]) for k in fast for i in range(1, len(bounds) + 1))
    ok("随便抽：快的算法和一天一天慢慢加的结果一样", gap < 1e-12, f"最大差 {gap:.1e}")
    own = simulate(su, None)
    gross = [math.fsum(bk["rule"][d] + backtest.COST * bk["turn"][d - 1] for d in range(a, b)) for _, a, b in bounds]
    ok("随便抽：喂回规则自己的名字，得回规则自己的收益", max(abs(x - y) for x, y in zip(gross, own["same"][1:])) < 1e-12)
    flat = Data(data.dates, {s: data.ret[MKT] for s in data.names}, data.ret[MKT])
    rf = build(flat, 1, n_random=20, seed=1, spans=SYN_SPANS, cross=False)
    ok("所有行业都和大盘一模一样：随机版本和规则分不出来", all(x["beaten"] == 0 and abs(x["median"] - x["rule"]) < 1e-12
                                         for x in rf["random"]["same"]))

    # 10 the verdict wording
    five = [0.01] * 5
    cases = [(judge({"same": _row(0.02, 3.0, five, 1.0, 0.8), "late": _row(0.01, 2.0, five, 0.9, 0.8)})["verdict"], STANDS),
             (judge({"same": _row(0.02, 3.0, five, 1.0, 0.8), "late": _row(0.01, 1.99, five, 0.9, 0.8)})["verdict"], NONE_),
             (judge({"same": _row(0.02, 3.0, five, 1.0, 0.8), "late": _row(-0.01, 3.0, five, 0.9, 0.8)})["verdict"], NONE_),
             (judge({"same": _row(0.02, 3.0, five, 1.0, 0.8), "late": _row(0.01, 2.5, [0.01] * 4 + [-0.01], 0.9, 0.8)})["verdict"], GONE),
             (judge({"same": _row(0.02, 3.0, five, 0.85, 0.8), "late": _row(0.01, 2.5, five, 0.9, 0.86)})["verdict"], GONE),
             (judge({"same": _row(0.02, 3.0, [-0.01, -0.01, 0.01, 0.01, 0.01], 1.0, 0.8),
                     "late": _row(0.01, 2.5, five, 0.9, 0.8)})["verdict"], ODD),
             (judge({"same": _row(0.02, 3.0, [-0.01, 0.01, 0.01, 0.01, 0.01], 1.0, 0.8),
                     "late": _row(0.01, 2.5, [0.01, -0.01, 0.01, 0.01, 0.01], 0.9, 0.8)})["verdict"], ODD)]
    ok("判词：三句话各一种，t 取差的，段数每段取差的，夏普拿规则低的对对照高的", all(a == b for a, b in cases),
       " ".join(a for a, _ in cases))

    # 11 the block reader stops where the equal-weighted block starts
    made = "\n".join(["made up", "", f"  {VW_TITLE}", ",Aa,Bb", "19270103,   1.00, -99.99", "19270104,  -0.50,   2.00", "",
                      f"  {EW_TITLE}", ",Aa,Bb", "19270103,   9.00,   9.00", "19270104,   9.00,   9.00", "", "Copyright"])
    pi = parse_industries(made)
    fd, fc = parse_factors("x\n\n,Mkt-RF,SMB,HML,RF\n19270103,  0.10, 0.20, -0.30, 0.01\n\nCopyright", ("Mkt-RF", "SMB", "HML", "RF"))
    ok("读文件：只读按市值加权那一块，读到等权那一块的标题为止", pi["dates"] == ["19270103", "19270104"]
       and pi["cols"] == {"Aa": [0.01, -0.005], "Bb": [None, 0.02]} and pi["next_title"] == EW_TITLE
       and fd == ["19270103"] and fc["HML"] == [-0.003])

    if real:
        try:
            rd, info = load(cache)
        except Exception as e:                                         # no files and no network: say so, fail
            ok("真文件读得到", False, repr(e))
            rd = None
        if rd is not None:
            ok("真文件：26,360 行，1926-07-01 到 2026-10-30，49 个行业", all(info[k] == v for k, v in EXPECT.items()),
               f"{info['rows']} 行，{info['first']}–{info['last']}，{info['industries']} 个")
            ok("真文件：按市值加权那一块读完，紧接着就是等权那一块的标题", info["next_title"] == EW_TITLE)
            ok("真文件：动量因子的日子都在大盘的日子里，最后一天相同", info["mom_last"] == info["last"]
               and sum(1 for x in rd.fac["mom"] if x is not None) <= info["mom_rows"])
            n = len(rd.dates)
            avg = []
            for d in range(n):
                vals = [rd.ret[s][d] for s in rd.names if rd.ret[s][d] is not None]
                avg.append(sum(vals) / len(vals))
            mk = rd.ret[MKT]
            ma, mm = sum(avg) / n, sum(mk) / n
            corr = (sum((a - ma) * (b - mm) for a, b in zip(avg, mk))
                    / math.sqrt(sum((a - ma) ** 2 for a in avg) * sum((b - mm) ** 2 for b in mk)))
            ok("真文件：49 个行业的平均和大盘每天的涨跌相关在 0.95 以上", corr > 0.95, f"{corr:.3f}")
            d0 = next(i for i, d in enumerate(rd.dates) if d >= COUNT_FROM)
            ok("真文件：1928 年第一个交易日之前有两天以上，那天的候选不少于 30 个", d0 >= 2 and len(rd.cands(d0)) >= 30,
               f"{rd.dates[d0]}，候选 {len(rd.cands(d0))} 个")
            w_some = walk(rd, GEN5, MKT, end=700)
            q_some = quick_weights(rd, GEN5, True, end=700)
            ok("真文件头 700 天：另写的一遍规则和引擎逐天一样", w_some == q_some and any(w_some))
    print("selftest " + ("OK" if not bad else f"FAILED: {len(bad)}"))
    return 1 if bad else 0


def diff_leaves(a, b, at: str = "") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        out = [f"{at}/{k}: only in one" for k in set(a) ^ set(b)]
        for k in a:
            if k in b:
                out += diff_leaves(a[k], b[k], f"{at}/{k}")
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return [f"{at}: length {len(a)} vs {len(b)}"]
        return [x for i, (u, v) in enumerate(zip(a, b)) for x in diff_leaves(u, v, f"{at}[{i}]")]
    return [] if a == b else [f"{at}: {a!r} vs {b!r}"]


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
        bad = diff_leaves(json.loads(js.read_text()), rep)
        if bad or mdp.read_text() != md:
            print(f"不一致：json 里 {len(bad)} 处" + ("" if mdp.read_text() == md else "，md 也不同"))
            for x in bad[:20]:
                print("  " + x)
            return 1
        print(f"OK（{took:.0f} 秒，{procs} 个进程）")
        return 0
    js.write_text(text)
    mdp.write_text(md)
    L = rep["lines"]
    print(f"全段每年多赚（取差的）{L['mean']:+.4%}，t {L['t']:.2f}；五段里正的 {L['positive']} 段；最后一段 {L['last_mean']:+.4%}，"
          f"夏普 {L['last_sharpe_rule']:.3f} 对 {L['last_sharpe_ctrl']:.3f} -> 「{rep['verdict']}」")
    if json.loads((ROOT / "config" / "strategy.json").read_text()).get("stocks") != GEN5:
        print("注意：config/strategy.json 的 stocks 已经不是这里写死的第 5 代参数")
    print(f"wrote {js.relative_to(ROOT)} and {mdp.relative_to(ROOT)}（{took:.0f} 秒，{procs} 个进程）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
