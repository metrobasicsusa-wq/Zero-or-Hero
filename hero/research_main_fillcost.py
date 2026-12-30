"""What does the main account really pay per side on its stock orders? (for notes/experiments.md, 待做 45)

Every backtest of the main account's stock rule charges a flat 0.05% per side (backtest.COST). Nobody ever measured
it. Here every stock fill of the account (journal/fills.jsonl; a part fill counts by itself, against its own moment) is held
against two yardsticks:

  mid   the middle of the last public quote (SIP) at or before the fill, at most LOOK seconds old;
  vwap  what the market itself paid on average in the same clock minute (SIP 1-minute bar; a paper order never prints,
        so the bar is the market alone).

cost = side x (fill / yardstick - 1): positive when we paid more (or got less) than the yardstick. Averages are weighted
by dollars, because that is what turnover x cost means in a backtest. The error is clustered by day: the fills of
one morning share the same minute of the same market. The paper broker fills at the public quote, so `mid` should come
out near half the spread; `vwap` is the check, noisier because the price moves inside the minute.

The line in 待做 45 was written before any price was fetched: the smaller of the two dollar-weighted averages, floored at
0, is the cost the switching-less test has to pay. Record only: no orders, no rule changes.
Run: python -m hero.research_main_fillcost (needs the Alpaca keys: the research workflow, study "main_fillcost").
"""

from __future__ import annotations

import json
import math
import statistics
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from hero.research_0dte import ET
from hero.research_event_turn import Pace
from hero.research_flow_daily import ERRORS, fetch
from hero.research_ideas import save

ROOT = Path(__file__).resolve().parent.parent
LOOK = 30          # seconds: an older last quote is not the quote the order met
ASSUMED = 0.0005   # backtest.COST
ETFS = {"SPY", "QQQ", "IWM", "DIA", "XLK", "XLF", "XLE", "XLV", "XLY", "XLI"}
TIMES = (("09:36", "09:30–09:35（第一轮）"), ("10:00", "09:36–09:59"), ("24:00", "10:00 以后"))


def when(ts: str) -> datetime:
    """An Alpaca timestamp, nanoseconds cut to microseconds."""
    s = ts.replace("Z", "")
    if "." in s:
        a, b = s.split(".")
        s = f"{a}.{b[:6]}"
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def fills(root: Path = ROOT) -> tuple[list[dict], int]:
    """(every stock fill of the main account, how many orders they came from). A part fill is held against the quote of
    its own moment, so it stays its own row. No order keys in the rows: they go into a public repository."""
    rows, keys = [], set()
    for line in (root / "journal" / "fills.jsonl").read_text().splitlines():
        f = json.loads(line) if line.strip() else {}
        if not f or len(f.get("symbol", "")) > 6:      # an option
            continue
        keys.add(f.get("order_key") or f["execution_key"])
        t, qty, px = when(f["transaction_time"]).astimezone(ET), float(f["qty"]), float(f["price"])
        rows.append({"day": t.date().isoformat(), "hhmm": t.strftime("%H:%M"), "symbol": f["symbol"], "side": f["side"], "qty": qty,
                     "usd": round(qty * px, 2), "price": px, "ts": f["transaction_time"]})
    return sorted(rows, key=lambda r: r["ts"]), len(keys)


def last_quote(quotes: list[dict], ts: str) -> dict | None:
    """The newest two-sided quote at or before `ts`, not older than LOOK seconds."""
    t = when(ts)
    good = [q for q in quotes if float(q.get("bp") or 0) > 0 and float(q.get("ap") or 0) >= float(q.get("bp") or 0) and when(q["t"]) <= t]
    if not good:
        return None
    q = max(good, key=lambda x: when(x["t"]))
    age = (t - when(q["t"])).total_seconds()
    return {"bid": float(q["bp"]), "ask": float(q["ap"]), "age": round(age, 3)} if age <= LOOK else None


def cost(side: str, price: float, yard: float) -> float:
    return (1 if side == "buy" else -1) * (price / yard - 1)


def judge(row: dict, quote: dict | None, vwap: float | None) -> dict:
    out = {k: v for k, v in row.items() if k != "ts"}
    if quote:
        mid = (quote["bid"] + quote["ask"]) / 2
        out.update(bid=quote["bid"], ask=quote["ask"], age=quote["age"], half=(quote["ask"] - quote["bid"]) / 2 / mid, mid=cost(row["side"], row["price"], mid))
    if vwap:
        out.update(vw=vwap, vwap=cost(row["side"], row["price"], vwap))
    return out


