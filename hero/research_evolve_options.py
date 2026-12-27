"""Search the main account's option parameters on real option history (owner, 10-30: 「那下次进化加上期权参数」).

The weekly evolution (hero/evolve.py) only searches the stock side, yet since 10-01 nearly all of the account's gain
came from the 10% option sleeve (XLV, XLE, AAPL, TSLA calls). This replays that sleeve's rule on Alpaca's option
history (daily bars from early 2024) with the stock parameters fixed at the live config, over a grid of option
parameters, and scores each set the way evolve.py scores stocks: the worse of the training and validation Sharpe of
the combined (stock + option) daily returns, so a set has to work in both periods.

The rule replayed (hero/engine.py _option_entries / _option_exits, hero/strategies/options.py):
  while the regime symbol is above its 200-day line, calls on the momentum ranking's top names not yet held (one
  contract series per name, `max_positions` at once), else a put on the regime symbol; the contract is the strike
  whose |delta| is closest to `target_delta` on the first Friday expiry at least `min_dte` days out and no later than
  `max_dte` days, and (earnings_guard) before the name's next report; size = allocation x equity / max_positions,
  whole contracts; out at `take_profit`, `stop_loss`, or `exit_dte` days before expiry, or the day before a report.
Simplifications, all written into the report: fills at the day's close, not 09:40 mids; delta from Black-Scholes
implied by that close (no greeks in history); 2% of the premium paid each way; a strike with no trade that day is
skipped at entry and carries its last close as a mark; equity for sizing is fixed at $100k; an entry whose expiry
crosses a split of its underlying is skipped (the adjusted contracts change symbol, so the old one's price would
stand still from that day on). Until 12-26 only the 2024 splits of NVDA and AVGO were known here; the five sector
ETFs that split on 2025-12-05 (XLB, XLE, XLK, XLU, XLY) were not. Record only: nothing is adopted here. Run: python -m hero.research_evolve_options  (the chain cache lives in research/evolve-cache/).
"""

from __future__ import annotations

import gzip
import itertools
import json
import math
import statistics
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from hero import backtest, robust
from hero.indicators import sharpe
from hero.session import is_session, prev_session
from hero.strategies import momentum

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "research" / "evolve-cache" / "option-chains-2.json.gz"   # "option-chains" (to 12-26) held prices frozen on 11-06
EVENTS = ROOT / "research" / "2026-10-02-earnings-reactions.json"
HISTORY_START = "2024-01-02"      # stock closes from here (warm-up); Alpaca option bars begin 2024-02
OPTIONS_START = "2024-03-15"      # first entry day
EQUITY = 100_000.0
SLIP = 0.02                        # of the premium, each way
RATE = 0.045
SPLITS = {"NVDA": ["2024-06-10"], "AVGO": ["2024-07-15"]}   # on top of these: every split in data/broker/corporate.json
CORPORATE = ROOT / "data" / "broker" / "corporate.json"
STALE = 5                          # sessions without a trade in the contract: the price it was sold at is a guess
WIDER = 0.06                       # extra room on each side when a chain is fetched
NEAR_REPORT = 4                    # days: a calendar this close to a report is taken for its date
FRESH = 3                          # the newest option price has to be within this many sessions of the end, or nothing is adopted
ETFS = {"SPY", "QQQ", "IWM", "DIA", "XLK", "XLF", "XLE", "XLV", "XLY", "XLI", "XLP", "XLB", "XLU", "XLC", "SMH", "IGV"}
TRAIN_FRACTION = 0.7
MIN_IMPROVEMENT = 0.15
MIN_VAL_TRADES = 20
RESTORE_TRADES = 20                # the main account stopped buying options: see paused()
GRID = {
    "target_delta": [0.3, 0.5, 0.7],
    "dte": [(30, 60), (45, 90), (60, 120)],
    "take_profit": [0.4, 0.6, 1.0],
    "stop_loss": [-0.3, -0.4, -0.6],
    "exit_dte": [7, 14],
    "allocation": [0.05, 0.10, 0.15],
}


# ---------------------------------------------------------------- Black-Scholes (delta from a price, no greeks in history)
def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(s: float, k: float, t: float, sigma: float, call: bool, r: float = RATE) -> float:
    if t <= 0 or sigma <= 0:
        return max(s - k, 0.0) if call else max(k - s, 0.0)
    d1 = (math.log(s / k) + (r + sigma * sigma / 2) * t) / (sigma * math.sqrt(t))
    d2 = d1 - sigma * math.sqrt(t)
    if call:
        return s * _ncdf(d1) - k * math.exp(-r * t) * _ncdf(d2)
    return k * math.exp(-r * t) * _ncdf(-d2) - s * _ncdf(-d1)


