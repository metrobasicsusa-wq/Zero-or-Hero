"""How many versions of rules have we tried, and from how many was each rule in use picked (daily experiment 19).

research/registry.csv holds one row per study: how many versions it tried, on which batch of data, the line
written beforehand, the result and the source file. This module checks that table, totals it per batch of data,
and sets every rule that still sends paper orders against "the best of N worthless versions":

  N  = versions (post-hoc ones included) tried on the same batch of data before the rule went live, plus the study
       it was adopted from;
  t  = the rule's own t-value in that study, from stored per-trade results, one number per day / week / year;
  t below the mean of the best of N independent standard normals  -> luck alone gives this
  t above the 95% point of that best                              -> luck does not explain it
  in between                                                      -> cannot tell

N counted as independent is an upper bound (our versions resemble each other), so the answer for N = 1 is printed
next to it. Nothing is fetched and no backtest is re-run: every number comes from files already in the repo.

  python3 -m hero.research_registry            validate, total, write research/2026-12-24-registry.{json,md}
  python3 -m hero.research_registry --check    recompute and compare with the saved json
  python3 -m hero.research_registry --selftest
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path
from statistics import NormalDist

ROOT = Path(__file__).resolve().parent.parent
TABLE = ROOT / "research" / "registry.csv"
OUT = ROOT / "research" / "2026-12-24-registry"
CODEX = ROOT / "exchange" / "codex" / "research" / "2026-12-18"
COLUMNS = ("id date who topic pool data_key start end versions posthoc repeats_left_out how_counted line direction "
           "result verdict changed superseded_by source").split()
WHO = {"Codex", "每日实验", "周六进化", "白天研究", "转来的"}
VERDICTS = {"过", "没过", "分不出", "只描述", "检查"}
NA = "没查到"
KEYS = {   # data_key -> what "the same batch of data" means
    "spy0dte-real-2024on": "SPY 当天到期期权的真实分钟价，2024-02 起",
    "0dte-other-real-2024on": "QQQ、IWM 和个股当天（或最近）到期期权的真实价，2024-02 起",
    "spy-minute-2016on": "SPY 正股分钟线，2016 年起（期权价是模型估的）",
    "stock-weekly-options-2024on": "个股一周左右到期期权的真实价（新闻、财报后、回调、抄底），2024-02 起",
    "main20-2018on": "主账户股票池 20 只和同一份文件里另外 19 只加 SPY 的日线（每周进化用最近三年）",
    "main-options-2024on": "主账户期权规则在真实期权日线上的重放，2024 年起",
    "second-options-2024on": "同一个重放放到另外 20 只标的上（SPY、九只 ETF、十只股票；实验 23），2024-10-31 起",
    "sp500-then-2018on": "当时的标普 500 成分股，2018 年起（Codex 的 index 池，实验 15、18）",
    "pit-top100-2018on": "每个月全市场成交额最大的 100 家，含后来退市的，2018 年起（research/pit-lists；实验 30）",
    "fixed50-2018on": "Codex 原来固定的 50 只，2018 年起",
    "today100-2016on": "今年选的 100 只，2016 年起",
    "spy-index-1950on": "标普 500 指数日线，1950 年起",
    "s500-ledger-2026": "多账本账户的实盘成交和各做法上线前的长历史",
    "earnings-2026q4": "2026 年 10-20 起这一个财报季的反应和之后的正股日线",
    "earnings-2022on": "2022-01 到 2026-09 的财报（SEC 8-K 定反应日，2,486 家）和之后几天的正股涨跌",
    "etf-1999-2017": "13 只 ETF（九个老行业基金加 SPY、QQQ、IWM、DIA）的日线，1999 到 2017 年",
    "french-industries-1926on": "Ken French 的 49 个行业组合日收益，1926 年起",
    "transfer-breakout": "转来的「个股突破以后」，数据没查到",
}
SIX = ("codex-dynamic-pools", "codex-l150-cash", "codex-l150-efgh", "codex-l150-ijkl", "codex-l150-mnop",
       "codex-l150-qrst", "codex-l150-matched")
TOLD = 80                      # the count handed to us for the five leaders150 files plus dynamic-pools
NEAR_FIRST_ORDER = "2026-10-12"  # the near books' first paper order
LUCK, NOT_LUCK, UNSURE = "运气就能给出来", "运气解释不了", "说不准"
N01 = NormalDist()


# ---------------------------------------------------------------- the best of N worthless versions
def best_mean(n: int, steps: int = 8000, lo: float = -10.0, hi: float = 10.0) -> float:
    """Mean of the largest of n independent standard normals: the integral of x * n * pdf(x) * cdf(x)^(n-1),
    by Simpson's rule."""
    h = (hi - lo) / steps
    total = 0.0
    for i in range(steps + 1):
        x = lo + i * h
        f = x * n * N01.pdf(x) * N01.cdf(x) ** (n - 1)
        total += f * (1 if i in (0, steps) else 4 if i % 2 else 2)
    return total * h / 3


