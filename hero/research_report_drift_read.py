"""Daily experiment 25 (12-28, item 40 of notes/experiments.md; its lines were pushed on 12-27 at 22:15 ET, before the
prices were fetched): after a big earnings gap that holds, is the stock itself worth buying for three sessions? And a
second question written the same evening: did the 98 studied names flatter the history `pead-500` still trades on?

The event: an earnings release whose reaction session opens 5%+ above the close before it and closes at or above its
open ("held"), in a name that traded $20M+ a day over the ten sessions before. Buy at the next open, sell at the third
close after (the `d3` column of hero.research_report_drift, which fetched the prices and printed counts only).

The lines, on every event of 2022-01 .. 2026-09 (a round trip costs 0.3 points):
  1  the mean of what it made over SPY, after the cost, is > 0 with t >= 2, days taken together
  2  the same against IWM: mean > 0
  3  both halves (reaction day to 2024-04-30, from 2024-05-01) > 0
  4  still > 0 without the best 1%
  all four -> a stock ledger in the s500 account from the January season (each name 2% of equity at most, ten at once);
  1 but not all of 2-4 -> a paper ledger only; 1 fails -> nothing.

Fixed before computing (the record row of 12-28, 21:30, and the brief of this run):
  made     `d3` less SPY's `d3` from the same reaction day, less 0.003, once. Every event weighs the same. A missing
           `d3` is left out and counted.
  t        two standard errors and the smaller t. With u_t = the sum over day t of (made - the overall mean):
           by day        sqrt(sum u_t^2) / n
           neighbours    sqrt(sum u_t^2 + 2 sum_{l=1..3} (1 - l/4) sum_t u_t u_{t+l}) / n, t running over SPY's sessions
           (a session without a release is 0) -- three-session holdings overlap.
  2, 3, 4  after the cost; 3 looks at the mean only; 4 drops the ceil(1%) largest "made over SPY".
  odd      a gap over 200% or a three-session move over 100% is listed to be looked at, never dropped.

The second question (21:31, written after the four lines were known in total, before any split): reaction days
2024-02-01 .. 2026-09-30, a gap of 10%+ that held, $20M+, split into the 98 names of
research/2026-10-02-earnings-reactions.json and the rest; `d3` less SPY's, no cost. The rest's mean <= 0.5 points or
its t < 1 -> the 34 option trades look like the list's doing and `pead-500` goes to paper only; otherwise nothing moves.

Described only, below the verdicts on the page: other costs; without "held", not held, gaps down; dollar-volume bands;
one, two and five sessions and the night before the buy; each year, each month, gap bands; against the same day's other
reporters; the two groups of the second question in the earlier window, at 5%+, and the stock's own move; hero.robust's
checks; where the one season looked at on 12-27 ranks among the years.

Offline: reads two files in the repository, places no order, changes no config.

Run: python3 -m hero.research_report_drift_read             write research/2026-12-28-report-drift.{json,md}
     python3 -m hero.research_report_drift_read --check     recompute and compare with the two files, write nothing
     python3 -m hero.research_report_drift_read --selftest  made-up data
"""

from __future__ import annotations

import gzip
import json
import math
import statistics
import sys
from pathlib import Path

from hero import robust

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "research"
DATA = RES / "2026-12-28-report-drift-data.json.gz"
STUDIED = RES / "2026-10-02-earnings-reactions.json"
PAGE = RES / "2026-12-28-report-drift"
EXPECT = {"liquid": 23936, "events": 1942, "days": 561}      # counted the night the prices were fetched
ADV, GAP, COST, COST2 = 20e6, 0.05, 0.003, 0.006
T_MIN, LAGS, DROP = 2.0, 3, 100                              # line 1; neighbouring sessions; the best 1 in 100, rounded up
HALF = "2024-05-01"                                          # the second half starts on this reaction day
SIDE_GAP, SIDE_FROM, SIDE_TO, SIDE_MEAN, SIDE_T = 0.10, "2024-02-01", "2026-09-30", 0.005, 1.0
EARLY = ("2022-01-01", "2024-01-31")
UP3, PEERS, THIN = 0.03, 3, 60
ODD_GAP, ODD_MOVE = 2.0, 1.0
BANDS = [("$2M 以下", 0, 2e6), ("$2M–$5M", 2e6, 5e6), ("$5M–$20M", 5e6, 20e6), ("$20M–$100M", 20e6, 100e6),
         ("$100M–$500M", 100e6, 500e6), ("$500M 以上", 500e6, math.inf)]
GAPS = [("高开 5%–10%", 0.05, 0.10), ("高开 10%–20%", 0.10, 0.20), ("高开 20% 以上", 0.20, math.inf)]
# what item 40 quotes from the look of 12-27 (2,473 reports since 10-19, Yahoo daily bars, one season); not in this data
SEASON = {"n": 224, "spy": 0.023, "iwm": 0.021, "peers": 0.014, "t": [4.4, 3.9, 3.1], "source": "notes/experiments.md 待做 40"}
LIVE = "四条都过：一月财报季起（1-14 前上线）多账本账户开正股账本，每只最多净值 2%、同时最多 10 只"
PAPER = "① 过、别的有一条没过：只开演算账本"
NO = "① 没过：不做"
STOP = "「其余」没过线：那 34 笔的好成绩更像是名单带来的，`pead-500` 真单转只演算（`pead-plan-1000`、`pead-wide-plan-500` 接着记）"
STAY = "「其余」过线：`pead-500` 不动"


# ---- the data ----
def load() -> tuple[list[dict], dict[str, dict[str, dict]]]:
    doc = json.loads(gzip.decompress(DATA.read_bytes()))
    rows = [dict(zip(doc["cols"], r)) for r in doc["rows"]]
    market = {m: {d: dict(zip(doc["market_cols"], v)) for d, v in days.items()} for m, days in doc["market"].items()}
    return rows, market


def held(r: dict) -> bool:
    """`held` is a number -- the reaction session's close over its open, less 1 -- not a flag: 0 or more is held."""
    return r["held"] >= 0