def implied_vol(price: float, s: float, k: float, t: float, call: bool) -> float | None:
    """Bisection on [1%, 500%]; None when the price is below intrinsic or outside that band."""
    lo, hi = 0.01, 5.0
    if t <= 0 or price <= bs_price(s, k, t, lo, call) or price >= bs_price(s, k, t, hi, call):
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if bs_price(s, k, t, mid, call) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def bs_delta(s: float, k: float, t: float, sigma: float, call: bool, r: float = RATE) -> float:
    d1 = (math.log(s / k) + (r + sigma * sigma / 2) * t) / (sigma * math.sqrt(t))
    return _ncdf(d1) if call else _ncdf(d1) - 1


# ---------------------------------------------------------------- calendar and earnings
def friday_expiries(sessions: list[str], earliest: date, latest: date) -> list[str]:
    """The weekly expiries between the two dates, nearest first: each Friday on or after `earliest`, or the session
    before it when that Friday is a holiday (Good Friday, 2025-07-04) and that session is not before `earliest`. Past the
    last session in `sessions` (an entry near the end of the sample, whose expiry is still in the future) the same comes
    from hero.session's holiday rules. (Until 12-26 it came from a list kept here by hand, without Juneteenth: 2026-06-19
    was, and 2027-06-18 would have been, asked for on a day the market is shut.) The caller tries them in turn: a sector
    ETF's near weekly often has no trades while its monthly (the third Friday) does, and the live engine scans the whole
    window and takes whatever has quotes."""
    out, last = [], sessions[-1] if sessions else ""
    d = earliest + timedelta(days=(4 - earliest.weekday()) % 7)
    while d <= latest:
        iso = d.isoformat()
        if iso > last:
            pick = d if is_session(d) else prev_session(d)
            if pick >= earliest and pick.isoformat() not in out:
                out.append(pick.isoformat())
        elif iso in sessions:
            out.append(iso)
        else:
            prev = [x for x in sessions if x < iso]
            if prev and date.fromisoformat(prev[-1]) >= earliest and prev[-1] not in out:
                out.append(prev[-1])
        d += timedelta(days=7)
    return out


def friday_expiry(sessions: list[str], earliest: date, latest: date) -> str | None:
    xs = friday_expiries(sessions, earliest, latest)
    return xs[0] if xs else None


def report_calendar(events_path: Path = EVENTS, upcoming: Path | None = None, kept: Path | None = None,
                    scored: Path | None = None) -> dict[str, list[tuple[str, str]]]:
    """symbol -> sorted (report date, 'pre' | 'post'): the five-year reactions file (it ends on 2026-10-02), the days
    after it from the calendar as it stood shortly before each report (data/earnings/<day>.json, kept every session)
    and from the reports scored since (research/earnings-forecast/<day>.json), and what is still ahead
    (data/earnings.json). Until 12-26 the middle part was missing: from October on the replay
    did not know the reports had happened and held options through them, which the live rule never does."""
    out: dict[str, set] = {}
    for f in sorted((kept or ROOT / "data" / "earnings").glob("20*.json")):
        try:
            x = json.loads(f.read_text())
            seen = date.fromisoformat(x["fetched_on"])
            for s, rs in (x.get("reports") or {}).items():
                for r in rs:
                    if 0 <= (date.fromisoformat(r["date"]) - seen).days <= NEAR_REPORT:
                        out.setdefault(s, set()).add((r["date"], "pre" if "pre" in str(r.get("time") or "") else "post"))
        except Exception:
            continue
    for f in sorted((scored or ROOT / "research" / "earnings-forecast").glob("20??-??-??.json")):
        try:
            for r in json.loads(f.read_text()).get("reports") or []:
                if r.get("result"):
                    out.setdefault(r["symbol"], set()).add((r["report_date"], "pre" if "pre" in str(r.get("time") or "") else "post"))
        except Exception:
            continue
    try:
        for e in json.loads(events_path.read_text()).get("events", []):
            acc = datetime.fromisoformat(e["accepted"])
            out.setdefault(e["symbol"], set()).add((acc.date().isoformat(), "post" if acc.hour >= 16 else "pre"))
    except Exception:
        pass
    try:
        for s, rs in (json.loads((upcoming or ROOT / "data" / "earnings.json").read_text()).get("reports") or {}).items():
            for r in rs:
                out.setdefault(s, set()).add((r["date"], "pre" if "pre" in str(r.get("time") or "") else "post"))
    except Exception:
        pass
    return {s: sorted(v) for s, v in out.items()}


