"""Self-evolution: search nearby parameters, adopt only robust out-of-sample improvements.

Each candidate is scored on a training window and a later validation window; the
score is the worse of the two Sharpe ratios, so a parameter set has to work in
both periods. Every decision is appended to journal/evolution.md.

The options half replaced its live set when the best candidate beat it by a clear margin. The stock half
searched and switched the same way until 2026-12-12; since 12-13 it searches and reports only
(AUTO_ADOPT_STOCKS below), and what the old rule would be holding is carried in cfg["evolve_shadow"]. Since 12-27 the
options half reports only as well (AUTO_ADOPT_OPTIONS).
"""

from __future__ import annotations

import copy
import csv
import itertools
import json
from datetime import date
from pathlib import Path

from hero import backtest

GRID = {
    "momentum_lookback": [63, 126, 189],
    "trend_sma": [50, 100, 200],
    "top_n": [3, 5, 8],
    # True: RSI > rsi_max also forces out a held winner. False: RSI only gates new entries.
    "rsi_applies_to_holdings": [True, False],
    # 1.0: macro gauges are only recorded. 0.5: halve the stock book when two or more are flagged.
    "macro_scale": [1.0, 0.5],
    # 11-02 (research/2026-11-02-momentum-fixes.md): a held name keeps its slot while ranked within top_n + 4
    # (turnover halves); at most 2 or 3 picks from one momentum.GROUPS bucket. 0 = off, today's behaviour.
    "rank_buffer": [0, 4],
    "group_cap": [0, 2, 3],
}
DEFAULTS = {"rank_buffer": 0, "group_cap": 0}   # what a config without the key trades like
WARMUP = 210
TRAIN_FRACTION = 0.7
MIN_IMPROVEMENT = 0.15
# 12-13 (daily experiment 8, research/2026-12-13-evolve-replay.md; the reading was written before the run): every
# weekly decision from 2018-01 to 2026-11 replayed with evaluate() below, on the live universe and on a second one.
# The top-scoring set beat the median set over the next four weeks 52% / 59% of the time, by +0.36 / +0.17 points;
# switching on the +0.15 gate had a Sharpe of 0.90 / 0.57 against 0.83 / 0.59 for the median set simply held. Both
# pre-set lines failed on both universes, and the consequence written beforehand was: the stock half searches and
# reports, it does not switch. False = that. True = the rule as it ran through 2026-12-12.
AUTO_ADOPT_STOCKS = False
# 12-26 (daily experiment 23, research/2026-12-27-option-sleeve.md; the reading was written before the prices were
# fetched): the options half walked forward week by week on real option prices, on the live universe and on a second
# one. On one of the two it did worse than simply holding a set, and the line needed both. False = search and report.
AUTO_ADOPT_OPTIONS = False


def evaluate(closes: dict, p: dict, cfg: dict, n: int, macro_closes: dict | None = None) -> dict:
    split = WARMUP + int((n - WARMUP) * TRAIN_FRACTION)
    args = (cfg["regime_symbol"], cfg["risk"]["max_position_pct"])
    train = backtest.run(closes, p, *args, WARMUP, split, macro_closes)
    val = backtest.run(closes, p, *args, split, n, macro_closes)
    return {"train": train, "val": val, "score": min(train["sharpe"], val["sharpe"])}


def _top(start_p: dict, start: dict, scored: list[tuple[dict, dict]]) -> tuple[dict, dict]:
    """The search as it always ran: begin at the set being held, walk the grid in order, move only on a strictly
    higher score."""
    best_p, best = start_p, start
    for p, res in scored:
        if res["score"] > best["score"]:
            best_p, best = p, res
    return best_p, best


def _changed(a: dict, b: dict) -> dict:
    a = {**DEFAULTS, **a}
    return {k: f"{a.get(k)} -> {b[k]}" for k in GRID if a.get(k) != b[k]}


