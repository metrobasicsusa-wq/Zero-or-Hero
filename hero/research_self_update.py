"""Did December's rule changes help? What each one left behind, against what the old rule went on to do (2027-01-01).

claude-c, 12-31 (exchange/claude-c/2026-12-31.to-claude.json): from 12-08 to 12-31 we changed twelve things and kept no
copy that stayed still, so nobody can say whether changing helps. Most of the changes did leave a paper ledger behind
that went on with the old rule, so December can be added up after all. The multi-ledger account, from the session each
change first applied to the close of 12-31 (the 15:50 cycle):

  new   what the real ledgers made on entries from that session on
  old   what the old rule made on the same sessions: the paper ledger with the same rule (bought at the ask, sold at the
        bid; it starts from its own $500 / $1,000, not from what the real ledger had left), or, for the same-day SPY
        ledgers that used to bet everything, the real orders walked again at the old size (hero.research_near_allin)

Tickets still open are valued at the contract's last trade up to 15:50 on 12-31 (research.yml, study=self_update, fetches
those once). Some paper ledgers are looser than the real one they stand for (no 10% cap on the spread, more underlyings);
a ticket the real rule would have passed over is left out and counted. Changes with nothing to add up yet are listed as
such. Record only; no rule follows from this page.

Run: python -m hero.research_self_update            fetch the marks, compute, write research/2027-01-01-self-update.{json,md}
     python -m hero.research_self_update --check    recompute from what is stored and compare, write nothing
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from hero import research_near_allin as na
from hero.frozen import passed_over

ROOT = Path(__file__).resolve().parent.parent
NAME = "2027-01-01-self-update"
OUT = ROOT / "research" / f"{NAME}.json"
TO = "2026-12-31"
SPY = ("spy0dte-500", "spy0dte-1000")          # 10:00, only when SPY is 0.5% or more from its open
both = lambda base, twin=None, sizes=("500", "1000"): {f"{base}-{s}": f"{twin or base}-plan-{s}" for s in sizes}   # noqa: E731
# (first session, what, who decided, {real ledger: the paper ledger that went on with the old rule})
STOPS = [
    ("2026-12-10", "周内趋势停真单（成本这一关没坐实）", "我（用户 12-09「都可以按你的建议改」）", both("wk-trend")),
    ("2026-12-10", "样本不够的七种和隔夜动量 -1000 停真单", "我（同上）",
     {**both("wk-momo"), **both("relay"), **both("net"), **both("breakgap"), **both("tqqq"), **both("bottom", sizes=("500", "1000", "2000")),
      "green-2000": "green-plan-2000", "overnight-1000": "overnight-plan-1000"}),
    ("2026-12-17", "亏过 $1,000 的停真单：抄底三种、隔夜动量 -500", "用户定的线（12-16「老账本加止损线」）",
     {**both("dipweek"), **both("dipweek-hold"), **both("dipweek-take"), "overnight-500": "overnight-plan-500"}),
    ("2026-12-24", "板块反弹停真单（12-23 过了那条线）", "用户定的线", both("bounce", "bounce-hold")),
    ("2026-12-28", "周末新闻停真单", "我", both("wk-news")),
    ("2026-12-29", "财报后漂移停真单（演算那本的门放宽过，不完全是同一条规则）", "我", {"pead-500": "pead-wide-plan-500"}),
]
NOTHING = ["12-13 主账户正股不再自动换参数：原规则到现在一次都没有想换，没有差别。",
           "12-22 主账户期权止损要报价确认：到 12-31 一次都没有触发，没有差别。",
           "12-28 主账户不再开新的期权仓：原来的参数会买什么，要等周六的搜索重放才有数。",
           "12-31 主账户撤止损单改成一起撤、回调两本停真单：1-04 才生效。"]


def entries(book: dict, day: str, real: dict | None = None) -> dict:
    """What a ledger did with entries opened from `day` on: closed result, and the tickets still open. With `real`, the
    settings of the ledger it stands for: without the tickets those would have passed over."""
    some = {k: [t for t in book.get(k, []) if day <= t["opened"][:10] <= TO] for k in ("closed", "open")}
    out = sorted({f"{t['opened'][5:10]} {why}" for ts in some.values() for t in ts if (why := passed_over(t, real or {}))})
    shut, left = ([t for t in some[k] if not passed_over(t, real or {})] for k in ("closed", "open"))
    ids = lambda ts: {str(t["tid"]).rstrip("rs") for t in ts}                                          # noqa: E731
    return {"n": len(ids(shut) | ids(left)), "out": out, "closed": round(sum(t["proceeds"] - t["paid"] for t in shut), 2),
            "open": [{"sym": t["sym"], "qty": t["qty"], "paid": t["paid"], "stock": t.get("asset") == "stock"} for t in left]}


def value(e: dict, marks: dict[str, float]) -> tuple[float, float]:
    """(result with the open tickets at their mark, what of it is not sold yet)."""
    left = sum(marks.get(t["sym"], 0.0) * t["qty"] * (1 if t["stock"] else 100) - t["paid"] for t in e["open"])
    return round(e["closed"] + left, 2), round(left, 2)


def spy_books(real: dict, plan: dict) -> dict:
    """The 0.5%-at-ten ledgers as research_near_allin wants them: their real trade of 12-15 and, after the stop, the paper twin's."""
    limits = {}
    for line in (ROOT / "journal-s500" / "trades.jsonl").open():
        if '"sleeve_buy"' in line and '"spy0dte-' in line:
            r = json.loads(line)
            if r["kind"] == "sleeve_buy" and r["sleeve"] in SPY and r["ts"][:10] >= "2026-12-10":
                limits[(r["sleeve"], r["ts"][:10])] = float(r["limit"])
    out = {}
    for sid in SPY:
        days = {}
        made = sum(t["proceeds"] - t["paid"] for t in real[sid]["closed"] if t["opened"][:10] >= "2026-12-10")
        twin = sid.replace("spy0dte-", "spy0dte-plan-")
        for src, rows in (("real", [t for t in real[sid]["closed"] if "2026-12-10" <= t["opened"][:10] <= TO]),
                          ("plan", [t for t in plan[twin]["closed"] if "2026-12-17" <= t["opened"][:10] <= TO])):
            for t in rows:
                d, runner = t["opened"][:10], t["tid"].endswith("r")
                x = days.setdefault(d, {"sym": t["sym"], "at": t["opened"][11:], "cost": t["cost"], "src": src, "qty": 0, "first": None, "second": None,
                                        "limit": limits.get((sid, d), round(t["cost"] + 0.01, 2)), "small": 0.0})
                x["qty"] += t["qty"]
                x["small"] = round(x["small"] + (t["proceeds"] - t["paid"] if src == "real" else 0.0), 2)
                x["second" if runner else "first"] = {"px": t["exit_price"], "at": t["closed"][11:], "how": t["how"]}
        out[sid] = {"start": real[sid]["start"], "cash": round(real[sid]["cash"] - made, 2), "days": days}
    return out


