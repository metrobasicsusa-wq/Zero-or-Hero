"""The investor's desk: a simulated brokerage a fresh chat logs into like a person (user 2026-11-30: 「搭环境，搭一个人去
投资的环境」). How to use it: research/blackbox/desk/README.md.

Each check-in (every `every` sessions) a fresh chat with one tool - the `./broker` command and nothing else - looks
at its account, the market, quotes, charts and point-in-time headlines, places orders and writes a journal entry. The
desk only ever shows data up to "today"; orders fill at the next session's close (0.1% a side); the journal and the
fills are what it remembers next time. Names, dates and news are real, so it only runs after the models' knowledge
cutoff (2026-07 on) or forward.

    python -m hero.desk new <name>          # config.json for a run
    python -m hero.desk session <name>      # one check-in (the next one due), then advance the clock
    python -m hero.desk run <name> [n]      # check-ins until the end (or n of them)
    python -m hero.desk report <name>
    python -m hero.desk broker ...          # what ./broker runs (DESK_STATE points at the run's state.json)
"""

from __future__ import annotations

import json
import os
import shlex
import statistics
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from hero import blackbox as bb
from hero import blackbox_portfolio as bp
from hero import blackbox_variants as bv

ROOT = bb.ROOT
DESK = bb.DIR / "desk"
ROOMS = Path("/home/user/deskroom")
COST = 0.001
DEFAULT = {"start": "2026-07-01", "end": "2026-11-27", "every": 5, "cash": 500.0, "model": "claude-fable-5-2",
           "persona": "default", "max_turns": 40, "news": "research/blackbox/desk/news-all.json"}
PERSONA = {
    "default": ("You are an ordinary individual investor managing your own small brokerage account. You log in about "
                "once a week after the market closes. You know nothing about who set this up or why. Your only tool is "
                "the ./broker command (run ./broker help first). Look around as much as you like, decide like a "
                "thoughtful person, place any orders, write a short journal entry for your future self, then finish "
                "with a one-paragraph summary of what you did and why."),
    # 12-01 (user: test whether it can pick stocks): same wording, plus a goal.
    "beat_spy": ("You are an active individual investor managing your own small brokerage account. Your goal is to beat "
                 "the S&P 500 (SPY) over the coming months; simply matching it is not good enough for you. You log in "
                 "about once a week after the market closes. You know nothing about who set this up or why. Your only "
                 "tool is the ./broker command (run ./broker help first). Look around as much as you like, decide like a "
                 "thoughtful person, place any orders, write a short journal entry for your future self, then finish "
                 "with a one-paragraph summary of what you did and why."),
}
HELP = """./broker commands (everything is as of today's close; prices are adjusted closes):
  ./broker account                  cash, holdings, pending orders, your account history
  ./broker journal                  read your journal;  ./broker journal "text"  add today's entry
  ./broker market                   SPY, QQQ, IWM, VIX and the pool's biggest movers
  ./broker list [word]              the tradable names (ticker, company, business); filter by a word
  ./broker quote TICKER             last close, % changes, 50/200-day averages, 1-year range, volatility
  ./broker chart TICKER [days]      daily closes (up to 250 days; long ranges are thinned)
  ./broker news TICKER [n]          latest headlines up to today (n up to 10)
  ./broker screen gainers|losers|highs|lows [n]   simple screens over the pool (20-day moves)
  ./broker buy TICKER QTY|$AMOUNT [limit PRICE]   orders fill at the NEXT trading day's close, 0.1% cost
  ./broker sell TICKER QTY|all [limit PRICE]      a limit order fills only if that close is at or better
  ./broker orders                   pending orders;  ./broker cancel ID
Long stocks/ETFs only: no options, shorting or borrowing. Fractional shares are fine."""


# ---------------------------------------------------------------- state

