from __future__ import annotations
from dataclasses import dataclass
from datetime import UTC, datetime
from app.core.models import PaperPosition, RiskState

@dataclass(slots=True)
class RiskLimits:
    risk_per_trade: 'float' = 0.01
    max_daily_loss: 'float' = 0.03
    max_margin_fraction: 'float' = 0.35
    max_leverage: 'float' = 10.0
    min_stop_distance_fraction: 'float' = 0.001

class RiskManager:
    '''所有开模拟仓请求必须先经过这里的同步检查。'''

    def __init__(self, limits: 'RiskLimits | None'=None) -> 'None':
        self.limits = limits or RiskLimits()

    @staticmethod
    def day_key(timestamp_ms: 'int') -> 'str':
        return datetime.fromtimestamp(timestamp_ms / 1000, UTC).date().isoformat()

    def new_day_state(self, timestamp_ms: 'int', equity: 'float') -> 'RiskState':
        return RiskState(day=self.day_key(timestamp_ms), starting_equity=equity)

    def roll_day(self, state: 'RiskState', timestamp_ms: 'int', equity: 'float') -> 'RiskState':
        day = self.day_key(timestamp_ms)
        if state.day != day:
            return self.new_day_state(timestamp_ms, equity)
        return state

    def update_daily_loss(self, state: 'RiskState') -> 'RiskState':
        loss_limit = -abs(state.starting_equity) * self.limits.max_daily_loss
        if state.realized_pnl <= loss_limit:
            state.open_disabled = True
            state.reduce_only = True
            state.reason = '已达到每日最大亏损，停止新开仓'
        return state

    def activate_kill_switch(self, state: 'RiskState', reason: 'str'='用户一键停止') -> 'RiskState':
        state.kill_switch = True
        state.open_disabled = True
        state.reduce_only = True
        state.reason = reason
        return state

    def reset_kill_switch(self, state: 'RiskState') -> 'RiskState':
        state.kill_switch = False
        state.reduce_only = state.realized_pnl <= -state.starting_equity * self.limits.max_daily_loss
        state.open_disabled = state.reduce_only
        if state.reduce_only:
            state.reason = '每日亏损限制仍生效'
            return state
        state.reason = ''
        return state

    def set_market_health(self, state: 'RiskState', healthy: 'bool') -> 'RiskState':
        if not healthy:
            state.open_disabled = True
            state.reason = '行情连接异常，禁止新开仓'
            return state
        if not state.kill_switch and not state.reduce_only:
            state.open_disabled = False
            state.reason = ''
        return state

    def position_size(self, equity: 'float', entry_price: 'float', stop_price: 'float', leverage: 'float') -> 'float':
        if equity <= 0 or entry_price <= 0 or stop_price <= 0:
            return 0.0
        if not 1 <= leverage <= self.limits.max_leverage:
            return 0.0
        stop_distance = abs(entry_price - stop_price)
        if stop_distance / entry_price < self.limits.min_stop_distance_fraction:
            return 0.0
        risk_budget = equity * self.limits.risk_per_trade
        by_risk = risk_budget / stop_distance
        by_margin = equity * self.limits.max_margin_fraction * leverage / entry_price
        return max(0.0, min(by_risk, by_margin))

    def validate_open(self, state: 'RiskState', market_healthy: 'bool', equity: 'float', used_margin: 'float', new_margin: 'float', leverage: 'float', existing_position: 'PaperPosition | None', reduce_only: 'bool') -> 'tuple[bool, str]':
        if reduce_only:
            return (True, '只减仓')
        if state.kill_switch:
            return (False, '一键停止已启用')
        if state.open_disabled or state.reduce_only:
            return False, state.reason or '当前禁止新开仓'
        if not market_healthy:
            return (False, '行情连接异常')
        if existing_position is not None:
            return (False, '该品种已有模拟持仓')
        if equity <= 0 or new_margin <= 0:
            return (False, '权益或保证金无效')
        if not 1 <= leverage <= self.limits.max_leverage:
            return (False, '杠杆超出限制')
        if used_margin + new_margin > equity * self.limits.max_margin_fraction:
            return (False, '保证金占用超过上限')
        return (True, '通过')


