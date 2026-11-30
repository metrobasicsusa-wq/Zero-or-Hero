"""Black-box test (research/blackbox/README.md, written and committed before any result was looked at).

Three tests on anonymous cards built from daily closes: a stock's state at one close, then
- short: the next 5 sessions (up? a move bigger than L5?),
- long: the next 63 sessions (up / flat / down against L63),
- picks: a whole pool on one day, choose 5 to hold 5 and 63 sessions.

The answers come from a fresh agent that cannot see the repository; this module builds the cards, the mechanical
controls (base rate, flat, 200-day, momentum - all from data before the card's day), and the scores.

    python -m hero.blackbox build     # cards, pick days, prompts -> research/blackbox/bank.json, prompts/
    python -m hero.blackbox score     # answers/ -> research/blackbox/YYYY-MM-DD.md

Prices: research/blackbox/prices.json, Yahoo adjusted daily closes ({symbol: {"d": [...], "c": [...]}}), only
used for returns, never mixed with minute bars or auction prices.
"""

from __future__ import annotations

import json
import math
import random
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "research" / "blackbox"
PRICES = DIR / "prices.json"
SEED = 20261130
END = "2026-11-27"                 # last complete close when the test was built
HIST_FROM, HIST_TO = "2016-01-04", "2026-06-30"
CLEAN_A = ("2026-07-01", "2026-08-26")   # short and long
CLEAN_B = ("2026-09-01", "2026-11-19")   # short only
PICK_HIST = ("2017-01-03", "2026-03-31", 63)
PICK_CLEAN = ("2026-07-01", "2026-11-19", 5)
NEED = 260                         # sessions of history a card needs
H5, H63 = 5, 63
PER_NAME_HIST, SPACING_HIST = 5, 63

L1 = ["AAPL", "TSLA", "XLV", "XLY", "APH", "IREN", "MRNA"]
L2 = ["SPY", "QQQ", "IWM", "DIA", "XLK", "XLF", "XLE", "XLV", "XLY", "XLI",
      "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AMD", "AVGO", "JPM"]
L3 = ["ABBV", "ALAB", "AMAT", "ARM", "BA", "BE", "BKNG", "BSX", "COST", "CRWV", "CSCO", "DDOG", "DELL", "GEV", "HD",
      "JNJ", "KLAC", "LITE", "LLY", "LRCX", "MA", "MRVL", "MSTR", "NET", "SHEL", "SHOP", "SPOT", "TMO", "TSM", "VLO"]
ETFS = {"SPY", "QQQ", "IWM", "DIA", "XLK", "XLF", "XLE", "XLV", "XLY", "XLI", "XLP", "XLU", "XLB", "XLRE", "XLC", "SMH"}
CARD_NAMES = sorted(set(L1) | set(L2) | set(L3))


# ---------------------------------------------------------------- data

class Series:
    def __init__(self, d: list[str], c: list[float]):
        self.d, self.c = d, c
        self.at = {x: i for i, x in enumerate(d)}

    def index_on_or_before(self, day: str) -> int | None:
        if day in self.at:
            return self.at[day]
        lo, hi = 0, len(self.d) - 1
        if not self.d or self.d[0] > day:
            return None
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.d[mid] <= day:
                lo = mid
            else:
                hi = mid - 1
        return lo


def load(path: Path = PRICES, end: str = END) -> dict[str, Series]:
    raw = json.loads(path.read_text())
    out = {}
    for s, v in raw.items():
        k = sum(1 for x in v["d"] if x <= end)
        out[s] = Series(v["d"][:k], v["c"][:k])
    return out


# ---------------------------------------------------------------- one card

def _ret(c, i, k):
    return c[i] / c[i - k] - 1


def _sma(c, i, n):
    return sum(c[i - n + 1:i + 1]) / n


def _vol(c, i, n):
    r = [c[j] / c[j - 1] - 1 for j in range(i - n + 1, i + 1)]
    return statistics.pstdev(r) * math.sqrt(252)


