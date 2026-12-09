"""12-09 (the user: "分析下过去的进场和理由"): every closed entry of the multi-ledger paper account, grouped by why it
was entered.

Source: journal-s500/sleeves.json and sleeves_plan.json, the closed rows (real orders and plan-only ones), each with
the sentence the rule wrote at entry (`why`), the time (`opened`), the contract, what was paid and what came back.
A ticket sold in two halves is two rows (the second id ends in "r"); here it is one entry. The $500 and the $1,000
ledger of a rule take the same signal, so "signals" (rule, day, underlying, side) is the honest count.

Read from the entry sentence: how far the underlying had moved from the open when a same-day momentum ledger bought
("开盘 $X、现在 $Y"), the size of the gap ("低开 -4.9%"), the side from the contract, the time, the price of one
contract, the days to expiry. Sniper entries are joined to journal-s500/sniper/<day>.json for the catalyst type.

Exploration: many cuts on two months of one kind of market, results are leads (线索), nothing here is a rule.
Results are per entry, equal weight (got / paid - 1); the ledgers bet all-in in rounds, so dollars are listed apart.
No network, no orders, no config. Run: python -m hero.research_entry_reasons
"""

from __future__ import annotations

import json
import re
import statistics
from datetime import date
from pathlib import Path

from hero import goal

ROOT = Path(__file__).resolve().parent.parent
NAME = "2026-12-09-entry-reasons"
END = "2026-12-08"

FAMILIES = [
    ("顺势·当天到期：开盘后已经在走，跟着买", ("spy0dte-near", "spy0dte", "spy0dte-old", "qqq0dte", "nvda0dte", "tsla0dte", "tsla0dte-5x",
                                 "dia0dte", "iwm0dte", "amd0dte", "amzn0dte", "meta0dte", "msft0dte", "oneshot")),
    ("顺势·跳空或大涨以后接着追", ("opengap", "breakgap", "pead", "overnight")),
    ("顺势·更长的趋势（几周的强弱）", ("wk-momo", "wk-trend", "tqqq", "relay")),
    ("抄底·还在跌就买涨", ("gap", "flush", "spydip", "bottom", "net", "vixspike", "dipweek", "dipweek-hold", "dipweek-take")),
    ("抄底·等转头了再买涨", ("bounce", "green")),
    ("反着走·涨了买跌", ("fadelotto", "era-short", "era-long")),
    ("消息和判断", ("sniper", "sniper-r2", "sniper-r3", "wk-news", "earn", "earn-opt", "peerc")),
]
FAMILY_OF = {m: name for name, ms in FAMILIES for m in ms}


def entries() -> list[dict]:
    out: dict[tuple, dict] = {}
    for fname in ("sleeves.json", "sleeves_plan.json"):
        path = ROOT / "journal-s500" / fname
        if not path.exists():
            continue
        for sid, s in json.loads(path.read_text()).get("sleeves", {}).items():
            for c in s.get("closed", []):
                paid, day = float(c.get("paid") or 0), str(c.get("closed") or "")[:10]
                if paid <= 0 or not day or day > END:
                    continue
                tid = str(c.get("tid") or "")
                key = (fname, sid, tid[:-1] if tid.endswith("r") else tid)
                e = out.setdefault(key, {"ledger": sid, "method": goal.method(sid), "plan": fname != "sleeves.json" or bool(c.get("sim")),
                                         "paid": 0.0, "got": 0.0, "why": c.get("why") or "", "opened": str(c.get("opened") or ""),
                                         "sym": c.get("sym") or "", "und": c.get("und") or "", "asset": c.get("asset"),
                                         "cost": c.get("cost"), "expiry": str(c.get("expiry") or "")[:10], "closed": day, "hows": []})
                e["paid"] += paid
                e["got"] += float(c.get("proceeds") or 0)
                e["hows"].append(str(c.get("how") or ""))
                if c.get("opened") and str(c["opened"]) < e["opened"]:
                    e["opened"] = str(c["opened"])
    rows = []
    for e in out.values():
        e["ret"] = e["got"] / e["paid"] - 1
        e["day"], e["at"] = e["opened"][:10], e["opened"][11:16]
        m = re.search(r"\d{6}([CP])\d{8}$", e["sym"])
        e["side"] = {"C": "看涨", "P": "看跌"}.get(m.group(1)) if m else "正股"
        m = re.search(r"开盘 \$([\d.,]+)、现在 \$([\d.,]+)", e["why"])
        if m:
            o, n = float(m.group(1).replace(",", "")), float(m.group(2).replace(",", ""))
            e["move"] = n / o - 1
        m = re.search(r"(低开|高开) ([+\-−]?[\d.]+)%", e["why"])
        if m:
            e["gap"] = abs(float(m.group(2).replace("−", "-"))) / 100 * (-1 if m.group(1) == "低开" else 1)
        if e["expiry"] and e["day"]:
            try:
                e["dte"] = (date.fromisoformat(e["expiry"]) - date.fromisoformat(e["day"])).days
            except ValueError:
                pass
        e["family"] = FAMILY_OF.get(e["method"], "其他")
        e["signal"] = (e["method"], e["day"], e["und"], e["side"])
        rows.append(e)
    return sorted(rows, key=lambda e: (e["opened"], e["ledger"]))