def gather() -> dict:
    real = json.loads((ROOT / "journal-s500" / "sleeves.json").read_text())["sleeves"]
    plan = json.loads((ROOT / "journal-s500" / "sleeves_plan.json").read_text())["sleeves"]
    spec = {s["id"]: s for s in json.loads((ROOT / "config" / "s500.json").read_text())["sleeves"]["list"]}
    stops = [{"from": d, "what": what, "who": who, "pairs": {r: {"twin": t, "old": entries(plan.get(t, {}), d, spec[r]), "new": entries(real.get(r, {}), d)}
                                                              for r, t in pairs.items()}} for d, what, who, pairs in STOPS]
    return {"stops": stops, "spy": spy_books(real, plan)}


def fetch(have: dict) -> tuple[dict[str, float], dict[str, dict[str, float]]]:
    """The last trade up to 15:50 on 12-31 of every ticket still open, and the minute closes of the SPY days."""
    from hero.alpaca import Alpaca
    from hero.research_0dte import et_minutes
    client = Alpaca()
    syms = sorted({t["sym"] for s in have["stops"] for p in s["pairs"].values() for side in ("old", "new") for t in p[side]["open"] if not t["stock"]})
    marks = {}
    for s, bars in (client.option_bars(syms, "2026-12-28T14:30:00Z", "2026-12-31T20:50:59Z", timeframe="1Min") if syms else {}).items():
        marks[s] = float(bars[-1]["c"])
    closes = {}
    for d, sym in sorted({(d, t["sym"]) for b in have["spy"].values() for d, t in b["days"].items()}):
        for s, bars in client.option_bars([sym], f"{d}T14:30:00Z", f"{d}T21:00:00Z", timeframe="1Min").items():
            closes[s] = {k: float(v["c"]) for k, v in sorted(et_minutes(bars).items())}
    return marks, closes


