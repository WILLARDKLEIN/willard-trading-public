"""Alpaca Trading API client — paper by default.

PARALLEL to tradier.py — a second broker integration for evaluation,
NOT a cutover. The live daemons are untouched; nothing imports this
yet. Alpaca is commission-free and supports fractional / notional
orders, which suits a small real-money account ($500-scale) where
Tradier's whole-share rule makes the strategy unrunnable.

Paper base: https://paper-api.alpaca.markets
Live base:  https://api.alpaca.markets
Market data host: https://data.alpaca.markets

Docs: https://docs.alpaca.markets/
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import requests

PAPER_BASE = "https://paper-api.alpaca.markets"
LIVE_BASE = "https://api.alpaca.markets"
DATA_BASE = "https://data.alpaca.markets"


@dataclass
class AlpacaConfig:
    base: str
    key: str
    secret: str

    @classmethod
    def from_env(cls) -> "AlpacaConfig":
        base = os.environ.get("ALPACA_BASE", PAPER_BASE)
        key = os.environ.get("ALPACA_API_KEY", "")
        secret = os.environ.get("ALPACA_API_SECRET", "")
        if not key or not secret:
            raise RuntimeError(
                "ALPACA_API_KEY / ALPACA_API_SECRET missing in secrets/.env")
        return cls(base=base, key=key, secret=secret)

    @property
    def is_paper(self) -> bool:
        return "paper" in self.base


class Alpaca:
    def __init__(self, cfg: AlpacaConfig | None = None):
        self.cfg = cfg or AlpacaConfig.from_env()
        self.session = requests.Session()
        self.session.headers.update({
            "APCA-API-KEY-ID": self.cfg.key,
            "APCA-API-SECRET-KEY": self.cfg.secret,
            "Accept": "application/json",
        })

    def _get(self, path: str, params: dict | None = None,
             base: str | None = None) -> dict | list:
        r = self.session.get(f"{base or self.cfg.base}{path}",
                              params=params, timeout=15)
        r.raise_for_status()
        return r.json()

    def _post(self, path: str, payload: dict) -> dict:
        r = self.session.post(f"{self.cfg.base}{path}", json=payload,
                              timeout=15)
        r.raise_for_status()
        return r.json()

    def _delete(self, path: str) -> dict:
        r = self.session.delete(f"{self.cfg.base}{path}", timeout=15)
        r.raise_for_status()
        return r.json() if r.text.strip() else {}

    # --- read -----------------------------------------------------------

    def account(self) -> dict:
        """Account: cash, equity, buying_power, fractional_trading, …"""
        return self._get("/v2/account")  # type: ignore[return-value]

    def positions(self) -> list[dict]:
        return self._get("/v2/positions")  # type: ignore[return-value]

    def orders(self, status: str = "open") -> list[dict]:
        return self._get("/v2/orders",  # type: ignore[return-value]
                          params={"status": status, "limit": 100})

    def quote(self, symbol: str) -> float | None:
        """Latest trade price via the Alpaca data API. None on failure."""
        try:
            data = self._get(f"/v2/stocks/{symbol}/trades/latest",
                             base=DATA_BASE)
            return float(data["trade"]["p"])  # type: ignore[index]
        except Exception:
            return None

    def most_actives(self, top: int = 20) -> list[dict]:
        """Whole-market most-active equities by volume (data API screener)."""
        try:
            d = self._get("/v1beta1/screener/stocks/most-actives",
                          params={"top": top}, base=DATA_BASE)
            return d.get("most_actives", []) if isinstance(d, dict) else []
        except Exception:
            return []

    def movers(self, top: int = 20) -> dict:
        """Whole-market top gainers + losers by % change (data API screener)."""
        try:
            d = self._get("/v1beta1/screener/stocks/movers",
                          params={"top": top}, base=DATA_BASE)
            return d if isinstance(d, dict) else {"gainers": [], "losers": []}
        except Exception:
            return {"gainers": [], "losers": []}

    def bars(self, symbol: str, *, timeframe: str = "1Day",
             limit: int = 15, start: str | None = None) -> list[dict]:
        """Recent OHLCV bars via the data API. Empty list on failure.

        Each bar: {t, o, h, l, c, v, ...}. Used for ATR-based stop sizing.

        An explicit `start` is required — without it the endpoint returns only
        the latest single bar. Default to a window wide enough to cover `limit`
        daily bars (calendar days ~= 2x trading days, plus slack for holidays).
        """
        if start is None:
            from datetime import datetime, timedelta, timezone
            lookback = max(limit * 2 + 10, 20)
            start = (datetime.now(timezone.utc)
                     - timedelta(days=lookback)).strftime("%Y-%m-%d")
        try:
            d = self._get(f"/v2/stocks/{symbol}/bars",
                          params={"timeframe": timeframe, "limit": limit,
                                  "start": start},
                          base=DATA_BASE)
            return d.get("bars", []) if isinstance(d, dict) else []
        except Exception:
            return []

    def asset(self, symbol: str) -> dict:
        """Asset metadata: tradable, fractionable, status, ..."""
        try:
            return self._get(f"/v2/assets/{symbol}")  # type: ignore[return-value]
        except Exception:
            return {}

    # --- write ----------------------------------------------------------

    def place_order(self, symbol: str, side: str, *,
                    qty: float | None = None,
                    notional: float | None = None,
                    order_type: str = "market",
                    limit_price: float | None = None,
                    time_in_force: str = "day") -> dict:
        """Place an equity order.

        Pass exactly one of `qty` (share count, may be fractional) or
        `notional` (dollar amount). Notional / fractional orders are
        market + day only on Alpaca — no brackets, no limit.
        """
        if (qty is None) == (notional is None):
            raise ValueError("specify exactly one of qty / notional")
        payload: dict = {"symbol": symbol, "side": side,
                         "type": order_type, "time_in_force": time_in_force}
        if qty is not None:
            payload["qty"] = str(qty)
        if notional is not None:
            payload["notional"] = str(notional)
        if limit_price is not None:
            payload["limit_price"] = f"{limit_price:.2f}"
        return self._post("/v2/orders", payload)

    def cancel_order(self, order_id: str) -> dict:
        return self._delete(f"/v2/orders/{order_id}")

    def close_position(self, symbol: str) -> dict:
        """Liquidate a position (sells the full quantity, fractional OK)."""
        return self._delete(f"/v2/positions/{symbol}")
