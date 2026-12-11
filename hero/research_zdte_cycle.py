"""SPY same-day options: the trailed half is watched every minute in the replay, every ten minutes by the engine.
How much does that lift the replay? (daily experiment 6, 12-10 evening; notes/experiments.md, 待做 0)

The live sell rule of the two near ledgers: half at 3x the cost, the other half sold once it has doubled and then
fallen 40% off its best, else at 15:30. The replay (research_zdte_spike.play, copied from research_zdte_cost.play_cost)
checks the trailed half on EVERY one-minute close. The engine (hero/sleeves.py, exit_reason) looks once per ten-minute
cycle, and its best_bid is only the best of the prices those cycles saw. Here the same trades as last night -- SPY,
every trading day since 2024-02-01, entries at 09:45 and 10:00, the same contracts and the same entry bar (up to
WITHIN minutes late) -- are replayed with the trailed half in two versions:

  每分钟    (the replay as it is) every traded minute after the entry; best = highest close so far; armed once a
            close is >= 2x cost; armed and close <= 0.6 x best: sold at that close less the sell cost; else the last
            close up to 15:30 (hold).
  每 P 分钟 (the one to measure is P = 10) only the grid nominal entry + k + P*j (j >= 0) is looked at; grid points
            at or before the actual entry bar are skipped; a grid minute without a trade sees the latest trade after
            the entry and before that moment (none yet: skipped); best, "doubled" and the 40% fall use only the prices
            seen on the grid; sold at the price seen less the sell cost; never sold: hold, as above.

The 3x half is the same in both (last night's 甲: one minute close >= 3x books +2.0; the engine rests that half as a
limit order at the broker, it does not wait for a cycle). Costs: none, 5% a side, and the measured 0.6% a side by
straight-line interpolation per trade, as in research_zdte_spike.

The reading was fixed in notes/experiments.md before any data and is applied mechanically: live sell method, 0.6% a
side, per entry -- the ten-minute mean lower than the every-minute mean by 3 points or more (either entry) -> the
"near 薄正" numbers must be restated on the ten-minute version; otherwise -> "影响不大". First the every-minute
version must equal research/2026-12-10-zdte-spike.json row by row at both costs; if it does not, no reading.

Everything is computed from research/cache/zdte-minutes-spy.json; no network, no keys. Exploration grade, record only.

Run: python3 -m hero.research_zdte_cycle             recompute, write research/2026-12-11-zdte-cycle.{json,md}
     python3 -m hero.research_zdte_cycle --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_zdte_cycle --selftest  offline checks on hand-made and random minute series
"""

from __future__ import annotations

import json
import random
import statistics
import sys
from pathlib import Path

from hero import robust
from hero.research_zdte_spike import (C, CACHE, CLOCK, COST, COSTS, FREE, LIVE, SLOT, SLOTS, STEP, TIMES, WITHIN,
                                      arrays, hhmm, key, mk, plain, play, side, synth, write_out)

ROOT = Path(__file__).resolve().parent.parent
DAY, NAME = "2026-12-11", "zdte-cycle"          # the page's date is fixed, so a rerun writes the same bytes
PATH = ROOT / "research" / f"{DAY}-{NAME}.json"
SPIKE = ROOT / "research" / "2026-12-10-zdte-spike.json"
PERIOD = 10                     # the engine's cycle, minutes
OFFSETS = tuple(range(PERIOD))  # k: 0 is the judged grid (first look = entry + 10), 1..9 are description
OTHER = (5, 30)                 # other periods, description only
ON_TEN = {"09:45": 5, "10:00": 0}   # the offset that puts the grid on :00, :10, ... (where the engine's cycles start)
NEED_POINTS = 3.0               # the fixed reading (1 point = 0.01 per $1)
A_LOWER = "每 10 分钟版低 3 个点以上：near 薄正的数要按每 10 分钟版重报"
C_SMALL = "差不到 3 个点或更高：影响不大"
NO_READ = "每分钟版和昨晚的文件对不上：先查，不读结论"


# ---- one trade ----
def grid(entry: str, period: int, offset: int = 0) -> list[int]:
    """Clock slots nominal entry + offset + period * j (j >= 0) up to 15:30, without the entry minute itself."""
    e = SLOT[entry]
    return [g for g in range(e + offset, SLOTS, period) if g > e]


def walk(s: dict, entry: str, buy: float, sell: float, period: int | None = None, offset: int = 0) -> dict | None:
    """The trailed half per $1, looked at every traded minute (period None) or on a grid, plus the live rule built on
    it. Each look uses only prices at or before its own minute."""
    c, h = s["c"], s["h"]
    e = SLOT[entry]
    i0 = next((i for i in range(e, min(e + WITHIN + 1, SLOTS)) if c[i] is not None), None)
    if i0 is None or c[i0] <= 0:
        return None
    cost = side(c[i0], buy, +1)
    idx = [i for i in range(i0 + 1, SLOTS) if c[i] is not None]
    out = lambda px: side(px, sell, -1) / cost - 1
    last = idx[-1] if idx else None
    hold = out(c[last]) if idx else -1.0
    looks, skipped = [], 0          # (the minute of the look, the slot whose close it sees)
    if period is None:
        looks = [(i, i) for i in idx]
    else:
        p, seen = 0, None
        for g in grid(entry, period, offset):
            if g <= i0:
                continue            # at or before the actual entry bar
            while p < len(idx) and idx[p] <= g:
                seen, p = idx[p], p + 1
            if seen is None:
                skipped += 1        # nothing has traded since the entry
            else:
                looks.append((g, seen))
    trail, best, armed, hit = hold, 0.0, False, None
    for g, i in looks:
        x = c[i]
        best = max(best, x)
        armed = armed or x >= 2 * cost
        if armed and x <= 0.6 * best:
            trail, hit = out(x), (g, i)
            break
    line = 3 * cost
    above = any(c[i] >= line for i in idx)
    high = any(h[i] is not None and h[i] >= line for i in idx)
    take3 = 2.0 if above else hold      # 甲, the way play_cost writes it
    early = hit is not None and hit[0] < last   # a fall seen on the day's last price is the same as holding to 15:30
    px = c[hit[1]] if hit else (c[last] if idx else None)
    return {"trail": round(trail, 4), "hold": round(hold, 4),
            "live": round((take3 + trail) / 2 if take3 == 2.0 else trail, 4),
            "live_high": round((2.0 + trail) / 2 if high else trail, 4), "take": take3 == 2.0,
            "at": i0, "sold": hit[0] if early else None, "sold_stale": bool(early and hit[1] != hit[0]),
            "x": round(px / c[i0], 4) if px is not None else None,
            "looks": len(looks), "stale": sum(g != i for g, i in looks), "skipped": skipped,
            "looks_live": sum(g <= last for g, _ in looks), "stale_live": sum(g != i and g <= last for g, i in looks)}


