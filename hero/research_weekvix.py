"""Does the weekly archive (hero/weekbook.py, eight labels, realised volatility first and the VIX third) beat one
number, the VIX at the last close before the week? (notes/experiments.md 待做 35, 12-26; exploration, record only.)

The archive's code is used unchanged; only the prices differ. Its rival looks up the 60 earlier weeks whose VIX was
closest (by the difference of the logarithms) and reads the share of them in which the thing happened, pulled ten weeks
towards the plain share, as the archive does. Every week sees only the weeks before it and the first 104 are not scored.

  seen    SPY from 2015-12, the stretch on which this was noticed (not evidence)
  A       SPY 1993-01 to 2015-11, never used by the archive
  B       QQQ from 1999 and IWM from 2000, each with an archive of its own, to 2026-12-24 (the VIX is the S&P 500's)

Reading, written before the run: for "moves more than 2%" and "high to low more than 3%", A's two halves (four cells)
must all have a lower Brier score for the VIX, by 0.005 or more over the whole stretch, for "the archive looks at the
wrong number"; in B at least six of the eight cells for "on other symbols too".

Run: python3 -m hero.research_weekvix            (Yahoo daily bars; writes research/2026-12-26-week-vix.{json,md})
     python3 -m hero.research_weekvix --check    (scores the stored weeks again, no network)
"""

from __future__ import annotations

import json
import math
import statistics
import sys
from datetime import datetime, timedelta
from pathlib import Path

from hero import daybook as db
from hero import weekbook as wb

ROOT = Path(__file__).resolve().parent.parent
PATH = ROOT / "research" / "2026-12-26-week-vix.json"
NEAR, END, JUDGED, MARGIN = 60, "2026-12-24", ("big", "range"), 0.005
STRETCHES = {"seen": ("SPY", "2014-11-01", END), "A": ("SPY", "1993-01-01", "2015-11-30"),
             "B-QQQ": ("QQQ", "1999-01-01", END), "B-IWM": ("IWM", "2000-01-01", END)}
QUESTIONS = ("big", "range", "touch", "vix_down")


def rows(ws: list[dict], q: str) -> list[list]:
    """[week, archive, vix, base, happened] for every scored week."""
    ask = wb.OUTCOMES[q][1]
    book, out, past, hits = wb.Book(ws), [], [], 0
    for i, w in enumerate(ws):
        y = ask(w) if w["complete"] and w.get("vix_pre") else None
        if y is None:
            continue
        if i >= wb.WARM and past:
            base = hits / len(past)
            near = sorted(past, key=lambda j: abs(math.log(ws[j]["vix_pre"] / w["vix_pre"])))[:NEAR]
            v = (sum(ask(ws[j]) for j in near) + wb.PRIOR * base) / (len(near) + wb.PRIOR)
            out.append([w["week"], book.read(book.labels[i], i)["q"][q]["p"], round(v, 4), round(base, 4), int(y)])
        past.append(i)
        hits += y
    return out


def brier(rs: list[list], j: int) -> float:
    return statistics.mean((r[j] - r[4]) ** 2 for r in rs)


def table(rs: list[list]) -> dict:
    h = len(rs) // 2
    part = lambda xs: {k: round(brier(xs, j), 5) for k, j in (("archive", 1), ("vix", 2), ("base", 3))}   # noqa: E731
    return {"weeks": len(rs), "from": rs[0][0], "to": rs[-1][0], "share": round(statistics.mean(r[4] for r in rs), 4),
            "all": part(rs), "halves": [part(rs[:h]), part(rs[h:])]}


def verdict(t: dict) -> dict:
    cells = [half["vix"] < half["archive"] for q in JUDGED for half in t["A"][q]["halves"]]
    wide = [t["A"][q]["all"]["archive"] - t["A"][q]["all"]["vix"] >= MARGIN for q in JUDGED]
    other = [half["vix"] < half["archive"] for s in ("B-QQQ", "B-IWM") for q in JUDGED for half in t[s][q]["halves"]]
    return {"A_cells": sum(cells), "A_margins": sum(wide), "holds": all(cells) and all(wide), "B_cells": sum(other),
            "others_too": sum(other) >= 6}