def liquid(r: dict) -> bool:
    return r["adv"] >= ADV


def event(r: dict, gap: float = GAP) -> bool:
    return liquid(r) and r["gap"] >= gap and held(r)


def made(rows: list[dict], index: dict[str, dict], span: str = "d3", cost: float = COST) -> list[tuple[str, float]]:
    """(reaction day, the stock's span less the index's span from the same reaction day, less the cost once)."""
    return [(r["day"], r[span] - index[r["day"]][span] - cost) for r in rows
            if r.get(span) is not None and (index.get(r["day"]) or {}).get(span) is not None]


def halves(xs: list[tuple[str, float]]) -> tuple[list, list]:
    return [x for x in xs if x[0] < HALF], [x for x in xs if x[0] >= HALF]


# ---- the arithmetic ----
def errors(xs: list[tuple[str, float]], sessions: list[str]) -> tuple[float, float | None]:
    """The two standard errors of the mean of xs: clustered by day, and with the three neighbouring sessions' weights
    1 - l/4 on top. `sessions` is the calendar the neighbours are counted on; a session without a value is 0."""
    n = len(xs)
    mean = math.fsum(x for _, x in xs) / n
    at = {d: k for k, d in enumerate(sessions)}
    u = [0.0] * len(sessions)
    for d, x in xs:
        u[at[d]] += x - mean
    own = math.fsum(a * a for a in u)
    wide = own + 2 * math.fsum((1 - lag / (LAGS + 1)) * math.fsum(u[k] * u[k + lag] for k in range(len(u) - lag)) for lag in range(1, LAGS + 1))
    return math.sqrt(own) / n, math.sqrt(wide) / n if wide > 0 else None


def cell(xs: list[tuple[str, float]], sessions: list[str]) -> dict:
    """Count, mean, both standard errors and t's, the smaller t (the more negative one under a negative mean), median
    and the share above 0. Unrounded: the verdicts read these; tidy() rounds for the files."""
    if not xs:
        return {"n": 0, "days": 0, "mean": None, "se_day": None, "se_lag": None, "t_day": None, "t_lag": None, "t": None, "median": None, "win": None}
    v = [x for _, x in xs]
    mean = math.fsum(v) / len(v)
    se = errors(xs, sessions)
    ts = [mean / s if s else None for s in se]
    got = [t for t in ts if t is not None]
    return {"n": len(v), "days": len({d for d, _ in xs}), "mean": mean, "se_day": se[0], "se_lag": se[1], "t_day": ts[0], "t_lag": ts[1],
            "t": min(got) if got else None, "median": statistics.median(v), "win": sum(x > 0 for x in v) / len(v)}


def without_best(xs: list[tuple[str, float]]) -> dict:
    """The mean without the largest ceil(1%) values."""
    k = (len(xs) + DROP - 1) // DROP
    v = sorted(x for _, x in xs)[:len(xs) - k]
    return {"dropped": k, "n": len(v), "mean": math.fsum(v) / len(v) if v else None}


def tidy(x):
    """Rounded for the files: returns to six places, t's to three, shares to four."""
    if isinstance(x, dict):
        return {k: (round(v, 3) if k in ("t", "t_day", "t_lag") else round(v, 4) if k in ("win", "own_up3") else round(v, 6)) if isinstance(v, float) else tidy(v)
                for k, v in x.items()}
    return [tidy(v) for v in x] if isinstance(x, list) else x


# ---- the verdicts ----
def above(x) -> bool:
    return x is not None and x > 0


def verdict(one: dict, two: dict, first: dict, second: dict, trim: dict) -> dict:
    p1 = above(one["mean"]) and one["t"] is not None and one["t"] >= T_MIN
    p2, p3, p4 = above(two["mean"]), above(first["mean"]) and above(second["mean"]), above(trim["mean"])
    code = "live" if p1 and p2 and p3 and p4 else "paper" if p1 else "no"
    return {"one": p1, "two": p2, "three": p3, "four": p4, "code": code, "to": {"live": LIVE, "paper": PAPER, "no": NO}[code]}


def side_verdict(rest: dict) -> dict:
    """The rest's mean over SPY must beat 0.5 points with a t of 1 or more, else the 98-name history is the list's.
    The record says "clustered by day"; the smaller of the two t's is read, which can only stop more often."""
    mean_ok = rest["mean"] is not None and rest["mean"] > SIDE_MEAN
    t_ok = rest["t"] is not None and rest["t"] >= SIDE_T
    day_only = mean_ok and rest["t_day"] is not None and rest["t_day"] >= SIDE_T
    code = "stay" if mean_ok and t_ok else "stop"
    return {"mean_ok": mean_ok, "t_ok": t_ok, "code": code, "to": STAY if code == "stay" else STOP, "same_by_day_t_alone": day_only == (code == "stay")}


# ---- described only ----
def side(rows: list[dict], spy: dict, sessions: list[str], names: set[str], lo: str, hi: str, gap: float) -> dict:
    """The gap-and-held events of lo..hi split into the studied names and the rest: the stock over SPY (no cost), and the
    stock's own three sessions."""
    ev = [r for r in rows if event(r, gap) and lo <= r["day"] <= hi]
    out = {}
    for key, part in (("in", [r for r in ev if r["sym"] in names]), ("out", [r for r in ev if r["sym"] not in names])):
        own = [r["d3"] for r in part if r["d3"] is not None]
        out[key] = {**cell(made(part, spy, cost=0.0), sessions), "names": len({r["sym"] for r in part}),
                    "own_mean": math.fsum(own) / len(own) if own else None, "own_up3": sum(x > UP3 for x in own) / len(own) if own else None}
    return out


def against_peers(rows: list[dict]) -> list[tuple[str, float]]:
    """Each event's `d3` less the mean `d3` of the same reaction day's other liquid reporters that did not gap up 5%;
    only on days with at least three of those. No cost."""
    others: dict[str, list[float]] = {}
    for r in rows:
        if liquid(r) and r["gap"] < GAP and r["d3"] is not None:
            others.setdefault(r["day"], []).append(r["d3"])
    return [(r["day"], r["d3"] - math.fsum(others[r["day"]]) / len(others[r["day"]])) for r in rows
            if event(r) and r["d3"] is not None and len(others.get(r["day"], [])) >= PEERS]


