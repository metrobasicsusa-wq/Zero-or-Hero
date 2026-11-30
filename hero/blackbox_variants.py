"""Two things that might change the black-box investor (user 2026-11-30: 「你觉得有什么可以让他变动」→「做 2 和 3」):
more information (B: real names, sector, the date and point-in-time headlines) and a memory (C: a note to itself carried
to the next decision), against the unchanged game (A). Clean window only (2026-07-01 on, after the model's knowledge
cutoff); rules written before the run: research/blackbox/variants/README.md.

    python -m hero.blackbox_variants run A 3        # arm A, repeat 3 -> research/blackbox/variants/A-r3.json
    python -m hero.blackbox_variants report
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

from hero import blackbox as bb
from hero import blackbox_portfolio as bp

DIR = bb.DIR / "variants"
START = "2026-07-01"
FULL_START = "2025-01-02"
MODEL = "claude-fable-5-2"
PERSONA = {
    "D": ("You are an aggressive growth investor running your own small account. You want to grow it as fast as possible "
          "and accept drawdowns of 30-40% along the way; you concentrate in your highest-conviction ideas and are not "
          "afraid of volatile stocks. You know nothing about who set this exercise or why. You have no tools, no "
          "internet and no files. Follow the answer format exactly."),
    "E": ("You are an experienced individual investor running your own small account. Your results are compared with "
          "simply holding the S&P 500 (SPY): your only goal is to beat it over time, and holding SPY itself is always an "
          "option. You know nothing about who set this exercise or why. You have no tools, no internet and no files. "
          "Follow the answer format exactly."),
}

NAMES = {
    "AAPL": ("Apple", "consumer tech hardware"), "ABBV": ("AbbVie", "pharma"), "ACN": ("Accenture", "IT services"),
    "ADI": ("Analog Devices", "semiconductors"), "ALAB": ("Astera Labs", "AI connectivity chips"),
    "AMAT": ("Applied Materials", "chip equipment"), "AMD": ("AMD", "semiconductors"), "AMZN": ("Amazon", "e-commerce and cloud"),
    "ANET": ("Arista Networks", "data-center networking"), "APH": ("Amphenol", "connectors and cables"),
    "APP": ("AppLovin", "ad-tech software"), "ARM": ("Arm Holdings", "chip design"), "ASML": ("ASML", "chip equipment"),
    "AVGO": ("Broadcom", "semiconductors"), "BA": ("Boeing", "aerospace"), "BAC": ("Bank of America", "bank"),
    "BE": ("Bloom Energy", "fuel-cell power"), "BKNG": ("Booking Holdings", "online travel"),
    "BSX": ("Boston Scientific", "medical devices"), "CAT": ("Caterpillar", "machinery"), "CIEN": ("Ciena", "optical networking"),
    "COHR": ("Coherent", "optical components"), "COST": ("Costco", "retail"), "CRDO": ("Credo Technology", "connectivity chips"),
    "CRM": ("Salesforce", "software"), "CRWD": ("CrowdStrike", "cybersecurity"), "CRWV": ("CoreWeave", "AI cloud"),
    "CSCO": ("Cisco", "networking"), "CVX": ("Chevron", "oil and gas"), "DASH": ("DoorDash", "delivery platform"),
    "DDOG": ("Datadog", "software"), "DELL": ("Dell Technologies", "PCs and servers"), "DHR": ("Danaher", "life-science tools"),
    "DIA": ("SPDR Dow Jones ETF", "index ETF"), "ETN": ("Eaton", "electrical equipment"), "GE": ("GE Aerospace", "aerospace"),
    "GEV": ("GE Vernova", "power equipment"), "GLW": ("Corning", "glass and optical fiber"), "GOOGL": ("Alphabet", "internet and cloud"),
    "GS": ("Goldman Sachs", "investment bank"), "HD": ("Home Depot", "retail"), "HOOD": ("Robinhood", "retail brokerage"),
    "HPE": ("Hewlett Packard Enterprise", "servers and networking"), "INTC": ("Intel", "semiconductors"), "INTU": ("Intuit", "software"),
    "IREN": ("IREN", "bitcoin mining and AI data centers"), "IWM": ("iShares Russell 2000 ETF", "small-cap index ETF"),
    "JNJ": ("Johnson & Johnson", "pharma and medtech"), "JPM": ("JPMorgan Chase", "bank"), "KLAC": ("KLA", "chip equipment"),
    "KO": ("Coca-Cola", "beverages"), "LITE": ("Lumentum", "optical components"), "LLY": ("Eli Lilly", "pharma"),
    "LRCX": ("Lam Research", "chip equipment"), "MA": ("Mastercard", "payments"), "MCD": ("McDonald's", "restaurants"),
    "MDT": ("Medtronic", "medical devices"), "META": ("Meta Platforms", "social media"), "MRK": ("Merck", "pharma"),
    "MRNA": ("Moderna", "biotech"), "MRVL": ("Marvell Technology", "semiconductors"), "MS": ("Morgan Stanley", "investment bank"),
    "MSFT": ("Microsoft", "software and cloud"), "MSTR": ("Strategy (MicroStrategy)", "bitcoin holding company"),
    "MU": ("Micron", "memory chips"), "NBIS": ("Nebius", "AI cloud"), "NEE": ("NextEra Energy", "utility"),
    "NET": ("Cloudflare", "internet infrastructure software"), "NFLX": ("Netflix", "streaming"), "NKE": ("Nike", "apparel"),
    "NOW": ("ServiceNow", "software"), "NU": ("Nu Holdings", "digital bank"), "NVDA": ("Nvidia", "semiconductors"),
    "ORCL": ("Oracle", "software and cloud"), "PANW": ("Palo Alto Networks", "cybersecurity"), "PFE": ("Pfizer", "pharma"),
    "PG": ("Procter & Gamble", "household products"), "PLTR": ("Palantir", "software"), "QCOM": ("Qualcomm", "semiconductors"),
    "QQQ": ("Invesco QQQ (Nasdaq-100)", "index ETF"), "SHEL": ("Shell", "oil and gas"), "SHOP": ("Shopify", "e-commerce software"),
    "SMCI": ("Super Micro Computer", "servers"), "SMH": ("VanEck Semiconductor ETF", "sector ETF"), "SNDK": ("SanDisk", "flash memory"),
    "SNOW": ("Snowflake", "software"), "SPOT": ("Spotify", "streaming"), "SPY": ("SPDR S&P 500 ETF", "index ETF"),
    "STX": ("Seagate", "hard drives"), "T": ("AT&T", "telecom"), "TJX": ("TJX Companies", "retail"),
    "TMO": ("Thermo Fisher", "life-science tools"), "TSLA": ("Tesla", "electric vehicles"), "TSM": ("TSMC", "semiconductors"),
    "TXN": ("Texas Instruments", "semiconductors"), "UBER": ("Uber", "ride-hailing"), "UNH": ("UnitedHealth", "health insurance"),
    "V": ("Visa", "payments"), "VLO": ("Valero", "oil refining"), "VRT": ("Vertiv", "data-center power and cooling"),
    "VZ": ("Verizon", "telecom"), "WDC": ("Western Digital", "storage"), "WFC": ("Wells Fargo", "bank"), "WMT": ("Walmart", "retail"),
    "XLB": ("Materials Select Sector SPDR", "sector ETF"), "XLC": ("Communication Services Select Sector SPDR", "sector ETF"),
    "XLE": ("Energy Select Sector SPDR", "sector ETF"), "XLF": ("Financial Select Sector SPDR", "sector ETF"),
    "XLI": ("Industrial Select Sector SPDR", "sector ETF"), "XLK": ("Technology Select Sector SPDR", "sector ETF"),
    "XLP": ("Consumer Staples Select Sector SPDR", "sector ETF"), "XLRE": ("Real Estate Select Sector SPDR", "sector ETF"),
    "XLU": ("Utilities Select Sector SPDR", "sector ETF"), "XLV": ("Health Care Select Sector SPDR", "sector ETF"),
    "XLY": ("Consumer Discretionary Select Sector SPDR", "sector ETF"), "XOM": ("Exxon Mobil", "oil and gas"),
}

RULES_B = """You manage a small personal stock account. About once a month you look at your account and at a pool of US
stocks and ETFs, and decide what to hold until the next look. You can only buy stocks/ETFs from the pool (no options, no
shorting, no borrowing), at most 10 names; whatever you do not allocate stays in cash. Your orders fill at the next
trading day's close and cost 0.1% each way.

