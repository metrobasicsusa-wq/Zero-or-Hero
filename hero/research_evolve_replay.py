"""Daily experiment 8, the check: every weekly decision replayed with the engine's own scoring.

research_evolve_persist.py scores each parameter set by slicing one continuous run. The engine (evolve.evaluate)
starts from cash at the warm-up day and again at the train / validation split, and for sets with memory (RSI gating
entries only, rank_buffer, group_cap) the two scores differ. Here every decision day's scores come from
evolve.evaluate itself. What a set earns after a decision day still comes from its continuous series: a live account
does not go back to cash when its parameters change. The readings, the A / B code and the switching cost are
research_evolve_persist's, unchanged.

Scoring 465 decision days x the distinct sets with the engine takes about 75 minutes on four cores, so the scores are
kept in research/cache/evolve-engine-scores.json (6 decimals) and the page is computed from that file.

    python3 -m hero.research_evolve_replay            # from the cached scores: json + page (about 2 minutes)
    python3 -m hero.research_evolve_replay --check    # recompute from the cache, compare with the committed json / page
    python3 -m hero.research_evolve_replay --spot     # re-score five decision days per universe with the engine, compare with the cache
    python3 -m hero.research_evolve_replay --rescore  # redo all the engine scoring (about 75 minutes) and rewrite the cache

Exploration tier: a lead. Nothing here places orders or edits config/ or hero/evolve.py.
"""
import json
import os
import sys
import time

from hero import research_evolve_persist as R

DAY, NAME = "2026-12-13", "evolve-replay"
PATH = R.ROOT / "research" / f"{DAY}-{NAME}.json"
SLICE = R.PATH                                   # the slice version's numbers, for the side-by-side columns
CACHE = R.ROOT / "research" / "cache" / "evolve-engine-scores.json"
PREVIOUS = {"momentum_lookback": 63, "trend_sma": 50, "top_n": 5, "rsi_applies_to_holdings": False, "macro_scale": 1.0,
            "rank_buffer": 4, "group_cap": 2}    # generation 4, the set the 12-12 search replaced
SPOT = 5
CHUNK = 15


def prepare(symbols: list[str], dates: list[str], prices: dict, grid: list[dict], procs: int) -> dict:
    closes = {s: prices[s] for s in symbols}
    dec = R.decision_days(dates)
    R._CTX.clear()
    R._CTX.update({"closes": closes, "grid": grid, "n_days": len(dates), "dec": dec,
                   "wins": [R.window(dates, b) for b in dec]})
    got = R.pmap(R._series_job, list(range(len(grid))), procs)
    S = [g[0] for g in got]
    first: dict = {}
    rep = [first.setdefault(tuple(s), i) for i, s in enumerate(S)]   # sets with the same daily returns share one score
    return {"closes": closes, "dec": dec, "S": S, "rep": rep, "distinct": sorted(set(rep)),
            "rows_slice": [[g[1][k] for g in got] for k in range(len(dec))]}


def engine_rows(ctx: dict, ks: list[int], procs: int, log: str | None = None) -> list[list[float]]:
    """evolve.evaluate for every distinct set on the decision days ks (prepare() has filled R._CTX)."""
    out, t0, distinct = [], time.monotonic(), ctx["distinct"]
    for k0 in range(0, len(ks), CHUNK):
        part = ks[k0: k0 + CHUNK]
        eng = R.pmap(R._engine_job, [(k, i) for k in part for i in distinct], procs)
        out += [eng[j * len(distinct): (j + 1) * len(distinct)] for j in range(len(part))]
        if log:
            print(f"{log}: {len(out)} / {len(ks)} 个决定日，{time.monotonic() - t0:.0f} 秒", flush=True)
    return out


def widen(ctx: dict, short: list[list[float]]) -> list[list[float]]:
    at = {i: j for j, i in enumerate(ctx["distinct"])}
    return [[row[at[r]] for r in ctx["rep"]] for row in short]