def best_p95(n: int) -> float:
    """95% point of that largest value: P(max <= x) = cdf(x)^n = 0.95."""
    return N01.inv_cdf(0.95 ** (1 / n))


def label(t: float, n: int) -> str:
    if n < 1:
        return NA
    if t < best_mean(n):
        return LUCK
    return NOT_LUCK if t > best_p95(n) else UNSURE


def tstat(xs: list[float]) -> tuple[float, float, int]:
    """(mean, t, n) with t = mean / (sd / sqrt(n))."""
    m, sd = statistics.mean(xs), statistics.stdev(xs)
    return m, m / (sd / math.sqrt(len(xs))), len(xs)


# ---------------------------------------------------------------- the table
def load(path: Path = TABLE) -> tuple[list[str], list[dict]]:
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def _day(s: str) -> date | None:
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def validate(header: list[str], rows: list[dict], root: Path = ROOT) -> list[str]:
    bad = [] if header == COLUMNS else [f"columns differ: {header}"]
    seen = set()
    for i, r in enumerate(rows, 2):
        rid = r.get("id") or f"line {i}"
        if rid in seen or not r.get("id"):
            bad.append(f"{rid}: id missing or repeated")
        seen.add(rid)
        if _day(r.get("date", "")) is None:
            bad.append(f"{rid}: date")
        for k in ("start", "end"):
            if r.get(k) != NA and _day(r.get(k, "")) is None:
                bad.append(f"{rid}: {k}")
        a, b = _day(r.get("start", "")), _day(r.get("end", ""))
        if a and b and a > b:
            bad.append(f"{rid}: start after end")
        for k in ("versions", "posthoc", "repeats_left_out"):
            if not (r.get(k) or "").isdigit():
                bad.append(f"{rid}: {k} is not a whole number")
        if r.get("who") not in WHO:
            bad.append(f"{rid}: who")
        if r.get("verdict") not in VERDICTS:
            bad.append(f"{rid}: verdict")
        if r.get("data_key") not in KEYS:
            bad.append(f"{rid}: data_key")
        for k in ("topic", "pool", "how_counted", "line", "direction", "result", "changed", "source"):
            if not (r.get(k) or "").strip():
                bad.append(f"{rid}: {k} is empty")
        if r.get("source") and not (root / r["source"]).exists():
            bad.append(f"{rid}: source not found")
    for r in rows:
        if r.get("superseded_by") and r["superseded_by"] not in seen:
            bad.append(f"{r.get('id')}: superseded_by names no row")
    return bad


def tried(rows: list[dict], key: str, before: str, also: str = "") -> int:
    """Versions (post-hoc included) on one batch of data dated before a day, plus one named study."""
    return sum(int(r["versions"]) + int(r["posthoc"]) for r in rows
               if r["data_key"] == key and (r["date"] < before or r["id"] == also))


def totals(rows: list[dict]) -> dict:
    by = defaultdict(lambda: {"studies": 0, "versions": 0, "posthoc": 0, "repeats": 0, "start": None, "end": None})
    for r in rows:
        t = by[r["data_key"]]
        t["studies"] += 1
        t["versions"] += int(r["versions"])
        t["posthoc"] += int(r["posthoc"])
        t["repeats"] += int(r["repeats_left_out"])
        if r["start"] != NA:
            t["start"] = min(t["start"] or r["start"], r["start"])
        if r["end"] != NA:
            t["end"] = max(t["end"] or r["end"], r["end"])
    out = {}
    for key, t in by.items():
        n = t["versions"] + t["posthoc"]
        years = (_day(t["end"]) - _day(t["start"])).days / 365.25 if t["start"] and t["end"] else None
        t.update(n=n, years=round(years, 1) if years else None)
        if n and years:   # in Sharpe units: a t-value of x over y years is a Sharpe of x / sqrt(y)
            t.update(best_mean=round(best_mean(n), 2) + 0.0, best_p95=round(best_p95(n), 2),
                     sharpe_mean=round(best_mean(n) / math.sqrt(years), 2) + 0.0,
                     sharpe_p95=round(best_p95(n) / math.sqrt(years), 2))
        out[key] = t
    return out


