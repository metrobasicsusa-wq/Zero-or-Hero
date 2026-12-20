"""The main account's stock rule is backtested on a list picked today. What is left of the result on the list as
it stood at the time, and is the regime gate still worth having there?
(daily experiment 15, 12-19 evening; notes/experiments.md, 待做 21)

Generation 5 parameters, the engine as it is (momentum.target_weights untouched, backtest.COST x turnover), returns
realized 2018-01-08 .. 2026-11-27, halves split at 2021-12-31 / 2022-01-03 (experiments 8, 9, 13, 14). Pools:

  p1   the main account's 20 names today (research_evolve_persist.UNIVERSE), research/blackbox/prices.json. This is
       experiment 13 / 14's main universe and must reproduce their numbers before anything else is read.
  p2   every day: the names in the S&P 500 on that day that have a price on that day, plus SPY.
  p3   rebuilt on the first trading day of each month from data up to the previous trading day: of the members on
       that previous day, the 100 with the largest average dollar volume over their last 63 bars (unadjusted close
       >= $10, at least 252 real closes, one share class per company), plus SPY. Inside the month a name stops
       being a candidate on the day it leaves the index or has no price.
  p1b  (reported only) today's stocks in prices.json plus SPY, each from the day it has a price.
  p4   (reported only) the 10 ETFs of p1 plus the first 10 names of p3's list each month.

Membership: fja05680/sp500, "S&P 500 Historical Components & Changes (Updated).csv" (MIT licence, commit a2430f2a),
read from a local clone outside this repository; only the csv is read, none of its code is run or copied. The
list on a day is the last row dated on or before it; the file ends 2026-08-18 and that last row is carried on.
Prices: research/pit-cache/yahoo/<ticker>.json, raw Yahoo chart responses (adjusted close for returns, close x
volume for dollar volume; Yahoo's close and volume are both split-adjusted, so the product is dollars). The $10
floor needs the price as it traded: close x the splits that came later, from research/pit-cache/yahoo-splits/
(a small Yahoo request per name that the monthly ranking actually reaches; cached, fetched once).

A ticker in the list is mapped to a Yahoo series by RENAMES (the same company under a later ticker, written out by
hand below) or to nothing by UNUSABLE (Yahoo now serves another company under that ticker). Two tickers that map to
one series are one candidate. A name "has a price" on day t when its series has a real close on day t (not a
forward fill) and at least MIN_PRIOR real closes before it.

How a pool that changes is fed to the engine (`walk`): on day t every candidate's closes up to t (own life only,
gaps inside it forward-filled, last TAIL closes) go to momentum.target_weights with `held` = the names of the
previous day's weights; the weights earn close t -> close t + 1 less COST x turnover. A held name whose series has
no close after t earns 0 that day and is never a candidate again (counted and listed). The one-day-late version is
experiment 14's: the same weights paid one day later, turnover and cost staying with the weights that caused them.
The gate: jia = the engine as it is; yi = the gate off (momentum.is_bullish swapped in memory for the length of a
run, research_regime_gate's way); ji = yi x k per cell and version (research_regime_gate.same_risk). All pools read
the gate from the same SPY series (prices.json).

p1 runs from day WARMUP like research_evolve_persist.series. The changing pools start on RUN_FROM (2017-01-03) so
that the holdings on 2018-01-05 are the rule's own: with group_cap 2, yesterday's holdings take their group's slots
first, so `held` does change today's picks. Cells are cut by the day a return is realized on, as before.

The reading was fixed in notes/experiments.md before any number (READING below, copied) and is applied mechanically
on unrounded numbers. Exploration grade, record only: no orders, no config, no trading code changed.

Run: python3 -m hero.research_pit_pool             recompute, write research/2026-12-20-pit-pool.{json,md}
     python3 -m hero.research_pit_pool --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_pit_pool --selftest  made-up data first, then the checks on real prices
     options: --members <csv>  --delisted <csv>  --procs <n>
"""

from __future__ import annotations

import bisect
import csv
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from hero import backtest
from hero import research_evolve_knobs as K
from hero import research_evolve_persist as R
from hero import research_fill_lag as F
from hero import research_regime_gate as G
from hero.indicators import max_drawdown, sharpe
from hero.research_universe import ETFS, LOOKBACK_DV, MIN_PRICE, top_by_company
from hero.strategies import momentum

DAY, NAME = "2026-12-20", "pit-pool"            # the page's date is fixed, so a rerun writes the same bytes
PATH = R.ROOT / "research" / f"{DAY}-{NAME}.json"
NOTES = R.ROOT / "notes" / "experiments.md"
CACHE = R.ROOT / "research" / "pit-cache" / "yahoo"             # raw Yahoo chart responses, not in the repository
SPLITS = R.ROOT / "research" / "pit-cache" / "yahoo-splits"     # raw Yahoo split events, not in the repository
MEMBERS_CSV = Path("/home/user/fja05680/sp500/S&P 500 Historical Components & Changes (Updated).csv")
MEMBERS_SOURCE = {"repo": "fja05680/sp500", "licence": "MIT", "commit": "a2430f2a"}
DELISTED_CSV = Path("/home/user/quotelinks/us-delisted-companies/delisted_companies.csv")
DELISTED_SOURCE = {"repo": "quotelinks/us-delisted-companies", "licence": "CC BY 4.0", "commit": "eb0f8e91"}
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&period1=1420070400&period2=1795824000"
URL_SPLITS = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=3mo&period1=1420070400&period2=1795824000&events=split"
MIN_CACHE_FILES = 600                           # fewer than this: the cache is not there; do not rebuild it from here

GEN5 = G.GEN5                                   # {**R.BASE, **K.GEN5}
RUN_FROM = "2017-01-03"                         # the changing pools start here, a year before the first cell
MIN_PRIOR = 20                                  # real closes a series needs before day t to "have a price" on day t
MIN_HISTORY = 252                               # p3: real closes up to the day before the rebuild (hero/universe.py)
SIZE3, SIZE4 = 100, 10
MISSING_LINE = 0.25                             # reading, third item
MIN_CELLS = 3                                   # reading, second item
TOL = 2e-6                                      # the earlier pages keep 6 decimals
TOP_JUMPS = 8
VERSIONS = (("same", "原样"), ("late", "晚一天"))
SLICES = ("all", "1", "2")
SLICE_NAME = {"all": "全段", "1": "前半", "2": "后半"}
POOLS = (("p1", "池一", "今天的 20 只"), ("p2", "池二", "当时的标普 500"), ("p3", "池三", "当时成交额最大的 100 只"),
         ("p1b", "池一 b", "今天的 100 只股票"), ("p4", "池四", "10 只 ETF 加当时成交额最大的 10 只"))
POOL_NAME = {k: f"{a}（{b}）" for k, a, b in POOLS}
CELLS = (("p2_1", "p2", "1"), ("p2_2", "p2", "2"), ("p3_1", "p3", "1"), ("p3_2", "p3", "2"))
CELL_NAME = {"p2_1": "池二·前半", "p2_2": "池二·后半", "p3_1": "池三·前半", "p3_2": "池三·后半"}
LOWER_BOUND, NO_VERDICT = "偏乐观的下限", "不下结论"
LIST_MADE_IT, LIST_SMALL = "回头看的收益大半是名单带来的", "这一段里名单的影响不大"
ONLY_TODAY, UNCHANGED = "只在今天的名单上成立", "结论不变"
BOUGHT, FAILED_KIND, OTHER = "被买走", "倒掉", "其他 / 不知道"

# notes/experiments.md, the 12-19 evening row, "读法" column, verbatim (the checks compare it with the file)
READING = ("照待做 21 在 12-18 写死的三条，不改；**开跑前把原来没写清的补上，拿不准的都取对现有结论不利的那边**。**③ 先看**：任何一个月初，当时名单里拿不到价的超过四分之一 → 结果只标「偏乐观的下限」，①、② 都不下结论（原文没说按哪一天算，取最差的那个月初）。**①** 全段年化（按引擎原样、当天收盘成交）：池二或池三有一个 ≤ 池一的三分之二 →「回头看的收益大半是名单带来的」；都高于三分之二 →「这一段里名单的影响不大」。**②** 那道闸「甲 对 己」（实验 13 的叫法：现在的闸对波动一样的固定仓位，己 = 不设闸那条整条乘 k，每格各算）：原文写「池三里四格」，池三只有前后两半，今晚定成**池二、池三 × 前后两半 = 四格**；「赢」= 那一格甲的总收益高于己（实验 14 的算法）；当天收盘成交和晚一天成交各数一遍，**两版里赢得少的那一版为准**（实验 14 之后不能只看好看的那一版）：不到 3 格 → 闸的结论改成「只在今天的名单上成立」；3 格以上 → 结论不变。甲的最深回撤比己浅多少并排报，不进这条线（那是待做 27 的线）。只报、不设线的：池一 b（`prices.json` 里今天这 100 只股票加 SPY，有价的那天起才算候选）——和池三是同一条建池规则、一个用今天一个用当时；池四（10 只 ETF 加每月按同一规则取的当时成交额最大的 10 只）——主账户这 20 只的「当时版」；每个池子逐年的收益、去掉最好一年、同期 SPY 一直拿着；池二、池三持有过的票里后来离开指数的有几只、拿不到价的按「被买走 / 倒掉 / 其他」各几只（对 `quotelinks/us-delisted-companies` 的表，CC BY 4.0）。不许看了结果再改这几条。")

# The same company under a later ticker: old ticker -> (Yahoo ticker today, valid for days before `until` or
# always, a word Yahoo's company name must contain, what happened). Only renames: a company that was bought, or
# folded into a new one in which its holders were not the continuing majority, is not linked (NOT_LINKED).
RENAMES = {
    "ABC": ("COR", None, "Cencora", "AmerisourceBergen renamed Cencora, 2023"),
    "ADS": ("BFH", None, "Bread", "Alliance Data Systems renamed Bread Financial, 2022"),
    "ANTM": ("ELV", None, "Elevance", "Anthem renamed Elevance Health, 2022"),
    "ARNC": ("HWM", None, "Howmet", "Arconic Inc. renamed Howmet Aerospace, 2020 (the new Arconic Corp. was the spin-off)"),
    "BBT": ("TFC", None, "Truist", "BB&T renamed Truist on buying SunTrust, 2019; Yahoo's BBT is another bank today"),
    "BHGE": ("BKR", None, "Baker Hughes", "Baker Hughes, a GE company -> Baker Hughes Co., 2019"),
    "BK": ("BNY", None, "New York Mellon", "Bank of New York Mellon changed its ticker to BNY, 2026"),
    "BLL": ("BALL", None, "Ball", "Ball Corp. changed its ticker, 2022"),
    "CTL": ("LUMN", None, "Lumen", "CenturyLink renamed Lumen Technologies, 2020"),
    "DWDP": ("DD", None, "DuPont", "DowDuPont renamed DuPont de Nemours after spinning off Dow and Corteva, 2019"),
    "FB": ("META", None, "Meta", "Facebook renamed Meta Platforms, ticker changed 2022; Yahoo's FB is a fund today"),
    "FBHS": ("FBIN", None, "Fortune Brands", "Fortune Brands Home & Security renamed Fortune Brands Innovations, 2022"),
    "FI": ("FISV", None, "Fiserv", "Fiserv: FISV -> FI in 2023, back to FISV in 2025"),
    "FLT": ("CPAY", None, "Corpay", "FleetCor renamed Corpay, 2024"),
    "GPS": ("GAP", None, "Gap", "Gap Inc. changed its ticker, 2024"),
    "HCP": ("DOC", None, "Healthpeak", "HCP renamed Healthpeak (PEAK) 2019, ticker DOC from 2024"),
    "HFC": ("DINO", None, "Sinclair", "HollyFrontier became HF Sinclair, 2022"),
    "HRS": ("LHX", None, "L3Harris", "Harris renamed L3Harris on buying L3, 2019"),
    "IR": ("TT", "2020-03-03", "Trane", "Ingersoll-Rand plc renamed Trane Technologies, 2020; the ticker IR went to Gardner Denver (Ingersoll Rand Inc.)"),
    "JEC": ("J", None, "Jacobs", "Jacobs Engineering changed its ticker, 2019"),
    "KORS": ("CPRI", None, "Capri", "Michael Kors renamed Capri Holdings, 2019"),
    "LB": ("BBWI", None, "Bath", "L Brands renamed Bath & Body Works, 2021; Yahoo's LB is another company today"),
    "MMC": ("MRSH", None, "Marsh", "Marsh & McLennan changed its ticker, 2026"),
    "NLOK": ("GEN", None, "Gen Digital", "NortonLifeLock renamed Gen Digital, 2022"),
    "PEAK": ("DOC", None, "Healthpeak", "Healthpeak changed its ticker to DOC, 2024"),
    "PKI": ("RVTY", None, "Revvity", "PerkinElmer renamed Revvity, 2023"),
    "RE": ("EG", None, "Everest", "Everest Re renamed Everest Group, 2023"),
    "SYMC": ("GEN", None, "Gen Digital", "Symantec renamed NortonLifeLock 2019, Gen Digital 2022"),
    "TMK": ("GL", None, "Globe Life", "Torchmark renamed Globe Life, 2019"),
    "UTX": ("RTX", None, "RTX", "United Technologies renamed Raytheon Technologies on buying Raytheon, 2020"),
    "WLTW": ("WTW", None, "Willis", "Willis Towers Watson changed its ticker, 2022"),
    "WYND": ("TNL", None, "Travel", "Wyndham Worldwide -> Wyndham Destinations 2018 -> Travel + Leisure 2021"),
}
# Yahoo's series under this ticker is not the index member's: never read for it.
UNUSABLE = {
    "ANSS": "Ansys was bought by Synopsys in 2025; the ticker is a fund now",
    "APC": "Anadarko was bought by Occidental in 2019; the ticker is ARKO Petroleum now",
    "BBBY": "the old Bed Bath & Beyond left the index in 2017; the ticker was taken over by another company",
    "CSRA": "CSRA was bought by General Dynamics in 2018; the ticker is a fund now",
    "INFO": "IHS Markit was bought by S&P Global in 2022; the ticker is a fund now",
    "NFX": "Newfield was bought by Encana in 2019; the ticker is a fund now",
    "PARA": "Paramount Global merged into Paramount Skydance in 2025; Yahoo's PARA (from 2021-02) is Parabolic Technologies",
    "SATS": "Yahoo's SATS series starts 2026-10 under another company name",
    "SBNY": "Signature Bank failed in 2023-03; Yahoo only has the quotes from 2024-08 on",
    "SE": "Spectra Energy was bought by Enbridge in 2017; the ticker is Sea Ltd now",
    "SPLS": "Staples was taken private in 2017; the ticker is a fund now",
    "STI": "SunTrust was bought by BB&T in 2019; the ticker is another company now",
}
# A member's own ticker whose Yahoo series starts well after it joined the index, and why that is right.
KNOWN_LATE = {
    "FOX": "Twenty-First Century Fox until 2019-03 (bought by Disney, not linked); the series is the new Fox Corp.",
    "FOXA": "Twenty-First Century Fox until 2019-03 (bought by Disney, not linked); the series is the new Fox Corp.",
    "IR": "before 2020-03-03 the ticker is Ingersoll-Rand plc (RENAMES -> TT); the series is Ingersoll Rand Inc.",
}
# Looked at and left unlinked (the old holders did not simply keep the same company), for the page's "不足".
NOT_LINKED = {
    "PX": "Praxair -> Linde plc, 2018 (merger of equals into a new company; Yahoo's LIN carries Praxair's history)",
    "MYL": "Mylan -> Viatris, 2020 (combined with Pfizer's Upjohn into a new company; Yahoo's VTRS carries Mylan's history)",
    "WRK": "WestRock -> Smurfit Westrock, 2024 (merger into a new company)",
    "RTN": "Raytheon, bought by United Technologies, 2020", "LLL": "L3, bought by Harris, 2019",
}
# Renamed, but Yahoo has no rows under the later ticker either (so: no price). old -> the later tickers.
RENAMED_NO_DATA = {"COG": ("CTRA",), "CBS": ("VIAC", "PARA", "PSKY"), "VIAC": ("PARA", "PSKY"), "PARA": ("PSKY",),
                   "DISCA": ("WBD",), "DISCK": ("WBD",), "CDAY": ("DAY",)}
