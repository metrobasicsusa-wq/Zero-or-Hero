"""Daily experiment 29 (12-31 evening, item 41 of notes/experiments.md; the line was written 12-27 22:15 and the open
choices (1)-(7) on 12-31 10:19, before this module computed a number): a strong stock's small pullback, bought as
the share itself and held five sessions, against the equal-weight mean of the whole list over the same five
sessions, on the S&P 500 members of the time (research_pit_pool's world, 2018 on), a list the rule was never
looked at on.

The rule is hero/sleeve_rules.Pullback's, word for word. With `bars` = the name's own completed daily bars up to
yesterday (at least 51) and `spot` = today's close:
    mom  = cs[-1] / cs[-21] - 1 >= 0.20           (closes, up to yesterday)
    hi20 = max(intraday high of the last 20 bars)  (a bar without a high uses its close, as sleeve_rules.history)
    ma50 = mean(cs[-50:]);  spot > ma50
    dip  = spot / hi20 - 1;  -0.10 <= dip <= -0.03  (both ends included)
    spot < cs[-1]                                   (a down day)
and of the names that pass, sorted((dip, name)) first = the deepest pullback, is the day's pick. Closes and highs
are Yahoo's (split-adjusted, not dividend-adjusted); returns use Yahoo's adjusted close.

The list on day t = the members of that day (World.day) that have a close that day and at least 51 real closes
before it. A trade = the pick's adj[t+5] / adj[t] - 1 minus the equal-weight mean of the same ratio over the whole
list of day t; a name whose series ends on the way keeps its last price. A day without a pick is no trade.

The line (item 41), on unrounded numbers: the mean trade of 2018-01-02..2021-12-31 and of 2022-01-03..2026-10-30
both > 0 (no cost), and the t of (trade - 0.2 points) over both together >= 2, t being the smaller of
  - independent: mean / (sd / sqrt(n)), and
  - Bartlett: pairs of trades bought k = 1..5 trading days apart weighted 1 - k / 6 (Newey-West, 5 lags, on the
    calendar distance between the buying days). Chosen before any number: "within 5 trading days" is read as lags
    1 to 5; the narrower reading (only truly overlapping holds, k = 1..4, weight 1 - k / 5) is reported beside it.

Described only, never part of the verdict: all the names that pass; calendar years; the 10% version; the strong
names without the pullback conditions; buying a day later; only the 100 most traded; without the best three; a
name picked on consecutive days counted once; median and share of winners; the two legs of the difference.

Research only: no order, no config, no trading code changed. Nothing is fetched (cache only).

Run: python3 -m hero.research_pullback_shares             write research/2026-12-31-pullback-shares.{json,md}
     python3 -m hero.research_pullback_shares --check     recompute the page's numbers from the json, write nothing
     python3 -m hero.research_pullback_shares --selftest  made-up data: every condition of the rule
"""

from __future__ import annotations

import json
import math
import statistics
import sys
from datetime import datetime, timedelta

from hero import research_evolve_persist as R
from hero import research_pit_pool as P
from hero import robust

DAY, NAME = "2026-12-31", "pullback-shares"
JSON_PATH = R.ROOT / "research" / f"{DAY}-{NAME}.json"
MD_PATH = R.ROOT / "research" / f"{DAY}-{NAME}.md"
UNIVERSE = R.ROOT / "data" / "universe.json"
OLD = R.ROOT / "research" / "2026-10-23-pullback.json"             # the option study's events, on the 101 names of October 2026

FIRST, SPLIT, LAST = "2018-01-02", "2021-12-31", "2026-10-30"      # buying days; segment two starts after SPLIT
MOM, LOW, HIGH = 0.20, -0.10, -0.03                                # sleeve_rules.Pullback defaults
MIN_BARS = 51
HOLD = 5
COST = 0.002                                                       # round trip, in the line
T_LINE = 2.0
LAGS = 5                                                           # Bartlett: k = 1..5, weight 1 - k / 6
DV_DAYS = 63                                                       # "three months" of close x volume, up to yesterday
TOP_DV = 100
MOM_ALT = 0.10
LIVE_FROM, LIVE_TO = "2024-02-01", "2026-10-14"                    # the window of the live rule's option history


# ---- data ----
def cache_highs(sym: str) -> dict[str, float]:
    """day -> Yahoo's intraday high, from the cached raw response (same day stamping as research_pit_pool)."""
    path = P.CACHE / f"{sym}.json"
    if not path.exists():
        return {}
    res = (json.loads(path.read_text()).get("chart") or {}).get("result")
    if not res or not res[0].get("timestamp"):
        return {}
    r = res[0]
    off = r["meta"]["gmtoffset"]
    epoch = datetime(1970, 1, 1)
    return {(epoch + timedelta(seconds=t + off)).date().isoformat(): float(h)
            for t, h in zip(r["timestamp"], r["indicators"]["quote"][0]["high"]) if h}


def cache_rows(sym: str):
    """research_pit_pool.yahoo_rows, but never asking Yahoo: a symbol without a cached file has no rows."""
    if not (P.CACHE / f"{sym}.json").exists():
        return None, None
    return P.yahoo_rows(sym, P.CACHE, [])


def real_world() -> P.World:
    dates, prices = R.load_prices()
    if not P.CACHE.exists() or len(list(P.CACHE.glob("*.json"))) < P.MIN_CACHE_FILES:
        raise SystemExit(f"{P.CACHE} 里没有价格缓存；这个脚本不取数")
    world = P.World(dates, prices, P.read_members(P.MEMBERS_CSV), rows_of=cache_rows, splits_of=lambda y: [])
    P.audit(world, world.ix[P.RUN_FROM], world.n - 1)       # drops a rename whose Yahoo name is another company
    return world


class Book:
    """Per-series arrays over the name's own real bars, built once: idx (calendar index of each real bar), closes,
    highs, prefix sums of the closes and of close x volume."""

    def __init__(self, world: P.World, highs_of):
        self.world, self.highs_of, self._b = world, highs_of, {}

    def get(self, y: str):
        b = self._b.get(y)
        if b is None:
            sr = self.world.series(y)
            hs = self.highs_of(y)
            idx = [i for i in range(sr.first, sr.last + 1) if sr.close[i] is not None]
            cl = [sr.close[i] for i in idx]
            hh = [hs.get(self.world.dates[i]) or sr.close[i] for i in idx]     # no high: its close (sleeve_rules.history)
            ps, pd = [0.0], [0.0]
            for i, c in zip(idx, cl):
                ps.append(ps[-1] + c)
                pd.append(pd[-1] + c * (sr.vol[i] or 0.0))
            b = self._b[y] = (cl, hh, ps, pd)
        return b


