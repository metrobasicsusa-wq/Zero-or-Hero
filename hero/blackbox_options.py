"""The black-box test-taker's $500 account with single-leg options at estimated prices (user 2026-11-30: 「有期权吗」
「做吧，先用估算价跑」). Rules written before the run: research/blackbox/portfolio-500-options/README.md.

Same game as hero.blackbox_portfolio (fresh tool-free chat each month, anonymous pool, next-close fills), plus bought
calls and puts of 1-3 months on any pool name. Option prices are Black-Scholes estimates (the README fixes the volatility
rule); the stock moves are real.

    python -m hero.blackbox_options run claude-fable-5-2
    python -m hero.blackbox_options report
"""

from __future__ import annotations

import json
import math
import random
import sys

from hero import blackbox as bb
from hero import blackbox_portfolio as bp

DIR = bb.DIR / "portfolio-500-options"
RATE, PREMIUM, OPT_COST, STOCK_COST, MAX_POS = 0.04, 1.10, 0.05, bp.COST, 10
MONTHS = {1: 21, 2: 42, 3: 63}

RULES = """You manage a small personal account. About once a month you look at your account and at a pool of US stocks
and ETFs, and decide what to hold until the next look. Names and dates are hidden (the date your environment shows is
NOT the date of this exercise) and price levels are removed; ids are reshuffled every time.
You can buy stocks/ETFs from the pool, and you can BUY single-leg options on any pool name: a call or a put, expiring in
1, 2 or 3 months, strike given as % away from today's price (e.g. +5 = 5% above, -10 = 10% below; -30..+30). No spreads,
no selling options, no shorting, no borrowing. At most 10 positions in total. Whatever you do not use stays in cash.
Stock orders fill at the next trading day's close and cost 0.1% each way; options fill at the next close at a price
about 5% worse than fair each way and expire into cash at their intrinsic value.
Each pool row ends with two numbers: the rough cost of a 1-month and a 3-month at-the-money call, in % of the stock price.
Option positions you already hold are listed as O1, O2...; list the ones you want to keep in "keep" - the rest are sold.

Answer with ONE JSON line and nothing else:
{"stocks": {"A012": 0.30}, "options": [{"id": "A044", "type": "call", "months": 3, "strike_pct": 5, "weight": 0.10}], "keep": ["O1"], "reason": "one sentence", "guess_year": 2021}
(stock weights are fractions of the whole account; an option's weight is the fraction of the account spent on its
premium; stocks plus new option premiums plus kept options must not exceed 1; guess_year is not scored).
"""


# ---------------------------------------------------------------- estimated prices

def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs(s: float, k: float, t: float, v: float, kind: str) -> float:
    if t <= 0 or v <= 0:
        return max(s - k, 0.0) if kind == "C" else max(k - s, 0.0)
    d1 = (math.log(s / k) + (RATE + v * v / 2) * t) / (v * math.sqrt(t))
    d2 = d1 - v * math.sqrt(t)
    if kind == "C":
        return s * _ncdf(d1) - k * math.exp(-RATE * t) * _ncdf(d2)
    return k * math.exp(-RATE * t) * _ncdf(-d2) - s * _ncdf(-d1)


def atm_vol(c: list[float], i: int, vix: float) -> float:
    return max(PREMIUM * (0.5 * bb._vol(c, i, 20) + 0.5 * bb._vol(c, i, 60)), 0.9 * vix / 100)


def skewed(atm: float, m: float) -> float:
    v = atm * (1 + (1 - m)) if m < 1 else atm * (1 - 0.5 * (m - 1))
    return max(v, 0.05)


class Market:
    """Closes on the SPY session calendar, and estimated option prices on them."""

    def __init__(self, data: dict[str, bb.Series], days: list[str]):
        self.data, self.days = data, days
        self.at = {d: k for k, d in enumerate(days)}

    def close(self, sym: str, k: int) -> float:
        s = self.data[sym]
        return s.c[s.index_on_or_before(self.days[min(k, len(self.days) - 1)])]

    def vix(self, k: int) -> float:
        v = self.data["VIX"]
        return v.c[v.index_on_or_before(self.days[k])]

    def option(self, sym: str, kind: str, strike: float, exp_k: int, k: int) -> float:
        s = self.close(sym, k)
        left = exp_k - k
        if left <= 0:
            return max(s - strike, 0.0) if kind == "C" else max(strike - s, 0.0)
        ser = self.data[sym]
        i = ser.index_on_or_before(self.days[k])
        v = skewed(atm_vol(ser.c, i, self.vix(k)), strike / s)
        return bs(s, strike, left / 252, v, kind)