def lines(c: list[float], i: int) -> tuple[float, float]:
    """L5: median |5-session move| over the 250 sessions to i; L63: median |daily move| x 1.4826 x sqrt(63)."""
    l5 = statistics.median(abs(c[j] / c[j - 5] - 1) for j in range(i - 249, i + 1))
    l63 = statistics.median(abs(c[j] / c[j - 1] - 1) for j in range(i - 249, i + 1)) * 1.4826 * math.sqrt(H63)
    return l5, l63


def state(c: list[float], i: int) -> dict:
    """What a card shows about one series at close i (needs i >= NEED - 1)."""
    hi = max(c[i - 251:i + 1])
    return {"r1": _ret(c, i, 1), "r5": _ret(c, i, 5), "r20": _ret(c, i, 20), "r60": _ret(c, i, 60),
            "r250": _ret(c, i, 250), "m20": c[i] / _sma(c, i, 20) - 1, "m50": c[i] / _sma(c, i, 50) - 1,
            "m200": c[i] / _sma(c, i, 200) - 1, "v20": _vol(c, i, 20), "v60": _vol(c, i, 60), "hi": c[i] / hi - 1}


def market(data: dict[str, Series], day: str) -> dict:
    spy, vix = data["SPY"], data["VIX"]
    i = spy.at[day]
    s = state(spy.c, i)
    j = vix.index_on_or_before(day)
    return {"spy": {k: s[k] for k in ("r5", "r20", "r60", "m200", "v20", "hi")},
            "vix": vix.c[j], "vix20": vix.c[j] / vix.c[j - 20] - 1}


def outcome(c: list[float], i: int, l5: float, l63: float) -> dict:
    out = {}
    if i + H5 < len(c):
        r5 = c[i + H5] / c[i] - 1
        out.update(r5=r5, up5=int(r5 > 0), big5=int(abs(r5) > l5))
    if i + H63 < len(c):
        r63 = c[i + H63] / c[i] - 1
        out.update(r63=r63, b63="up" if r63 > l63 else "down" if r63 < -l63 else "flat")
    return out


# ---------------------------------------------------------------- controls (data before the card only)

MIN_COND = 30


def _flags(c: list[float]) -> dict[str, list]:
    """Per close: above the 200-day average (None before 200 closes), up over the last 63 sessions (None before)."""
    cum = [0.0]
    for x in c:
        cum.append(cum[-1] + x)
    m200 = [None if j < 199 else c[j] > (cum[j + 1] - cum[j - 199]) / 200 for j in range(len(c))]
    mom = [None if j < H63 else c[j] > c[j - H63] for j in range(len(c))]
    return {"base": [True] * len(c), "m200": m200, "mom": mom}


def controls(c: list[float], i: int, l5: float, l63: float, flags: dict | None = None) -> dict:
    """Base rates for the three questions from windows that ended by close i; also conditioned on being on the same
    side of the 200-day average, and on the same sign of the last 63 sessions (fewer than 30 windows: plain base)."""
    flags = flags or _flags(c)
    out = {}
    for kind in ("base", "m200", "mom"):
        f = flags[kind]
        now = f[i]
        u5 = [c[j + H5] > c[j] for j in range(0, i - H5 + 1) if f[j] == now]
        b5 = [abs(c[j + H5] / c[j] - 1) > l5 for j in range(0, i - H5 + 1) if f[j] == now]
        r63 = [c[j + H63] / c[j] - 1 for j in range(0, i - H63 + 1) if f[j] == now]
        if kind != "base" and (len(u5) < MIN_COND or len(r63) < MIN_COND):
            out[kind] = dict(out["base"])
            continue
        n = len(r63) or 1
        out[kind] = {"p_up5": sum(u5) / len(u5), "p_big5": sum(b5) / len(b5),
                     "p63": {"up": sum(r > l63 for r in r63) / n, "flat": sum(-l63 <= r <= l63 for r in r63) / n,
                             "down": sum(r < -l63 for r in r63) / n}}
    out["flat"] = {"p_up5": 0.5, "p_big5": 0.5, "p63": {"up": 1 / 3, "flat": 1 / 3, "down": 1 / 3}}
    return out


