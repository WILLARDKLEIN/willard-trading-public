"""Performance tracker — crosses Tradier paper-money history with our
decisions.jsonl to compute per-strategy statistics.

Pulls:
- /accounts/.../gainloss  (realized P&L per closed position)
- /accounts/.../positions (open positions snapshot)
- /accounts/.../balances  (current equity + P&L estimates)
- logs/decisions.jsonl    (our internal record with strategy + thesis)

Outputs:
- console summary
- research/backtests/live_<stamp>.md with full breakdown
- optional Telegram delivery (--telegram)

Usage:
    python tools/performance.py
    python tools/performance.py --telegram
    python tools/performance.py --since 2026-05-01
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))

from _boot import configure_io  # noqa: E402
configure_io()

import truststore  # noqa: E402
truststore.inject_into_ssl()

from dotenv import load_dotenv  # noqa: E402
load_dotenv(ROOT / "secrets" / ".env")

from telegram_bot import TelegramBot  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402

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
    """For a closed position, find the most recent BUY decision for that
    symbol and read its strategy."""
    candidates = decision_index.get(symbol.upper(), [])
    buys = [d for d in candidates
             if d.get("side") == "buy" and d.get("track") == "tradier"]
    if not buys:
        return "Unattributed"
    latest = max(buys, key=lambda d: d.get("ts", 0))
    return map_strategy(latest.get("thesis", ""))


def fetch_gainloss(client: Tradier, start: str | None,
                    end: str | None) -> list[dict]:
    page = 1
    rows: list[dict] = []
    while True:
        try:
            data = client.gainloss(page=page, limit=100, start=start, end=end)
        except Exception as e:
            print(f"[PERF] gainloss page {page} err: {e}", file=sys.stderr)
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


def fetch_open_positions(client: Tradier) -> list[dict]:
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


def fetch_balances(client: Tradier) -> dict:
    try:
        return client.balances().get("balances", {})
    except Exception:
        return {}


def aggregate(rows: list[dict]) -> dict:
    """Compute stats from a list of closed_position rows.
    Each row has: symbol, quantity, cost, proceeds, gain_loss, gain_loss_percent,
    open_date, close_date, term."""
    if not rows:
        return {"trades": 0}
    rets = []
    pnls = []
    holds = []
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
    summary = {
        "trades": len(rets),
        "total_pnl": sum(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": (len(wins) / len(rets)) * 100,
        "avg_ret_pct": statistics.mean(rets),
        "median_ret_pct": statistics.median(rets),
        "avg_win_pct": statistics.mean(wins) if wins else 0,
        "avg_loss_pct": statistics.mean(losses) if losses else 0,
        "best_pct": max(rets),
        "worst_pct": min(rets),
        "expectancy_pct": (
            ((len(wins) / len(rets)) * (statistics.mean(wins) if wins else 0))
            + ((len(losses) / len(rets)) * (statistics.mean(losses) if losses else 0))
        ),
        "avg_hold_days": statistics.mean(holds) if holds else None,
    }
    if len(rets) > 1:
        sd = statistics.stdev(rets)
        summary["stdev_pct"] = sd
        if sd > 0:
            summary["sharpe_per_trade"] = summary["avg_ret_pct"] / sd
    return summary


def build_alpaca_section() -> str:
    """Hunter-track section ($500 fractional Alpaca paper)."""
    head = "## Alpaca paper hunter ($500 fractional)"
    try:
        from alpaca import Alpaca
        alp = Alpaca()
    except Exception as e:
        return f"{head}\n- not configured ({e})"
    try:
        acct = alp.account()
        positions = alp.positions()
    except Exception as e:
        return f"{head}\n- API err: {e}"

    path = LOGS / "alpaca_decisions.jsonl"
    exits: list[dict] = []
    entries = 0
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("action") == "exit":
                exits.append(r)
            elif r.get("action") == "entry":
                entries += 1

    lines = [head]
    eq = float(acct.get("equity", 0))
    cash = float(acct.get("cash", 0))
    bp = float(acct.get("buying_power", 0))
    lines.append(f"- equity: ${eq:,.2f}  cash: ${cash:,.2f}  "
                  f"buying_power: ${bp:,.2f}")
    lines.append(f"- entries: {entries}  realized exits: {len(exits)}")
    if exits:
        pnls = [float(e.get("exit_pl") or 0) for e in exits]
        rets = [float(e.get("exit_plpc") or 0) for e in exits]  # already percent
        wins = [r for r in rets if r > 0]
        wr = (len(wins) / len(rets)) * 100 if rets else 0
        avg = statistics.mean(rets) if rets else 0
        lines.append(f"- closed: {len(rets)}  win%: {wr:.1f}  "
                      f"avg ret: {avg:.2f}%  total P&L: ${sum(pnls):,.2f}")
    if positions:
        total_upl = sum(float(p.get("unrealized_pl") or 0) for p in positions)
        sign = "+" if total_upl >= 0 else ""
        lines.append(f"### Open positions ({len(positions)}) — "
                      f"unrealized P&L {sign}${total_upl:,.2f}")
        for pos in positions:
            sym = pos.get("symbol", "")
            qty = float(pos.get("qty", 0))
            avg = float(pos.get("avg_entry_price", 0))
            mv = float(pos.get("market_value", 0))
            upl = float(pos.get("unrealized_pl", 0))
            s = "+" if upl >= 0 else ""
            lines.append(f"- {sym} qty {qty:.6g}  cost ${avg*qty:.2f}  "
                          f"MV ${mv:.2f}  P&L {s}${upl:.2f}")
    return "\n".join(lines)


def build_report(client: Tradier, since: str | None) -> str:
    decisions = load_decisions()
    decision_index = index_decisions_by_ticker(decisions)

    gl_rows = fetch_gainloss(client, start=since, end=None)
    open_pos = fetch_open_positions(client)
    bal = fetch_balances(client)

    # Attribute each closed trade to a strategy via decision lookup
    by_strategy: dict[str, list[dict]] = defaultdict(list)
    for r in gl_rows:
        strat = attribute_strategy(r.get("symbol", ""), decision_index)
        r["_strategy"] = strat
        by_strategy[strat].append(r)

    overall = aggregate(gl_rows)
    per_strategy = {s: aggregate(rs) for s, rs in by_strategy.items()}

    # Total unrealized P&L from open positions
    unrealized = 0.0
    open_details: list[dict] = []
    for p in open_pos:
        symbol = p.get("symbol", "")
        qty = float(p.get("quantity", 0))
        cost_basis = float(p.get("cost_basis", 0))
        try:
            last = client.quote(symbol)
        except Exception:
            last = None
        if last and qty > 0:
            mv = last * qty
            pnl = mv - cost_basis
            unrealized += pnl
            strat = attribute_strategy(symbol, decision_index)
            open_details.append({
                "symbol": symbol, "qty": int(qty), "cost": cost_basis,
                "mv": mv, "pnl": pnl, "strategy": strat,
            })

    # Build markdown
    lines = [f"# Live performance — {datetime.now().isoformat()}", ""]
    if since:
        lines.append(f"_Since: {since}_\n")

    lines.append("## Account snapshot")
    lines.append(f"- equity: ${bal.get('total_equity', 0):,.2f}")
    lines.append(f"- cash: ${bal.get('total_cash', 0):,.2f}")
    lines.append(f"- market value (open): ${bal.get('market_value', 0):,.2f}")
    lines.append(f"- open_pl: ${bal.get('open_pl', 0):,.2f}")
    lines.append(f"- close_pl: ${bal.get('close_pl', 0):,.2f}")
    lines.append("")

    lines.append("## Closed P&L (overall)")
    if overall.get("trades"):
        for k, v in overall.items():
            if isinstance(v, float):
                lines.append(f"- {k}: {v:.3f}")
            else:
                lines.append(f"- {k}: {v}")
    else:
        lines.append("- no closed trades yet")
    lines.append("")

    lines.append("## Per-strategy breakdown")
    for s, stats in sorted(per_strategy.items(), key=lambda x: -x[1].get("total_pnl", 0)):
        lines.append(f"### {s}")
        for k, v in stats.items():
            if isinstance(v, float):
                lines.append(f"  - {k}: {v:.3f}")
            else:
                lines.append(f"  - {k}: {v}")
        lines.append("")

    lines.append(f"## Open positions ({len(open_details)})")
    if open_details:
        lines.append(f"- unrealized P&L: ${unrealized:,.2f}")
        for o in open_details:
            sign = "+" if o["pnl"] >= 0 else ""
            lines.append(f"  - [{o['strategy']}] {o['symbol']} x{o['qty']} "
                          f"cost ${o['cost']:,.2f}  MV ${o['mv']:,.2f}  "
                          f"P&L {sign}${o['pnl']:,.2f}")
    else:
        lines.append("- none")
    lines.append("")

    lines.append("## Closed trades (last 20)")
    for r in sorted(gl_rows, key=lambda x: x.get("close_date", ""), reverse=True)[:20]:
        sym = r.get("symbol")
        pnl = r.get("gain_loss")
        pct = r.get("gain_loss_percent")
        od = r.get("open_date", "")[:10]
        cd = r.get("close_date", "")[:10]
        strat = r.get("_strategy", "?")
        lines.append(f"- {cd}  [{strat}] {sym} P&L ${pnl} ({pct}%)  hold {od}→{cd}")

    lines.append("")
    lines.append(build_alpaca_section())

    return "\n".join(lines)


def telegram_summary(report_md: str) -> str:
    """Compress full markdown into Telegram-fittable summary (~1500 chars)."""
    lines = report_md.split("\n")
    keep_sections = ("## Account snapshot", "## Closed P&L (overall)",
                      "## Open positions", "## Alpaca paper hunter")
    out: list[str] = []
    keep = False
    for line in lines:
        if line.startswith("## "):
            keep = any(line.startswith(s) for s in keep_sections)
        if keep:
            out.append(line)
    summary = "\n".join(out)
    if len(summary) > 3500:
        summary = summary[:3450] + "\n…"
    return f"📈 Performance snapshot\n\n{summary}"


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--since", help="YYYY-MM-DD lower bound for closed trades")
    p.add_argument("--telegram", action="store_true")
    args = p.parse_args()

    cfg = TradierConfig.from_env()
    client = Tradier(cfg)

    since = args.since
    report = build_report(client, since)

    print(report)

    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    out_path = ROOT / "research" / "backtests" / f"live_{stamp}.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")
    print(f"\nReport saved: {out_path}")

    if args.telegram:
        try:
            tg = TelegramBot()
            tg.send_text(telegram_summary(report), markdown=False)
            print("Telegram delivered.")
        except Exception as e:
            print(f"[PERF TG ERR] {e}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