def fwd(sr: P.Series, a: int, b: int) -> float:
    """adj close a -> b of a name; once its series has ended the last price stands."""
    return sr.adj[min(b, sr.last)] / sr.adj[min(a, sr.last)] - 1


def scan_day(world: P.World, book: Book, t: int) -> dict:
    """Everything day t needs, from data up to day t's close for the conditions and t+1..t+6 only for the returns."""
    d = world.dates[t]
    mem = world.members.at(d)
    cands, no_price, short = set(), 0, 0
    for m in mem:
        y = world.resolve(m, d)
        sr = world.series(y) if y is not None else None
        if not P.has_price(sr, t):
            no_price += 1
        elif sr.cnt[t] < MIN_BARS:
            short += 1
        else:
            cands.add(y)
    cands = sorted(cands)
    own, late, qual, qual_alt, strong, dv = {}, {}, [], [], [], []
    for y in cands:
        sr = world.series(y)
        cl, hh, ps, pd = book.get(y)
        k = sr.cnt[t]                               # bars before today: cl[:k]; today's bar is cl[k]
        spot, prev = cl[k], cl[k - 1]
        own[y] = fwd(sr, t, t + HOLD)
        late[y] = fwd(sr, t + 1, t + 1 + HOLD)
        n = min(DV_DAYS, k)
        dv.append(((pd[k] - pd[k - n]) / n, y))
        mom = prev / cl[k - 21] - 1
        if mom < MOM_ALT:
            continue
        ma50 = (ps[k] - ps[k - 50]) / 50
        if not spot > ma50:
            continue
        if mom >= MOM:
            strong.append(y)
        dip = spot / max(hh[k - 20:k]) - 1
        if LOW <= dip <= HIGH and spot < prev:
            qual_alt.append((dip, y, spot, mom))
            if mom >= MOM:
                qual.append((dip, y, spot, mom))
    top = {y for _, y in sorted(dv, key=lambda x: (-x[0], x[1]))[:TOP_DV]}
    return {"t": t, "date": d, "n_mem": len(mem), "no_price": no_price, "short": short, "cands": cands, "own": own,
            "late": late, "qual": sorted(qual), "qual_alt": sorted(qual_alt), "strong": strong, "top": top}


def mean(xs):
    return sum(xs) / len(xs)


def compute(world: P.World, book: Book, lo: int, hi: int, uni: frozenset = frozenset()) -> dict:
    """The rows every number of the page is recomputed from."""
    if hi + 1 + HOLD > world.n - 1:
        raise SystemExit("日历不够长，最后一个买入日拿不满五天")
    last_day = world.dates[world.n - 1]
    now = {world.resolve(m, last_day) for m in world.members.at(last_day)}
    trades, alt, strong, allq, top, days = [], [], [], [], [], []
    for t in range(lo, hi + 1):
        s = scan_day(world, book, t)
        own, late = s["own"], s["late"]
        if not s["cands"]:
            continue
        avg, avg_late = mean([own[y] for y in s["cands"]]), mean([late[y] for y in s["cands"]])
        days.append({"date": s["date"], "n_mem": s["n_mem"], "no_price": s["no_price"], "short": s["short"],
                     "n_list": len(s["cands"]), "n_qual": len(s["qual"]), "n_qual_uni": sum(q[1] in uni for q in s["qual"])})
        if s["qual"]:
            dip, y, spot, mom = s["qual"][0]
            trades.append({"date": s["date"], "t": t, "sym": y, "dip": dip, "mom": mom, "spot": spot, "own5": own[y],
                           "avg5": avg, "diff": own[y] - avg, "late_own5": late[y], "late_avg5": avg_late,
                           "late_diff": late[y] - avg_late, "n_list": len(s["cands"]), "n_qual": len(s["qual"]),
                           "left_later": y not in now, "in_universe": y in uni, "in_top": y in s["top"]})
            allq.append({"date": s["date"], "n": len(s["qual"]), "diff": mean([own[q[1]] for q in s["qual"]]) - avg})
            qt = [q for q in s["qual"] if q[1] in s["top"]]
            if qt:
                top_avg = mean([own[y] for y in s["cands"] if y in s["top"]])
                top.append({"date": s["date"], "sym": qt[0][1], "diff": own[qt[0][1]] - avg, "diff_top": own[qt[0][1]] - top_avg})
        if s["qual_alt"]:
            y = s["qual_alt"][0][1]
            alt.append({"date": s["date"], "sym": y, "diff": own[y] - avg})
        if s["strong"]:
            q = {x[1] for x in s["qual"]}
            rest = [y for y in s["strong"] if y not in q]
            strong.append({"date": s["date"], "n": len(s["strong"]), "diff": mean([own[y] for y in s["strong"]]) - avg,
                           "n_rest": len(rest), "diff_rest": (mean([own[y] for y in rest]) - avg) if rest else None})
    return {"trades": trades, "all_qualifying": allq, "mom10": alt, "strong": strong, "top100": top, "days": days}


# ---- numbers ----
def t_indep(xs: list[float]) -> tuple[float, float]:
    """(t, standard error) of the mean, trades taken as independent."""
    se = statistics.stdev(xs) / math.sqrt(len(xs))
    return mean(xs) / se, se


def t_bartlett(xs: list[float], ts: list[int], lags: int = LAGS, span: int | None = None) -> tuple[float, float]:
    """(t, standard error) of the mean with pairs bought 1..lags trading days apart weighted 1 - k / span
    (span = lags + 1 by default: Newey-West). ts = the calendar index of each buying day, increasing."""
    span = span or lags + 1
    n, m = len(xs), mean(xs)
    e = [x - m for x in xs]
    s = sum(v * v for v in e)
    for i in range(n):
        j = i + 1
        while j < n and ts[j] - ts[i] <= lags:
            s += 2 * (1 - (ts[j] - ts[i]) / span) * e[i] * e[j]
            j += 1
    se = math.sqrt(s / (n - 1) / n)               # same n - 1 as the independent one, so the two agree without overlap
    return m / se, se


