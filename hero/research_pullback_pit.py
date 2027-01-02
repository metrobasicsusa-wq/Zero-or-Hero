"""Daily experiment 30, phase 2 (the 01-01 evening row and item 49 of notes/experiments.md, written before any of this
was fetched): a strong stock's small pullback, bought as the share and held five sessions, against the equal-weight
mean of the same day's list over the same five sessions, on each month's 100 most traded companies of the time,
the ones that have since left the tape included (research/pit-lists/lists.json, phase 1).

Nothing of the rule is written here. The conditions, the pick, the same-day mean, the five sessions and the two t
values are experiment 29's own functions (hero/research_pullback_shares: scan_day, compute, Book, fwd, t_indep,
t_bartlett, basic), called. This module only hands them another list and other prices, through PitWorld: the few
things those functions read of a world (dates, n, members.at(day), resolve, series) and nothing else.
  list on a day   = the first 100 ids of that month's `top` in lists.json, the id being the key everywhere;
  conditions      = the broker's split-adjusted daily bars (close, intraday high, volume);
  returns         = the broker's bars adjusted for splits and dividends (close);
  each id's bars  = its symbol asked with its `asof`, kept from its `first` to its `last` day only;
  a name whose bars stop inside the five sessions keeps its last price (ps.fwd).
`python3 -m hero.research_pullback_pit selftest` proves the hand-over: experiment 29's own world, turned into bars
of the shape the broker sends and put through build_world, gives experiment 29's 1,273 trades, field for field.

The line (item 49), on unrounded numbers, buying days 2018-01-02..2024-01-31 and 2024-02-01..2026-10-30:
  the mean of (pick's five sessions - the list's) minus 0.2 points is > 0 in each segment, and
  over both together the t of (that difference - 0.2 points) is >= 2.2, t being the smaller of the independent one
  and the Bartlett one (buys 1..5 sessions apart, weight 1 - k / 6).
Both, or it has not passed. Nothing else decides.

No return is computed unless research/pit-lists/approved.json holds {"lists": "<sha256 of lists.json>"} for the
lists.json that is read: the flag is set by hand after the three checks of phase 1. Before any return, and whatever
the flag says, the run counts how many of the option study's 291 picks the lists cover (total and by year).

Described only, never part of the verdict: picks that were in the S&P 500 that day / not; calendar years; without
the best three; picks whose company is no longer listed, and how many of those stopped inside the five sessions;
picks that moved more than 10% either way; buying a day later; what experiment 29 also described (all names that
pass, the 10% version, strong names without the pullback, one count per run of days, the narrower Bartlett
reading); and beside them the size from the literature.

Files: research/2027-01-01-pullback-pit.json (trades and summary numbers; no price of any kind) and .md. A run
that cannot finish (calendar refused, time over, a month without a list) writes ...-pullback-pit-failed.md and no
number.

Run: python -m hero.research_pullback_pit            in research.yml (needs the broker key; study name pullback_pit)
     python3 -m hero.research_pullback_pit check     recompute the page from the json, write nothing
     python3 -m hero.research_pullback_pit hash      print the sha256 of lists.json (what approved.json must hold)
     python3 -m hero.research_pullback_pit spans     container only: write research/pit-lists/sp500-spans.json
     python3 -m hero.research_pullback_pit selftest  made-up broker, and the proof against experiment 29
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from hero import research_pit_lists as L
from hero import research_pit_pool as P
from hero import research_pullback_shares as ps
from hero import robust

DAY, NAME = "2027-01-01", "pullback-pit"
JSON_PATH = L.ROOT / "research" / f"{DAY}-{NAME}.json"
MD_PATH = L.ROOT / "research" / f"{DAY}-{NAME}.md"
FAILED = L.ROOT / "research" / f"{DAY}-{NAME}-failed.md"
APPROVED = L.OUT / "approved.json"
SPANS = L.OUT / "sp500-spans.json"                   # the index table as spans, so "in the S&P that day" can be told in Actions

SEGMENTS = (("2018-01-02", "2024-01-31"), ("2024-02-01", "2026-10-30"))   # buying days; item 49
FIRST, LAST = SEGMENTS[0][0], SEGMENTS[-1][1]
COST = 0.002                                        # round trip; taken off in both halves of the line
T_LINE = 2.2
HOLD = ps.HOLD
BIG = 0.10                                          # "a move beyond 10% either way": the pick's own five sessions
LIT = 0.12                                          # points back for each point a stock fell more than the market (see the page)
MAX_EMPTY = 0.05                                    # more list places than this without bars: the page says so before the verdict
ROWS = ("trades", "all_qualifying", "mom10", "strong", "days")


# ---- the flag ----
def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def gate(lists: Path | None = None, flag: Path | None = None) -> tuple[bool, str]:
    """(True, sha256) when approved.json names exactly this lists.json; (False, why) otherwise."""
    lists, flag = lists or L.LISTS, flag or APPROVED
    if not lists.exists():
        return False, f"没有 {lists.name}：名单还没建出来（先跑 pit_lists）"
    h = digest(lists)
    if not flag.exists():
        return False, (f"没有 {flag.name}：名单还没有人核过、签过。三道核对过了以后，手写 {flag.name}："
                       f'{{"lists": "{h}"}}')
    try:
        want = json.loads(flag.read_text()).get("lists")
    except Exception as e:
        return False, f"{flag.name} 读不了（{type(e).__name__}）"
    if want != h:
        return False, (f"{flag.name} 签的是 {str(want)[:16]}…，现在这份 {lists.name} 是 {h[:16]}…："
                       "名单在签过以后变了，或者签的不是这一份")
    return True, h


# ---- the world experiment 29's functions are given ----
class Lists:
    """members.at(day): the ids of that month's list."""

    def __init__(self, by_month: dict[str, list[str]]):
        self.by = {m: frozenset(v) for m, v in by_month.items()}

    def at(self, day: str) -> frozenset:
        return self.by.get(day[:7], frozenset())


