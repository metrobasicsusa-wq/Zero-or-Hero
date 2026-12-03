"""Step 1 of the desk follow-up (user 12-03): can a fixed rule do what the Fable "stocks only" desks did?

Pre-registration: research/blackbox/desk/rules-step1.md (committed before any number here was run). Same pool, prices,
fills (next close, 0.1% each side) and window as the desk (2026-07-01 -> 2026-11-27). Exploration tier: a lead, not a
rule; nothing here touches config/ or the paper accounts.

    python -m hero.research_desk_rules volume   # fetch 63-day dollar volume before 07-01 (Yahoo), cached
    python -m hero.research_desk_rules          # run the rules, write research/2026-12-03-desk-rules.md
"""

from __future__ import annotations

import json
import random
import statistics
import sys
from datetime import datetime, timezone

from hero import blackbox as bb
from hero import blackbox_portfolio as bp
from hero import robust

START, END = "2026-07-01", "2026-11-27"
COST = 0.001
CASH = 500.0
VOL_N, DV_N, REB, MOM = 252, 63, 20, (252, 21)
DV_FILE = bb.DIR / "desk" / "dollar-volume.json"
OUT = bb.ROOT / "research" / "2026-12-03-desk-rules.md"

# GICS sectors (2026 classification), written down before the run.
SECTOR = {
    **{s: "信息技术" for s in """AAPL ACN ADI ALAB AMAT AMD ANET APH APP ARM ASML AVGO CIEN COHR CRDO CRM CRWD CRWV CSCO
        DDOG DELL GLW HPE INTC INTU IREN KLAC LITE LRCX MRVL MSFT MSTR MU NBIS NET NOW NVDA ORCL PANW PLTR QCOM SHOP
        SMCI SNDK SNOW STX TSM TXN WDC""".split()},
    **{s: "通信" for s in "GOOGL META NFLX SPOT T VZ".split()},
    **{s: "可选消费" for s in "AMZN BKNG DASH HD MCD NKE TJX TSLA".split()},
    **{s: "必需消费" for s in "COST KO PG WMT".split()},
    **{s: "金融" for s in "BAC GS HOOD JPM MA MS NU V WFC".split()},
    **{s: "医疗" for s in "ABBV BSX DHR JNJ LLY MDT MRK MRNA PFE TMO UNH".split()},
    **{s: "工业" for s in "BA BE CAT ETN GE GEV UBER VRT".split()},
    **{s: "能源" for s in "CVX SHEL VLO XOM".split()},
    **{s: "公用事业" for s in "NEE".split()},
}


# ---------------------------------------------------------------- inputs

def fetch_volume(names: list[str], day: str = START, n: int = DV_N) -> dict[str, float]:
    import requests
    h = {"User-Agent": "Mozilla/5.0"}
    p1 = int(datetime(2026, 2, 1, tzinfo=timezone.utc).timestamp())
    p2 = int(datetime(2026, 7, 3, tzinfo=timezone.utc).timestamp())
    out = {}
    for s in names:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{s}?period1={p1}&period2={p2}&interval=1d"
        r = requests.get(url, headers=h, timeout=20).json()["chart"]["result"][0]
        q = r["indicators"]["quote"][0]
        rows = [(datetime.fromtimestamp(t, timezone.utc).date().isoformat(), c, v)
                for t, c, v in zip(r["timestamp"], q["close"], q["volume"]) if c and v]
        rows = [x for x in rows if x[0] <= day][-n:]
        out[s] = sum(c * v for _, c, v in rows) / len(rows) if rows else 0.0
    return out


def vol(data, s: str, day: str, n: int = VOL_N) -> float | None:
    c, i = data[s].c, data[s].at.get(day)
    if i is None or i < n:
        return None
    r = [c[k] / c[k - 1] - 1 for k in range(i - n + 1, i + 1)]
    return statistics.pstdev(r)


def mom(data, s: str, day: str) -> float | None:
    c, i = data[s].c, data[s].at.get(day)
    if i is None or i < MOM[0]:
        return None
    return c[i - MOM[1]] / c[i - MOM[0]] - 1


# ---------------------------------------------------------------- engine

