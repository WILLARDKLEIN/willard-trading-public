"""Unified decision / signal log — logs/signals.jsonl.

Every point where the autonomous system decides to trade or NOT trade
appends one structured line here: scanner cycle outcomes, trigger
evaluations, governor verdicts, fires. One file answers "why did/didn't
anything trade" — read it via tools/why.py or the /why Telegram command.

Append-only JSONL; self-trims when the file exceeds ~4 MB.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
SIGNALS = ROOT / "logs" / "signals.jsonl"
FEATURES = ROOT / "logs" / "decision_features.jsonl"
ET = ZoneInfo("America/New_York")
_TRIM_BYTES = 4_000_000
_KEEP_LINES = 15000
_DIGITS = re.compile(r"[\d.]+%?")


def bucket(reason: str) -> str:
    """Collapse a reason string to a countable category — strips the
    embedded numbers so 'beat 2.3% below cutoff' and 'beat 1.9% below
    cutoff' tally as one skip category."""
    return _DIGITS.sub("", reason or "").replace("  ", " ").strip() or "?"


def record(source: str, kind: str, **fields) -> None:
    """Append one structured signal line.

    source — daemon name (womack, pead, news_event, monitor, governor…)
    kind   — event type (cycle, eval, blocked, fired, …)
    fields — anything else worth keeping (ticker, considered, reason…)
    """
    entry = {"ts": time.time(), "source": source, "kind": kind}
    entry.update(fields)
    try:
        SIGNALS.parent.mkdir(parents=True, exist_ok=True)
        with SIGNALS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        _maybe_trim()
    except Exception:
        pass


def record_candidate(strategy: str, ticker: str, action: str,
                     reason: str, features: dict | None = None) -> None:
    """Append a per-ticker decision record to decision_features.jsonl —
    the trainable substrate for the future local model.

    strategy — pead / womack / news_event / hedge
    action   — "fired" | "skipped"
    features — numbers available at decision time (beat_pct, gap_pct…)

    `outcome` is left null; outcome_labeler.py fills it later with the
    realized forward return. This file is the training corpus — it is
    NOT trimmed.
    """
    entry = {
        "ts": time.time(),
        "date": datetime.now(ET).strftime("%Y-%m-%d"),
        "strategy": strategy,
        "ticker": (ticker or "").upper(),
        "action": action,
        "reason": reason,
        "features": features or {},
        "outcome": None,
    }
    try:
        FEATURES.parent.mkdir(parents=True, exist_ok=True)
        with FEATURES.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception:
        pass


def _maybe_trim() -> None:
    try:
        if SIGNALS.stat().st_size < _TRIM_BYTES:
            return
        lines = SIGNALS.read_text(encoding="utf-8").splitlines()
        SIGNALS.write_text("\n".join(lines[-_KEEP_LINES:]) + "\n",
                            encoding="utf-8")
    except Exception:
        pass


def summarize(hours: float = 24.0) -> str:
    """Human-readable digest of recent signal activity — answers
    'why did/didn't anything trade'. Used by /why and tools/why.py."""
    if not SIGNALS.exists():
        return "No decision signals logged yet."
    cutoff = time.time() - hours * 3600
    rows: list[dict] = []
    for line in SIGNALS.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("ts", 0) >= cutoff:
            rows.append(r)
    if not rows:
        return f"No decision activity in the last {hours:.0f}h."

    fires = [r for r in rows if r.get("kind") == "fired"]
    blocks = [r for r in rows if r.get("kind") == "blocked"]
    out = [f"WHY — decision trace, last {hours:.0f}h", ""]

    out.append(f"Autonomous fires: {len(fires)}")
    for f in fires[-8:]:
        out.append(f"  {f.get('ticker')} {f.get('side', '')} "
                   f"x{f.get('qty')} — {f.get('thesis', '')[:60]}")

    out.append(f"Governor blocks: {len(blocks)}")
    bl: dict[str, int] = {}
    for b in blocks:
        c = bucket(b.get("reason", ""))
        bl[c] = bl.get(c, 0) + 1
    for c, n in sorted(bl.items(), key=lambda x: -x[1]):
        out.append(f"  {c} x{n}")

    for src in ("pead", "womack", "news_event"):
        cyc = [r for r in rows if r.get("source") == src
               and r.get("kind") in ("cycle", "scan")]
        if not cyc:
            continue
        tf = sum(r.get("fires", 0) for r in cyc)
        tc = sum(r.get("considered", 0) or r.get("evaluated", 0) for r in cyc)
        out.append(f"{src}: {len(cyc)} cycles, {tc} considered, {tf} fired")
        skips: dict[str, int] = {}
        for r in cyc:
            for k, v in (r.get("skips") or {}).items():
                skips[k] = skips.get(k, 0) + v
        if skips:
            top = sorted(skips.items(), key=lambda x: -x[1])[:4]
            out.append("  skips: "
                       + ", ".join(f"{k} x{v}" for k, v in top))

    if not fires:
        out.append("")
        out.append("No fires: every candidate was screened out above, or "
                   "no signal cleared a strategy's bar.")
    return "\n".join(out)