# Went under (hand-written, short): the equity was wiped out, whether before or after it left the index.
FAILED = {"SIVB": "Silicon Valley Bank, failed 2023-03", "SBNY": "Signature Bank, failed 2023-03",
          "FRC": "First Republic, failed 2023-05", "CHK": "Chesapeake Energy, bankrupt 2020 (after it left the index)"}
SAME_COMPANY = {"GOOG": "GOOGL", "FOX": "FOXA", "NWS": "NWSA", "UA": "UAA", "DISCK": "DISCA"}
FETCHABLE = frozenset(y for y, _, _, _ in RENAMES.values())     # the only price files this module may ask Yahoo for


# ---- series on the calendar ----
class Series:
    """One name on the calendar. adj: adjusted close, forward-filled between the first and the last real close,
    None outside; close / vol: Yahoo's close and volume on real days, None elsewhere; cnt[t] = real closes before
    day t (cnt has one more entry than the calendar)."""
    __slots__ = ("adj", "close", "vol", "first", "last", "cnt")

    def __init__(self, adj, close, vol, first, last, cnt):
        self.adj, self.close, self.vol, self.first, self.last, self.cnt = adj, close, vol, first, last, cnt


def make_series(n: int, ix: dict[str, int], rows) -> Series | None:
    """rows: (day, close, volume, adjusted close), real bars only. Days outside the calendar are dropped."""
    adj, close, vol = [None] * n, [None] * n, [None] * n
    for d, c, v, a in rows:
        i = ix.get(d)
        if i is None or c is None or a is None or c <= 0 or a <= 0:
            continue
        adj[i], close[i], vol[i] = float(a), float(c), float(v or 0)
    real = [i for i in range(n) if close[i] is not None]
    if not real:
        return None
    first, last = real[0], real[-1]
    cnt, k = [0] * (n + 1), 0
    for i in range(n):
        cnt[i] = k
        k += close[i] is not None
    cnt[n] = k
    for i in range(first + 1, last + 1):
        if adj[i] is None:
            adj[i] = adj[i - 1]
    return Series(adj, close, vol, first, last, cnt)


def has_price(sr: Series | None, t: int) -> bool:
    return sr is not None and sr.close[t] is not None and sr.cnt[t] >= MIN_PRIOR


def step(sr: Series, t: int) -> float:
    """Close t -> close t + 1 of a name held over that day; 0.0 once its series has ended."""
    return sr.adj[t + 1] / sr.adj[t] - 1 if sr.last > t else 0.0


# ---- the list by day ----
class Members:
    def __init__(self, rows: list[tuple[str, frozenset]]):
        self.days = [d for d, _ in rows]
        self.sets = [s for _, s in rows]
        if self.days != sorted(set(self.days)):
            raise ValueError("membership rows are not in strictly increasing date order")

    def at(self, day: str) -> frozenset:
        """The last row dated on or before `day` (nothing before the first row)."""
        i = bisect.bisect_right(self.days, day) - 1
        return self.sets[i] if i >= 0 else frozenset()


def read_members(path: Path) -> Members:
    csv.field_size_limit(1 << 30)
    with open(path, newline="") as f:
        rd = csv.reader(f)
        head = next(rd)
        if [h.strip().lower() for h in head] != ["date", "tickers"]:
            raise SystemExit(f"{path}: 表头不是 date,tickers")
        return Members([(d, frozenset(x for x in t.split(",") if x)) for d, t in rd])


# ---- Yahoo, cache first ----
def _curl(url: str, path: Path) -> bool:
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
        time.sleep(0.2)


def yahoo_rows(sym: str, cache: Path = CACHE, fetched: list | None = None) -> tuple[list | None, str | None]:
    """(real bars, Yahoo's company name) from the cached raw response. Only a RENAMES target that is not cached is
    asked for (once, one request, 0.2 s apart, then kept); any other symbol without a file has no rows. None when
    Yahoo has no rows or cannot be reached."""
    path = cache / f"{sym}.json"
    if not path.exists():
        if sym not in FETCHABLE or not _curl(URL.format(sym=sym.replace(".", "-")), path):
            return None, None
        if fetched is not None:
            fetched.append(sym)
    res = (json.loads(path.read_text()).get("chart") or {}).get("result")
    if not res:
        return None, None
    r = res[0]
    name = r["meta"].get("longName") or r["meta"].get("shortName")
    ts = r.get("timestamp")
    if not ts:
        return None, name
    off = r["meta"]["gmtoffset"]
    q, a = r["indicators"]["quote"][0], r["indicators"]["adjclose"][0]["adjclose"]
    epoch = datetime(1970, 1, 1)
    rows = [((epoch + timedelta(seconds=t + off)).date().isoformat(), c, v, x)
            for t, c, v, x in zip(ts, q["close"], q["volume"], a) if c is not None and x is not None]
    return rows, name


def yahoo_splits(sym: str, cache: Path = SPLITS, fetched: list | None = None) -> list[tuple[str, float]] | None:
    """[(day, ratio)], cached raw response first. None when the request failed (the caller then assumes no split)."""
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{sym}.json"
    if not path.exists():
        if not _curl(URL_SPLITS.format(sym=sym.replace(".", "-")), path):
            return None
        if fetched is not None:
            fetched.append(sym)
    res = (json.loads(path.read_text()).get("chart") or {}).get("result")
    if not res:
        return None
    off = res[0]["meta"]["gmtoffset"]
    epoch = datetime(1970, 1, 1)
    out = []
    for e in ((res[0].get("events") or {}).get("splits") or {}).values():
        if e.get("numerator") and e.get("denominator"):
            out.append(((epoch + timedelta(seconds=e["date"] + off)).date().isoformat(), e["numerator"] / e["denominator"]))
    return sorted(out)


# ---- everything the pools read ----
class World:
    def __init__(self, dates: list[str], prices: dict[str, list[float]], members: Members, rows_of, splits_of,
                 partial: dict[str, Series] | None = None, renames: dict | None = None, unusable: dict | None = None,
                 same: dict | None = None, regime: str = R.REGIME):
        self.dates, self.n, self.ix = dates, len(dates), {d: i for i, d in enumerate(dates)}
        self.prices = prices                    # research_evolve_persist.load_prices: complete histories only
        self.members, self.rows_of, self.splits_of = members, rows_of, splits_of
        self.renames = RENAMES if renames is None else renames
        self.unusable = UNUSABLE if unusable is None else unusable
        self.same = SAME_COMPANY if same is None else same
        self.regime = regime
        self.fixed = {s: make_series(self.n, self.ix, [(d, x, 0, x) for d, x in zip(dates, xs)]) for s, xs in prices.items()}
        self.partial = partial or {}            # prices.json names without a complete history (p1b)
        self._yh: dict[str, Series | None] = {}
        self.names: dict[str, str | None] = {}
        self._splits: dict[str, list] = {}
        self.splits_failed: list[str] = []
        self._day: dict[int, dict] = {}
        self.rename_refused: dict[str, str] = {}

    def resolve(self, ticker: str, day: str) -> str | None:
        """The Yahoo series a ticker in the list stands for on `day`, or None."""
        r = self.renames.get(ticker)
        if r and (r[1] is None or day < r[1]):
            return r[0]
        return None if ticker in self.unusable else ticker

    def series(self, y: str) -> Series | None:
        if y not in self._yh:
            rows, name = self.rows_of(y)
            self.names[y] = name
            self._yh[y] = make_series(self.n, self.ix, rows) if rows else None
        return self._yh[y]

    def day(self, t: int) -> dict:
        """The list on day t: `cands` = the series that have a price (sorted, each once), `missing` = the tickers
        that do not, `n` = tickers in the list."""
        if t not in self._day:
            d = self.dates[t]
            cands, missing = set(), []
            mem = self.members.at(d)
            for m in mem:
                y = self.resolve(m, d)
                if y is not None and has_price(self.series(y), t):
                    cands.add(y)
                else:
                    missing.append(m)
            self._day[t] = {"cands": sorted(cands), "set": frozenset(cands), "missing": sorted(missing), "n": len(mem)}
        return self._day[t]

    def factor(self, y: str, day: str) -> float:
        """Product of the split ratios dated after `day`: Yahoo's close x this = the price as it traded."""
        if y not in self._splits:
            sp = self.splits_of(y)
            if sp is None:
                self.splits_failed.append(y)
                sp = []
            self._splits[y] = sp
        f = 1.0
        for d, ratio in self._splits[y]:
            if d > day:
                f *= ratio
        return f

    def raw_close(self, y: str, t: int) -> float:
        return self.series(y).close[t] * self.factor(y, self.dates[t])

    def get(self, name: str, own: dict | None = None) -> Series:
        if own and name in own:
            return own[name]
        return self.series(name)


# ---- p3 / p4: the monthly list ----
def month_starts(dates: list[str], lo: int, hi: int) -> list[int]:
    """Days t in lo .. hi - 1 that are the first trading day of their month (lo itself counts when it is one)."""
    return [t for t in range(max(lo, 1), hi) if dates[t][:7] != dates[t - 1][:7]]


def ranked(world: World, t0: int) -> list[tuple[float, str]]:
    """Built for day t0 from data up to t0 - 1 only: the members on day t0 - 1 that have a real close that day and
    at least MIN_HISTORY real closes, by average dollar volume over their last LOOKBACK_DV bars, largest first."""
    tp = t0 - 1
    day = world.dates[tp]
    out, seen = [], set()
    for m in sorted(world.members.at(day)):
        y = world.resolve(m, day)
        if y is None or y in seen:
            continue
        seen.add(y)
        sr = world.series(y)
        if sr is None or sr.close[tp] is None or sr.cnt[tp + 1] < MIN_HISTORY:
            continue
        tot, k, i = 0.0, 0, tp
        while k < LOOKBACK_DV:
            if sr.close[i] is not None:
                tot += sr.close[i] * sr.vol[i]
                k += 1
            i -= 1
        out.append((tot / LOOKBACK_DV, y))
    return sorted(out, reverse=True)


