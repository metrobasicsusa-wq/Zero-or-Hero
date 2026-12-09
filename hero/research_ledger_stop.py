"""Daily experiment 4 (12-08 evening): the ledgers that lost real money -- bad luck, or was the long history negative?

Question: for every method (ledger id without the size and the plan mark) of the multi-ledger paper account whose
real trades closed at a loss in total, put the two months of live trades beside the longer backtest that was saved
before it went live. Output: a "stop / shrink / keep" table. Only a suggestion: config/s500.json is the user's call.

Data, all local: hero.goal.load (every closed trade of journal-s500, real and plan, 2026-10-12 to 2026-12-08),
hero.goal.PRIORS (the saved studies and how each ledger's rule is read out of them, costs as written there),
config/s500.json (which ledgers are plan only). Every string of trades also goes through hero.robust.

The reading was written in notes/experiments.md (12-08 evening row) and committed before this ran; it is applied as
written. Per trade: got / paid - 1, equal weight. Live = real plus plan trades together when compared with the long
history; real alone is shown beside it.
  A "the rule itself": long-history mean per $1 <= 0; or no long history, live >= 30 trades and the 5th-95th
     percentile interval of the resampled live mean wholly below 0.
  B "a few trades": long-history mean > 0 but without its best 3 trades <= 0, or its last 3 months <= 0.
  C "worse than luck": long history passes B's two checks and the live mean is under the 5th percentile of 10,000
     means of "as many trades as live", drawn with replacement from the long history.
  D "cannot tell luck yet": the same, live mean between the 5th and 95th percentile (above the 95th: here too, noted).
  E "too few": no long history, and fewer than 30 live trades or the interval crosses 0.
Advice by class: A stop (plan only); B, C shrink and check the fills; D keep, do not add; E plan only until 30 trades.
One generator, random.Random(20261208), used by the methods in name order, so a re-run prints the same numbers.
Useless if fewer than 3 losing methods have a long history: then the conclusion says this cannot answer it.

Exploration only (a lead, not a conclusion): no network, no orders, no config. Run: python -m hero.research_ledger_stop
"""

from __future__ import annotations

import json
import math
import random
import sys
import time
from pathlib import Path

from hero import goal, robust

SEED = 20261208                    # fixed: one generator, the losing methods in name order
ROOT = Path(__file__).resolve().parent.parent
NAME = "2026-12-08-ledger-stop"    # fixed file name, so a re-run overwrites the same two files
TODAY, END = "2026-12-09", "2026-12-08"   # goal.load's "today"; trades closed after END are left out
DRAWS = 10_000
MIN_N = 30                         # classes A / E without a long history
LO, HI = 0.05, 0.95
STILL = 10                         # "still trading": last real close within the last 10 trading days of the data
CLASSES = {"甲": "规则本身", "乙": "靠少数几笔", "丙": "实盘比长历史差得不像运气", "丁": "运气还说不清", "戊": "样本不够"}
ADVICE = {"甲": "停（转只演算）", "乙": "缩小并查执行", "丙": "缩小并查执行", "丁": "留着、不加", "戊": "只演算攒到 30 笔"}
FIVE = "买入多付 5%、卖出少拿 5%"
OLD_SPY = "2026-10-20"             # config note of spy0dte-500: before this day the ledger was 0.6% out, every day
# how far the long history matches the ledger: goal.PRIORS' comments and the ledgers' own terms in config/s500.json
MATCH = {
    "spy0dte-near": "09:35 进场的那本用回测 09:45 的行代替；10:00 和 09:45 两个进场各读一遍",
    "spy0dte": "回测是现行规则（10:00、离现价 0.3%、离开盘 ≥0.5% 才做）；回测是一半 3 倍卖，$1,000 那本是 5 倍；账本 10-20 以前是旧规则（离现价 0.6%、天天做）",
    "qqq0dte": "回测是 10:00 进场、离现价 0.3%；账本是 09:35 进场，$500 那本离现价 0.6%",
    "wk-news": "回测是 10-07 周内研究里按消息挑的那一路、2 倍止盈",
    "wk-trend": "回测是 10-07 周内研究里随机挑、按趋势的那一路、2 倍止盈；$1,000 那本是 3 倍止盈",
    "dipweek": "回测没有波动门槛（账本在 SPY 20 日波动低于 10.3% 时不做）；价外 3% 和平值两本各读一遍",
    "dipweek-hold": "回测没有波动门槛（账本在 SPY 20 日波动低于 10.3% 时不做）；价外 3% 和平值两本各读一遍",
    "dipweek-take": "回测没有波动门槛（账本在 SPY 20 日波动低于 10.3% 时不做）；价外 3% 和平值两本各读一遍",
    "overnight": "回测每天只取 50 日均线上方涨得最多的一只看涨；账本另外只在期权价差 ≤10% 的名字里选",
    "pead": "回测把高开 5% 以上和 10% 以上各读一遍（$1,000 那本 5%、$500 那本 10%），高开 10% 以上的算了两遍",
    "nvda0dte": "回测 10:00、离现价 0.6%，3 倍和 5 倍两种卖法各读一遍",
    "tsla0dte": "回测离现价 0.6%、3 倍，10:00 和 09:35 两个进场各读一遍",
    "tsla0dte-5x": "回测 10:00、5 倍，离现价 0.6% 和 0.3% 各读一遍",
}


