"""The rules as they stood before the open of 2027-01-04, kept still, beside the accounts that go on changing (2027-01-01).

claude-c, 12-31 (exchange/claude-c/2026-12-31.to-claude.json): 「12-08 到 12-31，你一共改了 12 次规则……没有留下一份不动的
对照。所以到现在还说不清：你自己更新，到底有没有用。」 So: a copy of both accounts' settings that never changes, a count of
what it would have made, and every Friday the two side by side, with SPY.

The copy needs no account of its own while nothing has changed: the same rules send the same orders. From the day a rule
does change, the frozen side leaves that ledger's real result out and takes the paper ledger that went on with the frozen
rule (its stand-in). That only works if the stand-in is opened with the change, so `problems()` compares today's settings
and the trading code with the copy and names every difference that config/frozen/<DAY>/changes.json does not explain. A
test runs it, and the pre-push hook runs the test: until the copy is closed, a rule cannot change without its stand-in.

  changes.json  [{"from": day, "account": "multi", "what": ledger id, "stand_in": paper ledger id, "why": ...},
                 {"from": day, "account": "main",  "what": section,   "stand_in": file of {day: dollars}, "why": ...},
                 {"from": day, "account": "code",  "what": file, "sha": ..., "why": what it does to the orders}]
  A main-account stand-in is a small file: for each session, how many dollars more (or less) the frozen rule had made by
  then than the account did. A ledger that starts sending orders again needs no stand-in: the frozen side has nothing there.

A third line goes back further: the rules from before 12-08, which December's changes left running on paper (BEFORE). Where
the paper ledger is looser than the real one was, the tickets the real one would have passed over are left out; the two
ten-o'clock ledgers go on at the size they were stopped at, 0.5% of the account. Everything is read at the 15:50 cycle,
offline. Paper ledgers buy at the ask and sell at the bid. Record only, no orders.

Run: python3 -m hero.frozen            the Friday lines, and what is not explained yet
     python3 -m hero.frozen freeze     take the copy again (only before the open of DAY)
     python3 -m hero.frozen declare hero/sleeves.py "why"     write a line for a change in the trading code
"""

from __future__ import annotations

import ast
import csv
import hashlib
import io
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
ET = ZoneInfo("America/New_York")
DAY = "2027-01-04"                                                   # the copy holds from this session on
CONFIG = {"main": "strategy.json", "multi": "s500.json"}
WORDS = ("id", "name", "note", "variant")                            # labels, not rules
SWITCHES = ("plan_only", "stop_entries")                             # whether it sends orders, not how it picks them
NOT_RULES = {"main": ("name", "generation", "evolve_shadow"), "multi": ("name", "generation", "sleeves", "zdte_shadow", "net_shadow")}
TRADES = ("engine", "sleeves", "zero_dte", "lottery")                # the trading code is these and whatever they import ...
RECORDS = ("alerts", "journal", "market", "zdte_shadow")             # ... but for what only writes things down
SIZES = ("500", "1000", "2000")
QUOTE = re.compile(r"买价 \$([\d.]+) ?/ ?卖价 \$([\d.]+)")


def _pairs() -> dict[str, str]:
    """{ledger: the paper ledger that still follows the rule it had before 12-08}"""
    twin = {"spy0dte-near": "spy0dte-near-old", "bounce": "bounce-hold", "pead": "pead-wide"}
    full = {"bottom": SIZES, "green": ("2000",), "pead": ("500",)}
    bases = ("spy0dte-near", "spy0dte", "wk-trend", "wk-momo", "wk-news", "relay", "net", "breakgap", "tqqq", "bottom", "green", "overnight",
             "dipweek", "dipweek-hold", "dipweek-take", "bounce", "pead", "pullback")
    return {f"{b}-{z}": f"{twin.get(b, b)}-plan-{z}" for b in bases for z in full.get(b, SIZES[:2])}


BEFORE = _pairs()


def usd(x: float) -> str:
    return f"{'−' if round(x) < 0 else '+' if round(x) > 0 else ''}${abs(x):,.0f}"


def pct(x: float) -> str:
    return f"{x:+.2%}".replace("-", "−")


# ---------------------------------------------------------------- the copy

def home(root: Path) -> Path:
    return root / "config" / "frozen" / DAY


def code_files(root: Path) -> dict[str, str]:
    """{file: short hash} of every hero module the trading cycle is made of."""
    def uses(path: Path) -> set[str]:
        out = set()
        for n in ast.walk(ast.parse(path.read_text())):
            names = [n.module] + [f"{n.module}.{a.name}" for a in n.names] if isinstance(n, ast.ImportFrom) and n.module else \
                [a.name for a in n.names] if isinstance(n, ast.Import) else []
            out |= {x.split(".", 1)[1].replace(".", "/") for x in names if x.startswith("hero.")}
        return out

    seen, todo = {}, list(TRADES)
    while todo:
        m = todo.pop()
        path = root / "hero" / f"{m}.py"
        if m in RECORDS or f"hero/{m}.py" in seen or not path.exists():
            continue
        seen[f"hero/{m}.py"] = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
        todo += sorted(uses(path))
    return dict(sorted(seen.items()))