def average(rows: list[dict], key: str) -> dict | None:
    """Dollar-weighted average of `key`, its standard error clustered by day, and the plain median."""
    rs = [r for r in rows if r.get(key) is not None]
    if not rs:
        return None
    w = sum(r["usd"] for r in rs)
    m = sum(r["usd"] * r[key] for r in rs) / w
    by: dict[str, float] = {}
    for r in rs:
        by[r["day"]] = by.get(r["day"], 0.0) + r["usd"] * (r[key] - m)
    g = len(by)
    se = math.sqrt(sum(v * v for v in by.values()) * g / (g - 1)) / w if g > 1 else None
    return {"n": len(rs), "days": g, "usd": round(w), "avg": m, "se": se, "median": statistics.median(r[key] for r in rs)}


def bucket(hhmm: str) -> str:
    return next(name for end, name in TIMES if hhmm < end)


def summary(rows: list[dict]) -> dict:
    cuts = {"全部": rows}
    for _, name in TIMES:
        cuts[name] = [r for r in rows if bucket(r["hhmm"]) == name]
    cuts["基金"] = [r for r in rows if r["symbol"] in ETFS]
    cuts["单只股票"] = [r for r in rows if r["symbol"] not in ETFS]
    cuts["买入"] = [r for r in rows if r["side"] == "buy"]
    cuts["卖出"] = [r for r in rows if r["side"] != "buy"]
    return {name: {"n": len(rs), "mid": average(rs, "mid"), "vwap": average(rs, "vwap"), "half": average(rs, "half")} for name, rs in cuts.items()}


def line(s: dict) -> dict:
    """待做 45's cost: the smaller of the two dollar-weighted averages, floored at 0."""
    got = {k: s["全部"][k]["avg"] for k in ("mid", "vwap") if s["全部"][k]}
    if not got:
        return {"use": None, "from": None}
    k = min(got, key=got.get)
    return {"use": max(0.0, got[k]), "from": k}


