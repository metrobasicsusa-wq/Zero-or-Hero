"""Daily experiment 24 (12-27, item 38 of notes/experiments.md; the lines were pushed there before any price was fetched):
the two rules with the best histories -- a strong stock's small pullback (`pullback`) and the day after a big earnings
gap (`pead`) -- hardly traded in two months live because of two gates: one contract dearer than the ledger's cash is
passed over, and a spread wider than 10% of the mid is passed over. Should the gates be widened (one contract up to 2%
of the account's equity; a 20% spread, i.e. 10% a side)?

The lines, judged apart for pullback at the money, pullback 3% out and pead (costs of 10% a side):
  1  the history, picked with the widened money: mean > 0, and still > 0 without the best three trades
  2  the two months since the studies ended, picked the same way: mean > 0 over at least 8 finished trades
  3  today's gates (one contract <= the ledger's cash, 5% a side) on the history: mean <= 0, or <= 0 without the best
     three -> that ledger's real orders go to paper only
  both -> widen from 12-28; 1 without 2 -> the real gates stay, a paper ledger records the widened gates until it has
  20 trades; 1 fails -> nothing moves. When the gates are widened line 3 has nothing left to say.

Fixed before computing (the record row of 12-27, 21:59):
  money     equity $46,126.77, 2% = $922.54. One contract costs price x 1.05 x 100 (the history's `cost` x 100; the day's
            close for the new pullback rows, the 10:00 price for pead); affordable = that <= the gate. Five gates: none,
            $500, $1,000, 2%, 3%.
  pullback  history: the live cell of research/2026-10-23-pullback.json (20%+ over the 20 sessions before, a down day,
            expiry 8 to 12 calendar days away), one a day -- the deepest pullback among the affordable -- on the stored
            `trail2` (2x, then a 40% giveback; else the 5th session or the expiry). New: as the live rule, every day from
            the deepest up, the first name not held, with a close for that contract, affordable. Held = bought and not
            yet sold by the 10%-a-side exit; the day it is sold it is free again; a trade not finished by the end of the
            data stays held and is counted apart.
  pead      history: the 34 calls after a gap of 10%+, one a day (the largest gap among the affordable), the stored
            result is at 10% a side and research_ledger_fillcost.move re-states it at 5%. New: the studied names with a
            gap of 10%+ and a 10:00 price, out on the third traded close unless the trail sold first.

Described only, below the verdicts on the page: every gate at both costs; the stock itself over the same five sessions
against any day and against the same day's average of the 101 names; rising and falling months; the quotes the spread
gate turned down, replayed at the real ask; sales on a day the contract did not trade; a third gate the lines did not
name (the live runner buys no single-stock option that would be held through a report); the stock's own drift after an
earnings gap; why each new session bought nothing.

Offline: reads files in the repository, places no order, changes no config.

Run: python3 -m hero.research_two_gates             write research/2026-12-27-two-gates.{json,md}
     python3 -m hero.research_two_gates --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_two_gates --selftest  made-up data
"""

from __future__ import annotations

import bisect
import glob
import gzip
import itertools
import json
import statistics
import sys
from datetime import date
from pathlib import Path

from hero import daybook, robust
from hero.research_dip_week import HOLD, exits, option_path
from hero.research_ledger_fillcost import move
from hero.research_seat import split

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "research"
PAGE = RES / "2026-12-27-two-gates"
EQUITY, BUY = 46126.77, 0.05                         # the account on 12-24; "affordable" compares the price plus 5%
GATES = {"不限": None, "$500": 500.0, "$1,000": 1000.0, "净值 2%": round(EQUITY * 0.02, 2), "净值 3%": round(EQUITY * 0.03, 2)}
COSTS = {"5%": 0.05, "10%": 0.10}                    # each side
WIDE, JUDGE, NOW_COST = "净值 2%", "10%", "5%"
RULES = {"atm": "强势股回调 · 平值", "otm3": "强势股回调 · 价外 3%", "pead": "财报大涨后接着买"}
NOW = {"atm": ("pullback-500", "$500"), "otm3": ("pullback-1000", "$1,000"), "pead": ("pead-500", "$500")}
PEAD_LEFT = 288.0                                    # what pead-500 really has left; described only
MOM, DTE, GAP, MIN_NEW, DROP = 0.20, (8, 12), 0.10, 8, 3
OLD_ANY, NEW_ANY = ("2024-02-01", "2026-10-14"), ("2026-10-22", "2026-12-17")     # the any-day baseline's windows
REAL = ("pullback-500", "pullback-1000")
WIDEN = "两条都过：12-28 起放宽（一张最多押净值 2%、价差 20%）"
PAPER = "真单的门不动，另开演算账本按放宽后的门记，满 20 笔再看"
STAY = "① 没过：门不动"


def _json(name: str):
    return json.loads((RES / name).read_text(encoding="utf-8"))


# ---- the trades as tickets: day, und, key (lowest is picked first), one (what one contract costs, None = no price),
# ---- r (result per $1 at each cost, None = not finished) ----
def one(px: float) -> float:
    """What one contract costs when "affordable" is asked: the price plus 5%, times 100 (to the cent's cent, so that a
    contract at exactly the gate passes)."""
    return round(px * (1 + BUY) * 100, 6)


def old_pullback(rows: list[dict], leg: str) -> list[dict]:
    out = []
    for r in rows:
        if r.get("leg") != leg or r["mom"] < MOM or r["up_day"] or "trail2" not in (r.get("res") or {}) or "trail2" not in (r.get("res10") or {}):
            continue
        if not DTE[0] <= (date.fromisoformat(r["expiry"]) - date.fromisoformat(r["day"])).days <= DTE[1]:
            continue
        out.append({"day": r["day"], "und": r["und"], "key": r["from_high"], "one": round(r["cost"] * 100, 6), "expiry": r["expiry"],
                    "r": {"5%": r["res"]["trail2"], "10%": r["res10"]["trail2"]}, "s5": r["stock"].get("s5")})
    return out


def sold_at(cost: float, path: list[float]) -> int:
    """Where in `path` the trail sells (2x the cost, then a close 40% under the best one), else its last close -- the
    same walk as hero.research_dip_week.exits, which gives the result but not the day."""
    best, armed = 0.0, False
    for k, c in enumerate(path):
        best = max(best, c)
        armed = armed or c >= 2 * cost
        if armed and c <= 0.6 * best:
            return k
    return len(path) - 1


def new_pullback(rows: list[dict], leg: str, days: list[str]) -> list[dict]:
    out = []
    for r in rows:
        g = r["legs"].get(leg)
        t = {"day": r["day"], "und": r["und"], "key": r["from_high"], "one": None, "expiry": None, "r": {k: None for k in COSTS},
             "s5": r["stock"].get("s5"), "first": r["first"], "sell": None, "untraded": False}
        if g:
            t["one"], t["expiry"] = one(g["px"]), g["expiry"]
            if g["done"] and g["path"]:
                t["r"] = {k: exits(g["px"] * (1 + c), g["path"], True, c)["trail2"] for k, c in COSTS.items()}
                k = sold_at(g["px"] * (1 + COSTS[JUDGE]), g["path"])                 # the day it is free again: the 10% exit
                t["sell"], t["untraded"] = days[bisect.bisect_right(days, r["day"]) + k], not g["traded"][k]
        out.append(t)
    return out


def old_pead(rows: list[dict], at10: dict) -> list[dict]:
    out = []
    for r in rows:
        if r["kind"] == "C" and r["gap"] >= GAP:
            px, x = at10.get((r["und"], r["day"])), r["res"]["trail2"]
            out.append({"day": r["day"], "und": r["und"], "key": -r["gap"], "one": one(px) if px else None,
                        "r": {"5%": round(move(x, 0.10, 0.05), 4), "10%": x}})
    return out