def held(ctx: dict, dates: list[str], grid: list[dict], p: dict) -> dict | None:
    """One set held from the first decision day to the end, and where it ranks among all the sets held the same way."""
    if p not in grid:
        return None
    b0, n = ctx["dec"][0], len(dates)
    ms = [R.metrics(R.cut(s, b0, n - 1), dates[b0 + 1:]) for s in ctx["S"]]
    m = ms[grid.index(p)]
    return {"set": R.label(p), "ann": m["ann"], "sharpe": m["sharpe"], "mdd": m["mdd"], "years": m["years"],
            "beats": sum(x["sharpe"] < m["sharpe"] for x in ms), "of": len(ms)}


def study(key: str, name: str, symbols: list[str], dates: list[str], prices: dict, grid: list[dict], cache: dict,
          procs: int) -> dict:
    ctx = prepare(symbols, dates, prices, grid, procs)
    c = cache.get(key) or {}
    days = [dates[b] for b in ctx["dec"]]
    if c.get("days") != days or c.get("sets") != ctx["distinct"]:
        raise SystemExit(f"{CACHE.name} 里「{key}」的决定日或参数组和现在算出来的对不上，先跑 --rescore")
    rows = widen(ctx, c["scores"])
    tops, tops_slice = [R.top(r) for r in rows], [R.top(r) for r in ctx["rows_slice"]]
    a = R.part_a(ctx["S"], rows, ctx["dec"], dates)
    every = [days.index(p["day"]) for p in a["points"]]     # the decision days A actually uses
    return {"name": name, "symbols": symbols, "sets": len(grid), "distinct_sets": len(ctx["distinct"]),
            "decisions": {"n": len(days), "first": days[0], "last": days[-1]},
            "same_top": {"weeks": sum(x == y for x, y in zip(tops, tops_slice)), "of": len(tops),
                         "a_days": sum(tops[k] == tops_slice[k] for k in every), "a_of": len(every)},
            "a": a,
            "b": R.part_b(ctx["S"], rows, ctx["dec"], dates, grid, ctx["closes"][R.REGIME]),
            "notes": R.side_notes(ctx["S"], rows, ctx["dec"], dates, grid),
            "held": {"live": held(ctx, dates, grid, R.LIVE), "previous": held(ctx, dates, grid, PREVIOUS)}}


def universes(prices: dict) -> list[tuple[str, str, list[str]]]:
    return [("main", "主账户股票池", R.UNIVERSE), ("alt", "另一批标的", R.alt_universe(prices, R.UNIVERSE))]


def build(procs: int) -> dict:
    dates, prices = R.load_prices()
    grid, cache = R.combos(), json.loads(CACHE.read_text())
    us = {k: study(k, name, syms, dates, prices, grid, cache, procs) for k, name, syms in universes(prices)}
    rep = {"day": DAY, "prices": {"from": dates[0], "to": dates[-1], "days": len(dates)}, "reading": R.READING,
           "verdict": R.combine(us["main"], us["alt"]), **us}
    return R.rounded(rep)


def rescore(procs: int) -> None:
    dates, prices = R.load_prices()
    grid, out = R.combos(), {}
    for key, _, syms in universes(prices):
        ctx = prepare(syms, dates, prices, grid, procs)
        rows = engine_rows(ctx, list(range(len(ctx["dec"]))), procs, log=key)
        out[key] = {"days": [dates[b] for b in ctx["dec"]], "sets": ctx["distinct"],
                    "scores": [[round(x, 6) for x in r] for r in rows]}
    CACHE.write_text(json.dumps(out, separators=(",", ":")) + "\n")
    print(f"wrote {CACHE.relative_to(R.ROOT)}")