def phi(z: float) -> float:
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def basic(xs: list[float]) -> dict | None:
    if not xs:
        return None
    v = sorted(xs)
    return {"n": len(v), "mean": mean(v), "median": statistics.median(v), "win": sum(x > 0 for x in v) / len(v),
            "trim3": mean(v[:-3]) if len(v) > 3 else None, "se": statistics.stdev(v) / math.sqrt(len(v)) if len(v) > 1 else None}


def stats(rows: dict) -> dict:
    """Every number on the page, from the rows alone (so --check can redo it from the json)."""
    tr = rows["trades"]
    seg1 = [r["diff"] for r in tr if r["date"] <= SPLIT]
    seg2 = [r["diff"] for r in tr if r["date"] > SPLIT]
    diffs, ts = [r["diff"] for r in tr], [r["t"] for r in tr]
    net = [x - COST for x in diffs]
    ti, se_i = t_indep(net)
    tb, se_b = t_bartlett(net, ts)
    tb4, se_b4 = t_bartlett(net, ts, lags=HOLD - 1, span=HOLD)
    t_min, se = min(ti, tb), max(se_i, se_b)
    ok1, ok2, ok3 = mean(seg1) > 0, mean(seg2) > 0, t_min >= T_LINE
    years = {}
    for r in tr:
        years.setdefault(r["date"][:4], []).append(r)
    firsts = [r["diff"] for i, r in enumerate(tr) if not (i and tr[i - 1]["sym"] == r["sym"] and r["t"] - tr[i - 1]["t"] == 1)]
    days = rows["days"]
    months = {}
    for d in days:
        months.setdefault(d["date"][:7], []).append(d)
    miss = {m: {"no_price": mean([d["no_price"] / d["n_mem"] for d in ds]), "short": mean([d["short"] / d["n_mem"] for d in ds])}
            for m, ds in months.items()}
    worst = max(miss, key=lambda m: (miss[m]["no_price"] + miss[m]["short"], m))
    worst_np = max(miss, key=lambda m: (miss[m]["no_price"], m))
    left = [r for r in tr if r["left_later"]]
    stay = [r for r in tr if not r["left_later"]]
    live = [d for d in days if d["date"] >= LIVE_FROM]
    st = {
        "seg1": basic(seg1), "seg2": basic(seg2), "all": basic(diffs), "net_mean": mean(net),
        "t_indep": ti, "se_indep": se_i, "t_bartlett": tb, "se_bartlett": se_b, "t_bartlett_k4": tb4, "se_bartlett_k4": se_b4,
        "t_min": t_min, "se": se, "pass_seg1": ok1, "pass_seg2": ok2, "pass_t": ok3, "pass": ok1 and ok2 and ok3,
        "power_1pt": phi((0.01 - COST) / se - T_LINE), "gross_for_half": T_LINE * se + COST, "gross_for_80": (T_LINE + 0.8416) * se + COST,
        "own5": basic([r["own5"] for r in tr]), "avg5": basic([r["avg5"] for r in tr]),
        "years": {y: {"n": len(rs), "diff": mean([r["diff"] for r in rs]), "own5": mean([r["own5"] for r in rs]),
                      "avg5": mean([r["avg5"] for r in rs]), "win": sum(r["diff"] > 0 for r in rs) / len(rs)}
                  for y, rs in sorted(years.items())},
        "all_qualifying": {"by_day": basic([r["diff"] for r in rows["all_qualifying"]]),
                           "events": sum(r["n"] for r in rows["all_qualifying"]),
                           "by_event": sum(r["n"] * r["diff"] for r in rows["all_qualifying"]) / sum(r["n"] for r in rows["all_qualifying"])},
        "mom10": basic([r["diff"] for r in rows["mom10"]]),
        "strong": {"by_day": basic([r["diff"] for r in rows["strong"]]), "events": sum(r["n"] for r in rows["strong"]),
                   "by_event": sum(r["n"] * r["diff"] for r in rows["strong"]) / max(1, sum(r["n"] for r in rows["strong"])),
                   "rest_by_day": basic([r["diff_rest"] for r in rows["strong"] if r["diff_rest"] is not None]),
                   "rest_events": sum(r["n_rest"] for r in rows["strong"])},
        "late": basic([r["late_diff"] for r in tr]),
        "top100": {"vs_list": basic([r["diff"] for r in rows["top100"]]), "vs_top": basic([r["diff_top"] for r in rows["top100"]])},
        "firsts": basic(firsts),
        "best3": [{"date": r["date"], "sym": r["sym"], "diff": r["diff"]} for r in sorted(tr, key=lambda r: -r["diff"])[:3]],
        "missing": {"months": len(miss), "mean_no_price": mean([v["no_price"] for v in miss.values()]),
                    "mean_short": mean([v["short"] for v in miss.values()]),
                    "worst_month": worst, "worst": miss[worst], "worst_no_price_month": worst_np, "worst_no_price": miss[worst_np]["no_price"]},
        "left": {"names": len({r["sym"] for r in left}), "all_names": len({r["sym"] for r in tr}),
                 "left": basic([r["diff"] for r in left]), "stay": basic([r["diff"] for r in stay])},
        "list": {"days": len(days), "days_with_pick": len(tr), "events": sum(d["n_qual"] for d in days),
                 "mean_list": mean([d["n_list"] for d in days]),
                 "live_days": len(live), "live_days_with_pick": sum(d["n_qual"] > 0 for d in live), "live_events": sum(d["n_qual"] for d in live),
                 "live_events_uni": sum(d["n_qual_uni"] for d in live),
                 "picks_in_universe": sum(r["in_universe"] for r in tr), "picks_in_top": sum(r["in_top"] for r in tr)},
        "after": after(rows),
    }
    return st


# added by the main session after the numbers were in: where the old result could have come from. Description only.
WINDOWS = (("2018-01-02", "2024-01-31"), (LIVE_FROM, LIVE_TO), (FIRST, LAST))