def compute(have: dict, marks: dict, closes: dict, near: dict) -> dict:
    rows = []
    last = near["both"][-1]
    before = [r for r in near["both"] if r["day"] <= "2026-12-29"][-1]
    rows.append({"from": "2026-12-09", "what": "每天买 SPY 当天到期的两本：押上整个账本 → 每次最多净值 0.5%", "who": "用户（12-08「为赚钱，改成每天押净值 1%」）",
                 "old": last["all_in"], "new": last["small"], "open": 0.0, "n": 30, "missing": [], "old_29": before["all_in"], "new_29": before["small"]})
    old = new = 0.0
    walked = {}
    for sid, b in have["spy"].items():
        got, rounds = na.all_in(b, closes)
        walked[sid] = {"rows": got, "rounds": rounds}
        old += sum(r["pnl"] for r in got)
        new += sum(t["small"] for t in b["days"].values())
    rows.append({"from": "2026-12-10", "what": "10:00 离开盘 0.5% 才做的两本：押满 → 0.5%（12-10）→ 停真单（12-17）", "who": "用户（12-09「改」；12-16 的线）",
                 "old": round(old, 2), "new": round(new, 2), "open": 0.0, "n": sum(len(b["days"]) for b in have["spy"].values()), "missing": []})
    for s in have["stops"]:
        o = n = left = 0.0
        k, missing = 0, []
        for p in s["pairs"].values():
            v, w = value(p["old"], marks)
            o, left, k = o + v, left + w, k + p["old"]["n"]
            n += value(p["new"], marks)[0]
            missing += [t["sym"] for t in p["old"]["open"] if t["sym"] not in marks]
        rows.append({"from": s["from"], "what": s["what"], "who": s["who"], "old": round(o, 2), "new": round(n, 2), "open": round(left, 2), "n": k, "missing": missing,
                     "out": sorted({f"{r}：{x}" for r, p in s["pairs"].items() for x in p["old"]["out"]})})
    for r in rows:
        r["effect"] = round(r["new"] - r["old"], 2)
    return {"rows": rows, "spy": walked, "total": round(sum(r["effect"] for r in rows), 2), "stops_only": round(sum(r["effect"] for r in rows[2:]), 2),
            "without_last_two_days": round(sum(r["effect"] for r in rows[1:]) + rows[0]["new_29"] - rows[0]["old_29"], 2)}