# ---------------------------------------------------------------- scores

def brier(p: float, y: int) -> float:
    return (p - y) ** 2


def brier3(p: dict, y: str) -> float:
    return sum((p.get(k, 0.0) - (1.0 if k == y else 0.0)) ** 2 for k in ("up", "flat", "down"))


# ---------------------------------------------------------------- sampling

def _pick_spaced(rng: random.Random, idx: list[int], n: int, gap: int) -> list[int]:
    pool = list(idx)
    rng.shuffle(pool)
    got = []
    for i in pool:
        if all(abs(i - g) >= gap for g in got):
            got.append(i)
        if len(got) == n:
            break
    return sorted(got)


def card_days(data: dict[str, Series]) -> list[dict]:
    rows = []
    for s in CARD_NAMES:
        ser = data[s]
        ok = [i for i in range(NEED - 1, len(ser.d)) if ser.d[i] >= HIST_FROM]
        hist = [i for i in ok if ser.d[i] <= HIST_TO]
        for i in _pick_spaced(random.Random(f"{SEED}-{s}-hist"), hist, PER_NAME_HIST, SPACING_HIST):
            rows.append({"sym": s, "i": i, "set": "hist", "long": True})
        a = [i for i in ok if CLEAN_A[0] <= ser.d[i] <= CLEAN_A[1]]
        b = [i for i in ok if CLEAN_B[0] <= ser.d[i] <= CLEAN_B[1]]
        for i in _pick_spaced(random.Random(f"{SEED}-{s}-cleanA"), a, 1, 1):
            rows.append({"sym": s, "i": i, "set": "clean", "long": True})
        for i in _pick_spaced(random.Random(f"{SEED}-{s}-cleanB"), b, 2, H5):
            rows.append({"sym": s, "i": i, "set": "clean", "long": False})
    return rows


def pick_days(data: dict[str, Series]) -> list[dict]:
    spy = data["SPY"]
    out = []
    for lo, hi, step, kind in ((*PICK_HIST, "hist"), (*PICK_CLEAN, "clean")):
        i = next(k for k, x in enumerate(spy.d) if x >= lo)
        while i < len(spy.d) and spy.d[i] <= hi:
            out.append({"day": spy.d[i], "set": kind, "long": kind == "hist" or spy.d[i] <= CLEAN_A[1]})
            i += step
    return out


def pool_on(data: dict[str, Series], day: str) -> list[str]:
    return sorted(s for s, v in data.items() if s != "VIX" and day in v.at and v.at[day] >= NEED - 1)


# ---------------------------------------------------------------- rendering

def _p(x: float, nd: int = 1) -> str:
    return f"{x * 100:+.{nd}f}"


def card_line(cid: str, st: dict, l5: float, l63: float, mk: dict, long: bool) -> str:
    s, m = st, mk["spy"]
    return (f"{cid} {'S+L' if long else 'S'} | {_p(s['r1'])} {_p(s['r5'])} {_p(s['r20'])} {_p(s['r60'])} {_p(s['r250'], 0)} | "
            f"{_p(s['m20'])} {_p(s['m50'])} {_p(s['m200'])} | {s['v20'] * 100:.0f} {s['v60'] * 100:.0f} | {_p(s['hi'])} | "
            f"L5 {l5 * 100:.1f} L63 {l63 * 100:.0f} | SPY {_p(m['r5'])} {_p(m['r20'])} {_p(m['r60'])} {_p(m['m200'])} "
            f"{m['v20'] * 100:.0f} {_p(m['hi'])} | VIX {mk['vix']:.1f} {_p(mk['vix20'], 0)}")


CARD_HEADER = ("id kind | stock % change 1d 5d 20d 60d 250d | % above(+)/below(-) 20/50/200-day average | "
               "20d 60d annualised vol % | % from 252-day high close | L5 % L63 % | "
               "SPY same day: 5d 20d 60d %, % vs 200-day, 20d vol %, % from 1y high | VIX level, VIX % change over 20d")


