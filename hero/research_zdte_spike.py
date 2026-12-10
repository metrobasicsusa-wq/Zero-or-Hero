"""SPY same-day options: how much of the replay rides on "one minute close at 3x = sold at exactly 3x"?
(daily experiment 5, 12-09 evening; notes/experiments.md, 待做 0)

The 0DTE replay (research_zdte_cost.play_cost, used by research_zdte_times and everything built on
research/2026-11-17-zdte-times.json) books the 3x take as filled at exactly 3x the cost as soon as ONE one-minute
close is at or above 3x. A one-minute spike counts. Here the same trades are replayed again -- SPY, every trading day
since 2024-02-01, entries at 09:45 and 10:00 (the two near ledgers' times), a call above the 09:30 open and a put
below, the first same-day strike 0.3% beyond the price, the option's minute bars up to 15:30 -- under three fill
conventions for the take, side by side:

  甲 close    (today's replay) one minute close >= 3x cost: sold at exactly 3x (+2.0 per $1, no sell cost);
  乙 confirm  (the one to measure) two consecutive clock minutes, both with a bar and both closing >= 3x cost: sold
              at the second minute's close less the sell cost; a touch that is not confirmed does not count;
  丙 high     (description only: the live engine rests a limit sell at 3x at the broker) one minute high >= 3x cost:
              sold at exactly 3x.

Two sell methods under each: "take3" (all at the take, else 15:30) and "take3_trail" (the live rule: half at the take,
the other half trailed 40% off its best close after a double, else 15:30; the trailed half is the same under all
three). Costs: none, 5% a side, and the measured 0.6% a side by straight-line interpolation per trade,
res(c) = res0 + c / 0.05 * (res5 - res0) -- an approximation, as in research_near_fillcost.

The reading was fixed in notes/experiments.md (the 12-09 evening row) before any data and is applied mechanically
here, on the live sell method at c = 0.6%, per entry: 乙's mean lower than 甲's by 3 points or more (either entry) ->
"near 薄正" must be restated on 乙; 乙's mean <= 0 -> "不靠一分钟尖的口径下不赚"; less than 3 points -> "影响不大".
丙 and "take3" are described, not judged. 甲 must agree with research/2026-11-17-zdte-times.json up to 2026-11-16;
the counts are at the top of the report.

The minute bars are fetched once and kept in research/cache/zdte-minutes-spy.json (per contract: closes and highs,
and volumes while the file stays small, on the 361 clock minutes 09:30..15:30; per day: SPY's open, its closes at a
few times and the contract picked at each entry). Every number is computed from that file, so --replay rebuilds the
report offline. Exploration grade, record only: no orders, no config.

Run: python -m hero.research_zdte_spike             fetch, compute, save (needs the market-data keys)
     python -m hero.research_zdte_spike --replay    offline: recompute from the cache and compare (--write: rewrite)
     python -m hero.research_zdte_spike --selftest  offline checks on synthetic bars
"""

from __future__ import annotations

import json
import math
import random
import statistics
import sys
import tempfile
import traceback
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from hero import robust
from hero.research_0dte import ET, at_or_before, et_minutes, occ
from hero.research_0dte_names import minutes_by_day, pick
from hero.research_event_turn import Pace
from hero.research_ideas import save
from hero.research_zdte_cost import key, play_cost, side
from hero.research_zdte_lines import COSTS, OFF

ROOT = Path(__file__).resolve().parent.parent
UND, START, OUT = "SPY", "2024-02-01", "15:30"
TIMES = ("09:45", "10:00")
MARKS = ("09:45", "10:00", "10:30", "11:00", "12:00", "15:30")   # SPY closes kept per day (a later experiment needs them)
FIRST, LAST = 9 * 60 + 30, 15 * 60 + 30
CLOCK = [f"{m // 60:02d}:{m % 60:02d}" for m in range(FIRST, LAST + 1)]   # the 361 cached minutes
SLOT = {k: i for i, k in enumerate(CLOCK)}
SLOTS = len(CLOCK)
WITHIN = 5                      # research_0dte.at_or_after: the entry bar may be up to 5 minutes late
FREE, COST, STEP, C = key(0.0, 0.0), key(0.05, 0.05), 0.05, 0.006
LIVE = "take3_trail"
SELLS = {"take3_trail": "现行：一半 3 倍其余回落卖", "take3": "全部 3 倍卖"}
CONV = {"close": "甲", "confirm": "乙", "high": "丙"}
NEED_POINTS = 3.0               # the fixed reading: 乙 lower than 甲 by this many points (1 point = 0.01 per $1)
A_LOWER = "乙低 3 个点以上：『near 薄正』要按乙重报"
B_NOT_POSITIVE = "乙的每笔平均 ≤ 0：不靠一分钟尖的口径下不赚"
C_SMALL = "差不到 3 个点：这一条影响不大"
CACHE = ROOT / "research" / "cache" / "zdte-minutes-spy.json"
OLD = ROOT / "research" / "2026-11-17-zdte-times.json"
OLD_END, TOL, EXAMPLES = "2026-11-16", 1e-4, 10
LIMIT = 8_000_000               # bytes: above this the cache leaves the volumes out
NAME = "zdte-spike"


# ---- one trade, from clock-minute arrays ----
def arrays(mins: dict[str, dict]) -> dict:
    """One option's minute bars ({'HH:MM': bar}) as closes, highs and volumes on the 361 clock minutes."""
    c, h, v = [None] * SLOTS, [None] * SLOTS, [None] * SLOTS
    for k, b in mins.items():
        i = SLOT.get(k)
        if i is not None:
            c[i] = float(b["c"])
            h[i] = float(b["h"]) if b.get("h") is not None else c[i]
            v[i] = b.get("v")
    return {"c": c, "h": h, "v": v}