def ret(t: dict) -> float:
    return t["got"] / t["paid"] - 1


def stats(ts: list[dict], end: str) -> dict | None:
    """One string of live trades: count, dollars, and robust.summary on (close day, got / paid - 1)."""
    if not ts:
        return None
    s = robust.summary([(t["day"], ret(t)) for t in ts], end=end)
    days = sorted({t["day"] for t in ts})
    return {"n": len(ts), "paid": round(sum(t["paid"] for t in ts), 2), "pnl": round(sum(t["got"] - t["paid"] for t in ts), 2),
            "mean": s["mean"], "median": s["median"], "win": s["win"], "trim": s["trim"], "first": days[0], "last": days[-1],
            "days": len(days), "costly": s["costly"], "flags": s["flags"]}


def worst_day(ts: list[dict]) -> dict:
    """The close day on which the real trades lost the most dollars."""
    days: dict[str, list[float]] = {}
    for t in ts:
        d = days.setdefault(t["day"], [0.0, 0.0])
        d[0] += t["got"] - t["paid"]
        d[1] += t["paid"]
    day = min(days, key=lambda k: days[k][0])
    return {"day": day, "pnl": round(days[day][0], 2), "paid": round(days[day][1], 2)}


def prior_rows(root: Path = ROOT) -> dict[str, list[tuple[str, float]]]:
    """The long histories trade by trade, read the way goal.priors() reads them (same file, same reader)."""
    out, cache = {}, {}
    for name, (rel, read, _) in goal.PRIORS.items():
        path = root / rel
        if not path.exists():
            continue
        if rel not in cache:
            cache[rel] = json.loads(path.read_text())
        rows = [(d, float(r)) for d, r in read(cache[rel]) if r is not None]
        if rows:
            out[name] = rows
    return out


def pctl(v: list[float], q: float) -> float:
    """Nearest-rank percentile of a sorted list."""
    return v[max(math.ceil(q * len(v)) - 1, 0)]


def draw_means(rng: random.Random, pool: list[float], k: int) -> list[float]:
    """DRAWS means of k values drawn with replacement from the pool, sorted."""
    return sorted(sum(rng.choices(pool, k=k)) / k for _ in range(DRAWS))


def classify(live: dict, prior: dict | None, boot: dict) -> tuple[str, str]:
    """The fixed reading, in its order. Returns (class, the line that decided it)."""
    if prior:
        if prior["mean"] <= 0:
            return "甲", f"长历史每 $1 平均 {pct(prior['mean'], 1)} ≤ 0"
        trim, rec = prior["trim"], prior["recent"]
        thin = [f"去掉最好 3 笔 {pct(trim, 1)} ≤ 0"] if trim is not None and trim <= 0 else []
        thin += [f"最近 3 个月 {pct(rec[0], 1)}（{rec[1]} 笔）≤ 0"] if rec and rec[0] <= 0 else []
        if thin:
            return "乙", "长历史平均 > 0，但" + "、".join(thin)
        if live["mean"] < boot["p5"]:
            return "丙", f"实盘每笔平均 {pct(live['mean'], 1)} 低于抽样的第 5 百分位 {pct(boot['p5'], 1)}"
        if live["mean"] > boot["p95"]:
            return "丁", f"实盘每笔平均 {pct(live['mean'], 1)} 高于抽样的第 95 百分位 {pct(boot['p95'], 1)}（读法把它也归在丁）"
        return "丁", f"实盘每笔平均 {pct(live['mean'], 1)} 在抽样的第 5–95 百分位（{pct(boot['p5'], 1)} 到 {pct(boot['p95'], 1)}）之间"
    if live["n"] >= MIN_N and boot["p95"] < 0:
        return "甲", f"没有长历史；{live['n']} 笔，每笔平均的 90% 抽样区间 {pct(boot['p5'], 1)} 到 {pct(boot['p95'], 1)} 整个在 0 以下"
    if live["n"] < MIN_N:
        return "戊", f"没有长历史；只有 {live['n']} 笔（不到 {MIN_N}）"
    note = "整个在 0 以上（读法没写这种情况，归在戊）" if boot["p5"] > 0 else "跨 0"
    return "戊", f"没有长历史；{live['n']} 笔，区间 {pct(boot['p5'], 1)} 到 {pct(boot['p95'], 1)} {note}"


