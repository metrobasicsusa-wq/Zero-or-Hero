"""Which of the rules still sending paper orders keeps its seat? (Sunday 12-27, second pass; notes/experiments.md 待做 37.
The line was committed there before this ran.)

One yardstick for all of them: the long history stored before each went live (real option prices), re-read at the cost our
own buys have paid. Cost c = the median half spread of the rule's quoted buys (11-20 to END) when there are MIN_QUOTED of
them, else of the same kind of contract (single-stock options one to two weeks out: the three wk ledgers and the three
dip-week ledgers together). Near uses the cost measured on 12-16 and that day's replay.

  1  mean > 0, and still > 0 without the best three trades
  2  with another way of measuring the cost that is just as reasonable (mean half spread for the median; for near 0.54% a
     side and at least a cent) the mean keeps its sign
  both -> the seat stays as it is; mean > 0 but (1) or (2) fails -> cannot tell: at most 0.3% of the account a trade;
  mean <= 0 -> on paper only

Described only: the same trades split on SPY's 21-session return the evening before (rising / falling months), and what the
real orders did from 12-10 on. Offline, no orders, no config.

Run: python3 -m hero.research_seat            write research/2026-12-27-seat.{json,md}
     python3 -m hero.research_seat --check    recompute and compare
"""

from __future__ import annotations

import bisect
import json
import re
import statistics
import sys
from datetime import date

from hero import daybook, goal
from hero import research_ledger_fillcost as lf
from hero import research_near_fillcost as nf

ROOT = goal.ROOT
PAGE = ROOT / "research" / "2026-12-27-seat"
END, MIN_QUOTED, DROP, SMALL = "2026-12-24", 10, 3, 0.003
FAMILY = ("wk-trend", "wk-momo", "wk-news", "dipweek", "dipweek-hold", "dipweek-take")
LIVE_FROM, PULLBACK_FROM = "2026-12-10", "2026-10-26"
QUOTE = re.compile(r"买价 \$([\d.]+) / 卖价 \$([\d.]+)")
KEEP, SHRINK, PAPER = "留，大小不动", "说不清：留，每笔最多押净值 0.3%", "转只演算"


def quotes() -> dict[str, list[dict]]:
    evs = [e for e in nf.lines(nf.JOURNAL / "trades.jsonl")
           if e.get("kind") in ("sleeve_buy", "sleeve_fill") and e.get("sleeve") and not e.get("dry_run")]
    rows, _ = nf.buys(evs)
    out: dict[str, list[dict]] = {}
    for r in rows:
        if r["day"] <= END and r["mid"] is not None:
            out.setdefault(goal.method(r["ledger"]), []).append(r)
    return out


def _json(name: str):
    return json.loads((ROOT / "research" / name).read_text(encoding="utf-8"))


def histories() -> dict[str, dict]:
    """rule -> its stored trades as (day, result per $1) and the cost the study took on each side."""
    news = [(r["week"], r["r2"]) for r in _json("2026-10-07-weekly-news.json")["rows"] if r.get("way") == "sentiment" and r.get("r2") is not None]
    pead = [(r["day"], r["res"]["trail2"]) for r in _json("2026-10-13-pead.json")["rows"] if r["kind"] == "C" and r["gap"] >= 0.10]
    out = {"wk-news": {"rows": news, "c0": 0.10, "of": "wk-news"}, "pead（高开 10% 以上）": {"rows": pead, "c0": 0.10, "of": "pead"}}
    rows = _json("2026-10-23-pullback.json")["rows"]
    for leg, name in (("atm", "pullback 平值"), ("otm3", "pullback 价外 3%")):
        pick = {}
        for r in rows:
            if r["leg"] == leg and r["mom"] >= 0.2 and not r["up_day"] and 8 <= (date.fromisoformat(r["expiry"]) - date.fromisoformat(r["day"])).days <= 12:
                if r["day"] not in pick or r["from_high"] < pick[r["day"]]["from_high"]:
                    pick[r["day"]] = r
        out[name] = {"rows": [(d, r["res"]["trail2"]) for d, r in sorted(pick.items())], "c0": 0.05, "of": "pullback"}
    return out


def trimmed(xs: list[float], k: int = DROP) -> float:
    return statistics.mean(sorted(xs)[:-k])


def verdict(mean: float, trim: float, other: float) -> str:
    if mean <= 0:
        return PAPER
    return KEEP if trim > 0 and other > 0 else SHRINK


def month_side() -> tuple[list[str], list[float]]:
    cards = daybook.load()
    return [c["day"] for c in cards], [c["c"] for c in cards]


