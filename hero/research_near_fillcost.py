"""Daily experiment 3's premise (12-06 evening): how big is the real fill cost of the SPY same-day ledgers?

research/2026-12-05-near-check.md: the near rule averages +3.4% (10:00) / +5.8% (09:45) per trade on minute closes
and -6.6% / -3.9% when 5% is paid on each side. Whether it is positive hangs on the cost, so this measures the cost
from the live journal of the four SPY same-day ledgers (ids starting with "spy0dte"):

  buys   each sleeve_fill is paired with the last sleeve_buy before it (same ledger, same contract, same day).
         With the broker's quote logged at the order (quote_bid / quote_ask, from 11-20 on):
           mid = (bid + ask) / 2; half spread = (ask - bid) / 2 / mid  -- what a real marketable order pays;
           paper fill against mid = (fill - mid) / mid                 -- positive = paid more than mid.
  sells  each sleeve_exit with a bid is paired with the broker's sell of the same contract and quantity right after
         it (journal-s500/fills.jsonl): (fill - bid) / bid, and against mid when an ask was logged.
         The 3x take is a resting limit at the broker with no quote: listed apart, not part of the sell cost.

Break-even: every replay trade in research/2026-11-17-zdte-times.json (10:00 and 09:45) is interpolated between its
two cached cost levels, res(c) = res0 + c / 0.05 * (res5 - res0), and c* is where the mean is zero.

The reading was written in notes/experiments.md (12-06 evening) before running and is not changed here:
c = the median half spread of the near ledgers' buys; c <= c* -> "按真实报价的成本，near 规则每笔可能是正的（线索）",
c > c* -> "真实成本下仍是负的", per entry time. The buy-side c stands in for the sell side where no mid is known.
Exploration only: no network, no orders, no config. No order or execution ids leave this module.
Run: python -m hero.research_near_fillcost
"""

from __future__ import annotations

import json
import re
import statistics
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from hero import robust

ROOT = Path(__file__).resolve().parent.parent
JOURNAL = ROOT / "journal-s500"
CACHE = ROOT / "research" / "2026-11-17-zdte-times.json"
NAME = "2026-12-07-near-fillcost"
NY = ZoneInfo("America/New_York")
PREFIX = "spy0dte"
NEAR = ("spy0dte-near-500", "spy0dte-near-1000")
GROUPS = [("near-500", ("spy0dte-near-500",)), ("near-1000", ("spy0dte-near-1000",)), ("near 两本", NEAR),
          ("四本合计", ("spy0dte-near-500", "spy0dte-near-1000", "spy0dte-500", "spy0dte-1000"))]
COST, FREE, STEP = "0.05/0.05", "0/0", 0.05
ENTRIES = {"10:00": "10:00（near-500 的规则）", "09:45": "09:45（代替 near-1000）"}
LEVELS = (0.01, 0.02, 0.03)
SELL_BEFORE, SELL_AFTER = 5, 600   # seconds around the exit event in which the broker's sell must start
STALE = 60                         # seconds: an older quote at the order is counted (not dropped)


