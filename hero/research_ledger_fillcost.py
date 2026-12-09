"""To-do 4b (12-09, daytime): the real fill cost of the other ledgers, and experiment 4's long histories re-read at it.

Experiment 4 (research/2026-12-08-ledger-stop.md) called a ledger "the rule itself" when its long history averaged
<= 0. Checking it showed that this sign hangs on the cost the backtest assumed (10% paid on each side for wk-trend and
overnight; at 5% they turn positive). This measures what a buy really costs, from the live journal of the multi-ledger
account, with the pairing of hero/research_near_fillcost.py:

  each filled buy is paired with the last order placed before it (same ledger, same contract, same day); where the
  broker's quote was logged at the order (from 11-20 on): half spread = (ask - bid) / 2 / mid, and the paper fill
  against mid. c = the median half spread of a method's quoted buys. The sell side has no mid in the journal, so c
  stands in for it (as on 12-07).

The reading was written in notes/experiments.md before running (to-do 4b on 12-08, the record row on 12-09):
  every trade r of a long history is moved to cost c: (1 + r) * (1 + c0) / (1 - c0) * (1 - c) / (1 + c) - 1, with c0
  the backtest's own cost. Mean <= 0 -> experiment 4's class A stands; > 0 -> that ledger's "stop" is withdrawn and it
  is classed again by experiment 4's rules. A method with fewer than 10 quoted buys is "cannot be measured".
  Added after counting the quoted buys and before computing any cost: the same kind of contract pooled (the three
  weekly ledgers, the three dip-week ledgers) gives a reference c, shown beside, which does not change the verdict.

Exploration only: no network, no orders, no config. No order or execution ids leave this module.
Run: python -m hero.research_ledger_fillcost
"""

from __future__ import annotations

import json
import random
import statistics

from hero import goal, robust
from hero import research_ledger_stop as ls
from hero import research_near_fillcost as nf

ROOT = ls.ROOT
NAME = "2026-12-09-ledger-fillcost"
SEED = 20261209
END = "2026-12-08"                 # the same trades as experiment 4; quoted buys up to this day
MIN_QUOTED = 10
FAMILIES = {"wk 三本（趋势 / 动量 / 新闻）": ("wk-trend", "wk-momo", "wk-news"),
            "dipweek 三本": ("dipweek", "dipweek-hold", "dipweek-take")}
MARKS = (0.05, 0.02)               # two fixed costs shown for every history, for scale


def backtest_cost(method: str) -> float:
    note = goal.PRIORS[method][2] or ""
    return 0.10 if "10%" in note else 0.05


def move(r: float, c0: float, c: float) -> float:
    """A result per $1 computed with c0 paid on each side, re-stated with c paid on each side."""
    return (1 + r) * (1 + c0) / (1 - c0) * (1 - c) / (1 + c) - 1


def break_even(mean: float, c0: float) -> float | None:
    """The cost on each side at which the history's mean is zero (None when it loses even for free)."""
    gross = (1 + mean) * (1 + c0) / (1 - c0)
    return (gross - 1) / (gross + 1) if gross > 1 else None


def quoted_buys() -> tuple[dict[str, list[dict]], dict[str, int]]:
    evs = [e for e in nf.lines(nf.JOURNAL / "trades.jsonl")
           if e.get("kind") in ("sleeve_buy", "sleeve_fill") and e.get("sleeve") and not e.get("dry_run")]
    rows, _ = nf.buys(evs)
    by, fills = {}, {}
    for r in rows:
        if r["day"] > END:
            continue
        m = goal.method(r["ledger"])
        fills[m] = fills.get(m, 0) + 1
        if r["mid"] is not None:
            by.setdefault(m, []).append(r)
    return by, fills