def split(rows: list[tuple[str, float]], days: list[str], closes: list[float]) -> dict:
    """The trades by SPY's 21-session return the evening before."""
    out = {"rising": [], "falling": []}
    for d, x in rows:
        i = bisect.bisect_left(days, d) - 1                       # the last close before that day
        if i >= 21:
            out["rising" if closes[i] / closes[i - 21] > 1 else "falling"].append(x)
    return {k: {"n": len(v), "mean": round(statistics.mean(v), 4) if v else None, "trim": round(trimmed(v), 4) if len(v) > DROP + 2 else None} for k, v in out.items()}


def live_since(ledgers: tuple[str, ...]) -> dict:
    s = json.loads((ROOT / "journal-s500" / "sleeves.json").read_text())["sleeves"]
    xs = [t["proceeds"] - t["paid"] for i in ledgers for t in s[i]["closed"] if t["opened"][:10] >= LIVE_FROM]
    return {"n": len(xs), "won": sum(x > 0 for x in xs), "pnl": round(sum(xs))}


def run() -> dict:
    by, (days, closes) = quotes(), month_side()
    fam = [r for m in FAMILY for r in by.get(m, [])]
    med = lambda rs: statistics.median(r["half_spread"] for r in rs)                 # noqa: E731
    avg = lambda rs: statistics.mean(r["half_spread"] for r in rs)                   # noqa: E731
    out = {}
    for name, h in histories().items():
        own = by.get(h["of"], [])
        src = own if len(own) >= MIN_QUOTED else fam
        c, c2 = med(src), avg(src)
        moved = [(d, lf.move(x, h["c0"], c)) for d, x in h["rows"]]
        xs = [x for _, x in moved]
        mean, trim, other = statistics.mean(xs), trimmed(xs), statistics.mean(lf.move(x, h["c0"], c2) for _, x in h["rows"])
        paid = [r["fill_vs_mid"] for r in own]
        out[name] = {"n": len(xs), "own_quotes": len(own), "paid_over_mid": round(statistics.median(paid), 4) if len(paid) >= MIN_QUOTED else None, "cost_from": "自己" if src is own else "同类", "quotes": len(src), "c": round(c, 4), "c_other": round(c2, 4),
                     "study_cost": h["c0"], "study_mean": round(statistics.mean(x for _, x in h["rows"]), 4), "mean": round(mean, 4), "trim": round(trim, 4),
                     "other": round(other, 4), "break_even": round(lf.break_even(statistics.mean(x for _, x in h["rows"]), h["c0"]) or 0, 4),
                     "months": split(moved, days, closes), "verdict": verdict(mean, trim, other)}
    rep = _json("2026-12-16-near-fills.json")["replay"]
    free = _json("2026-12-10-zdte-spike.json")["rows"]
    for slot, name in (("10:00", "near-500（10:00）"), ("09:45", "near-1000（09:35，回放用 09:45）")):
        s, o = rep[slot]["summary"]["实测成本（选中的说法）"], rep[slot]["summary"]["0.54% 带一分钱下限"]
        rows = [(r["day"], r["res"]["0/0"]["close"]["take3_trail"]) for r in free if r["t"] == slot]
        shift = s["mean"] - statistics.mean(x for _, x in rows)   # the free results moved down to the measured mean: only for the month split
        out[name] = {"n": s["n"], "own_quotes": None, "cost_from": "12-16 量的", "mean": round(s["mean"], 4), "trim": round(s["trim"], 4), "other": round(o["mean"], 4),
                     "months": split([(d, x + shift) for d, x in rows], days, closes), "verdict": verdict(s["mean"], s["trim"], o["mean"])}
    live = {"near-500": ("spy0dte-near-500",), "near-1000": ("spy0dte-near-1000",), "wk-news": ("wk-news-500", "wk-news-1000"), "pead": ("pead-500",),
            "pullback": ("pullback-500", "pullback-1000")}
    return {"end": END, "family_quotes": len(fam), "rules": out, "live_since": {k: live_since(v) for k, v in live.items()}, "live_from": LIVE_FROM}