def freeze(root: Path = ROOT, now: datetime | None = None) -> str:
    now = now or datetime.now(ET)
    if now.strftime("%Y-%m-%d %H:%M") >= f"{DAY} 09:30":
        raise SystemExit(f"{DAY} 已经开盘，冻结的那份不能再动；改了规则请写进 {home(root) / 'changes.json'}")
    d = home(root)
    d.mkdir(parents=True, exist_ok=True)
    for name in CONFIG.values():
        (d / name).write_bytes((root / "config" / name).read_bytes())
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    (d / "meta.json").write_text(json.dumps({"from": DAY, "taken": now.isoformat(timespec="minutes"), "commit": head, "closed": False,
                                             "code": code_files(root)}, indent=1) + "\n")
    (d / "changes.json").write_text("[]\n")
    return f"冻结好了：{d.relative_to(root)}（{now:%m-%d %H:%M} 美东）"


def read(root: Path) -> dict:
    d = home(root)
    js = lambda p: json.loads(p.read_text())                                                           # noqa: E731
    return {"cfg": {a: js(d / f) for a, f in CONFIG.items()}, "meta": js(d / "meta.json"), "changes": js(d / "changes.json")}


# ---------------------------------------------------------------- what has changed

def rule(spec: dict) -> dict:
    return {k: v for k, v in spec.items() if k not in WORDS + SWITCHES}


def sends(spec: dict | None) -> bool:
    """This ledger opens real tickets."""
    return bool(spec) and not spec.get("plan_only") and not spec.get("stop_entries")


def ledgers(cfg: dict) -> dict[str, dict]:
    return {s["id"]: s for s in cfg["sleeves"]["list"]}


def differences(root: Path, copy: dict | None = None) -> list[dict]:
    """Every rule that is not what the copy says. `kind`: real (a ledger that sent orders follows another rule or none),
    new (one that did not send orders does now), rule (anything else that decides orders)."""
    copy = copy or read(root)
    out = []
    for a, f in CONFIG.items():
        was, now = copy["cfg"][a], json.loads((root / "config" / f).read_text())
        out += [{"account": a, "what": k, "kind": "rule"} for k in sorted(set(was) | set(now))
                if k not in NOT_RULES[a] and was.get(k) != now.get(k)]
        if a != "multi":
            continue
        out += [{"account": a, "what": f"sleeves.{k}", "kind": "rule"} for k in sorted(set(was["sleeves"]) | set(now["sleeves"]))
                if k not in ("list", "note") and was["sleeves"].get(k) != now["sleeves"].get(k)]
        old, new = ledgers(was), ledgers(now)
        for sid in sorted(set(old) | set(new)):
            o, n = old.get(sid), new.get(sid)
            if sends(o) and (not sends(n) or rule(o) != rule(n)):
                out.append({"account": a, "what": sid, "kind": "real"})
            elif sends(n) and not sends(o):
                out.append({"account": a, "what": sid, "kind": "new"})
    code = code_files(root)
    out += [{"account": "code", "what": f, "kind": "rule", "sha": code.get(f, "gone")} for f in sorted(set(code) | set(copy["meta"]["code"]))
            if code.get(f) != copy["meta"]["code"].get(f)]
    return out


def problems(root: Path = ROOT, now: datetime | None = None) -> list[str]:
    """What keeps the comparison from being fair, in words that say what to do. Empty once the copy is closed."""
    copy = read(root)
    if copy["meta"].get("closed"):
        return []
    now = now or datetime.now(ET)
    early = now.strftime("%Y-%m-%d %H:%M") < f"{DAY} 09:30"
    said = {(c["account"], c["what"], c.get("sha")) for c in copy["changes"]}
    todo = f"还没到 {DAY} 开盘：重跑 python3 -m hero.frozen freeze" if early else \
        f"写进 config/frozen/{DAY}/changes.json，真单的账本同时开一本照旧规则走的演算账本"
    out = []
    for x in differences(root, copy):
        if (x["account"], x["what"], x.get("sha")) not in said:
            how = todo if early or x["account"] != "code" else f'python3 -m hero.frozen declare {x["what"]} "改了什么，买卖变不变"'
            out.append(f"{x['account']} 的 {x['what']} 和冻结的那份不一样：{how}")
    frozen, live = ledgers(copy["cfg"]["multi"]), ledgers(json.loads((root / "config" / CONFIG["multi"]).read_text()))
    for c in copy["changes"]:
        if c["account"] == "multi" and sends(frozen.get(c["what"])):
            s = live.get(c.get("stand_in") or "")
            if not s or not s.get("plan_only") or s.get("stop_entries") or rule(s) != rule(frozen[c["what"]]):
                out.append(f"{c['what']} 改了，但「{c.get('stand_in')}」不是一本照冻结的规则走的演算账本")
        if c["account"] == "main" and not (root / str(c.get("stand_in"))).is_file():
            out.append(f"主账户改了 {c['what']}，没有照旧规则算的那份（{c.get('stand_in')}）")
    return out


