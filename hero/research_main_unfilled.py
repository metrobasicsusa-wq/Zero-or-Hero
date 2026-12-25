"""The main account's option buys rest at the midpoint for the day: what did the ones that never filled miss?

2026-12-24 (evening reading, notes/reading.md; experiment list item 32). An order that lapses leaves no line of its own,
but nothing has to be added to the trading code: every order is in journal/trades.jsonl and every fill in
journal/fills.jsonl. Each contract ordered on a day counts once. The underlying's move is measured from that day's open
(nearly all these orders go out in the first ten minutes) to the close of the same day and of the 5th and 10th session
after it, on Yahoo's split-adjusted daily bars; a missing recent day is rebuilt by hero.yahoo_days or the run stops.

The line, written before there is enough to read it: once 30 orders have lapsed, if their underlyings were up at least
1 point more than the filled ones' after both 5 and 10 sessions, think about paying the ask instead (half a spread, 4% to
7% of the premium on the December contracts); otherwise leave the midpoint alone. Record only: no order, no setting.

Run: python -m hero.research_main_unfilled
"""

from __future__ import annotations

import json
import re
import statistics
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from hero import yahoo_days

ROOT = Path(__file__).resolve().parent.parent
ET = ZoneInfo("America/New_York")
OCC = re.compile(r"^([A-Z.]+)\d{6}[CP]\d{8}$")
NEED, MORE, HORIZONS = 30, 0.01, (0, 5, 10)


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []


def _et_day(ts: str) -> str:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(ET).date().isoformat()


def orders(root: Path) -> list[dict]:
    """Every option contract the account tried to buy on a day, once, with how many were asked for and filled."""
    got: dict[tuple[str, str], float] = defaultdict(float)
    for f in _lines(root / "fills.jsonl"):
        if f.get("side") == "buy" and OCC.match(str(f.get("symbol"))):
            got[(f["symbol"], _et_day(f["transaction_time"]))] += float(f["qty"])
    out: dict[tuple[str, str], dict] = {}
    for r in _lines(root / "trades.jsonl"):
        m = OCC.match(str(r.get("symbol") or ""))
        if r.get("kind") != "order" or r.get("side") != "buy" or r.get("dry_run") or not m:
            continue
        key = (r["symbol"], _et_day(r["ts"]))
        out.setdefault(key, {"symbol": key[0], "day": key[1], "und": m.group(1), "asked": float(r.get("qty") or 0),
                             "limit": r.get("limit_price"), "spread": (r.get("evidence") or {}).get("spread_pct_of_mid"),
                             "filled": got.get(key, 0.0)})
    return sorted(out.values(), key=lambda o: (o["day"], o["symbol"]))


def daily(sym: str) -> dict[str, tuple[float, float]]:
    """{day: (open, close)}, split-adjusted."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1y&interval=1d"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=40) as r:
        d = json.load(r)["chart"]["result"][0]
    q = d["indicators"]["quote"][0]
    rows = [(datetime.fromtimestamp(t, timezone.utc).astimezone(ET).date().isoformat(), o, c)
            for t, o, c in zip(d["timestamp"], q["open"], q["close"]) if o and c]
    rows = yahoo_days.fill(rows, sym, lambda day, b, nxt: (day, b[0], b[3]), through=yahoo_days.last_due())
    return {x[0]: (x[1], x[2]) for x in rows}


def moves(o: dict, bars: dict[str, tuple[float, float]]) -> list[float | None]:
    days = sorted(bars)
    if o["day"] not in bars:
        return [None] * len(HORIZONS)
    i = days.index(o["day"])
    return [bars[days[i + h]][1] / bars[o["day"]][0] - 1 if i + h < len(days) else None for h in HORIZONS]


def table(rows: list[dict]) -> dict:
    out = {}
    for name, pick in (("filled", lambda o: o["filled"] > 0), ("lapsed", lambda o: o["filled"] == 0)):
        own = [o for o in rows if pick(o)]
        out[name] = {"orders": len(own)}
        for i, h in enumerate(HORIZONS):
            xs = [o["moves"][i] for o in own if o["moves"][i] is not None]
            out[name][h] = {"n": len(xs), "mean": statistics.mean(xs), "median": statistics.median(xs),
                            "up": sum(x > 0 for x in xs) / len(xs)} if xs else {"n": 0}
    return out


def verdict(t: dict) -> str:
    n = min(t["lapsed"][h]["n"] for h in (5, 10))
    if n < NEED:
        return f"还不够：没成交而且过了 10 个交易日的 {n} 张，要 {NEED} 张"
    gaps = [t["lapsed"][h]["mean"] - t["filled"][h]["mean"] for h in (5, 10)]
    said = "、".join(f"{g * 100:+.1f}" for g in gaps)
    return (f"过线（5 天、10 天各多涨 {said} 个点）：想一想要不要改挂卖价" if all(g >= MORE for g in gaps)
            else f"没过线（5 天、10 天各差 {said} 个点）：照旧挂中间价")


def main() -> int:
    rows = orders(ROOT / "journal")
    px = {u: daily(u) for u in sorted({o["und"] for o in rows})}
    for o in rows:
        o["moves"] = moves(o, px[o["und"]])
    t = table(rows)
    print(f"主账户的期权买单（挂在买卖价中间，当天有效）：{len(rows)} 张，成交 {t['filled']['orders']}，到收盘没成交 {t['lapsed']['orders']}\n")
    print("| 标的从当天开盘到 | 成交的：张数、平均、上涨比例 | 没成交的：张数、平均、上涨比例 |\n|---|---|---|")
    for h in HORIZONS:
        cell = lambda x: f"{x['n']}、{x['mean']:+.1%}、{x['up']:.0%}" if x["n"] else "—"
        print(f"| {'当天收盘' if h == 0 else f'第 {h} 个交易日收盘'} | {cell(t['filled'][h])} | {cell(t['lapsed'][h])} |")
    print("\n" + verdict(t))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