def old_picks(members: P.Members) -> dict:
    """The option study's own picks (one a day, the deepest; the same conditions as its rows store them), split by whether the
    name was in the index on that day: what tonight's list cannot see. The share's own five sessions, not a difference."""
    best: dict[str, dict] = {}
    for r in json.loads(OLD.read_text())["rows"]:
        if r["leg"] != "atm" or r["mom"] < MOM or r["up_day"] or not LOW <= r["from_high"] <= HIGH or r["stock"].get("s5") is None:
            continue
        if r["day"] not in best or r["from_high"] < best[r["day"]]["from_high"]:
            best[r["day"]] = r
    got = {k: [r for r in best.values() if (r["und"] in members.at(r["day"])) == (k == "in")] for k in ("in", "out")}
    return {k: {"stat": basic([r["stock"]["s5"] for r in v]), "names": len({r["und"] for r in v})} for k, v in got.items()}


def after(rows: dict) -> list[dict]:
    out = []
    for lo, hi in WINDOWS:
        tr = [r for r in rows["trades"] if lo <= r["date"] <= hi]
        top = [r["diff"] for r in rows["top100"] if lo <= r["date"] <= hi]
        out.append({"from": lo, "to": hi, "all": basic([r["diff"] for r in tr]), "on": basic([r["diff"] for r in tr if r["in_universe"]]),
                    "off": basic([r["diff"] for r in tr if not r["in_universe"]]), "top": basic(top)})
    return out


# ---- the page ----
def pt(x) -> str:
    return "—" if x is None else f"{x * 100:+.2f}"


def b_line(b: dict | None) -> str:
    return "没有" if not b else f"{b['n']} 笔，平均 {pt(b['mean'])} 个点（中位数 {pt(b['median'])}，赚的占 {b['win']:.0%}）"


def headline(st: dict) -> str:
    fails = []
    if not st["pass_seg1"]:
        fails.append(f"2018–2021 那一段的平均差 {pt(st['seg1']['mean'])} 个点，不 > 0")
    if not st["pass_seg2"]:
        fails.append(f"2022–2026-10 那一段的平均差 {pt(st['seg2']['mean'])} 个点，不 > 0")
    if not st["pass_t"]:
        fails.append(f"合起来扣 0.2 个点以后 t = {st['t_min']:.2f}，不到 2")
    verdict = "**判定：过。**三条都过。" if st["pass"] else "**判定：没过。**没过的：" + "；".join(fails) + "。"
    return (f"{verdict}两段各自（不扣成本，每笔 = 挑中那只的 5 天 − 同一天名单平均的 5 天）：2018-01-02–2021-12-31 "
            f"{st['seg1']['n']} 笔、平均 {pt(st['seg1']['mean'])} 个点；2022-01-03–2026-10-30 {st['seg2']['n']} 笔、平均 "
            f"{pt(st['seg2']['mean'])} 个点。合起来 {st['all']['n']} 笔、平均 {pt(st['all']['mean'])} 个点，扣 0.2 个点来回成本以后 "
            f"{pt(st['net_mean'])} 个点；t 当作互不相干算是 {st['t_indep']:.2f}（标准误 {st['se_indep'] * 100:.2f} 个点），"
            f"把买入日相隔 5 个交易日以内的算成相关（Bartlett 权）是 {st['t_bartlett']:.2f}（标准误 {st['se_bartlett'] * 100:.2f} 个点），"
            f"取小的 **{st['t_min']:.2f}**。")


