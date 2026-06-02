"""Womack analyst-revision drift strategy.

Source: Womack (1996), Loh & Stulz NBER 14971.

Edge: stocks upgraded by analysts drift up ~2.4% over the following month,
with effect concentrated in first 1-2 weeks. We trade the first 5 days.

Signal (Finnhub free tier — recommendations only; /stock/price-target is paid):
  A. Recommendation upgrade — bullish-total (buy + strongBuy) increased by
     >= min_upgrades_delta in latest month vs prior month.

Filters before fire:
  - price > 20D SMA (uptrend regime)
  - ATR(14) available + bracket sizing reasonable
  - Not already holding in Tradier sandbox
  - Governor approves (caps, cool-off, etc.)

State cache: `logs/womack_state.json` — prior recommendation counts per
ticker. First scan = silent (seed only).

Bracket sizing per research:
  - notional = target_position_pct * equity (default 10%)
  - stop = entry - STOP_ATR_MULT * ATR
  - take = entry + TAKE_ATR_MULT * ATR
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from indicators import atr, last_close, sma
from news import NewsClient
from tradier import Tradier


@dataclass
class WomackParams:
    min_pt_raise_pct: float = 0.10
    min_upgrades_delta: int = 1
    require_above_20d_sma: bool = True
    stop_atr_mult: float = 1.5
    take_atr_mult: float = 2.0
    hold_days_max: int = 5
    target_position_pct: float = 0.10  # of account equity per trade
    min_price: float = 5.0              # avoid penny stocks
    max_price: float = 2000.0           # avoid Berkshire-class
    score_threshold: float = 1.0
    cold_start_silent: bool = True

    @classmethod
    def from_yaml(cls, raw: dict) -> "WomackParams":
        return cls(**{k: v for k, v in raw.items() if k in cls.__annotations__})


@dataclass
class TickerState:
    """Last-seen Finnhub snapshot for a ticker."""
    rec_buy: int = 0
    rec_strong_buy: int = 0
    rec_hold: int = 0
    rec_sell: int = 0
    rec_strong_sell: int = 0
    rec_period: str = ""
    pt_mean: float = 0.0
    pt_high: float = 0.0
    pt_updated: str = ""
    last_scanned_ts: float = 0.0

    def bullish_total(self) -> int:
        return self.rec_buy + self.rec_strong_buy

    def to_dict(self) -> dict:
        return self.__dict__.copy()

    @classmethod
    def from_dict(cls, d: dict) -> "TickerState":
        return cls(**{k: v for k, v in d.items() if k in cls.__annotations__})


class WomackState:
    """JSON-backed cache of last snapshots per ticker."""

    def __init__(self, path: Path):
        self.path = path
        self.tickers: dict[str, TickerState] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text())
            for t, d in raw.items():
                self.tickers[t] = TickerState.from_dict(d)
        except Exception as e:
            print(f"[WOMACK] state load err: {e}")

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        out = {t: s.to_dict() for t, s in self.tickers.items()}
        self.path.write_text(json.dumps(out, indent=2))

    def get(self, ticker: str) -> TickerState | None:
        return self.tickers.get(ticker)

    def put(self, ticker: str, st: TickerState) -> None:
        self.tickers[ticker] = st


@dataclass
class Signal:
    ticker: str
    price: float
    sma_20: float
    atr_14: float
    score: float
    reasons: list[str] = field(default_factory=list)
    rec_delta: int = 0
    pt_delta_pct: float = 0.0


def _snapshot_from_finnhub(news_client: NewsClient, ticker: str) -> TickerState | None:
    """Pull current Finnhub recommendation snapshot.

    Price-target endpoint is paid on Finnhub free tier (403). Recommendations
    are free and updated monthly.
    """
    try:
        recs = news_client.recommendations(ticker)
    except Exception as e:
        print(f"[WOMACK] {ticker} snapshot err: {e}")
        return None

    if not recs:
        return None

    latest = recs[0]
    st = TickerState(
        rec_buy=int(latest.get("buy", 0)),
        rec_strong_buy=int(latest.get("strongBuy", 0)),
        rec_hold=int(latest.get("hold", 0)),
        rec_sell=int(latest.get("sell", 0)),
        rec_strong_sell=int(latest.get("strongSell", 0)),
        rec_period=str(latest.get("period", "")),
        last_scanned_ts=time.time(),
    )
    return st


def _detect_signal(ticker: str, prior: TickerState, current: TickerState,
                    params: WomackParams) -> tuple[float, list[str], int]:
    """Return (score, reasons, rec_delta).

    Fire when bullish (buy + strongBuy) recommendations rise by at least
    min_upgrades_delta versus the last-seen snapshot. We do NOT gate on the
    Finnhub `period` string changing: that string only flips monthly, so
    gating on it suppressed every intra-month upgrade and limited firing to
    a single fragile cycle at each month boundary. Dedup is already handled
    by the caller overwriting state with `current` each cycle, so an
    unchanged count yields rec_delta 0 and does not re-fire.
    """
    score = 0.0
    reasons: list[str] = []

    rec_delta = current.bullish_total() - prior.bullish_total()
    if rec_delta >= params.min_upgrades_delta:
        score += 1.0 * rec_delta
        period_note = (f", period {prior.rec_period}->{current.rec_period}"
                       if current.rec_period != prior.rec_period else "")
        reasons.append(f"{rec_delta} new bullish rec(s) "
                        f"({prior.bullish_total()} -> "
                        f"{current.bullish_total()}){period_note}")

    return score, reasons, rec_delta


def evaluate(ticker: str, news_client: NewsClient, tradier_client: Tradier,
              state: WomackState, params: WomackParams,
              held_tickers: set[str]) -> Signal | None:
    """Look at a single ticker. Returns Signal if it should fire, else None."""
    if ticker in held_tickers:
        return None

    current = _snapshot_from_finnhub(news_client, ticker)
    if current is None:
        return None

    prior = state.get(ticker)
    state.put(ticker, current)

    if prior is None:
        return None  # seed-only on first sight

    score, reasons, rec_delta = _detect_signal(
        ticker, prior, current, params)
    if score < params.score_threshold:
        return None

    price = last_close(tradier_client, ticker)
    if price is None or price < params.min_price or price > params.max_price:
        return None

    sma_20 = sma(tradier_client, ticker, period=20)
    if sma_20 is None:
        return None
    if params.require_above_20d_sma and price < sma_20:
        reasons.append(f"FAIL: price {price:.2f} < 20D SMA {sma_20:.2f}")
        return None

    atr_14 = atr(tradier_client, ticker, period=14)
    if atr_14 is None or atr_14 <= 0:
        return None

    return Signal(ticker=ticker, price=price, sma_20=sma_20, atr_14=atr_14,
                    score=score, reasons=reasons, rec_delta=rec_delta,
                    pt_delta_pct=0.0)


def size_position(equity: float, price: float, atr_14: float,
                   params: WomackParams) -> int:
    """Notional ~= target_position_pct of equity. Round to whole shares."""
    notional = equity * params.target_position_pct
    return max(1, int(notional // price))


def compute_bracket(price: float, atr_14: float,
                     params: WomackParams) -> tuple[float, float, float]:
    """Return (entry_limit, stop, take). Entry slightly above current to fill."""
    entry = round(price * 1.002, 2)
    stop = round(entry - params.stop_atr_mult * atr_14, 2)
    take = round(entry + params.take_atr_mult * atr_14, 2)
    return entry, stop, take
