from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any
import pandas as pd
from app.alerts.engine import AlertEngine
from app.core.models import (Alert, Direction, TIMEFRAME_MS)
from app.risk.manager import RiskManager

@dataclass(slots=True)
class BacktestTrade:
    inst_id: 'str'
    side: 'str'
    rule: 'str'
    entry_time: 'int'
    entry_price: 'float'
    exit_time: 'int'
    exit_price: 'float'
    size: 'float'
    net_pnl: 'float'
    fees: 'float'
    funding: 'float'
    exit_reason: 'str'

@dataclass(slots=True)
class BacktestResult:
    inst_id: 'str'
    initial_equity: 'float'
    final_equity: 'float'
    trades: 'list[BacktestTrade]' = field(default_factory=list)
    equity_curve: 'list[tuple[int, float]]' = field(default_factory=list)
    alert_count: 'int' = 0
    assumptions: 'tuple[str, ...]' = ('信号在K线收盘时生成，下一根K线开盘成交', '同一根K线同时触及止盈和止损时，按止损先发生', '高周期只使用当时已经收盘的K线', '手续费与滑点已计入；资金费率使用配置假设，不代表真实历史结算')
    @property
    def net_profit(self) -> 'float':
        return self.final_equity - self.initial_equity

    @property
    def win_rate(self) -> 'float':
        if self.trades:
            return sum((trade.net_pnl > 0 for trade in self.trades)) / len(self.trades)
        return 0.0

    @property
    def profit_factor(self) -> 'float | None':
        wins = sum((max(0.0, trade.net_pnl) for trade in self.trades))
        losses = -sum((min(0.0, trade.net_pnl) for trade in self.trades))
        if losses == 0:
            if wins == 0:
                return
            return float('inf')
        return wins / losses

    @property
    def max_drawdown(self) -> 'float':
        peak = self.initial_equity
        maximum = 0.0
        for _, equity in self.equity_curve:
            peak = max(peak, equity)
            if peak > 0:
                maximum = max(maximum, (peak - equity) / peak)
        return maximum

    @property
    def max_consecutive_losses(self) -> 'int':
        maximum = current = 0
        for trade in self.trades:
            current = current + 1 if trade.net_pnl < 0 else 0
            maximum = max(maximum, current)
        return maximum

    def summary(self) -> 'dict[str, Any]':
        return {'初始权益': self.initial_equity, '最终权益': self.final_equity, '净收益': self.net_profit, '交易次数': len(self.trades), '预警次数': self.alert_count, '胜率': self.win_rate, '盈亏比': self.profit_factor, '最大回撤': self.max_drawdown, '最大连续亏损': self.max_consecutive_losses}


@dataclass(slots=True)
class _OpenTrade:
    side: 'str'
    rule: 'str'
    entry_time: 'int'
    entry_price: 'float'
    size: 'float'
    stop_price: 'float'
    take_profit: 'float'
    margin: 'float'
    entry_fee: 'float'
    funding: 'float' = 0.0
    bars_held: 'int' = 0
    funding_bucket: 'int' = 0