def report(meta: dict, st: dict, rob: str) -> str:
    L = st["list"]
    m = st["missing"]
    o = []
    o.append("# 强势股小回调，直接买正股拿五天，放到当时的标普成分股上（12-31 晚，每日实验 29）\n")
    o.append(headline(st) + "\n")
    o.append(f"**这个样本分辨得出多大的差**：标准误 {st['se'] * 100:.2f} 个点（两种里大的那个）。要 t 到 2，扣成本前每笔得多 "
             f"{pt(st['gross_for_half'])} 个点才有一半机会过线，多 {pt(st['gross_for_80'])} 个点才有八成机会；"
             f"如果真的每笔多 1 个点，过 t 这一条的机会是 {st['power_1pt']:.0%}（还没算两段都要 > 0）。"
             "也就是说，这个样本量不小：101 只名单上那种 +2.4 到 +2.8 个点的差如果这里也有，几乎一定看得见；看到的是 "
             f"{pt(st['all']['mean'])} 个点，和 0 分不开，离 +2.4 隔着 {(0.024 - st['all']['mean']) / st['se']:.0f} 个标准误。\n")
    o.append("**去向（事先写的）**：过 → 多账本开一本正股演算账本，和期权版并排；不过 → 期权版的长历史多半是名单和行情带来的，"
             "`pullback-500 / -1000` 转只演算。**照线办了**：两本 2027-01-04 起停开新仓，`pullback-wide-plan-500 / -1000`、`pullback-plan-500 / -1000` 接着记"
             "（`docs/hero-plan.md` 第十四节）。这一页只研究：不下单、不改配置、不改交易代码。\n")
    o.append(f"查的是什么：每个交易日收盘，在当天的标普成分股（有当天收盘价、之前至少 51 个收盘价，平均 {L['mean_list']:.0f} 只）里，"
             "照上线的 `Pullback` 条件一字不改地找：昨收比往前第 20 个交易日的收盘高 20% 以上、今天收在 50 日均线（到昨天）上方、"
             "比前 20 个交易日的盘中最高（到昨天）低 3% 到 10%（含两头）、今天收盘低于昨收；够格的里面取低得最多的一只，"
             f"收盘买、第 5 个交易日收盘卖。{L['days']} 个交易日里 {L['days_with_pick']} 天有够格的（{L['days_with_pick'] / L['days']:.0%}），"
             f"够格的共 {L['events']} 次。线和口径在 `notes/experiments.md` 待做 41，照做没有改。\n")

    o.append("## 只描述，不当线\n")
    a = st["all"]
    o.append(f"- **挑中那只自己的 5 天**平均 {pt(st['own5']['mean'])} 个点（中位数 {pt(st['own5']['median'])}，赚的占 {st['own5']['win']:.0%}）；"
             f"**同一天名单平均的 5 天** {pt(st['avg5']['mean'])} 个点。差的中位数 {pt(a['median'])} 个点，差为正的占 {a['win']:.0%}。")
    o.append(f"- **去掉最好 3 笔**：平均差 {pt(a['trim3'])} 个点（最好的 3 笔：" +
             "、".join(f"{r['date']} {r['sym']} {pt(r['diff'])}" for r in st["best3"]) + "）。")
    q = st["all_qualifying"]
    o.append(f"- **所有够格的**（不只最深那只）：{q['events']} 次，按次平均 {pt(q['by_event'])} 个点；按天先平均再平均 {pt(q['by_day']['mean'])} 个点（{q['by_day']['n']} 天）。")
    o.append(f"- **20 天涨 10% 的版本**（别的条件一样，取最深一只）：{b_line(st['mom10'])}。")
    s = st["strong"]
    o.append(f"- **同一天够强、不要求回调也不要求收阴的**（前 20 天涨 20% 以上、在 50 日线上）：{s['events']} 次，按次平均 {pt(s['by_event'])} 个点，"
             f"按天 {pt(s['by_day']['mean'])} 个点（{s['by_day']['n']} 天）；其中把够格回调的那些去掉以后（{s['rest_events']} 次）按天 "
             f"{pt(s['rest_by_day']['mean'] if s['rest_by_day'] else None)} 个点。")
    o.append(f"- **晚一天买**（第二天收盘买、再拿 5 个交易日，对同一份名单同样 5 天的平均）：{b_line(st['late'])}。")
    tp = st["top100"]
    o.append(f"- **只留成交额前 100 名**（收盘 × 成交量的过去 {DV_DAYS} 个交易日平均，只用到昨天；够格的里面只在这 100 只里取最深）："
             f"{b_line(tp['vs_list'])}；改成减这 100 只自己的平均是 {pt(tp['vs_top']['mean'] if tp['vs_top'] else None)} 个点。")
    o.append(f"- **同一只连着几天被挑只算第一天**：{b_line(st['firsts'])}。")
    o.append(f"- **另一种 Bartlett 读法**（只把持有期真正重叠的算相关：相隔 1–4 天，权 1 − k/5）：t = {st['t_bartlett_k4']:.2f}，标准误 {st['se_bartlett_k4'] * 100:.2f} 个点。\n")
    o.append("### 逐年（按买入日）\n")
    o.append("| 年 | 笔数 | 平均差（个点） | 挑中那只的 5 天 | 同一天平均的 5 天 | 差为正的比例 |\n|---|---|---|---|---|---|")
    for y, v in st["years"].items():
        o.append(f"| {y} | {v['n']} | {pt(v['diff'])} | {pt(v['own5'])} | {pt(v['avg5'])} | {v['win']:.0%} |")
    o.append("")

    o.append("## 看到数以后加的一张表：原来那个差从哪来（主对话 12-31 晚加，只描述）\n")
    o.append(f"「在今天的名单上」= 挑中的那只在 `data/universe.json` 现在这 {meta['universe_n']} 只里（{meta['universe_built']} 建的，按成交额）；"
             f"中间一段就是期权版那段长历史的时间。每格 = 平均差（标准误，笔数），个点。\n")
    o.append("| 时段 | 全部 | 挑中的在今天的名单上 | 不在 | 只在标普里当时成交额前 100 名挑 |\n|---|---|---|---|---|")
    cell = lambda b: "—" if not b else f"{pt(b['mean'])}（{b['se'] * 100:.2f}，{b['n']}）"                       # noqa: E731
    for w in st["after"]:
        o.append(f"| {w['from']} 到 {w['to']} | {cell(w['all'])} | {cell(w['on'])} | {cell(w['off'])} | {cell(w['top'])} |")
    o.append("")
    old = meta["old_picks"]
    o.append(f"1. 同一段时间、同一条规则，多出来的都在今天回头看成交额最大的那些名字上，别的名字没有。在标普里照当时的成交额挑，{LIVE_FROM[:4]} 年以后是 "
             f"{pt(st['after'][1]['top']['mean'])}，和 0 分不开，以前一点没有。")
    o.append(f"2. **这份名单盖不住规则真正挑的一半。**期权版那段历史一天一只挑了 {old['in']['stat']['n'] + old['out']['stat']['n']} 次，其中 {old['out']['stat']['n']} 次、"
             f"{old['out']['names']} 只当天不在标普里（Bloom、Robinhood、Coherent、IREN、Strategy 之类），那些自己的 5 天平均 {pt(old['out']['stat']['mean'])} 个点"
             f"（标准误 {old['out']['stat']['se'] * 100:.2f}）；当天在标普里的 {old['in']['stat']['n']} 次只有 {pt(old['in']['stat']['mean'])}（{old['in']['stat']['se'] * 100:.2f}）。"
             "原来的好成绩大半在标普以外，而那些名字是 2026 年 10 月照成交额回头挑进去的，当时会不会在名单上，这一页答不了；用全市场当时的成交额名单再查一次（待做 49）。\n")

    o.append("## 拿不到价的\n")
    lf = st["left"]
    o.append(f"按月（每天「名单里用不上的 ÷ 名单只数」的月平均，{m['months']} 个月）：完全没有价的平均 {m['mean_no_price']:.1%}，"
             f"最差的月是 {m['worst_no_price_month']}（{m['worst_no_price']:.1%}）；另有「有价、但之前不够 51 个收盘价」的平均 {m['mean_short']:.1%}"
             f"（新上市、刚分拆的，不是幸存偏差）。两样合起来最差的月是 {m['worst_month']}（{m['worst']['no_price'] + m['worst']['short']:.1%}）。"
             "没有价的多半是后来被买走或倒掉的：它们进不了「够格」，也进不了同一天的平均。\n")
    o.append(f"挑中过的 {lf['all_names']} 只里，后来（到 {meta['last_list_day']}）离开指数的有 {lf['names']} 只："
             f"它们 {b_line(lf['left'])}；其余的 {b_line(lf['stay'])}。\n")

    o.append(rob)
    o.append("上表按 `hero/robust.py` 的格式（每 $1 的收益，取整到 1%）；成交 =（买入日, 挑中那只 − 同一天平均），第二行只看挑中那只自己的 5 天。"
             "「多付成本后」是它固定的每边 5%（期权的口径），对正股没有意义，这里正股来回按 0.2 个点算。\n")

    o.append("## 这份名单和 `pullback` 真正挑的那份有什么不一样\n")
    o.append("| | 这一页（当时的标普成分股） | `pullback` 上线的名单 |\n|---|---|---|")
    o.append(f"| 名单 | 每天照当时的成分，平均 {L['mean_list']:.0f} 只 | 每月初按过去 63 天的成交额重挑，现在这份 {meta['universe_n']} 只是 {meta['universe_built']} 建的"
             f"（`data/universe.json`），其中 {meta['universe_in_index']} 只在标普里；期权版的长历史用的是 2026 年 10 月那份 101 只 |")
    o.append(f"| 2018-01 到 2026-10 | {L['days_with_pick']} 笔（{L['days_with_pick'] / L['days']:.0%} 的交易日有够格的），够格 {L['events']} 次 | 没有这么长的记录 |")
    o.append(f"| {LIVE_FROM[:7]} 起 | {L['live_days']} 个交易日里 {L['live_days_with_pick']} 天有够格的（{L['live_days_with_pick'] / L['live_days']:.0%}），"
             f"够格 {L['live_events']} 次 | 同样的条件 485 次（`hero/sleeve_rules.py` 里 `Pullback` 的说明，实验 24 之前的研究；没有重算） |")
    o.append(f"| 重叠 | 这一页 {L['live_events']} 次里落在那份名单上的 {L['live_events_uni']} 次；全段挑中的 {L['days_with_pick']} 笔里 {L['picks_in_universe']} 笔是那份名单上的名字，"
             f"{L['picks_in_top']} 笔在当时成交额前 100 | — |")
    o.append("")

    o.append("## 不足\n")
    o.append(f"- 名单里拿不到价的（平均 {m['mean_no_price']:.1%}，最差 {m['worst_no_price']:.1%}）多半是后来被买走或倒掉的；活下来的偏好看。被买走的常常是溢价买走，"
             "倒掉的归零，两头都没算进去，方向说不准，但「够格」和「平均」用的是同一批有价的股票。")
    o.append(f"- 标普成分股和 `pullback` 真正挑的那份名单（成交额最大的，含不在标普里的）不一样；事先以为标普里 20 天涨两成的少、笔数不多，实际不少（{L['days_with_pick'] / L['days']:.0%} 的交易日有够格的）。"
             "这一页没过，说的是「这份名单上看不到那种差」，不等于在那份名单上重算过。")
    o.append("- 这份名单是哪天定的：成分每天照 `fja05680/sp500` 的历年成分表（当时的），价格是 12 月缓存的雅虎日线；没有联网补。"
             "雅虎的最高价和收盘价按后来的拆股调过、没调分红——条件里的比值不受拆股影响；分红日当天「低于昨收」可能只是除息，上线的规则也一样。")
    o.append("- 条件里的「前 20 个交易日」按每只股票自己有价的交易日数（和上线代码取到的日线一样）；中间停过牌的会跨得更久。缓存里没有最高价的那根用收盘价（上线代码也这样）。")
    o.append("- 买卖都按收盘价成交；上线的规则 15:50 左右看价，这里用收盘价当「现价」。成本只按来回 0.2 个点扣，没有另算冲击。")
    o.append("- 每天一笔、拿 5 天，相邻的笔持有期重叠，同一只还会连着被挑；t 已经取两种里小的，「只算第一天」那一行可以对着看。")
    o.append("- Bartlett 的「5 个交易日以内」原文没说到第几天、权怎么取：开算前定成相隔 1–5 天、权 1 − k/6（Newey-West 5 阶）；另一种读法并排报了。"
             "「同一天够强但没有回调」原文两种读法都报了（全部够强的 / 去掉够格回调的）。只留成交额前 100 名：对照仍是整份名单的平均（另给了对这 100 只的）。")
    o.append("- 同一家公司的两类股（GOOG / GOOGL 之类）各算一只，没有合并。\n")
    o.append(f"怎么重算：`python3 -m hero.research_pullback_shares`（写这一页和同名 .json）、`--check`（从 .json 的逐笔重算这一页）、`--selftest`（造的数据逐条验规则）。"
             f"逐笔在 `research/{DAY}-{NAME}.json` 的 `trades`。\n")
    return "\n".join(o)