def grouped(xs: list[tuple[str, float]], sessions: list[str], key, thin: int = 0) -> dict:
    """A cell per key(day); groups under `thin` values are merged into one last row."""
    parts: dict[str, list] = {}
    for d, x in xs:
        parts.setdefault(key(d), []).append((d, x))
    out = {k: cell(v, sessions) for k, v in sorted(parts.items()) if len(v) >= thin}
    small = sorted(k for k, v in parts.items() if len(v) < thin)
    if small:
        out[f"其余 {len(small)} 个月合并（每个不到 {thin} 次）"] = cell([x for k in small for x in parts[k]], sessions)
    return out


def season_rank(years: dict[str, dict], months: dict[str, dict]) -> dict:
    """Where the one season's +2.3 points (no cost, over SPY) would stand among the years' means, and how many single
    months with at least THIN events did as well."""
    means = {y: c["mean"] for y, c in years.items() if c["mean"] is not None}
    best = max(means, key=means.get)
    full = {m: c["mean"] for m, c in months.items() if c["n"] >= THIN and len(m) == 7}
    top = max(full, key=full.get) if full else None
    return {"rank": 1 + sum(m > SEASON["spy"] for m in means.values()), "of": len(means) + 1, "best_year": best, "best": means[best],
            "months": len(full), "months_as_good": sum(m >= SEASON["spy"] for m in full.values()), "best_month": top, "best_month_mean": full.get(top)}


def run() -> dict:
    rows, market = load()
    spy, iwm = market["SPY"], market["IWM"]
    sessions = sorted(spy)
    names = {e["symbol"] for e in json.loads(STUDIED.read_text(encoding="utf-8"))["events"]}
    liq = [r for r in rows if liquid(r)]
    ev = [r for r in rows if event(r)]
    counts = {"liquid": len(liq), "events": len(ev), "days": len({r["day"] for r in ev})}
    if counts != EXPECT:
        raise SystemExit(f"笔数对不上，停：数到 {counts}，取数那晚是 {EXPECT}")
    xs = made(ev, spy)
    c = lambda part, index=spy, span="d3", cost=COST: cell(made(part, index, span, cost), sessions)      # noqa: E731
    one, two = cell(xs, sessions), c(ev, iwm)
    first, second = (cell(h, sessions) for h in halves(xs))
    trim = without_best(xs)
    sd = side(rows, spy, sessions, names, SIDE_FROM, SIDE_TO, SIDE_GAP)

    gapped = [r for r in rows if r["gap"] >= GAP and held(r)]                    # any dollar volume
    down = [r for r in liq if r["gap"] <= -GAP]
    free = made(ev, spy, cost=0.0)
    years_free = grouped(free, sessions, lambda d: d[:4])
    rb = robust.summary(xs, end=SIDE_TO, extra_cost=COST / 2)
    desc = {
        "cost": {"不扣成本": cell(free, sessions), "成本 0.3 个点（线里用的）": one, "成本 0.6 个点": c(ev, cost=COST2)},
        "held": {"不要「守住」那一条（高开 5% 以上的全部）": c([r for r in liq if r["gap"] >= GAP]),
                 "没守住的（收盘低于开盘）": c([r for r in liq if r["gap"] >= GAP and not held(r)]),
                 "低开 5% 以上的（不扣成本）": c(down, cost=0.0),
                 "其中收盘低于开盘的（不扣成本）": c([r for r in down if not held(r)], cost=0.0)},
        "adv": {name: c([r for r in gapped if lo <= r["adv"] < hi]) for name, lo, hi in BANDS},
        "hold": {"拿 1 天": c(ev, span="d1"), "拿 2 天": c(ev, span="d2"), "拿 3 天（线里用的）": one, "拿 5 天": c(ev, span="d5"),
                 "反应日收盘到第二天开盘那一夜（不扣成本）": c(ev, span="night", cost=0.0)},
        "years": grouped(xs, sessions, lambda d: d[:4]),
        "months": grouped(xs, sessions, lambda d: d[:7], THIN),
        "month_of_year": {f"{int(k)} 月": v for k, v in grouped(xs, sessions, lambda d: d[5:7]).items()},
        "gap": {name: c([r for r in ev if lo <= r["gap"] < hi]) for name, lo, hi in GAPS},
        "peers": cell(against_peers(rows), sessions),
        "side_early": side(rows, spy, sessions, names, *EARLY, SIDE_GAP),
        "side_gap5": side(rows, spy, sessions, names, SIDE_FROM, SIDE_TO, GAP),
        "robust": {"drop3": rb["trim"], "recent": None if not rb["recent"] else {"mean": rb["recent"][0], "n": rb["recent"][1]},
                   "costly": rb["costly"], "flags": rb["flags"]},
        "season": {**SEASON, "years_no_cost": years_free, "years_no_cost_any_volume": grouped(made(gapped, spy, cost=0.0), sessions, lambda d: d[:4]),
                   **season_rank(years_free, grouped(free, sessions, lambda d: d[:7], THIN))},
    }
    odd = [{"sym": r["sym"], "day": r["day"], "gap": r["gap"], "d3": r["d3"], "adv": r["adv"], "in_event": event(r)}
           for r in liq if r["gap"] > ODD_GAP or (r["d3"] is not None and abs(r["d3"]) > ODD_MOVE)]
    return tidy({
        "data": {"rows": len(rows), **counts, "no_d3": len(ev) - len(xs), "from": min(r["day"] for r in rows), "to": max(r["day"] for r in rows),
                 "sessions": [sessions[0], sessions[-1]], "studied_names": len(names)},
        "lines": {"one": one, "two": two, "three": {"first": first, "second": second}, "four": trim},
        "verdict": verdict(one, two, first, second, trim),
        "side": {"from": SIDE_FROM, "to": SIDE_TO, "gap": SIDE_GAP, **sd, "verdict": side_verdict(sd["out"])},
        "odd": odd,
        "described": desc,
    })


