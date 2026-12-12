"""SPY same-day options: the one bought in the morning and simply held -- how much does each stretch of the day make
or lose, and is 15:00 to 15:30 where the money comes from? (daily experiment 7, 12-11 evening; notes/experiments.md,
待做 0c)

Two outside tables disagree about the last hour (one: buyers make the most there; the other: 15:00 is the sellers'
best). Here the same contracts as the last two evenings -- SPY, every trading day since 2024-02-01, entries at 09:45
and 10:00, a call above the 09:30 open and a put below, the first same-day strike 0.3% beyond the price, the same
entry bar (up to WITHIN minutes late) -- are held with no take and no trail, and priced at six moments:

  P0     the close of the entry bar. No costs anywhere: every stretch is a price difference of one contract, the cost
         sits at the two ends only.
  marks  11:00, 12:00, 13:00, 14:00, 15:00, 15:30. A mark whose own minute has no trade takes the latest trade AFTER
         the entry bar and at or before the mark; none yet: P0 (the stretch books 0), and it is counted. Every mark
         says whether the price is its own minute's. A mark reads nothing after its own minute.
  mult   price at the mark / P0.
  segs   entry->11:00, 11->12, 12->13, 13->14, 14->15, 15:00->15:30, each (later price - earlier price) / P0. The six
         add up to mult(15:30) - 1 (checked on every row).
  late   did the contract trade in any minute after 15:00 and up to 15:30.

The reading was fixed in notes/experiments.md before any data and is applied mechanically:
  (3, first) the picked contract has no trade at all between 15:00 and 15:30 on more than three days in ten (either
      entry) -> "量不了", and (2) is not read;
  (2) the mean of 15:00->15:30 is positive at both entries, AND larger than the mean of each of the five earlier
      stretches, AND still positive without its 3 best days -> "有苗头：值得取 15:30 以后的数据"; any of the three
      missing -> "最后一段不是来源，15:30 收尾不动";
  (1) description only: mean and median multiple at 12:00, 14:00 and 15:30, next to a video's "out of the money
      options lose 6% by noon, 18% by 14:00, 40% by 15:30".
Everything else on the page is description.

Everything is computed from research/cache/zdte-minutes-spy.json; no network, no keys. One side check reads last
night's research/2026-12-11-zdte-cycle.json (its "held to 15:30" per row must equal mult(15:30) - 1 here); it is
reported, it does not steer the reading. Exploration grade, record only: no orders, no config.

Run: python3 -m hero.research_zdte_segments             recompute, write research/2026-12-12-zdte-segments.{json,md}
     python3 -m hero.research_zdte_segments --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_zdte_segments --selftest  offline checks on hand-made and random minute series
"""

from __future__ import annotations

import json
import random
import statistics
import sys
import tempfile
from pathlib import Path

from hero import robust
from hero.research_zdte_spike import CACHE, CLOCK, SLOT, SLOTS, TIMES, WITHIN, arrays, hhmm, mk, plain, play, synth, write_out

ROOT = Path(__file__).resolve().parent.parent
DAY, NAME = "2026-12-12", "zdte-segments"       # the page's date is fixed, so a rerun writes the same bytes
PATH = ROOT / "research" / f"{DAY}-{NAME}.json"
CYCLE = ROOT / "research" / "2026-12-11-zdte-cycle.json"
MARKS = ("11:00", "12:00", "13:00", "14:00", "15:00", "15:30")
SEGS = ("进场→11:00", "11:00→12:00", "12:00→13:00", "13:00→14:00", "14:00→15:00", "15:00→15:30")
LAST = len(MARKS) - 1           # the judged stretch, and the 15:30 mark
AT_1500 = MARKS.index("15:00")
DROP = 3                        # "without the best 3 days"
QUIET_MAX = 0.30                # more than this share of days without a trade in 15:00-15:30: no reading
VIDEO = {"12:00": 0.94, "14:00": 0.82, "15:30": 0.60}   # the video: out of the money, 6% / 18% / 40% gone
TOL = 1e-9
CENT = 0.01
HINT = "有苗头：值得取 15:30 以后的数据"
NOT_SOURCE = "最后一段不是来源，15:30 收尾不动"
UNUSABLE = "量不了"


# ---- one contract, held ----
def trace(s: dict, entry: str) -> dict | None:
    """P0, the price at each mark (its own minute's close, else the latest close after the entry bar), the multiples
    and the six stretches. Each mark reads only its own minute and earlier ones."""
    c = s["c"]
    e = SLOT[entry]
    i0 = next((i for i in range(e, min(e + WITHIN + 1, SLOTS)) if c[i] is not None), None)
    if i0 is None or c[i0] <= 0:
        return None
    p0 = c[i0]
    px, src, seen, j = [], [], None, i0 + 1
    for m in MARKS:
        g = SLOT[m]
        while j <= g:               # walk forward to the mark, never past it
            if c[j] is not None:
                seen = j
            j += 1
        px.append(p0 if seen is None else c[seen])
        src.append(seen)
    mult = [p / p0 for p in px]
    seg = [(p - (px[k - 1] if k else p0)) / p0 for k, p in enumerate(px)]
    late = any(c[i] is not None for i in range(SLOT["15:00"] + 1, SLOT["15:30"] + 1))
    return {"at": CLOCK[i0], "p0": p0, "px": px, "fresh": [src[k] == SLOT[m] for k, m in enumerate(MARKS)],
            "src": [None if i is None else CLOCK[i] for i in src], "mult": mult, "seg": seg, "late": late}