class Days:
    """members.at(day) from a table by day (the proof against experiment 29 uses it)."""

    def __init__(self, by_day: dict[str, frozenset]):
        self.by = by_day

    def at(self, day: str) -> frozenset:
        return self.by.get(day, frozenset())


class PitWorld:
    """What ps.scan_day, ps.compute and ps.Book read of a world, and nothing more. A name is its id; nothing is renamed."""

    def __init__(self, dates: list[str], series: dict[str, P.Series], members):
        self.dates, self.n = list(dates), len(dates)
        self.ix = {d: i for i, d in enumerate(self.dates)}
        self._series, self.members = series, members

    def resolve(self, name: str, day: str) -> str:
        return name

    def series(self, name: str) -> P.Series | None:
        return self._series.get(name)


def build_world(dates: list[str], split: dict[str, list[tuple]], total: dict[str, list[tuple]], members):
    """split: id -> [(day, close, high, volume)], split-adjusted; total: id -> [(day, close)], dividends too.
    Returns (world, book, notes). A day that only one of the two has is left out and counted."""
    n, ix = len(dates), {d: i for i, d in enumerate(dates)}
    series, highs, no_bars, odd = {}, {}, [], {}
    for i in sorted(set(split) | set(total)):
        adj = {r[0]: r[1] for r in total.get(i, [])}
        rows = [(d, c, v, adj[d]) for d, c, h, v in split.get(i, []) if d in adj]
        sr = P.make_series(n, ix, rows) if rows else None
        if sr is None:
            no_bars.append(i)
            continue
        lone = len(split.get(i, [])) + len(adj) - 2 * len(rows)
        if lone:
            odd[i] = lone
        series[i] = sr
        highs[i] = {d: h for d, c, h, v in split[i] if h and h > 0}
    world = PitWorld(dates, series, members)
    return world, ps.Book(world, lambda y: highs.get(y, {})), {"no_bars": no_bars, "one_side_only": odd}


def month_lists(doc: dict) -> dict[str, list[str]]:
    return {m: [i for i, _ in v["top"][:L.SIZE]] for m, v in doc["months"].items()}


# ---- the bars ----
def fetch(tape: L.Tape, names: dict, ids: list[str], log=print) -> tuple[dict, dict, dict]:
    """(split, total, notes), both keyed by id: each id's symbol asked with its own asof, its bars kept from its
    first to its last day. Two ids can share a symbol (with one asof or with two): each gets its own stretch."""
    groups: dict[str | None, dict[str, list[str]]] = {}
    for i in ids:
        groups.setdefault(names[i]["asof"], {}).setdefault(names[i]["symbol"], []).append(i)
    split, total = {}, {}
    notes = {"groups": len(groups), "refused": {}, "stopped": None, "unexpected": []}
    for k, asof in enumerate(sorted(groups, key=lambda a: (a is not None, a or ""))):
        by_sym = groups[asof]
        for out, adjustment, fields in ((split, "split", ("c", "h", "v")), (total, "all", ("c",))):
            def on_bars(sym, rows, out=out, by_sym=by_sym):
                for i in by_sym[sym]:
                    lo, hi = names[i]["first"], names[i]["last"]
                    cut = [r for r in rows if lo <= r[0] <= hi]
                    if cut:
                        out[i] = cut
            res = L.pull(tape, sorted(by_sym), asof, on_bars, adjustment, fields)
            for sym, why in res["refused"].items():
                for i in by_sym[sym]:
                    notes["refused"].setdefault(i, f"{adjustment}：{why}"[:200])
            notes["unexpected"] = sorted(set(notes["unexpected"]) | set(res["unexpected"]))
            if res["stopped"]:
                notes["stopped"] = res["stopped"]
                return split, total, notes
        if k == 0 or (k + 1) % 50 == 0:
            log(f"  asof {asof or '今天'}：{len(by_sym)} 个代码；到这里 {tape.requests} 次请求，{tape.minutes():.1f} 分钟", flush=True)
    return split, total, notes


# ---- before any return: the option study's picks ----
class _Seen:
    """Stands where ps.old_picks expects the index table: it answers "is this pick on the list" and keeps each answer."""

    def __init__(self, covered):
        self.covered, self.rows = covered, {}

    def at(self, day: str):
        return _SeenDay(self, day)


class _SeenDay:
    def __init__(self, seen: _Seen, day: str):
        self.seen, self.day = seen, day

    def __contains__(self, und: str) -> bool:
        ok = bool(self.seen.covered(und, self.day))
        self.seen.rows[self.day] = (und, ok)
        return ok


def old_coverage(doc: dict, lists: dict[str, list[str]]) -> dict | None:
    """How many of the option study's picks (one a day, ps.old_picks' own selection) were on that month's list. Counts
    only. A pick counts when its ticker is a list name's symbol, or was removed as the twin of a list name."""
    if not ps.OLD.exists():
        return None
    ids = {m: set(v) for m, v in lists.items()}
    syms = {m: {doc["names"][i]["symbol"] for i in v if i in doc["names"]} for m, v in lists.items()}
    aka = L.also_known(doc)
    seen = _Seen(lambda und, day: und in syms.get(day[:7], ()) or bool(aka.get(und, set()) & ids.get(day[:7], set())))
    ps.old_picks(seen)
    years: dict[str, dict] = {}
    for day, (und, ok) in sorted(seen.rows.items()):
        y = years.setdefault(day[:4], {"n": 0, "in": 0})
        y["n"], y["in"] = y["n"] + 1, y["in"] + ok
    rows = list(seen.rows.values())
    missed = Counter(und for und, ok in rows if not ok)
    return {"n": len(rows), "in": sum(ok for _, ok in rows), "names": len({u for u, _ in rows}),
            "names_in": len({u for u, ok in rows if ok}), "names_out": len(missed), "by_year": years,
            "missed_most": missed.most_common(12), "first": min(seen.rows, default=None), "last": max(seen.rows, default=None)}


