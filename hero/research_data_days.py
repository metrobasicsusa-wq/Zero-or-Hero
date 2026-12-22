"""Experiment item 10 (written 2026-12-06, run 2026-12-22): are data-release days worse for the two near books?

The near books buy one same-day SPY option, 0.3% out, in the direction of the open -> 10:00 (or 09:45) move.  The replay
is the stored one with real option prices (research/2026-11-17-zdte-times.json); nothing is fetched for it.

Line, as written on 12-06: no use if the two groups differ by less than 5 points per trade, or if the difference comes
only from the Fed days.  Added on 12-22 before the 2016-2018 days were looked at: the Fed-day reason (the morning's
direction does not carry on) counts as confirmed only if, on the 24 Fed days of 2016-2018, the move from 10:00 to 15:30 in
the morning's direction is below ordinary days AND carries on less than half the time.

Exploration: no orders, no config.
Run: python -m hero.research_data_days            (add --check to recompute and compare with the stored json)
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

from hero import robust
from hero.research_cpi_opex import ALL_CPI
from hero.research_eventday import CPI, JOBS
from hero.research_near_noise import CACHE, SIDE
from hero.research_signals import FOMC

ROOT = Path(__file__).resolve().parent.parent
LINES = ROOT / "research" / "2026-11-17-zdte-lines.json"          # the same trade on QQQ and IWM at 10:00
SHARES = ROOT / "research" / "2026-11-05-zdte-logic.json"         # SPY at the open, 10:00 and 15:30 since 2016
OUT = ROOT / "research" / "2026-12-22-data-days"
STAMP = "2026-12-22"
GAP = 0.05
# releases after the shared tables end; both dates are in macro/briefings of that morning
CPI_DAYS = set(CPI) | {"2026-11-10"}
JOB_DAYS = set(JOBS) | {"2026-11-06"}
FED_DAYS = set(FOMC)
# federalreserve.gov/monetarypolicy/fomchistorical2016.htm, 2017, 2018: statement days of the scheduled meetings
FED_2016_18 = {"2016-01-27", "2016-03-16", "2016-04-27", "2016-06-15", "2016-07-27", "2016-09-21", "2016-11-02", "2016-12-14",
               "2017-02-01", "2017-03-15", "2017-05-03", "2017-06-14", "2017-07-26", "2017-09-20", "2017-11-01", "2017-12-13",
               "2018-01-31", "2018-03-21", "2018-05-02", "2018-06-13", "2018-08-01", "2018-09-26", "2018-11-08", "2018-12-19"}
COSTS = {"mid": "每边 0.54%（插值）", "cost": "每边 5%"}


def mean(v) -> float | None:
    v = list(v)
    return statistics.mean(v) if v else None


def price(res: dict) -> dict[str, float]:
    free, five = res["0/0"], res["0.05/0.05"]
    return {"mid": free + (five - free) * SIDE / 0.05, "cost": five}


def group_of(day: str) -> str:
    if day in FED_DAYS:
        return "fed"
    return "print" if day in CPI_DAYS or day in JOB_DAYS else "ordinary"


def stats(v: list[float]) -> dict:
    return {"n": len(v), "mean": mean(v), "median": statistics.median(v) if v else None,
            "win": sum(x > 0 for x in v) / len(v) if v else None}


def split(series: dict[str, float]) -> dict:
    days = sorted(series)
    out = {g: stats([series[d] for d in days if group_of(d) == g]) for g in ("fed", "print", "ordinary")}
    out["data"] = stats([series[d] for d in days if group_of(d) != "ordinary"])
    out["cpi"] = stats([series[d] for d in days if d in CPI_DAYS])
    out["jobs"] = stats([series[d] for d in days if d in JOB_DAYS])
    out["years"] = {y: {k: stats([series[d] for d in days if d[:4] == y and (group_of(d) == "ordinary") == (k == "ordinary")])
                        for k in ("data", "ordinary")} for y in sorted({d[:4] for d in days})}
    out["gap"] = out["data"]["mean"] - out["ordinary"]["mean"]
    out["gap_no_fed"] = out["print"]["mean"] - out["ordinary"]["mean"]
    return out


def verdict(s: dict) -> str:
    if abs(s["gap"]) < GAP:
        return "没用：两组差不到 5 个点"
    if abs(s["gap_no_fed"]) < GAP:
        return "没用：差别只来自议息日"
    return "有差别"


def carry(shares: list[dict], lo: str, hi: str, fed: set[str]) -> dict:
    x = {r["day"]: (r["p1530"] / r["p10"] - 1) * (1 if r["p10"] > r["o"] else -1)
         for r in shares if lo <= r["day"] <= hi and r["p10"] != r["o"]}
    other = set(ALL_CPI) | CPI_DAYS | JOB_DAYS
    return {"fed": stats([x[d] for d in sorted(x) if d in fed]),
            "ordinary": stats([x[d] for d in sorted(x) if d not in fed and d not in other])}


def run() -> dict:
    times = json.loads(CACHE.read_text())["rows"]
    lines: dict[str, dict[str, dict]] = {}
    for r in times:
        lines.setdefault(f"SPY {r['t']}", {})[r["day"]] = price(r["res"])
    for r in json.loads(LINES.read_text())["rows"]:
        if r["dte"] == 0:
            lines.setdefault(f"{r['und']} 10:00", {})[r["day"]] = price(r["res"])
    shares = json.loads(SHARES.read_text())["shares"]
    out = {"generated": STAMP, "sources": [CACHE.name, LINES.name, SHARES.name], "lines": {}, "carry": {}, "robust": {}}
    for name in sorted(lines):
        out["lines"][name] = {c: split({d: p[c] for d, p in lines[name].items()}) for c in COSTS}
        out["lines"][name]["days"] = [min(lines[name]), max(lines[name])]
    for name in ("SPY 10:00", "SPY 09:45"):
        for g, label in (("fed", "议息日"), ("print", "CPI / 非农"), ("ordinary", "平常日")):
            out["robust"][f"{name} {label}"] = robust.summary(
                [(d, p["mid"]) for d, p in sorted(lines[name].items()) if group_of(d) == g], end=max(lines[name]))
    out["carry"] = {"2016–2018（没看过的）": carry(shares, "2016-01-01", "2018-12-31", FED_2016_18),
                    "2019 到 2024-01": carry(shares, "2019-01-01", "2024-01-31", FED_DAYS),
                    "2024-02 起（有期权价的那段）": carry(shares, "2024-02-01", "2026-12-31", FED_DAYS),
                    "2016 年起合起来": carry(shares, "2016-01-01", "2026-12-31", FED_DAYS | FED_2016_18)}
    fresh = out["carry"]["2016–2018（没看过的）"]
    out["fresh_line"] = {"below_ordinary": fresh["fed"]["mean"] < fresh["ordinary"]["mean"], "under_half": fresh["fed"]["win"] < 0.5}
    out["verdict"] = {f"{n}，{COSTS[c]}": verdict(out["lines"][n][c]) for n in ("SPY 10:00", "SPY 09:45") for c in COSTS}
    return out


def pct(x: float | None) -> str:
    return "—" if x is None else f"{100 * x:+.1f}%"


def cell(s: dict) -> str:
    return f"{s['n']} 天 {pct(s['mean'])}（赚 {s['win']:.0%}）" if s["n"] else "—"


def report(rep: dict) -> str:
    out = ["# 数据日当天到期的单子该不该少押（待做 10）2026-12-22", "",
           "探索档，结果标「线索」；不改规则、不下单。问题和「没用」的线是 12-06 写的：两组每笔平均差不到 5 个点，或差别只来自议息日那 22 天，"
           "就算没用。数据是现成的真实期权价回放（2024-02-01 到 2026-11-16，每天买一张 SPY 当天到期、离现价 0.3%），没有另取期权价。"
           "数据日 = CPI、非农（都是开盘前 08:30 公布）和美联储议息日（14:00 公布）。", "", "## 一、near 两本", "",
           "| 哪一本 | 成本 | 议息日 | CPI | 非农 | 平常日 | 数据日 − 平常日 | 去掉议息日以后 | 按 12-06 的线 |", "|---|---|---|---|---|---|---|---|---|"]
    for n, book in (("SPY 10:00", "near-500（10:00）"), ("SPY 09:45", "near-1000（09:45）")):
        for c, lab in COSTS.items():
            s = rep["lines"][n][c]
            out.append(f"| {book} | {lab} | {cell(s['fed'])} | {cell(s['cpi'])} | {cell(s['jobs'])} | {cell(s['ordinary'])} | "
                       f"{100 * s['gap']:+.1f} 点 | {100 * s['gap_no_fed']:+.1f} 点 | {verdict(s)} |")
    out += ["", "逐年（每边 0.54%）：" + "；".join(
        f"{b} " + "、".join(f"{y} 数据日 {pct(v['data']['mean'])} 对平常日 {pct(v['ordinary']['mean'])}" for y, v in rep["lines"][n]["mid"]["years"].items())
        for n, b in (("SPY 10:00", "10:00"), ("SPY 09:45", "09:45"))) + "。", "",
        "## 二、同样的单子换时刻、换标的（每边 0.54%）", "", "| 单子 | 议息日 | CPI / 非农 | 平常日 |", "|---|---|---|---|"]
    for n, v in rep["lines"].items():
        s = v["mid"]
        out.append(f"| {n} | {cell(s['fed'])} | {cell(s['print'])} | {cell(s['ordinary'])} |")
    out += ["", "议息日 7 条线全部更差，但用的是同样那 22 天，不能当成 7 次证据。", "",
            "## 三、原因站不站得住：SPY 早上的方向走不走得到 15:30", "",
            "顺着开盘到 10:00 的方向，10:00 到 15:30 走了多少。先看的是 2019 年起的，像是个原因；所以写了一条线再去看没看过的 2016–2018："
            "议息日的平均低于平常日，而且接着走的不到一半，才算对上。", "", "| 哪一段 | 议息日 | 平常日 |", "|---|---|---|"]
    for n, v in rep["carry"].items():
        f, o = v["fed"], v["ordinary"]
        out.append(f"| {n} | {f['n']} 天，平均 {1e4 * f['mean']:+.1f} 个基点，接着走 {f['win']:.0%} | {o['n']} 天，{1e4 * o['mean']:+.1f} 个基点，{o['win']:.0%} |")
    ok = all(rep["fresh_line"].values())
    out += ["", f"2016–2018：平均低于平常日 {'是' if rep['fresh_line']['below_ordinary'] else '否'}，接着走不到一半 "
            f"{'是' if rep['fresh_line']['under_half'] else '否'} → **{'对上' if ok else '没对上'}**。", "",
            "## 四、结论", "",
            "- **CPI、非农日：证据不够，照常下注。** 10:00 那一本按线是「没用」；09:45 那一本按线是「有差别」（差 11 个点左右），"
            "但没强到改规则：2025 年是反的，63 天的误差也盖得住这个差。",
            "- **议息日：真实期权价上明显更差，但不改规则。** 只有 22 天；「早盘方向走不到收盘」这个原因放到没看过的三年没对上。"
            "下一个议息日是 2027-01-27，照常下注，每次记一行，2027 年 8 次满了再看。",
            "", robust.table(rep["robust"], "稳健性检查（每边 0.54%）"), "## 不足", "",
            "- 议息日只有 22 天，任何一两天都能改变平均数；中位数在两组里都是大亏，这类单子本来就靠少数几天。",
            "- 「没用」的线是 12-06 写的，但议息日那 22 天当时已经描述过一次（12-05 晚实验 2），不算没看过；第三节 2019 年起的数也是先看后想的，只有 2016–2018 是先写线再看。",
            "- 每边 0.54% 是在 0 和 5% 两档之间直线插值（12-15 晚量的真实成交成本），偏乐观的可能在 `research/2026-12-15-cost-audit.md` 里写过。",
            "- 没查 PCE、GDP、零售销售这些日子，也没查「数据前一天买、拿过公布」的单子。", "",
            "重跑：`python3 -m hero.research_data_days`；`--check` 重算后和本页的 json 比对。", ""]
    return "\n".join(out)


def main() -> int:
    rep = run()
    if "--check" in sys.argv[1:]:
        same = json.loads(json.dumps(rep, ensure_ascii=False)) == json.loads(OUT.with_suffix(".json").read_text())
        print("check", "OK" if same else "DIFFERENT")
        return 0 if same else 1
    OUT.with_suffix(".json").write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n")
    OUT.with_suffix(".md").write_text(report(rep))
    print(json.dumps(rep["verdict"], ensure_ascii=False), rep["fresh_line"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