def rows_from(cache: dict) -> list[dict]:
    """Every (day, entry) the cache can replay, in day order (the same conditions as research_zdte_spike.rows_from)."""
    rows = []
    for day in sorted(cache["days"]):
        d = cache["days"][day]
        for t in TIMES:
            sym = d["pick"].get(t)
            s = cache["series"].get(sym) if sym else None
            if s and t in d["spot"]:
                r = trace(s, t)
                if r:
                    rows.append({"day": day, "t": t, "kind": "C" if d["spot"][t] >= d["o"] else "P", "sym": sym, **r})
    return rows


# ---- numbers ----
def drop_best(xs: list[float], k: int = DROP) -> float | None:
    """The mean without the k largest values."""
    v = sorted(xs)
    return statistics.mean(v[:-k]) if len(v) > k else None


def drop_both(xs: list[float], k: int = DROP) -> float | None:
    """The mean without the k largest and the k smallest values."""
    v = sorted(xs)
    return statistics.mean(v[k:-k]) if len(v) > 2 * k else None


def seg_stats(xs: list[float]) -> dict:
    return {"n": len(xs), "mean": statistics.mean(xs), "median": statistics.median(xs),
            "win": sum(x > 0 for x in xs) / len(xs), "flat": sum(x == 0 for x in xs) / len(xs),
            "trim": drop_best(xs), "trim_both": drop_both(xs)}


def group(xs: list[float]) -> dict:
    return {"n": len(xs), "mean": statistics.mean(xs) if xs else None, "median": statistics.median(xs) if xs else None}


def tables(rows: list[dict], end: str) -> dict:
    segs, marks, quiet, cheap, by_1500, by_kind, by_year, hold, rb = {}, {}, {}, {}, {}, {}, {}, {}, {}
    for t in TIMES:
        mine = [r for r in rows if r["t"] == t]
        if not mine:
            continue
        n = len(mine)
        segs[t] = [seg_stats([r["seg"][k] for r in mine]) for k in range(len(SEGS))]
        marks[t] = {}
        for k, m in enumerate(MARKS):
            xs = [r["mult"][k] for r in mine]
            stale = sum(not r["fresh"][k] for r in mine)
            marks[t][m] = {"mean": statistics.mean(xs), "median": statistics.median(xs), "stale": stale,
                           "stale_share": stale / n, "p0_used": sum(r["src"][k] is None for r in mine)}
        days = sum(not r["late"] for r in mine)
        quiet[t] = {"n": n, "days": days, "share": days / n}
        cent = [r["px"][AT_1500] <= CENT for r in mine]     # already at a cent at 15:00: nothing left to lose or to move
        flat = [r["seg"][LAST] == 0 for r in mine]
        cheap[t] = {"cent_1500": sum(cent), "flat": sum(flat), "flat_cent": sum(a and b for a, b in zip(cent, flat))}
        last = lambda rs: [r["seg"][LAST] for r in rs]
        by_1500[t] = {"up": group(last([r for r in mine if r["mult"][AT_1500] >= 1])),
                      "down": group(last([r for r in mine if r["mult"][AT_1500] < 1]))}
        by_kind[t] = {k: group(last([r for r in mine if r["kind"] == k])) for k in ("C", "P")}
        by_year[t] = {y: group(last([r for r in mine if r["day"][:4] == y])) for y in sorted({r["day"][:4] for r in mine})}
        xs = [r["mult"][LAST] for r in mine]
        hold[t] = {"n": n, "mean": statistics.mean(xs), "median": statistics.median(xs), "trim": drop_best(xs)}
        rb[f"{t} 一直拿到 15:30"] = robust.summary([(r["day"], r["mult"][LAST] - 1) for r in mine], end)
    gaps = [abs(sum(r["seg"]) - (r["mult"][LAST] - 1)) for r in rows]
    return {"segs": segs, "marks": marks, "quiet": quiet, "cheap": cheap, "by_1500": by_1500, "by_kind": by_kind, "by_year": by_year,
            "hold": hold, "robust": rb,
            "sum_check": {"rows": len(rows), "max_gap": max(gaps) if gaps else None, "off": sum(g > TOL for g in gaps)}}


def verdict(tb: dict) -> dict:
    """The reading fixed beforehand: first whether it can be measured at all, then the three conditions."""
    if not tb["segs"]:
        return {"usable": None, "quiet": {}, "entries": {}, "conditions": {}, "headline": "没有数据，判不了"}
    quiet = {t: {**q, "over": q["share"] > QUIET_MAX} for t, q in tb["quiet"].items()}
    entries = {}
    for t, ss in tb["segs"].items():
        last, before, trim = ss[LAST]["mean"], [x["mean"] for x in ss[:LAST]], ss[LAST]["trim"]
        entries[t] = {"last": last, "before": before, "trim": trim, "positive": last > 0,
                      "biggest": all(last > b for b in before), "not_smaller_than_last": [SEGS[k] for k, b in enumerate(before) if b >= last],
                      "trim_positive": trim is not None and trim > 0}
    conds = {c: all(e[c] for e in entries.values()) for c in ("positive", "biggest", "trim_positive")}
    usable = not any(q["over"] for q in quiet.values())
    return {"usable": usable, "quiet": quiet, "entries": entries, "conditions": conds,
            "headline": UNUSABLE if not usable else (HINT if all(conds.values()) else NOT_SOURCE)}


