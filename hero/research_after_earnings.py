"""After a report, does the stock keep going? (experiment list item 5; the readings were written first, 12-10 to 12-24.)

  main  the guide came in above what was expected and the stock still opened down: how do the next 5 and 20 sessions
        compare with the ones that opened up? (12-24: Hewlett Packard Enterprise, Analog Devices and Dell were 14 to 22
        points ahead of SPY after 20 sessions -- already seen, so the group is also shown without them.)
  A     opened 5% or more up: closed above its open ("held") against closed below it ("gave back"), next 5 and 20 sessions
  B     the drift after a 10% gap that held (research/2026-10-13-pead.json): sessions 1-3 against sessions 6-20, in the stock
  C     opened 5% or more either way: does the close go further the same way?

Outcomes of the reports come from research/earnings-forecast/<day>.json (the workflow's own records); the prices after
them from Yahoo's daily closes (split-adjusted, no dividends), against SPY over the same sessions. A name whose price
cannot be read is counted and listed, never dropped in silence. Record only: no order, no setting.

Run: python -m hero.research_after_earnings [cache folder]
"""

from __future__ import annotations

import json
import math
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "research" / "earnings-forecast"
OUT = ROOT / "research" / "2026-12-25-after-earnings"
LAST = "2026-12-24"                     # the last close used
SEEN = {("2026-11-23", "HPE"), ("2026-11-23", "ADI"), ("2026-11-24", "DELL")}   # looked at before the question was written
MIN_N = 20
SPLIT = "2026-11-13"                    # C: the 11-13 report already measured the reactions up to 11-12


def fetch(sym: str, first: str, last: str) -> dict[str, float]:
    a = int(datetime.fromisoformat(first).replace(tzinfo=timezone.utc).timestamp())
    b = int((datetime.fromisoformat(last) + timedelta(days=1)).replace(tzinfo=timezone.utc).timestamp())
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym.replace('.', '-')}?period1={a}&period2={b}&interval=1d"
    for _ in range(3):
        r = subprocess.run(["curl", "-sL", "--max-time", "25", "-A", "Mozilla/5.0", url], capture_output=True, text=True)
        try:
            d = json.loads(r.stdout)["chart"]["result"][0]
            et = lambda t: datetime.fromtimestamp(t - 18000, timezone.utc).strftime("%Y-%m-%d")
            out = {et(t): c for t, c in zip(d["timestamp"], d["indicators"]["quote"][0]["close"]) if c}
            m = d["meta"]                    # the newest daily bar is often sent without prices (12-23): the last trade fills it
            if m.get("regularMarketPrice") and m.get("regularMarketTime") and et(m["regularMarketTime"]) == last:
                out.setdefault(last, m["regularMarketPrice"])
            return out
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    return {}


def closes(syms: list[str], first: str, last: str, cache: Path) -> dict[str, dict[str, float]]:
    cache.mkdir(parents=True, exist_ok=True)
    out, todo = {}, []
    for s in syms:
        p = cache / f"{s}_{first}_{last}.json"
        if p.exists():
            out[s] = json.loads(p.read_text())
        else:
            todo.append(s)
    with ThreadPoolExecutor(6) as ex:
        for s, d in zip(todo, ex.map(lambda x: fetch(x, first, last), todo)):
            out[s] = d
            (cache / f"{s}_{first}_{last}.json").write_text(json.dumps(d))
    return out


def reports() -> list[dict]:
    out = {}
    for f in sorted(FOLDER.glob("2026-*.json")):
        if "judgment" in f.name:
            continue
        d = json.loads(f.read_text(encoding="utf-8"))
        for r in d.get("reports", []):
            if r.get("result"):
                out[(r["symbol"], r["reaction_day"])] = {"date": d["date"], "symbol": r["symbol"], "day": r["reaction_day"],
                                                         "volume": r.get("dollar_volume") or 0, **r["result"]}
    return sorted(out.values(), key=lambda r: (r["day"], r["symbol"]))


