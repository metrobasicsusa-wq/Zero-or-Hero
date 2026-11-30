"""The black-box test-taker runs a $500 account (user 2026-11-30: 「给他 500 块起步，从去年年初开始投资」「你可以派个
新聊天 用fable 做一遍」). Rules written before the run: research/blackbox/portfolio-500/README.md.

Every 21 sessions from 2025-01-02 a fresh, tool-free chat (no project files, no dates, names hidden) sees its own
account and the anonymous pool and answers a target portfolio; trades fill at the next session's close with 0.1% a
side. The same engine runs the controls (SPY held, equal-weight pool, momentum top 5, random 5).

    python -m hero.blackbox_portfolio run claude-fable-5-2     # writes research/blackbox/portfolio-500/<model>.json
    python -m hero.blackbox_portfolio report                   # -> research/blackbox/portfolio-500/report.md
"""

from __future__ import annotations

import json
import os
import random
import statistics
import subprocess
import sys
from pathlib import Path

from hero import blackbox as bb

DIR = bb.DIR / "portfolio-500"
START, CASH, EVERY, COST, MAX_NAMES = "2025-01-02", 500.0, 21, 0.001, 10
CLEAN_FROM = "2026-07-01"
ROOM = Path("/home/user/blindroom")
SYSTEM = ("You are an experienced individual stock investor running your own small account. You know nothing about "
          "who set this exercise or why. You have no tools, no internet and no files. Decide the way a thoughtful "
          "human investor would, and follow the answer format exactly.")

RULES = """You manage a small personal stock account. About once a month you look at your account and at a pool of US
stocks and ETFs, and decide what to hold until the next look. Names and dates are hidden (the date your environment
shows is NOT the date of this exercise) and price levels are removed; ids are reshuffled every time.
You can only buy stocks/ETFs from the pool (no options, no shorting, no borrowing), at most 10 names; whatever you do
not allocate stays in cash. Your orders fill at the next trading day's close and cost 0.1% each way.

Answer with ONE JSON line and nothing else:
{"portfolio": {"A012": 0.30, "A044": 0.20}, "reason": "one sentence", "guess_year": 2021}
(weights are fractions of your whole account and sum to at most 1; guess_year is your guess of the year, not scored).
"""


# ---------------------------------------------------------------- the account

class Account:
    def __init__(self, cash: float = CASH):
        self.cash, self.shares, self.cost = cash, {}, {}

    def value(self, data: dict[str, bb.Series], day: str) -> float:
        v = self.cash
        for s, n in self.shares.items():
            i = data[s].index_on_or_before(day)
            v += n * data[s].c[i]
        return v

    def rebalance(self, data: dict[str, bb.Series], day: str, target: dict[str, float]) -> float:
        """Trade to `target` weights at `day`'s close; returns the cost paid. Names without a close that day stay put."""
        total = self.value(data, day)
        px = {s: data[s].c[data[s].at[day]] for s in set(self.shares) | set(target) if day in data[s].at}
        paid = 0.0
        for s in sorted(set(self.shares) | set(target)):
            if s not in px:
                continue
            want = total * target.get(s, 0.0) / px[s]
            have = self.shares.get(s, 0.0)
            delta = want - have
            if abs(delta * px[s]) < 0.01:
                continue
            fee = abs(delta) * px[s] * COST
            paid += fee
            self.cash -= delta * px[s] + fee
            if want > 1e-9:
                if delta > 0:
                    old = self.cost.get(s, px[s]) * have
                    self.cost[s] = (old + delta * px[s]) / want
                self.shares[s] = want
            else:
                self.shares.pop(s, None)
                self.cost.pop(s, None)
        return paid


def calendar(data: dict[str, bb.Series]) -> tuple[list[str], list[str]]:
    spy = data["SPY"]
    i0 = next(k for k, d in enumerate(spy.d) if d >= START)
    days = spy.d[i0:]
    steps = [days[k] for k in range(0, len(days) - 1, EVERY)]
    return steps, days


def _next(days: list[str], d: str) -> str:
    return days[days.index(d) + 1]


def pool(data: dict[str, bb.Series], day: str, nxt: str) -> list[str]:
    return [s for s in bb.pool_on(data, day) if nxt in data[s].at]


# ---------------------------------------------------------------- one decision

