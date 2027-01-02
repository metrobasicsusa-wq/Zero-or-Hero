"""A made-up broker for hero/research_pit_lists.py: `python3 -m hero.research_pit_lists selftest`. Nothing is fetched.

The fake bars endpoint reads a symbol the way the real one is documented to: no asof = the company that holds the
symbol today, with its older tickers; a day = the company that held it that day; "-" = the tape as it traded under
that ticker, whoever held it. Two other behaviours are tried as well, because the real one cannot be tried from the
container: an API that refuses "-", and one whose dated asof does not tell two holders of one ticker apart.

The cases: a symbol the API refuses; an empty, a noted and a failing Alpha Vantage answer; a reused ticker; a renamed
company; two share classes; a company known only from the index table; one known only from the broker's inactive
list; a delisting date that is wrong; a fund by name; a price under $10; a new listing; a company now on the OTC
market; a stopped run; an API that refuses everything.
"""

from __future__ import annotations

import io
import json
import math
import tempfile
from datetime import date, timedelta
from pathlib import Path

from hero import research_pit_lists as L
from hero import research_universe as ru

TODAY = "2027-01-02"
SIZE, KEEP = 16, 18                                                 # the made-up lists: 16 names, 18 kept
KEY = "SECRETKEY123"


def weekdays(first: str, last: str) -> list[str]:
    d, end, out = date.fromisoformat(first), date.fromisoformat(last), []
    while d <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


DAYS = weekdays("2016-12-01", "2026-12-31")


class FakeError(Exception):
    def __init__(self, msg: str, status: int):
        super().__init__(msg)
        self.status = status


class Entity:
    """One company: tenures [(symbol, first day, last day or None, on an exchange)], a price level, dollars a day."""

    def __init__(self, k: int, tenures: list[tuple], base: float, dollars: float):
        self.tenures, self.base, self.dollars, self.k = tenures, base, dollars, k

    def close(self, i: int) -> float:
        return round(self.base * (1 + 0.1 * math.sin(i / 37 + self.k)), 2)

    def ticker(self, day: str) -> tuple | None:
        for s, a, b, listed in self.tenures:
            if a <= day <= (b or "9999"):
                return s, listed
        return None

    def bars(self, symbol: str | None = None) -> list[tuple]:
        """[(day, close, volume)] on the exchange tape; only the days under `symbol` when one is given."""
        out = []
        for i, d in enumerate(DAYS):
            t = self.ticker(d)
            if t and t[1] and (symbol is None or t[0] == symbol):
                c = self.close(i)
                out.append((d, c, round(self.dollars / c)))
        return out


FILL = tuple(f"L{chr(65 + j)}" for j in range(20))                 # LA .. LT: ordinary listed companies


def world() -> dict:
    E, k = {}, [0]

    def add(name: str, tenures, base=50.0, dollars=1e9) -> None:
        k[0] += 1
        E[name] = Entity(k[0], [(s, a, b, x) for s, a, b, *rest in tenures for x in [rest[0] if rest else True]],
                         base + (k[0] if base >= 10 else k[0] / 100), dollars)

    start = DAYS[0]
    for j, s in enumerate(FILL):
        add(s, [(s, start, None)], dollars=(19 - j / 2) * 1e8)             # 1.9e9 down: under every name the cases are about
    add("googl", [("GOOGL", start, None)], dollars=30e8)
    add("goog", [("GOOG", start, None)], dollars=29e8)
    add("meta", [("FB", start, "2022-06-08"), ("META", "2022-06-09", None)], dollars=40e8)
    add("anadarko", [("APC", start, "2019-08-08")], dollars=25e8)
    add("arko", [("APC", "2024-01-02", None)], dollars=26e8)
    add("twitter", [("TWTR", start, "2022-10-27")], dollars=24e8)
    add("dateless", [("DLES", start, "2021-03-15")], dollars=23e8)
    add("renamed", [("OLDX", start, "2019-05-31"), ("NEWX", "2019-06-03", "2023-06-30")], dollars=22e8)
    add("late", [("LATE", start, "2020-01-31")], dollars=21e8)
    add("schwab", [("SCHW", start, None)], dollars=50e8)
    add("qqq", [("QQQ", start, None)], dollars=60e8)
    add("penny", [("PENNY", start, None)], base=4.0, dollars=45e8)
    add("newco", [("NEWCO", "2024-03-01", None)], dollars=44e8)
    add("tiny", [("TINY", start, None)], dollars=1e6)
    add("sivb", [("SIVB", start, "2023-03-10"), ("SIVBQ", "2023-03-28", None, False)], dollars=20.5e8)
    add("amr_old", [("AMR", start, "2018-12-07")], dollars=27e8)
    add("amr_new", [("AMR", "2021-04-01", None)], dollars=28e8)
    add("duo_old", [("DUO", start, "2018-06-29")], dollars=31e8)
    add("duo_new", [("DUO", "2019-02-01", "2023-09-29")], dollars=32e8)
    add("amexco", [("AMXCO", start, None)], dollars=70e8)
    add("spy", [("SPY", start, None)], dollars=300e8)
    add("brk", [("BRK.B", start, None)], dollars=80e8)
    add("bad", [("BADSYM", start, None)], dollars=90e8)
    return E