def stat(es: list[dict]) -> dict | None:
    if not es:
        return None
    v = sorted(e["ret"] for e in es)
    real = [e for e in es if not e["plan"]]
    return {"n": len(v), "signals": len({e["signal"] for e in es}), "days": len({e["day"] for e in es}),
            "real_n": len(real), "mean": statistics.mean(v), "median": statistics.median(v),
            "win": sum(x > 0 for x in v) / len(v), "dead": sum(x <= -0.95 for x in v) / len(v),
            "x2": sum(x >= 1 for x in v) / len(v), "trim": statistics.mean(v[:-3]) if len(v) > 3 else None,
            "real_pnl": sum(e["got"] - e["paid"] for e in real), "plan_pnl": sum(e["got"] - e["paid"] for e in es if e["plan"])}


def cut(es: list[dict], key, order: list[str] | None = None) -> list[tuple[str, dict]]:
    groups: dict[str, list[dict]] = {}
    for e in es:
        k = key(e)
        if k is not None:
            groups.setdefault(k, []).append(e)
    names = [k for k in (order or sorted(groups)) if k in groups]
    return [(k, stat(groups[k])) for k in names]


def bucket(x: float, edges: list[float], labels: list[str]) -> str:
    for edge, lab in zip(edges, labels):
        if x < edge:
            return lab
    return labels[-1]


MOVE_L = ["不到 0.1%", "0.1%–0.3%", "0.3%–0.5%", "0.5%–1%", "1% 以上"]
GAP_L = ["不到 3%", "3%–5%", "5%–8%", "8% 以上"]
PRICE_L = ["$0.50 以下", "$0.50–1", "$1–3", "$3 以上"]
DTE_L = ["当天到期", "1–3 天", "4–10 天", "11 天以上"]
TIME_L = ["09:30–09:39", "09:40–09:59", "10:00–10:29", "10:30–14:59", "15:00 以后"]
WEEK = ["周一", "周二", "周三", "周四", "周五"]


def run() -> dict:
    es = entries()
    snip = {}
    for p in sorted((ROOT / "journal-s500" / "sniper").glob("2026-*.json")):
        try:
            d = json.loads(p.read_text())
        except ValueError:
            continue
        if d.get("sniper"):
            snip[p.stem] = d["sniper"]
    zd = [e for e in es if e["family"].startswith("顺势·当天到期") and "move" in e]
    spy = [e for e in zd if e["und"] == "SPY"]
    dips = [e for e in es if "gap" in e and e["family"].startswith(("抄底", "顺势·跳空"))]
    opts = [e for e in es if e["side"] != "正股"]
    sn = [dict(e, **{"ctype": snip.get(e["day"], {}).get("catalyst_type"), "order": snip.get(e["day"], {}).get("order"),
                     "mult": snip.get(e["day"], {}).get("premarket_vs_normal")}) for e in es if e["method"] == "sniper"]
    time_b = lambda e: bucket(int(e["at"][:2]) * 60 + int(e["at"][3:]), [580, 600, 630, 900], TIME_L) if e["at"] else None
    return {
        "end": END, "first": min(e["day"] for e in es), "entries": len(es), "signals": len({e["signal"] for e in es}),
        "all": stat(es),
        "families": [(name, stat([e for e in es if e["family"] == name])) for name, _ in FAMILIES] + [("其他", stat([e for e in es if e["family"] == "其他"]))],
        "methods": {name: cut([e for e in es if e["family"] == name], lambda e: e["method"]) for name, _ in FAMILIES},
        "zdte_move": cut(zd, lambda e: bucket(abs(e["move"]), [0.001, 0.003, 0.005, 0.01], MOVE_L), MOVE_L),
        "spy_move": cut(spy, lambda e: bucket(abs(e["move"]), [0.001, 0.003, 0.005, 0.01], MOVE_L), MOVE_L),
        "spy_side": cut(spy, lambda e: e["side"]),
        "spy_time": cut(spy, time_b, TIME_L),
        "zdte_und": cut(zd, lambda e: "SPY" if e["und"] == "SPY" else "QQQ / DIA / IWM" if e["und"] in ("QQQ", "DIA", "IWM") else "个股"),
        "gap_size": cut(dips, lambda e: ("低开买涨 " if e["gap"] < 0 else "高开追涨 ") + bucket(abs(e["gap"]), [0.03, 0.05, 0.08], GAP_L)),
        "side": cut(opts, lambda e: e["side"]),
        "price": cut(opts, lambda e: bucket(float(e["cost"] or 0), [0.5, 1, 3], PRICE_L) if e["cost"] else None, PRICE_L),
        "dte": cut(opts, lambda e: bucket(e["dte"], [1, 4, 11], DTE_L) if "dte" in e else None, DTE_L),
        "time": cut(es, time_b, TIME_L),
        "weekday": cut(es, lambda e: WEEK[date.fromisoformat(e["day"]).weekday()] if e["day"] else None, WEEK),
        "sniper_type": cut(sn, lambda e: e["ctype"] or "没记"),
        "sniper_order": cut(sn, lambda e: {"first": "买消息里的主角", "second": "买受益者或同行"}.get(e["order"], "没记")),
        "sniper_mult": cut(sn, lambda e: None if e["mult"] is None else "盘前跳空不到平时 2 倍" if e["mult"] < 2 else "2–4 倍" if e["mult"] < 4 else "4 倍以上"),
        "replay": replay_check(),
        "best": [{k: e[k] for k in ("day", "at", "ledger", "sym", "plan", "paid", "ret", "why")} for e in sorted(es, key=lambda e: -e["ret"])[:8]],
    }