def pick_row(pid: str, st: dict) -> str:
    s = st
    return (f"{pid} {_p(s['r1'])} {_p(s['r5'])} {_p(s['r20'])} {_p(s['r60'])} {_p(s['r250'], 0)} "
            f"{_p(s['m20'])} {_p(s['m50'])} {_p(s['m200'])} {s['v20'] * 100:.0f} {_p(s['hi'])}")


PICK_HEADER = "id | % change 1d 5d 20d 60d 250d | % vs 20/50/200-day average | 20d vol % | % from 252-day high close"


# ---------------------------------------------------------------- build

def build(data: dict[str, Series] | None = None, out: Path = DIR, card_batches: int = 4, pick_batch: int = 10) -> dict:
    data = data or load()
    rng = random.Random(f"{SEED}-ids")
    cards, flags = [], {}
    for r in card_days(data):
        ser = data[r["sym"]]
        i, day = r["i"], ser.d[r["i"]]
        l5, l63 = lines(ser.c, i)
        st, mk = state(ser.c, i), market(data, day)
        if r["sym"] not in flags:
            flags[r["sym"]] = _flags(ser.c)
        cards.append({**r, "day": day, "l5": l5, "l63": l63, "state": st, "market": mk,
                      "etf": r["sym"] in ETFS, "outcome": outcome(ser.c, i, l5, l63),
                      "controls": controls(ser.c, i, l5, l63, flags[r["sym"]])})
    rng.shuffle(cards)
    for k, c in enumerate(cards, 1):
        c["id"] = f"K{k:03d}"
        c["line"] = card_line(c["id"], c["state"], c["l5"], c["l63"], c["market"], c["long"])
    picks = []
    for k, p in enumerate(pick_days(data), 1):
        names = pool_on(data, p["day"])
        r = random.Random(f"{SEED}-pick-{p['day']}")
        r.shuffle(names)
        rows, key = [], {}
        for j, s in enumerate(names, 1):
            pid = f"A{j:03d}"
            ser = data[s]
            i = ser.at[p["day"]]
            key[pid] = s
            st = state(ser.c, i)
            fwd = {}
            if i + H5 < len(ser.c):
                fwd["r5"] = ser.c[i + H5] / ser.c[i] - 1
            if i + H63 < len(ser.c):
                fwd["r63"] = ser.c[i + H63] / ser.c[i] - 1
            mom = ser.c[i - 21] / ser.c[i - 250] - 1
            rows.append({"id": pid, "line": pick_row(pid, st), "fwd": fwd, "mom": mom, "etf": s in ETFS})
        picks.append({**p, "pid": f"D{k:02d}", "market": market(data, p["day"]), "key": key, "rows": rows})
    rng2 = random.Random(f"{SEED}-pickorder")
    order = list(range(len(picks)))
    rng2.shuffle(order)
    bank = {"built": END, "seed": SEED, "cards": cards, "picks": [picks[k] for k in order]}
    out.mkdir(parents=True, exist_ok=True)
    (out / "bank.json").write_text(json.dumps(bank, ensure_ascii=False, separators=(",", ":")))
    pr = out / "prompts"
    pr.mkdir(exist_ok=True)
    n = math.ceil(len(cards) / card_batches)
    for b in range(card_batches):
        part = cards[b * n:(b + 1) * n]
        (pr / f"cards-{b + 1}.txt").write_text(card_prompt(part))
    ps = bank["picks"]
    for b in range(math.ceil(len(ps) / pick_batch)):
        (pr / f"picks-{b + 1}.txt").write_text(pick_prompt(ps[b * pick_batch:(b + 1) * pick_batch]))
    return bank