# ---------------------------------------------------------------- the account

class OptAccount:
    def __init__(self, cash: float = bp.CASH):
        self.cash, self.shares, self.cost = cash, {}, {}
        self.opts: list[dict] = []
        self.next_oid = 1
        self.ledger: list[dict] = []          # every option trade: buy / sell / expire with cash flow

    def stock_value(self, m: Market, k: int) -> float:
        return sum(n * m.close(s, k) for s, n in self.shares.items())

    def opt_value(self, m: Market, k: int, o: dict) -> float:
        return o["qty"] * m.option(o["sym"], o["kind"], o["strike"], o["exp"], k)

    def value(self, m: Market, k: int) -> float:
        return self.cash + self.stock_value(m, k) + sum(self.opt_value(m, k, o) for o in self.opts)

    def settle(self, m: Market, k: int) -> None:
        """Options whose expiry session is today or earlier turn into cash at intrinsic value."""
        keep = []
        for o in self.opts:
            if o["exp"] <= k:
                cash = self.opt_value(m, o["exp"], o)
                self.cash += cash
                self.ledger.append({"k": o["exp"], "oid": o["oid"], "sym": o["sym"], "what": "expire", "cash": cash})
            else:
                keep.append(o)
        self.opts = keep

    def apply(self, m: Market, k: int, stocks: dict[str, float], keep: set[str], new: list[dict]) -> None:
        self.settle(m, k)
        for o in [o for o in self.opts if o["oid"] not in keep]:
            cash = self.opt_value(m, k, o) * (1 - OPT_COST)
            self.cash += cash
            self.ledger.append({"k": k, "oid": o["oid"], "sym": o["sym"], "what": "sell", "cash": cash})
        self.opts = [o for o in self.opts if o["oid"] in keep]
        total = self.value(m, k)
        kept = sum(self.opt_value(m, k, o) for o in self.opts) / total if total else 0.0
        want = sum(stocks.values()) + sum(x["weight"] for x in new)
        room = max(0.0, 1 - kept)
        if want > room and want > 0:
            f = room / want
            stocks = {s: w * f for s, w in stocks.items()}
            new = [{**x, "weight": x["weight"] * f} for x in new]
        slots = MAX_POS - len(self.opts)
        ranked = sorted([("s", s, w) for s, w in stocks.items()] + [("o", j, x["weight"]) for j, x in enumerate(new)],
                        key=lambda r: -r[2])[:max(slots, 0)]
        stocks = {r[1]: r[2] for r in ranked if r[0] == "s"}
        new = [new[r[1]] for r in ranked if r[0] == "o"]
        for s in sorted(set(self.shares) | set(stocks)):           # stocks, as in the stock-only game
            px = m.close(s, k)
            want_n = total * stocks.get(s, 0.0) / px
            have = self.shares.get(s, 0.0)
            delta = want_n - have
            if abs(delta * px) < 0.01:
                continue
            self.cash -= delta * px + abs(delta) * px * STOCK_COST
            if want_n > 1e-9:
                if delta > 0:
                    self.cost[s] = (self.cost.get(s, px) * have + delta * px) / want_n
                self.shares[s] = want_n
            else:
                self.shares.pop(s, None)
                self.cost.pop(s, None)
        for x in new:                                                 # new options
            spend = total * x["weight"]
            s0 = m.close(x["sym"], k)
            strike = s0 * (1 + x["strike_pct"] / 100)
            exp = k + MONTHS[x["months"]]
            px = m.option(x["sym"], x["kind"], strike, exp, k) * (1 + OPT_COST)
            if spend < 0.01 or px <= 0:
                continue
            o = {"oid": f"O{self.next_oid}", "sym": x["sym"], "kind": x["kind"], "strike": strike, "exp": exp,
                 "qty": spend / px, "paid": spend, "bought_k": k, "strike_pct": x["strike_pct"], "months": x["months"]}
            self.next_oid += 1
            self.cash -= spend
            self.opts.append(o)
            self.ledger.append({"k": k, "oid": o["oid"], "sym": o["sym"], "what": "buy", "cash": -spend,
                                "kind": o["kind"], "strike_pct": o["strike_pct"], "months": o["months"]})


