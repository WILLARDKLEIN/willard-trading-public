"""Train the PEAD setup model — classification + walk-forward CV.

Corpus: logs/decision_features_enriched.jsonl plus the live
logs/decision_features.jsonl. Each record is a past PEAD setup with
`features` and a realized `outcome` (forward returns).

Target: a binary win label, ret_5d > 0. Forward-return *magnitude* is
mostly noise; the usable question is "does this setup go up?". The
model outputs P(win) and is used to RANK / GATE candidates.

Model: sklearn HistGradientBoostingClassifier (gradient-boosted
trees, NaN-tolerant). Tabular ML, not an LLM.

Evaluation: WALK-FORWARD cross-validation — 5 expanding-window folds,
each trains on the past and tests on the next unseen time slice. The
money question per fold: mean forward return of the model's top-N
picks vs the current fire rule (beat>=3% AND gap>=2%), matched count.
Reporting mean +/- std across folds shows whether the edge is real
or a single-split fluke.

The shipped model is trained on the FULL corpus; CV is eval only.

Artifacts:
    models/pead_model.pkl
    models/pead_model_meta.json

Run (anywhere - CPU, seconds):
    python tools/train_pead.py [corpus.jsonl]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
from pead_model import NUMERIC_FEATURES, feature_names, vectorize  # noqa: E402

ENRICHED = ROOT / "logs" / "decision_features_enriched.jsonl"
BACKFILL = ROOT / "logs" / "decision_features_backfill.jsonl"
LIVE = ROOT / "logs" / "decision_features.jsonl"
MODEL_DIR = ROOT / "models"

RULE_MIN_BEAT = 0.03
RULE_MIN_GAP = 0.02
TARGET = "ret_5d"
N_FOLDS = 5


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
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


def collect(explicit: str | None) -> list[dict]:
    if explicit:
        raw = load_jsonl(Path(explicit))
        src = explicit
    else:
        primary = ENRICHED if ENRICHED.exists() else BACKFILL
        raw = load_jsonl(primary) + load_jsonl(LIVE)
        src = primary.name
    print(f"[TRAIN] corpus: {src}")
    recs = []
    for r in raw:
        if r.get("strategy") != "pead":
            continue
        if (r.get("outcome") or {}).get(TARGET) is None:
            continue
        if not r.get("date"):
            continue
        recs.append(r)
    recs.sort(key=lambda r: r["date"])
    return recs


def build_classifier():
    try:
        from sklearn.experimental import enable_hist_gradient_boosting  # noqa
    except ImportError:
        pass
    from sklearn.ensemble import HistGradientBoostingClassifier
    try:
        return HistGradientBoostingClassifier(
            max_iter=300, learning_rate=0.06, l2_regularization=0.1,
            random_state=0, early_stopping=False)
    except TypeError:
        return HistGradientBoostingClassifier(random_state=0)


def auc(y_true: list[int], score: list[float]) -> float:
    try:
        from sklearn.metrics import roc_auc_score
        return float(roc_auc_score(y_true, score))
    except Exception:
        return float("nan")


def expectancy(returns: list[float]) -> tuple[float, float, int]:
    if not returns:
        return 0.0, 0.0, 0
    n = len(returns)
    return sum(returns) / n, sum(1 for x in returns if x > 0) / n, n


def fit_predict(train: list[dict], test: list[dict]):
    """Train a classifier on `train`, return P(win) for `test`."""
    sectors = sorted({(r.get("features") or {}).get("sector") or "unknown"
                       for r in train})
    Xtr = [vectorize(r["features"], sectors) for r in train]
    ytr = [1 if r["outcome"][TARGET] > 0 else 0 for r in train]
    clf = build_classifier()
    clf.fit(Xtr, ytr)
    Xte = [vectorize(r["features"], sectors) for r in test]
    proba = [float(p[1]) for p in clf.predict_proba(Xte)]
    return clf, sectors, proba


def money(test: list[dict], proba: list[float]) -> dict:
    """Rule vs model expectancy on a test slice, matched count."""
    yret = [r["outcome"][TARGET] for r in test]
    rule_idx = [i for i, r in enumerate(test)
                if (r["features"].get("beat_pct") or -9) >= RULE_MIN_BEAT
                and (r["features"].get("gap_pct") or -9) >= RULE_MIN_GAP]
    rule_mean, rule_hit, rule_n = expectancy([yret[i] for i in rule_idx])
    order = sorted(range(len(test)), key=lambda i: proba[i], reverse=True)
    topn = order[:max(rule_n, 1)]
    m_mean, m_hit, m_n = expectancy([yret[i] for i in topn])
    return {"rule_mean": rule_mean, "rule_hit": rule_hit, "rule_n": rule_n,
            "model_mean": m_mean, "model_hit": m_hit, "model_n": m_n,
            "edge": m_mean - rule_mean}


def walk_forward_cv(recs: list[dict]) -> list[dict]:
    """5 expanding-window folds: train on past, test on next slice."""
    n = len(recs)
    cs = n // (N_FOLDS + 1)
    folds = []
    print(f"\n=== WALK-FORWARD CV ({N_FOLDS} expanding folds) ===")
    print(f"{'fold':>4} {'train':>7} {'test':>6} {'AUC':>6} "
          f"{'rule':>9} {'model':>9} {'edge':>9} {'rule_n':>7}")
    for k in range(N_FOLDS):
        train = recs[:(k + 1) * cs]
        test = recs[(k + 1) * cs:(k + 2) * cs]
        if len(test) < 50:
            continue
        _, _, proba = fit_predict(train, test)
        ywin = [1 if r["outcome"][TARGET] > 0 else 0 for r in test]
        a = auc(ywin, proba)
        m = money(test, proba)
        m["auc"] = a
        m["train_n"] = len(train)
        m["test_n"] = len(test)
        m["fold"] = k + 1
        folds.append(m)
        print(f"{k + 1:>4} {len(train):>7} {len(test):>6} {a:>6.3f} "
              f"{m['rule_mean']:>+9.4f} {m['model_mean']:>+9.4f} "
              f"{m['edge']:>+9.4f} {m['rule_n']:>7}")
    return folds


def main() -> int:
    global TARGET
    tgt = next((a.split("=", 1)[1] for a in sys.argv[1:]
                if a.startswith("--target=")), None)
    if tgt:
        TARGET = tgt
    explicit = next((a for a in sys.argv[1:]
                     if not a.startswith("-")), None)
    recs = collect(explicit)

    min_vix = next((float(a.split("=", 1)[1]) for a in sys.argv[1:]
                    if a.startswith("--min-vix=")), None)
    if min_vix is not None:
        before = len(recs)
        recs = [r for r in recs
                if ((r.get("features") or {}).get("vix") or -1) >= min_vix]
        print(f"[TRAIN] VIX>={min_vix:g} filter: {before} -> {len(recs)}")

    if len(recs) < 3000:
        print(f"[TRAIN] FATAL: only {len(recs)} usable records, need 3000+")
        return 1

    win_rate = sum(1 for r in recs if r["outcome"][TARGET] > 0) / len(recs)
    sec_full = sorted({(r.get("features") or {}).get("sector") or "unknown"
                       for r in recs})
    print(f"[TRAIN] {len(recs)} records  "
          f"{recs[0]['date']}..{recs[-1]['date']}  "
          f"base win-rate {win_rate:.1%}")
    print(f"[TRAIN] {len(NUMERIC_FEATURES)} numeric + "
          f"{len(sec_full)} sector features")

    folds = walk_forward_cv(recs)
    if not folds:
        print("[TRAIN] FATAL: no usable folds")
        return 1

    edges = [f["edge"] for f in folds]
    aucs = [f["auc"] for f in folds if f["auc"] == f["auc"]]
    mean_e = sum(edges) / len(edges)
    var_e = (sum((e - mean_e) ** 2 for e in edges) / len(edges)) \
        if len(edges) > 1 else 0.0
    std_e = var_e ** 0.5
    mean_auc = sum(aucs) / len(aucs) if aucs else float("nan")
    pos_folds = sum(1 for e in edges if e > 0)

    print(f"\n  mean edge {mean_e:>+.4f}/trade  std {std_e:.4f}  "
          f"({pos_folds}/{len(edges)} folds positive)")
    print(f"  mean AUC  {mean_auc:.3f}  (0.50 = no skill)")
    if mean_e > std_e and pos_folds >= len(edges) - 1:
        verdict = "edge is CONSISTENT - model beats the rule"
    elif mean_e > 0:
        verdict = "edge POSITIVE but noisy - weak signal, watch it"
    else:
        verdict = "NO edge - model does not beat the rule"
    print(f"  verdict: {verdict}")

    # ship a model trained on the full corpus
    clf = build_classifier()
    Xall = [vectorize(r["features"], sec_full) for r in recs]
    yall = [1 if r["outcome"][TARGET] > 0 else 0 for r in recs]
    clf.fit(Xall, yall)

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    pkl = MODEL_DIR / "pead_model.pkl"
    try:
        import joblib
        joblib.dump(clf, pkl)
    except Exception:
        import pickle
        with pkl.open("wb") as fh:
            pickle.dump(clf, fh)

    meta = {
        "trained_ts": time.time(),
        "trained_date": time.strftime("%Y-%m-%d"),
        "mode": "classification",
        "target": f"{TARGET}>0",
        "numeric_features": NUMERIC_FEATURES,
        "sectors": sec_full,
        "feature_names": feature_names(sec_full),
        "n_total": len(recs),
        "dates": [recs[0]["date"], recs[-1]["date"]],
        "base_win_rate": round(win_rate, 4),
        "cv": {
            "n_folds": len(folds),
            "mean_edge": round(mean_e, 5),
            "std_edge": round(std_e, 5),
            "mean_auc": round(mean_auc, 4),
            "folds_positive": pos_folds,
            "verdict": verdict,
            "per_fold": [{"fold": f["fold"], "auc": round(f["auc"], 4),
                          "edge": round(f["edge"], 5),
                          "rule_mean": round(f["rule_mean"], 5),
                          "model_mean": round(f["model_mean"], 5)}
                         for f in folds],
        },
    }
    (MODEL_DIR / "pead_model_meta.json").write_text(
        json.dumps(meta, indent=2), encoding="utf-8")
    print(f"\n[TRAIN] saved {pkl.name} + meta "
          f"({len(sec_full)} sectors, full-corpus model)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