def coverage_line(c: dict | None) -> str:
    if not c:
        return "期权版那些挑中的：没有 research/2026-10-23-pullback.json，数不了。"
    if not c["n"]:
        return "期权版那些挑中的：一笔也没读到，数不了。"
    return (f"期权版那段历史（{c['first']} 到 {c['last']}）一天一只挑了 {c['n']} 次、{c['names']} 只；挑的那天在当月这 100 家里的 "
            f"{c['in']} 次（{c['in'] / c['n']:.0%}，{c['names_in']} 只），不在的 {c['n'] - c['in']} 次（{c['names_out']} 只）。逐年："
            + "；".join(f"{y} {v['in']} / {v['n']}" for y, v in c["by_year"].items()) + "。")


# ---- in the S&P that day ----
def spans_of(mem: P.Members, first: str = FIRST) -> tuple[dict[str, list], str]:
    """({ticker: [[the row it is in from, the first row it is gone from or None]]}, the first row used): the table from
    the last row on or before `first`."""
    i0 = max(i for i, d in enumerate(mem.days) if d <= first)
    spans: dict[str, list] = {}
    since: dict[str, str] = {}
    for d, s in zip(mem.days[i0:], mem.sets[i0:]):
        for x in sorted(set(since) - s):
            spans.setdefault(x, []).append([since.pop(x), d])
        for x in s - set(since):
            since[x] = d
    for x, a in since.items():
        spans.setdefault(x, []).append([a, None])
    return spans, mem.days[i0]


def write_spans() -> int:
    """Container only (the table is not in the repository): every ticker's spans in the index since the row before FIRST."""
    mem = P.read_members(P.MEMBERS_CSV)
    spans, first_row = spans_of(mem)
    src = json.loads(L.SP_FILE.read_text()).get("source") if L.SP_FILE.exists() else None
    doc = {"what": "标普 500 历年成分表里每个代码在指数里的起止：[进去那一行的日期, 不在了的那一行的日期]，还在的后一个是 null",
           "source": src, "first_row": first_row, "last_row": mem.days[-1], "spans": dict(sorted(spans.items()))}
    SPANS.write_text(json.dumps(doc, ensure_ascii=False) + "\n")
    print(f"wrote {SPANS.name}: {len(spans)} 个代码，{first_row} 到 {mem.days[-1]}")
    return 0


def in_sp(spans: dict, symbols, day: str) -> bool:
    return any(a <= day and (b is None or day < b) for s in symbols for a, b in spans.get(s, ()))


# ---- what the page needs beside experiment 29's rows ----
def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs)


def enrich(rows: dict, world: PitWorld, book: ps.Book, doc: dict, spans: dict | None) -> dict:
    """Adds to each trade what is only described, and drops what has no meaning on this list (and the one price)."""
    names = doc["names"]
    aka: dict[str, set] = {}
    for p in doc.get("pairs_removed") or []:
        if p.get("kept_id") in names and p.get("removed") != names[p["kept_id"]]["symbol"]:
            aka.setdefault(p["kept_id"], set()).add(p["removed"])
    for r in rows["trades"]:
        y, t = r["sym"], r["t"]
        info, sr = names[y], world.series(y)

        def today(z):
            cl, k = book.get(z)[0], world.series(z).cnt[t]
            return cl[k] / cl[k - 1] - 1

        r["ticker"] = info["symbol"]
        r["day_own"] = today(y)
        r["day_avg"] = mean(today(z) for z in ps.scan_day(world, book, t)["cands"])
        r["gone"], r["stretch"], r["ended"] = not info.get("listed"), bool(info.get("stretch")), sr.last < t + HOLD
        r["in_sp"] = in_sp(spans, {info["symbol"]} | aka.get(y, set()), r["date"]) if spans else None
        for k in ("spot", "left_later", "in_universe", "in_top"):
            r.pop(k, None)
    for d in rows["days"]:
        d.pop("n_qual_uni", None)
    return {k: rows[k] for k in ROWS}


def line(trades: list[dict]) -> dict:
    """The verdict, and only it."""
    segs = []
    for lo, hi in SEGMENTS:
        b = ps.basic([r["diff"] for r in trades if lo <= r["date"] <= hi])
        net = b["mean"] - COST if b else None
        segs.append({"from": lo, "to": hi, "stat": b, "net": net, "pass": net is not None and net > 0})
    both = [r for r in trades if FIRST <= r["date"] <= LAST]
    net, ts = [r["diff"] - COST for r in both], [r["t"] for r in both]
    out = {"segments": segs, "n": len(net), "net_mean": mean(net) if net else None, "t_indep": None, "t_bartlett": None,
           "t_bartlett_k4": None, "se_indep": None, "se_bartlett": None, "se_bartlett_k4": None, "t_min": None, "se": None}
    if len(net) >= 3 and max(net) > min(net):
        out["t_indep"], out["se_indep"] = ps.t_indep(net)
        out["t_bartlett"], out["se_bartlett"] = ps.t_bartlett(net, ts)
        out["t_bartlett_k4"], out["se_bartlett_k4"] = ps.t_bartlett(net, ts, lags=HOLD - 1, span=HOLD)
        out["t_min"], out["se"] = min(out["t_indep"], out["t_bartlett"]), max(out["se_indep"], out["se_bartlett"])
    out["pass_t"] = out["t_min"] is not None and out["t_min"] >= T_LINE
    out["pass"] = all(s["pass"] for s in segs) and out["pass_t"]
    return out