# ---------------------------------------------------------------- the page and the answer

def view(m: Market, k: int, acct: OptAccount, history: list[float], n: int, rng: random.Random) -> tuple[str, dict]:
    day = m.days[k]
    names = bp.pool(m.data, day, day)
    rng.shuffle(names)
    ids = {f"A{j:03d}": s for j, s in enumerate(names, 1)}
    back = {s: i for i, s in ids.items()}
    total = acct.value(m, k)
    L = [RULES, f"Decision {n}. Account total ${total:,.2f}, cash ${acct.cash:,.2f}."]
    if history:
        L.append("Your account total right after each earlier decision: " + ", ".join(f"${v:,.2f}" for v in history))
    if acct.shares:
        L.append("Your stocks (today's ids): " + "; ".join(
            f"{back.get(s, '(not in pool today)')} {acct.shares[s] * m.close(s, k) / total:.0%} "
            f"({(m.close(s, k) / acct.cost[s] - 1) * 100:+.1f}% since bought)" for s in sorted(acct.shares)))
    else:
        L.append("Your stocks: none.")
    if acct.opts:
        L.append("Your options: " + "; ".join(
            f"{o['oid']} {'call' if o['kind'] == 'C' else 'put'} on {back.get(o['sym'], '(not in pool today)')}, strike "
            f"{(o['strike'] / m.close(o['sym'], k) - 1) * 100:+.1f}% vs today's price, {o['exp'] - k} trading days left, "
            f"worth ${acct.opt_value(m, k, o):,.2f} (paid ${o['paid']:,.2f})" for o in acct.opts))
    else:
        L.append("Your options: none.")
    mk = bb.market(m.data, day)
    s_ = mk["spy"]
    L.append(f"Market today: SPY 5d {bb._p(s_['r5'])}% 20d {bb._p(s_['r20'])}% 60d {bb._p(s_['r60'])}% vs 200-day "
             f"{bb._p(s_['m200'])}% 20d vol {s_['v20'] * 100:.0f}% from 1y high {bb._p(s_['hi'])}% | VIX {mk['vix']:.1f} "
             f"({bb._p(mk['vix20'], 0)}% over 20d)")
    L.append(f"Pool, {len(ids)} rows. Columns: {bb.PICK_HEADER} | 1-month and 3-month at-the-money call cost, % of price")
    for pid, s in ids.items():
        ser = m.data[s]
        i = ser.at[day]
        px = ser.c[i]
        c1 = m.option(s, "C", px, k + 21, k) / px * 100
        c3 = m.option(s, "C", px, k + 63, k) / px * 100
        L.append(bb.pick_row(pid, bb.state(ser.c, i)) + f" | {c1:.1f} {c3:.1f}")
    return "\n".join(L) + "\n", ids


def parse(text: str, ids: dict[str, str], held: set[str]) -> tuple[dict, set, list, dict]:
    ans = {}
    for line in reversed(text.strip().splitlines()):
        line = line.strip().strip("`")
        if line.startswith("{"):
            try:
                ans = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    stocks = {}
    for pid, w in (ans.get("stocks") or {}).items():
        try:
            w = float(w)
        except (TypeError, ValueError):
            continue
        if pid in ids and w > 0:
            stocks[ids[pid]] = stocks.get(ids[pid], 0.0) + w
    new = []
    for x in ans.get("options") or []:
        try:
            pid, kind = x["id"], str(x["type"]).lower()
            months = min(max(int(round(float(x["months"]))), 1), 3)
            pct = min(max(float(x["strike_pct"]), -30.0), 30.0)
            w = float(x["weight"])
        except (KeyError, TypeError, ValueError):
            continue
        if pid in ids and kind in ("call", "put") and w > 0:
            new.append({"sym": ids[pid], "kind": "C" if kind == "call" else "P", "months": months, "strike_pct": pct, "weight": w})
    keep = {o for o in (ans.get("keep") or []) if isinstance(o, str) and o in held}
    return stocks, keep, new, ans


