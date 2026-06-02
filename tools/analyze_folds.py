"""Characterise where the PEAD model works.

Runs the same walk-forward CV as train_pead, pools every out-of-sample
prediction into one set, then slices it by calendar year, VIX regime,
market trend, market cap and sector. Shows where the model's ranking
actually discriminates winners from losers — and where it doesn't.

Per slice the key metric is the TERTILE SPREAD: mean forward return
of the records the model ranks in its top third minus its bottom
third. Positive spread = the model is sorting good setups from bad in
that slice.

    python tools/analyze_folds.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "daemon"))
from train_pead import N_FOLDS, TARGET, collect, fit_predict  # noqa: E402


def auc(items) -> float:
    try:
        from sklearn.metrics import roc_auc_score
        y = [1 if r["outcome"][TARGET] > 0 else 0 for r, _ in items]
        if len(set(y)) < 2:
            return float("nan")
        return float(roc_auc_score(y, [p for _, p in items]))
    except Exception:
        return float("nan")


def stats(items) -> dict:
    """n, AUC, top/bottom tertile mean return, spread."""
    n = len(items)
    if n < 30:
        return {"n": n, "auc": float("nan"), "top": 0.0,
                "bot": 0.0, "spread": 0.0}
    ordered = sorted(items, key=lambda x: x[1], reverse=True)
    t = n // 3
    top = [r["outcome"][TARGET] for r, _ in ordered[:t]]
    bot = [r["outcome"][TARGET] for r, _ in ordered[-t:]]
    tm, bm = sum(top) / t, sum(bot) / t
    return {"n": n, "auc": auc(items), "top": tm, "bot": bm,
            "spread": tm - bm}


def row(label, s):
    print(f"  {label:<22} n={s['n']:>6}  AUC={s['auc']:.3f}  "
          f"top={s['top']:>+.4f}  bot={s['bot']:>+.4f}  "
          f"spread={s['spread']:>+.4f}")


def feat(r, k):
    return (r.get("features") or {}).get(k)


def tercile_edges(vals):
    v = sorted(x for x in vals if x is not None)
    if len(v) < 3:
        return None
    return v[len(v) // 3], v[2 * len(v) // 3]


def main() -> int:
    recs = collect(None)
    n = len(recs)
    cs = n // (N_FOLDS + 1)
    pooled: list[tuple[dict, float]] = []

    print(f"=== WALK-FORWARD FOLDS (target {TARGET}) ===")
    for k in range(N_FOLDS):
        train = recs[:(k + 1) * cs]
        test = recs[(k + 1) * cs:(k + 2) * cs]
        if len(test) < 50:
            continue
        _, _, proba = fit_predict(train, test)
        vix = [feat(r, "vix") for r in test if feat(r, "vix") is not None]
        mv = sum(vix) / len(vix) if vix else float("nan")
        items = list(zip(test, proba))
        s = stats(items)
        print(f"fold {k+1}  {test[0]['date']}..{test[-1]['date']}  "
              f"meanVIX={mv:.1f}  spread={s['spread']:+.4f}  "
              f"AUC={s['auc']:.3f}")
        pooled += items

    print(f"\npooled out-of-sample: {len(pooled)} records\n")

    print("=== BY CALENDAR YEAR ===")
    for yr in sorted({r["date"][:4] for r, _ in pooled}):
        row(yr, stats([(r, p) for r, p in pooled
                        if r["date"][:4] == yr]))

    print("\n=== BY VIX REGIME ===")
    edges = tercile_edges([feat(r, "vix") for r, _ in pooled])
    if edges:
        lo, hi = edges
        buckets = {f"calm (VIX<{lo:.0f})": lambda v: v is not None and v < lo,
                   f"mid ({lo:.0f}-{hi:.0f})":
                       lambda v: v is not None and lo <= v < hi,
                   f"stressed (VIX>={hi:.0f})":
                       lambda v: v is not None and v >= hi}
        for lab, fn in buckets.items():
            row(lab, stats([(r, p) for r, p in pooled
                            if fn(feat(r, "vix"))]))

    print("\n=== BY MARKET TREND (spy_trend) ===")
    row("uptrend (spy>0)", stats([(r, p) for r, p in pooled
                                  if (feat(r, "spy_trend") or 0) > 0]))
    row("downtrend (spy<=0)", stats([(r, p) for r, p in pooled
                                     if (feat(r, "spy_trend") or 0) <= 0]))

    print("\n=== BY MARKET CAP (mktcap_log) ===")
    edges = tercile_edges([feat(r, "mktcap_log") for r, _ in pooled])
    if edges:
        lo, hi = edges
        row("small cap", stats([(r, p) for r, p in pooled
                                if (feat(r, "mktcap_log") or 99) < lo]))
        row("mid cap", stats([(r, p) for r, p in pooled
                              if lo <= (feat(r, "mktcap_log") or 99) < hi]))
        row("large cap", stats([(r, p) for r, p in pooled
                                if (feat(r, "mktcap_log") or -1) >= hi]))

    print("\n=== BY SECTOR (spread-sorted, n>=400) ===")
    secs = {}
    for r, p in pooled:
        secs.setdefault(feat(r, "sector") or "unknown", []).append((r, p))
    ranked = sorted(((s, stats(v)) for s, v in secs.items()),
                    key=lambda x: x[1]["spread"], reverse=True)
    for s, st in ranked:
        if st["n"] >= 400:
            row(s, st)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
