"""Track A safety governor — gates autonomous Tradier submits.

Reads `config/governor.yaml`. Maintains per-day counters in
`logs/governor_state.json` so caps persist across daemon restarts.

Public API:
    Governor.check(client, ticker, qty, limit_price) -> Verdict
    Governor.record_submit(ticker, qty, limit_price, response)

Verdict.ok == True means trade may proceed.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


@dataclass
class Verdict:
    ok: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


@dataclass
class GovernorState:
    """Per-trading-day counters. Resets at midnight ET."""
    date: str = ""
    trades_today: int = 0
    day_trades_last_5_business_days: int = 0  # Tradier tracks this server-side
    last_buy_ts: float = 0.0
    retriggers_per_ticker: dict[str, int] = field(default_factory=dict)
    session_start_equity: float = 0.0

    def to_dict(self) -> dict:
        return {
            "date": self.date,
            "trades_today": self.trades_today,
            "last_buy_ts": self.last_buy_ts,
            "retriggers_per_ticker": self.retriggers_per_ticker,
            "session_start_equity": self.session_start_equity,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "GovernorState":
        return cls(
            date=d.get("date", ""),
            trades_today=d.get("trades_today", 0),
            last_buy_ts=d.get("last_buy_ts", 0.0),
            retriggers_per_ticker=d.get("retriggers_per_ticker", {}),
            session_start_equity=d.get("session_start_equity", 0.0),
        )


class Governor:
    def __init__(self, config: dict, state_path: Path):
        self.cfg = config
        self.state_path = state_path
        self.state = self._load_state()

    def _today_et(self) -> str:
        return datetime.now(ET).strftime("%Y-%m-%d")

    def _now_et(self) -> dtime:
        return datetime.now(ET).time()

    def _load_state(self) -> GovernorState:
        if self.state_path.exists():
            try:
                data = json.loads(self.state_path.read_text())
                s = GovernorState.from_dict(data)
                if s.date == self._today_et():
                    return s
            except Exception:
                pass
        return GovernorState(date=self._today_et())

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.state.to_dict(), indent=2))

    def _maybe_reset_for_new_day(self) -> None:
        today = self._today_et()
        if self.state.date != today:
            self.state = GovernorState(date=today)
            self._save_state()

    def check(self, client, ticker: str, qty: int, limit_price: float) -> Verdict:
        self._maybe_reset_for_new_day()

        now_et = self._now_et()
        open_buffer = self.cfg["quiet_first_minutes_after_open"]
        close_buffer = self.cfg["quiet_last_minutes_before_close"]
        # timedelta arithmetic — handles any buffer value without the
        # dtime(hour, minute>=60) ValueError that crashed on buffers >=30.
        today = date.today()
        open_cutoff = (datetime.combine(today, dtime(9, 30))
                       + timedelta(minutes=open_buffer)).time()
        close_cutoff = (datetime.combine(today, dtime(16, 0))
                        - timedelta(minutes=close_buffer)).time()
        if now_et < open_cutoff:
            return Verdict(False, f"in quiet open window (first {open_buffer} min)")
        if now_et >= close_cutoff:
            return Verdict(False, f"in quiet close window (last {close_buffer} min)")

        if self.state.trades_today >= self.cfg["max_trades_per_day"]:
            return Verdict(False,
                f"max_trades_per_day {self.cfg['max_trades_per_day']} reached")

        last = self.state.last_buy_ts
        cool = self.cfg["min_seconds_between_buys"]
        if last and (time.time() - last) < cool:
            wait = int(cool - (time.time() - last))
            return Verdict(False, f"cool-off active, {wait}s remaining")

        retriggers = self.state.retriggers_per_ticker.get(ticker, 0)
        if retriggers >= self.cfg["max_retriggers_per_ticker_per_day"]:
            return Verdict(False, f"{ticker} retrigger cap reached")

        try:
            bal = client.balances()["balances"]
        except Exception as e:
            return Verdict(False, f"balance fetch failed: {e}")

        equity = float(bal.get("total_equity", 0))
        cash = float(bal.get("total_cash", 0))
        market_value = float(bal.get("market_value", 0))

        if self.state.session_start_equity == 0.0:
            self.state.session_start_equity = equity
            self._save_state()

        order_notional = qty * limit_price

        if order_notional > equity * self.cfg["max_position_pct"]:
            pct = order_notional / equity * 100
            return Verdict(False,
                f"position {pct:.1f}% > cap {self.cfg['max_position_pct']*100:.0f}%")

        projected_exposure = market_value + order_notional
        if projected_exposure > equity * self.cfg["max_total_exposure_pct"]:
            pct = projected_exposure / equity * 100
            return Verdict(False,
                f"exposure {pct:.1f}% > cap {self.cfg['max_total_exposure_pct']*100:.0f}%")

        projected_cash = cash - order_notional
        if projected_cash < equity * self.cfg["cash_floor_pct"]:
            return Verdict(False,
                f"would breach {self.cfg['cash_floor_pct']*100:.0f}% cash floor")

        if self.state.session_start_equity > 0:
            daily_change = (equity - self.state.session_start_equity) / self.state.session_start_equity
            if daily_change <= self.cfg["daily_loss_kill_switch_pct"]:
                return Verdict(False,
                    f"daily loss {daily_change*100:.2f}% triggered kill switch")

        return Verdict(True, "ok")

    def record_submit(self, ticker: str, qty: int, limit_price: float,
                       response: dict) -> None:
        self.state.trades_today += 1
        self.state.last_buy_ts = time.time()
        self.state.retriggers_per_ticker[ticker] = (
            self.state.retriggers_per_ticker.get(ticker, 0) + 1
        )
        self._save_state()