# ---------------------------------------------------------------- runs

def run(chooser, data: dict[str, bb.Series], seed: str = "subject", log=None, prompts: bool = True) -> dict:
    steps, days = bp.calendar(data)
    m = Market(data, days)
    acct, history, rows, curve = OptAccount(), [], [], []
    rng = random.Random(f"{bb.SEED}-opt-{seed}")
    step_k = [m.at[d] for d in steps]
    pending = None
    for k in range(len(days)):
        acct.settle(m, k)
        if pending and pending["fill"] == k:
            acct.apply(m, k, pending["stocks"], pending["keep"], pending["new"])
            history.append(round(acct.value(m, k), 2))
            rows[-1]["value_after"] = history[-1]
            pending = None
        if k in step_k:
            n = step_k.index(k) + 1
            prompt, ids = view(m, k, acct, history, n, rng) if prompts else ("", {s: s for s in bp.pool(data, days[k], days[k])})
            stocks, keep, new, raw = chooser(prompt, ids, k, m, acct)
            pending = {"fill": k + 1, "stocks": stocks, "keep": keep, "new": new}
            rows.append({"k": n, "day": days[k], "filled": days[k + 1], "value_before": acct.value(m, k),
                         "stocks": stocks, "keep": sorted(keep), "new": new, "answer": raw})
            if log:
                log.write_text(json.dumps({"rows": rows}, ensure_ascii=False, indent=1))
        curve.append((days[k], acct.value(m, k)))
    end = len(days) - 1
    open_value = {o["oid"]: acct.opt_value(m, end, o) for o in acct.opts}
    return {"rows": rows, "curve": curve, "final": curve[-1][1], "ledger": acct.ledger, "open": open_value}


def subject(model: str):
    def choose(prompt, ids, k, m, acct):
        held = {o["oid"] for o in acct.opts}
        text = bp.ask_cli(prompt, model).replace("\r", "")
        stocks, keep, new, ans = parse(text, ids, held)
        if not ans:
            text = bp.ask_cli(prompt + "\nReply with the single JSON line only.", model)
            stocks, keep, new, ans = parse(text, ids, held)
        return stocks, keep, new, {**ans, "_raw": text[-400:] if not ans else None}
    return choose


def spy_hold(prompt, ids, k, m, acct):
    return {"SPY": 1.0}, set(), [], {}


def momentum_names(m: Market, k: int, names: list[str]) -> list[str]:
    def score(s):
        ser = m.data[s]
        i = ser.at[m.days[k]]
        return ser.c[i - 21] / ser.c[i - 250] - 1
    return sorted(names, key=score, reverse=True)[:5]


def momentum(prompt, ids, k, m, acct):
    return {s: 0.2 for s in momentum_names(m, k, list(ids.values()))}, set(), [], {}


def momentum_calls(prompt, ids, k, m, acct):
    top = momentum_names(m, k, list(ids.values()))
    return ({s: 0.15 for s in top}, set(),
            [{"sym": s, "kind": "C", "months": 3, "strike_pct": 0.0, "weight": 0.05} for s in top], {})


def option_pnl(res: dict) -> dict:
    """Cash out of option buys against cash back from sells, expiries and what is still open at the end."""
    paid = -sum(x["cash"] for x in res["ledger"] if x["what"] == "buy")
    back = sum(x["cash"] for x in res["ledger"] if x["what"] != "buy") + sum(res["open"].values())
    calls = sum(1 for x in res["ledger"] if x["what"] == "buy" and x.get("kind") == "C")
    puts = sum(1 for x in res["ledger"] if x["what"] == "buy" and x.get("kind") == "P")
    return {"paid": paid, "back": back, "pnl": back - paid, "calls": calls, "puts": puts}