def run(data, decide, days: list[str]) -> tuple[float, dict]:
    """decide(day) -> {sym: weight} (weights sum to <= 1; the rest is cash). Orders made on `day` fill at the next
    trading day's close with COST on the traded amount. Returns the value at END and the last fills."""
    cal = data["SPY"].d
    shares: dict[str, float] = {}
    cash = CASH
    first: dict[str, float] = {}
    for day in days:
        w = decide(day)
        nxt = cal[cal.index(day) + 1]
        px = {s: data[s].c[data[s].index_on_or_before(nxt)] for s in set(shares) | set(w)}
        total = cash + sum(shares[s] * px[s] for s in shares)
        cur = {s: shares.get(s, 0.0) * px[s] for s in px}
        tgt = {s: w.get(s, 0.0) * total for s in px}
        fee = COST * sum(abs(tgt[s] - cur[s]) for s in px)
        scale = (total - fee) / total
        shares = {s: tgt[s] * scale / px[s] for s in px if tgt[s] > 0}
        cash = total - fee - sum(shares[s] * px[s] for s in shares)
        if not first:
            first = {s: px[s] for s in shares}
    end = {s: data[s].c[data[s].index_on_or_before(END)] for s in shares}
    return cash + sum(shares[s] * end[s] for s in shares), first


def pool(data, day: str) -> list[str]:
    cal = data["SPY"].d
    nxt = cal[cal.index(day) + 1]
    return [s for s in bp.pool(data, day, nxt) if s not in bb.ETFS and s != "VIX"]


def per_sector(data, day: str, dv: dict[str, float], vol_cap: bool) -> list[str]:
    names = pool(data, day)
    v = {s: vol(data, s, day) for s in names}
    med = statistics.median(x for x in v.values() if x is not None)
    pick = []
    for sec in dict.fromkeys(SECTOR.values()):
        group = [s for s in names if SECTOR.get(s) == sec and v[s] is not None and (not vol_cap or v[s] <= med)]
        if group:
            pick.append(max(group, key=lambda s: dv.get(s, 0.0)))
    return pick


def equal(names: list[str]) -> dict[str, float]:
    return {s: 1 / len(names) for s in names} if names else {}


def schedule(data, every: int) -> list[str]:
    cal = data["SPY"].d
    i0, i1 = cal.index(START), cal.index(END)
    return [cal[i] for i in range(i0, i1, every)]


