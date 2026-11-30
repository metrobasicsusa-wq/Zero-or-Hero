"""The black-box lab: one bench for many rounds of the "fresh, blind investor" test (user 2026-11-30: 「我想先把环境全部
搭好，这样子就可以黑盒测试好几轮不同的了」). How to use it: research/blackbox/lab/README.md.

An experiment is a folder research/blackbox/lab/<name>/ with a config.json (the window, how often it decides, the arms:
persona, what it sees, memory, extra instruction, model) and a README.md written before any run. The bench renders
the prompts, asks a fresh tool-free chat for every decision (no project files, no account email), keeps the books
(next-close fills, 0.1% a side, long stocks/ETFs only), resumes where a run stopped (a usage limit stops the queue
cleanly), and writes one standard report with the controls (SPY, equal weight, momentum, random, risk-matched random).

    python -m hero.blackbox_lab new <name>            # config + README skeleton
    python -m hero.blackbox_lab check <name>          # dates, number of calls, news needed, sample prompts
    python -m hero.blackbox_lab run <name> [arms] [reps] [parallel]   # e.g. run persona-weekly A,D 1-5 5
    python -m hero.blackbox_lab report <name>
    python -m hero.blackbox_lab prices                # refresh research/blackbox/prices.json from Yahoo (forward runs)

A config with "end": "latest" keeps going: refresh the prices, run again, and each run continues with the decisions
that became due. Only records; no orders, no change to config/.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import statistics
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from hero import blackbox as bb
from hero import blackbox_portfolio as bp
from hero import blackbox_variants as bv
from hero import robust
from hero.strategies import momentum as mom

LAB = bb.DIR / "lab"
SIGNALS = ("momentum_screen", "regime", "bear")
SIGNAL_INTRO = ("\nA research service you subscribe to sends you these signals each time. They may or may not help; use "
                "them however you like.\n")
PERSONAS = {
    "default": bp.SYSTEM,
    "aggressive": bv.PERSONA["D"],
    "beat_spy": bv.PERSONA["E"],
    "conservative": ("You are a cautious investor running your own small account. Protecting the money comes first: you "
                     "avoid losses of more than about 10% and prefer steady, well-established holdings and cash when unsure. "
                     "You know nothing about who set this exercise or why. You have no tools, no internet and no files. "
                     "Follow the answer format exactly."),
}
VIEWS = ("anon", "named")
TEMPLATE = {
    "question": "一句话：这一轮想知道什么",
    "start": "2026-07-01",
    "end": "2026-11-27",
    "every": 5,
    "cash": 500.0,
    "model": "claude-fable-5-2",
    "reps": 5,
    "parallel": 5,
    "arms": {
        "A": {"label": "原样", "persona": "default", "view": "anon", "memory": False, "extra": ""},
        "D": {"label": "激进", "persona": "aggressive", "view": "anon", "memory": False, "extra": ""},
    },
}
README = """# {name}

**这一页和 config.json 在跑之前写好、提交**；之后只在末尾「改动记录」追加。只是演算：不下单、不改 `config/`。

## 想知道什么

{question}

## 设置（config.json，锁定的指纹 {digest}）

- 窗口 {start} → {end}，每 {every} 个交易日决定一次，共 {n_steps} 次；每组 {reps} 遍；本金 ${cash:.0f}；模型 {model}。
- 组：
{arms}
- 预计调用 {calls} 次（不含答不上来的重试）。

## 怎么读（事先写死）

- 报每组最后总值的最差 / 中位数 / 最好、年化波动和对 SPY 的贝塔、跑赢一直拿 SPY 的遍数；
- 每次决定到下一次之间，组合对池子平均的超额（交给 `hero/robust.py`：去掉最好 3 次、中位数、各年份）；
- 对照：一直拿 SPY、池子平分、动量前 5、随机挑 5 只、高波动随机、低波动随机（各 200 次）；
- 某组赚得多但和同样风险的随机组合差不多，算「多扛了风险」，不算本事；
- 窗口在 2026-06 以前的部分作答者可能认得出行情，只当描述；样本小的一律只当线索。

## 改动记录