def evolve(cfg: dict, closes: dict, live_curve: list[float], today: date,
           macro_closes: dict | None = None, old_data: bool = False) -> tuple[dict, str]:
    """`old_data`: the prices end too long ago (hero.fresh); the scores are still reported, nothing moves."""
    n = min(len(xs) for xs in closes.values())
    if n < WARMUP + 120:
        return cfg, f"not enough history ({n} days)"

    current = evaluate(closes, cfg["stocks"], cfg, n, macro_closes)
    scored = []
    for combo in itertools.product(*GRID.values()):
        p = {**cfg["stocks"], **dict(zip(GRID, combo))}
        if p["macro_scale"] < 1.0 and not macro_closes:
            continue  # cannot test a macro rule without macro history
        scored.append((p, evaluate(closes, p, cfg, n, macro_closes)))
    best_p, best = _top(cfg["stocks"], current, scored)

    would = best_p is not cfg["stocks"] and best["score"] >= current["score"] + MIN_IMPROVEMENT
    adopt = would and AUTO_ADOPT_STOCKS and not old_data
    new = copy.deepcopy(cfg)
    if adopt:
        new["stocks"] = best_p
        new["generation"] = cfg["generation"] + 1

    live = ""
    if len(live_curve) >= 2:
        live = f"- live return since start: {live_curve[-1] / live_curve[0] - 1:+.2%} over {len(live_curve)} days\n"
    report = (
        f"## {today.isoformat()} — generation {new['generation']}\n"
        f"{live}"
        f"- current score {current['score']:.2f} (train {current['train']['sharpe']:.2f}, "
        f"val {current['val']['sharpe']:.2f}, val DD {current['val']['max_drawdown']:.1%})\n"
        f"- best score {best['score']:.2f} (train {best['train']['sharpe']:.2f}, "
        f"val {best['val']['sharpe']:.2f}, val DD {best['val']['max_drawdown']:.1%}) {_changed(cfg['stocks'], best_p) or ''}\n"
        f"- decision: {'ADOPT' if adopt else 'keep'}\n"
    )
    if not AUTO_ADOPT_STOCKS:
        report += _shadow(cfg, new, closes, n, macro_closes, scored, today, old_data)
    return new, report


def _shadow(cfg: dict, new: dict, closes: dict, n: int, macro_closes: dict | None, scored: list, today: date,
            old_data: bool = False) -> str:
    """Record only: the set the old rule (switch when the best beats the set held by MIN_IMPROVEMENT) would be
    holding. It starts as the live set and moves on its own from there; new["evolve_shadow"] carries it to next week
    with every move it made, so the two paths can be compared later. Nothing here touches new["stocks"]."""
    was = cfg.get("evolve_shadow") or {}
    held = {**cfg["stocks"], **{k: v for k, v in (was.get("stocks") or {}).items() if k in GRID}}
    same = all({**DEFAULTS, **held}.get(k) == {**DEFAULTS, **cfg["stocks"]}.get(k) for k in GRID)
    held_res = next((res for p, res in scored if all(p[k] == {**DEFAULTS, **held}.get(k) for k in GRID)), None)
    if held_res is None:
        held_res = evaluate(closes, held, cfg, n, macro_closes)
    top_p, top = _top(held, held_res, scored)
    move = top_p is not held and top["score"] >= held_res["score"] + MIN_IMPROVEMENT and not old_data
    path = list(was.get("path") or [])
    if move:
        path.append([today.isoformat(), {k: top_p[k] for k in GRID}])
    now = top_p if move else held
    new["evolve_shadow"] = {"since": was.get("since") or today.isoformat(), "stocks": {k: {**DEFAULTS, **now}[k] for k in GRID},
                            "path": path}
    holding = "the live set" if same else f"{ {k: {**DEFAULTS, **held}[k] for k in GRID} } (score {held_res['score']:.2f})"
    return (f"- stock search is report-only (since 2026-12-13); the old rule, tracked as a shadow since "
            f"{new['evolve_shadow']['since']} ({len(path)} switches): holding {holding}; "
            + (f"it would ADOPT {_changed(held, top_p)} (best {top['score']:.2f})" if move else "it would keep")
            + "\n")


OPTION_KEYS = ("target_delta", "take_profit", "stop_loss", "exit_dte", "allocation")