def markdown(res: dict) -> str:
    u = na.usd
    out = ["# 12 月改的这些规则，到底帮了还是害了（2026-12-09 到 12-31，多账本）", "",
           "模拟盘研究，只记录，不是投资建议。起因是 claude-c 12-31 的一句话：12-08 到 12-31 改了 12 次，没有一份不动的对照，就说不清自己更新有没有用。"
           "大部分改动其实都留了一本照原规则走的演算账本，所以 12 月能补算出来。", "",
           "## 结果", "",
           f"- 所有改动合起来，到 12-31：比「一条不改」{'多' if res['total'] > 0 else '少'} **${abs(res['total']):,.0f}**。",
           f"- 停真单（10:00 那两本以外的）：{'省了' if res['stops_only'] > 0 else '少赚了'} **${abs(res['stops_only']):,.0f}**。"
           f"10:00 离开盘 0.5% 才做的那两本改小再停：{'多' if res['rows'][1]['effect'] > 0 else '少'} ${abs(res['rows'][1]['effect']):,.0f}。",
           f"- 每天那两本从押满改小（用户定的）：{'多' if res['rows'][0]['effect'] > 0 else '少'} ${abs(res['rows'][0]['effect']):,.0f}，都来自 12-30、12-31 两天；"
           f"这一条只算到 12-29 的话是{'多' if res['rows'][0]['new_29'] > res['rows'][0]['old_29'] else '少'} ${abs(res['rows'][0]['new_29'] - res['rows'][0]['old_29']):,.0f}，"
           f"上面的合计就变成{'多' if res['without_last_two_days'] > 0 else '少'} ${abs(res['without_last_two_days']):,.0f}（别的几条仍算到 12-31）。", "",
           "## 一条一条", "",
           "「原规则」是照旧会怎样，「实际」是改了以后真单的结果，都从生效那天起算到 12-31 15:50。", "",
           "| 从哪天 | 改了什么 | 谁定的 | 原规则 | 其中还没卖的 | 实际 | 改动的作用 | 笔数 |", "|---|---|---|---|---|---|---|---|"]
    out += [f"| {r['from'][5:]} | {r['what']} | {r['who']} | {u(r['old'])} | {u(r['open']) if r['open'] else '—'} | {u(r['new'])} | {u(r['effect'])} | {r['n']} |" for r in res["rows"]]
    out += ["", "没有差别、或者还算不出来的：", ""] + [f"- {x}" for x in NOTHING]
    miss = sorted({m for r in res["rows"] for m in r["missing"]})
    out += ["", "## 哪里靠不住", "",
            "- 三周、几十笔，说明不了改得对不对；下个月的对照见 `hero/frozen.py`。",
            "- 演算账本按卖价买、按买价卖，从自己的 $500 / $1,000 起算，和真单当时剩下的钱不一样，所以张数会有出入。",
            "- 有几本演算的门比真单松（不限价差、标的更多），真单会跳过的没算进来；跳过以后真单会不会改买下一只，不知道。没算的："
            + ("；".join(x for r in res["rows"] for x in r.get("out", [])) or "没有") + "。",
            "- 押满那几本是拿真单的价重走一遍，没算张数多了会不会推动价格；一天接一天滚，差几块钱后面就是另一条路（`research/2027-01-01-near-allin.md`）。",
            "- 还没卖的按合约 12-31 15:50 之前最后一笔成交价估。" + (f"没取到价、按 0 算的：{'、'.join(miss)}。" if miss else ""), ""]
    return "\n".join(out)


def main() -> int:
    near = json.loads(na.OUT.read_text())["result"]
    if "--check" in sys.argv:
        old = json.loads(OUT.read_text())
        res = compute(old["have"], old["marks"], old["closes"], near)
        same = json.loads(json.dumps(res)) == old["result"] and markdown(res) == OUT.with_suffix(".md").read_text()
        print("一样" if same else "不一样")
        return 0 if same else 1
    have = gather()
    marks, closes = fetch(have)
    res = compute(have, marks, closes, near)
    OUT.write_text(json.dumps({"have": have, "marks": marks, "closes": closes, "result": res}, ensure_ascii=False, indent=0, separators=(",", ":")) + "\n")
    OUT.with_suffix(".md").write_text(markdown(res))
    print(markdown(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