def new_pead(rows: list[dict], studied: bool) -> list[dict]:
    out = []
    for r in rows:
        if r["gap"] >= GAP and r["studied"] == studied and r.get("px"):
            path = [x["c"] for x in r["path"]]
            ok = r["done"] and path
            out.append({"day": r["day"], "und": r["und"], "key": -r["gap"], "one": one(r["px"]),
                        "r": {k: exits(r["px"] * (1 + c), path, True, c)["trail2"] if ok else None for k, c in COSTS.items()}})
    return out


# ---- one a day ----
def tie(t: dict) -> float:
    """Two names equally deep on one day (the stored depth has four decimals): the worse result first, the reading that
    is against widening; an unfinished one before both."""
    return -9.0 if t["r"][JUDGE] is None else t["r"][JUDGE]


def ties(tickets: list[dict]) -> list[str]:
    seen: dict[tuple, list] = {}
    for t in tickets:
        if t["one"] is not None:
            seen.setdefault((t["day"], t["key"]), []).append(t["und"])
    return [f"{d} {'、'.join(sorted(v))}" for (d, _), v in sorted(seen.items()) if len(v) > 1]


def pick(tickets: list[dict], gate: float | None, hold: bool = False, skip=None, block=None) -> tuple[list[dict], dict[str, str]]:
    """Each day, from the lowest key up, the first ticket with a price that one contract of fits under `gate` (and, with
    `hold`, of a name not held: bought before and not sold yet -- the day it is sold it is free). `skip(t)` passes a
    ticket over for the next one; `block(t)` drops the chosen one and buys nothing else that day (the live runner's
    report guard). Returns the tickets bought and, per day, "bought" or why the deepest one was not."""
    got, why, free = [], {}, {}
    for day, group in itertools.groupby(sorted(tickets, key=lambda t: (t["day"], t["key"], tie(t), t["und"])), key=lambda t: t["day"]):
        first = None
        for t in group:
            if hold and t["und"] in free and (free[t["und"]] is None or day < free[t["und"]]):
                reason = "held"
            elif t["one"] is None:
                reason = "no_price"
            elif gate is not None and t["one"] > gate:
                reason = "dear"
            elif skip and skip(t):
                reason = "report"
            elif block and block(t):
                first = "report"
                break
            else:
                got.append(t)
                free[t["und"]] = t.get("sell")
                first = "bought"
                break
            first = first or reason
        why[day] = first
    return got, why


def trimmed(xs: list[float], k: int = DROP) -> float | None:
    return statistics.mean(sorted(xs)[:-k]) if len(xs) > k else None


def stats(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0, "mean": None, "trim": None, "median": None, "win": None}
    t = trimmed(xs)
    return {"n": len(xs), "mean": round(statistics.mean(xs), 4), "trim": None if t is None else round(t, 4),
            "median": round(statistics.median(xs), 4), "win": round(sum(x > 0 for x in xs) / len(xs), 4)}


def cell(got: list[dict]) -> dict:
    """The finished trades at each cost; the unfinished ones only counted."""
    done = [t for t in got if t["r"][JUDGE] is not None]
    return {"open": len(got) - len(done), "untraded": sum(bool(t.get("untraded")) for t in done),
            **{k: stats([t["r"][k] for t in done]) for k in COSTS}}


def series(got: list[dict], cost: str) -> list[tuple[str, float]]:
    return [(t["day"], t["r"][cost]) for t in got if t["r"][cost] is not None]


# ---- the verdict ----
def verdict(one: dict, two: dict, three: dict, ledger: str) -> dict:
    """Lines 1 and 2 at the widened money and 10% a side, line 3 at today's gate and 5%; each a stats() dict."""
    p1 = one["n"] > 0 and one["mean"] > 0 and one["trim"] is not None and one["trim"] > 0
    enough = two["n"] >= MIN_NEW
    p2 = enough and two["mean"] > 0
    p3 = None if three["trim"] is None else three["mean"] > 0 and three["trim"] > 0       # None: fewer than four trades, not measurable
    if p1 and p2:
        return {"one": True, "two": True, "enough": True, "three": p3, "code": "widen", "to": WIDEN + "；放宽了，③ 不再管"}
    code = "paper" if p1 else "stay"
    to = (f"① 过、② {'没过' if enough else f'不够 {MIN_NEW} 笔'}：{PAPER}") if p1 else STAY
    if p3 is None:
        to += f"；③ 量不了（现在的门历史上买得起的不到 {DROP + 1} 笔），`{ledger}` 不动"
    elif p3:
        to += f"；③ 过：`{ledger}` 照旧下真单"
    else:
        code += "+stop"
        to += f"；③ 没过：`{ledger}` 真单转只演算"
    return {"one": p1, "two": p2, "enough": enough, "three": p3, "code": code, "to": to}


# ---- described only ----
class Stock5:
    """Five-session moves of the 101 names from the stored closes: any day in a window, and one day's average."""

    def __init__(self, book: dict):
        self.days = book["days"]
        self.close = {k: v for k, v in sorted(book["close"].items()) if k != "SPY"}
        self.at = {d: i for i, d in enumerate(self.days)}

    def five(self, name: str, i: int) -> float | None:
        c = self.close[name]
        return c[i + HOLD] / c[i] - 1 if i + HOLD < len(c) and c[i] and c[i + HOLD] else None

    def same_day(self, day: str) -> float | None:
        xs = [x for n in self.close if (x := self.five(n, self.at[day])) is not None] if day in self.at else []
        return statistics.mean(xs) if xs else None

    def any_day(self, lo: str, hi: str) -> dict:
        xs = [x for i, d in enumerate(self.days) if lo <= d <= hi for n in self.close if (x := self.five(n, i)) is not None]
        return {"from": lo, "to": hi, "n": len(xs), "mean": round(statistics.mean(xs), 4) if xs else None}

    def against(self, got: list[dict]) -> dict:
        """The picks' own five sessions (the stored `s5`) next to the same day's average of the 101 names."""
        rows = [(t["s5"], m) for t in got if t.get("s5") is not None and (m := self.same_day(t["day"])) is not None]
        if not rows:
            return {"n": 0, "rule": None, "same_day": None, "diff": None, "se": None, "basis_gap": None}
        d = [a - b for a, b in rows]
        own = [abs(t["s5"] - x) for t in got if t.get("s5") is not None and t.get("und") in self.close and (x := self.five(t["und"], self.at.get(t["day"], len(self.days)))) is not None]
        return {"n": len(d), "rule": round(statistics.mean(a for a, _ in rows), 4), "same_day": round(statistics.mean(b for _, b in rows), 4),
                "diff": round(statistics.mean(d), 4), "se": round(statistics.stdev(d) / len(d) ** 0.5, 4) if len(d) > 1 else None,
                "basis_gap": round(max(own), 5) if own else None}       # the stored five sessions against these closes, same name and day


def months(got: list[dict], days: list[str], closes: list[float]) -> dict:
    return split(series(got, JUDGE), days, closes)


def reports() -> tuple[dict[str, list[str]], dict]:
    """Reaction days by name: the 98-name history, then the reports scored since October."""
    old = _json("2026-10-02-earnings-reactions.json")["events"]
    by: dict[str, set] = {}
    for e in old:
        by.setdefault(e["symbol"], set()).add(e["reaction_day"])
    later = []
    for f in sorted(glob.glob(str(RES / "earnings-forecast" / "20??-??-??.json"))):
        for r in json.loads(Path(f).read_text(encoding="utf-8")).get("reports") or []:
            if r.get("reaction_day"):
                by.setdefault(r["symbol"], set()).add(r["reaction_day"])
                later.append(r["reaction_day"])
    return {k: sorted(v) for k, v in by.items()}, {"old_to": max(e["reaction_day"] for e in old), "new_from": min(later), "new_to": max(later)}


def through(cal: dict[str, list[str]], days: list[str]):
    """True for a ticket the live runner would refuse: a reaction day after the buy and on or before the planned sale
    (the 5th session, or the expiry if sooner; past the end of the calendar the expiry stands in)."""
    def f(t: dict) -> bool:
        i = bisect.bisect_right(days, t["day"]) + HOLD - 1
        until = min(days[i], t["expiry"]) if i < len(days) else t["expiry"]
        return any(t["day"] < x <= until for x in cal.get(t["und"], ()))
    return f