def asset(symbol: str, name: str, exchange: str = "NYSE", **flags) -> dict:
    return {"symbol": symbol, "name": name, "exchange": exchange, "tradable": True, "marginable": True, "shortable": True,
            "fractionable": True, **flags}


ACTIVE = [asset(s, f"{s} Industries Inc. Common Stock", fractionable=s != "LH") for s in FILL] + [
    asset("GOOGL", "Alphabet Inc. Class A Common Stock", "NASDAQ"), asset("GOOG", "Alphabet Inc. Class C Capital Stock", "NASDAQ"),
    asset("META", "Meta Platforms, Inc. Class A Common Stock", "NASDAQ"), asset("APC", "ARKO Petroleum Corp. Common Stock", "NASDAQ"),
    asset("SCHW", "The Charles Schwab Corporation Common Stock"), asset("QQQ", "Invesco QQQ Trust, Series 1", "NASDAQ"),
    asset("PENNY", "Penny Stock Co"), asset("NEWCO", "Newco Inc"), asset("TINY", "Tiny Corp"),
    asset("SIVBQ", "SVB Financial Group", "OTC", tradable=False), asset("AMR", "Alpha Metallurgical Resources, Inc."),
    asset("AMXCO", "Amex Listed Co", "AMEX"), asset("SPY", "SPDR S&P 500 ETF Trust", "ARCA"),
    asset("BRK.B", "Berkshire Hathaway Inc. Class B"), asset("BADSYM", "Bad Symbol Inc")]
INACTIVE = [asset("DLES", "Dateless Corp", "NASDAQ"), asset("NEWX", "Newname Corp", "NYSE"), asset("APC", "Anadarko Petroleum Corporation", "NYSE"),
            asset("LATE", "Late Date Corp", "OTC"), asset("DUO", "Duo New Corp", "NASDAQ"), asset("DEADF", "Dead ETF", "ARCA"), asset("GONE", "Never Traded Corp", "NASDAQ")]
AV_HEAD = "symbol,name,exchange,assetType,ipoDate,delistingDate,status\n"
AV_ROWS = ("FB,Facebook Inc - Class A,NASDAQ,Stock,2012-05-18,2022-06-09,Delisted\n"
           "APC,Anadarko Petroleum Corp,NYSE,Stock,1986-09-01,2019-08-09,Delisted\n"
           "LATE,Late Date Corp,NYSE,Stock,2001-01-02,2020-09-15,Delisted\n"
           "AMR1,American Airlines Old,NASDAQ,Stock,2001-01-02,2018-12-10,Delisted\n"
           "DUO,Duo Old Inc,NYSE,Stock,2001-01-02,2018-07-02,Delisted\n"
           "DEADF,Dead Daily 2X ETF,NYSE,ETF,2011-01-02,2019-03-01,Delisted\n"
           "OLDCO,Old Co,NYSE,Stock,1999-01-02,2012-03-01,Delisted\n"
           "ARCAX,Arca Listed Co,NYSE ARCA,Stock,1999-01-02,2019-03-01,Delisted\n")
AV_FILL = "".join(f"F{chr(65 + i // 26)}{chr(65 + i % 26)},Filler {i},NYSE,Stock,1999-01-02,2011-01-03,Delisted\n" for i in range(320))
SP = {"last_row": "2026-08-18", "symbols": {"LA": "2026-08-18", "GOOGL": "2026-08-18", "GOOG": "2026-08-18", "META": "2026-08-18",
                                            "FB": "2022-06-08", "APC": "2019-08-08", "TWTR": "2022-10-12", "BRK.B": "2026-08-18",
                                            "LB": "2020-04-03"}}


class FakeResponse:
    def __init__(self, text: str):
        self.text, self.status_code = text, 200


