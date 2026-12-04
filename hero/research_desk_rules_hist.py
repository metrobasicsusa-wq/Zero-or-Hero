"""Daily experiment 12-04: the desk's mechanical rules over 2016-2026, one window every half year.

Question and reading written first in notes/experiments.md (12-04 row). Same rules, fills and costs as
hero/research_desk_rules.py (step 1); each window starts on the first trading day on or after Jan 2 / Jul 1 and runs as
many trading days as the desk window (2026-07-01 -> 2026-11-27). The pool is this year's 100 names that already had a
year of history at the start: survivors only, so this is a preview. Exploration tier: a lead, nothing changes.

    python -m hero.research_desk_rules_hist volume   # 63-day dollar volume before each window start (Yahoo), cached
    python -m hero.research_desk_rules_hist          # write research/2026-12-04-desk-rules-history.md
"""

from __future__ import annotations

import json
import random
import statistics
import sys
from datetime import datetime, timezone

from hero import blackbox as bb
from hero import research_desk_rules as r1

COST, CASH, REB = r1.COST, r1.CASH, r1.REB
DV_FILE = bb.DIR / "desk" / "dollar-volume-history.json"
OUT = bb.ROOT / "research" / "2026-12-04-desk-rules-history.md"


def window_starts(data) -> list[str]:
    cal = data["SPY"].d
    out = []
    for y in range(2016, 2027):
        for m in ("01-02", "07-01"):
            day = next((d for d in cal if d >= f"{y}-{m}"), None)
            if day and day <= "2026-07-01":
                out.append(day)
    return sorted(set(out))


def length(data) -> int:
    cal = data["SPY"].d
    return cal.index(r1.END) - cal.index(r1.START)


def fetch_volume(names: list[str], starts: list[str]) -> dict[str, dict[str, float]]:
    import requests
    h = {"User-Agent": "Mozilla/5.0"}
    p1 = int(datetime(2015, 6, 1, tzinfo=timezone.utc).timestamp())
    p2 = int(datetime(2026, 7, 3, tzinfo=timezone.utc).timestamp())
    out: dict[str, dict[str, float]] = {d: {} for d in starts}
    for s in names:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{s}?period1={p1}&period2={p2}&interval=1d"
            res = requests.get(url, headers=h, timeout=30).json()["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            rows = [(datetime.fromtimestamp(t, timezone.utc).date().isoformat(), c * v)
                    for t, c, v in zip(res["timestamp"], q["close"], q["volume"]) if c and v]
        except Exception:
            continue
        for d in starts:
            back = [x for day, x in rows if day <= d][-r1.DV_N:]
            if len(back) >= 20:
                out[d][s] = sum(back) / len(back)
    return out


def run_window(data, decide, days: list[str], end: str) -> float:
    cal = data["SPY"].d
    shares: dict[str, float] = {}
    cash = CASH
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
    val = cash + sum(shares[s] * data[s].c[data[s].index_on_or_before(end)] for s in shares)
    return val / CASH - 1


def one(data, start: str, n: int, dv: dict[str, float]) -> dict:
    cal = data["SPY"].d
    i0 = cal.index(start)
    end = cal[min(i0 + n, len(cal) - 1)]
    names0 = r1.pool(data, start)
    every = lambda k: [cal[i] for i in range(i0, cal.index(end), k)]

    def low(day):
        v = {s: r1.vol(data, s, day) for s in r1.pool(data, day)}
        return r1.equal(sorted((s for s in v if v[s] is not None), key=lambda s: v[s])[:10])

    def momentum(day):
        m = {s: r1.mom(data, s, day) for s in r1.pool(data, day)}
        return r1.equal(sorted((s for s in m if m[s] is not None), key=lambda s: -m[s])[:10])

    def trend(day):
        c, i = data["SPY"].c, data["SPY"].at[day]
        return {"SPY": 1.0} if c[i] > sum(c[i - 199:i + 1]) / 200 else {}

    a = r1.per_sector(data, start, dv, True)
    res = {
        "A": run_window(data, lambda d: r1.equal(a), [start], end),
        "B": run_window(data, low, every(REB), end),
        "C": run_window(data, momentum, every(REB), end),
        "D": run_window(data, lambda d: {"SPY": 1.0}, [start], end),
        "E": run_window(data, trend, every(5), end),
        "F": run_window(data, lambda d: r1.equal(names0), [start], end),
    }
    secs: dict[str, list[str]] = {}
    for s in names0:
        secs.setdefault(r1.SECTOR[s], []).append(s)
    g = []
    for k in range(200):
        rng = random.Random(f"{bb.SEED}-desk-hist-G-{start}-{k}")
        pick = [rng.choice(sorted(v)) for v in secs.values()]
        g.append(run_window(data, lambda d, p=pick: r1.equal(p), [start], end))
    res["G"] = statistics.median(g)
    return {"start": start, "end": end, "n_pool": len(names0), "a_names": a, **res}