def robust_table(rows: dict) -> str:
    tr = rows["trades"]
    return robust.table({"挑中那只 − 同一天平均": robust.summary([(r["date"], r["diff"]) for r in tr], end=LAST),
                         "只看挑中那只自己的 5 天": robust.summary([(r["date"], r["own5"]) for r in tr], end=LAST)})


def run() -> int:
    world = real_world()
    cache = {}

    def highs(y):
        if y not in cache:
            cache[y] = cache_highs(y)
        return cache[y]

    dates = world.dates
    lo = next(i for i, d in enumerate(dates) if d >= FIRST)
    hi = max(i for i, d in enumerate(dates) if d <= LAST)
    doc = json.loads(UNIVERSE.read_text())
    uni = frozenset(doc.get("stocks") or [])
    rows = compute(world, Book(world, highs), lo, hi, uni)
    last_day = dates[-1]
    now = {world.resolve(x, last_day) for x in world.members.at(last_day)}
    meta = {"first": dates[lo], "last": dates[hi], "last_list_day": last_day, "universe_n": len(uni),
            "universe_in_index": len(uni & now), "universe_built": str(doc.get("built_at"))[:10],
            "old_picks": old_picks(world.members), "renames_refused": dict(world.rename_refused),
            "rule": {"mom": MOM, "low": LOW, "high": HIGH, "min_bars": MIN_BARS, "hold": HOLD, "cost": COST, "lags": LAGS}}
    st = stats(rows)
    JSON_PATH.write_text(json.dumps({"meta": meta, "stats": st, **rows}, ensure_ascii=False, indent=0) + "\n")
    MD_PATH.write_text(report(meta, st, robust_table(rows)))
    print(headline(st))
    print(f"wrote {JSON_PATH.name}, {MD_PATH.name}")
    return 0


def same(a, b, path="") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        return [x for k in sorted(set(a) | set(b)) for x in same(a.get(k), b.get(k), f"{path}.{k}")]
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [x for i, (u, v) in enumerate(zip(a, b)) for x in same(u, v, f"{path}[{i}]")]
    if isinstance(a, float) and isinstance(b, (int, float)) and not isinstance(b, bool):
        return [] if math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-15) else [f"{path}: {a} != {b}"]
    return [] if a == b else [f"{path}: {a} != {b}"]