class FakeClient:
    """mode: "entity" (as documented), "no_dash" ("-" is refused), "ticker" (whatever the asof, the answer is the
    ticker's own tape, whoever held it: no company is followed through a rename or told from another), "closed"
    (every bars request is refused)."""

    def __init__(self, mode: str = "entity", page: int = 3000, flaky: int = 0):
        self.E, self.mode, self.page_size, self.flaky = world(), mode, page, flaky
        self.calls, self.asofs, self._cache = 0, [], {}

    def clock(self) -> dict:
        return {"is_open": False}

    def assets(self) -> list[dict]:
        return [dict(a) for a in ACTIVE]

    def _t(self, method: str, path: str, params: dict | None = None):
        assert (method, path) == ("GET", "/v2/assets") and params == {"status": "inactive", "asset_class": "us_equity"}
        return [dict(a) for a in INACTIVE]

    def rows(self, symbol: str, asof: str | None) -> list[tuple]:
        if asof == "-" or self.mode == "ticker":
            return sorted(b for e in self.E.values() for b in e.bars(symbol))
        day = asof or TODAY
        for e in self.E.values():
            t = e.ticker(day)
            if t and t[0] == symbol:
                return e.bars()
        return []

    def _d(self, path: str, params: dict) -> dict:
        self.calls += 1
        assert path == L.PATH
        assert params["timeframe"] == "1Day" and params["feed"] == "sip" and params["limit"] == 10000 and params["start"] == L.BARS_FROM
        syms = params["symbols"].split(",")
        assert 1 <= len(syms) <= 200 and len(set(syms)) == len(syms)
        asof = params.get("asof")
        self.asofs.append(asof)
        if self.flaky and self.calls == self.flaky:
            raise FakeError("GET bars -> 502: bad gateway", 502)
        if self.mode == "closed":
            raise FakeError("GET bars -> 403: forbidden", 403)
        if asof == "-" and self.mode == "no_dash":
            raise FakeError('GET bars -> 400: {"message":"invalid asof"}', 400)
        if "BADSYM" in syms:
            raise FakeError('GET bars -> 400: {"message":"invalid symbol"}', 400)
        key = (params["symbols"], asof, params["adjustment"])
        if key not in self._cache:
            self._cache = {key: [(s, b) for s in sorted(syms) for b in self.rows(s, asof)]}
        flat = self._cache[key]
        at = int(params.get("page_token") or 0)
        out: dict[str, list] = {}
        for s, (d, c, v) in flat[at:at + self.page_size]:
            out.setdefault(s, []).append({"t": f"{d}T05:00:00Z", "o": c, "h": c, "l": c, "c": c, "v": v, "n": 1, "vw": c})
        nxt = at + self.page_size
        return {"bars": out, "next_page_token": str(nxt) if nxt < len(flat) else None}


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def make(mode: str = "entity", av: str = AV_HEAD + AV_ROWS + AV_FILL, live=None, budget: float = L.BUDGET, flaky: int = 0, key: str = KEY,
         av_get=None, sp=None):
    client, clock, logs = FakeClient(mode, flaky=flaky), Clock(), []
    tape = L.Tape(client, None, clock, clock.sleep, gap=0.0, budget=budget)
    doc = L.build(client, key, SP if sp is None else sp, TODAY, live, tape, av_get or (lambda *a, **k: FakeResponse(av)), clock.sleep,
                  size=SIZE, keep=KEEP, log=lambda *a, **k: logs.append(" ".join(str(x) for x in a)))
    return doc, client, clock, logs


def months_of(doc: dict, ident: str, size: int = SIZE) -> list[str]:
    return [m for m, v in doc["months"].items() if any(i == ident for i, _ in v["top"][:size])]


def excluded_of(doc: dict, ident: str) -> dict[str, str]:
    return {m: why for m, v in doc["months"].items() for i, why, _ in v["excluded"] if i == ident}