def main() -> str:
    data = bb.load()
    dv_all = json.loads(DV_FILE.read_text())["dollar_volume"]
    n = length(data)
    starts = [s for s in window_starts(data) if r1.pool(data, s)]   # 2016-01: data start in 2015-01, no full year yet
    rows = [one(data, s, n, dv_all.get(s, {})) for s in starts]
    pct = lambda x: f"{x:+.1%}"
    keys = ["A", "B", "C", "D", "E", "F", "G"]
    names = {"A": "A 每行业低波动里最大一只", "B": "B 低波动 10 只", "C": "C 动量 10 只", "D": "D 一直拿 SPY",
             "E": "E SPY 200 日线", "F": "F 全池等权", "G": "G 每行业随机一只（200 次中位数）"}
    L = ["# 交易台的机械规则放到 2016–2026（每日实验 12-04，线索）", "",
         f"题目和事先写的读法见 `notes/experiments.md` 12-04 那一行（跑之前提交）。每半年开始一段，每段 {n} 个交易日（和交易台的 7-01 → 11-27 一样长），"
         "收盘决定、下一个交易日收盘成交、买卖各 0.1%。股票池是今年选的 100 只里当时已有一年以上记录的，**只有活下来、今天还大的公司，带幸存者偏差**，结果偏好看，只当预览。", "",
         "## 每一段", "", "| 开始 | 结束 | 池子 | " + " | ".join(k for k in keys) + " |", "|---|---|---|" + "---|" * len(keys)]
    for r in rows:
        L.append(f"| {r['start']} | {r['end']} | {r['n_pool']} | " + " | ".join(pct(r[k]) for k in keys) + " |")
    L += ["", "## 合起来", "", "| 做法 | 平均 | 中位数 | 跑赢 SPY 的段 | 对 SPY 超额中位数 | 最差一段 |", "|---|---|---|---|---|---|"]
    summ = {}
    for k in keys:
        xs = [r[k] for r in rows]
        ex = [r[k] - r["D"] for r in rows]
        win = sum(1 for e in ex if e > 0)
        summ[k] = (win, statistics.median(ex))
        L.append(f"| {names[k]} | {pct(statistics.mean(xs))} | {pct(statistics.median(xs))} | "
                 f"{win} / {len(rows)} | {pct(statistics.median(ex))} | {pct(min(xs))} |")
    top = sorted(rows, key=lambda r: -r["D"])[:5]
    bot = sorted(rows, key=lambda r: r["D"])[:5]
    L += ["", "## SPY 涨得最多和跌得最多的 5 段", "", "| 开始 | SPY | B 低波动 | B 对 SPY | A | A 对 SPY |", "|---|---|---|---|---|---|"]
    for r in top + bot:
        L.append(f"| {r['start']} | {pct(r['D'])} | {pct(r['B'])} | {pct(r['B'] - r['D'])} | {pct(r['A'])} | {pct(r['A'] - r['D'])} |")
    need = (2 * len(rows) + 2) // 3
    ok = lambda k: summ[k][0] >= need and summ[k][1] >= 0.01
    L += ["", "## 事先写好的读法", "",
          f"- B 低波动：跑赢 SPY {summ['B'][0]} / {len(rows)} 段（要 ≥ {need}），超额中位数 {pct(summ['B'][1])}（要 ≥ +1 个点）→ "
          + ("**成立**：低波动规则在不同行情里也站得住（线索）。" if ok("B") else "**不成立**：7–11 月那段是行情给的。"),
          f"- A 每行业一只：跑赢 SPY {summ['A'][0]} / {len(rows)} 段，超额中位数 {pct(summ['A'][1])} → "
          + ("**成立**。" if ok("A") else "**不成立**。"),
          f"- SPY 涨得最多的 5 段里，B 对 SPY 平均 {pct(statistics.mean(r['B'] - r['D'] for r in top))}；跌得最多的 5 段里 {pct(statistics.mean(r['B'] - r['D'] for r in bot))}。"]
    text = "\n".join(L) + "\n"
    OUT.write_text(text)
    return text


if __name__ == "__main__":
    if sys.argv[1:] == ["volume"]:
        data = bb.load()
        starts = window_starts(data)
        names = sorted({s for d in starts for s in r1.pool(data, d)})
        DV_FILE.write_text(json.dumps({"days": r1.DV_N, "source": "Yahoo 日线未复权收盘 × 成交量",
                                       "dollar_volume": fetch_volume(names, starts)}, indent=1))
        print(len(starts), "windows,", len(names), "names")
    else:
        print(main())
