"""Daily experiment 2 (12-05 evening): is there a signal, known when the bet is placed, that picks the near days that pay?

The near ledgers buy one SPY same-day option every trading day (call above the 09:30 open, put below, first strike at
least 0.3% away, half sold at 3x, the rest 40% off its best after a double, anything left at 15:30). Experiment 1
(research/2026-12-05-near-check.md) found the rule negative on real option prices once 5% is paid each way. Here the
same cached replay (research/2026-11-17-zdte-times.json, 2024-02-01 to 2026-11-16) is split by three signals that
are all known before 09:45:
  S1  the daybook's open read of "close more than 1% from the prior close" (hero/daybook.py, earlier cards only);
  S2  the prior session's VIX close (Yahoo daily, one request; kept in this study's own json so a re-run needs no network);
  S3  the size of the opening gap, |open / prior close - 1|.
Each signal is cut into thirds on the 10:00 days by its own values only (cut points: statistics.quantiles, n=3,
inclusive; low = x <= first cut, high = x > second cut, middle = the rest). 09:45 uses the same cut points.

The reading was written in notes/experiments.md (12-05 evening) before running and is not changed here. Per signal,
10:00 entry, 5%/5% costs: (a) high third mean > 0, (b) still > 0 without its best 3 days, (c) > 0 in 2024-2025 and in
2026, (d) low third mean below every-day, (e) at 09:45 the high third is above every-day at 09:45. All five -> "成立".
FOMC days are described only. Exploration: no orders, no config.
Run: python -m hero.research_near_timing        (add --fetch to ask Yahoo for VIX again)
"""

from __future__ import annotations

import json
import statistics
import sys
from bisect import bisect_left
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from hero import daybook as db
from hero import robust
from hero.research_signals import FOMC

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "research" / "2026-11-17-zdte-times.json"
STAMP = "2026-12-06"
OUT_JSON = ROOT / "research" / f"{STAMP}-near-timing.json"
OUT_MD = ROOT / "research" / f"{STAMP}-near-timing.md"
COST, FREE = "0.05/0.05", "0/0"
MAIN, ALT = "10:00", "09:45"
ENTRY_NAMES = {MAIN: "10:00（near-500 的规则）", ALT: "09:45（代替 near-1000 的 09:35）"}
VIX_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?period1={a}&period2={b}&interval=1d")
VIX_FROM, VIX_TO = "2024-01-01", "2026-11-20"
DROP_BEST = 3
GROUPS = ("低", "中", "高")
SIGNALS = {"s1": "S1 档案读数（收盘对昨收超过 1% 的概率）", "s2": "S2 前一天 VIX 收盘", "s3": "S3 开盘缺口大小 |缺口|"}
FMT = {"s1": lambda x: f"{x:.1%}", "s2": lambda x: f"{x:.2f}", "s3": lambda x: f"{x:.2%}"}


def mean(v: list[float]) -> float | None:
    return statistics.mean(v) if v else None


def stats(xs: list[tuple[str, float]]) -> dict | None:
    """The numbers the pre-written reading uses, for (day, per $1) pairs (same as research_near_check.stats)."""
    if not xs:
        return None
    v = sorted(r for _, r in xs)
    return {"n": len(v), "mean": mean(v), "median": statistics.median(v), "win": sum(r > 0 for r in v) / len(v),
            "minus3": mean(v[:-DROP_BEST]) if len(v) > DROP_BEST else None,
            "best3": [(d, r) for d, r in sorted(xs, key=lambda x: -x[1])[:DROP_BEST]],
            "y2425": mean([r for d, r in xs if d[:4] in ("2024", "2025")]),
            "y2026": mean([r for d, r in xs if d[:4] == "2026"]),
            "n2425": sum(d[:4] in ("2024", "2025") for d, _ in xs), "n2026": sum(d[:4] == "2026" for d, _ in xs)}


def fetch_vix() -> dict[str, float]:
    """Daily ^VIX closes by UTC date. One request."""
    import requests
    ts = lambda d: int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp())
    r = requests.get(VIX_URL.format(a=ts(VIX_FROM), b=ts(VIX_TO)), headers={"User-Agent": "Mozilla/5.0"}, timeout=40)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    closes = res["indicators"]["quote"][0]["close"]
    return {datetime.fromtimestamp(t, timezone.utc).date().isoformat(): round(c, 4)
            for t, c in zip(res["timestamp"], closes) if c is not None}


