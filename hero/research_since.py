"""Prices only, for item 38 (notes/experiments.md; the lines were pushed on 12-27 at 19:38 ET, before this ran): what the two
rules with the best histories would have bought on the sessions after their studies ended. It fetches and stores; it prints
counts and never an average -- the reading happens offline afterwards, by those lines.

  pullback  the study's 101 names (research/2026-10-23-pullback.json), 10-22 to END: every day a name is in the rule's cell
            (up 20%+ over the 20 sessions before, above its 50-day average, 3-10% under its 20-session high, a down day) --
            `first` marks the ones the study's one-event-per-five-sessions rule would have kept; the nearest expiry 8 to 12
            days out (what the live rule asks for), at the money and 3% out, marked at each session's close.
  pead      every report we scored since 10-19 that gapped up 5%+ and closed at or above its open: the next session at 10:00,
            next week's call (5 to 12 days) 3% beyond the open; `studied` marks the names the study covered. And the 10:00
            price of the study's own 68 calls, which it did not store.
  turned    the contracts the pullback ledgers' 10% spread cap turned down: their daily closes from that day on.

Research only, no orders. Run: python -m hero.research_since   (on GitHub Actions: research.yml, study `since`)
"""

from __future__ import annotations

import glob
import json
import re
import statistics
import sys
from datetime import date, timedelta
from pathlib import Path

from hero.research_0dte import at_or_after
from hero.research_chase import bars_for
from hero.research_dip_week import HOLD, option_path
from hero.research_event_turn import Pace
from hero.research_ideas import contract, minutes
from hero.research_pullback import GAP_SESSIONS, HIGH, LOW, MOM

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "research" / "2026-12-27-since.json"
FROM, END, CELL_MOM = "2026-10-22", "2026-12-24", 0.20
QUOTE = re.compile(r"买价 \$([\d.]+) / 卖价 \$([\d.]+)")


def cell_days(days: list[str], highs: list[float], closes: list[float]) -> list[dict]:
    """Every session in the rule's cell; `first` = kept by the study's rule (one event per name per five sessions, counted
    over all pullbacks after a 10%+ run, as hero.research_pullback.events does)."""
    out, last = [], -99
    for i in range(51, len(days)):
        mom = closes[i - 1] / closes[i - 21] - 1
        dip = closes[i] / max(highs[i - 20:i]) - 1
        if not (mom >= MOM and LOW <= dip <= HIGH and closes[i] > statistics.mean(closes[i - 50:i])):
            continue
        first = i - last >= GAP_SESSIONS
        if first:
            last = i
        if mom >= CELL_MOM and closes[i] < closes[i - 1]:
            out.append({"day": days[i], "i": i, "mom": round(mom, 4), "from_high": round(dip, 4), "first": first,
                        "stock": {f"s{k}": round(closes[i + k] / closes[i] - 1, 4) for k in (1, 3, 5) if i + k < len(closes)}})
    return out


def legs(client, und: str, day: str, spot: float, sessions: list[str], stock: dict[str, float]) -> dict[str, dict]:
    """The rule's two contracts with their closes: `px` on the day, `path` on the next sessions (hero.research_dip_week)."""
    d0, cs = date.fromisoformat(day), []
    for status in ("inactive", "active"):
        try:
            cs += client.option_contracts(und, status=status, type="call", expiration_date_gte=(d0 + timedelta(days=8)).isoformat(),
                                          expiration_date_lte=(d0 + timedelta(days=12)).isoformat(),
                                          strike_price_gte=f"{spot * 0.95:.2f}", strike_price_lte=f"{spot * 1.08:.2f}")
        except Exception:
            pass
    if not cs:
        return {}
    exp = min(c["expiration_date"] for c in cs)
    ks = sorted((float(c["strike_price"]), c["symbol"]) for c in cs if c["expiration_date"] == exp)
    want = {"atm": min(ks, key=lambda k: abs(k[0] - spot)), "otm3": next((k for k in ks if k[0] >= spot * 1.03), None)}
    bars = closes_of(client, sorted({k[1] for k in want.values() if k}), day)
    out = {}
    for name, k in want.items():
        marks = bars.get(k[1], {}) if k else {}
        if not marks.get(day):
            continue
        path, done = option_path(marks[day], marks, sessions, exp, k[0], stock)
        out[name] = {"option": k[1], "expiry": exp, "strike": k[0], "px": marks[day], "path": [round(x, 4) for x in path], "done": done,
                     "traded": [d in marks for d in sessions[:len(path)]]}          # False: nobody traded it that day, `path` repeats the last close
    return out


def closes_of(client, syms: list[str], day: str) -> dict[str, dict[str, float]]:
    try:
        got = client.option_bars(syms, day, f"{END}T23:00:00Z", timeframe="1Day")
    except Exception:
        return {}
    return {s: {b["t"][:10]: float(b["c"]) for b in bs if b["t"][:10] <= END} for s, bs in got.items()}


