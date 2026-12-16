"""The loss line for real-order ledgers (owner, 12-16: 「老账本加止损线」).

A 做法 is the ledgers that share an id once the size (-500 / -1000 / -2000) is dropped. When the real orders of a 做法
have lost LINE dollars in total (closed tickets only, proceeds - paid, from journal-s500/sleeves.json: the ledger's own
books, which are corrected against the broker, not the trade log, which keeps the first uncorrected line), its ledgers
stop opening new tickets (`stop_entries` in config/s500.json) and a plan twin keeps recording the same rule.

Read-only. It prints where every 做法 stands and names the ones that are over the line and still open tickets; the
config change itself is made by hand after the close (17:25 routine, every trading day; the Saturday routine prints
the table). Plan-only ledgers are not real orders and are not counted.

Run: python3 -m hero.loss_line
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LINE = 1000.0


def family(sid: str) -> str:
    return re.sub(r"-(500|1000|2000)$", "", sid)


def standing(specs: list[dict], state: dict, line: float = LINE) -> list[dict]:
    """One row per 做法 with real-order ledgers: net of closed tickets, how many, and which ledgers still open tickets."""
    real = {s["id"]: s for s in specs if not s.get("plan_only")}
    plan = {s["id"] for s in specs if s.get("plan_only")}
    rows: dict[str, dict] = {}
    for sid in list(real) + [x for x in state if x not in real and x not in plan]:
        r = rows.setdefault(family(sid), {"family": family(sid), "net": 0.0, "n": 0, "wins": 0, "open": 0,
                                           "live": [], "stopped": [], "gone": []})
        book = state.get(sid) or {}
        for t in book.get("closed") or []:
            pnl = float(t.get("proceeds") or 0) - float(t.get("paid") or 0)
            r["net"] += pnl
            r["n"] += 1
            r["wins"] += pnl > 0
        r["open"] += len(book.get("open") or [])
        spec = real.get(sid)
        r["gone" if spec is None else "stopped" if spec.get("stop_entries") else "live"].append(sid)
    out = []
    for r in rows.values():
        r["net"] = round(r["net"], 2)
        r["over"] = r["net"] <= -line
        r["left"] = round(r["net"] + line, 2)          # what it may still lose before the line
        r["to_stop"] = r["live"] if r["over"] else []
        out.append(r)
    return sorted(out, key=lambda r: r["net"])


def table(rows: list[dict], line: float = LINE) -> str:
    head = ["| 做法 | 真单已平 | 赢 | 累计 | 离线还剩 | 还在下单的 | 已停的 |", "|---|---|---|---|---|---|---|"]
    body = [f"| {r['family']} | {r['n']} | {r['wins']} | {r['net']:+,.0f} | "
            f"{'过线' if r['over'] else format(r['left'], ',.0f')} | {'、'.join(r['live']) or '—'} | "
            f"{'、'.join(r['stopped'] + r['gone']) or '—'} |" for r in rows]
    stop = [sid for r in rows for sid in r["to_stop"]]
    tail = (f"\n过线（累计 ≤ −${line:,.0f}）还在下单的：{'、'.join(stop)}——收盘后加 stop_entries。" if stop
            else f"\n没有过线（累计 ≤ −${line:,.0f}）还在下单的。")
    return "\n".join(head + body) + tail


def main() -> int:
    cfg = json.loads((ROOT / "config" / "s500.json").read_text(encoding="utf-8"))
    state = json.loads((ROOT / "journal-s500" / "sleeves.json").read_text(encoding="utf-8")).get("sleeves", {})
    print(table(standing(cfg["sleeves"]["list"], state)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