def last_safe_expiry(reports: list[tuple[str, str]], day: str) -> str | None:
    """The last expiry that settles before the next report after `day`: the day before a pre-market report, the
    report day itself for one after the close. None when no report is known (the ETFs)."""
    nxt = next((r for r in reports if r[0] > day), None)
    if not nxt:
        return None
    d = date.fromisoformat(nxt[0])
    return (d - timedelta(days=1) if nxt[1] == "pre" else d).isoformat()


def split_days(path: Path = CORPORATE) -> dict[str, list[str]]:
    """symbol -> the days its shares split: the broker's corporate-action file (refreshed every session) plus SPLITS."""
    out = {s: set(ds) for s, ds in SPLITS.items()}
    try:
        for x in json.loads(path.read_text()).get("splits", []):
            out.setdefault(x["symbol"], set()).add(x["day"])
    except Exception:
        pass
    return {s: sorted(ds) for s, ds in out.items()}


def crosses_split(splits: dict[str, list[str]], und: str, day: str, expiry: str) -> bool:
    """A contract bought on `day` would still be alive when its underlying splits."""
    return any(day < s <= expiry for s in splits.get(und, ()))


# ---------------------------------------------------------------- option chains, cached
def band_of(und: str) -> float:
    """How far from the price the strikes go: where a 0.3-0.7 delta lives at 30-120 days (index ETFs ~15% volatility,
    single names ~50%)."""
    return 0.12 if und in ETFS else 0.22


class Chains:
    """(underlying, expiry, kind) -> {strike: {"sym", "bars": {day: close}}}, fetched from Alpaca (contracts, then daily
    bars from 130 days before the expiry) and kept in a gzip file so the weekly search only pays for new weeks.

    "_partial" marks a chain whose expiry was still ahead when it was fetched (its contracts trade on, new ones get
    listed) or whose fetch failed: the next run fetches it again, once per run. "_range" is the strikes that were asked
    for: a day whose band around the price is not inside it fetches the chain again, wider. (Until 12-26 neither was so.
    A chain whose expiry was ahead was never fetched again, and every search from 11-14 on ran on option prices that
    stopped on 11-06; and a chain only ever held the strikes near the price on the day it was first asked for, so the
    same settings gave different trades depending on who had asked first.)"""

    def __init__(self, client, path: Path = CACHE, pace=None):
        self.c, self.path, self.pace = client, path, pace
        self.data: dict[str, dict] = {}
        self.fresh: set[str] = set()     # fetched by this run
        self.dirty = self.failed = 0
        if path.exists():
            with gzip.open(path, "rt") as f:
                self.data = json.load(f)

    def chain(self, und: str, expiry: str, kind: str, spot: float) -> dict[str, dict]:
        key, band, have = f"{und}|{expiry}|{kind}", band_of(und), self.data.get(f"{und}|{expiry}|{kind}") or {}
        lo, hi = spot * (1 - band), spot * (1 + band)
        had = have.get("_range")
        if had and had["lo"] <= lo and hi <= had["hi"] and ("_partial" not in have or key in self.fresh):
            return have
        lo, hi = lo * (1 - WIDER), hi * (1 + WIDER)                              # some room, so that a drift asks once
        if had:
            lo, hi = min(lo, had["lo"]), max(hi, had["hi"])
        cs, broken = [], False
        for status in ("inactive", "active"):
            try:
                cs += self.c.option_contracts(und, status=status, type=kind, expiration_date_gte=expiry, expiration_date_lte=expiry,
                                              strike_price_gte=f"{lo:.2f}", strike_price_lte=f"{hi:.2f}")
            except Exception:
                broken = True
            if self.pace:
                self.pace.wait()
        out: dict[str, dict] = {}
        syms = sorted({c["symbol"] for c in cs})
        bars = {}
        if syms:
            start = (date.fromisoformat(expiry) - timedelta(days=130)).isoformat()
            until = min(date.fromisoformat(expiry), date.today())   # an end date in the future is refused
            end = f"{until.isoformat()}T23:59:00Z"
            if until >= date.today():                                  # today: 23:59Z is still ahead of a run at 21:30Z
                end = (datetime.now(timezone.utc) - timedelta(minutes=16)).strftime("%Y-%m-%dT%H:%M:%SZ")
            try:
                bars = self.c.option_bars(syms, start, end, timeframe="1Day")
            except Exception:
                broken = True
            if self.pace:
                self.pace.wait()
        for c in cs:
            k = f"{float(c['strike_price']):g}"
            out[k] = {"sym": c["symbol"], "bars": {b["t"][:10]: float(b["c"]) for b in bars.get(c["symbol"], [])}}
        out["_range"] = {"sym": "", "bars": {}, "lo": round(lo, 4), "hi": round(hi, 4)}
        if broken or date.today() <= date.fromisoformat(expiry):
            out["_partial"] = {"sym": "", "bars": {}}   # still trading (or not listed yet), or a failed request
        self.failed += broken
        self.fresh.add(key)
        self.data[key] = out
        self.dirty += 1
        if self.dirty % 25 == 0:
            self.save()
        return out

    def newest(self) -> str:
        """The last day any contract in here has a price for."""
        return max((day for ch in self.data.values() for c in ch.values() for day in c["bars"]), default="")

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(self.path, "wt") as f:
            json.dump(self.data, f)