def side_check(rows: list[dict], path: Path = CYCLE) -> dict:
    """Last night's file kept 'held to 15:30' per row (no cost, four decimals): it must equal mult(15:30) - 1 here.
    Rows with no trade at all after the entry are counted apart (there: -1.0, here: the stretch books 0)."""
    out = {"file": path.name, "found": False, "compared": 0, "differ": 0, "sym_differs": 0, "no_trade_after": 0,
           "only_old": 0, "only_new": 0}
    try:
        theirs = {(r["day"], r["t"]): r for r in json.loads(path.read_text())["rows"]}
    except Exception:
        return out
    mine = {(r["day"], r["t"]): r for r in rows}
    both = sorted(set(theirs) & set(mine))
    out.update(found=True, only_old=len(set(theirs) - set(mine)), only_new=len(set(mine) - set(theirs)))
    for k in both:
        a, b = theirs[k], mine[k]
        out["sym_differs"] += a["sym"] != b["sym"]
        if b["src"][LAST] is None:
            out["no_trade_after"] += 1
            continue
        out["compared"] += 1
        out["differ"] += a["res"]["0/0"]["min"]["hold"] != round(b["mult"][LAST] - 1, 4)
    return out


def build(cache: dict, cycle_path: Path = CYCLE) -> dict:
    rows = rows_from(cache)
    table = tables(rows, cache["end"])
    return {"generated": DAY, "cache_generated": cache["generated"], "start": cache["start"], "end": cache["end"],
            "cache": f"research/cache/{CACHE.name}", "marks": list(MARKS), "segs": list(SEGS), "drop": DROP,
            "quiet_max": QUIET_MAX, "video": VIDEO, "side_check": side_check(rows, cycle_path),
            "verdict": verdict(table), "table": table, "rows": rows}


# ---- report ----
def pct(x, d: int = 1) -> str:
    return "—" if x is None else f"{x:+.{d}%}"


def share(x, d: int = 1) -> str:
    return "—" if x is None else f"{x:.{d}%}"


def yes(x: bool) -> str:
    return "过" if x else "没过"


