"""Is the data new enough to change anything with? (2027-01-01)

On 12-26 the weekly option search was found to have switched the main account's settings twice on prices that had
stopped seven weeks earlier; the file was written every week, on time. That search has checked its prices since. This is
the same line for everything a program changes by itself (claude-c, 12-31: 「超过 3 个交易日没更新，就不许改」): the newest
day in the data may trail the last finished session by MAX_BEHIND sessions at most, or nothing changes; and whatever
does change says which day its data reaches.

Used by `hero evolve` (the live settings and the shadow of the old rule), hero.goal (the weekly choice of methods) and
hero.universe (the monthly stock list). A rule changed by hand states the day in its own write-up (CLAUDE.md).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from hero import session

ET = ZoneInfo("America/New_York")
MAX_BEHIND = 3


def finished(now: datetime) -> date:
    """The last session that had closed by `now` (a naive time is New York's)."""
    now = now.astimezone(ET) if now.tzinfo else now
    day = now.date()
    if session.is_session(day) and now.strftime("%H:%M") >= (session.early_close(day) or session.CLOSE):
        return day
    return session.prev_session(day)


def behind(newest: str | date | None, now: datetime) -> int | None:
    """Sessions finished after the data's newest day; None when there is no data at all."""
    if not newest:
        return None
    d, last, n = date.fromisoformat(str(newest)[:10]), finished(now), 0
    while d < last:
        d = session.next_session(d)
        n += 1
    return n


def usable(newest: str | date | None, now: datetime) -> bool:
    n = behind(newest, now)
    return n is not None and n <= MAX_BEHIND


def end_of(day: str) -> datetime:
    """The last minute of a day, for a job that is told its date and not the time."""
    return datetime.combine(date.fromisoformat(day), datetime.min.time()) + timedelta(hours=23, minutes=59)