# ---------------------------------------------------------------- the replay
def stock_returns(closes: dict[str, list[float]], p: dict, cfg: dict, start: int, end: int,
                  macro_closes: dict | None = None) -> list[float]:
    """backtest.run's daily return series (it only returns the summary)."""
    rets, w_prev = [], {}
    for t in range(start, end - 1):
        mc = {s: xs[: t + 1] for s, xs in macro_closes.items()} if macro_closes else None
        w = momentum.target_weights({s: xs[: t + 1] for s, xs in closes.items()}, p, cfg["regime_symbol"],
                                    cfg["risk"]["max_position_pct"], held=frozenset(w_prev), macro_closes=mc)
        turnover = sum(abs(w.get(s, 0) - w_prev.get(s, 0)) for s in set(w) | set(w_prev))
        rets.append(sum(wt * (closes[s][t + 1] / closes[s][t] - 1) for s, wt in w.items()) - backtest.COST * turnover)
        w_prev = w
    return rets


def pick_strike(chain: dict[str, dict], day: str, spot: float, expiry: str, call: bool, target: float,
                band: float | None = None) -> tuple[str, float, float] | None:
    """(strike, close, |delta|) of the strike traded on `day` whose Black-Scholes |delta| is nearest the target, among
    those within `band` of the price: what else the chain happens to hold must not matter."""
    t = (date.fromisoformat(expiry) - date.fromisoformat(day)).days / 365
    best = None
    for k, c in chain.items():
        if k.startswith("_") or (band is not None and abs(float(k) / spot - 1) > band):
            continue
        px = c["bars"].get(day)
        if not px or px <= 0:
            continue
        iv = implied_vol(px, spot, float(k), t, call)
        if iv is None:
            continue
        d = abs(bs_delta(spot, float(k), t, iv, call))
        if not 0.05 <= d <= 0.95:
            continue
        if best is None or abs(d - target) < abs(best[2] - target):
            best = (k, px, d)
    return best