# ---- the page ----
def neg(s: str) -> str:
    return s.replace("-", "−")


def pts(x, d: int = 2) -> str:
    """A return as signed points: 0.0042 -> +0.42."""
    return "—" if x is None else neg(f"{x * 100:+.{d}f}")


def num(x, d: int = 2) -> str:
    return "—" if x is None else neg(f"{x:.{d}f}")


def share(x) -> str:
    return "—" if x is None else f"{x:.0%}"


def more(x, d: int = 2) -> str:
    """In words: 0.0042 -> 多 0.42 个点."""
    return "—" if x is None else f"{'多' if x >= 0 else '少'} {abs(x) * 100:.{d}f} 个点"


def yes(x: bool) -> str:
    return "过" if x else "没过"


def rows_of(table: dict[str, dict]) -> list[str]:
    return [f"| {name} | {c['n']:,} | {c['days']:,} | {pts(c['mean'])} | {pts(c['median'])} | {share(c['win'])} | {num(c['t'])} |" for name, c in table.items()]


HEAD = ["| 切法 | 次数 | 天数 | 平均比 SPY 多（个点） | 中位数（个点） | 多赚 > 0 的比例 | t（两种里小的） |", "|---|---|---|---|---|---|---|"]


def side_rows(sd: dict, label: str) -> list[str]:
    return [f"| {label} · {name} | {c['n']:,} | {c['names']:,} | {c['days']:,} | {pts(c['mean'])} | {pts(c['median'])} | {share(c['win'])} | {num(c['t_day'])} | {num(c['t_lag'])} "
            f"| {pts(c['own_mean'])} | {share(c['own_up3'])} |" for name, c in (("那 98 只", sd["in"]), ("其余", sd["out"]))]


