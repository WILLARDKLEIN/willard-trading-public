"""Backfill the PEAD training corpus from historical earnings.

For each Russell 3000 name: pull historical earnings (yfinance — EPS
estimate vs reported) + 2y price history, reconstruct each past
post-earnings setup as a labeled decision record (features + realized
1/3/5-day forward return), and append to
logs/decision_features_backfill.jsonl.

Outcomes are computed immediately (the events are historical) — no need
for the live outcome_labeler.

Run on the Spark (no MITM cert proxy interferes with yfinance):
    .venv/bin/python tools/backfill_pead.py [limit]

`limit` (optional) — process only the first N tickers (for a smoke test).
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UNIVERSE = ROOT / "config" / "universe_russell3000.txt"
OUT = ROOT / "logs" / "decision_features_backfill.jsonl"

MIN_BEAT = 0.03   # matches config/strategy_pead.yaml
MIN_GAP = 0.02

import yfinance as yf


def load_universe() -> list[str]:
    return [ln.strip().upper()
            for ln in UNIVERSE.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.startswith("#")]


def _f(x) -> float | None:
    try:
        v = float(x)
        return v if v == v else None   # reject NaN
    except (TypeError, ValueError):
        return None


def backfill_ticker(ticker: str, out_f) -> int:
    t = yf.Ticker(ticker)
    try:
        ed = t.get_earnings_dates(limit=24)
    except Exception:
        return 0
    if ed is None or ed.empty:
        return 0
    try:
        hist = t.history(period="5y", interval="1d")
    except Exception:
        return 0
    if hist is None or hist.empty:
        return 0

    bars = sorted(
        (idx.strftime("%Y-%m-%d"), _f(row["Open"]), _f(row["Close"]))
        for idx, row in hist.iterrows()
    )
    bars = [b for b in bars if b[1] and b[2]]
    if len(bars) < 10:
        return 0

    written = 0
    for idx, row in ed.iterrows():
        est = _f(row.get("EPS Estimate"))
        rep = _f(row.get("Reported EPS"))
        if est is None or rep is None or abs(est) < 0.01:
            continue
        beat_pct = (rep - est) / abs(est)
        edate = idx.strftime("%Y-%m-%d")

        # Skip events older than the price history — they'd mis-anchor
        # to the first bar and produce garbage gap/return values.
        if edate < bars[0][0]:
            continue

        # report-day bar, then the post-earnings session (PEAD entry day)
        i = next((j for j, b in enumerate(bars) if b[0] >= edate), None)
        if i is None or i + 1 >= len(bars):
            continue
        report_close = bars[i][2]
        post_open = bars[i + 1][1]
        post_close = bars[i + 1][2]
        if report_close <= 0 or post_close <= 0:
            continue
        gap_pct = (post_open - report_close) / report_close

        oc = {"anchor_date": bars[i + 1][0],
              "anchor_close": round(post_close, 4),
              "ret_1d": None, "ret_3d": None, "ret_5d": None}
        for n in (1, 3, 5):
            ti = i + 1 + n
            if ti < len(bars):
                oc[f"ret_{n}d"] = round(
                    (bars[ti][2] - post_close) / post_close, 4)
        oc["complete"] = oc["ret_5d"] is not None

        action = ("fired" if beat_pct >= MIN_BEAT and gap_pct >= MIN_GAP
                  else "skipped")
        rec = {
            "ts": time.time(),
            "date": bars[i + 1][0],
            "strategy": "pead",
            "ticker": ticker,
            "action": action,
            "reason": "backfill",
            "source": "backfill",
            "features": {"beat_pct": round(beat_pct, 4),
                          "gap_pct": round(gap_pct, 4)},
            "outcome": oc,
        }
        out_f.write(json.dumps(rec) + "\n")
        written += 1
    return written


def main() -> int:
    universe = load_universe()
    # --slow: longer inter-call delay to dodge Yahoo rate-limiting.
    delay = 2.5 if "--slow" in sys.argv else 0.3
    limit = next((int(a) for a in sys.argv[1:] if a.isdigit()), None)
    if limit:
        universe = universe[:limit]

    # Resume-safe: skip tickers already in the output, append the rest.
    done: set[str] = set()
    if OUT.exists():
        for line in OUT.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line).get("ticker"))
            except Exception:
                pass
    todo = [t for t in universe if t not in done]
    print(f"[BACKFILL] PEAD — {len(todo)} tickers to do "
          f"({len(done)} already present), delay {delay}s", flush=True)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    total = ok = 0
    with OUT.open("a", encoding="utf-8") as f:
        for n, tk in enumerate(todo):
            try:
                w = backfill_ticker(tk, f)
                total += w
                if w:
                    ok += 1
            except Exception as e:
                print(f"  {tk}: {e}", flush=True)
            if n % 100 == 0 and n:
                print(f"  {n}/{len(todo)}  records={total} "
                      f"tickers_with_data={ok}", flush=True)
            time.sleep(delay)
    print(f"[BACKFILL DONE] +{total} records from {ok} tickers "
          f"-> {OUT.name}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