def journal_extras(methods: set[str], root: Path = ROOT) -> dict:
    """Two things goal.load does not carry: what is still open (left out of every number here) and how many closed
    rows are the second half of one position (a half-take ticket closes as two rows, the second id ends in "r")."""
    open_cost, halves = {}, {}
    for name in ("sleeves.json", "sleeves_plan.json"):
        path = root / "journal-s500" / name
        if not path.exists():
            continue
        for sid, s in json.loads(path.read_text()).get("sleeves", {}).items():
            m = goal.method(sid)
            if m not in methods:
                continue
            for c in s.get("closed", []):
                if str(c.get("tid", "")).endswith("r") and str(c.get("closed", ""))[:10] <= END:
                    halves[m] = halves.get(m, 0) + 1
            if name == "sleeves.json":
                for o in s.get("open", []):
                    if not o.get("sim") and float(o.get("paid") or 0) > 0:
                        open_cost[m] = round(open_cost.get(m, 0.0) + float(o["paid"]), 2)
    return {"open_cost": dict(sorted(open_cost.items())), "second_half_rows": dict(sorted(halves.items()))}


def run() -> dict:
    trades = [t for t in goal.load(today=TODAY) if t["day"] <= END]
    calendar = sorted({t["day"] for t in trades})
    end, last_days = calendar[-1], calendar[-STILL:]
    by: dict[str, dict[str, list[dict]]] = {}
    for t in trades:
        by.setdefault(t["method"], {"real": [], "plan": []})["plan" if t["plan"] else "real"].append(t)
    specs = json.loads((ROOT / "config" / "s500.json").read_text())["sleeves"]["list"]
    real_ledgers, armed, cond = {}, {}, {}
    for s in specs:
        if not s.get("plan_only"):
            m = goal.method(s["id"])
            real_ledgers.setdefault(m, []).append(s["id"])
            if not s.get("stop_entries"):          # not part of the fixed reading: shown beside it
                armed.setdefault(m, []).append(s["id"])
                if s.get("stop_if_losing"):
                    cond.setdefault(m, []).append(s["id"])
    extras = journal_extras({goal.method(s["id"]) for s in specs} | set(by))
    summ, rows = goal.priors(), prior_rows()
    losing = sorted(m for m, g in by.items() if g["real"] and sum(t["got"] - t["paid"] for t in g["real"]) < 0)
    rng = random.Random(SEED)
    main = {}
    for m in losing:
        g = by[m]
        real, plan, live = stats(g["real"], end), stats(g["plan"], end), stats(g["real"] + g["plan"], end)
        live_vals = [ret(t) for t in g["real"] + g["plan"]]
        h = summ.get(m)
        prior = None
        if h:
            pool = [r for _, r in rows[m]]
            ds = sorted(d for d, _ in rows[m])
            means = draw_means(rng, pool, live["n"])
            below, same = sum(x < live["mean"] for x in means), sum(x == live["mean"] for x in means)
            boot = {"from": "long history", "p5": pctl(means, LO), "p50": pctl(means, 0.5), "p95": pctl(means, HI),
                    "percentile": (below + same / 2) / DRAWS, "real_alone_below": sum(x < real["mean"] for x in means) / DRAWS}
            prior = {"n": h["n"], "days": len(set(ds)), "first": ds[0], "last": ds[-1], "study_start": h["start"], "study_end": h["end"],
                     "mean": h["mean"], "trim": h["trim"], "recent": list(h["recent"]) if h["recent"] else None, "median": h["median"],
                     "win": h["win"], "years": {y: list(v) for y, v in h["years"].items()}, "costly": h["costly"], "flags": h["flags"],
                     "source": h["source"], "cost": h["cost"] if h["cost"] and goal.TEN in h["cost"] else FIVE + (f"，{h['cost']}" if h["cost"] else ""),
                     "match": MATCH.get(m, "")}
        else:
            means = draw_means(rng, live_vals, live["n"])
            boot = {"from": "live", "p5": pctl(means, LO), "p50": pctl(means, 0.5), "p95": pctl(means, HI), "percentile": None}
        cls, why = classify(live, h, boot)
        overlap = len({t["day"] for t in g["real"]} & {t["day"] for t in g["plan"]})
        has_ledger = m in real_ledgers
        on = has_ledger and real["last"] >= last_days[0]
        main[m] = {"title": goal.title(m), "real": real, "plan": plan, "live": live, "prior": prior, "boot": boot, "class": cls, "why": why,
                   "advice": ADVICE[cls], "still_real": on, "real_ledgers": real_ledgers.get(m, []), "last_real": real["last"],
                   "ledgers_taking_entries": armed.get(m, []), "ledgers_stop_if_losing": cond.get(m, []),
                   "open_real_cost": extras["open_cost"].get(m), "worst_real_day": worst_day(g["real"]),
                   "days_real_and_plan_both": overlap, "no_prior_reason": None if h else goal.NO_PRIOR.get(m),
                   "pnl_and_mean_disagree": (real["pnl"] < 0) != (real["mean"] < 0),
                   "rule_split": {"old": stats([t for t in g["real"] if t["day"] < OLD_SPY], end),
                                  "new": stats([t for t in g["real"] if t["day"] >= OLD_SPY], end)} if m == "spy0dte" else None}

    def side(m: str) -> dict:
        g, h = by[m], summ.get(m)
        return {"title": goal.title(m), "real": stats(g["real"], end), "plan": stats(g["plan"], end), "live": stats(g["real"] + g["plan"], end),
                "prior_mean": h["mean"] if h else None, "prior_n": h["n"] if h else None, "prior_trim": h["trim"] if h else None,
                "prior_flags": h["flags"] if h else None, "match": MATCH.get(m, "") if h else None}

    winners = {m: side(m) for m in sorted(by) if by[m]["real"] and m not in main}
    plan_only = {m: side(m) for m in sorted(by) if not by[m]["real"]}
    matched = [m for m in losing if main[m]["prior"]]
    counts = {c: [m for m in losing if main[m]["class"] == c] for c in CLASSES}
    still = [m for m in losing if main[m]["still_real"]]
    rep = {"generated": NAME[:10], "seed": SEED, "draws": DRAWS, "first_day": calendar[0], "last_day": end, "trading_days": len(calendar),
           "trades": len(trades), "methods": len(by), "still_window_from": last_days[0], "losing": losing, "matched": matched,
           "answerable": len(matched) >= 3, "classes": counts, "still_real": still, "still_real_in_A": [m for m in still if main[m]["class"] == "甲"],
           "still_real_in_D": [m for m in still if main[m]["class"] == "丁"], "main": main, "winners": winners, "plan_only": plan_only,
           "not_still_but_taking_entries": [m for m in losing if not main[m]["still_real"] and main[m]["ledgers_taking_entries"]],
           "extras": {k: {m: v for m, v in d.items() if m in main} for k, d in extras.items()},
           "totals": {"losing_real_pnl": round(sum(main[m]["real"]["pnl"] for m in losing), 2),
                      "losing_rows": sum(main[m]["live"]["n"] for m in losing), "losing_days": sum(main[m]["live"]["days"] for m in losing),
                      "winners_real_pnl": round(sum(w["real"]["pnl"] for w in winners.values()), 2)}}
    return rep


