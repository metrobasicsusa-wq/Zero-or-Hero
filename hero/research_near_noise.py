"""Daily experiment 17 (12-21 evening): should the near ledgers wait until SPY has moved further than usual?

The near ledgers buy one SPY same-day option (0.3% out) at a fixed time, whatever SPY has done. Here the cached
real-price replay (research/2026-11-17-zdte-times.json, 2024-02-01 to 2026-11-16) is read three ways on the same days:
  A  enter at 10:00 every day;
  B  enter at 10:00 only when |move from the open| is strictly above "usual";
  C  enter at the first of 10:00, 10:30, 11:00, 12:00 whose |move| is above its own "usual", at most once a day.
"Usual" for a time of day = the mean |move| at that time over the 14 earlier days in the file, never the day itself.
Control ("wait for the pullback"): on days with |move| >= 0.5% at 10:00, enter at 10:00, against waiting for the first
of 10:30 / 11:00 that is on the same side of the open and nearer to it than at 10:00.

The readings were written in notes/experiments.md (12-21 evening) before running and are not changed here.
Exploration: no orders, no config. The only request is Yahoo's daily ^VIX, once; it is then kept in the study's json.
Run: python3 -m hero.research_near_noise   (--check: recompute and compare with the saved files; --selftest)
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from hero import robust

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "research" / "2026-11-17-zdte-times.json"
DAYBOOK = ROOT / "data" / "daybook" / "spy.json"
STAMP = "2026-12-22"
OUT_JSON = ROOT / "research" / f"{STAMP}-near-noise.json"
OUT_MD = ROOT / "research" / f"{STAMP}-near-noise.md"

TIMES = ("10:00", "10:30", "11:00", "12:00")
WAIT_TIMES = ("10:30", "11:00")
LOOKBACK = 14
FAR = 0.005              # the control's "already moved" line at 10:00
SIDE = 0.0054            # measured cost per side
MID, FREE, COST = "mid", "free", "cost"
COSTS = {MID: "每边 0.54%（插值）", FREE: "不扣", COST: "每边 5%"}
EDGE = 0.03              # reading 1: better by this much per $1, at every cost
PULL_EDGE = 0.05         # control: the other way round, better by this much
DROP = 3
VIX_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?period1={a}&period2={b}&interval=1d"
VIX_FROM, VIX_TO = "2024-01-01", "2026-11-20"
V_LATE, V_WORTH, V_UNCLEAR = "等一等拿不到更好的价，还漏掉最强的日子", "值得另写一条验证", "分不出来"

Trade = dict             # {"day", "t", "mid", "free", "cost"}


def mean(v) -> float | None:
    v = list(v)
    return statistics.mean(v) if v else None


def without_best(v) -> float | None:
    v = sorted(v)
    return mean(v[:-DROP]) if len(v) > DROP else None


# ---------- picking the trades ----------

def by_time(rows: list[dict]) -> dict[str, dict[str, dict]]:
    out: dict[str, dict[str, dict]] = {}
    for r in rows:
        if r["day"] in out.setdefault(r["t"], {}):
            raise SystemExit(f"duplicate row {r['day']} {r['t']}")
        out[r["t"]][r["day"]] = r
    return out


def usual(at: dict[str, dict]) -> dict[str, float]:
    """day -> mean |move| over the LOOKBACK days before it that have a row at this time; short histories are left out."""
    days = sorted(at)
    return {d: mean(abs(at[x]["move"]) for x in days[i - LOOKBACK:i]) for i, d in enumerate(days) if i >= LOOKBACK}


def trade(r: dict) -> Trade:
    r0, r5 = r["res"]["0/0"], r["res"]["0.05/0.05"]
    return {"day": r["day"], "t": r["t"], FREE: r0, COST: r5, MID: r0 + (r5 - r0) * SIDE / 0.05}


def common_days(bt: dict, us: dict) -> list[str]:
    return sorted(set.intersection(*(set(bt.get(t, {})) & set(us[t]) for t in TIMES)))


def out_of_usual(bt: dict, us: dict, day: str, t: str) -> bool:
    return abs(bt[t][day]["move"]) > us[t][day]


def pick_b(bt: dict, us: dict, day: str) -> Trade | None:
    return trade(bt["10:00"][day]) if out_of_usual(bt, us, day, "10:00") else None


def pick_c(bt: dict, us: dict, day: str) -> Trade | None:
    return next((trade(bt[t][day]) for t in TIMES if out_of_usual(bt, us, day, t)), None)


def pick_wait(bt: dict, day: str) -> Trade | None:
    m = bt["10:00"][day]["move"]
    for t in WAIT_TIMES:
        x = bt[t][day]["move"]
        if x * m > 0 and abs(x) < abs(m):
            return trade(bt[t][day])
    return None


# ---------- the readings, as written ----------

def halves(days: list[str], xs: list[Trade]) -> list[float | None]:
    first = set(days[:len(days) // 2])
    return [mean(x[MID] for x in xs if (x["day"] in first) == want) for want in (True, False)]


def judge_main(days: list[str], a: list[Trade], x: list[Trade]) -> dict:
    diff = {k: (mean(r[k] for r in x) - mean(r[k] for r in a)) if x else None for k in COSTS}
    ha, hx = halves(days, a), halves(days, x)
    m3, base = without_best(r[MID] for r in x), mean(r[MID] for r in a)
    r1 = all(d is not None and d >= EDGE for d in diff.values())
    r2 = all(p is not None and q is not None and q > p for p, q in zip(ha, hx))
    r3 = m3 is not None and m3 > base
    return {"diff": diff, "halves_a": ha, "halves_x": hx, "minus3": m3, "a_mean": base,
            "r1": r1, "r2": r2, "r3": r3, "verdict": "有苗头" if r1 and r2 and r3 else "不成立"}


def judge_pull(now: list[Trade], wait: list[Trade]) -> str:
    if not now or not wait:
        return V_UNCLEAR
    mn, mw = mean(r[MID] for r in now), mean(r[MID] for r in wait)
    if mw < mn and len(wait) <= len(now) / 2:
        return V_LATE
    m3 = without_best(r[MID] for r in wait)
    return V_WORTH if mw - mn >= PULL_EDGE and m3 is not None and m3 > mn else V_UNCLEAR


# ---------- the three groupings (described only) ----------

def rsi(closes: list[float], n: int = 5) -> list[float | None]:
    """Wilder's RSI at each close (None until n changes are in)."""
    out: list[float | None] = [None] * len(closes)
    up = dn = 0.0
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        u, w = max(d, 0.0), max(-d, 0.0)
        if i <= n:
            up, dn = up + u / n, dn + w / n
        else:
            up, dn = (up * (n - 1) + u) / n, (dn * (n - 1) + w) / n
        if i >= n:
            out[i] = 50.0 if up == dn == 0 else 100 * up / (up + dn)
    return out