SIDE_HEAD = ["| 组 | 次数 | 公司数 | 天数 | 正股三天比 SPY 多（个点，不扣成本） | 中位数 | 多赚 > 0 的比例 | t（按天） | t（加相邻三天） | 正股自己三天平均涨（个点） | 涨超过 3% 的比例 |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]


def headline(d: dict) -> list[str]:
    """The first paragraphs: the two verdicts and where each goes, in plain words."""
    v, ln, dt = d["verdict"], d["lines"], d["data"]
    one, sd, sv = ln["one"], d["side"], d["side"]["verdict"]
    free = d["described"]["cost"]["不扣成本"]
    what = {"live": "四条线都过。按事先写的去向，一月财报季起（1-14 前上线）在多账本账户开正股账本，每只最多净值 2%、同时最多 10 只",
            "paper": "第一条线过了，后面的线有没过的。按事先写的去向，只开一本只记账、不下单的演算账本",
            "no": "第一条线没过。按事先写的去向，不做：不开正股账本，也不开演算账本"}[v["code"]]
    why = ("平均是正的，而且和 0 分得开" if v["one"] else "平均是负的" if not above(one["mean"]) else "平均是正的，可是小到和 0 分不开")
    a = (f"**结论：{what}。**查的是这样一种做法：公司发财报，股票在反应日（财报出来后第一个交易日）开盘比前一天收盘高 5% 以上、收盘又不低于开盘价（下面叫「守住」），"
         f"第二天开盘买进正股，第三个交易日收盘卖出。{dt['from'][:7]} 到 {dt['to'][:7]}、财报前十天日均成交额 2,000 万美元以上的公司里，这样的有 {one['n']:,} 次，分在 {one['days']:,} 个交易日。"
         f"不算成本，平均每次比同样三天拿着 SPY {more(free['mean'])}；扣掉一买一卖合计 0.3 个点的成本，{more(one['mean'])}，{share(one['win'])} 的次数是多赚的。"
         f"「t」是这个平均数除以它自己的误差——同一天好几家一起发财报、涨跌连在一起，所以按天并起来算——事先写的线是 t 至少 2，不到 2 就当它和 0 分不开；这里 t 是 {num(one['t'])}：{why}。"
         + (f"后面三条线（比小盘基金 IWM {more(ln['two']['mean'])}；前后两半 {pts(ln['three']['first']['mean'])} / {pts(ln['three']['second']['mean'])} 个点；去掉最好的 1% {pts(ln['four']['mean'])} 个点）"
            + {0: "也都没过。", 3: "都过了。"}.get(sum(v[k] for k in ("two", "three", "four")), f"过了 {sum(v[k] for k in ('two', 'three', 'four'))} 条。")))
    rest, own = sd["out"], sd["in"]
    b = (f"**补一问的结论：{'`pead-500` 不动，照旧下真单' if sv['code'] == 'stay' else '`pead-500` 的真单转成只记账不下单（`pead-plan-1000`、`pead-wide-plan-500` 接着记）'}。**"
         f"问的是：还在下真单的 `pead-500`（财报高开 10% 以上又守住，第二天买看涨期权）靠的是 {dt['studied_names']} 只股票上 34 笔期权的历史，那 {dt['studied_names']} 只是 2026 年 10 月回头挑的，会不会是名单把成绩抬高了。"
         f"同一段日子（反应日 {sd['from']} 到 {sd['to']}）、同样高开 10% 以上又守住、成交额够的，那 {dt['studied_names']} 只有 {own['n']:,} 次，正股三天比 SPY {more(own['mean'])}（t {num(own['t'])}）；"
         f"不在名单里的有 {rest['n']:,} 次，{more(rest['mean'])}，t {num(rest['t'])}。事先写的线是名单以外的这一组平均要超过 0.5 个点、t 至少 1，才算这条规则不是靠名单："
         + ("两样都够。" if sv["code"] == "stay" else "平均不够，t 也不够。" if not sv["mean_ok"] and not sv["t_ok"] else "平均不够。" if not sv["mean_ok"] else "平均够了，t 不够。"))
    return [a, "", b]


def page(d: dict) -> str:
    v, ln, dt, ds, sd = d["verdict"], d["lines"], d["data"], d["described"], d["side"]
    one, two, h1, h2, trim = ln["one"], ln["two"], ln["three"]["first"], ln["three"]["second"], ln["four"]
    sv, rb, ss = sd["verdict"], ds["robust"], ds["season"]
    out = ["# 财报大涨之后，直接买正股拿三天，赚不赚（12-28 晚，每日实验 25）", "", *headline(d), "",
           "事先写的线和口径在 `notes/experiments.md` 待做 40 和记录表 12-28 晚那一行，线是取价之前写的，照做没有改。只研究：不下单，不改配置。", "",
           "## 四条线", "",
           "每次的多赚 = 正股从第二天开盘到第三个交易日收盘的涨跌，减同一个反应日起算的大盘基金同样三天的涨跌，再减 0.3 个点成本。每一次一样重。", "",
           "| 线 | 量的是什么 | 次数 | 平均（个点） | t | 过没过 |", "|---|---|---|---|---|---|",
           f"| ① | 比 SPY 多的平均 > 0，而且 t ≥ 2 | {one['n']:,}（{one['days']:,} 天） | {pts(one['mean'])} | 按天 {num(one['t_day'])}、加相邻三天 {num(one['t_lag'])}，取小的 {num(one['t'])} | {yes(v['one'])} |",
           f"| ② | 比小盘基金 IWM 多的平均 > 0 | {two['n']:,} | {pts(two['mean'])} | {num(two['t'])}（不在线里） | {yes(v['two'])} |",
           f"| ③ | 前后两半都 > 0：反应日到 2024-04-30 / 2024-05-01 起 | {h1['n']:,} / {h2['n']:,} | {pts(h1['mean'])} / {pts(h2['mean'])} | {num(h1['t'])} / {num(h2['t'])}（不在线里） | {yes(v['three'])} |",
           f"| ④ | 去掉多赚最大的 1%（{trim['dropped']} 次）还 > 0 | {trim['n']:,} | {pts(trim['mean'])} | — | {yes(v['four'])} |", "",
           f"去向：{v['to']}。", "",
           f"怎么读：t 算了两种，取小的。「按天」是把同一天的几家并成一个数再算误差（误差 {num(one['se_day'] * 100, 3)} 个点）；「加相邻三天」是再把相邻三个交易日之间的牵连算进去（拿三天，前后几天买的窗口叠在一起；误差 {num(one['se_lag'] * 100, 3)} 个点）。"
           f"`d3` 缺的 {dt['no_d3']} 次。事先的预期（记录表 12-28 晚那一行）是「多半过不了 ①」：公开数据里去掉最小两成公司以后，2022–2025 年这种漂移一年只剩 +0.9%。", "",
           "## 补一问：那 98 只名单是不是把成绩抬高了", "",
           f"反应日 {sd['from']} 到 {sd['to']}，高开 10% 以上又守住，成交额 $20M 以上；正股第二天开盘买、第三个交易日收盘卖，减 SPY，不扣成本。「那 98 只」= `research/2026-10-02-earnings-reactions.json` 里出现过的全部代码。", "",
           *SIDE_HEAD, *side_rows(sd, "线里的"), "",
           f"线：「其余」平均 > 0.5 个点（{yes(sv['mean_ok'])}）而且 t ≥ 1（{yes(sv['t_ok'])}）。去向：{sv['to']}。"
           + ("" if sv["same_by_day_t_alone"] else "**注意：只用按天的那个 t，判定会反过来。**"), ""]
    out += ["## 只描述，不当线", "",
            "下面每一格都是事后切的，只用来看上面的结论靠不靠得住，不拿来当规则。没特别写的都是：成交额 $20M 以上、高开 5% 以上又守住、拿三天、减 SPY、扣 0.3 个点。t 都是两种里小的那个（拿 5 天的窗口叠得更长，这里也照相邻三天算，牵连算少了）。", "",
            "### a. 成本", "", *HEAD, *rows_of(ds["cost"]), "",
            "### b. 「守住」这一条有没有用；低开的", "", *HEAD, *rows_of(ds["held"]), "",
            "### c. 成交额分档", "", "反应日前 10 天的日均成交额。前三档不在线里（线只算 $20M 以上）。", "", *HEAD, *rows_of(ds["adv"]), "",
            "### d. 拿几天", "", *HEAD, *rows_of(ds["hold"]), "",
            "### e. 每年、每个月", "", "按反应日分。2026 年只到 9 月。", "", *HEAD, *rows_of(ds["years"]), "",
            f"按年月分，不到 {THIN} 次的月份合并成最后一行：", "", *HEAD, *rows_of(ds["months"]), "",
            "按一年里的第几个月分（各年合在一起）：", "", *HEAD, *rows_of(ds["month_of_year"]), "",
            "### f. 高开多少", "", *HEAD, *rows_of(ds["gap"]), "",
            "### g. 比同一天别的财报股", "",
            f"同一个反应日、成交额够、没有高开 5% 的其他财报股，那天至少 {PEERS} 只才算；每次的多赚 = 这只的三天减那几只三天的平均，不扣成本。", "",
            HEAD[0].replace("平均比 SPY 多", "平均比同一天别的多"), HEAD[1], *rows_of({"高开 5% 以上又守住": ds["peers"]}), "",
            "### h. 补一问的两组，换个范围再看", "", *SIDE_HEAD, *side_rows(ds["side_early"], f"{EARLY[0]} 到 {EARLY[1]}，高开 10% 以上"),
            *side_rows(ds["side_gap5"], f"{SIDE_FROM} 到 {SIDE_TO}，高开 5% 以上"), "",
            "### i. 起因那一个财报季排在哪", "",
            f"待做 40 的起因是 12-27 晚看的 10-19 以来那一个财报季（雅虎日线，我们记过的 2,473 份财报）：高开 5% 以上又守住的 {ss['n']} 次，不扣成本比 SPY 多 {ss['spy'] * 100:.1f} 个点（t {ss['t'][0]}）。"
            f"那 {ss['n']} 次不在这份数据里，数是照抄的（出处：`{ss['source']}`）。同样不扣成本，这份数据里每一年是："
            + "、".join(f"{y} 年 {pts(c['mean'])}（{c['n']:,} 次）" for y, c in ss["years_no_cost"].items())
            + f"。那一季的 +{ss['spy'] * 100:.1f} 个点" + ("比这几年里每一年都高" if ss["rank"] == 1 else f"放进来排第 {ss['rank']}（共 {ss['of']} 个）")
            + f"（最高的是 {ss['best_year']} 年 {pts(ss['best'])}）。一个财报季比一整年短，单看月份起伏就大：满 {THIN} 次的 {ss['months']} 个月里，不扣成本到过 +{ss['spy'] * 100:.1f} 个点的有 {ss['months_as_good']} 个"
            + (f"（最高的是 {ss['best_month']} {pts(ss['best_month_mean'])}）" if ss["best_month"] else "") + "。那一季没有成交额的门；这份数据去掉成交额的门，每一年是："
            + "、".join(f"{y} 年 {pts(c['mean'])}（{c['n']:,} 次）" for y, c in ss["years_no_cost_any_volume"].items()) + "。", "",
            "### j. `hero/robust.py` 的几样检查", "",
            f"扣 0.3 个点以后的那一列（{one['n']:,} 次）：去掉最好 3 笔 {pts(rb['drop3'])}，中位数 {pts(one['median'])}，"
            + (f"最近 3 个月（到 {SIDE_TO}）{pts(rb['recent']['mean'])}（{rb['recent']['n']} 次），" if rb["recent"] else "最近 3 个月没有，")
            + f"买卖再各多 0.15 个点 {pts(rb['costly'])}。提醒：{'；'.join(rb['flags']) or '没有'}（它的提醒是按期权的大小定的门槛，正股这么小的数多半碰不到，所以上面把各年份、成本另列了）。", "",
            "### k. 价格看着不对的", "",
            f"成交额够的 {dt['liquid']:,} 次里，高开超过 200% 或三天涨跌超过 100% 的有 {len(d['odd'])} 次"
            + ("。" if not d["odd"] else "：" + "、".join(f"{o['sym']} {o['day']}（高开 {pts(o['gap'], 1)}%、三天 {pts(o['d3'], 1)}%{'，在线里' if o['in_event'] else '，不在线里'}）" for o in d["odd"]) + "。主结果没有剔。"), ""]
    out += ["## 读法里没写清、照不利的那边定的", "",
            "- 补一问的 t：记录写的是「按天聚类的 t」，这里和四条线一样算两种、取小的（只会更容易判「停」）；两种都列在表里。",
            "- 「每个月份」按年月分（不到 60 次的合并），另附一张按一年里第几个月分的。",
            "- 分档一律含下限、不含上限；低开 5% 以上 = 开盘比前一天收盘低 5% 或更多。",
            "- 「同一天别的财报股」= 成交额够、高开不到 5% 的全部（包括低开的）。",
            "- 不守住、没守住、成交额分档、拿 1 / 2 / 5 天、每年每月、高开分档都扣 0.3 个点；低开的、那一夜、比同一天别的、补一问不扣。",
            "- 补一问换范围的两张（更早的一段、高开 5% 以上）同样要求守住、成交额 $20M 以上；「涨超过 3%」看的是正股自己三天的涨跌，不减大盘。",
            "- 拿 5 天的 t 也照相邻三天算（没另写五天的权重）。", "",
            "## 不足", "",
            "- 公司名单是今天还在的：倒掉的、被买走的不在里面。",
            "- 8-K 有时比新闻稿晚半天，反应日可能标晚一天；那样多半就不满足「高开 5%」，等于漏掉，不是算错。盘中交的 8-K 分不清反应日，不算。",
            "- 0.3 个点的来回成本，对 $20M 这一档的票是估的，没有拿我们的真单量过。",
            "- 同一天多家发财报、拿三天窗口重叠，所以 t 按天并起来算，不按次数算。",
            "- 分档很多：这一页看了好几十个切法，里头总有几个凑巧好看的，不拿来当规则。",
            f"- 起因那一个财报季（{ss['n']} 次）用的是雅虎日线、没有成交额的门，和这份数据不是同一把尺子，只能并排看。",
            "- 补一问比的是正股，不是期权：正股没多走，不等于那 34 笔期权每一笔都是运气，只是按事先的线算，没有名单以外的证据。", "",
            "复现：`python3 -m hero.research_report_drift_read`（写这一页和同名的 .json）、`--check`（重算、和两个文件逐字对）、`--selftest`（编的数据）。"
            "数据 `research/2026-12-28-report-drift-data.json.gz`（`hero/research_report_drift.py` 取的）。离线，不下单，不改配置。", ""]
    return "\n".join(out)


# ---- made-up data ----
def selftest() -> int:
    fails = []

    def ok(name: str, cond: bool, note="") -> None:
        print(f"{'ok  ' if cond else 'FAIL'} {name}{' -- ' + str(note) if note != '' and not cond else ''}")
        if not cond:
            fails.append(name)

    def row(sym, day, gap=0.06, held_=0.01, adv=50e6, d3=0.02, **more_) -> dict:
        return {"sym": sym, "day": day, "when": "post", "gap": gap, "held": held_, "adv": adv, "night": 0.0, "d1": 0.0, "d2": 0.0, "d3": d3, "d5": 0.0, **more_}

    near = lambda a, b: a is not None and abs(a - b) < 1e-12                      # noqa: E731
    days = ["2030-01-02", "2030-01-03", "2030-01-04", "2030-01-07", "2030-01-08", "2030-01-09"]
    A, B, C, D, E, F = days

    # 1. `held` is a number
    ok("守住是数不是真假：held > 0 算、held < 0 不算（负数在 Python 里也是「真」）、正好 0 算", held({"held": 0.02}) and not held({"held": -0.02}) and held({"held": 0.0}))
    rs = [row("UP", A, held_=0.02), row("DOWN", A, held_=-0.02), row("FLAT", A, held_=0.0), row("SMALLGAP", A, gap=0.0499), row("EDGE", A, gap=0.05), row("THIN", A, adv=19_999_999), row("ADV", A, adv=20e6)]
    ok("事件：高开 ≥ 5%、守住、成交额 ≥ $20M（边上的都算进）", [r["sym"] for r in rs if event(r)] == ["UP", "FLAT", "EDGE", "ADV"])

    # 2. made: the same reaction day's index, the cost once
    idx = {A: {"night": 0.001, "d1": 0.002, "d2": 0.003, "d3": 0.01, "d5": 0.02}, B: {"night": 0.0, "d1": 0.0, "d2": 0.0, "d3": -0.02, "d5": 0.0}}
    got = made([row("X", A, d3=0.05), row("Y", B, d3=0.05), row("Z", A, d3=None), row("W", C, d3=0.05)], idx)
    ok("多赚减的是同一个反应日的大盘（A 天减 A 天的，B 天减 B 天的）", [d for d, _ in got] == [A, B] and near(got[0][1], 0.05 - 0.01 - 0.003) and near(got[1][1], 0.05 + 0.02 - 0.003), got)
    ok("成本只扣一次；不扣成本就是差本身；0.6 个点也只扣一次", near(made([row("X", A, d3=0.05)], idx, cost=0.0)[0][1], 0.04) and near(made([row("X", A, d3=0.05)], idx, cost=COST2)[0][1], 0.034))
    ok("d3 缺的、大盘那天没有的不算", len(got) == 2)
    ok("换一列（拿 5 天、那一夜）减的是大盘同一列", near(made([row("X", A, d5=0.07)], idx, "d5")[0][1], 0.07 - 0.02 - 0.003) and near(made([row("X", A, night=0.004)], idx, "night", 0.0)[0][1], 0.003))

    # 3. the standard errors, by hand. mean 0.01; u = A 0.02, B -0.02, D 0
    xs = [(A, 0.03), (A, 0.01), (B, -0.01), (D, 0.01)]
    s1, s2 = errors(xs, days)
    ok("按天聚类的标准误：sqrt(0.02² + 0.02²) / 4", near(s1, math.sqrt(0.0008) / 4), s1)
    ok("加相邻三天：0.0008 + 2 × 0.75 × (−0.0004) = 0.0002，再开方 ÷ 4", near(s2, math.sqrt(0.0002) / 4), s2)
    c1 = cell(xs, days)
    ok("取两个 t 里小的（这里按天的小：1.414 对 2.828）", near(c1["t"], 0.01 / (math.sqrt(0.0008) / 4)) and near(c1["t_lag"], 0.01 / (math.sqrt(0.0002) / 4)) and c1["t"] == c1["t_day"] and c1["n"] == 4 and c1["days"] == 3)
    # mean 0.01; u = A 0.04, B 0.02, C 0, D -0.03, E -0.03: lag1 0.0017, lag2 -0.0006, lag3 -0.0018
    ys = [(A, 0.05), (B, 0.03), (D, -0.02), (E, -0.02)]
    s1, s2 = errors(ys, days)
    ok("权重 1 − l/4：0.0038 + 2 × (0.75 × 0.0017 + 0.5 × (−0.0006) + 0.25 × (−0.0018)) = 0.00485", near(s1, math.sqrt(0.0038) / 4) and near(s2, math.sqrt(0.00485) / 4), (s1, s2))
    c2 = cell(ys, days)
    ok("取两个 t 里小的（这里加相邻三天的小）", c2["t"] == c2["t_lag"] and c2["t_lag"] < c2["t_day"])
    gone = errors(ys, [A, B, D, E])[1]             # without C the neighbours shift: lag1 0.0011, lag2 -0.0018, lag3 -0.0012
    ok("没有财报的交易日当 0、照样占一格（抽掉 C 天，结果就变了）", near(gone, math.sqrt(0.0038 + 2 * (0.75 * 0.0011 + 0.5 * -0.0018 + 0.25 * -0.0012)) / 4) and not near(gone, s2), gone)
    far = errors([(A, 0.03), (E, -0.01)], days)
    ok("隔了四个交易日的不算相邻", near(far[0], far[1]))
    neg_ = cell([(d, -x) for d, x in ys], days)
    ok("平均为负：取更负的那个 t", neg_["t"] == min(neg_["t_day"], neg_["t_lag"]) and neg_["t"] < 0 and near(neg_["t_day"], -c2["t_day"]))
    ok("中位数、多赚 > 0 的比例；空的不出错", near(c2["median"], 0.005) and c2["win"] == 0.5 and cell([], days)["t"] is None and cell([(A, 0.01)], days)["t"] is None)

    # 4. without the best 1%, rounded up
    w = without_best([(A, float(k)) for k in range(1, 102)])
    ok("去掉最好 1%（进一位）：101 次去 2 次、100 次去 1 次、1 次去 1 次", w["dropped"] == 2 and w["n"] == 99 and w["mean"] == 50.0 and without_best([(A, 1.0)] * 100)["dropped"] == 1
       and without_best([(A, 1.0)] * 1942)["dropped"] == 20 and without_best([(A, 1.0)])["mean"] is None)

    # 5. the halves
    h = halves([("2024-04-30", 1.0), ("2024-05-01", 2.0), ("2022-01-03", 3.0), ("2026-09-30", 4.0)])
    ok("前后两半切在 2024-04-30 / 2024-05-01", [x for _, x in h[0]] == [1.0, 3.0] and [x for _, x in h[1]] == [2.0, 4.0])

    # 6. the second question: groups and window
    cal = ["2024-01-31", "2024-02-01", "2025-06-02", "2026-09-30", "2026-10-01"]
    spy = {d: {"d3": 0.01} for d in cal}
    rs = [row("IN", "2024-01-31", gap=0.2), row("IN", "2024-02-01", gap=0.10, d3=0.05), row("IN", "2026-09-30", gap=0.3, d3=0.01), row("IN", "2026-10-01", gap=0.2),
          row("OUT", "2025-06-02", gap=0.15, d3=0.04), row("OUT", "2024-02-01", gap=0.0999), row("OUT", "2025-06-02", gap=0.2, held_=-0.001), row("OUT", "2025-06-02", gap=0.2, adv=19e6),
          row("OUT2", "2026-09-30", gap=0.12, d3=0.02)]
    sd = side(rs, spy, cal, {"IN"}, SIDE_FROM, SIDE_TO, SIDE_GAP)
    ok("补一问：日期两头都算进（2024-02-01、2026-09-30），之外的不算", sd["in"]["n"] == 2 and sd["in"]["names"] == 1)
    ok("补一问：高开 ≥ 10%、守住、成交额够；按名单分两组", sd["out"]["n"] == 2 and sd["out"]["names"] == 2)
    ok("补一问：减 SPY、不扣成本；正股自己的平均和涨超过 3% 的比例", near(sd["in"]["mean"], (0.04 + 0.0) / 2) and near(sd["out"]["mean"], (0.03 + 0.01) / 2) and near(sd["in"]["own_mean"], 0.03)
       and sd["in"]["own_up3"] == 0.5 and sd["out"]["own_up3"] == 0.5, sd)
    ok("补一问：高开 5% 以上那一版多出 9.99% 的那一次", side(rs, spy, cal, {"IN"}, SIDE_FROM, SIDE_TO, GAP)["out"]["n"] == 3)

    # 7. peers
    pr = [row("E1", A, d3=0.05), row("P1", A, gap=0.01, d3=0.01), row("P2", A, gap=-0.08, d3=0.02), row("P3", A, gap=0.0499, d3=0.03), row("P4", A, gap=0.01, d3=0.9, adv=1e6),
          row("G", A, gap=0.2, held_=-0.1, d3=0.5), row("E2", B, d3=0.05), row("Q1", B, gap=0.0, d3=0.0), row("Q2", B, gap=0.0, d3=0.0)]
    ok("比同一天别的：成交额够、没高开 5% 的平均；那天不到 3 只不算", (lambda g: len(g) == 1 and g[0][0] == A and near(g[0][1], 0.05 - 0.02))(against_peers(pr)))

    # 8. thin months
    g = grouped([("2030-01-02", 1.0)] * 3 + [("2030-02-01", 2.0)] * 2 + [("2030-03-01", 4.0)], ["2030-01-02", "2030-02-01", "2030-03-01"], lambda d: d[:7], 3)
    ok("笔数少的月份合并成一行", list(g) == ["2030-01", "其余 2 个月合并（每个不到 3 次）"] and g["2030-01"]["n"] == 3 and near(list(g.values())[1]["mean"], 8 / 3))

    # 9. the verdicts
    good, bad, weak = {"mean": 0.01, "t": 2.0}, {"mean": -0.01, "t": -3.0}, {"mean": 0.01, "t": 1.99}
    tr = lambda m: {"mean": m}                                                        # noqa: E731
    ok("四条都过 → 开正股账本（t 正好 2 算过）", verdict(good, good, good, good, tr(0.001))["code"] == "live")
    ok("只过 ①：② 没过 / ③ 有一半没过 / ④ 没过 → 只开演算账本", [verdict(good, bad, good, good, tr(0.1))["code"], verdict(good, good, good, bad, tr(0.1))["code"],
                                              verdict(good, good, bad, good, tr(0.1))["code"], verdict(good, good, good, good, tr(0.0))["code"]] == ["paper"] * 4)
    ok("① 没过（t 不到 2，或平均不大于 0）→ 不做，别的都过也一样", verdict(weak, good, good, good, tr(0.1))["code"] == "no" and verdict(bad, good, good, good, tr(0.1))["code"] == "no"
       and verdict({"mean": 0.0, "t": 5.0}, good, good, good, tr(0.1))["code"] == "no" and verdict({"mean": None, "t": None}, good, good, good, tr(0.1))["code"] == "no")
    ok("③ 只看平均不看 t", verdict(good, good, {"mean": 0.001, "t": 0.1}, {"mean": 0.001, "t": 0.1}, tr(0.1))["three"])
    rest = lambda m, t, td=None: {"mean": m, "t": t, "t_day": t if td is None else td}    # noqa: E731
    ok("补一问：其余平均 > 0.5 个点而且 t ≥ 1 → 不动", side_verdict(rest(0.0051, 1.0))["code"] == "stay")
    ok("补一问：平均正好 0.5 个点 / t 不到 1 / 没有数 → 停", [side_verdict(rest(0.005, 3.0))["code"], side_verdict(rest(0.02, 0.99))["code"], side_verdict(rest(None, None))["code"]] == ["stop"] * 3)
    ok("补一问：两种 t 判得不一样的时候记下来", not side_verdict(rest(0.02, 0.9, 1.1))["same_by_day_t_alone"] and side_verdict(rest(0.02, 1.2, 1.5))["same_by_day_t_alone"])

    # 10. the files
    ok("数字写法：负号用 −，两位小数的点数", pts(-0.00416) == "−0.42" and pts(0.0042) == "+0.42" and num(-1.234) == "−1.23" and more(-0.0042) == "少 0.42 个点" and pts(None) == "—")
    ok("存盘的取整：收益 6 位、t 3 位、比例 4 位，原数不动", tidy({"a": {"mean": 0.12345678, "t": 1.23456, "win": 0.123456, "n": 3, "x": [{"t_day": 2.00049}]}}) ==
       {"a": {"mean": 0.123457, "t": 1.235, "win": 0.1235, "n": 3, "x": [{"t_day": 2.0}]}})
    print(f"{'全部通过' if not fails else '没过：' + '、'.join(fails)}")
    return 1 if fails else 0


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    d = run()
    text, md = json.dumps(d, ensure_ascii=False, indent=1) + "\n", page(d)
    if "--check" in sys.argv:
        same = PAGE.with_suffix(".json").read_text(encoding="utf-8") == text and PAGE.with_suffix(".md").read_text(encoding="utf-8") == md
        print("一致" if same else "对不上")
        return 0 if same else 1
    PAGE.with_suffix(".json").write_text(text, encoding="utf-8")
    PAGE.with_suffix(".md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
