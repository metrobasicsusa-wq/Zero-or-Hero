"""`python3 -m hero.research_pullback_pit selftest`: a made-up broker for phase 2 of experiment 30, and the proof that
experiment 29's functions, fed through this module's hand-over, give experiment 29's own 1,273 trades. Nothing is fetched.

The made-up market (calendar = weekdays from 2016-12-01):
  S      the pullback of ps.selftest on day T: the one name that passes, and only when the intraday high is read;
  F1-F5  flat; D is flat too and is asked for on the unmapped tape (asof "-"); F5 is two ids with one symbol and one
         asof (F5@2019-12-31 to the end of 2019, F5 from 2020): one request serves both, each keeps its own days;
  G      jumps after T and stops trading two sessions later (its last price stands);
  Q      the same pullback on day T2, and stops trading two sessions later: a pick that left inside the five sessions;
  X      one ticker, two companies: X@2019-06-28 (asked with a day in 2019) and X (today's holder, on the list from 2021;
         the broker's answer for it carries older bars that are not its own stretch);
  R      a symbol the broker refuses.
The bars adjusted for dividends are the split-adjusted ones times 0.5 up to T + 2 and times 1 after, for every name,
so a return computed on the wrong series shows at once.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from hero import research_pit_lists as L
from hero import research_pit_lists_test as LT
from hero import research_pit_pool as P
from hero import research_pullback_pit as pp
from hero import research_pullback_shares as ps

DAYS = LT.weekdays("2016-12-01", "2027-01-08")
IX = {d: i for i, d in enumerate(DAYS)}
T, T2 = IX["2019-03-15"], IX["2024-06-14"]
X_OLD_LAST, X_NEW_FIRST = "2019-06-28", "2021-01-04"
F5_UNTIL, F5_AGAIN = "2019-12-31", "2020-01-02"      # one answer of the broker kept as two names (lists.json calls the first a stretch)


def pull_back(t: int, i: int) -> tuple[float, float] | None:
    """(close, high) of the ps.selftest path with `today` = t: flat 70, a straight climb to 98 the day before, an
    intraday high of 100 five sessions before, 97 today, then one point of 97 more each day."""
    if i <= t - 21:
        c = 70.0
    elif i < t:
        c = 70.0 + 28.0 * (i - (t - 21)) / 20
    else:
        c = 97.0 * (1 + 0.01 * (i - t))
    return c, (100.0 if i == t - 5 else c)


def bar(sym: str, asof, i: int) -> tuple[float, float] | None:
    day = DAYS[i]
    if sym == "S":
        return pull_back(T, i)
    if sym == "Q":
        return pull_back(T2, i) if i <= T2 + 2 else None
    if sym == "G":
        return None if i > T + 2 else (50.0, 50.0) if i <= T else (55.0, 55.0) if i == T + 1 else (60.0, 60.0)
    if sym == "X":
        if asof is None:
            return (30.0, 30.0)                        # today's holder; the answer reaches back before its own stretch
        return (40.0, 40.0) if day <= X_OLD_LAST else None
    if sym in ("F1", "F2", "F3", "F4", "F5", "D", "SPY"):
        return (50.0, 50.0)
    return None


def factor(i: int) -> float:
    return 0.5 if i <= T + 2 else 1.0


class FakeClient:
    def __init__(self, page: int = 4000):
        self.page, self.calls, self._flat = page, [], {}

    def _d(self, path: str, params: dict) -> dict:
        assert path == L.PATH and params["timeframe"] == "1Day" and params["feed"] == "sip" and params["limit"] == 10000
        assert params["start"] == L.BARS_FROM and params["adjustment"] in ("raw", "split", "all")
        syms, asof, adj = params["symbols"].split(","), params.get("asof"), params["adjustment"]
        assert len(set(syms)) == len(syms) <= 200
        if "page_token" not in params:
            self.calls.append((tuple(syms), asof, adj))
        if "R" in syms:
            raise LT.FakeError('GET bars -> 400: {"message":"invalid symbol"}', 400)
        key = (params["symbols"], asof, adj)
        if key not in self._flat:
            flat = []
            for s in sorted(syms):
                for i in range(len(DAYS)):
                    b = bar(s, asof, i)
                    if b:
                        k = factor(i) if adj == "all" else 1.0
                        flat.append((s, {"t": f"{DAYS[i]}T05:00:00Z", "c": b[0] * k, "h": b[1] * k, "v": 1000.0}))
            self._flat = {key: flat}
        flat, at = self._flat[key], int(params.get("page_token") or 0)
        out: dict[str, list] = {}
        for s, b in flat[at:at + self.page]:
            out.setdefault(s, []).append(b)
        return {"bars": out, "next_page_token": str(at + self.page) if at + self.page < len(flat) else None}


def lists_doc() -> dict:
    def name(sym, asof=None, first=DAYS[0], last=DAYS[-1], listed=True, **kw):
        return {"symbol": sym, "name": sym + " Corp", "source": "a", "asof": asof, "first": first, "last": last, "listed": listed,
                "exchange": "NYSE", **kw}
    names = {"S": name("S"), "G": name("G", "2019-02-28", last=DAYS[T + 2], listed=False),
             "Q": name("Q", "2024-05-31", last=DAYS[T2 + 2], listed=False), "D": name("D", "-", listed=False, stretch=True),
             "X": name("X", first=X_NEW_FIRST), "X@2019-06-28": name("X", "2019-05-31", last=X_OLD_LAST, listed=False),
             "R": name("R"), **{f"F{k}": name(f"F{k}") for k in range(1, 5)},
             "F5": name("F5", first=F5_AGAIN), "F5@2019-12-31": name("F5", last=F5_UNTIL, listed=False, stretch=True)}
    months = {}
    for d in DAYS:
        if d[:7] >= "2018-01" and d[:7] not in months:
            top = [i for i in names if not (i == "X" and d < X_NEW_FIRST) and not (i == "X@2019-06-28" and d > X_OLD_LAST)
                   and not (i == "F5" and d < F5_AGAIN) and not (i == "F5@2019-12-31" and d > F5_UNTIL)]
            months[d[:7]] = {"first_session": d, "top": [[i, 1e9 - k] for k, i in enumerate(top)], "excluded": []}
    return {"generated": "2027-01-02T09:00", "usable": True, "problems": [], "months": months, "names": names,
            "pairs_removed": [{"removed": "OLDS", "kept": "S", "kept_id": "S"}]}


def from_nine(world: P.World, lo: int, hi: int):
    """Experiment 29's world as bars of the shape the broker sends, and its list day by day."""
    by_day, names = {}, set()
    for t in list(range(lo, hi + 1)) + [world.n - 1]:
        d = world.dates[t]
        got = frozenset(y for y in (world.resolve(m, d) for m in world.members.at(d)) if y is not None)
        by_day[d] = got
        names |= got
    split, total = {}, {}
    for y in sorted(names):
        sr = world.series(y)
        if sr is None:
            continue
        hs = ps.cache_highs(y)
        real = [i for i in range(sr.first, sr.last + 1) if sr.close[i] is not None]
        split[y] = [(world.dates[i], sr.close[i], hs.get(world.dates[i]) or 0.0, sr.vol[i]) for i in real]
        total[y] = [(world.dates[i], sr.adj[i]) for i in real]
    return split, total, pp.Days(by_day)