def page(t: dict, v: dict) -> str:
    name = {"seen": "SPY 2017-12 起（看过的，不算证据）", "A": "**SPY 1993–2015（没用过）**", "B-QQQ": "QQQ", "B-IWM": "IWM"}
    md = ["# 每周档案对「只看 VIX」 2026-12-26", "",
          "模拟盘研究，只记录。每周档案找「像现在的过去」时先看过去 20 天的实际波动，VIX 排第三；对手只用上周五的 VIX 找最像的 60 周。"
          "每一周只用它之前的数据，前 104 周不打分。Brier 分越低越准。做法和读法跑之前写在 `notes/experiments.md` 待做 35。", "",
          f"**结论：{'「档案看错了地方」成立' if v['holds'] else '不成立'}**——没用过的年份里四格有 {v['A_cells']} 格只看 VIX 更准，"
          f"两问全期都低 {MARGIN} 以上的有 {v['A_margins']} 问；QQQ、IWM 八格里 {v['B_cells']} 格（线是 6 格，{'换标的也这样' if v['others_too'] else '换标的站不住'}）。", ""]
    for q in QUESTIONS:
        md += [f"## {wb.OUTCOMES[q][0]}" + ("" if q in JUDGED else "（只报数，不判）"), "",
               "| 数据 | 周数 | 发生的比例 | 每周档案 | 只看 VIX | 只报底数 | 前半：档案 / VIX | 后半：档案 / VIX |", "|---|---|---|---|---|---|---|---|"]
        for s in STRETCHES:
            x = t[s][q]
            a, b = x["halves"]
            md.append(f"| {name[s]} | {x['weeks']}（{x['from'][:7]} 到 {x['to'][:7]}） | {x['share']:.0%} | {x['all']['archive']:.3f} | {x['all']['vix']:.3f} | "
                      f"{x['all']['base']:.3f} | {a['archive']:.3f} / {a['vix']:.3f} | {b['archive']:.3f} / {b['vix']:.3f} |")
        md.append("")
    md += ["不足：四段里的周彼此挨着，波动大的时候一起大，独立的样本比周数少；QQQ、IWM 用的是标普的 VIX；60 周、拉 10 周这两个数没有试过别的。", ""]
    return "\n".join(md)


def main() -> int:
    if "--check" in sys.argv:
        rep = json.loads(PATH.read_text())
        t = {s: {q: table(rs) for q, rs in x.items()} for s, x in rep["rows"].items()}
        ok = t == rep["table"] and verdict(t) == rep["verdict"] and PATH.with_suffix(".md").read_text() == page(t, rep["verdict"])
        print("OK" if ok else "the stored tables do not follow from the stored weeks")
        return 0 if ok else 1
    vix = wb.load_vix(datetime(1992, 1, 2, tzinfo=db.ET))
    out = {}
    for s, (sym, start, end) in STRETCHES.items():
        bars = [(d.strftime("%Y-%m-%d"), o, h, l, c) for d, o, h, l, c in
                db.yahoo(sym, "1d", datetime.fromisoformat(start).replace(tzinfo=db.ET), datetime.fromisoformat(END).replace(tzinfo=db.ET) + timedelta(days=1))]
        ws = [w for w in wb.weeks(db.cards([b for b in bars if start <= b[0] <= end], {}), vix) if w["week"] <= end]
        out[s] = {q: rows(ws, q) for q in QUESTIONS}
        print(s, len(bars), "days", bars[0][0], len(ws), "weeks", flush=True)
    t = {s: {q: table(rs) for q, rs in x.items()} for s, x in out.items()}
    v = verdict(t)
    PATH.write_text(json.dumps({"rows": out, "table": t, "verdict": v}, ensure_ascii=False, separators=(",", ":")) + "\n")
    PATH.with_suffix(".md").write_text(page(t, v))
    print(page(t, v))
    return 0


if __name__ == "__main__":
    sys.exit(main())
