from __future__ import annotations
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import Any
TIMEFRAME_MS: 'dict[str, int]' = {'5m': 300000, '15m': 900000, '1h': 3600000, '4h': 14400000}
API_BARS: 'dict[str, str]' = {'5m': '5m', '15m': '15m', '1h': '1H', '4h': '4H'}
SUPPORTED_INSTRUMENTS = ('BTC-USDT-SWAP', 'ETH-USDT-SWAP')
SUPPORTED_TIMEFRAMES = tuple(TIMEFRAME_MS)

@dataclass(frozen=True, slots=True)
class Candle:
    inst_id: 'str'
    timeframe: 'str'
    open_time: 'int'
    open: 'float'
    high: 'float'
    low: 'float'
    close: 'float'
    volume: 'float'
    quote_volume: 'float' = 0.0
    closed: 'bool' = True
    def __post_init__(self) -> 'None':
        if self.timeframe not in TIMEFRAME_MS:
            raise ValueError(f'不支持的周期: {self.timeframe}')
        if min(self.open, self.high, self.low, self.close) <= 0:
            raise ValueError('K线价格必须大于零')
        if self.high < max(self.open, self.close, self.low):
            raise ValueError('K线最高价无效')
        if self.low > min(self.open, self.close, self.high):
            raise ValueError('K线最低价无效')
        if self.volume < 0 or self.quote_volume < 0:
            raise ValueError('成交量不能为负数')

    @property
    def close_time(self) -> 'int':
        return self.open_time + TIMEFRAME_MS[self.timeframe]


@dataclass(frozen=True, slots=True)
class Ticker:
    inst_id: 'str'
    last: 'float'
    bid: 'float'
    ask: 'float'
    timestamp: 'int'
    high_24h: 'float' = 0.0
    low_24h: 'float' = 0.0
    volume_24h: 'float' = 0.0
    quote_volume_24h: 'float' = 0.0

@dataclass(frozen=True, slots=True)
class Instrument:
    inst_id: 'str'
    tick_size: 'float'
    lot_size: 'float'
    min_size: 'float'
    contract_value: 'float' = 1.0
    contract_value_currency: 'str' = ''
    state: 'str' = ''

class Direction(StrEnum):
    LONG = 'long'
    SHORT = 'short'
    NEUTRAL = 'neutral'
    @property
    def label(self) -> 'str':
        return {'long': '偏多', 'short': '偏空', 'neutral': '方向不明'}[self.value]


class Severity(IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    EXTREME = 4
    @property
    def label(self) -> 'str':
        return {1: '低', 2: '中', 3: '高', 4: '极高'}[self.value]


@dataclass(slots=True)
class Alert:
    inst_id: 'str'
    timeframe: 'str'
    event_time: 'int'
    created_at: 'int'
    rule: 'str'
    severity: 'Severity'
    direction: 'Direction'
    score: 'float'
    title: 'str'
    message: 'str'
    evidence: 'dict[str, Any]' = field(default_factory=dict)
    provisional: 'bool' = False
    acknowledged: 'bool' = False
    id: 'int | None' = None
    @property
    def dedupe_key(self) -> 'str':
        return f'{self.inst_id}:{self.timeframe}:{self.rule}'


@dataclass(slots=True)
class PaperOrder:
    inst_id: 'str'
    side: 'str'
    size: 'float'
    created_at: 'int'
    client_id: 'str'
    order_type: 'str' = 'market'
    price: 'float | None' = None
    reduce_only: 'bool' = False
    status: 'str' = 'new'
    filled_price: 'float | None' = None
    filled_at: 'int | None' = None
    reason: 'str' = ''
    id: 'int | None' = None

@dataclass(slots=True)
class PaperPosition:
    inst_id: 'str'
    side: 'str'
    size: 'float'
    entry_price: 'float'
    opened_at: 'int'
    leverage: 'float' = 5.0
    stop_loss: 'float | None' = None
    take_profit: 'float | None' = None
    margin: 'float' = 0.0
    def unrealized_pnl(self, price: 'float') -> 'float':
        sign = 1.0 if self.side == 'long' else -1.0
        return (price - self.entry_price) * self.size * sign


@dataclass(slots=True)
class RiskState:
    day: 'str'
    starting_equity: 'float'
    realized_pnl: 'float' = 0.0
    open_disabled: 'bool' = False
    reduce_only: 'bool' = False
    kill_switch: 'bool' = False
    reason: 'str' = ''

def now_ms() -> 'int':
    import time
    return int(time.time() * 1000)