def prove(ok) -> None:
    if not ps.JSON_PATH.exists() or not P.CACHE.exists() or len(list(P.CACHE.glob("*.json"))) < P.MIN_CACHE_FILES:
        print("  --   和实验 29 逐笔对：这台机器上没有那份价格缓存，跳过（只在容器里能做）")
        return
    want = json.loads(ps.JSON_PATH.read_text())
    w9 = ps.real_world()
    lo = next(i for i, d in enumerate(w9.dates) if d >= ps.FIRST)
    hi = max(i for i, d in enumerate(w9.dates) if d <= ps.LAST)
    split, total, members = from_nine(w9, lo, hi)
    world, book, notes = pp.build_world(w9.dates, split, total, members)
    # "in_universe" is the stock list of the day experiment 29 ran (built 2026-12-01); data/universe.json has been rebuilt since
    then = L.ROOT / "data" / "universe" / f"{want['meta']['universe_built'][:7]}.json"
    uni = frozenset(json.loads(then.read_text()).get("stocks") or []) if then.exists() else None
    rows = json.loads(json.dumps(ps.compute(world, book, lo, hi, uni or frozenset())))
    drop = () if uni else ("in_universe",)
    cut = lambda trs: [{k: v for k, v in r.items() if k not in drop} for r in trs]                       # noqa: E731
    ok(f"experiment 29's world through build_world: {len(rows['trades'])} trades, the stored 1,273, every field the same"
       + (f" (exactly: {rows['trades'] == want['trades']})" if uni else "（没有当时那份股票池，in_universe 一栏没比）"),
       len(want["trades"]) == 1273 and not ps.same(cut(rows["trades"]), cut(want["trades"])))
    ok("and the rows beside them (all that pass, the 10% version, the strong names, the most traded) are the same",
       all(not ps.same(rows[k], want[k]) for k in ("all_qualifying", "mom10", "strong", "top100")))
    ok("and each day's list has as many names", [d["n_list"] for d in rows["days"]] == [d["n_list"] for d in want["days"]]
       and not notes["one_side_only"])
    st = pp.line(want["trades"])
    ok("experiment 29's trades under this item's line: the t values are experiment 29's own",
       abs(st["t_indep"] - want["stats"]["t_indep"]) < 1e-12 and abs(st["t_bartlett"] - want["stats"]["t_bartlett"]) < 1e-12
       and abs(st["t_bartlett_k4"] - want["stats"]["t_bartlett_k4"]) < 1e-12 and not st["pass"])