def report(data, models: list[str]) -> str:
    ctl = {"SPY 一直拿着": run(spy_hold, data, prompts=False), "动量前 5（正股）": run(momentum, data, prompts=False),
           "动量加期权（75% 正股 + 25% 三个月平值看涨）": run(momentum_calls, data, prompts=False)}
    runs = {m_: json.loads((DIR / f"{m_}.json").read_text()) for m_ in models if (DIR / f"{m_}.json").exists()}
    stock_only = {m_: json.loads((bp.DIR / f"{m_}.json").read_text()) for m_ in models if (bp.DIR / f"{m_}.json").exists()}
    periods = [("全程 2025-01 → 2026-11-27", None), ("知识截止以前 → 2026-06（只当描述）", "end"), ("干净的一段 2026-07 → 11-27", bp.CLEAN_FROM)]

    def seg(cv, p):
        cv = [tuple(x) for x in cv]
        if p is None:
            return bp.stats(cv)
        if p == "end":
            return bp.stats([(d, v) for d, v in cv if d < bp.CLEAN_FROM])
        return bp.stats(cv, p)

    L = ["# 黑盒作答者的 $500 账户·期权版（估算价）", "",
         "规矩（跑之前写的）：`research/blackbox/portfolio-500-options/README.md`。**期权价是估的，正股的涨跌是真的。** 只是演算，不下单。", "",
         "## 结果", "", "| 账户 | " + " | ".join(p for p, _ in periods) + " |", "|---|" + "---|" * len(periods)]
    rows = [(f"{m_}（可以买期权）", r["curve"]) for m_, r in runs.items()] + \
           [(f"{m_}（只能买正股，上一轮）", r["curve"]) for m_, r in stock_only.items()] + [(k_, r["curve"]) for k_, r in ctl.items()]
    for name, cv in rows:
        cells = []
        for _, p in periods:
            st = seg(cv, p)
            cells.append(f"${st['start']:,.0f} → ${st['end']:,.0f}（{st['ret'] * 100:+.1f}%，最大回撤 {st['mdd'] * 100:.0f}%）")
        L.append(f"| {name} | " + " | ".join(cells) + " |")
    for m_, r in runs.items():
        op = option_pnl(r)
        used = sum(1 for row in r["rows"] if row["new"] or row["keep"])
        yrs = sum(str((row.get("answer") or {}).get("guess_year", ""))[:4] == row["day"][:4] for row in r["rows"]) / len(r["rows"])
        L += ["", f"## {m_} 每次的决定", "",
              f"23 次里有 {used} 次手上有期权；一共买了 {op['calls']} 次看涨、{op['puts']} 次看跌，权利金花了 ${op['paid']:,.2f}，"
              f"卖掉、到期和月底还值的一共 ${op['back']:,.2f}，期权这一块 {op['pnl']:+,.2f}。年份猜中 {yrs:.0%}。", "",
              "| 次 | 决定日 | 决定前总值 | 正股（占比） | 新买的期权 | 留着的期权 | 它的理由 | 猜的年份 |", "|---|---|---|---|---|---|---|---|"]
        for row in r["rows"]:
            st = "、".join(f"{s} {w:.0%}" for s, w in sorted(row["stocks"].items(), key=lambda x: -x[1])) or "—"
            nw = "、".join(f"{x['sym']} {'看涨' if x['kind'] == 'C' else '看跌'} {x['months']} 个月 {x['strike_pct']:+.0f}% {x['weight']:.0%}"
                          for x in row["new"]) or "—"
            a = row.get("answer") or {}
            L.append(f"| {row['k']} | {row['day']} | ${row['value_before']:,.2f} | {st} | {nw} | {'、'.join(row['keep']) or '—'} | "
                     f"{str(a.get('reason', '')).replace('|', '/')} | {a.get('guess_year', '')} |")
    L += ["", "说明：池子按 2026 年 11 月的成交额选（多是过去涨上来的公司）；2026-07 以前作答者可能认得出行情，只有最后一段算干净（约 5 次决定）。", ""]
    return "\n".join(L)