def when(ts: str) -> datetime:
    """A journal or broker timestamp (UTC, any fraction of a second) as an aware datetime."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?", ts)
    frac = float(m.group(2) or 0)
    return datetime.fromisoformat(m.group(1) + "+00:00") + timedelta(seconds=frac)


def ny(ts: str) -> tuple[str, str]:
    t = when(ts).astimezone(NY)
    return t.date().isoformat(), t.strftime("%H:%M")


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def events() -> list[dict]:
    return [e for e in lines(JOURNAL / "trades.jsonl") if str(e.get("sleeve", "")).startswith(PREFIX)
            and not e.get("dry_run")]


# ---- buys ----
def buys(evs: list[dict]) -> tuple[list[dict], dict]:
    """One row per filled buy, with the quote of the last order placed before the fill."""
    orders = [e for e in evs if e["kind"] == "sleeve_buy"]
    fills = [e for e in evs if e["kind"] == "sleeve_fill"]
    used, rows = set(), []
    for f in fills:
        day, _ = ny(f["ts"])
        mine = [(i, o) for i, o in enumerate(orders) if o["sleeve"] == f["sleeve"] and o["symbol"] == f["symbol"]
                and ny(o["ts"])[0] == day and o["ts"] <= f["ts"]]
        if not mine:
            rows.append(None)
            continue
        used.update(i for i, _ in mine)
        i, o = mine[-1]
        bid, ask = o.get("quote_bid"), o.get("quote_ask")
        ok = bool(bid and ask and bid > 0 and ask >= bid)
        mid = (bid + ask) / 2 if ok else None
        px, qty = float(f["price"]), float(f["qty"])
        age = (when(o["ts"]) - when(o["quote_at"])).total_seconds() if o.get("quote_at") else None
        rows.append({"day": day, "at": ny(o["ts"])[1], "ledger": f["sleeve"], "symbol": f["symbol"], "qty": qty,
                     "attempts": len(mine), "bid": bid if ok else None, "ask": ask if ok else None,
                     "mid": round(mid, 4) if ok else None, "order_ask": o.get("ask"), "limit": o.get("limit"),
                     "fill": px, "quote_age_s": round(age, 1) if age is not None else None,
                     "half_spread": round((ask - bid) / 2 / mid, 5) if ok else None,
                     "fill_vs_mid": round((px - mid) / mid, 5) if ok else None,
                     "fill_vs_order_ask": round(px / o["ask"] - 1, 5) if o.get("ask") else None})
    counts = {"orders": len(orders), "fills": len(fills), "fills_without_order": sum(r is None for r in rows),
              "orders_never_filled": len(orders) - len(used),
              "orders_superseded": sum(r["attempts"] - 1 for r in rows if r)}
    rows = [r for r in rows if r]
    counts.update(matched=len(rows), with_quote=sum(r["mid"] is not None for r in rows),
                  ask_only=sum(r["mid"] is None and r["order_ask"] is not None for r in rows),
                  no_price=sum(r["mid"] is None and r["order_ask"] is None for r in rows))
    return rows, counts


# ---- sells ----
def broker_sells() -> list[dict]:
    """The broker's sell executions grouped into orders (the grouping key stays inside this function)."""
    by: dict[str, dict] = {}
    for n, f in enumerate(lines(JOURNAL / "fills.jsonl")):
        if f.get("side") != "sell" or not str(f.get("symbol", "")).startswith("SPY") or len(f["symbol"]) < 15:
            continue
        o = by.setdefault(f.get("order_key") or f"row{n}", {"symbol": f["symbol"], "qty": 0.0, "cash": 0.0, "t": None})
        q, t = float(f["qty"]), when(f["transaction_time"])
        o["qty"], o["cash"] = o["qty"] + q, o["cash"] + q * float(f["price"])
        o["t"] = t if o["t"] is None else min(o["t"], t)
    return sorted(({"symbol": o["symbol"], "qty": o["qty"], "price": o["cash"] / o["qty"], "t": o["t"], "used": False}
                   for o in by.values() if o["qty"] > 0), key=lambda o: o["t"])