def selftest() -> int:
    fails = []

    def ok(name: str, cond: bool) -> None:
        print(("  ok   " if cond else "  FAIL ") + name)
        if not cond:
            fails.append(name)

    ok("the line's numbers are item 49's", pp.SEGMENTS == (("2018-01-02", "2024-01-31"), ("2024-02-01", "2026-10-30")) and pp.COST == 0.002
       and pp.T_LINE == 2.2 and pp.COST == ps.COST and (pp.FIRST, pp.LAST) == (ps.FIRST, ps.LAST) and L.SIZE == 100)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        lists, flag, spans = tmp / "lists.json", tmp / "approved.json", tmp / "sp500-spans.json"
        doc = lists_doc()
        said = []
        log = lambda *a, **k: said.append(" ".join(str(x) for x in a))                 # noqa: E731

        def go(client, **kw):
            clock = LT.Clock()
            tape = L.Tape(client, clock=clock, sleep=clock.sleep, **kw)
            return pp.run(client, lists, flag, tmp, tape, spans, log)

        # the flag
        c = FakeClient()
        ok("no lists.json: nothing is asked for, nothing written", go(c) == 2 and not c.calls and not list(tmp.glob("2027*")))
        lists.write_text(json.dumps(doc))
        ok("no approved.json: refused, nothing asked for", go(c) == 2 and not c.calls and not list(tmp.glob("2027*"))
           and any("不算收益" in s and "approved.json" in s for s in said))
        ok("the refusal still counts the option study's picks first", any("一天一只挑了 291 次" in s for s in said))
        flag.write_text(json.dumps({"lists": "0" * 64}))
        ok("approved.json with another hash: refused, nothing asked for", go(c) == 2 and not c.calls and not list(tmp.glob("2027*")))
        flag.write_text("not json")
        ok("approved.json that cannot be read: refused", go(c) == 2 and not c.calls)
        flag.write_text(json.dumps({"lists": pp.digest(lists)}))
        lists.write_text(json.dumps(doc) + " ")
        ok("lists.json changed after it was approved: refused", go(c) == 2 and not c.calls)
        lists.write_text(json.dumps(doc))
        ok("the hash of the file that is read: accepted", pp.gate(lists, flag) == (True, pp.digest(lists)))

        # a run that cannot finish writes no number
        c = FakeClient()
        ok("time over on the way: a note, no json, no page", go(c, budget=-1.0) == 0 and (tmp / pp.FAILED.name).exists()
           and not (tmp / pp.JSON_PATH.name).exists() and not (tmp / pp.MD_PATH.name).exists())
        short = json.loads(json.dumps(doc))
        del short["months"]["2020-05"]
        lists.write_text(json.dumps(short))
        flag.write_text(json.dumps({"lists": pp.digest(lists)}))
        c = FakeClient()
        ok("a month without a list: a note, nothing asked for", go(c) == 0 and not c.calls and "2020-05" in (tmp / pp.FAILED.name).read_text())
        lists.write_text(json.dumps(doc))
        flag.write_text(json.dumps({"lists": pp.digest(lists)}))

        # the whole run
        spans.write_text(json.dumps({"first_row": "2018-01-02", "last_row": "2026-08-18",
                                     "spans": {"OLDS": [["2018-01-02", "2020-01-02"]], "Q": [["2025-01-02", None]]}}))
        c = FakeClient(page=4000)
        rc = go(c)
        out = json.loads((tmp / pp.JSON_PATH.name).read_text()) if (tmp / pp.JSON_PATH.name).exists() else {}
        tr, meta = out.get("trades") or [], out.get("meta") or {}
        ok("the run finishes and removes the earlier note", rc == 0 and bool(out) and not (tmp / pp.FAILED.name).exists())
        asked = {(a, adj): set() for _, a, adj in c.calls}
        for syms, a, adj in c.calls:
            asked[(a, adj)] |= set(syms)
        ok("each name is asked with its own asof, once split-adjusted (conditions) and once with dividends (returns)",
           all(asked.get((a, adj), set()) >= want for a, want in ((None, {"S", "X", "F1"}), ("2019-02-28", {"G"}), ("2019-05-31", {"X"}),
                                                                 ("2024-05-31", {"Q"}), ("-", {"D"})) for adj in ("split", "all"))
           and set(asked) == {(None, "raw")} | {(a, adj) for a in (None, "2019-02-28", "2019-05-31", "2024-05-31", "-") for adj in ("split", "all")}
           and asked[(None, "raw")] == {"SPY"} and meta.get("groups") == 5)
        ok("the refused symbol is named, the rest of its request is served", list(meta.get("refused", {})) == ["R"] and meta.get("no_bars") == ["R"])
        ok("two trades: S on day T, Q on day T2; the id is the key", [(r["date"], r["sym"], r["ticker"]) for r in tr] ==
           [(DAYS[T], "S", "S"), (DAYS[T2], "Q", "Q")])
        if len(tr) == 2:
            s, q = tr
            own = 1.05 / 0.5 - 1                                             # dividend-adjusted: x0.5 at T, x1 at T + 5
            ok("the pick's five sessions are on the dividend-adjusted close, the conditions on the split-adjusted one",
               abs(s["own5"] - own) < 1e-12 and abs(s["dip"] + 0.03) < 1e-12 and abs(s["mom"] - 0.4) < 1e-12)
            # the list on day T: S, F1-F5, D, Q, X@2019, G (X is not yet on a list, R has no bars)
            flat = 1 / 0.5 - 1
            avg = (own + 8 * flat + (60.0 / 50.0 - 1)) / 10                  # G stops at T + 2, still x0.5: 60 over 50
            ok("the same-day mean is over that month's names with a price: 10, a name that stops keeps its last price",
               s["n_list"] == 10 and abs(s["avg5"] - avg) < 1e-12 and abs(s["diff"] - (own - avg)) < 1e-12)
            ok("the earlier holder of a reused ticker has its own bars, today's holder only its own stretch",
               abs(pp_series_close(tmp, c, "X@2019-06-28", DAYS[T]) - 40.0) < 1e-12 and pp_series_close(tmp, c, "X", DAYS[T]) is None
               and abs(pp_series_close(tmp, c, "X", "2022-03-01") - 30.0) < 1e-12 and pp_series_close(tmp, c, "X@2019-06-28", "2022-03-01") is None)
            ok("two ids with one symbol and one asof each keep their own days", pp_both_f5(c) == (50.0, None, None, 50.0)
               and not meta.get("cut_short") and not meta.get("one_side_only"))
            ok("bought a day later", abs(s["late_own5"] - (1.06 / (1.01 * 0.5) - 1)) < 1e-12)
            ok("S: still listed, in the S&P that day through its older ticker", not s["gone"] and not s["ended"] and s["in_sp"] is True)
            ok("Q: no longer listed, stopped inside the five sessions (last price), not in the S&P on that day",
               q["gone"] and q["ended"] and q["in_sp"] is False and abs(q["own5"] - 0.02) < 1e-12)
            ok("how much more the pick fell than the list on the day", abs(s["day_own"] - (97.0 / 98.0 - 1)) < 1e-12
               and abs(s["day_avg"] - (97.0 / 98.0 - 1) / 10) < 1e-12)
        ok("nothing of a price is written", all(k not in r for r in tr for k in ("spot", "close", "price", "left_later", "in_top", "in_universe"))
           and "top100" not in out)
        ok("list places without bars are counted", meta.get("slots", 0) > 0 and 0.05 < meta.get("empty_slots", 0) < 0.12 and meta.get("complete") is False)
        page = (tmp / pp.MD_PATH.name).read_text() if (tmp / pp.MD_PATH.name).exists() else ""
        ok("the page: verdict first, the warning when too many places are empty, the picks counted before the returns",
           page.split("\n")[2].startswith("**先别当判定**") and "**判定：没过。**" in page.split("\n")[2] and page.index("算收益之前数的") < page.index("只描述"))
        ok("check redoes the page from the json", pp.check(tmp / pp.JSON_PATH.name, tmp / pp.MD_PATH.name, out=lambda *a: None) == 0)
        c2 = FakeClient(page=300)
        go(c2)
        ok("many pages give the same trades", json.loads((tmp / pp.JSON_PATH.name).read_text())["trades"] == tr)

    # the line
    def trades(seg1, seg2):
        rows, t = [], 300
        for day, xs in (("2019-01-0", seg1), ("2025-01-0", seg2)):
            for k, x in enumerate(xs):
                t += 7
                rows.append({"date": f"{day}{k % 9 + 1}", "t": t, "diff": x})
        return rows
    good = [0.012, 0.009, 0.011, 0.010, 0.013, 0.008, 0.012, 0.010]
    ok("both segments above the cost and t >= 2.2: passes", pp.line(trades(good, good))["pass"])
    thin = [0.001, 0.0012, 0.0008, 0.0011, 0.0009, 0.001, 0.0013, 0.0007]       # +0.1 points: > 0 before cost, < 0 after
    ln = pp.line(trades(thin, [x + 0.03 for x in good]))
    ok("a segment that is positive only before the 0.2 points does not pass (the cost comes off each segment here)",
       not ln["pass"] and not ln["segments"][0]["pass"] and ln["segments"][1]["pass"] and ln["segments"][0]["stat"]["mean"] > 0)
    ok("no trade in a segment: does not pass", not pp.line(trades([], good))["pass"] and not pp.line([])["pass"])
    noisy = [0.05, -0.04, 0.06, -0.03, 0.04, -0.02, 0.05, -0.03]
    ln = pp.line(trades(noisy, noisy))
    ok("both segments positive but t under 2.2: does not pass", all(s["pass"] for s in ln["segments"]) and not ln["pass_t"] and not ln["pass"])
    xs = [0.01338, -0.00138] * 4
    ln = pp.line(trades(xs, xs))
    ok(f"a t between 2 and 2.2 ({ln['t_min']:.2f}) does not pass: the line is 2.2, not experiment 29's 2", 2.0 <= ln["t_min"] < 2.2 and not ln["pass"])
    rows = trades(good, good)
    net = [r["diff"] - pp.COST for r in rows]
    ok("the t is of (difference - 0.2 points), the smaller of experiment 29's two",
       pp.line(rows)["t_min"] == min(ps.t_indep(net)[0], ps.t_bartlett(net, [r["t"] for r in rows])[0]))

    # the index table as spans
    mem = P.Members([("2017-12-15", frozenset({"A", "B"})), ("2018-06-01", frozenset({"A", "C"})), ("2019-01-02", frozenset({"A", "B", "C"}))])
    sp, first_row = pp.spans_of(mem)
    ok("spans say what the table says, day by day", first_row == "2017-12-15" and all(
        {x for x in "ABC" if pp.in_sp(sp, [x], d)} == set(mem.at(d)) for d in ("2018-01-02", "2018-05-31", "2018-06-01", "2018-12-31", "2019-01-02", "2026-01-01")))

    # the option study's picks
    d = lists_doc()
    for m in d["months"].values():
        m["top"] = [["NVDA", 2.0], ["META", 1.0]]
    d["names"] = {"NVDA": {"symbol": "NVDA"}, "META": {"symbol": "META"}}
    d["pairs_removed"] = [{"removed": "PLTR", "kept": "META", "kept_id": "META"}]
    cov = pp.old_coverage(d, pp.month_lists(d))
    raw = json.loads(ps.OLD.read_text())["rows"]
    ok("the option study's picks: 291 of them, as experiment 29 counted; a pick counts by symbol or by a removed twin's symbol",
       cov["n"] == 291 and sum(v["n"] for v in cov["by_year"].values()) == 291 and 0 < cov["in"] < 291
       and cov["in"] == sum(v["in"] for v in cov["by_year"].values()) and not any(u in ("NVDA", "META", "PLTR") for u, _ in cov["missed_most"])
       and any(r["und"] == "PLTR" for r in raw))

    prove(ok)
    print("selftest:", "通过" if not fails else f"{len(fails)} 条没过")
    return 1 if fails else 0


def pp_both_f5(client: FakeClient) -> tuple:
    doc = lists_doc()
    clock = LT.Clock()
    split, total, _ = pp.fetch(L.Tape(client, clock=clock, sleep=clock.sleep), doc["names"], ["F5", "F5@2019-12-31"], log=lambda *a, **k: None)
    world, _, _ = pp.build_world(DAYS, split, total, pp.Lists(pp.month_lists(doc)))
    old, new = world.series("F5@2019-12-31"), world.series("F5")
    return old.close[IX["2019-12-31"]], old.close[IX["2020-01-02"]], new.close[IX["2019-12-31"]], new.close[IX["2020-01-02"]]


def pp_series_close(tmp: Path, client: FakeClient, i: str, day: str):
    """The split-adjusted close the world holds for id `i` on `day` (None = no bar), fetched again the way run does."""
    doc = lists_doc()
    clock = LT.Clock()
    tape = L.Tape(client, clock=clock, sleep=clock.sleep)
    split, total, _ = pp.fetch(tape, doc["names"], [i], log=lambda *a, **k: None)
    world, _, _ = pp.build_world(DAYS, split, total, pp.Lists(pp.month_lists(doc)))
    sr = world.series(i)
    return None if sr is None else sr.close[IX[day]]
