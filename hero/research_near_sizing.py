"""Daily experiment 3 (12-07 evening): how much to bet on the near rule, answered for two separate goals.

The near ledgers buy one SPY same-day option every trading day and bet the whole round ("押满", the user's 10-23
plan). Experiments 1 and 2 found the rule thin: about +2.3% / +4.8% per trade at the measured cost, a median day of
-75%, carried by a few days. Here the same replayed days (research/2026-11-17-zdte-times.json, real one-minute
option closes, 10:00 = near-500's rule, 09:45 stands in for near-1000) are walked again with different bet sizes.

Goal A, "what does one hero cost": rounds of $500 (09:45: $1,000), bet a fraction f of the round's cash each day,
$10,000 = hero, under $50 = wiped, then a new round. Capital of the finished rounds / heroes.
Goal B, "what does a day earn": $10,000, bet a fixed $500 / 1% / 2% / 5% of equity / half Kelly / everything, in the
original order (final equity, max drawdown, worst calendar month) and on 10,000 resampled 252-day paths (median,
5th percentile, share of paths that ever fall below $5,000).

Three cost levels: none, 5% each side, and the measured 0.54% by straight-line interpolation between the two
(an approximation: the replay's exit lines move with the entry cost).

The readings were written in notes/experiments.md (12-07 evening row) before running and are applied as written.
Exploration only: no network, no orders, no config. Run: python -m hero.research_near_sizing
"""

from __future__ import annotations

import json
import math
import random
import statistics
import sys
from collections import Counter
from pathlib import Path

from hero import robust

SEED = 20261208                   # fixed: the resampled paths are the same on every run
ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "research" / "2026-11-17-zdte-times.json"
NAME = "2026-12-08-near-sizing"   # fixed file name, so a re-run overwrites the same two files
COST, FREE = "0.05/0.05", "0/0"
C_REAL = 0.0054                   # measured half spread per side (research/2026-12-07-near-fillcost.md)
COSTS = {"free": "不加成本", "real": "插值 0.54%", "five": "各 5%"}
# entry time in the cache -> (name in the report, round start in $ for goal A)
ENTRIES = {"10:00": ("10:00（near-500 的规则）", 500.0), "09:45": ("09:45（代替 near-1000）", 1000.0)}
TARGET, WIPED = 10_000.0, 50.0    # goal A: a round ends at $10,000 or below the price of one contract
FRACTIONS = {"f100": ("押满（每天押这一轮的 100%）", 1.0), "f50": ("每天押这一轮的 50%", 0.5),
             "f25": ("每天押这一轮的 25%", 0.25), "f10": ("每天押这一轮的 10%", 0.10)}
START = 10_000.0                  # goal B principal
RUIN = 5_000.0                    # goal B: a path that ever closes a day below this counts as blown
RUIN_OK = 0.05                    # goal B reading: at most this share of blown paths
FIXED = 500.0
KELLY_MIN, KELLY_CAP = 60, 0.05   # half Kelly: at least 60 earlier days, capped at 5% of equity
RULES = {"fixed": "每天固定 $500", "p1": "净值的 1%", "p2": "净值的 2%", "p5": "净值的 5%",
         "kelly": "半个凯利（上限 5%）", "all": "押满（一次押全部净值）"}
PCT = {"p1": 0.01, "p2": 0.02, "p5": 0.05, "all": 1.0}
PATHS, DAYS = 10_000, 252


def series(rows: list[dict], t: str) -> dict[str, list[tuple[str, float]]]:
    """(day, return per $1) in calendar order at the three cost levels; the middle one is interpolated."""
    rs = sorted((r for r in rows if r["t"] == t and COST in r["res"] and FREE in r["res"]), key=lambda r: r["day"])
    out = {"free": [], "real": [], "five": []}
    for r in rs:
        r0, r5 = float(r["res"][FREE]), float(r["res"][COST])
        out["free"].append((r["day"], r0))
        out["real"].append((r["day"], r0 + (C_REAL / 0.05) * (r5 - r0)))
        out["five"].append((r["day"], r5))
    return out


# ---- goal A: what does one hero cost -------------------------------------------------------------------------

