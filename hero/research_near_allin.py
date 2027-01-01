"""The two daily SPY ledgers since 12-09, small as they were bet and "all in" as they were bet before (2027-01-01).

On 12-08 the owner changed spy0dte-near-500 / -1000 from betting the whole ledger every day to a small share of the
account (「为赚钱，改成每天押净值 1%」); no paper ledger went on with the old size, so nobody could say what the change had
cost or saved. claude-c asked for one and gave a rough count (about -9,000 by 12-29, about +11,000 by 12-31, "还没有
第二个人复算", exchange/claude-c/2026-12-31.to-claude.json). This is the second count, trade by trade:

- The days, contracts, limits and fill prices are the real orders' own (journal-s500): a limit that did not fill small
  would not have filled large either, so those days have no trade in both columns.
- Size: every dollar the ledger has left, whole contracts at the limit price; a ledger that cannot buy one contract, or
  ends a day flat under 10% of its start, is a zero and restarts at its start; $10,000 is a hero and restarts
  (hero.sleeves, docs/hero-plan.md). Both ledgers go on from the cash they held at the close on 12-08.
- Exits: half rides the 3x take, the other half is trailed. Where the small ledger held both halves, its real exits
  are used. Where it held one contract, whether the take was reached is known; the trailed half is read off the
  contract's one-minute closes at the trading cycles (every ten minutes, in the minute the cycle runs).
  The same reading of the days where the real second half is known is printed beside it, as the check of the method.

Record only. The prices come once from Alpaca (research.yml, study=near_allin) and are kept in the json.
Run: python -m hero.research_near_allin            fetch the closes, compute, write research/2027-01-01-near-allin.{json,md}
     python -m hero.research_near_allin --check    recompute from the stored closes and compare, write nothing
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from hero import session, sleeves
from datetime import date

ROOT = Path(__file__).resolve().parent.parent
NAME = "2027-01-01-near-allin"
OUT = ROOT / "research" / f"{NAME}.json"
FROM, TO = "2026-12-09", "2026-12-31"
LEDGERS = {"spy0dte-near-500": "10:00 那本（$500）", "spy0dte-near-1000": "09:40 那本（$1,000）"}
ZERO_LINE, TARGET = 0.1, 10_000.0
ROUGH = {"2026-12-29": -9_000, "2026-12-31": 11_000}   # claude-c's rough count, both ledgers together


def tickets(root: Path = ROOT) -> dict[str, dict]:
    """ledger -> {"cash": at the close on 12-08, "days": {day: ticket}} from the ledgers' own books and the trade log."""
    books = json.loads((root / "journal-s500" / "sleeves.json").read_text())["sleeves"]
    limits = {}
    for line in (root / "journal-s500" / "trades.jsonl").open():
        if '"sleeve_buy"' in line and '"spy0dte-near-' in line:
            r = json.loads(line)
            if r["kind"] == "sleeve_buy" and r["sleeve"] in LEDGERS and FROM <= r["ts"][:10] <= TO:
                limits[(r["sleeve"], r["ts"][:10])] = float(r["limit"])       # the later of the two tries: the one that filled
    out = {}
    for sid in LEDGERS:
        b, days = books[sid], {}
        for t in b["closed"]:
            d = t["opened"][:10]
            if not FROM <= d <= TO:
                continue
            runner = t["tid"].endswith("r")
            x = days.setdefault(d, {"sym": t["sym"], "at": t["opened"][11:], "cost": t["cost"], "limit": limits[(sid, d)], "qty": 0,
                                    "first": None, "second": None, "small": 0.0})
            x["qty"] += t["qty"]
            x["small"] = round(x["small"] + t["proceeds"] - t["paid"], 2)
            x["second" if runner else "first"] = {"px": t["exit_price"], "at": t["closed"][11:], "how": t["how"]}
            if not runner:
                x["take"] = t["take"]
        made = sum(t["proceeds"] - t["paid"] for t in b["closed"] if t["opened"][:10] >= FROM)
        out[sid] = {"start": b["start"], "cash": round(b["cash"] - made, 2), "days": days}
    return out


def cycles(day: str, after: str) -> list[str]:
    """The trading cycles of a session after the entry, up to the one that sells: 15:30, or 12:30 on a half day."""
    last = "12:30" if session.early_close(date.fromisoformat(day)) else "15:30"
    grid = [f"{h:02d}:{m:02d}" for h in range(9, 16) for m in range(0, 60, 10)]
    return [t for t in grid if after < t <= last]


