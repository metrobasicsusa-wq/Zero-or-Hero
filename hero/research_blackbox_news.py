"""Point-in-time headlines for the black-box variants test (research/blackbox/variants/README.md).

For each decision day of the clean window, the Benzinga headlines (via Alpaca's news API) of every pool name in the
30 calendar days up to that day's close, newest first, at most 5 per name. Runs on GitHub Actions (the keys live
there): `research.yml` with study=blackbox_news writes research/blackbox/variants/news.json.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from hero.alpaca import Alpaca

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "research" / "blackbox" / "variants" / "news.json"
DAYS = ["2026-07-01", "2026-07-31", "2026-08-31", "2026-09-30", "2026-10-29"]
PER_NAME, BATCH = 5, 20


def pool() -> list[str]:
    prices = json.loads((ROOT / "research" / "blackbox" / "prices.json").read_text())
    return sorted(s for s in prices if s != "VIX")


def main() -> None:
    a = Alpaca()
    names = pool()
    out = {}
    for d in DAYS:
        start = (date.fromisoformat(d) - timedelta(days=30)).isoformat() + "T00:00:00Z"
        end = d + "T21:00:00Z"                                    # that day's close, New York
        got: dict[str, list] = {s: [] for s in names}
        for i in range(0, len(names), BATCH):
            for n in a.news_range(names[i:i + BATCH], start, end):
                for s in n.get("symbols") or []:
                    if s in got:
                        got[s].append([str(n.get("created_at", ""))[:10], str(n.get("headline", ""))[:200]])
        out[d] = {s: sorted(v, reverse=True)[:PER_NAME] for s, v in got.items() if v}
        print(d, sum(len(v) for v in out[d].values()), "headlines for", len(out[d]), "names")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=0))


if __name__ == "__main__":
    main()
