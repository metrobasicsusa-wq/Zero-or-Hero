"""Each month's 100 most traded companies as the live rule would have had them, 2018-01 on, with the companies that
have since left the tape (daily experiment 30, phase 1; the reading is the 01-01 evening row of notes/experiments.md,
written before any of this was fetched). No return of any kind is computed here: only who was on the list.

Why again: the 11-21 lists (research_shock_pit) took the broker's inactive names and asked for their bars the way one
asks for a listed name. In 34 months not one departed company made a list, and 140 of 1,304 came back with bars. The
bars endpoint reads a symbol as "the company that holds it on the `asof` day" (today by default), so a company that
left has to be asked for with a day on which it still held its symbol.

Candidates, whatever their tradable / shortable / fractionable flags say today:
  a  every asset the broker lists, active and inactive (an asset now shown as OTC or inactive may have been on
     NYSE / NASDAQ before; only ARCA / AMEX / BATS listings are dropped);
  b  Alpha Vantage LISTING_STATUS state=delisted: assetType Stock, delistingDate >= 2018-01-01 (one request, three
     tries 20 s apart; a header alone or a note is a failure, never an empty success);
  c  the S&P 500 members since 2017 that have left the index (research/pit-lists/sp500-symbols.json, written in the
     container from the table research_pit_pool reads: `python3 -m hero.research_pit_lists members`).
Which day each is asked with:
  listed / still at the broker   no asof (today): the company that holds the symbol now, with its older tickers;
  b                              the last day of the month before (delisting day - 10 days);
  c                              the last day the table shows it as a member;
  a, inactive, no date anywhere  first the raw tape (asof "-": the symbol as it traded, no mapping), cut into
                                 stretches at gaps of more than GAP sessions; every stretch that reaches FLOOR is
                                 asked for again with asof = its own last day. A dated name (b, c) that comes back
                                 empty goes the same way, and so does every inactive name that has a date (the date
                                 may be another holder's): a stretch already kept is not asked for twice. If "-" is
                                 refused these are asked the 11-21 way and it is written at the top.
A series is cut at gaps of more than GAP sessions and the stretch around the asked day is the company (for a listed
name: the last stretch), so a reused ticker cannot glue two companies together; other stretches that reach FLOOR
are kept as names of their own, never dropped quietly.

The same company twice:
  (i)  one key per company name (research_universe.company), the larger dollar volume stays, as the live rule;
  (ii) two series whose raw closes are identical on at least 60 of their last 63 common sessions are one company
       (a rename, or the same name asked twice; fewer than 60 common sessions never count): the one that trades on
       stays. Every pair is recorded, and whether the one removed had the longer history.

The list for a month (hero/universe.py, research_universe.monthly_pools), built for its first session t from data
before t only: letters only; not a fund by name (FUND_NAME; Alpha Vantage's ETF rows are never asked for); still
trading on or after t; raw close >= $10 on the last session before t; first bar at least 252 sessions before t;
one share class per company; ranked by the mean of raw close x raw volume over the 63 sessions before t (a session
without a bar counts 0). The top KEEP = 130 are stored, the first SIZE = 100 are the list.

Bars: /v2/stocks/bars, 1Day, feed sip, adjustment raw, from 2016-12-01, 200 symbols a request, 10,000 bars a page.
Only names whose best 63-session average ever reached FLOOR are kept in memory; the page says whether every
month's 130th name is above it. Nothing but the lists, each name's first and last day and counts is written: no
price series.

The three checks (`check`, offline, on the committed file; the row's (3)), and what the row left open, fixed here
before any list existed:
  (a) against data/universe/<month>.json, by symbol: at most 5 names on one list only, or else every such name
      between 80 and 125 in our order (a name we do not rank at all fails it);
  (b) the ten names that left: "the years it should be in" = the windows in LEFT; a month on a list counts when the
      name is there under that symbol inside its window;
  (c) the S&P members by dollar volume from the Yahoo cache (research_pit_pool's reader, its own table of renames and
      share classes), the first 40 of each month against our 100. The number of the row is the plain count. BRK.B is
      in those 40 in 106 of 107 months and the live rule takes no symbol with a dot, so beside it the page gives the
      count without what the rule itself refuses (a dot in the symbol, under $10, a fund by name, a second share
      class). Which of the two the row means is for whoever wrote it; the exit code follows the plain count.

lists.json (read "problems" and "usable" first):
  months[month] = {"first_session", "data_to", "top": [[id, mean dollar volume] x 130, in order; the list is the first
                   100], "cut": the 100th's dollars, "excluded": [[id, why, dollars]] (would have stood in the 130 but
                   for the rule: fund / price / history / class:<id kept>), "live": only where data/universe has the month}
  names[id]     = {"symbol", "asof": null (ask as of today), a day, or "-" (the unmapped tape), "first", "last": the
                   company's own stretch (ask for symbol with asof and keep only the bars from first to last), "name",
                   "source" (a / b / c), "listed", "exchange"}. id = the symbol, or symbol@last-day where one ticker
                   had several holders: two ids can share a symbol, so bars must be kept by id.
  also: alpha_vantage, probes (how the endpoint read TWTR / FB / META, counts and days only), sources (asked, served,
  empty, refused, kept by source), pairs_removed, funds_removed, kept_doubtful, floor, requests, minutes.

Run: python -m hero.research_pit_lists            in research.yml (needs the broker key; study name pit_lists)
     python3 -m hero.research_pit_lists check     offline: the three checks
     python3 -m hero.research_pit_lists members   container only: write sp500-symbols.json
     python3 -m hero.research_pit_lists selftest  a made-up broker (hero/research_pit_lists_test.py): refused symbol,
                                                  empty Alpha Vantage, reused ticker, renamed company, two share
                                                  classes, and the rest
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import sys
import time
from array import array
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from hero import research_universe as ru

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "research" / "pit-lists"
LISTS, README, SP_FILE = OUT / "lists.json", OUT / "README.md", OUT / "sp500-symbols.json"
LIVE_DIR = ROOT / "data" / "universe"
ET = ZoneInfo("America/New_York")

PATH, FEED = "/v2/stocks/bars", "sip"
BARS_FROM, FIRST_MONTH = "2016-12-01", "2018-01"
SIZE, KEEP = 100, 130
FLOOR = 100e6                      # best 63-session mean of close x volume a name must ever have reached to be kept
GAP = 40                           # sessions without a bar that end one company's stretch of a series
CHUNK = 200
MIN_GAP_S = 0.31                   # seconds between two requests: under 200 a minute
BUDGET = 120 * 60                  # seconds of fetching before the run stops and says where (the workflow allows 150 minutes)
TRIES = 3
STREAK = 12                        # refusals in a row with no success between: the API refuses everything, stop cutting
MAX_REFUSALS = 2500                # refused requests in the whole run before a refused request is no longer cut in two
DEAD_SYMBOLS = 50                  # dated names refused in a row, none answered between: the rest go to the unmapped tape
SAME_OF, SAME_MIN = 63, 60
RECENT = 5                         # a listed name's last bar may be this many sessions old
DROP_EXCH = ("ARCA", "AMEX", "BATS", "NYSEARCA")
LISTED_EXCH = ("NYSE", "NASDAQ")
FLAGS = ("tradable", "marginable", "shortable", "fractionable")    # the live rule asks for all four; here only noted
AV_URL = "https://www.alphavantage.co/query"
AV_TRIES, AV_WAIT, AV_MIN_ROWS, AV_SINCE = 3, 20, 300, "2018-01-01"
AV_OLD = re.compile(r"([A-Z]+)-?\d+")                               # AMR1, MTCH-1: an earlier holder of a reused ticker
ODD_NAME = re.compile(r"\b(Trust|Shares|Portfolio|Notes?|Income|Yield|Futures|Gold|Silver|Oil|VIX|Acquisition|Units?|"
                      r"Warrants?|Rights?|Preferred|Depositary|Municipal)\b", re.I)
PROBES = (("SPY", "2018-06-29"), ("SPY", "-"), ("TWTR", None), ("TWTR", "2022-09-30"), ("TWTR", "-"),
          ("FB", "2022-04-30"), ("FB", None), ("META", None))
# check (b): ten companies that left, and the months in which a place on a list is the company meant. The row says
# "在该在的年份出现过" without naming the years; these are the windows, written before any list existed: from the start
# (NKLA: from its listing in 2020-06; it was under $10 from 2022 on) to the month after it left the exchange.
LEFT = {"CELG": ("2018-01", "2019-12"), "TWX": ("2018-01", "2018-07"), "AET": ("2018-01", "2018-12"),
        "AGN": ("2018-01", "2020-06"), "RHT": ("2018-01", "2019-08"), "APC": ("2018-01", "2019-09"),
        "TWTR": ("2018-01", "2022-11"), "ATVI": ("2018-01", "2023-11"), "XLNX": ("2018-01", "2022-03"),
        "NKLA": ("2020-06", "2022-12")}
LEFT_NEED = 8
LIVE_MAX_OFF, LIVE_BAND = 5, (80, 125)
SP_TOP, SP_MAX_MISS = 40, 1.0
WHY = {"fund": "按名字当基金剔掉", "price": "前一天收盘不到 $10", "history": "之前不够 252 个交易日", "class": "同一家公司的另一类股"}


class Refused(Exception):
    """The API said no to this request (4xx): asking again will not help, cutting the request in two may."""


class Down(Exception):
    """The request kept failing for another reason (network, 5xx, 429 after the client's own retries)."""


# ---- the tape ----
class Tape:
    """Every request to the bars endpoint goes through here: paced, counted, retried when that can help."""

    def __init__(self, client, pace=None, clock=time.monotonic, sleep=time.sleep, gap: float = MIN_GAP_S, budget: float = BUDGET):
        self.c, self.pace, self.clock, self.sleep, self.gap, self.budget = client, pace, clock, sleep, gap, budget
        self.t0, self.last, self.requests, self.refusals, self.errors, self.log = clock(), -1e9, 0, 0, [], None
        self.unexpected: set[str] = set()       # labels the API answered with that were not asked for (none are expected)

    def over(self) -> bool:
        return self.clock() - self.t0 > self.budget

    def minutes(self) -> float:
        return (self.clock() - self.t0) / 60

    def page(self, params: dict) -> dict:
        err = ""
        for attempt in range(TRIES):
            if self.pace is not None:
                self.pace.wait()
            wait = self.last + self.gap - self.clock()
            if wait > 0:
                self.sleep(wait)
            self.last = self.clock()
            self.requests += 1
            if self.log and self.requests % 250 == 0:
                self.log(f"  ... {self.requests} requests, {self.minutes():.1f} minutes", flush=True)
            try:
                return self.c._d(PATH, dict(params)) or {}
            except Exception as e:
                status = getattr(e, "status", None)
                err = f"{type(e).__name__}({status}): {str(e)[:200]}"
                if status is not None and 400 <= status < 500 and status != 429:
                    self.refusals += 1
                    raise Refused(err) from None
                self.sleep(3 * (attempt + 1))
        self.errors.append(err)
        raise Down(err)

    def bars(self, symbols: list[str], asof: str | None = None, adjustment: str = "raw", fields: tuple = ("c", "v"),
             start: str = BARS_FROM) -> dict[str, list[tuple]]:
        """{symbol: [(day, field, ...)]} for every page. asof None = today; a day; or "-" for the unmapped tape."""
        params = {"symbols": ",".join(symbols), "timeframe": "1Day", "start": start, "adjustment": adjustment,
                  "feed": FEED, "limit": 10000}
        if asof:
            params["asof"] = asof
        out: dict[str, list[tuple]] = {}
        while True:
            page = self.page(params)
            for sym, bs in (page.get("bars") or {}).items():
                rows = out.setdefault(sym, [])
                for b in bs:
                    rows.append((b["t"][:10],) + tuple(float(b.get(f) or 0) for f in fields))
            token = page.get("next_page_token")
            if not token:
                return out
            params["page_token"] = token


def pull(tape: Tape, symbols: list[str], asof: str | None, on_bars, adjustment: str = "raw", fields: tuple = ("c", "v")) -> dict:
    """Ask for `symbols` in requests of CHUNK. A refused request is cut in two until the symbol the API refuses stands
    alone; the rest is served. on_bars(symbol, rows) is called once for every symbol that was answered (rows may be
    empty). Returns {"refused": {symbol: why}, "stopped": why or None, "unexpected": labels in an answer that were not
    asked for}: nothing is left out without being named."""
    refused: dict[str, str] = {}
    unexpected: set[str] = set()
    stack = [symbols[k:k + CHUNK] for k in range(0, len(symbols), CHUNK)][::-1]
    streak, downs, stopped = 0, 0, None
    while stack:
        chunk = stack.pop()
        if stopped or tape.over():
            stopped = stopped or "时间用完"
            refused.update({s: stopped for s in chunk})
            continue
        try:
            got = tape.bars(chunk, asof, adjustment, fields)
        except Refused as e:
            streak += 1
            if streak >= STREAK or tape.refusals > MAX_REFUSALS:
                stopped = f"接口连着拒绝了 {streak} 次（这一轮一共 {tape.refusals} 次），不再拆：{e}"
                refused.update({s: stopped for s in chunk})
            elif len(chunk) > 1:
                stack += [chunk[len(chunk) // 2:], chunk[:len(chunk) // 2]]
            else:
                refused[chunk[0]] = str(e)
            continue
        except Down as e:
            downs += 1
            refused.update({s: f"请求失败：{e}" for s in chunk})
            if downs >= 3:
                stopped = f"请求连着失败了 {downs} 次：{e}"
            continue
        streak = downs = 0
        unexpected |= set(got) - set(chunk)
        for s in chunk:
            on_bars(s, got.get(s, []))
    tape.unexpected |= unexpected
    return {"refused": refused, "stopped": stopped, "unexpected": sorted(unexpected)}


# ---- candidates ----
class Cand:
    __slots__ = ("symbol", "asof", "name", "src", "listed", "exchange", "fund", "flags", "raw")

    def __init__(self, symbol, asof=None, name="", src=(), listed=False, exchange=None, fund=False, flags=(), raw=None):
        self.symbol, self.asof, self.name, self.src = symbol, asof, name or "", set(src)
        self.listed, self.exchange, self.fund, self.flags, self.raw = listed, exchange, fund, tuple(flags), raw


def plain(symbol: str) -> bool:
    return bool(symbol) and symbol.isalpha() and symbol.isascii() and symbol == symbol.upper()


def month_end_before(day: str, back: int = 10) -> str:
    """The last day of the month before (day - back days): a day the company still held its symbol."""
    d = date.fromisoformat(day) - timedelta(days=back)
    return (d.replace(day=1) - timedelta(days=1)).isoformat()


def is_fund(name: str) -> bool:
    return bool(ru.FUND_NAME.search(name or ""))


def parse_av(text: str) -> tuple[list[dict] | None, str]:
    """(rows, what the answer was). rows is None when the answer is not the table."""
    text = (text or "").lstrip("\ufeff \r\n")
    if not text:
        return None, "空的回答"
    if text.startswith("{"):
        try:
            keys = "、".join(sorted(json.loads(text))) or "空"
        except ValueError:
            keys = "读不出"
        return None, f"不是表格，是一段说明（{keys}）"
    if not text.lower().startswith("symbol,"):
        return None, "不认识的回答"
    rows = [r for r in csv.DictReader(io.StringIO(text)) if r.get("symbol")]
    return rows, f"{len(rows)} 行"


def av_delisted(key: str, get=None, sleep=time.sleep) -> tuple[list[dict], list[str], bool]:
    """(rows, what happened at each try, whether it counts as an answer). The key is never printed or stored."""
    if not key:
        return [], ["没有 Alpha Vantage 的钥匙，没有问"], False
    if get is None:
        import requests
        get = requests.get
    log, best = [], []
    for k in range(AV_TRIES):
        if k:
            sleep(AV_WAIT)
        try:
            r = get(AV_URL, params={"function": "LISTING_STATUS", "state": "delisted", "apikey": key}, timeout=120)
            text = r.text
        except Exception as e:                               # the message may carry the URL with the key: type only
            log.append(f"第 {k + 1} 次：请求失败（{type(e).__name__}）")
            continue
        rows, what = parse_av(text)
        log.append(f"第 {k + 1} 次：{what}")
        if rows is not None and len(rows) > len(best):
            best = rows
        if len(best) >= AV_MIN_ROWS:
            return best, log, True
    return best, log, False


def plan(active: list[dict], inactive: list[dict], av_rows: list[dict], sp: dict) -> dict:
    """Who is asked for, and with which day. Returns {"now": [Cand], "dated": [Cand], "loose": [Cand], "tape_too": [Cand],
    "counts": {...}}: loose = inactive at the broker with no day anywhere; tape_too = inactive at the broker with a day from
    elsewhere, looked up on the unmapped tape as well, in case the day belongs to another holder of the ticker."""
    counts = Counter()
    now: dict[str, Cand] = {}
    for a in active:
        s, ex = a.get("symbol", ""), a.get("exchange")
        if not plain(s):
            counts["a_active_not_letters"] += 1
        elif ex in DROP_EXCH:
            counts["a_active_other_exchange"] += 1
        elif s not in now:
            name = a.get("name") or ""
            now[s] = Cand(s, None, name, {"a"}, ex in LISTED_EXCH, ex, is_fund(name), [f for f in FLAGS if not a.get(f)])
    dated: dict[tuple[str, str], Cand] = {}
    av_etf, by_symbol = set(), {}
    for r in av_rows:
        s, kind, day = (r.get("symbol") or "").strip().upper(), (r.get("assetType") or "").strip(), (r.get("delistingDate") or "").strip()
        m = AV_OLD.fullmatch(s)
        s = m.group(1) if m else s
        if kind.upper() == "ETF":
            counts["b_etf_rows"] += 1
            av_etf.add(s)
            continue
        if kind != "Stock" or not re.fullmatch(r"\d{4}-\d\d-\d\d", day) or day < AV_SINCE:
            counts["b_other_rows"] += 1
            continue
        if not plain(s):
            counts["b_not_letters"] += 1
            continue
        if (r.get("exchange") or "").strip().upper() not in LISTED_EXCH:
            counts["b_other_exchange"] += 1
            continue
        name = (r.get("name") or "").strip()
        c = dated.setdefault((s, month_end_before(day)), Cand(s, month_end_before(day), name, {"b"}, fund=is_fund(name)))
        c.src.add("b")
        by_symbol.setdefault(s, []).append(c)
    last_row = sp.get("last_row") or ""
    for s, seen in sorted((sp.get("symbols") or {}).items()):
        if not plain(s):
            counts["c_not_letters"] += 1
        elif seen >= last_row:                              # still a member: it is asked for as a listed name
            if s not in now:
                now[s] = Cand(s, None, "", {"c"})
                counts["c_member_not_at_broker"] += 1
        else:
            c = dated.setdefault((s, seen), Cand(s, seen, "", set()))
            c.src.add("c")
            by_symbol.setdefault(s, []).append(c)
    loose: dict[str, Cand] = {}
    too: dict[str, Cand] = {}
    for a in inactive:
        s, ex, name = a.get("symbol", ""), a.get("exchange"), a.get("name") or ""
        if not plain(s):
            counts["a_inactive_not_letters"] += 1
        elif ex in DROP_EXCH:
            counts["a_inactive_other_exchange"] += 1
        elif s in by_symbol:
            for c in by_symbol[s]:
                c.src.add("a")
                c.name = c.name or name
                c.exchange = c.exchange or ex
            too.setdefault(s, Cand(s, "-", name, {"a"}, exchange=ex, fund=is_fund(name) or s in av_etf))
        elif s not in loose:
            loose[s] = Cand(s, "-", name, {"a"}, exchange=ex, fund=is_fund(name) or s in av_etf)
    for c in dated.values():
        c.fund = c.fund or is_fund(c.name)
    return {"now": sorted(now.values(), key=lambda c: c.symbol), "dated": sorted(dated.values(), key=lambda c: (c.asof, c.symbol)),
            "loose": sorted(loose.values(), key=lambda c: c.symbol), "tape_too": sorted(too.values(), key=lambda c: c.symbol),
            "counts": dict(counts)}


# ---- series ----
class Name:
    """One company's stretch of one series, on the calendar. close: nan where there is no bar; dv: close x volume."""
    __slots__ = ("id", "symbol", "asof", "name", "src", "listed", "exchange", "fund", "piece", "flags", "close", "dv", "cum",
                 "first", "last", "nbars")


def best_mean(dv, lo: int, hi: int, k: int = ru.LOOKBACK_DV) -> float:
    """The highest k-session mean of dv[lo..hi]."""
    if hi - lo + 1 < k:
        return 0.0
    total = best = sum(dv[lo:lo + k])
    for i in range(lo + k, hi + 1):
        total += dv[i] - dv[i - k]
        if total > best:
            best = total
    return best / k


class Loader:
    def __init__(self, dates: list[str], floor: float = FLOOR):
        self.dates, self.n, self.at, self.floor = dates, len(dates), {d: i for i, d in enumerate(dates)}, floor
        self.names: list[Name] = []
        self.fate: dict[tuple, str] = {}                  # (symbol, asof) -> what became of the request
        self.pieces: list[dict] = []

    def index_on_or_before(self, day: str) -> int:
        lo, hi = 0, self.n
        while lo < hi:
            mid = (lo + hi) // 2
            if self.dates[mid] <= day:
                lo = mid + 1
            else:
                hi = mid
        return lo - 1

    def stretches(self, rows: list[tuple]) -> list[list[tuple[int, float, float]]]:
        pts = {}
        for d, c, v in rows:
            i = self.at.get(d)
            if i is not None and c > 0:
                pts[i] = (i, c, c * v)
        pts = [pts[i] for i in sorted(pts)]
        runs: list[list] = []
        for p in pts:
            if runs and p[0] - runs[-1][-1][0] - 1 <= GAP:           # sessions without a bar between the two
                runs[-1].append(p)
            else:
                runs.append([p])
        return runs

    def reaches(self, run: list[tuple]) -> bool:
        if sum(p[2] for p in run) / ru.LOOKBACK_DV < self.floor or max(p[2] for p in run) < self.floor:
            return False
        lo, hi = run[0][0], run[-1][0]
        dense = [0.0] * (hi - lo + 1)
        for i, _, x in run:
            dense[i - lo] = x
        return best_mean(dense, 0, hi - lo) >= self.floor

    def make(self, cand: Cand, run: list[tuple], asof, piece: bool) -> Name:
        nm = Name()
        nm.id, nm.symbol, nm.asof, nm.name, nm.src = None, cand.symbol, asof, cand.name, set(cand.src)
        nm.exchange, nm.fund, nm.piece, nm.flags = cand.exchange, cand.fund, piece, cand.flags
        nm.close, nm.dv = array("d", [math.nan]) * self.n, array("d", [0.0]) * self.n
        for i, c, x in run:
            nm.close[i], nm.dv[i] = c, x
        nm.first, nm.last, nm.nbars, nm.cum = run[0][0], run[-1][0], len(run), None
        nm.listed = bool(cand.listed and not piece and nm.last >= self.n - 1 - RECENT)
        return nm

    def take(self, cand: Cand, rows: list[tuple], asof=None) -> str:
        """Keep what reaches the floor of this answer. asof: the day the name was asked with (None = today, "-" = the
        unmapped tape). Returns "empty", "below" or "kept"."""
        key = (cand.symbol, asof)
        runs = self.stretches(rows)
        if not runs:
            self.fate[key] = "empty"
            return "empty"
        if asof in (None, "-"):
            main = len(runs) - 1
        else:
            at = self.index_on_or_before(asof)
            main = max([k for k, r in enumerate(runs) if r[0][0] <= at], default=0)
        out = "below"
        for k, run in enumerate(runs):
            if not self.reaches(run):
                continue
            nm = self.make(cand, run, asof, k != main)
            self.names.append(nm)
            if k == main:
                out = "kept"
            else:
                self.pieces.append({"symbol": cand.symbol, "asof": asof, "from": self.dates[nm.first], "to": self.dates[nm.last]})
        self.fate[key] = out
        return out


def same_tail(a: Name, b: Name) -> tuple[int, int]:
    """(identical closes, sessions compared) over the last SAME_OF sessions on which both have a bar."""
    same = seen = 0
    i, lo = min(a.last, b.last), max(a.first, b.first)
    ca, cb = a.close, b.close
    while i >= lo and seen < SAME_OF:
        x, y = ca[i], cb[i]
        if x == x and y == y:
            seen += 1
            same += x == y
        i -= 1
    return same, seen


SRC_RANK = {"b": 3, "a": 2, "c": 1}


def keep_key(nm: Name) -> tuple:
    """The one that trades on stays; among equals the listed one, the one asked for as itself, the one with a name."""
    return (nm.last, nm.listed, not nm.piece, bool(nm.name), max((SRC_RANK.get(s, 0) for s in nm.src), default=0), nm.nbars,
            nm.asof is None, nm.symbol, str(nm.asof))


def dedupe(names: list[Name], dates: list[str]) -> tuple[list[Name], list[dict]]:
    """Rule (ii). Returns (the names that stay, the pairs removed)."""
    tails = []
    for nm in names:
        idx, i = [], nm.last
        while i >= nm.first and len(idx) < 8:
            if nm.close[i] == nm.close[i]:
                idx.append(i)
            i -= 1
        tails.append(idx)
    parent = list(range(len(names)))

    def root(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    found = {}
    for a, na in enumerate(names):
        ca, ta = na.close, tails[a]
        for b, nb in enumerate(names):
            if a == b or nb.last < na.last or (nb.last == na.last and b < a) or nb.first > na.last:
                continue
            cb = nb.close
            if not any(ca[i] == cb[i] for i in ta):
                continue
            same, seen = same_tail(na, nb)
            if same >= SAME_MIN:
                found[(a, b)] = (same, seen)
                parent[root(a)] = root(b)
    groups: dict[int, list[int]] = {}
    for k in range(len(names)):
        groups.setdefault(root(k), []).append(k)
    stay, pairs = [], []
    for members in groups.values():
        best = max(members, key=lambda k: keep_key(names[k]))
        kept = names[best]
        stay.append(kept)
        for k in members:
            if k == best:
                continue
            gone = names[k]
            same, seen = found.get((k, best)) or found.get((best, k)) or same_tail(gone, kept)
            if gone.symbol == kept.symbol:
                kept.name = kept.name or gone.name
                kept.src |= gone.src
                kept.exchange = kept.exchange or gone.exchange
            pairs.append({"removed": gone.symbol, "removed_asof": gone.asof, "removed_name": gone.name, "removed_last": dates[gone.last],
                          "removed_first": dates[gone.first], "kept": kept.symbol, "kept_asof": kept.asof, "kept_last": dates[kept.last],
                          "kept_first": dates[kept.first], "same": same, "of": seen,
                          "kind": "同一个代码问了两次" if gone.symbol == kept.symbol else "改过名",
                          "history_lost": gone.first < kept.first, "_gone": gone, "_kept": kept})
    order = {id(nm): k for k, nm in enumerate(names)}
    return sorted(stay, key=lambda nm: order[id(nm)]), pairs


def assign_ids(names: list[Name], dates: list[str]) -> None:
    by: dict[str, list[Name]] = {}
    for nm in names:
        by.setdefault(nm.symbol, []).append(nm)
    used = set()
    for s, group in by.items():
        listed = [nm for nm in group if nm.listed]
        for nm in group:
            if len(group) == 1 or (len(listed) == 1 and nm is listed[0]):
                nm.id = s
            else:
                base = nm.id = f"{s}@{dates[nm.last]}"
                k = 1
                while nm.id in used:
                    k += 1
                    nm.id = f"{base}#{k}"
            used.add(nm.id)


# ---- the monthly list ----
def month_firsts(dates: list[str], today: str, first_month: str = FIRST_MONTH) -> list[tuple[str, int]]:
    """[(month, index of its first session)]; a month that has begun but has no session yet gets index len(dates)."""
    out = [(dates[t][:7], t) for t in range(1, len(dates)) if dates[t][:7] != dates[t - 1][:7] and dates[t][:7] >= first_month]
    if dates and today[:7] > dates[-1][:7]:
        y, m = int(dates[-1][:4]), int(dates[-1][5:7])
        out.append((f"{y + m // 12}-{m % 12 + 1:02d}", len(dates)))
    return out


def price_before(nm: Name, t: int) -> float | None:
    i = min(t - 1, nm.last)
    while i >= nm.first:
        if nm.close[i] == nm.close[i]:
            return nm.close[i]
        i -= 1
    return None


def rank_month(names: list[Name], keys: dict[str, str], t: int, n: int, keep: int = KEEP, full: bool = False) -> dict:
    """The order for the month whose first session is index t. {"top": [(id, mean dollar volume)], "excluded":
    [(id, why, mean dollar volume)]: names that would have stood in the first `keep` but for the rule, "standing":
    {id: ...} for every name when `full`."""
    rows = []
    for nm in names:
        if nm.last < min(t, n - 1) or nm.first >= t:
            continue                                     # not trading any more, or not yet
        rows.append(((nm.cum[t] - nm.cum[max(0, t - ru.LOOKBACK_DV)]) / ru.LOOKBACK_DV, nm.id, nm))
    rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    top, excluded, seen, standing = [], [], {}, {}
    for dv, _, nm in rows:
        px = price_before(nm, t)
        key = keys[nm.id]
        if nm.fund:
            why = "fund"
        elif not px or px < ru.MIN_PRICE:
            why = "price"
        elif t - nm.first < 252:
            why = "history"
        elif key in seen:
            why = f"class:{seen[key]}"
        else:
            why = None
        if why:
            if len(top) < keep:
                excluded.append((nm.id, why, dv))
            if full:
                standing[nm.id] = {"why": why, "dv": round(dv), "would_rank": len(top) + 1}
            continue
        seen[key] = nm.id
        if len(top) < keep:
            top.append((nm.id, dv))
        elif not full:
            break
        if full:
            standing[nm.id] = {"rank": len(seen), "dv": round(dv)}
    return {"top": top, "excluded": excluded, "standing": standing}


# ---- the run ----
def read_assets(client) -> tuple[list[dict] | None, list[dict], str | None]:
    try:
        active = client.assets()
    except Exception as e:
        return None, [], f"在交易的名单读不到：{type(e).__name__}: {str(e)[:160]}"
    try:
        inactive = client._t("GET", "/v2/assets", params={"status": "inactive", "asset_class": "us_equity"}) or []
    except Exception as e:
        return active, [], f"已经停掉的名单读不到：{type(e).__name__}: {str(e)[:160]}"
    return active, inactive, None


def probe(tape: Tape) -> list[dict]:
    """A few known cases asked three ways, dates and counts only: how the endpoint reads a symbol, for whoever reads the page."""
    out = []
    for sym, asof in PROBES:
        row = {"symbol": sym, "asof": asof or "今天"}
        try:
            rows = tape.bars([sym], asof).get(sym, [])
            row.update({"bars": len(rows), "first": rows[0][0] if rows else None, "last": rows[-1][0] if rows else None})
        except (Refused, Down) as e:
            row["error"] = str(e)[:160]
        out.append(row)
    return out


def fetch_all(tape: Tape, loader: Loader, todo: dict, dated_ok: bool, dash_ok: bool, log=print) -> dict:
    """Every candidate's bars into `loader`. Returns the counts by source and what could not be had."""
    counts = {k: Counter() for k in ("a:listed", "a:other", "a:inactive", "b", "c")}
    refused_listed, problems, rescued = {}, [], 0

    def tally(c: Cand, what: str) -> None:
        for k in ([("a:listed" if c.listed else "a:other" if c.asof is None else "a:inactive")] if "a" in c.src else []) + sorted(c.src & {"b", "c"}):
            counts[k][what] += 1

    def run(cands: list[Cand], asof, label: str, must: bool = False) -> tuple[list[Cand], list[Cand]]:
        """One group with one asof. Returns (the candidates that came back empty, the ones the API refused)."""
        by = {c.symbol: c for c in cands}
        empty = []

        def on(sym: str, rows: list) -> None:
            c = by[sym]
            got = loader.take(c, rows, asof)
            tally(c, "asked")
            tally(c, "empty" if got == "empty" else "served")
            if got == "kept":
                tally(c, "kept")
            elif got == "empty":
                empty.append(c)

        res = pull(tape, sorted(by), asof, on)
        for sym, why in res["refused"].items():
            tally(by[sym], "asked")
            tally(by[sym], "refused")
            loader.fate[(sym, asof)] = f"refused: {why[:120]}"
            if must:
                refused_listed[sym] = why[:160]
        if res["stopped"]:
            problems.append(f"{label}：{res['stopped']}（{len(res['refused'])} 个代码没取到）")
        return empty, [by[s] for s in res["refused"]]

    listed = [c for c in todo["now"] if c.listed]
    log(f"listed: {len(listed)} symbols", flush=True)
    run(listed, None, "还在交易所的", must=True)
    log(f"  requests {tape.requests}, minutes {tape.minutes():.1f}, kept {len(loader.names)}", flush=True)
    run([c for c in todo["now"] if not c.listed], None, "券商在册、不在两家交易所的")
    groups: dict[str, list[Cand]] = {}
    for c in todo["dated"]:
        groups.setdefault(c.asof, []).append(c)
    log(f"dated: {len(todo['dated'])} names on {len(groups)} days, dated asof {'on' if dated_ok else 'REFUSED'}", flush=True)
    empty: list[Cand] = []                                  # dated names without an answer: they go to the unmapped tape
    dead = 0
    for day in sorted(groups, reverse=True):
        if not dated_ok or dead >= DEAD_SYMBOLS or tape.over():
            empty += groups[day]
            continue
        none, no = run(groups[day], day, f"按 {day} 问的")
        empty += none + no
        dead = dead + len(no) if len(no) == len(groups[day]) else 0
    if dated_ok and dead >= DEAD_SYMBOLS:
        problems.append(f"按日期问，连着 {dead} 个代码全被拒绝，剩下的改看原样的带子")
    log(f"  requests {tape.requests}, minutes {tape.minutes():.1f}, kept {len(loader.names)}, without an answer {len(empty)}", flush=True)
    loose: dict[str, Cand] = {c.symbol: c for c in todo["loose"]}
    first_time = set(loose)                                 # counted here; a dated name was counted when it was asked
    for c in todo.get("tape_too", []):
        loose.setdefault(c.symbol, c)
    for c in empty:
        if c.symbol in loose:
            loose[c.symbol].src |= c.src
            loose[c.symbol].name = loose[c.symbol].name or c.name
        else:
            loose[c.symbol] = Cand(c.symbol, "-", c.name, c.src, exchange=c.exchange, fund=c.fund)
    was_empty = {c.symbol for c in empty}
    log(f"loose: {len(loose)} symbols, unmapped tape {'on' if dash_ok else 'REFUSED'}", flush=True)
    if not dash_ok:
        problems.append("接口不收 asof=\"-\"：没有日期的已停代码只能照 11-21 的办法按今天问，多半取不到")
        run([c for s, c in loose.items() if s in first_time], None, "没有日期的已停代码（按今天问）")
    else:
        listed_now = {c.symbol for c in listed}
        again: list[Cand] = []
        ends = loader.n - 1 - RECENT
        have: dict[str, list[Name]] = {}
        for nm in loader.names:
            have.setdefault(nm.symbol, []).append(nm)

        def on_raw(sym: str, rows: list) -> None:
            c = loose[sym]
            runs = loader.stretches(rows)
            if sym in first_time:
                tally(c, "asked")
                tally(c, "served" if runs else "empty")
            if not runs:
                loader.fate[(sym, "-")] = "empty"
            for r in runs:
                if not loader.reaches(r) or (sym in listed_now and r[-1][0] >= ends):
                    continue                                # too small, or the listed company itself
                if any(nm.close[r[-1][0]] == r[-1][1] for nm in have.get(sym, [])):
                    continue                                # already kept: the same ticker, the same close on its last day
                raw = [(loader.dates[i], cl, x / cl) for i, cl, x in r]
                again.append(Cand(sym, loader.dates[r[-1][0]], c.name, c.src, exchange=c.exchange, fund=c.fund, raw=raw))

        res = pull(tape, sorted(loose), "-", on_raw)
        for sym, why in res["refused"].items():
            if sym in first_time:
                tally(loose[sym], "asked")
                tally(loose[sym], "refused")
            loader.fate[(sym, "-")] = f"refused: {why[:120]}"
        if res["stopped"]:
            problems.append(f"没有日期的已停代码（原样的带子）：{res['stopped']}（{len(res['refused'])} 个代码没取到）")
        log(f"  requests {tape.requests}, minutes {tape.minutes():.1f}, stretches to ask again {len(again)}", flush=True)
        for c in again:                                     # one at a time: each stretch has its own day
            got: dict[str, list] = {}
            res = pull(tape, [c.symbol], c.asof, lambda s, rows: got.update({s: rows})) if dated_ok else {"refused": {c.symbol: ""}}
            rows = got.get(c.symbol) or []
            if rows and not res["refused"]:
                state = loader.take(c, rows, c.asof)
            else:
                state = loader.take(c, c.raw, "-")          # the stretch as it traded, without its older tickers
            if state == "kept":
                tally(c, "kept")
                rescued += c.symbol in was_empty
    return {"counts": {k: dict(v) for k, v in counts.items()}, "refused_listed": refused_listed, "problems": problems,
            "rescued_by_tape": rescued, "empty_dated": len(empty)}


def build(client, av_key: str, sp: dict, today: str, live: dict[str, list[str]] | None = None, tape: Tape | None = None,
          av_get=None, av_sleep=time.sleep, floor: float = FLOOR, size: int = SIZE, keep: int = KEEP, log=print) -> dict:
    """The whole run. `live`: {month: the list really used} for the months that have one (data/universe/)."""
    if tape is None:
        from hero.research_event_turn import Pace
        tape = Tape(client, Pace(client))
    tape.log = log
    doc = {"generated": today, "what": "每个月第一个交易日，照上线规则挑出来的成交额最大的公司（含后来离开交易所的）；只有名单，没有任何收益",
           "problems": [], "usable": False}
    rows, av_log, av_ok = av_delisted(av_key, av_get, av_sleep)
    stock_rows = sum(1 for r in rows if (r.get("assetType") or "").strip() == "Stock" and (r.get("delistingDate") or "") >= AV_SINCE)
    doc["alpha_vantage"] = {"ok": av_ok, "rows": len(rows), "stock_rows_since_2018": stock_rows, "tries": av_log}
    log(f"alpha vantage: ok={av_ok}, rows={len(rows)}, stock rows since 2018={stock_rows}; " + "; ".join(av_log), flush=True)
    if not av_ok:
        doc["problems"].append(f"Alpha Vantage 的已退市清单没拿到（{'；'.join(av_log)}），用到的只有 {len(rows)} 行")
    try:
        spy = tape.bars(["SPY"]).get("SPY") or []
    except (Refused, Down) as e:
        spy = []
        doc["problems"].append(f"SPY 的日线取不到：{e}")
    dates = [r[0] for r in spy]
    doc["calendar"] = {"first": dates[0] if dates else None, "last": dates[-1] if dates else None, "sessions": len(dates)}
    if len(dates) < 300:
        doc["problems"].append("日历不够长，名单没有建")
        return finish(doc, tape)
    doc["probes"] = probe(tape)
    for p in doc["probes"]:
        log(f"probe {p['symbol']} asof {p['asof']}: {p.get('bars', p.get('error'))} bars, {p.get('first')} .. {p.get('last')}", flush=True)
    dash = next((p for p in doc["probes"] if p["symbol"] == "SPY" and p["asof"] == "-"), {})
    dated_ok = next((p for p in doc["probes"] if p["symbol"] == "SPY" and p["asof"] not in ("-", "今天")), {})
    if not dated_ok.get("bars"):
        doc["problems"].append("接口不认带日期的 asof（拿 SPY 试的）：离开的公司多半取不到")
    active, inactive, err = read_assets(client)
    if err:
        doc["problems"].append(err)
    if active is None:
        return finish(doc, tape)
    todo = plan(active, inactive, rows, sp)
    doc["candidates"] = {"active_assets": len(active), "inactive_assets": len(inactive), "asked_as_today": len(todo["now"]),
                         "asked_with_a_day": len(todo["dated"]), "no_day_anywhere": len(todo["loose"]), "tape_too": len(todo["tape_too"]),
                         "sp500_symbols": len(sp.get("symbols") or {}), "left_out": todo["counts"]}
    log(f"candidates: {doc['candidates']}", flush=True)
    loader = Loader(dates, floor)
    got = fetch_all(tape, loader, todo, bool(dated_ok.get("bars")), bool(dash.get("bars")), log)
    doc["problems"] += got["problems"]
    doc["sources"] = got["counts"]
    doc["rescued_by_tape"], doc["empty_dated"] = got["rescued_by_tape"], got["empty_dated"]
    doc["refused_listed"] = got["refused_listed"]
    if got["refused_listed"]:
        doc["problems"].append(f"还在交易所的代码有 {len(got['refused_listed'])} 个没取到：" + "、".join(sorted(got["refused_listed"])[:30]))
    timed_out = any("时间用完" in p for p in got["problems"])
    if timed_out:
        doc["problems"].append(f"时间用完（{tape.budget / 60:.0f} 分钟），上面几行里写着「时间用完」的没有取")
    names, pairs = dedupe(loader.names, dates)
    assign_ids(names, dates)
    for nm in names:
        c = array("d", [0.0]) * (loader.n + 1)
        acc = 0.0
        for i in range(loader.n):
            acc += nm.dv[i]
            c[i + 1] = acc
        nm.cum = c
    keys = {nm.id: ru.company(nm.name, nm.id) for nm in names}
    by_id = {nm.id: nm for nm in names}
    by_symbol: dict[str, list[Name]] = {}
    for nm in names:
        by_symbol.setdefault(nm.symbol, []).append(nm)
    live = live or {}
    months, shown, fund_seen, cut_keep = {}, set(), {}, []
    for month, t in month_firsts(dates, today):
        r = rank_month(names, keys, t, loader.n, keep, full=month in live)
        top = r["top"]
        months[month] = {"first_session": dates[t] if t < loader.n else None, "data_to": dates[t - 1],
                         "top": [[i, round(dv)] for i, dv in top], "cut": round(top[size - 1][1]) if len(top) >= size else None,
                         "excluded": [[i, why, round(dv)] for i, why, dv in r["excluded"]]}
        shown |= {i for i, _ in top} | {i for i, _, _ in r["excluded"]}
        if len(top) >= keep:
            cut_keep.append(top[keep - 1][1])
        pos = 0
        for i, why, dv in r["excluded"]:
            if why == "fund":
                pos = sum(1 for _, d in top if d > dv) + 1
                f = fund_seen.setdefault(i, {"months": 0, "best_rank": pos, "first": month, "last": month})
                f["months"], f["best_rank"], f["last"] = f["months"] + 1, min(f["best_rank"], pos), month
        if month in live:
            try:
                months[month]["live"] = live_diag(live[month], top[:size], r["standing"], by_symbol, loader, pairs, todo)
            except Exception as e:                           # a note beside the list, never a reason to lose the list
                doc["problems"].append(f"{month} 和真在用的名单逐只对的说明没写成：{type(e).__name__}: {str(e)[:120]}")
    short = [m for m, v in months.items() if len(v["top"]) < keep]
    if short:
        doc["problems"].append(f"{len(short)} 个月排不满 {keep} 名（最早 {short[0]}）")
    doc["floor"] = {"floor": floor, "lowest_130th": round(min(cut_keep)) if cut_keep else None,
                    "ok": bool(cut_keep) and not short and min(cut_keep) >= floor}
    if not doc["floor"]["ok"]:
        doc["problems"].append("有的月份第 130 名的成交额低于读日线时的门槛，名单可能缺了股票")
    doc["months"] = months
    doc["names"] = {nm.id: {"symbol": nm.symbol, "name": nm.name, "source": "+".join(sorted(nm.src)), "asof": nm.asof,
                            "first": dates[nm.first], "last": dates[nm.last], "listed": nm.listed, "exchange": nm.exchange,
                            **({"fund": True} if nm.fund else {}), **({"stretch": True} if nm.piece else {}),
                            **({"not": list(nm.flags)} if nm.flags else {})}
                    for nm in names if nm.id in shown}
    for p in pairs:
        p["kept_id"] = p.pop("_kept").id
        p.pop("_gone")
    doc["pairs_removed"] = pairs
    doc["funds_removed"] = [{"id": i, "name": by_id[i].name, **f} for i, f in sorted(fund_seen.items(), key=lambda x: x[1]["best_rank"])]
    in_top = Counter(i for v in months.values() for i, _ in v["top"][:size])
    doc["kept_doubtful"] = [{"id": i, "name": by_id[i].name, "months": k,
                             "why": "没有公司名" if not by_id[i].name else "名字像基金或不是普通公司"}
                            for i, k in sorted(in_top.items()) if not by_id[i].name or ODD_NAME.search(by_id[i].name)]
    doc["stretches_kept_apart"] = loader.pieces
    doc["kept_in_memory"] = len(loader.names)
    on_live = sorted(set(got["refused_listed"]) & {s for v in live.values() for s in v})
    if on_live:
        doc["problems"].append("没取到的里面有真在用的名单上的：" + "、".join(on_live))
    n_listed = sum(1 for c in todo["now"] if c.listed)
    doc["usable"] = (bool(months) and not on_live and len(got["refused_listed"]) <= max(5, n_listed // 100) and doc["floor"]["ok"]
                     and not timed_out and not short)
    return finish(doc, tape)


def finish(doc: dict, tape: Tape) -> dict:
    doc["requests"], doc["minutes"] = tape.requests, round(tape.minutes(), 1)
    if tape.unexpected:
        doc["unexpected_labels"] = sorted(tape.unexpected)[:200]
        doc["problems"].append(f"接口回了 {len(tape.unexpected)} 个没问过的代码（它们的日线没有用上）：" + "、".join(sorted(tape.unexpected)[:20]))
        doc["usable"] = False
    doc["request_errors"] = tape.errors[-5:]
    return doc


def live_diag(live: list[str], top: list[tuple], standing: dict, by_symbol: dict, loader: Loader, pairs: list[dict], todo: dict) -> dict:
    """For one month that has a list really used: every name on one list and not on the other, and where it stands in ours."""
    ours = [i for i, _ in top]
    ours_sym = {i.split("@")[0] for i in ours}
    asked = {c.symbol for k in ("now", "dated", "loose", "tape_too") for c in todo.get(k, [])}
    out = {"only_live": {}, "only_ours": {}}
    for s in live:
        if s in ours_sym:
            continue
        ids = [nm.id for nm in by_symbol.get(s, [])]
        if ids:
            out["only_live"][s] = [dict(id=i, **standing.get(i, {"why": "那个月没有在交易"})) for i in ids]
            continue
        gone = [p for p in pairs if p["removed"] == s]
        if gone:
            kid = gone[0]["_kept"].id
            out["only_live"][s] = [dict(id=kid, merged=True, **standing.get(kid, {"why": "那个月没有在交易"}))]
        elif s not in asked:
            out["only_live"][s] = [{"why": "不在候选里（券商的名单上没有，或者不在两家交易所、代码不全是字母）"}]
        else:
            fate = loader.fate.get((s, None), "empty")
            out["only_live"][s] = [{"why": {"empty": "问了，没有日线", "below": "成交额从没到过门槛"}.get(fate, fate)}]
    live_set = set(live)
    for rank, i in enumerate(ours, 1):
        if i.split("@")[0] not in live_set:
            nm = next((x for x in by_symbol.get(i.split("@")[0], []) if x.id == i), None)
            out["only_ours"][i] = {"rank": rank, **({"not": list(nm.flags)} if nm is not None and nm.flags else {})}
    return out


# ---- the page ----
def usd(x) -> str:
    return "—" if x is None else f"${x / 1e6:,.0f}M"


def departed_by_year(doc: dict, size: int | None = None) -> dict[str, dict]:
    size = SIZE if size is None else size
    out: dict[str, dict] = {}
    for m, v in doc["months"].items():
        y = out.setdefault(m[:4], {"months": 0, "places": 0, "gone": 0, "names": set()})
        y["months"] += 1
        for i, _ in v["top"][:size]:
            y["places"] += 1
            if not doc["names"][i]["listed"]:
                y["gone"] += 1
                y["names"].add(i)
    return out


def readme(doc: dict) -> str:
    o = ["# 每个月成交额最大的 100 家，当时的样子（含后来离开交易所的）\n"]
    o.append(f"{doc['generated']} 建的。`lists.json` 里只有名单、每家公司第一天和最后一天有日线的日期、和各种个数；**没有任何收益，也没有价格**。"
             "怎么建的写在 `hero/research_pit_lists.py` 开头；先跑 `python3 -m hero.research_pit_lists check` 过三道核对，再拿去用。\n")
    if doc["problems"]:
        o.append("## 先看这里：出了什么问题\n")
        o += [f"- {p}" for p in doc["problems"]]
        o.append("")
    o.append(f"**这份名单{'可以拿去核对' if doc.get('usable') else '不能用'}。**\n")
    av = doc["alpha_vantage"]
    o.append("## 取数\n")
    o.append(f"- Alpha Vantage 的已退市清单：{'拿到了' if av['ok'] else '**没拿到**'}，{av['rows']} 行，其中 2018 年以后退市的股票 {av['stock_rows_since_2018']} 行"
             f"（{'；'.join(av['tries'])}）。")
    cal = doc.get("calendar") or {}
    o.append(f"- 日历：{cal.get('first')} 到 {cal.get('last')}，{cal.get('sessions')} 个交易日。一共问了券商 {doc['requests']} 次，用了 {doc['minutes']} 分钟。")
    if "candidates" not in doc:
        return "\n".join(o) + "\n"
    c = doc["candidates"]
    o.append(f"- 券商在册的：在交易的 {c['active_assets']} 个，已经停的 {c['inactive_assets']} 个；标普历年成分股 {c['sp500_symbols']} 个代码。"
             f"按今天问的 {c['asked_as_today']} 个，按它还在时的某一天问的 {c['asked_with_a_day']} 个，哪里都查不到日期、先看原样带子的 {c['no_day_anywhere']} 个"
             f"（有日期的已停代码另有 {c['tape_too']} 个也在原样带子上再看一遍，防着日期是同一个代码的另一家公司的）。")
    o.append("\n| 来源 | 问了 | 有日线 | 没有日线 | 接口拒绝 | 成交额到过门槛、留下的 |\n|---|---|---|---|---|---|")
    label = {"a:listed": "a 券商在册、还在两家交易所", "a:other": "a 券商在册、在交易但不在两家交易所", "a:inactive": "a 券商在册、已经停的",
             "b": "b Alpha Vantage 已退市清单", "c": "c 标普历年成分股里离开指数的"}
    for k, v in doc["sources"].items():
        o.append(f"| {label[k]} | {v.get('asked', 0)} | {v.get('served', 0)} | {v.get('empty', 0)} | {v.get('refused', 0)} | {v.get('kept', 0)} |")
    o.append(f"\n一个代码可以同时算在几个来源里。按日期问回来是空的有 {doc['empty_dated']} 个，改看原样的带子以后救回来、成交额够门槛的 {doc['rescued_by_tape']} 个。\n")
    o.append("接口怎么认代码（只记了根数和日期）：\n\n| 代码 | 按哪天问 | 日线根数 | 第一天 | 最后一天 |\n|---|---|---|---|---|")
    for p in doc.get("probes", []):
        o.append(f"| {p['symbol']} | {p['asof']} | {p.get('bars', '—')} | {p.get('first') or '—'} | {p.get('last') or p.get('error', '—')} |")
    fl = doc["floor"]
    o.append(f"\n读日线时，63 日平均成交额从没到过 {usd(fl['floor'])} 的直接丢掉（留在内存里的 {doc['kept_in_memory']} 段）；各月第 130 名最低是 {usd(fl['lowest_130th'])}，"
             + ("比门槛高，丢掉的进不了任何一个月的前 130。" if fl["ok"] else "**没有高过门槛，名单可能缺了股票。**") + "\n")
    o.append("## 名单里后来离开的有多少\n")
    o.append("| 年 | 月数 | 前 100 名里后来不在交易所的（占位次数） | 是哪几家 |\n|---|---|---|---|")
    for y, v in departed_by_year(doc).items():
        o.append(f"| {y} | {v['months']} | {v['gone']}（{v['gone'] / max(1, v['places']):.1%}） | {'、'.join(sorted(v['names'])[:25])}{' 等' if len(v['names']) > 25 else ''} |")
    o.append("")
    o.append("## 同一家公司只留一个\n")
    ren = [p for p in doc["pairs_removed"] if p["kind"] == "改过名"]
    o.append(f"收盘价几乎天天一样、被认成同一家的有 {len(doc['pairs_removed'])} 对，其中代码不一样（改过名）的 {len(ren)} 对，其余是同一个代码从两个来源各问了一次。"
             f"留下的那个历史反而短的有 {sum(p['history_lost'] for p in doc['pairs_removed'])} 对。全部在 `lists.json` 的 `pairs_removed`。\n")
    o.append("## 按名字当基金剔掉、不剔就会进前 130 的\n")
    o.append("上线的规则也是这么剔的；列出来是为了看有没有把正经公司错剔了。\n")
    o.append("| 代码 | 名字 | 几个月 | 最高排第几 | 从 | 到 |\n|---|---|---|---|---|---|")
    for f in doc["funds_removed"]:
        o.append(f"| {f['id']} | {f['name']} | {f['months']} | {f['best_rank']} | {f['first']} | {f['last']} |")
    o.append("\n## 留在前 100 里、名字要看一眼的\n")
    o.append("| 代码 | 名字 | 几个月在前 100 | 为什么列出来 |\n|---|---|---|---|")
    for f in doc["kept_doubtful"]:
        o.append(f"| {f['id']} | {f['name'] or '—'} | {f['months']} | {f['why']} |")
    o.append("\n## 每个月的门槛\n")
    o.append("第 100 名的 63 日平均成交额，每年 1 月和 7 月各看一眼；全部在 `lists.json` 每个月的 `cut`。\n")
    o.append("| 月 | 第 100 名 | 第 1 名 |\n|---|---|---|")
    for m, v in doc["months"].items():
        if m[5:] in ("01", "07"):
            o.append(f"| {m} | {usd(v['cut'])} | {v['top'][0][0] if v['top'] else '—'} |")
    o.append("\n## 不足\n")
    o.append("- 公司改名以后，接口要是没把新旧代码连起来，新代码头一年会因为「不够 252 个交易日」进不了名单；`check` 的第三道核对会把这种情况数出来。")
    o.append(f"- 一家公司停牌超过 {GAP} 个交易日再复牌，会被当成两段，后一段头一年进不了名单。")
    o.append("- 交易所只知道今天的：Alpha Vantage 的清单写了当时在哪家交易所，券商的名单只写现在的。当时在别的交易所（NYSE American 之类）的普通公司可能混进来。")
    o.append("- 公司名只有今天的（或退市时的）；「同一家公司只留一类股」靠名字认，名字写法差得远的认不出来。")
    o.append("- 成交额用的是全市场的量（SIP）；真在用的那份名单只看一家交易所的量（IEX），排在边上的会差几只。")
    o.append("- Alpha Vantage 的清单和券商的停牌名单都不全；三处都没有记的公司进不来。\n")
    return "\n".join(o) + "\n"


def write(doc: dict, folder: Path | None = None) -> Path:
    """A run that built no list does not take the place of one that did: it is written beside it."""
    folder = OUT if folder is None else folder
    folder.mkdir(parents=True, exist_ok=True)
    lists, page = folder / LISTS.name, folder / README.name
    if not doc.get("months") and lists.exists() and (json.loads(lists.read_text()).get("months")):
        lists, page = folder / "lists-failed.json", folder / "README-failed.md"
    lists.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n")
    page.write_text(readme(doc))
    return lists


def read_live(folder: Path = LIVE_DIR) -> dict[str, list[str]]:
    out = {}
    for f in sorted(folder.glob("20??-??.json")) if folder.exists() else []:
        try:
            out[f.stem] = list(json.loads(f.read_text())["stocks"])
        except (ValueError, KeyError):
            continue
    return out


def run() -> int:
    from hero.alpaca import Alpaca
    sp = json.loads(SP_FILE.read_text()) if SP_FILE.exists() else {}
    today = datetime.now(ET).date().isoformat()
    doc = build(Alpaca(), os.environ.get("ALPHAVANTAGE_API_KEY", ""), sp, today, read_live())
    if not sp:
        doc["problems"].insert(0, f"没有 {SP_FILE.name}：标普历年成分股这一路没有用上")
    path = write(doc)
    print(f"wrote {path.name}: requests {doc['requests']}, minutes {doc['minutes']}, months {len(doc.get('months') or {})}, usable {doc['usable']}")
    for p in doc["problems"]:
        print("问题：", p)
    return 0                                   # always 0: the page has to be committed for the problems to be read


# ---- sp500-symbols.json (container only) ----
def members() -> int:
    from hero import research_pit_pool as P
    mem = P.read_members(P.MEMBERS_CSV)
    start = max((d for d in mem.days if d <= "2017-01-01"), default=mem.days[0])
    seen: dict[str, str] = {}
    for d, cur in zip(mem.days, mem.sets):
        if d >= start:
            for s in cur:
                seen[s] = d
    OUT.mkdir(parents=True, exist_ok=True)
    doc = {"what": "2017 年以来当过标普 500 成分股的代码，和成分表里最后一次出现它的那一行的日期（还在里面的 = last_row）",
           "source": P.MEMBERS_SOURCE, "first_row_used": start, "last_row": mem.days[-1], "symbols": dict(sorted(seen.items()))}
    SP_FILE.write_text(json.dumps(doc, ensure_ascii=False, indent=0) + "\n")
    gone = sum(1 for d in seen.values() if d < mem.days[-1])
    print(f"wrote {SP_FILE.name}: {len(seen)} symbols, {gone} have left the index, rows {start} .. {mem.days[-1]}")
    return 0


# ---- the three checks (offline) ----
def top_symbols(doc: dict, month: str, size: int | None = None) -> dict[str, tuple[int, str]]:
    """{symbol: (rank, id)} of a month's first `size` (SIZE when not given)."""
    size = SIZE if size is None else size
    return {doc["names"][i]["symbol"]: (k, i) for k, (i, _) in enumerate(doc["months"][month]["top"][:size], 1)}


def also_known(doc: dict) -> dict[str, set]:
    """{a symbol that was removed as the twin of another: the ids that were kept for it} (rule (ii), other symbols only)."""
    out: dict[str, set] = {}
    for p in doc.get("pairs_removed") or []:
        if p["removed"] != p["kept"] and p.get("kept_id"):
            out.setdefault(p["removed"], set()).add(p["kept_id"])
    return out


def check_live(doc: dict, live: dict[str, list[str]], out=print) -> bool:
    out("\n(a) 和真在用的名单比（每月对不上的不超过 5 只；超过的话，对不上的都要排在我们这份的第 80 到 125 名之间）")
    ok_all, any_month = True, False
    for month in sorted(live):
        if month not in doc["months"]:
            continue
        any_month = True
        v = doc["months"][month]
        ours, all130 = top_symbols(doc, month), top_symbols(doc, month, KEEP)
        theirs = set(live[month])
        only_live = sorted(theirs - set(ours))
        only_ours = sorted((s for s in ours if s not in theirs), key=lambda s: ours[s][0])
        diag = (v.get("live") or {}).get("only_live", {})
        ranks, lines = [], []
        for s in only_live:
            if s in all130:
                ranks.append(all130[s][0])
                lines.append(f"{s} 我们排第 {all130[s][0]}")
            else:
                ds = diag.get(s) or [{}]
                d = next((x for x in ds if x.get("rank")), next((x for x in ds if x.get("would_rank")), ds[0]))
                why = str(d.get("why") or "")
                why = WHY.get(why.split(":")[0], why) + (f"（留的是 {why.split(':')[1]}）" if why.startswith("class:") else "")
                r = d.get("rank")
                ranks.append(r)
                lines.append(f"{s} " + (f"我们排第 {r}" if r else f"我们没排：{why or '不在前 130 名，也没有记录'}"
                                        + (f"，不然排第 {d['would_rank']}" if d.get("would_rank") else "")))
        for s in only_ours:
            ranks.append(ours[s][0])
            flags = (v.get("live") or {}).get("only_ours", {}).get(ours[s][1], {}).get("not")
            lines.append(f"{s} 我们排第 {ours[s][0]}，真在用的没有" + (f"（今天券商标着不能 {'/'.join(flags)}）" if flags else ""))
        n_off = max(len(only_live), len(only_ours))
        in_band = all(r is not None and LIVE_BAND[0] <= r <= LIVE_BAND[1] for r in ranks)
        ok = n_off <= LIVE_MAX_OFF or in_band
        ok_all &= ok
        out(f"  {month}：我们 {len(ours)} 只，真在用的 {len(theirs)} 只；真在用的有、我们没有 {len(only_live)} 只，我们有、真在用的没有 {len(only_ours)} 只 → "
            + ("过" if n_off <= LIVE_MAX_OFF else "过（超过 5 只，但都在第 80–125 名）" if ok else "**没过**"))
        for line in lines:
            out("    " + line)
    if not any_month:
        out("  没有能比的月份")
    return ok_all and any_month


def check_left(doc: dict, out=print) -> bool:
    out(f"\n(b) 十个后来没了的名字（至少 {LEFT_NEED} 个要在该在的月份进过前 100；该在的月份是我事先写的窗口）")
    good, aka = 0, also_known(doc)
    for s, (lo, hi) in LEFT.items():
        rows = []
        for i, info in doc["names"].items():
            if info["symbol"] != s and i not in aka.get(s, ()):
                continue
            ms = [m for m, v in doc["months"].items() if any(x[0] == i for x in v["top"][:SIZE])]
            rows.append((i, info, ms))
        inside = sorted(m for _, _, ms in rows for m in ms if lo <= m <= hi)
        good += bool(inside)
        out(f"  {s}（窗口 {lo} 到 {hi}）：" + (f"{len(inside)} 个月在前 100，{inside[0]} 到 {inside[-1]}" if inside else "**一个月都没有**"))
        for i, info, ms in rows:
            outside = [m for m in ms if not lo <= m <= hi]
            out(f"    {i}｜{info['name'] or '没有公司名'}｜来源 {info['source']}｜日线 {info['first']} 到 {info['last']}｜{'还在交易所' if info['listed'] else '已经不在'}"
                + (f"｜窗口以外还有 {len(outside)} 个月（{outside[0]} 到 {outside[-1]}）" if outside else ""))
        if not rows:
            out("    名单里（前 130 和被规则挡掉的）从没出现过这个代码")
    out(f"  → {good} / {len(LEFT)} " + ("过" if good >= LEFT_NEED else "**没过**"))
    return good >= LEFT_NEED


def check_sp(doc: dict, out=print) -> bool:
    out(f"\n(c) 雅虎缓存里的标普成分股按成交额排，每月前 {SP_TOP} 名，我们的前 100 漏了几只（平均最多 {SP_MAX_MISS:g} 只）")
    from hero import research_pit_pool as P
    from hero import research_pullback_shares as ps
    try:
        world = ps.real_world()
    except SystemExit as e:
        out(f"  做不了：{e}")
        return False
    lo = next(i for i, d in enumerate(world.dates) if d >= FIRST_MONTH)
    twins: dict[str, set] = {}
    for a, b in world.same.items():
        twins.setdefault(a, set()).add(b)
        twins.setdefault(b, set()).add(a)
    total, unexplained, n_months, who, by_year = 0, 0, 0, Counter(), {}
    legit = ("price", "fund", "class")
    aka = {s: {doc["names"][i]["symbol"] for i in ids if i in doc["names"]} for s, ids in also_known(doc).items()}
    for t0 in P.month_starts(world.dates, lo, world.n):
        month = world.dates[t0][:7]
        if month not in doc["months"]:
            continue
        day = world.dates[t0 - 1]
        alias: dict[str, set] = {}
        for m in world.members.at(day):
            y = world.resolve(m, day)
            if y is not None:
                alias.setdefault(y, {y}).add(m)
        top, seen = [], set()
        for _, y in P.ranked(world, t0):
            k = world.same.get(y, y)
            if k not in seen:
                seen.add(k)
                top.append(y)
            if len(top) == SP_TOP:
                break
        ours, all130 = top_symbols(doc, month), top_symbols(doc, month, KEEP)
        exc = {doc["names"][i]["symbol"]: why for i, why, _ in doc["months"][month]["excluded"] if i in doc["names"]}
        n_months += 1
        miss = []
        for y in top:
            al = set(alias.get(y, {y}))
            for x in list(al):
                al |= twins.get(x, set())
            for x in list(al):
                al |= aka.get(x, set())                   # the same company kept under another symbol
            if al & set(ours):
                continue
            hit = sorted(al & set(all130))
            why = next((exc[x] for x in sorted(al) if x in exc), None)
            if not any(plain(x) for x in al):
                note, real = "代码不全是字母，上线的规则不收", False
            elif hit:
                note, real = f"我们排第 {all130[hit[0]][0]}", True
            elif why:
                note, real = WHY.get(why.split(":")[0], why), why.split(":")[0] not in legit
            else:
                known = sorted(x for x in al if any(info["symbol"] == x for info in doc["names"].values()))
                note, real = ("那个月不在我们的前 130，也不是被规则挡的" if known else "我们的名单里从没有过这个代码"), True
            miss.append((y, note, real))
            who[f"{y}：{note}"] += 1
        total += len(miss)
        unexplained += sum(r for _, _, r in miss)
        yr = by_year.setdefault(month[:4], [0, 0, 0])
        yr[0], yr[1], yr[2] = yr[0] + 1, yr[1] + len(miss), yr[2] + sum(r for _, _, r in miss)
        if miss:
            out(f"  {month}：漏 {len(miss)} 只 — " + "；".join(f"{y}（{note}）" for y, note, _ in miss[:8]) + (" 等" if len(miss) > 8 else ""))
    if not n_months:
        out("  没有能比的月份")
        return False
    out("  逐年（月数 / 漏的 / 其中不是规则本身挡掉的）：" + "；".join(f"{y} {a} / {b} / {c}" for y, (a, b, c) in sorted(by_year.items())))
    out("  漏得最多的：" + "；".join(f"{k} × {v}" for k, v in who.most_common(15)))
    avg, avg_real = total / n_months, unexplained / n_months
    out(f"  → {n_months} 个月，平均每月漏 {avg:.2f} 只（照字面，全部算）" + ("，过" if avg <= SP_MAX_MISS else "，**没过**")
        + f"；去掉规则本身不收的（代码带点的、不到 $10 的、按名字当基金剔掉的、同一家公司另一类股）以后 {avg_real:.2f} 只"
        + ("" if avg <= SP_MAX_MISS else "，这样算过" if avg_real <= SP_MAX_MISS else "，这样算也没过"))
    return avg_real <= SP_MAX_MISS                           # what the rule itself refuses is not a miss (written before the run)


def check(path: Path = LISTS, live: dict[str, list[str]] | None = None, out=print) -> int:
    if not path.exists():
        out(f"没有 {path}：先在 research.yml 上跑 pit_lists")
        return 1
    doc = json.loads(path.read_text())
    out(f"名单 {doc['generated']} 建的；问了券商 {doc.get('requests')} 次，{doc.get('minutes')} 分钟；{len(doc.get('months') or {})} 个月")
    av = doc.get("alpha_vantage") or {}
    out(f"Alpha Vantage：{'拿到了' if av.get('ok') else '没拿到'}，{av.get('rows')} 行（{'；'.join(av.get('tries') or [])}）")
    for p in doc.get("problems") or []:
        out(f"问题：{p}")
    if not doc.get("months"):
        out("名单没有建出来，三道核对做不了")
        return 1
    for k, v in (doc.get("sources") or {}).items():
        out(f"  {k}：问了 {v.get('asked', 0)}，有日线 {v.get('served', 0)}，空的 {v.get('empty', 0)}，拒绝 {v.get('refused', 0)}，留下 {v.get('kept', 0)}")
    out("每年前 100 名里后来不在交易所的：" + "；".join(f"{y} {v['gone']} 次（{len(v['names'])} 家）" for y, v in departed_by_year(doc).items()))
    a = check_live(doc, read_live() if live is None else live, out)
    b = check_left(doc, out)
    c = check_sp(doc, out)
    ok = a and b and c and bool(doc.get("usable"))
    out(f"\n三道核对：(a) {'过' if a else '没过'}，(b) {'过' if b else '没过'}，(c) {'过' if c else '没过'}；名单本身{'没有标出问题' if doc.get('usable') else '标着不能用'}"
        f" → {'可以算收益' if ok else '先不算收益'}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "selftest" in args or "--selftest" in args:
        from hero import research_pit_lists_test as T
        return T.selftest()
    if "check" in args or "--check" in args:
        return check()
    if "members" in args:
        return members()
    return run()


if __name__ == "__main__":
    sys.exit(main())