def simulate(opt: dict, cfg: dict, days: list[str], adj: dict[str, list[float]], raw: dict[str, list[float]],
             chains: Chains, reports: dict, start: int, end: int, macro_closes: dict | None = None,
             stock: list[float] | None = None, splits: dict[str, list[str]] | None = None) -> dict:
    """One parameter set over sessions days[start:end]: daily option P&L in dollars on a fixed $100k, the trades,
    and the combined daily returns with the live stock parameters."""
    regime, p = cfg["regime_symbol"], cfg["stocks"]
    splits = split_days() if splits is None else splits
    lo_dte, hi_dte = opt["dte"]
    budget = opt["allocation"] * EQUITY / opt["max_positions"]
    open_pos: dict[str, dict] = {}   # und -> position
    trades, pnl = [], []
    skips: dict[str, int] = {}       # why a candidate produced no entry, summed over the replay
    for t in range(start, end - 1):
        day = days[t]
        day_pnl = 0.0   # the day's change in the option book: marks moving, exits (with their slippage), entry slippage
        # mark and exit
        for und, pos in list(open_pos.items()):
            bars, prev = pos["bars"], pos["mark"]
            spot_raw = raw[und][t]
            if day >= pos["expiry"]:
                mark = max(spot_raw - pos["strike"], 0.0) if pos["call"] else max(pos["strike"] - spot_raw, 0.0)
                reason = "expiry"
            else:
                mark = bars.get(day, pos["mark"])
                pl = mark / pos["entry"] - 1
                dte = (date.fromisoformat(pos["expiry"]) - date.fromisoformat(day)).days
                safe = last_safe_expiry(reports.get(und, []), day)
                nxt = next((r for r in reports.get(und, []) if r[0] > day), None)
                reason = None
                if pl >= opt["take_profit"]:
                    reason = "take_profit"
                elif pl <= opt["stop_loss"]:
                    reason = "stop_loss"
                elif dte <= opt["exit_dte"]:
                    reason = "exit_dte"
                elif safe and pos["expiry"] > safe and nxt and (date.fromisoformat(nxt[0]) - date.fromisoformat(day)).days <= 1:
                    reason = "earnings"
            pos["mark"] = mark
            if day in bars:
                pos["seen"] = t
            if reason:
                out_px = mark if reason == "expiry" else mark * (1 - SLIP)   # settlement costs nothing; a sale pays the spread
                day_pnl += (out_px - prev) * 100 * pos["qty"]
                trades.append({"und": und, "call": pos["call"], "in": pos["day"], "out": day, "expiry": pos["expiry"],
                               "strike": pos["strike"], "qty": pos["qty"], "entry": pos["entry"], "exit": round(mark, 4),
                               "reason": reason, "delta": pos["delta"], "stale": 0 if reason == "expiry" else t - pos["seen"], "per_dollar": round(out_px / (pos["entry"] * (1 + SLIP)) - 1, 4),
                               "pnl": round((out_px - pos["entry"] * (1 + SLIP)) * 100 * pos["qty"], 2)})
                del open_pos[und]
            else:
                day_pnl += (mark - prev) * 100 * pos["qty"]
        # entries at the close
        slots = opt["max_positions"] - len(open_pos)
        if slots > 0 and day >= OPTIONS_START:
            hist = {s: xs[: t + 1] for s, xs in adj.items()}
            if momentum.is_bullish(hist[regime]):
                cands = [(s, True) for s in momentum.rank(hist, p)]
            else:
                cands = [(regime, False)]
            today = date.fromisoformat(day)
            for und, call in cands:
                if slots <= 0:
                    break
                if und in open_pos:
                    continue
                latest = today + timedelta(days=hi_dte)
                safe = last_safe_expiry(reports.get(und, []), day)
                if safe and date.fromisoformat(safe) < latest:
                    latest = date.fromisoformat(safe)
                    if latest < today + timedelta(days=lo_dte):
                        skips["earnings_guard"] = skips.get("earnings_guard", 0) + 1
                        continue
                exps = [e for e in friday_expiries(days, today + timedelta(days=lo_dte), latest)
                        if not crosses_split(splits, und, day, e)][:4]
                if not exps:
                    skips["no_expiry"] = skips.get("no_expiry", 0) + 1
                    continue
                spot = raw[und][t]
                pick, exp, chain = None, None, None
                for e in exps:   # the first expiry in the window with a strike that traded today
                    chain = chains.chain(und, e, "call" if call else "put", spot)
                    pick = pick_strike(chain, day, spot, e, call, opt["target_delta"], band_of(und))
                    if pick:
                        exp = e
                        break
                if not pick:
                    skips["no_traded_strike"] = skips.get("no_traded_strike", 0) + 1
                    continue
                k, px, d = pick
                qty = math.floor(budget / (px * 100))
                if qty < 1:
                    skips["over_budget"] = skips.get("over_budget", 0) + 1
                    continue
                open_pos[und] = {"day": day, "expiry": exp, "strike": float(k), "call": call, "qty": qty, "entry": px,
                                 "mark": px, "bars": chain[k]["bars"], "delta": round(d, 2), "seen": t}
                day_pnl -= px * SLIP * 100 * qty
                slots -= 1
        pnl.append(day_pnl)
    stock = stock if stock is not None else stock_returns(adj, p, cfg, start, end, macro_closes)
    # stock[i] runs from the close of day start + i to the next close; pnl[i] is the option book's change up to the
    # close of day start + i. What belongs to stock[i] is pnl[i + 1]. (Until 12-26 stock[i] was added to pnl[i], a day
    # apart: the two move together, so the sum looked calmer than it is.)
    combined = [s + o / EQUITY for s, o in zip(stock, pnl[1:])]
    still = [{"und": u, "call": x["call"], "in": x["day"], "expiry": x["expiry"], "strike": x["strike"], "qty": x["qty"],
              "entry": x["entry"], "mark": round(x["mark"], 4), "per_dollar": round(x["mark"] / x["entry"] - 1, 4)} for u, x in open_pos.items()]
    return {"pnl": pnl, "trades": trades, "stock_rets": stock[:len(combined)], "combined": combined, "skips": skips, "open": still}