- {today}：第一版，跑之前写。
"""


class CallFailed(Exception):
    pass


class QuotaHit(CallFailed):
    pass


# ---------------------------------------------------------------- config

def folder(name: str) -> Path:
    return LAB / name


def load_cfg(name: str) -> dict:
    cfg = json.loads((folder(name) / "config.json").read_text())
    for k in ("start", "end", "every", "arms"):
        if k not in cfg:
            raise SystemExit(f"config.json 缺 {k}")
    for arm, a in cfg["arms"].items():
        if a.get("persona", "default") not in PERSONAS and not str(a.get("persona", "")).startswith("custom:"):
            raise SystemExit(f"{arm}: persona 只能是 {', '.join(PERSONAS)} 或 custom:<一段英文>")
        if a.get("view", "anon") not in VIEWS:
            raise SystemExit(f"{arm}: view 只能是 anon 或 named")
        bad = [x for x in a.get("signals") or [] if x not in SIGNALS]
        if bad:
            raise SystemExit(f"{arm}: signals 只能是 {', '.join(SIGNALS)}，不认识 {bad}")
        if int(a.get("voters", 1)) < 1:
            raise SystemExit(f"{arm}: voters 至少 1")
    return cfg


def digest(cfg: dict) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def data_for(cfg: dict) -> dict[str, bb.Series]:
    return bb.load(end="9999-12-31" if cfg["end"] == "latest" else cfg["end"])


def schedule(cfg: dict, data: dict[str, bb.Series]) -> tuple[list[str], list[str]]:
    """Decision days (each needs a next session to fill on) and every session of the window."""
    spy = data["SPY"]
    days = [d for d in spy.d if d >= cfg["start"]]
    return [days[k] for k in range(0, len(days) - 1, int(cfg["every"]))], days


def system_for(a: dict) -> str:
    p = a.get("persona", "default")
    return p[len("custom:"):].strip() if p.startswith("custom:") else PERSONAS[p]


# ---------------------------------------------------------------- our signals, point in time

_GSPC: list | None = None


def _gspc() -> list[tuple[str, float]]:
    global _GSPC
    if _GSPC is None:
        _GSPC = [tuple(x) for x in json.loads((LAB / "_data" / "gspc.json").read_text())]
    return _GSPC


def strategy_params() -> dict:
    return json.loads((bb.ROOT / "config" / "strategy.json").read_text())["stocks"]


def screen(data, day: str) -> dict[str, float]:
    """The main account's momentum rule run on the whole pool with closes up to `day` (its own parameters)."""
    closes = {s: data[s].c[:data[s].at[day] + 1] for s in bp.pool(data, day, day)}
    return mom.target_weights(closes, strategy_params(), "SPY", 0.2)


def signal_text(names: list[str], data, day: str, ids: dict[str, str]) -> str:
    back = {sym: pid for pid, sym in ids.items()}
    L = [SIGNAL_INTRO]
    if "momentum_screen" in names:
        w = screen(data, day)
        picks = ", ".join(f"{back.get(sym, sym)} {x:.0%}" for sym, x in sorted(w.items(), key=lambda kv: -kv[1])) or "nothing qualifies (all cash)"
        L.append("- Momentum screen (ranks the pool by its 63-day gain, keeps names above their 50-day average with RSI under "
                 "80, holds the top 8 at up to 20% each and 80% invested in total, and cuts to 30% of that when SPY is "
                 f"below its 200-day average): {picks}.")
    if "regime" in names:
        c = data["SPY"].c[:data["SPY"].at[day] + 1]
        L.append(f"- Market regime: SPY is {'above' if mom.is_bullish(c) else 'BELOW'} its 200-day average.")
    if "bear" in names:
        from hero import scout
        r = scout.bear_reading([x for x in _gspc() if x[0] <= day])
        v = r.get("verdict")
        if v == "near_high":
            txt = f"the S&P 500 is {abs(r['now']) * 100:.1f}% below its high - not in a decline worth measuring."
        elif v == "bear":
            txt = f"the S&P 500 has fallen {abs(r['depth']) * 100:.0f}% from its high: a bear market by the usual 20% line."
        elif "p" in r:
            txt = (f"the S&P 500 is {abs(r['now']) * 100:.1f}% below its high (worst so far {abs(r['depth']) * 100:.1f}%). Since 1950, "
                   f"{r['bears']} of the {r['n']} declines that got this deep went on to a 20% bear market ({r['p']:.0%}).")
        else:
            txt = f"the S&P 500 is {abs(r['now']) * 100:.1f}% below its high."
        L.append("- Bear-market gauge: " + txt)
    return "\n".join(L) + "\n"


