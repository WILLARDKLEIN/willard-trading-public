"""Tradier API client — sandbox by default.

Sandbox base: https://sandbox.tradier.com/v1/
Prod base:    https://api.tradier.com/v1/

Phase 2 starts in sandbox. Flip TRADIER_BASE to prod only after validation.

Docs: https://docs.tradier.com/reference/
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import requests

SANDBOX_BASE = "https://sandbox.tradier.com/v1"
PROD_BASE = "https://api.tradier.com/v1"


@dataclass
class TradierConfig:
    base: str
    token: str
    account_id: str

    @classmethod
    def from_env(cls) -> "TradierConfig":
        base = os.environ.get("TRADIER_BASE", SANDBOX_BASE)
        token = os.environ.get("TRADIER_TOKEN", "")
        account_id = os.environ.get("TRADIER_ACCOUNT_ID", "")
        if not token:
            raise RuntimeError("TRADIER_TOKEN missing in secrets/.env")
        if not account_id:
            raise RuntimeError("TRADIER_ACCOUNT_ID missing in secrets/.env")
        return cls(base=base, token=token, account_id=account_id)

    @property
    def is_sandbox(self) -> bool:
        return "sandbox" in self.base


class Tradier:
    def __init__(self, cfg: TradierConfig | None = None):
        self.cfg = cfg or TradierConfig.from_env()
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.cfg.token}",
            "Accept": "application/json",
        })

    def _get(self, path: str, params: dict | None = None) -> dict:
        r = self.session.get(f"{self.cfg.base}{path}", params=params, timeout=10)
        r.raise_for_status()
        return r.json()

    def _post(self, path: str, data: dict) -> dict:
        r = self.session.post(
            f"{self.cfg.base}{path}",
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10,
        )
        r.raise_for_status()
        return r.json()

    def balances(self) -> dict:
        return self._get(f"/accounts/{self.cfg.account_id}/balances")

    def positions(self) -> dict:
        return self._get(f"/accounts/{self.cfg.account_id}/positions")

    def quotes(self, symbols: list[str]) -> dict:
        return self._get("/markets/quotes", params={"symbols": ",".join(symbols)})

    def quote(self, symbol: str) -> float | None:
        data = self.quotes([symbol])
        try:
            q = data["quotes"]["quote"]
            if isinstance(q, list):
                q = q[0]
            return float(q.get("last") or q.get("ask") or q.get("bid"))
        except (KeyError, TypeError, ValueError):
            return None

    def preview_order(self, symbol: str, side: str, qty: int,
                       order_type: str = "limit", price: float | None = None,
                       stop: float | None = None,
                       duration: str = "day") -> dict:
        return self._equity_order(symbol, side, qty, order_type, price, stop,
                                    duration, preview=True)

    def place_order(self, symbol: str, side: str, qty: int,
                     order_type: str = "limit", price: float | None = None,
                     stop: float | None = None,
                     duration: str = "day") -> dict:
        return self._equity_order(symbol, side, qty, order_type, price, stop,
                                    duration, preview=False)

    def _equity_order(self, symbol: str, side: str, qty: int,
                       order_type: str, price: float | None,
                       stop: float | None, duration: str,
                       preview: bool) -> dict:
        payload: dict[str, Any] = {
            "class": "equity",
            "symbol": symbol,
            "side": side,
            "quantity": str(qty),
            "type": order_type,
            "duration": duration,
        }
        if price is not None:
            payload["price"] = f"{price:.2f}"
        if stop is not None:
            payload["stop"] = f"{stop:.2f}"
        if preview:
            payload["preview"] = "true"
        return self._post(f"/accounts/{self.cfg.account_id}/orders", payload)

    def place_bracket(self, symbol: str, qty: int, entry_limit: float,
                        stop_price: float, take_profit: float,
                        duration: str = "day", preview: bool = False) -> dict:
        """OTOCO bracket: entry-limit BUY triggers (stop + take-profit) OCO.

        Tradier OTOCO format: side[0..2], symbol[0..2], etc. Order is
        entry, stop-loss, take-profit. The trio links so when entry fills,
        the two child sell orders activate as OCO (one-cancels-other).
        """
        payload: dict[str, str] = {
            "class": "otoco",
            "duration": duration,

            "side[0]": "buy",
            "symbol[0]": symbol,
            "quantity[0]": str(qty),
            "type[0]": "limit",
            "price[0]": f"{entry_limit:.2f}",

            "side[1]": "sell",
            "symbol[1]": symbol,
            "quantity[1]": str(qty),
            "type[1]": "stop",
            "stop[1]": f"{stop_price:.2f}",

            "side[2]": "sell",
            "symbol[2]": symbol,
            "quantity[2]": str(qty),
            "type[2]": "limit",
            "price[2]": f"{take_profit:.2f}",
        }
        if preview:
            payload["preview"] = "true"
        return self._post(f"/accounts/{self.cfg.account_id}/orders", payload)

    def cancel_order(self, order_id: int) -> dict:
        r = self.session.delete(
            f"{self.cfg.base}/accounts/{self.cfg.account_id}/orders/{order_id}",
            timeout=10,
        )
        r.raise_for_status()
        return r.json()

    def orders(self) -> dict:
        return self._get(f"/accounts/{self.cfg.account_id}/orders")

    def gainloss(self, page: int = 1, limit: int = 100,
                  symbol: str | None = None,
                  start: str | None = None,
                  end: str | None = None) -> dict:
        """Realized P&L per closed position. Free in sandbox.
        Returns {gainloss: {closed_position: [...]}}.
        """
        params: dict = {"page": page, "limit": limit}
        if symbol:
            params["symbol"] = symbol
        if start:
            params["start"] = start
        if end:
            params["end"] = end
        return self._get(f"/accounts/{self.cfg.account_id}/gainloss",
                          params=params)

    def history(self, page: int = 1, limit: int = 100,
                 activity_type: str | None = None,
                 start: str | None = None,
                 end: str | None = None,
                 symbol: str | None = None) -> dict:
        """Account history: trades, dividends, journal, etc."""
        params: dict = {"page": page, "limit": limit}
        if activity_type:
            params["type"] = activity_type
        if start:
            params["start"] = start
        if end:
            params["end"] = end
        if symbol:
            params["symbol"] = symbol
        return self._get(f"/accounts/{self.cfg.account_id}/history",
                          params=params)