def rounds(xs: list[tuple[str, float]], start: float, f: float) -> dict:
    """Bet the fraction f of the round's cash every day, in calendar order; one path, not a forecast."""
    done, cash, n, first = [], start, 0, None
    for day, r in xs:
        first = first or day
        cash, n = cash + cash * f * r, n + 1
        if cash >= TARGET or cash < WIPED:
            done.append({"end": "hero" if cash >= TARGET else "zero", "days": n, "cash": round(cash, 2),
                         "from": first, "day": day})
            cash, n, first = start, 0, None
    heroes = [d for d in done if d["end"] == "hero"]
    spent = len(done) * start
    return {"start": start, "f": f, "started": len(done) + (1 if n else 0), "finished": len(done),
            "heroes": len(heroes), "zeros": len(done) - len(heroes),
            "open_cash": round(cash, 2) if n else None, "open_days": n, "open_from": first,
            "spent_finished": spent, "per_hero": spent / len(heroes) if heroes else None,
            # next to the fixed definition, not instead of it: counting the round still running as paid for
            "per_hero_incl_open": (spent + (start if n else 0)) / len(heroes) if heroes else None,
            "days_per_round": statistics.mean(d["days"] for d in done) if done else None,
            "hero_days": [d["day"] for d in heroes], "hero_round_days": [d["days"] for d in heroes]}


def read_a(goal: dict) -> dict:
    """The fixed reading: betting everything must be the cheapest per hero in all four cells."""
    cells, all_cheapest = [], True
    for t in ENTRIES:
        for c in ("real", "five"):
            got = {k: goal[t][c][k]["per_hero"] for k in FRACTIONS}
            have = {k: v for k, v in got.items() if v is not None}
            best = min(have.values()) if have else None
            winners = [k for k, v in have.items() if v == best]
            full_ok = "f100" in winners
            all_cheapest = all_cheapest and full_ok
            cells.append({"t": t, "cost": c, "per_hero": got, "cheapest": winners, "full_is_cheapest": full_ok,
                          "heroes": {k: goal[t][c][k]["heroes"] for k in FRACTIONS}})
    return {"cells": cells, "full_is_right": all_cheapest}


# ---- goal B: what does a day earn ----------------------------------------------------------------------------

def moments(v: list[float]) -> tuple[float, float]:
    return statistics.fmean(v), statistics.variance(v)


def kelly_fraction(m: float, v: float) -> float:
    return 0.0 if m <= 0 or v <= 0 else min(max(0.5 * m / v, 0.0), KELLY_CAP)


def walk(xs: list[tuple[str, float]], rule: str) -> dict:
    """$10,000 through the days in their real order. Below $50 nothing can be bought, so betting stops."""
    eq, peak, mdd, mdd_usd, months = START, START, 0.0, 0.0, {}
    k, s1, s2, bets, fracs, stopped = 0, 0.0, 0.0, 0, [], None
    for day, r in xs:
        if eq < WIPED:
            stake = 0.0
            stopped = stopped or day
        elif rule == "fixed":
            stake = min(FIXED, eq)
        elif rule == "kelly":
            f = 0.0
            if k >= KELLY_MIN:          # only the days before this one
                m = s1 / k
                f = kelly_fraction(m, (s2 - k * m * m) / (k - 1))
            fracs.append(f)
            stake = eq * f
        else:
            stake = eq * PCT[rule]
        pnl = stake * r
        bets += stake > 0
        eq += pnl
        months[day[:7]] = months.get(day[:7], 0.0) + pnl
        peak = max(peak, eq)
        if peak - eq > mdd_usd:
            mdd_usd = peak - eq
        mdd = max(mdd, (peak - eq) / peak)
        k, s1, s2 = k + 1, s1 + r, s2 + r * r
    worst = min(months, key=months.get)
    out = {"final": round(eq, 2), "max_drawdown": mdd, "max_drawdown_usd": round(mdd_usd, 2),
           "worst_month": worst, "worst_month_pnl": round(months[worst], 2), "days": len(xs), "days_bet": bets,
           "stopped": stopped}
    if rule == "kelly":
        on = [f for f in fracs if f > 0]
        out["kelly"] = {"days_bet": len(on), "mean_f": statistics.fmean(on) if on else 0.0,
                        "max_f": max(fracs) if fracs else 0.0, "last_f": fracs[-1] if fracs else 0.0}
    return out


def path_frac(g: list[float], idx: list[int]) -> tuple[float, float]:
    """One resampled path betting a constant fraction: g[i] = 1 + f * r[i]. Returns (final, lowest)."""
    e = lo = START
    for i in idx:
        e *= g[i]
        if e < lo:
            lo = e
            if e < WIPED:
                break
    return e, lo


def path_fixed(rs: list[float], idx: list[int]) -> tuple[float, float]:
    e = lo = START
    for i in idx:
        e += (FIXED if e >= FIXED else e) * rs[i]
        if e < lo:
            lo = e
            if e < WIPED:
                break
    return e, lo


def pctl(v: list[float], q: float) -> float:
    """Nearest-rank percentile of a sorted list."""
    return v[max(math.ceil(q * len(v)) - 1, 0)]