def sells(evs: list[dict]) -> tuple[list[dict], dict]:
    """One row per sell decision; `state` says whether its cost could be measured."""
    orders, rows = broker_sells(), []
    for e in sorted((e for e in evs if e["kind"] == "sleeve_exit"), key=lambda e: e["ts"]):
        m = re.search(r"卖 (\d+(?:\.\d+)?)$", e.get("why", ""))
        qty, t = (float(m.group(1)) if m else None), when(e["ts"])
        got = next((o for o in orders if not o["used"] and o["symbol"] == e["symbol"] and qty is not None
                    and abs(o["qty"] - qty) < 1e-9 and -SELL_BEFORE <= (o["t"] - t).total_seconds() <= SELL_AFTER), None)
        if got:
            got["used"] = True      # every exit takes its own broker order, measured or not
        bid, ask = e.get("bid"), e.get("ask")
        why = e.get("why", "")
        how = "回落四成" if "回撤" in why else "15:30" if "到时卖出" in why else "其他"
        state = ("没记 bid" if bid is None else "没有买价（挂 $0.01）" if bid <= 0 else
                 "对不上成交" if not got else "量到")
        day, at = ny(e["ts"])
        row = {"day": day, "at": at, "ledger": e["sleeve"], "symbol": e["symbol"], "qty": qty, "how": how,
               "state": state, "bid": bid, "ask": ask, "mid": None, "fill": round(got["price"], 4) if got else None,
               "fill_vs_bid": None, "fill_vs_mid": None}
        if state == "量到":
            row["fill_vs_bid"] = round(got["price"] / bid - 1, 5)
            if ask and ask >= bid:
                row["mid"] = round((bid + ask) / 2, 4)
                row["fill_vs_mid"] = round(got["price"] / row["mid"] - 1, 5)
        rows.append(row)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
    return rows, counts


def takes() -> list[dict]:
    """The 3x (or 5x) takes that filled as resting limits at the broker: no quote, listed apart."""
    out = []
    for sid, s in json.loads((JOURNAL / "sleeves.json").read_text())["sleeves"].items():
        if not sid.startswith(PREFIX) or sid not in GROUPS[-1][1]:
            continue
        for t in s.get("closed", []):
            if "止盈" in str(t.get("how", "")) and t.get("take"):
                out.append({"day": str(t.get("closed", ""))[:10], "ledger": sid, "symbol": t["sym"], "qty": t["qty"],
                            "cost": t["cost"], "limit": t["take"], "fill": t["exit_price"],
                            "fill_vs_limit": round(t["exit_price"] / t["take"] - 1, 5)})
    return sorted(out, key=lambda r: (r["day"], r["ledger"]))


# ---- numbers ----
def stat(rows: list[dict], ratio: str, dollars) -> dict | None:
    """n, median and mean per trade, and the $-weighted figure: sum of $ differences / sum of $ traded."""
    rs = [r for r in rows if r.get(ratio) is not None]
    if not rs:
        return None
    traded = sum(r["fill"] * r["qty"] * 100 for r in rs)
    return {"n": len(rs), "median": statistics.median(r[ratio] for r in rs), "mean": statistics.mean(r[ratio] for r in rs),
            "weighted": sum(dollars(r) * r["qty"] * 100 for r in rs) / traded if traded else None,
            "traded": round(traded, 2)}


def tables(buy_rows: list[dict], sell_rows: list[dict]) -> dict:
    out = {}
    for name, ids in GROUPS:
        b = [r for r in buy_rows if r["ledger"] in ids]
        s = [r for r in sell_rows if r["ledger"] in ids]
        q = [r for r in b if r["mid"] is not None]
        out[name] = {
            "half_spread": stat(b, "half_spread", lambda r: (r["ask"] - r["bid"]) / 2),
            "fill_vs_mid": stat(b, "fill_vs_mid", lambda r: r["fill"] - r["mid"]),
            "fill_vs_order_ask": stat(b, "fill_vs_order_ask", lambda r: r["fill"] - r["order_ask"]),
            "below_bid": sum(r["fill"] < r["bid"] - 1e-9 for r in q), "above_ask": sum(r["fill"] > r["ask"] + 1e-9 for r in q),
            "order_ask_differs": sum(r["order_ask"] is not None and abs(r["order_ask"] - r["ask"]) > 1e-9 for r in q),
            "stale": sum((r["quote_age_s"] or 0) > STALE for r in q),
            "max_age": max((r["quote_age_s"] or 0 for r in q), default=None),
            "days": sorted({r["day"] for r in q}),
            "one_cent": sum(abs(r["ask"] - r["bid"] - 0.01) < 1e-9 for r in q),
            "median_mid": statistics.median(r["mid"] for r in q) if q else None,
            "max_half_spread": max((r["half_spread"] for r in q), default=None),
            "unquoted": sum(r["mid"] is None for r in b),
            "unquoted_median_fill": statistics.median(r["fill"] for r in b if r["mid"] is None) if len(q) < len(b) else None,
            "sell_vs_bid": stat(s, "fill_vs_bid", lambda r: r["fill"] - r["bid"]),
            "sell_vs_mid": stat(s, "fill_vs_mid", lambda r: r["fill"] - r["mid"]),
            "sell_states": {k: sum(r["state"] == k for r in s) for k in sorted({r["state"] for r in s})},
            "sell_by_how": {h: stat([r for r in s if r["how"] == h], "fill_vs_bid", lambda r: r["fill"] - r["bid"])
                            for h in ("15:30", "回落四成")},
        }
    return out


