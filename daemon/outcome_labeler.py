"""Forward-outcome labeler.

Stamps `logs/decision_features.jsonl` records with realized forward
returns (1 / 3 / 5 trading days after the decision) so the per-ticker
decision data becomes a trainable (features -> outcome) set for the
future local model.

Reward signal:
  fired   -> forward return = money earned / lost
  skipped -> a positive forward return = a lost opportunity

Runs every 6h. Reads Tradier daily history. No market-hours gating —
forward returns settle on the daily timeframe.

Run: .venv\\Scripts\\python.exe daemon\\outcome_labeler.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from _boot import configure_io
configure_io()

import truststore
truststore.inject_into_ssl()

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

from indicators import _history  # noqa: E402
from tradier import Tradier, TradierConfig  # noqa: E402

FEATURES = ROOT / "logs" / "decision_features.jsonl"
CYCLE_HOURS = 6


def _read() -> list[dict]:
    if not FEATURES.exists():
        return []
    out: list[dict] = []
    for line in FEATURES.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    return out


def _write(records: list[dict]) -> None:
    tmp = FEATURES.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")
    tmp.replace(FEATURES)


def _compute_outcome(bars: list[dict], decision_date: str) -> dict | None:
    """Forward returns vs the anchor (first bar on/after the decision date)."""
    anchor_idx = None
    for j, b in enumerate(bars):
        if b.get("date", "") >= decision_date:
            anchor_idx = j
            break
    if anchor_idx is None:
        return None
    try:
        anchor_close = float(bars[anchor_idx]["close"])
    except Exception:
        return None
    if anchor_close <= 0:
        return None

    oc: dict = {
        "anchor_date": bars[anchor_idx].get("date"),
        "anchor_close": round(anchor_close, 4),
        "ret_1d": None, "ret_3d": None, "ret_5d": None,
    }
    for n in (1, 3, 5):
        ti = anchor_idx + n
        if ti < len(bars):
            try:
                c = float(bars[ti]["close"])
                oc[f"ret_{n}d"] = round((c - anchor_close) / anchor_close, 4)
            except Exception:
                pass
    oc["complete"] = oc["ret_5d"] is not None
    oc["labeled_ts"] = time.time()
    return oc


def label_once(client: Tradier) -> tuple[int, int]:
    records = _read()
    todo: dict[str, list[dict]] = {}
    for r in records:
        oc = r.get("outcome")
        if oc and oc.get("complete"):
            continue
        if r.get("ticker") and r.get("date"):
            todo.setdefault(r["ticker"], []).append(r)
    if not todo:
        return 0, 0

    # Compute outcomes keyed by record ts (slow phase — history fetches).
    outcomes: dict[float, dict] = {}
    for ticker, recs in todo.items():
        bars = _history(client, ticker, days=20)
        if not bars:
            continue
        bars = sorted(bars, key=lambda b: b.get("date", ""))
        for r in recs:
            oc = _compute_outcome(bars, r["date"])
            if oc is not None:
                outcomes[r["ts"]] = oc

    if not outcomes:
        return 0, 0

    # Re-read fresh so records appended during the fetch phase survive.
    fresh = _read()
    labeled = completed = 0
    for r in fresh:
        oc = outcomes.get(r.get("ts"))
        if oc is not None:
            r["outcome"] = oc
            labeled += 1
            if oc.get("complete"):
                completed += 1
    _write(fresh)
    return labeled, completed


def main() -> int:
    try:
        client = Tradier(TradierConfig.from_env())
    except RuntimeError as e:
        print(f"[BOOT FATAL] Tradier: {e}")
        return 1
    print(f"[BOOT] outcome_labeler — cycle {CYCLE_HOURS}h")
    while True:
        try:
            labeled, completed = label_once(client)
            print(f"[LABELER] updated {labeled} records "
                  f"({completed} now complete)")
        except Exception as e:
            print(f"[LABELER ERR] {e}", file=sys.stderr)
        time.sleep(CYCLE_HOURS * 3600)


if __name__ == "__main__":
    sys.exit(main())