def replay_check(c: float = 0.006) -> list[dict]:
    """The same two cuts on the long real-price replay of the near rule (2024-02 on, about 700 days per entry time),
    each trade interpolated to cost c on each side: flat at entry or not, calls or puts."""
    path = ROOT / "research" / "2026-11-17-zdte-times.json"
    if not path.exists():
        return []
    rows = [r for r in json.loads(path.read_text())["rows"] if r.get("res") and None not in (r["res"].get("0/0"), r["res"].get("0.05/0.05"))]
    val = lambda r: r["res"]["0/0"] + c / 0.05 * (r["res"]["0.05/0.05"] - r["res"]["0/0"])
    out = []
    for t in ("09:45", "10:00"):
        rs = [r for r in rows if r["t"] == t]
        for name, pick in (("全部", lambda r: True), ("进场时离开盘不到 0.1%", lambda r: abs(r["move"]) < 0.001),
                           ("进场时离开盘 0.1% 以上", lambda r: abs(r["move"]) >= 0.001),
                           ("看涨", lambda r: r["kind"] == "C"), ("看跌", lambda r: r["kind"] == "P")):
            v = sorted(val(r) for r in rs if pick(r))
            years: dict[str, list[float]] = {}
            for r in rs:
                if pick(r):
                    years.setdefault(r["day"][:4], []).append(val(r))
            out.append({"t": t, "name": name, "n": len(v), "mean": statistics.mean(v), "trim": statistics.mean(v[:-3]),
                        "win": sum(x > 0 for x in v) / len(v), "years": {y: statistics.mean(x) for y, x in sorted(years.items())}})
    return out


def pct(x, d: int = 0) -> str:
    return "—" if x is None else f"{x * 100:+.{d}f}%".replace("-", "−")


def usd(x: float) -> str:
    return ("−" if x < 0 else "+") + f"${abs(x):,.0f}"


HEAD = "| {} | 进场（信号 / 天） | 其中真单 | 赚的比例 | 亏光的比例 | 中位数 | 每笔平均 | 去掉最好 3 笔 | 真单盈亏 | 演算盈亏 |\n|---|---|---|---|---|---|---|---|---|---|"


def line(name: str, s: dict | None) -> str:
    if not s:
        return f"| {name} | 0 | | | | | | | | |"
    return (f"| {name} | {s['n']}（{s['signals']} / {s['days']}） | {s['real_n']} | {s['win']:.0%} | {s['dead']:.0%} | {pct(s['median'])} | "
            f"{pct(s['mean'])} | {pct(s['trim'])} | {usd(s['real_pnl'])} | {usd(s['plan_pnl'])} |")


def table(title: str, rows: list[tuple[str, dict]], first: str) -> list[str]:
    return ["", f"### {title}", "", HEAD.format(first)] + [line(k, s) for k, s in rows]


