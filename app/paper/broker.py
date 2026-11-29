from __future__ import annotations
import uuid
from typing import Any
from app.core.models import (Alert, Candle, Direction, PaperOrder, PaperPosition, RiskState, now_ms)
from app.risk.manager import RiskManager

class PaperTradingError(RuntimeError):
    pass

class PaperBroker:
    '''全内存撮合并可选择性持久化；没有任何真实交易网络入口。'''

    ''
    ''
    ''
    ''
    ''
    ''
    def __init__(self, store: 'Any | None'=None, risk_manager: 'RiskManager | None'=None, starting_equity: 'float'=10000.0, fee_rate: 'float'=0.0006, slippage_bps: 'float'=2.0, funding_rate_per_8h: 'float'=0.0) -> 'None':
        if starting_equity <= 0:
            raise ValueError('模拟初始权益必须大于零')
        self.store = store
        self.risk = risk_manager or RiskManager()
        self.balance = starting_equity
        self.fee_rate = fee_rate
        self.slippage_bps = slippage_bps
        self.funding_rate_per_8h = funding_rate_per_8h
        self.positions = {}
        self.orders = []
        self.market_healthy = True
        self.state = self.risk.new_day_state(now_ms(), starting_equity)
        self._client_ids = set()
        self._last_funding_bucket = {}
        self._restore_state()

    def _restore_state(self) -> 'None':
        if self.store is None:
            return
        saved_balance = self.store.get_setting('paper_balance')
        if saved_balance is not None:
            self.balance = float(saved_balance)
        self.positions = {position.inst_id: position for position in self.store.load_positions()}
        self.orders = list(reversed(self.store.load_orders(limit=None)))
        self._client_ids = {order.client_id for order in self.orders}
        saved_state = self.store.load_risk_state(self.risk.day_key(now_ms()))
        if saved_state is not None:
            self.state = saved_state
        funding_span = 28800000
        for inst_id, position in self.positions.items():
            saved_bucket = self.store.get_setting(f'paper_funding_bucket:{inst_id}')
            self._last_funding_bucket[inst_id] = int(saved_bucket) if saved_bucket is not None else position.opened_at // funding_span

    def equity(self, marks: 'dict[str, float] | None'=None) -> 'float':
        marks = marks or {}
        unrealized = sum((position.unrealized_pnl(marks.get(inst_id, position.entry_price)) for inst_id, position in self.positions.items()))
        return self.balance + unrealized

    def used_margin(self) -> 'float':
        return sum((position.margin for position in self.positions.values()))

    def set_market_health(self, healthy: 'bool') -> 'None':
        self.market_healthy = healthy
        self.state = self.risk.set_market_health(self.state, healthy)
        self._persist_state()

    def activate_kill_switch(self) -> 'None':
        self.state = self.risk.activate_kill_switch(self.state)
        self._persist_state()

    def reset_kill_switch(self) -> 'None':
        self.state = self.risk.reset_kill_switch(self.state)
        self._persist_state()

    def _roll_day(self, timestamp: 'int') -> 'None':
        self.state = self.risk.roll_day(self.state, timestamp, self.equity())
        self._persist_state()

    def _fill_price(self, side: 'str', reference_price: 'float') -> 'float':
        if reference_price <= 0:
            raise PaperTradingError('成交价格无效')
        slippage = self.slippage_bps / 10000
        return reference_price * (1 + slippage if side == 'buy' else 1 - slippage)

    def _new_order(self, inst_id: 'str', side: 'str', size: 'float', timestamp: 'int', reference_price: 'float', reduce_only: 'bool', reason: 'str', client_id: 'str | None') -> 'PaperOrder':
        client_id = client_id or f'paper-{uuid.uuid4().hex}'
        if client_id in self._client_ids:
            raise PaperTradingError('重复的客户端订单 ID')
        self._client_ids.add(client_id)
        order = PaperOrder(inst_id=inst_id, side=side, size=size, created_at=timestamp, client_id=client_id, price=reference_price, reduce_only=reduce_only, status='filled', filled_price=self._fill_price(side, reference_price), filled_at=timestamp, reason=reason)
        self.orders.append(order)
        if self.store is not None:
            self.store.save_order(order)
        return order

    def open_position(self, inst_id: 'str', direction: 'Direction | str', reference_price: 'float', atr: 'float', timestamp: 'int', leverage: 'float'=5.0, stop_price: 'float | None'=None, take_profit: 'float | None'=None, reason: 'str'='人工模拟开仓', client_id: 'str | None'=None) -> 'PaperOrder':
        self._roll_day(timestamp)
        direction = Direction(direction)
        if direction == Direction.NEUTRAL:
            raise PaperTradingError('方向不明时禁止开仓')
        if reference_price <= 0 or atr < 0:
            raise PaperTradingError('价格或 ATR 无效')
        side = 'buy' if direction == Direction.LONG else 'sell'
        entry_estimate = self._fill_price(side, reference_price)
        if stop_price is None:
            distance = max(2 * atr, entry_estimate * self.risk.limits.min_stop_distance_fraction)
            stop_price = entry_estimate - distance if direction == Direction.LONG else entry_estimate + distance
        if direction == Direction.LONG and stop_price >= entry_estimate:
            raise PaperTradingError('多头止损必须低于入场价')
        if direction == Direction.SHORT and stop_price <= entry_estimate:
            raise PaperTradingError('空头止损必须高于入场价')
        if take_profit is None:
            risk_distance = abs(entry_estimate - stop_price)
            take_profit = entry_estimate + 2 * risk_distance if direction == Direction.LONG else entry_estimate - 2 * risk_distance
        if take_profit <= 0:
            raise PaperTradingError('止盈价格无效')
        equity = self.equity({inst_id: reference_price})
        size = self.risk.position_size(equity, entry_estimate, stop_price, leverage)
        if size <= 0:
            raise PaperTradingError('风控计算后的仓位为零')
        margin = size * entry_estimate / leverage
        allowed, message = self.risk.validate_open(self.state, self.market_healthy, equity, self.used_margin(), margin, leverage, self.positions.get(inst_id), False)
        if not allowed:
            raise PaperTradingError(message)
        order = self._new_order(inst_id, side, size, timestamp, reference_price, False, reason, client_id)
        fee = size * order.filled_price * self.fee_rate
        self.balance -= fee
        self.state.realized_pnl -= fee
        self.state = self.risk.update_daily_loss(self.state)
        position = PaperPosition(inst_id=inst_id, side='long' if direction == Direction.LONG else 'short', size=size, entry_price=order.filled_price, opened_at=timestamp, leverage=leverage, stop_loss=stop_price, take_profit=take_profit, margin=margin)
        self.positions[inst_id] = position
        self._last_funding_bucket[inst_id] = timestamp // 28800000
        if self.store is not None:
            self.store.set_setting(f'paper_funding_bucket:{inst_id}', str(self._last_funding_bucket[inst_id]))
        self._persist_position(position)
        self._persist_state()
        self._persist_balance()
        return order

    def close_position(self, inst_id: 'str', reference_price: 'float', timestamp: 'int', reason: 'str'='人工模拟平仓') -> 'PaperOrder':
        self._roll_day(timestamp)
        position = self.positions.get(inst_id)
        if position is None:
            raise PaperTradingError('该品种没有模拟持仓')
        side = 'sell' if position.side == 'long' else 'buy'
        order = self._new_order(inst_id, side, position.size, timestamp, reference_price, True, reason, f'close-{uuid.uuid4().hex}')
        gross_pnl = position.unrealized_pnl(order.filled_price)
        fee = position.size * order.filled_price * self.fee_rate
        net_pnl = gross_pnl - fee
        self.balance += net_pnl
        self.state.realized_pnl += net_pnl
        del self.positions[inst_id]
        self._last_funding_bucket.pop(inst_id, None)
        if self.store is not None:
            self.store.delete_position(inst_id)
        self.state = self.risk.update_daily_loss(self.state)
        self._persist_state()
        self._persist_balance()
        return order

    def process_candle(self, candle: 'Candle') -> 'PaperOrder | None':
        '''同一根K线同时触及止盈和止损时，保守地先执行止损。'''

        position = self.positions.get(candle.inst_id)
        if position is None or not candle.closed or candle.close_time <= position.opened_at or position.stop_loss is None or position.take_profit is None:
            return
        is_long = position.side == 'long'
        stop_hit = candle.low <= position.stop_loss if is_long else candle.high >= position.stop_loss
        if stop_hit:
            gap_price = candle.open
            if is_long:
                reference = min(gap_price, position.stop_loss)
            else:
                reference = max(gap_price, position.stop_loss)
            return self.close_position(candle.inst_id, reference, candle.close_time, '模拟止损')
        take_hit = candle.high >= position.take_profit if is_long else candle.low <= position.take_profit
        if take_hit:
            if is_long:
                reference = max(candle.open, position.take_profit)
            else:
                reference = min(candle.open, position.take_profit)
            return self.close_position(candle.inst_id, reference, candle.close_time, '模拟止盈')

    def apply_funding(self, inst_id: 'str', timestamp: 'int', mark_price: 'float', rate: 'float | None'=None) -> 'float':
        position = self.positions.get(inst_id)
        if position is None:
            return 0.0
        bucket = timestamp // 28800000
        if self._last_funding_bucket.get(inst_id, bucket) >= bucket:
            return 0.0
        rate = self.funding_rate_per_8h if rate is None else rate
        sign = 1.0 if position.side == 'long' else -1.0
        cash_flow = -sign * position.size * mark_price * rate
        self.balance += cash_flow
        self.state.realized_pnl += cash_flow
        self._last_funding_bucket[inst_id] = bucket
        if self.store is not None:
            self.store.set_setting(f'paper_funding_bucket:{inst_id}', str(bucket))
        self.state = self.risk.update_daily_loss(self.state)
        self._persist_state()
        self._persist_balance()
        return cash_flow

    def trade_from_alert(self, alert: 'Alert', reference_price: 'float', atr: 'float', leverage: 'float'=5.0) -> 'PaperOrder | None':
        if alert.direction == Direction.NEUTRAL:
            return
        if alert.score < 65 or alert.provisional:
            return
        client_id = f'alert-{alert.inst_id}-{alert.event_time}-{alert.direction.value}'
        if client_id in self._client_ids:
            return
        return self.open_position(inst_id=alert.inst_id, direction=alert.direction, reference_price=reference_price, atr=atr, timestamp=now_ms(), leverage=leverage, reason=f'模拟自动：{alert.title}', client_id=client_id)

    def _persist_position(self, position: 'PaperPosition') -> 'None':
        if self.store is not None:
            self.store.save_position(position)

    def _persist_state(self) -> 'None':
        if self.store is not None:
            self.store.save_risk_state(self.state)

    def _persist_balance(self) -> 'None':
        if self.store is not None:
            self.store.set_setting('paper_balance', str(self.balance))