# ---- report --------------------------------------------------------------------------------------------------

def usd(x) -> str:
    return "—" if x is None else f"{'+' if x > 0 else '−' if x < 0 else ''}${abs(x):,.0f}"


def pct(x, d: int = 0) -> str:
    return "—" if x is None else f"{x:+.{d}%}".replace("-", "−")


def rank(b: dict, draws: int) -> str:
    q = b["percentile"]
    if q in (0.0, 1.0):
        return f"{'低' if q == 0 else '高'}于全部 {draws:,} 次抽样"
    return f"第 {q * 100:.{1 if q < 0.01 or q > 0.99 else 0}f} 百分位"


def cell(s: dict | None) -> str:
    return "—" if not s else f"{s['n']} 笔 / {s['days']} 天，{usd(s['pnl'])}"


def name(m: str, r: dict) -> str:
    return f"{r['title']}（`{m}`）" if r["title"] != m else f"`{m}`"


def detail(s: dict | None) -> str:
    if not s:
        return "—"
    return f"买入 ${s['paid']:,.0f}｜{pct(s['median'])}｜{s['win']:.0%}｜{pct(s['trim'])}｜{s['first'][5:]} 到 {s['last'][5:]}"


def still_cell(r: dict) -> str:
    """The fixed reading's answer, and beside it what the config says (the reading does not look at these)."""
    if not r["real_ledgers"]:
        cfg = "配置里已经没有真单账本"
    elif not r["ledgers_taking_entries"]:
        cfg = "配置里已停开新仓"
    elif r["ledgers_stop_if_losing"]:
        cfg = "配置里没停，但有「做满规定次数还亏就不再下」的线"
    else:
        cfg = "配置里没停，有信号还会下" if not r["still_real"] else ""
    if r["open_real_cost"]:
        cfg += ("；" if cfg else "") + f"还有开着的真单 ${r['open_real_cost']:,.0f}"
    if r["still_real"]:
        return "在" + (f"（{cfg}）" if cfg else "")
    return f"不在（最后一笔真单 {r['last_real'][5:]}；{cfg}）"