# ---------------------------------------------------------------- the Codex files, counted from the files themselves
def codex_recount(folder: Path = CODEX) -> dict:
    """Per file: the candidates not excluding the three tickers, those already seen in an earlier file (same
    cumulative return), and what sits outside `candidates` (other parameter values, the fixed-50 runs)."""
    seen, out = set(), {}
    for name in ("dynamic-pools", "leaders150-b0-cash", "leaders150-b0-efgh", "leaders150-b0-ijkl",
                 "leaders150-b0-mnop", "leaders150-b0-qrst"):
        d = json.loads((folder / f"{name}-v1.json").read_text(encoding="utf-8"))
        full = [c for c in d["candidates"] if not (c.get("exclude") or c.get("excluded"))]
        totals_ = [round(c["total"], 6) for c in full]
        repeats = sum(t in seen for t in totals_)
        seen.update(totals_)
        perf = {k: v for k, v in d.get("performance", {}).items() if k.startswith("index_")}
        base = d.get("performance", {}).get("fixed_A", {}).get("total")
        out[name] = {
            "candidates": len(d["candidates"]), "ex_three": len(d["candidates"]) - len(full), "kept": len(full),
            "repeats": repeats, "new": len(full) - repeats,
            "other_values": sum(len(v.get("near") or {}) + ("gated" in v) for v in perf.values()),
            "fixed50": sum(round(v["total"], 6) != round(base, 6) for v in d.get("matched", {}).values()),
            "posthoc": sum(k.startswith("index_") for k in d.get("alternate", {})),
            "base_again": sum(k.endswith("_base") and round(v["total"], 6) in seen and
                              k not in {c.get("case") for c in full} for k, v in perf.items()),
        }
    tot = {k: sum(v[k] for v in out.values()) for k in ("kept", "repeats", "new", "other_values", "fixed50", "posthoc")}
    return {"files": out, **tot, "candidates_only": tot["new"],
            "ours": tot["new"] + tot["other_values"] + tot["fixed50"], "told": TOLD}


def codex_against_table(rows: list[dict], cx: dict) -> list[str]:
    """The table must say what the files say."""
    by = {r["id"]: r for r in rows}
    bad = []
    for name, v in cx["files"].items():
        r = by["codex-" + name.replace("leaders150-b0-", "l150-")]
        want = (v["new"] + v["other_values"], v["posthoc"], v["repeats"] + v["base_again"])
        got = (int(r["versions"]), int(r["posthoc"]), int(r["repeats_left_out"]))
        if want != got:
            bad.append(f"{r['id']}: table {got}, files {want}")
    if int(by["codex-l150-matched"]["versions"]) != sum(v["fixed50"] for v in cx["files"].values()):
        bad.append("codex-l150-matched: versions")
    if sum(int(by[i]["versions"]) for i in SIX) != cx["ours"]:
        bad.append("six-file total differs from the files")
    return bad


def grids() -> dict:
    """Raw products of the two weekly search grids, and the distinct results the options search stored."""
    from hero import evolve, research_evolve_options as opt
    rep = json.loads((ROOT / "research" / "2026-11-21-evolve-options.json").read_text(encoding="utf-8"))
    distinct = {(r["score"], r["train"], r["val"], r["opt_pnl"], r["trades"], r["val_trades"]) for r in rep["results"][1:]}
    return {"stocks_raw": math.prod(len(v) for v in evolve.GRID.values()),
            "stocks_without_macro": math.prod(len(v) for k, v in evolve.GRID.items() if k != "macro_scale"),
            "options_raw": math.prod(len(v) for v in opt.GRID.values()), "options_distinct_11_21": len(distinct)}


# ---------------------------------------------------------------- t-values of the rules in use, from stored results
def _json(name: str):
    return json.loads((ROOT / "research" / name).read_text(encoding="utf-8"))


def _groups(pairs) -> list[float]:
    """One number per group (day, week): the mean of the trades in it."""
    g = defaultdict(list)
    for k, x in pairs:
        g[k].append(x)
    return [statistics.mean(v) for _, v in sorted(g.items())]


def _week(day: str) -> tuple[int, int]:
    return date.fromisoformat(day).isocalendar()[:2]


def t_near(slot: str) -> dict:
    """Mean per day at 0.54% a side with the one-cent floor is copied from the 12-16 replay (it stored no daily
    series); the day-to-day spread comes from the stored daily results of the same replay at zero cost."""
    costs = _json("2026-12-16-near-fills.json")["replay"][slot]["summary"]
    s, real = costs["0.54% 带一分钱下限"], costs["实测成本（选中的说法）"]
    days = [r["res"]["0/0"]["close"]["take3_trail"] for r in _json("2026-12-10-zdte-spike.json")["rows"] if r["t"] == slot]
    sd = statistics.stdev(days)
    return {"mean": s["mean"], "t": s["mean"] / (sd / math.sqrt(s["n"])), "n": s["n"], "unit": "每天一个数",
            "cost": f"每边 0.54%、至少一分钱；换成 12-16 从真单量出来的成本，平均 {real['mean']:+.1%}、t = {real['mean'] / (sd / math.sqrt(real['n'])):+.2f}",
            "how": f"平均抄自 12-16 的重放；波动是我从 12-10 存的逐日结果算的（{len(days)} 天，不计成本那一档）"}