def report(rep: dict) -> str:
    tb, ver, sc = rep["table"], rep["verdict"], rep["side_check"]
    out = [f"# 早上买的那张一直拿着：一天里每一段各赚亏多少，15:00–15:30 是不是来源（每日实验 7，线索）{rep['generated']}", "",
           "探索档，结果只当线索。只记录，不改交易、不改配置、不下单。", ""]
    if not tb["segs"]:
        return "\n".join(out + [f"**{ver['headline']}。**", ""])
    n = "、".join(f"{t} {q['n']} 天" for t, q in tb["quiet"].items())
    ck = tb["sum_check"]
    out += ["## 问题、数据、做法", "",
            "- 问题：两家别人的统计对「最后一小时」说法相反（一家说买方最后一小时赚得最多，一家说 15:00 卖方最赚）。"
            "用我们自己存的分钟价看：早上买的那张如果一直拿着，一天里每一段各赚亏多少，15:00–15:30 这一段是不是赚钱的来源。"
            "是，才值得去取 15:30 以后的数据比「晚一点收尾」；不是就不取。",
            f"- 数据：只用存下来的 `{rep['cache']}`（SPY 当天到期、离现价 0.3%，{rep['start']} 至 {rep['end']}，"
            f"和前两晚同一批合约、同样的进场价），能算的：{n}。没有取新数据。",
            "- 做法：买入价 = 进场那根分钟线的收盘成交价（最多晚 5 分钟）。**不止盈、不设回落，一直拿着**，"
            f"在 {'、'.join(MARKS)} 六个时刻各记一次价；那一分钟没成交，就用进场之后、那一刻之前最近的一笔；"
            "进场后一笔都还没有，就按买入价记（这一段算 0）。每一段的涨跌 = 后一刻的价 − 前一刻的价，再除以买入价，"
            "所以六段加起来就是「拿到 15:30 一共赚亏多少」。不计成本（每一段都是同一张合约的价差，成本只在买和卖两头）。",
            "- 读法（事先写死在 `notes/experiments.md`，这里照做没有改）：先看量不量得了——选中的那张在 15:00–15:30 整段"
            f"没成交的日子超过三成（任一个进场）就只写「量不了」。量得了再看一条线：15:00→15:30 这一段的平均，两个进场都是正的、"
            f"比前面五段每一段的平均都大、去掉这一段最好的 {DROP} 天还是正的 → 「{HINT}」；缺任一条 → 「{NOT_SOURCE}」。"
            "各时刻还剩几成只描述，不下结论。",
            f"- 对账：{ck['rows']} 行里，六段相加和「15:30 的倍数 − 1」对不上的 {ck['off']} 行（最大相差 {ck['max_gap']:.1e}）。"
            + (f"和昨晚 `research/{sc['file']}` 里「一直拿到 15:30」逐行比：比了 {sc['compared']} 行，不一样的 {sc['differ']} 行；"
               f"合约不同的 {sc['sym_differs']} 行；那边有这边没有 {sc['only_old']} 行，这边有那边没有 {sc['only_new']} 行；"
               f"进场后全天再没成交的 {sc['no_trade_after']} 行（那边记 −100%，这里按做法记 0，没放进比较）。"
               if sc["found"] else f"读不到 `research/{sc['file']}`，没有和昨晚的文件对。"), "",
            "## 先判：量不量得了", "",
            "| 进场 | 天数 | 15:00–15:30 整段没成交的天数 | 占比 | 超过三成？ |", "|---|---|---|---|---|"]
    for t, q in ver["quiet"].items():
        out.append(f"| {t} | {q['n']} | {q['days']} | {share(q['share'])} | {'是' if q['over'] else '否'} |")
    out += ["", ("两个进场都没超过三成，量得了，往下读。" if ver["usable"] else f"**{UNUSABLE}。** 有进场超过三成，按读法不读下面那条线。"), ""]
    out += ["## 判定：15:00→15:30 是不是来源", "",
            f"每一段的平均（占买入价的比例；+1.0% = 每 $100 买入价这一段赚 $1）。最后一列是 15:00→15:30 去掉它自己最好的 {DROP} 天。", "",
            "| 进场 | " + " | ".join(SEGS) + f" | 15:00→15:30 去掉最好 {DROP} 天 |", "|---|" + "---|" * (len(SEGS) + 1)]
    for t, e in ver["entries"].items():
        out.append(f"| {t} | " + " | ".join(pct(x) for x in e["before"]) + f" | **{pct(e['last'])}** | {pct(e['trim'])} |")
    out.append("")
    if ver["usable"]:
        for t, e in ver["entries"].items():
            worse = "" if e["biggest"] else f"（不比它小的：{'、'.join(e['not_smaller_than_last'])}）"
            out.append(f"- {t}：是正的——{yes(e['positive'])}（{pct(e['last'])}）；比前面五段每一段都大——{yes(e['biggest'])}{worse}；"
                       f"去掉最好 {DROP} 天还是正的——{yes(e['trim_positive'])}（{pct(e['trim'])}）。")
        c = ver["conditions"]
        out += [f"- 两个进场合起来：是正的 {yes(c['positive'])}，比前面每一段都大 {yes(c['biggest'])}，"
                f"去掉最好 {DROP} 天还是正的 {yes(c['trim_positive'])}。", "", f"**{ver['headline']}。**", ""]
    else:
        out += [f"**{UNUSABLE}。** 上面的数只列出来，不按那条线读。", ""]
    out += ["## 只描述：各时刻还剩买入价的几成", "",
            "100% = 和买入价一样。视频（Option Alpha）说的是价外期权的时间价值：到中午掉 6%、到 14:00 掉 18%、到 15:30 掉 40%，"
            "也就是剩 94% / 82% / 60%。并排放，不下结论——它量的是时间价值，我们量的是选中那张的成交价，里面还有 SPY 自己涨跌带来的。", "",
            "| 时刻 | 视频的说法 | " + " | ".join(f"{t} 平均 | {t} 中位数" for t in tb["marks"]) + " |",
            "|---|---|" + "---|---|" * len(tb["marks"])]
    for m in MARKS:
        out.append(f"| {m} | {share(VIDEO.get(m), 0)} | " + " | ".join(
            f"{share(x[m]['mean'])} | {share(x[m]['median'])}" for x in tb["marks"].values()) + " |")
    out += ["", "平均是被少数几天大涨拉上去的，中位数是「普通的一天」。", "",
            "## 只描述、不拿来判", ""]
    for t, ss in tb["segs"].items():
        out += [f"**{t} 进场，每一段**（占买入价的比例）", "",
                f"| 段 | 平均 | 中位数 | 赚的比例 | 没动的比例 | 去掉最好 {DROP} 天 | 去掉最好和最差各 {DROP} 天 |", "|---|---|---|---|---|---|---|"]
        for k, x in enumerate(ss):
            out.append(f"| {SEGS[k]} | {pct(x['mean'])} | {pct(x['median'])} | {share(x['win'])} | {share(x['flat'])} | "
                       f"{pct(x['trim'])} | {pct(x['trim_both'])} |")
        out.append("")
    g = lambda x: f"{x['n']} 天，平均 {pct(x['mean'])}、中位数 {pct(x['median'])}"
    out += ["- **按 15:00 时这张是赚是亏分两组，各自 15:00→15:30 这一段**：" + "；".join(
                f"{t} 已经赚的（15:00 的价 ≥ 买入价）{g(x['up'])}，已经亏的 {g(x['down'])}" for t, x in tb["by_1500"].items())
            + "。这一段是按买入价算的比例：已经亏掉大半的那张，剩下的全没了也只是买入价的一小截。",
            "- 看涨 / 看跌分开的 15:00→15:30：" + "；".join(
                f"{t} 看涨 {g(x['C'])}，看跌 {g(x['P'])}" for t, x in tb["by_kind"].items()) + "。",
            "- 各年份的 15:00→15:30 平均：" + "；".join(
                f"{t} " + "、".join(f"{y} {pct(x['mean'])}（{x['n']} 天）" for y, x in ys.items()) for t, ys in tb["by_year"].items()) + "。",
            "- 数据稀不稀（各时刻那一分钟没成交、用了之前最近一笔的占比）：" + "；".join(
                f"{t} " + "、".join(f"{m} {share(x['stale_share'])}" for m, x in ms.items()) for t, ms in tb["marks"].items())
            + "。其中进场后一笔都还没有、按买入价记的："
            + "；".join(f"{t} " + "、".join(f"{m} {x['p0_used']} 次" for m, x in ms.items()) for t, ms in tb["marks"].items())
            + "。15:00–15:30 整段没成交的天数：" + "、".join(f"{t} {q['days']} / {q['n']}" for t, q in tb["quiet"].items()) + "。",
            "- 15:00→15:30 那一段「没动」的日子多，多半是那张到 15:00 已经只剩 1 分钱：" + "；".join(
                f"{t} 15:00 的价是 1 分钱的 {x['cent_1500']} 天，这一段没动的 {x['flat']} 天里有 {x['flat_cent']} 天是这种"
                for t, x in tb["cheap"].items()) + "。",
            "- 一直拿到 15:30，卖价是买入价的几成：" + "；".join(
                f"{t} 平均 {share(h['mean'])}、中位数 {share(h['median'])}、去掉最好 {DROP} 天 {share(h['trim'])}" for t, h in tb["hold"].items())
            + "。下面的表是同一件事按每 $1 的收益（倍数 − 1）过一遍 `hero.robust`。", "",
            robust.table(tb["robust"], "稳健性检查（一直拿到 15:30，不计成本）"),
            "「提醒」列是 `hero.robust` 原样给的，平均为正不等于站得住；「多付成本后」是在不计成本上买卖各加 5%。", "",
            "## 不足", "",
            "- 缓存里没有买卖报价，用的是成交价。快到期的便宜合约，成交价和真能卖出去的买价差得多，最后半小时尤其是；差多少这次量不了。",
            "- 缓存只到 15:30，15:30 以后怎么走这次看不到；这里只回答「15:00–15:30 是不是来源」。",
            "- 这是「一直拿着」的拆法，不是现行卖法（一半 3 倍止盈、另一半回落卖、最晚 15:30）。现行卖法下很多日子到 15:00 手里已经没有这张了。",
            "- 只有 SPY 一个标的、离现价 0.3% 一档、09:45 和 10:00 两个进场。",
            "- 那一分钟没成交时用的是之前最近一笔成交价，可能已经是旧价；一张跌到没人要的合约，最后几段会记成 0，而不是它真能卖到的价。"
            "半天市（13:00 收盘）那几天也在里面，13:15 以后都是旧价、算在「15:00–15:30 没成交」里。",
            "- 每一段都按买入价算比例，不是按那一段开始时的价；所以平均数里，少数几天大涨占的份量很重（看平均和中位数差多远、「去掉最好 3 天」那一列）。",
            "- 探索档：设线的只有一条，其余的切法都是描述。", "",
            f"每一行（日期、进场、合约、买入价、六个时刻的价和倍数、六段、用的是哪一分钟的价）在 `research/{rep['generated']}-{NAME}.json`；"
            "重算：`python3 -m hero.research_zdte_segments --check`。", ""]
    return "\n".join(out)