def report(rep: dict) -> str:
    L = [f"# 过去的进场和理由：多账本两个月的每一笔，按「为什么进」分组（线索）{NAME[:10]}", "",
         "**探索档，线索，不是结论。**切了很多刀，时间只有两个月、一种行情（标普从高点回落、波动大）；任何一行都不是规则。只研究，不下单、不改配置。", "",
         f"数据：{rep['first']} 到 {rep['end']} 多账本账户已平仓的进场 {rep['entries']} 笔（真单和只演算都算；一张票分两次卖算一笔），"
         f"去掉 $500 / $1,000 两本重复的同一个信号后是 {rep['signals']} 个信号。每笔结果 = 卖得 ÷ 买入 − 1，等权。"
         "「亏光」= 亏掉 95% 以上。真单和演算的金额分开列（账本押满、一轮轮滚，金额和等权平均常常反号）。", "",
         "## 一、按进场理由分的七类", "", HEAD.format("理由")]
    L += [line(name, s) for name, s in rep["families"]]
    L += ["", line("全部", rep["all"]).replace("| 全部 |", "| **全部** |")]
    L.insert(-2, "")
    for name, _ in FAMILIES:
        L += table(name, rep["methods"][name], "账本")
    L += ["", "## 二、当天到期的顺势单：进场时已经走了多远", "",
          "进场那句话里写着「开盘 $X、现在 $Y」，这里按进场时离开盘的幅度（不分方向）分组。"]
    L += table("全部标的", rep["zdte_move"], "进场时离开盘")
    L += table("只看 SPY", rep["spy_move"], "进场时离开盘")
    L += table("SPY：买的是哪一边", rep["spy_side"], "方向")
    L += table("SPY：几点进的", rep["spy_time"], "进场时间")
    L += table("标的", rep["zdte_und"], "标的")
    L += ["", "## 三、跳空之后：缺口多大"]
    L += table("低开买涨、高开追涨，按缺口大小", rep["gap_size"], "缺口")
    L += ["", "## 四、所有期权进场的几个横切面"]
    L += table("买涨还是买跌", rep["side"], "方向")
    L += table("一张合约多少钱", rep["price"], "买入价")
    L += table("离到期还有几天", rep["dte"], "到期")
    L += table("几点进的（全部进场）", rep["time"], "进场时间")
    L += table("星期几", rep["weekday"], "星期")
    L += ["", "## 五、狙击（靠当天的消息判断）"]
    L += table("消息的种类", rep["sniper_type"], "种类")
    L += table("买的是谁", rep["sniper_order"], "对象")
    L += table("盘前跳空是平时一天波动的几倍", rep["sniper_mult"], "倍数")
    L += ["", "## 六、赚得最多的 8 笔（看它们的理由）", "", "| 日期 时间 | 账本 | 合约 | 真单? | 买入 | 结果 | 进场那句话 |", "|---|---|---|---|---|---|---|"]
    for e in rep["best"]:
        L.append(f"| {e['day'][5:]} {e['at']} | `{e['ledger']}` | {e['sym']} | {'演算' if e['plan'] else '真单'} | ${e['paid']:,.0f} | {pct(e['ret'])} | {e['why'][:90]} |")
    L += ["", "## 七、和长历史对一下（同一条规则，2024-02 起约 700 天的真实期权价回放，成本按买卖各 0.6%）", "",
          "实盘两个月里最显眼的两条——「几乎没动就进的最差」「买跌的赚、买涨的亏」——放到长历史上还剩多少。", "",
          "| 进场时间 | 分组 | 笔数 | 每笔平均 | 去掉最好 3 笔 | 赚的比例 | 各年份 |", "|---|---|---|---|---|---|---|"]
    for r in rep["replay"]:
        L.append(f"| {r['t']} | {r['name']} | {r['n']} | {pct(r['mean'], 1)} | {pct(r['trim'], 1)} | {r['win']:.0%} | " + "、".join(f"{y} {pct(v)}" for y, v in r["years"].items()) + " |")
    L += ["", "读法：长历史里「几乎没动」那组只比其余的差几个点，各年份方向也不一致；买涨和买跌去掉最好 3 笔后几乎一样。"
          "所以实盘里那两条的大差距主要是这两个月的行情（市场在跌），不是能照着改规则的东西。"]
    L += ["", "## 不足", "",
          "1. 两个月、一种行情：标普从高点回落 7%、波动在一年里偏高的位置。换一种行情，哪一类好会变。",
          "2. 同一个信号在 $500 和 $1,000 两本、真单和演算里会重复，括号里的「信号」数才接近有效样本；多数小格只有十几个信号。",
          "3. 切了十几刀，总有几格碰巧好看。这里没有一格事先写过线，都只是下一步去查的题目。",
          "4. 只演算的成交是按报价估的，不是券商成交；真单在价差宽的合约上比中间价贵（见 `research/2026-12-09-ledger-fillcost.md`）。",
          "5. 每笔等权，不反映押多大：账本押满时一笔大的亏损能盖过很多笔小的盈利，所以金额另列。",
          "6. 只算已平仓的；主账户（按排名机械调仓，没有逐笔的理由）不在这份里。", ""]
    return "\n".join(L)


def main() -> None:
    rep = run()
    out = ROOT / "research"
    (out / f"{NAME}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str) + "\n")
    (out / f"{NAME}.md").write_text(report(rep))
    print(f"wrote research/{NAME}.md / .json")


if __name__ == "__main__":
    main()
