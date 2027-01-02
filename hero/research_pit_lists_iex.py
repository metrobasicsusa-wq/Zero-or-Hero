"""Experiment 30, check (a): why do our monthly lists (whole-market volume) differ from the ones in use (data/universe)?
The lists in use are ranked by the volume of one exchange (IEX). Here the same names are ranked again by that volume, for
the four months that can be compared: when that gives the lists in use back, the difference is the volume's source and not
a mistake in our lists. Also says how far back the IEX bars go. No returns. Run in GitHub Actions: python -m
hero.research_pit_lists_iex -> research/pit-lists/iex.json
"""

from __future__ import annotations

import json
from pathlib import Path

from hero import research_universe as ru
from hero.alpaca import Alpaca

ROOT = Path(__file__).resolve().parent.parent
HERE = ROOT / "research/pit-lists"
MONTHS = ("2026-10", "2026-11", "2026-12", "2027-01")


def main() -> int:
    doc = json.loads((HERE / "lists.json").read_text())
    live = {m: json.loads((ROOT / f"data/universe/{m}.json").read_text()) for m in MONTHS}
    sym = {k: v["symbol"] for k, v in doc["names"].items()}
    ours = {m: [sym[x[0]] for x in doc["months"][m]["top"]] for m in MONTHS}
    names = sorted({s for m in MONTHS for s in ours[m]} | {s for m in MONTHS for s in live[m]["stocks"]})
    key = {v["symbol"]: ru.company(v["name"] or "", v["symbol"]) for v in doc["names"].values() if v["listed"]}
    client, bars = Alpaca(), {}
    for i in range(0, len(names), 100):
        for s, b in client.daily_bars(names[i:i + 100], "2025-08-01", adjustment="raw").items():
            bars[s] = [(x["t"][:10], float(x["c"]), float(x.get("v") or 0)) for x in b]
    out = {"asked": len(names), "with_bars": len(bars), "months": {}}
    for m in MONTHS:
        ranked = []
        for s, b in bars.items():
            b = [x for x in b if x[0] < live[m]["built_at"][:10]]
            if len(b) >= 252 and b[-1][1] >= ru.MIN_PRICE:
                ranked.append((sum(c * v for _, c, v in b[-ru.LOOKBACK_DV:]) / ru.LOOKBACK_DV, s))
        top = ru.top_by_company(ranked, key, 100)
        use = set(live[m]["stocks"])
        out["months"][m] = {"built_at": live[m]["built_at"], "only_iex_rank": sorted(set(top) - use), "only_in_use": sorted(use - set(top)),
                            "whole_market_only": sorted(set(ours[m][:100]) - use)}
        print(m, out["months"][m], flush=True)
    first = {}
    for s in ("SPY", "AAPL", "TWTR", "NVDA"):
        b = client.daily_bars([s], "2016-01-01", adjustment="raw").get(s) or []
        first[s] = [b[0]["t"][:10], b[-1]["t"][:10], len(b)] if b else None
    out["iex_bars"] = first
    print(first)
    (HERE / "iex.json").write_text(json.dumps(out, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