def fetch_vix() -> dict[str, list[float]]:
    """day -> [open, close] of ^VIX. One request."""
    import requests
    ts = lambda d: int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp())
    r = requests.get(VIX_URL.format(a=ts(VIX_FROM), b=ts(VIX_TO)), headers={"User-Agent": "Mozilla/5.0"}, timeout=40)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    return {datetime.fromtimestamp(t, timezone.utc).date().isoformat(): [round(o, 4), round(c, 4)]
            for t, o, c in zip(res["timestamp"], q["open"], q["close"]) if o is not None and c is not None}


def vix_series() -> dict[str, list[float]]:
    if OUT_JSON.exists():
        return json.loads(OUT_JSON.read_text())["vix"]
    try:
        return fetch_vix()
    except Exception as e:  # noqa: BLE001  (any failure -> "取不到" in the report, nothing else is tried)
        print(f"VIX fetch failed: {type(e).__name__}: {e}", file=sys.stderr)
        return {}


def labels(days: list[str], cards: list[dict], vix: dict) -> dict[str, dict[str, str]]:
    """grouping -> day -> label, from what was known by 10:00 that day."""
    at = {c["day"]: i for i, c in enumerate(cards)}
    strength = rsi([c["c"] for c in cards])
    out: dict[str, dict[str, str]] = {"rsi": {}, "nr4": {}, "vix": {}}
    for d in days:
        i = at.get(d)
        if i is None or i < 6:
            continue
        s = strength[i - 1]
        out["rsi"][d] = "高于 50" if s > 50 else ("低于 50" if s < 50 else "正好 50")
        rng = [c["h"] - c["l"] for c in cards[i - 4:i]]
        out["nr4"][d] = "是" if rng[-1] < min(rng[:-1]) else "不是"
        prev = cards[i - 1]["day"]
        if d in vix and prev in vix:
            o, pc = vix[d][0], vix[prev][1]
            out["vix"][d] = "开得低" if o < pc else ("开得高" if o > pc else "一样")
    return out