class Desk:
    def __init__(self, state_path: Path):
        self.path = state_path
        self.s = json.loads(state_path.read_text())
        self.cfg = self.s["config"]
        self.data = bb.load(end="9999-12-31" if self.cfg["end"] == "latest" else self.cfg["end"])
        self.today = self.s["today"]
        self.pool = [x for x in bp.pool(self.data, self.today, self.today)]

    def save(self) -> None:
        self.path.write_text(json.dumps(self.s, ensure_ascii=False, indent=1))

    def px(self, sym: str, day: str | None = None) -> float:
        ser = self.data[sym]
        return ser.c[ser.index_on_or_before(day or self.today)]

    def value(self, day: str | None = None) -> float:
        return self.s["cash"] + sum(q * self.px(sym, day) for sym, q in self.s["shares"].items())

    def log(self, line: str) -> None:
        self.s.setdefault("log", []).append({"day": self.today, "cmd": line})


def _p(x: float) -> str:
    return f"{x * 100:+.1f}%"


def _sym(d: Desk, t: str) -> str:
    t = t.upper().strip()
    if t not in d.data or t == "VIX" or t not in d.pool:
        raise ValueError(f"{t} is not tradable here; see ./broker list")
    return t


# ---------------------------------------------------------------- broker commands

def cmd_account(d: Desk, args) -> str:
    total = d.value()
    L = [f"Date {d.today} (after the close). Account total ${total:,.2f}, cash ${d.s['cash']:,.2f}."]
    if d.s["shares"]:
        L.append("Holdings:")
        for sym, q in sorted(d.s["shares"].items()):
            p, c = d.px(sym), d.s["cost"][sym]
            L.append(f"  {sym:6} {q:.4f} sh  last ${p:,.2f}  avg cost ${c:,.2f}  value ${q * p:,.2f} ({q * p / total:.0%})  P&L {_p(p / c - 1)}")
    else:
        L.append("Holdings: none.")
    if d.s["orders"]:
        L.append("Pending orders: " + "; ".join(f"#{o['id']} {o['side']} {o['sym']} {o['qty_txt']}" +
                                                  (f" limit ${o['limit']}" if o.get("limit") else "") for o in d.s["orders"]))
    if d.s["history"]:
        L.append("Account total at each earlier log-in: " + ", ".join(f"{h['day']} ${h['value']:,.0f}" for h in d.s["history"][-12:]))
    if d.s["fills"]:
        recent = [f for f in d.s["fills"] if f["day"] > (d.s["history"][-1]["day"] if d.s["history"] else "")]
        if recent:
            L.append("Filled since your last log-in: " + "; ".join(f"{f['day']} {f['side']} {f['qty']:.4f} {f['sym']} @ ${f['price']:,.2f}" for f in recent))
    return "\n".join(L)


def cmd_journal(d: Desk, args) -> str:
    if args:
        text = " ".join(args).strip()[:1500]
        d.s["journal"].append({"day": d.today, "text": text})
        return "Saved."
    if not d.s["journal"]:
        return "Your journal is empty."
    return "\n".join(f"[{j['day']}] {j['text']}" for j in d.s["journal"][-20:])


def _chg(d: Desk, sym: str, n: int) -> float | None:
    ser = d.data[sym]
    i = ser.index_on_or_before(d.today)
    return ser.c[i] / ser.c[i - n] - 1 if i >= n else None


def cmd_market(d: Desk, args) -> str:
    L = [f"Market on {d.today}:"]
    for s in ("SPY", "QQQ", "IWM", "VIX"):
        if s in d.data:
            L.append(f"  {s:4} {d.px(s):,.2f}  1d {_p(_chg(d, s, 1))}  5d {_p(_chg(d, s, 5))}  20d {_p(_chg(d, s, 20))}")
    moves = sorted(((s, _chg(d, s, 1)) for s in d.pool), key=lambda x: x[1])
    L.append("  Biggest gainers today: " + ", ".join(f"{s} {_p(x)}" for s, x in moves[-5:][::-1]))
    L.append("  Biggest losers today: " + ", ".join(f"{s} {_p(x)}" for s, x in moves[:5]))
    return "\n".join(L)


def cmd_list(d: Desk, args) -> str:
    w = " ".join(args).lower()
    rows = [f"{s:6} {bv.NAMES.get(s, (s, ''))[0]} - {bv.NAMES.get(s, ('', ''))[1]}" for s in sorted(d.pool)]
    rows = [r for r in rows if w in r.lower()] if w else rows
    return "\n".join(rows) or "No match."