def combine(portfolios: list[dict[str, float]]) -> dict[str, float]:
    """The vote: average the voters' weights (an empty answer counts as all cash), keep the 10 heaviest names, and
    scale them back up to the voters' average invested share."""
    if not portfolios:
        return {}
    avg: dict[str, float] = {}
    for p in portfolios:
        for s_, x in p.items():
            avg[s_] = avg.get(s_, 0.0) + x / len(portfolios)
    invested = sum(avg.values())
    top = dict(sorted(avg.items(), key=lambda kv: -kv[1])[:bp.MAX_NAMES])
    t = sum(top.values())
    return {s_: x * invested / t for s_, x in top.items()} if t > 0 else {}


# ---------------------------------------------------------------- one chat

def ask(system: str, prompt: str, model: str) -> str:
    """A fresh chat with no project files, tools, MCP servers or account email."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CODE_USER_EMAIL", "CLAUDE_CODE_ACCOUNT_UUID", "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD")}
    bp.ROOM.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["claude", "-p", "--system-prompt", system, "--tools", "", "--strict-mcp-config",
                        "--setting-sources", "project", "--no-session-persistence", "--model", model,
                        "--output-format", "json"], input=prompt, capture_output=True, text=True, cwd=bp.ROOM, env=env,
                       timeout=1800)
    try:
        out = json.loads(r.stdout)
    except json.JSONDecodeError:
        out = {"is_error": True, "result": (r.stdout or r.stderr)[-300:]}
    text = str(out.get("result", ""))
    if out.get("is_error") or not text.strip():
        low = text.lower()
        if any(w in low for w in ("limit", "quota", "usage", "rate")):
            raise QuotaHit(text[:200])
        raise CallFailed(text[:200])
    return text


def page(cfg: dict, a: dict, data, day: str, acct: bp.Account, history: list[float], k: int,
         rng: random.Random, notes: list[str], news: dict) -> tuple[str, dict]:
    if a.get("view", "anon") == "named":
        prompt, ids = bv.view_b(data, day, acct, history, k, news)
    else:
        prompt, ids = bp.view(data, day, acct, history, k, rng)
    if a.get("memory"):
        prompt += bv.NOTE_RULE + "Your earlier notes (oldest first):\n" + (
            "\n".join(f"{j}. {n}" for j, n in enumerate(notes, 1)) if notes else "(none yet)") + "\n"
    if a.get("signals"):
        prompt += signal_text(a["signals"], data, day, ids)
    if a.get("extra"):
        prompt += "\nAdditional instruction: " + a["extra"].strip() + "\n"
    return prompt, ids


# ---------------------------------------------------------------- one run (resumable)

def run_one(name: str, cfg: dict, arm: str, rep: int, data, asker=None) -> dict:
    a = cfg["arms"][arm]
    path = folder(name) / "runs" / f"{arm}-r{rep}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = json.loads(path.read_text())["rows"] if path.exists() else []
    news_p = folder(name) / "news.json"
    news = json.loads(news_p.read_text()) if news_p.exists() else {}
    model = a.get("model") or cfg.get("model", "claude-fable-5-2")
    system = system_for(a)
    asker = asker or (lambda prompt: ask(system, prompt, model))
    steps, days = schedule(cfg, data)
    acct, history, notes, rows = bp.Account(float(cfg.get("cash", 500))), [], [], []
    rng = random.Random(f"{bb.SEED}-lab-{name}-{arm}-{rep}")
    for k, day in enumerate(steps, 1):
        prompt, ids = page(cfg, a, data, day, acct, history, k, rng, notes, news)
        nxt = days[days.index(day) + 1]
        if k <= len(saved) and not saved[k - 1].get("failed"):
            row = saved[k - 1]                                               # replay what was answered before
        else:
            if a.get("view") == "named" and day not in news:
                raise CallFailed(f"{day} 没有新闻（先在工作流上跑 blackbox_news）")
            try:
                votes = []
                for _ in range(int(a.get("voters", 1))):
                    text = asker(prompt)
                    target, ans = bp.parse(text, ids)
                    if not ans:
                        text = asker(prompt + "\nReply with the single JSON line only.")
                        target, ans = bp.parse(text, ids)
                    votes.append((target, ans))
            except CallFailed:
                _save(path, cfg, arm, rep, rows, data, days, status="stopped")
                raise
            if len(votes) == 1:
                target, ans = votes[0]
                row = {"k": k, "day": day, "filled": nxt, "target": target, "answer": ans, "failed": not ans}
            else:
                good = [v for v in votes if v[1]]
                target = combine([t for t, _ in votes])
                ans = {"reason": f"vote of {len(votes)}: " + " || ".join(str(x.get("reason", ""))[:160] for _, x in good),
                       "guess_year": (good[0][1].get("guess_year") if good else None),
                       "note": (good[0][1].get("note") if good else None)}
                row = {"k": k, "day": day, "filled": nxt, "target": target, "answer": ans, "failed": not good,
                       "votes": [{"target": t, "answer": x} for t, x in votes]}
        before = acct.value(data, day)
        acct.rebalance(data, nxt, row["target"])
        history.append(round(acct.value(data, nxt), 2))
        if a.get("memory"):
            notes.append(str((row.get("answer") or {}).get("note", "")).strip()[:400] or "(no note)")
        rows.append({**row, "value_before": before})
        _save(path, cfg, arm, rep, rows, data, days, status="running")
    return _save(path, cfg, arm, rep, rows, data, days, status="done")


def _save(path, cfg, arm, rep, rows, data, days, status) -> dict:
    cv = bp.curve(data, rows, days) if rows else []
    rec = {"arm": arm, "rep": rep, "status": status, "config": digest(cfg), "rows": rows, "curve": cv,
           "final": cv[-1][1] if cv else float(cfg.get("cash", 500)),
           "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    path.write_text(json.dumps(rec, ensure_ascii=False, indent=1))
    return rec


def parse_reps(s: str | None, cfg: dict) -> list[int]:
    if not s:
        return list(range(1, int(cfg.get("reps", 5)) + 1))
    if "-" in s:
        lo, hi = s.split("-")
        return list(range(int(lo), int(hi) + 1))
    return [int(x) for x in s.split(",")]


def run(name: str, arms: list[str] | None = None, reps: list[int] | None = None, parallel: int | None = None,
        asker_for=None) -> dict:
    """Every (arm, rep) job, a few at a time; the first usage-limit stop lets the running jobs end and starts no more."""
    cfg = load_cfg(name)
    data = data_for(cfg)
    arms = arms or list(cfg["arms"])
    reps = reps or parse_reps(None, cfg)
    jobs = [(a, r) for a in arms for r in reps]
    done, stopped, failed = [], [], []
    hit = {"quota": False}

    def job(a, r):
        if hit["quota"]:
            return a, r, "skipped"
        try:
            run_one(name, cfg, a, r, data, asker_for(a) if asker_for else None)
            return a, r, "done"
        except QuotaHit as e:
            hit["quota"] = True
            return a, r, f"quota: {e}"
        except CallFailed as e:
            return a, r, f"failed: {e}"

    with ThreadPoolExecutor(max_workers=parallel or int(cfg.get("parallel", 5))) as ex:
        for f in as_completed([ex.submit(job, a, r) for a, r in jobs]):
            a, r, st = f.result()
            (done if st == "done" else stopped if st.startswith(("quota", "skipped")) else failed).append((a, r, st))
            print(a, r, st, flush=True)
    return {"done": done, "stopped": stopped, "failed": failed, "quota": hit["quota"]}


# ---------------------------------------------------------------- controls and report

def control_runs(cfg, data, choose, reps: int = 1, seed: str = "") -> list[dict]:
    steps, days = schedule(cfg, data)
    out = []
    for k_ in range(reps):
        r = random.Random(f"{bb.SEED}-labctl-{seed}-{k_}")
        acct, rows = bp.Account(float(cfg.get("cash", 500))), []
        for day in steps:
            names = bp.pool(data, day, day)
            target = choose(names, day, r)
            nxt = days[days.index(day) + 1]
            acct.rebalance(data, nxt, target)
            rows.append({"filled": nxt, "target": target, "day": day})
        cv = bp.curve(data, rows, days)
        out.append({"rows": rows, "curve": cv, "final": cv[-1][1]})
    return out


def _vol20(data, s, day):
    return bb._vol(data[s].c, data[s].at[day], 20)


def controls(cfg, data, reps: int = 200) -> dict:
    def mom(names, day, r):
        def m(s):
            c, i = data[s].c, data[s].at[day]
            return c[i - 21] / c[i - 250] - 1
        return {s: 0.2 for s in sorted(names, key=m, reverse=True)[:5]}

    def third(which):
        def choose(names, day, r):
            ns = sorted(names, key=lambda s: _vol20(data, s, day))
            n3 = len(ns) // 3
            return {s: 0.2 for s in r.sample(ns[-n3:] if which == "high" else ns[:n3], 5)}
        return choose
    extra = {}
    if any("momentum_screen" in (a.get("signals") or []) for a in cfg["arms"].values()):
        extra["照着动量筛选机械地买"] = control_runs(cfg, data, lambda n, d, r: screen(data, d))
    return {**extra, "一直拿 SPY": control_runs(cfg, data, lambda n, d, r: {"SPY": 1.0}),
            "池子平分": control_runs(cfg, data, lambda n, d, r: {s: 1 / len(n) for s in n}),
            "动量前 5": control_runs(cfg, data, mom),
            "随机挑 5 只": control_runs(cfg, data, lambda n, d, r: {s: 0.2 for s in r.sample(sorted(n), 5)}, reps, "rnd"),
            "高波动随机 5 只": control_runs(cfg, data, third("high"), reps, "high"),
            "低波动随机 5 只": control_runs(cfg, data, third("low"), reps, "low")}


def excess_by_decision(cfg, data, rows) -> list[tuple[str, float]]:
    """Each decision's holdings from its fill to the next fill, against the pool's equal-weight average."""
    out = []
    fills = [r["filled"] for r in rows]
    _, days = schedule(cfg, data)
    for j, r in enumerate(rows):
        a, b = r["filled"], (fills[j + 1] if j + 1 < len(fills) else days[-1])
        if a == b or not r["target"]:
            continue
        names = [s for s in bp.pool(data, r["day"], r["day"]) if a in data[s].at and b in data[s].at]
        if not names:
            continue
        pool_ret = statistics.mean(data[s].c[data[s].at[b]] / data[s].c[data[s].at[a]] - 1 for s in names)
        w = {s: x for s, x in r["target"].items() if a in data[s].at and b in data[s].at}
        tot = sum(w.values())
        if tot <= 0:
            continue
        port = sum(x * (data[s].c[data[s].at[b]] / data[s].c[data[s].at[a]] - 1) for s, x in w.items()) / tot
        out.append((r["day"], port - pool_ret))
    return out


def report(name: str) -> str:
    cfg = load_cfg(name)
    data = data_for(cfg)
    runs: dict[str, list[dict]] = {}
    for p in sorted((folder(name) / "runs").glob("*-r*.json")):
        r = json.loads(p.read_text())
        runs.setdefault(r["arm"], []).append(r)
    ctl = controls(cfg, data)
    spy = ctl["一直拿 SPY"][0]["final"]
    cash = float(cfg.get("cash", 500))
    steps, days = schedule(cfg, data)
    L = [f"# 黑盒实验台：{name}", "", f"想知道什么：{cfg.get('question', '')}", "",
         f"窗口 {cfg['start']} → {days[-1]}，每 {cfg['every']} 个交易日决定一次（{len(steps)} 次），本金 ${cash:.0f}；"
         f"config 指纹 {digest(cfg)}。规矩见同目录 README.md。只是演算，不下单。", "",
         "## 每组", "", "| 组 | 遍数（跑完 / 中断） | 最差 | 中位数 | 最好 | 年化波动（中位） | 对 SPY 贝塔（中位） | 跑赢 SPY | 每次决定的超额（平均 / 赚的比例） | 答不上来 |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    rob = {}
    for arm, a in cfg["arms"].items():
        rs = runs.get(arm) or []
        if not rs:
            L.append(f"| {arm} {a.get('label', '')} | 0 | — | — | — | — | — | — | — | — |")
            continue
        f = sorted(r["final"] for r in rs)
        rk = sorted((bv.risk(r["curve"], data) for r in rs if len(r["curve"]) > 5), key=lambda x: x[0])
        m = len(f) // 2
        ex = [x for r in rs for x in excess_by_decision(cfg, data, r["rows"])]
        rob[f"{arm} {a.get('label', '')}"] = robust.summary(ex, extra_cost=0.0) if ex else None
        n_done = sum(r["status"] == "done" for r in rs)
        L.append(f"| {arm} {a.get('label', '')} | {n_done} / {len(rs) - n_done} | {f[0] / cash - 1:+.1%} | {f[m] / cash - 1:+.1%} | "
                 f"{f[-1] / cash - 1:+.1%} | {(rk[len(rk) // 2][0] if rk else 0):.0%} | "
                 f"{(sorted(x[1] for x in rk)[len(rk) // 2] if rk else 0):.2f} | {sum(x > spy for x in f)} | "
                 f"{(statistics.mean(x for _, x in ex) * 100 if ex else 0):+.2f}% / {(sum(x > 0 for _, x in ex) / len(ex) if ex else 0):.0%} | "
                 f"{sum(row.get('failed', False) for r in rs for row in r['rows'])} |")
    L += ["", "## 对照（同一段、同样的成交和成本）", "", "| 对照 | 次数 | 10 分位 | 中位数 | 90 分位 | 年化波动（中位） | 对 SPY 贝塔（中位） |", "|---|---|---|---|---|---|---|"]
    for k_, rs in ctl.items():
        f = sorted(r["final"] for r in rs)
        rk = sorted(bv.risk(r["curve"], data) for r in rs)
        q = lambda v, p: v[min(int(p * len(v)), len(v) - 1)]
        L.append(f"| {k_} | {len(rs)} | {q(f, 0.1) / cash - 1:+.1%} | {q(f, 0.5) / cash - 1:+.1%} | {q(f, 0.9) / cash - 1:+.1%} | "
                 f"{q(sorted(x[0] for x in rk), 0.5):.0%} | {q(sorted(x[1] for x in rk), 0.5):.2f} |")
    if any(rob.values()):
        L += ["", robust.table(rob, title="每次决定对池子平均的超额（每次当一笔）")]
    anon = [row for arm, a in cfg["arms"].items() if a.get("view", "anon") == "anon" for r in runs.get(arm, []) for row in r["rows"]]
    if anon:
        hit = sum(str((row.get("answer") or {}).get("guess_year", ""))[:4] == row["day"][:4] for row in anon) / len(anon)
        L += ["", f"防偷看：匿名组 {len(anon)} 次决定里猜中年份 {hit:.0%}。"]
    for arm, rs in runs.items():
        r = sorted(rs, key=lambda r: r["final"])[len(rs) // 2]
        L += ["", f"### {arm} 中位那一遍（第 {r['rep']} 遍，${r['final']:,.0f}）", "", "| 次 | 决定日 | 买了什么 | 理由 |", "|---|---|---|---|"]
        for row in r["rows"]:
            t = "、".join(f"{s} {x:.0%}" for s, x in sorted(row["target"].items(), key=lambda x: -x[1])) or "全部现金"
            L.append(f"| {row['k']} | {row['day']} | {t} | {str((row.get('answer') or {}).get('reason', '')).replace('|', '/')} |")
    L += ["", "说明：池子按 2026 年 11 月的成交额选（多是过去涨上来的公司）；2026-07 以前作答者可能认得出行情；样本小的只当线索。", ""]
    text = "\n".join(L)
    (folder(name) / "report.md").write_text(text)
    return text


# ---------------------------------------------------------------- set-up helpers

def new(name: str) -> Path:
    d = folder(name)
    if (d / "config.json").exists():
        raise SystemExit(f"{name} 已经有 config.json")
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.json").write_text(json.dumps(TEMPLATE, ensure_ascii=False, indent=1))
    return d


def check(name: str, write: bool = True) -> dict:
    """What the run will do: decision days, calls, news needed, and each arm's first prompt (sample-prompts/)."""
    cfg = load_cfg(name)
    data = data_for(cfg)
    steps, days = schedule(cfg, data)
    reps = int(cfg.get("reps", 5))
    calls = len(steps) * reps * sum(int(a.get("voters", 1)) for a in cfg["arms"].values())
    need_news = any(a.get("view") == "named" for a in cfg["arms"].values())
    news_p = folder(name) / "news.json"
    have = set(json.loads(news_p.read_text())) if news_p.exists() else set()
    missing = [d for d in steps if d not in have] if need_news else []
    out = {"steps": steps, "calls": calls, "need_news": need_news, "news_missing": missing, "digest": digest(cfg),
           "before_cutoff": sum(d < "2026-07-01" for d in steps)}
    if write:
        sp = folder(name) / "sample-prompts"
        sp.mkdir(exist_ok=True)
        for arm, a in cfg["arms"].items():
            news = json.loads(news_p.read_text()) if news_p.exists() else {}
            prompt, _ = page(cfg, a, data, steps[0], bp.Account(float(cfg.get("cash", 500))), [], 1,
                             random.Random(f"{bb.SEED}-lab-{name}-{arm}-1"), [], news)
            (sp / f"{arm}.txt").write_text("=== SYSTEM PROMPT ===\n" + system_for(a) + "\n\n=== MESSAGE ===\n" + prompt)
        readme = folder(name) / "README.md"
        if not readme.exists():
            arms = "\n".join(f"  - **{arm} {a.get('label', '')}**：性格 {a.get('persona', 'default')}、看到 {a.get('view', 'anon')}、"
                             f"记性 {'有' if a.get('memory') else '没有'}{('、信号 ' + '、'.join(a['signals'])) if a.get('signals') else ''}"
                             f"{('、' + str(a['voters']) + ' 个人投票') if int(a.get('voters', 1)) > 1 else ''}"
                             f"{('、另加：' + a['extra']) if a.get('extra') else ''}"
                             f"{('、模型 ' + a['model']) if a.get('model') else ''}" for arm, a in cfg["arms"].items())
            readme.write_text(README.format(name=name, question=cfg.get("question", ""), digest=out["digest"], start=cfg["start"],
                                            end=cfg["end"], every=cfg["every"], n_steps=len(steps), reps=reps,
                                            cash=float(cfg.get("cash", 500)), model=cfg.get("model", ""), arms=arms,
                                            calls=calls, today=datetime.now().date().isoformat()))
    return out