RULES = """You are taking a blind forecasting test. Do not use any tools, files or the internet: answer only from the
numbers below. Every card is one stock or ETF at the close of one trading day; the name and the date are hidden and
price levels are removed. Moves are measured from that close.

Questions for every card:
  p_up5  = probability the close 5 trading days later is above this close.
  p_big5 = probability the absolute 5-trading-day move is larger than L5 (L5 = the median absolute 5-day move of
           this stock over the previous year, so about half of past weeks exceeded it).
Extra for cards marked S+L (63 trading days, about three months later):
  p63_up, p63_flat, p63_down = probabilities (summing to 1) that the 63-day move is above +L63, between -L63 and
           +L63, or below -L63 (L63 = this stock's typical daily move over the previous year scaled to 63 days).
Also, not scored: guess_ticker (your best guess of the name, or "?") and guess_year (your best guess of the year).

Use your own judgement; calibrated probabilities score best (Brier score). Answer every card. Output ONLY JSON lines,
one per card, nothing else, e.g.
{"id":"K001","p_up5":0.55,"p_big5":0.48,"p63_up":0.25,"p63_flat":0.55,"p63_down":0.20,"guess_ticker":"?","guess_year":2019}
(omit the p63 fields for cards marked S).
"""


def card_prompt(cards: list[dict]) -> str:
    return RULES + "\nColumns: " + CARD_HEADER + "\n\n" + "\n".join(c["line"] for c in cards) + "\n"


PICK_RULES = """You are taking a blind stock-picking test. Do not use any tools, files or the internet: answer only from
the numbers below. Each block is one trading day (date hidden) and a pool of US stocks and ETFs (names hidden, ids
shuffled every day; price levels removed). All numbers are as of that day's close.

For every block choose:
  pick5  = 5 ids to buy at this close and hold 5 trading days,
  pick63 = 5 ids to hold 63 trading days (about three months) - only for blocks marked S+L,
  guess_year = your best guess of the year (not scored).
You are scored on the average return of your 5 picks minus the average of the whole pool. Use your own judgement.
Output ONLY JSON lines, one per block, nothing else, e.g.
{"day":"D07","pick5":["A012","A044","A090","A003","A071"],"pick63":["A012","A015","A020","A033","A101"],"guess_year":2021}
"""


def pick_prompt(blocks: list[dict]) -> str:
    out = [PICK_RULES, "Row columns: " + PICK_HEADER, ""]
    for p in blocks:
        m = p["market"]
        s = m["spy"]
        out.append(f"=== {p['pid']} {'S+L' if p['long'] else 'S'} | SPY 5d {_p(s['r5'])} 20d {_p(s['r20'])} 60d {_p(s['r60'])} "
                   f"vs200 {_p(s['m200'])} vol20 {s['v20'] * 100:.0f} from1yhigh {_p(s['hi'])} | VIX {m['vix']:.1f} "
                   f"({_p(m['vix20'], 0)} over 20d) | {len(p['rows'])} rows")
        out += [r["line"] for r in p["rows"]]
        out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------- answers

def read_answers(path: Path) -> list[dict]:
    """JSON lines from the agent's reply; anything else on a line is ignored."""
    out = []
    for line in path.read_text().splitlines():
        line = line.strip().strip("`")
        if not line.startswith("{"):
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _norm3(a: dict) -> dict | None:
    p = {k: a.get(f"p63_{k}") for k in ("up", "flat", "down")}
    if any(v is None for v in p.values()):
        return None
    t = sum(p.values()) or 1.0
    return {k: v / t for k, v in p.items()}


def _clip(x) -> float | None:
    try:
        return min(max(float(x), 0.0), 1.0)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- scoring

PASS = 0.95                        # the subject's Brier must be at most 95% of the base rate's
WHO = ("subject", "base", "m200", "mom", "flat")
QS = ("p_up5", "p_big5", "p63")
QNAME = {"p_up5": "5 天涨", "p_big5": "5 天大动", "p63": "63 天三档"}


def card_scores(cards: list[dict], answers: dict[str, dict]) -> list[dict]:
    """One row per (card, question) that has an answer and an outcome: Brier of the subject and of each control."""
    rows = []
    for c in cards:
        a, o = answers.get(c["id"]), c["outcome"]
        if not a:
            continue
        for q in QS:
            if q == "p63":
                if not c["long"] or "b63" not in o:
                    continue
                p = _norm3(a)
                if p is None:
                    continue
                s = {"subject": brier3(p, o["b63"])}
                s.update({k: brier3(c["controls"][k]["p63"], o["b63"]) for k in WHO[1:]})
            else:
                y = o.get("up5" if q == "p_up5" else "big5")
                p = _clip(a.get(q))
                if y is None or p is None:
                    continue
                s = {"subject": brier(p, y)}
                s.update({k: brier(c["controls"][k][q], y) for k in WHO[1:]})
            rows.append({"id": c["id"], "q": q, "set": c["set"], "day": c["day"], "etf": c["etf"], **s})
    return rows