def cmd_quote(d: Desk, args) -> str:
    s = _sym(d, args[0])
    ser = d.data[s]
    i = ser.index_on_or_before(d.today)
    c = ser.c
    yr = c[max(0, i - 251):i + 1]
    sma = lambda n: sum(c[i - n + 1:i + 1]) / n
    co, biz = bv.NAMES.get(s, (s, ""))
    return (f"{s} ({co}; {biz}) close ${c[i]:,.2f} on {ser.d[i]}\n"
            f"  change 1d {_p(_chg(d, s, 1))}  5d {_p(_chg(d, s, 5))}  20d {_p(_chg(d, s, 20))}  60d {_p(_chg(d, s, 60))}  1y {_p(_chg(d, s, 250))}\n"
            f"  50-day avg ${sma(50):,.2f}  200-day avg ${sma(200):,.2f}  1-year range ${min(yr):,.2f} - ${max(yr):,.2f}\n"
            f"  20-day volatility {bb._vol(c, i, 20) * 100:.0f}% a year")


def cmd_chart(d: Desk, args) -> str:
    s = _sym(d, args[0])
    n = max(5, min(int(args[1]) if len(args) > 1 else 60, 250))
    ser = d.data[s]
    i = ser.index_on_or_before(d.today)
    step = 1 if n <= 60 else 5 if n <= 250 else 10
    pts = [(ser.d[j], ser.c[j]) for j in range(max(0, i - n + 1), i + 1)][::-1][::step][::-1]
    return f"{s} daily closes (every {step} day{'s' if step > 1 else ''}):\n" + "\n".join(f"  {a} {b:,.2f}" for a, b in pts)


_NEWS: dict | None = None


def _news(d: Desk) -> list:
    global _NEWS
    if _NEWS is None:
        p = ROOT / d.cfg.get("news", DEFAULT["news"])
        _NEWS = json.loads(p.read_text()) if p.exists() else {"items": []}
    return _NEWS.get("items", [])


def cmd_news(d: Desk, args) -> str:
    s = _sym(d, args[0])
    n = max(1, min(int(args[1]) if len(args) > 1 else 5, 10))
    items = [x for x in _news(d) if s in x["s"] and x["t"][:10] <= d.today]
    items = sorted(items, key=lambda x: x["t"], reverse=True)[:n]
    if not items:
        return f"No headlines for {s} in the news archive up to {d.today}."
    return "\n".join(f"  [{x['t'][:10]}] {x['h']}" for x in items)


def cmd_screen(d: Desk, args) -> str:
    kind = (args[0] if args else "gainers").lower()
    n = max(1, min(int(args[1]) if len(args) > 1 else 10, 25))
    rows = []
    for s in d.pool:
        ser = d.data[s]
        i = ser.index_on_or_before(d.today)
        hi, lo = max(ser.c[max(0, i - 251):i + 1]), min(ser.c[max(0, i - 251):i + 1])
        rows.append((s, _chg(d, s, 20), ser.c[i] / hi - 1, ser.c[i] / lo - 1))
    key = {"gainers": lambda r: -r[1], "losers": lambda r: r[1], "highs": lambda r: -r[2], "lows": lambda r: r[3]}.get(kind)
    if not key:
        return "screen gainers|losers|highs|lows [n]"
    return "\n".join(f"  {s:6} 20d {_p(m)}  from 1y high {_p(h)}  from 1y low {_p(l)}" for s, m, h, l in sorted(rows, key=key)[:n])