def row(day: str, t: str, kind: str, sym: str, s: dict) -> dict | None:
    """One (day, entry): both versions at both costs, the other grids' live result, and what happened at no cost."""
    res = {}
    for buy, sell, _ in COSTS:
        m = walk(s, t, buy, sell)
        if m is None:
            return None
        g = {k: walk(s, t, buy, sell, PERIOD, k) for k in OFFSETS}
        o = {p: walk(s, t, buy, sell, p) for p in (1,) + OTHER}
        pick_ = lambda w: {x: w[x] for x in ("trail", "live", "live_high")}
        res[key(buy, sell)] = {"min": {**pick_(m), "hold": m["hold"]}, "grid": pick_(g[0]), "take": m["take"],
                               "k": [g[k]["live"] for k in OFFSETS], "p": {str(p): o[p]["live"] for p in o},
                               "p1_trail": o[1]["trail"]}
    m, g = walk(s, t, 0.0, 0.0), walk(s, t, 0.0, 0.0, PERIOD, 0)
    clock = lambda i: None if i is None else CLOCK[i]
    diag = {"at": CLOCK[m["at"]], "min_sold": clock(m["sold"]), "min_x": m["x"], "grid_sold": clock(g["sold"]),
            "grid_x": g["x"], "grid_sold_stale": g["sold_stale"], **{x: g[x] for x in ("looks", "stale", "skipped",
                                                                                       "looks_live", "stale_live")}}
    return {"day": day, "t": t, "kind": kind, "sym": sym, "res": res, "diag": diag}


def rows_from(cache: dict) -> list[dict]:
    """Every (day, entry) the cache can replay, in day order (the same conditions as research_zdte_spike.rows_from)."""
    rows = []
    for day in sorted(cache["days"]):
        d = cache["days"][day]
        for t in TIMES:
            sym = d["pick"].get(t)
            s = cache["series"].get(sym) if sym else None
            if s and t in d["spot"]:
                r = row(day, t, "C" if d["spot"][t] >= d["o"] else "P", sym, s)
                if r:
                    rows.append(r)
    return rows


# ---- the check against last night's file ----
def check(rows: list[dict], path: Path = SPIKE) -> dict:
    """The every-minute version against the stored rows: the live result (甲) and the trailed half at both costs must
    be equal to four decimals. 丙's live result and hold are compared as well and counted apart."""
    out = {"file": path.name, "found": False, "compared": 0, "values": 0, "differ": 0, "sym_differs": 0, "only_old": 0,
           "only_new": 0, "extra_differ": 0, "mean_gap": None, "examples": [], "ok": False}
    try:
        stored = json.loads(path.read_text())
    except Exception:
        return out
    theirs = {(r["day"], r["t"]): r for r in stored["rows"]}
    mine = {(r["day"], r["t"]): r for r in rows}
    both = sorted(set(theirs) & set(mine))
    out.update(found=True, compared=len(both), only_old=len(set(theirs) - set(mine)), only_new=len(set(mine) - set(theirs)))
    for k in both:
        a, b = theirs[k], mine[k]
        bad = extra = False
        if a["sym"] != b["sym"]:
            out["sym_differs"] += 1
            bad = True
        for ck in (FREE, COST):
            x, y = a["res"].get(ck), b["res"][ck]["min"]
            out["values"] += 2
            bad = bad or x is None or x["close"][LIVE] != y["live"] or x["trail"] != y["trail"]
            extra = extra or x is None or x["high"][LIVE] != y["live_high"] or x["hold"] != y["hold"]
        out["differ"] += bad
        out["extra_differ"] += extra
        if bad and len(out["examples"]) < 10:
            out["examples"].append({"day": k[0], "t": k[1], "old_sym": a["sym"], "new_sym": b["sym"]})
    gaps = []
    for t in TIMES:     # the stored table's mean at 0.6% against the mean recomputed here
        old = (stored.get("table", {}).get("A", {}).get(f"{t}|{LIVE}|close") or {}).get("c")
        new = [at_c(r, "min", "live") for r in rows if r["t"] == t]
        if old is not None and new:
            gaps.append(abs(old - statistics.mean(new)))
    out["mean_gap"] = max(gaps) if len(gaps) == len(TIMES) else None
    out["ok"] = bool(both) and not (out["differ"] or out["only_old"] or out["only_new"])
    return out


# ---- numbers ----
def interp(a: float, b: float, c: float = C) -> float:
    """One trade at cost c a side, on the straight line between its two cost levels (an approximation)."""
    return a + c / STEP * (b - a)