def breakeven(c: float | None) -> dict:
    """Per entry time: the mean at both cached costs, the cost per side where the interpolated mean is zero, the
    interpolated mean at 1% / 2% / 3% and at the measured c, and the robustness checks at the measured c."""
    cache = json.loads(CACHE.read_text())
    out = {}
    for t in ENTRIES:
        rows = [r for r in cache["rows"] if r["t"] == t and r["res"].get(COST) is not None and r["res"].get(FREE) is not None]
        m0 = statistics.mean(r["res"][FREE] for r in rows)
        m5 = statistics.mean(r["res"][COST] for r in rows)
        at = lambda x: m0 + x / STEP * (m5 - m0)
        series = [(r["day"], r["res"][FREE] + c / STEP * (r["res"][COST] - r["res"][FREE])) for r in rows] if c is not None else []
        out[t] = {"n": len(rows), "from": min(r["day"] for r in rows), "to": max(r["day"] for r in rows),
                  "mean_free": m0, "mean_cost": m5, "c_star": STEP * m0 / (m0 - m5) if m0 != m5 else None,
                  "levels": {f"{x:g}": at(x) for x in LEVELS}, "at_c": at(c) if c is not None else None,
                  "robust": robust.summary(series, end=cache["end"]) if series else None}
    return out


def reading(c: float | None, be: dict) -> dict:
    """The line written beforehand, per entry time."""
    out = {}
    for t, b in be.items():
        cs = b["c_star"]
        if c is None or cs is None:
            out[t] = {"verdict": "量不到", "positive": None}
        else:
            ok = c <= cs
            out[t] = {"positive": ok, "verdict": "按真实报价的成本，near 规则每笔可能是正的（线索）" if ok else "真实成本下仍是负的"}
    return out


# ---- report ----
def pct(x, d: int = 2) -> str:
    return "—" if x is None else f"{x:+.{d}%}"


def cell(s: dict | None) -> str:
    return "— | — | — | —" if not s else f"{s['n']} | {pct(s['median'])} | {pct(s['mean'])} | {pct(s['weighted'])}"