def report(rep: dict) -> str:
    main, losing, counts = rep["main"], rep["losing"], rep["classes"]
    names = lambda ms: "、".join(f"`{m}`" for m in ms) if ms else "没有"   # noqa: E731
    out = [f"# 亏钱的账本该不该停：实盘两个月对长历史（每日实验 4，线索）{rep['generated']}", "",
           "**探索档，线索，不是结论。**只研究，不下单、不改配置；停不停、缩不缩由用户定（改 `config/s500.json` 是交易规则）。", "",
           "## 结论", ""]
    if not rep["answerable"]:
        out += [f"- **这个办法答不了**：亏钱的 {len(losing)} 种做法里配得上长历史的只有 {len(rep['matched'])} 种，不到 3 种（事先写的没用标准）。下面的表只当记录。"]
    out += [f"- 多账本账户 {rep['first_day']} 到 {rep['last_day']}（{rep['trading_days']} 个有平仓的交易日）一共 {rep['trades']:,} 笔已平仓成交、{rep['methods']} 种做法。"
            f"真单已实现盈亏合计为负的有 **{len(losing)} 种**，合计 {usd(rep['totals']['losing_real_pnl'])}；其中配得上长历史的 {len(rep['matched'])} 种。",
            "- 按事先写死的读法分类：" + "；".join(f"**{c}「{CLASSES[c]}」{len(counts[c])} 种**" + (f"（{names(counts[c])}）" if counts[c] else "") for c in CLASSES) + "。",
            f"- 现在还在下真单的亏钱做法有 {len(rep['still_real'])} 种（{names(rep['still_real'])}），其中落在甲的 **{len(rep['still_real_in_A'])} 种**"
            + (f"（{names(rep['still_real_in_A'])}）" if rep["still_real_in_A"] else "") + "。"]
    if rep["still_real"] and len(rep["still_real_in_A"]) == len(rep["still_real"]):
        out.append("- 按事先写的话：还在下真单的亏钱做法全落在甲 → 建议一次转成只演算。")
    elif rep["still_real_in_D"]:
        out.append(f"- 按事先写的话：还在下真单的里面有落在丁的（{names(rep['still_real_in_D'])}）→ 这几种**不建议停**（留着、不加）；"
                   + (f"落在甲的 {names(rep['still_real_in_A'])} 建议停（转只演算）。" if rep["still_real_in_A"] else "没有落在甲的。"))
    else:
        rest = [m for m in rep["still_real"] if m not in rep["still_real_in_A"]]
        out.append("- 还在下真单的亏钱做法不是全落在甲，也没有落在丁的："
                   + (f"落在甲的 {names(rep['still_real_in_A'])} 建议停（转只演算）；" if rep["still_real_in_A"] else "")
                   + "其余 " + "、".join(f"`{m}`（{main[m]['class']}：{main[m]['advice']}）" for m in rest) + "。")
    late = rep["not_still_but_taking_entries"]
    if late:
        out.append("- 「还在下真单」是按读法数的（最近 10 个交易日有真单平仓）。按读法算「不在」、但配置里账本并没有停的还有："
                   + "、".join(f"`{m}`（{main[m]['class']}）" for m in late) + "——只是最近没有信号、没有平仓，或单子还开着；看这张表决定停不停的时候要把它们算上。")
    a_prior = [m for m in counts["甲"] if main[m]["prior"]]
    worse = [m for m in a_prior if main[m]["boot"]["percentile"] < LO]
    better = [m for m in a_prior if main[m]["live"]["mean"] > 0]
    out.append(f"- 「亏在运气还是规则」：落在甲的 {len(counts['甲'])} 种里 {len(a_prior)} 种是长历史本来就不赚（按回测的成本），"
               f"{len(counts['甲']) - len(a_prior)} 种没有长历史、是实盘自己的区间整个在 0 以下。"
               + (f"长历史为负的这几种里，实盘比长历史还差得多（低于抽样第 5 百分位）的有 {names(worse)}——规则之外还有执行或选股的问题要查。" if worse
                  else "长历史为负的这几种，实盘都落在长历史抽样的第 5 百分位以上，和「规则本来就这样」对得上。")
               + (f"反过来，{names(better)} 这两个月实盘每笔平均是正的（金额却是亏的，见「不足」第 3 条），判成甲只因为长历史不赚。" if better else ""))
    flip_d = [m for m in counts["丁"] if main[m]["live"]["mean"] > 0]
    if flip_d:
        out.append("- 落在丁、而且实盘每笔平均是正的：" + "、".join(f"`{m}` {pct(main[m]['live']['mean'])}（真单金额 {usd(main[m]['real']['pnl'])}）" for m in flip_d)
                   + "——按每笔等权看，这两个月信号不差；金额是亏的，因为账本押满、一轮轮滚，押得最大的那一天输了："
                   + "、".join(f"`{m}` 亏得最多的一个平仓日 {main[m]['worst_real_day']['day'][5:]} 买入 ${main[m]['worst_real_day']['paid']:,.0f}、盈亏 {usd(main[m]['worst_real_day']['pnl'])}"
                               for m in flip_d) + "（「不足」第 3 条）。")
    out += ["- 甲的判定吃的是回测的成本假设（买卖各 5% 或各 10%）和回测与账本的出入（见「不足」第 1 条）；长历史平均只比 0 低一点的："
            + ("、".join(f"`{m}` {pct(main[m]['prior']['mean'], 1)}" for m in a_prior if main[m]["prior"]["mean"] > -0.03) or "没有") + "，是擦线。", "",
            "## 读法（事先写死，在 `notes/experiments.md` 12-08 晚那一行，照做没有改）", "",
            "- 范围：真单已实现盈亏合计 < 0 的做法（做法 = 账本 id 去掉 -500 / -1000 / -2000 和 -plan）。每笔结果 = 卖得 ÷ 买入 − 1，每笔等权。"
            "「实盘每笔平均」和长历史比的时候用真单加演算合起来的，真单单独的并排列出。",
            f"- 抽样：从长历史的逐笔结果里有放回抽「和实盘同样笔数」，抽 {rep['draws']:,} 次、每次取平均，看实盘每笔平均排在第几百分位"
            f"（= 抽样平均里比实盘低的比例）。没有长历史的，对实盘自己的每笔结果同样抽 {rep['draws']:,} 次，报每笔平均的第 5 和第 95 百分位。"
            f"随机种子 {rep['seed']}，一个生成器按做法名字的顺序用下去。",
            "- **甲「规则本身」**：长历史每 $1 平均 ≤ 0；或没有长历史、但真单加演算 ≥ 30 笔且区间整个在 0 以下。**乙「靠少数几笔」**：长历史平均 > 0，但去掉最好 3 笔 ≤ 0 或最近 3 个月 ≤ 0。"
            "**丙「实盘比长历史差得不像运气」**：长历史过了乙那两条，实盘低于抽样的第 5 百分位。**丁「运气还说不清」**：同上，实盘在第 5–95 百分位之间（高于第 95 也归这里）。"
            "**戊「样本不够」**：没有长历史，不到 30 笔或区间跨 0。",
            "- 建议按类给：甲 → 停（转只演算）；乙、丙 → 缩小并查执行；丁 → 留着、不加；戊 → 只演算攒到 30 笔。",
            f"- 「还在下真单吗」：`config/s500.json` 里这个做法有不带 `plan_only` 的账本，而且最后一笔真单平仓在数据最后 {STILL} 个交易日之内（{rep['still_window_from']} 起）算「在」。", "",
            "## 主表（真单亏钱的做法）", "",
            "「天」= 不同的平仓日；同一天两本、真单和演算都会各记一笔，所以天数比笔数更接近有效样本。", "",
            "| 做法 | 真单：笔数 / 天，盈亏 | 演算：笔数 / 天，盈亏 | 实盘每笔平均：合起来（笔 / 天）/ 真单 | 长历史：笔数，平均，去掉最好 3 笔，最近 3 个月 | 实盘在抽样里的百分位 | 类 | 建议 | 还在下真单吗 |",
            "|---|---|---|---|---|---|---|---|---|"]
    for m in losing:
        r = main[m]
        p, b = r["prior"], r["boot"]
        if p:
            rec = f"{pct(p['recent'][0])}（{p['recent'][1]} 笔）" if p["recent"] else "—"
            long = f"{p['n']:,} 笔，{pct(p['mean'], 1)}，{pct(p['trim'], 1)}，{rec}"
            where = f"{rank(b, rep['draws'])}（抽样的 5%–95%：{pct(b['p5'])} 到 {pct(b['p95'])}）"
        else:
            long = "没有" + (f"（{r['no_prior_reason']}）" if r["no_prior_reason"] else "")
            where = f"自己抽自己，5%–95%：{pct(b['p5'])} 到 {pct(b['p95'])}"
        on = still_cell(r)
        out.append(f"| {name(m, r)} | {cell(r['real'])} | {cell(r['plan'])} | {pct(r['live']['mean'])}（{r['live']['n']} 笔 / {r['live']['days']} 天）/ {pct(r['real']['mean'])} | "
                   f"{long} | {where} | {r['class']} | {r['advice']} | {on} |")
    out += ["", "每一种是按哪一条分的类：", ""]
    out += [f"- `{m}`：{main[m]['class']}——{main[m]['why']}。" for m in losing]
    out += ["", "## 明细（同一批做法）", "",
            "每格：买入合计｜每笔中位数｜赢的比例｜去掉最好 3 笔的每笔平均｜第一笔到最后一笔的平仓日。「提醒」是 `hero/robust.py` 对真单加演算那一串给的。", "",
            "| 做法 | 真单 | 只演算 | 合起来的提醒 |", "|---|---|---|---|"]
    for m in losing:
        r = main[m]
        out.append(f"| `{m}` | {detail(r['real'])} | {detail(r['plan'])} | {'；'.join(r['live']['flags']) or '—'} |")
    out += ["", "## 长历史对得上多少（配得上的那几种）", "",
            "| 做法 | 来源 | 笔数 / 不同的日子，起止 | 成本 | 和账本的出入 | 各年份 | 再各多 5% 成本 | 提醒 |", "|---|---|---|---|---|---|---|---|"]
    for m in rep["matched"]:
        p = main[m]["prior"]
        yrs = "、".join(f"{y} {pct(v[0])}（{v[1]}）" for y, v in p["years"].items())
        out.append(f"| `{m}` | `{p['source']}` | {p['n']:,} / {p['days']}，{p['first']} 到 {p['last']} | {p['cost']} | {p['match'] or '—'} | {yrs} | "
                   f"{pct(p['costly'], 1)} | {'；'.join(p['flags']) or '—'} |")
    out += ["", "## 附表一：真单没亏的做法（只列数字，不分类）", "",
            "| 做法 | 真单：笔数 / 天，盈亏 | 真单每笔平均 | 演算：笔数 / 天，盈亏 | 合起来每笔平均 | 长历史平均（笔数；去掉最好 3 笔） |", "|---|---|---|---|---|---|"]
    for m, w in rep["winners"].items():
        long = f"{pct(w['prior_mean'], 1)}（{w['prior_n']:,} 笔；{pct(w['prior_trim'], 1)}）" if w["prior_mean"] is not None else "没有"
        out.append(f"| {name(m, w)} | {cell(w['real'])} | {pct(w['real']['mean'])} | {cell(w['plan'])} | {pct(w['live']['mean'])} | {long} |")
    out += ["", "## 附表二：只有演算、没有真单的做法（只列数字，不分类）", "",
            "| 做法 | 演算：笔数 / 天，盈亏 | 每笔平均 | 长历史平均（笔数；去掉最好 3 笔） |", "|---|---|---|---|"]
    for m, w in rep["plan_only"].items():
        long = f"{pct(w['prior_mean'], 1)}（{w['prior_n']:,} 笔；{pct(w['prior_trim'], 1)}）" if w["prior_mean"] is not None else "没有"
        out.append(f"| {name(m, w)} | {cell(w['plan'])} | {pct(w['plan']['mean'])} | {long} |")
    side_flags = [f"`{m}`：{'；'.join(w['prior_flags'])}" for m, w in {**rep["winners"], **rep["plan_only"]}.items() if w["prior_flags"]]
    if side_flags:
        out += ["", "附表里长历史的提醒：" + "。".join(side_flags) + "。"]
    out += ["", "## 不足", ""] + limits(rep)
    return "\n".join(out) + "\n"