def resample(ser: dict[str, list[tuple[str, float]]], seed: int) -> dict:
    """10,000 paths of 252 days drawn with replacement; every cost level and bet size walks the same draws."""
    n = len(ser["free"])
    rng = random.Random(seed)
    setup, finals, lows = {}, {}, {}
    for c in COSTS:
        rs = [r for _, r in ser[c]]
        m, v = moments(rs)
        fk = kelly_fraction(m, v)          # known in advance from the whole sample: a peek, said in the report
        setup[c] = {"rs": rs, "m": m, "v": v, "kelly_f": fk,
                    "g": {k: [1 + f * r for r in rs] for k, f in {**PCT, "kelly": fk}.items()}}
        for k in RULES:
            finals[c, k], lows[c, k] = [], []
    pop = range(n)
    for _ in range(PATHS):
        idx = rng.choices(pop, k=DAYS)
        for c in COSTS:
            s = setup[c]
            for k in RULES:
                e, lo = path_fixed(s["rs"], idx) if k == "fixed" else path_frac(s["g"][k], idx)
                finals[c, k].append(e)
                lows[c, k].append(lo)
    out = {}
    for c in COSTS:
        out[c] = {"mean_r": setup[c]["m"], "var_r": setup[c]["v"], "kelly_f": setup[c]["kelly_f"], "rules": {}}
        for k in RULES:
            v = sorted(finals[c, k])
            out[c]["rules"][k] = {"median": round(statistics.median(v), 2), "p5": round(pctl(v, 0.05), 2),
                                  "mean": round(statistics.fmean(v), 2), "p95": round(pctl(v, 0.95), 2),
                                  "ruin": sum(x < RUIN for x in lows[c, k]) / PATHS,
                                  "end_below_ruin": sum(x < RUIN for x in v) / PATHS,
                                  "end_above_start": sum(x > START for x in v) / PATHS}
    return out


def read_b(boot: dict) -> dict:
    """The fixed reading, per cost level and entry time: among bet sizes with at most 5% blown paths take the
    highest median; if every median is below $10,000, smaller is better."""
    cells = []
    for t in ENTRIES:
        for c in COSTS:
            rules = boot[t][c]["rules"]
            ok = [k for k in RULES if rules[k]["ruin"] <= RUIN_OK]
            all_below = all(rules[k]["median"] < START for k in RULES)
            top = max((rules[k]["median"] for k in ok), default=None)
            pick = [k for k in ok if rules[k]["median"] == top]
            cells.append({"t": t, "cost": c, "eligible": ok, "all_below_start": all_below, "pick": pick,
                          "pick_median": top, "kelly_f": boot[t][c]["kelly_f"],
                          # half Kelly with a non-positive mean bets nothing and sits at exactly $10,000
                          "pick_is_no_bet": pick == ["kelly"] and boot[t][c]["kelly_f"] == 0.0,
                          "others_below_start": all(rules[k]["median"] < START for k in RULES if k != "kelly")})
    return {"cells": cells}


# ---- run and report ------------------------------------------------------------------------------------------

def checks(rows: list[dict]) -> list[str]:
    out = []
    for t in ENTRIES:
        mine = [r for r in rows if r["t"] == t]
        dup = [d for d, n in Counter(r["day"] for r in mine).items() if n > 1]
        if dup:
            out.append(f"{t} 有 {len(dup)} 天重复")
        odd = [r for r in mine if COST not in r["res"] or FREE not in r["res"]]
        if odd:
            out.append(f"{t} 有 {len(odd)} 天缺一档成本（没有用）")
        low = [r for r in mine if min(r["res"].values()) < -1.0001]
        if low:
            out.append(f"{t} 有 {len(low)} 天亏得比全亏还多（数据有错）")
        up = sum(1 for r in mine if COST in r["res"] and FREE in r["res"] and r["res"][COST] > r["res"][FREE] + 1e-9)
        if up:
            out.append(f"{t} 有 {up} 天「各 5%」反而比「不加成本」收得高（成本把止盈线抬高、卖点不同），"
                       "这些天插值是往上插的")
    days = {t: {r["day"] for r in rows if r["t"] == t} for t in ENTRIES}
    a, b = list(ENTRIES)
    if days[a] != days[b]:
        out.append(f"两个进场时间的日子不完全一样：只有 {a} 有的 {len(days[a] - days[b])} 天，"
                   f"只有 {b} 有的 {len(days[b] - days[a])} 天")
    return out


