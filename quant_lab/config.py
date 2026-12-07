from dataclasses import dataclass
from decimal import Decimal
import math
import os
from pathlib import Path
import tomllib
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Config:
    mode: str = 'paper'
    bankroll: str = '100.00'
    max_trade_risk: str = '2.00'
    max_daily_loss: str = '5.00'
    max_exposure: str = '4.00'
    timezone: str = 'America/Chicago'
    poll_seconds: float = 2.0
    max_quote_age_seconds: float = 3.0
    entry_minutes_remaining: float = 10.0
    entry_cutoff_seconds: int = 60
    latency_seconds: float = 1.0
    slippage_reserve_per_contract: str = '0.01'
    minimum_edge: str = '0.03'
    minimum_training_markets: int = 100
    strategy: str = 'logistic-v1'
    quote_retention_days: int = 3

    def __post_init__(self):
        if self.mode != 'paper':
            raise ValueError('Only paper mode exists')
        for name, ceiling in [('bankroll', 100), ('max_trade_risk', 2),
                              ('max_daily_loss', 5), ('max_exposure', 4)]:
            n = Decimal(str(getattr(self, name)))
            if not n.is_finite() or not 0 < n <= ceiling:
                raise ValueError(f'{name} exceeds the paper safety ceiling')
        for name in ('minimum_edge', 'slippage_reserve_per_contract'):
            n = Decimal(str(getattr(self, name)))
            if not n.is_finite() or not 0 <= n < 1:
                raise ValueError(f'Invalid {name}')
        for name, low, high in [('poll_seconds', 1, 60), ('max_quote_age_seconds', 1, 10),
                                ('entry_minutes_remaining', 2, 15), ('entry_cutoff_seconds', 60, 300),
                                ('latency_seconds', 0.5, 10), ('minimum_training_markets', 30, 10000),
                                ('quote_retention_days', 1, 14)]:
            n = getattr(self, name)
            if isinstance(n, bool) or not math.isfinite(float(n)) or not low <= n <= high:
                raise ValueError(f'Invalid {name}')
        if self.strategy != 'logistic-v1':
            raise ValueError('Primary strategy must be logistic-v1')
        ZoneInfo(self.timezone)


def load(path=None):
    path = path or os.environ.get('QUANT_LAB_CONFIG')
    return Config(**(tomllib.loads(Path(path).read_text()) if path else {}))
