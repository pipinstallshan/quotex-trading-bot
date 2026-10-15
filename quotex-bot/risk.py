"""Risk limits for DEMO trading.

These guards exist to bound losses during forward-testing. They must never
enable real-money trading: callers are expected to already enforce demo-only
mode, and this module only *refuses* additional orders.
"""

from __future__ import annotations

import dataclasses
import time
from typing import Optional, Tuple


def _utc_day(ts_s: Optional[float] = None) -> str:
    ts_s = time.time() if ts_s is None else float(ts_s)
    return time.strftime("%Y-%m-%d", time.gmtime(ts_s))


@dataclasses.dataclass
class RiskState:
    """Stateful risk checker fed by realized (closed) trades."""

    daily_realised: float = 0.0
    day: str = dataclasses.field(default_factory=_utc_day)
    consecutive_losses: int = 0

    def rollover_if_needed(self, now_s: Optional[float] = None) -> None:
        d = _utc_day(now_s)
        if d != self.day:
            self.day = d
            self.daily_realised = 0.0
            self.consecutive_losses = 0

    def on_close(self, profit: float, close_ts_s: Optional[float] = None) -> None:
        """Update with a realized profit/loss from a closed trade."""
        self.rollover_if_needed(close_ts_s)
        p = float(profit)
        self.daily_realised += p
        if p < 0:
            self.consecutive_losses += 1
        elif p > 0:
            self.consecutive_losses = 0
        # profit==0: refunds/voids do not affect the streak


@dataclasses.dataclass(frozen=True)
class RiskLimits:
    daily_loss_limit: Optional[float] = None         # stop once realised <= -limit
    max_consecutive_losses: Optional[int] = None     # stop once streak >= N
    min_balance: Optional[float] = None              # refuse if balance < min
    max_open_trades: Optional[int] = None            # refuse if open >= cap


def check_can_place(*,
                    state: RiskState,
                    limits: RiskLimits,
                    balance: Optional[float],
                    open_trades: Optional[int]) -> Tuple[bool, str]:
    """(ok, reason). reason is empty when ok."""
    state.rollover_if_needed()

    if limits.max_open_trades is not None and open_trades is not None:
        if int(open_trades) >= int(limits.max_open_trades):
            return False, f"max open trades reached ({open_trades}/{limits.max_open_trades})"

    if limits.min_balance is not None:
        if balance is None:
            return False, "balance unknown (min-balance check enabled)"
        if float(balance) < float(limits.min_balance):
            return False, f"balance {balance:.2f} below min {limits.min_balance:.2f}"

    if limits.daily_loss_limit is not None:
        if state.daily_realised <= -abs(float(limits.daily_loss_limit)):
            return False, f"daily loss limit hit (realised {state.daily_realised:+.2f})"

    if limits.max_consecutive_losses is not None:
        if state.consecutive_losses >= int(limits.max_consecutive_losses):
            return False, f"consecutive-loss stop hit ({state.consecutive_losses})"

    return True, ""

