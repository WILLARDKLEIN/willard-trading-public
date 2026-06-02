"""Enrich the PEAD backfill corpus — v2, free feature set.

Crawls price history (with volume) + company info per ticker, CACHES
the raw data to data/price_cache/, and computes a rich feature set
for every PEAD record. Once the cache is built, re-running is offline
and fast — feature iteration needs no re-crawl.

All features are free (price history + .info + the corpus itself):
  sector, dow, mktcap_log
  vol_20d, atr_pct_14, rsi_14
  sma20_dist, sma50_dist
  mom_5d, mom_20d, mom_60d
  rel_volume, dist_52w_high, dist_52w_low
  spy_trend, spy_mom_20d, vix, vix_5d_chg
  prior_beat_pct, beat_streak   (from the corpus event sequence)

Resume-safe: writes logs/decision_features_enriched.jsonl, skips
tickers already present there.

Run on the Spark (yfinance unobstructed):
    .venv/bin/python tools/enrich_backfill.py [--slow] [limit]
"""
import bisect
import datetime as dt
import json
import math
import sys
import time
from pathlib import Path

import yfinance as yf

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "logs" / "decision_features_backfill.jsonl"
OUT = ROOT / "logs" / "decision_features_enriched.jsonl"
CACHE = ROOT / "data" / "price_cache"

MIN_BEAT = 0.03   # "beat" threshold for the streak


def _f(x):
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


# ---- raw data: cache-backed fetch ------------------------------------

def _cache_path(ticker: str) -> Path:
    safe = ticker.replace("^", "_").replace("/", "_")
    return CACHE / f"{safe}.json"


def fetch_raw(ticker: str, want_info: bool) -> dict:
    """Pull history (+ optional info) from yfinance. {} on failure."""
    out: dict = {"bars": [], "sector": "unknown", "mktcap": None}
    try:
        tk = yf.Ticker(ticker)
        h = tk.history(period="max", interval="1d")
        if h is not None and not h.empty:
            bars = []
            for idx, row in h.iterrows():
                d = idx.strftime("%Y-%m-%d")
                c = _f(row["Close"])
                if c:
                    bars.append([d, _f(row["Open"]), _f(row["High"]),
                                 _f(row["Low"]), c, _f(row["Volume"])])
            bars.sort()
            out["bars"] = bars
        if want_info:
            try:
                info = tk.info
                out["sector"] = (info.get("sector") or "unknown").strip() \
                    or "unknown"
                out["mktcap"] = _f(info.get("marketCap"))
            except Exception:
                pass
    except Exception:
        return {}
    return out


def get_raw(ticker: str, want_info: bool = True) -> dict:
    """Cached raw data for a ticker; fetches + caches on miss."""
    cp = _cache_path(ticker)
    if cp.exists():
        try:
            return json.loads(cp.read_text(encoding="utf-8"))
        except Exception:
            pass
    raw = fetch_raw(ticker, want_info)
    if raw.get("bars"):
        CACHE.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps(raw), encoding="utf-8")
    return raw


# ---- indicators ------------------------------------------------------

def sma(vals, i, n):
    if i + 1 < n:
        return None
    w = vals[i + 1 - n:i + 1]
    return sum(w) / n if all(v is not None for v in w) else None


def rsi14(closes, i, n=14):
    if i < n:
        return None
    g = l = 0.0
    for j in range(i - n + 1, i + 1):
        if closes[j] is None or closes[j - 1] is None:
            return None
        d = closes[j] - closes[j - 1]
        if d >= 0:
            g += d
        else:
            l += -d
    ag, al = g / n, l / n
    if al == 0:
        return 100.0
    return round(100 - 100 / (1 + ag / al), 2)


def ret(vals, i, n):
    if i - n < 0 or vals[i] is None or vals[i - n] in (None, 0):
        return None
    return round(vals[i] / vals[i - n] - 1, 4)


# ---- regime ----------------------------------------------------------

def build_regime():
    """SPY + VIX series + SPY SMA50, all cached."""
    spy = get_raw("SPY", want_info=False)
    vix = get_raw("^VIX", want_info=False)
    spy_d = [b[0] for b in spy.get("bars", [])]
    spy_c = [b[4] for b in spy.get("bars", [])]
    vix_d = [b[0] for b in vix.get("bars", [])]
    vix_c = [b[4] for b in vix.get("bars", [])]
    spy_sma = [sma(spy_c, j, 50) for j in range(len(spy_c))]
    return {"spy_d": spy_d, "spy_c": spy_c, "spy_sma": spy_sma,
            "vix_d": vix_d, "vix_c": vix_c}


def regime_at(reg, anchor: str) -> dict:
    out = {"spy_trend": None, "spy_mom_20d": None,
           "vix": None, "vix_5d_chg": None}
    si = bisect.bisect_right(reg["spy_d"], anchor) - 1
    if si >= 0:
        sc, ss = reg["spy_c"][si], reg["spy_sma"][si]
        if sc and ss:
            out["spy_trend"] = round(sc / ss - 1, 4)
        if si >= 20 and reg["spy_c"][si - 20]:
            out["spy_mom_20d"] = round(sc / reg["spy_c"][si - 20] - 1, 4)
    vi = bisect.bisect_right(reg["vix_d"], anchor) - 1
    if vi >= 0:
        out["vix"] = round(reg["vix_c"][vi], 2)
        if vi >= 5 and reg["vix_c"][vi - 5] is not None:
            out["vix_5d_chg"] = round(reg["vix_c"][vi] - reg["vix_c"][vi - 5], 2)
    return out


# ---- per-ticker enrichment ------------------------------------------