def third_gate(tickets: list[dict], hold: bool, f) -> dict:
    got, _ = pick(tickets, GATES[WIDE], hold)
    hit = [t for t in got if f(t)]
    live, _ = pick(tickets, GATES[WIDE], hold, block=f)
    nxt, _ = pick(tickets, GATES[WIDE], hold, skip=f)
    return {"picked": cell(got), "through": cell(hit), "through_names": sorted({t["und"] for t in hit}), "live": cell(live), "next": cell(nxt)}


def turned_down(rows: list[dict], days: list[str], end: str) -> dict:
    """The quotes the 10% spread cap refused on the two real ledgers: bought at the ask, sold at the close less the half
    spread seen at the refusal, the rule's exit."""
    out = []
    for q in rows:
        if q["sleeve"] not in REAL:
            continue
        sym, bid, ask = q["sym"], q["bid"], q["ask"]
        expiry, strike = f"20{sym[-15:-13]}-{sym[-13:-11]}-{sym[-11:-9]}", int(sym[-8:]) / 1000
        half, sessions = (ask - bid) / (ask + bid), [d for d in days if q["day"] < d <= end]
        path, done = option_path(q["marks"].get(q["day"], (bid + ask) / 2), q["marks"], sessions, expiry, strike, {})
        out.append({"day": q["day"], "sleeve": q["sleeve"], "und": sym[:-15], "bid": bid, "ask": ask, "half": round(half, 4), "done": done,
                    "expiry_untraded": done and expiry in sessions[:HOLD] and expiry not in q["marks"],     # no stock price here: the last close stands
                    "r": exits(ask, path, True, half).get("trail2") if done and path else None})
    xs = [x["r"] for x in out if x["r"] is not None]
    return {"quotes": len(out), "days": len({x["day"] for x in out}), **stats(xs), "half_median": round(statistics.median(x["half"] for x in out), 4) if out else None,
            "expiry_untraded": sum(x["expiry_untraded"] for x in out), "rows": out}


def drift(rows: list[dict]) -> dict:
    out = {}
    for band, lo, hi in (("10% 以上", GAP, 9.9), ("5%–10%", 0.05, GAP)):
        for who, flag in (("研究过的 98 只", True), ("其余", False)):
            xs = [r["stock3"] - r["spy3"] for r in rows if lo <= r["gap"] < hi and r["studied"] == flag and r.get("stock3") is not None and r.get("spy3") is not None]
            out[f"{band} · {who}"] = {"n": len(xs), "mean": round(statistics.mean(xs), 4) if xs else None, "median": round(statistics.median(xs), 4) if xs else None,
                                     "se": round(statistics.stdev(xs) / len(xs) ** 0.5, 4) if len(xs) > 1 else None}
    return out


def quiet_days(why: dict[str, str], sessions: list[str]) -> dict:
    out = {k: 0 for k in ("bought", "none", "no_price", "dear", "held", "report")}
    for d in sessions:
        out[why.get(d, "none")] += 1
    return {"sessions": len(sessions), **out}


# ---- the whole thing ----
def run() -> dict:
    cards = daybook.load()
    days, spy = [c["day"] for c in cards], [c["c"] for c in cards]
    hist, since = _json("2026-10-23-pullback.json"), _json("2026-12-27-since.json")
    pead_hist = _json("2026-10-13-pead.json")
    at10 = {(x["und"], x["day"]): x["px"] for x in since["pead"]["study_prices"]}
    old = {**{leg: old_pullback(hist["rows"], leg) for leg in ("atm", "otm3")}, "pead": old_pead(pead_hist["rows"], at10)}
    new = {**{leg: new_pullback(since["pullback"]["rows"], leg, days) for leg in ("atm", "otm3")}, "pead": new_pead(since["pead"]["rows"], True)}
    other = new_pead(since["pead"]["rows"], False)
    ends = {"atm": hist["end"], "otm3": hist["end"], "pead": pead_hist["end"]}
    s5, (cal, cal_span) = Stock5(json.loads(gzip.open(RES / "2026-12-27-since-closes.json.gz").read().decode())), reports()
    f, sessions = through(cal, days), [d for d in days if since["from"] <= d <= since["end"]]
    rules, checks = {}, {}
    for k, name in RULES.items():
        hold = k != "pead"
        tables = {"old": {}, "new": {}, "new_first": {}}
        got = {}
        for g, cap in GATES.items():
            got["old", g], _ = pick(old[k], cap)
            got["new", g], why = pick(new[k], cap, hold)
            tables["old"][g], tables["new"][g] = cell(got["old", g]), cell(got["new", g])
            if hold:
                tables["new_first"][g] = cell(pick([t for t in new[k] if t["first"]], cap, hold)[0])
                if g == WIDE:
                    quiet = quiet_days(why, sessions)
        ledger, now = NOW[k]
        one, two, three = tables["old"][WIDE][JUDGE], tables["new"][WIDE][JUDGE], tables["old"][now][NOW_COST]
        r = {"name": name, "ledger": ledger, "now_gate": now, "candidates": {"old": len(old[k]), "new": len(new[k]), "new_priced": sum(t["one"] is not None for t in new[k]),
                                                                                 "ties": ties(old[k]) + ties(new[k])},
             "one": one, "two": {**two, "open": tables["new"][WIDE]["open"]}, "three": three, "verdict": verdict(one, two, three, ledger), "tables": tables,
             "months": {"old": months(got["old", WIDE], days, spy), "new": months(got["new", WIDE], days, spy)}}
        if hold:
            r["stock5"] = {p: {g: s5.against(got[p, g]) for g in ("不限", WIDE)} for p in ("old", "new")}
            r["third_gate"] = {"old": third_gate(old[k], False, f), "new": third_gate(new[k], True, f)}
            r["quiet"] = quiet
            r["sold_untraded"] = {"n": tables["new"][WIDE]["untraded"], "of": two["n"]}
        else:
            r["left_288"] = cell(pick(old[k], PEAD_LEFT)[0])
            r["other_names"] = {g: cell(pick(other, cap)[0]) for g, cap in GATES.items()}
        rules[k] = r
        checks[f"{name} · 历史 · {WIDE} · 每边 {JUDGE}"] = robust.summary(series(got["old", WIDE], JUDGE), end=ends[k])
        checks[f"{name} · 新的两个月 · {WIDE} · 每边 {JUDGE}"] = robust.summary(series(got["new", WIDE], JUDGE), end=since["end"])
        checks[f"{name} · 历史 · 现在的门（{now}）· 每边 {NOW_COST}"] = robust.summary(series(got["old", now], NOW_COST), end=ends[k])
    names = hist["names"]
    return {"equity": EQUITY, "gates": GATES, "new_from": since["from"], "new_to": since["end"], "rules": rules,
            "any_day": {"old": s5.any_day(*OLD_ANY), "new": s5.any_day(*NEW_ANY)},
            "turned_down": turned_down(since["turned_down"], days, since["end"]), "drift": drift(_json("2026-12-27-since-drift.json")["rows"]),
            "reports": {**cal_span, "no_record": sorted(n for n in names if n not in cal),
                        "none_in_history": sorted(n for n in names if not any(hist["start"] <= d <= hist["end"] for d in cal.get(n, ())))},
            "robust": {k: None if s is None else {"n": s["n"], "mean": round(s["mean"], 4), "flags": s["flags"]} for k, s in checks.items()},
            "robust_table": robust.table(checks, "稳健性检查（`hero/robust.py`）")}


# ---- the page ----
def pct(x, d: int = 1) -> str:
    return "—" if x is None else f"{x:+.{d}%}"


def yes(x) -> str:
    return "量不了" if x is None else "过" if x else "没过"


