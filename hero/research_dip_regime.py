"""Daily experiment 12 (12-16 evening, to-do 25): the call-buying ledgers when SPY sits under its 200-day average.

Question: dipweek, dipweek-hold, dipweek-take, bounce and pullback all buy calls. Should they sit out when SPY closed
under its 200-day average the day before? Answered from the per-trade histories saved before each went live (real
option prices, 2024-02 on). Exploration only (a lead): no network, no orders, no config, nothing but this file and
research/2026-12-17-dip-regime.{md,json} is written.

Data, all local:
  dipweek x3   hero.goal.PRIORS (research/2026-10-23-dip-week-broad.json): the day's biggest gap-down, 3% out and at
               the money each read once, the exit of the ledger (trail2 / d5 / take2).
  pullback     research/2026-10-23-pullback.json: the cell the ledger's rule trades (docs/sleeves-plan.md, 10-23) --
               20 sessions' run of 20%+, a down day, the call 8 to 12 days out, the deepest pullback of the day, at the
               money (pullback-500) and 3% out (pullback-1000) each read once, exit trail2.
  bounce       research/2026-10-26-bounce.json: the flushed-sector bounce days ("bounce1"), the name furthest above its
               own open at 10:00 and at least 1% up, the call 0.6% out, sold 15:50 ("d0"). One trade a day: the two
               ledgers differ in stake only.
  Costs: every `res` in the three files already holds 5% paid on the way in and 5% less on the way out (the option's
  mark * 1.05 in, * 0.95 out). Nothing is charged again here.
  SPY          data/daybook/spy.json cards: close `c`; the 200-day average is the mean of the last 200 `c` up to and
               including that day, so close and average share one column.
  live         journal-s500/sleeves.json (real) and sleeves_plan.json (plan), closed trades, by the day each opened.

The reading, written in notes/experiments.md (to-do 25 and the 12-16 evening row) before this ran, applied as written:
  each trade goes by SPY's close on the session BEFORE its entry day against the 200-close average up to that session
  (close equal to the average counts as above). The judged string is what the ledger would really trade: a method
  whose real ledgers carry `min_vol` in config/s500.json is first cut to the days SPY's 20-day realised vol, known the
  evening before, was at or over it (the engine's own formula, sleeve_rules.realized_vol); the other string is shown
  beside it as description. Per method, never pooled:
    "线下不做"      below-mean <= 0 and above-mean - below-mean >= 0.10 and both groups >= 20 distinct entry days
    "不是环境的事"  below-mean > 0
    "量不了"        either group under 20 distinct entry days
    otherwise      "没过线，不动"
  Where "量不了" and "不是环境的事" both hold (a positive below-group on too few days) the class is "量不了" and the
  other is noted: both mean "leave it". The lines (200 days, 10 points, 20 days) are not moved.
Description only, no line, no conclusion: the same split on the 20-day average (the card's `above20`), and the live
trades since 10-12 (real and plan apart) on the same 200-day line.

Run: python3 -m hero.research_dip_regime   (prints the report; a re-run writes the same two files byte for byte)
"""

from __future__ import annotations

import json
import statistics
import sys
from datetime import date
from pathlib import Path

from hero import goal, robust

ROOT = Path(__file__).resolve().parent.parent
NAME = "2026-12-17-dip-regime"     # fixed file name, so a re-run overwrites the same two files
MA, GAP, MIN_DAYS = 200, 0.10, 20  # the three lines of the reading; not to be moved
VOL_N = 20                         # sleeve_rules.realized_vol: the last 20 close-to-close moves
LIVE_FROM, LIVE_TO = "2026-10-12", "2026-12-16"   # the live part stops at a fixed day, so a re-run on a later journal prints the same
METHODS = ("dipweek", "dipweek-hold", "dipweek-take", "pullback", "bounce")
TITLE = {"dipweek": "抄底给一周 · 翻倍后回撤 40% 卖", "dipweek-hold": "抄底给一周 · 拿到第 5 天", "dipweek-take": "抄底给一周 · 2 倍止盈",
         "pullback": "强势股回调", "bounce": "板块反弹日龙头"}
SOURCE = {"dipweek": "research/2026-10-23-dip-week-broad.json", "dipweek-hold": "research/2026-10-23-dip-week-broad.json",
          "dipweek-take": "research/2026-10-23-dip-week-broad.json", "pullback": "research/2026-10-23-pullback.json",
          "bounce": "research/2026-10-26-bounce.json"}