def check() -> int:
    doc = json.loads(JSON_PATH.read_text())
    rows = {k: doc[k] for k in ("trades", "all_qualifying", "mom10", "strong", "top100", "days")}
    st = stats(rows)
    bad = same(st, doc["stats"])
    for r in rows["trades"]:
        if not math.isclose(r["own5"] - r["avg5"], r["diff"], abs_tol=1e-15):
            bad.append(f"{r['date']}: diff is not own5 - avg5")
    if report(doc["meta"], st, robust_table(rows)) != MD_PATH.read_text():
        bad.append("the page is not what the json's rows give")
    for b in bad[:20]:
        print("不一致：", b)
    print(headline(st))
    print("check:", "通过" if not bad else f"{len(bad)} 处不一致")
    return 1 if bad else 0


# ---- made-up data ----
def toy(names: dict[str, tuple[list[float], list[float] | None]], n: int, members=None, adj: dict | None = None):
    """A world of n days. names: sym -> (closes, highs or None); a close of None = no bar that day."""
    base = datetime(2000, 1, 3)
    dates = [(base + timedelta(days=i)).date().isoformat() for i in range(n)]
    rows, highs = {}, {}
    for s, (cl, hh) in names.items():
        a = (adj or {}).get(s, cl)
        rows[s] = [(dates[i], cl[i], 1000.0, a[i]) for i in range(len(cl)) if cl[i] is not None]
        highs[s] = {dates[i]: hh[i] for i in range(len(cl)) if hh and cl[i] is not None and hh[i] is not None}
    mem = members or P.Members([("1999-01-01", frozenset(names))])
    world = P.World(dates, {}, mem, rows_of=lambda y: (rows.get(y), y), splits_of=lambda y: [], renames={}, unusable={}, same={})
    return world, Book(world, lambda y: highs.get(y, {}))