def score(res: dict, split: int) -> dict:
    """Train / validation Sharpe of the combined returns (the first `split` days train), like evolve.evaluate."""
    tr, va = res["combined"][:split], res["combined"][split:]
    st_tr, st_va = res["stock_rets"][:split], res["stock_rets"][split:]
    n_val = sum(1 for x in res["trades"] if x["out"] >= res.get("val_from", ""))
    return {"train": sharpe(tr), "val": sharpe(va), "score": min(sharpe(tr), sharpe(va)),
            "stock_only_train": sharpe(st_tr), "stock_only_val": sharpe(st_va),
            "opt_pnl": round(sum(res["pnl"]), 2), "opt_pnl_val": round(sum(res["pnl"][split:]), 2),
            "trades": len(res["trades"]), "val_trades": n_val, "stale": sum(x.get("stale", 0) >= STALE for x in res["trades"]),
            "win": round(sum(x["pnl"] > 0 for x in res["trades"]) / len(res["trades"]), 3) if res["trades"] else None}


def decide(cur: dict, best: dict, qualified: bool, newest: str, days: list[str], failed: int = 0, chains: int = 1) -> tuple[bool, bool]:
    """(adopt, prices usable): the gate on the scores, and only when the option prices reach the end of the sample and
    at most one chain in fifty could not be fetched."""
    fresh = newest >= days[-1 - FRESH] and failed * 50 <= chains
    return fresh and qualified and best["score"] >= cur["score"] + MIN_IMPROVEMENT, fresh


def paused(cur: dict, since: str | None) -> dict | None:
    """What the settings held would have done since the main account stopped buying options (daily experiment 23,
    12-26): the replay's trades bought on or after `since` and closed. The line for starting again was written before
    the answer was known: RESTORE_TRADES of them, their sum above zero, and still above zero without the best three."""
    if not since:
        return None
    xs = sorted((x["pnl"] for x in cur.get("trades_list") or [] if x["in"] >= since), reverse=True)
    total, rest = sum(xs), sum(xs[3:])
    return {"since": since, "closed": len(xs), "total": round(total, 2), "without_best3": round(rest, 2),
            "met": len(xs) >= RESTORE_TRADES and total > 0 and rest > 0}


def run(client, cfg: dict, pace=None) -> dict:
    syms = list(cfg["universe"])
    adj_bars = client.daily_bars(syms, HISTORY_START, adjustment="all")
    raw_bars = client.daily_bars(syms, HISTORY_START, adjustment="raw")
    days, adj = backtest.align(adj_bars, cfg["regime_symbol"])
    _, raw = backtest.align(raw_bars, cfg["regime_symbol"])
    adj = {s: xs for s, xs in adj.items() if s in raw}
    reports = report_calendar()
    splits = split_days()
    chains = Chains(client, pace=pace)
    n = len(days)
    first = next(i for i, d in enumerate(days) if d >= OPTIONS_START)
    start = max(first, 210)
    split = start + int((n - start) * TRAIN_FRACTION)
    val_from = days[split]
    live = {**cfg["options"], "dte": (cfg["options"]["min_dte"], cfg["options"]["max_dte"])}
    results = []
    stock = stock_returns(adj, cfg["stocks"], cfg, start, n)   # the same for every combo: the stock side is fixed
    combos = [dict(zip(GRID, c), max_positions=cfg["options"]["max_positions"]) for c in itertools.product(*GRID.values())]
    for i, opt in enumerate([live] + combos):
        res = simulate(opt, cfg, days, adj, raw, chains, reports, start, n, stock=stock, splits=splits)
        res["val_from"] = val_from
        sc = score(res, split - start)
        results.append({"params": {k: opt[k] for k in GRID}, "live": i == 0, **sc, "skips": res["skips"],
                        "open_at_end": len(res["open"]), "trades_list": res["trades"] if i == 0 else None})
        if i == 0:
            results[0]["pnl"] = [round(x, 2) for x in res["pnl"]]
            results[0]["open_list"] = res["open"]
            results[0]["pnl_days"] = days[start:n - 1]
    chains.save()
    cur = results[0]
    qual = [r for r in results[1:] if r["val_trades"] >= MIN_VAL_TRADES]   # a set has to have traded enough to be judged
    best = max(qual or results[1:], key=lambda r: r["score"])
    newest = chains.newest()
    adopt, fresh = decide(cur, best, bool(qual), newest, days, chains.failed, len(chains.data))
    return {"generated": date.today().isoformat(), "days": [days[start], days[n - 1]], "val_from": val_from,
            "sessions": n - start, "current": cur, "best": best, "would_adopt": adopt, "paused": paused(cur, cfg["options"].get("paused_since")),
            "best_any": max(results[1:], key=lambda r: r["score"]),
            "top": sorted(results[1:], key=lambda r: -r["score"])[:15],
            "results": [{k: v for k, v in r.items() if k not in ("trades_list", "pnl")} for r in results],
            "chains_cached": len(chains.data), "chains_failed": chains.failed, "prices_to": newest, "prices_fresh": fresh}