def t_wk_news() -> dict:
    rows = _json("2026-10-07-weekly-news.json")["rows"]
    m, t, n = tstat(_groups((r["week"], r["r2"]) for r in rows if r["way"] == "sentiment"))
    return {"mean": m, "t": t, "n": n, "unit": "每周一个数", "cost": "买入多付 10%、卖出少拿 10%（研究原样）",
            "how": "情绪最强、2 倍止盈的逐笔结果，按周平均后算的"}


def t_pead() -> dict:
    rows = [r for r in _json("2026-10-13-pead.json")["rows"] if r["kind"] == "C" and r["gap"] >= 0.10]
    m, t, n = tstat(_groups((r["day"], r["res"]["trail2"]) for r in rows))
    return {"mean": m, "t": t, "n": n, "unit": "每个进场日一个数", "cost": "买入多付 10%、卖出少拿 10%（研究原样）",
            "how": f"高开 10% 以上、翻倍后回落卖的 {len(rows)} 笔，按进场日平均后算的"}


def t_pullback(leg: str) -> dict:
    """The adopted cell: up 20% in 20 days, a down day, 8-12 days to expiry, the deepest pullback of the day."""
    rows = [r for r in _json("2026-10-23-pullback.json")["rows"]
            if r["leg"] == leg and r["mom"] >= 0.2 and not r["up_day"]
            and 8 <= (date.fromisoformat(r["expiry"]) - date.fromisoformat(r["day"])).days <= 12]
    pick = {}
    for r in rows:
        if r["day"] not in pick or r["from_high"] < pick[r["day"]]["from_high"]:
            pick[r["day"]] = r
    out = {}
    for name, res in (("5", "res"), ("10", "res10")):
        out[name] = tstat(_groups((_week(d), r[res]["trail2"]) for d, r in pick.items()))
    m, t, n = out["5"]
    return {"mean": m, "t": t, "n": n, "unit": "每周一个数", "cost": f"买卖各 5%（研究原样；各 10% 时 t = {out['10'][1]:+.2f}）",
            "how": f"选中那一格每天回调最深的一只（{len(pick)} 天），按周平均后算的"}


def t_main_options() -> dict:
    """The setting in the config since 12-26, on the replay repaired that day (experiment 23's file). Until then this
    read the 11-28 search, whose option prices stopped on 11-06 (t = +1.31 there)."""
    from hero import research_option_sleeve as sleeve
    pool = sleeve.load()["pools"]["main"]
    s = pool["sets"][sleeve.find(pool["sets"], sleeve.CHOSEN)]
    paid = [t[sleeve.T_ENTRY] * (1 + sleeve.reo.SLIP) * 100 * t[sleeve.T_QTY] for t in s["trades"]]
    m, t, n = tstat(_groups((pool["days"][x[sleeve.T_IN]], x[sleeve.T_PROFIT] / c) for x, c in zip(s["trades"], paid)))
    return {"mean": m, "t": t, "n": n, "unit": "每个进场日一个数", "cost": "权利金每边 2%（研究原样；真实成本没量过）",
            "how": f"12-26 修好五处毛病以后的重放，现在那组的 {len(s['trades'])} 笔；修之前（11-28 那份，价格停在 11-06）算出来是 +1.31；"
                   "持仓几周到几个月，彼此重叠，t 偏高"}


def t_main_stocks() -> dict:
    """Excess over SPY held all the time, year by year, on today's 20 names (experiment 15). SPY with the same
    gate or the equal-weight pool was not stored anywhere."""
    d = _json("2026-12-20-pit-pool.json")
    mine, spy = d["pools"]["p1"]["years"], d["spy_hold"]["years"]
    m, t, n = tstat([mine[y] - spy[y] for y in sorted(mine)])
    then = d["pools"]["p4"]["years"]                       # the same rules on the names that were the biggest back then
    m4, t4, _ = tstat([then[y] - spy[y] for y in sorted(then)])
    return {"mean": m, "t": t, "n": n, "unit": "每年一个数", "cost": "0.05% × 换手（引擎原样）",
            "how": "第 5 代在今天这 20 只上每年的收益减一直拿着 SPY 的（实验 15 存的）；换上那一次没有存对照。"
                   f"换成「当时的 20 只」是每年 {m4:+.1%}、t = {t4:+.2f}"}