def run() -> dict:
    cache = json.loads(CACHE.read_text())
    rows = cache["rows"]
    rep = {"generated": NAME[:10], "source": CACHE.name, "start": cache["start"], "end": cache["end"], "seed": SEED,
           "paths": PATHS, "path_days": DAYS, "c_real": C_REAL, "days": {}, "per_trade": {}, "robust": {},
           "goal_a": {}, "goal_b_walk": {}, "goal_b_boot": {}, "checks": checks(rows)}
    for j, (t, (name, start)) in enumerate(ENTRIES.items()):
        ser = series(rows, t)
        rep["days"][t] = len(ser["free"])
        rep["per_trade"][t] = {c: {"mean": statistics.fmean(r for _, r in ser[c]),
                                   "median": statistics.median(r for _, r in ser[c]),
                                   "var": statistics.variance(r for _, r in ser[c])} for c in COSTS}
        rep["robust"][t] = robust.summary(ser["real"], end=cache["end"])
        rep["goal_a"][t] = {c: {k: rounds(ser[c], start, f) for k, (_, f) in FRACTIONS.items()} for c in COSTS}
        rep["goal_b_walk"][t] = {c: {k: walk(ser[c], k) for k in RULES} for c in COSTS}
        rep["goal_b_boot"][t] = resample(ser, SEED + j)
    rep["read_a"] = read_a(rep["goal_a"])
    rep["read_b"] = read_b(rep["goal_b_boot"])
    return rep


def usd(x, d: int = 0) -> str:
    return "—" if x is None else (f"-${-x:,.{d}f}" if x < 0 else f"${x:,.{d}f}")


def pct(x, d: int = 1) -> str:
    return "—" if x is None else f"{x:.{d}%}"