def play(s: dict, entry: str, buy: float, sell: float) -> dict | None:
    """Per $1 under the three fill conventions and both sell methods, plus what happened around the 3x line.
    The 甲 numbers follow research_zdte_cost.play_cost expression by expression (the self-test compares them)."""
    c, h, v = s["c"], s["h"], s.get("v")
    e = SLOT[entry]
    i0 = next((i for i in range(e, min(e + WITHIN + 1, SLOTS)) if c[i] is not None), None)
    if i0 is None or c[i0] <= 0:
        return None
    cost = side(c[i0], buy, +1)
    idx = [i for i in range(i0 + 1, SLOTS) if c[i] is not None]
    path = [c[i] for i in idx]
    out = lambda px: side(px, sell, -1) / cost - 1
    hold = out(path[-1]) if path else -1.0
    trail, best, armed = hold, 0.0, False
    for x in path:
        best = max(best, x)
        armed = armed or x >= 2 * cost
        if armed and x <= 0.6 * best:
            trail = out(x)
            break
    line = 3 * cost
    above = [i for i in idx if c[i] >= line]
    pair = next((i for i in above if i + 1 < SLOTS and c[i + 1] is not None and c[i + 1] >= line), None)
    high = next((i for i in idx if h[i] is not None and h[i] >= line), None)
    # 甲, written the way play_cost writes it
    take3 = 2.0 if above else hold
    res = {"close": {LIVE: round((take3 + trail) / 2 if take3 == 2.0 else trail, 4), "take3": round(take3, 4)}}
    for name, take in (("confirm", out(c[pair + 1]) if pair is not None else None), ("high", 2.0 if high is not None else None)):
        res[name] = {LIVE: round(trail if take is None else (take + trail) / 2, 4),
                     "take3": round(hold if take is None else take, 4)}
    res.update(hold=round(hold, 4), trail=round(trail, 4))
    first = above[0] if above else None
    nxt = c[first + 1] if first is not None and first + 1 < SLOTS else None
    diag = {"at": CLOCK[i0], "c0": c[i0],
            "touch": CLOCK[first] if first is not None else None,
            "touch_v": v[first] if first is not None and v else None,
            "next_x": round(nxt / cost, 4) if nxt is not None else None,
            "next_ok": nxt >= line if nxt is not None else None,
            "confirm_at": CLOCK[pair + 1] if pair is not None else None,
            "confirm_x": round(c[pair + 1] / cost, 4) if pair is not None else None,
            "high": CLOCK[high] if high is not None else None,
            "above": len(above),
            # closes that equal 3x as decimals but fall under the float product (cost 0.10, close 0.30)
            "exact": sum(1 for x in path if x < line and abs(x - line) < 1e-9)}
    return {"res": res, "diag": diag}


def row(day: str, t: str, o: float, spot: float, sym: str, s: dict) -> dict | None:
    res = {}
    for buy, sell, _ in COSTS:
        got = play(s, t, buy, sell)
        if got:
            res[key(buy, sell)] = got["res"]
    if not res:
        return None
    return {"day": day, "t": t, "move": round(spot / o - 1, 5), "kind": "C" if spot >= o else "P", "sym": sym,
            "res": res, "diag": play(s, t, 0.0, 0.0)["diag"]}


def rows_from(cache: dict) -> list[dict]:
    """Every (day, entry) the cache can replay, in day order."""
    rows = []
    for day in sorted(cache["days"]):
        d = cache["days"][day]
        for t in TIMES:
            sym = d["pick"].get(t)
            s = cache["series"].get(sym) if sym else None
            if s and t in d["spot"]:
                r = row(day, t, d["o"], d["spot"][t], sym, s)
                if r:
                    rows.append(r)
    return rows


# ---- fetching and the cache ----
def collect(client, end: str, generated: str) -> dict:
    """The day loop of research_zdte_times.run for the two entry times; keeps the bars instead of results."""
    pace, book, series = Pace(client), {}, {}
    skipped = {"no_contracts": 0, "no_pick": 0, "bars_failed": 0, "no_bars": 0}
    days = minutes_by_day(client, UND, START, end)
    for day in sorted(days):
        m = days[day]
        if "09:30" not in m or not at_or_before(m, OUT):
            continue
        o = float(m["09:30"]["o"])
        marks = {t: float(b["c"]) for t in MARKS if (b := at_or_before(m, t))}
        spots = {t: marks[t] for t in TIMES if t in marks}
        d = book[day] = {"o": o, "spot": marks, "pick": {}}
        if not spots:
            continue
        cs = []
        for status in ("inactive", "active"):
            try:
                cs = client.option_contracts(UND, status=status, expiration_date_gte=day, expiration_date_lte=day,
                                             strike_price_gte=f"{min(spots.values()) * 0.97:.2f}",
                                             strike_price_lte=f"{max(spots.values()) * 1.03:.2f}")
            except Exception:
                cs = []
            if cs:
                break
        if not cs:
            skipped["no_contracts"] += 1
            continue
        for t, spot in spots.items():
            sym = pick(cs, "C" if spot >= o else "P", spot, OFF)
            if sym:
                d["pick"][t] = sym
        if not d["pick"]:
            skipped["no_pick"] += 1
            continue
        pace.wait()
        try:
            bars = client.option_bars(sorted(set(d["pick"].values())), f"{day}T13:00:00Z", f"{day}T21:00:00Z",
                                      timeframe="1Min")
        except Exception:
            skipped["bars_failed"] += 1
            continue
        for sym in sorted(set(d["pick"].values())):
            if sym in bars:
                series[sym] = {"day": day, **arrays(et_minutes(bars[sym]))}
        skipped["no_bars"] += sum(sym not in bars for sym in d["pick"].values())
    return {"und": UND, "generated": generated, "start": START, "end": end, "from": CLOCK[0], "to": CLOCK[-1], "slots": SLOTS, "has_v": True,
            "skipped": skipped, "days": book, "series": series}


def pack(cache: dict, limit: int = LIMIT) -> str:
    """The cache as compact JSON with sorted keys; the volumes stay only while the file is under the limit."""
    dumps = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n"
    raw = dumps(cache)
    if len(raw.encode()) > limit and cache.get("has_v"):
        raw = dumps({**cache, "has_v": False,
                     "series": {k: {x: y for x, y in s.items() if x != "v"} for k, s in cache["series"].items()}})
    return raw


# ---- checks against the existing replay ----
def as_minutes(s: dict) -> dict[str, dict]:
    return {CLOCK[i]: {"c": x} for i, x in enumerate(s["c"]) if x is not None}


def play_cost_check(cache: dict, rows: list[dict]) -> dict:
    """甲 on every row and cost again, straight through research_zdte_cost.play_cost."""
    n = bad = 0
    for r in rows:
        mins = as_minutes(cache["series"][r["sym"]])
        for buy, sell, _ in COSTS:
            got, mine = play_cost(mins, r["t"], buy, sell), r["res"].get(key(buy, sell))
            n += 1
            bad += not (got and mine and got[LIVE] == mine["close"][LIVE] and got["take3"] == mine["close"]["take3"]
                        and got["hold"] == mine["hold"])
    return {"checked": n, "mismatch": bad}


def check(rows: list[dict], old_path: Path = OLD) -> dict:
    """Rows up to OLD_END against the stored replay (its res = take3_trail under 甲, at both costs)."""
    out = {"file": old_path.name, "through": OLD_END, "found": False, "compared": 0, "only_old": 0, "only_new": 0,
           "sym_differs": 0, "res_differs": 0, "max_diff": 0.0, "examples": [], "only_old_examples": [],
           "only_new_examples": []}
    try:
        old = json.loads(old_path.read_text())["rows"]
    except Exception:
        return out
    theirs = {(r["day"], r["t"]): r for r in old if r["t"] in TIMES and r["day"] <= OLD_END}
    mine = {(r["day"], r["t"]): r for r in rows if r["day"] <= OLD_END}
    both = sorted(set(theirs) & set(mine))
    only_old, only_new = sorted(set(theirs) - set(mine)), sorted(set(mine) - set(theirs))
    out.update(found=True, compared=len(both), only_old=len(only_old), only_new=len(only_new),
               only_old_examples=[list(k) for k in only_old[:EXAMPLES]],
               only_new_examples=[list(k) for k in only_new[:EXAMPLES]])
    for k in both:
        a, b = theirs[k], mine[k]
        new = {ck: b["res"][ck]["close"][LIVE] for ck in sorted(b["res"])}
        if a["sym"] != b["sym"]:
            out["sym_differs"] += 1
        else:
            gaps = [abs(a["res"][ck] - new[ck]) for ck in a["res"] if ck in new]
            if set(a["res"]) == set(new) and max(gaps, default=0.0) <= TOL:
                continue
            out["res_differs"] += 1
            out["max_diff"] = max([out["max_diff"]] + gaps)
        if len(out["examples"]) < EXAMPLES:
            out["examples"].append({"day": k[0], "t": k[1], "sym_old": a["sym"], "sym_new": b["sym"],
                                    "old": a["res"], "new": new})
    out["max_diff"] = round(out["max_diff"], 4)
    return out