def spread(data, model: str) -> str:
    """The repeat runs side by side: each run's three periods, then the spread, next to the controls."""
    rep = sorted((p for p in (DIR / "repeats").glob(f"{model}-r*.json") if not p.name.endswith(".partial.json")),
                 key=lambda p: int(p.stem.rsplit("-r", 1)[1]))
    runs = {p.stem: json.loads(p.read_text()) for p in rep}
    periods = [("全程", None), ("知识截止以前", "end"), ("干净的 5 个月", bp.CLEAN_FROM)]

    def seg(cv, p):
        cv = [tuple(x) for x in cv]
        if p is None:
            return bp.stats(cv)
        if p == "end":
            return bp.stats([(d, v) for d, v in cv if d < bp.CLEAN_FROM])
        return bp.stats(cv, p)

    L = [f"# {model} 同样的题跑 {len(runs)} 遍（$500，期权版规矩，估算价）", "",
         "规矩：`research/blackbox/portfolio-500-options/README.md`（改动记录 11-30「跑 10 遍看分布」）。每一遍都是 23 个全新的聊天；"
         "编号的打乱顺序每遍不同。只是演算，不下单。", "",
         "## 每一遍", "", "| 遍 | 全程 | 知识截止以前 | 干净的 5 个月 | 最大回撤 | 买过的期权 | 期权赚亏 | 拿得最多的几只 |", "|---|---|---|---|---|---|---|---|"]
    from collections import Counter
    vals = {p: [] for p, _ in periods}
    for name, r in runs.items():
        st = [seg(r["curve"], p) for _, p in periods]
        for (p, _), x in zip(periods, st):
            vals[p].append(x["ret"])
        op = option_pnl(r)
        top = Counter(s for row in r["rows"] for s in row["stocks"]).most_common(4)
        L.append(f"| {name.rsplit('-r', 1)[1]} | ${st[0]['end']:,.0f}（{st[0]['ret'] * 100:+.0f}%） | {st[1]['ret'] * 100:+.0f}% | "
                 f"{st[2]['ret'] * 100:+.0f}% | {st[0]['mdd'] * 100:.0f}% | {op['calls']} 看涨 / {op['puts']} 看跌 | {op['pnl']:+,.0f} | "
                 f"{'、'.join(s for s, _ in top)} |")
    L += ["", "## 分布和对照", "", "| | " + " | ".join(p for p, _ in periods) + " |", "|---|" + "---|" * len(periods)]

    def q(v, f):
        v = sorted(v)
        return v[min(int(f * len(v)), len(v) - 1)]
    for label, f in (("最差", 0.0), ("中位数", 0.5), ("最好", 1.0)):
        L.append(f"| {model} {len(runs)} 遍：{label} | " + " | ".join(f"{q(vals[p], f) * 100:+.0f}%" for p, _ in periods) + " |")
    ctl = {"一直拿 SPY": run(spy_hold, data, prompts=False), "动量前 5（正股）": run(momentum, data, prompts=False),
           "动量加期权": run(momentum_calls, data, prompts=False)}
    for name, r in ctl.items():
        L.append(f"| {name} | " + " | ".join(f"{seg(r['curve'], p)['ret'] * 100:+.0f}%" for _, p in periods) + " |")
    rnd = [bp.run(bp.random_five(k), data, prompts=False) for k in range(200)]
    for label, f in (("随机挑 5 只 200 次：中位数", 0.5), ("随机挑 5 只 200 次：90 分位", 0.9)):
        L.append(f"| {label} | " + " | ".join(f"{q([seg(r['curve'], p)['ret'] for r in rnd], f) * 100:+.0f}%" for _, p in periods) + " |")
    L += ["", "说明：池子按 2026 年 11 月的成交额选；2026-07 以前作答者可能认得出行情，只有最后一段算干净（约 5 次决定）。期权价是估的。", ""]
    return "\n".join(L)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    data = bb.load()
    DIR.mkdir(parents=True, exist_ok=True)
    if cmd == "run":
        model = sys.argv[2]
        tag = f"{model}-{sys.argv[3]}" if len(sys.argv) > 3 else model       # repeat runs: r1..r10
        out = DIR / "repeats" if len(sys.argv) > 3 else DIR
        out.mkdir(parents=True, exist_ok=True)
        res = run(subject(model), data, seed=tag, log=out / f"{tag}.partial.json")
        (out / f"{tag}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(tag, round(res["final"], 2))
    elif cmd == "spread":
        text = spread(data, sys.argv[2] if len(sys.argv) > 2 else "claude-fable-5-2")
        (DIR / "repeats" / "report.md").write_text(text)
        print(text)
    elif cmd == "report":
        text = report(data, ["claude-fable-5-2", "claude-opus-5-5"])
        (DIR / "report.md").write_text(text)
        print(text)