NEW_KEYS = ["sector", "dow", "mktcap_log", "vol_20d", "atr_pct_14",
            "rsi_14", "sma20_dist", "sma50_dist", "mom_5d", "mom_20d",
            "mom_60d", "rel_volume", "dist_52w_high", "dist_52w_low",
            "spy_trend", "spy_mom_20d", "vix", "vix_5d_chg",
            "prior_beat_pct", "beat_streak"]


def enrich_ticker(ticker, recs, reg):
    raw = get_raw(ticker)
    bars = raw.get("bars", [])
    dates = [b[0] for b in bars]
    closes = [b[4] for b in bars]
    highs = [b[2] for b in bars]
    lows = [b[3] for b in bars]
    vols = [b[5] for b in bars]
    sector = raw.get("sector", "unknown")
    mktcap = raw.get("mktcap")
    mktcap_log = (round(math.log10(mktcap), 3)
                  if mktcap and mktcap > 0 else None)

    for rec in recs:
        feats = rec.setdefault("features", {})
        for k in NEW_KEYS:
            feats.setdefault(k, None)
        feats["sector"] = sector
        feats["mktcap_log"] = mktcap_log
        anchor = (rec.get("outcome") or {}).get("anchor_date") or rec.get("date")
        if not anchor:
            continue
        try:
            feats["dow"] = dt.date.fromisoformat(anchor).weekday()
        except Exception:
            pass
        feats.update(regime_at(reg, anchor))

        if not bars:
            continue
        i = bisect.bisect_right(dates, anchor) - 1
        if i < 0:
            continue
        ac = closes[i]

        if i >= 20:
            rs = [closes[j] / closes[j - 1] - 1
                  for j in range(i - 19, i + 1)
                  if closes[j] and closes[j - 1]]
            if len(rs) >= 2:
                m = sum(rs) / len(rs)
                var = sum((r - m) ** 2 for r in rs) / (len(rs) - 1)
                feats["vol_20d"] = round(var ** 0.5, 5)
            pv = [v for v in vols[i - 20:i] if v]
            if pv and vols[i]:
                feats["rel_volume"] = round(vols[i] / (sum(pv) / len(pv)), 3)

        if i >= 14:
            trs = []
            for j in range(i - 13, i + 1):
                pc = closes[j - 1]
                if highs[j] is None or lows[j] is None or pc is None:
                    continue
                trs.append(max(highs[j] - lows[j], abs(highs[j] - pc),
                               abs(lows[j] - pc)))
            if trs and ac:
                feats["atr_pct_14"] = round(sum(trs) / len(trs) / ac, 5)
        feats["rsi_14"] = rsi14(closes, i)

        s20, s50 = sma(closes, i, 20), sma(closes, i, 50)
        if s20:
            feats["sma20_dist"] = round(ac / s20 - 1, 4)
        if s50:
            feats["sma50_dist"] = round(ac / s50 - 1, 4)

        feats["mom_5d"] = ret(closes, i, 5)
        feats["mom_20d"] = ret(closes, i, 20)
        feats["mom_60d"] = ret(closes, i, 60)

        win = [c for c in closes[max(0, i - 251):i + 1] if c]
        if win and ac:
            feats["dist_52w_high"] = round(ac / max(win) - 1, 4)
            feats["dist_52w_low"] = round(ac / min(win) - 1, 4)

    # earnings momentum — walk the ticker's event sequence by date
    seq = sorted(recs, key=lambda r: r.get("date") or "")
    streak = 0
    prev_beat = None
    for rec in seq:
        feats = rec["features"]
        feats["prior_beat_pct"] = prev_beat
        feats["beat_streak"] = streak
        b = (rec.get("features") or {}).get("beat_pct")
        if b is not None:
            streak = streak + 1 if b > 0 else 0
            prev_beat = round(b, 4)


def load_records() -> dict:
    groups: dict = {}
    for line in SRC.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        groups.setdefault(rec.get("ticker"), []).append(rec)
    return groups


def main() -> int:
    slow = "--slow" in sys.argv
    delay = 2.5 if slow else 0.4
    limit = next((int(a) for a in sys.argv[1:] if a.isdigit()), None)

    print("[ENRICH] building market regime (SPY, ^VIX)...", flush=True)
    reg = build_regime()
    if not reg["spy_d"] or not reg["vix_d"]:
        print("[ENRICH] FATAL: regime data empty", flush=True)
        return 1
    print(f"[ENRICH] SPY {len(reg['spy_d'])} bars, "
          f"VIX {len(reg['vix_d'])} bars", flush=True)

    groups = load_records()
    tickers = list(groups)
    if limit:
        tickers = tickers[:limit]

    done: set = set()
    if OUT.exists():
        for line in OUT.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line).get("ticker"))
            except Exception:
                pass
    todo = [t for t in tickers if t not in done]
    print(f"[ENRICH] {len(todo)} tickers to do "
          f"({len(done)} already enriched), delay {delay}s", flush=True)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with OUT.open("a", encoding="utf-8") as f:
        for n, tk in enumerate(todo):
            cached = _cache_path(tk).exists()
            try:
                enrich_ticker(tk, groups[tk], reg)
            except Exception as e:
                print(f"  {tk}: {e}", flush=True)
            for rec in groups[tk]:
                f.write(json.dumps(rec) + "\n")
                written += 1
            if n % 100 == 0 and n:
                print(f"  {n}/{len(todo)}  records={written}", flush=True)
            if not cached:          # only sleep when we actually fetched
                time.sleep(delay)
    print(f"[ENRICH DONE] {written} records -> {OUT.name}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