def refresh_prices() -> int:
    """Re-download the pool's Yahoo adjusted closes into research/blackbox/prices.json (forward runs)."""
    from hero.holdings_forecast import fetch
    raw = json.loads(bb.PRICES.read_text())
    for s in list(raw):
        ser = fetch("^VIX" if s == "VIX" else s)
        raw[s] = {"d": ser.d, "c": [round(x, 4) for x in ser.c]}
    bb.PRICES.write_text(json.dumps(raw, separators=(",", ":")))
    return len(raw)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "new":
        print(new(sys.argv[2]))
    elif cmd == "check":
        print(json.dumps(check(sys.argv[2]), ensure_ascii=False, indent=1))
    elif cmd == "run":
        nm = sys.argv[2]
        c = load_cfg(nm)
        arms = sys.argv[3].split(",") if len(sys.argv) > 3 and sys.argv[3] != "all" else None
        reps = parse_reps(sys.argv[4] if len(sys.argv) > 4 else None, c)
        par = int(sys.argv[5]) if len(sys.argv) > 5 else None
        res = run(nm, arms, reps, par)
        print(json.dumps({k: len(v) if isinstance(v, list) else v for k, v in res.items()}))
    elif cmd == "report":
        print(report(sys.argv[2]))
    elif cmd == "prices":
        print(refresh_prices(), "series")
    else:
        print(__doc__)