def at_c(r: dict, ver: str, what: str) -> float:
    return interp(r["res"][FREE][ver][what], r["res"][COST][ver][what])


def at_k(r: dict, k: int) -> float:
    return interp(r["res"][FREE]["k"][k], r["res"][COST]["k"][k])


def at_p(r: dict, p: int) -> float:
    return interp(r["res"][FREE]["p"][str(p)], r["res"][COST]["p"][str(p)])


def levels(mine: list[dict], ver: str, what: str) -> dict:
    at = [at_c(r, ver, what) for r in mine]
    return {"free": statistics.mean(r["res"][FREE][ver][what] for r in mine), "c": statistics.mean(at),
            "cost": statistics.mean(r["res"][COST][ver][what] for r in mine), "median_c": statistics.median(at)}


def differ(mine: list[dict]) -> dict:
    """Days whose trailed half differs between the two versions, at no cost, split by who sold."""
    def group(rs: list[dict]) -> dict:
        m, g = [r["diag"]["min_x"] for r in rs], [r["diag"]["grid_x"] for r in rs]
        gap = [r["res"][FREE]["grid"]["trail"] - r["res"][FREE]["min"]["trail"] for r in rs]
        mean, med = (lambda xs: statistics.mean(xs) if xs else None), (lambda xs: statistics.median(xs) if xs else None)
        return {"n": len(rs), "min_x_mean": mean(m), "min_x_median": med(m), "grid_x_mean": mean(g),
                "grid_x_median": med(g), "grid_better": sum(x > 0 for x in gap), "grid_worse": sum(x < 0 for x in gap),
                "gap_mean": mean(gap)}
    diff = [r for r in mine if r["res"][FREE]["grid"]["trail"] != r["res"][FREE]["min"]["trail"]]
    sold = lambda r, v: r["diag"][f"{v}_sold"] is not None
    return {"n": len(mine), "differ": len(diff), "all": group(diff),
            "min_only": group([r for r in diff if sold(r, "min") and not sold(r, "grid")]),
            "grid_only": group([r for r in diff if sold(r, "grid") and not sold(r, "min")]),
            "both": group([r for r in diff if sold(r, "min") and sold(r, "grid")]),
            "min_sold": sum(sold(r, "min") for r in mine), "grid_sold": sum(sold(r, "grid") for r in mine)}


def tables(rows: list[dict], end: str) -> dict:
    judge, offs, periods, hi, half, split, diff, stale, rb = {}, {}, {}, {}, {}, {}, {}, {}, {}
    for t in TIMES:
        mine = [r for r in rows if r["t"] == t]
        if not mine:
            continue
        judge[t] = {"n": len(mine), "min": levels(mine, "min", "live"), "grid": levels(mine, "grid", "live")}
        ks = [statistics.mean(at_k(r, k) for r in mine) for k in OFFSETS]
        offs[t] = {"k": ks, "min": min(ks), "max": max(ks), "mean": statistics.mean(ks), "on_ten": ON_TEN[t],
                   "below": sum(x < judge[t]["min"]["c"] for x in ks),
                   "lower_3": sum((x - judge[t]["min"]["c"]) * 100 <= -NEED_POINTS for x in ks)}
        periods[t] = {str(p): statistics.mean(at_p(r, p) for r in mine) for p in (1,) + OTHER}
        periods[t]["p1_differs"] = sum(r["res"][ck]["p"]["1"] != r["res"][ck]["min"]["live"]
                                       or r["res"][ck]["p1_trail"] != r["res"][ck]["min"]["trail"]
                                       for r in mine for ck in (FREE, COST))
        hi[t] = {"min": levels(mine, "min", "live_high"), "grid": levels(mine, "grid", "live_high")}
        half[t] = {"min": levels(mine, "min", "trail"), "grid": levels(mine, "grid", "trail")}
        split[t] = {}       # the trailed half alone, by whether the 3x half filled (甲, at no cost)
        for name, rs in (("take", [r for r in mine if r["res"][FREE]["take"]]), ("none", [r for r in mine if not r["res"][FREE]["take"]])):
            split[t][name] = {"n": len(rs), **{v: (statistics.mean(at_c(r, v, "trail") for r in rs) if rs else None)
                                               for v in ("min", "grid")}}
        diff[t] = differ(mine)
        tot = lambda x: sum(r["diag"][x] for r in mine)
        stale[t] = {"looks": tot("looks"), "stale": tot("stale"), "skipped": tot("skipped"),
                    "looks_live": tot("looks_live"), "stale_live": tot("stale_live"),
                    "sold": diff[t]["grid_sold"], "sold_stale": sum(r["diag"]["grid_sold_stale"] for r in mine)}
        rb[f"{t} 每 10 分钟"] = robust.summary([(r["day"], at_c(r, "grid", "live")) for r in mine], end)
        rb[f"{t} 每分钟"] = robust.summary([(r["day"], at_c(r, "min", "live")) for r in mine], end)
    return {"judge": judge, "offsets": offs, "periods": periods, "high": hi, "trail_half": half, "by_take": split, "differ": diff,
            "stale": stale, "robust": rb}


def verdict(judge: dict, ck: dict) -> dict:
    """The reading fixed beforehand; no reading unless the every-minute version matched last night's rows."""
    if not ck["ok"]:
        return {"c": C, "entries": {}, "headline": NO_READ}
    entries = {}
    for t, j in judge.items():
        d = (j["grid"]["c"] - j["min"]["c"]) * 100
        entries[t] = {"min": j["min"]["c"], "grid": j["grid"]["c"], "diff_points": d, "lower_3": d <= -NEED_POINTS}
    if not entries:
        return {"c": C, "entries": {}, "headline": "没有数据，判不了"}
    return {"c": C, "entries": entries, "headline": A_LOWER if any(e["lower_3"] for e in entries.values()) else C_SMALL}


