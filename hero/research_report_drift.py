"""Prices only, for item 40 (notes/experiments.md; its lines were pushed on 12-27 at 22:15 ET, before this ran): every
earnings release since 2022 of the names our forecast workflow has recorded, with the stock's own moves around it. It
fetches and stores and prints counts, never an average -- the reading happens offline afterwards, by those lines.

A release is an 8-K with item 2.02 (hero.research_earnings.releases). Filed before 09:30 ET the stock reacts that session,
from 16:00 on the next one; filed in between, the reaction cannot be dated and the release is left out. A second filing within
five sessions of a kept one is left out too. Around the reaction session R, split-adjusted SIP bars give:

  gap    open of R over the close before it        held   close of R over its open
  adv    mean dollar volume of the ten sessions before R
  night  open of R+1 over the close of R           d1 d2 d3 d5   close of R+1, R+2, R+3, R+5 over the open of R+1

and the same five spans of SPY and IWM, kept once per session. Research only, no orders.
Run: python -m hero.research_report_drift   (on GitHub Actions: research.yml, study `report_drift`; SEC wants a contact address)
"""

from __future__ import annotations

import glob
import gzip
import json
import sys
from datetime import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "research" / "2026-12-28-report-drift-data.json.gz"
SINCE, UNTIL, BARS_FROM = "2022-01-01", "2026-09-30", "2021-11-15"
SPANS = {"d1": 1, "d2": 2, "d3": 3, "d5": 5}
APART = 5
COLS = ["sym", "day", "when", "gap", "held", "adv", "night", *SPANS]


def names() -> list[str]:
    out = set()
    for f in glob.glob(str(ROOT / "research" / "earnings-forecast" / "20??-??-??.json")):
        out |= {r["symbol"] for r in json.loads(open(f).read()).get("reports") or []}
    return sorted(out)


def session_of(sessions: list[str], filed) -> tuple[int, str] | None:
    """(index of the session that first reacts, "pre" / "post") for a filing time in ET; None in market hours or off the end."""
    if time(9, 30) <= filed.time() < time(16, 0) and filed.date().isoformat() in sessions:
        return None
    post, day = filed.time() >= time(16, 0), filed.date().isoformat()
    i = next((k for k, d in enumerate(sessions) if d > day or (d == day and not post)), None)
    return None if i is None else (i, "post" if post else "pre")


def spans(o: list, c: list, i: int) -> dict[str, float] | None:
    """The moves after session i; None when a price is missing."""
    need = [o[i + 1:i + 2], c[i:i + 1], *[c[i + k:i + k + 1] for k in SPANS.values()]]
    if any(not x or not x[0] for x in need):
        return None
    return {"night": round(o[i + 1] / c[i] - 1, 4), **{n: round(c[i + k] / o[i + 1] - 1, 4) for n, k in SPANS.items()}}


def rows_of(sym: str, filings: list, sessions: list[str], bars: dict[str, dict]) -> list[list]:
    o = [bars.get(d, {}).get("o") for d in sessions]
    c = [bars.get(d, {}).get("c") for d in sessions]
    v = [bars.get(d, {}).get("v") for d in sessions]
    out, last = [], -99
    for filed in sorted(filings):
        got = session_of(sessions, filed)
        if not got or got[0] - last < APART or got[0] < 11:
            continue
        i, when = got
        if not SINCE <= sessions[i] <= UNTIL:
            continue
        last = i
        after = spans(o, c, i)
        if not after or not o[i] or not c[i - 1] or any(x is None for x in c[i - 10:i] + v[i - 10:i]):
            continue
        adv = sum(a * b for a, b in zip(c[i - 10:i], v[i - 10:i])) / 10
        out.append([sym, sessions[i], when, round(o[i] / c[i - 1] - 1, 4), round(c[i] / o[i] - 1, 4), round(adv), *after.values()])
    return out


def main() -> int:
    from hero import research_earnings as rer
    from hero.alpaca import Alpaca
    client, syms = Alpaca(), names()
    ciks = rer.cik_map()
    bars: dict[str, dict[str, dict]] = {}
    for k in range(0, len(syms) + 1, 100):
        part = syms[k:k + 100] + (["SPY", "IWM"] if k == 0 else [])
        for s, bs in client.daily_bars(part, BARS_FROM, adjustment="split", feed="sip").items():
            bars[s] = {b["t"][:10]: b for b in bs if b["t"][:10] <= "2026-10-15"}
    sessions = sorted(bars["SPY"])
    rows, no_cik, failed, filings = [], 0, 0, 0
    for s in syms:
        if s not in ciks:
            no_cik += 1
            continue
        try:
            filed = rer.releases(ciks[s], "2021-12-15")
        except Exception:
            failed += 1
            continue
        filings += len(filed)
        rows += rows_of(s, filed, sessions, bars.get(s, {}))
    market = {}
    for m in ("SPY", "IWM"):
        o, c = [bars[m].get(d, {}).get("o") for d in sessions], [bars[m].get(d, {}).get("c") for d in sessions]
        market[m] = {sessions[i]: list(x.values()) for i in range(len(sessions)) if (x := spans(o, c, i))}
    doc = {"since": SINCE, "until": UNTIL, "names": len(syms), "no_cik": no_cik, "sec_failed": failed, "filings": filings,
           "no_bars": sum(not bars.get(s) for s in syms), "cols": COLS, "rows": rows, "market_cols": ["night", *SPANS], "market": market}
    PAGE.write_bytes(gzip.compress(json.dumps(doc, separators=(",", ":")).encode(), mtime=0))
    print(json.dumps({k: doc[k] for k in ("names", "no_cik", "sec_failed", "filings", "no_bars")} | {"rows": len(rows), "with_price_in": len({r[0] for r in rows})}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