def stats(rows: dict) -> dict:
    """Every number on the page that comes from the rows (so `check` can redo it from the json)."""
    tr, days = rows["trades"], rows["days"]
    ln = line(tr)
    diffs = [r["diff"] for r in tr]
    years: dict[str, list] = {}
    for r in tr:
        years.setdefault(r["date"][:4], []).append(r)
    known = [r for r in tr if r.get("in_sp") is not None]
    sp = {"unknown": len(tr) - len(known)}
    for name, lo, hi in (("all", FIRST, LAST),) + tuple((f"seg{k + 1}", a, b) for k, (a, b) in enumerate(SEGMENTS)):
        part = [r for r in known if lo <= r["date"] <= hi]
        sp[name] = {"in": ps.basic([r["diff"] for r in part if r["in_sp"]]), "out": ps.basic([r["diff"] for r in part if not r["in_sp"]]),
                    "in_own": ps.basic([r["own5"] for r in part if r["in_sp"]]), "out_own": ps.basic([r["own5"] for r in part if not r["in_sp"]])}
    gone = [r for r in tr if r["gone"]]
    firsts = [r["diff"] for i, r in enumerate(tr) if not (i and tr[i - 1]["sym"] == r["sym"] and r["t"] - tr[i - 1]["t"] == 1)]
    allq, strong = rows["all_qualifying"], rows["strong"]
    months: dict[str, list] = {}
    for d in days:
        months.setdefault(d["date"][:7], []).append(d["n_list"])
    by_month = {m: mean(v) for m, v in months.items()}
    low = min(days, key=lambda d: (d["n_list"], d["date"])) if days else None
    se = ln["se"]
    gap = [r["day_own"] - r["day_avg"] for r in tr]
    return {
        "line": ln, "all": ps.basic(diffs), "own5": ps.basic([r["own5"] for r in tr]), "avg5": ps.basic([r["avg5"] for r in tr]),
        "years": {y: {"n": len(rs), "diff": mean(r["diff"] for r in rs), "own5": mean(r["own5"] for r in rs),
                      "avg5": mean(r["avg5"] for r in rs), "win": sum(r["diff"] > 0 for r in rs) / len(rs)}
                  for y, rs in sorted(years.items())},
        "best3": [{"date": r["date"], "ticker": r["ticker"], "diff": r["diff"]} for r in sorted(tr, key=lambda r: -r["diff"])[:3]],
        "sp": sp,
        "gone": {"n": len(gone), "names": len({r["sym"] for r in gone}), "all_names": len({r["sym"] for r in tr}),
                 "stretch": sum(r["stretch"] for r in gone), "ended": sum(r["ended"] for r in gone),
                 "ended_all": sum(r["ended"] for r in tr), "gone": ps.basic([r["diff"] for r in gone]),
                 "stay": ps.basic([r["diff"] for r in tr if not r["gone"]])},
        "big": {"up": sum(r["own5"] > BIG for r in tr), "down": sum(r["own5"] < -BIG for r in tr), "n": len(tr)},
        "late": ps.basic([r["late_diff"] for r in tr]),
        "lit": {"day_gap": mean(gap) if gap else None, "day_own": mean(r["day_own"] for r in tr) if tr else None,
                "implied": -LIT * mean(gap) if gap else None},
        "all_qualifying": {"by_day": ps.basic([r["diff"] for r in allq]), "events": sum(r["n"] for r in allq),
                           "by_event": sum(r["n"] * r["diff"] for r in allq) / max(1, sum(r["n"] for r in allq))},
        "mom10": ps.basic([r["diff"] for r in rows["mom10"]]),
        "strong": {"by_day": ps.basic([r["diff"] for r in strong]), "events": sum(r["n"] for r in strong),
                   "by_event": sum(r["n"] * r["diff"] for r in strong) / max(1, sum(r["n"] for r in strong)),
                   "rest_by_day": ps.basic([r["diff_rest"] for r in strong if r["diff_rest"] is not None]),
                   "rest_events": sum(r["n_rest"] for r in strong)},
        "firsts": ps.basic(firsts),
        "power": None if not se else {"gross_for_half": T_LINE * se + COST, "gross_for_80": (T_LINE + 0.8416) * se + COST,
                                      "power_1pt": ps.phi((0.01 - COST) / se - T_LINE), "power_half_pt": ps.phi((0.005 - COST) / se - T_LINE)},
        "list": {"days": len(days), "days_with_pick": len(tr), "events": sum(d["n_qual"] for d in days),
                 "mean_list": mean(d["n_list"] for d in days) if days else None,
                 "days_short": sum(d["n_list"] < L.SIZE for d in days), "days_under_90": sum(d["n_list"] < 90 for d in days),
                 "lowest": {"date": low["date"], "n_list": low["n_list"]} if low else None,
                 "lowest_month": min(by_month.items(), key=lambda x: (x[1], x[0])) if by_month else None,
                 "no_price": sum(d["no_price"] for d in days) / max(1, sum(d["n_mem"] for d in days)),
                 "short": sum(d["short"] for d in days) / max(1, sum(d["n_mem"] for d in days))},
    }


# ---- the page ----
pt = ps.pt


def cell(b: dict | None) -> str:
    return "—" if not b else f"{pt(b['mean'])}（{b['se'] * 100:.2f}，{b['n']}）" if b.get("se") else f"{pt(b['mean'])}（{b['n']} 笔）"