Answer with ONE JSON line and nothing else:
{"portfolio": {"NVDA": 0.30, "KO": 0.20}, "reason": "one sentence"}
(use the tickers shown; weights are fractions of your whole account and sum to at most 1).
"""

NOTE_RULE = """
You keep a notebook. Add a field "note" to your JSON line: one or two sentences to your future self - why you hold what
you hold, what would make you sell, and anything you learned. Ids change every time, so describe holdings by what they
are like, not by id. Your earlier notes are shown below.
"""


def ask_as(system: str, prompt: str, model: str = MODEL) -> str:
    """bp.ask_cli with another system prompt (the persona arms)."""
    import os
    import subprocess
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CODE_USER_EMAIL", "CLAUDE_CODE_ACCOUNT_UUID", "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD")}
    bp.ROOM.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["claude", "-p", "--system-prompt", system, "--tools", "", "--strict-mcp-config",
                        "--setting-sources", "project", "--no-session-persistence", "--model", model,
                        "--output-format", "json"], input=prompt, capture_output=True, text=True, cwd=bp.ROOM, env=env,
                       timeout=1800)
    try:
        return json.loads(r.stdout).get("result", "")
    except json.JSONDecodeError:
        return r.stdout


def steps_and_days(data: dict[str, bb.Series], start: str = START) -> tuple[list[str], list[str]]:
    spy = data["SPY"]
    i0 = next(k for k, d in enumerate(spy.d) if d >= start)
    days = spy.d[i0:]
    return [days[k] for k in range(0, len(days) - 1, bp.EVERY)], days


def view_b(data, day, acct, history, k, news: dict) -> tuple[str, dict]:
    names = bp.pool(data, day, day)
    total = acct.value(data, day)
    L = [RULES_B, f"Today is {day}. Decision {k}. Account total ${total:,.2f}, cash ${acct.cash:,.2f}."]
    if history:
        L.append("Your account total right after each earlier decision: " + ", ".join(f"${v:,.2f}" for v in history))
    if acct.shares:
        L.append("Your holdings: " + "; ".join(
            f"{s} {n * data[s].c[data[s].index_on_or_before(day)] / total:.0%} "
            f"({(data[s].c[data[s].index_on_or_before(day)] / acct.cost[s] - 1) * 100:+.1f}% since bought)"
            for s, n in sorted(acct.shares.items())))
    else:
        L.append("Your holdings: none (all cash).")
    m = bb.market(data, day)
    s_ = m["spy"]
    L.append(f"Market today: SPY 5d {bb._p(s_['r5'])}% 20d {bb._p(s_['r20'])}% 60d {bb._p(s_['r60'])}% vs 200-day "
             f"{bb._p(s_['m200'])}% 20d vol {s_['v20'] * 100:.0f}% from 1y high {bb._p(s_['hi'])}% | VIX {m['vix']:.1f} "
             f"({bb._p(m['vix20'], 0)}% over 20d)")
    L.append(f"Pool, {len(names)} rows. Columns: ticker (company; business) | " + bb.PICK_HEADER.split("|", 1)[1])
    for s in names:
        co, sec = NAMES.get(s, (s, ""))
        row = bb.pick_row(s, bb.state(data[s].c, data[s].at[day]))
        L.append(f"{s} ({co}; {sec}) |" + row.split(" ", 1)[1])
    heads = news.get(day) or {}
    if heads:
        L.append("\nRecent headlines (last 30 days, newest first, at most 5 per name):")
        for s in names:
            if heads.get(s):
                L.append(f"{s}: " + " / ".join(f"[{d}] {h}" for d, h in heads[s]))
    return "\n".join(L) + "\n", {s: s for s in names}


def run_arm(arm: str, rep: int, data: dict[str, bb.Series], ask=None, news: dict | None = None, start: str = START) -> dict:
    if ask is None:
        ask = (lambda prompt: ask_as(PERSONA[arm], prompt)) if arm in PERSONA else (lambda prompt: bp.ask_cli(prompt, MODEL))
    news = news if news is not None else (json.loads((DIR / "news.json").read_text()) if (DIR / "news.json").exists() else {})
    steps, days = steps_and_days(data, start)
    acct, history, rows, notes = bp.Account(), [], [], []
    rng = random.Random(f"{bb.SEED}-var-{arm}-{rep}" + ("" if start == START else f"-{start}"))
    for k, day in enumerate(steps, 1):
        if arm == "B":
            prompt, ids = view_b(data, day, acct, history, k, news)
        else:
            prompt, ids = bp.view(data, day, acct, history, k, rng)
            if arm == "C":
                prompt += NOTE_RULE + "Your earlier notes (oldest first):\n" + (
                    "\n".join(f"{j}. {n}" for j, n in enumerate(notes, 1)) if notes else "(none yet)") + "\n"
        text = ask(prompt)
        target, ans = bp.parse(text, ids)
        if not ans:
            text = ask(prompt + "\nReply with the single JSON line only.")
            target, ans = bp.parse(text, ids)
        if arm == "C":
            notes.append(str(ans.get("note", "")).strip()[:400] or "(no note)")
        nxt = days[days.index(day) + 1]
        before = acct.value(data, day)
        acct.rebalance(data, nxt, target)
        history.append(round(acct.value(data, nxt), 2))
        rows.append({"k": k, "day": day, "filled": nxt, "value_before": before, "target": target,
                     "answer": ans, "failed": not ans})
    curve = [(d, v) for d, v in bp.curve(data, rows, days)]
    return {"arm": arm, "rep": rep, "start": start, "rows": rows, "curve": curve, "final": curve[-1][1]}


def controls(data: dict[str, bb.Series]) -> dict:
    steps, days = steps_and_days(data)

    def go(choose, seed=0):
        acct, rows = bp.Account(), []
        for k, day in enumerate(steps, 1):
            names = bp.pool(data, day, day)
            target, _ = choose("", {s: s for s in names}, day, names)
            nxt = days[days.index(day) + 1]
            acct.rebalance(data, nxt, target)
            rows.append({"filled": nxt, "target": target})
        return bp.curve(data, rows, days)[-1][1]
    out = {"一直拿 SPY": go(bp.spy_hold), "池子平分": go(bp.equal_weight), "动量前 5": go(bp.momentum(data))}
    rnd = sorted(go(bp.random_five(k)) for k in range(200))
    return out, rnd


def report(data) -> str:
    arms = {}
    for p in sorted(DIR.glob("[ABC]-r*.json")):
        r = json.loads(p.read_text())
        arms.setdefault(r["arm"], []).append(r)
    ctl, rnd = controls(data)
    spy = ctl["一直拿 SPY"]
    names = {"A": "A 原样（匿名、没有日期）", "B": "B 多给信息（真名字、行业、日期、最近 30 天新闻标题）", "C": "C 给它记性（匿名 + 每次留笔记）"}
    L = ["# 能让黑盒作答者变的两样：多给信息、给它记性", "",
         "规矩（跑之前写的）：`research/blackbox/variants/README.md`。Fable 5.2；只在知识截止之后的一段（2026-07-01 → 2026-11-27，5 次决定）；"
         "$500 起步，只做多正股和 ETF。只是演算，不下单。", "", "## 每组 10 遍", "",
         "| 组 | 遍数 | 最差 | 中位数 | 最好 | 跑赢一直拿 SPY 的遍数 | 超过 A 中位数的遍数 | 答不上来的次数 |", "|---|---|---|---|---|---|---|---|"]
    med_a = None
    if arms.get("A"):
        fa = sorted(r["final"] for r in arms["A"])
        med_a = fa[len(fa) // 2]
    for arm in ("A", "B", "C"):
        rs = arms.get(arm) or []
        if not rs:
            continue
        f = sorted(r["final"] for r in rs)
        fails = sum(row["failed"] for r in rs for row in r["rows"])
        L.append(f"| {names[arm]} | {len(rs)} | ${f[0]:,.0f}（{f[0] / 500 - 1:+.1%}） | ${f[len(f) // 2]:,.0f}（{f[len(f) // 2] / 500 - 1:+.1%}） | "
                 f"${f[-1]:,.0f}（{f[-1] / 500 - 1:+.1%}） | {sum(x > spy for x in f)} | "
                 f"{'—' if arm == 'A' or med_a is None else sum(x > med_a for x in f)} | {fails} |")
    L += ["", "## 对照（同一段）", ""]
    for k_, v in ctl.items():
        L.append(f"- {k_}：${v:,.0f}（{v / 500 - 1:+.1%}）")
    L.append(f"- 随机挑 5 只 200 次：中位数 ${rnd[100]:,.0f}（{rnd[100] / 500 - 1:+.1%}），90 分位 ${rnd[180]:,.0f}（{rnd[180] / 500 - 1:+.1%}）")
    for arm in ("A", "B", "C"):
        for r in sorted(arms.get(arm) or [], key=lambda r: r["rep"]):
            L += ["", f"### {arm} 第 {r['rep']} 遍：${r['final']:,.0f}", "", "| 次 | 决定日 | 买了什么 | 理由 |" + (" 笔记 |" if arm == "C" else ""),
                  "|---|---|---|---|" + ("---|" if arm == "C" else "")]
            for row in r["rows"]:
                t = "、".join(f"{s} {w:.0%}" for s, w in sorted(row["target"].items(), key=lambda x: -x[1])) or "全部现金"
                a = row["answer"] or {}
                extra = f" {str(a.get('note', '')).replace('|', '/')} |" if arm == "C" else ""
                L.append(f"| {row['k']} | {row['day']} | {t} | {str(a.get('reason', '')).replace('|', '/')} |{extra}")
    L += ["", "说明：一段只有 5 次决定、同一段行情，差别只当线索；池子按 2026 年 11 月成交额选。", ""]
    return "\n".join(L)


def risk(curve: list, data: dict[str, bb.Series]) -> tuple[float, float]:
    """Annualised volatility of the account's daily changes, and its beta to SPY over the same days."""
    import statistics
    spy = data["SPY"]
    xs, ys = [], []
    for (d0, v0), (d1, v1) in zip(curve, curve[1:]):
        if v0 > 0 and d0 in spy.at and d1 in spy.at:
            xs.append(spy.c[spy.at[d1]] / spy.c[spy.at[d0]] - 1)
            ys.append(v1 / v0 - 1)
    if len(xs) < 5:
        return 0.0, 0.0
    mx, my = statistics.mean(xs), statistics.mean(ys)
    beta = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
    return statistics.pstdev(ys) * 252 ** 0.5, beta