# ---- running ----
def compute(cache_path: Path = CACHE, cycle_path: Path = CYCLE) -> tuple[dict, str, str]:
    """The result, and the exact text of the two files."""
    rep = build(json.loads(cache_path.read_text()), cycle_path)
    return rep, json.dumps(rep, ensure_ascii=False) + "\n", report(rep)


# ---- self-test (hand-made and random minute series, no network) ----
def fake(t: str, day: str, seg: list[float], late: bool = True, kind: str = "C") -> dict:
    """A row with the given six stretches (P0 = 1), for testing the tables and the reading."""
    px, x = [], 1.0
    for s in seg:
        x += s
        px.append(x)
    return {"day": day, "t": t, "kind": kind, "sym": "X", "at": t, "p0": 1.0, "px": px, "fresh": [True] * len(seg),
            "src": list(MARKS), "mult": list(px), "seg": list(seg), "late": late}


def selftest() -> int:
    fails: list[str] = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        print(f"{'PASS' if cond else 'FAIL'}  {name}{'  ' + note if note else ''}")
        if not cond:
            fails.append(name)

    z = lambda pts, t="10:00": trace(arrays(mk(pts)), t)
    near = lambda a, b: all(abs(x - y) < 1e-12 for x, y in zip(a, b)) and len(a) == len(b)

    r = z({"10:00": 2.0, "10:30": 9.0, "11:00": 3.0, "12:00": 2.5, "13:00": 1.0, "14:00": 1.5, "15:00": 0.5, "15:30": 4.0})
    ok("a. a trade on every mark: prices, multiples, the six stretches, all fresh",
       r["p0"] == 2.0 and r["px"] == [3.0, 2.5, 1.0, 1.5, 0.5, 4.0] and near(r["mult"], [1.5, 1.25, 0.5, 0.75, 0.25, 2.0])
       and near(r["seg"], [0.5, -0.25, -0.75, 0.25, -0.5, 1.75]) and all(r["fresh"]) and r["src"] == list(MARKS)
       and r["late"] and r["at"] == "10:00")
    r = z({"10:00": 1.0, "10:40": 1.6, "11:01": 9.0, "11:59": 1.2, "13:30": 0.4, "14:59": 0.7, "15:00": 0.6})
    ok("b. a mark without a trade takes the latest one before it, never one after it",
       r["px"] == [1.6, 1.2, 1.2, 0.4, 0.6, 0.6] and r["fresh"] == [False, False, False, False, True, False]
       and r["src"] == ["10:40", "11:59", "11:59", "13:30", "15:00", "15:00"]
       and near(r["seg"], [0.6, -0.4, 0.0, -0.8, 0.2, 0.0]))
    r = z({"10:00": 0.8, "12:30": 0.4, "15:10": 0.2})
    ok("c. nothing traded since the entry: P0, the stretch books 0, and it shows as src None",
       r["px"] == [0.8, 0.8, 0.4, 0.4, 0.4, 0.2] and r["src"][:2] == [None, None] and r["fresh"] == [False] * 6
       and near(r["seg"], [0.0, 0.0, -0.5, 0.0, 0.0, -0.25]))
    r = z({"10:00": 0.8})
    ok("c. no trade at all after the entry: every stretch 0, 15:30 at P0", near(r["mult"], [1.0] * 6) and r["src"] == [None] * 6
       and not r["late"])
    r = z({"09:50": 5.0, "10:03": 1.0, "10:04": 3.0, "11:00": 2.0})
    ok("d. the entry bar may be up to 5 minutes late; trades before it are not used; more than 5: no row",
       r["at"] == "10:03" and r["p0"] == 1.0 and r["px"][0] == 2.0 and z({"10:06": 1.0, "11:00": 2.0}) is None
       and z({"09:59": 1.0, "11:00": 2.0}) is None and z({"10:00": 0.0, "11:00": 2.0}) is None
       and z({"09:45": 1.0, "09:50": 4.0, "10:00": 2.0, "11:00": 3.0}, "09:45")["px"][0] == 3.0)
    r = z({"10:05": 1.0, "10:06": 3.0})
    ok("d. the latest trade after a late entry bar is found", r["at"] == "10:05" and r["px"] == [3.0] * 6 and r["src"][0] == "10:06")
    ok("e. 'traded between 15:00 and 15:30': 15:00 itself does not count, 15:01 and 15:30 do",
       not z({"10:00": 1.0, "15:00": 2.0})["late"] and z({"10:00": 1.0, "15:01": 2.0})["late"]
       and z({"10:00": 1.0, "15:30": 2.0})["late"] and not z({"10:00": 1.0, "14:59": 2.0})["late"])

    # (f) random paths: the six add up; no mark reads past its own minute; 15:30 equals research_zdte_spike's hold
    rnd = random.Random(20261211)
    n = off = peek = hold_bad = stale = p0_used = quiet = 0
    for _ in range(300):
        s = arrays({hhmm(mm): bar for mm, bar in synth(rnd).items()})
        if rnd.random() < 0.4:      # a dead stretch: from just after an entry bar, or from anywhere, to some later minute
            lo = rnd.choice([SLOT["09:46"], SLOT["10:01"], rnd.randint(SLOT["10:06"], SLOT["15:00"])])
            hi = rnd.choice([SLOTS - 1, rnd.randint(lo, SLOTS - 1)])
            for name in ("c", "h", "v"):
                s[name][lo:hi + 1] = [None] * (hi + 1 - lo)
        for t in TIMES:
            r = trace(s, t)
            want = play(s, t, 0.0, 0.0)
            if r is None or want is None:
                hold_bad += (r is None) != (want is None)
                continue
            n += 1
            off += abs(sum(r["seg"]) - (r["mult"][LAST] - 1)) > TOL
            stale += sum(not f for f in r["fresh"])
            p0_used += sum(x is None for x in r["src"])
            quiet += not r["late"]
            if r["src"][LAST] is not None:
                hold_bad += want["res"]["hold"] != round(r["mult"][LAST] - 1, 4)
            else:
                hold_bad += want["res"]["hold"] != -1.0
            for k, m in enumerate(MARKS):   # blank everything after the mark: the prices up to it must not move
                g = SLOT[m]
                cut = trace({"c": s["c"][:g + 1] + [None] * (SLOTS - g - 1)}, t)
                peek += cut["px"][:k + 1] != r["px"][:k + 1] or cut["src"][:k + 1] != r["src"][:k + 1]
    ok("f. the six stretches add up to the 15:30 multiple - 1 on random paths", off == 0 and n >= 400, f"{n} traces, {off} off")
    ok("f. no mark reads past its own minute", peek == 0, f"{peek} moved")
    ok("f. the 15:30 multiple - 1 equals research_zdte_spike's hold (no cost)", hold_bad == 0, f"{hold_bad} differ")
    ok("f. the random paths cover the branches", min(stale, p0_used, quiet) >= 20, f"{stale} stale marks, {p0_used} at P0, {quiet} quiet days")

    xs = [5.0, -1.0, 2.0, 9.0, 0.0, 3.0, -4.0, 1.0]
    ok("g. without the best 3: the three largest go, nothing else",
       drop_best(xs) == statistics.mean([-4.0, -1.0, 0.0, 1.0, 2.0]) == -0.4 and drop_best([1.0, 2.0, 3.0]) is None
       and drop_best([1.0, 1.0, 1.0, -2.0]) == -2.0 and drop_best([7.0, 7.0, 7.0, 7.0, 1.0]) == 4.0)
    ok("g. without the best 3 and the worst 3", drop_both(xs) == statistics.mean([1.0, 2.0]) == 1.5 and drop_both([1.0] * 6) is None
       and drop_both([9.0, 8.0, 7.0, 1.0, -7.0, -8.0, -9.0]) == 1.0)
    st = seg_stats([0.5, 0.0, -0.5, 0.0, 1.0])
    ok("g. a stretch's numbers: mean, median, share up, share unchanged",
       (st["n"], st["mean"], st["median"], st["win"], st["flat"]) == (5, 0.2, 0.0, 0.4, 0.4) and st["trim"] == -0.25)

    # (h) the reading, on made-up rows
    def read(last_a: list[float], last_b: list[float], before: list[float] | None = None, quiet_a: int = 0) -> dict:
        before = before or [0.01, -0.02, 0.0, -0.01, 0.005]
        rows = [fake("09:45", f"2025-01-{i + 1:02d}", before + [x], late=i >= quiet_a) for i, x in enumerate(last_a)]
        rows += [fake("10:00", f"2025-01-{i + 1:02d}", before + [x]) for i, x in enumerate(last_b)]
        return verdict(tables(rows, "2025-01-31"))

    good = [0.05] * 10
    v = read(good, good)
    ok("h. positive at both entries, larger than every earlier stretch, positive without the best 3: 有苗头",
       v["headline"] == HINT and v["usable"] and all(v["conditions"].values()) and v["entries"]["09:45"]["biggest"])
    v = read(good, [-0.05] * 10)
    ok("h. one entry not positive: 不是来源", v["headline"] == NOT_SOURCE and v["entries"]["09:45"]["positive"]
       and not v["entries"]["10:00"]["positive"] and not v["conditions"]["positive"])
    v = read(good, [0.0] * 10)
    ok("h. exactly zero is not positive", v["headline"] == NOT_SOURCE and not v["conditions"]["positive"])
    v = read(good, good, [0.01, 0.06, 0.0, -0.01, 0.005])
    ok("h. positive but one earlier stretch is larger: 不是来源, and it names the stretch",
       v["headline"] == NOT_SOURCE and v["conditions"]["positive"] and v["conditions"]["trim_positive"]
       and not v["conditions"]["biggest"] and v["entries"]["10:00"]["not_smaller_than_last"] == [SEGS[1]])
    v = read(good, good, [0.05, 0.0, 0.0, 0.0, 0.0])
    ok("h. an earlier stretch exactly as large: not 'larger than each'", not v["conditions"]["biggest"] and v["headline"] == NOT_SOURCE)
    spiky = [3.0, 2.0, 1.0] + [-0.01] * 7
    v = read(good, spiky)
    ok("h. positive and largest only because of 3 days: 不是来源",
       v["headline"] == NOT_SOURCE and v["conditions"]["positive"] and v["conditions"]["biggest"]
       and not v["conditions"]["trim_positive"] and abs(v["entries"]["10:00"]["trim"] + 0.01) < 1e-12
       and abs(v["entries"]["10:00"]["last"] - 0.593) < 1e-12)
    v = read(good, good, quiet_a=4)
    ok("h. more than three days in ten without a trade in 15:00-15:30 (one entry): 量不了, whatever the rest says",
       v["headline"] == UNUSABLE and not v["usable"] and v["quiet"]["09:45"]["over"] and not v["quiet"]["10:00"]["over"]
       and all(v["conditions"].values()))
    v = read(good, good, quiet_a=3)
    ok("h. exactly three in ten is not 'more than'", v["usable"] and v["headline"] == HINT and v["quiet"]["09:45"]["share"] == 0.3)

    # (i) the groups and the whole page from a small made-up cache
    rows = [fake("10:00", "2024-03-01", [0.5, 0, 0, 0, 0, 0.2], kind="C"), fake("10:00", "2025-03-03", [-0.5, 0, 0, 0, 0, -0.1], kind="P"),
            fake("10:00", "2025-03-04", [0, 0, 0, 0, 0, 0.4], kind="P"), fake("10:00", "2026-03-02", [-0.2, 0, 0, 0, 0, 0.0], late=False)]
    t0 = tables(rows, "2026-03-31")
    b, kd, yr = t0["by_1500"]["10:00"], t0["by_kind"]["10:00"], t0["by_year"]["10:00"]
    ok("i. the groups: by gain or loss at 15:00 (exactly at cost counts as gain), by call / put, by year",
       (b["up"]["n"], b["down"]["n"]) == (2, 2) and abs(b["up"]["mean"] - 0.3) < 1e-12 and abs(b["down"]["mean"] + 0.05) < 1e-12
       and (kd["C"]["n"], kd["P"]["n"]) == (2, 2) and abs(kd["P"]["mean"] - 0.15) < 1e-12
       and [(y, x["n"]) for y, x in yr.items()] == [("2024", 1), ("2025", 2), ("2026", 1)] and abs(yr["2025"]["mean"] - 0.15) < 1e-12
       and t0["quiet"]["10:00"] == {"n": 4, "days": 1, "share": 0.25} and t0["sum_check"]["off"] == 0
       and t0["cheap"]["10:00"] == {"cent_1500": 0, "flat": 1, "flat_cent": 0}
       and abs(t0["hold"]["10:00"]["mean"] - statistics.mean([1.7, 0.4, 1.4, 0.8])) < 1e-12)

    rnd = random.Random(7)
    cache = {"generated": "2024-03-02", "start": "2024-02-01", "end": "2024-03-01", "days": {}, "series": {}}
    for d in range(1, 29):
        day, sym = f"2024-02-{d:02d}", f"SPY2402{d:02d}C00500000"
        cache["series"][sym] = arrays({hhmm(mm): bar for mm, bar in synth(rnd).items()})
        cache["days"][day] = {"o": 500.0, "spot": {"09:45": 501.0, "10:00": 499.0}, "pick": {"09:45": sym, "10:00": sym}}
    rows = rows_from(cache)
    with tempfile.TemporaryDirectory() as tmp:
        good_p, bent_p = Path(tmp) / "good.json", Path(tmp) / "bent.json"
        old = [{"day": r["day"], "t": r["t"], "sym": r["sym"],
                "res": {"0/0": {"min": {"hold": play(cache["series"][r["sym"]], r["t"], 0.0, 0.0)["res"]["hold"]}}}} for r in rows]
        good_p.write_text(json.dumps({"rows": old}))
        sc = side_check(rows, good_p)
        ok("i. the side check passes on rows made by research_zdte_spike.play",
           sc["found"] and sc["differ"] == 0 and sc["compared"] + sc["no_trade_after"] == len(rows) >= 40, f"{len(rows)} rows")
        live = next(i for i, r in enumerate(rows) if r["src"][LAST] is not None)
        old[live]["res"]["0/0"]["min"]["hold"] += 0.0001
        bent_p.write_text(json.dumps({"rows": old[:-1]}))
        sc2 = side_check(rows, bent_p)
        ok("i. the side check counts a changed row and a missing one; a missing file is said so",
           (sc2["differ"], sc2["only_new"]) == (1, 1) and not side_check(rows, Path(tmp) / "none.json")["found"])
        rep = build(cache, good_p)
        md = report(rep)
        ok("i. the page has every section, one fixed headline, and is the same on a second run",
           all(x in md for x in ("## 问题、数据、做法", "## 先判", "## 判定", "## 只描述：各时刻", "## 只描述、不拿来判", "## 稳健性检查", "## 不足"))
           and rep["verdict"]["headline"] in (HINT, NOT_SOURCE, UNUSABLE) and set(rep["verdict"]["entries"]) == set(TIMES)
           and md.count(f"**{rep['verdict']['headline']}。**") == 1
           and report(build(cache, good_p)) == md and json.dumps(build(cache, good_p)) == json.dumps(rep)
           and plain(rep) == json.loads(json.dumps(rep, ensure_ascii=False)))
        mine = [r for r in rows if r["t"] == "10:00"]
        e = rep["verdict"]["entries"]["10:00"]
        ok("i. the reading's numbers are the rows' numbers",
           abs(e["last"] - statistics.mean(r["seg"][LAST] for r in mine)) < 1e-12
           and abs(e["before"][0] - statistics.mean(r["seg"][0] for r in mine)) < 1e-12
           and abs(e["trim"] - statistics.mean(sorted(r["seg"][LAST] for r in mine)[:-DROP])) < 1e-12
           and rep["table"]["sum_check"]["off"] == 0
           and abs(sum(x["mean"] for x in rep["table"]["segs"]["10:00"]) - (rep["table"]["hold"]["10:00"]["mean"] - 1)) < 1e-9)
    quiet_rows = [fake(t, f"2025-01-{i + 1:02d}", [0.0] * 5 + [0.05], late=i >= 5) for t in TIMES for i in range(10)]
    rep = {"generated": DAY, "cache_generated": "x", "start": "2025-01-01", "end": "2025-01-31", "cache": "c",
           "side_check": side_check(quiet_rows, Path("/nonexistent/none.json")), "table": tables(quiet_rows, "2025-01-31")}
    rep["verdict"] = verdict(rep["table"])
    md = report(rep)
    ok("i. an unmeasurable sample prints 量不了 and none of the pass / fail lines",
       rep["verdict"]["headline"] == UNUSABLE and f"**{UNUSABLE}。**" in md and HINT + "。**" not in md
       and NOT_SOURCE + "。**" not in md and "——过" not in md and "没有和昨晚的文件对" in md)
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
    ver, ck = rep["verdict"], rep["table"]["sum_check"]
    for t, q in ver["quiet"].items():
        print(f"{t}：{q['n']} 天，15:00–15:30 整段没成交 {q['days']} 天（{share(q['share'], 2)}）。")
    for t, e in ver["entries"].items():
        print(f"{t}：15:00→15:30 平均 {pct(e['last'], 2)}，前五段 {' / '.join(pct(x, 2) for x in e['before'])}，"
              f"去掉最好 {DROP} 天 {pct(e['trim'], 2)}；正 {yes(e['positive'])}、最大 {yes(e['biggest'])}、去掉后正 {yes(e['trim_positive'])}。")
    print(f"六段相加对不上的：{ck['off']} / {ck['rows']} 行。")
    print(f"读法：{ver['headline']}")
    md_path = PATH.with_suffix(".md")
    if "--check" in args:
        same_js = PATH.exists() and PATH.read_text() == js
        same_md = md_path.exists() and md_path.read_text() == md
        print(f"重算的 json 和存下来的一样：{'是' if same_js else '否'}；markdown 一样：{'是' if same_md else '否'}")
        return 0 if same_js and same_md and ck["off"] == 0 else 1
    write_out(PATH, rep, md)
    print(f"已写 {PATH.relative_to(ROOT)} 和 {md_path.relative_to(ROOT)}。")
    return 0 if ck["off"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