class BacktestEngine:
    def __init__(self, initial_equity: 'float'=10000.0, fee_rate: 'float'=0.0006, slippage_bps: 'float'=2.0, funding_rate_per_8h: 'float'=0.0, leverage: 'float'=5.0, max_holding_bars: 'int'=16, risk_manager: 'RiskManager | None'=None) -> 'None':
        if initial_equity <= 0:
            raise ValueError('初始权益必须大于零')
        self.initial_equity = initial_equity
        self.fee_rate = fee_rate
        self.slippage_bps = slippage_bps
        self.funding_rate_per_8h = funding_rate_per_8h
        self.leverage = leverage
        self.max_holding_bars = max_holding_bars
        self.risk = risk_manager or RiskManager()

    def _fill(self, side: 'str', price: 'float') -> 'float':
        offset = self.slippage_bps / 10000
        return price * (1 + offset if side == 'buy' else 1 - offset)

    @staticmethod
    def _visible(frame: 'pd.DataFrame', timeframe: 'str', close_time: 'int') -> 'pd.DataFrame':
        if frame.empty:
            return frame.iloc[0:0]
        if 'close_time' in frame.columns:
            visible = frame['close_time'] <= close_time
        else:
            visible = frame['open_time'] + TIMEFRAME_MS[timeframe] <= close_time
        return frame.loc[visible]

    def _best_directional_alert(self, alerts: 'list[Alert]') -> 'Alert | None':
        candidates = [alert for alert in alerts
             if not alert.provisional
             if alert.direction != Direction.NEUTRAL
             if alert.score >= 65]
        return max(candidates, key=(lambda item: (item.score, int(item.severity))), default=None)

    def run(self, inst_id: 'str', candles_by_timeframe: 'dict[str, pd.DataFrame]', alert_engine: 'AlertEngine | None'=None) -> 'BacktestResult':
        if '15m' not in candles_by_timeframe:
            raise ValueError('回测需要15m K线')
        engine = alert_engine or AlertEngine()
        base = candles_by_timeframe['15m'].sort_values('open_time').drop_duplicates('open_time')
        result = BacktestResult(inst_id=inst_id, initial_equity=self.initial_equity, final_equity=self.initial_equity)
        if len(base) < 80:
            result.equity_curve = [(int(row.open_time), self.initial_equity) for row in base.itertuples()]
            return result
        balance = self.initial_equity
        state = self.risk.new_day_state(int(base.iloc[0].open_time), balance)
        opened = None
        pending = None
        atr_at_signal = 0.0
        for index, row in enumerate(base.itertuples(index=False)):
            timestamp = int(row.open_time)
            close_time = timestamp + TIMEFRAME_MS['15m']
            state = self.risk.roll_day(state, timestamp, balance)
            if opened is not None:
                opened.bars_held += 1
                bucket = timestamp // 28800000
                if bucket > opened.funding_bucket:
                    rate = self.funding_rate_per_8h
                    sign = 1.0 if opened.side == 'long' else -1.0
                    cash_flow = -sign * opened.size * float(row.open) * rate
                    balance += cash_flow
                    state.realized_pnl += cash_flow
                    opened.funding += cash_flow
                    opened.funding_bucket = bucket
            if opened is None and pending is not None:
                alert = pending
                pending = None
                side = 'long' if alert.direction == Direction.LONG else 'short'
                order_side = 'buy' if side == 'long' else 'sell'
                entry = self._fill(order_side, float(row.open))
                stop_distance = max(2 * atr_at_signal, entry * self.risk.limits.min_stop_distance_fraction)
                stop = entry - stop_distance if side == 'long' else entry + stop_distance
                take = entry + 2 * stop_distance if side == 'long' else entry - 2 * stop_distance
                size = self.risk.position_size(balance, entry, stop, self.leverage)
                margin = size * entry / self.leverage
                allowed, _ = self.risk.validate_open(state, True, balance, 0.0, margin, self.leverage, None, False)
                if allowed and size > 0 and take > 0:
                    entry_fee = size * entry * self.fee_rate
                    balance -= entry_fee
                    state.realized_pnl -= entry_fee
                    opened = _OpenTrade(side=side, rule=alert.rule, entry_time=timestamp, entry_price=entry, size=size, stop_price=stop, take_profit=take, margin=margin, entry_fee=entry_fee, funding_bucket=timestamp // 28800000)
            if opened is not None:
                is_long = opened.side == 'long'
                stop_hit = float(row.low) <= opened.stop_price if is_long else float(row.high) >= opened.stop_price
                take_hit = float(row.high) >= opened.take_profit if is_long else float(row.low) <= opened.take_profit
                exit_reference = None
                exit_reason = ''
                if stop_hit:
                    exit_reference = min(float(row.open), opened.stop_price) if is_long else max(float(row.open), opened.stop_price)
                    exit_reason = '止损'
                elif take_hit:
                    exit_reference = max(float(row.open), opened.take_profit) if is_long else min(float(row.open), opened.take_profit)
                    exit_reason = '止盈'
                elif opened.bars_held >= self.max_holding_bars:
                    exit_reference = float(row.close)
                    exit_reason = '时间退出'
                if exit_reference is not None:
                    exit_side = 'sell' if is_long else 'buy'
                    exit_price = self._fill(exit_side, exit_reference)
                    gross = (exit_price - opened.entry_price) * opened.size * (1 if is_long else -1)
                    exit_fee = opened.size * exit_price * self.fee_rate
                    fees = opened.entry_fee + exit_fee
                    net = gross - exit_fee
                    balance += net
                    state.realized_pnl += net
                    result.trades.append(BacktestTrade(inst_id=inst_id, side=opened.side, rule=opened.rule, entry_time=opened.entry_time, entry_price=opened.entry_price, exit_time=close_time, exit_price=exit_price, size=opened.size, net_pnl=net - opened.entry_fee + opened.funding, fees=fees, funding=opened.funding, exit_reason=exit_reason))
                    opened = None
                    state = self.risk.update_daily_loss(state)
            unrealized = 0.0
            if opened is not None:
                unrealized = (float(row.close) - opened.entry_price) * opened.size * (1 if opened.side == 'long' else -1)
            result.equity_curve.append((close_time, balance + unrealized))
            if not index >= 79:
                continue
            if opened is not None:
                continue
            if pending is not None:
                continue
            if state.open_disabled:
                continue
            visible = {timeframe: self._visible(frame, timeframe, close_time) for timeframe, frame in candles_by_timeframe.items()}
            alerts = engine.evaluate(inst_id, visible, event_time=close_time)
            result.alert_count += len(alerts)
            selected = self._best_directional_alert(alerts)
            if selected is None:
                continue
            pending = selected
            from app.analysis.indicators import atr
            atr_series = atr(visible['15m'], 14).dropna()
            atr_at_signal = float(atr_series.iloc[-1]) if not atr_series.empty else 0.0
            if atr_at_signal <= 0:
                # ATR 无效（数据不足或异常）时放弃本次信号；ATR 正常则保留 pending，
                # 下一根 K 线开盘成交，符合"信号在K线收盘时生成"的回测假设。
                pending = None
                continue
        result.final_equity = balance
        if opened is not None and len(base) > 0:
            last = base.iloc[-1]
            exit_side = 'sell' if opened.side == 'long' else 'buy'
            exit_price = self._fill(exit_side, float(last.close))
            gross = (exit_price - opened.entry_price) * opened.size * (1 if opened.side == 'long' else -1)
            exit_fee = opened.size * exit_price * self.fee_rate
            net = gross - exit_fee
            result.final_equity += net
            result.trades.append(BacktestTrade(inst_id=inst_id, side=opened.side, rule=opened.rule, entry_time=opened.entry_time, entry_price=opened.entry_price, exit_time=int(last.open_time) + TIMEFRAME_MS['15m'], exit_price=exit_price, size=opened.size, net_pnl=net - opened.entry_fee + opened.funding, fees=opened.entry_fee + exit_fee, funding=opened.funding, exit_reason='回测结束'))
            if result.equity_curve:
                result.equity_curve[-1] = result.equity_curve[-1][0], result.final_equity
        return result


