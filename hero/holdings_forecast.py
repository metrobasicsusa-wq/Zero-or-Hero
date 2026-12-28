"""Forward scorecard for what the two accounts hold (user 2026-11-30: 「要做一个预测未来是什么走势，对于你当前投资的
股票打分」). The same cards and questions as the black-box test (hero/blackbox.py, research/blackbox/README.md),
written after each close for every underlying held, answered by the same kind of blind agent, scored when due.

    python -m hero.holdings_forecast write [YYYY-MM-DD]    # cards + prompt -> research/holdings-forecast/<day>.json, .prompt.txt
    python -m hero.holdings_forecast answers <day> <file>  # store the agent's JSON lines
    python -m hero.holdings_forecast score                 # outcomes for the cards that are due -> scores.md
    python -m hero.holdings_forecast week                  # all of it for the last close, in one go (Sundays, since 12-27)

Prices are Yahoo adjusted daily closes (the same basis as the back test: returns only). Option holdings add one
question - the chance the underlying closes above the strike at expiry - with the market's own answer as the control
(risk-neutral N(d2) from the option's mark). Only records; no orders, no change to config/.
"""

from __future__ import annotations

import json
import math
import re
import sys
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

from hero import blackbox as bb
from hero import session, yahoo_days

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "research" / "holdings-forecast"
MODEL = "claude-fable-5-2"
SNAPSHOTS = {"main": ROOT / "journal" / "snapshot.json", "s500": ROOT / "journal-s500" / "snapshot.json"}
OCC = re.compile(r"^([A-Z.]+)(\d{6})([CP])(\d{8})$")
RATE = 0.04


def parse_option(sym: str) -> dict | None:
    m = OCC.match(sym)
    if not m:
        return None
    und, ymd, cp, k = m.groups()
    return {"und": und, "expiry": f"20{ymd[:2]}-{ymd[2:4]}-{ymd[4:]}", "cp": cp, "strike": int(k) / 1000}


def holdings(paths: dict[str, Path] = SNAPSHOTS) -> dict[str, dict]:
    """{underlying: {"accounts": [...], "options": [{symbol, expiry, cp, strike, mark}]}} from both snapshots."""
    out: dict[str, dict] = {}
    for acct, p in paths.items():
        if not p.exists():
            continue
        for pos in json.loads(p.read_text()).get("positions") or []:
            sym = pos.get("symbol", "")
            opt = parse_option(sym) if pos.get("asset_class") == "us_option" else None
            und = opt["und"] if opt else sym
            h = out.setdefault(und, {"accounts": [], "options": []})
            if acct not in h["accounts"]:
                h["accounts"].append(acct)
            if opt:
                mark = pos.get("fair_price") or pos.get("current_price")
                h["options"].append({"symbol": sym, **{k: opt[k] for k in ("expiry", "cp", "strike")},
                                     "mark": float(mark) if mark not in (None, "") else None})
    return dict(sorted(out.items()))


def fetch(sym: str, start: int = 1420070400) -> bb.Series:
    """Yahoo adjusted daily closes since 2015 (read as untrusted data: only numbers are taken)."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{sym.replace('^', '%5E')}?period1={start}"
           f"&period2={int(datetime.now(timezone.utc).timestamp())}&interval=1d")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    r = json.loads(urllib.request.urlopen(req, timeout=30).read())["chart"]["result"][0]
    off = r["meta"].get("gmtoffset", -18000)
    rows: list[tuple] = []                                    # (day, close, adjusted close)
    for t, c, a in zip(r["timestamp"], r["indicators"]["quote"][0]["close"], r["indicators"]["adjclose"][0]["adjclose"]):
        if a is None:
            continue
        row = (datetime.fromtimestamp(t + off, timezone.utc).date().isoformat(), float(c or a), float(a))
        if rows and rows[-1][0] == row[0]:
            rows[-1] = row
        else:
            rows.append(row)
    rows = yahoo_days.fill(rows, sym.replace("^", "%5E"), lambda day, b, nxt: (day, b[3], b[3] * yahoo_days.ratio(nxt)),
                           through=yahoo_days.last_due())
    return bb.Series([x[0] for x in rows], [x[2] for x in rows])


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(s: float, k: float, t: float, v: float, cp: str, r: float = RATE) -> float:
    if t <= 0 or v <= 0:
        return max(s - k, 0.0) if cp == "C" else max(k - s, 0.0)
    d1 = (math.log(s / k) + (r + v * v / 2) * t) / (v * math.sqrt(t))
    d2 = d1 - v * math.sqrt(t)
    if cp == "C":
        return s * _ncdf(d1) - k * math.exp(-r * t) * _ncdf(d2)
    return k * math.exp(-r * t) * _ncdf(-d2) - s * _ncdf(-d1)


def implied_above(s: float, k: float, t: float, price: float, cp: str) -> float | None:
    """The market's chance the underlying ends above the strike: N(d2) at the volatility that prices the option."""
    if not price or price <= 0 or t <= 0:
        return None
    lo, hi = 0.01, 5.0
    if not bs_price(s, k, t, lo, cp) <= price <= bs_price(s, k, t, hi, cp):
        return None
    for _ in range(80):
        mid = (lo + hi) / 2
        if bs_price(s, k, t, mid, cp) < price:
            lo = mid
        else:
            hi = mid
    v = (lo + hi) / 2
    d2 = (math.log(s / k) + (RATE - v * v / 2) * t) / (v * math.sqrt(t))
    return _ncdf(d2)