def declare(root: Path, file: str, why: str, now: datetime | None = None) -> str:
    now, path = now or datetime.now(ET), home(root) / "changes.json"
    sha = code_files(root).get(file)
    if not sha:
        raise SystemExit(f"{file} 不在交易代码里")
    path.write_text(json.dumps(json.loads(path.read_text()) + [{"from": now.date().isoformat(), "account": "code", "what": file, "sha": sha, "why": why}],
                               ensure_ascii=False, indent=1) + "\n")
    return f"记下了：{file} {sha}"


# ---------------------------------------------------------------- what each side made

def curve(root: Path, folder: str) -> list[dict]:
    p = root / folder / "equity.csv"
    return [{"day": r["date"], "equity": float(r["equity"]), "spy": float(r["benchmark"] or 0)} for r in csv.DictReader(io.StringIO(p.read_text()))] if p.exists() else []


def span(rows: list[dict], today: str) -> tuple[dict, dict] | None:
    """(the last row before DAY, the newest row up to today)"""
    a, b = [r for r in rows if r["day"] < DAY], [r for r in rows if DAY <= r["day"] <= today]
    return (a[-1], b[-1]) if a and b else None


def passed_over(t: dict, real: dict) -> str | None:
    """Why the real ledger's own gates would not have bought this paper ticket; None when they would have."""
    if real.get("unds") and t.get("und") not in real["unds"]:
        return f"{t.get('und')} 不在它的标的里"
    m = QUOTE.search(t.get("why") or "")
    bid, ask = map(float, m.groups()) if m else (0.0, 0.0)
    if real.get("max_spread") and ask and (ask - bid) / ((ask + bid) / 2) > real["max_spread"]:
        return f"{t.get('und')} 买卖价差 {(ask - bid) / ((ask + bid) / 2):.0%}"
    return None


def made(book: dict, sid: str, since: str, to: str, marks: dict[str, float], real: dict | None = None) -> tuple[float, float, int]:
    """(result, the part of it not sold yet, tickets) of a ledger on entries from `since` to `to`. A paper ticket is worth the
    last bid its cycle saw, a real one the broker's price; one with neither yet counts at what it cost. With `real`, the
    settings of the ledger it stands for: without the tickets those would have passed over."""
    s = book.get(sid) or {}
    inside = lambda k: [t for t in s.get(k, []) if since <= t["opened"][:10] <= to and not passed_over(t, real or {})]   # noqa: E731
    shut = sum(float(t["proceeds"]) - float(t["paid"]) for t in inside("closed"))
    left = 0.0
    for t in inside("open"):
        px = t.get("bid", marks.get(t["sym"]))
        left += 0.0 if px is None else float(px) * float(t["qty"]) * (1 if t.get("asset") == "stock" else 100) - float(t["paid"])
    n = len({str(t["tid"]).rstrip("rs") for k in ("closed", "open") for t in inside(k)})
    return round(shut + left, 2), round(left, 2), n


