"""Alpaca short-term hunter daemon — active whole-market opportunity seeker.

Replaces the passive alpaca_mirror. Instead of shadowing the Tradier
track, this daemon HUNTS the whole market for short-term setups:

  1. Discovery — Alpaca data-API screener (movers + most-actives). Free,
     no Finnhub limit, surfaces the day's biggest moves market-wide.
  2. Decide — hybrid LLM brain. Haiku (fast, every cycle) ranks the live
     candidate pool against current holdings and proposes entries /
     rotations. Sonnet ratifies the harder calls: harvesting a winner and
     rotating a held name out for a better one (the "negotiated" exits).
  3. Execute — long-only fractional equity on the Alpaca PAPER account,
     8-slot rotation (close the weakest to make room for a better setup).
  4. Guardrails (code-enforced, NOT LLM-trusted) — tight stop / take,
     max entries per day, daily-loss halt, price + liquidity filters.

Short-term bias: tighter stop (4%) / take (8%) than the old mirror, fast
rotation, hard daily churn + loss caps. PAPER ONLY — refuses a live base.

LLM subprocesses run with --allowedTools "" (no shell/file tools) — same
prompt-injection guard as the other LLM daemons.

Run: .venv\\Scripts\\python.exe daemon\\alpaca_hunter.py
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime, date
from pathlib import Path
from zoneinfo import ZoneInfo

from _boot import configure_io

configure_io()

import truststore

truststore.inject_into_ssl()

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

from alpaca import Alpaca  # noqa: E402
from claude_cli import claude_bin  # noqa: E402

LOGS = ROOT / "logs"
DECISIONS = LOGS / "alpaca_decisions.jsonl"
STATE_PATH = LOGS / ".alpaca_hunter_state.json"
ET = ZoneInfo("America/New_York")

POLL_MINUTES = 5
MAX_POSITIONS = 8
POSITION_PCT = 0.10          # notional per slot, fraction of equity
STOP_PCT = 0.04              # floor stop; per-name stop is ATR-scaled up from here
STOP_ATR_MULT = 1.5          # stop = mult * ATR(14)/price, floored at STOP_PCT
STOP_PCT_MAX = 0.12          # hard cap so a hyper-volatile name still has a stop
TAKE_PCT = 0.08              # winner at +8% -> Sonnet harvest negotiation
MAX_ENTRIES_PER_DAY = 12     # churn cap (entries + rotations)
DAILY_LOSS_HALT_PCT = 0.05   # halt new entries if day P&L <= -5% of start
PDT_MAX_DAY_TRADES = 3       # sub-$25K margin: 3 day-trades / 5 biz days
PRICE_MIN, PRICE_MAX = 5.0, 600.0
GAINER_PCT_MIN, GAINER_PCT_MAX = 3.0, 30.0  # momentum band; skip parabolic pumps
TOP_MOVERS, TOP_ACTIVES = 25, 25
HAIKU, SONNET = "haiku", "sonnet"


# --- market clock --------------------------------------------------------

def in_market_hours() -> bool:
    now = datetime.now(ET)
    if now.weekday() >= 5:
        return False
    from datetime import time as dtime
    return dtime(9, 30) <= now.time() <= dtime(16, 0)


# --- state ---------------------------------------------------------------

def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except Exception:
            pass
    return {}


def save_state(s: dict) -> None:
    try:
        STATE_PATH.write_text(json.dumps(s))
    except Exception:
        pass


def roll_day(state: dict, equity: float) -> dict:
    """Reset the per-day counters at the first cycle of a new trading day."""
    today = date.today().isoformat()
    if state.get("day") != today:
        state = {"day": today, "entries_today": 0, "start_equity": equity}
        save_state(state)
    return state


def log_decision(**fields) -> None:
    fields["ts"] = time.time()
    try:
        with DECISIONS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(fields) + "\n")
    except Exception:
        pass


def opened_today() -> set[str]:
    """Tickers we ENTERED today — closing one of these same day is a
    day-trade (PDT-counted); closing an overnight position is not."""
    out: set[str] = set()
    if not DECISIONS.exists():
        return out
    today = datetime.now(ET).date()
    for line in DECISIONS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("action") != "entry":
            continue
        try:
            if datetime.fromtimestamp(r.get("ts", 0), ET).date() == today:
                out.add(str(r.get("ticker", "")).upper())
        except Exception:
            pass
    return out


# --- LLM (locked: no tools) ----------------------------------------------

def invoke_llm(system: str, user: str, model: str) -> str:
    cmd = [claude_bin(), "-p", "--append-system-prompt", system,
           "--model", model, "--output-format", "text",
           "--allowedTools", ""]  # no shell/file tools (injection guard)
    try:
        r = subprocess.run(cmd, input=user, capture_output=True, text=True,
                           timeout=180, encoding="utf-8")
        if r.returncode != 0:
            print(f"[HUNTER LLM ERR] rc={r.returncode} {r.stderr[:300]}",
                  file=sys.stderr)
        return r.stdout or ""
    except Exception as e:
        print(f"[HUNTER LLM ERR] {e}", file=sys.stderr)
        return ""


def parse_json(text: str) -> dict:
    """Extract the first JSON object from an LLM text response."""
    if not text:
        return {}
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except Exception:
        return {}


# --- discovery -----------------------------------------------------------

_FRACTIONABLE_CACHE: dict[str, bool] = {}


def is_fractionable(alp: Alpaca, sym: str) -> bool:
    """Cached check — the hunter buys notional/fractional, so a candidate
    must be tradable AND fractionable or Alpaca rejects the order (403)."""
    if sym not in _FRACTIONABLE_CACHE:
        a = alp.asset(sym)
        _FRACTIONABLE_CACHE[sym] = bool(a.get("tradable") and a.get("fractionable"))
    return _FRACTIONABLE_CACHE[sym]


def discovery(alp: Alpaca, held: set[str]) -> list[dict]:
    """Whole-market candidate pool from the Alpaca screener, filtered."""
    pool: dict[str, dict] = {}
    mv = alp.movers(TOP_MOVERS)
    for g in mv.get("gainers", []):
        s = (g.get("symbol") or "").upper()
        pct = g.get("percent_change")
        # Momentum band: skip parabolic pumps (already extended) — "don't chase".
        if pct is not None and not (GAINER_PCT_MIN <= pct <= GAINER_PCT_MAX):
            continue
        if s:
            pool[s] = {"symbol": s, "price": g.get("price"),
                       "pct": pct, "src": "gainer"}
    for ma in alp.most_actives(TOP_ACTIVES):
        s = (ma.get("symbol") or "").upper()
        if s and s not in pool:
            pool[s] = {"symbol": s, "price": None, "pct": None,
                       "vol": ma.get("volume"), "src": "active"}
    out: list[dict] = []
    for s, c in pool.items():
        if s in held:
            continue
        p = c.get("price")
        if p is None:
            p = alp.quote(s)
            c["price"] = p
        if p is None or p < PRICE_MIN or p > PRICE_MAX:
            continue
        if not is_fractionable(alp, s):
            continue
        out.append(c)
    return out


# --- context + prompts ---------------------------------------------------

HAIKU_SYSTEM = (
    "You are a short-term equity hunter on a small PAPER account. Long-only, "
    "intraday-to-few-day momentum. You pick from a provided candidate list of "
    "today's biggest market movers and most-active names. Favor strong, fresh "
    "momentum with room to run; avoid names already extended or fading. You "
    "may also propose ROTATIONS: close a current holding that has stalled or "
    "is the weakest, to free a slot for a clearly better candidate. "
    "DIVERSIFY: do not concentrate the book in one theme/sector. If current "
    "holdings already cluster (e.g. several quantum, AI/semis, leveraged/inverse "
    "ETFs, crypto-proxy, or biotech names), do NOT add another from that "
    "cluster - prefer a candidate from an under-represented area, or skip. A "
    "correlated book all drops together. "
    "Be selective - most cycles add 0-2 names. "
    "Respond ONLY with a JSON object: "
    '{"summary":"<one line>","enter":["SYM",...],'
    '"rotate":[{"out":"HELD_SYM","in":"CANDIDATE_SYM","why":"..."}]}. '
    "Only use symbols from the candidate list for enter/in; only use held "
    "symbols for out. Empty arrays are fine."
)

SONNET_HARVEST_SYSTEM = (
    "You are deciding whether to HARVEST a winning short-term paper position "
    "or let it run. Consider the gain, the name's momentum, and whether the "
    "slot is better used elsewhere. This is a deliberate profit-taking call. "
    'Respond ONLY with JSON: {"decision":"harvest"|"hold","why":"<one line>"}.'
)

SONNET_ROTATE_SYSTEM = (
    "You are ratifying a ROTATION: closing a current short-term paper holding "
    "to open a new candidate in its place (only 8 slots exist). Approve only "
    "if the new name is clearly a better short-term setup than the one being "
    "closed. Be conservative - rejecting a weak rotation is fine. "
    'Respond ONLY with JSON: {"decision":"approve"|"reject","why":"<one line>"}.'
)


def positions_view(positions: list[dict]) -> list[dict]:
    view = []
    for p in positions:
        try:
            view.append({
                "sym": p.get("symbol"),
                "qty": round(float(p.get("qty", 0)), 4),
                "entry": round(float(p.get("avg_entry_price", 0)), 2),
                "last": round(float(p.get("current_price", 0)), 2),
                "plpc": round(float(p.get("unrealized_plpc", 0)) * 100, 2),
            })
        except (TypeError, ValueError):
            continue
    return view


# --- execution helpers ---------------------------------------------------

def notional_for(equity: float) -> float:
    return round(equity * POSITION_PCT, 2)


def enter(alp: Alpaca, sym: str, notional: float, why: str) -> bool:
    try:
        o = alp.place_order(sym, "buy", notional=notional)
    except Exception as e:
        print(f"[HUNTER] {sym} buy err: {e}", file=sys.stderr)
        log_decision(action="error", ticker=sym, reason=str(e)[:200])
        return False
    print(f"[HUNTER ENTRY] {sym} ${notional:.2f} :: {why[:80]}")
    log_decision(action="entry", ticker=sym, notional=notional,
                 order_id=o.get("id"), status=o.get("status"), reason=why[:200])
    return True


def close(alp: Alpaca, p: dict, reason: str) -> bool:
    sym = p.get("symbol", "")
    try:
        alp.close_position(sym)
    except Exception as e:
        print(f"[HUNTER] {sym} close err: {e}", file=sys.stderr)
        return False
    try:
        plpc = round(float(p.get("unrealized_plpc", 0)) * 100, 2)
    except (TypeError, ValueError):
        plpc = None
    print(f"[HUNTER EXIT] {sym} {reason} plpc={plpc}%")
    log_decision(action="exit", ticker=sym, reason=reason, exit_plpc=plpc,
                 exit_pl=p.get("unrealized_pl"))
    return True


# --- ATR-scaled stop -----------------------------------------------------

_ATR_STOP_CACHE: dict[str, tuple[str, float]] = {}  # sym -> (ET date, stop_pct)


def atr_stop_pct(alp: Alpaca, sym: str, price: float) -> float:
    """Per-name stop %: ATR(14)-scaled, floored at STOP_PCT, capped at
    STOP_PCT_MAX. The hunter picks 3-30% daily movers; a flat 4% stop
    noise-trips them, which both churns the book and burns PDT day-trades.
    A volatile name gets a wider stop so only a real reversal cuts it.
    Cached once per ET day per symbol (≤8 positions, but spares data calls)."""
    today = datetime.now(ET).date().isoformat()
    cached = _ATR_STOP_CACHE.get(sym)
    if cached and cached[0] == today:
        return cached[1]
    pct = STOP_PCT
    try:
        bars = alp.bars(sym, timeframe="1Day", limit=15)
        if len(bars) >= 2 and price > 0:
            trs: list[float] = []
            prev_close = bars[0].get("c")
            for b in bars[1:]:
                hi, lo, c = b.get("h"), b.get("l"), b.get("c")
                if None in (hi, lo, prev_close):
                    prev_close = c
                    continue
                tr = max(hi - lo, abs(hi - prev_close), abs(lo - prev_close))
                trs.append(tr)
                prev_close = c
            if trs:
                atr = sum(trs) / len(trs)
                pct = max(STOP_PCT, min(STOP_PCT_MAX, STOP_ATR_MULT * atr / price))
    except Exception:
        pass
    _ATR_STOP_CACHE[sym] = (today, pct)
    return pct


# --- cycle ---------------------------------------------------------------

def cycle(alp: Alpaca, state: dict) -> dict:
    acct = alp.account()
    equity = float(acct.get("equity", 0))
    buying_power = float(acct.get("buying_power", 0))
    state = roll_day(state, equity)

    positions = alp.positions()
    held = {p["symbol"].upper() for p in positions}

    # PDT budget: a same-day buy+sell is a day-trade; a sub-$25K margin account
    # gets 3 per 5 business days. Closing a position opened a PRIOR day is NOT a
    # day-trade. daytrade_count from Alpaca is authoritative.
    dt_remaining = max(0, PDT_MAX_DAY_TRADES - int(acct.get("daytrade_count", 0)))
    today_syms = opened_today()

    def pdt_ok_to_close(sym: str) -> bool:
        # overnight position -> always; today position -> needs day-trade budget
        return sym not in today_syms or dt_remaining > 0

    # 1. Auto stop-loss (code, no LLM) — cut losers fast. Stop is ATR-scaled
    # per name so high-vol momentum picks aren't noise-stopped at a flat 4%.
    for p in positions:
        sym = p["symbol"].upper()
        try:
            plpc = float(p.get("unrealized_plpc"))
        except (TypeError, ValueError):
            continue
        try:
            price = float(p.get("current_price", 0))
        except (TypeError, ValueError):
            price = 0.0
        stop_pct = atr_stop_pct(alp, sym, price)
        if plpc <= -stop_pct:
            if not pdt_ok_to_close(sym):
                print(f"[HUNTER PDT-HOLD] {sym} {plpc*100:.1f}% — stop blocked, "
                      f"day-trade budget 0; holding overnight (exits next day)")
                continue
            if close(alp, p, f"stop ({stop_pct*100:.1f}%)"):
                held.discard(sym)
                if sym in today_syms:
                    dt_remaining -= 1

    # 2. Take-profit candidates -> Sonnet harvest negotiation.
    for p in positions:
        sym = p.get("symbol", "").upper()
        if sym not in held:
            continue
        try:
            plpc = float(p.get("unrealized_plpc"))
        except (TypeError, ValueError):
            continue
        if plpc >= TAKE_PCT:
            if not pdt_ok_to_close(sym):
                print(f"[HUNTER PDT-HOLD] {sym} +{plpc*100:.1f}% — take deferred, "
                      f"day-trade budget 0; holds overnight")
                continue
            ask = (f"Position {sym}: +{plpc*100:.1f}% (entry "
                   f"{p.get('avg_entry_price')}, last {p.get('current_price')}). "
                   f"Harvest the gain or let it run?")
            d = parse_json(invoke_llm(SONNET_HARVEST_SYSTEM, ask, SONNET))
            if d.get("decision") == "harvest":
                if close(alp, p, f"take (negotiated: {d.get('why','')[:60]})"):
                    held.discard(sym)
                    if sym in today_syms:
                        dt_remaining -= 1
            else:
                print(f"[HUNTER HOLD] {sym} +{plpc*100:.1f}% — "
                      f"let run ({d.get('why','')[:60]})")

    # 3. Halt checks — manage-only when tripped.
    start_eq = state.get("start_equity", equity) or equity
    day_pl_pct = (equity - start_eq) / start_eq if start_eq else 0.0
    halted = (state.get("entries_today", 0) >= MAX_ENTRIES_PER_DAY
              or day_pl_pct <= -DAILY_LOSS_HALT_PCT)
    if halted:
        print(f"[HUNTER HALT] entries={state.get('entries_today')}/"
              f"{MAX_ENTRIES_PER_DAY} day_pl={day_pl_pct*100:.1f}% — no new entries")
        return state

    # 4. Discovery + Haiku decision.
    candidates = discovery(alp, held)
    if not candidates:
        return state
    cand_view = [{"sym": c["symbol"], "price": c["price"],
                  "pct": c.get("pct"), "src": c["src"]} for c in candidates[:30]]
    ctx = {
        "account": {"equity": round(equity, 2),
                    "buying_power": round(buying_power, 2),
                    "slots_used": len(held), "max_slots": MAX_POSITIONS,
                    "entries_today": state.get("entries_today", 0),
                    "max_entries": MAX_ENTRIES_PER_DAY},
        "positions": positions_view(positions),
        "candidates": cand_view,
    }
    decision = parse_json(invoke_llm(
        HAIKU_SYSTEM, json.dumps(ctx, indent=1), HAIKU))
    if decision.get("summary"):
        print(f"[HUNTER] {decision['summary'][:120]}")

    cand_syms = {c["symbol"] for c in candidates}
    notional = notional_for(equity)
    entries_left = MAX_ENTRIES_PER_DAY - state.get("entries_today", 0)

    # 5. Rotations (Sonnet-ratified) — close weak held, open better candidate.
    for rot in decision.get("rotate", []) or []:
        if entries_left <= 0:
            break
        out_sym = (rot.get("out") or "").upper()
        in_sym = (rot.get("in") or "").upper()
        if out_sym not in held or in_sym not in cand_syms or in_sym in held:
            continue
        if not pdt_ok_to_close(out_sym):
            continue  # can't close a same-day position without day-trade budget
        ask = (f"Close held {out_sym} to open {in_sym}? "
               f"Why: {rot.get('why','')}. Positions: {positions_view(positions)}. "
               f"Candidate {in_sym}: "
               f"{next((c for c in cand_view if c['sym']==in_sym), {})}.")
        d = parse_json(invoke_llm(SONNET_ROTATE_SYSTEM, ask, SONNET))
        if d.get("decision") != "approve":
            print(f"[HUNTER ROTATE-REJECT] {out_sym}->{in_sym} "
                  f"({d.get('why','')[:60]})")
            continue
        p = next((x for x in positions if x.get("symbol", "").upper() == out_sym),
                 None)
        if not p or not close(alp, p, f"rotate->{in_sym}"):
            continue
        held.discard(out_sym)
        if out_sym in today_syms:
            dt_remaining -= 1
        time.sleep(2)
        bp = float(alp.account().get("buying_power", 0))
        if bp >= notional and enter(alp, in_sym, notional,
                                    f"rotate from {out_sym}: {rot.get('why','')}"):
            held.add(in_sym)
            state["entries_today"] = state.get("entries_today", 0) + 1
            entries_left -= 1

    # 6. New entries into free slots. Opening an EMPTY slot is not a day-trade
    # (only a same-day round-trip is), so PDT budget does not gate entries —
    # it only gates same-day CLOSES, handled by pdt_ok_to_close above, which
    # defers a stop to the next session when the day-trade budget is spent.
    # Previously a `dt_remaining <= reserve` pause froze the book at its current
    # slot count whenever 2+ day-trades had been used, idling most of the cash.
    decision_enter = decision.get("enter", []) or []
    for sym in decision_enter:
        sym = (sym or "").upper()
        if entries_left <= 0 or len(held) >= MAX_POSITIONS:
            break
        if sym not in cand_syms or sym in held:
            continue
        if notional < 1.0 or notional > buying_power:
            continue
        if enter(alp, sym, notional, "haiku pick"):
            held.add(sym)
            buying_power -= notional
            state["entries_today"] = state.get("entries_today", 0) + 1
            entries_left -= 1

    save_state(state)
    return state


def main() -> int:
    try:
        alp = Alpaca()
    except RuntimeError as e:
        print(f"[BOOT FATAL] {e}")
        return 1
    if not alp.cfg.is_paper:
        print("[BOOT REFUSE] alpaca_hunter only runs against the paper base.")
        return 2

    print(f"[BOOT] alpaca_hunter — long-only short-term hunter. "
          f"slots={MAX_POSITIONS} stop={STOP_PCT:.0%}-{STOP_PCT_MAX:.0%}ATR "
          f"take={TAKE_PCT:.0%} max_entries/day={MAX_ENTRIES_PER_DAY} "
          f"poll={POLL_MINUTES}m")
    state = load_state()
    while True:
        if not in_market_hours():
            time.sleep(300)
            continue
        try:
            state = cycle(alp, state)
        except Exception as e:
            print(f"[HUNTER ERR] {e}", file=sys.stderr)
        time.sleep(POLL_MINUTES * 60)


if __name__ == "__main__":
    sys.exit(main())