def sessions_between(a: str, b: str) -> int:
    d, n = date.fromisoformat(a), 0
    end = date.fromisoformat(b)
    while d < end:
        d = session.next_session(d)
        n += 1
    return n


OPT_RULES = """
Some cards also list options as "OPTn: strike +x% vs close, N trading days". For those, add
  "p_above": {"OPT1": 0.30, ...} = probability the stock closes above that strike on that expiry day.
"""


def write(day: str, snaps: dict[str, Path] = SNAPSHOTS, out: Path = DIR, fetcher=fetch) -> dict:
    held = holdings(snaps)
    spy, vix = fetcher("SPY"), fetcher("^VIX")
    if day not in spy.at:
        raise SystemExit(f"{day}: no SPY close yet")
    cards = []
    for k, (und, h) in enumerate(held.items(), 1):
        ser = fetcher(und)
        if day not in ser.at or ser.at[day] < bb.NEED - 1:
            cards.append({"id": f"H{k:02d}", "sym": und, "skip": "no close or under 260 sessions of history", **h})
            continue
        i = ser.at[day]
        data = {"SPY": spy, "VIX": vix, und: ser}
        l5, l63 = bb.lines(ser.c, i)
        st, mk = bb.state(ser.c, i), bb.market(data, day)
        cid = f"H{k:02d}"
        line = bb.card_line(cid, st, l5, l63, mk, True)
        opts = []
        for j, o in enumerate(h["options"], 1):
            n = sessions_between(day, o["expiry"])
            t = max((date.fromisoformat(o["expiry"]) - date.fromisoformat(day)).days, 0.5) / 365
            o = {**o, "oid": f"OPT{j}", "sessions": n, "strike_vs_close": o["strike"] / ser.c[i] - 1,
                 "market_above": implied_above(ser.c[i], o["strike"], t, o["mark"] or 0, o["cp"])}
            opts.append(o)
            line += f" | {o['oid']}: strike {o['strike_vs_close'] * 100:+.1f}% vs close, {n} trading days"
        cards.append({"id": cid, "sym": und, "day": day, "close": ser.c[i], "l5": l5, "l63": l63, "state": st,
                      "market": mk, "line": line, "accounts": h["accounts"], "options": opts,
                      "controls": bb.controls(ser.c, i, l5, l63), "etf": und in bb.ETFS})
    live = [c for c in cards if "line" in c]
    prompt = bb.RULES + OPT_RULES + "\nColumns: " + bb.CARD_HEADER + "\n\n" + "\n".join(c["line"] for c in live) + "\n"
    rec = {"day": day, "written": datetime.now(timezone.utc).isoformat(timespec="minutes"), "cards": cards, "answers": {}}
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{day}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1))
    (out / f"{day}.prompt.txt").write_text(prompt)
    return rec


def store_answers(day: str, path: Path, out: Path = DIR) -> int:
    p = out / f"{day}.json"
    rec = json.loads(p.read_text())
    got = {a["id"]: a for a in bb.read_answers(path) if "id" in a}
    rec["answers"].update(got)
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=1))
    return len(got)