def spot(procs: int) -> int:
    dates, prices = R.load_prices()
    grid, cache, bad = R.combos(), json.loads(CACHE.read_text()), 0
    for key, name, syms in universes(prices):
        ctx = prepare(syms, dates, prices, grid, procs)
        n = len(ctx["dec"])
        ks = sorted({round(j * (n - 1) / (SPOT - 1)) for j in range(SPOT)})
        rows = engine_rows(ctx, ks, procs)
        gap = max(abs(x - y) for k, row in zip(ks, rows) for x, y in zip(row, cache[key]["scores"][k]))
        bad += gap > 1e-6
        print(f"{name}: {len(ks)} 个决定日（{'、'.join(dates[ctx['dec'][k]] for k in ks)}）× {len(ctx['distinct'])} 组，"
              f"和存下来的分数最大差 {gap:.7f}")
    print("OK" if not bad else "对不上")
    return 1 if bad else 0


# ---- page ----
def rule_table(u: dict) -> list[str]:
    b = u["b"]
    yrs = sorted(b["rules"]["now"]["years"])
    out = ["| 做法 | 年化 | 夏普 | 最大回撤 | 换了几次 | " + " | ".join(yrs) + " |", "|---|---|---|---|---|" + "---|" * len(yrs)]

    def line(name: str, m: dict, switches) -> str:
        return (f"| {name} | {R.pct(m['ann'])} | {R.num(m['sharpe'])} | {R.pct(m['mdd'])} | {switches} | "
                + " | ".join(R.pct(m["years"][y], 0) for y in yrs) + " |")

    for key, name, *_ in R.RULES:
        out.append(line(name, b["rules"][key], b["rules"][key]["switches"]))
    st = b["static"]
    out.append(line("不换：324 组的中位数", {"ann": st["ann"]["median"], "sharpe": st["sharpe"]["median"],
                                        "mdd": st["mdd"]["median"], "years": st["years_median"]}, 0))
    for k, name in (("live", "不换：配置里现在这组"), ("previous", "不换：上一代那组")):
        h = u["held"][k]
        if h:
            out.append(line(f"{name}（{h['set']}）", h, 0))
    out.append(line("对照：SPY 拿着不动", b["regime_hold"], 0))
    return out


