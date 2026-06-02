"""Shared PEAD scoring model — pluggable, optional.

This module is the single source of truth for how a PEAD setup is
turned into a feature vector, used by BOTH the trainer
(tools/train_pead.py) and any serving caller. Keeping vectorisation
here guarantees train/serve parity.

The model is OPTIONAL by design. `load_scorer()` always returns a
usable Scorer object; if the model artifact is missing or fails to
load, `Scorer.score()` returns None and the caller proceeds on rules
alone. The workflow must work with the model and without it.

Artifacts (produced by tools/train_pead.py):
    models/pead_model.pkl       - fitted regressor
    models/pead_model_meta.json - feature order, sector list, metrics
"""
from __future__ import annotations

import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL_PKL = ROOT / "models" / "pead_model.pkl"
MODEL_META = ROOT / "models" / "pead_model_meta.json"

# Numeric features, fixed order. Missing values -> NaN (the model is
# NaN-tolerant). Adding a feature here means retraining.
NUMERIC_FEATURES = [
    "beat_pct", "gap_pct", "mktcap_log", "dow",
    "vol_20d", "atr_pct_14", "rsi_14",
    "sma20_dist", "sma50_dist",
    "mom_5d", "mom_20d", "mom_60d",
    "rel_volume", "dist_52w_high", "dist_52w_low",
    "spy_trend", "spy_mom_20d", "vix", "vix_5d_chg",
    "prior_beat_pct", "beat_streak",
    "eodhd_surprise", "eodhd_prior_surprise", "eodhd_surprise_streak",
    "eodhd_surprise_std", "eodhd_bmo",
]


def _num(x) -> float:
    """Coerce to float; NaN for missing/garbage."""
    try:
        v = float(x)
        return v if v == v else float("nan")
    except (TypeError, ValueError):
        return float("nan")


def vectorize(features: dict, sectors: list[str]) -> list[float]:
    """features dict + known sector list -> ordered feature row.

    Numeric block first (NUMERIC_FEATURES order), then a one-hot
    block over `sectors`. An unknown sector yields an all-zero
    one-hot block.
    """
    features = features or {}
    row = [_num(features.get(k)) for k in NUMERIC_FEATURES]
    sec = (features.get("sector") or "unknown")
    row += [1.0 if sec == s else 0.0 for s in sectors]
    return row


def feature_names(sectors: list[str]) -> list[str]:
    return list(NUMERIC_FEATURES) + [f"sector={s}" for s in sectors]


class Scorer:
    """Wraps the fitted model. `.score()` is None when no model."""

    def __init__(self, model=None, sectors: list[str] | None = None,
                 meta: dict | None = None):
        self._model = model
        self._sectors = sectors or []
        self.meta = meta or {}

    @property
    def available(self) -> bool:
        return self._model is not None

    def score(self, features: dict) -> float | None:
        """Setup score, or None when no model.

        classification model -> P(5-day return > 0), in [0, 1].
        regression model     -> predicted 5-day forward return.
        """
        if self._model is None:
            return None
        try:
            row = vectorize(features, self._sectors)
            if self.meta.get("mode") == "classification":
                pred = float(self._model.predict_proba([row])[0][1])
            else:
                pred = float(self._model.predict([row])[0])
            return pred if math.isfinite(pred) else None
        except Exception:
            return None


def load_scorer() -> Scorer:
    """Load the model artifact. Never raises — returns an empty
    Scorer (score -> None) if anything is missing or broken."""
    if not MODEL_PKL.exists() or not MODEL_META.exists():
        return Scorer()
    try:
        meta = json.loads(MODEL_META.read_text(encoding="utf-8"))
        try:
            import joblib
            model = joblib.load(MODEL_PKL)
        except Exception:
            import pickle
            with MODEL_PKL.open("rb") as fh:
                model = pickle.load(fh)
        return Scorer(model, meta.get("sectors", []), meta)
    except Exception:
        return Scorer()