MATCH = {
    "dipweek": "`hero.goal.PRIORS[\"dipweek\"]`：每天低开最多的一只，价外 3% 和平值各读一遍，出场 trail2（翻倍后回撤 40%，否则第 5 天）。",
    "dipweek-hold": "`hero.goal.PRIORS[\"dipweek-hold\"]`：同一只，价外 3% 和平值各读一遍，出场 d5（第 5 天收盘）。",
    "dipweek-take": "`hero.goal.PRIORS[\"dipweek-take\"]`：同一只，平值和价外 3% 各读一遍，出场 take2（2 倍止盈，否则第 5 天）。",
    "pullback": "回测的逐笔里取账本那一格：前 20 天涨 ≥20%、当天收阴、到期 8–12 天，每天回调最深的一只，平值（`pullback-500`）和价外 3%"
                "（`pullback-1000`）各读一遍，出场 trail2。",
    "bounce": "回测的 bounce1 组（SMH 前 1–3 天跌 ≥5%、10:00 离开盘 ≥1%）里，自己 10:00 离开盘涨得最多且 ≥1% 的那只，价外 0.6%，"
              "15:50 卖（d0）。两本账只是押多少不同，一天算一笔。",
}
DIFF = {
    "dipweek": "回测按收盘价进、按期权每天的收盘价卖（账本 15:50 进，盘中触发回撤卖）；回测没有「价差 ≤10%」「买得起一张」两道筛，"
               "被筛掉时账本会换下一只，回测只取低开最多的那只；回测的股票池是今天的 100 只加 28 只（事后的名单）。",
    "dipweek-hold": "同上；出场是第 5 天收盘，和账本（第 5 天 15:50）最接近。",
    "dipweek-take": "同上；2 倍止盈在回测里按每天收盘价看，账本是盘中挂单，回测会漏掉盘中碰到 2 倍又回落的。",
    "pullback": "回测的事件是「涨 ≥10% 的回调，每只票 5 个交易日内只记一次」，再从里面取涨 ≥20% 的，所以账本会做、但 5 天内已记过一次的"
                "那几天回测里没有；回测先取最近的 5–12 天到期再留下 8–12 天的，账本直接找 8–12 天的；没有价差和买得起两道筛；"
                "按期权每天收盘价卖。这一格是约 30 种切法里挑出来的最好一格，天然偏乐观。",
    "bounce": "回测按 10:00 那根分钟线的收盘价进（账本 10:00–10:15 之间按卖价进）；没有「价差 ≤15%」和买得起两道筛；"
              "到期日是回测当时能查到的最近一个（早期没有日权的名字是周权）。",
}


def pct(x, digits: int = 0) -> str:
    return "—" if x is None else f"{x:+.{digits}%}"


def usd(x: float) -> str:
    return f"{'-' if x < 0 else '+'}${abs(x):,.0f}"


class Spy:
    """SPY's daily cards, read only as of the session before an entry day."""

    def __init__(self, cards: list[dict]):
        self.days = [c["day"] for c in cards]
        self.c = [float(c["c"]) for c in cards]
        self.cards = cards
        self.at = {d: i for i, d in enumerate(self.days)}

    def before(self, day: str) -> int | None:
        """Index of the last session strictly before `day` (the entry day itself is never read for the close)."""
        i = self.at.get(day)
        if i is None:                       # not a session on file: the last one before it
            i = next((k for k in range(len(self.days) - 1, -1, -1) if self.days[k] < day), -1) + 1
        return i - 1 if i >= 1 else None

    def above(self, day: str, n: int = MA) -> bool | None:
        """The close of the session before `day` against the mean of the n closes up to and including it."""
        p = self.before(day)
        if p is None or p + 1 < n:
            return None
        return self.c[p] >= statistics.mean(self.c[p + 1 - n:p + 1])

    def line(self, day: str, n: int = MA) -> tuple[str, float, float] | None:
        p = self.before(day)
        if p is None or p + 1 < n:
            return None
        return self.days[p], self.c[p], statistics.mean(self.c[p + 1 - n:p + 1])

    def vol(self, day: str) -> float | None:
        """sleeve_rules.realized_vol as the engine reads it on `day`: completed closes only (before `day`), the last
        20 simple close-to-close moves, population standard deviation, annualised by 252 ** 0.5."""
        p = self.before(day)
        if p is None or p < VOL_N:
            return None
        xs = self.c[p - VOL_N:p + 1]
        return statistics.pstdev([xs[k] / xs[k - 1] - 1 for k in range(1, len(xs))]) * 252 ** 0.5

    def card(self, day: str) -> dict | None:
        """The card of `day`: its `above20` and `rv20` are built from the closes before that day (hero/daybook.py:
        pc >= mean of the 20 closes up to the prior session; log moves of the 21 closes before the day)."""
        i = self.at.get(day)
        return self.cards[i] if i is not None else None