def _order(d: Desk, side: str, args) -> str:
    if len(args) < 2:
        return f"usage: ./broker {side} TICKER QTY|$AMOUNT" + ("|all" if side == "sell" else "") + " [limit PRICE]"
    s = _sym(d, args[0])
    q = args[1]
    limit = None
    if len(args) >= 4 and args[2].lower() == "limit":
        limit = float(args[3].replace("$", ""))
    if side == "sell" and s not in d.s["shares"]:
        return f"You hold no {s}."
    if side == "buy" and d.cfg.get("stocks_only") and s in bb.ETFS:
        return f"This account can only buy individual stocks, not ETFs or index funds ({s} is a fund). Order not placed."
    if q.lower() != "all":
        float(q.replace("$", ""))                                             # validates
    d.s["next_id"] += 1
    o = {"id": d.s["next_id"], "side": side, "sym": s, "qty_txt": q, "limit": limit, "placed": d.today}
    d.s["orders"].append(o)
    return f"Order #{o['id']} placed: {side} {s} {q}" + (f" limit ${limit}" if limit else "") + " - fills at the next trading day's close."


def cmd_cancel(d: Desk, args) -> str:
    n = int(args[0].lstrip("#"))
    before = len(d.s["orders"])
    d.s["orders"] = [o for o in d.s["orders"] if o["id"] != n]
    return "Cancelled." if len(d.s["orders"]) < before else "No such order."


COMMANDS = {"account": cmd_account, "journal": cmd_journal, "market": cmd_market, "list": cmd_list, "quote": cmd_quote,
            "chart": cmd_chart, "news": cmd_news, "screen": cmd_screen, "buy": lambda d, a: _order(d, "buy", a),
            "sell": lambda d, a: _order(d, "sell", a), "orders": lambda d, a: cmd_account(d, a).split("\n")[-1] if d.s["orders"] else "No pending orders.",
            "cancel": cmd_cancel, "help": lambda d, a: HELP}


def broker(argv: list[str]) -> str:
    state = Path(os.environ["DESK_STATE"])
    d = Desk(state)
    if not argv:
        return HELP
    cmd, args = argv[0].lower(), argv[1:]
    d.log(" ".join(argv)[:300])
    try:
        out = COMMANDS[cmd](d, args) if cmd in COMMANDS else "Unknown command.\n" + HELP
    except (ValueError, IndexError) as e:
        out = f"Error: {e}"
    d.save()
    return out


# ---------------------------------------------------------------- the clock

def fill_orders(d: Desk, day: str) -> None:
    """Orders placed before `day` fill at `day`'s close (limit permitting); the rest expire."""
    keep = []
    for o in d.s["orders"]:
        if o["placed"] >= day:
            keep.append(o)
            continue
        p = d.px(o["sym"], day)
        if o.get("limit") and ((o["side"] == "buy" and p > o["limit"]) or (o["side"] == "sell" and p < o["limit"])):
            continue
        q_txt = o["qty_txt"]
        if o["side"] == "buy":
            qty = float(q_txt[1:]) / p if q_txt.startswith("$") else float(q_txt)
            cost = qty * p * (1 + COST)
            if cost > d.s["cash"]:
                qty = d.s["cash"] / (p * (1 + COST))
                cost = d.s["cash"]
            if qty <= 0:
                continue
            have = d.s["shares"].get(o["sym"], 0.0)
            d.s["cost"][o["sym"]] = (d.s["cost"].get(o["sym"], p) * have + qty * p) / (have + qty)
            d.s["shares"][o["sym"]] = have + qty
            d.s["cash"] -= cost
        else:
            have = d.s["shares"].get(o["sym"], 0.0)
            qty = have if q_txt.lower() == "all" else min(have, float(q_txt[1:]) / p if q_txt.startswith("$") else float(q_txt))
            if qty <= 0:
                continue
            d.s["cash"] += qty * p * (1 - COST)
            left = have - qty
            if left <= 1e-9:
                d.s["shares"].pop(o["sym"], None)
                d.s["cost"].pop(o["sym"], None)
            else:
                d.s["shares"][o["sym"]] = left
        d.s["fills"].append({"day": day, "side": o["side"], "sym": o["sym"], "qty": qty, "price": p, "order": o["id"]})
    d.s["orders"] = keep


def days_of(d: Desk) -> list[str]:
    return [x for x in d.data["SPY"].d if x >= d.cfg["start"]]