def turnover(rows: list[dict], equity: list[float]) -> dict:
    """Dollars traded (both sides), as a multiple of the average account a year."""
    days = sorted({r["day"] for r in rows})
    if not days or not equity:
        return {}
    span = (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days or 1
    usd = sum(r["usd"] for r in rows)
    avg = sum(equity) / len(equity)
    return {"usd": round(usd), "equity": round(avg), "from": days[0], "to": days[-1], "a_year": usd / avg / (span / 365.25)}


def run(client, root: Path = ROOT, pace=None) -> dict:
    pace = pace or Pace(client)
    rows, bars = [], {}
    todo, n_orders = fills(root)
    for day in sorted({r["day"] for r in todo}):
        syms = sorted({r["symbol"] for r in todo if r["day"] == day})
        a = datetime.fromisoformat(f"{day}T09:30:00").replace(tzinfo=ET).astimezone(timezone.utc)
        got = fetch(pace, client.stock_bars, syms, a.strftime("%Y-%m-%dT%H:%M:%SZ"), (a + timedelta(hours=6, minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"), "1Min", "sip") or {}
        for s, bs in got.items():
            for b in bs:
                bars[(s, when(b["t"]).astimezone(ET).strftime("%Y-%m-%d %H:%M"))] = float(b.get("vw") or b["c"])
    for r in todo:
        end = when(r["ts"])
        q = fetch(pace, client._d, "/v2/stocks/quotes", {"symbols": r["symbol"], "start": (end - timedelta(seconds=LOOK)).isoformat().replace("+00:00", "Z"),
                                                       "end": r["ts"], "feed": "sip", "sort": "desc", "limit": 50}) or {}
        rows.append(judge(r, last_quote((q.get("quotes") or {}).get(r["symbol"]) or [], r["ts"]), bars.get((r["symbol"], f"{r['day']} {r['hhmm']}"))))
    s = summary(rows)
    eq = [float(x.split(",")[1]) for x in (root / "journal" / "equity.csv").read_text().splitlines() if x[:4].isdigit()]
    return {"generated": date.today().isoformat(), "look": LOOK, "assumed": ASSUMED, "orders": n_orders, "rows": rows, "summary": s, "line": line(s),
            "turnover": turnover(rows, eq), "errors": list(ERRORS)}


def bp(x: float | None, d: int = 2) -> str:
    return "—" if x is None else f"{'+' if x >= 0 else '−'}{abs(x) * 1e4:.{d}f}"


def report(rep: dict) -> str:
    s, ln, t = rep["summary"], rep["line"], rep["turnover"]
    al = s["全部"]
    names = {"mid": "对报价中间价", "vwap": "对同一分钟的市场均价"}
    out = [f"# 主账户买卖正股，每边真实多付多少（{rep['generated']}）", ""]
    if ln["use"] is None:
        return "\n".join([*out, "一笔都没量出来：行情没取到。", "", *(f"- {e}" for e in rep["errors"][:10]), ""])
    half = sum(1 for r in rep["rows"] if r.get("mid") is not None and r.get("half") is not None and r["mid"] >= 0.8 * r["half"])
    out += [f"**每边多付 {bp(al['mid']['avg'] if al['mid'] else None)} 个基点（对成交那一刻的报价中间价），{bp(al['vwap']['avg'] if al['vwap'] else None)} 个基点（对同一分钟的市场均价）。"
            f"回测一直按 {rep['assumed'] * 1e4:.0f} 个基点算。**1 个基点 = 0.01%；都按金额加权。照事先写的，取小的那个：明晚的实验用 {ln['use'] * 1e4:.2f} 个基点（{names[ln['from']]}）。", "",
            f"量的是 {t['from']} 到 {t['to']} 主账户全部正股真单，{rep['orders']} 张单、{len(rep['rows'])} 次成交，买卖合计 ${t['usd']:,}，折成一年是账户的 {t['a_year']:.0f} 倍。"
            f"模拟盘按公开的买卖报价成交，所以第一种量法大约就是半个价差：{half} 次付满了或几乎付满了半个价差。第二种更散，因为那一分钟里价格自己也在动。", "",
            "| 切法 | 成交次数 | 对报价中间价：平均（误差） | 中位数 | 半个价差：平均 | 对同一分钟均价：平均（误差） | 中位数 |", "|---|---|---|---|---|---|---|"]
    for name, c in s.items():
        m, v, h = c["mid"], c["vwap"], c["half"]
        out.append(f"| {name} | {c['n']} | {bp(m and m['avg'])}（{bp(m and m['se']).lstrip('+')}） | {bp(m and m['median'])} | {bp(h and h['avg'])} | "
                   f"{bp(v and v['avg'])}（{bp(v and v['se']).lstrip('+')}） | {bp(v and v['median'])} |")
    worst = sorted((r for r in rep["rows"] if r.get("mid") is not None), key=lambda r: -r["mid"] * r["usd"])[:8]
    out += ["", "单位都是基点。误差按天并起来算（同一个早上的几次看的是同一分钟的市场）。", "", "## 多付得最多的几次（按金额）", "",
            "| 日期 时刻 | 代码 | 方向 | 金额 | 成交价 | 当时报价 | 多付（基点） | 多付（$） |", "|---|---|---|---|---|---|---|---|"]
    out += [f"| {r['day'][5:]} {r['hhmm']} | {r['symbol']} | {'买' if r['side'] == 'buy' else '卖'} | ${r['usd']:,.0f} | ${r['price']:.2f} | ${r['bid']:.2f} / ${r['ask']:.2f} | "
            f"{bp(r['mid'], 1)} | ${r['mid'] * r['usd']:.2f} |" for r in worst]
    miss = [sum(r.get(k) is None for r in rep["rows"]) for k in ("mid", "vwap")]
    out += ["", "## 不足", "", f"- 没有报价的 {miss[0]} 次，没有分钟线的 {miss[1]} 次，不算在那一种量法里。",
            "- 这是模拟盘：不看那个价上挂了多少股，也没有真实账户常有的「比报价好一点」。真钱的成本要另量。",
            "- 只量成交那一刻，不量从看见价到成交之间价格走了多少。", "- 只有一个季度，大半是大基金和最大的几家公司。",
            *(["", f"取数时出错 {len(rep['errors'])} 次：", *(f"- {e}" for e in rep["errors"][:5])] if rep["errors"] else []), "",
            "只研究：不下单，不改规则。怎么重跑：`research.yml`，study 选 `main_fillcost`。", ""]
    return "\n".join(out)


def main() -> int:
    from hero.alpaca import Alpaca
    rep = run(Alpaca())
    save("main-fillcost", rep, report(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