def selftest() -> int:
    fails = []

    def ok(name: str, cond: bool) -> None:
        print(("  ok   " if cond else "  FAIL ") + name)
        if not cond:
            fails.append(name)

    N, T = 70, 60                                   # day T is "today"; bars 0..59 come before it

    def path(spot=97.0, start=70.0, prev=98.0, peak_high=100.0, tail=None):
        """Flat at `start` to day 39, a straight climb to `prev` on day 59 (so cs[-21] = start), one intraday high
        of `peak_high` on day 55, then `spot` today and flat (or `tail`) after."""
        cl = [start] * 40 + [start + (prev - start) * (i + 1) / 20 for i in range(20)]
        cl[59] = prev
        hh = list(cl)
        hh[55] = peak_high
        after = tail or [spot] * (N - T - 1)
        return cl + [spot] + after, hh + [spot] + list(after)

    flat = ([50.0] * N, None)

    def quals(names, t=T, **kw):
        world, book = toy(names, N, **kw)
        return scan_day(world, book, t), world, book

    s, world, book = quals({"S": path(), "F": flat})
    ok("a strong name 3% under its 20-day intraday high, on a down day, passes (dip = -3% counts)",
       [q[1] for q in s["qual"]] == ["S"] and abs(s["qual"][0][0] + 0.03) < 1e-12)
    ok("dip = -10% counts too", [q[1] for q in quals({"S": path(spot=90.0), "F": flat})[0]["qual"]] == ["S"])
    ok("2.9% under the high does not pass", not quals({"S": path(spot=97.1), "F": flat})[0]["qual"])
    ok("10.1% under the high does not pass", not quals({"S": path(spot=89.9), "F": flat})[0]["qual"])
    ok("up 19.9% over the 20 sessions does not pass (and passes the 10% version)",
       (lambda r: not r["qual"] and [q[1] for q in r["qual_alt"]] == ["S"])(quals({"S": path(start=98.0 / 1.199), "F": flat})[0]))
    ok("up 9% does not pass the 10% version either", not quals({"S": path(start=98.0 / 1.09, spot=97.0), "F": flat})[0]["qual_alt"])
    # the high that counts is the intraday one: closes never above 98, so against closes the dip would be -1%
    ok("the 20-day high is the intraday high, not the highest close",
       not quals({"S": path(peak_high=98.0), "F": flat})[0]["qual"] and bool(s["qual"]))
    p = path()
    p[1][39] = 500.0                                 # a high 21 bars back: outside the last 20
    ok("a high 21 sessions back is not in the 20-day high", bool(quals({"S": p, "F": flat})[0]["qual"]))
    p = path()
    p[1][T] = 500.0                                  # today's own high
    ok("today's high is not in the 20-day high (yesterday is the last day)", bool(quals({"S": p, "F": flat})[0]["qual"]))
    ok("not under yesterday's close: does not pass", not quals({"S": path(prev=96.0, spot=97.0), "F": flat})[0]["qual"])
    ok("equal to yesterday's close: does not pass", not quals({"S": path(prev=97.0, spot=97.0), "F": flat})[0]["qual"])
    # under the 50-day mean: 30 old bars at 200 pull the mean up to about 150
    cl, hh = path()
    for i in range(10, 39):
        cl[i] = hh[i] = 200.0
    ok("at or under the 50-day mean does not pass", not quals({"S": (cl, hh), "F": flat})[0]["qual"])
    cl2 = list(cl)
    cl2[9] = 10000.0                                 # the 51st bar back: outside the mean
    ok("the 50-day mean uses the 50 bars up to yesterday only", quals({"S": path(), "F": flat})[0]["qual"] ==
       quals({"S": ((lambda c: c[:9] + [10000.0] + c[10:])(path()[0]), path()[1]), "F": flat})[0]["qual"])
    # momentum reads yesterday and 21 bars back, not today
    c3, h3 = path()
    c3[39] = 98.0 / 1.1                              # cs[-21] moved up: mom = 10%
    ok("the gain is yesterday's close over the close 20 sessions before it", not quals({"S": (c3, h3), "F": flat})[0]["qual"])
    # nothing after today changes what passes today
    a = quals({"S": path(), "D": path(spot=92.0), "F": flat})[0]
    b = quals({"S": path(tail=[300.0] * 9), "D": path(spot=92.0, tail=[1.0] * 9), "F": flat})[0]
    ok("prices after today do not change today's pick", a["qual"] == b["qual"] and a["top"] == b["top"])
    ok("of two that pass, the deeper pullback is first", [q[1] for q in a["qual"]] == ["D", "S"])
    # fewer than 51 bars before today: not on the list at all
    short = ([None] * 10 + path()[0][10:], [None] * 10 + path()[1][10:])
    r = quals({"S": short, "F": flat})[0]
    ok("a name with 50 closes before today is not on the list (neither picked nor in the mean)", r["cands"] == ["F"] and r["short"] == 1)
    short2 = ([None] * 9 + path()[0][9:], [None] * 9 + path()[1][9:])
    ok("51 closes are enough", quals({"S": short2, "F": flat})[0]["cands"] == ["F", "S"])
    # a bar without a high uses its close
    ok("a bar without a high uses its close", not quals({"S": (path()[0], [None] * N), "F": flat})[0]["qual"])
    # five sessions, the mean of the list, a name that stops trading
    tail = [97.0 * (1 + 0.01 * (i + 1)) for i in range(9)]           # +1 point of 97 a day
    gone = ([50.0] * (T + 1) + [55.0, 60.0] + [None] * (N - T - 3), None)
    world, book = toy({"S": path(tail=tail), "F": flat, "G": gone}, N)
    rows = compute(world, book, T, T)
    tr = rows["trades"]
    ok("one pick, held five sessions: close t+5 over close t", len(tr) == 1 and tr[0]["sym"] == "S" and abs(tr[0]["own5"] - 0.05) < 1e-12)
    ok("a name that stops trading keeps its last price; the mean is over the whole list",
       abs(tr[0]["avg5"] - (0.05 + 0.0 + 0.2) / 3) < 1e-12 and abs(tr[0]["diff"] - (0.05 - 0.25 / 3)) < 1e-12)
    ok("bought a day later: close t+6 over close t+1", abs(tr[0]["late_own5"] - (97.0 * 1.06 / (97.0 * 1.01) - 1)) < 1e-12 and
       abs(tr[0]["late_avg5"] - ((97.0 * 1.06 / (97.0 * 1.01) - 1) + 0 + (60 / 55 - 1)) / 3) < 1e-12)
    # returns use the adjusted close, the conditions the unadjusted one
    cl, hh = path(tail=[97.0] * 9)
    adj = [c * 0.5 for c in cl[:T + 3]] + [c * 1.0 for c in cl[T + 3:]]
    world, book = toy({"S": (cl, hh), "F": flat}, N, adj={"S": adj})
    tr = compute(world, book, T, T)["trades"]
    ok("the return is on the adjusted close", len(tr) == 1 and abs(tr[0]["own5"] - 1.0) < 1e-12)
    # no pick that day: no row; and days are their own rows
    world, book = toy({"S": path(), "F": flat}, N)
    rows = compute(world, book, T - 2, T + 2)
    ok("a day without a name that passes is no trade (not a zero)", [r["date"] for r in rows["trades"]] == [world.dates[T]] and len(rows["days"]) == 5)
    # the list is the list of that day
    mem = P.Members([("1999-01-01", frozenset({"F"})), (world.dates[T + 1], frozenset({"F", "S"}))])
    world, book = toy({"S": path(), "F": flat}, N, members=mem)
    ok("a name that joins the list tomorrow is not picked today", not compute(world, book, T, T)["trades"])
    # the most traded: volume x close up to yesterday
    ok("the most-traded set is ranked on data up to yesterday", s["top"] == {"S", "F"})
    # the two t values
    xs = [0.01, 0.03, -0.02, 0.04, 0.00, 0.02]
    m, sd = mean(xs), statistics.stdev(xs)
    ok("independent t = mean / (sd / sqrt n)", abs(t_indep(xs)[0] - m / (sd / math.sqrt(6))) < 1e-12)
    ok("Bartlett t = the independent one when no two buys are within 5 sessions",
       abs(t_bartlett(xs, [0, 6, 12, 18, 24, 30])[0] - t_indep(xs)[0]) < 1e-12)
    e = [x - m for x in xs]
    by_hand = sum(v * v for v in e) + 2 * ((1 - 1 / 6) * e[0] * e[1] + (1 - 5 / 6) * e[1] * e[2])
    ok("Bartlett weights 1 - k/6 for buys 1..5 sessions apart, nothing at 6",
       abs(t_bartlett(xs, [0, 1, 6, 12, 18, 24])[1] - math.sqrt(by_hand / 5 / 6)) < 1e-15)
    same_sign = [0.01, 0.012, 0.011, 0.013, -0.02, -0.021, -0.019, -0.022]
    ok("overlapping trades that move together give a smaller t", abs(t_bartlett(same_sign, list(range(8)))[0]) < abs(t_indep(same_sign)[0]) or mean(same_sign) == 0)
    # consecutive picks of one name
    fake = {"trades": [{"date": f"202{0 if i < 3 else 2}-01-0{i + 1}", "t": t, "sym": y, "diff": d, "own5": d, "avg5": 0.0, "late_diff": d,
                        "left_later": False, "in_universe": False, "in_top": True}
                       for i, (t, y, d) in enumerate([(1, "A", 0.01), (2, "A", 0.02), (3, "B", 0.03), (5, "B", 0.04), (6, "B", 0.05)])],
            "all_qualifying": [{"date": "2020-01-01", "n": 2, "diff": 0.01}], "mom10": [{"date": "2020-01-01", "sym": "A", "diff": 0.01}],
            "strong": [{"date": "2020-01-01", "n": 2, "diff": 0.01, "n_rest": 0, "diff_rest": None}],
            "top100": [{"date": "2020-01-01", "sym": "A", "diff": 0.01, "diff_top": 0.0}],
            "days": [{"date": "2020-01-01", "n_mem": 4, "no_price": 1, "short": 0, "n_list": 3, "n_qual": 1, "n_qual_uni": 0}]}
    st = stats(fake)
    ok("a name picked on consecutive sessions counts once (a gap starts a new run)",
       st["firsts"]["n"] == 3 and abs(st["firsts"]["mean"] - (0.01 + 0.03 + 0.04) / 3) < 1e-12)
    ok("the cost is taken off before the t, not before the two segment means",
       abs(st["net_mean"] - (st["all"]["mean"] - COST)) < 1e-15 and abs(st["seg1"]["mean"] - 0.02) < 1e-15 and abs(st["seg2"]["mean"] - 0.045) < 1e-15)
    ok("missing share by month", abs(st["missing"]["mean_no_price"] - 0.25) < 1e-15)
    print("selftest:", "通过" if not fails else f"{len(fails)} 条没过")
    return 1 if fails else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--selftest" in args:
        return selftest()
    if "--check" in args:
        return check()
    return run()


if __name__ == "__main__":
    sys.exit(main())