# ---- numbers ----
def at_c(r: dict, conv: str, sell: str, c: float = C) -> float:
    """One trade at cost c a side, on the straight line between its two cached cost levels (an approximation)."""
    a, b = r["res"][FREE][conv][sell], r["res"][COST][conv][sell]
    return a + c / STEP * (b - a)


def usable(rows: list[dict], t: str) -> list[dict]:
    return [r for r in rows if r["t"] == t and FREE in r["res"] and COST in r["res"]]


def table_a(rows: list[dict]) -> dict:
    out = {}
    for t in TIMES:
        mine = usable(rows, t)
        for sell in SELLS:
            for conv in CONV:
                k = f"{t}|{sell}|{conv}"
                if not mine:
                    out[k] = None
                    continue
                at = [at_c(r, conv, sell) for r in mine]
                out[k] = {"n": len(mine), "free": statistics.mean(r["res"][FREE][conv][sell] for r in mine),
                          "c": statistics.mean(at), "cost": statistics.mean(r["res"][COST][conv][sell] for r in mine),
                          "median_c": statistics.median(at)}
    return out


def table_b(rows: list[dict]) -> dict:
    """What happened around the line, at no cost, per entry."""
    mean = lambda xs: statistics.mean(xs) if xs else None
    med = lambda xs: statistics.median(xs) if xs else None
    z = lambda rs, conv: mean([r["res"][FREE][conv][LIVE] for r in rs])
    out = {}
    for t in TIMES:
        mine = usable(rows, t)
        hit = [r for r in mine if r["diag"]["touch"]]
        yes = [r for r in hit if r["diag"]["confirm_at"]]
        no = [r for r in hit if not r["diag"]["confirm_at"]]
        out[t] = {
            "n": len(mine), "touched": len(hit), "confirmed": len(yes), "never": len(no),
            "never_confirm": z(no, "confirm"), "never_close": z(no, "close"),
            "confirmed_confirm": z(yes, "confirm"), "confirmed_close": z(yes, "close"),
            "no_next": sum(r["diag"]["next_x"] is None for r in hit),
            "last_minute": sum(r["diag"]["touch"] == OUT for r in hit),
            "next_below": sum(r["diag"]["next_ok"] is False for r in hit),
            "later": sum(r["diag"]["confirm_at"] != CLOCK[SLOT[r["diag"]["touch"]] + 1] for r in yes),
            "x_mean": mean([r["diag"]["confirm_x"] for r in yes]), "x_median": med([r["diag"]["confirm_x"] for r in yes]),
            "high_only": sum(bool(r["diag"]["high"]) and not r["diag"]["touch"] for r in mine),
            "above_median": med([r["diag"]["above"] for r in hit]),
            "touch_v_never": med([r["diag"]["touch_v"] for r in no if r["diag"]["touch_v"] is not None]),
            "touch_v_confirmed": med([r["diag"]["touch_v"] for r in yes if r["diag"]["touch_v"] is not None]),
            "exact_miss": sum(r["diag"]["exact"] > 0 and not r["diag"]["touch"] for r in mine),
        }
    return out


def verdict(a: dict) -> dict:
    """The reading fixed beforehand, on the live sell method at c: one headline, plus a line per entry where 乙 <= 0."""
    entries = {}
    for t in TIMES:
        x, y = a.get(f"{t}|{LIVE}|close"), a.get(f"{t}|{LIVE}|confirm")
        if x and y:
            d = (y["c"] - x["c"]) * 100
            entries[t] = {"close": x["c"], "confirm": y["c"], "diff_points": d, "lower_3": d <= -NEED_POINTS,
                          "confirm_le_0": y["c"] <= 0}
    if not entries:
        return {"sell": LIVE, "c": C, "entries": {}, "headline": "没有数据，判不了", "not_positive": [], "higher": []}
    return {"sell": LIVE, "c": C, "entries": entries,
            "headline": A_LOWER if any(e["lower_3"] for e in entries.values()) else C_SMALL,
            "not_positive": [t for t, e in entries.items() if e["confirm_le_0"]],
            "higher": [t for t, e in entries.items() if e["diff_points"] > 0]}


def build(cache: dict, generated: str, old_path: Path = OLD) -> dict:
    rows = rows_from(cache)
    info = {"file": f"research/cache/{CACHE.name}", "series": len(cache["series"]), "days": len(cache["days"]),
            "has_v": bool(cache.get("has_v")), "skipped": cache.get("skipped", {}),
            "no_entry": sum(1 for d in cache["days"].values() for t in TIMES
                            if d["pick"].get(t) in cache["series"]) - len(rows)}
    return {"generated": generated, "start": cache["start"], "end": cache["end"], "c": C, "cache": info,
            "check": {**check(rows, old_path), "play_cost": play_cost_check(cache, rows)}, "rows": rows}


def final(rep: dict, table: dict, ver: dict) -> dict:
    return {"generated": rep["generated"], "start": rep["start"], "end": rep["end"], "c": C, "cache": rep["cache"],
            "check": rep["check"], "verdict": ver, "table": table, "rows": rep["rows"]}


# ---- report ----
def pct(x, d: int = 1) -> str:
    return "—" if x is None else f"{x:+.{d}%}"


def num(x, unit: str = "", d: int = 2) -> str:
    return "—" if x is None else f"{x:.{d}f}{unit}"