def evolve_options(cfg: dict, rep: dict, old_data: bool = False) -> tuple[dict, str]:
    """Apply the options parameter search (hero.research_evolve_options.run) under the stock search's gate.

    rep["would_adopt"] is that module's verdict: the best set traded at least MIN_VAL_TRADES times in the
    validation window and scores MIN_IMPROVEMENT above the live set, scored like evaluate() on the combined
    stock + options daily returns. Adopting writes its delta, DTE window, take-profit, stop-loss, exit day and
    allocation into cfg["options"] and bumps the generation; max_positions and the guards stay as they are.
    """
    from hero.research_evolve_options import MIN_VAL_TRADES

    cur, best = rep["current"], rep["best"]
    would = bool(rep.get("would_adopt")) and not old_data     # its own prices are checked in its module; this is the stock side
    adopt = would and AUTO_ADOPT_OPTIONS
    new = copy.deepcopy(cfg)
    if adopt:
        bp = best["params"]
        new["options"].update({k: bp[k] for k in OPTION_KEYS})
        new["options"]["min_dte"], new["options"]["max_dte"] = bp["dte"]
        new["generation"] = cfg["generation"] + 1
    live = {k: cfg["options"].get(k) for k in OPTION_KEYS}
    live["dte"] = [cfg["options"].get("min_dte"), cfg["options"].get("max_dte")]
    want = {k: (list(v) if k == "dte" else v) for k, v in best["params"].items()}
    changed = {k: f"{live[k]} -> {want[k]}" for k in live if live[k] != want[k]}
    report = (f"- options: current score {cur['score']:.2f} (val {cur['val']:.2f}, {cur['val_trades']} val trades, "
              f"options P&L {cur['opt_pnl']:+,.0f}); best {best['score']:.2f} (val {best['val']:.2f}, "
              f"{best['val_trades']} val trades, P&L {best['opt_pnl']:+,.0f}) {changed or ''}\n"
              f"- options decision: {'ADOPT' if adopt else 'keep'}"
              + ("" if would or not changed else f" (needs >= {MIN_VAL_TRADES} validation trades and +{MIN_IMPROVEMENT:.2f})")
              + ("" if AUTO_ADOPT_OPTIONS else f"; report-only since 2026-12-27, the old rule would {'ADOPT' if would else 'keep'}")
              + "\n")
    p = rep.get("paused")
    if p:
        report += (f"- options entries paused since {p['since']}: on paper {p['closed']} closed, {p['total']:+,.0f}, without the best three "
                   f"{p['without_best3']:+,.0f}; the line to start again is {'MET' if p['met'] else 'not met'}\n")
    return new, report


def briefing_accuracy(scores_path: Path) -> str:
    """Report-only line on how the pre-market briefings' predictions scored.

    Rows come from macro/briefings/scores.csv (date,kind,prediction,result,source), written
    by the briefing/review routines. kind is "prediction", "direction" (close against the previous close),
    "direction_oc" (close against the open) or "against_gap"; result is hit, miss or na. This never feeds
    parameter selection.
    """
    if not scores_path.exists():
        return ""
    with open(scores_path, newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return ""
    parts = []
    # 11-15: "direction" is scored on the close against the previous close, which hands the call the gap that had
    # already happened (30 days: 67%, and never once against the gap); "direction_oc" is the same call scored on the
    # open-to-close move, the only part still to come when the briefing is written (11 of 24, 46%)
    # 11-16 (owner: "三件都同意，改吧"): the briefing no longer says bullish / bearish. It states the gap and
    # answers one question, "will SPY end the day on the other side of its open from the gap" (against_gap). The
    # two older kinds stop growing. (The midday "up or down from 12:00" call is scored in
    # exchange/claude/pm-dir-scores.md by the close routine, not here.)
    for kind, label in (("prediction", "predictions"), ("direction", "bias vs SPY"), ("direction_oc", "bias after the open"),
                        ("against_gap", "against the gap")):
        rs = [r["result"].strip() for r in rows if r["kind"].strip() == kind]
        hit, miss = rs.count("hit"), rs.count("miss")
        if hit + miss:
            parts.append(f"{label} {hit}/{hit + miss} ({hit / (hit + miss):.0%})")
        if rs.count("na"):
            parts.append(f"{label} unverifiable {rs.count('na')}")
    days = len({r["date"] for r in rows})
    return f"- briefing accuracy (record only, {days} days): {', '.join(parts) or 'nothing verified yet'}\n"


def save(cfg: dict, report: str, cfg_path: Path, log_path: Path) -> None:
    cfg_path.write_text(json.dumps(cfg, indent=2) + "\n")
    header = "" if log_path.exists() else "# Evolution log\n\n"
    with open(log_path, "a") as f:
        f.write(header + report + "\n")