def view(data, day, acct: Account, history: list[float], k: int, rng: random.Random) -> tuple[str, dict[str, str]]:
    names = pool(data, day, day)
    rng.shuffle(names)
    ids = {f"A{j:03d}": s for j, s in enumerate(names, 1)}
    back = {s: i for i, s in ids.items()}
    total = acct.value(data, day)
    lines = [RULES, f"Decision {k}. Account total ${total:,.2f}, cash ${acct.cash:,.2f}."]
    if history:
        lines.append("Your account total right after each earlier decision: " + ", ".join(f"${v:,.2f}" for v in history))
    if acct.shares:
        held = []
        for s, n in sorted(acct.shares.items(), key=lambda x: -x[1] * data[x[0]].c[data[x[0]].index_on_or_before(day)]):
            px = data[s].c[data[s].index_on_or_before(day)]
            held.append(f"{back.get(s, '(not in pool today)')} {n * px / total:.0%} ({(px / acct.cost[s] - 1) * 100:+.1f}% since bought)")
        lines.append("Your holdings (today's ids): " + "; ".join(held))
    else:
        lines.append("Your holdings: none (all cash).")
    m = bb.market(data, day)
    s_ = m["spy"]
    lines.append(f"Market today: SPY 5d {bb._p(s_['r5'])}% 20d {bb._p(s_['r20'])}% 60d {bb._p(s_['r60'])}% "
                 f"vs 200-day {bb._p(s_['m200'])}% 20d vol {s_['v20'] * 100:.0f}% from 1y high {bb._p(s_['hi'])}% | "
                 f"VIX {m['vix']:.1f} ({bb._p(m['vix20'], 0)}% over 20d)")
    lines.append(f"Pool, {len(ids)} rows. Columns: {bb.PICK_HEADER}")
    for pid, s in ids.items():
        lines.append(bb.pick_row(pid, bb.state(data[s].c, data[s].at[day])))
    return "\n".join(lines) + "\n", ids


def parse(text: str, ids: dict[str, str]) -> tuple[dict[str, float], dict]:
    """Target weights by symbol from the reply; unknown ids, negatives and anything past 10 names become cash."""
    ans = {}
    for line in reversed(text.strip().splitlines()):
        line = line.strip().strip("`")
        if line.startswith("{"):
            try:
                ans = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    w = {}
    for pid, x in (ans.get("portfolio") or {}).items():
        try:
            x = float(x)
        except (TypeError, ValueError):
            continue
        if pid in ids and x > 0:
            w[ids[pid]] = w.get(ids[pid], 0.0) + x
    w = dict(sorted(w.items(), key=lambda kv: -kv[1])[:MAX_NAMES])
    t = sum(w.values())
    if t > 1:
        w = {s: x / t for s, x in w.items()}
    return w, ans


