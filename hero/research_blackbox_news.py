"""Point-in-time headlines for the black-box tests (research/blackbox/variants/README.md, and every lab experiment under
research/blackbox/lab/ that has an arm with "view": "named").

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


def fetch_days(a: Alpaca, names: list[str], days: list[str]) -> dict:
    out = {}
    for d in days:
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
    return out


DESK_NEWS = ROOT / "research" / "blackbox" / "desk" / "news-all.json"
DESK_FROM, DESK_TO = "2026-05-15", "2026-11-28"


def fetch_all(a: Alpaca, names: list[str], start: str, end: str) -> dict:
    """Every headline for the pool between start and end (the investor's desk filters by date itself)."""
    seen, items = set(), []
    for i in range(0, len(names), BATCH):
        for n in a.news_range(names[i:i + BATCH], start + "T00:00:00Z", end + "T23:59:59Z"):
            if n.get("id") in seen:
                continue
            seen.add(n.get("id"))
            syms = [s for s in (n.get("symbols") or []) if s in names]
            if syms:
                items.append({"t": str(n.get("created_at", ""))[:19], "s": syms, "h": str(n.get("headline", ""))[:220]})
    items.sort(key=lambda x: x["t"])
    print("desk news:", len(items), "headlines", start, "->", end)
    return {"from": start, "to": end, "items": items}


def main() -> None:
    a = Alpaca()
    names = pool()
    if not DESK_NEWS.exists():
        DESK_NEWS.parent.mkdir(parents=True, exist_ok=True)
        DESK_NEWS.write_text(json.dumps(fetch_all(a, names, DESK_FROM, DESK_TO), ensure_ascii=False, separators=(",", ":")))
    if not OUT.exists():
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(fetch_days(a, names, DAYS), ensure_ascii=False, indent=0))
    from hero import blackbox_lab as lab                                   # lab experiments that show names and news
    for cfg_p in sorted(lab.LAB.glob("*/config.json")):
        name = cfg_p.parent.name
        cfg = lab.load_cfg(name)
        if not any(x.get("view") == "named" for x in cfg["arms"].values()):
            continue
        steps, _ = lab.schedule(cfg, lab.data_for(cfg))
        p = cfg_p.parent / "news.json"
        have = json.loads(p.read_text()) if p.exists() else {}
        missing = [d for d in steps if d not in have]
        if missing:
            print(name, "fetching", len(missing), "days")
            have.update(fetch_days(a, names, missing))
            p.write_text(json.dumps(have, ensure_ascii=False, indent=0))


if __name__ == "__main__":
    main()