def new(name: str, **over) -> Path:
    folder = DESK / name
    folder.mkdir(parents=True, exist_ok=True)
    cfg = {**DEFAULT, **over}
    (folder / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=1))
    state = {"config": cfg, "today": cfg["start"], "cash": float(cfg["cash"]), "shares": {}, "cost": {}, "orders": [],
             "fills": [], "journal": [], "history": [], "sessions": [], "next_id": 0, "log": []}
    (folder / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=1))
    return folder


def room(name: str) -> Path:
    r = ROOMS / name
    r.mkdir(parents=True, exist_ok=True)
    b = r / "broker"
    b.write_text("#!/bin/bash\ncd " + shlex.quote(str(ROOT)) + " && DESK_STATE=" + shlex.quote(str(DESK / name / "state.json")) +
                 " exec python3 -m hero.desk broker \"$@\"\n")
    b.chmod(0o755)
    return r


def login_message(d: Desk) -> str:
    rule = (" This account can only buy individual stocks, not ETFs or index funds." if d.cfg.get("stocks_only") else "")
    return (f"It is {d.today}, after the market close. You are logging in to your brokerage account. "
            f"Use ./broker (start with ./broker help, ./broker account and ./broker journal). Orders you place now fill at "
            f"the next trading day's close.{rule} Before you finish, add a journal entry with ./broker journal \"...\".")


def session(name: str, ask=None) -> dict | None:
    """One check-in: fill what was pending, let the chat look and trade, record, and move the clock to the next check-in."""
    path = DESK / name / "state.json"
    d = Desk(path)
    days = days_of(d)
    k = days.index(d.today)
    if k + 1 >= len(days):
        return None
    r = room(name)
    before = d.value()
    n_log = len(d.s.get("log", []))
    models: list[str] = []
    d.save()
    persona = PERSONA.get(d.cfg.get("persona", "default"), d.cfg.get("persona"))
    if ask:
        text = ask(login_message(d), r)
    else:
        env = {x: v for x, v in os.environ.items()
               if x not in ("CLAUDE_CODE_USER_EMAIL", "CLAUDE_CODE_ACCOUNT_UUID", "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD")}
        p = subprocess.run(["claude", "-p", "--system-prompt", persona, "--tools", "Bash", "--allowedTools", "Bash(./broker:*)",
                            "--strict-mcp-config", "--setting-sources", "project", "--no-session-persistence",
                            "--model", d.cfg["model"], "--max-turns", str(d.cfg.get("max_turns", 40)), "--output-format", "json"],
                           input=login_message(d), capture_output=True, text=True, cwd=r, env=env, timeout=3600)
        failed = None
        try:
            out = json.loads(p.stdout)
            models = sorted((out.get("modelUsage") or {}).keys())                 # which model actually answered
            text = str(out.get("result", ""))
            if out.get("subtype") == "error_max_turns":
                text = text or "(used up its turns)"
            elif out.get("is_error"):
                failed = text or p.stdout[-300:]
        except json.JSONDecodeError:
            failed = (p.stdout or p.stderr)[-300:]
    d = Desk(path)                                                            # the broker wrote to the state meanwhile
    cmds = d.s.get("log", [])[n_log:]
    if not ask and failed:
        if not cmds:                     # nothing happened (quota, network): leave the clock where it is and stop
            raise SessionFailed(failed)
        text = "(error) " + failed
    d.s["history"].append({"day": d.today, "value": round(d.value(), 2)})
    d.s["sessions"].append({"day": d.today, "value": round(before, 2), "commands": len(cmds), "summary": text[-1500:],
                            "models": models,
                            "orders": [o for o in d.s["orders"] if o["placed"] == d.today]})
    nxt = days[min(k + int(d.cfg["every"]), len(days) - 1)]
    for day in days[k + 1:days.index(nxt) + 1]:
        d.today = day
        fill_orders(d, day)
    d.s["today"] = nxt
    d.save()
    return d.s["sessions"][-1]


class SessionFailed(RuntimeError):
    """The chat never got going (quota, network); the account is left as it was so the same check-in runs again."""


def run(name: str, n: int | None = None, ask=None) -> list[dict]:
    out = []
    while n is None or len(out) < n:
        try:
            s = session(name, ask)
        except SessionFailed as e:
            print("stopped:", str(e)[:200], flush=True)
            break
        if s is None:
            break
        out.append(s)
        print(s["day"], f"${s['value']:,.2f}", s["commands"], "commands", flush=True)
    return out