PLAIN = {"atm": "强势股回调、买平值看涨的那一种（平值 = 行权价贴着现价；现在归 $500 那本账）",
         "otm3": "强势股回调、买价外 3% 看涨的那一种（价外 3% = 行权价比现价高 3%；现在归 $1,000 那本账）",
         "pead": "财报大涨后第二天接着买的那一种（现在归 $500 那本账）"}


def headline(d: dict) -> list[str]:
    """The first paragraph: the verdicts and where each goes, in plain words."""
    rs = d["rules"]
    codes = [r["verdict"]["code"] for r in rs.values()]
    wide, paper, stop = sum(c == "widen" for c in codes), sum(c.startswith("paper") for c in codes), sum(c.endswith("+stop") for c in codes)
    lead = ("**结论：" + ("三种做法的门都不放宽" if not wide else "三种做法的门都放宽" if wide == len(codes) else f"三种做法里放宽 {wide} 种")
            + ("" if wide == len(codes) else "；" + ("没有哪一本账要停真单" if not stop else f"有 {stop} 本账的真单要转成只记账不下单"))
            + (f"；{'三种都' if paper == len(codes) else f'其中 {paper} 种'}另开只记账、不下单的演算账本，按放宽后的门记，满 20 笔再看" if paper else "") + "。**"
            "要查的是两条历史成绩最好的规则——强势股回调（一只前 20 天涨了两成以上的股票，回调 3%–10%、当天收阴，买下周到期的看涨期权）和财报大涨后接着买"
            "（财报高开一成以上而且守住，第二天 10:00 买下周到期的看涨期权）——上线两个月几乎没做成，要不要把拦住它们的两道门放宽："
            f"一张合约最贵可以到账户净值的 2%（${d['gates'][WIDE]:,.2f}；现在是不能贵过那本账里的现金），买卖价差可以到中间价的 20%（现在是 10%）。"
            "下面说的「成本」是每一边的：买的时候多付这么多，卖的时候少收这么多；「去掉最好 3 笔」是把赚得最多的 3 笔拿掉再算平均，看是不是只靠那几笔。")
    out = [lead, ""]
    for k, r in rs.items():
        v, a, b, c = r["verdict"], r["one"], r["two"], r["three"]
        s = (f"- **{PLAIN[k]}**：过去两年多按放宽后的钱去挑，{a['n']} 笔，每边 10% 成本下平均每押 $1 {pct(a['mean'])}，去掉最好 3 笔 {pct(a['trim'])}，第一条线{yes(v['one'])}；"
             f"研究截止以后的两个月里走完的有 {b['n']} 笔" + (f"（另有 {b['open']} 笔没走完）" if b["open"] else "") + f"，平均 {pct(b['mean'])}，"
             f"第二条线{'过' if v['two'] else '没过' if v['enough'] else f'不够 {MIN_NEW} 笔'}。")
        if v["code"] == "widen":
            s += "两条都过，12-28 起放宽。"
        else:
            s += ("所以下真单的门不动，另开一本只记账、不下单的演算账本按放宽后的门记，满 20 笔再看。" if v["one"] else "第一条线没过，门不动。")
            s += (f"现在这道门的版本（一张不超过 {r['now_gate']}、每边 5% 成本）历史上 {c['n']} 笔平均 {pct(c['mean'])}、去掉最好 3 笔 {pct(c['trim'])}，第三条线{yes(v['three'])}，"
                  + {True: "这本账照旧下真单。", False: "这本账的真单转成只记账不下单。", None: "这本账不动。"}[v["three"]])
        out.append(s)
    return out


def third_gate_lead(rs: dict) -> str:
    """The one described finding that bears on the decision, said first in the described section."""
    parts, thin = [], []
    for k in ("atm", "otm3"):
        g, leg = rs[k]["third_gate"]["old"], rs[k]["name"].split(" · ")[1].replace("3%", "3% ") + "那一种"
        a, h, lv = g["picked"][JUDGE], g["through"][JUDGE], g["live"][JUDGE]
        share = h["n"] * h["mean"] / (a["n"] * a["mean"]) if h["n"] and a["n"] and a["mean"] > 0 else None
        parts.append(f"{leg}的 {a['n']} 笔里有 {h['n']} 笔是会拿过财报的，这几笔平均 {pct(h['mean'])}" + (f"、占全部盈利的 {share:.0%}" if share is not None else "")
                     + f"；照上线的程序去掉以后剩 {lv['n']} 笔，平均 {pct(lv['mean'])}，去掉最好 3 笔 {pct(lv['trim'])}")
        if lv["trim"] is not None and lv["trim"] <= 0:
            thin.append(leg)
    return ("**先说线以外看到的一件事（事先没写进线里，只描述，不改上面的判定；细账在 f）**：上线的程序其实还有第三道门——买了会拿过财报的个股期权不买，当天也不换别的；研究里没有这道门。"
            "把强势股回调历史上按放宽后的钱挑出来的那些拆开看（每边 10% 成本）：" + "。".join(parts) + "。"
            + (f"也就是说，上线的程序真正做得到的那一部分里，{'、'.join(thin)}去掉最好 3 笔就不赚了。" if thin else ""))


def gate_rows(name: str, table: dict, first: dict | None = None, new: bool = False) -> list[str]:
    out = []
    for g, c in table.items():
        for k in COSTS:
            s = c[k]
            row = f"| {name} | {g} | {k} | {s['n']} | {pct(s['mean'])} | {pct(s['trim'])} | {pct(s['median'])} | {'—' if s['win'] is None else format(s['win'], '.0%')} |"
            if new:
                f = first[g][k] if first else None
                row += f" {c['open']} | {'—' if f is None else str(f['n']) + ' / ' + pct(f['mean'])} |"
            out.append(row)
    return out