def check_lines(ck: dict) -> list[str]:
    pc = ck["play_cost"]
    own = (f"另外，甲口径的每一行都用 `research_zdte_cost.play_cost` 直接重算了一遍：{pc['checked']} 次（行 × 两档成本），"
           f"不一致 {pc['mismatch']} 次。")
    if not ck["found"]:
        return [f"**读不到旧文件 `research/{ck['file']}`：甲口径没有和旧回放核对过，下面的数先不要当结论读。**", "", own]
    n, bad = ck["compared"], ck["sym_differs"] + ck["res_differs"]
    line = (f"{ck['through']} 以前的行和 `research/{ck['file']}` 比（甲口径、现行卖法、两档成本）：比了 {n} 行，"
            f"合约不一样的 {ck['sym_differs']} 行，合约一样但结果差超过 {TOL:g} 的 {ck['res_differs']} 行"
            + (f"（最大差 {ck['max_diff']:.4f}）" if ck["res_differs"] else "")
            + f"；旧文件有而这次没有的 {ck['only_old']} 行，这次有而旧文件没有的 {ck['only_new']} 行。")
    if n == 0:
        status = "**没有可比的行：先查数据，下面的结论不要读。**"
    elif bad == 0 and ck["only_old"] == 0 and ck["only_new"] == 0:
        status = "**对得上。**"
    elif bad == 0:
        status = "**比得上的行都对得上**（只是行数不一样，见上一句；哪几行在 json 的 `check` 里）。"
    else:
        status = (f"**有 {bad} 行对不上（占比过的 {bad / n:.1%}）：先查数据，再读下面的结论。**"
                  "前 10 行在 json 的 `check.examples`。")
    return [status, "", line, "", own]


def report(rep: dict) -> tuple[dict, dict, str]:
    rows, info = rep["rows"], rep["cache"]
    a, b = table_a(rows), table_b(rows)
    ver = verdict(a)
    rb = {f"{t} {CONV[conv]}": robust.summary([(r["day"], at_c(r, conv, LIVE)) for r in usable(rows, t)], rep["end"])
          for t in TIMES for conv in ("confirm", "close")}
    table = {"A": a, "B": b, "robust": rb}
    sk = info["skipped"]
    out = [f"# 回放里的 3 倍止盈「一分钟收盘到线就按 3 倍整记」垫高了多少（每日实验 5，线索）{rep['generated']}", "",
           "探索档，结果只当线索。只记录，不改交易、不改配置、不下单。", "",
           "## 先看：和旧回放对不对得上", ""] + check_lines(rep["check"]) + ["",
           "## 问题、数据、读法", "",
           "- 问题：回放（`hero/research_zdte_cost.py` 的 `play_cost`）里，只要有一根分钟线的收盘 ≥ 3 倍成本，3 倍止盈就按「正好 3 倍」记成交，"
           "只冒了一分钟的尖也算。回放的结果有多少是靠这个记法？",
           f"- 数据：SPY，{rep['start']} 至 {rep['end']} 每个交易日，{'、'.join(TIMES)} 两个进场（near 两本的时刻；near-1000 的规则写的是 09:35 进场，"
           "09:45 是代替）。进场那一刻在 09:30 开盘价上方买看涨、下方买看跌，当天到期，行权价离现价至少 "
           f"{OFF:.1%} 的第一档；买入价是进场那一分钟的收盘价加买入成本；之后看到 15:30。能回放的："
           + "、".join(f"{t} {b[t]['n']} 天" for t in TIMES) + "。"
           f"期权的分钟线这次重新取了一遍，存在 `{info['file']}`（{info['series']} 个合约，每个 09:30–15:30 共 {SLOTS} 格的收盘价、最高价"
           + ("、成交量" if info["has_v"] else "；成交量放进去文件会超过 8 MB，没有存") + "），"
           "下面每个数都是从这个文件算的，`python -m hero.research_zdte_spike --replay` 可以离线重算。",
           "- 三种成交口径：**甲**（现在的回放）某一分钟的收盘 ≥ 3 倍成本，就按 3 倍整卖，不扣卖出成本；"
           "**乙**（今晚要量的）连续两分钟都有成交、收盘都 ≥ 3 倍才算，按第二分钟的收盘价扣卖出成本卖，只碰一分钟的不算，继续往后找到 15:30；"
           "**丙**（只当描述：引擎实际是把 3 倍的限价卖单挂在券商）某一分钟的最高价 ≥ 3 倍，就按 3 倍整卖。",
           "- 两种卖法：现行（一半 3 倍卖，另一半翻倍后从最高回落四成卖，否则 15:30 卖；回落那一半三种口径下是同一个数）；"
           "全部 3 倍卖、否则 15:30 卖（只买得起一张的时候就是这样）。",
           f"- 成本三档：不计；买卖各 5%（每边至少一分钱）；实测的每边 {C:.1%} 是每笔在前两档之间按直线取的："
           f"结果(c) = 不计成本的结果 + (c ÷ 5%) ×（各 5% 的结果 − 不计成本的结果）。**这是近似**。",
           f"- 读法（事先写死，在 `notes/experiments.md` 12-09 晚那一行，这里照做没有改）：两个进场、每边 {C:.1%}、现行卖法——"
           f"乙的每笔平均比甲低 {NEED_POINTS:g} 个点以上（任一个进场；1 个点 = 每 $1 的 0.01）→ 所有「near 薄正」的说法按乙的数重报；"
           "乙的每笔平均 ≤ 0 → 写「不靠一分钟尖的口径下不赚」；差不到 3 个点 → 写「这一条影响不大」。丙和「全部 3 倍卖」只描述，不拿来判。", "",
           "## 表 A：三种口径并排（每 $1 的每笔平均）", "",
           f"| 进场 | 卖法 | 口径 | 天数 | 不计成本 | 每边 {C:.1%}（插值） | 各 5% | 中位数（每边 {C:.1%}） |",
           "|---|---|---|---|---|---|---|---|"]
    for t in TIMES:
        for sell, sname in SELLS.items():
            for conv, cname in CONV.items():
                x = a[f"{t}|{sell}|{conv}"]
                if x:
                    out.append(f"| {t} | {sname} | {cname} | {x['n']} | {pct(x['free'])} | {pct(x['c'])} | {pct(x['cost'])} | "
                               f"{pct(x['median_c'])} |")
    out += ["", f"## 按读法（现行卖法、每边 {C:.1%}）", ""]
    for t, e in ver["entries"].items():
        out.append(f"- {t}：甲每笔 {pct(e['close'])}，乙每笔 {pct(e['confirm'])}，乙 − 甲 = {e['diff_points']:+.1f} 个点。")
    out += ["", f"**{ver['headline']}。**"]
    for t in ver["not_positive"]:
        e = ver["entries"][t]
        out.append(f"**{t}：{B_NOT_POSITIVE}**（乙 {pct(e['confirm'])}；同一行甲是 {pct(e['close'])}）。")
    for t in ver["higher"]:
        out.append(f"注意：{t} 乙比甲高 {ver['entries'][t]['diff_points']:.1f} 个点，不是低"
                   "（碰线之后下一分钟还站在 3 倍以上的，第二分钟的价多半比 3 倍整高；读法只写了乙低的情况，照「没有低 3 个点」记）。")
    one = "；".join(f"{t} 甲 {pct(a[f'{t}|take3|close']['c'])}、乙 {pct(a[f'{t}|take3|confirm']['c'])}、丙 {pct(a[f'{t}|take3|high']['c'])}"
                    for t in TIMES if a.get(f"{t}|take3|close"))
    out += ["", f"只描述、不判：只买一张的时候没有「一半」，就是「全部 3 倍卖」那几行（每边 {C:.1%}）：{one}。"
            "丙在表 A 里和甲并排，丙成交的日子不会比甲少（最高价不低于收盘价）。", "",
            "## 表 B：甲算成交的那些天，乙怎么样（不计成本，现行卖法）", "",
            "| 项目 | " + " | ".join(TIMES) + " |", "|---|" + "---|" * len(TIMES)]
    items = [
        ("能回放的天数", lambda x: f"{x['n']}"),
        ("甲成交的天数（某一分钟收盘 ≥ 3 倍）", lambda x: f"{x['touched']}"),
        ("其中乙也成交（连续两分钟都在 3 倍以上）", lambda x: f"{x['confirmed']}"),
        ("其中乙没成交（到 15:30 都没有连续两分钟站住）", lambda x: f"{x['never']}"),
        ("乙没成交的那些天：乙每 $1", lambda x: pct(x["never_confirm"])),
        ("同样这些天：甲每 $1（一半按 3 倍整，即 +2.0 的一半加回落那一半）", lambda x: pct(x["never_close"])),
        ("乙成交的那些天：乙每 $1 / 甲每 $1", lambda x: f"{pct(x['confirmed_confirm'])} / {pct(x['confirmed_close'])}"),
        ("第一次碰线后，下一分钟没有成交记录的天数（其中碰在 15:30、后面没有下一分钟的）",
         lambda x: f"{x['no_next']}（{x['last_minute']}）"),
        ("第一次碰线后，下一分钟的收盘跌回 3 倍以下的天数", lambda x: f"{x['next_below']}"),
        ("乙成交、但不是第一次碰线就站住的天数", lambda x: f"{x['later']}"),
        ("乙卖出价是成本的几倍：平均 / 中位数", lambda x: f"{num(x['x_mean'], ' 倍')} / {num(x['x_median'], ' 倍')}"),
        ("丙成交而甲没成交的天数（最高价到过 3 倍、没有哪一分钟收在 3 倍以上）", lambda x: f"{x['high_only']}"),
        ("甲成交的日子里，收盘在 3 倍以上的分钟数（中位数）", lambda x: num(x["above_median"], "", 1)),
        ("第一次碰线那一分钟的成交量（张，中位数）：乙没成交的天 / 乙成交的天",
         lambda x: f"{num(x['touch_v_never'], '', 0)} / {num(x['touch_v_confirmed'], '', 0)}"),
    ]
    out += [f"| {name} | " + " | ".join(f(b[t]) for t in TIMES) + " |" for name, f in items]
    out += ["", robust.table(rb, f"稳健性检查（现行卖法，每边 {C:.1%} 插值；乙和甲并排）"),
            f"「提醒」列是 `hero.robust` 原样给的，平均为正不等于站得住；「多付成本后」是在每边 {C:.1%} 上再各加 5%。", "",
            "## 不足", "",
            "- 插值只是近似：3 倍和翻倍的线随买入成本变，成本每边至少一分钱（几分钱的合约在 5% 那一档实际付得远不止 5%），结果对成本不是一条直线。",
            "- 「乙 − 甲」里不只有「一分钟的尖不算」：乙的 3 倍那一半是晚一分钟按市价卖、要扣卖出成本，甲和丙按 3 倍整、不扣；"
            "所以两者的差还混着「晚一分钟的价」和这一笔卖出成本。表 B 是不计成本时的拆分。",
            "- 分钟线是成交价，不是报价：某一分钟收在 3 倍以上，只说明那一分钟最后一笔成交在那里，不知道当时的买价、也不知道能卖出几张。",
            "- 引擎实际是把 3 倍的限价卖单挂在券商（限价按实际买入成交价算，不是分钟收盘价），所以实盘更接近丙，不是甲也不是乙。"
            "乙量的是「等站住再按市价卖」会怎样，是给甲做一个不靠一分钟尖的对照，不是实盘的做法。"
            "丙用的是成交的最高价：有人在 3 倍以上成交过，不等于我们的挂单一定排得到。",
            "- 另一半的回落卖：引擎每 10 分钟看一次买价，回放是每分钟按收盘成交价看。三种口径用的是同一个回落结果，这一条这里没有查。",
            "- 只有 SPY 一个标的、离现价 0.3% 一档、两个进场时刻；09:45 是代替 near-1000（规则写的是 09:35 进场）。"
            "「10:00 离开盘 ≥0.5% 才做」的那两本没有单独拆。",
            "- 回放直接拿「收盘 ≥ 3 × 成本」比小数，正好等于 3 倍的收盘有时会因为浮点误差算成没到（比如成本 0.10、收盘 0.30）。"
            "为了和旧回放逐位一致，这里原样保留；不计成本时因此从「碰线」变成「没碰」的有 "
            + "、".join(f"{t} {b[t]['exact_miss']} 天" for t in TIMES) + "。",
            "- 乙只在 15:30 以前找连续两分钟：15:30 那一分钟才碰线的没有「下一分钟」，乙按 15:30 的收盘价卖（可能比 3 倍高）。"
            "半天市（13:00 收盘）那几天，回放里的「15:30 卖」其实是提前收盘前最后一笔成交价。",
            "- 进场价是进场那一分钟的收盘成交价（那一分钟没有成交就用之后 5 分钟内第一根），不是当时的卖价。"
            f"没进回放的：没有当天到期合约的 {sk.get('no_contracts', 0)} 天、挑不出行权价的 {sk.get('no_pick', 0)} 天、"
            f"分钟线请求失败的 {sk.get('bars_failed', 0)} 天、选中的合约当天没有成交记录的 {sk.get('no_bars', 0)} 次、"
            f"进场后 5 分钟内没有成交的 {info['no_entry']} 次。", "",
            f"每一行（日期、进场、合约、三种口径 × 两种卖法 × 两档成本的结果、碰线前后的情况）在 `research/{rep['generated']}-{NAME}.json`，"
            f"分钟线在 `{info['file']}`。", ""]
    return table, ver, "\n".join(out)