def dte(r: dict) -> int:
    return (date.fromisoformat(r["expiry"]) - date.fromisoformat(r["day"])).days


def top(rows: list[dict], rank, value) -> list[tuple[str, float]]:
    """One trade a day: the row the ledger would have picked."""
    by: dict[str, dict] = {}
    for r in rows:
        if value(r) is not None and (r["day"] not in by or rank(r) > rank(by[r["day"]])):
            by[r["day"]] = r
    return [(d, value(by[d])) for d in sorted(by)]


def pullback(rep: dict) -> tuple[list[tuple[str, float]], dict]:
    """The cell of docs/sleeves-plan.md (10-23): a 20%+ run, a down day, the call 8 to 12 days out; the deepest
    pullback of the day, at the money and 3% out each read once (the two ledgers), exit trail2."""
    out, check = [], {}
    for leg in ("atm", "otm3"):
        cell = [r for r in rep["rows"] if r.get("leg") == leg and r["mom"] >= 0.20 and not r["up_day"] and 8 <= dte(r) <= 12]
        v = [r["res"]["trail2"] for r in cell if (r.get("res") or {}).get("trail2") is not None]
        check[leg] = {"events": len(cell), "mean_all_events": statistics.mean(v) if v else None}
        out += top(cell, lambda r: -r["from_high"], lambda r: (r.get("res") or {}).get("trail2"))
    return out, check


def bounce(rep: dict) -> tuple[list[tuple[str, float]], dict]:
    """The ledger's pick on a flushed-sector bounce day: the name furthest above its own open at 10:00, 1% or more."""
    cell = [r for r in rep["rows"] if r.get("leg") == "otm06" and "bounce1" in r["groups"] and (r.get("u10") or 0) >= 0.01]
    days = sorted({r["day"] for r in rep["rows"] if "bounce1" in r["groups"]})
    picks = top(cell, lambda r: r["u10"], lambda r: (r.get("res") or {}).get("d0"))
    return picks, {"signal_days": len(days), "rows_own_1pct": len(cell), "days_traded": len(picks)}


def histories() -> dict[str, dict]:
    """method -> {"rows": [(entry day, result per $1 after 5% a side)], "end": the study's last day, "check": ...}."""
    cache: dict[str, dict] = {}

    def doc(rel: str) -> dict:
        if rel not in cache:
            cache[rel] = json.loads((ROOT / rel).read_text())
        return cache[rel]

    out = {}
    for m in METHODS:
        rep = doc(SOURCE[m])
        if m in goal.PRIORS:
            rel, read, _ = goal.PRIORS[m]
            assert rel == SOURCE[m]
            rows, check = [(d, r) for d, r in read(rep) if r is not None], {}
        else:
            rows, check = pullback(rep) if m == "pullback" else bounce(rep)
        out[m] = {"rows": sorted(rows), "end": rep["end"], "start": rep["start"], "check": check}
    return out


def gated_methods() -> dict[str, float | None]:
    """method -> the `min_vol` its real (not plan-only) ledgers carry in config/s500.json, None when they carry none."""
    out: dict[str, float | None] = {}
    seen: list[dict] = []

    def walk(x):
        if isinstance(x, dict):
            if "id" in x and "kind" in x:
                seen.append(x)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(json.loads((ROOT / "config" / "s500.json").read_text())["sleeves"])
    for m in METHODS:
        real = [s for s in seen if goal.method(s["id"]) == m and not s.get("plan_only")]
        vols = {s.get("min_vol") for s in real}
        assert real and len(vols) == 1, (m, vols)      # the real ledgers of a method agree
        out[m] = vols.pop()
    return out


def stats(xs: list[tuple[str, float]], end: str) -> dict | None:
    """One group: trades, distinct entry days, and robust.summary (mean, without the best 3, median, years, ...)."""
    if not xs:
        return None
    s = robust.summary(xs, end=end)
    days = sorted({d for d, _ in xs})
    months: dict[str, int] = {}
    for d in days:
        months[d[:7]] = months.get(d[:7], 0) + 1
    return {"n": s["n"], "days": len(days), "mean": s["mean"], "median": s["median"], "trim": s["trim"], "win": s["win"],
            "years": {y: [m, n] for y, (m, n) in s["years"].items()}, "recent": list(s["recent"]) if s["recent"] else None,
            "costly": s["costly"], "flags": s["flags"], "first": days[0], "last": days[-1], "months": months}