def guides() -> dict[tuple[str, str], str | None]:
    out = {}
    for line in (FOLDER / "reasons.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            out[(r["date"], r["symbol"])] = r.get("guide_vs_est")
    return out


def ahead(px: dict[str, float], spy: dict[str, float], days: list[str], day: str, a: int, b: int) -> float | None:
    """The stock's change less SPY's, from the close of session `day` + a to the close of `day` + b."""
    i = days.index(day) if day in spy else None
    if i is None or i + b >= len(days):
        return None
    x, y = days[i + a], days[i + b]
    if x not in px or y not in px:
        return None
    return px[y] / px[x] - spy[y] / spy[x]


def stats(rows: list[tuple[str, float]]) -> dict:
    """rows = (day, value). The error treats every name of one day as one draw (they move together)."""
    xs = [v for _, v in rows]
    if not xs:
        return {"n": 0}
    m, days = statistics.mean(xs), defaultdict(list)
    for d, v in rows:
        days[d].append(v - m)
    k = len(days)
    se = math.sqrt(sum(sum(v) ** 2 for v in days.values()) * k / (k - 1)) / len(xs) if k > 1 else None
    s = sorted(xs)
    return {"n": len(xs), "days": k, "mean": m, "trim3": statistics.mean(s[:-3]) if len(s) > 3 else None,
            "median": statistics.median(xs), "up": sum(x > 0 for x in xs) / len(xs), "se": se}


def halves(rows: list[tuple[str, float]]) -> tuple[list, list]:
    ds = sorted({d for d, _ in rows})
    mid = ds[len(ds) // 2] if ds else ""
    return [r for r in rows if r[0] < mid], [r for r in rows if r[0] >= mid]


def split_day(rows: list[dict]) -> str:
    ds = sorted({r["day"] for r in rows})
    return ds[len(ds) // 2]


def compare(rows: list[dict], group, names: tuple[str, str], horizon: int, px, spy, days) -> dict:
    """Two groups over the same horizon, whole and by halves cut at one day for both groups."""
    lost, vals = [], {names[0]: [], names[1]: []}
    usable = [r for r in rows if group(r) in names and r["day"] in spy and days.index(r["day"]) + horizon < len(days)]
    for r in usable:
        v = ahead(px.get(r["symbol"], {}), spy, days, r["day"], 0, horizon)
        if v is None:
            lost.append((r["symbol"], r["day"], group(r)))
        else:
            vals[group(r)].append((r["day"], v, r["symbol"]))
    if not usable:
        return {"n": 0}
    mid = split_day(usable)
    out = {"horizon": horizon, "mid": mid, "lost": lost}
    for g in names:
        rs = [(d, v) for d, v, _ in vals[g]]
        out[g] = stats(rs)
        out[g]["first_half"] = stats([x for x in rs if x[0] < mid])
        out[g]["second_half"] = stats([x for x in rs if x[0] >= mid])
        out[g]["best"] = [(s, d, round(v, 4)) for d, v, s in sorted(vals[g], key=lambda x: -x[1])[:3]]
    a, b = out[names[0]], out[names[1]]
    if a["n"] and b["n"]:
        out["diff"] = a["mean"] - b["mean"]
        out["diff_se"] = math.sqrt((a["se"] or 0) ** 2 + (b["se"] or 0) ** 2)
        out["diff_halves"] = [(a[h]["mean"] - b[h]["mean"]) if a[h]["n"] and b[h]["n"] else None for h in ("first_half", "second_half")]
    return out


def further(rows: list[dict]) -> dict:
    """C: signed by the jump, how far the close went beyond the open."""
    vals = [(r["day"], (1 if r["gap_pre"] > 0 else -1) * ((1 + r["move"]) / (1 + r["gap"]) - 1)) for r in rows]
    s = stats(vals)
    if s["n"]:
        a, b = halves(vals)
        s["further"] = s.pop("up")
        s["halves"] = [{k: v for k, v in stats(h).items() if k in ("n", "mean", "up")} for h in (a, b)]
    return s


def drift(cache: Path) -> dict:
    d = json.loads((ROOT / "research" / "2026-10-13-pead.json").read_text(encoding="utf-8"))
    ev = sorted({(r["und"], r["react"], r["gap"]) for r in d["rows"] if r["kind"] == "C" and r["gap"] >= 0.10})
    first, last = "2024-01-02", "2026-12-24"
    px = closes(sorted({e[0] for e in ev}) + ["SPY"], first, last, cache)
    spy = px["SPY"]
    days = sorted(spy)
    early, late, lost = [], [], []
    for und, react, gap in ev:
        a, b = ahead(px[und], spy, days, react, 1, 3), ahead(px[und], spy, days, react, 6, 20)
        if a is None or b is None:
            lost.append((und, react))
            continue
        early.append((react, a, und)), late.append((react, b, und))
    out = {"n_events": len(ev), "lost": lost, "early": stats([x[:2] for x in early]), "late": stats([x[:2] for x in late]),
           "late_minus_early": stats([(x[0], y[1] - x[1]) for x, y in zip(early, late)])}
    years = defaultdict(list)
    for r, v, _ in late:
        years[r[:4]].append(v)
    out["late_by_year"] = {y: (round(statistics.mean(v), 4), len(v)) for y, v in sorted(years.items())}
    out["late_best"] = [(u, r, round(v, 4)) for r, v, u in sorted(late, key=lambda x: -x[1])[:3]]
    return out


BUCKETS = (("高开 10% 以上", 0.10, 9.0), ("高开 5%–10%", 0.05, 0.10), ("高开 2%–5%", 0.02, 0.05), ("上下 2% 以内", -0.02, 0.02),
           ("低开 2%–5%", -0.05, -0.02), ("低开 5%–10%", -0.10, -0.05), ("低开 10% 以上", -1.0, -0.10))


def by_open(rs: list[dict], cache: Path, first: str) -> dict:
    """Exploration, no line written first: all the reports by their opening jump, the next 5 and 20 sessions, less SPY
    and less IWM (most of these names are small). Names without a price are counted."""
    px = closes(sorted({r["symbol"] for r in rs}) + ["SPY", "IWM"], first, LAST, cache)
    days = sorted(px["SPY"])
    out = {"no_price": sorted({r["symbol"] for r in rs if not px[r["symbol"]]}), "rows": []}
    for name, lo, hi in BUCKETS:
        rows = [r for r in rs if (lo <= r["gap"] < hi if lo >= 0.02 else lo < r["gap"] <= hi if hi <= -0.02 else lo < r["gap"] < hi)]
        line = {"open": name, "reports": len(rows)}
        for h in (5, 20):
            due = [r for r in rows if r["day"] in px["SPY"] and days.index(r["day"]) + h < len(days)]
            for bench in ("SPY", "IWM"):
                vals = [(r["day"], ahead(px[r["symbol"]], px[bench], days, r["day"], 0, h)) for r in due]
                line[f"{bench}/{h}"] = {**stats([v for v in vals if v[1] is not None]), "lost": sum(v[1] is None for v in vals)}
        out["rows"].append(line)
    out["same_day"] = {f"{name}/{bench}/{h}": same_day(rs, pick, px, bench, h) for h in (5, 20) for bench in ("SPY",)
                       for name, pick in (("高开 5% 以上", lambda r: r["gap"] >= 0.05), ("低开 5% 以上", lambda r: r["gap"] <= -0.05))}
    out["season_drift"] = [this_season(rs, px, f) for f in (0, 3e6, 20e6)]
    return out


def same_day(rs: list[dict], pick, px: dict, bench: str, h: int) -> dict:
    """The picked reports less the ones of the same day that opened within 2%, weighted by the picked: what is left when
    the days themselves (the whole market, the whole season) are taken out."""
    days, by = sorted(px["SPY"]), defaultdict(lambda: {"pick": [], "flat": []})
    for r in rs:
        side = "pick" if pick(r) else "flat" if abs(r["gap"]) < 0.02 else None
        if side and r["day"] in px["SPY"] and days.index(r["day"]) + h < len(days):
            v = ahead(px[r["symbol"]], px[bench], days, r["day"], 0, h)
            if v is not None:
                by[r["day"]][side].append(v)
    ds = [(statistics.mean(v["pick"]) - statistics.mean(v["flat"]), len(v["pick"])) for v in by.values() if v["pick"] and v["flat"]]
    w = sum(n for _, n in ds)
    m = sum(x * n for x, n in ds) / w
    se = math.sqrt(sum((n * (x - m)) ** 2 for x, n in ds) * len(ds) / (len(ds) - 1)) / w
    return {"n": w, "days": len(ds), "mean": m, "se": se, "t": m / se}


def this_season(rs: list[dict], px: dict, floor: float) -> dict:
    """B again on this season's reports, which the 10-13 file does not have: opened 10% or more up and closed at or above
    the open, with at least `floor` traded on IEX the day before."""
    days = sorted(px["SPY"])
    rows = [r for r in rs if r["gap"] >= 0.10 and r["move"] >= r["gap"] and r["volume"] >= floor and r["day"] in px["SPY"]
            and days.index(r["day"]) + 20 < len(days)]
    cut = lambda a, b: stats([(r["day"], v) for r in rows if (v := ahead(px[r["symbol"]], px["SPY"], days, r["day"], a, b)) is not None])
    return {"floor": floor, "early": cut(1, 3), "late": cut(6, 20)}


def compute(cache: Path) -> dict:
    rs, g = reports(), guides()
    for r in rs:
        r["guide"] = g.get((r["date"], r["symbol"]))
        if r.get("gap_pre") is None:
            r["gap_pre"] = r["gap"]
    labelled = [r for r in rs if r["guide"]]
    up5 = [r for r in rs if r["gap"] >= 0.05]
    syms = sorted({r["symbol"] for r in labelled} | {r["symbol"] for r in up5})
    first = "2026-10-15"
    px = closes(syms + ["SPY"], first, LAST, cache)
    spy = px["SPY"]
    days = sorted(spy)
    rep = {"reports": len(rs), "labelled": len(labelled), "up5": len(up5), "symbols": len(syms),
           "no_price": sorted(s for s in syms if not px[s]), "spy_days": len(days), "last": days[-1]}

    side = lambda r: "down" if r["gap_pre"] < 0 else "up" if r["gap_pre"] > 0 else None
    above = [r for r in labelled if r["guide"] == "above"]
    rep["main"] = {str(h): compare(above, side, ("down", "up"), h, px, spy, days) for h in (5, 20)}
    fresh = [r for r in above if (r["date"], r["symbol"]) not in SEEN]
    rep["main_unseen"] = {str(h): compare(fresh, side, ("down", "up"), h, px, spy, days) for h in (5, 20)}
    rep["grid"] = {}
    for guide in ("above", "inline", "below"):
        for s in ("up", "down"):
            for h in (5, 20):
                rows = [r for r in labelled if r["guide"] == guide and side(r) == s and r["day"] in spy and days.index(r["day"]) + h < len(days)]
                vals = [(r["day"], ahead(px[r["symbol"]], spy, days, r["day"], 0, h)) for r in rows]
                rep["grid"][f"{guide}/{s}/{h}"] = {**stats([v for v in vals if v[1] is not None]), "lost": sum(v[1] is None for v in vals)}

    held = lambda r: "held" if r["move"] > r["gap"] else "gave" if r["move"] < r["gap"] else None
    rep["A"] = {str(h): compare(up5, held, ("held", "gave"), h, px, spy, days) for h in (5, 20)}
    rep["B"] = drift(cache)
    rep["D"] = by_open(rs, cache, first)
    big = [r for r in rs if abs(r["gap_pre"]) >= 0.05 and r.get("move") is not None]
    rep["C"] = {"all": further(big), "up": further([r for r in big if r["gap_pre"] > 0]), "down": further([r for r in big if r["gap_pre"] < 0]),
                "new_all": further([r for r in big if r["day"] >= SPLIT]), "new_up": further([r for r in big if r["day"] >= SPLIT and r["gap_pre"] > 0]),
                "new_down": further([r for r in big if r["day"] >= SPLIT and r["gap_pre"] < 0])}
    return rep


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    rep = compute(Path(args[0]) if args else ROOT / ".cache" / "after-earnings")
    OUT.with_suffix(".json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False, indent=1, default=str)[:200], "...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