def vix_series(refetch: bool) -> tuple[dict[str, float], str]:
    """The VIX closes and where they came from: this study's own json if it has them, else Yahoo once, else nothing."""
    if not refetch and OUT_JSON.exists():
        old = json.loads(OUT_JSON.read_text())
        if old.get("vix"):
            return old["vix"], "yahoo"
    try:
        v = fetch_vix()
        if len(v) > 600:
            return v, "yahoo"
        print(f"VIX: only {len(v)} closes came back, not used", file=sys.stderr)
    except Exception as e:  # noqa: BLE001  (any failure -> the written fallback, said out loud in the report)
        print(f"VIX fetch failed: {type(e).__name__}: {e}", file=sys.stderr)
    return {}, "rv20"


def cut_points(vals: list[float]) -> tuple[float, float]:
    q1, q2 = statistics.quantiles(vals, n=3, method="inclusive")
    return q1, q2


def group(x: float, cuts: tuple[float, float]) -> str:
    return "低" if x <= cuts[0] else ("高" if x > cuts[1] else "中")


def run(refetch: bool = False) -> dict:
    cache = json.loads(CACHE.read_text())
    rows = [r for r in cache["rows"] if r["t"] in (MAIN, ALT)]
    checks: list[str] = []
    dup = [k for k, c in Counter((r["day"], r["t"]) for r in rows).items() if c > 1]
    checks.append(f"(day, t) 重复：{len(dup)} 处" + (f"（{dup[:5]}）" if dup else ""))
    if dup:
        raise SystemExit(f"duplicate (day, t) rows: {dup[:10]}")
    res = {t: {r["day"]: r["res"] for r in rows if r["t"] == t} for t in (MAIN, ALT)}
    odd = [(t, d) for t in res for d, x in res[t].items() if COST not in x or FREE not in x]
    checks.append(f"缺一档成本的行：{len(odd)}")
    only_alt, only_main = sorted(set(res[ALT]) - set(res[MAIN])), sorted(set(res[MAIN]) - set(res[ALT]))
    checks.append(f"10:00 有 {len(res[MAIN])} 天、09:45 有 {len(res[ALT])} 天；只有 09:45 的日子：{'、'.join(only_alt) or '无'}；"
                  f"只有 10:00 的日子：{'、'.join(only_main) or '无'}")

    cards = db.load()
    book = db.Book(cards)
    at = {c["day"]: i for i, c in enumerate(cards)}
    vix, vix_source = vix_series(refetch)
    off = sorted(d for d in vix if d not in at)        # Yahoo rows on days SPY did not trade (holidays): not used
    vdays = sorted(d for d in vix if d in at)
    days = sorted(set(res[MAIN]) | set(res[ALT]))
    no_card = [d for d in days if d not in at]
    checks.append(f"回放日在每日档案里找不到卡片的：{len(no_card)}" + (f"（{no_card[:5]}）" if no_card else ""))
    per_day, stale, thin, no_s1, no_vix = {}, [], [], [], []
    for d in days:
        if d not in at:
            continue
        i = at[d]
        c = cards[i]
        r = book.read(db.labels(c), "open", i)
        q = r["q"]["big"]
        row = {"day": d, "s1": q["p"], "s1_alike_days": r["days"], "s1_kept": len(r["kept"]), "s1_base": q["base"],
               "s3": abs(c["gap"]), "gap": c["gap"], "rv20": c["rv20"], "fomc": d in FOMC, "s2": None, "s2_day": None}
        if q["p"] is None:
            no_s1.append(d)
        if r["days"] < db.MIN_DAYS:
            thin.append(d)
        if vix_source == "yahoo":
            k = bisect_left(vdays, d)                      # the last VIX day strictly before d
            if k:
                row["s2"], row["s2_day"] = vix[vdays[k - 1]], vdays[k - 1]
                if i and row["s2_day"] != cards[i - 1]["day"]:
                    stale.append((d, row["s2_day"], cards[i - 1]["day"]))
            else:
                no_vix.append(d)
        else:
            row["s2"], row["s2_day"] = c["rv20"], "rv20"
        for t in (MAIN, ALT):
            x = res[t].get(d)
            row[t] = {"cost": x[COST], "free": x[FREE]} if x else None
        per_day[d] = row
    checks.append(f"档案读数是空的：{len(no_s1)} 天；相似日不足 {db.MIN_DAYS} 天（放宽到只剩缺口一条还不够）的：{len(thin)} 天")
    kept = Counter(per_day[d]["s1_kept"] for d in res[MAIN] if d in per_day)
    checks.append("档案读数用了几条条件（10:00 的日子）：" + "、".join(f"{k} 条 {n} 天" for k, n in sorted(kept.items(), reverse=True)))
    if vix_source == "yahoo":
        checks.append(f"VIX：Yahoo 日线 {len(vix)} 个收盘（{min(vix)} 至 {max(vix)}）；其中 {len(off)} 个落在 SPY 不开市的日子"
                      + (f"（{'、'.join(off)}，假日）" if off else "") + "，没有用，只用交易日的收盘；"
                      f"回放日前面没有 VIX 的：{len(no_vix)} 天；「前一个 VIX 日」不等于档案里前一个交易日的：{len(stale)} 天"
                      + (f"（{'、'.join(f'{d} 用了 {v}、档案前一天是 {p}' for d, v, p in stale[:5])}）" if stale else ""))
    else:
        checks.append("VIX 没取到：S2 改用卡片里的 rv20（前 20 天已实现波动，年化）")

    main_days = [d for d in sorted(res[MAIN]) if d in per_day]
    rep = {"generated": STAMP, "source": CACHE.name, "start": cache["start"], "end": cache["end"], "vix_source": vix_source,
           "checks": checks, "signals": {}, "every": {}, "fomc": {}, "robust": {}}
    series = lambda t, k, ds: [(d, per_day[d][t][k]) for d in ds if per_day[d].get(t)]
    alt_days = [d for d in sorted(res[ALT]) if d in per_day]
    entry_days = {MAIN: main_days, ALT: alt_days}
    for t in (MAIN, ALT):
        rep["every"][t] = {"cost": stats(series(t, "cost", entry_days[t])), "free": stats(series(t, "free", entry_days[t]))}
        f = [d for d in entry_days[t] if per_day[d]["fomc"]]
        nf = [d for d in entry_days[t] if not per_day[d]["fomc"]]
        rep["fomc"][t] = {"fomc": {"cost": stats(series(t, "cost", f)), "free": stats(series(t, "free", f))},
                          "other": {"cost": stats(series(t, "cost", nf)), "free": stats(series(t, "free", nf))}}
    for key in SIGNALS:
        usable = [d for d in main_days if per_day[d][key] is not None]
        cuts = cut_points([per_day[d][key] for d in usable])
        sig = {"cuts": cuts, "missing": {t: [d for d in entry_days[t] if per_day[d][key] is None] for t in (MAIN, ALT)},
               "distinct": len({per_day[d][key] for d in usable}), "groups": {}}
        for d in per_day:
            if per_day[d][key] is not None:
                per_day[d][key + "_group"] = group(per_day[d][key], cuts)
        for t in (MAIN, ALT):
            sig["groups"][t] = {}
            for g in GROUPS:
                ds = [d for d in entry_days[t] if per_day[d].get(key + "_group") == g]
                vals = [per_day[d][key] for d in ds]
                sig["groups"][t][g] = {"range": (min(vals), max(vals)) if vals else None,
                                       "cost": stats(series(t, "cost", ds)), "free": stats(series(t, "free", ds))}
                if g == "高":
                    rep["robust"][f"{SIGNALS[key].split(' ')[0]} 高，{t}，5%/5%"] = robust.summary(series(t, "cost", ds), end=cache["end"])
        hi, lo = sig["groups"][MAIN]["高"]["cost"], sig["groups"][MAIN]["低"]["cost"]
        hi_alt = sig["groups"][ALT]["高"]["cost"]
        every, every_alt = rep["every"][MAIN]["cost"], rep["every"][ALT]["cost"]
        pos = lambda x: x is not None and x > 0
        sig["read"] = {"a": bool(hi) and pos(hi["mean"]),
                       "b": bool(hi) and pos(hi["minus3"]),
                       "c": bool(hi) and pos(hi["y2425"]) and pos(hi["y2026"]),
                       "d": bool(lo) and lo["mean"] < every["mean"],
                       "e": bool(hi_alt) and hi_alt["mean"] > every_alt["mean"]}
        sig["pass"] = all(sig["read"].values())
        rep["signals"][key] = sig
    for t in (MAIN, ALT):
        rep["robust"][f"每天都押，{t}，5%/5%"] = robust.summary(series(t, "cost", entry_days[t]), end=cache["end"])
    rep["any_pass"] = any(s["pass"] for s in rep["signals"].values())
    rep["verdict"] = "有时机可抓（线索）" if rep["any_pass"] else "这三样都不是时机"
    rep["days"] = [per_day[d] for d in sorted(per_day)]
    rep["vix"] = vix
    return rep