def pullback(client, pace) -> dict:
    names = json.loads((ROOT / "research" / "2026-10-23-pullback.json").read_text())["names"]
    split = client.daily_bars(names, "2023-10-01", adjustment="split", feed="sip")
    raw = client.daily_bars(names, "2026-06-01", adjustment="raw", feed="sip")
    rows, no_price = [], 0
    for und in names:
        bs = [b for b in split.get(und, []) if b["t"][:10] <= END]
        days = [b["t"][:10] for b in bs]
        stock = {b["t"][:10]: float(b["c"]) for b in raw.get(und, [])}
        for e in cell_days(days, [float(b["h"]) for b in bs], [float(b["c"]) for b in bs]):
            if e["day"] < FROM:
                continue
            i = e.pop("i")
            spot = stock.get(e["day"], 0.0) or float(bs[i]["c"])
            got = legs(client, und, e["day"], spot, days[i + 1:], stock)
            no_price += not got
            rows.append({**e, "und": und, "spot": spot, "legs": got})
            pace.wait()
    return {"names": len(names), "with_bars": sum(bool(split.get(x)) for x in names), "rows": rows, "no_price": no_price}


def pead_events() -> list[dict]:
    studied = {e["symbol"] for e in json.loads(open(sorted(glob.glob(str(ROOT / "research" / "*-earnings-reactions.json")))[-1]).read())["events"]}
    out = []
    for f in sorted(glob.glob(str(ROOT / "research" / "earnings-forecast" / "20??-??-??.json"))):
        for r in json.loads(open(f).read()).get("reports") or []:
            x = r.get("result") or {}
            g, m = x.get("gap"), x.get("move")
            if g is None or m is None or not r.get("reaction_day") or g < 0.05:
                continue
            held = (1 + m) / (1 + g) - 1
            if held >= 0:
                out.append({"und": r["symbol"], "react": r["reaction_day"], "gap": g, "held": round(held, 4), "studied": r["symbol"] in studied})
    return out


def pead(client, pace) -> dict:
    evs = pead_events()
    bars = bars_for(client, sorted({e["und"] for e in evs}), f"{END}T23:00:00Z", "raw")
    rows, no_price = [], 0
    for e in evs:
        nxt = next((b for b in bars.get(e["und"], []) if e["react"] < b["t"][:10] <= END), None)
        if not nxt:
            continue
        day, spot = nxt["t"][:10], float(nxt["o"])
        got = contract(client, e["und"], "C", day, spot, 0.03, 5, 12)
        at = at_or_after(minutes(client, got[0], day), "10:00") if got else None
        pace.wait()
        if not at or float(at[1]["c"]) <= 0:
            no_price += 1
            rows.append({**e, "day": day, "spot": spot, "sym": got[0] if got else None, "px": None})
            continue
        sessions = [b["t"][:10] for b in bars[e["und"]] if day < b["t"][:10] <= END]
        marks = closes_of(client, [got[0]], day).get(got[0], {})
        path = [{"day": d, "c": marks[d]} for d in sorted(marks) if d > day][:3]        # as the study: the option's own daily bars
        rows.append({**e, "day": day, "spot": spot, "sym": got[0], "expiry": got[1], "at": at[0], "px": float(at[1]["c"]), "path": path,
                     "done": len(path) >= 3 or got[1] <= END, "stock3": round(next((float(b["c"]) for b in bars[e["und"]] if len(sessions) >= 2 and b["t"][:10] == sessions[1]), 0.0) / spot - 1, 4) if len(sessions) >= 2 else None})
    old = []
    for r in json.loads((ROOT / "research" / "2026-10-13-pead.json").read_text())["rows"]:
        if r["kind"] == "C":
            at = at_or_after(minutes(client, r["sym"], r["day"]), "10:00")
            old.append({"und": r["und"], "day": r["day"], "sym": r["sym"], "px": float(at[1]["c"]) if at else None})
            pace.wait()
    return {"events": len(evs), "rows": rows, "no_price": no_price, "study_prices": old}


def turned(client, pace) -> list[dict]:
    out = []
    for line in (ROOT / "journal-s500" / "trades.jsonl").read_text(encoding="utf-8").splitlines():
        e = json.loads(line) if line.strip() else {}
        m = QUOTE.search(e.get("why", "")) if e.get("kind") == "sleeve_skip" and str(e.get("sleeve", "")).startswith("pullback") else None
        if not m or "价差超过" not in e["why"]:
            continue
        day = e["ts"][:10]
        out.append({"day": day, "sleeve": e["sleeve"], "sym": e["symbol"], "bid": float(m.group(1)), "ask": float(m.group(2)),
                    "marks": closes_of(client, [e["symbol"]], day).get(e["symbol"], {})})
        pace.wait()
    return out


def main() -> int:
    from hero.alpaca import Alpaca
    client = Alpaca()
    pace = Pace(client)
    out = {"from": FROM, "end": END, "hold": HOLD, "pullback": pullback(client, pace), "pead": pead(client, pace), "turned_down": turned(client, pace)}
    PAGE.write_text(json.dumps(out, ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
    p, q = out["pullback"], out["pead"]
    print(json.dumps({"pullback": {k: p[k] for k in ("names", "with_bars", "no_price")} | {"rows": len(p["rows"])},
                      "pead": {"events": q["events"], "rows": len(q["rows"]), "no_price": q["no_price"], "study_prices": sum(x["px"] is not None for x in q["study_prices"])},
                      "turned_down": len(out["turned_down"])}))                          # counts only: the lines are read offline
    return 0


if __name__ == "__main__":
    sys.exit(main())