# ---- running ----
def run(client, *, end: str | None = None, generated: str | None = None, cache_path: Path = CACHE,
        old_path: Path = OLD) -> dict:
    """Fetch, write the cache, then compute every row from the cache as it was written."""
    end = end or (date.today() - timedelta(days=1)).isoformat()
    generated = generated or date.today().isoformat()
    raw = pack(collect(client, end, generated))
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(raw)
    cache = json.loads(raw)
    print(f"cache: {len(raw.encode()):,} bytes, {len(cache['series'])} series, volumes {'kept' if cache['has_v'] else 'left out'}",
          file=sys.stderr)
    return build(cache, generated, old_path)


def write_out(path: Path, rep: dict, md: str) -> None:
    """The same bytes research_ideas.save writes, at a given path."""
    path.write_text(json.dumps(rep, ensure_ascii=False) + "\n")
    path.with_suffix(".md").write_text(md)


def plain(x):
    return json.loads(json.dumps(x, ensure_ascii=False))


def replay(write: bool = False, folder: Path = ROOT / "research", cache_path: Path = CACHE,
           old_path: Path = OLD) -> dict | None:
    """Offline: recompute everything from the cache and compare with the newest stored result (None when there is
    nothing to compare with; with `write` and no stored result, the result is built from the cache alone)."""
    found = sorted(folder.glob(f"*-{NAME}.json"))
    if not cache_path.exists() or not (found or write):
        return None
    cache = json.loads(cache_path.read_text())
    path = found[-1] if found else folder / f"{cache['generated']}-{NAME}.json"   # no stored result yet: --write makes one
    stored = json.loads(path.read_text()) if found else {}
    rep = build(cache, stored.get("generated") or cache["generated"], old_path)
    table, ver, md = report(rep)
    new = plain(final(rep, table, ver))
    theirs = {(r["day"], r["t"]): r for r in stored.get("rows", [])}
    mine = {(r["day"], r["t"]): r for r in new["rows"]}
    md_path = path.with_suffix(".md")
    got = {"file": path.name, "rows": len(mine), "differ": sum(theirs[k] != mine[k] for k in set(theirs) & set(mine)),
           "only_stored": len(set(theirs) - set(mine)), "only_new": len(set(mine) - set(theirs)),
           "same_rest": {k: v for k, v in stored.items() if k != "rows"} == {k: v for k, v in new.items() if k != "rows"},
           "same_md": md_path.exists() and md_path.read_text() == md, "verdict": ver["headline"]}
    if write:
        write_out(path, final(rep, table, ver), md)
    return got