RULES = [  # rule, data_key, day it went live in its present form, study it was adopted from, t-value
    ("主账户正股（第 5 代）", "main20-2018on", "2026-12-12", "evolve-stocks", t_main_stocks),
    ("主账户期权参数（12-26 那组；12-28 起停开新仓，只演算）", "main-options-2024on", "2026-12-26", "evolve-options", t_main_options),
    ("spy0dte-near-500（10:00 进）", "spy0dte-real-2024on", "2026-12-09", "exp03-near-sizing", lambda: t_near("10:00")),
    ("spy0dte-near-1000（09:35 进，回放用 09:45）", "spy0dte-real-2024on", "2026-12-09", "exp03-near-sizing", lambda: t_near("09:45")),
    ("wk-news", "stock-weekly-options-2024on", "2026-10-12", "weekly-news", t_wk_news),
    ("pead", "stock-weekly-options-2024on", "2026-10-22", "pead", t_pead),
    ("pullback-500（平值）", "stock-weekly-options-2024on", "2026-10-26", "pullback", lambda: t_pullback("atm")),
    ("pullback-1000（价外 3%）", "stock-weekly-options-2024on", "2026-10-26", "pullback", lambda: t_pullback("otm3")),
]


def rules_in_use(rows: list[dict]) -> list[dict]:
    out = []
    for rule, key, live, study, tfun in RULES:
        n, r = tried(rows, key, live, study), tfun()
        out.append({"rule": rule, "data_key": key, "live": live, "study": study, "n": n,
                    "mean": round(r["mean"], 4), "t": round(r["t"], 2), "obs": r["n"], "unit": r["unit"],
                    "best_mean": round(best_mean(n), 2), "best_p95": round(best_p95(n), 2),
                    "label": label(r["t"], n), "label_n1": label(r["t"], 1), "cost": r["cost"], "how": r["how"]})
    return out


# ---------------------------------------------------------------- compute, report
def compute() -> dict:
    header, rows = load()
    bad = validate(header, rows)
    cx = codex_recount()
    bad += codex_against_table(rows, cx)
    if bad:
        raise SystemExit("registry.csv does not check:\n  " + "\n  ".join(bad))
    by, g, rules = totals(rows), grids(), rules_in_use(rows)
    raw = g["stocks_raw"]
    stocks = next(r for r in rules if r["study"] == "evolve-stocks")
    first = tried(rows, "spy0dte-real-2024on", NEAR_FIRST_ORDER)   # the other reading of "before it went live"
    near = [r for r in rules if r["data_key"] == "spy0dte-real-2024on"]
    return {"name": OUT.name, "rows": len(rows), "by_key": dict(sorted(by.items(), key=lambda kv: -kv[1]["n"])),
            "all": {k: sum(t[k] for t in by.values()) for k in ("studies", "versions", "posthoc", "repeats")},
            "by_who": {w: sum(int(r["versions"]) + int(r["posthoc"]) for r in rows if r["who"] == w) for w in sorted(WHO)},
            "codex": cx, "codex_label": "对得上" if abs(cx["ours"] - TOLD) <= 2 else "对不上",
            "codex_label_candidates_only": "对得上" if abs(cx["candidates_only"] - TOLD) <= 2 else "对不上",
            "grids": g, "rules": rules,
            "stocks_raw_grid": {"n": raw, "best_mean": round(best_mean(raw), 2), "best_p95": round(best_p95(raw), 2),
                                "label": label(stocks["t"], raw)},
            "near_at_first_order": {"n": first, "best_mean": round(best_mean(first), 2), "best_p95": round(best_p95(first), 2),
                                    "labels": [label(r["t"], first) for r in near]}}


def _n(x) -> str:
    return f"{x:,}" if isinstance(x, int) else ("—" if x is None else str(x))