def quiet() -> dict:
    """The pullback ledgers since they went live: orders sent, and the quotes their 10% spread cap turned down."""
    ids, orders, quotes_ = ("pullback-500", "pullback-1000"), 0, []
    for e in nf.lines(nf.JOURNAL / "trades.jsonl"):
        if e.get("sleeve") not in ids or e["ts"][:10] > END:
            continue
        orders += e["kind"] == "sleeve_buy"
        m = QUOTE.search(e.get("why", "")) if e["kind"] == "sleeve_skip" else None
        if m:
            b, a = float(m.group(1)), float(m.group(2))
            quotes_.append((e["ts"][:10], (a - b) / (a + b)))
    hs = [h for _, h in quotes_]
    days, _ = month_side()
    c = statistics.median(hs)
    left = {n: round(statistics.mean(lf.move(x, h["c0"], c) for _, x in h["rows"]), 4) for n, h in histories().items() if n.startswith("pullback")}
    return {"orders": orders, "sessions": sum(PULLBACK_FROM <= d <= END for d in days), "turned_down": len(hs), "on_days": len({d for d, _ in quotes_}),
            "half_spread_median": round(c, 4), "half_spread_mean": round(statistics.mean(hs), 4),
            "half_spread_min": round(min(hs), 4), "half_spread_max": round(max(hs), 4), "history_at_that_median": left}


def pct(x) -> str:
    return "—" if x is None else f"{x:+.1%}"