def limits(rep: dict) -> list[str]:
    main, losing, ex, tot = rep["main"], rep["losing"], rep["extras"], rep["totals"]
    matched = rep["matched"]
    ten = [m for m in matched if goal.TEN in main[m]["prior"]["cost"]]
    dup = [m for m in matched if main[m]["prior"]["n"] > main[m]["prior"]["days"]]
    a_means = sorted(main[m]["prior"]["mean"] for m in rep["classes"]["甲"] if main[m]["prior"])
    both = {m: main[m]["days_real_and_plan_both"] for m in losing if main[m]["days_real_and_plan_both"]}
    flip = [m for m in losing if main[m]["pnl_and_mean_disagree"]]
    spy = main.get("spy0dte")
    lasts = sorted(main[m]["prior"]["last"] for m in matched)
    day_counts = sorted(main[m]["live"]["days"] for m in losing)
    split = spy["rule_split"] if spy else None
    out = ["1. **长历史和账本只是大致对得上。**成本：" + (f"{'、'.join(f'`{m}`' for m in ten)} 的回测按买入多付 10%、卖出少拿 10% 算，" if ten else "")
           + "其余按各 5%；实盘量到的成本只有 near 那两本（12-07，约 0.54%，`research/2026-12-07-near-fillcost.md`），别的账本没量过。"
           "成本假设偏严的话，「长历史 ≤ 0」会把本来持平的规则判成甲。规则差别逐条写在「长历史对得上多少」那张表里；"
           + (f"`spy0dte` 的 {spy['real']['n']} 笔真单里有 {split['old']['n']} 笔（{split['old']['days']} 天）是 10-20 以前旧规则（离现价 0.6%、天天做）的，长历史是新规则的；"
              f"只看 10-20 以后的 {split['new']['n']} 笔（{split['new']['days']} 天）：每笔平均 {pct(split['new']['mean'])}、金额 {usd(split['new']['pnl'])}（旧规则那几笔 {pct(split['old']['mean'])}、{usd(split['old']['pnl'])}）。"
              "`hero/goal.py` 的说明里还记着 11-19 查出这个账本有几笔按前一天收盘的报价成交，那几笔的结果不可靠。" if split and split["old"] and split["new"] else "")
           + ("长历史的笔数比不同的日子多（两本各读一遍，或一周挑几只）：" + "、".join(f"`{m}` {main[m]['prior']['n']:,} 笔 / {main[m]['prior']['days']} 天" for m in dup) + "。" if dup else ""),
           f"2. **有效样本比笔数小。**同一个信号 $500 和 $1,000 两本各记一笔，真单和演算也可能同一天各记一笔：亏钱的 {len(losing)} 种做法合起来 {tot['losing_rows']:,} 笔，"
           f"按「做法 × 平仓日」数只有 {tot['losing_days']:,} 个。"
           + ("真单和演算在同一天都有平仓的：" + "、".join(f"`{m}` {n} 天" for m, n in both.items()) + "。" if both else "")
           + ("一张票分两次卖（一半止盈、其余跟踪）在账本里是两行：" + "、".join(f"`{m}` {n} 行" for m, n in ex["second_half_rows"].items()) + "是后一半。" if ex["second_half_rows"] else "")
           + "抽样把每一笔当成互不相干的，所以表里的百分位和区间都比实际的更窄、更极端；擦线的分类（第 5 百分位附近、区间刚好不跨 0）不要当真。",
           "3. **金额盈亏和每笔等权平均不是一回事。**账本押满（或押一半）、一轮一轮滚，赢了以后下一笔押得更大、归零后从头再来，所以金额盈亏被押得大的那几笔左右；分类用的是每笔等权的结果。"
           + (f"两个方向相反的（真单金额是亏的、每笔平均却是正的）：{'、'.join(f'`{m}`' for m in flip)}。" if flip else "这批做法里真单的金额盈亏和每笔平均方向都一样。"),
           "4. **只算已平仓的。**还开着的真单没算进任何一格" + ("：" + "、".join(f"`{m}` ${c:,.0f}" for m, c in ex["open_cost"].items()) + "（按买入花的钱）。" if ex["open_cost"] else "；这批做法现在没有开着的真单。")
           + "平仓日是账本记下的那一天，到期作废的单记在下一个交易日开盘。",
           f"5. **实盘只有两个月**（{rep['first_day']} 到 {rep['last_day']}，{rep['trading_days']} 个交易日），{len(losing)} 种亏钱做法里有一半不同的平仓日不到 {day_counts[len(day_counts) // 2]} 天，一种行情。"
           "没有长历史的做法只能自己抽自己，区间说明的是「这两个月」，不是规则的长期。",
           "6. **读法本身的毛病（没有改）。**甲的第一条只看长历史平均的正负，"
           + (f"{pct(a_means[-1], 1)} 和 {pct(a_means[0], 1)} 同样是「停」；" if a_means else "")
           + "乙、丙、丁只留给长历史为正的，所以长历史为负的做法即使实盘远差于回测也不会进丙（主表的百分位照样列出，可以自己看）。"
           "「还在下真单吗」只看有没有不带 `plan_only` 的账本和最近 10 个交易日有没有真单平仓：不看配置里的 `stop_entries`（已停开新仓）和狙击的「做满 10 次还亏就不再下」，"
           "也分不出「停了」和「最近没信号 / 单子还开着」，配置里的情况在那一格的括号里另外注明。"
           "「真单盈亏 < 0」这道门本身是挑过的：先挑出亏的再问是不是运气，丁那一类会偏少。",
           "7. 长历史的「最近 3 个月」是按回测最后一笔往前 92 天算的"
           + (f"（各份回测的最后一笔在 {lasts[0]} 到 {lasts[-1]} 之间）" if lasts else "") + "，不是到今天。附表只列数字，没有过抽样。"]
    return out


def main() -> None:
    t0 = time.time()
    rep = run()
    md = report(rep)
    (ROOT / "research" / f"{NAME}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n")
    (ROOT / "research" / f"{NAME}.md").write_text(md)
    print(md)
    print(f"（{time.time() - t0:.1f} 秒）", file=sys.stderr)   # not in the files: a re-run must write them byte for byte


if __name__ == "__main__":
    sys.exit(main())