def pick(world: World, rk: list[tuple[float, str]], tp: int, size: int) -> list[str]:
    """hero.research_universe.top_by_company over the names at or above the price floor, without asking for the
    splits of names the list never reaches."""
    pool, seen = [], set()
    for _, s in rk:
        k = world.same.get(s, s)
        if k in seen or world.raw_close(s, tp) < MIN_PRICE:
            continue
        seen.add(k)
        pool.append(s)
        if len(pool) == size:
            break
    return pool


def monthly_pools(world: World, lo: int, hi: int, size: int = SIZE3) -> dict[int, list[str]]:
    return {t0: pick(world, ranked(world, t0), t0 - 1, size) for t0 in month_starts(world.dates, lo, hi)}


# ---- pools ----
class Pool:
    """cand(t) -> the names handed to the engine on day t; get(name) -> its Series."""

    def __init__(self, world: World, kind: str, names: list[str] | None = None, own: dict | None = None,
                 monthly: dict[int, list[str]] | None = None, top: int | None = None, etfs: list[str] | None = None):
        self.world, self.kind, self.names, self.own = world, kind, names or [], own or {}
        self.monthly, self.top, self.etfs = monthly or {}, top, etfs or []
        self.keys = sorted(self.monthly)
        self._memo: dict[int, list[str]] = {}

    def get(self, name: str) -> Series:
        return self.own[name] if name in self.own else self.world.series(name)

    def month_list(self, t: int) -> list[str]:
        i = bisect.bisect_right(self.keys, t) - 1
        if i < 0:
            raise ValueError(f"no monthly list on or before day {t}")
        lst = self.monthly[self.keys[i]]
        return lst if self.top is None else lst[: self.top]

    def cand(self, t: int) -> list[str]:
        if t not in self._memo:
            w = self.world
            if self.kind == "fixed":            # p1, p1b: a fixed list, each name from the day it has a price
                out = [s for s in self.names if has_price(self.own[s], t)]
            elif self.kind == "members":        # p2
                out = [w.regime] + w.day(t)["cands"]
            else:                               # p3, p4: the month's list, still in the index and priced today
                today = w.day(t)["set"]
                out = list(self.etfs) + [s for s in self.month_list(t) if s in today and s not in self.etfs]
                if w.regime not in out:
                    out = [w.regime] + out
            self._memo[t] = out
        return self._memo[t]


def walk(pool: Pool, p: dict, regime: str, max_pos: float, start: int, end: int, bear: list[bool] | None = None,
         tail: int | None = R.TAIL, count_from: int | None = None) -> dict:
    """backtest.run's loop over a pool that may change by the day, for t = start .. end - 2:

      same[i]   w_t . r_t - COST x turnover_t            (research_evolve_persist.series, the same expression)
      late[i]   w_{t-1} . r_t - COST x turnover_{t-1}    (research_fill_lag.both; 0.0 on the first day)
      turn[i]   sum |w_t - w_{t-1}|

    r_t of a name is close t -> t + 1 on its own series, 0.0 once the series has ended (`dead`: [day, name], the
    same-close leg). `held` counts, from decision day `count_from` on, the days each name carried a weight; `jumps`
    are the largest one-day moves of a held name. With `bear` the engine's regime test answers `not bear[t]`."""
    out = {"same": [], "late": [], "turn": [], "dead": [], "held": {}, "jumps": [], "start": start}
    flag = [False]
    old = momentum.is_bullish
    if bear is not None:
        momentum.is_bullish = lambda xs: not flag[0]
    try:
        w_prev, turn_prev = {}, 0.0
        for t in range(start, end - 1):
            names = pool.cand(t)
            if bear is not None:
                if regime not in names:
                    raise ValueError(f"{regime} is not in this pool: the engine would never apply the gate")
                flag[0] = bear[t]
            closes = {}
            for s in names:
                sr = pool.get(s)
                lo = sr.first if tail is None else max(sr.first, t + 1 - tail)
                closes[s] = sr.adj[lo: t + 1]
            w = momentum.target_weights(closes, p, regime, max_pos, held=frozenset(w_prev), macro_closes=None)
            turnover = sum(abs(w.get(s, 0) - w_prev.get(s, 0)) for s in set(w) | set(w_prev))
            g_same = sum(wt * step(pool.get(s), t) for s, wt in w.items())
            g_late = sum(wt * step(pool.get(s), t) for s, wt in w_prev.items())
            out["same"].append(g_same - backtest.COST * turnover)
            out["late"].append(g_late - backtest.COST * turn_prev)
            out["turn"].append(turnover)
            for s in w:
                sr = pool.get(s)
                if sr.last <= t:
                    out["dead"].append([t + 1, s])
                if count_from is not None and t >= count_from:
                    out["held"][s] = out["held"].get(s, 0) + 1
                    out["jumps"].append((abs(step(sr, t)), t + 1, s, step(sr, t)))
            if len(out["jumps"]) > 4000:
                out["jumps"] = sorted(out["jumps"], reverse=True)[:TOP_JUMPS]
            w_prev, turn_prev = w, turnover
    finally:
        momentum.is_bullish = old
    out["jumps"] = [[t, s, r] for _, t, s, r in sorted(out["jumps"], reverse=True)[:TOP_JUMPS]]
    return out


def cut(run: dict, key: str, g0: int, g1: int) -> list[float]:
    """Returns booked at closes g0 .. g1 - 1 from a run that started on day run["start"]."""
    s = run["start"]
    if g0 < s or g1 < g0 or g1 - s > len(run[key]):
        raise ValueError(f"cut({g0}, {g1}) is outside a run that covers {s} .. {s + len(run[key])}")
    return run[key][g0 - s: g1 - s]


# ---- numbers ----
def numbers(rets: list[float], days: list[str]) -> dict:
    m = R.metrics(rets, days)
    return {"days": m["days"], "total": m["total"], "ann": m["ann"], "sharpe": m["sharpe"], "mdd": m["mdd"],
            "vol": G.sd(rets) * math.sqrt(252)}


def without_best_year(rets: list[float], days: list[str]) -> dict:
    """The stretch with its best calendar year taken out: the remaining days compounded, and annualized over them."""
    years = R.metrics(rets, days)["years"]
    best = max(sorted(years), key=lambda y: years[y])
    rest = [r for r, d in zip(rets, days) if d[:4] != best]
    tot = R.compound(rest)
    return {"year": best, "year_return": years[best], "total": tot,
            "ann": (1 + tot) ** (252 / len(rest)) - 1 if rest and tot > -1 else -1.0, "days": len(rest)}


def pool_numbers(jia: dict, yi: dict, win: dict, dates: list[str]) -> dict:
    """One pool: the engine as it is (both versions, three slices), its years, and the gate against yi x k."""
    table, gate = {}, {}
    sd_gap = 0.0
    for sl, (g0, g1) in win.items():
        days = dates[g0 + 1: g1 + 1]
        table[sl] = {v: numbers(cut(jia, v, g0, g1), days) for v, _ in VERSIONS}
        table[sl]["turnover_year"] = sum(cut(jia, "turn", g0, g1)) / (g1 - g0) * 252
        gate[sl] = {}
        for v, _ in VERSIONS:
            a, b = cut(jia, v, g0, g1), cut(yi, v, g0, g1)
            k, ji = G.same_risk(a, b)
            sd_gap = max(sd_gap, abs(G.sd(ji) - G.sd(a)))
            gate[sl][v] = {"k": k, **{ln: {m: x for m, x in G.line_metrics(xs, None, g0, g1).items()
                                           if m in ("days", "total", "sharpe", "mdd", "vol")}
                                      for ln, xs in (("jia", a), ("yi", b), ("ji", ji))}}
    g0, g1 = win["all"]
    days = dates[g0 + 1: g1 + 1]
    whole = cut(jia, "same", g0, g1)
    return {"table": table, "gate": gate, "years": R.metrics(whole, days)["years"],
            "years_late": R.metrics(cut(jia, "late", g0, g1), days)["years"],
            "ex_best": without_best_year(whole, days), "ji_sd_gap": sd_gap}


def held_stats(world: World, run: dict, b0: int, end: int, own: set) -> dict:
    """Of the names that carried a weight from the first cell on: how many are not in the last row of the list any
    more, and how many of those have no price at the end of the stretch."""
    last_day = world.members.days[-1]
    now = {world.resolve(m, last_day) for m in world.members.at(last_day)}
    held = sorted(s for s in run["held"] if s not in own)
    left = [s for s in held if s not in now]
    ended = [s for s in left if world.series(s).last < end]
    return {"names": len(held), "left_index": len(left), "left_list": left, "series_ended": len(ended),
            "series_ended_list": ended, "days_in_left": sum(run["held"][s] for s in left),
            "days_all": sum(run["held"][s] for s in held),
            "dead": [[world.dates[t], s] for t, s in run["dead"] if run["held"].get(s) is not None and t > b0],
            "jumps": [[world.dates[t], s, r] for t, s, r in run["jumps"]]}


# ---- the third item: who has no price ----
def missing_table(world: World, b0: int, end: int, bought: dict[str, str]) -> dict:
    dates = world.dates
    lo = bisect.bisect_left(dates, dates[b0][:7])            # the first trading day of the first cell's month
    monthly = []
    for t in month_starts(dates, lo, end + 1):
        d = world.day(t)
        monthly.append({"day": dates[t], "members": d["n"], "missing": len(d["missing"]), "share": len(d["missing"]) / d["n"]})
    worst = max(monthly, key=lambda r: (r["share"], r["day"]))
    by_year: dict[str, dict] = {}
    for r in monthly:
        y = by_year.setdefault(r["day"][:4], {"months": 0, "sum": 0.0, "max": 0.0})
        y["months"] += 1
        y["sum"] += r["share"]
        y["max"] = max(y["max"], r["share"])
    by_year = {y: {"months": v["months"], "mean": v["sum"] / v["months"], "max": v["max"]} for y, v in sorted(by_year.items())}

    seen: dict[str, list[int]] = {}
    for t in range(b0, end):
        d = world.day(t)
        gone = set(d["missing"])
        for m in world.members.at(dates[t]):
            c = seen.setdefault(m, [0, 0])
            c[0] += 1
            c[1] += m in gone
    names, kinds = {}, {k: {"all": 0, "part": 0} for k in (BOUGHT, FAILED_KIND, OTHER)}
    for m, (days, miss) in sorted(seen.items()):
        if not miss:
            continue
        kind = classify(m, bought)
        names[m] = {"member_days": days, "missing_days": miss, "kind": kind, "all": miss == days}
        kinds[kind]["all" if miss == days else "part"] += 1
    return {"monthly": monthly, "worst": worst, "by_year": by_year, "names": names, "kinds": kinds,
            "tickers_seen": len(seen), "tickers_missing": len(names),
            "tickers_missing_all": sum(v["all"] for v in names.values())}


def classify(ticker: str, bought: dict[str, str]) -> str:
    """Description only: failed (the short hand-written list), bought (the delisting table says acquired, taken
    private or merged, under this ticker or the ticker it was renamed to), otherwise other / unknown."""
    if ticker in FAILED:
        return FAILED_KIND
    chain = (ticker,) + ((RENAMES[ticker][0],) if ticker in RENAMES else ()) + RENAMED_NO_DATA.get(ticker, ())
    return BOUGHT if any(x in bought for x in chain) else OTHER


