"""Performance aggregation library — shared by tools/performance.py and
daemon/strategist.py. Pulls Tradier history + crosses with decisions.jsonl
to compute per-strategy stats. Compact text output for token-conscious
strategist context.
"""
from __future__ import annotations

import json
import statistics
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"


def load_decisions() -> list[dict]:
    p = LOGS / "decisions.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").strip().split("\n"):
        if line.strip():
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    return out


def map_strategy(thesis: str) -> str:
    t = (thesis or "").lower()
    if t.startswith("womack"):
        return "Womack"
    if t.startswith("pead"):
        return "PEAD"
    if t.startswith("news-event"):
        return "News-event"
    if t.startswith("deep_analyze"):
        return "DeepAnalyze"
    if t.startswith("hedge"):
        return "Hedge"
    if t.startswith("smoke") or "smoke test" in t or "round-trip" in t:
        return "Smoke"
    if t.startswith("test fire"):
        return "TestFire"
    if t.startswith("position_manager"):
        return "PosMgr"
    if t.startswith("supervisor"):
        return "Supervisor"
    return "Other"


def index_decisions_by_ticker(decisions: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for d in decisions:
        if d.get("track") != "tradier":
            continue
        out[d.get("ticker", "?").upper()].append(d)
    return out


def attribute_strategy(symbol: str, decision_index: dict) -> str:
    candidates = decision_index.get(symbol.upper(), [])
    buys = [d for d in candidates
             if d.get("side") == "buy" and d.get("track") == "tradier"]
    if not buys:
        return "Unattributed"
    latest = max(buys, key=lambda d: d.get("ts", 0))
    return map_strategy(latest.get("thesis", ""))


def fetch_gainloss(client, start: str | None = None,
                    end: str | None = None) -> list[dict]:
    page = 1
    rows: list[dict] = []
    while True:
        try:
            data = client.gainloss(page=page, limit=100, start=start, end=end)
        except Exception:
            break
        gl = data.get("gainloss")
        if not gl or gl == "null":
            break
        items = gl.get("closed_position", [])
        if isinstance(items, dict):
            items = [items]
        if not items:
            break
        rows.extend(items)
        if len(items) < 100:
            break
        page += 1
    return rows


def fetch_open_positions(client) -> list[dict]:
    try:
        data = client.positions()
    except Exception:
        return []
    pos = data.get("positions")
    if not pos or pos == "null":
        return []
    items = pos.get("position", [])
    if isinstance(items, dict):
        items = [items]
    return items


def fetch_balances(client) -> dict:
    try:
        return client.balances().get("balances", {})
    except Exception:
        return {}


def aggregate(rows: list[dict]) -> dict:
    if not rows:
        return {"trades": 0}
    rets: list[float] = []
    pnls: list[float] = []
    holds: list[int] = []
    for r in rows:
        try:
            pnl = float(r.get("gain_loss", 0))
            cost = float(r.get("cost", 0))
            if cost == 0:
                continue
            pnls.append(pnl)
            rets.append(pnl / abs(cost) * 100)
            od = r.get("open_date", "")
            cd = r.get("close_date", "")
            if od and cd:
                try:
                    od_dt = datetime.fromisoformat(od.replace("Z", "+00:00"))
                    cd_dt = datetime.fromisoformat(cd.replace("Z", "+00:00"))
                    holds.append((cd_dt - od_dt).days)
                except Exception:
                    pass
        except Exception:
            continue
    if not rets:
        return {"trades": 0}
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    out: dict = {
        "trades": len(rets),
        "total_pnl": round(sum(pnls), 2),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round((len(wins) / len(rets)) * 100, 1),
        "avg_ret_pct": round(statistics.mean(rets), 2),
        "expectancy_pct": round(
            ((len(wins) / len(rets)) * (statistics.mean(wins) if wins else 0))
            + ((len(losses) / len(rets)) * (statistics.mean(losses) if losses else 0)),
            2),
        "best_pct": round(max(rets), 2),
        "worst_pct": round(min(rets), 2),
    }
    if wins:
        out["avg_win_pct"] = round(statistics.mean(wins), 2)
    if losses:
        out["avg_loss_pct"] = round(statistics.mean(losses), 2)
    if holds:
        out["avg_hold_days"] = round(statistics.mean(holds), 1)
    if len(rets) > 1:
        sd = statistics.stdev(rets)
        if sd > 0:
            out["sharpe_per_trade"] = round(statistics.mean(rets) / sd, 2)
    return out


def per_strategy_stats(client, since: str | None = None) -> dict:
    decisions = load_decisions()
    idx = index_decisions_by_ticker(decisions)
    gl_rows = fetch_gainloss(client, start=since)

    by_strategy: dict[str, list[dict]] = defaultdict(list)
    for r in gl_rows:
        strat = attribute_strategy(r.get("symbol", ""), idx)
        r["_strategy"] = strat
        by_strategy[strat].append(r)

    return {
        "overall": aggregate(gl_rows),
        "per_strategy": {s: aggregate(rs) for s, rs in by_strategy.items()},
        "closed_count": len(gl_rows),
    }


def compact_summary(client, since: str | None = None,
                      max_chars: int = 2500) -> str:
    """Compact text summary for strategist context. Always fits in budget."""
    bal = fetch_balances(client)
    stats = per_strategy_stats(client, since=since)
    open_pos = fetch_open_positions(client)
    decisions = load_decisions()
    idx = index_decisions_by_ticker(decisions)

    lines: list[str] = []
    lines.append("## Tradier paper performance (live)")
    lines.append(f"- equity: ${bal.get('total_equity', 0):,.2f}  "
                  f"cash: ${bal.get('total_cash', 0):,.2f}  "
                  f"open_pl: ${bal.get('open_pl', 0):,.2f}  "
                  f"close_pl: ${bal.get('close_pl', 0):,.2f}")

    overall = stats["overall"]
    if overall.get("trades"):
        lines.append(f"- closed trades: {overall['trades']}  "
                      f"win%: {overall.get('win_rate_pct', 0)}  "
                      f"avg ret: {overall.get('avg_ret_pct', 0)}%  "
                      f"expectancy: {overall.get('expectancy_pct', 0)}%  "
                      f"total P&L: ${overall.get('total_pnl', 0):,.2f}")
        if "sharpe_per_trade" in overall:
            lines.append(f"- Sharpe (per-trade): {overall['sharpe_per_trade']}")
    else:
        lines.append("- closed trades: 0 (no realized stats yet)")

    lines.append("### Per-strategy")
    for s, st in sorted(stats["per_strategy"].items(),
                          key=lambda x: -(x[1].get("total_pnl", 0))):
        if not st.get("trades"):
            continue
        line = (f"- {s}: n={st['trades']}  "
                 f"win%={st.get('win_rate_pct', 0)}  "
                 f"exp={st.get('expectancy_pct', 0)}%  "
                 f"P&L=${st.get('total_pnl', 0):,.2f}")
        if "sharpe_per_trade" in st:
            line += f"  Sharpe={st['sharpe_per_trade']}"
        if "avg_hold_days" in st:
            line += f"  hold={st['avg_hold_days']}d"
        lines.append(line)
    if not stats["per_strategy"]:
        lines.append("- (none yet)")

    if open_pos:
        lines.append(f"### Open positions ({len(open_pos)})")
        for p in open_pos:
            sym = p.get("symbol", "")
            qty = float(p.get("quantity", 0))
            cost = float(p.get("cost_basis", 0))
            strat = attribute_strategy(sym, idx)
            try:
                last = client.quote(sym)
            except Exception:
                last = None
            if last and qty > 0:
                pnl = last * qty - cost
                sign = "+" if pnl >= 0 else ""
                lines.append(f"- [{strat}] {sym} x{int(qty)} "
                              f"cost ${cost:,.2f} P&L {sign}${pnl:,.2f}")
            else:
                lines.append(f"- [{strat}] {sym} x{int(qty)} cost ${cost:,.2f}")

    out = "\n".join(lines)
    if len(out) > max_chars:
        out = out[:max_chars - 20] + "\n…(trimmed)"
    return out