def build(cache: dict, spike_path: Path = SPIKE) -> dict:
    rows = rows_from(cache)
    ck = check(rows, spike_path)
    table = tables(rows, cache["end"])
    return {"generated": DAY, "cache_generated": cache["generated"], "start": cache["start"], "end": cache["end"],
            "c": C, "period": PERIOD, "cache": f"research/cache/{CACHE.name}", "check": ck,
            "verdict": verdict(table["judge"], ck), "table": table, "rows": rows}


# ---- report ----
def pct(x, d: int = 1) -> str:
    return "—" if x is None else f"{x:+.{d}%}"


def num(x, unit: str = " 倍", d: int = 2) -> str:
    return "—" if x is None else f"{x:.{d}f}{unit}"


def check_lines(ck: dict) -> list[str]:
    if not ck["found"]:
        return [f"**读不到 `research/{ck['file']}`，没法核。{NO_READ}。**"]
    line = (f"每分钟版和 `research/{ck['file']}` 的 `rows` 逐行比（现行卖法的结果和回落那一半，不计成本、各 5% 两档，四位小数）："
            f"比了 {ck['compared']} 行（{ck['values']} 个数），不一样的 {ck['differ']} 行；"
            f"那边有这边没有的 {ck['only_old']} 行，这边有那边没有的 {ck['only_new']} 行。"
            f"顺带比的两样（丙口径的结果、拿到 15:30 的结果）不一样的 {ck['extra_differ']} 行。")
    if ck["mean_gap"] is not None:
        line += f"两个进场每边 {C:.1%} 的每笔平均和昨晚表 A 的甲相差最多 {ck['mean_gap']:.1e}。"
    return [("**对得上。**" if ck["ok"] else f"**{NO_READ}。**"), "", line]