def report(rep: dict) -> str:
    pct = lambda x: "—" if x is None else f"{x:+.1%}"
    yn = lambda b: "过" if b else "没过"
    s2_name = SIGNALS["s2"] if rep["vix_source"] == "yahoo" else "S2 前 20 天已实现波动 rv20（VIX 没取到，按事先写的换）"
    names = {**SIGNALS, "s2": s2_name}
    fmt = {**FMT, "s2": FMT["s2"] if rep["vix_source"] == "yahoo" else (lambda x: f"{x:.1%}")}
    ev = rep["every"]
    out = [f"# near 的规则：什么时候押（每日实验 2，线索）{rep['generated']}", "",
           "探索档，结果只当线索。只研究，不改交易、不改配置、不下单。", "",
           "## 问题、数据、读法（读法是事先写死的，在 `notes/experiments.md` 12-05 晚那一行，这里照抄）", "",
           "- 问题：near 两本每个交易日买一张 SPY 当天到期的期权（进场那一刻在 09:30 开盘价上方买看涨、下方买看跌，离现价至少 0.3% 的第一档；"
           "一半 3 倍卖，其余翻倍后从最高回落四成卖，剩下的 15:30 卖）。上一个实验（`research/2026-12-05-near-check.md`）查出每天都押、"
           "买卖各多付 5% 是负的（10:00 每笔 −6.6%，09:45 −3.9%）。这次问：有没有一个下注那一刻已经知道的信号，能挑出每笔是赚的那些日子。",
           f"- 数据：真实期权价回放 `research/{rep['source']}`（{rep['start']} 至 {rep['end']}），只用 10:00（主看，near-500 的规则）和 09:45"
           "（代替 near-1000 的 09:35）；每 $1 的收益，主看「5%/5%」（买多付 5%、卖少拿 5%），不加成本的只报不判。",
           "- 信号三个，09:45 以前都知道：S1 每日档案开盘那一读的「收盘对昨收超过 1%」概率（每天只用它以前的卡片）；"
           + ("S2 前一天的 VIX 收盘（Yahoo 日线，一次请求）；" if rep["vix_source"] == "yahoo" else
              "S2 原定前一天 VIX 收盘，**没取到，按事先写的改用卡片里的 rv20**；")
           + "S3 开盘缺口大小 \\|开盘/昨收 − 1\\|。每个信号在 10:00 那些日子上按信号自己的值切三分位（只看信号、不看结果；"
           "值 ≤ 第一个分位点算低、> 第二个分位点算高），09:45 用同一组分位点。",
           "- 读法（每个信号分开，10:00、5%/5%）：(a) 高的那组每笔平均 > 0；(b) 高的那组去掉最好 3 天仍 > 0；(c) 高的那组 2024–2025 和 2026 "
           "两段都 > 0；(d) 低的那组平均低于「每天都押」；(e) 09:45 进场时高的那组也高于 09:45 的「每天都押」。五条都过才算「成立」。"
           "三个里有一个成立记「有时机可抓（线索）」并写明是三个里挑出来的；一个都不成立记「这三样都不是时机」。议息日只当描述。", "",
           f"## 总结论：**{rep['verdict']}**", ""]
    for key, sig in rep["signals"].items():
        r = sig["read"]
        out.append(f"- {names[key]}：**{'成立' if sig['pass'] else '不成立'}**（"
                   + "、".join(f"({k}) {yn(r[k])}" for k in "abcde") + "）")
    if rep["any_pass"]:
        out.append("- 成立的信号是从三个里挑出来的，有碰巧的可能。")
    out += ["", f"对照「每天都押」（5%/5%）：10:00 {ev[MAIN]['cost']['n']} 天每笔 {pct(ev[MAIN]['cost']['mean'])}，"
            f"09:45 {ev[ALT]['cost']['n']} 天每笔 {pct(ev[ALT]['cost']['mean'])}。", ""]
    head = ["| 进场 | 组 | 天数 | 信号范围 | 每笔平均（5%/5%） | 去掉最好 3 天 | 中位数 | 赢的比例 | 2024–2025（天数） | 2026（天数） | 不加成本的平均 |",
            "|---|---|---|---|---|---|---|---|---|---|---|"]

    def line(t: str, g: str, rng: str, x: dict) -> str:
        s, f = x["cost"], x["free"]
        if not s:
            return f"| {t} | {g} | 0 | {rng} | — | — | — | — | — | — | — |"
        return (f"| {t} | {g} | {s['n']} | {rng} | {pct(s['mean'])} | {pct(s['minus3'])} | {pct(s['median'])} | {s['win']:.0%} | "
                f"{pct(s['y2425'])}（{s['n2425']}） | {pct(s['y2026'])}（{s['n2026']}） | {pct(f['mean'])} |")

    for key, sig in rep["signals"].items():
        f = fmt[key]
        out += [f"## {names[key]}", "",
                f"分位点（10:00 的日子）：{f(sig['cuts'][0])} 和 {f(sig['cuts'][1])}；这个信号有 {sig['distinct']} 个不同的值。", ""] + head
        for t in (MAIN, ALT):
            for g in GROUPS:
                x = sig["groups"][t][g]
                rng = "—" if not x["range"] else f"{f(x['range'][0])} – {f(x['range'][1])}"
                out.append(line(t, g, rng, x))
            out.append(line(t, "每天都押", "全部", ev[t]))
        hi, lo, hi_alt = sig["groups"][MAIN]["高"]["cost"], sig["groups"][MAIN]["低"]["cost"], sig["groups"][ALT]["高"]["cost"]
        r = sig["read"]
        out += ["", "读法逐条对：",
                f"- (a) 高的那组每笔平均 > 0：{pct(hi['mean'])} → **{yn(r['a'])}**",
                f"- (b) 高的那组去掉最好 3 天仍 > 0：{pct(hi['minus3'])} → **{yn(r['b'])}**"
                f"（最好 3 天：{'、'.join(f'{d} {pct(v)}' for d, v in hi['best3'])}）",
                f"- (c) 高的那组 2024–2025 和 2026 都 > 0：{pct(hi['y2425'])} / {pct(hi['y2026'])} → **{yn(r['c'])}**",
                f"- (d) 低的那组平均低于每天都押：{pct(lo['mean'])} 对 {pct(ev[MAIN]['cost']['mean'])} → **{yn(r['d'])}**",
                f"- (e) 09:45 高的那组高于 09:45 每天都押：{pct(hi_alt['mean'])} 对 {pct(ev[ALT]['cost']['mean'])} → **{yn(r['e'])}**",
                f"- 结论：**{'成立' if sig['pass'] else '不成立'}**", ""]
        miss = {t: len(v) for t, v in sig["missing"].items() if v}
        if miss:
            out += [f"没有信号值、没分进任何一组的日子：{miss}。", ""]
    out += ["## 议息日（天数少，只当描述，不判）", ""] + head
    for t in (MAIN, ALT):
        out.append(line(t, "议息日", "—", rep["fomc"][t]["fomc"]))
        out.append(line(t, "非议息日", "—", rep["fomc"][t]["other"]))
    out += ["", robust.table(rep["robust"], "稳健性检查（每个信号高的那组，5%/5%）"),
            "「多付成本后」是在 5%/5% 上再各加 5%（粗算，只把最后的收益打折，不重新判断卖点）。「提醒」只在平均为正时才查"
            "「去掉最好 3 笔」「中位数」「再多付成本」这几项；平均为负的行没有这几条提醒，不等于没问题。", "",
            "## 不足", "",
            "- 只有 2024-02 以后约 700 天，不到三年，没有长的下跌市；三分位切出来每组约 230 天，每组的平均数主要由几天大赚决定"
            "（中位数的一天都是亏 8 成左右），组和组之间差十几个点不算大。",
            "- 09:45 只是代替 near-1000 的 09:35，不是同一个进场时间；(e) 这条不能直接算在 near-1000 头上。",
            "- 多重比较：一次看了三个信号、每个三组，有一组碰巧好看的机会不小；这页即使有信号成立也只是线索，没有换标的、换时段再验。",
            "- 分位点是用整段日子（2024-02 到 2026-11）的信号值切的，下注那天并不知道整段的分位在哪；信号本身是当时知道的，"
            "但「高」的门槛带一点事后信息。",
            "- S1 档案读数是按标签分桶、往底数收缩算出来的，相似日不够时会放宽条件（见下面数据核对里用了几条条件的天数），"
            "放宽以后的读数更靠近底数、分不太开。档案的日线来自 Yahoo，卡片是现在建的，和当天早上实际读到的数可能差一点。",
            ("- VIX 来自 Yahoo 日线（一次请求，存进同名 json 的 `vix`，重跑默认不再联网）；没有和别的来源核对。"
             if rep["vix_source"] == "yahoo" else "- VIX 没取到，S2 用的是 rv20，不是题目写的信号。"),
            "- 三个信号彼此相关（VIX 高的日子缺口也大、档案读数也高），不是三次独立的检验。",
            "- 成本只按买卖各 5% 估，真实成交成本还没查；回放用期权的分钟收盘价判断卖出。",
            "- 数据核对：" + "；".join(rep["checks"]) + "。"]
    return "\n".join(out) + "\n"


def main() -> None:
    rep = run(refetch="--fetch" in sys.argv)
    md = report(rep)
    OUT_JSON.write_text(json.dumps(rep, ensure_ascii=False) + "\n")
    OUT_MD.write_text(md)
    print(md)


if __name__ == "__main__":
    sys.exit(main())