def verdict(above: dict | None, below: dict | None) -> dict:
    """The reading as written; see the module docstring for the one overlap."""
    few = [name for name, g in (("上方", above), ("下方", below)) if not g or g["days"] < MIN_DAYS]
    pos = bool(below) and below["mean"] > 0
    diff = above["mean"] - below["mean"] if above and below else None
    if few:
        cls = "量不了"
    elif pos:
        cls = "不是环境的事"
    elif diff >= GAP:
        cls = "线下不做"
    else:
        cls = "没过线，不动"
    return {"class": cls, "few": few, "below_positive": pos if below else None, "above_minus_below": diff}


def split(xs: list[tuple[str, float]], side, end: str) -> dict:
    a = [(d, r) for d, r in xs if side(d) is True]
    b = [(d, r) for d, r in xs if side(d) is False]
    return {"all": stats(xs, end), "above": stats(a, end), "below": stats(b, end), "unknown": sum(side(d) is None for d, _ in xs)}


def live(spy: Spy) -> dict:
    """The five methods' closed trades since 10-12, real and plan apart, by the 200-day line the day before each opened."""
    out = {m: {"real": {"above": [], "below": []}, "plan": {"above": [], "below": []}, "open_real": 0, "open_plan": 0, "ledgers": {}} for m in METHODS}
    for fname in ("sleeves.json", "sleeves_plan.json"):
        path = ROOT / "journal-s500" / fname
        if not path.exists():
            continue
        for sid, s in json.loads(path.read_text()).get("sleeves", {}).items():
            m = goal.method(sid)
            if m not in out:
                continue
            for c in s.get("open", []) + s.get("closed", []):
                paid, day = float(c.get("paid") or 0), str(c.get("opened") or "")[:10]
                if paid <= 0 or not (LIVE_FROM <= day <= LIVE_TO):
                    continue
                kind = "plan" if fname != "sleeves.json" or c.get("sim") else "real"
                if not c.get("closed") or str(c["closed"])[:10] > LIVE_TO:        # still open on LIVE_TO: counted, not scored
                    out[m][f"open_{kind}"] += 1
                    continue
                up = spy.above(day)
                if up is None:
                    continue
                out[m][kind]["above" if up else "below"].append({"ledger": sid, "day": day, "paid": paid, "got": float(c.get("proceeds") or 0)})
                key = f"{sid}（{'演算' if kind == 'plan' else '真单'}）"
                out[m]["ledgers"][key] = out[m]["ledgers"].get(key, 0) + 1
    res = {}
    for m, v in out.items():
        res[m] = {"open_real": v["open_real"], "open_plan": v["open_plan"], "ledgers": dict(sorted(v["ledgers"].items()))}
        for kind in ("real", "plan"):
            for g in ("above", "below"):
                ts = v[kind][g]
                res[m][f"{kind}_{g}"] = None if not ts else {
                    "n": len(ts), "days": len({t["day"] for t in ts}), "paid": sum(t["paid"] for t in ts),
                    "pnl": sum(t["got"] - t["paid"] for t in ts), "mean": statistics.mean(t["got"] / t["paid"] - 1 for t in ts),
                    "first": min(t["day"] for t in ts), "last": max(t["day"] for t in ts)}
    return res


def below_spells(spy: Spy, start: str, end: str) -> list[dict]:
    """Runs of entry days in [start, end] whose prior session closed under the 200-day average."""
    out, run = [], None
    for d in spy.days:
        if not (start <= d <= end):
            continue
        if spy.above(d) is False:
            if run is None:
                run = {"first": d, "last": d, "days": 0}
                out.append(run)
            run["last"], run["days"] = d, run["days"] + 1
        else:
            run = None
    return out