def report(rep: dict) -> str:
    c, be, tb, bc, sc = rep["c"], rep["breakeven"], rep["tables"], rep["buy_counts"], rep["sell_counts"]
    near = tb["near 两本"]
    out = ["# near 两本的真实成交成本有多大（每日实验 3 的前提，线索）2026-12-07", "",
           "探索档，结果只当线索。只研究，不改交易、不改配置、不下单。", "",
           "## 问题、数据、读法", "",
           "- 问题：near 规则正不正全看成交成本（`research/2026-12-05-near-check.md`：不加成本每笔 +3.4% / +5.8%，"
           "买卖各多付 5% 是 −6.6% / −3.9%）。真实成本到底多大？",
           "- 数据：`journal-s500/trades.jsonl` 里 SPY 当天到期四个账本的买单（下单那一刻券商给的买价 / 卖价）和成交价，"
           "卖出决定那一刻的买价和 `journal-s500/fills.jsonl` 的券商成交价，`sleeves.json` 里的止盈单；"
           "回放用 `research/2026-11-17-zdte-times.json` 的 10:00 和 09:45 两行。",
           "- 读法（事先写死，在 `notes/experiments.md` 12-06 晚那一行，这里照做没有改）：near 两本买入那一侧的半个价差、"
           "按笔的中位数记作 c；c ≤ 盈亏平衡成本 c*（10:00 和 09:45 各比一次）→「按真实报价的成本，near 规则每笔可能是正的（线索）」；"
           "c > c* →「真实成本下仍是负的」。卖出那一侧量不到中间价的，用买入那一侧的 c 代替。",
           f"- 能量的有多少：四个账本一共 {bc['orders']} 次挂单、{bc['fills']} 次成交，对上 {bc['matched']} 笔"
           f"（{bc['orders_never_filled']} 次挂单当天没成交，{bc['orders_superseded']} 次是同一合约重挂之前的那一次，"
           f"{bc['fills_without_order']} 次成交找不到挂单）。其中下单时记了买价和卖价的只有 {bc['with_quote']} 笔"
           f"（11-20 才开始记）；只记了卖价的 {bc['ask_only']} 笔，什么都没记的 {bc['no_price']} 笔——这两种算不出中间价。", "",
           "## 买入：半个价差和模拟盘的成交", "",
           "半个价差 = (卖价 − 买价) / 2 ÷ 中间价，真钱按卖价买要付的；成交对中间价 = (成交价 − 中间价) ÷ 中间价，正 = 比中间价多付。"
           "「按金额」= $ 差合计 ÷ $ 成交额合计。", "",
           "| 账本 | 半个价差：笔数 | 中位数 | 平均 | 按金额 | 成交对中间价：笔数 | 中位数 | 平均 | 按金额 | 成交低于买价 / 高于卖价的笔数 |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for name, _ in GROUPS:
        g = tb[name]
        out.append(f"| {name} | {cell(g['half_spread'])} | {cell(g['fill_vs_mid'])} | {g['below_bid']} / {g['above_ask']} |")
    days = near["days"]
    out += ["",
            f"- near 两本这 {near['half_spread']['n'] if near['half_spread'] else 0} 笔来自 {len(days)} 个交易日"
            f"（{days[0] if days else '—'} 至 {days[-1] if days else '—'}）。near-1000 实盘是 09:40 进场，不是回放里的 09:45。",
            f"- 报价离下单最久 {near['max_age']} 秒，超过 {STALE} 秒的 {near['stale']} 笔。"
            f"但 {near['order_ask_differs']} 笔里，日志记的报价和同一秒下单用的卖价不一样（是先后两次取的报价），"
            "当天到期的期权几秒钟就能动一两分钱，所以「成交对中间价」里混着这几秒的价格变动。",
            "- 参考（下单用的卖价 10-20 起都有记，样本大一些）：成交价对下单用的卖价 "
            + "；".join(f"{n}：{g['n']} 笔，中位数 {pct(g['median'])}、平均 {pct(g['mean'])}、按金额 {pct(g['weighted'])}"
                       for n, g in ((n, tb[n]["fill_vs_order_ask"]) for n in ("near 两本", "四本合计")) if g) + "。", "",
            "## 卖出：成交价对卖出决定那一刻的买价", "",
            "(成交价 − 买价) ÷ 买价，负 = 比买价少拿。卖出的日志只记了买价、没有卖价，**对中间价量不到**"
            "（按读法用买入那一侧的 c 代替）。3 倍止盈是事先挂在券商的限价单，没有报价，单独列在下面，不算进卖出成本。", "",
            "| 账本 | 笔数 | 中位数 | 平均 | 按金额 | 其中 15:30 卖：笔数 | 中位数 | 平均 | 按金额 | 翻倍后回落四成卖：笔数 | 中位数 | 平均 | 按金额 | 量不到的 |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, _ in GROUPS:
        g = tb[name]
        miss = "、".join(f"{k} {v}" for k, v in g["sell_states"].items() if k != "量到") or "—"
        out.append(f"| {name} | {cell(g['sell_vs_bid'])} | {cell(g['sell_by_how']['15:30'])} | "
                   f"{cell(g['sell_by_how']['回落四成'])} | {miss} |")
    tk = rep["takes"]
    ntk = [t for t in tk if t["ledger"] in NEAR]
    out += ["",
            f"- 四本一共 {sum(sc.values())} 次卖出决定：" + "、".join(f"{k} {v}" for k, v in sorted(sc.items())) + "。"
            "15:30 卖的多半只剩几分钱，差一分钱按比例就是几十个百分点，所以「平均」被这些笔拉得很远，看中位数和按金额。",
            f"- 止盈挂单成交的（单独列）：四本 {len(tk)} 笔、near 两本 {len(ntk)} 笔；成交价对挂的限价"
            + (f" 中位数 {pct(statistics.median(t['fill_vs_limit'] for t in ntk))}（near）" if ntk else "")
            + "。限价单成交在限价或更好，这里没有成本可量。", "",
            "## 盈亏平衡成本", "",
            "回放每笔在两档之间按成本线性插值：res(c) = res0 + (c ÷ 5%) × (res5 − res0)，c 是每边的成本比例（买卖同一个 c）。"
            "c* = 每笔平均正好为零的 c。**插值只是近似**：回放里 3 倍止盈和翻倍的线随买入成本变，"
            "而且回放的成本每边最少一分钱（几分钱的期权 5% 那一档实际付得远不止 5%），真实结果不是线性的。", "",
            "| 进场时间 | 天数 | 不加成本 | 各 5% | c* | c = 1% | c = 2% | c = 3% | 量到的 c = " + pct(c).lstrip("+") + " |",
            "|---|---|---|---|---|---|---|---|---|"]
    for t, name in ENTRIES.items():
        b = be[t]
        out.append(f"| {name} | {b['n']} | {pct(b['mean_free'], 1)} | {pct(b['mean_cost'], 1)} | "
                   f"{pct(b['c_star']).lstrip('+')} | " + " | ".join(pct(b["levels"][f"{x:g}"], 1) for x in LEVELS)
                   + f" | {pct(b['at_c'], 1)} |")
    out += ["", "## 读法逐条对", "",
            f"- c（near 两本买入的半个价差，按笔的中位数，{near['half_spread']['n'] if near['half_spread'] else 0} 笔）= "
            f"**{pct(c).lstrip('+')}**（平均 {pct(near['half_spread']['mean']).lstrip('+') if near['half_spread'] else '—'}、"
            f"按金额 {pct(near['half_spread']['weighted']).lstrip('+') if near['half_spread'] else '—'}）。"]
    for t, name in ENTRIES.items():
        b, r = be[t], rep["reading"][t]
        sign = "≤" if r["positive"] else ">"
        over = sum(x["half_spread"] > b["c_star"] for x in rep["buys"] if x["ledger"] in NEAR and x["half_spread"] is not None)
        out.append(f"- {name}：c* = {pct(b['c_star']).lstrip('+')}，c {sign} c* → **{r['verdict']}**。"
                   f"按插值，c 处每笔平均 {pct(b['at_c'], 1)}。单笔的半个价差超过这条 c* 的有 {over} 笔"
                   f"（最宽的一笔 {pct(near['max_half_spread']).lstrip('+')}）。")
    out += ["- 卖出那一侧：日志里没有卖价，量不到中间价，按事先写的用买入那一侧的 c 代替（上面的 c* 就是买卖同一个 c 算的）。",
            "",
            robust.table({f"{name}，按 c 插值": be[t]["robust"] for t, name in ENTRIES.items()},
                         "稳健性检查（把成本换成量到的 c 之后的回放，插值）"),
            "这张表不改上面的读法，只是按研究的约定把「提醒」一起给：平均为正不等于站得住。「多付成本后」是在 c 上再各加 5%。",
            "", "## 结论（线索）", ""]
    verdicts = {rep["reading"][t]["verdict"] for t in ENTRIES}
    if len(verdicts) == 1:
        out.append(f"两个进场时间读法一样：**{verdicts.pop()}**。")
    else:
        out.append("两个进场时间读法不一样，分开看：" + "；".join(f"{ENTRIES[t]} → {rep['reading'][t]['verdict']}" for t in ENTRIES) + "。")
    rb = {t: be[t]["robust"] for t in ENTRIES}
    out += [f"这句话的分量有限：量到的只是 {len(days)} 个交易日、near 两本 {near['half_spread']['n'] if near['half_spread'] else 0} 笔"
            f"（中间价的中位数 ${near['median_mid']:.2f}）在进场那一刻的报价价差。它说的是「每边 5% 的成本假设对进场那一侧偏严」，"
            "不是「规则赚钱」：按 c 插值后的每笔平均是 "
            + "、".join(f"{pct(be[t]['at_c'], 1)}（{t}，去掉最好 3 笔 {pct(rb[t]['trim'], 1) if rb[t] else '—'}）" for t in ENTRIES)
            + "，稳健性那张表的提醒都还在；卖出那一侧的成本没有量到，是用买入那一侧代替的。",
            "", "## 不足", "",
            "- 模拟盘的成交可能比真钱好（券商模拟撮合）：上面有成交价低于当时买价的笔数，真钱按卖价吃单拿不到这种价。"
            "所以读法用的是报价的半个价差，不是模拟盘的成交。",
            "- 报价是下单那一刻券商给的，可能有延迟；日志记的报价和下单用的卖价是先后两次取的，有几笔不一样。",
            f"- 样本小：记了买卖两个价的只有 11-20 以后这 {len(days)} 个交易日、near 两本 "
            f"{near['half_spread']['n'] if near['half_spread'] else 0} 笔，其中 {near['one_cent']} 笔的价差就是一分钱（最小的一档）。"
            f"这些笔中间价的中位数 ${near['median_mid']:.2f}；10-12 到 11-19 那 {near['unquoted']} 笔 near 买单只有卖价或什么都没记、没法算，"
            f"它们成交价的中位数是 ${near['unquoted_median_fill']:.2f}，合约更便宜。一分钱的价差按比例是 0.5 分 ÷ 价格："
            f"价格低于 ${0.005 / be['10:00']['c_star']:.2f} 时光这一分钱就超过 10:00 的 c*。回放 2024 年以来的合约价格这里没有查。",
            "- 卖出那一侧量不到中间价（日志只有买价）；而且 15:30 卖的多半只值几分钱，那时价差按比例很大、按金额很小，"
            "用买入那一侧的 c 代替会低估按比例的成本。回落四成那一档是市价单，成交价对几秒前的买价有正有负。",
            "- 插值是近似：回放的止盈线随成本变、成本有一分钱的下限，c* 不是精确的线；回放的基准是期权的分钟收盘价（成交价），"
            "不是中间价，和这里量的「对中间价的成本」不是同一个起点。",
            "- 09:45 是代替 near-1000（实盘 09:40 进场），不是同一个进场时间。",
            "- 价差在价格很低（几美分）时按比例很大、按金额很小；按笔的中位数和按金额加权会差很多，两个都给了。",
            "", f"每一笔的日期、账本、合约、买价、卖价、中间价、成交价和比例在 `research/{NAME}.json`（不含任何编号）。", ""]
    return "\n".join(out)


def main() -> None:
    evs = events()
    buy_rows, buy_counts = buys(evs)
    sell_rows, sell_counts = sells(evs)
    tb = tables(buy_rows, sell_rows)
    hs = tb["near 两本"]["half_spread"]
    c = hs["median"] if hs else None
    be = breakeven(c)
    rep = {"generated": "2026-12-07", "question": "near 规则的真实成交成本和盈亏平衡成本", "c": c,
           "c_definition": "near 两本买入的半个价差（(ask-bid)/2/mid），按笔的中位数",
           "reading": reading(c, be), "breakeven": be, "tables": tb, "buy_counts": buy_counts,
           "sell_counts": sell_counts, "takes": takes(), "buys": buy_rows, "sells": sell_rows}
    md = report(rep)
    (ROOT / "research" / f"{NAME}.json").write_text(json.dumps(rep, ensure_ascii=False) + "\n")
    (ROOT / "research" / f"{NAME}.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