def at(closes: dict[str, float], hhmm: str) -> float | None:
    """The contract's last trade up to and including that minute."""
    ks = [k for k in closes if k <= hhmm]
    return closes[max(ks)] if ks else None


def trail(closes: dict[str, float], day: str, t: dict) -> tuple[float, str]:
    """The trailed half by the live rule (sleeves.Runner.exit_reason) on one-minute closes at the cycles."""
    best = 0.0
    grid = cycles(day, t["at"])
    for c in grid:
        px = at(closes, c)
        if px is None:
            continue
        best = max(best, px)
        if c == grid[-1]:
            return px, c
        if best >= 2 * t["cost"] and px <= 0.6 * best:
            return px, c
    return 0.0, grid[-1]


def all_in(book: dict, closes: dict[str, dict[str, float]]) -> list[dict]:
    """The old size walked day by day: [{day, qty, paid, got, cash, round}]."""
    cash, start, rows, rounds = book["cash"], book["start"], [], []
    for d in sorted(book["days"]):
        t, note = book["days"][d], ""
        need = t["limit"] * 100
        if need > cash:                               # cannot buy one contract: a zero on the spot, then the new round buys
            rounds.append({"day": d, "end": "zero", "cash": round(cash, 2)})
            cash, note = start, "买不起一张，归零重开"
        qty, _ = sleeves.units(cash, cash, need)
        a, b = qty // 2, qty - qty // 2
        if qty < 2:                                   # one contract rides the take alone, as in the small ledger
            a, b = qty, 0
        second = t["second"]["px"] if t["second"] else trail(closes[t["sym"]], d, t)[0]
        paid, got = round(qty * t["cost"] * 100, 2), round((a * t["first"]["px"] + b * second) * 100, 2)
        cash = round(cash - paid + got, 2)
        row = {"day": d, "qty": qty, "paid": paid, "got": got, "pnl": round(got - paid, 2), "cash": cash, "note": note}
        if cash >= TARGET or cash < start * ZERO_LINE:
            end = "hero" if cash >= TARGET else "zero"
            rounds.append({"day": d, "end": end, "cash": cash})
            row["note"] = (note + "；" if note else "") + ("到一万，重开" if end == "hero" else "归零，重开")
            cash = start
        rows.append(row)
    return rows, rounds


def check_rows(books: dict, closes: dict) -> list[dict]:
    """The method against the days whose second half was really traded."""
    out = []
    for sid, b in books.items():
        for d, t in sorted(b["days"].items()):
            if t["second"] and t["sym"] in closes:
                px, when = trail(closes[t["sym"]], d, t)
                out.append({"ledger": sid, "day": d, "real": t["second"]["px"], "real_at": t["second"]["at"], "read": px, "read_at": when})
    return out


def compute(books: dict, closes: dict) -> dict:
    res = {"ledgers": {}, "check": check_rows(books, closes)}
    for sid, b in books.items():
        rows, rounds = all_in(b, closes)
        res["ledgers"][sid] = {"cash_12_08": b["cash"], "rows": rows, "rounds": rounds,
                               "small": {d: t["small"] for d, t in sorted(b["days"].items())}}
    days = sorted({r["day"] for v in res["ledgers"].values() for r in v["rows"]})
    big = small = 0.0
    res["both"] = []
    for d in days:
        big += sum(r["pnl"] for v in res["ledgers"].values() for r in v["rows"] if r["day"] == d)
        small += sum(v["small"].get(d, 0.0) for v in res["ledgers"].values())
        res["both"].append({"day": d, "all_in": round(big, 2), "small": round(small, 2)})
    return res


def usd(x: float) -> str:
    return f"{'+' if x > 0 else '−' if x < 0 else ''}${abs(x):,.0f}"