def report(rep: dict) -> str:
    tname = {t: v[0] for t, v in ENTRIES.items()}
    out = [f"# near 押多大：两个目标分开答（每日实验 3，线索）{rep['generated']}", "",
           "探索档，结果只当线索。只研究，不改交易、不改配置、不下单。押满是用户 10-23 定的方案，改不改由用户定。", "",
           "## 问题、数据、读法", "",
           "- 问题：near 的规则（SPY 当天到期，一半 3 倍卖、其余翻倍后回落四成卖、否则 15:30 卖）每天押多大。"
           "两个目标分开答：**甲**「每出一个 hero 要花多少本金」，**乙**「每天期望赚亏」。",
           f"- 数据：`research/{rep['source']}`（{rep['start']} 至 {rep['end']}，真实期权的分钟收盘价回放）。"
           f"10:00 那一行（{rep['days']['10:00']} 天）就是 near-500 的规则，主看；09:45（{rep['days']['09:45']} 天）代替 near-1000（实盘 09:40 进）。",
           f"- 成本三档：不加；买卖各 5%；按实盘量到的 {C_REAL:.2%} 插值——每笔 r = r0 + ({C_REAL:.2%} ÷ 5%) × (r5 − r0)，**是近似**。"
           "每 $1 收益 r 的意思：押 $X，这一笔结束拿回 $X × (1 + r)。",
           "- 甲的走法：按日子原来的顺序，一轮从 $500 起（09:45 那档 $1,000），每天押这一轮现金的 100% / 50% / 25% / 10%；"
           f"现金 ≥ {usd(TARGET)} 算 hero，< {usd(WIPED)}（买不起一张）算归零，结束后下一个交易日开新一轮；走到最后没结束的那一轮单独列。"
           "每出一个 hero 花的本金 = 结束的轮的本金合计 ÷ hero 数。",
           f"- 乙的走法：本金 {usd(START)}，每天押固定 $500（不够就押剩下的全部）/ 净值的 1% / 2% / 5% / 半个凯利 / 押满。"
           f"半个凯利只用当天以前的日子（满 {KELLY_MIN} 天才开始押）估均值 m 和方差 v（样本方差），押净值的 0.5 × m ÷ v，夹在 0 到 5%，m ≤ 0 不押。"
           f"押满是一次押全部净值，归零就停——这里「归零」和甲用同一条：净值 < {usd(WIPED)} 就不再押（对哪种押法都一样）。"
           f"抽样：按日子有放回抽 {rep['paths']:,} 条、每条 {rep['path_days']} 天，同一组抽样给所有成本和押法用（随机种子 {rep['seed']}，脚本开头）；"
           f"「爆掉」= 这一年里有任何一天收盘后净值低于 {usd(RUIN)}；最差 5% = 第 5 百分位。",
           "- **读法（事先写死，在 `notes/experiments.md` 12-07 晚那一行，这里照做没有改）**：",
           "  - 甲：押满在 10:00 和 09:45、在插值成本和 5% 成本下每出一个 hero 花的本金都最少（四个格子都最少），才写「对这个目标押满是对的」；否则写哪一种押法在哪几个格子更省。",
           f"  - 乙：每一档成本、每个进场时间下，从「爆掉比例 ≤ {RUIN_OK:.0%}」的押法里挑一年后中位数最高的；某个格子里所有押法的中位数都低于 {usd(START)}，就写「这一档成本下押越小越好（不押最好）」。",
           "  - 两个目标挑出不同的押法就两个都报，不合成一个结论。", "",
           "回放里每笔的底子（每 $1 收益，平均 / 中位数）："
           + "；".join(f"{tname[t]} " + "、".join(f"{COSTS[c]} {rep['per_trade'][t][c]['mean']:+.1%} / {rep['per_trade'][t][c]['median']:+.0%}"
                                                 for c in COSTS) for t in ENTRIES) + "。", "",
           "## 目标甲：每出一个 hero 花多少本金（按原顺序走一遍）", "",
           "| 进场时间 | 成本 | 押法 | 开了几轮 | hero | 归零 | 没结束的那轮现在 | 每出一个 hero 花的本金 | 平均每轮几天 |",
           "|---|---|---|---|---|---|---|---|---|"]
    for t in ENTRIES:
        for c in COSTS:
            for k, (fname, _) in FRACTIONS.items():
                g = rep["goal_a"][t][c][k]
                left = "—" if g["open_cash"] is None else f"{usd(g['open_cash'])}（走了 {g['open_days']} 天）"
                per = usd(g["per_hero"]) if g["heroes"] else "没出"
                dpr = "—" if g["days_per_round"] is None else f"{g['days_per_round']:.1f}"
                out.append(f"| {t} | {COSTS[c]} | {fname} | {g['started']} | {g['heroes']} | {g['zeros']} | {left} | {per} | {dpr} |")
    out += ["", "- 一轮的本金：10:00 是 $500，09:45 是 $1,000。「平均每轮几天」只算结束了的轮。这是把这一条历史走一遍，不是预测；"
            "hero 只有一两个的格子，「每出一个 hero 花的本金」换一个起始日、多一天少一天就会变。"]
    for t in ENTRIES:
        bits = []
        for c in ("real", "five"):
            for k, (fname, _) in FRACTIONS.items():
                g = rep["goal_a"][t][c][k]
                if g["heroes"] and k != "f100":
                    bits.append(f"{COSTS[c]}·{fname.split('（')[0]} {'、'.join(g['hero_days'])}")
        out.append(f"- {tname[t]}，押得比押满小的那几种出 hero 的日子（押满的在 json 里）："
                   + ("；".join(bits) if bits else "插值成本和 5% 成本下一个都没有") + "。")
    out += ["", "## 目标乙：按原顺序走完（本金 $10,000）", "", "每格：终值｜最大回撤｜最差一个自然月的盈亏（月份）。", ""]
    for t in ENTRIES:
        out += [f"**{tname[t]}**", "", "| 押法 | " + " | ".join(COSTS.values()) + " |", "|---|---|---|---|"]
        for k, rname in RULES.items():
            cells = []
            for c in COSTS:
                w = rep["goal_b_walk"][t][c][k]
                cells.append(f"{usd(w['final'])}｜{pct(w['max_drawdown'], 0)}｜{usd(w['worst_month_pnl'])}（{w['worst_month']}）")
            out.append(f"| {rname} | " + " | ".join(cells) + " |")
        ks = []
        for c in COSTS:
            kk = rep["goal_b_walk"][t][c]["kelly"]["kelly"]
            ks.append(f"{COSTS[c]}：{kk['days_bet']} 天有押、押的那些天平均押净值的 {kk['mean_f']:.2%}（最多 {kk['max_f']:.2%}）")
        stops = [f"{COSTS[c]} {rep['goal_b_walk'][t][c]['all']['stopped']}" for c in COSTS if rep["goal_b_walk"][t][c]["all"]["stopped"]]
        out += ["", "- 半个凯利实际押了多少——" + "；".join(ks) + "。",
                "- 押满停在（净值掉到 $50 以下的第二天）：" + ("、".join(stops) if stops else "没有停") + "。", ""]
    out += [f"## 目标乙：抽样 {rep['paths']:,} 条一年的路径（本金 $10,000）", "",
            f"每格：一年后净值的中位数｜最差 5%｜爆掉比例（途中任何一天低于 {usd(RUIN)}）。", ""]
    for t in ENTRIES:
        out += [f"**{tname[t]}**", "", "| 押法 | " + " | ".join(COSTS.values()) + " |", "|---|---|---|---|"]
        for k, rname in RULES.items():
            cells = []
            for c in COSTS:
                b = rep["goal_b_boot"][t][c]["rules"][k]
                cells.append(f"{usd(b['median'])}｜{usd(b['p5'])}｜{pct(b['ruin'])}")
            out.append(f"| {rname} | " + " | ".join(cells) + " |")
        out += ["", "- 抽样里半个凯利用全部样本估一次、当成已知的押注比例："
                + "、".join(f"{COSTS[c]} {rep['goal_b_boot'][t][c]['kelly_f']:.2%}" for c in COSTS)
                + "（0% = 估出来的均值不是正的，不押，净值一直是 $10,000）。", ""]
    # the one table for the user
    ga, bb = rep["goal_a"]["10:00"]["real"], rep["goal_b_boot"]["10:00"]["real"]["rules"]
    out += ["## 总表（10:00 进场、插值成本 0.54%）", "",
            "甲的押法是「一轮 $500、每天押这一轮的几成」，乙的押法是「本金 $10,000、每天押多少」，只有押满两边都有；不在那个目标里的写「—」。", "",
            "| 押法 | 每出一个 hero 花多少本金（甲，按原顺序） | 一年后中位数（乙，抽样） | 最差 5% | 爆掉比例 |", "|---|---|---|---|---|"]

    def arow(k: str) -> str:
        g = ga[k]
        return (f"{usd(g['per_hero'])}（{g['heroes']} 个 hero / 结束 {g['finished']} 轮）" if g["heroes"]
                else f"没出（结束 {g['finished']} 轮，0 个 hero）")

    def brow(k: str) -> str:
        b = bb[k]
        return f"{usd(b['median'])} | {usd(b['p5'])} | {pct(b['ruin'])}"

    out.append(f"| 押满 | {arow('f100')} | {brow('all')} |")
    for k in ("f50", "f25", "f10"):
        out.append(f"| {FRACTIONS[k][0]} | {arow(k)} | — | — | — |")
    for k in ("fixed", "p1", "p2", "p5", "kelly"):
        out.append(f"| {RULES[k]} | — | {brow(k)} |")
    out += ["", "## 读法逐条对", "", "**目标甲**（四个格子：10:00 / 09:45 × 插值成本 / 5% 成本）："]
    short = {k: v[0].split("（")[0] for k, v in FRACTIONS.items()}
    for cell in rep["read_a"]["cells"]:
        nums = "、".join(f"{short[k]} {usd(v) if v is not None else '没出'}" for k, v in cell["per_hero"].items())
        if not cell["cheapest"]:
            verdict = "谁也没出 hero，押满不算最少"
        elif cell["full_is_cheapest"]:
            verdict = "押满最少" + ("（并列）" if len(cell["cheapest"]) > 1 else "")
        else:
            verdict = "更省的是" + "、".join(short[k] for k in cell["cheapest"]) + "，押满不是最少"
        out.append(f"- {cell['t']}、{COSTS[cell['cost']]}：{nums} → {verdict}。")
    if rep["read_a"]["full_is_right"]:
        out.append("- 四个格子押满都最少 → **按读法：对这个目标押满是对的**。")
    else:
        lose = [f"{c['t']}·{COSTS[c['cost']]}（" + ("没人出 hero" if not c["cheapest"] else "、".join(short[k] for k in c["cheapest"]) + " 更省") + "）"
                for c in rep["read_a"]["cells"] if not c["full_is_cheapest"]]
        out.append("- 押满不是四个格子都最少 → **按读法：不能写「对这个目标押满是对的」**。押满没拿到最少的格子：" + "；".join(lose) + "。")
    out += ["", "**目标乙**（六个格子：三档成本 × 两个进场时间）："]
    for cell in rep["read_b"]["cells"]:
        rules = rep["goal_b_boot"][cell["t"]][cell["cost"]]["rules"]
        ok = "、".join(RULES[k].split("（")[0] for k in cell["eligible"]) or "没有"
        head = f"- {cell['t']}、{COSTS[cell['cost']]}：爆掉比例 ≤ {RUIN_OK:.0%} 的押法：{ok}。"
        if cell["all_below_start"]:
            out.append(head + f"所有押法的中位数都低于 {usd(START)} → **这一档成本下押越小越好（不押最好）**。")
        elif not cell["pick"]:
            out.append(head + "没有押法过这条线，挑不出来。")
        elif cell["pick_is_no_bet"]:
            tail = "其余押法的中位数都低于 $10,000" if cell["others_below_start"] else "其余押法里也有中位数不低于 $10,000 的，见上表"
            out.append(head + f"照字面挑出来的是半个凯利（中位数 {usd(cell['pick_median'])}），但它在这一档的押注比例是 0%——就是不押；{tail}。"
                       "意思和「**这一档成本下押越小越好（不押最好）**」一样，只是「不押」正好等于 $10,000、不算「低于」。")
        else:
            names = "、".join(RULES[k].split("（")[0] for k in cell["pick"])
            p = rules[cell["pick"][0]]
            out.append(head + f"其中中位数最高的是 **{names}**（中位数 {usd(p['median'])}、最差 5% {usd(p['p5'])}、爆掉 {pct(p['ruin'])}）。")
    out += ["", robust.table({f"{tname[t]}，按 {C_REAL:.2%} 插值": rep["robust"][t] for t in ENTRIES},
                             title="稳健性检查（每天一笔、插值成本下的每 $1 收益）"),
            "这张表不改上面的读法，只是按研究的约定把「提醒」一起给：上面所有押法吃的是同一串靠少数几天的收益。「多付成本后」是在 0.54% 上再各加 5%。", ""]
    out += conclusion(rep)
    out += ["", "## 不足", "",
            "- 插值成本是近似：回放的 3 倍止盈线和翻倍线随买入成本变，成本每边还有一分钱的下限，真实结果不是线性的；0.54% 本身只来自 10 个交易日、20 笔。",
            "- 抽样打乱了日子的顺序：连续亏的段落被打散，真实的回撤和爆掉比例可能比抽样里的更糟（也可能更好）；按原顺序的那张表只是一条路径。",
            f"- 只有约 700 天（{rep['start']} 起），不到三年，没经历过长的下跌市；平均数靠少数几天，抽到几个大赚日的路径和没抽到的差得很远，中位数比平均数更能代表「一般的一年」。",
            "- 09:45 只是代替实盘的 09:40，不是同一个进场时间。",
            "- 回放用期权的分钟收盘价判断买卖，不是买卖报价；实盘的 3 倍止盈是挂在券商的限价单，分钟内碰到就成交。",
            "- 半个凯利在抽样里用全部样本估了一次 m、v 当成已知——有偷看；按原顺序那张表才是只用以前的日子估的。",
            "- 可以买零碎张数是假设：$500 的 10% 是 $50、$10,000 的 1% 是 $100，实盘常常买不起一整张（合约一张几十到一两百美元），小押法在实盘会变成「有的天买不了」。",
            "- 甲只数结束了的轮：押得小的轮很难归零也很难到 $10,000，一轮能拖几百天，没结束的那一轮不进分母也不进分子；hero 只有一两个时这个数很不稳。",
            "- 甲只算「花的本金」，没算 hero 那一轮拿回的 $10,000，所以它不是盈亏；盈亏看乙。"]
    if rep["checks"]:
        out.append("- 数据里看到的：" + "；".join(rep["checks"]) + "。")
    return "\n".join(out) + "\n"