def page(d: dict) -> str:
    rs, td, rp = d["rules"], d["turned_down"], d["reports"]
    a, o = (rs[k]["third_gate"]["old"]["live"][JUDGE]["trim"] for k in ("atm", "otm3"))
    out = ["# 拦住两条好规则的两道门，要不要放宽（12-27 晚，每日实验 24）", "", *headline(d), "",
           f"**读这个结论要连着看一件事**：上线的程序还有第三道门——个股期权不拿过财报，研究里没有。照它去掉那几笔以后，强势股回调按放宽后的钱挑出来的历史，去掉最好 3 笔只剩 {pct(a)}（平值）和 {pct(o)}（价外 3%）："
           "那几笔占历史盈利的三分之一，平值那种少了它们第一条线就不过，价外 3% 只剩擦边。事先没写进线里，所以没拿它改判定（细账在 f）。", "",
           "**当晚办的**：开了三本只记账的演算 `pullback-wide-plan-500`、`pullback-wide-plan-1000`、`pead-wide-plan-500`，12-28 起记；演算账本从同一天起也不拿过财报，和真单一样。满 20 笔的去向写死在 `docs/hero-plan.md` 第十二节。", "",
           "事先写的线和做法在 `notes/experiments.md` 待做 38 和记录表 12-27 晚那一行，取价之前写的，照做没有改。只研究：不下单，不改配置。", "",
           "## 判定", "",
           f"| 规则 | ① 历史，按 {WIDE}（${d['gates'][WIDE]:,.2f}）挑，每边 10%：笔数 / 平均 / 去掉最好 3 笔 | ① | ② 新的两个月，同样挑：走完的笔数 / 平均（没走完） | ② | ③ 现在的门，每边 5%：笔数 / 平均 / 去掉最好 3 笔 | ③ | 去向 |",
           "|---|---|---|---|---|---|---|---|"]
    for k, r in rs.items():
        v, a, b, c = r["verdict"], r["one"], r["two"], r["three"]
        out.append(f"| {r['name']} | {a['n']} / {pct(a['mean'])} / {pct(a['trim'])} | {yes(v['one'])} | {b['n']} / {pct(b['mean'])}（{b['open']}） | "
                   f"{'过' if v['two'] else '没过' if v['enough'] else f'不够 {MIN_NEW} 笔'} | `{r['ledger']}`（一张 ≤ {r['now_gate']}）：{c['n']} / {pct(c['mean'])} / {pct(c['trim'])} | {yes(v['three'])} | {v['to']} |")
    out += ["", f"怎么读：平均是每押 $1 平均多赚 / 少赚多少。线：① 平均 > 0 而且去掉最好 3 笔还 > 0；② 平均 > 0 而且至少 {MIN_NEW} 笔走完的；"
            "③ 现在的门的版本平均 ≤ 0 或去掉最好 3 笔 ≤ 0 就算没过。两条都过才放宽；放宽了就没有 ③ 的事，没放宽由 ③ 决定那一本还下不下真单。"
            f"「新的两个月」是 {d['new_from'][5:]} 到 {d['new_to'][5:]}，照上线的规则挑（当天够格的都算、已经拿着的不再买、那天没成交的合约当作买不到），只数到 {d['new_to'][5:]} 已经卖出的。",
            "", "## 只描述，不当线", "", third_gate_lead(rs), "", "### a. 五种门 × 两种成本", "",
            f"「门」是一张合约（价 × 1.05 × 100）最贵可以到多少：不限、$500、$1,000、净值 2%（${d['gates'][WIDE]:,.2f}）、净值 3%（${d['gates']['净值 3%']:,.2f}）。每天一只，在买得起的里面挑。", "",
            "**历史**（强势股回调 2024-02 到 2026-10-21，101 只；财报后 2024-02 到 2026-08，高开 10% 以上的 34 笔）", "",
            "| 规则 | 门 | 成本（每边） | 笔数 | 平均 | 去掉最好 3 笔 | 中位数 | 赢的比例 |", "|---|---|---|---|---|---|---|---|"]
    for k, r in rs.items():
        out += gate_rows(r["name"], r["tables"]["old"])
    p = rs["pead"]
    out += ["", f"`pead-500` 现在真正剩下的是 ${PEAD_LEFT:,.0f}：按这个数当门，历史上 {p['left_288']['5%']['n']} 笔，每边 5% 平均 {pct(p['left_288']['5%']['mean'])}、去掉最好 3 笔 {pct(p['left_288']['5%']['trim'])}"
            f"（每边 10%：{pct(p['left_288']['10%']['mean'])} / {pct(p['left_288']['10%']['trim'])}）。", "",
            f"**新的两个月**（{d['new_from'][5:]} 到 {d['new_to'][5:]}；只数走完的）", "",
            "| 规则 | 门 | 成本（每边） | 走完的笔数 | 平均 | 去掉最好 3 笔 | 中位数 | 赢的比例 | 没走完 | 只算「五天只记一次」的行：笔数 / 平均 |", "|---|---|---|---|---|---|---|---|---|---|"]
    for k, r in rs.items():
        out += gate_rows(r["name"], r["tables"]["new"], r["tables"]["new_first"] or None, True)
    o = p["other_names"]
    out += ["", f"财报后那一种，规则能买的只有研究覆盖过的 98 只：新的两个月里高开 10% 以上、有 10:00 价的只有 {p['candidates']['new']} 次。"
            f"其余没研究过的名字里同样条件、有价的，不限价钱 {o['不限']['10%']['n']} 笔，每边 10% 平均 {pct(o['不限']['10%']['mean'])}、中位数 {pct(o['不限']['10%']['median'])}、去掉最好 3 笔 {pct(o['不限']['10%']['trim'])}"
            f"（每边 5%：{pct(o['不限']['5%']['mean'])}）；按 {WIDE} 的门 {o[WIDE]['10%']['n']} 笔、平均 {pct(o[WIDE]['10%']['mean'])}。只描述，规则不买它们。", "",
            "### b. 同一批日子只拿正股 5 天", "",
            f"名单是 2026 年 10 月按成交额挑的 101 只，回头看都是涨得多的：随便哪一天买、拿 5 个交易日，历史这一段（{d['any_day']['old']['from']} 到 {d['any_day']['old']['to']}）平均 {pct(d['any_day']['old']['mean'], 2)}，"
            f"新的这一段（{d['any_day']['new']['from']} 到 {d['any_day']['new']['to']}）平均 {pct(d['any_day']['new']['mean'], 2)}。「同一天的平均」= 规则挑的那些日子，每天先取这 101 只 5 天涨跌的平均，再平均。", "",
            "| 规则 | 时段 | 门 | 笔数 | 规则挑的那只，正股 5 天 | 同一天 101 只的平均 | 规则挑的 − 同一天的平均 | 标准误 |", "|---|---|---|---|---|---|---|---|"]
    for k in ("atm", "otm3"):
        for per, label in (("old", "历史"), ("new", "新的两个月")):
            for g, s in rs[k]["stock5"][per].items():
                out.append(f"| {rs[k]['name']} | {label} | {g} | {s['n']} | {pct(s['rule'], 2)} | {pct(s['same_day'], 2)} | {pct(s['diff'], 2)} | {'—' if s['se'] is None else format(s['se'], '.2%')} |")
    out += ["", "### c. 上涨的月份 / 下跌的月份", "",
            f"买入前一天 SPY 的收盘比 21 个交易日前高算上涨的月份，否则算下跌（和 `hero/research_seat.py` 同一种取法）。按 {WIDE} 的门、每边 10%。", "",
            "| 规则 | 时段 | 上涨的月份：笔数 | 平均 | 去掉最好 3 笔 | 下跌的月份：笔数 | 平均 | 去掉最好 3 笔 |", "|---|---|---|---|---|---|---|---|"]
    for k, r in rs.items():
        for per, label in (("old", "历史"), ("new", "新的两个月")):
            a, b = r["months"][per]["rising"], r["months"][per]["falling"]
            out.append(f"| {r['name']} | {label} | {a['n']} | {pct(a['mean'])} | {pct(a['trim'])} | {b['n']} | {pct(b['mean'])} | {pct(b['trim'])} |")
    out += ["", "### d. 被价差那道门拦下的报价，照真实的卖价买会怎样", "",
            f"`pullback-500`、`pullback-1000` 两本真账本在 {td['days']} 天里被拦下 {td['quotes']} 次报价（半个价差 =（卖价 − 买价）÷（卖价 + 买价），中位数 {td['half_median']:.1%}）。"
            f"按当时的卖价买，卖出按当天收盘价 ×（1 − 当时的半个价差），出场照规则：走完的 {td['n']} 笔，平均 {pct(td['mean'])}，中位数 {pct(td['median'])}，去掉最好 3 笔 {pct(td['trim'])}，"
            f"赢 {'—' if td['win'] is None else format(td['win'], '.0%')}。同一天同一本账连着被拦的几只都算，同一只股票隔几天又被拦的也都算，所以不是 {td['n']} 次互不相干的下注。", "",
            "| 日期 | 账本 | 股票 | 买价 / 卖价 | 半个价差 | 结果 |", "|---|---|---|---|---|---|"]
    out += [f"| {x['day'][5:]} | `{x['sleeve']}` | {x['und']} | ${x['bid']:.2f} / ${x['ask']:.2f} | {x['half']:.1%} | {pct(x['r']) if x['r'] is not None else '没走完'} |" for x in td["rows"]]
    out += ["", f"到期那天合约没成交的 {td['expiry_untraded']} 笔（这里没有正股价，碰到就沿用上一个收盘价）。", "",
            "### e. 卖出那天合约其实没成交的", "",
            "新的两个月里，没成交的日子沿用上一个收盘价。按 " + WIDE + " 的门挑出来、走完的那些里，卖出那一天合约没有成交的："
            + "，".join(f"{rs[k]['name']} {rs[k]['sold_untraded']['n']} / {rs[k]['sold_untraded']['of']} 笔" for k in ("atm", "otm3")) + "。", "",
            "### f. 第三道门：会拿过财报的不买", "",
            "上线的程序（`hero/sleeves.py` 的 `report_inside`）不让个股期权拿过财报：财报的反应日落在买入日之后、到计划卖出日（买入后第 5 个交易日和到期日里早的那个）为止，就不买，当天也不换别的。"
            f"研究里没有这道门，待做 38 的线也没写它，所以只描述。都按 {WIDE} 的门。「照上线」= 挑中的那只拿过财报就不买、当天空着；「换下一只」= 跳过它找下一只。", "",
            "| 规则 | 时段 | 成本（每边） | 挑出来的：笔数 / 平均 | 其中拿过财报的：笔数 / 平均 | 照上线去掉以后：笔数 / 平均 / 去掉最好 3 笔 | 换下一只：笔数 / 平均 / 去掉最好 3 笔 |", "|---|---|---|---|---|---|---|"]
    for k in ("atm", "otm3"):
        for per, label in (("old", "历史"), ("new", "新的两个月")):
            g = rs[k]["third_gate"][per]
            for c in ("10%", "5%"):
                a, h, lv, nx = g["picked"][c], g["through"][c], g["live"][c], g["next"][c]
                out.append(f"| {rs[k]['name']} | {label} | {c} | {a['n']} / {pct(a['mean'])} | {h['n']} / {pct(h['mean'])} | {lv['n']} / {pct(lv['mean'])} / {pct(lv['trim'])} | {nx['n']} / {pct(nx['mean'])} / {pct(nx['trim'])} |")
    out += ["", "历史里拿过财报的那些是：" + "；".join(f"{rs[k]['name'].split(' · ')[1]} " + "、".join(rs[k]["third_gate"]["old"]["through_names"]) for k in ("atm", "otm3")) + "。"
            f"财报日的来源：`research/2026-10-02-earnings-reactions.json`（98 只，到 {rp['old_to']}）和 10 月以后记过分的财报（{rp['new_from']} 到 {rp['new_to']}）；"
            f"{rp['old_to'][5:]} 到 {rp['new_from'][5:]} 之间没有记录，101 只里历史这一段一条财报记录都没有的是 {'、'.join(rp['none_in_history'])}——这些漏掉的只会让「拿过财报的」数少了，不会数多。"
            "财报后接着买的那一种买在财报第二天，下一次财报在三个月以后，碰不到这道门，没算。", "",
            "### g. 财报高开以后，正股自己还走不走", "",
            f"10 月以来财报高开 5% 以上而且守住的 {sum(v['n'] for v in d['drift'].values())} 次：正股从第二天开盘到第三个交易日收盘的涨跌，减去同几天的 SPY。", "",
            "| 高开 · 哪些名字 | 次数 | 平均 | 标准误 | 中位数 |", "|---|---|---|---|---|"]
    out += [f"| {k} | {v['n']} | {pct(v['mean'], 2)} | {'—' if v['se'] is None else format(v['se'], '.2%')} | {pct(v['median'], 2)} |" for k, v in d["drift"].items()]
    out += ["", "### h. 新的两个月里，每个交易日为什么没买到", "",
            f"按 {WIDE} 的门。一天里有好几只都不行的，按回调最深那一只的原因记。", "",
            "| 规则 | 交易日 | 买到了 | 没有够格的股票 | 那种合约当天没有成交价 | 买不起 | 已经拿着 |", "|---|---|---|---|---|---|---|"]
    for k in ("atm", "otm3"):
        q = rs[k]["quiet"]
        out.append(f"| {rs[k]['name']} | {q['sessions']} | {q['bought']} | {q['none']} | {q['no_price']} | {q['dear']} | {q['held']} |")
    out += ["", d["robust_table"].rstrip("\n").replace("## ", "### i. ", 1), "",
            "## 读法里没说清的地方，怎么定的", "",
            "- 同一天两只股票的回调深度一样（存的数只有四位小数）：取每边 10% 结果差的那一只，是对放宽不利的读法。碰到的："
            + ("；".join(f"{r['name']} {x}" for r in rs.values() for x in r["candidates"]["ties"]) or "没有") + "。",
            "- 新的两个月里没走完的：算占了当天的名额、那只股票一直算拿着，不进笔数和平均。第二条线只数走完的；笔数不够和平均不正同时成立时写「不够」。",
            "- 去掉最好 3 笔要有 4 笔以上才算得出；算不出时第一条线按没过，第三条线按量不了、那本账不动（这次没碰到）。",
            "- 财报后那一种的历史结果存的是每边 10%，每边 5% 那一栏是按比例换算的，没有重放（翻倍的触发点会略有不同）。",
            "- f 里计划卖出日超出手上日历（12-24 以后）的，用到期日顶替，窗口只会更宽。",
            "- d 里被拦下的那天合约如果没有成交，路径的起点用当时报价的中间价。",
            "- b 里规则挑的那只用研究里存的 5 天涨跌，同一天的平均用另一份收盘价（都按拆股调整过）；两份对过，同一只同一天最多差 "
            f"{max(s['basis_gap'] or 0 for k in ('atm', 'otm3') for per in rs[k]['stock5'].values() for s in per.values()) * 100:.2f} 个百分点。同一天的平均里包含被挑中的那一只自己。", "",
            "## 不足", "",
            "- 历史用的 101 只股票是 2026 年 10 月按成交额挑的，回头看都是涨得多的（b 里随便哪天买 5 天也是正的）；财报后那一种的 98 只也是回头挑的。历史上的数偏乐观。",
            "- 强势股回调这一格（前 20 天涨 20% 以上、当天收阴、8–12 天到期）是大约 30 种切法里最好的一格；财报后的 10% 门槛是看过 5% 不行之后挑的。",
            "- 期权按每天的收盘价成交。当天成交很少的合约，收盘价可能是几小时前的一笔，不准；上线的程序是 15:50（财报后那种是 10:00）按报价下单。",
            "- 历史里没有买卖报价，价差那道门套不上，只能用「每边 5% / 10% 成本」顶替；d 里真碰到的报价半个价差中位数就有一成。",
            "- 历史只收了「最近的 5–12 天到期，恰好落在 8–12 天」的合约，上线的程序是直接找 8–12 天到期的；最近的到期落在 5–7 天的那些日子历史里没有，上线的程序那天找得到 8–12 天到期的合约就会做。",
            "- 新的只有两个月，走完的笔数是个位数" + ("，而且强势股回调走完的那几笔全都落在「下跌的月份」里（c），上涨的月份一笔都没验到" if not any(rs[k]["months"]["new"]["rising"]["n"] for k in ("atm", "otm3")) else "")
            + f"。财报后那一种有价的只有 {rs['pead']['candidates']['new']} 笔，第二条线事先就知道不够。",
            "- f 的第三道门事先没写进线里，是读上线的程序时才看到的，所以只描述；它用的财报日有缺口（见 f）。",
            "- 上线的程序和研究还有别的出入没有量：股票池用的是 `data/universe.json`，和这 101 只不完全一样；一天最多从最深的往下找 8 只；合约要取得到卖价才算。", "",
            "复现：`python3 -m hero.research_two_gates`（写这一页和同名的 .json）、`--check`（重算、和两个文件逐字对）、`--selftest`（编的数据）。离线，不下单，不改配置。", ""]
    return "\n".join(out)


