"""Two-track trade executor.

Track A (Tradier autonomous):
    stage_tradier_order() writes to logs/tradier_pending.jsonl
    auto_submit() runs governor check + submits OTOCO bracket via Tradier
    Result lands in logs/decisions.jsonl with track="tradier"

Track B (Webull suggestion):
    stage_webull_suggestion() writes to logs/suggestions.jsonl
    Telegram delivers a LOGGED button. User taps once executed in Webull;
    handler calls mark_logged() to journal the decision.

Legacy approval-gated path (Track A pre-autonomous) lives below as
submit_pending() for the approve.py CLI. Shared infra: load/find/update.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Literal

DEFAULT_SLOT_NOTIONAL = 2000.0
DEFAULT_STOP_PCT = 0.08
DEFAULT_TAKE_PCT = 0.15

Track = Literal["tradier", "webull"]


def size_shares(price: float, notional: float = DEFAULT_SLOT_NOTIONAL) -> int:
    if price <= 0:
        return 0
    return max(1, int(notional // price))


def _parse_profit_qty(action: str | None) -> int:
    if not action:
        return 5
    m = re.search(r"(\d+)", action)
    return int(m.group(1)) if m else 5


def _gen_order_id() -> str:
    return uuid.uuid4().hex[:8]


def _build_record(track: Track, ticker: str, kind: str, price: float,
                   trigger: float, thesis: str,
                   stop_pct: float | None = None,
                   take_pct: float | None = None,
                   suggested_action: str | None = None) -> dict:
    stop_pct = stop_pct or DEFAULT_STOP_PCT
    take_pct = take_pct or DEFAULT_TAKE_PCT

    if kind in ("dip_buy", "bounce"):
        qty = size_shares(price)
        side = "buy"
        limit = round(price * 1.002, 2)
        stop = round(limit * (1 - stop_pct), 2)
        take = round(limit * (1 + take_pct), 2)
        summary = (f"BUY {qty} {ticker} @ limit {limit:.2f} "
                    f"(stop {stop:.2f} / take {take:.2f})")
    elif kind == "profit_take":
        qty = _parse_profit_qty(suggested_action)
        side = "sell"
        limit = round(price * 0.998, 2)
        stop = None
        take = None
        summary = f"SELL {qty} {ticker} @ limit {limit:.2f} (trim)"
    else:
        raise ValueError(f"unknown kind {kind}")

    return {
        "order_id": _gen_order_id(),
        "ts": time.time(),
        "track": track,
        "status": "staged",
        "ticker": ticker,
        "kind": kind,
        "side": side,
        "qty": qty,
        "limit_price": limit,
        "stop_price": stop,
        "take_price": take,
        "trigger_price": trigger,
        "observed_price": price,
        "thesis": thesis,
        "summary": summary,
    }


def _append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out: list[dict] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def _rewrite_jsonl(path: Path, records: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


def _update_status(path: Path, order_id: str, new_status: str,
                    extra: dict | None = None) -> dict | None:
    records = _read_jsonl(path)
    updated = None
    for r in records:
        if r["order_id"] == order_id:
            r["status"] = new_status
            if extra:
                r.update(extra)
            updated = r
    if updated:
        _rewrite_jsonl(path, records)
    return updated


def stage_tradier_order(log_dir: Path, *, ticker: str, kind: str,
                          price: float, trigger: float, thesis: str,
                          stop_pct: float | None = None,
                          take_pct: float | None = None,
                          suggested_action: str | None = None) -> dict:
    """Stage a Track A autonomous order. Not submitted yet — governor decides."""
    record = _build_record("tradier", ticker, kind, price, trigger, thesis,
                            stop_pct=stop_pct, take_pct=take_pct,
                            suggested_action=suggested_action)
    _append_jsonl(log_dir / "tradier_pending.jsonl", record)
    return record


def stage_webull_suggestion(log_dir: Path, *, ticker: str, kind: str,
                              price: float, trigger: float, thesis: str,
                              stop_pct: float | None = None,
                              take_pct: float | None = None,
                              suggested_action: str | None = None) -> dict:
    """Stage a Track B suggestion. No execution path — user does Webull."""
    record = _build_record("webull", ticker, kind, price, trigger, thesis,
                            stop_pct=stop_pct, take_pct=take_pct,
                            suggested_action=suggested_action)
    _append_jsonl(log_dir / "suggestions.jsonl", record)
    return record


def find_tradier_staged(log_dir: Path, order_id: str) -> dict | None:
    for r in _read_jsonl(log_dir / "tradier_pending.jsonl"):
        if r["order_id"] == order_id and r["status"] == "staged":
            return r
    return None


def find_suggestion(log_dir: Path, order_id: str) -> dict | None:
    for r in _read_jsonl(log_dir / "suggestions.jsonl"):
        if r["order_id"] == order_id:
            return r
    return None


def latest_suggestion_for_kind(log_dir: Path, ticker: str,
                                  kind: str) -> dict | None:
    """Most recent suggestion record matching ticker+kind (any status)."""
    matches = [r for r in _read_jsonl(log_dir / "suggestions.jsonl")
                if r.get("ticker") == ticker and r.get("kind") == kind]
    if not matches:
        return None
    return max(matches, key=lambda r: r.get("ts", 0))


def _signal(source: str, kind: str, **fields) -> None:
    """Best-effort decision-log write — never breaks the trade path."""
    try:
        import decision_log
        decision_log.record(source, kind, **fields)
    except Exception:
        pass


def _strategy_from_thesis(thesis: str) -> str:
    t = (thesis or "").lower()
    for s in ("pead", "womack", "news-event", "hedge", "deep_analyze"):
        if t.startswith(s):
            return s.replace("-", "_")
    return "other"


def _record_fire(record: dict) -> None:
    """Log a fired trade as a training-corpus decision record."""
    try:
        import decision_log
        decision_log.record_candidate(
            _strategy_from_thesis(record.get("thesis", "")),
            record.get("ticker", ""), "fired", "fired",
            {"thesis": record.get("thesis", ""),
             "limit_price": record.get("limit_price"),
             "qty": record.get("qty")})
    except Exception:
        pass


def auto_submit(log_dir: Path, order_id: str, tradier_client, governor,
                *, production_ok: bool = False) -> dict:
    """Track A: governor-checked autonomous submission via OTOCO bracket.

    Defense-in-depth: this is the function that actually fires money orders,
    so it self-guards on environment rather than trusting scanner-level
    sandbox checks. Autonomous path is sandbox-only — a non-sandbox env
    (incl. a typo'd TRADIER_BASE) is refused unless a human-reviewed caller
    explicitly passes production_ok=True.
    """
    record = find_tradier_staged(log_dir, order_id)
    if not record:
        return {"ok": False, "message": f"Tradier order {order_id} not staged."}

    if not tradier_client.cfg.is_sandbox and not production_ok:
        _update_status(log_dir / "tradier_pending.jsonl", order_id, "blocked",
                        extra={"blocked_ts": time.time(),
                                "blocked_reason": "non-sandbox env, "
                                                  "production_ok not set"})
        return {"ok": False,
                "message": "REFUSED: auto_submit blocked — non-sandbox "
                           "environment and production_ok not set.",
                "record": record}

    if record["side"] != "buy":
        return _auto_submit_sell(log_dir, record, tradier_client)

    verdict = governor.check(tradier_client, record["ticker"], record["qty"],
                              record["limit_price"])
    if not verdict.ok:
        _update_status(log_dir / "tradier_pending.jsonl", order_id,
                        "blocked",
                        extra={"blocked_ts": time.time(),
                                "blocked_reason": verdict.reason})
        _signal("governor", "blocked", ticker=record["ticker"],
                qty=record["qty"], thesis=record.get("thesis", ""),
                reason=verdict.reason)
        return {"ok": False, "message": f"Governor blocked: {verdict.reason}",
                 "record": record}

    try:
        response = tradier_client.place_bracket(
            symbol=record["ticker"],
            qty=record["qty"],
            entry_limit=record["limit_price"],
            stop_price=record["stop_price"],
            take_profit=record["take_price"],
        )
    except Exception as e:
        return {"ok": False, "message": f"Bracket submit failed: {e}",
                 "record": record}

    env_label = "SANDBOX" if tradier_client.cfg.is_sandbox else "PRODUCTION"
    _update_status(log_dir / "tradier_pending.jsonl", order_id, "submitted",
                    extra={"submitted_ts": time.time(),
                            "tradier_response": response,
                            "env": env_label})

    governor.record_submit(record["ticker"], record["qty"],
                            record["limit_price"], response)

    decision = {
        "ts": time.time(),
        "order_id": order_id,
        "track": "tradier",
        "env": env_label,
        "ticker": record["ticker"],
        "side": record["side"],
        "qty": record["qty"],
        "limit_price": record["limit_price"],
        "stop_price": record["stop_price"],
        "take_price": record["take_price"],
        "thesis": record["thesis"],
        "order_class": "otoco",
        "tradier_response": response,
    }
    _append_jsonl(log_dir / "decisions.jsonl", decision)
    _signal("executor", "fired", ticker=record["ticker"], side="buy",
            qty=record["qty"], limit_price=record["limit_price"],
            thesis=record.get("thesis", ""), env=env_label)
    _record_fire(record)

    return {"ok": True,
            "message": f"Bracket submitted to {env_label}.",
            "response": response,
            "record": record}


def _auto_submit_sell(log_dir: Path, record: dict, tradier_client) -> dict:
    """Profit-take sell — plain limit order, no bracket."""
    try:
        response = tradier_client.place_order(
            symbol=record["ticker"],
            side="sell",
            qty=record["qty"],
            order_type="limit",
            price=record["limit_price"],
        )
    except Exception as e:
        return {"ok": False, "message": f"Sell submit failed: {e}",
                 "record": record}

    env_label = "SANDBOX" if tradier_client.cfg.is_sandbox else "PRODUCTION"
    _update_status(log_dir / "tradier_pending.jsonl", record["order_id"],
                    "submitted",
                    extra={"submitted_ts": time.time(),
                            "tradier_response": response, "env": env_label})

    decision = {
        "ts": time.time(),
        "order_id": record["order_id"],
        "track": "tradier",
        "env": env_label,
        "ticker": record["ticker"],
        "side": "sell",
        "qty": record["qty"],
        "limit_price": record["limit_price"],
        "thesis": record["thesis"],
        "order_class": "equity",
        "tradier_response": response,
    }
    _append_jsonl(log_dir / "decisions.jsonl", decision)

    return {"ok": True, "message": f"Sell submitted to {env_label}.",
             "response": response, "record": record}


def mark_logged(log_dir: Path, order_id: str,
                 user_note: str = "") -> dict:
    """Track B: user tapped LOGGED on Telegram. Journal the decision."""
    record = find_suggestion(log_dir, order_id)
    if not record:
        return {"ok": False, "message": f"Suggestion {order_id} not found."}

    _update_status(log_dir / "suggestions.jsonl", order_id, "logged",
                    extra={"logged_ts": time.time(), "user_note": user_note})

    decision = {
        "ts": time.time(),
        "order_id": order_id,
        "track": "webull",
        "ticker": record["ticker"],
        "side": record["side"],
        "qty_suggested": record["qty"],
        "limit_suggested": record["limit_price"],
        "stop_suggested": record.get("stop_price"),
        "take_suggested": record.get("take_price"),
        "thesis": record["thesis"],
        "kind": record["kind"],
        "executed_in": "webull_manual",
    }
    _append_jsonl(log_dir / "decisions.jsonl", decision)
    return {"ok": True, "message": "Logged.", "record": record}


def mark_skipped(log_dir: Path, order_id: str) -> dict:
    """Track B: user explicitly skipped suggestion. Track for FOMO analysis."""
    record = find_suggestion(log_dir, order_id)
    if not record:
        return {"ok": False, "message": f"Suggestion {order_id} not found."}
    _update_status(log_dir / "suggestions.jsonl", order_id, "skipped",
                    extra={"skipped_ts": time.time()})
    return {"ok": True, "message": "Marked skipped.", "record": record}


# === Legacy approval-gated path (kept for approve.py CLI) ===

def stage_pending_order(log_dir: Path, **kwargs) -> dict:
    """Backwards-compat alias for the old single-track flow."""
    return stage_tradier_order(log_dir, **kwargs)


def load_pending(log_dir: Path) -> list[dict]:
    p = log_dir / "tradier_pending.jsonl"
    legacy = log_dir / "pending.jsonl"
    records = _read_jsonl(p) + _read_jsonl(legacy)
    return [r for r in records if r.get("status") in ("staged", "pending")]


def find_pending(log_dir: Path, order_id: str) -> dict | None:
    return next((r for r in load_pending(log_dir) if r["order_id"] == order_id),
                None)


def update_pending_status(log_dir: Path, order_id: str, new_status: str,
                           extra: dict | None = None) -> None:
    for fname in ("tradier_pending.jsonl", "pending.jsonl"):
        _update_status(log_dir / fname, order_id, new_status, extra)


def submit_pending(log_dir: Path, order_id: str, tradier_client) -> dict:
    """Legacy: single-leg limit submit (approve.py CLI path)."""
    record = find_pending(log_dir, order_id)
    if not record:
        return {"ok": False, "message": f"Order {order_id} not in pending."}
    try:
        response = tradier_client.place_order(
            symbol=record["ticker"], side=record["side"], qty=record["qty"],
            order_type="limit", price=record["limit_price"],
        )
    except Exception as e:
        return {"ok": False, "message": f"Submit failed: {e}", "record": record}

    env_label = "SANDBOX" if tradier_client.cfg.is_sandbox else "PRODUCTION"
    update_pending_status(log_dir, order_id, "submitted",
                           extra={"submitted_ts": time.time(),
                                   "tradier_response": response,
                                   "env": env_label})
    decision = {
        "ts": time.time(), "order_id": order_id, "env": env_label,
        "track": record.get("track", "tradier"),
        "ticker": record["ticker"], "side": record["side"], "qty": record["qty"],
        "limit_price": record["limit_price"],
        "stop_price": record.get("stop_price"),
        "take_price": record.get("take_price"),
        "thesis": record["thesis"], "tradier_response": response,
    }
    _append_jsonl(log_dir / "decisions.jsonl", decision)
    return {"ok": True, "message": f"Submitted to {env_label}.",
             "response": response, "record": record}


def reject_pending(log_dir: Path, order_id: str) -> dict:
    record = find_pending(log_dir, order_id)
    if not record:
        return {"ok": False, "message": f"Order {order_id} not in pending."}
    update_pending_status(log_dir, order_id, "rejected",
                           extra={"rejected_ts": time.time()})
    return {"ok": True, "message": "Rejected.", "record": record}
