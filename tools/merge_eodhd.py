"""Merge EODHD real EPS surprises into the enriched PEAD corpus.

logs/eodhd_earnings.jsonl holds real analyst-estimate-vs-reported EPS
per quarter. This matches each PEAD event (by ticker + report date)
to its EODHD earnings record and adds:

  eodhd_surprise        - real EPS surprise, fraction (actual vs est)
  eodhd_prior_surprise  - prior quarter's real surprise
  eodhd_surprise_streak - consecutive prior real beats (surprise > 0)
  eodhd_surprise_std    - std of up to 6 prior real surprises (consistency)
  eodhd_bmo             - 1 before-market, 0 after-market

Rewrites logs/decision_features_enriched.jsonl in place. Re-runnable
(re-derives features each time). Reports the match rate.

    python tools/merge_eodhd.py
"""
from __future__ import annotations

import bisect
import datetime as dt
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENRICHED = ROOT / "logs" / "decision_features_enriched.jsonl"
EODHD = ROOT / "logs" / "eodhd_earnings.jsonl"

MATCH_WINDOW_DAYS = 6   # EODHD report_date vs PEAD anchor


def load_jsonl(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def surprise_of(e: dict) -> float | None:
    """Real EPS surprise as a fraction."""
    sp = e.get("surprise_pct")
    if sp is not None:
        try:
            return float(sp) / 100.0
        except (TypeError, ValueError):
            pass
    a, est = e.get("eps_actual"), e.get("eps_estimate")
    try:
        a, est = float(a), float(est)
    except (TypeError, ValueError):
        return None
    if abs(est) < 0.01:
        return None
    return (a - est) / abs(est)


def std(vals: list[float]) -> float | None:
    if len(vals) < 2:
        return None
    m = sum(vals) / len(vals)
    return (sum((v - m) ** 2 for v in vals) / (len(vals) - 1)) ** 0.5


def build_ticker_index(eodhd: list[dict]) -> dict:
    """Per ticker: sorted reported events with derived surprise stats."""
    groups: dict[str, list[dict]] = {}
    for e in eodhd:
        if e.get("eps_actual") is None or not e.get("report_date"):
            continue
        s = surprise_of(e)
        if s is None:
            continue
        groups.setdefault(e["ticker"], []).append(
            {"report_date": e["report_date"], "surprise": s,
             "bmo": 1 if e.get("before_after") == "BeforeMarket" else 0})

    index: dict[str, dict] = {}
    for tk, evs in groups.items():
        evs.sort(key=lambda x: x["report_date"])
        for i, ev in enumerate(evs):
            prior = evs[:i]
            ev["prior_surprise"] = prior[-1]["surprise"] if prior else None
            streak = 0
            for p in reversed(prior):
                if p["surprise"] > 0:
                    streak += 1
                else:
                    break
            ev["streak"] = streak
            ev["std"] = std([p["surprise"] for p in prior[-6:]])
        index[tk] = {"dates": [e["report_date"] for e in evs], "evs": evs}
    return index


def main() -> int:
    recs = load_jsonl(ENRICHED)
    eodhd = load_jsonl(EODHD)
    print(f"[MERGE] {len(recs)} corpus records, "
          f"{len(eodhd)} EODHD earnings rows")
    index = build_ticker_index(eodhd)
    print(f"[MERGE] {len(index)} tickers with reported EODHD earnings")

    matched = 0
    for r in recs:
        feats = r.setdefault("features", {})
        for k in ("eodhd_surprise", "eodhd_prior_surprise",
                  "eodhd_surprise_streak", "eodhd_surprise_std",
                  "eodhd_bmo"):
            feats[k] = None
        tk = r.get("ticker")
        anchor = (r.get("outcome") or {}).get("anchor_date") or r.get("date")
        idx = index.get(tk)
        if not idx or not anchor:
            continue
        # latest EODHD report on or before the PEAD anchor
        j = bisect.bisect_right(idx["dates"], anchor) - 1
        if j < 0:
            continue
        ev = idx["evs"][j]
        try:
            gap = (dt.date.fromisoformat(anchor)
                   - dt.date.fromisoformat(ev["report_date"])).days
        except Exception:
            continue
        if not (0 <= gap <= MATCH_WINDOW_DAYS):
            continue
        feats["eodhd_surprise"] = round(ev["surprise"], 4)
        feats["eodhd_prior_surprise"] = (
            round(ev["prior_surprise"], 4)
            if ev["prior_surprise"] is not None else None)
        feats["eodhd_surprise_streak"] = ev["streak"]
        feats["eodhd_surprise_std"] = (
            round(ev["std"], 4) if ev["std"] is not None else None)
        feats["eodhd_bmo"] = ev["bmo"]
        matched += 1

    rate = matched / len(recs) if recs else 0
    print(f"[MERGE] matched {matched}/{len(recs)} records "
          f"({rate:.1%}) to a real EODHD surprise")

    with ENRICHED.open("w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")
    print(f"[MERGE] rewrote {ENRICHED.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