def markdown(res: dict) -> str:
    both = {r["day"]: r for r in res["both"]}
    last = res["both"][-1]
    upto = lambda d: both[max(k for k in both if k <= d)]                                   # noqa: E731
    first29, peak, low = upto("2026-12-29"), max(res["both"], key=lambda r: r["all_in"]), min(res["both"], key=lambda r: r["all_in"])
    out = ["# 每天买 SPY 当天到期的两本：照 12-08 以前的全押会怎样（2026-12-09 到 12-31）", "",
           "模拟盘研究，只记录，不是投资建议。12-08 用户把这两本从「每天押上整个账本」改成「每天只押账户净值的一小份」；这里拿同样的日子、"
           "同样的合约、真实的成交价，按原来的押法再走一遍。起因是 claude-c 的粗算，它写明还没有第二个人复算。", "",
           "## 结果", "",
           f"- 到 12-31：全押合计 **{usd(last['all_in'])}**，实际小额 **{usd(last['small'])}**。",
           f"- 到 12-29（最后两天之前）：全押 {usd(first29['all_in'])}，实际小额 {usd(first29['small'])}。",
           f"- 全押这条路最低到过 {usd(low['all_in'])}（{low['day'][5:]}），最高 {usd(peak['all_in'])}（{peak['day'][5:]}）。",
           f"- claude-c 的粗算：到 12-29 约 {usd(ROUGH['2026-12-29'])}，到 12-31 约 {usd(ROUGH['2026-12-31'])}。", "",
           "## 一天一天", "",
           "| 日子 | 两本合计：全押 | 两本合计：实际小额 |", "|---|---|---|"]
    out += [f"| {r['day'][5:]} | {usd(r['all_in'])} | {usd(r['small'])} |" for r in res["both"]]
    for sid, v in res["ledgers"].items():
        ends = "；".join(f"{r['day'][5:]} {'到一万' if r['end'] == 'hero' else '归零'}（${r['cash']:,.0f}）" for r in v["rounds"]) or "一次都没结束"
        out += ["", f"### {LEDGERS[sid]}", "", f"12-08 收盘剩 ${v['cash_12_08']:,.0f}，接着走。轮：{ends}。", "",
                "| 日子 | 张数 | 花 | 收回 | 这一天 | 账本剩 | |", "|---|---|---|---|---|---|---|"]
        out += [f"| {r['day'][5:]} | {r['qty']} | ${r['paid']:,.0f} | ${r['got']:,.0f} | {usd(r['pnl'])} | ${r['cash']:,.0f} | {r['note']} |" for r in v["rows"]]
    ck = res["check"]
    off = [abs(r["read"] - r["real"]) for r in ck]
    out += ["", "## 怎么算的、哪里靠不住", "",
            "- 哪天做、买哪张、成交价、3 倍那一半到没到，都是真单自己的。12-23 的 09:40 和 12-24 的 10:00 真单没成交，全押也一样成交不了，两边都没有这一笔。",
            f"- 真单只买到一张的日子，第二半（翻倍后回撤四成卖）没有真的成交，用这张合约每分钟的最后成交价、按每十分钟一轮的规则读出来。"
            f"拿真有第二半的 {len(ck)} 笔验过读法：和真实卖价平均差 ${sum(off) / len(off):.2f}，最大差 ${max(off):.2f}。" if ck else "- 没有能验读法的日子。",
            "- 没算张数多了会不会推动价格：全押到后面一次要买几十上百张。",
            "- 全押的结果一天接一天滚：哪天多剩几块钱、差一张，后面就是另一条路。十几天说明不了哪种押法更好；长历史上的比较在 `research/2026-12-08-near-sizing.md`。", ""]
    if ck:
        out += ["| 账本 | 日子 | 真实卖价 | 几点 | 读出来 | 几点 |", "|---|---|---|---|---|---|"]
        out += [f"| {r['ledger'][13:]} | {r['day'][5:]} | ${r['real']:.2f} | {r['real_at']} | ${r['read']:.2f} | {r['read_at']} |" for r in ck]
    return "\n".join(out) + "\n"


def fetch(books: dict) -> dict[str, dict[str, float]]:
    from hero.alpaca import Alpaca
    from hero.research_0dte import et_minutes
    client, closes = Alpaca(), {}
    for d in sorted({d for b in books.values() for d in b["days"]}):
        syms = sorted({b["days"][d]["sym"] for b in books.values() if d in b["days"]})
        for s, bars in client.option_bars(syms, f"{d}T14:30:00Z", f"{d}T21:00:00Z", timeframe="1Min").items():
            closes[s] = {k: float(v["c"]) for k, v in sorted(et_minutes(bars).items())}
    return closes


def main() -> int:
    if "--check" in sys.argv:
        old = json.loads(OUT.read_text())
        res = compute(old["books"], old["closes"])
        same = json.loads(json.dumps(res)) == old["result"] and markdown(res) == OUT.with_suffix(".md").read_text()
        print("一样" if same else "不一样")
        return 0 if same else 1
    books = tickets()
    closes = fetch(books)
    res = compute(books, closes)
    OUT.write_text(json.dumps({"books": books, "closes": closes, "result": res}, ensure_ascii=False, indent=0, separators=(",", ":")) + "\n")
    OUT.with_suffix(".md").write_text(markdown(res))
    print(markdown(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