def cost(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    hs, fm = [r["half_spread"] for r in rows], [r["fill_vs_mid"] for r in rows]
    return {"n": len(rows), "days": len({r["day"] for r in rows}), "c": round(statistics.median(hs), 5),
            "c_mean": round(statistics.mean(hs), 5), "c_max": round(max(hs), 5),
            "fill_vs_mid": round(statistics.median(fm), 5), "mid": round(statistics.median(r["mid"] for r in rows), 2),
            "first": min(r["day"] for r in rows), "last": max(r["day"] for r in rows)}


def run() -> dict:
    by, fills = quoted_buys()
    costs = {m: cost(rs) for m, rs in sorted(by.items())}
    fam = {name: cost([r for m in ms for r in by.get(m, [])]) for name, ms in FAMILIES.items()}
    fam_of = {m: name for name, ms in FAMILIES.items() for m in ms}
    trades = [t for t in goal.load(today="2026-12-09") if t["day"] <= END]
    priors = ls.prior_rows()
    old = json.loads((ROOT / "research" / "2026-12-08-ledger-stop.json").read_text())
    old_class = {m: r["class"] for m, r in old["main"].items()} if isinstance(old.get("main"), dict) else \
        {r["method"]: r["class"] for r in old.get("main", [])}
    rng, out = random.Random(SEED), {}
    for m in sorted(priors):
        rows, c0 = priors[m], backtest_cost(m)
        end = max(d for d, _ in rows)
        base = robust.summary(rows, end=end)
        live = ls.stats([t for t in trades if t["method"] == m], END)
        own = costs.get(m)
        r = {"backtest_cost": c0, "prior_n": base["n"], "prior_mean": base["mean"], "prior_trim": base["trim"],
             "break_even": break_even(base["mean"], c0), "live_n": live["n"] if live else 0,
             "live_mean": live["mean"] if live else None, "quoted": own, "fills": fills.get(m, 0),
             "class_exp4": old_class.get(m), "family": fam_of.get(m),
             "at_marks": {str(c): statistics.mean(move(x, c0, c) for _, x in rows) for c in MARKS}}

        def reread(c: float) -> dict:
            moved = [(d, move(x, c0, c)) for d, x in rows]
            s = robust.summary(moved, end=end)
            res = {"c": c, "mean": s["mean"], "trim": s["trim"], "recent": s["recent"], "flags": s["flags"]}
            if live:
                means = ls.draw_means(rng, [x for _, x in moved], live["n"])
                boot = {"p5": ls.pctl(means, 0.05), "p95": ls.pctl(means, 0.95),
                        "rank": sum(x < live["mean"] for x in means) / len(means)}
                res["boot"] = boot
                res["class"], res["why"] = ls.classify(live, s, boot)
            return res

        if own and own["n"] >= MIN_QUOTED:
            r["measured"] = reread(own["c"])
            r["verdict"] = "甲坐实" if r["measured"]["mean"] <= 0 else f"换到实测成本后平均为正，重分为{r['measured'].get('class', '—')}"
        else:
            r["verdict"] = f"量不了（带报价的买入 {own['n'] if own else 0} 笔，不到 {MIN_QUOTED}）"
        if r["family"] and fam[r["family"]] and fam[r["family"]]["n"] >= MIN_QUOTED:
            r["reference"] = reread(fam[r["family"]]["c"])
        out[m] = r
    return {"end": END, "seed": SEED, "min_quoted": MIN_QUOTED, "costs": costs, "families": fam, "fills": fills,
            "histories": out}


def pct(x, d: int = 1) -> str:
    return "—" if x is None else f"{x * 100:+.{d}f}%".replace("-", "−")


def plain(x, d: int = 2) -> str:
    return "—" if x is None else f"{x * 100:.{d}f}%"


def report(rep: dict) -> str:
    h, costs, fam = rep["histories"], rep["costs"], rep["families"]
    measured = [m for m, r in h.items() if "measured" in r]
    stands = [m for m in measured if h[m]["measured"]["mean"] <= 0]
    turned = [m for m in measured if h[m]["measured"]["mean"] > 0]
    cannot = [m for m, r in h.items() if "measured" not in r]
    L = [f"# 其余账本的真实成交成本，和按它重读的长历史（待做 4b，线索）{NAME[:10]}", "",
         "**探索档，线索，不是结论。**只研究，不下单、不改配置。读法在 `notes/experiments.md`（12-08 晚待做 4b、12-09 记录表），跑之前写的，照做没有改。", "",
         "## 结论", "",
         f"- 日志从 11-20 起才在下单时记报价。到 {rep['end']}，带报价的买入一共 {sum(c['n'] for c in costs.values())} 笔，"
         f"够 {rep['min_quoted']} 笔、能按读法量的做法只有：" + "、".join(f"`{m}`（{c['n']} 笔，半个价差中位数 {plain(c['c'])}）" for m, c in costs.items() if c["n"] >= rep["min_quoted"]) + "。",
         f"- 按读法，有长历史的 {len(h)} 种做法里：" + (f"量得了的 {len(measured)} 种（" + "、".join(f"`{m}`" for m in measured) + "）" if measured else "没有一种量得了") +
         f"；**量不了的 {len(cannot)} 种**（" + "、".join(f"`{m}`" for m in cannot) + "）。",
         ("- 量得了的里面，换到实测成本后平均仍 ≤ 0（甲坐实）：" + ("、".join(f"`{m}`" for m in stands) or "没有") +
          "；平均为正：" + ("、".join(f"`{m}` {pct(h[m]['measured']['mean'])}（重分为{h[m]['measured'].get('class', '—')}）" for m in turned) or "没有") + "。") if measured else "",
         "- **实验 4 里「还在下真单、长历史为负」的三本（`wk-trend`、`overnight`、`dipweek-hold`）自己都量不了**（带报价的买入 "
         + "、".join(f"`{m}` {(costs.get(m) or {'n': 0})['n']} 笔" for m in ("wk-trend", "overnight", "dipweek-hold")) + "）。下面的同类参考只说明「如果成本和同类一样」会在哪一边。",
         ]
    for name, c in fam.items():
        if not c:
            continue
        members = [m for m, r in h.items() if r["family"] == name and "reference" in r]
        L.append(f"- 同类参考 · {name}：带报价的买入 {c['n']} 笔 / {c['days']} 天，半个价差中位数 **{plain(c['c'])}**（平均 {plain(c['c_mean'])}，最宽 {plain(c['c_max'])}），成交对中间价的中位数 {pct(c['fill_vs_mid'], 2)}。按这个成本："
                 + "；".join(f"`{m}` 的长历史平均 {pct(h[m]['prior_mean'])} → **{pct(h[m]['reference']['mean'])}**（去掉最好 3 笔 {pct(h[m]['reference']['trim'])}）" for m in members) + "。")
    L += ["", "## 每种做法量到的成本（带报价的买入）", "",
          "| 做法 | 成交的买入 | 其中带报价（笔 / 天） | 半个价差：中位数 / 平均 / 最宽 | 成交对中间价（中位数） | 合约中间价（中位数） | 从哪天到哪天 |", "|---|---|---|---|---|---|---|"]
    for m, c in sorted(costs.items(), key=lambda kv: -kv[1]["n"]):
        L.append(f"| `{m}` | {rep['fills'].get(m, 0)} | {c['n']} / {c['days']} | {plain(c['c'])} / {plain(c['c_mean'])} / {plain(c['c_max'])} | {pct(c['fill_vs_mid'], 2)} | ${c['mid']:.2f} | {c['first'][5:]} 到 {c['last'][5:]} |")
    for name, c in fam.items():
        if c:
            L.append(f"| {name} | — | {c['n']} / {c['days']} | {plain(c['c'])} / {plain(c['c_mean'])} / {plain(c['c_max'])} | {pct(c['fill_vs_mid'], 2)} | ${c['mid']:.2f} | {c['first'][5:]} 到 {c['last'][5:]} |")
    L += ["", "## 长历史按成本重读", "",
          "「盈亏平衡」= 买卖各付多少成本时，长历史的平均正好是 0（「—」= 不花成本也是亏的）。「实验 4」是昨晚按回测成本分的类（空 = 不在亏钱的 22 种里）。", "",
          "| 做法 | 实验 4 | 回测成本 | 长历史平均（回测成本下，笔数） | 各 5% | 各 2% | 盈亏平衡 | 自己量到的 c（笔） | 换到 c 的平均 / 去掉最好 3 笔 | 同类参考 c | 参考下的平均 | 按读法 |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for m, r in h.items():
        own, me, ref = r["quoted"], r.get("measured"), r.get("reference")
        L.append(f"| `{m}` | {r['class_exp4'] or ''} | 各 {r['backtest_cost']:.0%} | {pct(r['prior_mean'])}（{r['prior_n']}） | {pct(r['at_marks']['0.05'])} | {pct(r['at_marks']['0.02'])} | "
                 f"{plain(r['break_even'], 1) if r['break_even'] is not None else '—'} | {plain(own['c']) + '（' + str(own['n']) + '）' if own else '没有'} | "
                 f"{pct(me['mean']) + ' / ' + pct(me['trim']) if me else '—'} | {plain(ref['c']) if ref else '—'} | {pct(ref['mean']) if ref else '—'} | {r['verdict']} |")
    L += ["", "## 不足", "",
          "1. **样本很小、时间很短。**报价 11-20 才开始记，只有 12 个交易日左右；最多的一种也只有二十几笔。中位数会随几笔变。",
          "2. **只量了买入那一边。**卖出没有中间价，用买入的 c 代替；到期前的卖出（尤其快到期、快归零的合约）价差通常更宽，所以真实的来回成本多半比这里高。",
          "3. **半个价差是报价上的成本，不是成交。**模拟盘的成交对中间价的中位数另列在表里；真钱下单在宽价差的合约上不一定能成交在这个位置。",
          "4. **换算是按比例的近似。**回测里的止盈是按「买入价的几倍」触发的，成本变了触发的日子会略有不同，这里没有重放，只把每笔结果按比例挪了成本。",
          "5. **同类参考不是那一本自己的成本。**同一套挑法、同一类合约，但挑到的股票不同；参考只用来说方向，按读法那几本仍是「量不了」。",
          "6. 长历史和账本规则的出入、有效样本比笔数小这些，见 `research/2026-12-08-ledger-stop.md` 的「不足」，这里不重复。", ""]
    return "\n".join(x for x in L if x is not None)


def main() -> None:
    rep = run()
    out = ROOT / "research"
    (out / f"{NAME}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str) + "\n")
    (out / f"{NAME}.md").write_text(report(rep))
    print(f"wrote research/{NAME}.md / .json")


if __name__ == "__main__":
    main()