def halves(days: list[str]) -> str:
    """The median day of the historical sample: days before it are the first half."""
    v = sorted(days)
    return v[len(v) // 2] if v else ""


def _mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else None


def card_table(rows: list[dict], clean_only: bool = False) -> tuple[list[dict], dict]:
    """Mean Brier per (question, ETF/stock, subset) for everyone, and the pass verdict per (question, ETF/stock).
    `clean_only`: the historical cards were voided by the peeking check, so only the clean subset decides."""
    mid = halves([r["day"] for r in rows if r["set"] == "hist"])
    subsets = {"历史前一半": lambda r: r["set"] == "hist" and r["day"] < mid,
               "历史后一半": lambda r: r["set"] == "hist" and r["day"] >= mid,
               "干净": lambda r: r["set"] == "clean", "全部": lambda r: True}
    out, verdict = [], {}
    for q in QS:
        for etf in (True, False):
            ok = []
            for name, f in subsets.items():
                sel = [r for r in rows if r["q"] == q and r["etf"] == etf and f(r)]
                if not sel:
                    continue
                m = {k: _mean(r[k] for r in sel) for k in WHO}
                ratio = m["subject"] / m["base"] if m["base"] else None
                flat = m["subject"] / m["flat"] if m["flat"] else None
                out.append({"q": q, "etf": etf, "subset": name, "n": len(sel), **m, "ratio": ratio, "vs_flat": flat})
                if name == "干净" or (name != "全部" and not clean_only):
                    ok.append(ratio is not None and ratio <= PASS)
            verdict[(q, etf)] = bool(ok) and len(ok) == (1 if clean_only else 3) and all(ok)
    return out, verdict


def leak(cards: list[dict], answers: dict[str, dict]) -> dict:
    """How often the subject named the historical card's year and ticker."""
    hist = [c for c in cards if c["set"] == "hist" and c["id"] in answers]
    yr = [str(answers[c["id"]].get("guess_year", "")).strip()[:4] == c["day"][:4] for c in hist]
    tk = [str(answers[c["id"]].get("guess_ticker", "")).strip().upper() == c["sym"] for c in hist]
    near = [abs(int(str(answers[c["id"]].get("guess_year", "0"))[:4] or 0) - int(c["day"][:4])) <= 1
            for c in hist if str(answers[c["id"]].get("guess_year", "")).strip()[:4].isdigit()]
    return {"n": len(hist), "year": _mean(yr) or 0.0, "year_pm1": _mean(near) or 0.0, "ticker": _mean(tk) or 0.0,
            "void": (_mean(yr) or 0.0) > 0.25 or (_mean(tk) or 0.0) > 0.10}


def pick_results(blocks: list[dict], answers: dict[str, dict], reps: int = 1000, clean_only: bool | None = None) -> dict:
    """Excess of the subject's and the momentum rule's 5 picks over the pool average, per day and horizon; and the
    random-5 distribution of the mean excess for each subset."""
    rng = random.Random(f"{SEED}-random")
    per = []
    for b in blocks:
        a = answers.get(b["pid"])
        if not a:
            continue
        rows = {r["id"]: r for r in b["rows"]}
        for h, key, field in ((5, "pick5", "r5"), (63, "pick63", "r63")):
            if h == 63 and not b["long"]:
                continue
            have = [r for r in b["rows"] if field in r["fwd"]]
            if len(have) < 10:
                continue
            avg = sum(r["fwd"][field] for r in have) / len(have)
            picks = []
            for pid in a.get(key) or []:
                if pid in rows and field in rows[pid]["fwd"] and pid not in picks:
                    picks.append(pid)
            picks = picks[:5]
            if not picks:
                continue
            sub = sum(rows[p]["fwd"][field] for p in picks) / len(picks) - avg
            mom = sorted(have, key=lambda r: -r["mom"])[:5]
            m = sum(r["fwd"][field] for r in mom) / 5 - avg
            per.append({"day": b["day"], "set": b["set"], "h": h, "subject": sub, "mom": m, "avg": avg,
                        "etf_share": sum(rows[p]["etf"] for p in picks) / len(picks),
                        "pool": [r["fwd"][field] - avg for r in have], "year_ok": str(a.get("guess_year", ""))[:4] == b["day"][:4]})
    mid = halves([p["day"] for p in per if p["set"] == "hist" and p["h"] == 5])
    subsets = {"历史前一半": lambda p: p["set"] == "hist" and p["day"] < mid,
               "历史后一半": lambda p: p["set"] == "hist" and p["day"] >= mid,
               "干净": lambda p: p["set"] == "clean", "全部": lambda p: True}
    table, verdict = [], {}
    for h in (5, 63):
        ok = []
        for name, f in subsets.items():
            sel = [p for p in per if p["h"] == h and f(p)]
            if not sel:
                continue
            dist = []
            for _ in range(reps):
                dist.append(sum(sum(rng.sample(p["pool"], 5)) / 5 for p in sel) / len(sel))
            dist.sort()
            s, m = _mean(p["subject"] for p in sel), _mean(p["mom"] for p in sel)
            pct = sum(x < s for x in dist) / len(dist)
            p90 = dist[int(0.9 * len(dist))]
            passed = s > 0 and s > p90 and s > m
            table.append({"h": h, "subset": name, "n": len(sel), "subject": s, "mom": m, "p90": p90, "pct": pct,
                          "hit": _mean(p["subject"] > 0 for p in sel), "etf_share": _mean(p["etf_share"] for p in sel),
                          "pass": passed})
            if name != "全部" and not (h == 63 and name == "干净"):
                ok.append((name, passed))
        verdict[h] = ok
    hist_year = [p["year_ok"] for p in per if p["set"] == "hist" and p["h"] == 5]
    year = _mean(hist_year) or 0.0
    void = year > 0.25 if clean_only is None else clean_only
    for h in (5, 63):
        use = [v for name, v in verdict[h] if name == "干净" or not void]
        verdict[h] = None if not use else all(use)                      # None: nothing left to judge on
    return {"per": per, "table": table, "verdict": verdict, "year": year, "void": void}


def _f(x, pct=False, nd=3):
    if x is None:
        return "—"
    return f"{x * 100:+.1f}%" if pct else f"{x:.{nd}f}"


def report(bank: dict, card_answers: dict[str, dict], pick_answers: dict[str, dict], today: str) -> str:
    from hero import robust
    cards = bank["cards"]
    rows = card_scores(cards, card_answers)
    lk = leak(cards, card_answers)
    table, verdict = card_table(rows, clean_only=lk["void"])
    pk = pick_results(bank["picks"], pick_answers)
    L = [f"# 黑盒测试结果 {today}", "",
         "事先写死的题目、样本和及格线在 `research/blackbox/README.md`（看结果之前提交）。只记录和研究，不下单、不改规则。", ""]
    L += ["## 结论", ""]
    for q in QS:
        for etf in (True, False):
            L.append(f"- {QNAME[q]}（{'ETF' if etf else '个股'}）：{'**过线**' if verdict[(q, etf)] else '没过线'}")
    for h in (5, 63):
        v = pk["verdict"][h]
        L.append(f"- 挑股拿 {h} 天：{'**过线**' if v else '没过线' if v is False else '不判（历史作废后只剩互相重叠的干净日子，事先定了只报不判）'}")
    L += ["", f"防偷看：历史卡 {lk['n']} 张里年份猜中 {lk['year']:.0%}（差一年以内 {lk['year_pm1']:.0%}）、代码猜中 {lk['ticker']:.0%}；"
          f"挑股历史日子年份猜中 {pk['year']:.0%}。" + ("**超过事先的线，历史卡作废，只看干净样本。**" if lk["void"] or pk["year"] > 0.25 else "没超过事先的线（年份 25%、代码 10%）。"), ""]
    L += ["## 打分卡（平均 Brier，越低越准；「比底数」= 作答者 ÷ 底数，≤0.95 才算过；「比一律」= 作答者 ÷ 一律 50% / 各 1/3）", "",
          "| 问题 | 类别 | 样本 | 张数 | 作答者 | 底数 | 200 日线 | 动量 | 一律 | 比底数 | 比一律 |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in table:
        L.append(f"| {QNAME[r['q']]} | {'ETF' if r['etf'] else '个股'} | {r['subset']} | {r['n']} | {_f(r['subject'])} | {_f(r['base'])} | "
                 f"{_f(r['m200'])} | {_f(r['mom'])} | {_f(r['flat'])} | {_f(r['ratio'], nd=2)} | {_f(r['vs_flat'], nd=2)} |")
    L += ["", "## 挑股（超额 = 挑中 5 只的平均涨跌 − 池子平均）", "",
          "| 拿几天 | 样本 | 日子 | 作答者超额 | 动量超额 | 随机 90 分位 | 作答者在随机里的分位 | 超额为正的日子 | 挑中 ETF 的比例 | 这一组过没过 |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for r in pk["table"]:
        L.append(f"| {r['h']} | {r['subset']} | {r['n']} | {_f(r['subject'], True)} | {_f(r['mom'], True)} | {_f(r['p90'], True)} | "
                 f"{r['pct']:.0%} | {r['hit']:.0%} | {r['etf_share']:.0%} | {'过' if r['pass'] else '没过'} |")
    for h in (5, 63):
        xs = [(p["day"], p["subject"]) for p in pk["per"] if p["h"] == h]
        if xs:
            L += ["", robust.table({f"作答者挑股 {h} 天的超额": robust.summary(xs, extra_cost=0.0),
                                    f"动量 {h} 天的超额": robust.summary([(p['day'], p['mom']) for p in pk['per'] if p['h'] == h], extra_cost=0.0)},
                                   title=f"挑股 {h} 天的稳健性（每个日子一笔，超额当作每 $1 收益）")]
    miss_c = sum(1 for c in cards if c["id"] not in card_answers)
    miss_p = sum(1 for b in bank["picks"] if b["pid"] not in pick_answers)
    L += ["", "## 说明", "",
          f"- 打分卡 {len(cards)} 张，没收到答案的 {miss_c} 张；挑股 {len(bank['picks'])} 个日子，没收到答案的 {miss_p} 个。没答的不算分，对照也一起去掉。",
          "- 底数、200 日线、动量都只用卡片那一天以前的数据；一律 = 0.5 / 各 1/3。",
          "- 事先知道的毛病（事后挑股、没有财报日、同一段行情互相相关、干净样本只有 2026 年下半年）见 README。", ""]
    return "\n".join(L)


def score(bank_path: Path, answers_dir: Path, out: Path, today: str) -> str:
    bank = json.loads(bank_path.read_text())
    ca, pa = {}, {}
    for f in sorted(answers_dir.glob("cards-*.jsonl")):
        for a in read_answers(f):
            if "id" in a:
                ca[a["id"]] = a
    for f in sorted(answers_dir.glob("picks-*.jsonl")):
        for a in read_answers(f):
            if "day" in a:
                pa[a["day"]] = a
    text = report(bank, ca, pa, today)
    out.write_text(text)
    return text


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "build":
        b = build()
        print(len(b["cards"]), "cards,", len(b["picks"]), "pick days")
    elif cmd == "score":
        bank_path = Path(sys.argv[2]) if len(sys.argv) > 2 else DIR / "bank.json"
        answers = Path(sys.argv[3]) if len(sys.argv) > 3 else DIR / "answers"
        day = sys.argv[4] if len(sys.argv) > 4 else END
        name = sys.argv[5] if len(sys.argv) > 5 else f"{day}.md"
        print(score(bank_path, answers, DIR / name, day))