# ---- self-test (synthetic bars, no network) ----
def hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def utc(day: str, m: int) -> str:
    d = datetime.fromisoformat(day).replace(hour=m // 60, minute=m % 60, tzinfo=ET)
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def synth(rnd: random.Random) -> dict[int, dict]:
    """A made-up option day, minute -> bar, 09:30 to 16:14: a drifting walk in cents with one-minute spikes, air
    pockets, missing minutes (sometimes most of them) and the odd zero print."""
    px = rnd.choice([0.05, 0.1, 0.3, 0.6, 1.0, 1.5, 3.0]) * rnd.choice([1.0, 1.0, rnd.uniform(0.7, 1.4)])
    vol, drift = rnd.choice([0.01, 0.02, 0.04]), rnd.choice([-0.008, -0.004, -0.001, 0.0, 0.002, 0.004])
    hole, spike = rnd.choice([0.02, 0.07, 0.07, 0.3, 0.9]), rnd.choice([0.0, 0.004, 0.012])
    out = {}
    for m in range(FIRST, 16 * 60 + 15):
        px = max(0.01, px * math.exp(rnd.gauss(drift, vol)))
        c = round(px * (rnd.choice([0.4, 2.2, 3.1, 4.0]) if rnd.random() < spike else 1.0), 2)
        c = 0.0 if rnd.random() < 0.002 else max(c, 0.01)
        if rnd.random() < hole:
            continue
        out[m] = {"o": c, "h": round(c * (1 + abs(rnd.gauss(0, vol))), 2), "l": c, "c": c, "v": rnd.randint(1, 4000)}
        out[m]["h"] = max(out[m]["h"], c)
    return out


class Fake:
    """Stands in for hero.alpaca.Alpaca: synthetic SPY minutes and same-day option bars in the shapes the real code
    reads. One day has no chain, one only answers status=active, one has a missing 09:30 bar, one fails the bars
    request, and on one day the even strikes have no bars."""

    def __init__(self, days: list[str], seed: int = 7):
        rnd = random.Random(seed)
        self.seed, self.stock, self.opts = seed, [], {}
        self.no_chain, self.late_chain, self.no_open, self.fail, self.no_bars = days[1], days[2], days[3], days[4], days[5]
        for day in days:
            px = 500 + rnd.uniform(-30, 30)
            for m in range(FIRST - 20, 16 * 60):
                o, px = px, round(px * (1 + rnd.gauss(0, 0.0007)), 2)
                if (m != FIRST and rnd.random() < 0.02) or (m == FIRST and day == self.no_open):
                    continue
                self.stock.append({"t": utc(day, m), "o": o, "h": max(o, px), "l": min(o, px), "c": px,
                                   "v": rnd.randint(1000, 90000)})

    def clock(self) -> dict:
        return {"is_open": False}

    def stock_bars(self, symbols, start, end, timeframe="1Min", feed="iex") -> dict:
        return {symbols[0]: [b for b in self.stock if start <= b["t"] < end]}

    def option_contracts(self, underlying, status=None, **p) -> list[dict]:
        day = p["expiration_date_gte"]
        if day == self.no_chain:
            return []
        if day == self.late_chain and status == "inactive":
            raise RuntimeError("synthetic failure")
        lo, hi = math.ceil(float(p["strike_price_gte"])), math.floor(float(p["strike_price_lte"]))
        return [{"symbol": occ(underlying, day, k, s), "strike_price": str(s), "type": ty, "expiration_date": day}
                for s in range(lo, hi + 1) for k, ty in (("C", "call"), ("P", "put"))]

    def option_bars(self, symbols, start, end, timeframe="1Day") -> dict:
        day = start[:10]
        if day == self.fail:
            raise RuntimeError("synthetic failure")
        out = {}
        for s in symbols:
            if day == self.no_bars and int(s[-8:]) // 1000 % 2 == 0:
                continue
            if s not in self.opts:
                self.opts[s] = [{"t": utc(day, m), **b} for m, b in synth(random.Random(f"{self.seed}|{s}")).items()]
            out[s] = self.opts[s]
        return out


def mk(points: dict[str, float | tuple[float, float]]) -> dict[str, dict]:
    """{'HH:MM': close or (close, high)} as minute bars."""
    return {k: {"c": (p[0] if isinstance(p, tuple) else p), "h": (p[1] if isinstance(p, tuple) else p), "v": 10}
            for k, p in points.items()}


def selftest() -> int:
    fails: list[str] = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'PASS' if cond else 'FAIL'}  {name}{'  ' + note if note else ''}")
        if not cond:
            fails.append(name)

    # (a) 甲 against play_cost on random paths
    rnd = random.Random(20261209)
    n = bad = none = filled = trailed = unconfirmed = high_only = 0
    for _ in range(400):
        mins = {hhmm(m): b for m, b in synth(rnd).items()}
        s = arrays(mins)
        for t in TIMES:
            for buy, sell in ((0.0, 0.0), (0.05, 0.05), (0.10, 0.10), (0.0, 0.10)):
                want, got = play_cost(mins, t, buy, sell), play(s, t, buy, sell)
                n += 1
                if want is None or got is None:
                    none += want is None
                    bad += (want is None) != (got is None)
                    continue
                r = got["res"]
                bad += not (r["close"][LIVE] == want[LIVE] and r["close"]["take3"] == want["take3"] and r["hold"] == want["hold"])
                filled += want["take3"] == 2.0
                trailed += r["trail"] != r["hold"]
                unconfirmed += r["close"]["take3"] == 2.0 and got["diag"]["confirm_at"] is None and (buy, sell) == (0.0, 0.0)
                high_only += r["high"]["take3"] == 2.0 and r["close"]["take3"] != 2.0
    ok("a. 甲 equals play_cost (take3_trail, take3, hold)", bad == 0,
       f"{n} replays, {bad} differ; {none} without an entry bar, {filled} takes filled, {trailed} trails sold, "
       f"{unconfirmed} unconfirmed touches, {high_only} high-only fills")
    ok("a. the random paths cover every branch", min(none, filled, trailed, unconfirmed, high_only) >= 20)

    # (b) hand-made paths, entry 10:00 at 1.00
    z = lambda pts, buy=0.0, sell=0.0: play(arrays(mk(pts)), "10:00", buy, sell)
    r4 = lambda x: round(x, 4)
    g = z({"10:00": 1.0, "10:01": 1.1, "10:02": 3.2, "10:03": 1.5, "10:04": 1.4, "15:30": 0.5})
    ok("b1. one-minute spike: 甲 fills, 乙 does not",
       g["res"]["close"] == {LIVE: 1.25, "take3": 2.0} and g["res"]["confirm"] == {LIVE: 0.5, "take3": -0.5}
       and g["res"]["high"] == g["res"]["close"] and g["diag"]["touch"] == "10:02" and g["diag"]["next_x"] == 1.5
       and g["diag"]["next_ok"] is False and g["diag"]["confirm_at"] is None and g["diag"]["above"] == 1
       and g["diag"]["touch_v"] == 10)
    g = z({"10:00": 1.0, "10:01": 1.1, "10:02": 3.2, "10:03": 1.5, "10:04": 1.4, "15:30": 0.5}, 0.05, 0.05)
    ok("b1. the same spike at 5% a side",
       g["res"]["close"] == {LIVE: r4((2.0 + 1.425 / 1.05 - 1) / 2), "take3": 2.0}
       and g["res"]["confirm"] == {LIVE: r4(1.425 / 1.05 - 1), "take3": r4(0.475 / 1.05 - 1)})
    g = z({"10:00": 1.0, "10:02": 3.2, "10:04": 3.3, "10:06": 2.9, "15:30": 2.0})
    ok("b2. touches followed by a missing minute do not confirm",
       g["res"]["close"] == {LIVE: 1.5, "take3": 2.0} and g["res"]["confirm"] == {LIVE: 1.0, "take3": 1.0}
       and g["diag"]["next_x"] is None and g["diag"]["next_ok"] is None and g["diag"]["above"] == 2
       and g["diag"]["confirm_at"] is None)
    pts = {"10:00": 1.0, "10:02": 3.3, "10:03": 3.6, "10:04": 1.0, "15:30": 0.2}
    g = z(pts)
    ok("b3. two consecutive closes: 乙 sells at the second close (above 3x)",
       g["res"]["confirm"] == {LIVE: 1.3, "take3": 2.6} and g["res"]["close"] == {LIVE: 1.0, "take3": 2.0}
       and g["diag"]["confirm_at"] == "10:03" and g["diag"]["confirm_x"] == 3.6 and g["diag"]["next_ok"] is True)
    g = z(pts, 0.05, 0.05)
    ok("b3. the same at 5% a side: the second close less the sell cost",
       g["res"]["confirm"] == {LIVE: r4((3.42 / 1.05 - 1 + 0.95 / 1.05 - 1) / 2), "take3": r4(3.42 / 1.05 - 1)}
       and g["res"]["close"] == {LIVE: r4((2.0 + 0.95 / 1.05 - 1) / 2), "take3": 2.0})
    g = z({"10:00": 1.0, "10:02": 3.3, "10:03": 2.5, "10:10": 3.2, "10:11": 3.5, "15:30": 3.0})
    ok("b3. a failed touch, then a later confirmed pair",
       g["res"]["confirm"] == {LIVE: 2.25, "take3": 2.5} and g["res"]["close"] == {LIVE: 2.0, "take3": 2.0}
       and g["diag"]["touch"] == "10:02" and g["diag"]["confirm_at"] == "10:11" and g["diag"]["next_x"] == 2.5)
    g = z({"10:00": 1.0, "10:02": (2.5, 3.4), "10:03": 2.4, "10:30": 1.4, "15:30": 1.2})
    ok("b4. a high above 3x with the close below: only 丙 fills",
       g["res"]["high"] == {LIVE: 1.2, "take3": 2.0} and g["res"]["close"] == {LIVE: 0.4, "take3": 0.2}
       and g["res"]["confirm"] == g["res"]["close"] and g["diag"]["touch"] is None and g["diag"]["high"] == "10:02")
    g = z({"10:00": 1.0, "15:29": 2.0, "15:30": 3.5, "15:31": 3.6, "15:32": 3.7})
    ok("b5. a touch at 15:30 has no next minute: 乙 is out at the 15:30 close",
       g["res"]["close"] == {LIVE: 2.25, "take3": 2.0} and g["res"]["confirm"] == {LIVE: 2.5, "take3": 2.5}
       and g["diag"]["touch"] == "15:30" and g["diag"]["next_x"] is None and g["diag"]["confirm_at"] is None)
    g = z({"10:00": 1.0, "15:29": 3.2, "15:30": 3.5})
    ok("b5. 15:29 and 15:30 both above: 乙 fills at the 15:30 close",
       g["res"]["confirm"] == {LIVE: 2.5, "take3": 2.5} and g["diag"]["confirm_at"] == "15:30")
    pts = {"10:00": 0.1, "10:02": 0.3, "10:03": 0.3, "15:30": 0.1}
    g, want = z(pts), play_cost(mk(pts), "10:00", 0.0, 0.0)
    ok("b6. a close of exactly 3x can miss the float line (0.10 -> 0.30), as in play_cost",
       g["diag"]["touch"] is None and g["diag"]["exact"] == 2 and want["take3"] != 2.0
       and g["res"]["close"]["take3"] == want["take3"])
    ok("b7. no bar within five minutes of the entry: no trade",
       z({"10:06": 1.0, "10:07": 3.5}) is None and z({"10:05": 1.0, "10:07": 3.5}) is not None)

    # (c) the whole path with a fake client, then the offline replay
    from hero import research_zdte_times as zt
    days = ["2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08", "2024-02-09", "2024-02-12", "2024-02-13",
            "2024-02-14", "2024-02-15", "2024-02-16", "2024-02-20", "2024-02-21", "2024-02-22", "2024-02-23"]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        cache_path, old_path = tmp / "cache" / CACHE.name, tmp / "old.json"
        fake = Fake(days)
        old = zt.run(fake)
        old_path.write_text(json.dumps(old, ensure_ascii=False) + "\n")
        rep = run(fake, end="2024-02-29", generated="2024-03-01", cache_path=cache_path, old_path=old_path)
        rows, ck = rep["rows"], rep["check"]
        theirs = [r for r in old["rows"] if r["t"] in TIMES]
        same = len(theirs) == len(rows) and all(
            (a["day"], a["t"], a["move"], a["kind"], a["sym"]) == (b["day"], b["t"], b["move"], b["kind"], b["sym"])
            and all(a["res"][k] == b["res"][k]["close"][LIVE] for k in a["res"]) and set(a["res"]) == set(b["res"])
            for a, b in zip(theirs, rows))
        ok("c. rows equal research_zdte_times.run on the same client (day, t, move, kind, sym, 甲)", same and len(rows) >= 12,
           f"{len(rows)} rows on {len({r['day'] for r in rows})} days")
        raw_ok = all(play_cost(et_minutes(fake.opts[r["sym"]]), r["t"], buy, sell) ==
                     {LIVE: r["res"][key(buy, sell)]["close"][LIVE], "take3": r["res"][key(buy, sell)]["close"]["take3"],
                      "hold": r["res"][key(buy, sell)]["hold"]} for r in rows for buy, sell, _ in COSTS)
        ok("c. 甲 from the cache equals play_cost on the raw bars", raw_ok and ck["play_cost"]["mismatch"] == 0)
        cache = json.loads(cache_path.read_text())
        skipped = {r["day"] for r in rows} & {fake.no_chain, fake.no_open, fake.fail}
        ok("c. the awkward days behave", not skipped and fake.late_chain in {r["day"] for r in rows}
           and cache["skipped"]["no_contracts"] == 1 and cache["skipped"]["bars_failed"] == 1
           and fake.no_open not in cache["days"] and set(cache["days"][days[0]]["spot"]) == set(MARKS)
           and all(len(s["c"]) == len(s["h"]) == len(s["v"]) == SLOTS for s in cache["series"].values()),
           f"skipped {cache['skipped']}")
        ok("c. the check against the old file is clean",
           ck["found"] and ck["compared"] == len(rows) and not (ck["sym_differs"] or ck["res_differs"] or ck["only_old"] or ck["only_new"]))
        bent = json.loads(json.dumps(old))
        mine = [r for r in bent["rows"] if r["t"] in TIMES]
        mine[0]["sym"], mine[1]["res"][FREE] = "SPY000000C00000000", mine[1]["res"][FREE] + 0.5
        bent["rows"].remove(mine[2])
        (tmp / "bent.json").write_text(json.dumps(bent))
        ck2 = check(rows, tmp / "bent.json")
        ok("c. the check counts a changed symbol, a changed result and a missing row",
           (ck2["sym_differs"], ck2["res_differs"], ck2["only_new"], ck2["compared"], len(ck2["examples"]), ck2["max_diff"])
           == (1, 1, 1, len(rows) - 1, 2, 0.5) and not check(rows, tmp / "none.json")["found"])
        table, ver, md = report(rep)
        write_out(tmp / f"2024-03-01-{NAME}.json", final(rep, table, ver), md)
        got = replay(folder=tmp, cache_path=cache_path, old_path=old_path)
        ok("c. replay from the cache: zero differences, identical markdown",
           got is not None and (got["differ"], got["only_stored"], got["only_new"]) == (0, 0, 0) and got["same_md"]
           and got["same_rest"] and got["rows"] == len(rows), f"{got}")
        again = replay(write=True, folder=tmp, cache_path=cache_path, old_path=old_path)
        ok("c. --write rewrites the same bytes",
           again == got and (tmp / f"2024-03-01-{NAME}.md").read_text() == md
           and (tmp / f"2024-03-01-{NAME}.json").read_text() == json.dumps(final(rep, table, ver), ensure_ascii=False) + "\n")
        ok("c. the report has every section and one of the fixed headlines",
           all(x in md for x in ("## 先看", "## 表 A", "## 按读法", "## 表 B", "## 稳健性检查", "## 不足", "**对得上。**"))
           and ver["headline"] in (A_LOWER, C_SMALL) and set(ver["entries"]) == set(TIMES))
        (tmp / f"2024-03-01-{NAME}.json").unlink()
        (tmp / f"2024-03-01-{NAME}.md").unlink()
        made = replay(write=True, folder=tmp, cache_path=cache_path, old_path=old_path)
        ok("c. with no stored result, --replay --write builds the same files from the cache alone",
           replay(folder=tmp, cache_path=tmp / "none.json") is None and made["rows"] == len(rows)
           and (tmp / f"2024-03-01-{NAME}.md").read_text() == md
           and (tmp / f"2024-03-01-{NAME}.json").read_text() == json.dumps(final(rep, table, ver), ensure_ascii=False) + "\n")
        live = next(r for r in rows if r["res"][FREE]["hold"] > -1)
        bent_cache = json.loads(cache_path.read_text())
        bent_cache["series"][live["sym"]]["c"][SLOT[live["diag"]["at"]]] *= 2
        (tmp / "bent-cache.json").write_text(pack(bent_cache))
        got = replay(folder=tmp, cache_path=tmp / "bent-cache.json", old_path=old_path)
        ok("c. replay notices a changed cache", got["differ"] >= 1 and not got["same_md"], f"{got['differ']} rows differ")
        small = json.loads(pack(cache, limit=1000))
        rows2 = rows_from(small)
        ok("c. over the size limit the volumes are left out and the results stay",
           small["has_v"] is False and all("v" not in s for s in small["series"].values())
           and [r["res"] for r in rows2] == [r["res"] for r in rows] and all(r["diag"]["touch_v"] is None for r in rows2)
           and json.loads(pack(cache))["has_v"] is True and any(r["diag"]["touch_v"] is not None for r in rows))
    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} failed" + (f" ({'; '.join(fails)})" if fails else ""))
    return 1 if fails else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--selftest" in args:
        return selftest()
    if "--replay" in args:
        got = replay(write="--write" in args)
        if got is None:
            print(f"没有找到 research/*-{NAME}.json 或缓存 {CACHE}")
            return 1
        print(f"{got['file']}：重算 {got['rows']} 行；和存下来的不一样的 {got['differ']} 行，只在存档里的 {got['only_stored']} 行，"
              f"只在重算里的 {got['only_new']} 行。")
        print(f"表、读法、核对（json 里除了 rows 的部分）一样：{'是' if got['same_rest'] else '否'}")
        print(f"重建的 markdown 和存下来的一样：{'是' if got['same_md'] else '否'}")
        print(f"读法：{got['verdict']}")
        if "--write" in args:
            print("已按重算的结果重写 .json 和 .md。")
            return 0
        return 0 if got["same_md"] and got["same_rest"] and not (got["differ"] or got["only_stored"] or got["only_new"]) else 1
    from hero.alpaca import Alpaca
    before = CACHE.stat().st_mtime_ns if CACHE.exists() else None
    try:
        rep = run(Alpaca())
        table, ver, md = report(rep)
        save(NAME, final(rep, table, ver), md)
    except Exception:
        if not CACHE.exists() or CACHE.stat().st_mtime_ns == before:
            raise   # the fetch itself failed: nothing new to keep
        # The bars are already in the cache: keep the run green so the workflow commits them, and say so loudly.
        traceback.print_exc()
        print(f"REPORT FAILED after the cache was written ({CACHE}); nothing was saved as research/*-{NAME}.*. "
              "Fix report() and build the result offline from the cache: --replay --write.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