def headline(st: dict, meta: dict) -> str:
    ln = st["line"]
    a, b = ln["segments"]
    if not ln["n"]:
        return "**判定：没过。**一笔成交都没有。"
    fails = []
    for s in (a, b):
        if not s["pass"]:
            fails.append(f"{s['from']} 到 {s['to']} 那一段" + ("一笔也没有" if not s["stat"] else f"扣 0.2 个点以后 {pt(s['net'])} 个点，不 > 0"))
    if not ln["pass_t"]:
        fails.append("合起来算不出 t" if ln["t_min"] is None else f"合起来扣 0.2 个点以后 t = {ln['t_min']:.2f}，不到 {T_LINE}")
    verdict = "**判定：过。**两条都过。" if ln["pass"] else "**判定：没过。**没过的：" + "；".join(fails) + "。"
    seg = "；".join(f"{s['from']} 到 {s['to']} {s['stat']['n']} 笔，平均 {pt(s['stat']['mean'])} 个点，扣成本 {pt(s['net'])}"
                   for s in (a, b) if s["stat"])
    t = ("" if ln["t_min"] is None else
         f"；t 当作互不相干算是 {ln['t_indep']:.2f}（标准误 {ln['se_indep'] * 100:.2f} 个点），把买入日相隔 5 个交易日以内的算成相关是 "
         f"{ln['t_bartlett']:.2f}（标准误 {ln['se_bartlett'] * 100:.2f}），取小的 **{ln['t_min']:.2f}**，线是 {T_LINE}")
    warn = ("" if meta.get("complete", True) else
            f"**先别当判定**：名单上 {meta['empty_slots']:.1%} 的位置没有取到价（超过 {MAX_EMPTY:.0%}），下面的数是缺了这些算出来的。")
    return (f"{warn}{verdict}每笔 = 挑中那只的 5 天 − 同一天名单平均的 5 天，来回成本按 0.2 个点。两段：{seg}。"
            f"合起来 {ln['n']} 笔，平均 {pt(st['all']['mean'])} 个点，扣成本 {pt(ln['net_mean'])}{t}。")