def report(rep: dict) -> str:
    ck, tb, ver = rep["check"], rep["table"], rep["verdict"]
    out = [f"# 回落那一半：引擎每 10 分钟看一次，回放每分钟看——差多少（每日实验 6，线索）{rep['generated']}", "",
           "探索档，结果只当线索。只记录，不改交易、不改配置、不下单。", "",
           "## 先核：每分钟版和昨晚的文件对不对得上", ""] + check_lines(ck) + [""]
    if not ck["ok"]:
        return "\n".join(out + ["核不过，下面的表和结论都不出。前 10 行不一样的在 json 的 `check.examples`。", ""])
    j, n = tb["judge"], "、".join(f"{t} {tb['judge'][t]['n']} 天" for t in tb["judge"])
    out += ["## 问题、数据、读法", "",
            "- 问题：两本 near 的卖法是「一半到 3 倍成本止盈；另一半到过 2 倍以后，从最高价回落四成就卖，否则 15:30 卖」。"
            "回放对回落那一半是每一分钟的收盘价都看；引擎（`hero/sleeves.py` 的 `exit_reason`）每 10 分钟一轮才看一次，"
            "「最高价」也只记每轮看到的。这个差别让回放的数偏高多少？",
            f"- 数据：只用存下来的 `{rep['cache']}`（SPY 当天到期、离现价 0.3%，{rep['start']} 至 {rep['end']}，"
            f"和昨晚同一批合约、同样的进场价），能回放的：{n}。没有取新数据。",
            "- **每分钟版**（现在的回放，原样）：进场后每一根有成交的分钟线都看。"
            f"**每 {PERIOD} 分钟版**（今晚要量的）：只在名义进场时刻之后每满 {PERIOD} 分钟的那一刻看"
            "（09:45 进的看 09:55、10:05……15:25；10:00 进的看 10:10、10:20……15:30）；那一分钟没成交，就用进场之后、那一刻之前最近的一笔；"
            "「最高价」「到过 2 倍」只算这些时刻看到的价；回落到最高的六成以下就按看到的那个价卖。没卖的两个版本都按 15:30 前最后一笔卖。",
            "- 3 倍那一半两个版本共用（昨晚的甲口径：某一分钟收盘 ≥ 3 倍成本就按 +2.0 记），没有动。"
            f"成本：不计、买卖各 5%，每边 {C:.1%} 是每笔在两档之间按直线取的（近似）。",
            f"- 读法（事先写死在 `notes/experiments.md`，这里照做没有改）：现行卖法、每边 {C:.1%}，每 {PERIOD} 分钟版的每笔平均比每分钟版"
            f"低 {NEED_POINTS:g} 个点以上（任一个进场；1 个点 = 每 $1 的 0.01）→ near 薄正的数按每 {PERIOD} 分钟版重报；"
            "差不到 3 个点或更高 → 影响不大。", "",
            "## 判定表（现行卖法，每 $1 的每笔平均）", "",
            f"| 进场 | 版本 | 天数 | 不计成本 | 每边 {C:.1%}（插值） | 各 5% | 中位数（每边 {C:.1%}） |", "|---|---|---|---|---|---|---|"]
    for t in j:
        for v, name in (("min", "每分钟"), ("grid", f"每 {PERIOD} 分钟")):
            x = j[t][v]
            out.append(f"| {t} | {name} | {j[t]['n']} | {pct(x['free'])} | {pct(x['c'])} | {pct(x['cost'])} | {pct(x['median_c'])} |")
    out += ["", f"## 按读法（现行卖法、每边 {C:.1%}）", ""]
    for t, e in ver["entries"].items():
        out.append(f"- {t}：每分钟 {pct(e['min'])}，每 {PERIOD} 分钟 {pct(e['grid'])}，后者 − 前者 = {e['diff_points']:+.1f} 个点。")
    out += ["", f"**{ver['headline']}。**"]
    up = [t for t, e in ver["entries"].items() if e["diff_points"] > 0]
    if up:
        out.append(f"注意：{'、'.join(up)} 每 {PERIOD} 分钟版比每分钟版高，不是低（读法里「或更高」那一半）。")
    h, bt = tb["trail_half"], tb["by_take"]
    out += ["", "## 只描述、不拿来判", "",
            f"下面都是每边 {C:.1%}、现行卖法的每笔平均，除非另外写明。", "",
            "- 单看回落那一半（没有 3 倍那一半掺进来）：" + "；".join(
                f"{t} 每分钟 {pct(h[t]['min']['c'])}、每 {PERIOD} 分钟 {pct(h[t]['grid']['c'])}" for t in h)
            + "。按 3 倍那一半成没成交拆开（按不计成本时算成没成交），回落那一半的每笔平均：" + "；".join(
                f"{t} 成交的 {x['take']['n']} 天每分钟 {pct(x['take']['min'])}、每 {PERIOD} 分钟 {pct(x['take']['grid'])}，"
                f"没成交的 {x['none']['n']} 天每分钟 {pct(x['none']['min'])}、每 {PERIOD} 分钟 {pct(x['none']['grid'])}"
                for t, x in bt.items()) + "。成交的日子回落那一半只占整笔的一半，没成交的日子它就是整笔。",
            f"- **{PERIOD} 分钟的十个起点**（第一格 = 进场后 +{PERIOD}、+1 … +9 分钟，之后每 {PERIOD} 分钟；判定用的是「+{PERIOD}」那一列）：", "",
            "| 进场 | " + " | ".join(f"+{k or PERIOD}" for k in OFFSETS) + " | 最小 | 最大 | 十个平均 | 每分钟版 |",
            "|---|" + "---|" * (len(OFFSETS) + 4)]
    for t, o in tb["offsets"].items():
        cells = [(f"**{pct(x)}**" if k == o["on_ten"] else pct(x)) for k, x in enumerate(o["k"])]
        out.append(f"| {t} | " + " | ".join(cells) + f" | {pct(o['min'])} | {pct(o['max'])} | {pct(o['mean'])} | {pct(j[t]['min']['c'])} |")
    out += ["", "  加粗的是落在整十分（:00、:10……，引擎每轮开始的钟点）的那个起点："
            + "；".join(f"{t} 是 +{o['on_ten'] or PERIOD}（{pct(o['k'][o['on_ten']])}）" for t, o in tb["offsets"].items())
            + "。十个起点里比每分钟版低的：" + "、".join(f"{t} {o['below']} 个" for t, o in tb["offsets"].items())
            + "；低 3 个点以上的：" + "、".join(f"{t} {o['lower_3']} 个" for t, o in tb["offsets"].items()) + "。",
            "- 换个间隔（第一格 = 进场 + 间隔）：" + "；".join(
                f"{t} 每 5 分钟 {pct(p['5'])}、每 {PERIOD} 分钟 {pct(j[t]['grid']['c'])}、每 30 分钟 {pct(p['30'])}"
                for t, p in tb["periods"].items())
            + "。间隔取 1 分钟时和每分钟版不一样的有 "
            + f"{sum(p['p1_differs'] for p in tb['periods'].values())} 个（应当是 0）。",
            "- 3 倍那一半换成丙口径（某一分钟最高价 ≥ 3 倍就按 +2.0，接近实盘挂单）：" + "；".join(
                f"{t} 每分钟 {pct(x['min']['c'])}、每 {PERIOD} 分钟 {pct(x['grid']['c'])}"
                f"（差 {(x['grid']['c'] - x['min']['c']) * 100:+.1f} 个点）" for t, x in tb["high"].items()) + "。",
            "- **两个版本回落那一半结果不一样的日子**（不计成本；「卖了」= 在当天最后一笔成交之前就卖掉）：", "",
            "| 进场 | 组 | 天数 | 每分钟版卖在成本的几倍：平均 / 中位数 | 每 10 分钟版：平均 / 中位数 | 10 分钟版更好 / 更差的天数 | 回落那一半平均差（10 分钟 − 每分钟） |",
            "|---|---|---|---|---|---|---|"]
    groups = (("all", "不一样的，合计"), ("min_only", "每分钟版卖了、10 分钟版拿到 15:30"),
              ("grid_only", "10 分钟版卖了、每分钟版拿到 15:30"), ("both", "两边都卖、价不同"))
    for t, d in tb["differ"].items():
        for g, name in groups:
            x = d[g]
            out.append(f"| {t} | {name} | {x['n']} | {num(x['min_x_mean'])} / {num(x['min_x_median'])} | "
                       f"{num(x['grid_x_mean'])} / {num(x['grid_x_median'])} | {x['grid_better']} / {x['grid_worse']} | {pct(x['gap_mean'])} |")
    out += ["", "  " + "；".join(f"{t} {d['n']} 天里不一样的 {d['differ']} 天（每分钟版卖了 {d['min_sold']} 天，10 分钟版卖了 {d['grid_sold']} 天）"
                                 for t, d in tb["differ"].items())
            + "。没卖的那一边，倍数按 15:30 前最后一笔算。「10 分钟版卖了、每分钟版没卖」按做法不会有："
            "每分钟版看到的价包含 10 分钟版看到的每一个，只会更早卖。",
            "- 数据稀不稀（每 10 分钟版，各格点）：" + "；".join(
                f"{t} 一共看了 {s['looks']} 次，其中 {s['stale']} 次（{s['stale'] / s['looks']:.1%}）那一分钟没成交、用的是之前最近一笔"
                f"（只算当天最后一笔成交之前的格点：{s['stale_live']} / {s['looks_live']} = {s['stale_live'] / s['looks_live']:.1%}）；"
                f"进场后还没有成交、跳过的 {s['skipped']} 次；{s['sold']} 次卖出里按旧价卖的 {s['sold_stale']} 次"
                for t, s in tb["stale"].items()) + "。", "",
            robust.table(tb["robust"], f"稳健性检查（现行卖法，每边 {C:.1%} 插值；每 {PERIOD} 分钟版和每分钟版并排）"),
            f"「提醒」列是 `hero.robust` 原样给的，平均为正不等于站得住；「多付成本后」是在每边 {C:.1%} 上再各加 5%。", "",
            "## 不足", "",
            "- 缓存里没有买卖报价，用的是成交价；引擎看的是买价。买价比成交价低，便宜的合约差得更多，「回落四成」在实盘可能更早触发、卖得更低——这一条这次还是量不了。",
            "- 引擎每轮实际看的时刻比整十分晚一两分钟（触发、取报价都要时间），而且每天不一样；这里用的是格点那一分钟的收盘成交价。十个起点那张表就是为了看这个。",
            "- 3 倍那一半没动，两个版本共用甲口径；只买得起一张的日子没有「一半」，这里没有拆。",
            "- 格点那一分钟没成交时用的是之前最近一笔成交价；引擎那一刻看到的是当时的买价，不是旧成交价。",
            "- 按看到的价扣成本算卖出；引擎是看到以后才下市价单，成交价可能更差。",
            f"- 每边 {C:.1%} 是在两档成本之间按直线取的近似（翻倍、3 倍的线随买入成本变，成本每边至少一分钱）。",
            "- 只有 SPY 一个标的、离现价 0.3% 一档、两个进场时刻（09:45 是代替 near-1000）；半天市那几天 13:00 以后没有成交，格点看到的都是旧价。",
            "- 探索档：读法只有一条，其余的切法都是描述。两个版本平均数的差里，少数几天的大数占的份量很重"
            "（看上面各组的平均和中位数差多远、稳健性表里「去掉最好 3 笔」那一列）。", "",
            f"每一行（日期、进场、合约、两个版本 × 两档成本、十个起点、各间隔、卖出时刻和倍数）在 `research/{rep['generated']}-{NAME}.json`；"
            "重算：`python3 -m hero.research_zdte_cycle --check`。", ""]
    return "\n".join(out)