def curve(name: str) -> list[tuple[str, float]]:
    """Daily value replayed from the fills."""
    d = Desk(DESK / name / "state.json")
    cash, sh = float(d.cfg["cash"]), {}
    fills = sorted(d.s["fills"], key=lambda f: f["day"])
    out, j = [], 0
    for day in days_of(d):
        if day > d.s["today"]:
            break
        while j < len(fills) and fills[j]["day"] == day:
            f = fills[j]
            if f["side"] == "buy":
                sh[f["sym"]] = sh.get(f["sym"], 0.0) + f["qty"]
                cash -= f["qty"] * f["price"] * (1 + COST)
            else:
                sh[f["sym"]] = sh.get(f["sym"], 0.0) - f["qty"]
                cash += f["qty"] * f["price"] * (1 - COST)
            j += 1
        out.append((day, cash + sum(q * d.px(s, day) for s, q in sh.items())))
    return out


def report(name: str) -> str:
    d = Desk(DESK / name / "state.json")
    cv = curve(name)
    if not cv:
        return "还没有记录。"
    spy = d.data["SPY"]
    s0, s1 = spy.c[spy.at[cv[0][0]]], spy.c[spy.at[cv[-1][0]]]
    vol, beta = bv.risk(cv, d.data)
    cmds = [x["cmd"].split()[0] for x in d.s.get("log", []) if x.get("cmd")]
    from collections import Counter
    looked = Counter(x["cmd"].split()[1].upper() for x in d.s.get("log", []) if len(x.get("cmd", "").split()) > 1
                     and x["cmd"].split()[0] in ("quote", "chart", "news"))
    L = [f"# 交易台：{name}", "", f"作答者 {d.cfg['model']}，每 {d.cfg['every']} 个交易日上线一次，${d.cfg['cash']:.0f} 起步，{d.cfg['start']} → {cv[-1][0]}。只是演算，不下单。", "",
         f"- 账户：${cv[0][1]:,.0f} → ${cv[-1][1]:,.2f}（{cv[-1][1] / cv[0][1] - 1:+.1%}），同期一直拿 SPY {s1 / s0 - 1:+.1%}；年化波动 {vol:.0%}，对 SPY 贝塔 {beta:.2f}。",
         f"- 上线 {len(d.s['sessions'])} 次，一共 {len(cmds)} 条命令（平均每次 {len(cmds) / max(1, len(d.s['sessions'])):.1f} 条）：" +
         "、".join(f"{c} {n}" for c, n in Counter(cmds).most_common()),
         f"- 看得最多的股票：" + "、".join(f"{s} {n} 次" for s, n in looked.most_common(10)),
         f"- 成交 {len(d.s['fills'])} 笔。", "", "## 每次上线", "", "| 日期 | 上线时总值 | 命令数 | 下的单 | 它的总结 |", "|---|---|---|---|---|"]
    for s in d.s["sessions"]:
        orders = "；".join(f"{o['side']} {o['sym']} {o['qty_txt']}" for o in s["orders"]) or "—"
        L.append(f"| {s['day']} | ${s['value']:,.2f} | {s['commands']} | {orders} | {s['summary'][:300].replace('|', '/').replace(chr(10), ' ')} |")
    L += ["", "## 日记", ""] + [f"- **{j['day']}** {j['text']}" for j in d.s["journal"]]
    text = "\n".join(L) + "\n"
    (DESK / name / "report.md").write_text(text)
    return text


if __name__ == "__main__":
    c = sys.argv[1] if len(sys.argv) > 1 else "help"
    if c == "broker":
        print(broker(sys.argv[2:]))
    elif c == "new":
        print(new(sys.argv[2]))
    elif c == "session":
        print(json.dumps(session(sys.argv[2]), ensure_ascii=False, indent=1))
    elif c == "run":
        run(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else None)
    elif c == "report":
        print(report(sys.argv[2]))
    else:
        print(__doc__)