def report(meta: dict, st: dict, rob: str) -> str:
    ln, ls, g, c = st["line"], st["list"], st["gone"], meta.get("coverage")
    o = ["# 强势股小回调买正股拿五天，放到全市场当时成交额最大的 100 家上（1-01 晚，每日实验 30）\n"]
    o.append(headline(st, meta) + "\n")
    if not ln["n"]:
        o.append("没有成交可写。名单和取数的情况见下面「缺什么」。\n")
    o.append("**去向（事先写的）**：过 → `docs/hero-plan.md` 第十四节「长历史」那一条算过了，另开一本正股演算账本和期权版并排，"
             "真单还要等演算满 20 笔；不过 → 这条规则不再排实验，真单不恢复，演算账本只当记录。"
             f"**按线是「{'过' if ln['pass'] else '不过'}」那一边。**这一页只研究：不下单、不改配置、不改交易代码。\n")
    if ls["days"]:
        o.append(f"查的是什么：每个月第一个交易日，照上线的规则从全市场挑出之前 63 个交易日成交额最大的 100 家（后来退市、被买走的也在里面；"
                 f"名单在 `research/pit-lists/`，{str(meta['lists']['generated'])[:10]} 建的）。每个交易日收盘，在当月这 100 家里"
                 f"（要有当天的收盘价、之前至少 51 根日线，平均 {ls['mean_list']:.1f} 家）照 `Pullback` 的条件一字不改地找："
                 "昨收比往前第 20 个交易日高 20% 以上、今天收在 50 日均线上方、比前 20 个交易日的盘中最高低 3% 到 10%、今天收盘低于昨收；"
                 "够格的取低得最多的一只，收盘买、第 5 个交易日收盘卖，减去同一天这份名单等权拿同样 5 天。"
                 f"{ls['days']} 个交易日里 {ls['days_with_pick']} 天有够格的（{ls['days_with_pick'] / ls['days']:.0%}），够格的共 {ls['events']} 次。"
                 "条件用券商的拆股调整价，收益用连分红一起调整的价。挑股票、算平均、算 t 的程序就是实验 29 那一份，没有另写。\n")
    p = st["power"]
    if p:
        o.append(f"**这个样本分辨得出多大的差**：标准误 {ln['se'] * 100:.2f} 个点（两种里大的那个）。要 t 到 {T_LINE}，扣成本前每笔得多 "
                 f"{pt(p['gross_for_half'])} 个点才有一半机会过，多 {pt(p['gross_for_80'])} 个点才有八成机会；真的每笔多 1 个点，"
                 f"过 t 这一条的机会是 {p['power_1pt']:.0%}，多 0.5 个点是 {p['power_half_pt']:.0%}。\n")

    o.append("## 算收益之前数的：期权版挑的那些，新名单盖住几次\n")
    o.append(coverage_line(c) + ("" if not c or not c.get("missed_most") else
             "盖不住的里面次数最多的：" + "、".join(f"{u} {k} 次" for u, k in c["missed_most"]) + "。") +
             "只数次数，没有看这些的收益。盖不住的那些，就是 2026 年 10 月回头按成交额挑进去、当时并不在前 100 的。\n")

    if ln["n"]:
        a = st["all"]
        o.append("## 只描述，不当线\n")
        o.append(f"- **两条腿**：挑中那只自己的 5 天平均 {pt(st['own5']['mean'])} 个点（中位数 {pt(st['own5']['median'])}，赚的占 "
                 f"{st['own5']['win']:.0%}）；同一天名单平均的 5 天 {pt(st['avg5']['mean'])} 个点。差的中位数 {pt(a['median'])}，差为正的占 {a['win']:.0%}。")
        o.append(f"- **去掉最好 3 笔**：平均差 {pt(a['trim3'])} 个点（最好的 3 笔："
                 + "、".join(f"{r['date']} {r['ticker']} {pt(r['diff'])}" for r in st["best3"]) + "）。")
        sp = st["sp"]
        if sp["unknown"] == ln["n"]:
            o.append("- **当天在不在标普里**：这次没有成分表（`research/pit-lists/sp500-spans.json` 不在），没分。")
        else:
            o.append("- **挑中的那只当天在不在标普 500 里**（每格 = 平均差（标准误，笔数），个点；括号后面是它自己的 5 天）：\n\n"
                     "  | 时段 | 在标普里 | 不在 |\n  |---|---|---|\n" +
                     "\n".join(f"  | {lab} | {cell(sp[k]['in'])}，自己 {pt(sp[k]['in_own']['mean']) if sp[k]['in_own'] else '—'} | "
                               f"{cell(sp[k]['out'])}，自己 {pt(sp[k]['out_own']['mean']) if sp[k]['out_own'] else '—'} |"
                               for k, lab in (("seg1", f"{SEGMENTS[0][0]} 到 {SEGMENTS[0][1]}"), ("seg2", f"{SEGMENTS[1][0]} 到 {SEGMENTS[1][1]}"),
                                              ("all", "合起来"))) + "\n")
        o.append(f"- **后来不在交易所的**：挑中的 {ln['n']} 笔里 {g['n']} 笔（{g['n'] / ln['n']:.0%}）、{g['all_names']} 只里 {g['names']} 只，"
                 f"现在已经不在券商的在册名单上（其中 {g['stretch']} 笔是中间停过 40 个交易日以上被切开的一段，不一定是退市）。"
                 + (f"这些 {ps.b_line(g['gone'])}；还在的 {ps.b_line(g['stay'])}。" if g["n"] else "")
                 + f"拿着的 5 天里就没了价的有 {g['ended_all']} 笔，按最后一个价算。")
        bg = st["big"]
        o.append(f"- **5 天涨跌超过 10% 的**（挑中那只自己）：涨超过 10% 的 {bg['up']} 笔（{bg['up'] / bg['n']:.0%}），"
                 f"跌超过 10% 的 {bg['down']} 笔（{bg['down'] / bg['n']:.0%}）。")
        o.append(f"- **晚一天买**（第二天收盘买、再拿 5 个交易日，对同一份名单同样 5 天的平均）：{ps.b_line(st['late'])}。")
        lt = st["lit"]
        o.append(f"- **文献里的大小，放在旁边**：美国市值最大的 100 家、1972–2014 年，一只股票当天比大盘多跌 1%，之后几周平均弹回约 {LIT} 个点，"
                 "而且越来越弱，到 2013 年差不多没了（Collin-Dufresne、Daniel 2014 的初稿，没扣成本；`notes/reading.md` 1-01 晚）。"
                 f"这里挑中的那只当天平均 {pt(lt['day_own'])} 个点，比名单平均多跌 {-lt['day_gap'] * 100:.2f} 个点；照那把尺子只该弹回 "
                 f"{lt['implied'] * 100:.2f} 个点左右。这里量到的是 {pt(a['mean'])}（扣成本前）。5 天多零点几个点才像是真的，两三个点多半是名单带来的。")
        q, s = st["all_qualifying"], st["strong"]
        o.append(f"- **实验 29 也报过的几样**：所有够格的（不只最深那只）{q['events']} 次，按次平均 {pt(q['by_event'])}、按天 "
                 f"{pt(q['by_day']['mean']) if q['by_day'] else '—'} 个点；20 天涨 10% 的版本 {ps.b_line(st['mom10'])}；"
                 f"同一天够强、不要求回调也不要求收阴的 {s['events']} 次，按次 {pt(s['by_event'])}、按天 "
                 f"{pt(s['by_day']['mean']) if s['by_day'] else '—'} 个点，其中去掉够格回调的以后按天 "
                 f"{pt(s['rest_by_day']['mean']) if s['rest_by_day'] else '—'} 个点；同一只连着几天被挑只算第一天 {ps.b_line(st['firsts'])}；"
                 + ("" if ln["t_bartlett_k4"] is None else f"另一种 Bartlett 读法（只算相隔 1–4 天的，权 1 − k/5）t = {ln['t_bartlett_k4']:.2f}。") + "\n")
        o.append("### 逐年（按买入日）\n")
        o.append("| 年 | 笔数 | 平均差（个点） | 挑中那只的 5 天 | 同一天平均的 5 天 | 差为正的比例 |\n|---|---|---|---|---|---|")
        for y, v in st["years"].items():
            o.append(f"| {y} | {v['n']} | {pt(v['diff'])} | {pt(v['own5'])} | {pt(v['avg5'])} | {v['win']:.0%} |")
        o.append("")
        o.append(rob)
        o.append("上表是 `hero/robust.py` 的固定格式（每 $1 的收益，取整到 1%，所以零点几个点的差都显示成 0%）；「提醒」一栏照抄。"
                 "「多付成本后」是它固定的每边 5%（期权的口径），对正股没有意义，这里正股来回按 0.2 个点算。\n")

    o.append("## 缺什么\n")
    ref, nb = meta.get("refused") or {}, meta.get("no_bars") or []
    o.append(f"- 名单上一共出现过 {meta['ids']} 个名字，分 {meta['groups']} 种问法去取（今天的、某一天的、不对代码的原始行情），"
             f"{meta['requests']} 次请求、{meta['minutes']} 分钟。券商拒绝的 {len(ref)} 个" + (f"（{'、'.join(sorted(ref)[:30])}{'……' if len(ref) > 30 else ''}）" if ref else "")
             + f"；没有可用日线的 {len(nb)} 个" + (f"（{'、'.join(nb[:30])}{'……' if len(nb) > 30 else ''}）" if nb else "")
             + f"。这些名字占了名单 {meta['slots']} 个「名字 × 月」位置里的 {meta['empty_slots']:.2%}；它们进不了「够格」，也进不了同一天的平均。")
    odd = meta.get("one_side_only") or {}
    if odd:
        o.append(f"- 两种调整价的日子对不齐的：{len(odd)} 个名字、一共 {sum(odd.values())} 天，只有一边有的那些天没用。")
    cs = meta.get("cut_short") or {}
    if cs:
        o.append(f"- 这次取回来的日线，起止和建名单时看到的不一样的：{len(cs)} 个名字（{'、'.join(sorted(cs)[:30])}{'……' if len(cs) > 30 else ''}）。"
                 "少掉的那些天它们没有价；多半是带日期去问的时候，调整过的价和没调整的价给的范围不同。")
    if meta.get("unexpected"):
        o.append(f"- 券商回的数据里有没问过的代码：{'、'.join(meta['unexpected'][:20])}（没用）。")
    if ls["days"]:
        o.append(f"- 每天真正排得上的（有当天的价、之前至少 51 根日线）平均 {ls['mean_list']:.1f} 家；不满 100 家的有 {ls['days_short']} 天"
                 f"（{ls['days_short'] / ls['days']:.0%}），不到 90 家的 {ls['days_under_90']} 天；最少的一天是 {ls['lowest']['date']}（{ls['lowest']['n_list']} 家），"
                 f"最少的月是 {ls['lowest_month'][0]}（平均 {ls['lowest_month'][1]:.1f} 家）。名单位置里当天没有价的占 {ls['no_price']:.2%}"
                 f"（月中退市、停牌、或没取到），有价但不够 51 根的占 {ls['short']:.2%}。月初进了名单、月中没了的，从没价那天起就不在当天的名单里。")
    sm = meta.get("short_months") or {}
    o.append("- 每个月的名单都排满了 100 家。" if not sm else
             "- 名单本身不满 100 家的月份：" + "、".join(f"{m}（{k}）" for m, k in sorted(sm.items())) + "。")
    lp = meta["lists"].get("problems") or []
    o.append("- 建名单那一步自己标的问题：" + ("没有。" if not lp else "；".join(lp) + "。")
             + ("" if meta["lists"].get("usable") else "名单那一页自己标着「不能用」，是人工核过以后签了才算的。"))
    o.append(f"- 名单是核过以后手签的（`research/pit-lists/approved.json`，签的是 `lists.json` 的 sha256 {meta['lists']['sha256'][:16]}…）。\n")

    o.append("## 不足\n")
    o.append("- 这批股票是哪天定的：每个月的名单只用到那个月第一个交易日之前的数据；日线是这次跑的时候（"
             f"{meta['generated'][:10]}）向券商取的，拆股和分红按券商那天的口径调。条件里全是同一只股票自己的比值，不受拆股调整影响。")
    o.append("- 已经退市、改名的，是带着一个当时的日期去问券商的（那个日期谁在用这个代码，就给谁的日线）。这种问法只有文档，"
             "在这次之前没有拿真数据核过；核的办法是名单那一步的三道核对。")
    o.append("- 五天里退市或停牌的按最后一个价不动算：被现金买走的差不多就是这个价，倒掉的会比这个价差，这一头是偏好看的。")
    o.append("- 买卖都按收盘价成交；上线的规则 15:50 左右看价，这里用收盘价当「现价」。成本只按来回 0.2 个点扣，没有另算冲击。"
             "分红日当天「低于昨收」可能只是除息，上线的规则也一样。")
    o.append("- 「当天在不在标普里」是拿代码去对成分表（加上名单那一步认出来的旧代码），代码被别家重用过的会对错，只当描述。"
             f"成分表到 {(meta.get('spans') or {}).get('last_row') or '—'} 为止，之后照最后一行。")
    o.append("- 每天一笔、拿 5 天，相邻的笔持有期重叠，同一只还会连着被挑；t 已经取两种里小的。")
    o.append("- 同一条规则这是第二次问（上一次是实验 29，标普成分股上没过），所以线是 2.2 不是 2。2024-02 以后，回头挑的那 101 只和"
             "标普成分股上的数事先都看过；标普以外、2024 年以前的一个都没看过。\n")
    o.append(f"怎么重算：`python -m hero.research_pullback_pit`（在 `research.yml` 上，要券商的钥匙；先要有签过的名单）、"
             f"`python3 -m hero.research_pullback_pit check`（从 .json 的逐笔重算这一页）、`selftest`（造的数据，加上和实验 29 逐笔对）。"
             f"逐笔在 `research/{DAY}-{NAME}.json` 的 `trades`，里面没有价格。\n")
    return "\n".join(o)