# ---- made-up data ----
def selftest() -> int:
    import random
    fails = []

    def ok(name: str, cond: bool, note="") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + str(note) if note != '' and not cond else ''}")
        if not cond:
            fails.append(name)

    def tk(day, und, key, one, r10=0.0, **more) -> dict:
        return {"day": day, "und": und, "key": key, "one": one, "r": {"5%": r10 if r10 is None else r10 + 0.1, "10%": r10}, **more}

    names = lambda got: [(t["day"], t["und"]) for t in got]                           # noqa: E731
    cap = GATES[WIDE]

    # 1. the money gate: too dear -> the next one down; among the affordable the deepest
    ts = [tk("d1", "A", -0.09, 1200.0, 0.5), tk("d1", "B", -0.05, 400.0, -0.2), tk("d1", "C", -0.07, 900.0, 0.1), tk("d2", "D", -0.04, cap, 0.3)]
    ok("买不起就换下一只（2% 的门：A 太贵，取 C）", names(pick(ts, cap)[0]) == [("d1", "C"), ("d2", "D")])
    ok("不限价钱：每天回调最深的那只", names(pick(ts, None)[0]) == [("d1", "A"), ("d2", "D")])
    ok("$500 的门：只剩 B；正好等于门的算买得起", names(pick(ts, 500.0)[0]) == [("d1", "B")] and names(pick(ts[3:], cap)[0]) == [("d2", "D")])
    got, why = pick(ts, 300.0)
    ok("都买不起：那天不做，原因记最深那只的", got == [] and why == {"d1": "dear", "d2": "dear"})
    ok("没有价的当作买不到，换下一只", names(pick([tk("d1", "A", -0.09, None, None), tk("d1", "B", -0.05, 400.0)], cap)[0]) == [("d1", "B")])
    ok("同样深：取结果差的那只", names(pick([tk("d1", "A", -0.05, 400.0, 0.9), tk("d1", "B", -0.05, 400.0, -0.9)], cap)[0]) == [("d1", "B")]
       and len(ties([tk("d1", "A", -0.05, 400.0), tk("d1", "B", -0.05, 400.0), tk("d2", "A", -0.05, 400.0)])) == 1)

    # 2. held names, on a made-up calendar: A (deepest) and B in the cell every day
    days = [f"2030-01-{k:02d}" for k in range(1, 29)]
    flat = {"px": 2.0, "expiry": "2030-02-28", "path": [2.0] * HOLD, "done": True, "traded": [True] * HOLD}
    row = lambda i, und, dip, leg=flat, first=True: {"day": days[i], "und": und, "from_high": dip, "first": first, "stock": {"s5": 0.01}, "legs": {"atm": leg}}   # noqa: E731
    rows = [row(i, u, d) for i in range(8) for u, d in (("A", -0.09), ("B", -0.05))]
    tks = new_pullback(rows, "atm", days)
    ok("卖出日 = 买入后第 5 个交易日（没翻倍）", tks[0]["sell"] == days[5] and tks[0]["one"] == 210.0)
    got, why = pick(tks, cap, True)
    ok("拿着的不再买，卖出当天就空出来", names(got) == [(days[0], "A"), (days[1], "B"), (days[5], "A"), (days[6], "B")], names(got))
    ok("两只都拿着的日子记「已经拿着」", [why[days[i]] for i in range(8)] == ["bought", "bought", "held", "held", "held", "bought", "bought", "held"])
    ok("不看拿没拿着（历史的挑法）：每天都是 A", names(pick(tks, cap)[0]) == [(days[i], "A") for i in range(8)])
    ok("另一种合约没有价：整只当作买不到", all(t["one"] is None for t in new_pullback(rows, "otm3", days)))
    trail = {**flat, "path": [5.0, 2.9, 9.0, 9.0, 9.0], "traded": [True, False, True, True, True]}
    t0 = new_pullback([row(0, "A", -0.09, trail)], "atm", days)[0]
    ok("翻倍后回撤 40%：第 2 天就卖，那天没成交记下来", t0["sell"] == days[2] and t0["untraded"] and t0["r"]["10%"] == round(2.9 * 0.9 / 2.2 - 1, 4), t0)
    got, _ = pick(new_pullback([row(0, "A", -0.09, trail)] + [row(i, "A", -0.09) for i in (1, 2)], "atm", days), cap, True)
    ok("提前卖出的那天就能再买", names(got) == [(days[0], "A"), (days[2], "A")])
    rng = random.Random(24)
    same = True
    for _ in range(500):
        path, px = [round(rng.uniform(0.0, 6.0), 2) for _ in range(rng.randint(1, HOLD))], rng.uniform(0.5, 3.0)
        for c in COSTS.values():
            same &= exits(px * (1 + c), path, True, c)["trail2"] == round(max(path[sold_at(px * (1 + c), path)] * (1 - c), 0.0) / (px * (1 + c)) - 1, 4)
    ok("卖出那一格和 research_dip_week.exits 的结果对得上（500 条随机路径 × 两种成本）", same)

    # 3. unfinished trades: counted apart, held to the end
    openleg = {**flat, "path": [2.0, 2.0], "done": False, "traded": [True, True]}
    tks = new_pullback([row(0, "A", -0.09, openleg)] + [row(i, u, d) for i in range(1, 8) for u, d in (("A", -0.09), ("B", -0.05))], "atm", days)
    got, _ = pick(tks, cap, True)
    c = cell(got)
    ok("没走完的一直算拿着", names(got) == [(days[0], "A"), (days[1], "B"), (days[6], "B")])
    ok("没走完的不进笔数和平均，单列", c["open"] == 1 and c["10%"]["n"] == 2 and series(got, "10%") == [(days[1], t["r"]["10%"]) for t in got[1:2]] + [(days[6], got[2]["r"]["10%"])])
    ok("只算「五天只记一次」的行", names(pick([t for t in new_pullback([row(0, "A", -0.09, first=False), row(0, "B", -0.05)], "atm", days) if t["first"]], cap, True)[0]) == [(days[0], "B")])

    # 4. the numbers
    s = stats([-0.5, -0.2, 0.1, 0.4, 3.0, 5.0, 9.0])
    ok("去掉最好 3 笔 = 去掉收益率最高的 3 笔以后的平均", s["trim"] == -0.05 and s["n"] == 7 and s["mean"] == round(16.8 / 7, 4) and s["median"] == 0.4 and s["win"] == round(5 / 7, 4))
    ok("不到 4 笔算不出去掉最好 3 笔；没有成交", stats([1.0, 2.0, 3.0])["trim"] is None and stats([])["n"] == 0 and stats([])["mean"] is None)

    # 5. every branch of the verdict
    st = lambda n, mean, trim: {"n": n, "mean": mean, "trim": trim}                    # noqa: E731
    good, bad = st(100, 0.2, 0.05), st(100, 0.2, -0.01)
    v = verdict(good, st(8, 0.01, None), bad, "x")
    ok("两条都过 → 放宽，③ 不再管", v["code"] == "widen" and v["one"] and v["two"] and v["to"].startswith(WIDEN) and "转只演算" not in v["to"])
    v = verdict(good, st(12, -0.01, -0.5), good, "x")
    ok("① 过、② 没过 → 另开演算账本，③ 过照旧", v["code"] == "paper" and v["one"] and not v["two"] and v["enough"] and "② 没过" in v["to"] and PAPER in v["to"] and "照旧下真单" in v["to"])
    v = verdict(good, st(7, 0.9, 0.5), good, "x")
    ok("① 过、② 不够 8 笔 → 另开演算账本", v["code"] == "paper" and not v["two"] and not v["enough"] and "不够 8 笔" in v["to"] and PAPER in v["to"])
    ok("② 一笔都没有也是不够", verdict(good, stats([]), good, "x")["code"] == "paper")
    for name, one in (("平均不正", st(100, -0.1, -0.3)), ("去掉最好 3 笔不正", bad), ("平均正好 0", st(100, 0.0, -0.1)), ("不到 4 笔", st(3, 0.5, None))):
        v = verdict(one, st(20, 0.5, 0.2), good, "x")
        ok(f"① 没过（{name}）→ 门不动，② 再好也不放宽", v["code"] == "stay" and not v["one"] and v["to"].startswith(STAY))
    for name, three in (("平均 ≤ 0", st(50, 0.0, -0.2)), ("去掉最好 3 笔 ≤ 0", st(50, 0.3, 0.0))):
        v = verdict(good, st(3, 0.1, None), three, "pullback-500")
        ok(f"③ 没过（{name}）→ 那一本真单转只演算", v["code"] == "paper+stop" and v["three"] is False and "`pullback-500` 真单转只演算" in v["to"])
    ok("① 没过、③ 也没过", verdict(bad, st(9, 0.1, 0.1), bad, "x")["code"] == "stay+stop")
    ok("③ 不到 4 笔：量不了，不动", verdict(good, st(3, 0.1, None), st(3, 0.5, None), "x")["three"] is None)

    # 6. the report guard
    f = through({"A": [days[5]], "B": [days[0]], "C": [days[6]], "D": [days[4]]}, days)
    t = lambda und, i=0, exp="2030-02-28": tk(days[i], und, -0.05, 400.0, 0.5, expiry=exp)   # noqa: E731
    ok("财报的反应日在计划卖出日（第 5 个交易日）当天：算拿过", f(t("A")))
    ok("反应日就是买入当天、在卖出日之后、在到期日之后：都不算", not f(t("B")) and not f(t("C")) and not f(t("D", exp=days[3])))
    ok("日历用完了：用到期日顶替", through({"A": ["2030-02-10"]}, days)(t("A", 26, "2030-02-12")) and not through({"A": ["2030-02-13"]}, days)(t("A", 26, "2030-02-12")))
    ts = [{**tk(days[0], "A", -0.09, 400.0, 2.0), "expiry": "2030-02-28"}, {**tk(days[0], "E", -0.05, 400.0, -0.5), "expiry": "2030-02-28"},
          {**tk(days[1], "E", -0.05, 400.0, 0.3), "expiry": "2030-02-28"}]
    g = third_gate(ts, False, f)
    ok("第三道门：照上线去掉（当天空着）和换下一只", g["through"]["10%"]["n"] == 1 and g["through_names"] == ["A"] and g["live"]["10%"] == stats([0.3])
       and g["next"]["10%"] == stats([-0.5, 0.3]) and g["picked"]["10%"] == stats([2.0, 0.3]))
    got, why = pick([{**x, "sell": days[5]} for x in ts], cap, True, block=f)
    ok("被第三道门挡下的没有买，所以不算拿着", names(got) == [(days[1], "E")] and why[days[0]] == "report")

    # 7. the stored histories
    base = {"day": "2025-03-03", "und": "A", "leg": "atm", "mom": 0.2, "up_day": False, "from_high": -0.05, "expiry": "2025-03-11", "cost": 5.0,
            "res": {"trail2": 0.3}, "res10": {"trail2": 0.2}, "stock": {"s5": 0.02}}
    rows = [base, {**base, "und": "B", "mom": 0.1999}, {**base, "und": "C", "up_day": True}, {**base, "und": "D", "expiry": "2025-03-10"}, {**base, "und": "E", "expiry": "2025-03-16"},
            {**base, "und": "F", "res": {"d1": 0.1}, "res10": {"d1": 0.1}}, {**base, "und": "G", "leg": "otm3"}, {**base, "und": "H", "expiry": "2025-03-15", "cost": 9.2254}, {**base, "und": "I", "cost": 9.2255}]
    got = old_pullback(rows, "atm")
    ok("历史的格子：涨幅、收阴、8–12 天（含两头）、要有 trail2", [x["und"] for x in got] == ["A", "H", "I"] and got[0]["r"] == {"5%": 0.3, "10%": 0.2} and got[0]["one"] == 500.0)
    ok("历史的门：$922.54 买得起、$922.55 买不起", [x["und"] for x in old_pullback(rows[-2:], "atm") if x["one"] <= cap] == ["H"])
    pe = old_pead([{"kind": "C", "gap": 0.12, "und": "A", "day": "d1", "res": {"trail2": 0.8}}, {"kind": "C", "gap": 0.3, "und": "B", "day": "d1", "res": {"trail2": -0.5}},
                   {"kind": "P", "gap": 0.5, "und": "C", "day": "d1", "res": {"trail2": 9.0}}, {"kind": "C", "gap": 0.0999, "und": "D", "day": "d1", "res": {"trail2": 9.0}}],
                  {("A", "d1"): 4.0, ("B", "d1"): 9.0})
    ok("财报后：高开最多的那只；买不起就换；5% 那栏是换算的", names(pick(pe, None)[0]) == [("d1", "B")] and names(pick(pe, 500.0)[0]) == [("d1", "A")]
       and pe[0]["r"]["5%"] == round(1.8 * 1.1 / 0.9 * 0.95 / 1.05 - 1, 4) and len(pe) == 2 and pe[1]["one"] == 945.0)
    np_ = new_pead([{"gap": 0.2, "studied": True, "und": "A", "day": "d1", "px": 1.0, "done": True, "path": [{"day": "d2", "c": 2.5}, {"day": "d3", "c": 1.2}, {"day": "d4", "c": 4.0}]},
                    {"gap": 0.2, "studied": True, "und": "B", "day": "d1", "px": None}, {"gap": 0.2, "studied": False, "und": "C", "day": "d1", "px": 1.0, "done": False, "path": []}], True)
    ok("新的财报后：翻倍后回撤 40% 卖，成本两边都扣；没价的不算", len(np_) == 1 and np_[0]["r"]["10%"] == round(1.2 * 0.9 / 1.1 - 1, 4) and np_[0]["r"]["5%"] == round(1.2 * 0.95 / 1.05 - 1, 4))

    # 8. the described pieces
    q = {"day": days[0], "sleeve": "pullback-500", "sym": "ABC300110C00050000", "bid": 1.8, "ask": 2.2, "marks": {days[1]: 2.0, days[2]: 2.4, days[4]: 3.0}}
    td = turned_down([q, {**q, "sleeve": "pullback-plan-500"}, {**q, "day": days[26]}], days, days[-1])
    ok("被拦下的报价：按卖价买、按收盘 ×（1 − 半个价差）卖；只算真账本；没走完的不算",
       td["quotes"] == 2 and td["n"] == 1 and td["rows"][0]["half"] == 0.1 and td["rows"][0]["r"] == round(3.0 * 0.9 / 2.2 - 1, 4) and td["rows"][1]["r"] is None)
    book = {"days": days[:8], "close": {"A": [10, 10, 10, 10, 10, 11, 12, 13], "B": [20, 20, None, 20, 20, 20, 22, 20], "SPY": [1] * 8}}
    s5 = Stock5(book)
    a = s5.against([{"day": days[0], "s5": 0.2}, {"day": days[1], "s5": 0.1}, {"day": days[5], "s5": 0.5}, {"day": days[2], "s5": None}])
    ok("正股 5 天：同一天的平均、规则挑的减它、随便哪天", a["n"] == 2 and a["same_day"] == round((0.05 + 0.15) / 2, 4) and a["diff"] == 0.05 and a["se"] == 0.1 and a["basis_gap"] is None
       and s5.any_day(days[0], days[2]) == {"from": days[0], "to": days[2], "n": 5, "mean": round((0.1 + 0.2 + 0.3 + 0.0 + 0.1) / 5, 4)}, a)
    ok("每天为什么没买到", quiet_days({days[0]: "bought", days[1]: "dear", days[3]: "held"}, days[:5]) == {"sessions": 5, "bought": 1, "none": 2, "no_price": 0, "dear": 1, "held": 1, "report": 0})
    dr = drift([{"gap": 0.1, "studied": True, "stock3": 0.05, "spy3": 0.01}, {"gap": 0.3, "studied": True, "stock3": 0.01, "spy3": 0.01}, {"gap": 0.0999, "studied": False, "stock3": 0.0, "spy3": 0.02}])
    ok("财报后的漂移：分两档、减 SPY", dr["10% 以上 · 研究过的 98 只"] == {"n": 2, "mean": 0.02, "median": 0.02, "se": 0.02} and dr["5%–10% · 其余"]["mean"] == -0.02 and dr["10% 以上 · 其余"]["n"] == 0)
    print(f"{'全部通过' if not fails else '没过：' + '、'.join(fails)}")
    return 1 if fails else 0


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    d = run()
    text, md = json.dumps(d, ensure_ascii=False, indent=1) + "\n", page(d)
    if "--check" in sys.argv:
        same = PAGE.with_suffix(".json").read_text(encoding="utf-8") == text and PAGE.with_suffix(".md").read_text(encoding="utf-8") == md
        print("一致" if same else "对不上")
        return 0 if same else 1
    PAGE.with_suffix(".json").write_text(text, encoding="utf-8")
    PAGE.with_suffix(".md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