def paused_line(p: dict) -> str:
    return (f"**主账户从 {p['since']} 起不开新的期权仓（每日实验 23），这一页只当演算。** 停单以来照现在的参数重放：已平掉 {p['closed']} 笔，"
            f"合计 {p['total']:+,.0f} 美元，去掉最好 3 笔 {p['without_best3']:+,.0f}。恢复线：满 {RESTORE_TRADES} 笔、两个数都为正——"
            + ("**够了，提出恢复。**" if p["met"] else "还不够。"))


def markdown(rep: dict) -> str:
    from hero.evolve import AUTO_ADOPT_OPTIONS
    cur, best = rep["current"], rep["best"]
    f = lambda r: (f"delta {r['params']['target_delta']}、{r['params']['dte'][0]}–{r['params']['dte'][1]} 天、止盈 {r['params']['take_profit']:+.0%}、"
                   f"止损 {r['params']['stop_loss']:+.0%}、剩 {r['params']['exit_dte']} 天平、仓位 {r['params']['allocation']:.0%}")
    md = [f"# 主账户期权参数搜索 {rep['generated']}", "",
          f"把主账户的期权规则放回 {rep['days'][0]} 到 {rep['days'][1]}（{rep['sessions']} 个交易日）的真实期权日线上重放（Alpaca 期权历史从 2024 年初开始），"
          f"正股参数固定为现在的配置，搜 {len(rep['results']) - 1} 组期权参数（delta、到期天数、止盈、止损、提前平仓天数、仓位）。"
          f"打分和每周进化一样：训练期（前 70%）和验证期（{rep['val_from']} 起）各算一次正股 + 期权合计的日收益夏普比，取较差的那个；"
          f"要比现在的参数高 {MIN_IMPROVEMENT} 以上、验证期至少 {MIN_VAL_TRADES} 笔才算可换。",
          "简化（都会让回测比实盘乐观或悲观，看方向）：按当天收盘成交而不是 09:40 的中间价；delta 用收盘价反推的 Black-Scholes（历史没有 greeks）；"
          f"每边付权利金的 {SLIP:.0%}；当天没成交的行权价不选、持仓按最近一次收盘记；仓位按固定 $100k 算；到期跨过标的拆股日的不买"
          "（12-26 起照券商的拆股记录；之前只认 NVDA、AVGO，漏了 2025-12-05 五只行业 ETF 的一拆二）。"
          "只研究，不改配置。", "",
          *([f"期权价格最新到 {rep['prices_to']}" + ("。" if rep["prices_fresh"] else "——**价格太旧或没取全，这一次什么都不换**。")
             + (f"有 {rep['chains_failed']} 条期权链没取到，下次再取。" if rep["chains_failed"] else ""), ""] if "prices_to" in rep else []),
          *([paused_line(rep["paused"]), ""] if rep.get("paused") else []),
          "## 现在的参数 vs 最好的一组", "",
          "| | 参数 | 分数 | 训练夏普 | 验证夏普 | 只有正股：训练 / 验证 | 期权盈亏 $ | 验证期期权盈亏 $ | 笔数（验证期） | 胜率 |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for name, r in (("现在", cur), ("最好", best)):
        md.append(f"| {name} | {f(r)} | {r['score']:.2f} | {r['train']:.2f} | {r['val']:.2f} | {r['stock_only_train']:.2f} / {r['stock_only_val']:.2f} | "
                  f"{r['opt_pnl']:+,.0f} | {r['opt_pnl_val']:+,.0f} | {r['trades']}（{r['val_trades']}） | {r['win']:.0%} |" if r['win'] is not None else
                  f"| {name} | {f(r)} | {r['score']:.2f} | {r['train']:.2f} | {r['val']:.2f} | {r['stock_only_train']:.2f} / {r['stock_only_val']:.2f} | "
                  f"{r['opt_pnl']:+,.0f} | {r['opt_pnl_val']:+,.0f} | {r['trades']}（{r['val_trades']}） | — |")
    md += ["", f"**结论：{'最好的一组够格换' if rep['would_adopt'] else '没有一组够格换'}**（验证期 ≥{MIN_VAL_TRADES} 笔的里面最好 {best['score']:.2f} 对现在 {cur['score']:.2f}，"
           f"差 {best['score'] - cur['score']:+.2f}；验证期 {best['val_trades']} 笔"
           + (f"；不限笔数的最高分是 {rep['best_any']['score']:.2f}（{f(rep['best_any'])}，验证期 {rep['best_any']['val_trades']} 笔）" if rep.get("best_any") and rep["best_any"] is not best else "")
           + f"）。这是 {len(rep['results']) - 1} 组里挑出来的，有选择偏差；验证期只有 {rep['val_from'][:7]} 起的一段行情。"
           + (f"卖出那天合约已经 {STALE} 天以上没成交、价格是旧的：现在 {cur['stale']} 笔，最好 {best['stale']} 笔。" if "stale" in cur and "stale" in best else "")
           + ("" if AUTO_ADOPT_OPTIONS else "**12-27 起够格也只报、不自动换（每日实验 23）。**"), "", "## 前 15 组", "",
           "| 参数 | 分数 | 训练 | 验证 | 期权盈亏 $ | 笔数 | 胜率 |", "|---|---|---|---|---|---|---|"]
    for r in rep["top"]:
        md.append(f"| {f(r)} | {r['score']:.2f} | {r['train']:.2f} | {r['val']:.2f} | {r['opt_pnl']:+,.0f} | {r['trades']} | {r['win']:.0%} |" if r['win'] is not None
                  else f"| {f(r)} | {r['score']:.2f} | {r['train']:.2f} | {r['val']:.2f} | {r['opt_pnl']:+,.0f} | {r['trades']} | — |")
    # which knobs matter: average score by each value
    md += ["", "## 每个旋钮单独看（其他旋钮取平均）", "", "| 旋钮 | 取值 | 平均分数 | 平均期权盈亏 $ |", "|---|---|---|---|"]
    rs = rep["results"][1:]
    for k in GRID:
        for v in GRID[k]:
            xs = [r for r in rs if r["params"][k] == v or (isinstance(v, tuple) and tuple(r["params"][k]) == v)]
            if xs:
                md.append(f"| {k} | {v} | {statistics.mean(r['score'] for r in xs):.2f} | {statistics.mean(r['opt_pnl'] for r in xs):+,.0f} |")
    tl = cur.get("trades_list") or []
    pd, pl = cur.get("pnl_days") or [], cur.get("pnl") or []
    if pd:
        last = [(d, x) for d, x in zip(pd, pl)][-22:]
        md += ["", "## 对照实盘（现在的参数，最近 22 个交易日）", "",
               f"重放里这段期权盈亏合计 {sum(x for _, x in last):+,.0f}，{sum(1 for _, x in last if abs(x) > 0.5)} 天有仓位变动；"
               f"重放结束时还拿着 {cur.get('open_at_end', 0)} 个仓位。实盘的数看 journal/trades.jsonl 里期权的平仓记录，两边对不上就说明重放哪里和引擎不一样（优先怀疑：到期选择、成交价、停损用的收盘价）。",
               "", "没买成的原因（现在的参数，整段合计）：" + "、".join(f"{k} {v}" for k, v in sorted((cur.get("skips") or {}).items(), key=lambda kv: -kv[1])) + "。"]
        if cur.get("open_list"):
            md += ["", "| 还拿着 | 买入 | 到期 | 行权价 | 张 | 买价 | 现价 | 每 $1 |", "|---|---|---|---|---|---|---|---|"]
            for x in cur["open_list"]:
                md.append(f"| {x['und']} {'看涨' if x['call'] else '看跌'} | {x['in']} | {x['expiry']} | {x['strike']:g} | {x['qty']} | {x['entry']:.2f} | {x['mark']:.2f} | {x['per_dollar']:+.0%} |")
    if tl:
        end = max(x["out"] for x in tl)
        rob = {"现在的参数：每笔每 $1": robust.summary([(x["out"], x["per_dollar"]) for x in tl], end)}
        md += ["", robust.table(rob, "稳健性检查（现在的参数，每笔按买入成本算）"), "",
               "## 现在的参数：每一笔", "", "| 买入 | 卖出 | 标的 | 方向 | 到期 | 行权价 | 张 | 买价 | 卖价 | 原因 | 每 $1 | 盈亏 $ |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for x in tl:
            md.append(f"| {x['in']} | {x['out']} | {x['und']} | {'看涨' if x['call'] else '看跌'} | {x['expiry']} | {x['strike']:g} | {x['qty']} | {x['entry']:.2f} | "
                      f"{x['exit']:.2f} | {x['reason']} | {x['per_dollar']:+.0%} | {x['pnl']:+,.0f} |")
    return "\n".join(md) + "\n"


def main() -> int:
    from hero.alpaca import Alpaca
    from hero.research_event_turn import Pace
    from hero.research_ideas import save
    cfg = json.loads((ROOT / "config" / "strategy.json").read_text())
    client = Alpaca()
    rep = run(client, cfg, pace=Pace(client))
    save("evolve-options", rep, markdown(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