def robust_table(rows: dict) -> str:
    tr = rows["trades"]
    return robust.table({"挑中那只 − 同一天这 100 家平均": robust.summary([(r["date"], r["diff"]) for r in tr], end=LAST),
                         "只看挑中那只自己的 5 天": robust.summary([(r["date"], r["own5"]) for r in tr], end=LAST)})


def fail(why: str, cov: dict | None, out: Path | None = None) -> int:
    """No number: what stopped the run, committed so it can be read."""
    (out or FAILED).write_text("# 实验 30 第二步没有算成（强势股小回调，全市场当时成交额最大的 100 家）\n\n"
                               f"{datetime.now(L.ET).isoformat(timespec='minutes')}：{why}\n\n一个收益数都没有算。{coverage_line(cov)}\n")
    print("没有算成：", why)
    return 0                                            # 0 so that the note is committed


# ---- the run ----
def run(client=None, lists_path: Path | None = None, flag: Path | None = None, folder: Path | None = None,
        tape: L.Tape | None = None, spans_path: Path | None = None, log=print) -> int:
    lists_path = lists_path or L.LISTS
    json_path, md_path, failed = ((folder / p.name) if folder else p for p in (JSON_PATH, MD_PATH, FAILED))
    ok, word = gate(lists_path, flag)
    cov = None
    if lists_path.exists():
        doc = json.loads(lists_path.read_text())
        lists = month_lists(doc) if doc.get("months") else {}
        try:
            cov = old_coverage(doc, lists)
        except Exception as e:                           # a count beside the study, never a reason to lose the run
            log(f"期权版那些挑中的没数成：{type(e).__name__}: {str(e)[:120]}")
        log(coverage_line(cov))
    if not ok:
        log("不算收益：" + word)
        return 2
    need = sorted({f"{y}-{m:02d}" for y in range(int(FIRST[:4]), int(LAST[:4]) + 1) for m in range(1, 13)
                   if FIRST[:7] <= f"{y}-{m:02d}" <= LAST[:7]})
    lacking = [m for m in need if not lists.get(m)]
    if lacking:
        return fail(f"名单缺 {len(lacking)} 个月（最早 {lacking[0]}）", cov, failed)
    ids = sorted({i for m in need for i in lists[m]})
    unknown = [i for i in ids if i not in doc["names"]]
    if unknown:
        return fail(f"名单上有 {len(unknown)} 个名字没有登记怎么取（{'、'.join(unknown[:10])}）", cov, failed)
    if client is None:
        from hero.alpaca import Alpaca
        client = Alpaca()
    tape = tape or L.Tape(client)
    tape.log = log
    try:
        dates = [r[0] for r in tape.bars(["SPY"], None, "raw", ("c",)).get("SPY", [])]
    except (L.Refused, L.Down) as e:
        return fail(f"交易日历（SPY 的日线）没取到：{e}", cov, failed)
    lo = next((i for i, d in enumerate(dates) if d >= FIRST), None)
    hi = max((i for i, d in enumerate(dates) if d <= LAST), default=None)
    if lo is None or hi is None or dates != sorted(set(dates)) or hi + 1 + HOLD > len(dates) - 1 or lo < 60:
        return fail(f"交易日历不对：{len(dates)} 天，{dates[:1]} 到 {dates[-1:]}", cov, failed)
    log(f"名单上出现过 {len(ids)} 个名字；日历 {dates[0]} 到 {dates[-1]}，{len(dates)} 天", flush=True)
    split, total, notes = fetch(tape, doc["names"], ids, log)
    if notes["stopped"]:
        return fail(f"取日线半路停了：{notes['stopped']}（{tape.requests} 次请求，{tape.minutes():.0f} 分钟）", cov, failed)
    world, book, wn = build_world(dates, split, total, Lists(lists))
    # the stretch phase 1 saw (raw bars, the same question) against what came back now: days only
    cut_short = {i: [split[i][0][0], split[i][-1][0]] for i in ids if i in split
                 and (split[i][0][0], split[i][-1][0]) != (max(doc["names"][i]["first"], dates[0]), doc["names"][i]["last"])}
    slots = Counter(i for m in need for i in lists[m])
    empty = sum(k for i, k in slots.items() if world.series(i) is None)
    spans_path = spans_path or SPANS
    spans_doc = json.loads(spans_path.read_text()) if spans_path.exists() else None
    rows = ps.compute(world, book, lo, hi)
    rows = enrich(rows, world, book, doc, spans_doc["spans"] if spans_doc else None)
    meta = {"generated": datetime.now(L.ET).isoformat(timespec="minutes"),
            "lists": {"generated": doc.get("generated"), "sha256": word, "usable": bool(doc.get("usable")), "problems": doc.get("problems") or []},
            "calendar": [dates[0], dates[-1], len(dates)], "first": dates[lo], "last": dates[hi], "ids": len(ids), "groups": notes["groups"],
            "requests": tape.requests, "minutes": round(tape.minutes(), 1), "refused": notes["refused"], "unexpected": notes["unexpected"],
            "no_bars": sorted(i for i in ids if world.series(i) is None), "one_side_only": wn["one_side_only"], "cut_short": cut_short,
            "slots": sum(slots.values()), "empty_slots": empty / sum(slots.values()), "complete": empty / sum(slots.values()) <= MAX_EMPTY,
            "short_months": {m: len(lists[m]) for m in need if len(lists[m]) < L.SIZE}, "coverage": cov,
            "spans": {k: spans_doc.get(k) for k in ("first_row", "last_row", "source")} if spans_doc else None,
            "rule": {"mom": ps.MOM, "low": ps.LOW, "high": ps.HIGH, "min_bars": ps.MIN_BARS, "hold": HOLD, "cost": COST, "lags": ps.LAGS,
                     "t_line": T_LINE, "segments": [list(s) for s in SEGMENTS]}}
    st = stats(rows)
    json_path.write_text(json.dumps({"meta": meta, "stats": st, **rows}, ensure_ascii=False, indent=0) + "\n")
    md_path.write_text(report(meta, st, robust_table(rows)))
    if failed.exists():
        failed.unlink()
    log(headline(st, meta))
    log(f"wrote {json_path.name}, {md_path.name}；{tape.requests} 次请求，{tape.minutes():.1f} 分钟；拒绝 {len(notes['refused'])}，"
        f"没有日线 {len(meta['no_bars'])}，空位 {meta['empty_slots']:.2%}")
    return 0