def markdown(rep: dict) -> str:
    al, cx, by, rules = rep["all"], rep["codex"], rep["by_key"], rep["rules"]
    top3 = "；".join(f"{KEYS[k]} {t['n']:,} 个" for k, t in list(by.items())[:3])

    def said(field: str) -> str:
        groups = defaultdict(list)
        for r in rules:
            groups[r[field]].append(r["rule"].split("（")[0])
        return "；".join(f"「{k}」{len(v)} 条（{'、'.join(v)}）" for k, v in groups.items())
    extra = cx["other_values"] + cx["fixed50"]
    one_more = "（差的 1 个：cash 那份的 A 和 dynamic-pools 的 leaders150_B0 总收益一模一样，是同一个，我多去掉一个重复）" if cx["repeats"] == 5 else ""
    md = [
        "# 我们一共试过多少个版本，在用的规则是从几个里挑出来的（每日实验 19，2026-12-24）", "",
        "题目和事先写的读法在 `notes/experiments.md` 12-23 晚那一行。登记表是 `research/registry.csv`，一行一个题目。"
        "只读已有的文件，没有取新数据，没有重跑回测，没有改任何规则。", "",
        "## 结论", "",
        f"- 登记了 {rep['rows']} 行，一共 **{al['versions'] + al['posthoc']:,} 个版本**（事先定的 {al['versions']:,} 个，"
        f"事后加的 {al['posthoc']} 个）；另有 {al['repeats']:,} 个是重复出现的，没有再算。",
        f"- 试得最多的三批数据：{top3}。",
        f"- Codex 的五份 leaders150 加 dynamic-pools：只数它列在候选里的，是 {cx['candidates_only']} 个，和转来的 {TOLD} 个"
        f"**{rep['codex_label_candidates_only']}**{one_more}。"
        f"照我们事先写的数法，文件里另有 {extra} 个没列进候选的也算版本（换一档参数或加一条小规则的 {cx['other_values']} 个、"
        f"同样的规则放在固定 50 只上的 {cx['fixed50']} 个），合计 {cx['ours']} 个——按读法这一条是「**{rep['codex_label']}**」，"
        f"以 {cx['ours']} 为准。事后换门槛的 {cx['posthoc']} 个另算。",
        f"- 在用的 {len(rules)} 条规则（里面还下真单的只剩主账户正股和 near 两条；主账户期权、wk-news 12-28 起，pead 12-29 起，pullback 两条 1-04 起只演算），对着「N 个没本事的版本里最好那个」：{said('label')}。"
        f"就算当成只试过 1 个版本（线是 0 和 1.64）：{said('label_n1')}——"
        f"{sum(r['t'] >= 1.64 for r in rules) or '没有一'}条过得了 1.64 这条最松的线。",
        "- 这不等于说它们是亏的，只等于说：现有的记录分不出是本事还是运气。所以每次押多大，比选哪一条更要紧。", "",
        "## 每一批数据试过多少", "",
        "「运气能给的夏普」= 这么多个一点本事没有、互不相干的版本里，最好那个的年化夏普平均能到多少（括号里是它的 95% 线）。"
        "我们的版本彼此很像，实际没有这么高，这一栏是上限。", "",
        "| 哪一批数据 | 题目 | 版本 | 其中事后加的 | 重复没算的 | 数据几年 | 运气能给的夏普 |", "|---|---|---|---|---|---|---|"]
    for key, t in by.items():
        luck = f"{t['sharpe_mean']}（{t['sharpe_p95']}）" if "sharpe_mean" in t else "—"
        md.append(f"| {KEYS[key]}（`{key}`） | {t['studies']} | {_n(t['n'])} | {t['posthoc']} | {_n(t['repeats'])} | {_n(t['years'])} | {luck} |")
    md += ["", "## 在用的规则对着运气看", "",
           "N = 这条规则变成现在这个样子之前，在同一批数据上登记过的版本数（事后加的也算），加上它出自的那份研究。"
           "t 值 = 平均 ÷（标准差 ÷ 根号个数），同一天、同一周的几笔先并成一个数。"
           "「运气的平均 / 95% 线」= N 个零优势、互不相干的版本里最好那个的 t 值。", "",
           "| 规则 | N | 它自己的 t 值 | 运气的平均 / 95% 线 | 按 N 看 | 只当试过 1 个（线 0 / 1.64） | t 值怎么来的 |", "|---|---|---|---|---|---|---|"]
    for r in rules:
        md.append(f"| {r['rule']} | {r['n']:,} | {r['t']:+.2f}（{r['obs']} 个，{r['unit']}；平均 {r['mean']:+.1%}） | "
                  f"{r['best_mean']} / {r['best_p95']} | {r['label']} | {r['label_n1']} | {r['how']}；成本：{r['cost']} |")
    g, sr, nf = rep["grids"], rep["stocks_raw_grid"], rep["near_at_first_order"]
    md += ["",
           f"- 主账户正股的 N 用的是 288：代码里的格子相乘是 {g['stocks_raw']}，宏观开关那一半只有在同一天亮两个以上警报时才不一样，"
           f"有几组不同没有记录；不带宏观是 {g['stocks_without_macro']}，其中同组上限不起作用的重复掉，剩 288（这个数抄自实验 9 的报告）。"
           f"按 {sr['n']} 算，运气的平均是 {sr['best_mean']}、95% 线 {sr['best_p95']}，标签一样（{sr['label']}）。",
           f"- 主账户期权的格子相乘是 {g['options_raw']}，11-21 那次结果不同的是 {g['options_distinct_11_21']} 组（我从存下来的结果数的）。",
           "- 主账户正股比的是「比一直拿着 SPY 每年多多少」，不是它自己的夏普：拿着股票本来就有市场的收益。"
           "手上只有实验 15 存的逐年数（今天这 20 只，名单是今天定的，偏好看）；带同一道闸的 SPY、池子等权都没有存。",
           f"- near 两本：N 取到 12-09（改成每次押净值 0.5% 那天）之前。只数到 {NEAR_FIRST_ORDER[5:]} 开始下真单那天是 {nf['n']} 个，"
           f"运气的平均 {nf['best_mean']}、95% 线 {nf['best_p95']}，两本的标签是：{'、'.join(nf['labels'])}。",
           "- 读这张表：N 当成互不相干是上限，所以「按 N 看」偏严；「只当试过 1 个」偏松。真实的位置在两者之间。", "",
           "## Codex 那六份是怎么数的", "",
           "| 文件 | candidates | 剔三只的（检查） | 剩下 | 和前面重复 | 另一档参数等 | 固定 50 只上的 | 事后 |", "|---|---|---|---|---|---|---|---|"]
    for name, v in cx["files"].items():
        md.append(f"| {name} | {v['candidates']} | {v['ex_three']} | {v['kept']} | {v['repeats']} | {v['other_values']} | {v['fixed50']} | {v['posthoc']} |")
    md += [f"| 合计 | | | {cx['kept']} | {cx['repeats']} | {cx['other_values']} | {cx['fixed50']} | {cx['posthoc']} |", "",
           f"转来的说法是 84 个去掉 4 个重复约 80 个；我从文件数出来是 {cx['kept']} 个，重复的是 {cx['repeats']} 个，剩 {cx['candidates_only']} 个。"
           "「另一档参数等」是文件里 near、gated 两栏；「固定 50 只上的」是 matched 一栏，文件自己说是诊断用的。"
           "bd-parameter-grid 那一份另登两行：2,304 个里剔三只的一半是检查，剩下固定 50 只和当时的成分股各 576 个，各加 4 个逐年重选参数的办法。", "",
           "## 哪些是我算的，哪些是抄的", "",
           "- 算的：登记表的合计；Codex 六份的个数（脚本直接读它的文件，和登记表对不上就报错）；两个格子的乘积和期权那 448；"
           "「最好的 N 个」的平均（数值积分）和 95% 线；wk-news、pead、pullback、主账户期权、主账户正股的 t 值（从存下来的逐笔、逐年结果）。",
           "- 抄的：每一行的结果那一句（抄自各自的报告或 `notes/experiments.md`）；正股那 288；near 在「每边 0.54%、至少一分钱」下的每天平均"
           "（12-16 的重放只存了平均，没存逐日，所以 t 值是「抄的平均 ÷ 我算的波动」，是近似）。",
           "- 版本怎么数，每一行都写在 `how_counted` 里。十月、十一月那些大表格，是照表的行 × 列数的，和以前重复的只去掉了看得出来的，有出入。", "",
           "## 不足", "",
           "- **没登记的还很多**，所以 N 对「真正试过多少」是下限：12-18 以前 Codex 的二十多份（这个数是 `CLAUDE.md` 记的；同一批成分股数据）；十月的个股期权研究"
           "（抄底给一周、反弹、隔夜、周内趋势和动量、突破跳空、彩票、每周的 hero 重放）；狙击、财报、侦察、每日档案、目标账本；"
           "`research/2026-11-02-momentum-fixes.md` 这类更早的正股研究。聊天里看过、没写成文件的切法更没法数。",
           "- N 对「互不相干」是上限：同一张表里的格子大多只差一个参数，成交大半相同。",
           "- pullback 的配置备注说是「约 30 种切法里最稳的一格」，那 30 种没有逐个存下来；pead、wk-news、pullback 共用一个 N，"
           "因为它们是同一段个股期权数据上先后试出来、留下来的。",
           "- near-1000 实盘是 09:35 进，回放没有这个时刻，用的是 09:45。",
           "- 主账户期权的 t 值来自 12-26 修好以后的重放，持仓重叠；真实成交成本没量过。",
           "- t 值看的是平均。靠少数几天的规则（near、pead 的中位数都是亏的），平均本身就不稳。",
           "- 转来的三行（个股突破以后）只有结论，数据、区间、及格线都没查到。", "",
           "## 接下来", "",
           "按事先写的：标成「运气就能给出来」的，列给周日（12-27）第二遍决定要不要停或减小（主账户期权那条 12-26 晚的实验 23 先查了，停）。以后每个新题先查登记表，做完补一行，"
           "再跑一遍 `python3 -m hero.research_registry`。"]
    return "\n".join(md) + "\n"


