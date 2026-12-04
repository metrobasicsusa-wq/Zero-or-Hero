"""Buy SPY in the direction of the opening gap, take a little and go, with a stop (owner 12-04: 「开盘缺口方向 买
赚一点就走 会赢吗」「用分钟线加止损测一下」).

Reading written first in notes/experiments.md (12-04, the owner's row). SIP minute bars 2016-01 -> yesterday. Days
with |gap| >= 0.1% (open of the 09:30 bar against the previous day's 15:59 close). Enter at the 09:30 open; exit at
the take-profit or the stop, whichever the minute bars reach first; both inside the same minute counts as the stop
(the side against us); neither by 15:59 -> out at the 15:59 close. 0.02% cost for the round trip. The same grid
fading the gap, side by side. Pick the best cell on 2016-2021 by mean, then read it on 2022-2026. Record only.
Run: python -m hero.research_gap_scalp
"""

from __future__ import annotations

import statistics
import sys
from datetime import date, timedelta

from hero import robust
from hero.research_ideas import save

START, SPLIT = "2016-01-04", "2022-01-01"
MIN_GAP = 0.001
COST = 0.0002
TPS = (0.001, 0.002, 0.003, 0.005)
SLS = (None, 0.001, 0.002, 0.003, 0.005)


def play(bars: dict[str, dict], prev_close: float, tp: float, sl: float | None, fade: bool = False) -> float | None:
    """Return per $1 of one day, or None when the gap is too small / no bars. bars: {"HH:MM": {"o","h","l","c"}}."""
    keys = sorted(k for k in bars if "09:30" <= k <= "15:59")
    if not keys or keys[0] != "09:30" or not prev_close:
        return None
    o = bars["09:30"]["o"]
    gap = o / prev_close - 1
    if abs(gap) < MIN_GAP:
        return None
    d = 1 if gap > 0 else -1
    if fade:
        d = -d
    up, dn = o * (1 + tp), o * (1 - tp)
    for k in keys:
        b = bars[k]
        if d > 0:
            hit_sl = sl is not None and b["l"] <= o * (1 - sl)
            hit_tp = b["h"] >= up
        else:
            hit_sl = sl is not None and b["h"] >= o * (1 + sl)
            hit_tp = b["l"] <= dn
        if hit_sl:
            return -sl - COST
        if hit_tp:
            return tp - COST
    return d * (bars[keys[-1]]["c"] / o - 1) - COST


def grid(days: dict[str, dict[str, dict]]) -> dict:
    order = sorted(days)
    prev = {}
    for a, b in zip(order, order[1:]):
        last = max((k for k in days[a] if k <= "15:59"), default=None)
        if last:
            prev[b] = days[a][last]["c"]
    cells = {}
    for fade in (False, True):
        for tp in TPS:
            for sl in SLS:
                tr = [(d, r) for d in order if d in prev
                      for r in [play(days[d], prev[d], tp, sl, fade)] if r is not None]
                cells[("fade" if fade else "gap", tp, sl)] = tr
    return cells


def stats(tr: list[tuple[str, float]]) -> dict:
    v = [r for _, r in tr]
    yrs: dict[str, list[float]] = {}
    for d, r in tr:
        yrs.setdefault(d[:4], []).append(r)
    return {"n": len(v), "mean": statistics.mean(v) if v else 0.0, "win": sum(1 for x in v if x > 0) / len(v) if v else 0.0,
            "years": {y: statistics.mean(rs) for y, rs in sorted(yrs.items())}}


def report(cells: dict) -> tuple[dict, str]:
    rows = []
    for key, tr in cells.items():
        ins = [x for x in tr if x[0] < SPLIT]
        out = [x for x in tr if x[0] >= SPLIT]
        rows.append({"side": key[0], "tp": key[1], "sl": key[2], "all": stats(tr), "in": stats(ins), "out": stats(out)})
    best = max(rows, key=lambda r: r["in"]["mean"])
    oy = best["out"]["years"]
    ok = best["out"]["mean"] > 0 and sum(1 for v in oy.values() if v > 0) >= 4
    pct = lambda x: f"{x * 100:+.3f}%"
    name = lambda r: f"{'顺着缺口' if r['side'] == 'gap' else '反着缺口'}，赚 {r['tp'] * 100:.1f}% 走，" + (
        "不止损" if r["sl"] is None else f"亏 {r['sl'] * 100:.1f}% 止损")
    L = ["# 开盘顺着缺口买、赚一点就走，加止损（分钟线）", "",
         "用户 12-04：「开盘缺口方向 买 赚一点就走 会赢吗」「用分钟线加止损测一下」。读法跑之前写在 `notes/experiments.md`。"
         f"SPY 券商 SIP 分钟线，{START} 起；缺口 ≥0.1% 的日子 09:30 开盘价进，止盈或止损先碰到就走（同一分钟两边都碰到按止损记），"
         "都没碰到 15:59 走；买卖合计成本 0.02%。只记录。", "",
         "## 全部 40 组（每笔平均，整段）", "", "| 做法 | 笔数 | 每笔平均 | 赢的比例 | 2016–2021 | 2022–2026 |", "|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: -r["all"]["mean"]):
        L.append(f"| {name(r)} | {r['all']['n']} | {pct(r['all']['mean'])} | {r['all']['win']:.0%} | {pct(r['in']['mean'])} | {pct(r['out']['mean'])} |")
    L += ["", "## 事先写好的读法", "",
          f"- 2016–2021 平均最好的一组：**{name(best)}**（{pct(best['in']['mean'])}）。",
          f"- 它在 2022–2026：平均 {pct(best['out']['mean'])}，各年 " + "、".join(f"{y} {pct(v)}" for y, v in oy.items()) + "。",
          "- 结论：" + ("**成立**（线索）：可以提一个只记录的演算账本。" if ok else "**不成立**：日线的结论站住，这个方向放下。"),
          "", robust.table({name(best) + "（整段）": robust.summary(cells[(best["side"], best["tp"], best["sl"])])})]
    rep = {"rows": [{**r, "sl": r["sl"]} for r in rows], "best": name(best), "ok": ok}
    return rep, "\n".join(L) + "\n"


def main() -> None:
    from hero.alpaca import Alpaca
    from hero.research_0dte_names import minutes_by_day
    end = (date.today() - timedelta(days=1)).isoformat()
    days = minutes_by_day(Alpaca(), "SPY", START, end)
    rep, md = report(grid(days))
    save("gap-scalp", rep, md)


if __name__ == "__main__":
    sys.exit(main())