def run() -> dict:
    cards = [c for c in json.loads((ROOT / "data" / "daybook" / "spy.json").read_text())["cards"] if c["day"] <= LIVE_TO]
    spy = Spy(cards)
    hist, vols = histories(), gated_methods()
    lo = next(v for v in vols.values() if v is not None)          # the one threshold in use (0.103)
    assert all(v in (None, lo) for v in vols.values())
    start, end = min(h["start"] for h in hist.values()), max(h["end"] for h in hist.values())
    sessions = [d for d in spy.days if start <= d <= end]
    rep = {"name": NAME, "lines": {"ma": MA, "gap": GAP, "min_days": MIN_DAYS, "min_vol": lo}, "spy": {
        "first_card": spy.days[0], "last_card": spy.days[-1], "sessions": len(sessions),
        "sessions_below": sum(spy.above(d) is False for d in sessions),
        "sessions_below_and_vol_ok": sum(spy.above(d) is False and (spy.vol(d) is None or spy.vol(d) >= lo) for d in sessions),
        "sessions_vol_ok": sum(spy.vol(d) is None or spy.vol(d) >= lo for d in sessions),
        "spells": below_spells(spy, start, end), "window": [start, end]}, "methods": {}}
    # the card's rv20 (log moves) against the engine's formula (simple moves), on every entry day used
    used = sorted({d for h in hist.values() for d, _ in h["rows"]})
    pairs = [(spy.vol(d), (spy.card(d) or {}).get("rv20")) for d in used]
    pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
    rep["vol_check"] = {"entry_days": len(used), "compared": len(pairs), "max_abs_diff": max(abs(a - b) for a, b in pairs),
                        "side_flips": sum((a >= lo) != (b >= lo) for a, b in pairs)}
    a20 = [(spy.above(d, 20), (spy.card(d) or {}).get("above20")) for d in used]
    rep["above20_check"] = {"compared": sum(b is not None for _, b in a20), "disagree": sum(a != b for a, b in a20 if b is not None)}
    for m in METHODS:
        h = hist[m]
        rows, e = h["rows"], h["end"]
        ok = lambda d: spy.vol(d) is None or spy.vol(d) >= lo     # no data: the engine trades
        gated = [(d, r) for d, r in rows if ok(d)]
        judged_key = "gated" if vols[m] is not None else "plain"
        strings = {"plain": rows, "gated": gated}
        cut = {k: split(v, spy.above, e) for k, v in strings.items()}
        judged = strings[judged_key]
        rep["methods"][m] = {
            "title": TITLE[m], "source": SOURCE[m], "match": MATCH[m], "differs": DIFF[m], "check": h["check"],
            "min_vol_in_config": vols[m], "judged": judged_key, "end": e, "start": h["start"],
            "ma200": cut, "verdict": verdict(cut[judged_key]["above"], cut[judged_key]["below"]),
            "verdict_other_string": verdict(cut["plain" if judged_key == "gated" else "gated"]["above"],
                                            cut["plain" if judged_key == "gated" else "gated"]["below"]),
            "below_days": sorted({d for d, _ in judged if spy.above(d) is False}),
            # description only: the 20-day average as the card of the entry day has it (prior close against the 20
            # closes up to the prior session), and the literal other reading (the card of the session before)
            "ma20": split(judged, lambda d: (spy.card(d) or {}).get("above20"), e),
            "ma20_card_before": split(judged, lambda d: spy.cards[spy.before(d)].get("above20") if spy.before(d) is not None else None, e),
        }
    rep["live"] = live(spy)
    last = spy.line(spy.days[-1])
    rep["spy"]["latest"] = {"entry_day": spy.days[-1], "prior_day": last[0], "close": last[1], "ma200": last[2], "above": last[1] >= last[2]}
    rep["spy"]["live_sessions"] = {"n": sum(d >= LIVE_FROM for d in spy.days),
                                   "below": sum(spy.above(d) is False for d in spy.days if d >= LIVE_FROM)}
    return clean(rep)


def clean(x):
    """Round every float so the JSON is stable and readable."""
    if isinstance(x, float):
        return round(x, 4)
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    return x


def row(label: str, g: dict | None) -> str:
    if not g:
        return f"| {label} | 0 | 0 | — | — | — | — | — | — | 没有成交 |"
    yrs = "、".join(f"{y} {pct(m)}（{n}）" for y, (m, n) in g["years"].items())
    rec = f"{pct(g['recent'][0])}（{g['recent'][1]}）" if g["recent"] else "—"
    return (f"| {label} | {g['n']} | {g['days']} | {pct(g['mean'], 1)} | {pct(g['median'])} | {pct(g['trim'], 1)} | {yrs} | {rec} | "
            f"{pct(g['costly'], 1)} | {'；'.join(g['flags']) or '—'} |")


HEAD = ["| 做法 · 那一串 · 组 | 笔数 | 进场日 | 每 $1 平均 | 中位数 | 去掉最好 3 笔 | 各年份（笔数） | 最近 3 个月 | 再多付 5% 成本 | 提醒 |",
        "|---|---|---|---|---|---|---|---|---|---|"]