def selftest() -> int:
    ok = [[round(best_mean(n) / 3, 2) for n in (5, 20, 80, 324)] == [0.39, 0.62, 0.81, 0.97],   # the table in notes/reading.md
          abs(best_mean(1)) < 1e-9, abs(best_mean(2) - 1 / math.sqrt(math.pi)) < 1e-6, round(best_mean(2), 4) == 0.5642,
          round(best_p95(1), 4) == 1.6449, abs(best_mean(3) - 1.5 / math.sqrt(math.pi)) < 1e-6,
          best_mean(100) < best_p95(100) < best_p95(1000), abs(N01.cdf(best_p95(50)) ** 50 - 0.95) < 1e-9,
          label(-0.1, 1) == LUCK, label(1.0, 1) == UNSURE, label(1.7, 1) == NOT_LUCK, label(1.7, 50) == LUCK,
          label(3.5, 50) == NOT_LUCK, label(2.6, 50) == UNSURE]
    m, t, n = tstat([1.0, 2.0, 3.0])
    ok += [m == 2.0, abs(t - 2 * math.sqrt(3)) < 1e-12, n == 3, _groups([("a", 1), ("a", 3), ("b", 5)]) == [2, 5]]
    row = dict(zip(COLUMNS, ["a", "2026-01-02", "每日实验", "t", "p", "spy-index-1950on", "2020-01-01", "2024-01-01", "3", "1",
                             "2", "h", "l", "d", "r", "过", "c", "", "CLAUDE.md"]))
    later = {**row, "id": "b", "date": "2026-02-01", "versions": "10", "posthoc": "0", "start": NA}
    other = {**row, "id": "c", "data_key": "today100-2016on"}
    rows = [row, later, other]
    ok += [validate(COLUMNS, rows) == [], tried(rows, "spy-index-1950on", "2026-01-15") == 4,
           tried(rows, "spy-index-1950on", "2026-01-15", "b") == 14, tried(rows, "spy-index-1950on", "2026-01-01") == 0]
    tt = totals(rows)["spy-index-1950on"]
    ok += [tt["versions"] == 13, tt["posthoc"] == 1, tt["repeats"] == 4, tt["n"] == 14, tt["years"] == 4.0,
           tt["sharpe_mean"] == round(best_mean(14) / 2, 2)]
    for field, value in (("versions", "x"), ("date", "2026-13-01"), ("verdict", "好"), ("who", "我"), ("source", "no/such"),
                         ("start", "2025-01-01"), ("data_key", "k"), ("result", " "), ("superseded_by", "zz")):
        ok.append(len(validate(COLUMNS, [{**row, field: value}])) == 1)
    ok += [len(validate(COLUMNS, [row, row])) == 1, len(validate(COLUMNS[:-1], [row])) == 1]
    print(f"selftest: {sum(ok)}/{len(ok)} passed")
    return 0 if all(ok) else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="recompute and compare with the saved json")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)
    if args.selftest:
        return selftest()
    rep = compute()
    text = json.dumps(rep, ensure_ascii=False, indent=1) + "\n"
    if args.check:
        same = OUT.with_suffix(".json").read_text(encoding="utf-8") == text
        print("check:", "same as the saved json" if same else "DIFFERS from the saved json")
        return 0 if same else 1
    OUT.with_suffix(".json").write_text(text, encoding="utf-8")
    OUT.with_suffix(".md").write_text(markdown(rep), encoding="utf-8")
    al = rep["all"]
    print(f"{rep['rows']} rows, {al['versions']:,} versions + {al['posthoc']} post-hoc, {al['repeats']:,} repeats left out")
    for key, t in rep["by_key"].items():
        print(f"  {key:30s} {t['studies']:3d} studies {t['n']:6,d} versions  years {_n(t['years']):>5s}  "
              f"luck gives Sharpe {t.get('sharpe_mean', '—')} (95%: {t.get('sharpe_p95', '—')})")
    cx = rep["codex"]
    print(f"Codex six files: candidates only {cx['candidates_only']} ({rep['codex_label_candidates_only']}), "
          f"by our rule {cx['ours']} ({rep['codex_label']}), post-hoc {cx['posthoc']}; told {TOLD}")
    for r in rep["rules"]:
        print(f"  {r['rule']:40s} N {r['n']:5,d}  t {r['t']:+.2f}  best of N {r['best_mean']} / {r['best_p95']}  "
              f"{r['label']} | N=1: {r['label_n1']}")
    print(f"wrote {OUT.with_suffix('.json').name}, {OUT.with_suffix('.md').name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
