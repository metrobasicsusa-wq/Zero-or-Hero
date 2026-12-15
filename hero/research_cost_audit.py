"""Daily experiment 10 (12-15): in our backtests, are the cost units mixed up? (notes/experiments.md, 待做 22)

Pre-registered tonight, scope fixed before looking. Six groups are hand-checked (A robust.with_cost / EXTRA_COST;
B the same-day option cost functions; C the nightly-experiment scripts since 12-04; D the two ledger scripts; E the
engine's backtest.COST and the three evolve studies; F goal.COST and PRIORS). Everything else that charges a cost is
only listed (file, line, expression).

At each hand-checked site:
  1. a trade the script really processes, priced OUTSIDE the function under test with plain arithmetic (section
     "independent arithmetic" below imports nothing from the modules under test), compared with what the function
     produces and with the percentage the report states. ratio = actually charged / what the report says is charged.
     Operational definition fixed before computing: both are measured as the drop of the mean result per $1 against
     the zero-cost version of the same trades (E: per $1 of book per day), summed over every trade the site processes
     that can be rebuilt from files on disk. "What the report says" = the stated percent of the premium on the buy
     price and on every sell price (limit takes included), with no one-cent floor. The example trade is shown in $.
  2. once or twice (entry and exit), against the report's wording;
  3. trades still open when the data ends; 4. signal days with no contract / no fill; 5. dirty cached minute prices
     -- counts only.
Reading (mechanical): a site with ratio >= 10 or <= 0.1 (a zero or negative ratio included) -> 「单位错」 and the
report's headline is recomputed with the stated cost; all sites with 0.5 < ratio < 2 -> 「单位没混」; otherwise each
site in between is listed as convention or error.

No network, no new data, no orders. Exploration grade.
Run: python3 -m hero.research_cost_audit             write research/2026-12-15-cost-audit.{md,json}
     python3 -m hero.research_cost_audit --check     recompute and compare with the saved json, write nothing
     python3 -m hero.research_cost_audit --selftest  hand-worked synthetic cases
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "research"
NAME = "2026-12-15-cost-audit"
CACHE = RES / "cache" / "zdte-minutes-spy.json"
TIMES_JSON = RES / "2026-11-17-zdte-times.json"
LINES_JSON = RES / "2026-11-17-zdte-lines.json"
ZCOST_JSON = RES / "2026-10-20-zdte-cost.json"
ODTE_JSON = RES / "2026-10-05-0dte.json"
MINMOVE_JSON = RES / "2026-10-16-zdte-minmove.json"
DIP_JSON = RES / "2026-10-23-dip-week-broad.json"
WEEKLY_JSON = RES / "2026-10-07-weekly-news.json"
NEARFILL_JSON = RES / "2026-12-07-near-fillcost.json"
LEDFILL_JSON = RES / "2026-12-09-ledger-fillcost.json"
LEDSTOP_JSON = RES / "2026-12-08-ledger-stop.json"
JOURNAL = ROOT / "journal-s500" / "trades.jsonl"

FIRST, LAST = 9 * 60 + 30, 15 * 60 + 30
CLOCK = [f"{m // 60:02d}:{m % 60:02d}" for m in range(FIRST, LAST + 1)]
SLOT = {k: i for i, k in enumerate(CLOCK)}
N = len(CLOCK)
WITHIN = 5
STALE_RUN = 30          # step 5: this many consecutive traded minutes with one identical close = "stale"
TOL = 1e-4              # saved results carry four decimals
WRONG, WIDE = 10.0, 2.0


# =====================================================================================================================
# independent arithmetic -- nothing from the modules under test is imported or called in this section
# =====================================================================================================================
def h_buy(px: float, s: float, floor: bool) -> float:
    """Price paid for one option: s of the price on top, at least a cent when floor and s > 0."""
    if s <= 0:
        return px
    return px + (max(px * s, 0.01) if floor else px * s)


def h_sell(px: float, s: float, floor: bool) -> float:
    if s <= 0:
        return px
    return max(px - (max(px * s, 0.01) if floor else px * s), 0.0)


def h_first(c: list, e: int, within: int = WITHIN) -> int | None:
    return next((i for i in range(e, min(e + within + 1, N)) if c[i] is not None), None)


def h_play(c: list, e: int, sb: float, ss: float, floor: bool = True, take_pays: bool = False) -> dict | None:
    """The near rule on one option's clock-minute closes: bought at the first close within 5 minutes of slot e;
    half at 3x the cost (a minute close >= 3x), the other half sold once a close has doubled the cost and then
    fallen 40% off the best close, else the last close up to 15:30; no later close = total loss.
    floor=True, take_pays=False is the code's convention as documented (at least a cent; the 3x half is a resting
    limit, no sell cost). floor=False, take_pays=True is the report's wording: s on every buy and every sell."""
    i0 = h_first(c, e)
    if i0 is None or c[i0] <= 0:
        return None
    c0 = c[i0]
    cost = h_buy(c0, sb, floor)
    path = [c[i] for i in range(i0 + 1, N) if c[i] is not None]
    hold = h_sell(path[-1], ss, floor) / cost - 1 if path else -1.0
    hit = any(x >= 3 * cost for x in path)
    take = (3 * cost * (1 - ss) if take_pays else 3 * cost) / cost - 1
    trail, best, armed, sold = hold, 0.0, False, None
    for x in path:
        best = max(best, x)
        armed = armed or x >= 2 * cost
        if armed and x <= 0.6 * best:
            trail, sold = h_sell(x, ss, floor) / cost - 1, x
            break
    live = (take + trail) / 2 if hit else trail
    return {"live": live, "hold": hold, "trail": trail, "hit": hit, "c0": c0, "cost": cost, "at": CLOCK[i0],
            "sold": sold if sold is not None else (path[-1] if path else None), "empty": not path}


def h_trade0(c: list, h: list, e: int, take: float = 3.0, slip: float = 0.10) -> float | None:
    """research_0dte's rule as its docstring states it: 10% over the close (at least a cent) to get in, a resting
    limit at take x cost filled when a later minute's high reaches it, else the last close up to 15:30 less 10%."""
    i0 = h_first(c, e)
    if i0 is None:
        return None
    cost = c[i0] + max(c[i0] * slip, 0.01)
    for i in range(i0 + 1, N):
        if c[i] is not None and h[i] is not None and h[i] >= take * cost:
            return take - 1
    later = [c[i] for i in range(i0 + 1, N) if c[i] is not None]
    px = later[-1] if later else 0.0
    return max(px - max(px * slip, 0.01), 0.0) / cost - 1


def h_pure(r: float, s: float) -> float:
    """A per-$1 result r at zero cost, restated with s more paid on the buy and s less got on the sell."""
    return (1 + r) * (1 - s) / (1 + s) - 1


def h_move(r: float, c0: float, c: float) -> float:
    """Undo c0 a side and charge c a side, by the formula the ledger report writes in its docstring."""
    return (1 + r) * (1 + c0) / (1 - c0) * (1 - c) / (1 + c) - 1


def h_interp(r0: float, r5: float, c: float, step: float = 0.05) -> float:
    return r0 + c / step * (r5 - r0)


def h_turnover(w_prev: dict, w: dict) -> float:
    return sum(abs(w.get(s, 0.0) - w_prev.get(s, 0.0)) for s in set(w) | set(w_prev))


def h_mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else None


def h_ratio(charged: float | None, stated: float | None) -> float | None:
    if charged is None or stated is None or abs(stated) < 1e-12:
        return None
    return charged / stated


def h_band(r: float | None) -> str:
    """The pre-registered reading for one ratio."""
    if r is None:
        return "查不了"
    if r >= WRONG or r <= 1 / WRONG:
        return "单位错"
    if r >= WIDE or r <= 1 / WIDE:
        return "2–10 倍"
    return "2 倍以内"