def months(g: dict | None) -> str:
    return "没有" if not g else "、".join(f"{k}（{n} 天）" for k, n in g["months"].items())


def conclusion(m: str, w: dict) -> str:
    v, cut = w["verdict"], w["ma200"][w["judged"]]
    a, b = cut["above"], cut["below"]
    what = "过了波动门槛的那一串" if w["judged"] == "gated" else "不筛波动的那一串（实盘账本不挂门槛）"
    nums = (f"上方 {a['n']} 笔 / {a['days']} 天，每 $1 {pct(a['mean'], 1)}" if a else "上方没有成交") + "；" + \
           (f"下方 {b['n']} 笔 / {b['days']} 天，每 $1 {pct(b['mean'], 1)}" if b else "下方没有成交")
    if v["above_minus_below"] is not None:
        d = v["above_minus_below"] * 100
        nums += f"；下方比上方{'低' if d >= 0 else '高'} {abs(d):.1f} 个点"
    tail = ""
    if v["class"] == "量不了":
        tail = f"{'、'.join(v['few'])}那组不到 {MIN_DAYS} 个进场日。" + ("下方那组平均是正的，但天数不够，不能当成「不是环境的事」。" if v["below_positive"] else "")
    elif v["class"] == "不是环境的事":
        tail = "下方那组平均为正。"
    elif v["class"] == "线下不做":
        tail = f"下方 ≤ 0、比上方低 {GAP * 100:.0f} 个点以上、两组都够 {MIN_DAYS} 天。"
    else:
        tail = "下方 ≤ 0，但没比上方低到 10 个点，两组都够数。"
    return f"- **`{m}`（{w['title']}）：{v['class']}。**判定用{what}：{nums}。{tail}"