def report(rep: dict, old: dict) -> str:
    M, A, V = rep["main"], rep["alt"], rep["verdict"]
    L = [f"# 进化的「最好一组」——用引擎自己的打分把每一周原样重放（每日实验 8 的核对，{DAY}）", "",
         "探索档，结果是**线索**，只记录：不下单、不改 `config/`、不改 `hero/evolve.py`。"
         f"这一页是对 `research/{R.PATH.stem}.md`（Fable 做的切片版）最大那条不足的补做：读法、甲 / 乙的算法、换一次扣多少都没动，"
         "只把「每个决定日各组的分数」从切片换成逐组调用 `evolve.evaluate`。", "",
         "## 结论（读法不变）", "",
         f"- **甲（「最好」留不留得住）：{V['a']}**（{M['name']}：{V['a_each'][0]}；{A['name']}：{V['a_each'][1]}）。",
         f"- **乙（规则本身）：{V['b']}**（{M['name']}：{V['b_each'][0]}；{A['name']}：{V['b_each'][1]}）。",
         f"- **换一种门槛：{V['gate']}**（{M['name']}：{V['gate_each'][0]}；{A['name']}：{V['gate_each'][1]}）。",
         "- 合起来的三条判定和切片版一样（主账户股票池的候选，切片版只有门槛 0.35 一种）。切片版自己抽查 7 个决定日只对上 2 个；整段重放下来，两种打分选出同一组的是"
         f" {M['name']} {M['same_top']['weeks']}/{M['same_top']['of']} 周（{R.share(M['same_top']['weeks'] / M['same_top']['of'])}）、"
         f"{A['name']} {A['same_top']['weeks']}/{A['same_top']['of']} 周（{R.share(A['same_top']['weeks'] / A['same_top']['of'])}）"
         "——差别没有抽查看上去那么大，但三四周里有一周不是同一组。",
         "- 按 `notes/experiments.md` 12-12 晚那一行事先写的去向：两批都「没用」→ 进化的正股那一半改成只搜、只报、不自动换（原规则会换成什么照旧每周并排记），"
         "12-12 换上的第 5 代留不留由周日第二遍定。这一页只出数，不改规则。", ""]
    for u, o in ((M, old["main"]), (A, old["alt"])):
        a, b, n = u["a"], u["b"], u["b"]["now_vs_static"]
        L.append(f"- {u['name']}：最高分那组之后 4 周跑赢 {u['sets']} 组中位数 {a['wins']}/{a['n']} 次（{R.share(a['win_share'])}，线 ≥60%），"
                 f"平均每 4 周 {R.pct(a['mean_diff'], 2)}（线 ≥+0.5 个点），中位 {R.pct(a['median_diff'], 2)}，去掉最好 3 次 {R.pct(a['trim_diff'], 2)}。"
                 f"现在的规则夏普 {R.num(b['rules']['now']['sharpe'])}，「不换」的 {u['sets']} 组中位数 {R.num(b['static']['sharpe']['median'])}，"
                 f"差 {n['gap_to_median']:+.2f}（线 ≥+0.10）；跑赢其中 {n['beats']} 组（{R.share(n['beat_share'])}，线 ≥60%），排第 {n['rank']}。")
    L += ["", "## 做法", "",
          f"- 数据、参数组（{M['sets']} 组）、决定日（{M['decisions']['first']} 到 {M['decisions']['last']} 共 {M['decisions']['n']} 个）、窗口、另一批标的，"
          f"都和切片版一样（`hero/research_evolve_persist.py` 的同一批函数）。价格 {rep['prices']['from']} 到 {rep['prices']['to']}，口径见那一页。",
          "- 打分：每个决定日把窗口里的收盘价原样交给 `evolve.evaluate`（预热 210 天、七成训练三成验证、两段各从空仓起跑、取两段夏普里低的）。"
          f"逐日收益完全相同的组只打一次（{M['name']} {M['distinct_sets']} 组、{A['name']} {A['distinct_sets']} 组）。",
          "- 决定日之后拿到的收益，仍然取每组从头连续跑的那条：真账户换参数时手里的仓不会清空重来。所以这里换掉的只是「哪一组算最高分」。",
          "- 甲、乙、稳健性、换一次扣 8 个基点：直接调用切片版的 `part_a` / `part_b`，一行没改。",
          f"- 引擎分数存在 `research/cache/{CACHE.name}`（6 位小数；四核约 75 分钟才算得出一遍），这一页从它算。", "",
          "## 甲：最高分那组之后 4 周（重放 对 切片）", "",
          "| 标的 | 打分 | 次数 | 跑赢中位数 | 平均差 | 中位差 | 去掉最好 3 次 | 最近 3 个月（次数） | 秩相关平均 | 最高分当时 → 4 周后（中位） | 判定 |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for u, o in ((M, old["main"]), (A, old["alt"])):
        for tag, a in (("引擎（重放）", u["a"]), ("切片", o["a"])):
            rec = a["recent"]
            L.append(f"| {u['name']} | {tag} | {a['n']} | {a['wins']}（{R.share(a['win_share'])}） | {R.pct(a['mean_diff'], 2)} | "
                     f"{R.pct(a['median_diff'], 2)} | {R.pct(a['trim_diff'], 2)} | "
                     + (f"{R.pct(rec[0], 2)}（{rec[1]}）" if rec else "—")
                     + f" | {a['rho']['mean']:+.3f} | {R.num(a['score']['median_at_pick'])} → {R.num(a['score']['median_4w_later'])} | **{a['verdict']}** |")
    yrs = sorted(M["a"]["years"])
    L += ["", "重放的各年份（次数 / 跑赢 / 平均差）：", "", "| 标的 | " + " | ".join(yrs) + " |", "|---|" + "---|" * len(yrs)]
    for u in (M, A):
        L.append(f"| {u['name']} | " + " | ".join(f"{u['a']['years'][y]['n']} / {u['a']['years'][y]['wins']} / "
                                                 f"{R.pct(u['a']['years'][y]['mean_diff'], 2)}" for y in yrs) + " |")
    L += ["", f"甲的 {M['a']['n']} 个决定日里，两种打分选出同一组的：{M['name']} {M['same_top']['a_days']}/{M['same_top']['a_of']}，"
          f"{A['name']} {A['same_top']['a_days']}/{A['same_top']['a_of']}。"]
    for u, o in ((M, old["main"]), (A, old["alt"])):
        b, n = u["b"], u["b"]["now_vs_static"]
        L += ["", f"## 乙：逐周往前走——{u['name']}（重放，{b['from']} 到 {b['to']}，{b['weeks']} 周）", ""] + rule_table(u) + [""]
        cands = "、".join(next(nm for k, nm, *_ in R.RULES if k == c) for c in b["candidates"]) or "没有"
        now, was = b["rules"]["now"], o["b"]["rules"]["now"]
        L.append(f"现在的规则夏普 {R.num(now['sharpe'])}，比「不换」的中位数 {n['gap_to_median']:+.2f}，跑赢 {u['sets']} 组里的 {n['beats']} 组"
                 f"（{R.share(n['beat_share'])}），排第 {n['rank']} → **{b['verdict']}**。候选（夏普比现在的规则高 ≥0.10 且换得更少）：{cands}。"
                 f"现在的规则换了 {now['switches']} 次、用过 {now['sets_used']} 组（切片版：夏普 {R.num(was['sharpe'])}、换 {was['switches']} 次）。"
                 "「不换」的两行是那一组从头拿到尾，和别的「不换」一样没有扣换的成本；它们是事后才知道的，只当参照。")
    L += ["", "## 稳健性（乙的逐周收益交给 `hero/robust.py`）", "",
          "| 标的 | 做法 | 周数 | 平均每周 | 去掉最好 3 周 | 中位数 | 赚钱的周 | 最近 3 个月（周数） | 提醒 |", "|---|---|---|---|---|---|---|---|---|"]
    names = {k: nm for k, nm, *_ in R.RULES} | {"hold_mid": "不换（夏普居中的一组）"}
    for u in (M, A):
        for k, r in u["b"]["robust"].items():
            rec = r["recent"]
            L.append(f"| {u['name']} | {names[k]} | {r['n']} | {R.pct(r['mean'], 2)} | {R.pct(r['trim'], 2)} | {R.pct(r['median'], 2)} | "
                     f"{R.share(r['win'])} | " + (f"{R.pct(rec[0], 2)}（{rec[1]}）" if rec else "—") + f" | {'；'.join(r['flags']) or '—'} |")
    recent = [r["recent"][0] for u in (M, A) for r in u["b"]["robust"].values() if r["recent"]]
    L += ["", "「提醒」的线是为一笔几十个点的期权收益定的，周收益碰不到，空着不等于没问题；年份之间的差别看上面两张表。"
          + ("最近 3 个月两批标的上每一行都是负的。" if recent and max(recent) < 0 else ""), "", "## 顺带（只描述，不下结论）", ""]
    for u in (M, A):
        t, lv, pv = u["notes"], u["held"]["live"], u["held"]["previous"]
        L.append(f"- {u['name']}：引擎的最高分和上一周是同一组的有 {t['top_same_as_last_week']}/{t['top_pairs']} 周（{R.share(t['top_same_share'])}），"
                 f"{u['decisions']['n']} 周里当过最高分的一共 {t['distinct_tops']} 组。"
                 f"配置里现在这组（第 5 代，{lv['set']}）从头拿到尾夏普 {R.num(lv['sharpe'])}，跑赢 {lv['of']} 组里的 {lv['beats']} 组，"
                 f"当过 {t['live_set']['weeks_on_top']} 周最高分；上一代那组（{pv['set']}）夏普 {R.num(pv['sharpe'])}，跑赢 {pv['beats']} 组。")
    L += ["", "## 不足", "",
          "- 切片版「不足」里除了「逐日收益切片是近似」那一条，其余都还在：价格只到 2026-11-30（12-05、12-12 两次换参数不在里面，最后一天的价不是收盘价）、"
          "324 组不是引擎搜的 648 组、只有一种策略一段历史、甲只有 116 个窗口、另一批标的有幸存者偏差且 `group_cap` 不起作用、Yahoo 的调整价不是券商那一份。",
          "- 重放只换了打分。真引擎每周六取的是当时券商给的三年日线；这里是今天回头看的调整价，分红往回调过，和当时看到的数不完全一样。",
          "- 「不换：配置里现在这组」在主账户股票池上排得靠前，是拿今天已经知道的整段历史量的——第 5 代是 12-12 才选出来的，"
          "选它用的三年和这张表的后三年重叠。不能当成「这组就是好」的证据。",
          "- 引擎的验证段从空仓起跑、只有 160 多天，起跑差一步分数能差出 0.5 到 1（切片版「对引擎那一遍」看到的）。"
          "这是不是「验证分一周 1.03 → 0.03」那种跳动的来源，这一页没有量。", "",
          "## 重算", "",
          "`python3 -m hero.research_evolve_replay`（从存下来的引擎分数算，四核两分钟左右）；`--check` 重算后和本页的 json、md 比对；"
          "`--spot` 挑五个决定日重新调用引擎、和存下来的分数对；`--rescore` 把引擎分数整个重算一遍（约 75 分钟）。", ""]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    procs = min(4, os.cpu_count() or 1)
    if "--procs" in args:
        procs = int(args[args.index("--procs") + 1])
    if "--rescore" in args:
        rescore(procs)
    if "--spot" in args:
        return spot(procs)
    t0 = time.monotonic()
    rep = build(procs)
    text = json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    md = report(rep, json.loads(SLICE.read_text()))
    md_path = PATH.with_suffix(".md")
    if "--check" in args:
        if not PATH.exists() or not md_path.exists():
            print(f"没有 {PATH.name} / {md_path.name}，先不带参数跑一遍")
            return 1
        bad = R.diff_leaves(json.loads(PATH.read_text()), rep)
        if bad or md_path.read_text() != md:
            print(f"不一致：json 里 {len(bad)} 处" + ("" if md_path.read_text() == md else "，md 也不同"))
            for x in bad[:20]:
                print("  " + x)
            return 1
        print(f"OK（{time.monotonic() - t0:.0f} 秒，{procs} 个进程）")
        return 0
    PATH.write_text(text)
    md_path.write_text(md)
    for u in (rep["main"], rep["alt"]):
        a, b = u["a"], u["b"]
        print(f"{u['name']}: 甲 {a['wins']}/{a['n']} ({a['win_share']:.0%}), 平均差 {a['mean_diff']:+.2%} -> {a['verdict']}; "
              f"乙 现在的规则夏普 {b['rules']['now']['sharpe']:.2f} 对不换中位数 {b['static']['sharpe']['median']:.2f}, "
              f"跑赢 {b['now_vs_static']['beat_share']:.0%} -> {b['verdict']}; 候选 {b['candidates']}; "
              f"和切片同一组 {u['same_top']['weeks']}/{u['same_top']['of']}")
    v = rep["verdict"]
    print(f"合起来: 甲 {v['a']}; 乙 {v['b']}; 换一种门槛 {v['gate']}（{' / '.join(v['gate_each'])}）")
    print(f"wrote {PATH.relative_to(R.ROOT)} and {md_path.relative_to(R.ROOT)}（{time.monotonic() - t0:.0f} 秒，{procs} 个进程）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