def check(json_path: Path | None = None, md_path: Path | None = None, out=print) -> int:
    json_path, md_path = json_path or JSON_PATH, md_path or MD_PATH
    if not json_path.exists():
        out(f"没有 {json_path.name}：还没跑过")
        return 1
    doc = json.loads(json_path.read_text())
    rows = {k: doc[k] for k in ROWS}
    st = stats(rows)
    bad = ps.same(json.loads(json.dumps(st)), doc["stats"])
    for r in rows["trades"]:
        if not math.isclose(r["own5"] - r["avg5"], r["diff"], abs_tol=1e-15):
            bad.append(f"{r['date']}: diff is not own5 - avg5")
        if not FIRST <= r["date"] <= LAST:
            bad.append(f"{r['date']}: outside the two segments")
    if len({r["date"] for r in rows["trades"]}) != len(rows["trades"]):
        bad.append("two trades on one day")
    if report(doc["meta"], st, robust_table(rows)) != md_path.read_text():
        bad.append("the page is not what the json's rows give")
    for b in bad[:20]:
        out("不一致：" + b)
    out(headline(st, doc["meta"]))
    out("check：" + ("通过" if not bad else f"{len(bad)} 处不一致"))
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "selftest" in args or "--selftest" in args:
        from hero import research_pullback_pit_test as T
        return T.selftest()
    if "check" in args or "--check" in args:
        return check()
    if "hash" in args:
        ok, word = gate()
        print(digest(L.LISTS) if L.LISTS.exists() else f"没有 {L.LISTS.name}")
        print("approved.json：" + ("签的就是这一份" if ok else word))
        return 0
    if "spans" in args:
        return write_spans()
    return run()


if __name__ == "__main__":
    sys.exit(main())