def report(rep: dict) -> str:
    L, S, ms = rep["lines"], rep["spy"], rep["methods"]
    out = [f"# 买看涨的几本账：SPY 在 200 日线下方是不是不该做（每日实验 12，线索）2026-12-17", "",
           "**探索档，线索。**只报，不改任何账本、`config/`。题目和读法在算之前写进了 `notes/experiments.md`（待做 25、「12-16 晚」那一行），照写的用，没有改。"
           f"脚本 `hero/research_dip_regime.py`，不联网，重跑结果一样。", "",
           "## 问题", "",
           "抄底三种（`dipweek`、`dipweek-hold`、`dipweek-take`）、`bounce`、`pullback` 都是买看涨。进场前一天 SPY 收在 200 日均线下方的时候，这几种做法是不是不该做？"
           "用各自上线前存下的长历史逐笔成交（真实期权价，2024-02 起）答，五种各判一次。", "",
           "## 结论（按写死的读法）", ""]
    out += [conclusion(m, w) for m, w in ms.items()]
    classes = {w["verdict"]["class"] for w in ms.values()}
    out += ["", "没有一种做法落在「线下不做」，按读法这一晚不改任何进场条件：抄底三种恢复真单时不带这个开关；`pullback`、`bounce` 量不了、不动，"
            "按待做 25 写的，周六把这几本的真单按线上 / 线下分开报。" if "线下不做" not in classes else
            "落在「线下不做」的做法见上；改不改规则由主对话按读法办，这个脚本不改。"]
    sp = "；".join(f"{s['first']} 到 {s['last']}（{s['days']} 个进场日）" for s in S["spells"]) or "没有"
    out += ["", f"回测这段（{S['window'][0]} 到 {S['window'][1]}，{S['sessions']} 个交易日）里，前一天收在 200 日线下方的进场日一共 {S['sessions_below']} 个"
            f"（其中 20 日波动 ≥ {L['min_vol']:.1%} 的 {S['sessions_below_and_vol_ok']} 个），分成这几段：{sp}。"
            f"所以「下方」那组说的就是这 {len(S['spells'])} 段行情（2025 年春天那一次分成了前后两段），不是很多次互不相干的线下；每一段都在两个月之内回到了线上，样本里没有跌下去几个月不回头的。", "",
            "## 数据和怎么对上的", "",
            f"- SPY：`data/daybook/spy.json` 的收盘 `c`（{S['first_card']} 起）。200 日均线 = 到那天为止（含那天）200 个 `c` 的平均；"
            "每一笔看的是**进场日前一个交易日**的收盘对那一天的均线，进场当天和之后的收盘没有用到。收盘等于均线算上方。",
            f"- 波动门槛：照引擎 `sleeve_rules.realized_vol` 的算法自己从 `c` 算——只用进场日之前已经收完的收盘，最近 20 个日涨跌（简单收益率）的总体标准差 × √252，≥ {L['min_vol']:.1%} 才做；没有数据时引擎照做。"
            f"档案里的 `rv20` 是同一个窗口（那张卡之前的 21 个收盘），只是用对数收益率：在用到的 {rep['vol_check']['compared']} 个进场日上两者最大差 {rep['vol_check']['max_abs_diff']:.4f}，"
            f"落在 {L['min_vol']:.1%} 两边不同的有 {rep['vol_check']['side_flips']} 天。判定用的是照引擎算的那个。",
            "- 成本：三份回测的 `res` 都已经是「买入多付 5%、卖出少拿 5%」之后的每 $1 收益（期权价 ×1.05 买、×0.95 卖），这里没有再扣。表里「再多付 5% 成本」是 `robust.py` 另加的一档，只作检查。",
            "- 判定用哪一串：`config/s500.json` 里实盘账本带 `min_vol` 的（抄底三种）先按门槛筛；`pullback`、`bounce` 的实盘账本不挂门槛，判定用不筛的那一串。另一串并排给，只作描述。", ""]
    out += ["| 做法 | 数据 | 怎么取的那一格 | 和账本规则差在哪 |", "|---|---|---|---|"]
    out += [f"| `{m}` | `{w['source']}` | {w['match']} | {w['differs']} |" for m, w in ms.items()]
    pb, bc = ms["pullback"]["check"], ms["bounce"]["check"]
    out += ["", f"对上的证据：`pullback` 那一格平值有 {pb['atm']['events']} 个事件、每 $1 {pct(pb['atm']['mean_all_events'], 1)}（`docs/sleeves-plan.md` 写的是 485 次、+23%），"
            f"价外 3% {pb['otm3']['events']} 个、{pct(pb['otm3']['mean_all_events'], 1)}（账本说明写 +39%）；每天只取回调最深的一只之后是下表的笔数。"
            f"`bounce` 的信号日 {bc['signal_days']} 个（文档写 10 个），自己也涨 ≥1% 的行 {bc['rows_own_1pct']} 笔（文档 33 笔），每天取一只之后 {bc['days_traded']} 天有成交"
            "（其余的信号日没有一只自己涨 ≥1% 且查得到期权价的）。抄底三种和 12-08 实验 4 用的是同一串（1,123 笔、565 天）。", "",
            "## 结果表（200 日线；粗体是判定用的那一串）", ""] + HEAD
    for m, w in ms.items():
        for key, label in (("gated", f"波动 ≥ {L['min_vol']:.1%}"), ("plain", "不筛波动")):
            cut, bold = w["ma200"][key], "**" if key == w["judged"] else ""
            for g, gl in (("all", "全部"), ("above", "上方"), ("below", "下方")):
                out.append(row(f"{bold}`{m}` · {label} · {gl}{bold}", cut[g]))
    out += ["", "「进场日」是不同的进场日数（同一天两种行权价算一天）；平均按逐笔等权。「最近 3 个月」按各份回测的最后一天往前 92 天。", "",
            "下方那组（判定用的那一串）的进场日落在哪几个月：", ""]
    out += [f"- `{m}`：{months(w['ma200'][w['judged']]['below'])}" for m, w in ms.items()]
    out += ["", "## 只作描述：换成 20 日均线", "",
            "不设线、不据此下结论。用的是进场日那张卡的 `above20`——`hero/daybook.py` 里它是「前一天收盘 ≥ 到前一天为止 20 个收盘的平均」，也就是进场前一天已知的那个值，和 200 日线的分法同一个口径"
            f"（和自己从 `c` 算的对了一遍，{rep['above20_check']['compared']} 个进场日里不一致 {rep['above20_check']['disagree']} 个）。每种做法用判定的那一串。", ""] + HEAD
    for m, w in ms.items():
        for g, gl in (("above", "20 日线上方"), ("below", "20 日线下方")):
            out.append(row(f"`{m}` · {gl}", w["ma20"][g]))
    lit = "；".join(f"`{m}` 上方 {pct((w['ma20_card_before']['above'] or {}).get('mean'), 1)} / 下方 {pct((w['ma20_card_before']['below'] or {}).get('mean'), 1)}" for m, w in ms.items())
    out += ["", f"如果照字面取「进场前一天那张卡」的 `above20`（那是再早一天的收盘对均线）：{lit}。", "",
            "## 只作描述：10-12 以来的真实成交", "",
            f"`journal-s500/sleeves.json`（真单）和 `sleeves_plan.json`（演算，含带 `sim` 的），只算已平仓的，按开仓那天的前一个交易日分。不设线、不下结论。"
            f"10-12 以来 {S['live_sessions']['n']} 个交易日里，前一天收在 200 日线下方的有 {S['live_sessions']['below']} 个；"
            f"最新一张卡（{S['latest']['entry_day']}）看的 {S['latest']['prior_day']} 收盘 {S['latest']['close']:.2f}，200 日均线 {S['latest']['ma200']:.2f}，在线{'上' if S['latest']['above'] else '下'}。", "",
            "| 做法 | 真单 · 上方 | 真单 · 下方 | 演算 · 上方 | 演算 · 下方 | 还开着（真单 / 演算） |", "|---|---|---|---|---|---|"]

    def lc(g):
        return "没有" if not g else f"{g['n']} 笔 / {g['days']} 天，{usd(g['pnl'])}，每 $1 {pct(g['mean'])}"
    for m, v in rep["live"].items():
        out.append(f"| `{m}` | {lc(v['real_above'])} | {lc(v['real_below'])} | {lc(v['plan_above'])} | {lc(v['plan_below'])} | {v['open_real']} / {v['open_plan']} |")
    led = "；".join(f"`{m}`：" + "、".join(f"{k} {n} 笔" for k, n in v["ledgers"].items()) for m, v in rep["live"].items() if v["ledgers"])
    out += ["", f"只算到 {LIVE_TO} 为止已平仓的（开仓在 {LIVE_FROM} 以后）。按账本：{led}。",
            "金额和每 $1 平均方向可以相反：账本每笔押的钱不一样（押一半 / 押满、赢了以后押得更大），每 $1 平均是逐笔等权的。"
            "演算那几笔和真单不是同一条规则：记在 `dipweek-500 / -1000` 名下的演算是 10-21、10-22 转实盘前的；`bounce-plan-500` 是 3 倍止盈、`bounce-plan-1000` 要 10:00 涨 ≥2%。"
            "`pullback` 上线以来真单和演算都还没有成交。", "",
            "## 不足", "",
            f"1. **线下的日子少，而且挤在一起。**长历史只从 2024-02 起，{S['sessions']} 个交易日里线下的进场日 {S['sessions_below']} 个，分在上面列的那几段里（实际是 2025 年春天和 2026 年 3–4 月两次）。"
            "同一段行情里的日子不是独立的样本：下方那组的平均，说的是「这两次跌破之后两个月内就回到线上的行情里这种做法怎样」，换一次跌下去不回头的熊市可能完全相反。够不够 20 天只是读法的下限，过了也不等于够。",
            "2. **同一天、同一周的单不独立。**两种行权价多半买的是同一只票（按一天数）；抄底连着几天买的看涨一起拿 5 天，重叠的持有期里涨跌是同一段行情。逐笔等权的平均没有为这个打折。",
            "3. **回测和账本的规则有差别**（上面那张表逐条写了）：回测按收盘价进、按每天收盘价卖，没有价差和买得起两道筛；股票池是事后的名单；`pullback` 那一格是从约 30 种切法里挑的；"
            "`bounce` 全部只有 10 个信号日，无论怎么分都到不了 20 天。",
            "4. **成本是假设的。**每边 5% 是回测时定的，不是量出来的；这几本账的真实成交成本没量过。上方 / 下方两组用的是同一个假设，比较的是差，不是绝对水平。",
            "5. **均线用的是档案里的收盘**（四舍五入到分；和收盘同一列）。离均线很近的日子，换一种复权口径可能翻边；这里没有另查。",
            "6. **读法里有一处重叠**：下方那组平均为正、但不到 20 天时，「不是环境的事」和「量不了」字面上都成立。这里记成「量不了」并注明下方为正；两种都是「不动」，不影响要不要改规则。",
            "7. 真实成交那一段只有两个月、一种行情，笔数很少，只能看个大概。20 日均线那一段取哪一张卡，两种取法读出来的方向不一样，更说明它只能当描述。"]
    return "\n".join(out) + "\n"


def main() -> None:
    rep = run()
    md = report(rep)
    (ROOT / "research" / f"{NAME}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n")
    (ROOT / "research" / f"{NAME}.md").write_text(md)
    print(md)


if __name__ == "__main__":
    sys.exit(main())
