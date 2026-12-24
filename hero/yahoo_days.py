"""A trading day that Yahoo's daily chart hands over without prices.

On 2026-12-23 every daily series came back with 12-22 as a date and no prices in it. A module that skips a bar without a
price then takes the day before that for "yesterday": the scout read chips at -3.7% (two days in one) on a day they rose
1.8%, called a big drop day and booked 27 plan entries. `missing` names the sessions that should be there (the calendar is
hero.session), `session_bar` rebuilds one from Yahoo's own five-minute bars (they were complete; SPY and SMH came within
0.02% of the official close), and `fill` puts it back or raises: a wrong "yesterday" is worse than no reading.

The hole moves: that evening 12-22 had its prices and the newest day, 12-23, had none. So `through` (from `last_due`)
also asks for the sessions after the newest bar; without it a reader takes an old day for the latest one.
"""

from __future__ import annotations

import json
import urllib.request
from datetime import date, datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

from hero import session

ET = ZoneInfo("America/New_York")
LOOK = 5          # sessions back from the last bar that must all be there


def last_due(now: datetime | None = None, closed: bool = True) -> str:
    """The newest session that must have a bar by `now`: one that has ended, or with closed=False one that has begun."""
    now = now or datetime.now(ET)
    if session.is_session(now.date()) and now.strftime("%H:%M") >= (session.CLOSE if closed else "09:35"):
        return now.date().isoformat()
    return session.prev_session(now.date()).isoformat()


def missing(days: list[str], look: int = LOOK, through: str | None = None) -> list[str]:
    """The sessions among the last `look` before the newest bar that have no bar, and those after it up to `through`.
    A series that ended more than `look` sessions before `through` (a delisted name) has no hole at its end."""
    if len(days) < 2:
        return []
    have, out, d = set(days), [], date.fromisoformat(days[-1])
    while through and (d := session.next_session(d)).isoformat() <= through and len(out) <= look:
        out.append(d.isoformat())
    if len(out) > look:
        out = []
    d = date.fromisoformat(days[-1])
    for _ in range(look):
        d = session.prev_session(d)
        if d.isoformat() < days[0]:
            break
        if d.isoformat() not in have:
            out.append(d.isoformat())
    return sorted(out)


def session_bar(sym: str, day: str, timeout: float = 40) -> tuple[float, float, float, float, float] | None:
    """(open, high, low, close, shares) of one regular session from five-minute bars; None when Yahoo has none."""
    d = date.fromisoformat(day)
    end = session.early_close(d) or session.CLOSE
    at = [datetime(d.year, d.month, d.day, int(h), int(m), tzinfo=ET) for h, m in (("9", "30"), end.split(":"))]
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=5m"
           f"&period1={int(at[0].timestamp())}&period2={int((at[1] + timedelta(minutes=5)).timestamp())}")
    r = json.load(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=timeout))
    r = r["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    bars = [(o, h, lo, c, v or 0) for t, o, h, lo, c, v in
            zip(r.get("timestamp") or [], q["open"], q["high"], q["low"], q["close"], q["volume"])
            if c and o and at[0].timestamp() <= t < at[1].timestamp()]
    if not bars:
        return None
    return (float(bars[0][0]), float(max(b[1] for b in bars)), float(min(b[2] for b in bars)), float(bars[-1][3]),
            float(sum(b[4] for b in bars)))


def fill(rows: list[tuple], sym: str, make: Callable[[str, tuple, tuple | None], tuple], bar=session_bar,
         through: str | None = None) -> list[tuple]:
    """`rows` (the day first, oldest first) with the missing recent sessions put back. `make(day, bar, next row)` builds
    a row the caller's way; the next row is None for the newest day. Raises when a session cannot be rebuilt."""
    for day in reversed(missing([r[0] for r in rows], through=through)):     # the newest first: an older one needs its next row
        b = bar(sym, day)
        if not b:
            raise RuntimeError(f"{sym}: Yahoo has no prices for {day}")
        i = next((k for k, r in enumerate(rows) if r[0] > day), len(rows))
        rows = rows[:i] + [make(day, b, rows[i] if i < len(rows) else None)] + rows[i:]
    return rows


def ratio(nxt: tuple | None) -> float:
    """Adjusted over plain close of a (day, close, adjusted close, ...) row: 1 for the newest day, which has no next row."""
    return nxt[2] / nxt[1] if nxt else 1.0
