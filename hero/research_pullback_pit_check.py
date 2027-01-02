"""A second, separately written count of experiment 30 (the pullback rule on the market's 100 most traded companies of the
time, notes/experiments.md): its own fetch, its own rule, its own statistics. Nothing is imported from the first version;
only the monthly lists (research/pit-lists/lists.json) are shared. Record only: writes research/pit-lists/check.json with
the trades and the totals, no prices. Run in GitHub Actions: python -m hero.research_pullback_pit_check
"""

from __future__ import annotations

import json
import math
import statistics as st
import time
from bisect import bisect_left
from pathlib import Path

from hero.alpaca import Alpaca

ROOT = Path(__file__).resolve().parent.parent
LISTS, OUT = ROOT / "research/pit-lists/lists.json", ROOT / "research/pit-lists/check.json"
SINCE, FIRST, MID, LAST = "2016-12-01", "2018-01-02", "2024-02-01", "2026-10-30"
HOLD, COST = 5, 0.002


def bars(client, syms: list[str], asof: str | None, adjustment: str) -> dict[str, list[dict]]:
    """Daily bars of the whole tape, in pieces of 50 names; a piece the service refuses is asked name by name."""
    out: dict[str, list[dict]] = {}
    for i in range(0, len(syms), 50):
        work = [syms[i:i + 50]]
        while work:
            piece = work.pop()
            q = {"symbols": ",".join(piece), "timeframe": "1Day", "start": SINCE, "feed": "sip", "limit": 10000,
                 "adjustment": adjustment}
            if asof:
                q["asof"] = asof
            got: dict[str, list[dict]] = {}
            try:
                while True:
                    time.sleep(0.35)
                    page = client._d("/v2/stocks/bars", q) or {}
                    for s, b in (page.get("bars") or {}).items():
                        got.setdefault(s, []).extend(b)
                    if not page.get("next_page_token"):
                        break
                    q["page_token"] = page["next_page_token"]
            except Exception as e:
                if len(piece) == 1:
                    print("refused", piece, asof, str(e)[:120], flush=True)
                    continue
                work += [[s] for s in piece]
                continue
            out.update(got)
    return out


def t_pair(x: list[float], day: list[int]) -> tuple[float, float]:
    """t of the mean after cost: trades as unrelated, and with trades whose five days overlap counted as related."""
    y = [v - COST for v in x]
    n, m = len(y), sum(y) / len(y)
    e = [v - m for v in y]
    by: dict[int, float] = {}
    for d, v in zip(day, e):
        by[d] = by.get(d, 0.0) + v
    var = sum(v * sum(by.get(d + k, 0.0) * (1 - abs(k) / (HOLD + 1)) for k in range(-HOLD, HOLD + 1)) for d, v in by.items())
    plain = m / (st.stdev(y) / math.sqrt(n))
    return plain, (m / (math.sqrt(var) / n) if var > 0 else float("nan"))


def count(names_on, cal: list[str], split: dict, total: dict) -> list[dict]:
    """One trade a day at most. names_on(day) -> that day's list; split / total: name -> bars (split-adjusted; with
    dividends)."""
    at = {d: i for i, d in enumerate(cal)}
    data = {}
    for s, b in split.items():
        days = [x for x in b if x["t"][:10] in at]
        adj = {x["t"][:10]: float(x["c"]) for x in total.get(s, [])}
        if not days or not adj:
            continue
        pos = [at[x["t"][:10]] for x in days]
        carry, last = [None] * len(cal), None
        for i, d in enumerate(cal):
            last = adj.get(d, last)
            carry[i] = last
        data[s] = (pos, [float(x["c"]) for x in days], [float(x["h"]) for x in days], carry)
    out = []
    for t, d in enumerate(cal):
        if not FIRST <= d <= LAST or t + HOLD >= len(cal):
            continue
        fwd, fits = {}, []
        for s in names_on(d):
            if s not in data:
                continue
            pos, close, high, carry = data[s]
            j = bisect_left(pos, t)
            if j >= len(pos) or pos[j] != t or j < 51:
                continue
            fwd[s] = carry[t + HOLD] / carry[t] - 1
            up = close[j - 1] / close[j - 21] - 1
            under = close[j] / max(high[j - 20:j]) - 1
            if up >= 0.20 and close[j] > sum(close[j - 50:j]) / 50 and -0.10 <= under <= -0.03 and close[j] < close[j - 1]:
                fits.append((under, s, up))
        if fits:
            under, s, up = min(fits)
            avg = sum(fwd.values()) / len(fwd)
            out.append({"date": d, "t": t, "sym": s, "dip": under, "mom": up, "own5": fwd[s], "avg5": avg, "n_list": len(fwd),
                        "n_fit": len(fits)})
    return out


def totals(rows: list[dict]) -> dict:
    out = {}
    for name, lo, hi in (("first", FIRST, "2024-01-31"), ("second", MID, LAST), ("all", FIRST, LAST)):
        r = [x for x in rows if lo <= x["date"] <= hi]
        if len(r) > 2:
            diff = [x["own5"] - x["avg5"] for x in r]
            a, b = t_pair(diff, [x["t"] for x in r])
            out[name] = {"n": len(r), "before_cost": sum(diff) / len(diff), "after_cost": sum(diff) / len(diff) - COST,
                         "t_plain": a, "t_overlap": b, "median": st.median(diff)}
    return out


def fetch(client, info: dict[str, dict], ids: list[str]) -> tuple[dict, dict]:
    """(split-adjusted, with dividends): id -> bars between the id's first and last day. Two ids may share a ticker."""
    groups: dict[str | None, list[str]] = {}
    for k in ids:
        groups.setdefault(info[k]["asof"], []).append(k)
    out = ({}, {})
    for day, members in sorted(groups.items(), key=lambda x: x[0] or ""):
        for side, adjustment in zip(out, ("split", "all")):
            got = bars(client, sorted({info[k]["symbol"] for k in members}), day, adjustment)
            for k in members:
                cut = [b for b in got.get(info[k]["symbol"], []) if info[k]["first"] <= b["t"][:10] <= info[k]["last"]]
                if cut:
                    side[k] = cut
        print(day, len(members), "names", flush=True)
    return out


def main() -> int:
    saved = json.loads(LISTS.read_text())
    info = saved["names"]
    lists = {m: [x[0] for x in v["top"][:100]] for m, v in saved["months"].items()}
    ids = sorted({k for v in lists.values() for k in v})
    client = Alpaca()
    split, total = fetch(client, info, ids)
    cal = [b["t"][:10] for b in bars(client, ["SPY"], None, "raw")["SPY"]]
    rows = count(lambda d: lists.get(d[:7], []), cal, split, total)
    res = {"lists": saved.get("generated"), "names": len(ids), "no_bars": sorted(set(ids) - set(split)),
           "calendar": [cal[0], cal[-1], len(cal)], "totals": totals(rows),
           "trades": [{k: (round(v, 6) if isinstance(v, float) else v) for k, v in r.items()} for r in rows]}
    OUT.write_text(json.dumps(res) + "\n")
    print(json.dumps({k: v for k, v in res.items() if k != "trades"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