def h_implied_side(q: float, k: float = 1.0) -> float | None:
    """Solve ((1-s)/(1+s)) / ((1-k s)/(1+k s)) = q for s in (0, 0.49) by bisection (k=0: one level is free)."""
    f = lambda s: ((1 - s) / (1 + s)) / (((1 - k * s) / (1 + k * s)) if k else 1.0) - q
    lo, hi = 1e-9, 0.49
    if f(lo) * f(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if f(lo) * f(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


# =====================================================================================================================
# the functions under test -- imported only here, only to compare with the arithmetic above
# =====================================================================================================================
def ut_with_cost(r, s):
    from hero.robust import with_cost
    return with_cost(r, s)


def ut_extra_cost():
    from hero.robust import EXTRA_COST
    return EXTRA_COST


def ut_play_cost(c: list, entry: str, buy: float, sell: float):
    from hero.research_zdte_cost import play_cost
    mins = {CLOCK[i]: {"c": c[i]} for i in range(N) if c[i] is not None}
    return play_cost(mins, entry, buy, sell)


def ut_side(px, pct, sign):
    from hero.research_zdte_cost import side
    return side(px, pct, sign)


def ut_move(r, c0, c):
    from hero.research_ledger_fillcost import move
    return move(r, c0, c)


def ut_backtest_cost():
    from hero import backtest
    return backtest.COST


# =====================================================================================================================
# data
# =====================================================================================================================
def load(p: Path):
    return json.loads(p.read_text())


def series_of(cache: dict, sym: str) -> tuple[list, list, list] | None:
    s = cache["series"].get(sym)
    if not s:
        return None
    return s["c"], s.get("h") or s["c"], s.get("v")


def cache_trades(cache: dict, upto: str | None = None) -> list[dict]:
    """Every (day, entry) of the cache: the picked contract's arrays."""
    out = []
    for day in sorted(cache["days"]):
        if upto and day > upto:
            continue
        d = cache["days"][day]
        for t in ("09:45", "10:00"):
            sym = d["pick"].get(t)
            got = series_of(cache, sym) if sym else None
            out.append({"day": day, "t": t, "sym": sym, "arr": got, "o": d.get("o"), "spot": d["spot"].get(t)})
    return out


def line_of(path: Path, pattern: str) -> int | None:
    rx = re.compile(pattern)
    for i, ln in enumerate(path.read_text().splitlines(), 1):
        if rx.search(ln):
            return i
    return None


def where(rel: str, pattern: str) -> str:
    n = line_of(ROOT / rel, pattern)
    return f"{rel}:{n}" if n else rel


def r6(x):
    if isinstance(x, float):
        return round(x, 6)
    if isinstance(x, dict):
        return {k: r6(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [r6(v) for v in x]
    return x


# =====================================================================================================================
# step 1 / 2 per site
# =====================================================================================================================
def example_dollars(arr, e: int, s: float, take_hit_ok: bool = False) -> dict:
    """One trade in $ per share of option: what the code's convention removes against what the wording says."""
    c, _, _ = arr
    code = h_play(c, e, s, s, floor=True, take_pays=False)
    free = h_play(c, e, 0.0, 0.0)
    c0, q = code["c0"], code["sold"]
    buy_code, buy_said = code["cost"] - c0, s * c0
    sell_code = (q - h_sell(q, s, True)) if q is not None else 0.0
    sell_said = s * q if q is not None else 0.0
    return {"entry_at": code["at"], "entry_close": c0, "exit_close": q, "take_hit": code["hit"],
            "buy_charged": buy_code, "buy_said": buy_said, "sell_charged": sell_code, "sell_said": sell_said,
            "ratio_dollars": h_ratio(buy_code + sell_code, buy_said + sell_said),
            "per1_free": free["live"], "per1_code": code["live"],
            "per1_said": h_play(c, e, s, s, floor=False, take_pays=True)["live"]}


def site_A() -> dict:
    """robust.with_cost and EXTRA_COST on a real result: the first 10:00 row of the zdte-times file at 0/0."""
    rows = [r for r in load(TIMES_JSON)["rows"] if r["t"] == "10:00"]
    xs = [r["res"]["0/0"] for r in rows if "0/0" in r["res"]]
    s = 0.05
    ex = xs[0]
    # hand: buy at 1 + s, sell at (1 + r)(1 - s); the money removed per $1 of the zero-cost trade
    hand = (1 + ex) * (1 - s) / (1 + s) - 1
    got = ut_with_cost(ex, ut_extra_cost())
    charged = sum(x - ut_with_cost(x, s) for x in xs)
    said = sum(x - h_pure(x, s) for x in xs)
    floored = sum(1 for x in xs if h_pure(x, s) < -1)
    return {"id": "A", "group": "A", "where": where("hero/robust.py", r"def with_cost") + "，" + where("hero/robust.py", r"^EXTRA_COST"),
            "formula": "max((1+r)(1−s)/(1+s) − 1, −1)，s = EXTRA_COST = 0.05",
            "said": "「买卖再各多 5% 成本」", "extra_cost": ut_extra_cost(),
            "example": {"source": "2026-11-17-zdte-times.json 第一行 10:00（0/0）", "r": ex, "hand": hand, "function": got,
                        "buy_per1": s, "sell_per1": s * (1 + ex)},
            "n": len(xs), "ratio": h_ratio(charged, said), "times": "两次（买、卖各一次）",
            "matches_wording": True, "open": "不适用（只处理交给它的已平仓结果）", "floored_at_minus1": floored}


def times_rows(upto: str | None = None) -> list[dict]:
    rows = load(TIMES_JSON)["rows"]
    return [r for r in rows if upto is None or r["day"] <= upto]


def site_B1(cache: dict) -> dict:
    """play_cost / side at 5%/5% as saved in the zdte-times file (09:45, 10:00), rebuilt from the minute cache."""
    saved = {(r["day"], r["t"]): r for r in times_rows() if r["t"] in ("09:45", "10:00")}
    end = max(d for d, _ in saved)
    match = miss = sym_diff = 0
    ch, sd, n, fn_ok, fn_n = 0.0, 0.0, 0, 0, 0
    floor_trades = take_trades = 0
    ex, by_kind = None, {}
    for tr in cache_trades(cache, end):
        k = (tr["day"], tr["t"])
        r = saved.get(k)
        if not r or not tr["arr"]:
            continue
        if r["sym"] != tr["sym"]:
            sym_diff += 1
            continue
        c = tr["arr"][0]
        e = SLOT[tr["t"]]
        code = h_play(c, e, 0.05, 0.05)
        free = h_play(c, e, 0.0, 0.0)
        said = h_play(c, e, 0.05, 0.05, floor=False, take_pays=True)
        if not code or "0.05/0.05" not in r["res"] or "0/0" not in r["res"]:
            continue
        ok = abs(code["live"] - r["res"]["0.05/0.05"]) < TOL and abs(free["live"] - r["res"]["0/0"]) < TOL
        match += ok
        miss += not ok
        n += 1
        ch += r["res"]["0/0"] - r["res"]["0.05/0.05"]
        sd += free["live"] - said["live"]
        kind = "take" if code["hit"] else ("hold_loss" if r["res"]["0/0"] < 0 and free["trail"] == free["hold"] else "other")
        kk = by_kind.setdefault(kind, [0, 0.0, 0.0])
        kk[0] += 1
        kk[1] += r["res"]["0/0"] - r["res"]["0.05/0.05"]
        kk[2] += free["live"] - said["live"]
        floor_trades += (code["c0"] * 0.05 < 0.01) or (code["sold"] is not None and 0 < code["sold"] * 0.05 < 0.01)
        take_trades += code["hit"]
        if fn_n < 40:                       # the function itself on the same arrays, a sample
            got = ut_play_cost(c, tr["t"], 0.05, 0.05)
            fn_n += 1
            fn_ok += bool(got) and abs(got["take3_trail"] - round(code["live"], 4)) < TOL
        if ex is None and tr["t"] == "10:00" and not code["hit"] and code["sold"]:
            ex = {"day": tr["day"], "t": tr["t"], "sym": tr["sym"], **example_dollars(tr["arr"], e, 0.05),
                  "saved_5": r["res"]["0.05/0.05"], "saved_0": r["res"]["0/0"]}
    return {"id": "B1", "group": "B", "where": where("hero/research_zdte_cost.py", r"def side") + "，" + where("hero/research_zdte_cost.py", r"def play_cost"),
            "formula": "买：p + max(p·s, $0.01)；卖：max(q − max(q·s, $0.01), 0)；3 倍那一半按限价 3×成本记 +2.0（不扣卖出成本）",
            "said": "「买卖各 5%」（2026-12-05-near-check 等）", "n": n, "match": match, "mismatch": miss, "sym_diff": sym_diff,
            "function_sample": [fn_ok, fn_n], "charged": ch / n if n else None, "said_cost": sd / n if n else None,
            "ratio": h_ratio(ch, sd), "times": "两次；3 倍限价那一半只扣买入一次",
            "matches_wording": "大体相符：报告写「买卖各」，3 倍限价那一半没有卖出成本（限价单的约定，12-07 实盘 3 倍止盈全部按限价成交）",
            "floor_trades": floor_trades, "take_trades": take_trades, "example": ex,
            "by_kind": {k: {"n": v[0], "ratio": h_ratio(v[1], v[2])} for k, v in sorted(by_kind.items())},
            "open": "没有：15:30 一律平；15:30 前再没有成交的记 −100%（见第 3 步）"}


def site_B2(cache: dict) -> dict:
    """The 10-20 cost study: four (buy, sell) levels on the 0.3% contract at 10:00."""
    rep = load(ZCOST_JSON)
    out = {}
    for k, (sb, ss) in {"0.1/0.1": (0.10, 0.10), "0.05/0.05": (0.05, 0.05), "0/0.1": (0.0, 0.10)}.items():
        match = miss = n = 0
        ch = sd = 0.0
        for r in rep["rows"]:
            d = cache["days"].get(r["day"])
            sym = (r.get("syms") or {}).get("0.003")
            if not d or d["pick"].get("10:00") != sym or "0.003" not in r["res"]:
                continue
            arr = series_of(cache, sym)
            got = r["res"]["0.003"]
            if not arr or k not in got or "0/0" not in got:
                continue
            c = arr[0]
            code, free = h_play(c, SLOT["10:00"], sb, ss), h_play(c, SLOT["10:00"], 0.0, 0.0)
            said = h_play(c, SLOT["10:00"], sb, ss, floor=False, take_pays=True)
            ok = abs(code["live"] - got[k]["take3_trail"]) < TOL
            match, miss, n = match + ok, miss + (not ok), n + 1
            ch += got["0/0"]["take3_trail"] - got[k]["take3_trail"]
            sd += free["live"] - said["live"]
        out[k] = {"n": n, "match": match, "mismatch": miss, "ratio": h_ratio(ch, sd)}
    main = out["0.1/0.1"]
    return {"id": "B2", "group": "B", "where": where("hero/research_zdte_cost.py", r"^COSTS"),
            "formula": "同 B1 的 side()，成本四档 (0.10,0.10) (0.05,0.05) (0,0.10) (0,0)", "said": "「买多付 10%、卖少拿 10%」等四档",
            "levels": out, "n": main["n"], "match": main["match"], "mismatch": main["mismatch"], "ratio": main["ratio"],
            "times": "两次（0/0.1 那档只卖出一次，和名字一致）", "matches_wording": True,
            "open": "没有：15:30 一律平"}


def implied_hold(rows: list[dict], k5: str = "0.05/0.05", k0: str = "0/0", s: float = 0.05) -> dict:
    """Rows that most likely end on the same minute at both costs: a loss at zero cost, r0 in (-1, 0). A trailed
    sale needs a doubling first and sells at 60% of a best of 2x or more, so it almost never lands below the cost;
    the costed version, whose lines sit higher, then holds to 15:30 too. Charged = r0 - r5, said = r0 - h_pure(r0).
    (A first try with r0 in (-1, 1) let in trailed sales and was dropped before any verdict: see proxy_check.)"""
    n = ch = sd = 0
    big = skipped = 0
    for r in rows:
        r0, r5 = r["res"].get(k0), r["res"].get(k5)
        if r0 is None or r5 is None:
            continue
        if not (-1 < r0 < 0):
            skipped += 1
            continue
        a, b = r0 - r5, r0 - h_pure(r0, s)
        n, ch, sd = n + 1, ch + a, sd + b
        big += a > 2 * b
    return {"n": n, "ratio": h_ratio(ch, sd), "rows_over_2x": big, "skipped_not_hold": skipped}


def site_B3() -> dict:
    rep = load(LINES_JSON)
    per = {u: implied_hold([r for r in rep["rows"] if r["und"] == u]) for u in sorted({r["und"] for r in rep["rows"]})}
    allr = implied_hold(rep["rows"])
    return {"id": "B3", "group": "B", "where": where("hero/research_zdte_lines.py", r"^COSTS") + "，" + where("hero/research_zdte_lines.py", r"def cost_per_hero"),
            "formula": "COSTS = (0.05,0.05) 和 (0,0)，用 play_cost；cost_per_hero = (hero 数 + 归零数) × $1000 ÷ hero 数（是本金，不是交易成本）",
            "said": "「买卖各 5% 成本」", "per_und": per, "n": allr["n"], "ratio": allr["ratio"],
            "method": "盘上没有 QQQ/IWM 的分钟价；只用不计成本也亏的行（两档都拿到 15:30）从存下的两个结果反推",
            "times": "两次", "matches_wording": True, "open": "没有：15:30 一律平"}


def site_B4(cache: dict) -> dict:
    rows = times_rows()
    per = {t: implied_hold([r for r in rows if r["t"] == t]) for t in ("09:45", "10:00", "10:30", "11:00", "12:00")}
    allr = implied_hold(rows)
    # the proxy against the minute replay on the same rows (09:45, 10:00, where the cache has the contracts)
    proxy = {}
    for t in ("09:45", "10:00"):
        saved = {r["day"]: r for r in rows if r["t"] == t}
        ch = sd = 0.0
        n = odd = 0
        for tr in cache_trades(cache, "2026-11-16"):
            r = saved.get(tr["day"])
            if tr["t"] != t or not r or not tr["arr"] or r["sym"] != tr["sym"] or not (-1 < r["res"].get("0/0", 0) < 0):
                continue
            c, e = tr["arr"][0], SLOT[t]
            ch += r["res"]["0/0"] - r["res"]["0.05/0.05"]
            sd += r["res"]["0/0"] - h_play(c, e, 0.05, 0.05, floor=False, take_pays=True)["live"]
            f = h_play(c, e, 0.0, 0.0)
            odd += f["trail"] != f["hold"]
            n += 1
        proxy[t] = {"n": n, "exact_ratio": h_ratio(ch, sd), "implied_ratio": per[t]["ratio"], "trailed_in_subset": odd}
    return {"id": "B4", "group": "B", "where": where("hero/research_zdte_times.py", r"from hero.research_zdte_lines import COSTS"),
            "formula": "从 zdte_lines 引 COSTS、从 zdte_cost 引 play_cost，不另算成本", "said": "「买卖各 5% 成本」",
            "per_time": per, "n": allr["n"], "ratio": allr["ratio"], "proxy_check": proxy,
            "method": "五个时点都用：不计成本也亏的行（两档都拿到 15:30）反推（09:45、10:00 另在 B1 用分钟价逐笔重放）",
            "times": "两次", "matches_wording": True, "open": "没有：15:30 一律平"}


def site_B5(cache: dict) -> dict:
    rep = load(ODTE_JSON)
    key = "SPY|10:00|0.003|3|trend"
    saved = dict(map(tuple, rep["trades"].get(key, [])))
    match = miss = n = other_contract = 0
    ch = sd = 0.0
    ex = None
    for day, r in sorted(saved.items()):
        d = cache["days"].get(day)
        sym = d and d["pick"].get("10:00")
        arr = series_of(cache, sym) if sym else None
        if not arr:
            continue
        c, h, _ = arr
        got = h_trade0(c, h, SLOT["10:00"])
        if got is None:
            continue
        ok = abs(got - r) < TOL
        match, miss = match + ok, miss + (not ok)
        if not ok:
            spot, kind = d["spot"]["10:00"], sym[9]
            k = float(-(-spot * 1.003 // 1)) if kind == "C" else float(spot * 0.997 // 1)   # research_0dte.strike_for, by hand
            other_contract += abs(int(sym[-8:]) / 1000 - k) > 1e-9
            continue
        n += 1
        free = h_trade0(c, h, SLOT["10:00"], slip=0.0)
        # said: 10% of the price on the buy and on the sell (the limit take included), no cent floor
        i0 = h_first(c, SLOT["10:00"])
        cost = c[i0] * 1.10
        hit = any(h[i] is not None and c[i] is not None and h[i] >= 3 * cost for i in range(i0 + 1, N))
        later = [c[i] for i in range(i0 + 1, N) if c[i] is not None]
        said = 3 * 0.9 - 1 if hit else ((later[-1] if later else 0.0) * 0.9 / cost - 1)
        ch += free - r
        sd += free - said
        if ex is None and not hit and later and later[-1] > 0.2:
            ex = {"day": day, "sym": sym, "entry_close": c[i0], "exit_close": later[-1],
                  "buy_charged": max(c[i0] * 0.1, 0.01), "buy_said": c[i0] * 0.1,
                  "sell_charged": min(later[-1], max(later[-1] * 0.1, 0.01)), "sell_said": later[-1] * 0.1,
                  "per1_saved": r, "per1_hand": got}
    return {"id": "B5", "group": "B", "where": where("hero/research_0dte.py", r"^SLIP") + "，" + where("hero/research_0dte.py", r"def trade"),
            "formula": "买：p + max(0.10p, $0.01)；卖：max(q − max(0.10q, $0.01), 0)；限价止盈按限价、不扣卖出成本",
            "said": "docstring「pay 10% over … get 10% under … the limit fills at its price」", "key": key,
            "saved_days": len(saved), "n": n, "match": match, "mismatch": miss, "mismatch_other_contract": other_contract, "ratio": h_ratio(ch, sd), "example": ex,
            "times": "两次；限价止盈只扣买入一次（docstring 写明了）", "matches_wording": True,
            "open": "没有：15:30 一律平；之后再没有成交的按 $0 卖"}


def interp_site(cache: dict, c: float, upto: str | None, label: str) -> dict:
    """The straight-line restatement res0 + c/0.05 (res5 - res0) against the stated cost replayed exactly."""
    out = {}
    for t in ("09:45", "10:00"):
        ch = sd = 0.0
        n = 0
        means = {"interp": [], "said": [], "code_exact": []}
        for tr in cache_trades(cache, upto):
            if tr["t"] != t or not tr["arr"]:
                continue
            cc = tr["arr"][0]
            e = SLOT[t]
            free, five = h_play(cc, e, 0.0, 0.0), h_play(cc, e, 0.05, 0.05)
            if not free or not five:
                continue
            said = h_play(cc, e, c, c, floor=False, take_pays=True)["live"]
            exact = h_play(cc, e, c, c)["live"]
            ip = h_interp(free["live"], five["live"], c)
            ch += free["live"] - ip
            sd += free["live"] - said
            n += 1
            means["interp"].append(ip)
            means["said"].append(said)
            means["code_exact"].append(exact)
        out[t] = {"n": n, "ratio": h_ratio(ch, sd), **{k: h_mean(v) for k, v in means.items()}}
    return out


def h_worst(*rs):
    """Of several ratios, the one farthest from 1 (a zero or negative ratio counts as farthest)."""
    rs = [r for r in rs if r is not None]
    if not rs:
        return None
    return max(rs, key=lambda r: float("inf") if r <= 0 else max(r, 1 / r))


def site_C(cache: dict) -> list[dict]:
    times = times_rows("2026-11-16")
    head = {}
    for t in ("10:00", "09:45"):
        mine = [r for r in times if r["t"] == t and "0.05/0.05" in r["res"] and "0/0" in r["res"]]
        head[t] = {"n": len(mine), "mean5": h_mean(r["res"]["0.05/0.05"] for r in mine),
                   "mean0": h_mean(r["res"]["0/0"] for r in mine)}
    b1 = None
    out = []
    near = interp_site(cache, 0.0054, "2026-11-16", "0.54%")
    nf = load(NEARFILL_JSON)
    c_nf = nf["c"]
    near_nf = interp_site(cache, c_nf, "2026-11-16", "c")
    spike = interp_site(cache, 0.006, None, "0.6%")
    # exact break-even per entry on the stated wording, against the saved straight-line c*
    be = {}
    for t in ("10:00", "09:45"):
        trs = [tr for tr in cache_trades(cache, "2026-11-16") if tr["t"] == t and tr["arr"] and h_play(tr["arr"][0], SLOT[t], 0, 0)]
        f = lambda s: h_mean(h_play(tr["arr"][0], SLOT[t], s, s, floor=False, take_pays=True)["live"] for tr in trs)
        lo, hi = 0.0, 0.05
        if f(lo) > 0 > f(hi):
            for _ in range(40):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if f(mid) > 0 else (lo, mid)
        be[t] = {"exact_said": (lo + hi) / 2, "saved_interp": nf["breakeven"][t]["c_star"]}
    # the ratio of an interpolation site: cost removed by the straight line / cost removed by the stated cost
    def comb(x):
        return x["10:00"]["ratio"], x["09:45"]["ratio"]
    out.append({"id": "C1", "group": "C", "where": where("hero/research_near_check.py", r"^COST, FREE"),
                "formula": "直接读 zdte-times 存的 0.05/0.05 结果，不另算成本", "said": "「5%/5%」（10:00 −6.6%、09:45 −3.9%）",
                "headline": head, "ratio": None, "inherits": "B1", "times": "两次（同 B1）", "matches_wording": True,
                "open": "没有（同 B1）"})
    out.append({"id": "C2", "group": "C", "where": where("hero/research_near_timing.py", r"^COST, FREE"),
                "formula": "同 C1：读存的 0.05/0.05", "said": "「5%/5% costs」", "ratio": None, "inherits": "B1",
                "times": "两次（同 B1）", "matches_wording": True, "open": "没有（同 B1）"})
    out.append({"id": "C3", "group": "C", "where": where("hero/research_near_sizing.py", r"^C_REAL"),
                "formula": "实测档 = r0 + (0.0054/0.05)(r5 − r0)，直线插值", "said": "「插值 0.54%」（每边）",
                "per_time": near, "ratio": h_worst(*comb(near)),
                "ratio_both": comb(near), "times": "两次（插值的两端都是两次）", "matches_wording": "报告自己写了是近似",
                "open": "没有（同 B1）"})
    out.append({"id": "C4", "group": "C", "where": where("hero/research_near_fillcost.py", r"^COST, FREE, STEP"),
                "formula": "c* = 0.05·m0/(m0 − m5)；按 c 读 = r0 + c/0.05 (r5 − r0)", "said": f"「c = {c_nf:.2%}（每边）」",
                "c": c_nf, "per_time": near_nf, "break_even": be,
                "ratio": h_worst(*comb(near_nf)),
                "ratio_both": comb(near_nf), "times": "两次", "matches_wording": "报告自己写了是近似", "open": "没有（同 B1）"})
    for cid, f in (("C5", "hero/research_zdte_cycle.py"), ("C6", "hero/research_zdte_spike.py")):
        out.append({"id": cid, "group": "C", "where": where(f, r"from hero.research_zdte_spike import|^FREE, COST, STEP, C"),
                    "formula": "每边 0.6% = r0 + (0.006/0.05)(r5 − r0)；5% 档用 side()（同 B1）", "said": "「每边 0.6%（插值）」「各 5%（每边至少一分钱）」",
                    "per_time": spike, "ratio": h_worst(*comb(spike)),
                    "ratio_both": comb(spike), "times": "两次", "matches_wording": "报告写明是近似、写明至少一分钱",
                    "open": "没有（同 B1）"})
    seg = (ROOT / "hero/research_zdte_segments.py").read_text()
    out.append({"id": "C7", "group": "C", "where": "hero/research_zdte_segments.py",
                "formula": "不扣成本（每一段是同一张合约的价差）", "said": "「No costs anywhere」",
                "calls_cost": bool(re.search(r"\bside\(|play_cost\(|with_cost\(", seg)), "ratio": None, "inherits": None,
                "times": "零次（和说的一致）", "matches_wording": True, "open": "没有"})
    out.append({"id": "C8", "group": "C", "where": where("hero/research_gap_scalp.py", r"^COST ="),
                "formula": "每笔 − 0.0002（一次）", "said": "「买卖合计成本 0.02%」", "code_cost": 0.0002, "said_cost": 0.0002,
                "ratio": 1.0, "code_only": True, "times": "一次 = 来回合计（和说的一致）", "matches_wording": True,
                "note": "盘上没有 SPY 分钟线，不能拿真实一笔重算，只按代码核；它的稳健性表「多付成本后」按 robust 默认各 5% 扣（标签也写 5%），对正股是期权尺度",
                "open": "没有：15:59 一律平"})
    return out


def site_D(cache: dict) -> list[dict]:
    led = load(LEDFILL_JSON)
    h = led["histories"]["spy0dte-near"]
    c = h["measured"]["c"]
    rows = [r for r in times_rows() if r["t"] in ("09:45", "10:00") and r["res"].get("0.05/0.05") is not None]
    conv = [h_move(r["res"]["0.05/0.05"], 0.05, c) for r in rows]
    fn = [ut_move(r["res"]["0.05/0.05"], 0.05, c) for r in rows[:50]]
    # stated: c a side on every leg, replayed exactly from the cache for the rows the cache can rebuild
    saved = {(r["day"], r["t"]): r for r in rows}
    ch = sd = 0.0
    n = 0
    said_all, code_all, conv_all, take_rows, take_gain = [], [], [], 0, 0.0
    for tr in cache_trades(cache, "2026-11-16"):
        r = saved.get((tr["day"], tr["t"]))
        if not r or not tr["arr"] or r["sym"] != tr["sym"] or "0/0" not in r["res"]:
            continue
        cc, e = tr["arr"][0], SLOT[tr["t"]]
        code5 = h_play(cc, e, 0.05, 0.05)
        if not code5:
            continue
        said = h_play(cc, e, c, c, floor=False, take_pays=True)["live"]
        cv = h_move(r["res"]["0.05/0.05"], 0.05, c)
        ch += r["res"]["0/0"] - cv
        sd += r["res"]["0/0"] - said
        n += 1
        said_all.append(said)
        code_all.append(h_play(cc, e, c, c)["live"])
        conv_all.append(cv)
        if code5["hit"]:
            take_rows += 1
            take_gain += cv - h_play(cc, e, c, c)["live"]
    d1 = {"id": "D1", "group": "D", "where": where("hero/research_ledger_fillcost.py", r"def move"),
          "formula": "r_c = (1+r)(1+c0)/(1−c0) · (1−c)/(1+c) − 1，c0 = 回测的成本（5% 或 10%）", "said": f"「换到实测成本 c = {c:.2%}（每边）」",
          "c": c, "n_rows": len(rows), "function_match": sum(abs(a - b) < 1e-12 for a, b in zip(conv, fn)), "function_n": len(fn),
          "headline_saved": h["measured"]["mean"], "headline_hand": h_mean(conv), "n": n, "ratio": h_ratio(ch, sd),
          "means_rebuilt": {"conv": h_mean(conv_all), "said": h_mean(said_all), "code_exact": h_mean(code_all)},
          "take_rows": take_rows, "take_gain_per_row": take_gain / take_rows if take_rows else None,
          "times": "按两次换算；但存的 5% 结果里 3 倍限价那一半只付过买入，换算时也把一次没付过的卖出成本退了回去",
          "matches_wording": "不完全：除以 (1−c0) 假定每一笔都付过卖出成本", "open": "不适用（换算存好的结果）"}
    # D2: one quoted buy from the journal, by hand
    q = None
    for ln in JOURNAL.read_text().splitlines():
        try:
            ev = json.loads(ln)
        except Exception:
            continue
        if ev.get("kind") == "sleeve_buy" and ev.get("quote_bid") and ev.get("quote_ask") and str(ev.get("sleeve", "")).startswith("spy0dte-near"):
            q = ev
            break
    hand = None
    if q:
        bid, ask = float(q["quote_bid"]), float(q["quote_ask"])
        mid = (bid + ask) / 2
        hand = {"day": q["ts"][:10], "bid": bid, "ask": ask, "mid": mid, "half_spread": (ask - bid) / 2 / mid}
    nf = load(NEARFILL_JSON)
    saved_hs = next((b["half_spread"] for b in nf["buys"] if hand and b.get("bid") == hand["bid"] and b.get("ask") == hand["ask"]
                     and b["day"] == hand["day"]), None)
    d2 = {"id": "D2", "group": "D", "where": where("hero/research_near_fillcost.py", r"half_spread\": round"),
          "formula": "半个价差 = (ask − bid)/2 ÷ mid，小数（0.0061 = 0.61%）", "said": "「半个价差中位数 0.61%」",
          "example": hand, "saved": saved_hs, "ratio": h_ratio(saved_hs, hand["half_spread"]) if hand and saved_hs else None,
          "units": "c 和回测的 c0 都是「占权利金的比例、每边」，同一单位", "times": "每边（买入那一侧量的，卖出那一侧借用）",
          "matches_wording": True, "open": "不适用"}
    st = load(LEDSTOP_JSON)
    labels = {m: (st["main"].get(m) or {}).get("prior", {}).get("cost") for m in st.get("matched", [])}
    from hero import goal
    ten = {m: bool(goal.PRIORS[m][2] and goal.TEN in goal.PRIORS[m][2]) for m in labels if m in goal.PRIORS}
    label_bad = [m for m, v in labels.items() if m in ten and (("10%" in (v or "")) != ten[m])]
    d3 = {"id": "D3", "group": "D", "where": where("hero/research_ledger_stop.py", r"goal.TEN in h\[\"cost\"\]"),
          "formula": "实盘：每笔 got/paid − 1（成交价，不另加成本）；长历史：用 goal.PRIORS 的结果，成本照那边写的（核对见 F）",
          "said": "表里「回测成本」一列", "labels": labels, "label_bad": label_bad, "ratio": None, "inherits": "F",
          "times": "实盘按成交价（买卖各一次真实成交）；长历史同 F", "matches_wording": True,
          "open": f"没算：还开着的真单按花的钱 " + "、".join(f"{m} ${v:,.0f}" for m, v in st["extras"]["open_cost"].items())}
    return [d1, d2, d3]


def site_E() -> dict:
    from hero import backtest
    from hero import research_evolve_persist as R
    from hero.strategies import momentum
    dates, prices = R.load_prices()
    closes = {s: prices[s] for s in R.UNIVERSE}
    p = {**R.BASE, **R.LIVE}
    start, end = R.WARMUP, R.WARMUP + 40
    under = R.series(closes, p, R.REGIME, R.MAX_POS, start, end)          # the function under test
    w_prev, hand, ex, worst = {}, [], None, 0.0
    for t in range(start, end - 1):
        lo = max(0, t + 1 - R.TAIL)
        w = momentum.target_weights({s: xs[lo: t + 1] for s, xs in closes.items()}, p, R.REGIME, R.MAX_POS,
                                    held=frozenset(w_prev), macro_closes=None)
        to = h_turnover(w_prev, w)
        gross = sum(wt * (closes[s][t + 1] / closes[s][t] - 1) for s, wt in w.items())
        r = gross - 0.0005 * to
        hand.append(r)
        worst = max(worst, abs(r - under[len(hand) - 1]))
        if ex is None and w_prev and to > 0:
            ex = {"day": dates[t + 1], "turnover": to, "traded_one_side_per_1": to, "charged": 0.0005 * to,
                  "said": 0.0005 * to, "gross": gross, "hand": r, "function": under[len(hand) - 1],
                  "sells": {s: round(w_prev.get(s, 0) - w.get(s, 0), 6) for s in set(w_prev) | set(w) if w_prev.get(s, 0) > w.get(s, 0)},
                  "buys": {s: round(w.get(s, 0) - w_prev.get(s, 0), 6) for s in set(w_prev) | set(w) if w.get(s, 0) > w_prev.get(s, 0)}}
        w_prev = w
    first_to = h_turnover({}, momentum.target_weights({s: xs[max(0, start + 1 - R.TAIL): start + 1] for s, xs in closes.items()},
                                                    p, R.REGIME, R.MAX_POS, held=frozenset(), macro_closes=None))
    # the 3x patch of research_evolve_knobs: rebuilding at 0.0015 must remove exactly 0.001 x turnover more
    old = backtest.COST
    try:
        backtest.COST = 0.0015
        three = R.series(closes, p, R.REGIME, R.MAX_POS, start, end)
    finally:
        backtest.COST = old
    diffs = [a - b for a, b in zip(under, three)]
    w_prev, tos = {}, []
    for t in range(start, end - 1):
        lo = max(0, t + 1 - R.TAIL)
        w = momentum.target_weights({s: xs[lo: t + 1] for s, xs in closes.items()}, p, R.REGIME, R.MAX_POS,
                                    held=frozenset(w_prev), macro_closes=None)
        tos.append(h_turnover(w_prev, w))
        w_prev = w
    patch_err = max(abs(d - 0.001 * to) for d, to in zip(diffs, tos))
    bt = backtest.run(closes, p, R.REGIME, R.MAX_POS, start, end)
    eq = 1.0
    for r in hand:
        eq *= 1 + r
    return {"id": "E", "group": "E", "where": where("hero/backtest.py", r"^COST") + "，" + where("hero/research_evolve_persist.py", r"backtest.COST \* turnover")
            + "，" + where("hero/research_evolve_knobs.py", r"^COST3") + "，" + where("hero/research_evolve_persist.py", r"^SWITCH_COST"),
            "formula": "每天 r = Σ w·(收盘涨跌) − 0.0005 × Σ|w_今 − w_昨|；换参数时另扣 0.0008（= 1.6 × 0.0005）；灵敏度列 0.0015",
            "said": "「扣 0.05% × 换手」「每单位换手 0.05%」「8 个基点 = 换手 1.6 × 0.05%」", "cost": ut_backtest_cost(),
            "window": [dates[start], dates[end - 1]], "days": len(hand), "max_abs_diff_vs_series": worst,
            "backtest_run_total": bt["total_return"], "hand_total": eq - 1, "first_day_turnover": first_to,
            "example": ex, "patch_3x_max_err": patch_err, "switch_cost_hand": 1.6 * 0.0005, "switch_cost_code": R.SWITCH_COST,
            "ratio": 1.0 if worst < 1e-12 else h_ratio(sum(hand), sum(under)),
            "times": "两次：Σ|Δw| 把卖旧的和买新的各算一边，每边 0.05%；第一天从空仓买进也扣一次",
            "matches_wording": True,
            "open": f"数据结束时还拿着的仓不扣卖出成本（整段一次，约 0.05% × 毛仓位 {p['gross_exposure']} = {0.0005 * p['gross_exposure']:.2%}）"}


SLIP_RX = {"research_weekly.py": r"^SLIP\s*=\s*([0-9.]+)", "research_0dte.py": r"^SLIP\s*=\s*([0-9.]+)",
           "research_dip_week.py": r"\"res\": exits\(cost, path, done, ([0-9.]+)\)"}


def code_cost(fname: str) -> float | None:
    m = re.search(SLIP_RX[fname], (ROOT / "hero" / fname).read_text(), re.M)
    return float(m.group(1)) if m else None


def site_F(cache: dict) -> dict:
    src = (ROOT / "hero/goal.py").read_text()
    cost_key = re.search(r'^COST = "([^"]+)"', src, re.M).group(1)
    ten = re.search(r'^TEN = "([^"]+)"', src, re.M).group(1)
    # which file and which code constant each prior's note should match (read from the studies' sources)
    study_cost = {"2026-11-17-zdte-times.json": ("play_cost 档 0.05/0.05", 0.05),
                  "2026-11-17-zdte-lines.json": ("play_cost 档 0.05/0.05", 0.05),
                  "2026-10-07-weekly-news.json": ("research_weekly.SLIP", code_cost("research_weekly.py")),
                  "2026-10-23-dip-week-broad.json": ("research_dip_week res 档", code_cost("research_dip_week.py")),
                  "2026-10-13-overnight.json": ("research_ideas.cost_of → research_0dte.SLIP", code_cost("research_0dte.py")),
                  "2026-10-13-pead.json": ("research_ideas.cost_of → research_0dte.SLIP", code_cost("research_0dte.py")),
                  "2026-10-13-vixspike.json": ("research_ideas.cost_of → research_0dte.SLIP", code_cost("research_0dte.py")),
                  "2026-10-16-zdte-minmove.json": ("research_zdte_timing → research_0dte.SLIP", code_cost("research_0dte.py")),
                  "2026-10-22-fade-lotto.json": ("research_ideas.cost_of → research_0dte.SLIP", code_cost("research_0dte.py"))}
    from hero import goal
    priors = []
    for m, (rel, _, note) in goal.PRIORS.items():
        label = 0.10 if (note and ten in note) else 0.05
        what, code = study_cost.get(Path(rel).name, ("?", None))
        priors.append({"method": m, "file": rel, "label": label, "code": code, "where": what,
                       "agree": code is not None and abs(code - label) < 1e-12})
    # dip-week: the 5% and 10% levels of the same exits that do not depend on a line (d1, d3, d5)
    dip = load(DIP_JSON)
    qs = []
    for r in dip["rows"]:
        a, b = r.get("res") or {}, r.get("res10") or {}
        for k in ("d1", "d3", "d5"):
            if k in a and k in b and 1 + b[k] >= 0.2:
                qs.append((1 + a[k]) / (1 + b[k]))
    q_med = statistics.median(qs) if qs else None
    s_dip = h_implied_side(q_med, 2.0) if q_med else None
    # minmove SPY 10:00 0.3% at 10%: the same rule as play_cost at 0.1/0.1, rebuilt from the cache
    mm = load(MINMOVE_JSON)
    n = match = 0
    ch = sd = 0.0
    for r in mm["rows"]:
        if r["und"] != "SPY" or "10:00|0.003" not in r["res"]:
            continue
        d = cache["days"].get(r["day"])
        arr = series_of(cache, d["pick"].get("10:00")) if d and d["pick"].get("10:00") else None
        if not arr:
            continue
        cc = arr[0]
        code = h_play(cc, SLOT["10:00"], 0.10, 0.10)
        if not code:
            continue
        ok = abs(code["live"] - r["res"]["10:00|0.003"]["take3_trail"]) < TOL
        match += ok
        n += 1
        if ok:
            free = h_play(cc, SLOT["10:00"], 0.0, 0.0)["live"]
            said = h_play(cc, SLOT["10:00"], 0.10, 0.10, floor=False, take_pays=True)["live"]
            ch += free - code["live"]
            sd += free - said
    weekly = load(WEEKLY_JSON)
    return {"id": "F", "group": "F", "where": where("hero/goal.py", r'^COST = ') + "，" + where("hero/goal.py", r"^PRIORS = "),
            "formula": "COST 是存档里结果的键「0.05/0.05」；PRIORS 的第三项为空 = 各 5%，写 TEN = 各 10%",
            "said": "「5% paid on each side unless the last item says otherwise」", "cost_key": cost_key, "priors": priors,
            "label_mismatch": [p["method"] for p in priors if not p["agree"]],
            "dip": {"rows": len(qs), "q_median": q_med, "q_said": (0.95 / 1.05) / (0.90 / 1.10), "implied_s": s_dip,
                    "ratio": s_dip / 0.05 if s_dip else None},
            "minmove_spy": {"n": n, "match": match, "ratio": h_ratio(ch, sd)},
            "ratio": h_ratio(ch, sd), "times": "两次（各 5% / 各 10%，限价止盈只扣买入一次）", "matches_wording": True,
            "uncheckable": ["wk-news", "wk-trend", "overnight", "pead", "vixspike", "fadelotto", "nvda0dte", "tsla0dte", "tsla0dte-5x"],
            "weekly_r2_none": sum(1 for r in weekly["rows"] if r.get("r2") is None),
            "open": "账本：还开着的仓不进记分（goal 页面另列花的钱）；长历史：见第 3 步计数"}


# =====================================================================================================================
# steps 3-5: counts
# =====================================================================================================================
def counts(cache: dict) -> dict:
    cal = sorted(cache["days"])
    out = {"cache": {"days": len(cal), "from": cal[0], "to": cal[-1], "skipped_by_fetch": cache.get("skipped")}}
    per = {}
    dirty = {"close_le_0": 0, "high_le_0": 0, "entry_minute_missing_fallback": 0, "entry_late_minutes": {},
             "entry_none_within_5": 0, "exit_1530_missing_fallback": 0, "exit_fallback_minutes": [],
             "no_close_after_entry_booked_minus1": 0, f"stale_runs_ge_{STALE_RUN}": 0, "stale_runs_above_5c": 0,
             "zero_volume_bars": 0, "series_checked": 0, "exit_at_or_below_1c": 0}
    seen = set()
    for t in ("09:45", "10:00"):
        no_pick = no_series = 0
        for day in cal:
            sym = cache["days"][day]["pick"].get(t)
            if not sym:
                no_pick += 1
                continue
            arr = series_of(cache, sym)
            if not arr:
                no_series += 1
                continue
            c, h, v = arr
            e = SLOT[t]
            if c[e] is None:
                i0 = h_first(c, e)
                if i0 is None:
                    dirty["entry_none_within_5"] += 1
                else:
                    dirty["entry_minute_missing_fallback"] += 1
                    k = str(i0 - e)
                    dirty["entry_late_minutes"][k] = dirty["entry_late_minutes"].get(k, 0) + 1
            i0 = h_first(c, e)
            if i0 is not None:
                path = [i for i in range(i0 + 1, N) if c[i] is not None]
                if not path:
                    dirty["no_close_after_entry_booked_minus1"] += 1
                elif c[N - 1] is None:
                    dirty["exit_1530_missing_fallback"] += 1
                    dirty["exit_fallback_minutes"].append(N - 1 - path[-1])
                if path and c[path[-1]] <= 0.01:
                    dirty["exit_at_or_below_1c"] += 1
            if sym in seen:
                continue
            seen.add(sym)
            dirty["series_checked"] += 1
            dirty["close_le_0"] += sum(1 for x in c if x is not None and x <= 0)
            dirty["high_le_0"] += sum(1 for x in h if x is not None and x <= 0)
            if v:
                dirty["zero_volume_bars"] += sum(1 for i, x in enumerate(v) if x == 0 and c[i] is not None)
            run, prev = 0, None
            traded = [x for x in c if x is not None]
            for x in traded + [None]:
                if x is not None and x == prev:
                    run += 1
                else:
                    if run + 1 >= STALE_RUN and prev is not None:
                        dirty[f"stale_runs_ge_{STALE_RUN}"] += 1
                        dirty["stale_runs_above_5c"] += prev > 0.05
                    run, prev = 0, x
        per[t] = {"no_pick": no_pick, "no_series": no_series}
    fb = dirty.pop("exit_fallback_minutes")
    dirty["exit_fallback_minutes_median"] = statistics.median(fb) if fb else None
    dirty["exit_fallback_minutes_max"] = max(fb) if fb else None
    out["cache"]["per_entry"] = per
    out["dirty"] = dirty
    # step 4: signal days without a row, per saved file
    tr = load(TIMES_JSON)
    cal_t = [d for d in cal if tr["start"] <= d <= tr["end"]]
    rows_t = {}
    for r in tr["rows"]:
        rows_t.setdefault(r["t"], set()).add(r["day"])
    out["times"] = {"calendar_days": len(cal_t), "end": tr["end"],
                    "missing": {t: len(set(cal_t) - ds) for t, ds in sorted(rows_t.items())}}
    li = load(LINES_JSON)
    cal_l = [d for d in cal if li["start"] <= d <= li["end"]]
    out["lines"] = {}
    for u in sorted({r["und"] for r in li["rows"]}):
        mine = [r for r in li["rows"] if r["und"] == u]
        out["lines"][u] = {"calendar_days": len(cal_l), "rows": len(mine), "not_same_day": sum(1 for r in mine if r["dte"] != 0),
                           "missing": len(set(cal_l) - {r["day"] for r in mine})}
    zc = load(ZCOST_JSON)
    cal_z = [d for d in cal if zc["start"] <= d <= zc["end"]]
    out["zdte_cost"] = {"calendar_days": len(cal_z), "rows": len(zc["rows"]), "missing": len(set(cal_z) - {r["day"] for r in zc["rows"]}),
                        "no_0.3": sum(1 for r in zc["rows"] if "0.003" not in r["res"])}
    od = load(ODTE_JSON)
    key = "SPY|10:00|0.003|3|trend"
    days0 = {d for d, _ in od["trades"].get(key, [])}
    end0 = max(days0) if days0 else od["start"]
    cal_0 = [d for d in cal if od["start"] <= d <= end0]
    out["odte"] = {"calendar_days": len(cal_0), "trades": len(days0), "missing": len(set(cal_0) - days0), "days_used": od["days_used"]}
    # step 3: open / unfinished at the end of the data
    dip = load(DIP_JSON)
    out["open"] = {"dip_rows": len(dip["rows"]), "dip_without_d5": sum(1 for r in dip["rows"] if "d5" not in (r.get("res") or {})),
                   "dip_partial_field": len(dip.get("partial") or []) if isinstance(dip.get("partial"), list) else dip.get("partial"),
                   "weekly_rows": len(load(WEEKLY_JSON)["rows"]),
                   "weekly_r2_none": sum(1 for r in load(WEEKLY_JSON)["rows"] if r.get("r2") is None),
                   "ledger_stop_open_real_cost": load(LEDSTOP_JSON)["extras"]["open_cost"],
                   "zdte_no_close_after_entry": dirty["no_close_after_entry_booked_minus1"]}
    lf = load(LEDFILL_JSON)
    out["quotes"] = {m: {"fills": lf["fills"].get(m) if isinstance(lf["fills"], dict) else dict(lf["fills"]).get(m),
                         "quoted": c["n"]} for m, c in lf["costs"].items()}
    # does a report say how many days are missing? (searches the page for the count)
    md = (RES / "2026-12-05-near-check.md").read_text()
    out["times"]["near_check_mentions_missing"] = bool(re.search(r"缺\s*\d+\s*天", md))
    return out


# =====================================================================================================================
# inventory: every other place that charges a cost (no hand check)
# =====================================================================================================================
IN_SCOPE = {"robust.py", "research_zdte_cost.py", "research_zdte_lines.py", "research_zdte_times.py", "research_0dte.py",
            "research_near_timing.py", "research_near_sizing.py", "research_near_check.py", "research_near_fillcost.py",
            "research_zdte_cycle.py", "research_zdte_segments.py", "research_zdte_spike.py", "research_gap_scalp.py",
            "research_ledger_stop.py", "research_ledger_fillcost.py", "backtest.py", "research_evolve_persist.py",
            "research_evolve_replay.py", "research_evolve_knobs.py", "goal.py", "research_cost_audit.py"}
INV_RX = [re.compile(r"^\s*[A-Z][A-Z0-9_]*(COST|SLIP|FEE|SPREAD)[A-Z0-9_]*\s*(:[^=]+)?=\s*[-0-9.(\"]"),
          re.compile(r"extra_cost\s*=\s*[A-Za-z0-9_.]+\s*[,)]"),
          re.compile(r"\b(cost_of|out_of|with_cost|play_cost|out_px)\(")]


def inventory() -> dict:
    items = []
    for p in sorted((ROOT / "hero").glob("*.py")):
        if p.name in IN_SCOPE:
            continue
        for i, ln in enumerate(p.read_text().splitlines(), 1):
            if ln.lstrip().startswith("#"):
                continue
            if any(rx.search(ln) for rx in INV_RX):
                items.append({"file": f"hero/{p.name}", "line": i, "expr": ln.strip()[:160]})
    # robust.table prints "买卖再各多 5%" from EXTRA_COST whatever extra_cost the summaries were made with
    label = []
    for p in sorted((ROOT / "hero").glob("*.py")):
        txt = p.read_text().splitlines()
        for i, ln in enumerate(txt, 1):
            if "robust.table(" in ln:
                window = " ".join(txt[i - 1:i + 3])
                m = re.search(r"extra_cost\s*=\s*([A-Za-z0-9_.]+)", window)
                if m and m.group(1) not in ("EXTRA_COST", "robust.EXTRA_COST", "0.05"):
                    label.append({"file": f"hero/{p.name}", "line": i, "extra_cost": m.group(1)})
    return {"n": len(items), "files": len({x["file"] for x in items}), "items": items, "robust_table_label": label}


# =====================================================================================================================
# put together, read mechanically
# =====================================================================================================================
def compute() -> dict:
    cache = load(CACHE)
    sites = [site_A(), site_B1(cache), site_B2(cache), site_B3(), site_B4(cache), site_B5(cache)]
    sites += site_C(cache)
    sites += site_D(cache)
    sites.append(site_E())
    sites.append(site_F(cache))
    by = {s["id"]: s for s in sites}
    for s in sites:
        src = s.get("inherits")
        r = s["ratio"] if s.get("ratio") is not None else (by[src]["ratio"] if src and by.get(src) else None)
        s["ratio_used"] = r
        s["band"] = "不扣成本，无从比" if s["id"] == "C7" else h_band(r)
    extra = {"dip_ratio": by["F"]["dip"]["ratio"], "D2_ratio": by["D2"]["ratio"]}
    checked = [s for s in sites if s["band"] not in ("查不了", "不扣成本，无从比")]
    wrong = [s["id"] for s in checked if s["band"] == "单位错"]
    wide = [s["id"] for s in checked if s["band"] == "2–10 倍"]
    # 2x-10x: convention or error. Only these explanations exist; a site in the band without one is "没解释".
    why = {"B3": "口径：只量了不计成本也亏、拿到 15:30 的行；这些行没有限价止盈，代码和说法唯一的差别是「至少一分钱」，"
                 "便宜的合约卖出时 5% 不到一分钱，按一分钱扣（多扣，偏保守）。同一个函数在 B1 的全部笔上是 " + f"{by['B1']['ratio']:.2f}" + "。",
           "B4": "口径：同 B3（一分钱下限，只量了亏到 15:30 的行；时点越晚权利金越便宜，倍数越大）。09:45、10:00 用分钟价逐笔核过反推法。"}
    for s in sites:
        if s["band"] == "2–10 倍":
            s["why"] = why.get(s["id"], "没解释")
    overall = "单位错" if wrong else ("单位没混" if not wide else
                                    ("没有单位错；2–10 倍的点都是口径" if all(why.get(i) for i in wide) else "有 2–10 倍的点没解释"))
    corrected = {}
    if "D1" in wrong:
        d = by["D1"]
        corrected["D1"] = {"report": "research/2026-12-09-ledger-fillcost.md · spy0dte-near 换到实测成本的平均",
                           "saved": d["headline_saved"], "said_cost_exact": d["means_rebuilt"]["said"],
                           "code_convention_exact": d["means_rebuilt"]["code_exact"], "rows": d["n"]}
    for cid in ("C3", "C4", "C5", "C6"):
        if cid in wrong:
            corrected[cid] = {t: {"interp": by[cid]["per_time"][t]["interp"], "said": by[cid]["per_time"][t]["said"]}
                              for t in ("09:45", "10:00")}
    measured = {"near_12_07_c": load(NEARFILL_JSON)["c"],
                "ledger_12_09": {m: c["c"] for m, c in load(LEDFILL_JSON)["costs"].items()},
                "families_12_09": {m: c["c"] for m, c in load(LEDFILL_JSON)["families"].items()},
                "replays_charge": {"0dte 5% 档": 0.05, "0dte / 周 / 隔夜 / 财报 10% 档": 0.10, "robust 多付": 0.05,
                                   "near 插值": 0.0054, "spike/cycle 插值": 0.006, "正股引擎": 0.0005}}
    return r6({"generated": "2026-12-15", "question": "回测里成本的单位有没有混",
               "reading": "比 = 实际扣的 ÷ 报告说扣的（每 $1 平均对不计成本少了多少，按能从盘上重建的全部笔加总）；≥10 或 ≤0.1（含 0 和负）→ 单位错；全部在 0.5–2 → 单位没混；其余列出是口径还是错",
               "sites": sites, "overall": overall, "wrong": wrong, "wide": wide, "corrected": corrected, "extra": extra,
               "counts": counts(cache), "inventory": inventory(), "measured": measured})


# =====================================================================================================================
# report
# =====================================================================================================================
def pct(x, d=1):
    return "—" if x is None else f"{x * 100:+.{d}f}%"


def num(x, d=2):
    return "—" if x is None else f"{x:.{d}f}"


def example_text(s: dict) -> str:
    e = s.get("example")
    i = s["id"]
    if i == "A":
        return (f"r = {e['r']:+.4f}（不计成本）→ 手算 {(1 + e['r']):.4f}×0.95÷1.05−1 = {e['hand']:+.4f}，函数 {e['function']:+.4f}；"
                f"每 $1 买多付 {e['buy_per1']:.3f}、卖少拿 {e['sell_per1']:.4f}")
    if i == "B1" and e:
        return (f"{e['day']} {e['t']} {e['sym']}：{e['entry_at']} 收 ${e['entry_close']:.2f}、卖在 ${e['exit_close']:.2f}；"
                f"买多付 ${e['buy_charged']:.4f}（说 ${e['buy_said']:.4f}）、卖少拿 ${e['sell_charged']:.4f}（说 ${e['sell_said']:.4f}）"
                f"→ 这笔 ×{num(e['ratio_dollars'])}；每 $1：不计 {e['per1_free']:+.4f}、代码 {e['per1_code']:+.4f}（存的 {e['saved_5']:+.4f}）、照说的 {e['per1_said']:+.4f}")
    if i == "B5" and e:
        return (f"{e['day']} {e['sym']}：买 ${e['entry_close']:.2f} 多付 ${e['buy_charged']:.3f}（说 ${e['buy_said']:.3f}），"
                f"15:30 卖 ${e['exit_close']:.2f} 少拿 ${e['sell_charged']:.3f}（说 ${e['sell_said']:.3f}）；手算 {e['per1_hand']:+.4f} = 存的 {e['per1_saved']:+.4f}")
    if i == "B2":
        lv = s["levels"]
        return "；".join(f"{k}：{v['match']}/{v['n']} 笔和存的一致，比 {num(v['ratio'])}" for k, v in lv.items())
    if i in ("B3", "B4"):
        part = s.get("per_und") or s.get("per_time")
        out = "不计成本也亏、两档都拿到 15:30 的行：" + "；".join(f"{k} {v['n']} 行 ×{num(v['ratio'])}" for k, v in part.items())
        if s.get("proxy_check"):
            out += "。反推法对分钟价逐笔：" + "；".join(f"{t} 反推 ×{num(v['implied_ratio'])}、逐笔 ×{num(v['exact_ratio'])}（混进 {v['trailed_in_subset']} 笔回撤卖出）"
                                         for t, v in s["proxy_check"].items())
        return out
    if i == "C1":
        h = s["headline"]
        return f"重算 10:00 {pct(h['10:00']['mean5'])}（{h['10:00']['n']} 天）、09:45 {pct(h['09:45']['mean5'])}；成本同 B1"
    if i in ("C3", "C4", "C5", "C6"):
        p = s["per_time"]
        return "；".join(f"{t}：插值 {pct(p[t]['interp'])}，照说的成本逐笔重放 {pct(p[t]['said'])}（按代码约定 {pct(p[t]['code_exact'])}），{p[t]['n']} 笔 ×{num(p[t]['ratio'])}"
                        for t in ("10:00", "09:45"))
    if i == "C8":
        return "盘上没有逐笔，按代码：每笔扣 0.0002 一次 = 说的来回 0.02%"
    if i == "D1":
        m = s["means_rebuilt"]
        return (f"c = {s['c']:.4%}：函数和手算 {s['function_match']}/{s['function_n']} 一致，{s['n_rows']} 行平均 {pct(s['headline_hand'])}（存的 {pct(s['headline_saved'])}）；"
                f"能从分钟价重建的 {s['n']} 行：换算 {pct(m['conv'])}，照说的 c 逐笔重放 {pct(m['said'])}（按代码约定 {pct(m['code_exact'])}）；"
                f"3 倍止盈的 {s['take_rows']} 行每行多出 {pct(s['take_gain_per_row'])}")
    if i == "D2" and e:
        return f"{e['day']} 买价 ${e['bid']:.2f}、卖价 ${e['ask']:.2f} → ({e['ask']:.2f}−{e['bid']:.2f})/2 ÷ {e['mid']:.3f} = {e['half_spread']:.4%}，存的 {num(s['saved'], 5)}"
    if i == "D3":
        k10 = sum("10%" in (v or "") for v in s["labels"].values())
        return (f"{len(s['labels'])} 种做法的「回测成本」标签（各 10% 的 {k10} 种、各 5% 的 {len(s['labels']) - k10} 种）"
                f"和 goal.PRIORS 的写法对不上的：{('、'.join(s['label_bad']) or '没有')}；PRIORS 对代码见 F")
    if i == "E" and e:
        return (f"{e['day']}：卖 {', '.join(f'{k} {v:.2f}' for k, v in e['sells'].items())}、买 {', '.join(f'{k} {v:.2f}' for k, v in e['buys'].items())}，"
                f"换手 {e['turnover']:.2f} → 扣 {e['charged']:.4%}（= 0.05% × 单边成交额 {e['traded_one_side_per_1']:.2f}）；"
                f"{s['days']} 天逐日手算和 series 最大差 {s['max_abs_diff_vs_series']:.1e}；3 倍补丁误差 {s['patch_3x_max_err']:.1e}；换参数 1.6×0.0005 = {s['switch_cost_hand']:.4f} = 代码 {s['switch_cost_code']}")
    if i == "F":
        d, mm = s["dip"], s["minmove_spy"]
        return (f"键「{s['cost_key']}」= B1 的 5% 档；标签和代码对不上的 PRIORS：{('、'.join(s['label_mismatch']) or '没有')}；"
                f"dip-week 5%/10% 两档同一出场（{d['rows']} 个）反推每边 {pct(d['implied_s'], 2)}（×{num(d['ratio'])}）；"
                f"minmove SPY 10:00 0.3% 按 10%：{mm['match']}/{mm['n']} 笔和存的一致")
    return "—"


def markdown(rep: dict) -> str:
    S = {s["id"]: s for s in rep["sites"]}
    c = rep["counts"]
    L = [f"# 回测里成本的单位有没有混（每日实验 10，线索）2026-12-15", "",
         "**探索档，线索。**只核对，不改任何旧报告、旧脚本、`config/`。题目和读法今晚先写死（`notes/experiments.md` 待做 22），照做没有改。"
         "起因：别人的复现包把半个价差按真实的 1/100 扣了两年；另一个公开框架把一个佣金参数从「扣一次」改成了「进出各扣一次」。我们所有「薄、看成本」的结论都靠成本按报告写的单位扣。", "",
         "## 结论", "",
         f"- **按读法：{rep['overall']}。**" + (f"单位错的点：{'、'.join(rep['wrong'])}。" if rep["wrong"] else "")
         + (f"2–10 倍的点：{'、'.join(rep['wide'])}。" if rep["wide"] else ""),
         "- 比 = 代码实际扣掉的 ÷ 报告说扣的。两边都用「每 $1 平均比不计成本少了多少」量（正股引擎用每 $1 本金每天），"
         "按每个点能从盘上文件重建的全部笔加总；「报告说的」= 买价和每一个卖价（限价止盈也算）都按写的百分比、不设一分钱下限。"
         "≥10 或 ≤0.1（0 和负数也算）→ 单位错；全部在 0.5–2 → 单位没混；其余列出。", ""]
    if rep["corrected"]:
        L += ["### 按说的成本重算的数（旧报告不动）", ""]
        for k, v in rep["corrected"].items():
            if k == "D1":
                L.append(f"- {v['report']}：存的 {pct(v['saved'])}；照报告说的「每边 c」逐笔重放（{v['rows']} 行）{pct(v['said_cost_exact'])}，"
                         f"按代码的约定（一分钱下限、3 倍限价不扣卖出）重放 {pct(v['code_convention_exact'])}。")
            else:
                L.append(f"- {k}：" + "；".join(f"{t} 插值 {pct(x['interp'])} → 照说的 {pct(x['said'])}" for t, x in v.items()))
        L.append("")
    for sid in rep["wide"]:
        L.append(f"- {sid}（×{num(S[sid]['ratio_used'])}）：{S[sid].get('why')}")
    if rep["wide"]:
        L.append("")
    L += ["## 六组逐点", "",
          "| 点 | 位置 | 代码怎么扣（一条式子） | 手算的例子 | 比 | 一次 / 两次 | 数据结束还开着的 | 判读 |", "|---|---|---|---|---|---|---|---|"]
    for s in rep["sites"]:
        r = s.get("ratio_used")
        rtxt = num(r) if r is not None else "—"
        if s.get("inherits") and s.get("ratio") is None and r is not None:
            rtxt += f"（同 {s['inherits']}）"
        if s["id"] in ("C3", "C4", "C5", "C6") and s.get("ratio_both"):
            rtxt = "10:00 " + num(s["ratio_both"][0]) + " / 09:45 " + num(s["ratio_both"][1])
        L.append(f"| {s['id']} | `{s['where']}` | {s['formula']} | {example_text(s)} | {rtxt} | {s['times']} | {s['open']} | {s['band']} |")
    b1, b4, d1, b5, c3 = S["B1"], S["B4"], S["D1"], S["B5"], S["C3"]
    bk = b1["by_kind"]
    L += ["", "几处说明：", "",
          f"- B1：zdte-times 存的 09:45、10:00 两行，用分钟缓存逐笔重放 {b1['n']} 笔，{b1['match']} 笔和存的结果一致（不一致 {b1['mismatch']}，合约对不上 {b1['sym_diff']}）；"
          f"函数本身抽 {b1['function_sample'][1]} 笔，{b1['function_sample'][0]} 笔和手算一致。整体 ×{num(b1['ratio'])} 是两个方向相反的约定抵出来的："
          f"不计成本也亏、拿到 15:30 的 {bk['hold_loss']['n']} 笔 ×{num(bk['hold_loss']['ratio'])}（一分钱下限：{b1['floor_trades']} 笔买或卖的 5% 不到一分钱，多扣）；"
          f"碰到 3 倍的 {bk['take']['n']} 笔 ×{num(bk['take']['ratio'])}（3 倍那一半按限价、不扣卖出，少扣）；其余 {bk['other']['n']} 笔 ×{num(bk['other']['ratio'])}。"
          "`side()` 的 docstring 和 12-10 spike 页写了「至少一分钱」，near-check、zdte-times 页只写「买卖各 5%」。",
          f"- B5：10-05 的 0dte 存档 {b5['saved_days']} 笔，能从缓存对上合约的 {b5['match'] + b5['mismatch']} 笔里 {b5['match']} 笔手算一致、{b5['mismatch']} 笔不一致"
          f"（其中合约不同 {b5['mismatch_other_contract']} 笔，其余没查出原因，可能是 10-05 和 12-09 两次取到的分钟线不一样；不一致的不进比）。×{num(b5['ratio'])} 几乎全是限价止盈不扣 10% 卖出——docstring 写明了「the limit fills at its price」。",
          f"- C3–C6 的插值都比照说的成本逐笔重放多出 0.4–0.6 个点（插值偏乐观一点，比在 0.65–0.77）。另外按代码自己的「至少一分钱」在每边 0.5–0.6% 重放，"
          f"near 10:00 是 {pct(c3['per_time']['10:00']['code_exact'])}、09:45 {pct(c3['per_time']['09:45']['code_exact'])}：每边 0.5% 时一分钱下限比 0.5% 大，"
          "「薄正」的正负取决于每一边是不是至少扣一分钱（12-07 near-500 的 10 笔报价里 5 笔价差就是一分钱，那时半个价差只有半分钱，一分钱下限是实测的 2 倍）。只描述，是线索。",
          f"- D1 的换算公式除以 (1−c0)，等于假定每一笔都付过卖出成本；存的 5% 结果里 3 倍限价那一半没付过，换算时这部分被「退」了一笔没付过的钱，"
          f"所以 3 倍止盈的行被抬高（每行平均 {pct(d1['take_gain_per_row'])}）；同时一分钱下限多扣的那部分换算时只按 5% 退回，方向相反，两边抵掉大半。"
          f"结果：存的 {pct(d1['headline_saved'])}，照说的 c 逐笔重放 {pct(d1['means_rebuilt']['said'])}，比 ×{num(d1['ratio'])}，在 2 倍以内。",
          "- A 的 `table()` 表头的「买卖再各多 5%」写死在 `EXTRA_COST` 上，不看传进来的 `extra_cost`；本组用到的地方都是默认 5% 或自己另写了表头，标签和扣的一致。"
          "范围外把 `extra_cost` 改了又调用 `table()` 的见下面清单（标签会说 5%，实际不是）。只描述，不改 `robust.py`："
          "如果要加量级检查，可以在 `table()` 里用 summary 自己带的 `extra_cost` 写表头，并在 `with_cost` 遇到 s ≥ 0.5 时报错。",
          f"- C8（缺口小单）用的 `robust.table` 在 SPY 正股的单笔上也按各 5% 扣（表头也写 5%，所以比是 1），这是期权尺度的压力；该页结论本来就「不成立」，不受影响。",
          "- E：`Σ|w今−w昨|` 把卖旧的、买新的各算一边，每边 0.05%，和「每单位换手 0.05%」「成本按 0.05%」同一个意思；第一天从空仓买进扣一次，数据结束时不卖、不扣。", ""]
    L += ["## 实测的半个价差 vs 回放扣的", "",
          "| 来源 | 每边 |", "|---|---|",
          f"| 12-07 near 两本买入，半个价差中位数 | {rep['measured']['near_12_07_c']:.2%} |"]
    for m, v in sorted(rep["measured"]["ledger_12_09"].items(), key=lambda kv: kv[1]):
        L.append(f"| 12-09 `{m}` | {v:.2%} |")
    for m, v in rep["measured"]["families_12_09"].items():
        L.append(f"| 12-09 {m} | {v:.2%} |")
    for m, v in rep["measured"]["replays_charge"].items():
        L.append(f"| 回放扣的：{m} | {v:.2%} |")
    L += ["", "SPY 当天到期实测每边约 0.4–0.6%，回放的「各 5%」是它的 8–10 倍、「各 10%」是 15–25 倍——这是事先挑的压力档，报告里都写明了，"
          "不是单位混。周期权（wk 三本）实测 2.5–8%，各 10% 只比它大 1–4 倍。", ""]
    inv = rep["inventory"]
    L += ["## 范围外：只列清单，不手算", "",
          f"`hero/` 里六组以外，带成本的表达式 {inv['n']} 处、{inv['files']} 个文件（文件、行、表达式全在 json 的 `inventory.items`）。"
          + (f"其中把 `extra_cost` 改了又直接进 `robust.table` 的 {len(inv['robust_table_label'])} 处："
             + "、".join(f"`{x['file']}:{x['line']}`（{x['extra_cost']}）" for x in inv["robust_table_label"]) + "——表头会写「各多 5%」，实际扣的是括号里的数。" if inv["robust_table_label"] else ""), ""]
    d, t, o = c["dirty"], c["times"], c["open"]
    L += ["## 第 3–5 步：只计数", "",
          f"- **数据结束还开着的**：当天到期的回放都在 15:30 平，没有开着的；但买入后到 15:30 再没有一分钟成交的记 −100%（{d['no_close_after_entry_booked_minus1']} 笔），不是丢掉。"
          f"dip-week 长历史 {o['dip_rows']} 行里没有 5 天出场的 {o['dip_without_d5']} 行（到期没走完），PRIORS 读 `trail2` / `d5` / `take2` 时这些行**悄悄不算**。"
          f"周期权 {o['weekly_rows']} 行里 `r2` 为空 {o['weekly_r2_none']} 行（PRIORS 照样读进去，robust 会丢掉空值）。"
          f"账本：还开着的真单不进记分（ledger-stop 写明了）："
          + "、".join(f"`{m}` ${v:,.0f}" for m, v in o["ledger_stop_open_real_cost"].items()) + "。正股引擎：数据结束时的持仓不扣卖出成本。",
          f"- **有信号、没合约 / 没成交的日子**：分钟缓存 {c['cache']['days']} 天（{c['cache']['from']} 到 {c['cache']['to']}），抓取时跳过 "
          + "、".join(f"{k} {v}" for k, v in (c['cache']['skipped_by_fetch'] or {}).items()) + "；"
          f"09:45 没挑到合约 {c['cache']['per_entry']['09:45']['no_pick']} 天、10:00 {c['cache']['per_entry']['10:00']['no_pick']} 天；挑到了但 5 分钟内没成交 {d['entry_none_within_5']} 次。"
          f"zdte-times（{t['calendar_days']} 个交易日，到 {t['end']}）每个时点缺的天数："
          + "、".join(f"{k} {v}" for k, v in t["missing"].items()) + f"；near-check 页面{'写了' if t['near_check_mentions_missing'] else '没写'}缺几天。"
          + "zdte-lines：" + "；".join(f"{u} {v['rows']} 行，不是当天到期 {v['not_same_day']} 行（判读时不用）、缺 {v['missing']} 天" for u, v in c["lines"].items())
          + f"。10-20 zdte-cost：{c['zdte_cost']['rows']} 行，缺 {c['zdte_cost']['missing']} 天。0dte（10-05）SPY 10:00 0.3% 顺势：{c['odte']['trades']} 笔，缺 {c['odte']['missing']} 天。"
          + "带报价的买入（12-09）：" + "、".join(f"`{m}` {v['quoted']}/{v['fills']}" for m, v in c["quotes"].items() if v["fills"]) + "（带报价 / 成交）。",
          f"- **分钟价的脏行**（{d['series_checked']} 张合约）：收盘价 ≤ 0 的 {d['close_le_0']} 根、最高价 ≤ 0 的 {d['high_le_0']} 根；"
          f"进场那一分钟没成交、往后挪 {d['entry_minute_missing_fallback']} 次（挪几分钟：{d['entry_late_minutes']}）；"
          f"15:30 那一分钟没成交、改用更早的最后一笔 {d['exit_1530_missing_fallback']} 次（中位早 {d['exit_fallback_minutes_median']} 分钟、最多 {d['exit_fallback_minutes_max']}）；"
          f"最后一笔 ≤ $0.01 的 {d['exit_at_or_below_1c']} 笔（这时卖出被一分钱下限扣成 0）；同一收盘价连着 ≥{STALE_RUN} 个成交分钟的 {d[f'stale_runs_ge_{STALE_RUN}']} 段（其中价格高于 $0.05 的 {d['stale_runs_above_5c']} 段）；"
          f"有价但成交量为 0 的 {d['zero_volume_bars']} 根。", ""]
    L += ["## 不足", "",
          "1. **只核了能从盘上重建的笔。**QQQ、IWM、NVDA、TSLA 和周期权、隔夜、财报、跳空彩票的长历史，盘上没有价格，只能读代码常数、"
          "或用存下的两档结果反推（B3、F 的 dip-week）；" + "、".join(S["F"]["uncheckable"]) + " 的金额没有逐笔手算。",
          "2. **比是按「每 $1 平均」加总的**，单笔的比可以很大：几分钱的合约上，一分钱下限让单边扣到 20%–100%。按金额加总后被大单冲淡。",
          "3. **反推法（B3、B4）只用不计成本也亏的行**，碰到 2 倍 / 3 倍线的行没有进比，所以 B3、B4 的比是「亏到收尾」那一类的，正好是一分钱下限最咬的那一类；"
          "整体要看 B1。照实写：反推法第一版用的是「不计成本时每 $1 在 −1 到 +1 之间」，把翻倍后回撤卖出的也放了进去（那些行两档的卖点不一样），"
          "在 09:45、10:00 上和分钟价逐笔对不上（10:00 反推 2.26、逐笔 1.25），算出来之后、下判读之前改成「亏的行」；改了以后 B3 从 1.98 变成 3.05、B4 从 2.50 变成 3.68，往不利的方向变，判读的线没动。",
          "4. **插值（C3–C6）本身是近似**，报告都写明了；这里的比量的是近似和照说的成本逐笔重放差多少，不是单位。",
          "5. **E 只手算了一组参数、40 天**；324 组的其余部分靠 `series` 与 `backtest.run` 同一个循环（persist 的自测已核过）。",
          "6. 读法是今晚先写的；「比」怎么量（每 $1 平均、按全部能重建的笔加总、限价止盈也按说的扣）是我在算之前定的操作化，写在这页开头，没有看了结果再改。", "",
          "重跑：`python3 -m hero.research_cost_audit`；`--check` 重算并和本页的 json 逐数比对；`--selftest` 手算的小例子。"]
    return "\n".join(L) + "\n"


# =====================================================================================================================
# self-test: tiny cases worked out by hand
# =====================================================================================================================
def selftest() -> int:
    fails = 0

    def ok(name, cond):
        nonlocal fails
        print(("ok   " if cond else "FAIL ") + name)
        fails += not cond

    # 1. premium $1.00, 5% each side: buy 1.00 * 1.05 = 1.05; sold at $2.00: 2.00 * 0.95 = 1.90;
    #    per $1 = 1.90 / 1.05 - 1 = 0.809524 (by hand: 1.90/1.05 = 1.8095238)
    ok("1 pure 5%: buy 1.05, sell 1.90, per $1 +0.809524",
       abs(h_buy(1.0, 0.05, False) - 1.05) < 1e-12 and abs(h_sell(2.0, 0.05, False) - 1.90) < 1e-12
       and abs(h_sell(2.0, 0.05, False) / h_buy(1.0, 0.05, False) - 1 - 0.8095238095) < 1e-9)
    # 2. robust.with_cost(1.0, 0.05) is the same trade: (1 + 1.0) * 0.95 / 1.05 - 1 = 0.809524
    ok("2 robust.with_cost(1.0, 0.05) = +0.809524", abs(ut_with_cost(1.0, 0.05) - 0.8095238095) < 1e-9)
    # 3. one-cent floor: premium $0.10 at 5% -> 5% is half a cent, so the code pays $0.01: buy $0.11 (said $0.105);
    #    sold at $0.02 -> the code takes $0.01 off: $0.01 (said $0.019). per $1: 0.01/0.11 - 1 = -0.909091,
    #    said 0.019/0.105 - 1 = -0.819048
    ok("3 cent floor: code -0.909091, said -0.819048, side() agrees",
       abs(h_sell(0.02, 0.05, True) / h_buy(0.10, 0.05, True) - 1 + 0.9090909) < 1e-6
       and abs(h_sell(0.02, 0.05, False) / h_buy(0.10, 0.05, False) - 1 + 0.8190476) < 1e-6
       and abs(ut_side(0.10, 0.05, +1) - 0.11) < 1e-12 and abs(ut_side(0.02, 0.05, -1) - 0.01) < 1e-12)
    # 4. the near rule on a hand path: bought at $1.00 at 10:00 -> cost $1.05; a close of $3.20 >= 3 x 1.05 = 3.15:
    #    the 3x half books +2.0 (limit, no sell cost; said: 3 x 0.95 - 1 = +1.85); doubled (>= 2.10), best 3.20,
    #    then $1.90 <= 0.6 x 3.20 = 1.92: trail sold at 1.90 x 0.95 = 1.805 -> 1.805/1.05 - 1 = +0.719048;
    #    live = (2.0 + 0.719048) / 2 = +1.359524; said = (1.85 + 0.719048) / 2 = +1.284524
    c = [None] * N
    c[SLOT["10:00"]], c[SLOT["10:30"]], c[SLOT["11:00"]], c[SLOT["15:30"]] = 1.00, 3.20, 1.90, 1.00
    a = h_play(c, SLOT["10:00"], 0.05, 0.05)
    b = h_play(c, SLOT["10:00"], 0.05, 0.05, floor=False, take_pays=True)
    got = ut_play_cost(c, "10:00", 0.05, 0.05)
    ok("4 near rule: live +1.359524 (play_cost agrees), said +1.284524",
       abs(a["live"] - 1.3595238) < 1e-6 and abs(b["live"] - 1.2845238) < 1e-6 and abs(got["take3_trail"] - 1.3595) < 1e-4)
    # 5. no close after the entry: booked -1.0 (not dropped)
    c2 = [None] * N
    c2[SLOT["10:02"]] = 0.50
    ok("5 entry 2 minutes late, nothing after it: -1.0", h_play(c2, SLOT["10:00"], 0.05, 0.05)["live"] == -1.0
       and h_play(c2, SLOT["10:00"], 0.05, 0.05)["at"] == "10:02")
    # 6. restating r = 0 at 5% to no cost: (1 + 0) x 1.05 / 0.95 - 1 = +0.105263; the ledger's move() agrees
    ok("6 move(0, 0.05, 0) = +0.105263", abs(h_move(0.0, 0.05, 0.0) - 0.1052632) < 1e-6 and abs(ut_move(0.0, 0.05, 0.0) - 0.1052632) < 1e-6)
    # 7. turnover: {A .4, B .4} -> {A .4, C .4}: sell B .4 + buy C .4 = 0.8; at 0.0005 a unit: 0.0004
    ok("7 turnover 0.8, cost 0.0004", abs(h_turnover({"A": .4, "B": .4}, {"A": .4, "C": .4}) - 0.8) < 1e-12
       and abs(ut_backtest_cost() * 0.8 - 0.0004) < 1e-15)
    # 8. straight line: r0 +0.10, r5 -0.05, c 0.0054 -> 0.10 + 0.108 x (-0.15) = +0.0838
    ok("8 interpolation +0.0838", abs(h_interp(0.10, -0.05, 0.0054) - 0.0838) < 1e-12)
    # 9. the reading: 1.0 inside 2x; 3 and 0.4 between; 12, 0.05 and -0.2 a unit error
    ok("9 bands", [h_band(x) for x in (1.0, 3.0, 0.4, 12.0, 0.05, -0.2, None)]
       == ["2 倍以内", "2–10 倍", "2–10 倍", "单位错", "单位错", "单位错", "查不了"])
    # 10. implied side from two levels: 5% vs 10% gives q = (0.95/1.05)/(0.90/1.10) = 1.105820 -> s = 0.05
    q = (0.95 / 1.05) / (0.90 / 1.10)
    ok("10 implied side 0.05 from q 1.105820", abs(h_implied_side(q, 2.0) - 0.05) < 1e-9)
    # 11. research_0dte on a hand path: close $0.50 -> cost 0.55; a high of $1.65 >= 3 x 0.55 = 1.65 -> +2;
    #     without it, last close $0.30 -> 0.30 - 0.03 = 0.27 -> 0.27/0.55 - 1 = -0.509091
    c3, h3 = [None] * N, [None] * N
    c3[SLOT["10:00"]], h3[SLOT["10:00"]] = 0.50, 0.50
    c3[SLOT["14:00"]], h3[SLOT["14:00"]] = 0.30, 0.31
    ok("11 0dte trade: -0.509091 without the take", abs(h_trade0(c3, h3, SLOT["10:00"]) + 0.5090909) < 1e-6)
    h3[SLOT["14:00"]] = 1.66
    ok("11b 0dte trade: +2 when a high reaches 3x", h_trade0(c3, h3, SLOT["10:00"]) == 2)
    print("selftest:", "PASS" if not fails else f"{fails} FAIL")
    return 1 if fails else 0


def check() -> int:
    path = RES / f"{NAME}.json"
    old = json.loads(path.read_text())
    new = json.loads(json.dumps(compute()))
    bad = []

    def walk(a, b, at):
        if isinstance(a, dict) and isinstance(b, dict):
            for k in set(a) | set(b):
                walk(a.get(k), b.get(k), f"{at}.{k}")
        elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            for i, (x, y) in enumerate(zip(a, b)):
                walk(x, y, f"{at}[{i}]")
        elif isinstance(a, float) and isinstance(b, (int, float)):
            if abs(a - b) > 1e-6:
                bad.append(at)
        elif a != b:
            bad.append(at)
    walk(old, new, "$")
    md_same = (RES / f"{NAME}.md").read_text() == markdown(new)
    print(f"check: {len(bad)} numbers differ" + (": " + ", ".join(bad[:10]) if bad else "") + f"; md {'same' if md_same else 'DIFFERS'}")
    return 0 if not bad and md_same else 1


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    if "--check" in argv:
        return check()
    rep = compute()
    (RES / f"{NAME}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n")
    (RES / f"{NAME}.md").write_text(markdown(json.loads(json.dumps(rep))))
    print(f"wrote research/{NAME}.md and .json: {rep['overall']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