def page(d: dict) -> str:
    r, q, live = d["rules"], d["quiet"], d["live_since"]
    news, near = r["wk-news"], r["near-500（10:00）"]
    out = ["# 还在下真单的规则，谁有资格留（12-27，周日第二遍）", "",
           f"**结论**：七本里停两本、缩一本。`wk-news`（周一按周末新闻挑股）的长历史按我们自己量到的买卖价差算是 {pct(news['mean'])}，不赚，12-28 起转只演算；"
           f"`spy0dte-near-500`（10:00 买 SPY 当天到期）是 {pct(near['mean'])}，去掉最好 3 笔就是 {pct(near['trim'])}，说不清，每次从净值 0.5% 减到 0.3%；"
           "`near-1000`、`pead-500`、`pullback` 两本过线，大小不动。", "",
           f"**顺着查出来的更要紧**：历史最好的两条规则其实没在做。`pullback` 两本从 10-26 到 12-24 一张单都没下过，`pead-500` 两个月只做了 2 笔。"
           "原因是两道门：一张合约比账本里的现金贵就跳过（$500 那本只买得起 $5 以内的），以前连日志都不写；`pullback` 还有「买卖价差超过中间价 10% 就换下一只」。"
           "这两道门该不该放宽，另开一次实验查（`notes/experiments.md` 待做 38），这一页不下结论。", "",
           "事先写的线和做法在 `notes/experiments.md` 待做 37，写完推上去才开始算。", "", "## 一把尺子量下来", "",
           "| 规则 | 笔数 | 研究时平均（按它自己假设的成本） | 我们量到的成本（每边） | 按这个成本 | 去掉最好 3 笔 | 换一种量成本的办法 | 最多付得起的成本 | 判断 |",
           "|---|---|---|---|---|---|---|---|---|"]
    for k, v in r.items():
        cost = f"{v['c']:.1%}（{v['cost_from']}的 {v['quotes']} 笔报价）" if "c" in v else "0.5%–0.6%（12-16 按成交价量的）"
        study = f"{pct(v['study_mean'])}（{v['study_cost']:.0%}）" if "study_mean" in v else "—"
        out.append(f"| {k} | {v['n']} | {study} | {cost} | {pct(v['mean'])} | {pct(v['trim'])} | {pct(v['other'])} | "
                   f"{format(v['break_even'], '.1%') if v.get('break_even') else '—'} | {v['verdict']} |")
    out += ["", "怎么读：平均是每押 $1 平均多赚 / 少赚多少。成本用「半个价差」=（卖价 − 买价）÷ 2 ÷ 中间价。线是：平均大于 0、去掉最好 3 笔还大于 0、换一种量成本的办法符号不变，三样都过才照旧。", "",
            "## 只描述，不当线", "", "**按 SPY 过去一个月是涨是跌拆开**（claude-b 的当天到期单只在下跌的月份赚，所以照着拆一遍）", "",
            "| 规则 | 上涨的月份：笔数 | 平均 | 去掉最好 3 笔 | 下跌的月份：笔数 | 平均 | 去掉最好 3 笔 |", "|---|---|---|---|---|---|---|"]
    for k, v in r.items():
        a, b = v["months"]["rising"], v["months"]["falling"]
        out.append(f"| {k} | {a['n']} | {pct(a['mean'])} | {pct(a['trim'])} | {b['n']} | {pct(b['mean'])} | {pct(b['trim'])} |")
    out += ["", "`pullback` 在下跌的月份是亏的（两种买法都是，各 23 天），`near` 两档涨跌差不多。23 天太少，不拿它加开关。", "",
            f"**12-10 以来的真单**（改成每次押净值 0.5% 之后）：near-500 {live['near-500']['n']} 笔赢 {live['near-500']['won']} 笔、{live['near-500']['pnl']:+,} 美元；"
            f"near-1000 {live['near-1000']['n']} 笔赢 {live['near-1000']['won']} 笔、{live['near-1000']['pnl']:+,}；wk-news {live['wk-news']['n']} 笔赢 {live['wk-news']['won']} 笔、"
            f"{live['wk-news']['pnl']:+,}；pead、pullback 一笔没有。", "",
            "## 为什么 pullback 一张没买过", "",
            f"10-26 到 12-24 的 {q['sessions']} 个交易日，两本下单 {q['orders']} 次。价差那道门在 {q['on_days']} 天里拦下 {q['turned_down']} 次报价，"
            f"这些报价的半个价差中位数 {q['half_spread_median']:.1%}（最窄 {q['half_spread_min']:.1%}、最宽 {q['half_spread_max']:.1%}）。"
            f"平值那种的长历史最多付得起 {r['pullback 平值']['break_even']:.1%}，价外 3% 那种 {r['pullback 价外 3%']['break_even']:.1%}，多数被拦下的报价还在这个范围里："
            f"照这个中位数付，长历史还剩 {pct(q['history_at_that_median']['pullback 平值'])} 和 {pct(q['history_at_that_median']['pullback 价外 3%'])}。"
            "买不起的那些以前没写日志，数不出来；12-28 起每次都写一行（`hero/sleeve_rules.py` 的 `out_of_reach`）。", "",
            "## 改了什么，怎么改回去", "",
            "- `wk-news-500 / -1000` 加 `stop_entries`，新开 `wk-news-plan-500 / -1000` 照同一条规则演算。改回去：去掉 `stop_entries`。",
            "- `spy0dte-near-500` 的 `equity_stake` 0.005 → 0.003。0.3% 大约 $138，一张贵过它的日子买不起（12-10 到 12-23 的 10 天里有 4 天），所以另开 `spy0dte-near-plan-500` 按原来的 0.5% 天天记，免得样本只剩便宜的日子。改回去：换回 0.005。",
            "- 恢复 `wk-news` 真单的线：演算满 20 笔、合计赚、去掉最好 3 笔还赚，而且那时量到的价差要窄到让长历史也是正的"
            f"（半个价差 {news['break_even']:.1%} 以内）。", "",
            "## 不足", "",
            "- 这些长历史用的股票池都是 2026 年 10 月定的，回头看偏乐观；`pullback` 那一格是大约 30 种切法里最好的，`pead` 的 10% 门槛是看过 5% 不行之后挑的，near 是几十条里挑的。这把尺子量的是「成本够不够付」，不是「规则是不是真的」。",
            f"- `pead`、`pullback` 没有自己的报价，借的是同类合约（一到两周到期的个股期权，{d['family_quotes']} 笔，中位 {r['pullback 平值']['c']:.1%}）。`pullback` 在 15:50 真碰到的报价比这宽得多（上一节），它这一行的「过线」偏松。",
            f"- `wk-news` 的符号差得很近：按中位数的成本 {pct(news['mean'])}，付得起的上限是半个价差 {news['break_even']:.1%}，量到的是 {news['c']:.1%}。换成平均数（{news['c_other']:.1%}）就是 {pct(news['other'])}，按真实成交价算买入比中间价多付的中位数是 {news['paid_over_mid']:.1%}，也付不起。",
            f"- 它的报价只有 {news['quotes']} 笔、5 个周一。原来约定满 30 笔才量，这次提前量了，线是量之前写的。", "",
            "复现：`python3 -m hero.research_seat`（写这一页）、`python3 -m hero.research_seat --check`（重算对一遍）。离线，不下单，不改配置。", ""]
    return "\n".join(out)


def main() -> int:
    d = {**run(), "quiet": quiet()}
    if "--check" in sys.argv:
        old = json.loads(PAGE.with_suffix(".json").read_text(encoding="utf-8"))
        same = json.loads(json.dumps(d, ensure_ascii=False)) == old and PAGE.with_suffix(".md").read_text(encoding="utf-8") == page(d)
        print("一致" if same else "对不上")
        return 0 if same else 1
    PAGE.with_suffix(".json").write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    PAGE.with_suffix(".md").write_text(page(d), encoding="utf-8")
    print(page(d))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