# ---- running ----
def compute(cache_path: Path = CACHE, spike_path: Path = SPIKE) -> tuple[dict, str, str]:
    """The result, and the exact text of the two files."""
    rep = build(json.loads(cache_path.read_text()), spike_path)
    return rep, json.dumps(rep, ensure_ascii=False) + "\n", report(rep)


# ---- self-test (hand-made and random minute series, no network) ----
def selftest() -> int:
    fails: list[str] = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'PASS' if cond else 'FAIL'}  {name}{'  ' + note if note else ''}")
        if not cond:
            fails.append(name)

    names = lambda t, p, k=0: [CLOCK[g] for g in grid(t, p, k)]
    a, b = names("09:45", 10), names("10:00", 10)
    ok("a. the judged grid: 09:45 looks at 09:55 .. 15:25, 10:00 at 10:10 .. 15:30",
       (a[0], a[1], a[-1], len(a)) == ("09:55", "10:05", "15:25", 34) and (b[0], b[1], b[-1], len(b)) == ("10:10", "10:20", "15:30", 33))
    ok("a. offsets and other periods", names("09:45", 10, 5)[:2] == ["09:50", "10:00"] and names("09:45", 10, 5)[-1] == "15:30"
       and names("10:00", 10, 9)[0] == "10:09" and names("10:00", 30)[:2] == ["10:30", "11:00"]
       and names("10:00", 5)[0] == "10:05" and names("10:00", 1)[0] == "10:01" and len(names("10:00", 1)) == 330)

    z = lambda pts, buy=0.0, sell=0.0, p=10, k=0, t="10:00": walk(arrays(mk(pts)), t, buy, sell, p, k)
    m = lambda pts, buy=0.0, sell=0.0, t="10:00": walk(arrays(mk(pts)), t, buy, sell)
    r4 = lambda x: round(x, 4)

    pts = {"10:00": 1.0, "10:03": 2.6, "10:05": 1.5, "10:10": 1.5, "10:20": 1.4, "15:30": 0.5}
    g, e = z(pts), m(pts)
    ok("b1. a double and a fall between two looks: every minute sells, the grid never arms",
       (e["trail"], e["sold"], e["x"]) == (0.5, SLOT["10:05"], 1.5) and (g["trail"], g["sold"], g["x"]) == (-0.5, None, 0.5)
       and g["looks"] == 33 and g["skipped"] == 0)
    pts = {"10:00": 1.0, "10:05": 2.2, "10:10": 1.9, "10:20": 1.0, "15:30": 0.8}
    g, e = z(pts), m(pts)
    ok("b2. 'doubled' counts only on prices the grid saw", (e["trail"], e["sold"]) == (0.0, SLOT["10:20"])
       and (g["trail"], g["sold"]) == (-0.2, None))
    pts = {"10:00": 1.0, "10:10": 2.0, "10:15": 4.0, "10:20": 2.3, "10:30": 1.2, "15:30": 3.0}
    g, e = z(pts), m(pts)
    ok("b3. the best is only the best seen on the grid: both sell, at different prices",
       (e["trail"], e["sold"], e["x"]) == (1.3, SLOT["10:20"], 2.3) and (g["trail"], g["sold"], g["x"]) == (0.2, SLOT["10:30"], 1.2))
    pts = {"10:00": 1.0, "10:07": 2.5, "10:15": 1.4, "10:25": 1.6, "15:30": 3.0}
    g, e = z(pts), m(pts)
    ok("b4. a grid minute without a trade sees the latest trade before it (and sells at it)",
       (g["trail"], g["sold"], g["sold_stale"], g["x"]) == (0.4, SLOT["10:20"], True, 1.4)
       and (g["looks"], g["stale"], g["looks_live"], g["stale_live"]) == (33, 32, 33, 32)
       and (e["trail"], e["sold"]) == (0.4, SLOT["10:15"]))
    g = z({"10:00": 1.0, "10:12": 2.4, "10:30": 1.2, "11:00": 2.0})
    ok("b5. nothing traded since the entry: that look is skipped; looks after the day's last trade are counted apart",
       g["skipped"] == 1 and g["looks"] == 32 and (g["trail"], g["sold"]) == (0.2, SLOT["10:30"])
       and (g["stale"], g["looks_live"], g["stale_live"]) == (30, 5, 3))
    g = z({"10:00": 1.0, "10:10": 2.4, "10:20": 1.2, "15:30": 2.0}, t="10:00")
    late = z({"10:03": 1.0, "10:10": 2.4, "10:20": 1.2, "15:30": 2.0})
    ok("b6. the grid hangs on the nominal entry, not on the late entry bar",
       late["at"] == SLOT["10:03"] and (late["trail"], late["sold"]) == (g["trail"], g["sold"]) == (0.2, SLOT["10:20"]))
    late = z({"10:05": 1.0, "10:13": 2.4, "10:23": 1.2, "15:30": 2.0}, k=3)
    ok("b6. a grid point at or before the entry bar is skipped (k=3, entry bar 10:05: first look 10:13)",
       late["looks"] == 32 and (late["trail"], late["sold"]) == (0.2, SLOT["10:23"])
       and z({"10:06": 1.0, "10:10": 3.0}) is None and m({"10:06": 1.0}) is None)
    pts = {"10:00": 1.0, "10:10": 2.5, "10:20": 1.4, "15:30": 3.3}
    g = z(pts, 0.05, 0.05)
    ok("b7. at 5% a side: the lines move with the cost, the sale pays the sell cost, the 3x half is the every-minute one",
       g["trail"] == r4(1.4 * 0.95 / 1.05 - 1) and g["live"] == r4((2.0 + 1.4 * 0.95 / 1.05 - 1) / 2)
       and z(pts)["live"] == 1.2 and z({"10:00": 1.0, "10:10": 2.05, "10:20": 1.2, "15:30": 1.0}, 0.05, 0.05)["sold"] is None)
    g = z({"10:00": 1.0, "10:10": 2.5, "10:20": (1.4, 3.1), "15:30": 2.9})
    ok("b8. 丙 takes the high, 甲 the close", (g["live"], g["live_high"], g["trail"]) == (0.4, 1.2, 0.4))
    pts = {"10:00": 1.0, "10:10": 2.5, "10:40": 1.4, "10:41": 2.6, "10:50": 2.6, "15:30": 2.6}
    ok("b9. every 30 minutes misses a dip that every 10 and every 5 minutes catch",
       z(pts, p=30)["sold"] is None and z(pts)["sold"] == SLOT["10:40"] and z(pts, p=5)["sold"] == SLOT["10:40"])
    g, e = z({"10:00": 1.0, "10:10": 2.5, "15:30": 1.0}), m({"10:00": 1.0, "10:10": 2.5, "15:30": 1.0})
    ok("b10. a fall seen only on the day's last price is holding to 15:30, in both versions",
       g["sold"] is None and e["sold"] is None and g["trail"] == e["trail"] == g["hold"] == 0.0)
    g = z({"09:45": 1.0, "09:50": 2.5, "10:00": 1.4, "15:30": 3.0}, k=5, t="09:45")
    ok("b11. 09:45 with offset 5 looks on the ten", (g["trail"], g["sold"]) == (0.4, SLOT["10:00"]))
    ok("b12. no trade after the entry: -1 in both", z({"10:00": 1.0})["trail"] == m({"10:00": 1.0})["trail"] == -1.0)

    # (c) random paths: every minute equals research_zdte_spike.play; period 1 equals every minute; the grid never
    # sells before the every-minute version; no look reads past its own minute
    rnd = random.Random(20261210)
    n = bad_play = bad_p1 = early = peek = sold_m = sold_g = both_diff = 0
    for _ in range(300):
        mins = {hhmm(mm): bar for mm, bar in synth(rnd).items()}
        s = arrays(mins)
        for t in TIMES:
            for buy, sell in ((0.0, 0.0), (0.05, 0.05)):
                e, want = walk(s, t, buy, sell), play(s, t, buy, sell)
                if e is None or want is None:
                    bad_play += (e is None) != (want is None)
                    continue
                n += 1
                w = want["res"]
                bad_play += not (e["trail"] == w["trail"] and e["hold"] == w["hold"] and e["live"] == w["close"][LIVE]
                                 and e["live_high"] == w["high"][LIVE])
                one = walk(s, t, buy, sell, 1)
                bad_p1 += not all(one[x] == e[x] for x in ("trail", "live", "live_high", "sold", "x"))
                for k in OFFSETS:
                    g = walk(s, t, buy, sell, PERIOD, k)
                    early += g["sold"] is not None and (e["sold"] is None or e["sold"] > g["sold"])
                    if g["sold"] is not None:   # blank everything after the sale: the result must not move
                        cut = {"c": s["c"][:g["sold"] + 1] + [None] * (SLOTS - g["sold"] - 1), "h": s["h"], "v": s["v"]}
                        cut["c"][-1] = s["c"][-1] if s["c"][-1] is not None else 0.01
                        peek += walk(cut, t, buy, sell, PERIOD, k)["trail"] != g["trail"]
                    if k == 0:
                        sold_m += e["sold"] is not None
                        sold_g += g["sold"] is not None
                        both_diff += g["sold"] is not None and g["trail"] != e["trail"]
    ok("c. every minute equals research_zdte_spike.play (trail, hold, 甲, 丙)", bad_play == 0 and n >= 800, f"{n} replays, {bad_play} differ")
    ok("c. period 1 equals every minute", bad_p1 == 0, f"{bad_p1} differ")
    ok("c. the grid never sells before the every-minute version; a sale does not depend on later prices",
       early == 0 and peek == 0, f"{early} earlier, {peek} moved")
    ok("c. the random paths cover the branches", min(sold_m, sold_g, both_diff) >= 20 and sold_m > sold_g,
       f"{sold_m} every-minute sales, {sold_g} grid sales, {both_diff} grid sales at another price")

    # (d) the whole page from a small made-up cache: the check, a broken check, the same bytes twice
    rnd = random.Random(7)
    cache = {"generated": "2024-03-02", "start": "2024-02-01", "end": "2024-03-01", "days": {}, "series": {}}
    for d in range(1, 29):
        day, sym = f"2024-02-{d:02d}", f"SPY2402{d:02d}C00500000"
        cache["series"][sym] = arrays({hhmm(mm): bar for mm, bar in synth(rnd).items()})
        cache["days"][day] = {"o": 500.0, "spot": {"09:45": 501.0, "10:00": 499.0}, "pick": {"09:45": sym, "10:00": sym}}
    rows = rows_from(cache)
    old = []
    for r in rows:
        s, res = cache["series"][r["sym"]], {}
        for buy, sell, _ in COSTS:
            res[key(buy, sell)] = play(s, r["t"], buy, sell)["res"]
        old.append({"day": r["day"], "t": r["t"], "sym": r["sym"], "res": res})
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        good, bent = Path(tmp) / "good.json", Path(tmp) / "bent.json"
        good.write_text(json.dumps({"rows": old}))
        ck = check(rows, good)
        ok("d. the check passes on rows made by research_zdte_spike.play",
           ck["ok"] and ck["compared"] == len(rows) >= 40 and ck["differ"] == 0 and ck["extra_differ"] == 0, f"{len(rows)} rows")
        twisted = json.loads(json.dumps(old))
        twisted[0]["res"][FREE]["trail"] += 0.0001
        twisted[1]["res"][COST]["close"][LIVE] += 0.0001
        bent.write_text(json.dumps({"rows": twisted[:-1]}))
        ck2 = check(rows, bent)
        ok("d. the check counts two changed rows and a missing one, and then there is no reading",
           (ck2["differ"], ck2["only_new"], ck2["ok"]) == (2, 1, False) and not check(rows, Path(tmp) / "none.json")["found"]
           and build(cache, bent)["verdict"]["headline"] == NO_READ and "## 判定表" not in report(build(cache, bent)))
        rep = build(cache, good)
        md = report(rep)
        ok("d. the page has every section, one fixed headline, and is the same on a second run",
           all(x in md for x in ("## 先核", "**对得上。**", "## 判定表", "## 按读法", "## 只描述", "## 稳健性检查", "## 不足"))
           and rep["verdict"]["headline"] in (A_LOWER, C_SMALL) and set(rep["verdict"]["entries"]) == set(TIMES)
           and report(build(cache, good)) == md and json.dumps(build(cache, good)) == json.dumps(rep)
           and plain(rep) == json.loads(json.dumps(rep, ensure_ascii=False)))
        t0 = rep["table"]
        mine = [r for r in rows if r["t"] == "10:00"]
        ok("d. the tables hang together",
           abs(t0["offsets"]["10:00"]["k"][0] - t0["judge"]["10:00"]["grid"]["c"]) < 1e-12
           and all(p["p1_differs"] == 0 for p in t0["periods"].values())
           and all(d["grid_only"]["n"] == 0 and d["differ"] == d["min_only"]["n"] + d["both"]["n"] for d in t0["differ"].values())
           and abs(rep["verdict"]["entries"]["10:00"]["grid"] - statistics.mean(at_c(r, "grid", "live") for r in mine)) < 1e-12)
    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} failed" + (f" ({'; '.join(fails)})" if fails else ""))
    return 1 if fails else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--selftest" in args:
        return selftest()
    if not CACHE.exists():
        print(f"没有缓存 {CACHE}")
        return 1
    rep, js, md = compute()
    ck, ver = rep["check"], rep["verdict"]
    print(f"核对：比了 {ck['compared']} 行，不一样的 {ck['differ']} 行（只在旧文件 {ck['only_old']}，只在这次 {ck['only_new']}）。")
    for t, e in ver["entries"].items():
        print(f"{t}：每分钟 {pct(e['min'], 2)}，每 {PERIOD} 分钟 {pct(e['grid'], 2)}，差 {e['diff_points']:+.2f} 个点。")
    print(f"读法：{ver['headline']}")
    md_path = PATH.with_suffix(".md")
    if "--check" in args:
        same_js = PATH.exists() and PATH.read_text() == js
        same_md = md_path.exists() and md_path.read_text() == md
        print(f"重算的 json 和存下来的一样：{'是' if same_js else '否'}；markdown 一样：{'是' if same_md else '否'}")
        return 0 if same_js and same_md and ck["ok"] else 1
    write_out(PATH, rep, md)
    print(f"已写 {PATH.relative_to(ROOT)} 和 {md_path.relative_to(ROOT)}。")
    return 0 if ck["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