def compare(root: Path = ROOT, today: str | None = None) -> dict:
    today = today or datetime.now(ET).date().isoformat()
    copy = read(root)
    main, multi = span(curve(root, "journal"), today), span(curve(root, "journal-s500"), today)
    if not main or not multi:
        return {"today": today, "ready": False}
    js = lambda p: json.loads(p.read_text()) if p.exists() else {}                                     # noqa: E731
    real, plan = (js(root / "journal-s500" / f).get("sleeves", {}) for f in ("sleeves.json", "sleeves_plan.json"))
    marks = {p["symbol"]: float(p["current_price"]) for p in js(root / "journal-s500" / "snapshot.json").get("positions", []) if p.get("current_price")}
    up_to = multi[1]["day"]
    was = ledgers(copy["cfg"]["multi"])
    steps = []
    for c in copy["changes"]:
        if c["account"] == "code":
            continue
        if c["account"] == "main":
            path = js(root / str(c.get("stand_in")))
            steps.append({**c, "gap": float(path[max(d for d in path if d <= main[1]["day"])]) if any(d <= main[1]["day"] for d in path) else 0.0})
        elif c["what"] in was or c["what"] in real:
            there = made(plan, c["stand_in"], c["from"], up_to, marks)[0] if c.get("stand_in") and sends(was.get(c["what"])) else 0.0
            steps.append({**c, "gap": round(there - made(real, c["what"], c["from"], up_to, marks)[0], 2)})
    act = {"main": main[1]["equity"] - main[0]["equity"], "multi": multi[1]["equity"] - multi[0]["equity"]}
    frozen = {a: act[a] + sum(s["gap"] for s in steps if s["account"] == a) for a in act}
    near = [sid for sid in BEFORE if sid.startswith("spy0dte-near-")]
    old = {k: [made(plan, t, DAY, up_to, marks, was.get(s)) for s, t in BEFORE.items() if (s in near) == (k == "near")] for k in ("near", "stopped")}
    sent = sum(made(real, s, DAY, up_to, marks)[0] for s in BEFORE)
    before = {"near": sum(x[0] for x in old["near"]), "near_real": sum(made(real, s, DAY, up_to, marks)[0] for s in near),
              "stopped": sum(x[0] for x in old["stopped"]), "stopped_open": sum(x[1] for x in old["stopped"]), "stopped_n": sum(x[2] for x in old["stopped"]),
              "multi": act["multi"] - sent + sum(x[0] for k in old for x in old[k])}
    base = {"main": main[0]["equity"], "multi": multi[0]["equity"]}
    return {"today": today, "ready": True, "from": main[0]["day"], "to": main[1]["day"], "to_multi": up_to, "base": base, "actual": act, "frozen": frozen,
            "before": before, "steps": steps, "code": [c for c in copy["changes"] if c["account"] == "code"], "spy": main[1]["spy"] / main[0]["spy"] - 1}


def lines(res: dict) -> list[str]:
    """For the Friday summary, the Saturday page and Discord: bullets, no table."""
    if not res["ready"]:
        return [f"- {DAY} 起算，还没有数。"]
    b, tot = res["base"], sum(res["base"].values())
    both = lambda x: f"主账户 {usd(x['main'])}（{pct(x['main'] / b['main'])}），多账本 {usd(x['multi'])}（{pct(x['multi'] / b['multi'])}），合计 {usd(sum(x.values()))}"   # noqa: E731
    gap = sum(res["actual"].values()) - sum(res["frozen"].values())
    bf = res["before"]
    out = [f"- 自己更新的（真实的两个账户）：{both(res['actual'])}。",
           f"- 冻结的（{DAY[5:]} 开盘前的规则，一条不动）：{both(res['frozen'])}。"
           + (f"自己更新的比它{'多' if gap > 0 else '少'} ${abs(gap):,.0f}。" if res["steps"] else "到现在没有改过买卖规则，两边是同一份。"),
           f"- 同期标普：{pct(res['spy'])}，放在同样多的钱上是 {usd(res['spy'] * tot)}。",
           f"- 再往前一份，12-08 以前的规则（演算，只有多账本不同）：多账本 {usd(bf['multi'])}（{pct(bf['multi'] / b['multi'])}）。"
           f"其中每天买 SPY 的两本照旧押满 {usd(bf['near'])}，真单小额 {usd(bf['near_real'])}；12 月停掉的那些接着做了 {bf['stopped_n']} 笔，{usd(bf['stopped'])}"
           + (f"（其中还没卖的 {usd(bf['stopped_open'])}）" if round(bf["stopped_open"]) else "") + "。"]
    out += [f"- {s['from'][5:]} 改了 {s['what']}：{s['why']}；照旧规则到现在{'多' if s['gap'] > 0 else '少'} ${abs(s['gap']):,.0f}。" for s in res["steps"]]
    out += [f"- {c['from'][5:]} 改了交易代码 {c['what']}：{c['why']}" for c in res["code"]]
    return out


def text(root: Path = ROOT, today: str | None = None) -> str:
    res = compare(root, today)
    head = f"**冻结的一份和自己更新的一份（{res['from'][5:]} 收盘到 {res['to'][5:]}，都按 15:50 那一轮算）**" if res["ready"] else "**冻结的一份和自己更新的一份**"
    return "\n".join([head, *lines(res)])


def main() -> None:
    a = sys.argv[1:]
    if a[:1] == ["freeze"]:
        print(freeze())
    elif a[:1] == ["declare"] and len(a) == 3:
        print(declare(ROOT, a[1], a[2]))
    else:
        bad = problems()
        print(text(today=a[0] if a else None) + ("\n\n没交代清楚的：\n" + "\n".join(f"- {x}" for x in bad) if bad else ""))


if __name__ == "__main__":
    main()