def conclusion(rep: dict) -> list[str]:
    ra, rb = rep["read_a"], rep["read_b"]
    out = ["## 结论（线索）", ""]
    if ra["full_is_right"]:
        out.append("- **甲（每出一个 hero 花多少本金）**：按读法，押满在四个格子里都最省——对这个目标押满是对的。"
                   "这只是一条历史上的几个 hero 数出来的，不是「押满赚钱」。")
    else:
        full = [c for c in ra["cells"] if c["full_is_cheapest"]]
        short = {k: v[0].split("（")[0] for k, v in FRACTIONS.items()}
        thin = "；".join(
            f"{c['t']}·{COSTS[c['cost']]} {short[k]} 只出了 {c['heroes'][k]} 个 hero（押满 {c['heroes']['f100']} 个）"
            for c in ra["cells"] if not c["full_is_cheapest"] for k in c["cheapest"])
        out.append(f"- **甲（每出一个 hero 花多少本金）**：按读法，押满只在 {len(full)} / 4 个格子里最省，不能写「对这个目标押满是对的」；"
                   "哪一格谁更省见上面逐条。但「更省」的那几格分母很小：" + thin + "。"
                   "一两个 hero 数出来的本金，多一个少一个就翻倍或减半，所以这里只能说「没有看到押满更省的证据」，说不了「押一半 / 四分之一更省」。"
                   "押得小出 hero 也慢得多（表里「平均每轮几天」）"
                   + ("，10% 那一档在哪个格子都一个没出。" if not any(
                       rep["goal_a"][t][c]["f10"]["heroes"] for t in ENTRIES for c in COSTS) else "。"))
    smaller = [c for c in rb["cells"] if c["all_below_start"] or c["pick_is_no_bet"]]
    picked = [c for c in rb["cells"] if c["pick"] and not c["all_below_start"] and not c["pick_is_no_bet"]]
    nopick = [c for c in rb["cells"] if not c["pick"] and not c["all_below_start"]]
    line = "- **乙（每天期望赚亏）**："
    if picked:
        line += "挑出押法的格子：" + "；".join(
            f"{c['t']}·{COSTS[c['cost']]} → {'、'.join(RULES[k].split('（')[0] for k in c['pick'])}（中位数 {usd(c['pick_median'])}）"
            for c in picked) + "。"
    if smaller:
        line += "押越小越好（不押最好）的格子：" + "、".join(f"{c['t']}·{COSTS[c['cost']]}" for c in smaller) + "。"
    if nopick:
        line += "没有押法过 5% 爆掉线的格子：" + "、".join(f"{c['t']}·{COSTS[c['cost']]}" for c in nopick) + "。"
    out.append(line)
    if picked:
        out.append("- 挑出来的押法在原顺序那一条路上的样子：" + "；".join(
            f"{c['t']}·{COSTS[c['cost']]} {RULES[k].split('（')[0]} 终值 {usd(rep['goal_b_walk'][c['t']][c['cost']][k]['final'])}、"
            f"最大回撤 {pct(rep['goal_b_walk'][c['t']][c['cost']][k]['max_drawdown'], 0)}"
            for c in picked for k in c["pick"]) + "。抽样的「爆掉比例」不等于回撤小。")
    near = [f"{t}·{COSTS[c]} {RULES[k].split('（')[0]} {pct(rep['goal_b_boot'][t][c]['rules'][k]['ruin'])}"
            for t in ENTRIES for c in COSTS for k in RULES
            if abs(rep["goal_b_boot"][t][c]["rules"][k]["ruin"] - RUIN_OK) <= 0.015]
    if near:
        out.append("- 离 5% 爆掉线不到 1.5 个点的格子（擦线，换一组抽样或成本稍变就可能换边）：" + "、".join(near) + "。"
                   "所以「1% 还是 2%」不是稳的区别。")
    never = [RULES[k].split("（")[0] for k in RULES
             if not any(k in c["eligible"] for c in rb["cells"])]
    if never:
        out.append("- 六个格子里一次都没过 5% 爆掉线的押法：" + "、".join(never) + "。")
    kw = [rep["goal_b_walk"][t][c]["kelly"]["final"] for t in ENTRIES for c in COSTS]
    out.append(f"- 半个凯利：抽样里看着稳，是因为用全部样本估了均值（偷看）；按原顺序只用以前的日子估，六个格子里 "
               f"{sum(x < START for x in kw)} 个终值低于本金（{usd(min(kw))} 到 {usd(max(kw))}）——每笔期望这么薄，事先估不准，凯利帮不上忙。")
    worst = max(rep["goal_b_boot"][t][c]["rules"]["all"]["ruin"] for t in ENTRIES for c in COSTS)
    best = min(rep["goal_b_boot"][t][c]["rules"]["all"]["ruin"] for t in ENTRIES for c in COSTS)
    rng = pct(best) if best == worst else f"{pct(best)} 到 {pct(worst)}"
    top = max(rep["goal_b_boot"][t][c]["rules"]["all"]["median"] for t in ENTRIES for c in COSTS)
    out.append(f"- 押满放在乙里（$10,000 一次押完）：六个格子的爆掉比例都是 {rng}，一年后中位数最多只剩 {usd(top)}——"
               "押满只能放在「拿一小笔本金换 hero」这个目标里看，不能当「每天赚多少」的押法。")
    out.append("- 两个目标的答案不一样，按读法两个都报、不合成一个：甲看的是一轮 $500 / $1,000 亏光为止的买票式押法，乙看的是 $10,000 本金一年后的样子。"
               + (f"乙里挑出来的押法，一年后中位数比本金多 {min(c['pick_median'] for c in picked) / START - 1:.0%} 到 "
                  f"{max(c['pick_median'] for c in picked) / START - 1:.0%}（插值成本的两格是 "
                  + "、".join(f"{c['pick_median'] / START - 1:+.0%}" for c in picked if c["cost"] == "real")
                  + "），靠的是插值成本这个近似和少数几天（见稳健性那张表的提醒）；" if picked else "")
               + ("成本到各 5% 就是「不押最好」；" if all(c in smaller for c in rb["cells"] if c["cost"] == "five") else "")
               + "押满改不改由用户定。")
    return out


def main() -> None:
    rep = run()
    md = report(rep)
    (ROOT / "research" / f"{NAME}.json").write_text(json.dumps(rep, ensure_ascii=False) + "\n")
    (ROOT / "research" / f"{NAME}.md").write_text(md)
    print(md)


if __name__ == "__main__":
    sys.exit(main())