def week(out: Path = DIR, snaps: dict[str, Path] = SNAPSHOTS, fetcher=fetch, ask=None, day: str | None = None) -> dict:
    """The weekly run: cards for the last close, one clean chat's answers, and the scores of what has come due. A day already
    answered is not asked again (a second answer would be a choice between two)."""
    if ask is None:
        from hero.blackbox_portfolio import ask_cli
        ask = lambda prompt: ask_cli(prompt, MODEL)                                         # noqa: E731
    day = day or yahoo_days.last_due()
    p = out / f"{day}.json"
    if not (p.exists() and json.loads(p.read_text()).get("answers")):
        rec = write(day, snaps, out, fetcher)
        reply = out / f"{day}.reply.tmp"
        reply.write_text(ask((out / f"{day}.prompt.txt").read_text()))
        got, want = store_answers(day, reply, out), sum("line" in c for c in rec["cards"])
        reply.unlink()
        if got < want:
            raise SystemExit(f"{day}: {got} of {want} cards answered")
    score(out, fetcher)
    return json.loads(p.read_text())


def score(out: Path = DIR, fetcher=fetch) -> str:
    """Outcomes for every card that is due; Brier for the agent and the controls; option questions against the
    market's own probability."""
    rows, opt_rows, cache = [], [], {}
    for p in sorted(out.glob("20*.json")):
        rec = json.loads(p.read_text())
        for c in rec["cards"]:
            a = rec["answers"].get(c["id"])
            if "line" not in c or not a:
                continue
            ser = cache.get(c["sym"]) or cache.setdefault(c["sym"], fetcher(c["sym"]))
            i = ser.at.get(c["day"])
            if i is None:
                continue
            o = bb.outcome(ser.c, i, c["l5"], c["l63"])
            card = {**c, "set": "fwd", "long": True, "outcome": o}
            rows += bb.card_scores([card], {c["id"]: a})
            for opt in c.get("options", []):
                j = ser.at.get(opt["expiry"])
                pa = (a.get("p_above") or {}).get(opt["oid"])
                if j is None or pa is None:
                    continue
                y = int(ser.c[j] > opt["strike"] * ser.c[i] / c["close"])        # adjusted-price basis
                opt_rows.append({"day": c["day"], "sym": c["sym"], "subject": bb.brier(bb._clip(pa), y),
                                 "market": bb.brier(opt["market_above"], y) if opt["market_above"] is not None else None})
    L = ["# 持仓走势记分卡", "", "每天收盘后对两个账户持有的标的写同样的匿名卡（`hero/holdings_forecast.py`），到期打分。"
         "只记录，不下单。及格线同 `research/blackbox/README.md`（作答者的 Brier 比底数低 5% 以上）。", ""]
    if not rows:
        L.append("还没有到期的卡。")
    else:
        L += ["| 问题 | 张数 | 作答者 | 底数 | 200 日线 | 动量 | 一律 |", "|---|---|---|---|---|---|---|"]
        for q in bb.QS:
            sel = [r for r in rows if r["q"] == q]
            if sel:
                m = {k: bb._mean(r[k] for r in sel) for k in bb.WHO}
                L.append(f"| {bb.QNAME[q]} | {len(sel)} | " + " | ".join(f"{m[k]:.3f}" for k in bb.WHO) + " |")
    if opt_rows:
        mk = [r["market"] for r in opt_rows if r["market"] is not None]
        L += ["", f"期权「到期收在行权价上方」：{len(opt_rows)} 个，作答者 Brier {bb._mean(r['subject'] for r in opt_rows):.3f}，"
              f"市场隐含 {bb._mean(mk):.3f}" if mk else ""]
    text = "\n".join(L) + "\n"
    (out / "scores.md").write_text(text)
    return text


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "write"
    if cmd == "write":
        d = sys.argv[2] if len(sys.argv) > 2 else datetime.now().date().isoformat()
        r = write(d)
        print(d, [(c["id"], c["sym"]) for c in r["cards"]])
    elif cmd == "answers":
        print(store_answers(sys.argv[2], Path(sys.argv[3])))
    elif cmd == "score":
        print(score())
    elif cmd == "week":
        d = week()
        for c in d["cards"]:
            a = d["answers"].get(c["id"]) or {}
            print(c["sym"], c.get("accounts"), {k: a.get(k) for k in ("p_up5", "p63_up", "p63_down", "p_above") if k in a})
        print((DIR / "scores.md").read_text())
