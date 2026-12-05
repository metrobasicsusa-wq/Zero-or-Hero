"""Daily experiment 1 (12-04 evening): is the near ledgers' rule a positive bet on real option prices?

The two near ledgers buy a SPY same-day option every trading day: a call if SPY is above its 09:30 open at the entry
time and a put if below, the first strike at least 0.3% beyond the price, half sold at 3x, the rest sold 40% off its
best after a double, anything left at 15:30. near-500 enters at 10:00, near-1000 earlier (09:35 in the plan). Both
bet the whole ledger and are scored in rounds ($10,000 = hero, wiped out = zero).

Live they made money over 39 days, but one day carried it. Here the rule is read on the replay already cached in
research/2026-11-17-zdte-times.json (real one-minute option closes, 2024-02-01 to 2026-11-16, two cost levels):
  - 10:00 rows are the near-500 rule exactly;
  - there is no 09:35 row, so 09:45 stands in for near-1000 (a stand-in, not the same entry time).

The line was written in notes/experiments.md before running and is not changed here: per entry time, at 5%/5% costs,
mean > 0 AND mean without the best 3 days > 0 AND 2024-2025 mean > 0 AND 2026 mean > 0 -> "成立", else "不成立".
The live trades of both ledgers are reported next to it, never mixed into the pass/fail.
Exploration only: no network, no orders, no config. Run: python -m hero.research_near_check
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from hero import robust
from hero.research_ideas import save

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "research" / "2026-11-17-zdte-times.json"
LEDGER = ROOT / "journal-s500" / "sleeves.json"
COST, FREE = "0.05/0.05", "0/0"
# entry time in the cache -> (name in the report, live ledger id, round start in $)
ENTRIES = {"10:00": ("10:00（near-500 的规则）", "spy0dte-near-500", 500.0),
           "09:45": ("09:45（代替 near-1000 的 09:35）", "spy0dte-near-1000", 1000.0)}
TARGET, WIPED = 10_000.0, 50.0   # a round ends at $10,000 or below the price of one contract
NOTED = {"total": 30235.0, "minus3": -5857.0}   # the live numbers the question was written from (notes/experiments.md)
DROP_BEST = 3


def mean(v: list[float]) -> float | None:
    return statistics.mean(v) if v else None


def stats(xs: list[tuple[str, float]]) -> dict | None:
    """The numbers the pre-written line reads, for (day, per $1) pairs."""
    if not xs:
        return None
    v = sorted(r for _, r in xs)
    return {"n": len(v), "mean": mean(v), "median": statistics.median(v), "win": sum(r > 0 for r in v) / len(v),
            "minus3": mean(v[:-DROP_BEST]) if len(v) > DROP_BEST else None,
            "best3": [(d, r) for d, r in sorted(xs, key=lambda x: -x[1])[:DROP_BEST]],
            "y2425": mean([r for d, r in xs if d[:4] in ("2024", "2025")]),
            "y2026": mean([r for d, r in xs if d[:4] == "2026"]),
            "n2425": sum(d[:4] in ("2024", "2025") for d, _ in xs), "n2026": sum(d[:4] == "2026" for d, _ in xs)}


def passes(s: dict | None) -> bool:
    """The fixed line: all four above zero at 5%/5% costs."""
    return bool(s) and all(s[k] is not None and s[k] > 0 for k in ("mean", "minus3", "y2425", "y2026"))


def rounds(xs: list[tuple[str, float]], start: float) -> dict:
    """Bet the whole ledger every day, in calendar order; one path, not a forecast."""
    done, eq, n, first = [], start, 0, None
    for day, r in sorted(xs):
        first = first or day
        eq, n = eq * (1 + r), n + 1
        if eq >= TARGET or eq < WIPED:
            done.append({"end": "hero" if eq >= TARGET else "zero", "trades": n, "cash": round(eq, 2),
                         "from": first, "day": day})
            eq, n, first = start, 0, None
    heroes = [r for r in done if r["end"] == "hero"]
    zeros = [r for r in done if r["end"] == "zero"]
    started = len(done) + (1 if n else 0)          # the round still running at the end has been paid for too
    left = eq if n else 0.0
    return {"start": start, "finished": len(done), "started": started, "heroes": len(heroes), "zeros": len(zeros),
            "median_trades": statistics.median(r["trades"] for r in done) if done else None,
            "zero_trades_mean": mean([r["trades"] for r in zeros]),
            "zero_trades_median": statistics.median(r["trades"] for r in zeros) if zeros else None,
            "hero_trades_median": statistics.median(r["trades"] for r in heroes) if heroes else None,
            "put_in": started * start, "left": round(left, 2), "left_trades": n,
            "out_at_target": len(heroes) * TARGET + left,              # heroes counted at $10,000 each
            "out_actual": sum(r["cash"] for r in heroes) + left,       # heroes at what the ledger really held
            "crumbs": round(sum(r["cash"] for r in zeros), 2),         # what wiped-out rounds still held (not counted)
            "hero_days": [r["day"] for r in heroes]}


def live_days(sid: str) -> list[dict]:
    """One row per day the ledger traded: per $1 = proceeds / paid - 1 over the lots opened that day."""
    closed = json.loads(LEDGER.read_text())["sleeves"][sid]["closed"]
    by: dict[str, list[dict]] = {}
    for lot in closed:
        by.setdefault(lot["opened"][:10], []).append(lot)
    out = []
    for day in sorted(by):
        paid = sum(float(x["paid"]) for x in by[day])
        got = sum(float(x["proceeds"]) for x in by[day])
        if paid > 0:
            out.append({"day": day, "at": sorted({x["opened"][11:] for x in by[day]}), "paid": paid, "got": got,
                        "ret": got / paid - 1, "pnl": got - paid})
    return out


def checks(rows: list[dict]) -> list[str]:
    """Things in the cached data worth saying out loud."""
    out = []
    dup = [k for k, c in Counter((r["day"], r["t"]) for r in rows).items() if c > 1]
    if dup:
        out.append(f"同一天同一时点有重复的行 {len(dup)} 处")
    days = {r["day"] for r in rows}
    for t in ENTRIES:
        miss = sorted(days - {r["day"] for r in rows if r["t"] == t})
        if miss:
            out.append(f"{t} 缺 {len(miss)} 天（别的时点有、这个时点没有）：{'、'.join(miss[:6])}{' 等' if len(miss) > 6 else ''}")
        odd = [r for r in rows if r["t"] == t and (COST not in r["res"] or FREE not in r["res"])]
        if odd:
            out.append(f"{t} 有 {len(odd)} 天缺一档成本")
        low = [r for r in rows if r["t"] == t and min(r["res"].values()) < -1.0001]
        if low:
            out.append(f"{t} 有 {len(low)} 天亏得比全亏还多（数据有错）")
        worse = [r for r in rows if r["t"] == t and COST in r["res"] and FREE in r["res"] and r["res"][COST] > r["res"][FREE] + 1e-9]
        if worse:
            out.append(f"{t} 有 {len(worse)} 天「多付成本」反而比「不计成本」收得高（成本把止盈线抬高，卖点不一样，不是错）")
    return out


def run() -> dict:
    cache = json.loads(CACHE.read_text())
    rows = cache["rows"]
    rep = {"generated": date.today().isoformat(), "source": CACHE.name, "start": cache["start"], "end": cache["end"],
           "entries": {}, "live": {}, "checks": checks(rows)}
    for t, (name, sid, start) in ENTRIES.items():
        series = {k: [(r["day"], r["res"][k]) for r in rows if r["t"] == t and k in r["res"]] for k in (COST, FREE)}
        s = {k: stats(v) for k, v in series.items()}
        rep["entries"][t] = {"name": name, "ledger": sid, "stats": s, "pass": passes(s[COST]),
                             "robust": {k: robust.summary(v, end=cache["end"]) for k, v in series.items()},
                             "rounds": rounds(series[COST], start)}
        days = live_days(sid)
        replay = dict(series[COST])
        both = [(d["ret"], replay[d["day"]]) for d in days if d["day"] in replay]
        rep["live"][sid] = {
            "days": days, "all": stats([(d["day"], d["ret"]) for d in days]),
            "after": stats([(d["day"], d["ret"]) for d in days if d["day"] > cache["end"]]),
            "at": dict(Counter(a for d in days for a in d["at"])),
            "pnl": sum(d["pnl"] for d in days),
            "overlap": {"n": len(both), "live": mean([a for a, _ in both]), "replay": mean([b for _, b in both]),
                        "same_sign": sum((a > 0) == (b > 0) for a, b in both)} if both else None}
    # both ledgers together, by day, in dollars: the numbers the question started from
    pnl: dict[str, float] = {}
    for sid in rep["live"]:
        for d in rep["live"][sid]["days"]:
            pnl[d["day"]] = pnl.get(d["day"], 0.0) + d["pnl"]
    v = sorted(pnl.values())
    best = max(pnl, key=pnl.get)
    rep["live_usd"] = {"days": len(v), "first": min(pnl), "last": max(pnl), "total": sum(v),
                       "minus3": sum(v[:-DROP_BEST]), "median": statistics.median(v), "wins": sum(x > 0 for x in v),
                       "best_day": best, "best": pnl[best]}
    return rep


def report(rep: dict) -> str:
    pct = lambda x: "—" if x is None else f"{x:+.1%}"
    usd = lambda x: "—" if x is None else (f"-${-x:,.0f}" if x < 0 else f"${x:,.0f}")
    num = lambda x: "—" if x is None else f"{x:g}"
    out = [f"# near 两本的规则在真实期权价上是不是正期望（每日实验 1，线索）{rep['generated']}", "",
           "探索档，结果只当线索。只研究，不改交易、不改配置、不下单。", "",
           "## 题目和读法（照 notes/experiments.md 12-04 晚那一行抄）", "",
           "- 题目：near 两本的规则（SPY 当天到期、离现价 0.3%、一半 3 倍其余翻倍后回落四成卖、否则 15:30；near-1000 09:35 进、"
           "near-500 10:00 进；押满）在真实期权价上每笔期望是正是负、是不是靠少数几天。用仓库里已缓存的真实期权回放："
           "`research/2026-10-13-zdte-timing.json`（09:35 / 10:00，2024-02 到 2026-10-12）、`research/2026-11-17-zdte-times.json`"
           "（10:00，到 2026-11-16，两档成本），再接上实盘 10-12 以后的成交",
           "- 事先写好的读法：每个进场时间分开看：买卖各多付 5% 后每笔平均 > 0、去掉最好 3 天仍 > 0、2024–2025 和 2026 两段都 > 0，"
           "三条都过才算「成立」；否则「不成立」。另外报：押满从 $500 / $1,000 起，按回放的日子顺序走，多少轮到 $10,000、多少轮归零、平均几笔归零",
           "- 结果会改变什么：成立：向用户提继续押满或加码（押满是用户 10-23 定的）；不成立：向用户提缩小押注或改成固定小额，"
           "等第 2、3 题（时机、仓位）一起给建议", "",
           f"这次实际用的数据：`research/{rep['source']}`（{rep['start']} 至 {rep['end']}，期权的分钟收盘价）。10:00 那一行就是 near-500 的规则；"
           "里面没有 09:35，用 09:45 代替 near-1000——是代替，不是同一个进场时间。10-13 那份缓存没有用，原因见「不足」。", "",
           "## 结果表", "",
           "每 $1 的收益（+100% = 翻倍，−100% = 全亏）。「5%/5%」= 买多付 5%、卖少拿 5%；「不计成本」放在旁边对照。", "",
           f"| 进场时间 | 成本 | 天数 | 平均 | 中位数 | 赚钱的天占比 | 去掉最好 {DROP_BEST} 天 | 2024–2025（天数） | 2026（天数） |",
           "|---|---|---|---|---|---|---|---|---|"]
    for t, e in rep["entries"].items():
        for k, cname in ((COST, "5%/5%"), (FREE, "不计成本")):
            s = e["stats"][k]
            if not s:
                out.append(f"| {e['name']} | {cname} | 0 | — | — | — | — | — | — |")
                continue
            out.append(f"| {e['name']} | {cname} | {s['n']} | {pct(s['mean'])} | {pct(s['median'])} | {s['win']:.0%} | "
                       f"{pct(s['minus3'])} | {pct(s['y2425'])}（{s['n2425']}） | {pct(s['y2026'])}（{s['n2026']}） |")
    out += ["", "最好的 3 天（5%/5%）："]
    for t, e in rep["entries"].items():
        s = e["stats"][COST]
        if s:
            out.append(f"- {e['name']}：" + "、".join(f"{d} {pct(r)}" for d, r in s["best3"]))
    out += ["", robust.table({f"{e['name']}，{cname}": e["robust"][k] for t, e in rep["entries"].items()
                              for k, cname in ((COST, "5%/5%"), (FREE, "不计成本"))}),
            "这张表的「多付成本后」是在该行已有的成本上再各加 5%：5%/5% 那一行等于买卖各付约 10%，不计成本那一行约等于 5%/5%"
            "（粗算，只把最后的收益打折，不重新判断卖点）。", "",
            "## 事先写好的读法的结论", ""]
    for t, e in rep["entries"].items():
        s = e["stats"][COST]
        if not s:
            out.append(f"- **{e['name']}：没有数据**")
            continue
        fails = [n for n, key in (("平均", "mean"), (f"去掉最好 {DROP_BEST} 天", "minus3"), ("2024–2025", "y2425"), ("2026", "y2026"))
                 if s[key] is None or s[key] <= 0]
        out.append(f"- **{e['name']}：{'成立' if e['pass'] else '不成立'}**。5%/5% 下平均 {pct(s['mean'])}、去掉最好 {DROP_BEST} 天 "
                   f"{pct(s['minus3'])}、2024–2025 {pct(s['y2425'])}、2026 {pct(s['y2026'])}；"
                   + ("四个数都大于零。" if e["pass"] else f"没过的：{'、'.join(fails)}。"))
    out += ["", "## 押满按轮走一遍", "",
            f"按回放的日子顺序，每天把账本全押上（账本 × (1 + 当天每 $1 收益)，5%/5% 成本）；到 ${TARGET:,.0f} 记一个 hero，"
            f"掉到 ${WIPED:,.0f} 以下（买不起一张）记归零，然后从起始金额重来。这是把这一条历史走一遍，不是预测。", "",
            "| 进场时间 | 起始 | 开过的轮数 | hero | 归零 | 每轮笔数中位数 | 归零的轮：平均 / 中位几笔 | 放进去 | 拿出来（hero 按 $10,000） | 净 | 最后一轮剩下 |",
            "|---|---|---|---|---|---|---|---|---|---|---|"]
    for t, e in rep["entries"].items():
        r = e["rounds"]
        zt = "—" if r["zero_trades_mean"] is None else f"{r['zero_trades_mean']:.1f} / {num(r['zero_trades_median'])}"
        out.append(f"| {e['name']} | {usd(r['start'])} | {r['started']} | {r['heroes']} | {r['zeros']} | {num(r['median_trades'])} | {zt} | "
                   f"{usd(r['put_in'])} | {usd(r['out_at_target'])} | {usd(r['out_at_target'] - r['put_in'])} | "
                   f"{usd(r['left'])}（走了 {r['left_trades']} 笔）|")
    out.append("")
    for t, e in rep["entries"].items():
        r = e["rounds"]
        out.append(f"- {e['name']}：hero 那几轮到线当天账本实际合计 {usd(r['out_actual'] - r['left'])}（按实际数算拿出来 {usd(r['out_actual'])}，"
                   f"净 {usd(r['out_actual'] - r['put_in'])}）；归零的轮剩下的零头合计 {usd(r['crumbs'])}，没算进「拿出来」。"
                   + (f"hero 的日子：{'、'.join(r['hero_days'])}。" if r["hero_days"] else "没有一轮到 $10,000。"))
    u = rep["live_usd"]
    out += ["", "## 实盘这 39 天", "",
            f"两本合在一起按天算（账本里的已卖出成交，{u['first']} 至 {u['last']}，{u['days']} 天）：合计 {usd(u['total'])}，"
            f"最好的一天 {u['best_day']} {usd(u['best'])}，去掉最好 {DROP_BEST} 天 {usd(u['minus3'])}，中位数的一天 {usd(u['median'])}，"
            f"{u['days']} 天里 {u['wins']} 天赚。下面是每 $1 的收益，一天一笔，和上面的回放分开，不算进成立不成立。", ""]
    if abs(u["total"] - NOTED["total"]) >= 1:
        out += [f"和题目里的数对不上的地方：题目写的是合计 {usd(NOTED['total'])}、去掉最好 {DROP_BEST} 天 {usd(NOTED['minus3'])}；"
                f"按账本现在的已卖出成交加出来是 {usd(u['total'])} 和 {usd(u['minus3'])}，两处都差 {usd(u['total'] - NOTED['total'])}。"
                "最好的一天、中位数、赢的天数都对得上，差在哪一天这里没查出来，要回头核对。", ""]
    out += [
            f"| 账本 | 范围 | 天数 | 平均 | 中位数 | 赚钱的天占比 | 去掉最好 {DROP_BEST} 天 |", "|---|---|---|---|---|---|---|"]
    for sid, lv in rep["live"].items():
        for label, s in ((f"全部（{lv['days'][0]['day']} 起）" if lv["days"] else "全部", lv["all"]),
                         (f"回放结束之后（{rep['end']} 以后）", lv["after"])):
            if s:
                out.append(f"| {sid} | {label} | {s['n']} | {pct(s['mean'])} | {pct(s['median'])} | {s['win']:.0%} | {pct(s['minus3'])} |")
            else:
                out.append(f"| {sid} | {label} | 0 | — | — | — | — |")
    out.append("")
    for sid, lv in rep["live"].items():
        at = "、".join(f"{k} {v} 天" for k, v in sorted(lv["at"].items()))
        o = lv["overlap"]
        line = f"- {sid}：账本记的进场时间 {at}；已卖出合计 {usd(lv['pnl'])}。"
        if o:
            line += (f"和回放重叠的 {o['n']} 天：实盘平均 {pct(o['live'])}，回放同样这些天（5%/5%）平均 {pct(o['replay'])}，"
                     f"{o['same_sign']} 天赚亏方向一致。")
        out.append(line)
    out += ["", "## 不足", "",
            "- 09:45 是代替：near-1000 计划里写 09:35，账本上实际记的是 09:40（10-22 以前记的是 10:00）；回放里最早只有 09:45，"
            "所以 09:45 那一行的结论不能直接算在 near-1000 头上。",
            "- 题目那一行点名的 `research/2026-10-13-zdte-timing.json` 有 09:35，但那份回放的是离现价 0.6%、买卖各 10% 成本，"
            "不是 near 的 0.3%，所以没有拿来用；09:35 在 0.3% 这条规则上还没有真实期权价的回放。",
            "- 回放用期权的分钟收盘价判断卖出，不算一分钟之内的最高价；实盘的 3 倍止盈是挂在券商的单，分钟内碰到就成交，"
            "所以大赚的日子实盘可能比回放卖得好，也可能相反（收盘价回放不知道买卖价差有多宽）。",
            "- 只有 2024-02 以后的日子，不到三年，没有经历过长的下跌市。",
            f"- 按轮走是一条路径，不是预测：换一个起始日，hero 和归零的次数都会变。归零线这里用 ${WIPED:,.0f}；"
            "实盘是起始金额的 10%（$1,000 的账本是 $100）或买不起一张，会比这里早一点归零。",
            "- 回放每天都是 100% 押上、可以买零碎的张数；实盘只能买整张，账本记的每天买入金额经常不到账本的全部，"
            "所以实盘的轮数和这里对不上。",
            "- 实盘每 $1 的收益是「当天卖出的钱 / 当天买入的钱 − 1」，一天一笔；39 天样本很小，平均数主要是几天大赚撑的。"]
    if rep["checks"]:
        out += ["- 数据里看到的：" + "；".join(rep["checks"]) + "。"]
    return "\n".join(out) + "\n"


def main() -> None:
    rep = run()
    save("near-check", rep, report(rep))


if __name__ == "__main__":
    sys.exit(main())