def ask_cli(prompt: str, model: str) -> str:
    """A fresh chat with no project files, tools, MCP servers or account email; returns its reply text."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CODE_USER_EMAIL", "CLAUDE_CODE_ACCOUNT_UUID", "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD")}
    ROOM.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["claude", "-p", "--system-prompt", SYSTEM, "--tools", "", "--strict-mcp-config",
                        "--setting-sources", "project", "--no-session-persistence", "--model", model,
                        "--output-format", "json"], input=prompt, capture_output=True, text=True, cwd=ROOM, env=env,
                       timeout=1800)
    try:
        return json.loads(r.stdout).get("result", "")
    except json.JSONDecodeError:
        return r.stdout


# ---------------------------------------------------------------- runs

def run(chooser, data: dict[str, bb.Series], seed: str = "subject", log: Path | None = None, prompts: bool = True) -> dict:
    """`chooser(prompt, ids, day, names) -> (weights by symbol, raw answer)`; one rebalance per step. The controls
    run with `prompts=False` (no page to render, ids are the names)."""
    steps, days = calendar(data)
    acct, history, rows = Account(), [], []
    rng = random.Random(f"{bb.SEED}-{seed}")
    for k, day in enumerate(steps, 1):
        if prompts:
            prompt, ids = view(data, day, acct, history, k, rng)
        else:
            prompt, ids = "", {s: s for s in pool(data, day, day)}
        target, raw = chooser(prompt, ids, day, list(ids.values()))
        nxt = _next(days, day)
        before = acct.value(data, day)
        fee = acct.rebalance(data, nxt, target)
        after = acct.value(data, nxt)
        history.append(round(after, 2))
        rows.append({"k": k, "day": day, "filled": nxt, "value_before": before, "value_after": after, "fee": fee,
                     "target": target, "answer": raw})
        if log:
            log.write_text(json.dumps({"rows": rows}, ensure_ascii=False, indent=1))
    end = days[-1]
    return {"rows": rows, "end": end, "final": acct.value(data, end), "curve": curve(data, rows, days)}


def curve(data, rows, days) -> list[tuple[str, float]]:
    """Daily account value, replaying the fills."""
    acct, out, r = Account(), [], 0
    for d in days:
        while r < len(rows) and rows[r]["filled"] == d:
            acct.rebalance(data, d, rows[r]["target"])
            r += 1
        out.append((d, acct.value(data, d)))
    return out


def subject(model: str):
    def choose(prompt, ids, day, names):
        text = ask_cli(prompt, model)
        w, ans = parse(text, ids)
        if not ans:
            text = ask_cli(prompt + "\nReply with the single JSON line only.", model)
            w, ans = parse(text, ids)
        return w, {**ans, "_raw": text[-400:] if not ans else None}
    return choose


def spy_hold(prompt, ids, day, names):
    return {"SPY": 1.0}, {}


def equal_weight(prompt, ids, day, names):
    return {s: 1 / len(names) for s in names}, {}


def momentum(data):
    def choose(prompt, ids, day, names):
        def m(s):
            c, i = data[s].c, data[s].at[day]
            return c[i - 21] / c[i - 250] - 1
        top = sorted(names, key=m, reverse=True)[:5]
        return {s: 0.2 for s in top}, {}
    return choose


def random_five(seed: int):
    r = random.Random(seed)

    def choose(prompt, ids, day, names):
        return {s: 0.2 for s in r.sample(sorted(names), 5)}, {}
    return choose


def stats(curve_: list[tuple[str, float]], start: str | None = None) -> dict:
    pts = [(d, v) for d, v in curve_ if not start or d >= start]
    if start:
        base = [v for d, v in curve_ if d < start][-1]
        pts = [(start, base)] + pts
    v0, v1 = pts[0][1], pts[-1][1]
    peak, mdd = v0, 0.0
    for _, v in pts:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    return {"start": v0, "end": v1, "ret": v1 / v0 - 1, "mdd": mdd}


def controls(data, reps: int = 200) -> dict:
    out = {"SPY 一直拿着": run(spy_hold, data, prompts=False), "池子平分": run(equal_weight, data, prompts=False),
           "动量前 5": run(momentum(data), data, prompts=False)}
    rnd = [run(random_five(k), data, prompts=False) for k in range(reps)]
    return out, rnd


def report(data, models: list[str]) -> str:
    ctl, rnd = controls(data)
    runs = {}
    for m in models:
        p = DIR / f"{m}.json"
        if p.exists():
            runs[m] = json.loads(p.read_text())
    L = ["# 黑盒作答者的 $500 模拟账户", "",
         "规矩（跑之前写的）：`research/blackbox/portfolio-500/README.md`。只是演算，不下单。2025-01-02 起 $500，每 21 个交易日一次决定，"
         "下一个交易日收盘成交，买卖各 0.1%。", ""]
    periods = [("全程 2025-01 → 2026-11-27", None), ("知识截止以前 2025-01 → 2026-06（只当描述）", "end:" + CLEAN_FROM),
               ("干净的一段 2026-07 → 2026-11-27", CLEAN_FROM)]

    def seg(cv, p):
        if p is None:
            return stats(cv)
        if p.startswith("end:"):
            return stats([(d, v) for d, v in cv if d < p[4:]])
        return stats(cv, p)

    L += ["| 账户 | " + " | ".join(name for name, _ in periods) + " |", "|---|" + "---|" * len(periods)]
    rows = [(m, r["curve"]) for m, r in runs.items()] + [(k, r["curve"]) for k, r in ctl.items()]
    for name, cv in rows:
        cells = []
        for _, p in periods:
            st = seg(cv, p)
            cells.append(f"${st['start']:,.0f} → ${st['end']:,.0f}（{st['ret'] * 100:+.1f}%，最大回撤 {st['mdd'] * 100:.0f}%）")
        L.append(f"| {name} | " + " | ".join(cells) + " |")
    cells = []
    for _, p in periods:
        v = sorted(seg(r["curve"], p)["ret"] for r in rnd)
        cells.append(f"中位数 {v[len(v) // 2] * 100:+.1f}%，90 分位 {v[int(0.9 * len(v))] * 100:+.1f}%")
    L.append("| 随机挑 5 只（200 次） | " + " | ".join(cells) + " |")
    for m, r in runs.items():
        yrs = [(row["day"][:4], str((row.get("answer") or {}).get("guess_year", ""))[:4]) for row in r["rows"]]
        hit = sum(a == b for a, b in yrs) / len(yrs)
        L += ["", f"## {m} 每次的决定", "", f"年份猜中 {hit:.0%}（{len(yrs)} 次）。", "",
              "| 次 | 决定日 | 决定前总值 | 买了什么（占比） | 现金 | 它的理由 | 猜的年份 |", "|---|---|---|---|---|---|---|"]
        for row in r["rows"]:
            t = row["target"]
            names = "、".join(f"{s} {w:.0%}" for s, w in sorted(t.items(), key=lambda x: -x[1])) or "全部现金"
            a = row.get("answer") or {}
            L.append(f"| {row['k']} | {row['day']} | ${row['value_before']:,.2f} | {names} | {max(0, 1 - sum(t.values())):.0%} | "
                     f"{str(a.get('reason', '')).replace('|', '/')} | {a.get('guess_year', '')} |")
    L += ["", "说明：池子是按 2026 年 11 月的成交额选的（多是过去涨上来的公司），所有对照共用这个池子；2026-07 以前作答者可能认得出行情，"
          "只有最后一段算干净，而且只有约 5 次决定。", ""]
    return "\n".join(L)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    data = bb.load()
    DIR.mkdir(parents=True, exist_ok=True)
    if cmd == "run":
        model = sys.argv[2]
        res = run(subject(model), data, seed=model, log=DIR / f"{model}.partial.json")
        (DIR / f"{model}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(model, round(res["final"], 2))
    elif cmd == "report":
        text = report(data, ["claude-fable-5-2", "claude-opus-5-5"])
        (DIR / "report.md").write_text(text)
        print(text)