def read_bought(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    with open(path, newline="") as f:
        return {r["symbol"]: r["outcome"] for r in csv.DictReader(f) if r["outcome"] in ("acquired", "taken_private", "merged")}


# ---- the reading ----
def judge(worst_share: float, ann: dict[str, float], wins: dict[str, int]) -> dict:
    """ann: whole-stretch annualized return, same close, of p1 / p2 / p3. wins: cells (of four) where jia's total
    return is above ji's, per version. The lines are applied to the numbers as they are."""
    lower = worst_share > MISSING_LINE
    made_it = min(ann["p2"], ann["p3"]) * 3 <= ann["p1"] * 2
    decisive = min(wins["same"], wins["late"])
    raw1 = LIST_MADE_IT if made_it else LIST_SMALL
    raw2 = ONLY_TODAY if decisive < MIN_CELLS else UNCHANGED
    return {"third": LOWER_BOUND if lower else "不触发", "lower_bound": lower,
            "first": NO_VERDICT if lower else raw1, "second": NO_VERDICT if lower else raw2,
            "first_by_numbers": raw1, "second_by_numbers": raw2,
            "ratio": {k: ann[k] / ann["p1"] for k in ("p2", "p3")}, "wins_decisive": decisive}


def count_cells(gates: dict[str, dict]) -> dict:
    """gates[pool][slice][version] = {"jia": metrics, "ji": metrics}. A cell is won when jia's total is above ji's."""
    out = {}
    for v, _ in VERSIONS:
        rows = {}
        for c, pk, h in CELLS:
            m = gates[pk][h][v]
            rows[c] = {"total_jia": m["jia"]["total"], "total_ji": m["ji"]["total"], "higher": m["jia"]["total"] > m["ji"]["total"],
                       "mdd_jia": m["jia"]["mdd"], "mdd_ji": m["ji"]["mdd"], "mdd_gap": m["jia"]["mdd"] - m["ji"]["mdd"], "k": m["k"]}
        out[v] = {"cells": rows, "higher": sum(r["higher"] for r in rows.values())}
    return out


# ---- workers (fork: the context is inherited) ----
_CTX: dict = {}


def _job(job: tuple) -> dict:
    key, line, start, end, count_from = job
    c = _CTX
    return walk(c["pools"][key], GEN5, R.REGIME, R.MAX_POS, start, end, bear=None if line == "jia" else c["off"],
                count_from=count_from)


# ---- the whole page ----
def build(world: World, main: list[str], stocks_today: list[str], bought: dict[str, str], procs: int,
          first_end: str = K.FIRST_END, second_start: str = K.SECOND_START, last: str = K.LAST,
          run_from: str = RUN_FROM, cross: bool = True) -> dict:
    before = G.file_hashes()
    engine_fn, engine_cost = momentum.is_bullish, backtest.COST
    dates, n, W = world.dates, world.n, R.WARMUP
    b0 = R.decision_days(dates)[0]
    hv = K.halves(dates, b0, first_end, second_start, last)
    end = hv["2"][1]
    win = {"all": (b0, end), "1": hv["1"], "2": hv["2"]}
    s0 = bisect.bisect_left(dates, run_from)
    if not W <= s0 < b0 or dates[s0][:7] == dates[s0 - 1][:7]:
        raise ValueError(f"run_from {run_from} must be the first trading day of a month between day {W} and the first cell")
    check: dict = {}

    # the monthly lists first (this is where split events may be asked for), then nothing touches the network
    monthly = monthly_pools(world, s0, end)
    etfs = main[:10]
    own_fixed = {s: world.fixed[s] for s in main}
    own_today = {s: world.partial.get(s) or world.fixed[s] for s in stocks_today + [R.REGIME]}
    own_regime = {R.REGIME: world.fixed[R.REGIME]}
    pools = {"p1": Pool(world, "fixed", main, own_fixed),
             "p2": Pool(world, "members", own=own_regime),
             "p3": Pool(world, "monthly", own=own_regime, monthly=monthly),
             "p1b": Pool(world, "fixed", [R.REGIME] + stocks_today, own_today),
             "p4": Pool(world, "monthly", own={s: world.fixed[s] for s in etfs}, monthly=monthly, top=SIZE4, etfs=etfs)}
    for t in range(s0, end + 1):
        world.day(t)                            # every series is loaded before the workers fork
    dyn = ("p2", "p3", "p1b", "p4")
    jobs = [("p1", "jia", W, n, b0), ("p1", "yi", W, n, None)]
    jobs += [(k, ln, s0, end + 1, b0 if ln == "jia" else None) for k in dyn for ln in ("jia", "yi")]
    jobs += [(k, "jia", b0, end + 1, None) for k in dyn]             # the same pool started flat on the first cell
    _CTX.clear()
    _CTX.update({"pools": pools, "off": [False] * n})
    got = R.pmap(_job, jobs, procs)
    runs = {(j[0], j[1], j[2]): g for j, g in zip(jobs, got)}
    start_of = {"p1": W, **{k: s0 for k in dyn}}

    # p1 is the engine, experiment 13's gate-off line and experiment 14's late version, day by day
    closes = {s: world.prices[s] for s in main}
    j1, y1 = runs[("p1", "jia", W)], runs[("p1", "yi", W)]
    if j1["same"] != R.series(closes, GEN5, R.REGIME, R.MAX_POS, W, n):
        raise RuntimeError("p1: this module's loop is not research_evolve_persist.series day by day")
    if y1["same"] != G.gated_series(closes, GEN5, R.REGIME, R.MAX_POS, W, n, [False] * n):
        raise RuntimeError("p1: the gate-off run is not research_regime_gate.gated_series day by day")
    fj = F.both(closes, GEN5, R.REGIME, R.MAX_POS, W, n)
    fy = F.both(closes, GEN5, R.REGIME, R.MAX_POS, W, n, bear=[False] * n)
    if j1["late"] != fj["late"] or y1["late"] != fy["late"] or j1["turn"] != fj["turn"]:
        raise RuntimeError("p1: the one-day-late version is not research_fill_lag.both day by day")
    if j1["dead"] or y1["dead"]:
        raise RuntimeError("p1: a name's price ended")
    check["p1_is_engine_series"] = check["p1_gate_off_is_exp13"] = check["p1_late_is_exp14"] = True

    P = {k: pool_numbers(runs[(k, "jia", start_of[k])], runs[(k, "yi", start_of[k])], win, dates) for k, _, _ in POOLS}
    sd_gap = max(P[k].pop("ji_sd_gap") for k in P)
    if sd_gap > 1e-12:
        raise RuntimeError(f"ji's daily volatility is not jia's ({sd_gap})")
    check["ji_sd_gap"] = sd_gap

    # the earlier pages, on p1
    check["exp13_cells"] = check["exp14_cells"] = None
    if cross and G.PATH.exists():
        old = json.loads(G.PATH.read_text())
        for sl in SLICES:
            for ln in ("jia", "yi", "ji"):
                for m in ("total", "sharpe", "mdd", "vol"):
                    a, b = P["p1"]["gate"][sl]["same"][ln][m], old["table"]["main"][sl][ln][m]
                    if abs(a - b) > TOL:
                        raise RuntimeError(f"experiment 13 has main/{sl}/{ln}/{m} = {b}, this run {a}")
        check["exp13_cells"] = True
    if cross and F.PATH.exists():
        old = json.loads(F.PATH.read_text())
        for sl in SLICES:
            for v, _ in VERSIONS:
                for ln in ("jia", "yi", "ji"):
                    for m in ("total", "sharpe", "mdd", "vol"):
                        a, b = P["p1"]["gate"][sl][v][ln][m], old["gate"]["table"]["main"][sl][v][ln][m]
                        if abs(a - b) > TOL:
                            raise RuntimeError(f"experiment 14 has main/{sl}/{v}/{ln}/{m} = {b}, this run {a}")
                for m in ("total", "sharpe", "mdd", "ann"):
                    a, b = P["p1"]["table"][sl][v][m], old["gen5"]["main"][sl][v][m]
                    if abs(a - b) > TOL:
                        raise RuntimeError(f"experiment 14 has gen5/main/{sl}/{v}/{m} = {b}, this run {a}")
        check["exp14_cells"] = True

    # started on 2017-01-03 against started flat on the first cell (description)
    alt = {}
    for k in dyn:
        a, b = cut(runs[(k, "jia", s0)], "same", b0, end), cut(runs[(k, "jia", b0)], "same", b0, end)
        alt[k] = {"days_different": sum(x != y for x, y in zip(a, b)), "days": len(a),
                  "last_day_different": max((dates[b0 + i + 1] for i, (x, y) in enumerate(zip(a, b)) if x != y), default=None),
                  "total": R.compound(a), "total_flat_start": R.compound(b), "diff": R.compound(a) - R.compound(b)}

    held = {}
    for k in dyn:
        own = set(pools[k].own) if k != "p1b" else set()
        run = runs[(k, "jia", s0)]
        if k == "p1b":
            held[k] = {"names": len(run["held"]), "dead": [[dates[t], s] for t, s in run["dead"] if t > b0],
                       "jumps": [[dates[t], s, r] for t, s, r in run["jumps"]]}
        else:
            held[k] = held_stats(world, run, b0, end, own)

    miss = missing_table(world, b0, end, bought)
    cells = count_cells({k: P[k]["gate"] for k in ("p2", "p3")})
    ann = {k: P[k]["table"]["all"]["same"]["ann"] for k in ("p1", "p2", "p3")}
    verdict = judge(miss["worst"]["share"], ann, {v: cells[v]["higher"] for v, _ in VERSIONS})
    verdict["ann"] = ann
    verdict["worst_share"] = miss["worst"]["share"]

    spy = world.prices[R.REGIME]
    spy_hold = {}
    for sl, (g0, g1) in win.items():
        rs = [spy[t + 1] / spy[t] - 1 for t in range(g0, g1)]
        spy_hold[sl] = numbers(rs, dates[g0 + 1: g1 + 1])
    g0, g1 = win["all"]
    rs = [spy[t + 1] / spy[t] - 1 for t in range(g0, g1)]
    spy_hold["years"] = R.metrics(rs, dates[g0 + 1: g1 + 1])["years"]
    spy_hold["ex_best"] = without_best_year(rs, dates[g0 + 1: g1 + 1])

    sizes = {k: {"min": min(len(pools[k].cand(t)) for t in range(b0, end)), "max": max(len(pools[k].cand(t)) for t in range(b0, end)),
                 "mean": sum(len(pools[k].cand(t)) for t in range(b0, end)) / (end - b0)} for k, _, _ in POOLS}
    lists = {dates[t0]: lst for t0, lst in monthly.items()}
    dropouts = [[dates[t], s] for t in range(b0, end) for s in pools["p3"].month_list(t) if s not in world.day(t)["set"]]
    ever3 = sorted({s for lst in monthly.values() for s in lst})
    in_index_b0 = world.day(b0)["set"]
    today_in_then = sorted(s for s in stocks_today if s in in_index_b0)

    if momentum.is_bullish is not engine_fn or backtest.COST != engine_cost or G.file_hashes() != before:
        raise RuntimeError("the engine was not left as it was found")
    check["engine_files_sha256"] = {f: h[:16] for f, h in before.items()}
    check["reading_in_notes"] = READING in NOTES.read_text() if NOTES.exists() else None
    if check["reading_in_notes"] is False:
        raise RuntimeError("READING is no longer the text in notes/experiments.md")

    rep = {"day": DAY,
           "params": {"set": R.label(K.GEN5), "stocks": GEN5, "regime": R.REGIME, "max_pos": R.MAX_POS,
                      "cost": backtest.COST, "warmup_day": dates[W], "run_from": dates[s0], "first_decision_day": dates[b0],
                      "first_end": first_end, "second_start": second_start, "last": last, "min_prior": MIN_PRIOR,
                      "min_history": MIN_HISTORY, "lookback_dv": LOOKBACK_DV, "min_price": MIN_PRICE, "size3": SIZE3,
                      "size4": SIZE4, "missing_line": MISSING_LINE, "min_cells": MIN_CELLS, "tail": R.TAIL,
                      "bear_scale": momentum.BEAR_EXPOSURE_SCALE, "regime_sma": momentum.REGIME_SMA},
           "reading": READING,
           "slices": {sl: {"first": dates[a + 1], "last": dates[b], "days": b - a} for sl, (a, b) in win.items()},
           "pools": {k: {"name": POOL_NAME[k], "candidates": sizes[k], **P[k]} for k, _, _ in POOLS},
           "main": main, "stocks_today": {"n": len(stocks_today), "in_index_on_first_day": len(today_in_then),
                                          "not_in_index_on_first_day": sorted(set(stocks_today) - set(today_in_then))},
           "spy_hold": spy_hold, "cells": cells, "missing": miss, "held": held, "alt_start": alt,
           "monthly": {"months": len(monthly), "first": dates[min(monthly)], "last": dates[max(monthly)],
                       "names_ever": len(ever3), "shortest": min(len(v) for v in monthly.values()),
                       "dropout_days": len(dropouts), "dropout_names": sorted({s for _, s in dropouts}),
                       "top10": {d: lst[:SIZE4] for d, lst in lists.items()},
                       "digest": hashlib.sha256(json.dumps(lists, sort_keys=True).encode()).hexdigest()[:16]},
           "renames": [{"old": o, "yahoo": y, "until": u, "note": note} for o, (y, u, _, note) in sorted(RENAMES.items())],
           "renames_refused": dict(sorted(world.rename_refused.items())),
           "unusable": UNUSABLE, "known_late": KNOWN_LATE, "not_linked": NOT_LINKED,
           "renamed_no_data": {k: list(v) for k, v in RENAMED_NO_DATA.items()}, "failed": FAILED,
           "splits_failed": sorted(world.splits_failed),
           "verdict": verdict, "selfcheck": check}
    return R.rounded(rep)


# ---- the real world ----
def file_digest(folder: Path) -> dict:
    h = hashlib.sha256()
    files = sorted(p for p in folder.glob("*.json")) if folder.exists() else []
    for p in files:
        h.update(p.name.encode())
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return {"files": len(files), "sha256": h.hexdigest()[:16]}


def load_partial(dates: list[str], ix: dict[str, int]) -> dict[str, Series]:
    """Every symbol of prices.json on the calendar, whatever day it starts (p1b's names)."""
    raw = json.loads(R.PRICES.read_text())
    out = {}
    for s, v in raw.items():
        sr = make_series(len(dates), ix, [(d, c, 0, c) for d, c in zip(v["d"], v["c"])])
        if sr is not None:
            out[s] = sr
    return out


def audit(world: World, s0: int, end: int) -> dict:
    """Trip wires on the hand-written tables, on the real cache: every rename's target is the company it should be
    (else the rename is dropped and the ticker has no price); a member's own series that starts more than 10
    trading days after it joined must be in KNOWN_LATE or UNUSABLE."""
    dates = world.dates
    for old, (y, _, word, _) in RENAMES.items():
        world.series(y)
        name = world.names.get(y) or ""
        if world.series(y) is None or word.lower() not in name.lower():
            world.rename_refused[old] = f"{y}: {name or 'no rows'}"
            world._yh[y] = None
    spell: dict[str, str] = {}                # ticker -> the day its current stretch in the list began
    prev: frozenset = frozenset()
    late = {}
    mem = world.members
    for d, cur in zip(mem.days, mem.sets):
        if d > dates[end]:
            break
        for m in cur - prev:
            spell[m] = d
        prev = cur
        if d < dates[s0]:
            continue
        t = bisect.bisect_left(dates, d)
        for m in cur:
            if world.resolve(m, dates[t]) != m or m in late or m in world.unusable:
                continue
            sr = world.series(m)
            if sr is not None and bisect.bisect_left(dates, spell[m]) + 10 < sr.first <= t:
                late[m] = dates[sr.first]
    unknown = sorted(set(late) - set(KNOWN_LATE))
    if unknown:
        raise RuntimeError(f"series that start well after the ticker joined the index, not in KNOWN_LATE: {unknown}")
    return {"late_starts": dict(sorted(late.items())), "renames_refused": dict(world.rename_refused)}


def real_world(members_csv: Path, fetched: dict) -> World:
    dates, prices = R.load_prices()
    if not CACHE.exists() or len(list(CACHE.glob("*.json"))) < MIN_CACHE_FILES:
        raise SystemExit(f"{CACHE} 里没有价格缓存（要 {MIN_CACHE_FILES} 个以上的文件）；这个脚本不整批重取")
    if not members_csv.exists():
        raise SystemExit(f"找不到历年成分名单：{members_csv}（fja05680/sp500 的 csv，用 --members 指路径）")
    ix = {d: i for i, d in enumerate(dates)}
    return World(dates, prices, read_members(members_csv),
                 rows_of=lambda y: yahoo_rows(y, CACHE, fetched["prices"]),
                 splits_of=lambda y: yahoo_splits(y, SPLITS, fetched["splits"]),
                 partial=load_partial(dates, ix))


def vs_prices_json(world: World, b0: int, end: int) -> dict:
    """Yahoo's adjusted close in the cache against prices.json, for the symbols in both: daily returns over the cells."""
    worst, names, big = 0.0, 0, []
    for s in sorted(world.prices):
        if s == "VIX" or s in ETFS:
            continue
        sr = world.series(s)
        if sr is None or sr.first > b0:
            continue
        xs = world.prices[s]
        names += 1
        d = max(abs((sr.adj[t + 1] / sr.adj[t]) - (xs[t + 1] / xs[t])) for t in range(b0, end))
        worst = max(worst, d)
        if d > 1e-3:
            big.append(s)
    return {"names": names, "max_abs_daily_diff": worst, "names_over_10bp": big}


def compute(procs: int, members_csv: Path = MEMBERS_CSV, delisted_csv: Path = DELISTED_CSV) -> tuple[dict, str, str]:
    missing = [s for s in R.UNIVERSE if s not in R.load_prices()[1]]
    if missing:
        raise SystemExit(f"prices.json 里缺：{missing}")
    fetched = {"prices": [], "splits": []}
    world = real_world(members_csv, fetched)
    dates = world.dates
    b0 = R.decision_days(dates)[0]
    end = K.halves(dates, b0)["2"][1]
    s0 = bisect.bisect_left(dates, RUN_FROM)
    aud = audit(world, s0, end)
    stocks_today = sorted(s for s in world.partial if s not in ETFS and s != "VIX")
    rep = build(world, R.UNIVERSE, stocks_today, read_bought(delisted_csv), procs)
    kinds = {"with_rows": sum(sr is not None for sr in world._yh.values()),
             "no_rows": sum(sr is None for sr in world._yh.values())}
    rep["sources"] = {
        "members": {**MEMBERS_SOURCE, "file": members_csv.name, "sha256": hashlib.sha256(members_csv.read_bytes()).hexdigest()[:16],
                    "rows": len(world.members.days), "last_row": world.members.days[-1]},
        "delisted": {**DELISTED_SOURCE, "file": delisted_csv.name, "found": delisted_csv.exists(),
                     "sha256": hashlib.sha256(delisted_csv.read_bytes()).hexdigest()[:16] if delisted_csv.exists() else None},
        "prices_json": {"file": "research/blackbox/prices.json", "from": dates[0], "to": dates[-1], "days": len(dates),
                        "digest_main": R.digest(dates, world.prices, R.UNIVERSE)},
        "yahoo_cache": {"folder": "research/pit-cache/yahoo", **file_digest(CACHE), "series_used": kinds,
                        "last_day": max(dates[sr.last] for sr in world._yh.values() if sr is not None)},
        "splits_cache": {"folder": "research/pit-cache/yahoo-splits", **file_digest(SPLITS)},
    }
    rep["selfcheck"]["audit"] = aud
    rep["selfcheck"]["yahoo_vs_prices_json"] = R.rounded(vs_prices_json(world, b0, end))
    rep = R.rounded(rep)
    if fetched["prices"] or fetched["splits"]:
        print(f"注：这次向 Yahoo 新取了 {len(fetched['prices'])} 个价格文件（{'、'.join(fetched['prices']) or '无'}）、"
              f"{len(fetched['splits'])} 个拆股文件，都存进了 research/pit-cache/")
    return rep, json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n", report(rep)


# ---- report ----
pct, num, share = R.pct, R.num, R.share


def pts(x: float) -> str:
    return f"{x * 100:+.1f} 点"


def report(rep: dict) -> str:
    P, V, PL, SL, M, C, S = rep["params"], rep["verdict"], rep["pools"], rep["slices"], rep["missing"], rep["cells"], rep.get("sources", {})
    order = [k for k, _, _ in POOLS]
    w = M["worst"]
    a1, a2, a3 = (V["ann"][k] for k in ("p1", "p2", "p3"))
    line1 = a1 * 2 / 3

    def cells_text(v: str) -> str:
        return "、".join(f"{CELL_NAME[c]} {pts(r['total_jia'] - r['total_ji'])}" for c, r in C[v]["cells"].items())

    def mdd_text(v: str) -> str:
        return "、".join(f"{CELL_NAME[c]} {pts(r['mdd_gap'])}" for c, r in C[v]["cells"].items())

    kinds = M["kinds"]
    L = [f"# 主账户的正股规则换成「当时的名单」会差多少，那道闸在当时的名单上还值不值（每日实验 15，{DAY}）", "",
         "探索档，结果是**线索**，只记录：不下单、不改 `config/`、不改任何交易代码。表里的收益数都不是能拿到的数，只用来比池子和比做法。", "",
         "## 结论（按事先写的读法，机械地判）", "",
         f"- **③ 先看拿不到价的占比：{'触发——结果只标「' + LOWER_BOUND + '」' if V['lower_bound'] else '没有触发'}。**"
         f"{M['monthly'][0]['day'][:7]} 到 {M['monthly'][-1]['day'][:7]} 共 {len(M['monthly'])} 个月初，当时名单里那一天拿不到价的占比最差是 "
         f"{share(w['share'], 1)}（{w['day']}，{w['members']} 只里 {w['missing']} 只），线是超过 {share(P['missing_line'])}，"
         f"{'过线' if V['lower_bound'] else '离线还有'} {abs(w['share'] - P['missing_line']) * 100:.1f} 个点。"
         "没触发不等于没有偏差：拿不到价的票整段都不在池二、池三里，结果仍然偏乐观（见「不足」）。",
         f"- **① 名单带来多少：{V['first']}。**全段年化（当天收盘成交）：池一 {pct(a1)}，池二 {pct(a2)}（是池一的 {share(V['ratio']['p2'])}），"
         f"池三 {pct(a3)}（是池一的 {share(V['ratio']['p3'])}）；线是池一的三分之二 = {pct(line1)}，"
         f"池二{'在线下' if a2 <= line1 else '在线上'} {abs(a2 - line1) * 100:.1f} 个点、池三{'在线下' if a3 <= line1 else '在线上'} {abs(a3 - line1) * 100:.1f} 个点。"
         + (f"照数字本身是「{V['first_by_numbers']}」，因为 ③ 触发不下结论。" if V["lower_bound"] else ""),
         f"- **② 那道闸（甲 现在的闸 对 己 波动一样的固定仓位）：{V['second']}。**池二、池三 × 前后两半四格里甲的总收益高于己的："
         f"当天收盘成交 {C['same']['higher']} 格、晚一天成交 {C['late']['higher']} 格，取少的 {V['wins_decisive']} 格（线 ≥{P['min_cells']}）。"
         f"每格甲减己：当天收盘 {cells_text('same')}；晚一天 {cells_text('late')}。"
         + (f"照数字本身是「{V['second_by_numbers']}」，因为 ③ 触发不下结论。" if V["lower_bound"] else "")
         + f"甲的最深回撤比己浅多少（正 = 甲浅；不进这条线）：当天收盘 {mdd_text('same')}；晚一天 {mdd_text('late')}。",
         "- 提醒：池二、池三是「修过一部分」的当时名单——离开指数后被买走、倒掉、Yahoo 上已经查不到的票不在里面；闸那一项的己是事后算的尺子，不是能照做的规则。", "",
         "## 读法（`notes/experiments.md` 12-19 晚那一行，原样）", "", "> " + rep["reading"], "",
         "## 做法", "",
         f"- 引擎一点没动：第 5 代那组参数（{P['set']}，总仓位 {P['stocks']['gross_exposure']}、每只上限 {P['max_pos']:.0%}），`momentum.target_weights` 原样，成本 {P['cost']:.2%} × 换手。"
         f"收益按实现日切：全段 {SL['all']['first']} 到 {SL['all']['last']}（{SL['all']['days']:,} 天），前半到 {SL['1']['last']}（{SL['1']['days']:,} 天），后半 {SL['2']['first']} 起（{SL['2']['days']:,} 天）。",
         f"- **池一**：主账户现在的 20 只，`research/blackbox/prices.json`，从 {P['warmup_day']} 起连续跑（和实验 13、14 一样）。",
         f"- **池二**：每一天，当时在标普 500 里、那一天有价的股票，另加 SPY（这一段平均每天 {PL['p2']['candidates']['mean']:.0f} 个候选）。",
         f"- **池三**：每月第一个交易日重建、当月沿用：前一个交易日的成分股里，最近 {P['lookback_dv']} 根日线平均成交额最大的 {P['size3']} 只；条件和实盘建池子一样——"
         f"价格不低于 ${P['min_price']}、到前一天至少 {P['min_history']} 个真实收盘、同一家公司两种股只留成交额大的一只。只用到前一个交易日为止的数。另加 SPY。月内离开指数或没价的，当天起不再是候选。"
         f"（{rep['monthly']['months']} 个月的名单里一共出现过 {rep['monthly']['names_ever']} 只；月内因为离开指数或没价被拿掉的，这一段"
         + ("一次也没有" if not rep['monthly']['dropout_days'] else f"有 {len(rep['monthly']['dropout_names'])} 只、合计 {rep['monthly']['dropout_days']} 个票日") + "。）",
         f"- **池一 b**（只报）：`prices.json` 里今天这 {rep['stocks_today']['n']} 只股票加 SPY，哪天起有价哪天起才是候选。这 {rep['stocks_today']['n']} 只里 {P['first_decision_day']} 那天在标普 500 里而且有价的是 {rep['stocks_today']['in_index_on_first_day']} 只。"
         f"**池四**（只报）：主账户那 10 只 ETF 加每月池三名单的前 {P['size4']} 只。",
         f"- **起点**：池一照旧；其余四个池子从 {P['run_from']} 起连续跑，格子照旧从 {SL['all']['first']} 起算。原因：第 5 代的同组上限是 2，同组名额先给前一天已经持有的票，"
         f"所以前一天拿着什么会影响今天选什么——{P['first_decision_day']} 那天手里的持仓得是规则自己走出来的，不能从空仓开始。（差多少见「核对」。）",
         "- **名单**：`fja05680/sp500` 的历年成分（MIT 许可，提交 a2430f2a；只读它的 csv，不跑、不抄它的代码）。某天的名单 = 日期不晚于那天的最后一行；"
         f"文件止于 {S.get('members', {}).get('last_row', '2026-08-18')}，之后沿用最后一份。",
         "- **价格**：Yahoo 日线的原始返回，存在 `research/pit-cache/yahoo/`（不进仓库）。收益用复权收盘；成交额 = 收盘 × 成交量（Yahoo 这两列是同一口径的拆股调整，乘起来就是美元）。"
         f"池三的「价格不低于 ${P['min_price']}」要的是当时的成交价，Yahoo 的收盘是按后来的拆股调过的（英伟达 2018 年调完只有五六美元），所以另取了拆股记录把它乘回去"
         "（`research/pit-cache/yahoo-splits/`，只取每月排名真正走到的那些票，一只一个很小的请求，取过就读缓存）——这一步原题没写，是做的时候补的，不补的话英伟达到 2020 年年中都进不了池三。",
         f"- **改名的手工接上**（{len(rep['renames'])} 行，表在脚本里和本页 json 的 `renames`）：只接「同一家公司换了代码」的，比如 FB → META、ANTM → ELV、UTX → RTX、BBT → TFC；"
         "被收购的不接。接上的新代码缓存里没有的（GAP、FBIN、DINO、TNL、BFH）各取了一次，存进同一个目录；除此之外脚本不向 Yahoo 要任何价格文件。两家合并成一家新公司、老股东不是简单留在原公司的（PX → LIN、MYL → VTRS、WRK → SW）拿不准，没接。",
         f"- **代码被别的公司重新用了**：{len(rep['unusable'])} 个代码在 Yahoo 上现在是另一家公司或基金（脚本里的 `UNUSABLE`，如 PARA、ANSS、APC、STI），一律不读；"
         "BBT、FB、LB、2020-03-03 之前的 IR 现在也是别家的，靠改名表指到正确的序列上。另外写死一条：某只票第 t 天算「有价」= 那一天有真实收盘（不是往前填的），"
         f"而且在那之前已经有至少 {P['min_prior']} 个真实收盘。名单里同一天有两个代码指到同一条序列的（KORS 和 CPRI），只算一个候选。",
         "- **怎么喂给引擎**：第 t 天把当天的候选各自到第 t 天为止的收盘（票自己寿命内的空档往前填，取最后 260 个）交给 `target_weights`，`held` 照旧传前一天权重里的名字；"
         f"收益 = Σ 权重 × 第二天涨跌 − {P['cost']:.2%} × 换手。持有的票第二天没有价了（序列到头），那只票那天按 0 记，之后不再是候选。",
         "- **闸**：甲 = 引擎原样；乙 = 闸关掉（实验 13 的换法，只在内存里）；己 = 乙那一格的逐日收益乘 k，k = 甲的日波动 ÷ 乙的，每格、每版各算。五个池子的闸都读 `prices.json` 的同一条 SPY。"
         "**晚一天**版照实验 14：同一串权重晚一天才吃到收益，换手和成本跟着产生它的权重记。",
         "- 原文没写清、做的时候定的几处：① 池三的价格线照实盘代码是「不低于 $10」（题里写的是高于 $10，差别只在正好 $10）；② 池三的成交额取那只票自己最近 63 根日线（实盘也是这样），不是日历上最近 63 天；"
         "③「有价」里的 20 个真实收盘是我定的数，新上市、新分拆的票头 20 天算拿不到价（往不利的那边取）；④ ③ 的占比按名单里的代码数算，分母是当天名单的只数。", "",
         "## 一、五个池子并排（引擎原样，当天收盘成交）", "",
         "| | 候选数（平均） | 全段 累计 | 全段 年化 | 夏普 | 最深回撤 | 年换手 | 前半 年化 | 后半 年化 | 去掉最好一年后的年化 | 晚一天版 全段年化 |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for k in order:
        t = PL[k]["table"]
        x = PL[k]["ex_best"]
        L.append(f"| {POOL_NAME[k]} | {PL[k]['candidates']['mean']:.0f} | {pct(t['all']['same']['total'], 0)} | {pct(t['all']['same']['ann'])} | {num(t['all']['same']['sharpe'])} | "
                 f"{pct(t['all']['same']['mdd'])} | {t['all']['turnover_year']:.1f}x | {pct(t['1']['same']['ann'])} | {pct(t['2']['same']['ann'])} | "
                 f"{pct(x['ann'])}（去掉 {x['year']}） | {pct(t['all']['late']['ann'])} |")
    sp = rep["spy_hold"]
    L.append(f"| SPY 一直拿着 | 1 | {pct(sp['all']['total'], 0)} | {pct(sp['all']['ann'])} | {num(sp['all']['sharpe'])} | {pct(sp['all']['mdd'])} | — | "
             f"{pct(sp['1']['ann'])} | {pct(sp['2']['ann'])} | {pct(sp['ex_best']['ann'])}（去掉 {sp['ex_best']['year']}） | — |")
    L += ["", "读法 ① 看的是「全段 年化」那一列的池一、池二、池三。池一 b、池四只报。", "",
          "## 二、逐年（当天收盘成交，按年复利）", ""]
    yrs = sorted(PL["p1"]["years"])
    L += ["| | " + " | ".join(yrs) + " |", "|---|" + "---|" * len(yrs)]
    for k in order:
        L.append(f"| {POOL_NAME[k]} | " + " | ".join(pct(PL[k]["years"][y], 0) for y in yrs) + " |")
    L.append("| SPY 一直拿着 | " + " | ".join(pct(sp["years"][y], 0) for y in yrs) + " |")
    L += ["", f"{yrs[0]} 从 {SL['all']['first']} 起，{yrs[-1]} 到 {SL['all']['last']}。", "",
          "## 三、那道闸：甲（现在的闸）对己（波动一样的固定仓位）", "",
          "| 格 | 当天收盘：甲 累计 | 己 累计 | 甲减己 | 甲 / 己 最深回撤 | k | 晚一天：甲 累计 | 己 累计 | 甲减己 | 甲 / 己 最深回撤 | k |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for c, pk, h in CELLS:
        a, b = C["same"]["cells"][c], C["late"]["cells"][c]
        L.append(f"| {CELL_NAME[c]} | {pct(a['total_jia'])} | {pct(a['total_ji'])} | {pts(a['total_jia'] - a['total_ji'])} | {pct(a['mdd_jia'])} / {pct(a['mdd_ji'])} | {num(a['k'], 3)} | "
                 f"{pct(b['total_jia'])} | {pct(b['total_ji'])} | {pts(b['total_jia'] - b['total_ji'])} | {pct(b['mdd_jia'])} / {pct(b['mdd_ji'])} | {num(b['k'], 3)} |")
    for pk, nm in (("p1", "池一"), ("p1b", "池一 b"), ("p4", "池四")):
        for h in ("1", "2"):
            a, b = PL[pk]["gate"][h]["same"], PL[pk]["gate"][h]["late"]
            L.append(f"| （只报）{nm}·{SLICE_NAME[h]} | {pct(a['jia']['total'])} | {pct(a['ji']['total'])} | {pts(a['jia']['total'] - a['ji']['total'])} | {pct(a['jia']['mdd'])} / {pct(a['ji']['mdd'])} | {num(a['k'], 3)} | "
                     f"{pct(b['jia']['total'])} | {pct(b['ji']['total'])} | {pts(b['jia']['total'] - b['ji']['total'])} | {pct(b['jia']['mdd'])} / {pct(b['ji']['mdd'])} | {num(b['k'], 3)} |")
    whole = "；".join(f"{POOL_NAME[k]} 当天收盘 {pts(PL[k]['gate']['all']['same']['jia']['total'] - PL[k]['gate']['all']['same']['ji']['total'])}、"
                     f"晚一天 {pts(PL[k]['gate']['all']['late']['jia']['total'] - PL[k]['gate']['all']['late']['ji']['total'])}" for k in ("p2", "p3"))
    raw = "；".join(f"{POOL_NAME[k]} 甲 {pct(PL[k]['gate']['all']['same']['jia']['total'], 0)} / 乙 {pct(PL[k]['gate']['all']['same']['yi']['total'], 0)}，"
                   f"最深回撤 {pct(PL[k]['gate']['all']['same']['jia']['mdd'])} / {pct(PL[k]['gate']['all']['same']['yi']['mdd'])}" for k in ("p1", "p2", "p3"))
    L += ["", f"读法 ② 数的是前四行：当天收盘 {C['same']['higher']} 格、晚一天 {C['late']['higher']} 格甲高于己。池一那两行就是实验 13、14 的主池。"
          f"全段另算一个 k 的甲减己（只描述）：{whole}。不调波动、直接比甲和乙（闸关掉）的全段累计和最深回撤（当天收盘，只描述）：{raw}。", "",
          "## 四、拿不到价的", "",
          "| 年份 | 月初个数 | 拿不到价的占比：平均 | 最差的月初 |", "|---|---|---|---|"]
    for y, v in M["by_year"].items():
        L.append(f"| {y} | {v['months']} | {share(v['mean'], 1)} | {share(v['max'], 1)} |")
    L += ["", f"{SL['all']['first'][:4]}–{SL['all']['last'][:4]} 这一段名单里出现过 {M['tickers_seen']} 个代码，其中 {M['tickers_missing']} 个至少有一天拿不到价，"
          f"{M['tickers_missing_all']} 个在名单里的日子整段都拿不到。按去向分（只是描述；「被买走」只认 `quotelinks/us-delisted-companies` 那张表，CC BY 4.0，它只覆盖 2021-10 以后、退市时市值 10 亿美元以上的，"
          "所以 2018–2021 年被收购的大多落在「其他 / 不知道」里；「倒掉」是脚本里手写的 4 只）：", "",
          "| 去向 | 整段拿不到价 | 只缺一部分日子 |", "|---|---|---|"]
    for kind in (BOUGHT, FAILED_KIND, OTHER):
        L.append(f"| {kind} | {kinds[kind]['all']} | {kinds[kind]['part']} |")
    allm = [m for m, v in M["names"].items() if v["all"]]
    L += ["", "整段拿不到价的代码：" + "、".join(f"{m}（{M['names'][m]['kind'][:1] if M['names'][m]['kind'] != OTHER else '？'}）" for m in allm)
          + "。括号里：被 = 被买走，倒 = 倒掉，？ = 其他 / 不知道。", "",
          "## 五、持有过的票里后来离开指数的", "",
          "| | 持有过的股票（只数） | 其中后来离开了指数 | 其中价格已经到头 | 持有天数里落在「后来离开」那些票上的占比 | 持有时价格到头、按 0 记的次数 |",
          "|---|---|---|---|---|---|"]
    for k in ("p2", "p3", "p4"):
        h = rep["held"][k]
        L.append(f"| {POOL_NAME[k]} | {h['names']} | {h['left_index']} | {h['series_ended']} | {share(h['days_in_left'] / h['days_all'] if h['days_all'] else 0)} | {len(h['dead'])} |")
    dead = "；".join(f"{POOL_NAME[k]}——" + ("、".join(f"{s}（{d}）" for d, s in rep["held"][k]["dead"]) or "没有") for k in ("p2", "p3", "p4"))
    jumps = "；".join(f"{POOL_NAME[k]}——" + "、".join(f"{s} {d} {r * 100:+.0f}%" for d, s, r in rep["held"][k]["jumps"][:5]) for k in ("p2", "p3"))
    L += ["", "「后来离开了指数」= 不在名单最后一份（2026-08-18）里。只数从第一个决定日起算，不含 SPY 和 ETF。"
          f"持有时价格到头的（那一天按 0 记）：{dead}。", "",
          f"持有的票单日涨跌最大的几次（查数据有没有坏点用，只描述）：{jumps}。", "",
          "## 核对", "",
          "- **池一逐数对上实验 13、14**：本脚本的包装层在固定的 20 只上，逐日收益和 `research_evolve_persist.series` 完全相同（每一位）；闸关掉的版本和 `research_regime_gate.gated_series` 逐日相同；"
          "晚一天版和 `research_fill_lag.both` 逐日相同。" + ("三段（全段、前半、后半）甲、乙、己的累计、夏普、回撤、波动，当天收盘版对上实验 13 的 json、两版都对上实验 14 的 json（差 ≤2e-6）。" if rep["selfcheck"]["exp13_cells"] and rep["selfcheck"]["exp14_cells"] else "（实验 13 / 14 的 json 这次没对。）"),
          "- **从哪天起跑**（只描述）：同一个池子从 " + P["run_from"] + " 起连续跑，和从 " + P["first_decision_day"] + " 空仓起跑，" + SL["all"]["first"] + " 之后逐日收益不同的天数和全段累计的差——"
          + "；".join(f"{POOL_NAME[k]} {v['days_different']} 天（最后一次 {v['last_day_different'] or '—'}），累计 {pct(v['total'], 1)} 对 {pct(v['total_flat_start'], 1)}，差 {pts(v['diff'])}" for k, v in rep["alt_start"].items()) + "。表里用的都是前一种。",
          f"- 己的逐日标准差和甲的差不超过 1e-12（每个池子、每格、每版）。跑完 `momentum.is_bullish`、`backtest.COST` 还是原来的，三个引擎文件的哈希前后一样；读法和 `notes/experiments.md` 逐字一致。",
          ]
    yv = rep["selfcheck"].get("yahoo_vs_prices_json")
    if yv:
        L.append(f"- 两份价格互相对：缓存里 Yahoo 的复权收盘和 `prices.json`（也是 Yahoo，早些时候取的）在两边都有的 {yv['names']} 只股票上，这一段逐日涨跌最大差 {yv['max_abs_daily_diff'] * 100:.3f} 个点"
                 + (f"；差超过 0.1 个点的：{'、'.join(yv['names_over_10bp'])}。" if yv["names_over_10bp"] else "，没有一只超过 0.1 个点。"))
    aud = rep["selfcheck"].get("audit")
    if aud:
        L.append("- 改名表逐行核过 Yahoo 给的公司名（对不上的那一行作废、那只票算没价）：" + ("全部对上。" if not aud["renames_refused"] else "作废的 " + "、".join(f"{k}（{v}）" for k, v in aud["renames_refused"].items()) + "。")
                 + "成分股自己的序列比它进指数晚十个交易日以上才开始的：" + ("、".join(f"{k}（{v} 起）" for k, v in aud["late_starts"].items()) or "没有") + "——都在脚本里写明了原因，多出一个脚本就报错。")
    L += ["- `--selftest` 用造的小数据验：名单变动当天生效、不提前；月初重建只用到前一天的数（之后的价格、当天的价格改掉，名单不变；前一天的改了才变）；代码被重用的不会混进来（`UNUSABLE`、改名表的截止日、真实收盘不够 20 个的）；"
          "同一条序列两个代码只算一个；价格到头那天按 0 记、之后不再是候选；拆股乘回去的价格；三条线在造的数上的判法。", "",
          "## 不足", "",
          f"- **修过以后仍然偏乐观。**拿不到价的票不在池二、池三里：这一段名单里出现过的 {M['tickers_seen']} 个代码有 {M['tickers_missing_all']} 个整段没有价"
          f"（被买走 {kinds[BOUGHT]['all']}、倒掉 {kinds[FAILED_KIND]['all']}、其他或不知道 {kinds[OTHER]['all']}）。被买走的多半是溢价收购，少了它们未必吃亏；"
          "倒掉的三家银行（SIVB、SBNY、FRC）和后来才出事的票，规则当时会不会拿着、亏多少，这份数据答不了。Yahoo 只留现在还在交易的代码，这是免费数据的底线。",
          "- **2026 年刚退市或改名的大票整段都没有**：缓存里有 21 个代码 Yahoo 只回了抬头、没有行（EA、K、WBD、AES、AVB、EQR、KVUE、IPG、CMA 等），它们 2018 年以来一直在指数里，现在一律算拿不到价；"
          "其中有些可能只是换了代码（我不知道的改名接不上）。③ 的占比因此从 2018 年起就垫着这一块。",
          "- **名单是别人手工维护的**（`fja05680/sp500`，作者自己说靠维基百科的变更记录加手工查证），止于 2026-08-18，之后三个多月沿用最后一份；个别地方两个代码重叠（KORS 和 CPRI 同时在 2016–2018 的名单里），我只按序列去重，没有逐行核它。",
          f"- **改名表是手工的**（{len(rep['renames'])} 行），靠我对这些公司的了解加 Yahoo 给的公司名核对；漏接的算拿不到价（偏乐观那一边），接错的会把别家的价格混进来（查过名字，但没有第二个来源）。"
          "拿不准没接的：PX → LIN、MYL → VTRS（Yahoo 的 LIN、VTRS 其实带着它们的历史）、WRK → SW。改了名但新代码也没数据的：COG → CTRA、CBS → VIAC → PARA → PSKY、DISCA / DISCK → WBD、CDAY → DAY。",
          "- **代码被重用只能靠人看**：序列开始得晚的会被自动拦下，但像 BBT、PARA、IR 这种「别家的序列很长、时间上又和原来那家重叠」的，是我逐个对公司名找出来的，可能还有没看出来的。",
          "- **Yahoo 的复权价有坏点**：分拆、特别分红的处理不保证干净（比如 DD 在 2019-06-03 那天 +18%，那天是它分拆 Corteva、同时并股的日子）。上面「单日涨跌最大的几次」是给人查的，我没有逐个核。",
          "- **成交额是 Yahoo 的**（全市场合并量），实盘建池子用的是 Alpaca 的 IEX 量，排名会有出入；实盘的候选也不限标普 500。池三是「同一条规则放在当时的标普 500 上」，不是实盘池子的历史。",
          "- **SPY 也是候选**（引擎要它判闸，和实验 13 的另一批标的一样）；池二里同一家公司的两种股（GOOG / GOOGL 等）都是候选，没有去重。",
          "- **价格到头按 0 记**：最后一个收盘之后发生了什么（退市前最后一天的跳空、现金对价和收盘价的差）不知道。",
          "- **己是事后算的尺子**：k 用整格的波动事后算，不是能照做的规则；闸那一项只回答「同样波动下择时有没有多赚」。",
          "- **当天收盘成交是上界**（实验 14）：晚一天版并排给了，实盘在两者之间。成本两版都只扣 0.05% × 换手，池二这种每天从五百只里挑的做法，真实成本多半更高。",
          "- **只有 2018–2026 这一段**、一次拖得久的下跌（2022）；四格只是这一段历史上的四个数。第 5 代参数本身是在今天的名单上、这一段里搜出来的。", "",
          "## 重算", "",
          "`python3 -m hero.research_pit_pool`（四个进程一分钟上下，缓存都在的时候；要 `research/pit-cache/` 里的价格缓存和 `/home/user/fja05680/sp500/` 的名单，路径可用 `--members`、`--delisted` 改）；"
          "`--check` 重算后和本页的 json、md 比对；`--selftest` 先跑造数据的检查，再跑真实价格上的核对。"
          + (f"价格缓存 {S['yahoo_cache']['files']} 个文件，摘要 {S['yahoo_cache']['sha256']}；拆股缓存 {S['splits_cache']['files']} 个，摘要 {S['splits_cache']['sha256']}；名单 csv 摘要 {S['members']['sha256']}。" if S else ""), ""]
    return "\n".join(L)


# ---- selftest ----
def synth_world(n_syms: int = 14, **kw) -> tuple[World, dict]:
    """Made-up prices (research_evolve_persist.synth) with made-up volumes and a made-up list. S01 .. S13 play the
    index; the list changes on known days."""
    dates, prices = R.synth(1150, n_syms)
    n = len(dates)
    rows = {}
    for j, s in enumerate(sorted(x for x in prices if x != R.REGIME)):
        vol = [1e5 * (j + 1) * (1 + 0.1 * ((i * (j + 3)) % 7)) for i in range(n)]
        rows[s] = [(d, c, v, c) for d, c, v in zip(dates, prices[s], vol)]
    names = sorted(rows)
    base = frozenset(names[:10])                                 # S01 .. S10
    d_join, d_leave = dates[620], dates[700]
    members = Members([(dates[0], base), (d_join, base | {names[10]}), (d_leave, (base | {names[10]}) - {names[2]})])
    info = {"names": names, "join": 620, "leave": 700, "rows": rows}
    world = World(dates, prices, members,
                  rows_of=lambda y: (rows.get(y), y), splits_of=lambda y: [], renames=kw.get("renames", {}),
                  unusable=kw.get("unusable", {}), same=kw.get("same", {}))
    return world, info


def selftest() -> int:
    fails = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + note if note and not cond else ''}")
        if not cond:
            fails.append(name)

    W, C = R.WARMUP, backtest.COST
    h0, engine_fn = G.file_hashes(), momentum.is_bullish

    # 1. the wrapper on a fixed pool is the engine (made-up prices)
    world, info = synth_world()
    dates, n, names = world.dates, world.n, info["names"]
    main = [R.REGIME] + names[:3]
    closes = {s: world.prices[s] for s in main}
    p_fixed = Pool(world, "fixed", main, {s: world.fixed[s] for s in main})
    a = walk(p_fixed, GEN5, R.REGIME, R.MAX_POS, W, n)
    b = walk(p_fixed, GEN5, R.REGIME, R.MAX_POS, W, n, bear=[False] * n)
    fb = F.both(closes, GEN5, R.REGIME, R.MAX_POS, W, n)
    ok("a. fixed pool, made-up prices: same close is research_evolve_persist.series day by day, to the last bit",
       a["same"] == R.series(closes, GEN5, R.REGIME, R.MAX_POS, W, n) and len(a["same"]) == n - 1 - W and not a["dead"])
    ok("a. gate off is research_regime_gate.gated_series; one day late is research_fill_lag.both; the engine's test is put back",
       b["same"] == G.gated_series(closes, GEN5, R.REGIME, R.MAX_POS, W, n, [False] * n) and a["late"] == fb["late"]
       and a["turn"] == fb["turn"] and b["same"] != a["same"] and momentum.is_bullish is engine_fn)

    # 2. the list by day
    p2 = Pool(world, "members", own={R.REGIME: world.fixed[R.REGIME]})
    j, lv = info["join"], info["leave"]
    ok("b. a name that joins the list on day D is a candidate on D and not on D - 1; one that leaves on E is gone on E, there on E - 1",
       names[10] not in p2.cand(j - 1) and names[10] in p2.cand(j) and names[2] in p2.cand(lv - 1) and names[2] not in p2.cand(lv)
       and R.REGIME in p2.cand(j) and len(p2.cand(j)) == 12 and len(p2.cand(lv)) == 11 and names[11] not in p2.cand(n - 1))
    mem = Members([("2018-01-02", frozenset("A")), ("2018-03-01", frozenset("AB"))])
    ok("b. the list on a day is the last row on or before it; nothing before the first row; rows must be in date order",
       mem.at("2018-02-28") == {"A"} and mem.at("2018-03-01") == {"A", "B"} and mem.at("2030-01-01") == {"A", "B"}
       and mem.at("2018-01-01") == frozenset() and _raises(lambda: Members([("2018-03-01", frozenset()), ("2018-01-02", frozenset())])))

    # 3. the monthly list reads nothing after the day before
    s0 = bisect.bisect_left(dates, "2017-01-03")
    t0 = month_starts(dates, s0, n)[2]
    base_rank = ranked(world, t0)

    def bent(from_day: int, vol_x: float = 50.0, sym: str | None = None) -> World:
        sym = sym or names[0]
        w2, i2 = synth_world()
        rows2 = dict(i2["rows"])
        rows2[sym] = [(d, c * (3 if k >= from_day else 1), v * (vol_x if k >= from_day else 1), a_ * (3 if k >= from_day else 1))
                      for k, (d, c, v, a_) in enumerate(rows2[sym])]
        w2.rows_of = lambda y: (rows2.get(y), y)
        return w2

    ok("c. the monthly list: prices and volumes changed from the rebuild day on leave it as it was; changed on the "
       "day before, it moves; the smallest name by volume is not first, the largest is",
       ranked(bent(t0), t0) == base_rank and ranked(bent(t0 - 1), t0) != base_rank
       and base_rank[0][1] == names[9] and [s for _, s in base_rank] == [s for _, s in sorted(base_rank, reverse=True)]
       and len(base_rank) == 10 and month_starts(dates, t0, n)[0] == t0 and month_starts(dates, t0 + 1, n)[0] > t0 + 15)
    pools3 = monthly_pools(world, s0, n - 1, size=4)
    p3 = Pool(world, "monthly", own={R.REGIME: world.fixed[R.REGIME]}, monthly=pools3)
    t_in = max(k for k in pools3 if k < lv)                       # the month names[2] leaves the list in
    lv_pool = Pool(world, "monthly", own={R.REGIME: world.fixed[R.REGIME]}, monthly={t_in: [names[2], names[9]]})
    ok("c. inside a month a name on the list stops being a candidate the day it leaves the index; the list itself is "
       "not rebuilt before the next month",
       lv_pool.cand(lv - 1) == [R.REGIME, names[2], names[9]] and lv_pool.cand(lv) == [R.REGIME, names[9]]
       and p3.month_list(t_in + 3) == pools3[t_in] and all(len(v) == 4 for v in pools3.values()))
    full = [(dv, s) for dv, s in base_rank]
    ok("c. pick() is hero.research_universe.top_by_company once the names under the price floor are taken out; one "
       "share class per company",
       pick(world, base_rank, t0 - 1, 5) == top_by_company([(dv, s) for dv, s in full if world.raw_close(s, t0 - 1) >= MIN_PRICE], {}, 5)
       and _pick_same(world, base_rank, t0, names))

    # 4. tickers that are not the company
    rows = info["rows"]
    late_rows = {**rows, "NEW": rows[names[4]][600:]}            # another company's series, starting on day 600
    w4 = World(dates, world.prices, Members([(dates[0], frozenset(names[:3] + ["NEW", "OLD", "BAD", "DUP"]))]),
               rows_of=lambda y: (late_rows.get(y), y), splits_of=lambda y: [],
               renames={"OLD": (names[5], dates[650], "", ""), "DUP": (names[0], None, "", "")}, unusable={"BAD": "reused"}, same={})
    late_rows["OLD"] = rows[names[6]]                             # after the cut-off the ticker is another series
    late_rows["BAD"] = rows[names[7]]
    ok("d. a series that starts while the ticker is already in the list has no price before it starts, nor for its "
       f"first {MIN_PRIOR} closes; then it does",
       "NEW" not in w4.day(599)["cands"] and "NEW" not in w4.day(600 + MIN_PRIOR - 1)["cands"] and "NEW" in w4.day(600 + MIN_PRIOR)["cands"]
       and "NEW" in w4.day(599)["missing"])
    ok("d. a ticker in UNUSABLE is never read, however long its series; a rename with a cut-off day reads the other "
       "series before that day and its own from that day on; two tickers on one series are one candidate",
       "BAD" not in w4.day(700)["cands"] and "BAD" in w4.day(700)["missing"] and names[7] not in w4.day(700)["cands"]
       and names[5] in w4.day(649)["cands"] and "OLD" not in w4.day(649)["cands"]
       and "OLD" in w4.day(650)["cands"] and names[5] not in w4.day(650)["cands"]
       and w4.day(700)["cands"].count(names[0]) == 1 and "DUP" not in w4.day(700)["missing"] and w4.day(700)["n"] == 7)

    # 5. a price that ends
    end_day = 760
    cut_rows = {**rows, names[1]: rows[names[1]][: end_day + 1]}
    w5 = World(dates, world.prices, Members([(dates[0], frozenset(names[:6]))]), rows_of=lambda y: (cut_rows.get(y), y),
               splits_of=lambda y: [], renames={}, unusable={}, same={})
    only = Pool(w5, "fixed", [R.REGIME, names[1]], {R.REGIME: w5.fixed[R.REGIME], names[1]: w5.series(names[1])})
    sr = w5.series(names[1])
    ok("e. a series that ends: the day after its last close is paid 0.0, not a made-up price; has_price is false from then on",
       step(sr, end_day) == 0.0 and step(sr, end_day - 1) == sr.adj[end_day] / sr.adj[end_day - 1] - 1 and sr.last == end_day
       and has_price(sr, end_day) and not has_price(sr, end_day + 1) and names[1] not in only.cand(end_day + 1)
       and names[1] in w5.day(end_day + 1)["missing"])
    always = {"momentum_lookback": 1, "trend_sma": 2, "top_n": 2, "rsi_max": 101, "gross_exposure": 0.8,
              "rsi_applies_to_holdings": True, "macro_scale": 1.0, "rank_buffer": 0, "group_cap": 0}
    up = make_series(n, w5.ix, [(d, 100.0 * 1.01 ** i, 1e6, 100.0 * 1.01 ** i) for i, d in enumerate(dates[: end_day + 1])])
    reg = make_series(n, w5.ix, [(d, 100.0 * 1.001 ** i, 1e6, 100.0 * 1.001 ** i) for i, d in enumerate(dates)])
    toy = Pool(w5, "fixed", ["REG", "UP"], {"REG": reg, "UP": up})
    r5 = walk(toy, always, "REG", 0.5, end_day - 3, end_day + 4, count_from=0)
    i = end_day - (end_day - 3)
    ok("e. in the loop: a held name whose price ends is paid 0.0 that day (counted once), is sold the next day at "
       "the usual cost, and never comes back; the late leg is paid 0.0 for it too",
       r5["dead"] == [[end_day + 1, "UP"]] and abs(r5["same"][i] - (0.4 * 0.001)) < 1e-12
       and abs(r5["same"][i - 1] - (0.4 * 0.01 + 0.4 * 0.001)) < 1e-12
       and abs(r5["turn"][i + 1] - 0.5) < 1e-12 and abs(r5["same"][i + 1] - (0.5 * 0.001 - C * 0.5)) < 1e-12
       and abs(r5["late"][i + 1] - (0.4 * 0.001)) < 1e-12 and r5["held"]["UP"] == 4 and r5["turn"][i + 2] == 0)
    gap = make_series(5, {d: k for k, d in enumerate("abcde")}, [("a", 1, 1, 1.0), ("b", 2, 1, 2.0), ("d", 4, 1, 4.0)])
    ok("e. series: gaps inside a life are forward-filled for the engine but are not real closes; nothing after the end",
       gap.adj == [1.0, 2.0, 2.0, 4.0, None] and gap.close[2] is None and gap.cnt == [0, 1, 2, 2, 3, 3] and (gap.first, gap.last) == (0, 3)
       and make_series(3, {"a": 0}, [("z", 1, 1, 1.0)]) is None)

    # 6. splits: the price as it traded
    w6 = World(dates, world.prices, world.members, rows_of=lambda y: (rows.get(y), y),
               splits_of=lambda y: [(dates[500], 4.0), (dates[900], 10.0)] if y == names[0] else None, renames={}, unusable={}, same={})
    c0 = w6.series(names[0]).close
    ok("f. the price floor reads Yahoo's close times the splits dated after that day; a failed split request is "
       "recorded and counts as no split",
       w6.raw_close(names[0], 499) == c0[499] * 40.0 and w6.raw_close(names[0], 500) == c0[500] * 10.0
       and w6.raw_close(names[0], 900) == c0[900] and w6.raw_close(names[1], 10) == w6.series(names[1]).close[10]
       and w6.splits_failed == [names[1]])

    # 7. the reading
    ok("g. third item: more than a quarter without a price -> lower bound and no verdict on the other two; exactly a "
       "quarter does not trigger",
       judge(0.2501, {"p1": 0.15, "p2": 0.01, "p3": 0.01}, {"same": 0, "late": 0})["first"] == NO_VERDICT
       and judge(0.2501, {"p1": 0.15, "p2": 0.01, "p3": 0.01}, {"same": 0, "late": 0})["second"] == NO_VERDICT
       and judge(0.2501, {"p1": 0.15, "p2": 0.01, "p3": 0.01}, {"same": 0, "late": 0})["first_by_numbers"] == LIST_MADE_IT
       and judge(0.25, {"p1": 0.15, "p2": 0.2, "p3": 0.2}, {"same": 4, "late": 4})["lower_bound"] is False)
    ok("g. first item: either pool at or under two thirds of p1 -> the list made it; both above -> small",
       judge(0.1, {"p1": 0.15, "p2": 0.0999, "p3": 0.14}, {"same": 4, "late": 4})["first"] == LIST_MADE_IT
       and judge(0.1, {"p1": 0.15, "p2": 0.14, "p3": 0.0999}, {"same": 4, "late": 4})["first"] == LIST_MADE_IT
       and judge(0.1, {"p1": 0.15, "p2": 0.1001, "p3": 0.14}, {"same": 4, "late": 4})["first"] == LIST_SMALL
       and judge(0.1, {"p1": 0.15, "p2": 0.3, "p3": -0.05}, {"same": 4, "late": 4})["first"] == LIST_MADE_IT)
    ok("g. second item: the version with fewer cells decides; under three -> only on today's list",
       judge(0.1, {"p1": 0.15, "p2": 0.2, "p3": 0.2}, {"same": 4, "late": 2})["second"] == ONLY_TODAY
       and judge(0.1, {"p1": 0.15, "p2": 0.2, "p3": 0.2}, {"same": 2, "late": 4})["second"] == ONLY_TODAY
       and judge(0.1, {"p1": 0.15, "p2": 0.2, "p3": 0.2}, {"same": 3, "late": 3})["second"] == UNCHANGED
       and judge(0.1, {"p1": 0.15, "p2": 0.2, "p3": 0.2}, {"same": 4, "late": 3})["wins_decisive"] == 3)
    g = {pk: {h: {v: {"k": 1.0, "jia": {"total": 0.5 + (pk == "p2"), "mdd": -0.2}, "ji": {"total": 1.0, "mdd": -0.3}} for v, _ in VERSIONS}
              for h in ("1", "2")} for pk in ("p2", "p3")}
    cc = count_cells(g)
    ok("g. a cell is won when jia's total is strictly above ji's",
       cc["same"]["higher"] == 2 and cc["late"]["cells"]["p3_1"]["higher"] is False and abs(cc["same"]["cells"]["p2_1"]["mdd_gap"] - 0.1) < 1e-12)
    ok("g. classification: the hand-written failures first, then the delisting table (also under the later ticker), else other",
       classify("SIVB", {"SIVB": "acquired"}) == FAILED_KIND and classify("ATVI", {"ATVI": "acquired"}) == BOUGHT
       and classify("CDAY", {"DAY": "taken_private"}) == BOUGHT and classify("ZZZ", {}) == OTHER)
    wb = without_best_year([0.1, 0.1, -0.05, 0.02], ["2018-01-02", "2018-01-03", "2019-01-02", "2019-01-03"])
    ok("g. without the best year: that year's days are taken out and the rest compounded",
       wb["year"] == "2018" and abs(wb["total"] - (0.95 * 1.02 - 1)) < 1e-12 and wb["days"] == 2)

    # 8. end to end on made-up data, twice; nothing after the last day used changes it
    kw = {"first_end": "2018-09-28", "second_start": "2018-10-01", "last": dates[-2], "cross": False, "run_from": "2017-02-01"}
    r1 = build(synth_world()[0], main, names[:6], {}, 1, **kw)
    r2 = build(synth_world()[0], main, names[:6], {}, 2, **kw)
    ok("h. end to end twice (1 process, 2 processes): identical, serializable, the page renders with the reading in it",
       r1 == r2 and json.loads(json.dumps(r1)) == r1 and READING in report(r1) and len(report(r1)) > 3000)
    t1 = r1["pools"]["p2"]["table"]
    ok("h. the halves' days add up; both versions cover the same days; the verdict is the one the numbers give",
       t1["1"]["same"]["days"] + t1["2"]["same"]["days"] == t1["all"]["same"]["days"] == t1["all"]["late"]["days"]
       and r1["verdict"]["wins_decisive"] == min(r1["cells"]["same"]["higher"], r1["cells"]["late"]["higher"])
       and r1["missing"]["worst"]["share"] == max(m["share"] for m in r1["missing"]["monthly"])
       and r1["params"]["run_from"] == "2017-02-01" and r1["alt_start"]["p2"]["days"] == t1["all"]["same"]["days"])
    ok("i. the reading is the text in notes/experiments.md, word for word; nothing on disk or in the engine moved",
       READING in NOTES.read_text() and "__" not in READING and G.file_hashes() == h0 and momentum.is_bullish is engine_fn
       and backtest.COST == C)

    # 9. real prices
    try:
        fetched = {"prices": [], "splits": []}
        rw = real_world(MEMBERS_CSV, fetched)
        rd, rn = rw.dates, rw.n
        b0 = R.decision_days(rd)[0]
        end = K.halves(rd, b0)["2"][1]
        s0r = bisect.bisect_left(rd, RUN_FROM)
        aud = audit(rw, s0r, end)
        cl = {s: rw.prices[s] for s in R.UNIVERSE}
        pf = Pool(rw, "fixed", R.UNIVERSE, {s: rw.fixed[s] for s in R.UNIVERSE})
        ra = walk(pf, GEN5, R.REGIME, R.MAX_POS, W, rn)
        ok(f"j. real prices, p1: same close is research_evolve_persist.series over all {len(ra['same']):,} days, to the last bit; "
           "one day late is research_fill_lag.both",
           ra["same"] == R.series(cl, GEN5, R.REGIME, R.MAX_POS, W, rn) and ra["late"] == F.both(cl, GEN5, R.REGIME, R.MAX_POS, W, rn)["late"]
           and rd[b0] == "2018-01-05" and rd[end] == K.LAST and rd[s0r] == RUN_FROM)
        d18 = rw.day(b0)
        ok("j. real list: about 500 tickers a day; FB is read as META, BBT as TFC, IR as TT before 2020-03-03 and as "
           "itself after; PARA is never read; KORS and CPRI are one candidate",
           495 <= d18["n"] <= 510 and "META" in d18["cands"] and "FB" not in d18["cands"] and "TFC" in d18["cands"]
           and "BBT" not in d18["cands"] and "TT" in d18["cands"] and "IR" not in d18["cands"]
           and "IR" in rw.day(rd.index("2020-06-01"))["cands"] and "TT" in rw.day(rd.index("2020-06-01"))["cands"]
           and "PARA" in rw.day(rd.index("2023-06-01"))["missing"] and d18["cands"].count("CPRI") == 1
           and not aud["renames_refused"] and set(aud["late_starts"]) <= set(KNOWN_LATE), str(aud))
        nv = rw.series("NVDA")
        ok("j. real splits: NVDA's close on 2018-01-05 times its later splits is the price it traded at (above $200)",
           nv.close[b0] < 10 and 200 < rw.raw_close("NVDA", b0) < 230, f"{nv.close[b0]} / {rw.raw_close('NVDA', b0)}")
    except (RuntimeError, SystemExit) as e:
        ok("j. real prices", False, str(e))

    print("selftest:", "OK" if not fails else f"{len(fails)} FAILED")
    return 1 if fails else 0


def _pick_same(world: World, base_rank: list, t0: int, names: list[str]) -> bool:
    """Two names declared one company: only the one with the larger dollar volume is kept."""
    w2, _ = synth_world(same={names[8]: names[9]})
    got = pick(w2, ranked(w2, t0), t0 - 1, 10)
    return names[9] in got and names[8] not in got and len(got) == 9 and got == top_by_company(ranked(w2, t0), {names[8]: names[9]}, 10)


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
    members = Path(args[args.index("--members") + 1]) if "--members" in args else MEMBERS_CSV
    delisted = Path(args[args.index("--delisted") + 1]) if "--delisted" in args else DELISTED_CSV
    t0 = time.monotonic()
    rep, text, md = compute(procs, members, delisted)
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
    V, M = rep["verdict"], rep["missing"]
    print(f"③ 最差的月初 {M['worst']['day']} 拿不到价 {M['worst']['share']:.1%} -> {V['third']}")
    print(f"① 全段年化 池一 {V['ann']['p1']:.2%} / 池二 {V['ann']['p2']:.2%} / 池三 {V['ann']['p3']:.2%} -> {V['first']}")
    print(f"② 甲高于己：当天收盘 {rep['cells']['same']['higher']} 格、晚一天 {rep['cells']['late']['higher']} 格 -> {V['second']}")
    print(f"wrote {PATH.relative_to(R.ROOT)} and {md_path.relative_to(R.ROOT)}（{took:.0f} 秒，{procs} 个进程）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