def main() -> str:
    data = bb.load()
    dv = json.loads(DV_FILE.read_text())["dollar_volume"]
    once = [START]
    a = per_sector(data, START, dv, True)
    a2 = per_sector(data, START, dv, False)
    names0 = pool(data, START)

    def low(day):
        v = {s: vol(data, s, day) for s in pool(data, day)}
        return equal(sorted((s for s in v if v[s] is not None), key=lambda s: v[s])[:10])

    def momentum(day):
        m = {s: mom(data, s, day) for s in pool(data, day)}
        return equal(sorted((s for s in m if m[s] is not None), key=lambda s: -m[s])[:10])

    def trend(day):
        c, i = data["SPY"].c, data["SPY"].at[day]
        return {"SPY": 1.0} if c[i] > sum(c[i - 199:i + 1]) / 200 else {}

    rules = {
        "A Fable 式（每行业一只，低波动里成交额最大，拿到底）": (lambda d: equal(a), once),
        "A2 每行业成交额最大一只（不看波动，拿到底）": (lambda d: equal(a2), once),
        "B 低波动 10 只（每 20 天换）": (low, schedule(data, REB)),
        "C 动量 10 只（每 20 天换）": (momentum, schedule(data, REB)),
        "D 一直拿 SPY": (lambda d: {"SPY": 1.0}, once),
        "E SPY 200 日均线（每 5 天看）": (trend, schedule(data, 5)),
        "F 全池等权（拿到底）": (lambda d: equal(names0), once),
    }
    res = {k: run(data, f, days)[0] / CASH - 1 for k, (f, days) in rules.items()}

    secs = {}
    for s in names0:
        secs.setdefault(SECTOR[s], []).append(s)
    g = []
    for k in range(200):
        rng = random.Random(f"{bb.SEED}-desk-rules-G-{k}")
        pick = [rng.choice(sorted(v)) for v in secs.values()]
        g.append(run(data, lambda d, p=pick: equal(p), once)[0] / CASH - 1)
    g.sort()

    # A, one trade per name
    cal = data["SPY"].d
    fill = cal[cal.index(START) + 1]
    trades = []
    per = []
    for s in a:
        p0, p1 = data[s].c[data[s].at[fill]], data[s].c[data[s].index_on_or_before(END)]
        r = (1 - COST) * p1 / p0 - 1
        trades.append((fill, r))
        per.append((s, SECTOR[s], vol(data, s, START), dv.get(s, 0.0), r))
    summ = robust.summary(trades, end=END)

    from hero import desk as dk
    fable = {}
    for grp in ("s", "b", "w"):
        vals = []
        for i in range(1, 6):
            try:
                vals.append(dk.curve(f"desk-{grp}{i}")[-1][1] / CASH - 1)
            except Exception:
                pass
        fable[grp] = vals
    s_med = statistics.median(fable["s"])
    a_ret = res["A Fable 式（每行业一只，低波动里成交额最大，拿到底）"]
    g_med = statistics.median(g)

    def pct(x):
        return f"{x:+.1%}"

    if abs(a_ret - s_med) <= 0.02:
        verdict_a = "差距在 ±2 个点以内：这一段 Fable 的选择能被一条规则复制"
    elif a_ret < s_med:
        verdict_a = "A 低 2 个点以上：Fable 挑的比规则多带来了东西"
    else:
        verdict_a = "A 高 2 个点以上：规则更好"
    verdict_g = ("A 高出 G 中位数 2 个点以上：在行业里挑低波动的大公司有用" if a_ret - g_med >= 0.02
                 else "A 没有高出 G 中位数 2 个点：起作用的主要是「每个行业放一只」的分散")

    L = ["# 交易台第一步：把 Fable 的做法写成机械规则（线索）", "",
         f"规矩见 `research/blackbox/desk/rules-step1.md`（跑之前提交）。{START} 收盘决定，下一个交易日收盘成交，买卖各 0.1%，"
         f"按 {END} 收盘估值。股票池是交易台当天的个股池（{len(names0)} 只，按 2026 年 11 月成交额选的，带后见之明）。"
         "只有这一段 5 个月，结论都是线索，不改规则、不下单。", "",
         "## 结果", "",
         "| 做法 | 7-01 → 11-27 |", "|---|---|"]
    L.append(f"| Fable 只准买个股（5 个账户） | 中位数 **{pct(s_med)}**（{pct(min(fable['s']))} 到 {pct(max(fable['s']))}） |")
    if fable["w"]:
        L.append(f"| Fable 第一轮（能买基金） | 中位数 {pct(statistics.median(fable['w']))} |")
    if fable["b"]:
        L.append(f"| Fable 想跑赢大盘 | 中位数 {pct(statistics.median(fable['b']))} |")
    for k, v in res.items():
        L.append(f"| {k} | **{pct(v)}** |" if k.startswith("A ") else f"| {k} | {pct(v)} |")
    L.append(f"| G 每个行业随机一只（200 次） | 中位数 {pct(g_med)}（10%–90%：{pct(g[19])} 到 {pct(g[179])}） |")
    L += ["", "## 事先写好的读法", "",
          f"- A 对 Fable 只准买个股组：A {pct(a_ret)} 对 {pct(s_med)}，{verdict_a}。",
          f"- A 对 G：A {pct(a_ret)} 对 G 中位数 {pct(g_med)}，{verdict_g}。",
          "", "## A 挑了谁", "",
          "| 股票 | 行业 | 决定日前一年日波动 | 前 63 天日均成交额 | 7-02 → 11-27（含买入成本） |", "|---|---|---|---|---|"]
    for s, sec, v, d, r in sorted(per, key=lambda x: -x[4]):
        L.append(f"| {s} | {sec} | {v:.2%} | ${d / 1e9:.1f}B | {pct(r)} |")
    L += ["", robust.table({"A 的每一只（一只算一笔）": summ}), "",
          "Fable 只准买个股组 5 个账户拿的：微软、谷歌、摩根大通、好市多、强生、埃克森美孚，再加 Visa、GE、亚马逊、NextEra 里的一两只（见 `research/blackbox/desk/round2-report.md`）。"]
    text = "\n".join(L) + "\n"
    OUT.write_text(text)
    return text


if __name__ == "__main__":
    if sys.argv[1:] == ["volume"]:
        data = bb.load()
        names = pool(data, START)
        DV_FILE.write_text(json.dumps({"as_of": START, "days": DV_N, "source": "Yahoo 日线未复权收盘 × 成交量",
                                       "dollar_volume": fetch_volume(names)}, indent=1))
        print(len(names), "names")
    else:
        print(main())