# ---------- the run ----------

def describe(days: list[str], xs: list[Trade]) -> dict:
    v = [r[MID] for r in xs]
    return {"n": len(xs), "mean": {k: mean(r[k] for r in xs) for k in COSTS}, "sum": {k: sum(r[k] for r in xs) for k in COSTS},
            "median": statistics.median(v) if v else None, "win": sum(r > 0 for r in v) / len(v) if v else None,
            "minus3": without_best(v), "halves": halves(days, xs),
            "best3": [[r["day"], r["t"], r[MID]] for r in sorted(xs, key=lambda r: -r[MID])[:DROP]]}


def pullback(bt: dict, days: list[str]) -> dict:
    far = [d for d in days if abs(bt["10:00"][d]["move"]) >= FAR]
    now = [trade(bt["10:00"][d]) for d in far]
    wait = [w for d in far if (w := pick_wait(bt, d))]
    return {"days": far, "now": describe(far, now), "wait": describe(far, wait), "verdict": judge_pull(now, wait),
            "times": dict(Counter(w["t"] for w in wait)), "_now": now, "_wait": wait}


def run(vix: dict) -> dict:
    cache = json.loads(CACHE.read_text())
    bt = by_time(cache["rows"])
    us = {t: usual(bt[t]) for t in TIMES}
    every = sorted({r["day"] for r in cache["rows"]})
    full = [d for d in every if all(d in bt[t] for t in TIMES)]
    days = common_days(bt, us)
    a = [trade(bt["10:00"][d]) for d in days]
    b = [x for d in days if (x := pick_b(bt, us, d))]
    c = [x for d in days if (x := pick_c(bt, us, d))]
    end = cache["end"]
    out = {"generated": STAMP, "source": CACHE.name, "end": end,
           "days": {"in_file": len(every), "missing_a_time": [d for d in every if d not in full],
                    "short_history": len(full) - len(days), "used": len(days), "first": days[0], "last": days[-1],
                    "half": len(days) // 2, "second_half_from": days[len(days) // 2]},
           "ways": {"A": describe(days, a), "B": describe(days, b), "C": describe(days, c)},
           "judge": {"B": judge_main(days, a, b), "C": judge_main(days, a, c)},
           "c_times": {t: sum(x["t"] == t for x in c) for t in TIMES}}

    three = [d for d in every if all(d in bt[t] for t in ("10:00",) + WAIT_TIMES)]
    pull = pullback(bt, three)
    same = pullback(bt, days)
    lost = [d for d in bt["10:00"] if d not in three and abs(bt["10:00"][d]["move"]) >= FAR]
    out["pull"] = {k: pull[k] for k in ("now", "wait", "verdict", "times")}
    out["pull"]["dropped_no_later_row"] = lost
    out["pull"]["on_main_days"] = {"n_now": same["now"]["n"], "n_wait": same["wait"]["n"], "now": same["now"]["mean"][MID],
                                   "wait": same["wait"]["mean"][MID], "verdict": same["verdict"]}

    cards = json.loads(DAYBOOK.read_text())["cards"]
    ret = {x["day"]: x[MID] for x in a}
    out["groups"] = {}
    for g, lab in labels(days, cards, vix).items():
        out["groups"][g] = {name: {"n": sum(v == name for v in lab.values()),
                                   "mean": mean(ret[d] for d, v in lab.items() if v == name)}
                            for name in sorted(set(lab.values()))}
        out["groups"][g]["没有数据"] = {"n": len(days) - len(lab), "mean": mean(ret[d] for d in days if d not in lab)}
    pairs = lambda xs: [(x["day"], x[MID]) for x in xs]
    out["robust"] = {name: robust.summary(pairs(xs), end=end) for name, xs in (
        ("A 每天 10:00", a), ("B 10:00 走出平常才进", b), ("C 第一次走出平常那一刻", c),
        ("对照：10:00 就进", pull["_now"]), ("对照：等回踩", pull["_wait"]))}
    out["vix"] = vix
    return json.loads(json.dumps(out, ensure_ascii=False))


# ---------- the page ----------

def report(rep: dict) -> str:
    p = lambda x: "—" if x is None else f"{x:+.1%}"
    pt = lambda x: "—" if x is None else f"{x * 100:+.1f} 点"
    ok = lambda b: "过" if b else "**没过**"
    D, W, J, P = rep["days"], rep["ways"], rep["judge"], rep["pull"]
    names = {"r1": "第 1 条（三档成本都高 3 个点）", "r2": "第 2 条（前后两半都高）", "r3": "第 3 条（去掉最好 3 笔还高）"}
    lead = []
    for k, what in (("B", "10:00 走出平常才进"), ("C", "第一次走出平常的那一刻进")):
        bad = [names[r] for r in names if not J[k][r]]
        lead.append(f"- **{k}（{what}）：{J[k]['verdict']}。**" + (f"没过的是{'、'.join(bad)}。" if bad else "三条都过。")
                    + f"每笔平均 {p(W[k]['mean'][MID])}，A 是 {p(W['A']['mean'][MID])}，差 {pt(J[k]['diff'][MID])}。")
    now, wait = P["now"], P["wait"]
    lead.append(f"- **对照组「等回踩」：{P['verdict']}。**10:00 就进 {now['n']} 笔、每笔 {p(now['mean'][MID])}；"
                f"等回踩 {wait['n']} 笔、每笔 {p(wait['mean'][MID])}。")
    out = [f"# near 改成「走得比平常远才进」会不会更好（每日实验 17，{STAMP}）", "",
           "探索档，结果只当线索。只研究：不下单、不改配置、不改交易代码。", "", "## 结论（按事先写死的读法，机械地判）", "", *lead, "",
           "## 做法", "",
           f"- 数据是 `research/{rep['source']}`：真实期权价回放，SPY 当天到期、离现价 0.3% 的那一张，照现行出场算好的每 $1 收益，"
           f"文件里 {D['in_file']} 天。没有取新的期权数据。",
           "- 「平常」= 同一时刻、这一天之前 14 个交易日离开盘涨跌幅（不看方向）的平均；「走出平常」= 当天那一刻走得比它远。",
           "- A 每天 10:00 进；B 只在 10:00 已经走出平常时进；C 在 10:00、10:30、11:00、12:00 里第一次走出平常的那一刻进，一天最多一笔。",
           f"- 三种在同一批 {D['used']} 天上比（{D['first']} 到 {D['last']}）。丢掉 {D['in_file'] - D['used']} 天："
           f"{len(D['missing_a_time'])} 天四个时刻的行不全（{'、'.join(D['missing_a_time'])}），{D['short_history']} 天前面凑不齐 14 天。",
           "- 成本三档：不扣、买卖每边 5%、按实测每边 0.54% 在两档之间直线插值。没写明的都是插值那一档。", "",
           "## A / B / C", "",
           "| | A 每天 10:00 | B 走出平常才进 | C 第一次走出平常 | B 减 A | C 减 A |", "|---|---|---|---|---|---|"]
    row = lambda name, f, b="", c="": out.append(f"| {name} | {f(W['A'])} | {f(W['B'])} | {f(W['C'])} | {b} | {c} |")
    row("笔数", lambda w: w["n"])
    for k in COSTS:
        row(f"每笔平均，{COSTS[k]}", lambda w: p(w["mean"][k]), pt(J["B"]["diff"][k]), pt(J["C"]["diff"][k]))
    for i, nm in enumerate((f"前半（{D['half']} 天）", f"后半（{D['used'] - D['half']} 天，{D['second_half_from']} 起）")):
        g = lambda x: None if J[x]["halves_x"][i] is None else J[x]["halves_x"][i] - J[x]["halves_a"][i]
        row(f"{nm}每笔平均", lambda w: p(w["halves"][i]), pt(g("B")), pt(g("C")))
    row("去掉自己最好 3 笔", lambda w: p(w["minus3"]), f"{pt(J['B']['minus3'] - J['B']['a_mean'])}（对 A 的全部）",
        f"{pt(J['C']['minus3'] - J['C']['a_mean'])}（对 A 的全部）")
    row("中位数", lambda w: p(w["median"]))
    row("赚钱的笔数占比", lambda w: f"{w['win']:.0%}")
    for k in COSTS:
        row(f"合计（每笔押 $1），{COSTS[k]}", lambda w: f"{w['sum'][k]:+.1f}",
            f"{W['B']['sum'][k] - W['A']['sum'][k]:+.1f}", f"{W['C']['sum'][k] - W['A']['sum'][k]:+.1f}")
    out += ["", "| 读法 | B | C |", "|---|---|---|"]
    out += [f"| {names[r]} | {ok(J['B'][r])} | {ok(J['C'][r])} |" for r in names]
    out += [f"| 判定 | **{J['B']['verdict']}** | **{J['C']['verdict']}** |", "",
            "C 进在哪个时刻：" + "、".join(f"{t} {n} 笔" for t, n in rep["c_times"].items())
            + f"；四个时刻都没走出、不做的 {D['used'] - W['C']['n']} 天。10:00 那几笔就是 B 的全部。", "",
            "最好的 3 笔：" + "；".join(f"{k} " + "、".join(f"{d} {t} {p(r)}" for d, t, r in W[k]["best3"]) for k in W) + "。", "",
            "## 对照组：等回踩", "",
            f"只看 10:00 已经离开盘 0.5% 以上的日子。等回踩 = 10:30、不行再看 11:00，第一次比 10:00 退回一些、又还在开盘价同一侧时进。", "",
            "| | 10:00 就进 | 等回踩 |", "|---|---|---|",
            f"| 笔数 | {now['n']} | {wait['n']}（" + "、".join(f"{t} {P['times'].get(t, 0)}" for t in WAIT_TIMES) + "） |"]
    out += [f"| 每笔平均，{COSTS[k]} | {p(now['mean'][k])} | {p(wait['mean'][k])} |" for k in COSTS]
    out += [f"| 去掉自己最好 3 笔 | {p(now['minus3'])} | {p(wait['minus3'])} |",
            f"| 中位数 | {p(now['median'])} | {p(wait['median'])} |",
            f"| 赚钱的笔数占比 | {now['win']:.0%} | {wait['win']:.0%} |",
            f"| 合计（每笔押 $1） | {now['sum'][MID]:+.1f} | {wait['sum'][MID]:+.1f} |", "",
            f"判定：**{P['verdict']}**。平均{'低于' if wait['mean'][MID] < now['mean'][MID] else '不低于'} 10:00 就进"
            f"（差 {pt(wait['mean'][MID] - now['mean'][MID])}）；笔数少了 {1 - wait['n'] / now['n']:.0%}，"
            f"「少一半以上」这一条{'满足' if wait['n'] <= now['n'] / 2 else '不满足'}。", "",
            "## 只报：A 按三样各分一次组（插值成本，不设线）", "", "| 分法 | 组 | 笔数 | A 的每笔平均 |", "|---|---|---|---|"]
    gn = {"rsi": "昨收的 5 日 RSI", "nr4": "前一天是最近 4 天里高低差最小的一天", "vix": "VIX 当天开盘比前一天收盘"}
    for g, cells in rep["groups"].items():
        if g == "vix" and not rep["vix"]:
            out.append(f"| {gn[g]} | 取不到 | — | — |")
            continue
        out += [f"| {gn[g]} | {name} | {x['n']} | {p(x['mean'])} |" for name, x in cells.items() if x["n"]]
    m = P["on_main_days"]
    out += ["", robust.table(rep["robust"], "稳健性检查（插值成本）"),
            "「多付成本后」是在每边 0.54% 上再各多付 5%（粗算，只把最后的收益打折）。平均为负的行不会有「靠少数几笔」这类提醒，不等于没问题。", "",
            "## 不足", "",
            "- 这份数据已经被切过很多刀（11-17 固定 0.5% 的 29 条线、12-05 三种时机都不成立）。就算过线也只是线索，要换一段没用过的日子再看；"
            "没过线也只说明在这一段上看不出来。",
            "- 插值偏乐观：真实成本有「至少一分钱」，期权便宜的时候一分钱就不止 0.54%（12-14 晚实验 10）。所以第 1 条要三档成本都过。",
            "- 比的是每笔平均，不是一共赚多少：B、C 做的笔数少，每笔好一点合计也可能更少；没做的日子没有按 0 算进平均。",
            f"- B、C 样本变小（{W['B']['n']}、{W['C']['n']} 笔，A {W['A']['n']} 笔），收益又靠少数几笔大赚，几个点的差别分不清是真是巧。"
            "B 的每一笔 A 里都有，两者不是两批独立的样本。",
            "- 回放用期权每分钟的收盘价判断卖出，3 倍那一半按 3 倍整成交；12-09 晚实验 5 查过这一条，本页没有重算。",
            "- 只有 2024-02 以后，没有长的下跌市。",
            "- 题目没写清、我自己定的（都在看结果之前定）：",
            f"  - 对照组用哪批日子：题目只写了「10:00 离开盘 0.5% 以上」，所以用文件里 10:00、10:30、11:00 三行都在的全部日子，不要求凑齐 14 天"
            f"（因为缺后面的行丢掉 {len(P['dropped_no_later_row'])} 天）。换成主问那批日子：{m['n_now']} 笔 {p(m['now'])} 对 {m['n_wait']} 笔 {p(m['wait'])}，"
            f"判定{'一样' if m['verdict'] == P['verdict'] else '变成「' + m['verdict'] + '」'}。",
            "  - 「少一半以上」算到正好一半为止；「去掉最好 3 天仍高」照主问第 3 条的口径，等回踩去掉自己最好 3 笔，对 10:00 就进的全部。",
            "  - 「平常」的 14 天按每个时刻各自有行的日子往前数；某个时刻缺行，就多往前数一天。整个文件缺 2024-02-02 一天，没有补。",
            "  - 按日期对半分的是日子，不是笔数，所以 B、C 两半的笔数不一定相等。",
            "  - 5 日 RSI 用 Wilder 的平滑算法，从 2015-12 的日线连着算；「高低差最小」按美元差、要严格最小；日线用 `data/daybook/spy.json`，没有另取。",
            "  - 半天市（13:00 收盘）的日子没有单独拿掉，A、B、C 同样处理。",
            "- VIX " + (f"用 Yahoo `^VIX` 日线（取了一次，{len(rep['vix'])} 天，存在同名 json 里），没有和别的来源核对；也没有核对它的「开盘」是夜盘还是 09:30 的数（两种在 10:00 都已经知道）。"
                       if rep["vix"] else "取不到，那一组没有报。"),
            "", f"重跑：`python3 -m hero.research_near_noise`；核对：加 `--check`；手工小例子：加 `--selftest`。"]
    return "\n".join(out) + "\n"


# ---------- --check and --selftest ----------

def leaves(x, path: str = "") -> dict[str, object]:
    if isinstance(x, dict):
        return {k: v for key, y in x.items() for k, v in leaves(y, f"{path}/{key}").items()} or {path: {}}
    if isinstance(x, list):
        return {k: v for i, y in enumerate(x) for k, v in leaves(y, f"{path}/{i}").items()} or {path: []}
    return {path: x}


def check() -> int:
    saved = json.loads(OUT_JSON.read_text())
    fresh = run(saved["vix"])
    a, b = ({k: v for k, v in leaves(r).items() if not k.startswith("/vix")} for r in (saved, fresh))
    same = lambda x, y: abs(x - y) < 1e-9 if isinstance(x, float) and isinstance(y, float) else x == y
    bad = [k for k in sorted(set(a) | set(b)) if k not in a or k not in b or not same(a[k], b[k])]
    for k in bad[:20]:
        print(f"不一致 {k}：存的 {a.get(k)}，重算 {b.get(k)}")
    page = OUT_MD.read_text() == report(fresh)
    if not page:
        print("报告页和重算出来的不一样")
    print(f"OK：{len(a)} 项全对上，报告页也一致" if not bad and page else f"没对上：{len(bad)} 项")
    return 0 if not bad and page else 1


def selftest() -> int:
    day = lambda i: f"2030-{1 + i // 28:02d}-{1 + i % 28:02d}"
    row = lambda i, t, m, r0=0.0, r5=0.0: {"day": day(i), "t": t, "move": m, "res": {"0/0": r0, "0.05/0.05": r5}}
    # "usual": the 14 days before, signs ignored, not the day itself, not later days, not the 15th day back
    at = {day(i): row(i, "10:00", (0.001 if i % 2 else -0.001)) for i in range(17)}
    at[day(0)]["move"], at[day(15)]["move"], at[day(16)]["move"] = 0.015, 0.5, 0.9
    u = usual(at)
    assert min(u) == day(14) and len(u) == 3
    assert abs(u[day(14)] - (0.015 + 13 * 0.001) / 14) < 1e-12
    assert abs(u[day(15)] - 0.001) < 1e-12
    assert abs(u[day(16)] - (0.5 + 13 * 0.001) / 14) < 1e-12
    # B and C
    def pick(moves):
        bt = {t: {"d": {"day": "d", "t": t, "move": m, "res": {"0/0": 1.0, "0.05/0.05": 0.5}}} for t, m in zip(TIMES, moves)}
        us = {t: {"d": 0.002} for t in TIMES}
        b, c = pick_b(bt, us, "d"), pick_c(bt, us, "d")
        return (b and b["t"], c and c["t"])
    assert pick((-0.003, 0.009, 0.009, 0.009)) == ("10:00", "10:00")
    assert pick((0.002, 0.001, -0.004, 0.009)) == (None, "11:00")         # exactly "usual" is not out of it
    assert pick((0.001, 0.001, 0.001, 0.0021)) == (None, "12:00")
    assert pick((0.001, 0.002, -0.002, 0.0)) == (None, None)
    assert abs(trade(row(0, "10:00", 0, 1.0, 0.5))[MID] - 0.946) < 1e-12  # 1 - 0.5 * 0.108
    gap = {t: {"d": row(0, t, 0.0), "e": row(0, t, 0.0)} for t in TIMES}
    del gap["11:00"]["e"]
    assert common_days(gap, {t: {"d": 1, "e": 1} for t in TIMES}) == ["d"]
    assert common_days(gap, {t: ({"e": 1} if t == "12:00" else {"d": 1}) for t in TIMES}) == []
    # the pullback
    def wait(m10, m1030, m11):
        x = pick_wait({t: {"d": {"day": "d", "t": t, "move": m, "res": {"0/0": 0.0, "0.05/0.05": 0.0}}}
                       for t, m in (("10:00", m10), ("10:30", m1030), ("11:00", m11))}, "d")
        return x and x["t"]
    assert wait(0.006, 0.004, 0.003) == "10:30" and wait(-0.006, -0.007, -0.005) == "11:00"
    assert wait(0.006, -0.001, 0.002) == "11:00" and wait(0.006, 0.006, 0.0) is None and wait(0.006, 0.008, -0.002) is None
    # reading 1-3: ten days, A flat at 0
    ds = [day(i) for i in range(10)]
    tr = lambda vals, **k: [{"day": d, "t": "10:00", MID: v, FREE: k.get("free", v), COST: k.get("cost", v)}
                            for d, v in zip(ds, vals) if v is not None]
    a = tr([0.0] * 10)
    key = lambda x: tuple(judge_main(ds, a, x)[k] for k in ("r1", "r2", "r3", "verdict"))
    assert key(tr([0.04] * 10)) == (True, True, True, "有苗头")
    assert key(tr([0.02] * 10)) == (False, True, True, "不成立")                       # 1: under 3 points
    assert key(tr([0.04] * 10, cost=0.01)) == (False, True, True, "不成立")            # 1: one cost level fails
    assert key(tr([0.04] * 10, free=0.01)) == (False, True, True, "不成立")
    assert key(tr([0.2] * 5 + [-0.01] * 5)) == (True, False, True, "不成立")           # 2: the second half is worse
    assert key(tr([0.2] * 5 + [None] * 5)) == (True, False, True, "不成立")            # 2: nothing traded in the second half
    assert key(tr([3, -0.1, -0.1, -0.1, -0.1, 3, 3, -0.1, -0.1, -0.1])) == (True, True, False, "不成立")  # 3: three wins
    assert halves(ds[:5], tr([1, 1, 4, 4, 4])[:5]) == [1, 4]                            # odd count: the first half is the short one
    # the control's three outcomes
    assert judge_pull(tr([0.1] * 10), tr([0.05] * 5)) == V_LATE
    assert judge_pull(tr([0.1] * 10), tr([0.05] * 6)) == V_UNCLEAR                      # worse, but not half the trades
    assert judge_pull(tr([0.1] * 10), tr([0.2] * 5)) == V_WORTH
    assert judge_pull(tr([0.1] * 10), tr([0.13] * 5)) == V_UNCLEAR                      # better by under 5 points
    assert judge_pull(tr([0.1] * 10), tr([3, 3, 3, 0, 0, 0])) == V_UNCLEAR              # better only through three days
    # groupings
    assert rsi([1, 2, 3, 4, 5, 6])[-1] == 100 and rsi([6, 5, 4, 3, 2, 1])[-1] == 0 and rsi([1, 2, 3])[-1] is None
    cs = [{"day": day(i), "c": 100 + i, "h": 10 + (0.5 if i == 7 else 1), "l": 10} for i in range(10)]
    lab = labels([day(8), day(9)], cs, {day(7): [15, 20], day(8): [19, 18], day(9): [18.5, 1]})
    assert lab == {"rsi": {day(8): "高于 50", day(9): "高于 50"}, "nr4": {day(8): "是", day(9): "不是"},
                   "vix": {day(8): "开得低", day(9): "开得高"}}
    print("selftest OK")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    if "--check" in sys.argv:
        return check()
    rep = run(vix_series())
    OUT_JSON.write_text(json.dumps(rep, ensure_ascii=False) + "\n")
    OUT_MD.write_text(report(rep))
    print(OUT_MD.read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