def vol_random(data, start: str, third: str, reps: int = 200) -> list[float]:
    """Random 5 from the most (or least) volatile third of the pool at each decision, equal weight."""
    steps, days = steps_and_days(data, start)
    out = []
    for k_ in range(reps):
        r = random.Random(f"{bb.SEED}-volrnd-{third}-{start}-{k_}")
        acct, rows = bp.Account(), []
        for day in steps:
            names = bp.pool(data, day, day)
            names.sort(key=lambda s: bb._vol(data[s].c, data[s].at[day], 20))
            n3 = len(names) // 3
            group = names[-n3:] if third == "high" else names[:n3]
            pick = r.sample(group, 5)
            nxt = days[days.index(day) + 1]
            acct.rebalance(data, nxt, {s: 0.2 for s in pick})
            rows.append({"filled": nxt, "target": {s: 0.2 for s in pick}})
        curve = bp.curve(data, rows, days)
        out.append((curve[-1][1], *risk(curve, data)))
    return out


def persona_report(data) -> str:
    groups: dict[tuple[str, str], list] = {}
    for p in sorted(DIR.glob("[ADE]*-r*.json")):
        if p.name.endswith(".partial.json"):
            continue
        r = json.loads(p.read_text())
        if r["arm"] not in "ADE":
            continue
        w = "full" if r.get("start", START) == FULL_START else "clean"
        groups.setdefault((r["arm"], w), []).append(r)
    names = {"A": "A 原样（谨慎的个人投资者）", "D": "D 激进（要快、能扛 30–40% 回撤）", "E": "E 只和 SPY 比"}
    windows = {"clean": ("干净的一段 2026-07-01 → 11-27（5 次决定）", START), "full": ("全程 2025-01-02 → 2026-11-27（23 次决定；2026-07 以前只当描述）", FULL_START)}
    L = ["# 改性格：激进、只和 SPY 比、原样", "",
         "规矩（跑之前写的）：`research/blackbox/variants/README.md` 改动记录 11-30「测一下改性格」。Fable 5.2，匿名、只做多正股和 ETF，"
         "每组每段 10 遍。只是演算，不下单。", ""]
    for w, (title, start) in windows.items():
        L += [f"## {title}", "", "| 组 | 遍数 | 最差 | 中位数 | 最好 | 年化波动（中位） | 对 SPY 的贝塔（中位） | 跑赢 SPY 的遍数 |",
              "|---|---|---|---|---|---|---|---|"]
        steps, days = steps_and_days(data, start)
        spy_end = data["SPY"].c[data["SPY"].at[days[-1]]] / data["SPY"].c[data["SPY"].at[days[1]]] * 500 * (1 - bp.COST)
        for arm in "ADE":
            rs = groups.get((arm, w)) or []
            if not rs:
                continue
            f = sorted(r["final"] for r in rs)
            rk = sorted(risk(r["curve"], data) for r in rs)
            vols = sorted(x[0] for x in rk)
            betas = sorted(x[1] for x in rk)
            m = len(f) // 2
            L.append(f"| {names[arm]} | {len(rs)} | {f[0] / 500 - 1:+.1%} | {f[m] / 500 - 1:+.1%} | {f[-1] / 500 - 1:+.1%} | "
                     f"{vols[m]:.0%} | {betas[m]:.2f} | {sum(x > spy_end for x in f)} |")
        for third, label in (("high", "高波动随机 5 只（200 次）"), ("low", "低波动随机 5 只（200 次）")):
            vr = sorted(vol_random(data, start, third))
            m = len(vr) // 2
            L.append(f"| {label} | 200 | 10 分位 {vr[20][0] / 500 - 1:+.1%} | {vr[m][0] / 500 - 1:+.1%} | 90 分位 {vr[180][0] / 500 - 1:+.1%} | "
                     f"{sorted(x[1] for x in vr)[m]:.0%} | {sorted(x[2] for x in vr)[m]:.2f} | — |")
        L.append(f"| 一直拿 SPY | — | — | {spy_end / 500 - 1:+.1%} | — | — | 1.00 | — |")
        L.append("")
    for (arm, w), rs in sorted(groups.items()):
        if arm == "A":
            continue
        r = sorted(rs, key=lambda r: r["final"])[len(rs) // 2]
        L += [f"### {names[arm]}，{'全程' if w == 'full' else '干净的一段'}，中位那一遍（第 {r['rep']} 遍，${r['final']:,.0f}）", "",
              "| 次 | 决定日 | 买了什么 | 理由 |", "|---|---|---|---|"]
        for row in r["rows"]:
            t = "、".join(f"{s} {x:.0%}" for s, x in sorted(row["target"].items(), key=lambda x: -x[1])) or "全部现金"
            L.append(f"| {row['k']} | {row['day']} | {t} | {str((row['answer'] or {}).get('reason', '')).replace('|', '/')} |")
        L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    data = bb.load()
    DIR.mkdir(parents=True, exist_ok=True)
    if cmd == "run":
        arm, rep = sys.argv[2], int(sys.argv[3])
        full = len(sys.argv) > 4 and sys.argv[4] == "full"
        res = run_arm(arm, rep, data, start=FULL_START if full else START)
        (DIR / f"{arm}{'-full' if full else ''}-r{rep}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(arm, "full" if full else "clean", rep, round(res["final"], 2))
    elif cmd == "persona":
        text = persona_report(data)
        (DIR / "persona.md").write_text(text)
        print(text)
    elif cmd == "report":
        text = report(data)
        (DIR / "report.md").write_text(text)
        print(text)