def selftest() -> int:
    fails = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(("  ok   " if cond else "  FAIL ") + name + (f"   [{note}]" if note and not cond else ""))
        if not cond:
            fails.append(name)

    # ---- small pieces ----
    ok("the asking day is the last day of the month before (delisting - 10 days)",
       (L.month_end_before("2022-10-28"), L.month_end_before("2019-11-21"), L.month_end_before("2022-10-03"), L.month_end_before("2018-01-05"))
       == ("2022-09-30", "2019-10-31", "2022-08-31", "2017-11-30"))
    ok("Alpha Vantage: a header alone is zero rows, a note is not the table, a table is rows",
       L.parse_av(AV_HEAD)[0] == [] and L.parse_av('{"Information": "25 requests per day"}')[0] is None and L.parse_av("")[0] is None
       and len(L.parse_av("\ufeff" + AV_HEAD + AV_ROWS)[0]) == 8 and "Information" in L.parse_av('{"Information": "x"}')[1])
    slept = []
    rows, log, good = L.av_delisted(KEY, lambda *a, **k: FakeResponse(AV_HEAD), slept.append)
    ok("a header alone is tried three times, 20 s apart, and is not a success", (rows, good, slept, len(log)) == ([], False, [20, 20], 3))
    rows, log, good = L.av_delisted(KEY, lambda *a, **k: FakeResponse('{"Note": "slow down ' + KEY + '"}'), slept.append)
    ok("a note is not a success, and the log does not carry the key", not good and not rows and KEY not in json.dumps(log))

    def boom(*a, **k):
        raise RuntimeError(f"GET https://x/query?apikey={KEY} failed")

    rows, log, good = L.av_delisted(KEY, boom, slept.append)
    ok("a failing request is not a success, and only its type is kept", not good and KEY not in json.dumps(log) and "RuntimeError" in log[0])
    answers = iter([AV_HEAD, AV_HEAD + AV_ROWS + AV_FILL])
    rows, log, good = L.av_delisted(KEY, lambda *a, **k: FakeResponse(next(answers)), slept.append)
    ok("the second try can succeed", good and len(rows) == 328 and len(log) == 2)
    ok("no key: not asked", L.av_delisted("", boom, slept.append) == ([], ["没有 Alpha Vantage 的钥匙，没有问"], False))

    todo = L.plan(ACTIVE, INACTIVE, L.parse_av(AV_HEAD + AV_ROWS + AV_FILL)[0], SP)
    now, dated, loose = ({c.symbol: c for c in todo["now"]}, {(c.symbol, c.asof): c for c in todo["dated"]}, {c.symbol: c for c in todo["loose"]})
    ok("listed names are asked as of today, whatever their flags; ARCA / AMEX and non-letter symbols are not asked",
       now["LH"].listed and now["LH"].flags == ("fractionable",) and "SPY" not in now and "AMXCO" not in now and "BRK.B" not in now
       and now["SIVBQ"].listed is False and now["SIVBQ"].asof is None)
    ok("an Alpha Vantage stock row since 2018 is asked with a day before it left; AMR1 is the old AMR; ETF, old and ARCA rows are not asked",
       ("FB", "2022-04-30") in dated and ("APC", "2019-06-30") in dated and ("AMR", "2018-10-31") in dated
       and not any(s in ("DEADF", "OLDCO", "ARCAX") for s, _ in dated) and todo["counts"]["b_etf_rows"] == 1 and todo["counts"]["b_other_exchange"] == 1)
    ok("a member that left the index is asked with its last day in the table; one still in it is not asked twice",
       ("TWTR", "2022-10-12") in dated and ("LB", "2020-04-03") in dated and ("LA", "2026-08-18") not in dated and dated[("TWTR", "2022-10-12")].src == {"c"})
    ok("an inactive broker name with a date elsewhere gives its name to that request; one without goes to the unmapped tape",
       dated[("APC", "2019-06-30")].src == {"a", "b"} and dated[("APC", "2019-08-08")].name == "Anadarko Petroleum Corporation"
       and set(loose) == {"DLES", "NEWX", "GONE"} and "LATE" not in loose and "DEADF" not in loose
       and {c.symbol for c in todo["tape_too"]} == {"APC", "LATE", "DUO"})
    ok("a fund by name is still asked, marked", now["SCHW"].fund and now["QQQ"].fund and not now["LA"].fund)

    # ---- the whole run, the API as documented ----
    live = {"2026-12": ["QQQ", "SCHW", "NEWCO", "GOOGL", "META", "TINY", "BADSYM", "ZZZZ"]}
    doc, client, clock, logs = make(live=live, flaky=7)
    text = json.dumps(doc, ensure_ascii=False)
    names, months = doc["names"], doc["months"]
    ok("the run ends with lists for 2018-01 .. 2027-01 (the month that has begun without a session is there)",
       list(months)[0] == "2018-01" and list(months)[-1] == "2027-01" and len(months) == 109 and months["2027-01"]["first_session"] is None
       and months["2027-01"]["data_to"] == "2026-12-31" and months["2018-01"]["first_session"] == "2018-01-01")
    ok("the key is nowhere in the output or the log", KEY not in text and KEY not in "\n".join(logs))
    ok("no price series is written: the file is small and holds no closes", len(text) < 400_000 and '"close"' not in text)
    ok("a request that fails once for another reason is asked again", client.flaky == 7 and not doc["request_errors"])
    ok("the refused symbol is named, the rest of its request is served",
       list(doc["refused_listed"]) == ["BADSYM"] and doc["sources"]["a:listed"]["refused"] == 1
       and doc["sources"]["a:listed"]["served"] == doc["sources"]["a:listed"]["asked"] - 1 == len(FILL) + 10
       and any("BADSYM" in p for p in doc["problems"]))
    ok("one refused name that is on no live list does not make the lists unusable; on a live list it does",
       doc["usable"] is False and any("真在用的名单上" in p for p in doc["problems"]) and make()[0]["usable"] is True)
    ok("Alpha Vantage's counts are at the top", doc["alpha_vantage"] == {"ok": True, "rows": 328, "stock_rows_since_2018": 6, "tries": ["第 1 次：328 行"]})
    # renamed
    ok("a renamed company is one name, the one that trades on, with its whole history",
       "FB" not in names and not any(i.startswith("FB@") for i in names) and months_of(doc, "META") == list(months)
       and names["META"]["first"] == "2016-12-01" and names["META"]["listed"] is True)
    pair = [p for p in doc["pairs_removed"] if p["removed"] == "FB"]
    ok("the removed half of the pair is recorded (both ways it was asked)",
       len(pair) == 2 and {p["removed_asof"] for p in pair} == {"2022-04-30", "2022-06-08"} and all(p["kept_id"] == "META" and p["kind"] == "改过名" and p["same"] == 63 for p in pair))
    # reused ticker
    old = "APC@2019-08-08"
    ok("a reused ticker: the company that left is on the lists of its own years under its own id",
       old in names and names[old]["listed"] is False and names[old]["last"] == "2019-08-08" and names[old]["name"].startswith("Anadarko")
       and months_of(doc, old) == [m for m in months if m <= "2019-08"])
    ok("... and today's holder of the ticker is another name, listed, with its own first day",
       names["APC"]["listed"] is True and names["APC"]["first"] == "2024-01-02" and names["APC"]["name"].startswith("ARKO")
       and months_of(doc, "APC") == [m for m in months if m >= "2025-01"] and excluded_of(doc, "APC")["2024-06"] == "history")
    ok("... asked twice (Alpha Vantage, index table), kept once", sum(1 for p in doc["pairs_removed"] if p["removed"] == "APC" and p["kind"] == "同一个代码问了两次") == 1
       and names[old]["source"] == "a+b+c")
    ok("an earlier holder Alpha Vantage writes as AMR1 is found under AMR",
       months_of(doc, "AMR@2018-12-07") == [m for m in months if m <= "2018-12"] and names["AMR"]["first"] == "2021-04-01")
    # two share classes
    ok("two share classes: the larger one is on the list, the other is shown as left out for that",
       months_of(doc, "GOOGL") == list(months) and not months_of(doc, "GOOG") and set(excluded_of(doc, "GOOG").values()) == {"class:GOOGL"})
    # the index table alone; the broker's inactive list alone; a wrong date
    ok("a company known only from the index table is asked with its last day there, and leaves the lists when it leaves the tape",
       months_of(doc, "TWTR") == [m for m in months if m <= "2022-10"] and names["TWTR"]["asof"] == "2022-10-12" and names["TWTR"]["source"] == "c")
    ok("... and is shown as kept without a company name", any(f["id"] == "TWTR" and f["why"] == "没有公司名" for f in doc["kept_doubtful"]))
    ok("a company known only from the broker's inactive list is found on the unmapped tape and asked with its own last day",
       months_of(doc, "DLES") == [m for m in months if m <= "2021-03"] and names["DLES"]["asof"] == "2021-03-15" and names["DLES"]["source"] == "a")
    ok("... with its history under the older ticker: it is on the list the month after the rename",
       names["NEWX"]["first"] == "2016-12-01" and names["NEWX"]["last"] == "2023-06-30" and months_of(doc, "NEWX") == [m for m in months if m <= "2023-06"])
    ok("a delisting date that is wrong: the empty answer is looked up on the unmapped tape instead",
       doc["empty_dated"] == 1 and doc["rescued_by_tape"] == 1 and months_of(doc, "LATE") == [m for m in months if m <= "2020-01"]
       and names["LATE"]["asof"] == "2020-01-31")
    ok("a date that belongs to an earlier holder of the ticker: the inactive name is still found on the unmapped tape, both are kept",
       months_of(doc, "DUO@2018-06-29") == [m for m in months if m <= "2018-06"] and names["DUO@2018-06-29"]["name"] == "Duo Old Inc"
       and months_of(doc, "DUO@2023-09-29") == [m for m in months if "2020-02" <= m <= "2023-09"] and names["DUO@2023-09-29"]["name"] == "Duo New Corp"
       and names["DUO@2023-09-29"]["asof"] == "2023-09-29", str({k: v for k, v in names.items() if k.startswith("DUO")}))
    ok("a stretch of the unmapped tape that is already kept is not asked for again", client.asofs.count("2019-08-08") == 1 and client.asofs.count("2018-06-29") == 1
       and "ask again 4" in "\n".join(logs))                      # 2019-08-08: the index table's day; 2018-06-29: the SPY probe
    ok("a company now on the OTC market is asked as of today and keeps its exchange years",
       months_of(doc, "SIVBQ") == [m for m in months if m <= "2023-03"] and names["SIVBQ"]["listed"] is False and names["SIVBQ"]["exchange"] == "OTC"
       and names["SIVBQ"]["not"] == ["tradable"])
    # the rule
    funds = {f["id"]: f for f in doc["funds_removed"]}
    ok("a fund by name is never on a list, and is shown with the rank it would have had",
       not months_of(doc, "SCHW") and not months_of(doc, "QQQ") and funds["QQQ"]["best_rank"] == 1 and funds["SCHW"]["best_rank"] == 1
       and funds["SCHW"]["months"] == len(months) and funds["SCHW"]["name"].startswith("The Charles Schwab"))
    ok("under $10 the day before: not on the list, shown as left out for the price", not months_of(doc, "PENNY") and set(excluded_of(doc, "PENNY").values()) == {"price"})
    first = months_of(doc, "NEWCO")[0]
    ok("a new listing waits 252 sessions", first == "2025-03" and excluded_of(doc, "NEWCO")["2025-02"] == "history" and "2024-03" not in excluded_of(doc, "NEWCO"),
       first)
    ok("a name that never reached the floor is not kept", "TINY" not in names and doc["sources"]["a:listed"]["kept"] < doc["sources"]["a:listed"]["served"])
    ok("no name is on a list after its last bar",
       all(names[i]["last"] >= (v["first_session"] or v["data_to"]) for v in months.values() for i, _ in v["top"]))
    ok("each list is in order of dollar volume and the cut is its last name's", all(
        [d for _, d in v["top"]] == sorted((d for _, d in v["top"]), reverse=True) and v["cut"] == v["top"][SIZE - 1][1] and len(v["top"]) == KEEP
        for v in months.values()))
    ok("the floor is checked against every month's last kept name", doc["floor"]["ok"] and doc["floor"]["lowest_130th"] >= L.FLOOR)
    ok("requests and minutes are recorded", doc["requests"] == client.calls and doc["minutes"] >= 0)
    ok("the day each request was made with: today, days, and the unmapped tape", {None, "-", "2022-04-30", "2019-08-08", "2021-03-15"} <= set(client.asofs))
    # the same order as the live rule where nobody has left
    tape = L.Tape(FakeClient(), None, Clock(), lambda s: None, gap=0.0)
    ld = L.Loader(DAYS)
    todo = L.plan(ACTIVE, [], [], {})
    L.fetch_all(tape, ld, {**todo, "now": [c for c in todo["now"] if c.symbol != "BADSYM"]}, True, True, log=lambda *a, **k: None)
    here = [nm for nm in ld.names if nm.last == ld.n - 1 and not nm.fund]
    for nm in here:
        nm.id = nm.symbol
        nm.cum = [0.0]
        for x in nm.dv:
            nm.cum.append(nm.cum[-1] + x)
    keys = {nm.id: ru.company(nm.name, nm.id) for nm in here}
    closes = {nm.id: [None if x != x else x for x in nm.close] for nm in here}
    dvol = {nm.id: list(nm.dv) for nm in here}
    firsts = {nm.id: nm.first for nm in here}
    ref = ru.monthly_pools(DAYS, closes, dvol, firsts, keys, SIZE, DAYS.index("2018-01-01"))
    mine = {t: [i for i, _ in L.rank_month(here, keys, t, ld.n, SIZE)["top"]] for _, t in L.month_firsts(DAYS, "2026-12-31")}
    ok("with nobody leaving, the order is research_universe.monthly_pools' own", mine == ref and len(ref) == 108, f"{len(ref)} {len(mine)}")

    # ---- the three checks on the made-up file ----
    d = months["2026-12"]["live"]
    ok("against a list really used: each name on one list only is explained",
       d["only_live"]["TINY"][0]["why"] == "成交额从没到过门槛" and d["only_live"]["BADSYM"][0]["why"].startswith("refused")
       and d["only_live"]["ZZZZ"][0]["why"].startswith("不在候选里") and d["only_live"]["SCHW"][0] == {"id": "SCHW", "why": "fund", "dv": d["only_live"]["SCHW"][0]["dv"], "would_rank": 1}
       and set(d["only_ours"]) == {i for i, _ in months["2026-12"]["top"][:SIZE]} - {"NEWCO", "GOOGL", "META"}
       and d["only_ours"]["LH"] == {"rank": d["only_ours"]["LH"]["rank"], "not": ["fractionable"]}, json.dumps(d, ensure_ascii=False)[:600])
    buf = io.StringIO()
    out = lambda *a: print(*a, file=buf)                                      # noqa: E731
    size, keep = L.SIZE, L.KEEP
    band, was = L.LIVE_BAND, L.LIVE_MAX_OFF
    L.SIZE, L.KEEP = SIZE, KEEP
    try:
        top = [i for i, _ in months["2026-12"]["top"]]
        ok("check (a): five names or fewer off passes", L.check_live(doc, {"2026-12": top[:11] + ["ZZZZ"] * 5}, out) is True
           and L.check_live(doc, {"2026-12": top[:10] + ["ZZZZ"] * 6}, out) is False)
        L.LIVE_MAX_OFF, L.LIVE_BAND = 0, (SIZE - 1, KEEP)
        ok("check (a): more than that passes only when every name off stands inside the band of our order",
           L.check_live(doc, {"2026-12": top[:SIZE - 1] + [top[SIZE]]}, out) is True and L.check_live(doc, {"2026-12": top[1:SIZE] + [top[SIZE]]}, out) is False
           and L.check_live(doc, {"2026-12": top[:SIZE - 1] + ["SCHW"]}, out) is False and L.check_live(doc, {}, out) is False)
        ok("check (b): the two of the ten that are in the made-up world are found in their windows, the rest are missing",
           L.check_left(doc, out) is False and "APC（窗口 2018-01 到 2019-09）：20 个月在前 100，2018-01 到 2019-08" in buf.getvalue()
           and "窗口以外还有 25 个月（2025-01 到 2027-01）" in buf.getvalue() and "TWTR（窗口 2018-01 到 2022-11）：58 个月" in buf.getvalue()
           and "→ 2 / 10" in buf.getvalue(), buf.getvalue()[-900:])
    finally:
        L.SIZE, L.KEEP, L.LIVE_BAND, L.LIVE_MAX_OFF = size, keep, band, was
    ok("a symbol removed as the twin of another is still found by the checks under the one that was kept", L.also_known(doc)["FB"] == {"META"})
    with tempfile.TemporaryDirectory() as tmp:
        first = L.write(doc, Path(tmp))
        second = L.write(make("closed")[0], Path(tmp))
        ok("a run that built no list is written beside the last good one, not over it",
           first.name == "lists.json" and second.name == "lists-failed.json" and json.loads(first.read_text())["months"]
           and (Path(tmp) / "README.md").exists() and (Path(tmp) / "README-failed.md").exists())
    ok("the page is written from the file alone and names the problems first",
       (lambda page: "先看这里" in page and "BADSYM" in page and "APC@2019-08-08" in page and "Charles Schwab" in page and KEY not in page)(L.readme(doc)))

    # ---- other behaviours of the API ----
    doc2, client2, _, _ = make("no_dash")
    ok('an API that refuses "-": said at the top; dated names still come; the names without a date are asked the old way and are missing',
       any('asof="-"' in p for p in doc2["problems"]) and months_of(doc2, "APC@2019-08-08") and months_of(doc2, "TWTR") and "DLES" not in doc2["names"]
       and doc2["sources"]["a:inactive"]["empty"] >= 2 and "-" not in client2.asofs[len(L.PROBES) + 1:])
    doc3, _, _, _ = make("ticker")
    n3 = doc3["names"]
    ok("an API that only knows tickers, not companies: the gap still separates two holders of one ticker",
       months_of(doc3, "APC@2019-08-08") == [m for m in months if m <= "2019-08"] and n3["APC"]["first"] == "2024-01-02"
       and months_of(doc3, "AMR@2018-12-07") == [m for m in months if m <= "2018-12"] and n3["AMR"]["first"] == "2021-04-01", str(sorted(n3))[:300])
    ok("... there a renamed company's two tickers cannot be joined: the later one waits a year (shown as left out for history)",
       months_of(doc3, "FB") == [m for m in months if m <= "2022-06"] and n3["FB"]["listed"] is False
       and months_of(doc3, "META")[0] == next(d[:7] for i, d in enumerate(DAYS) if d[:7] != DAYS[i - 1][:7] and i - DAYS.index("2022-06-09") >= 252)
       and excluded_of(doc3, "META")["2022-09"] == "history")
    doc4, client4, _, _ = make("closed")
    ok("an API that refuses everything: no lists, the reason at the top, no endless cutting",
       not doc4.get("months") and doc4["usable"] is False and any("SPY" in p for p in doc4["problems"]) and client4.calls <= 3)
    doc5, _, _, _ = make(budget=-1.0)
    ok("out of time: said at the top, not usable", doc5["usable"] is False and any("时间用完" in p for p in doc5["problems"]))
    doc6, _, _, _ = make(av=AV_HEAD)
    ok("an empty Alpha Vantage answer is a problem at the top; the other two sources still bring the companies that left",
       doc6["alpha_vantage"]["ok"] is False and len(doc6["alpha_vantage"]["tries"]) == 3 and any("Alpha Vantage" in p for p in doc6["problems"])
       and months_of(doc6, "APC@2019-08-08") and months_of(doc6, "LATE") == [m for m in months if m <= "2020-01"] and months_of(doc6, "TWTR")
       and not any(i.startswith("AMR@") for i in doc6["names"]))
    doc7, _, _, _ = make(sp={})
    ok("without the index table: Alpha Vantage and the inactive list still work", months_of(doc7, "APC@2019-08-08") and "TWTR" not in doc7["names"])

    # ---- rule (ii) alone ----
    ld = L.Loader(DAYS[:400])
    a = [(d, 50.0 + i % 7, 5e6) for i, d in enumerate(DAYS[:300])]
    b59 = [(d, c + (1 if 300 - 63 <= i < 300 - 63 + 4 else 0), v) for i, (d, c, v) in enumerate(a)] + [(d, 60.0, 5e6) for d in DAYS[300:400]]
    b60 = [(d, c + (1 if 300 - 63 <= i < 300 - 63 + 3 else 0), v) for i, (d, c, v) in enumerate(a)] + [(d, 61.0, 5e6) for d in DAYS[300:400]]
    for sym, rows in (("AA", a), ("BB", b59), ("CC", b60)):
        ld.take(L.Cand(sym, None, sym, {"a"}, listed=True), rows, None)
    stay, pairs = L.dedupe(ld.names, ld.dates)
    ok("60 identical closes of the last 63 common sessions are one company, 59 are two; the one that trades on stays",
       sorted(nm.symbol for nm in stay) == ["BB", "CC"] and [(p["removed"], p["kept"], p["same"], p["of"]) for p in pairs] == [("AA", "CC", 60, 63)])
    ld = L.Loader(DAYS[:400])
    gap = [(d, 50.0, 5e6) for d in DAYS[:150]] + [(d, 70.0, 5e6) for d in DAYS[150 + L.GAP + 1:400]]
    near = [(d, 50.0, 5e6) for d in DAYS[:150]] + [(d, 70.0, 5e6) for d in DAYS[150 + L.GAP:400]]
    ld.take(L.Cand("GG", None, "G", {"a"}, listed=True), gap, None)
    ld.take(L.Cand("NN", None, "N", {"a"}, listed=True), near, None)
    ok(f"a gap of more than {L.GAP} sessions cuts a series in two (both kept, the later one is the listed name); {L.GAP} does not",
       [(nm.symbol, nm.first, nm.piece, nm.listed) for nm in ld.names] == [("GG", 0, True, False), ("GG", 150 + L.GAP + 1, False, True), ("NN", 0, False, True)]
       and len(ld.pieces) == 1)

    print("selftest:", "通过" if not fails else f"{len(fails)} 条没过")
    return 1 if fails else 0
