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
# Names that left, written down from memory before looking, most of them never in the S&P 500: would any have been among the
# 100 by the volume of its time without being on our list? (ticker, a day when it still held it)
LEFT = (("SHPG", "2018-11-30"), ("JUNO", "2018-02-28"), ("AVXS", "2018-04-30"), ("TSRO", "2018-12-31"), ("CAVM", "2018-06-29"),
        ("DVMT", "2018-11-30"), ("VMW", "2023-10-31"), ("LK", "2020-05-29"), ("GWPH", "2021-04-30"), ("SPLK", "2024-02-29"),
        ("AMTD", "2020-09-30"), ("SGEN", "2023-11-30"), ("ALXN", "2021-06-30"), ("BBBY", "2023-03-31"), ("SIVB", "2023-02-28"),
        ("SBNY", "2023-02-28"), ("DIDI", "2022-05-31"), ("SAVE", "2024-10-31"), ("CVET", "2022-09-30"), ("LVGO", "2020-09-30"),
        ("RIDE", "2023-05-31"), ("SNDL", None), ("TLRY", None), ("YNDX", "2022-02-28"), ("HES", "2025-06-30"))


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
    out["left"] = {}
    for s, day in LEFT:
        q = {"symbols": s, "timeframe": "1Day", "start": "2016-12-01", "feed": "sip", "adjustment": "raw", "limit": 10000}
        try:
            b = (client._d("/v2/stocks/bars", {**q, **({"asof": day} if day else {})}) or {}).get("bars", {}).get(s) or []
        except Exception as e:
            out["left"][s] = f"refused: {str(e)[:80]}"
            continue
        x = [(k["t"][:10], float(k["c"]), float(k["c"]) * float(k.get("v") or 0)) for k in b]
        row = {"bars": [x[0][0], x[-1][0], len(x)] if x else None, "should_be_on": [], "on": [], "closest": None}
        for m, v in doc["months"].items():
            i = next((n for n, k in enumerate(x) if k[0] >= m + "-01"), None)
            if i is None or i < 252 or x[i][0][:7] != m or x[i - 1][1] < ru.MIN_PRICE:
                continue
            mean, cut = sum(k[2] for k in x[i - ru.LOOKBACK_DV:i]) / ru.LOOKBACK_DV, v["top"][99][1]
            if row["closest"] is None or mean / cut > row["closest"][1]:
                row["closest"] = [m, round(mean / cut, 2)]
            if mean > cut:
                row["should_be_on"].append(m)
            if any(sym[k[0]] == s for k in v["top"][:100]):
                row["on"].append(m)
        row["missed"] = sorted(set(row["should_be_on"]) - set(row["on"]))
        out["left"][s] = row
        print(s, row["bars"], "closest", row["closest"], "on", len(row["on"]), "missed", row["missed"], flush=True)
    (HERE / "iex.json").write_text(json.dumps(out, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
