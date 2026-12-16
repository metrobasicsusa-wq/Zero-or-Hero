"""Daily experiment 11 (12-16): what the SPY same-day "near" ledgers really paid, measured on their own fills.

Exploration grade (线索). Pre-registered before computing (the reading below is copied from the task, not tuned):

  1. Every real (dry_run false) closed trade of spy0dte-near-500 (10:00), spy0dte-near-1000 (09:45), spy0dte-500 and
     spy0dte-1000: each buy and sell fill price against the cached minute close of the SAME contract in the SAME
     minute (fill time UTC -> New York, the minute it falls in; no price that minute -> the latest earlier minute with
     one, counted; contract not in the cache -> counted, left out of the cost).
  2. Buy "paid over" = fill - minute close; sell "got under" = minute close - fill. Percent of the minute close and
     cents; median and mean; split at a leg price of $0.10; the 3x / 5x take fills (resting limits) listed apart from
     the other sells. All four ledgers together, and the two near ledgers together.
  3. One buy cost and one sell cost, fitted on the near ledgers' fills (sells: the non-limit ones, the only ones the
     replay charges): "fixed cents" = the median of the cents, "fixed percent" = the median of the percents; for each
     fill the absolute error |measured cents - predicted cents|; the model with the smaller median absolute error is
     used (tie -> cents).
  4. h_play's near rule (research_cost_audit) replayed over the whole minute cache (to 2026-12-09) at 10:00 and 09:45
     with those two costs (the 3x half stays a resting limit at 3x cost, no sell cost, as the code does), next to the
     two conventions of experiment 10 (0.54% a side with the one-cent floor, and without it), robust.summary each.

Reading (fixed in advance): replayed 10:00 mean per $1 <= 0 -> "near-500 转只演算"; > 0 but without the best 3 <= 0
-> "不动，照旧说靠少数几天"; without the best 3 still > 0 -> "不动". 09:45 the same for near-1000. Fewer than 30
near real trades whose buy fill is priced against the cache -> "量不了" (the replay is still run and reported).

Costs come only from the real fills, never from the replay results. Each replay step uses only minute closes up to
that minute. No order or execution ids and no account numbers are written out. No network, no orders, no config.

Run: python3 -m hero.research_near_fills             write research/2026-12-16-near-fills.{md,json}
     python3 -m hero.research_near_fills --check     recompute and compare with the saved json and md, write nothing
     python3 -m hero.research_near_fills --selftest  synthetic fills and minute prices
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from hero import robust
from hero.research_cost_audit import CLOCK, N, SLOT, cache_trades, h_first, h_play, series_of

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "research"
NAME = "2026-12-16-near-fills"
CACHE = RES / "cache" / "zdte-minutes-spy.json"
FILLS = ROOT / "journal-s500" / "fills.jsonl"
JOURNAL = ROOT / "journal-s500" / "trades.jsonl"

NEAR = ("spy0dte-near-500", "spy0dte-near-1000")
SLEEVES = NEAR + ("spy0dte-500", "spy0dte-1000")
SLOT_OF = {"spy0dte-near-500": "10:00", "spy0dte-near-1000": "09:45"}
CHEAP = 0.10            # leg price split
MIN_TRADES = 30         # fewer near trades priced against the cache -> "量不了"
OLD = 0.0054            # experiment 10's per-side percent
NY = ZoneInfo("America/New_York")
OPT = re.compile(r"^SPY\d{6}[CP]\d{8}$")


# =====================================================================================================================
# loading and matching
# =====================================================================================================================
def utc(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def et_minute(ts: str) -> tuple[str, str]:
    """(New York date, HH:MM of the minute the UTC timestamp falls in)."""
    t = utc(ts).astimezone(NY)
    return t.date().isoformat(), f"{t.hour:02d}:{t.minute:02d}"


def orders_of(fill_rows: list[dict]) -> list[dict]:
    """Fills grouped into orders (the broker's order key is used only to group, never kept)."""
    g: dict[str, list[dict]] = defaultdict(list)
    for f in fill_rows:
        if OPT.match(f.get("symbol", "")):
            g[f["order_key"]].append(f)
    out = []
    for fs in g.values():
        fs = sorted(fs, key=lambda f: f["transaction_time"])
        legs = [{"t": f["transaction_time"], "px": float(f["price"]), "q": float(f["qty"])} for f in fs]
        q = sum(l["q"] for l in legs)
        out.append({"symbol": fs[0]["symbol"], "side": fs[0]["side"], "qty": q, "legs": legs,
                    "first": legs[0]["t"], "last": legs[-1]["t"],
                    "vwap": sum(l["px"] * l["q"] for l in legs) / q, "cash": 100 * sum(l["px"] * l["q"] for l in legs)})
    return sorted(out, key=lambda o: (o["first"], o["symbol"], o["side"]))


def exit_kind(why: str) -> str:
    if "倍止盈（券商挂单成交）" in why:
        return "take"
    if "回撤" in why:
        return "trail"
    if "到时卖出" in why:
        return "timed"
    if "到期作废" in why:
        return "expired"
    return "other"


def money(why: str, word: str) -> float | None:
    m = re.search(word + r" \$([\d,]+\.\d\d)", why)
    return float(m.group(1).replace(",", "")) if m else None


def match(orders: list[dict], journal: list[dict]) -> dict:
    """Buys: each sleeve_fill to the unused buy order of the same contract and quantity (<= 30 min apart), one whose
    average price equals the journal's price first, then the nearest in time.
    Sells: each sleeve_result to the unused sell order of the same contract whose cash equals 收回 (within $0.50),
    filled between 6 h before and 5 min after the result row, nearest in time. Greedy, one to one."""
    rows = [r for r in journal if r.get("sleeve") in SLEEVES and r.get("dry_run") is False]
    used: set[int] = set()
    buys, sells, miss = [], [], defaultdict(int)
    limits = {}
    for r in sorted((r for r in rows if r["kind"] == "sleeve_fill"), key=lambda r: r["ts"]):
        t = utc(r["ts"])
        cand = [(abs(o["vwap"] - float(r["price"])) > 0.005, abs((utc(o["first"]) - t).total_seconds()), i)
                for i, o in enumerate(orders)
                if i not in used and o["side"] == "buy" and o["symbol"] == r["symbol"]
                and abs(o["qty"] - float(r["qty"])) < 1e-9 and abs((utc(o["first"]) - t).total_seconds()) <= 1800]
        m = re.search(r"(\d) 倍止盈 \$([\d.]+) 挂在券商", r.get("why", ""))
        lim = (int(m.group(1)), float(m.group(2))) if m else None
        if not cand:
            miss["buy_no_fill"] += 1
            continue
        i = min(cand)[-1]
        used.add(i)
        buys.append({"sleeve": r["sleeve"], "order": i, "journal_px": float(r["price"]), "limit": lim})
        limits[(r["sleeve"], r["symbol"], r["ts"][:10])] = (float(r["price"]), lim)
    for r in sorted((r for r in rows if r["kind"] == "sleeve_result"), key=lambda r: r["ts"]):
        kind = exit_kind(r["why"])
        if kind == "expired":
            miss["sell_expired"] += 1
            continue
        got = money(r["why"], "收回")
        t = utc(r["ts"])
        cand = [(abs((utc(o["last"]) - t).total_seconds()), i) for i, o in enumerate(orders)
                if i not in used and o["side"] == "sell" and o["symbol"] == r["symbol"] and got is not None
                and abs(o["cash"] - got) <= 0.5
                and t - timedelta(hours=6) <= utc(o["last"]) <= t + timedelta(minutes=5)]
        if not cand:
            miss["sell_no_fill"] += 1
            continue
        i = min(cand)[1]
        used.add(i)
        buy_px, lim = limits.get((r["sleeve"], r["symbol"], r["ts"][:10]), (None, None))
        sells.append({"sleeve": r["sleeve"], "order": i, "kind": kind, "buy_px": buy_px, "limit": lim,
                      "ret": r.get("ret")})
    return {"buys": buys, "sells": sells, "miss": dict(miss), "rows": len(rows)}


def price_leg(cache: dict, symbol: str, ts: str) -> dict:
    """The cached minute close of the same contract in the fill's New York minute (or the latest earlier one)."""
    day, hm = et_minute(ts)
    got = series_of(cache, symbol)
    if not got or cache["series"][symbol].get("day") != day:
        return {"status": "no_contract", "day": day, "hm": hm}
    i, extra = SLOT.get(hm), 0
    mins = int(hm[:2]) * 60 + int(hm[3:])
    if i is None and CLOCK[-1] < hm < "16:00":      # after the cache's last minute: the latest earlier price
        i, extra = N - 1, mins - (int(CLOCK[-1][:2]) * 60 + int(CLOCK[-1][3:]))
    if i is None:
        return {"status": "outside", "day": day, "hm": hm}
    c = got[0]
    j = next((k for k in range(i, -1, -1) if c[k] is not None), None)
    if j is None:
        return {"status": "no_price", "day": day, "hm": hm}
    lag = i - j + extra
    return {"status": "same" if lag == 0 else "earlier", "day": day, "hm": hm, "m": c[j], "lag": lag}


def measure(cache: dict, orders: list[dict], matched: dict) -> list[dict]:
    """One row per matched order: fill vs minute close, quantity-weighted over the order's fills."""
    out = []
    for side, lst in (("buy", matched["buys"]), ("sell", matched["sells"])):
        for b in lst:
            o = orders[b["order"]]
            legs = [(l, price_leg(cache, o["symbol"], l["t"])) for l in o["legs"]]
            st = [p["status"] for _, p in legs]
            day, hm = legs[0][1]["day"], legs[0][1]["hm"]
            row = {"sleeve": b["sleeve"], "side": side, "kind": b.get("kind", "buy"), "symbol": o["symbol"],
                   "day": day, "et": hm, "qty": o["qty"], "px": round(o["vwap"], 6), "n_legs": len(legs)}
            if side == "buy":
                row["journal_px"] = b["journal_px"]
            if b.get("limit"):
                row["limit_mult"], row["limit_px"] = b["limit"]
            bad = [s for s in st if s not in ("same", "earlier")]
            if bad:
                row["status"] = bad[0]
            else:
                q = sum(l["q"] for l, _ in legs)
                m = sum(p["m"] * l["q"] for l, p in legs) / q
                d = o["vwap"] - m if side == "buy" else m - o["vwap"]
                row.update({"status": "earlier" if "earlier" in st else "same", "m": round(m, 6),
                            "cents": round(100 * d, 6), "pct": round(d / m, 6) if m > 0 else None,
                            "max_lag": max(p["lag"] for _, p in legs)})
            out.append(row)
    return out


# =====================================================================================================================
# summaries and the cost model
# =====================================================================================================================
def stats(rows: list[dict]) -> dict:
    rs = [r for r in rows if r.get("cents") is not None and r.get("pct") is not None]
    if not rs:
        return {"n": 0}
    c = [r["cents"] for r in rs]
    p = [r["pct"] for r in rs]
    return {"n": len(rs), "cents_med": statistics.median(c), "cents_mean": statistics.mean(c),
            "pct_med": statistics.median(p), "pct_mean": statistics.mean(p),
            "share_pos": sum(x > 1e-9 for x in c) / len(c), "share_zero": sum(abs(x) <= 1e-9 for x in c) / len(c)}


def groups(rows: list[dict], sleeves: tuple) -> dict:
    sel = [r for r in rows if r["sleeve"] in sleeves]
    buy = [r for r in sel if r["side"] == "buy"]
    take = [r for r in sel if r["side"] == "sell" and r["kind"] == "take"]
    rest = [r for r in sel if r["side"] == "sell" and r["kind"] != "take"]
    out = {}
    for name, lst in (("buy", buy), ("sell_take", take), ("sell_other", rest)):
        out[name] = {"all": stats(lst), "le10": stats([r for r in lst if r["px"] <= CHEAP]),
                     "gt10": stats([r for r in lst if r["px"] > CHEAP])}
    out["sell_other_by_kind"] = {k: stats([r for r in rest if r["kind"] == k]) for k in sorted({r["kind"] for r in rest})}
    out["take_vs_limit"] = take_check(take)
    return out


def take_check(take: list[dict]) -> dict:
    """Resting-limit fills against their own limit price: the code books exactly the limit (no sell cost)."""
    d = [round(100 * (r["px"] - r["limit_px"]), 6) for r in take if r.get("limit_px")]
    if not d:
        return {"n": 0}
    return {"n": len(d), "cents_over_limit_med": statistics.median(d), "cents_over_limit_mean": statistics.mean(d),
            "below_limit": sum(x < -1e-9 for x in d), "at_limit": sum(abs(x) <= 1e-9 for x in d),
            "above_limit": sum(x > 1e-9 for x in d)}


def fit(rows: list[dict]) -> dict:
    """Fixed cents vs fixed percent: each fitted as the median, scored by the median absolute error in cents."""
    rs = [r for r in rows if r.get("cents") is not None and r.get("pct") is not None]
    if not rs:
        return {"n": 0}
    k = statistics.median(r["cents"] for r in rs)
    p = statistics.median(r["pct"] for r in rs)
    e_c = [abs(r["cents"] - k) for r in rs]
    e_p = [abs(r["cents"] - 100 * p * r["m"]) for r in rs]
    mc, mp = statistics.median(e_c), statistics.median(e_p)
    return {"n": len(rs), "cents": k, "pct": p, "err_cents_med": mc, "err_pct_med": mp,
            "err_cents_mean": statistics.mean(e_c), "err_pct_mean": statistics.mean(e_p),
            "pick": "cents" if mc <= mp else "pct"}


def cost_fns(buy: dict, sell: dict):
    """Buy price and sell price functions from the two fitted models (cents -> $; percent -> fraction)."""
    if buy["pick"] == "cents":
        fb = lambda px, k=buy["cents"] / 100: px + k
    else:
        fb = lambda px, p=buy["pct"]: px * (1 + p)
    if sell["pick"] == "cents":
        fs = lambda px, k=sell["cents"] / 100: max(px - k, 0.0)
    else:
        fs = lambda px, p=sell["pct"]: max(px * (1 - p), 0.0)
    return fb, fs


def alt_fns(buy: dict, sell: dict):
    """The model that was not picked, on both sides (shown next to the picked one)."""
    flip = lambda d: {**d, "pick": "pct" if d["pick"] == "cents" else "cents"}
    return cost_fns(flip(buy), flip(sell))


def play(c: list, e: int, fb, fs) -> dict | None:
    """h_play's near rule with any buy / sell price function; the 3x half is a resting limit at 3x cost, filled at
    its price (no sell cost), as in the code. Every decision reads only closes up to that minute."""
    i0 = h_first(c, e)
    if i0 is None or c[i0] <= 0:
        return None
    cost = fb(c[i0])
    if cost <= 0:
        return None
    path = [c[i] for i in range(i0 + 1, N) if c[i] is not None]
    hold = fs(path[-1]) / cost - 1 if path else -1.0
    hit = any(x >= 3 * cost for x in path)
    trail, best, armed = hold, 0.0, False
    for x in path:
        best = max(best, x)
        armed = armed or x >= 2 * cost
        if armed and x <= 0.6 * best:
            trail = fs(x) / cost - 1
            break
    return {"live": (2.0 + trail) / 2 if hit else trail, "hit": hit}


def replay(cache: dict, fb, fs, fb2, fs2) -> dict:
    end = cache["end"]
    out = {}
    for t in ("10:00", "09:45"):
        rows = {"实测成本（选中的说法）": [], "实测成本（另一种说法）": [], "0.54% 带一分钱下限": [], "0.54% 不带下限": []}
        skipped = 0
        for tr in cache_trades(cache):
            if tr["t"] != t or not tr["arr"]:
                continue
            c, e = tr["arr"][0], SLOT[t]
            a, b = play(c, e, fb, fs), play(c, e, fb2, fs2)
            x, y = h_play(c, e, OLD, OLD, floor=True), h_play(c, e, OLD, OLD, floor=False)
            if not (a and b and x and y):
                skipped += 1
                continue
            for k, r in zip(rows, (a["live"], b["live"], x["live"], y["live"])):
                rows[k].append((tr["day"], r))
        out[t] = {"skipped": skipped, "summary": {k: robust.summary(v, end=end) for k, v in rows.items()}}
    return out


def reading(s: dict | None, enough: bool) -> str:
    if not s:
        return "没有成交"
    cell = ("转只演算" if s["mean"] <= 0 else "不动，照旧说靠少数几天" if s["trim"] is None or s["trim"] <= 0 else "不动")
    return cell if enough else f"量不了（真单不到 {MIN_TRADES} 笔；数字本身落在「{cell}」那一格，不作结论）"


# =====================================================================================================================
# compute, report
# =====================================================================================================================
def compute() -> dict:
    cache = json.loads(CACHE.read_text())
    fill_rows = [json.loads(l) for l in FILLS.read_text().splitlines() if l.strip()]
    journal = [json.loads(l) for l in JOURNAL.read_text().splitlines() if l.strip()]
    orders = orders_of(fill_rows)
    m = match(orders, journal)
    rows = measure(cache, orders, m)
    ok = lambda r: r.get("cents") is not None
    status = defaultdict(lambda: defaultdict(int))
    for r in rows:
        status[r["sleeve"] + " " + r["side"]][r["status"]] += 1
    near_buy = [r for r in rows if r["sleeve"] in NEAR and r["side"] == "buy"]
    near_sell = [r for r in rows if r["sleeve"] in NEAR and r["side"] == "sell" and r["kind"] != "take"]
    fb_fit, fs_fit = fit(near_buy), fit(near_sell)
    all_fit = {"buy": fit([r for r in rows if r["side"] == "buy"]),
               "sell": fit([r for r in rows if r["side"] == "sell" and r["kind"] != "take"])}
    n_near = sum(ok(r) for r in near_buy)
    enough = n_near >= MIN_TRADES
    fb, fs = cost_fns(fb_fit, fs_fit)
    fb2, fs2 = alt_fns(fb_fit, fs_fit)
    rep = replay(cache, fb, fs, fb2, fs2)
    jp_diff = [abs(r["px"] - r["journal_px"]) for r in rows if r["side"] == "buy"]
    lags = defaultdict(int)
    for r in rows:
        if ok(r) and r["status"] == "earlier":
            lags[str(r["max_lag"])] += 1
    verdict = {}
    for t, sl in (("10:00", "spy0dte-near-500"), ("09:45", "spy0dte-near-1000")):
        s = rep[t]["summary"]["实测成本（选中的说法）"]
        verdict[sl] = {"slot": t, "mean": s["mean"], "trim": s["trim"], "reading": reading(s, enough)}
    return {
        "name": NAME, "cache_end": cache["end"], "cache_start": cache["start"],
        "fills_span": [fill_rows[0]["transaction_time"][:10], fill_rows[-1]["transaction_time"][:10]],
        "counts": {
            "journal_rows": m["rows"], "spy_option_orders": len(orders),
            "buys_matched": len(m["buys"]), "sells_matched": len(m["sells"]), "unmatched": m["miss"],
            "by_sleeve_side_status": {k: dict(v) for k, v in sorted(status.items())},
            "priced": sum(ok(r) for r in rows), "priced_earlier_minute": sum(ok(r) and r["status"] == "earlier" for r in rows),
            "earlier_lag_minutes": dict(sorted(lags.items(), key=lambda kv: int(kv[0]))),
            "no_contract": sum(r["status"] == "no_contract" for r in rows),
            "outside_clock": sum(r["status"] == "outside" for r in rows),
            "near_trades_priced": n_near, "near_buys": len(near_buy),
            "journal_vs_fill_px_max": max(jp_diff) if jp_diff else None,
            "multi_leg_orders": sum(r["n_legs"] > 1 for r in rows),
            "near_fill_et": dict(sorted(Counter(r["sleeve"] + " " + r["et"] for r in near_buy).items())),
        },
        "all4": groups(rows, SLEEVES), "near2": groups(rows, NEAR),
        "fit_near": {"buy": fb_fit, "sell": fs_fit}, "fit_all4": all_fit, "enough": enough,
        "replay": rep, "verdict": verdict, "trades": rows,
    }


def pc(x, d=2):
    return "—" if x is None else f"{100 * x:+.{d}f}%"


def ct(x, d=2):
    return "—" if x is None else f"{x:+.{d}f}¢"


def stat_line(name: str, s: dict) -> str:
    if not s.get("n"):
        return f"| {name} | 0 | — | — | — | — | — |"
    return (f"| {name} | {s['n']} | {pc(s['pct_med'])} | {pc(s['pct_mean'])} | {ct(s['cents_med'])} | "
            f"{ct(s['cents_mean'])} | {s['share_pos']:.0%} / {s['share_zero']:.0%} |")


def group_table(g: dict, title: str) -> list[str]:
    out = [f"**{title}**", "",
           "| 腿 | 笔数 | 占那一分钟价 中位 | 平均 | 合分钱 中位 | 平均 | 吃亏的 / 恰好等于的 |",
           "|---|---|---|---|---|---|---|"]
    for key, lab in (("buy", "买入（多付）"), ("sell_other", "卖出：到时卖 / 回撤卖（少拿）"),
                     ("sell_take", "卖出：3 倍 / 5 倍止盈挂单（少拿）")):
        for part, pl in (("all", "全部"), ("le10", "≤ $0.10"), ("gt10", "> $0.10")):
            out.append(stat_line(f"{lab} {pl}", g[key][part]))
    for k, s in g["sell_other_by_kind"].items():
        out.append(stat_line(f"其余卖出里的 {({'timed': '到时卖', 'trail': '翻倍后回撤卖'}).get(k, k)}", s))
    tv = g["take_vs_limit"]
    out.append("")
    if tv.get("n"):
        out.append(f"止盈挂单对它自己的限价（不用分钟价，所以缓存里没有那张合约的也算）：{tv['n']} 笔，成交价比限价高 中位 {ct(tv['cents_over_limit_med'])}、平均 "
                   f"{ct(tv['cents_over_limit_mean'])}；低于限价 {tv['below_limit']} 笔、正好在限价 {tv['at_limit']} 笔、"
                   f"高于限价 {tv['above_limit']} 笔。")
    else:
        out.append("止盈挂单：缓存里对得上、又知道限价的 0 笔。")
    return out + [""]


def fit_line(name: str, f: dict) -> str:
    if not f.get("n"):
        return f"| {name} | 0 | — | — | — | — | — |"
    pick = "分钱" if f["pick"] == "cents" else "百分比"
    return (f"| {name} | {f['n']} | {ct(f['cents'])} | {ct(f['err_cents_med'])}（平均 {ct(f['err_cents_mean'])}） | "
            f"{pc(f['pct'])} | {ct(f['err_pct_med'])}（平均 {ct(f['err_pct_mean'])}） | {pick} |")


def model_text(f: dict) -> str:
    return f"每张 {ct(f['cents'])}" if f["pick"] == "cents" else f"每边 {pc(f['pct'])}"


def alt_text(f: dict) -> str:
    return f"每边 {pc(f['pct'])}" if f["pick"] == "cents" else f"每张 {ct(f['cents'])}"


def markdown(rep: dict) -> str:
    c = rep["counts"]
    fb, fs = rep["fit_near"]["buy"], rep["fit_near"]["sell"]
    v = rep["verdict"]
    n2 = rep["near2"]
    out = [f"# near 两本真实成交付了多少成本（每日实验 11，线索）2026-12-16", "",
           "**探索档，线索。**只报，不改任何账本、`config/`。题目、做法和读法在算之前写死（见 `hero/research_near_fills.py` 开头），没有改。"
           "成本只从真单的成交量，不从重放结果反推。", "",
           "## 结论", ""]
    for sl in ("spy0dte-near-500", "spy0dte-near-1000"):
        x = v[sl]
        out.append(f"- **{sl}（{x['slot']} 那一档）：{x['reading']}。**按量出来的成本重放到 {rep['cache_end']}，每 $1 平均 "
                   f"{pc(x['mean'], 1)}，去掉最好 3 笔 {pc(x['trim'], 1)}。")
    out += [f"- 用来量成本的 near 真单（买入在缓存里对得上价的）{c['near_trades_priced']} 笔"
            f"（线是 {MIN_TRADES} 笔）{'，够下读法' if rep['enough'] else '，不够，只报数'}。",
            f"- 量出来的成本（near 两本）：买入多付 中位 {ct(n2['buy']['all'].get('cents_med'))}"
            f"（{pc(n2['buy']['all'].get('pct_med'))}）；到时 / 回撤卖出少拿 中位 {ct(n2['sell_other']['all'].get('cents_med'))}"
            f"（{pc(n2['sell_other']['all'].get('pct_med'))}）。重放用的：买 {model_text(fb)}、卖 {model_text(fs)}"
            f"（按「绝对误差中位数小的那种说法」选，见第 3 节）。", ""]
    out += ["## 1. 对得上多少", "",
            f"- 成交记录 {rep['fills_span'][0]} 到 {rep['fills_span'][1]}；SPY 期权订单 {c['spy_option_orders']} 张"
            f"（部分成交合成一张订单，按数量加权）。四本账的非演算记录 {c['journal_rows']} 行。",
            f"- 账本的买入成交对到券商成交 {c['buys_matched']} 笔，卖出结果对到券商成交 {c['sells_matched']} 笔；"
            f"对不上的：{json.dumps(c['unmatched'], ensure_ascii=False)}（到期作废的没有卖出成交，本来就不算）。"
            f"账本记的买价和券商成交价最大差 ${c['journal_vs_fill_px_max']:.4f}。",
            f"- 在缓存里有同一张合约、同一分钟价的 {c['priced']} 笔；其中那一分钟没有成交、用了更早一分钟的 "
            f"{c['priced_earlier_minute']} 笔（往前挪了几分钟：{json.dumps(c['earlier_lag_minutes'])}；"
            "缓存每天只到 15:30，15:31 以后成交的卖出都落在这里，用的是 15:30 或更早最后一笔有价的分钟）；"
            f"缓存里根本没有那张合约的 {c['no_contract']} 笔（不算进成本）；成交时间在 09:30 以前或 16:00 以后的 {c['outside_clock']} 笔。",
            "", "| 账本 / 腿 | 状态 |", "|---|---|"]
    lab = {"same": "同一分钟有价", "earlier": "用更早一分钟", "no_contract": "缓存里没有这张", "outside": "时段外", "no_price": "之前都没价"}
    for k, s in c["by_sleeve_side_status"].items():
        out.append(f"| {k} | " + "、".join(f"{lab.get(a, a)} {b}" for a, b in s.items()) + " |")
    out += ["", f"near 两本的买入时刻（美东，成交所在的分钟）：{json.dumps(c['near_fill_et'], ensure_ascii=False)}", "",
            "## 2. 成交价对那一分钟的收盘价", "",
            "正数 = 吃亏（买贵了 / 卖便宜了）。「占那一分钟价」是按每笔算的百分比再取中位 / 平均；分钱是每张合约每股。", ""]
    out += group_table(rep["all4"], "四本合并（near-500、near-1000、spy0dte-500、spy0dte-1000）")
    out += group_table(n2, "near 两本合并")
    out += ["## 3. 选哪种说法", "",
            "在 near 两本上拟合：「固定分钱」取分钱的中位数，「固定百分比」取百分比的中位数；每笔的误差 = |实测分钱 − 这种说法预测的分钱|，"
            "比绝对误差的中位数，小的那个用来重放（一样大用分钱）。卖出只用到时卖 / 回撤卖那些（止盈那一半在代码里按限价成交、不扣卖出成本）。", "",
            "| 腿 | 笔数 | 固定分钱 | 它的误差 中位 | 固定百分比 | 它的误差 中位 | 选 |", "|---|---|---|---|---|---|---|",
            fit_line("near 买入", fb), fit_line("near 卖出（到时 / 回撤）", fs),
            fit_line("四本 买入（参考）", rep["fit_all4"]["buy"]), fit_line("四本 卖出（参考）", rep["fit_all4"]["sell"]), "",
            "## 4. 重放（整段缓存，h_play 的近规则）", "",
            f"缓存 {rep['cache_start']} 到 {rep['cache_end']}。每行一种成本：实测（选中的）= 买 {model_text(fb)}、卖 {model_text(fs)}；"
            f"实测（另一种说法）= 买 {alt_text(fb)}、卖 {alt_text(fs)}；后两行是实验 10 的两个口径（每边 0.54%，带 / 不带一分钱下限）。"
            "3 倍那一半一律按限价、不扣卖出成本。", ""]
    for t in ("10:00", "09:45"):
        r = rep["replay"][t]
        out.append(robust.table(r["summary"], title=f"{t} 那一档（{'near-500' if t == '10:00' else 'near-1000'}）").rstrip())
        out += ["", f"（缓存里挑到了合约、但 5 分钟内没成交而跳过的 {r['skipped']} 天。「多付成本后」那一列是在每一行自己的成本上再各多 5%。）", ""]
    out += ["## 读法落在哪一格", "",
            f"事先写的：10:00 那一档每 $1 平均 ≤ 0 →「near-500 转只演算」；> 0 但去掉最好 3 笔 ≤ 0 →「不动，照旧说靠少数几天」；"
            f"去掉最好 3 笔还 > 0 →「不动」。09:45 同样管 near-1000。near 真单不到 {MIN_TRADES} 笔 →「量不了」。", ""]
    for sl in ("spy0dte-near-500", "spy0dte-near-1000"):
        x = v[sl]
        out.append(f"- {sl}（{x['slot']}）：平均 {pc(x['mean'], 1)}、去掉最好 3 笔 {pc(x['trim'], 1)} → **{x['reading']}**。")
    out += ["", "## 不足", "",
            f"1. **缓存只到 {rep['cache_end']}**，之后的真单（12-10 起）对不上分钟价，量不到；重放也只到这一天。",
            "2. **缓存的分钟价是那一分钟最后一笔成交的收盘价，不是买卖报价。**成交价对它的差里混着这一分钟里价格本身的走动"
            "（成交在这一分钟前段、收盘在末尾），单笔的差有正有负，所以只看中位数；它量的是「对回测用的那个价」多付了多少，"
            "正是重放需要的口径，但不等于半个价差。",
            "3. **缓存只存了研究规则每天挑的那一两张合约。**spy0dte-500 / -1000（离现价 0.7%）的合约多半不在里面；"
            "near-1000 实盘 09:40 左右下单，和缓存 09:45 挑的那张不一定是同一张。对不上的按上面的数没算进去。",
            "4. **真单样本小**，而且只有 10 月到 12 月初这一段行情；同一天两本常买同一张合约，两笔不是独立的。",
            "5. 一张订单分几次成交的按数量加权，每一次对它自己那一分钟。按金额匹配卖出（收回的钱对得上、时间最近），"
            "同一张合约两本同时卖出、金额又一样时可能对调，但两本都在同一组里，不影响 near 合并的数。",
            "6. 选「分钱还是百分比」用的是中位数误差，没有做别的拟合（比如分钱加百分比）；重放只换成本，规则照 h_play，"
            "没有挂单排队、部分成交、追价撤单这些实盘细节。",
            f"7. **买入那一边两种说法几乎一样好**（误差中位 {ct(fb['err_cents_med'])} 对 {ct(fb['err_pct_med'])}），"
            "选中哪个是碰巧；两种都在第 4 节并排重放了，两档落在读法的同一格。",
            "8. 卖出成本量出来是 0（便宜的卖出大多恰好卖在那一分钟的价上），所以和实验 10 差在哪一目了然：重放的正负主要看"
            "「卖出是不是至少扣一分钱」。这一点只来自 10 月到 12 月初的真单。",
            "9. 11-16 那天的到时卖出在 15:40 才成交（晚了 10 分钟），对的是 15:30 的价，拉低了「> $0.10 到时卖」的平均；只看中位数。"
            "near-1000 实盘多在 09:40 买，量出来的买入成本是 09:40 的，重放用在 09:45 上。",
            "10. **过程照实写**：第一遍跑完后改了两处对齐（读法、成本的定法都没动）——买入对单原来只按合约、张数、时间，"
            "spy0dte-500 和 near-500 同一时刻买同一张、同样张数的 3 天被对调了，改成先挑均价等于账本买价的；15:31 以后成交的卖出"
            "原来算「时段外」丢掉，改成照题目的写法用之前最后一笔有价的分钟。第一遍的数：买入选了分钱（+0.50¢），"
            "10:00 平均 +0.5%、去掉最好 3 笔 −3.6%，09:45 +4.4% / +0.2%，落的格和现在一样。", "",
            "重跑：`python3 -m hero.research_near_fills`；`--check` 重算并和本页的 json、本页逐字比对；`--selftest` 编出来的成交和分钟价。", ""]
    return "\n".join(out)


# =====================================================================================================================
# selftest / check / main
# =====================================================================================================================
def selftest() -> int:
    fails = 0

    def ok(name, cond):
        nonlocal fails
        print(("ok   " if cond else "FAIL ") + name)
        fails += 0 if cond else 1

    # 1. UTC -> New York minute, across the 11-01 clock change
    ok("1a EDT 14:00:37Z -> 10:00", et_minute("2026-10-08T14:00:37.18Z") == ("2026-10-08", "10:00"))
    ok("1b EST 15:00:59Z -> 10:00", et_minute("2026-12-02T15:00:59.9Z") == ("2026-12-02", "10:00"))
    ok("1c EST 20:30:33Z -> 15:30", et_minute("2026-12-02T20:30:33Z") == ("2026-12-02", "15:30"))
    # 2. alignment: same minute, earlier minute, missing contract, outside the clock
    c = [None] * N
    c[SLOT["10:00"]], c[SLOT["10:02"]] = 0.50, 0.55
    cache = {"series": {"SPY261202C00700000": {"c": c, "h": c, "v": c, "day": "2026-12-02"}}}
    a = price_leg(cache, "SPY261202C00700000", "2026-12-02T15:00:30Z")
    b = price_leg(cache, "SPY261202C00700000", "2026-12-02T15:01:30Z")
    ok("2a same minute 0.50", a["status"] == "same" and a["m"] == 0.50)
    ok("2b no price at 10:01 -> 10:00's 0.50, lag 1", b["status"] == "earlier" and b["m"] == 0.50 and b["lag"] == 1)
    ok("2c contract not cached", price_leg(cache, "SPY261202P00690000", "2026-12-02T15:00:30Z")["status"] == "no_contract")
    c[SLOT["15:29"]] = 0.02
    e = price_leg(cache, "SPY261202C00700000", "2026-12-02T20:31:10Z")
    ok("2d 15:31 -> 15:29's 0.02, lag 2", e["status"] == "earlier" and e["m"] == 0.02 and e["lag"] == 2)
    ok("2e 16:05 is outside", price_leg(cache, "SPY261202C00700000", "2026-12-02T21:05:00Z")["status"] == "outside")
    # 3. matching and measuring: buy 10 at 0.52 in two fills (0.51 x4 at 10:00, 0.52667 x6 at 10:02 vs 0.55),
    #    a timed sell of 10 at 0.30 at 10:02 (minute 0.55 -> under 25c), a take of 5 at 1.56 against its 1.56 limit
    fr = [{"order_key": "A", "symbol": "SPY261202C00700000", "side": "buy", "price": "0.51", "qty": "4",
           "transaction_time": "2026-12-02T15:00:30Z"},
          {"order_key": "A", "symbol": "SPY261202C00700000", "side": "buy", "price": "0.5266666667", "qty": "6",
           "transaction_time": "2026-12-02T15:02:10Z"},
          {"order_key": "B", "symbol": "SPY261202C00700000", "side": "sell", "price": "0.30", "qty": "10",
           "transaction_time": "2026-12-02T15:02:40Z"},
          {"order_key": "C", "symbol": "SPY261202C00700000", "side": "sell", "price": "1.56", "qty": "5",
           "transaction_time": "2026-12-02T15:02:50Z"}]
    jr = [{"sleeve": "spy0dte-near-500", "dry_run": False, "kind": "sleeve_fill", "symbol": "SPY261202C00700000",
           "price": 0.52, "qty": 10, "ts": "2026-12-02T15:02:20+00:00", "why": "成交；3 倍止盈 $1.56 挂在券商"},
          {"sleeve": "spy0dte-near-500", "dry_run": False, "kind": "sleeve_result", "symbol": "SPY261202C00700000",
           "ts": "2026-12-02T15:03:00+00:00", "why": "x 2026-12-02 15:30 到时卖出，花 $520.00、收回 $300.00（-42%）"},
          {"sleeve": "spy0dte-near-500", "dry_run": False, "kind": "sleeve_result", "symbol": "SPY261202C00700000",
           "ts": "2026-12-02T15:03:10+00:00", "why": "x 3 倍止盈（券商挂单成交），花 $260.00、收回 $780.00（+200%）"},
          {"sleeve": "spy0dte-near-500", "dry_run": True, "kind": "sleeve_fill", "symbol": "SPY261202C00700000",
           "price": 0.52, "qty": 10, "ts": "2026-12-02T15:02:20+00:00", "why": ""}]
    orders = orders_of(fr)
    m = match(orders, jr)
    rows = measure(cache, orders, m)
    buy = next(r for r in rows if r["side"] == "buy")
    timed = next(r for r in rows if r["kind"] == "timed")
    take = next(r for r in rows if r["kind"] == "take")
    ok("3a dry run ignored, one buy, two sells", len(m["buys"]) == 1 and len(m["sells"]) == 2)
    # weighted minute = (0.50 x4 + 0.55 x6)/10 = 0.53; vwap 0.52 -> paid over -1c
    ok("3b buy over -1.00c", abs(buy["cents"] + 1.0) < 1e-6 and buy["status"] == "same")
    ok("3c timed sell under +25c, pct 0.25/0.55", abs(timed["cents"] - 25) < 1e-6 and abs(timed["pct"] - 0.25 / 0.55) < 1e-6)
    ok("3d take tagged, limit 1.56", take["kind"] == "take" and take["limit_px"] == 1.56)
    g = groups(rows, NEAR)
    ok("3e buckets: buy > $0.10, timed > $0.10", g["buy"]["gt10"]["n"] == 1 and g["buy"]["le10"]["n"] == 0
       and g["sell_other"]["gt10"]["n"] == 1 and g["sell_take"]["all"]["n"] == 1)
    ok("3f take at its limit", g["take_vs_limit"]["at_limit"] == 1)
    # 4. model choice: a flat 1c everywhere -> cents; 2% of very different prices -> percent
    flat = [{"cents": 1.0, "pct": 0.01 / px, "m": px} for px in (0.05, 0.10, 0.50, 1.00, 2.00)]
    prop = [{"cents": 100 * 0.02 * px, "pct": 0.02, "m": px} for px in (0.05, 0.10, 0.50, 1.00, 2.00)]
    ok("4a flat cent -> cents, error 0", fit(flat)["pick"] == "cents" and fit(flat)["err_cents_med"] == 0)
    ok("4b proportional -> pct, error 0", fit(prop)["pick"] == "pct" and fit(prop)["err_pct_med"] == 0)
    # 5. play() with h_play's own price functions reproduces h_play (floor and no floor) on a path with a 3x hit
    p = [None] * N
    for i, x in enumerate([0.40, 0.45, 0.90, 1.30, 1.50, 0.80, 0.60, 0.30, 0.05]):
        p[SLOT["10:00"] + 3 * i] = x
    for fl in (True, False):
        fb = lambda px, fl=fl: px + (max(px * OLD, 0.01) if fl else px * OLD)
        fs = lambda px, fl=fl: max(px - (max(px * OLD, 0.01) if fl else px * OLD), 0.0)
        ok(f"5 play == h_play floor={fl}", abs(play(p, SLOT["10:00"], fb, fs)["live"]
                                               - h_play(p, SLOT["10:00"], OLD, OLD, floor=fl)["live"]) < 1e-12)
    # 6. reading cells
    ok("6a mean <= 0", reading({"mean": -0.01, "trim": -0.02}, True) == "转只演算")
    ok("6b leans on 3", reading({"mean": 0.01, "trim": -0.01}, True) == "不动，照旧说靠少数几天")
    ok("6c holds", reading({"mean": 0.02, "trim": 0.01}, True) == "不动")
    ok("6d too few", reading({"mean": 0.02, "trim": 0.01}, False).startswith("量不了"))
    print("selftest:", "PASS" if not fails else f"{fails} FAIL")
    return 1 if fails else 0


def build() -> dict:
    return json.loads(json.dumps(compute(), ensure_ascii=False))


def check() -> int:
    old = json.loads((RES / f"{NAME}.json").read_text())
    new = build()
    bad = []

    def walk(a, b, at):
        if isinstance(a, dict) and isinstance(b, dict):
            for k in set(a) | set(b):
                walk(a.get(k), b.get(k), f"{at}.{k}")
        elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            for i, (x, y) in enumerate(zip(a, b)):
                walk(x, y, f"{at}[{i}]")
        elif isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
            if abs(a - b) > 1e-9:
                bad.append(at)
        elif a != b:
            bad.append(at)
    walk(old, new, "$")
    md_same = (RES / f"{NAME}.md").read_text() == markdown(new)
    print(f"check: {len(bad)} numbers differ" + (": " + ", ".join(bad[:10]) if bad else "") + f"; md {'same' if md_same else 'DIFFERS'}")
    return 0 if not bad and md_same else 1


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    if "--check" in argv:
        return check()
    rep = build()
    (RES / f"{NAME}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n")
    (RES / f"{NAME}.md").write_text(markdown(rep))
    print(f"wrote research/{NAME}.md and .json: {json.dumps(rep['verdict'], ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
