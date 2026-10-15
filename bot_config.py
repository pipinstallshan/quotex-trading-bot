"""Central configuration for the paper bot + Quotex demo mirror.

This repo historically ran from sibling working folders and duplicated the
same constants across multiple scripts. Keeping them in one place makes the
paper simulator, mirror, and analysis agree by construction.

No secrets belong here. Prefer environment variables for per-machine tuning.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, asdict
from hashlib import sha256
from typing import Any, Optional


def _env_bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "y", "on")


def _env_int(name: str, default: int) -> int:
    v = os.getenv(name)
    if v is None or str(v).strip() == "":
        return default
    return int(v)


def _env_float(name: str, default: Optional[float]) -> Optional[float]:
    v = os.getenv(name)
    if v is None or str(v).strip() == "":
        return default
    return float(v)


def _is_off(v: str) -> bool:
    s = str(v).strip().lower()
    return s in ("0", "off", "false", "none", "null")


def _env_limit_float(name: str, default: Optional[float]) -> Optional[float]:
    """Float env var that can be explicitly disabled with 0 / off."""
    v = os.getenv(name)
    if v is None or str(v).strip() == "":
        return default
    if _is_off(str(v)):
        return None
    f = float(v)
    return None if f == 0 else f


def _env_limit_int(name: str, default: Optional[int]) -> Optional[int]:
    """Int env var that can be explicitly disabled with 0 / off."""
    v = os.getenv(name)
    if v is None or str(v).strip() == "":
        return default
    if _is_off(str(v)):
        return None
    i = int(v)
    return None if i == 0 else i


@dataclass(frozen=True)
class StrategyConfig:
    # --- RSI fade rule
    rsi_period: int = 14
    rsi_lo: float = 30.0
    rsi_hi: float = 70.0

    # --- Trading hours (UTC)
    trade_from_hour: int = 12
    trade_to_hour: int = 21

    # --- Entry timing
    max_entry_late_ms: int = 3000

    # --- Payout gating
    min_payout_pct: int = 80
    payout_fallback: float = 0.80  # used only when no live payout evidence exists

    # --- Support/resistance zone diagnostics (analysis tags only)
    zone_lookback: int = 240
    zone_skip: int = 5
    zone_atr: int = 14
    zone_band: float = 0.25

    # --- Watchlist (real, non-OTC instruments only)
    watchlist: tuple[dict[str, Any], ...] = (
        {"symbol": "AUDCAD", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "AUDCHF", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "AUDJPY", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "AUDUSD", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "CADJPY", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "CHFJPY", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "EURAUD", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "EURCAD", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "EURCHF", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "EURGBP", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "EURJPY", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "EURUSD", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "GBPAUD", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "GBPCAD", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "GBPCHF", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "GBPJPY", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "GBPUSD", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "USDCAD", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "USDCHF", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "USDJPY", "timeframe": "1m", "expiry_bars": 5, "tier": "major"},
        {"symbol": "XAGUSD", "timeframe": "1m", "expiry_bars": 5, "tier": "metal"},
        {"symbol": "XAUUSD", "timeframe": "1m", "expiry_bars": 5, "tier": "metal"},
    )


@dataclass(frozen=True)
class PaperConfig:
    stake: float = 10.0
    poll_seconds: float = 1.0
    settle_on_live_entry: bool = True


@dataclass(frozen=True)
class QuotexConfig:
    stake: float = 1.0
    max_open_trades: int = 3
    mirror_max_lag_s: float = 6.0
    bar_seconds: int = 60


@dataclass(frozen=True)
class RiskLimits:
    # All limits are DEMO-only safety features; they should never enable real trading.
    daily_loss_limit: Optional[float] = 10.0  # stop after -$10 realised (default stake is $1)
    max_consecutive_losses: Optional[int] = 6  # stop after 6 realised losses in a row
    min_balance: Optional[float] = 20.0  # refuse to place below $20


@dataclass(frozen=True)
class ExperimentConfig:
    # PUT-only experiment (paper decides, mirror follows).
    put_only: bool = False
    strategy_version: str = "rsi-fade"


STRATEGY = StrategyConfig(
    trade_from_hour=_env_int("BOT_TRADE_FROM_HOUR", StrategyConfig.trade_from_hour),
    trade_to_hour=_env_int("BOT_TRADE_TO_HOUR", StrategyConfig.trade_to_hour),
    min_payout_pct=_env_int("BOT_MIN_PAYOUT_PCT", StrategyConfig.min_payout_pct),
    max_entry_late_ms=_env_int("BOT_MAX_ENTRY_LATE_MS", StrategyConfig.max_entry_late_ms),
    rsi_period=_env_int("BOT_RSI_PERIOD", StrategyConfig.rsi_period),
    rsi_lo=float(os.getenv("BOT_RSI_LO", StrategyConfig.rsi_lo)),
    rsi_hi=float(os.getenv("BOT_RSI_HI", StrategyConfig.rsi_hi)),
)

PAPER = PaperConfig(
    stake=float(os.getenv("BOT_PAPER_STAKE", PaperConfig.stake)),
    poll_seconds=float(os.getenv("BOT_PAPER_POLL_SECONDS", PaperConfig.poll_seconds)),
    settle_on_live_entry=_env_bool("BOT_PAPER_SETTLE_ON_LIVE_ENTRY",
                                   PaperConfig.settle_on_live_entry),
)

QUOTEX = QuotexConfig(
    stake=float(os.getenv("BOT_QX_STAKE", QuotexConfig.stake)),
    max_open_trades=_env_int("BOT_QX_MAX_OPEN_TRADES", QuotexConfig.max_open_trades),
    mirror_max_lag_s=float(os.getenv("BOT_MIRROR_MAX_LAG_S", QuotexConfig.mirror_max_lag_s)),
    bar_seconds=_env_int("BOT_BAR_SECONDS", QuotexConfig.bar_seconds),
)

RISK = RiskLimits(
    daily_loss_limit=_env_limit_float("BOT_DAILY_LOSS_LIMIT", RiskLimits.daily_loss_limit),
    max_consecutive_losses=_env_limit_int("BOT_MAX_CONSECUTIVE_LOSSES",
                                         RiskLimits.max_consecutive_losses),
    min_balance=_env_limit_float("BOT_MIN_BALANCE", RiskLimits.min_balance),
)

EXPERIMENT = ExperimentConfig(
    put_only=_env_bool("BOT_PUT_ONLY", False),
    strategy_version=os.getenv("BOT_STRATEGY_VERSION", ExperimentConfig.strategy_version),
)


def strategy_fingerprint(extra: Optional[dict[str, Any]] = None) -> str:
    """Stable ID stamped into each trade record for experiment reproducibility."""
    payload: dict[str, Any] = {
        "strategy": asdict(STRATEGY),
        "experiment": asdict(EXPERIMENT),
    }
    if extra:
        payload["extra"] = extra
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(raw).hexdigest()[:16]

