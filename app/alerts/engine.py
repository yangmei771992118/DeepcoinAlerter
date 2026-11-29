from __future__ import annotations
from collections.abc import Iterable, Mapping
from typing import Any
import numpy as np
import pandas as pd
from app.analysis.indicators import (atr, bollinger_bandwidth, ema, realized_volatility, rolling_quantile, volume_zscore)
from app.analysis.mtf import align_higher_timeframes, candles_to_frame
from app.core.models import (Alert, Candle, Direction, Severity)
Candles = Iterable[Candle] | pd.DataFrame

class AlertEngine:
    '''基于已收盘 K 线和固定阈值的 15 分钟可解释预警引擎。'''

    def __init__(self, cooldown_minutes: 'int'=30) -> 'None':
        if cooldown_minutes < 0:
            raise ValueError('cooldown_minutes 不能为负数')
        self.cooldown_minutes = cooldown_minutes
        self._cooldowns = {}

    def reset(self, inst_id: 'str | None'=None) -> 'None':
        '''清理冷却状态；指定 inst_id 时只清理该交易对。'''

        if inst_id is None:
            self._cooldowns.clear()
            return
        prefix = f'{inst_id}:'
        for key in list(self._cooldowns):
            if key.startswith(prefix):
                del self._cooldowns[key]

    def evaluate(self, inst_id: 'str', candles_by_timeframe: 'Mapping[str, Candles]', event_time: 'int | None'=None, provisional: 'bool'=False) -> 'list[Alert]':
        frames = {timeframe: candles_to_frame(candles, timeframe) for timeframe, candles in candles_by_timeframe.items()
             if timeframe in {'1h', '4h', '5m', '15m'}}
        raw_base = frames.get('15m')
        if raw_base is None or raw_base.empty:
            return []
        base = self._visible_base(raw_base, event_time, provisional)
        if base.empty:
            return []
        current = base.iloc[-1]
        base_close_time = int(current['close_time'])
        created_at = int(event_time) if event_time is not None else base_close_time
        is_provisional = bool(provisional or not current['closed'])
        higher_rows = {}
        higher_trends = {}
        higher_close_times = {}
        for timeframe in ('4h', '1h'):
            higher = frames.get(timeframe)
            if higher is None:
                continue
            visible = self._closed_visible(higher, base_close_time, event_time)
            if visible.empty:
                continue
            visible = visible.copy(deep=True)
            visible['ema20'] = ema(visible['close'], 20)
            visible['ema60'] = ema(visible['close'], 60)
            aligned = align_higher_timeframes(base, visible)
            row = aligned.iloc[-1]
            higher_rows[timeframe] = row
            close_time = row.get('higher_close_time')
            if pd.notna(close_time):
                higher_close_times[timeframe] = int(close_time)
            trend = self._trend(row.get('higher_ema20'), row.get('higher_ema60'))
            if trend is None:
                continue
            higher_trends[timeframe] = {**trend, 'close_time': higher_close_times.get(timeframe)}
            continue
        auxiliary = self._auxiliary_5m(frames.get('5m'), base_close_time, event_time)
        consensus, higher_conflict = self._higher_consensus(higher_trends)
        base = base.copy(deep=True)
        base['ema20'] = ema(base['close'], 20)
        base['ema60'] = ema(base['close'], 60)
        current = base.iloc[-1]
        base_trend = self._trend(current['ema20'], current['ema60'])
        candidates = []
        def add_alert(rule: 'str', title: 'str', message: 'str', score: 'float', direction: 'Direction', value: 'Any', threshold: 'Any', window: 'int', extra: 'dict[str, Any] | None'=None) -> 'None':
            start_position = max(0, len(base) - window)
            open_time_range = [int(base['open_time'].iloc[start_position]), int(current['open_time'])]
            evidence = {'rule': rule, 'value': value, 'threshold': threshold, 'open_time_range': open_time_range, 'open_time_start': open_time_range[0], 'open_time_end': open_time_range[1], 'base_close_time': base_close_time, 'higher_close_times': higher_close_times, 'higher_trends': higher_trends, 'auxiliary_5m': auxiliary, 'provisional': is_provisional}
            if extra:
                evidence.update(extra)
            bounded_score = round(float(np.clip(score, 0.0, 100.0)), 2)
            full_message = message
            if direction == Direction.NEUTRAL:
                full_message += '；方向不明，不可开模拟仓'
            candidates.append(Alert(inst_id=inst_id, timeframe='15m', event_time=base_close_time, created_at=created_at, rule=rule, severity=self._severity(bounded_score), direction=direction, score=bounded_score, title=('[试算] ' if is_provisional else '') + title, message=full_message, evidence=evidence, provisional=is_provisional))

        atr_values = atr(base, period=14)
        atr_baseline = atr_values.shift(1).rolling(20, min_periods=20).mean()
        current_atr = self._number(atr_values.iloc[-1])
        baseline_atr = self._number(atr_baseline.iloc[-1])
        if current_atr is not None and baseline_atr is not None and baseline_atr > 0:
            atr_ratio = current_atr / baseline_atr
            if atr_ratio >= 1.5:
                direction = self._event_direction(Direction.NEUTRAL, consensus, higher_conflict)
                add_alert('atr_spike', 'ATR 突增', f'15m ATR 为前20根均值的 {atr_ratio:.2f} 倍', 50.0 + (atr_ratio - 1.5) * 25.0, direction, atr_ratio, 1.5, 34, {'atr': current_atr, 'atr_baseline': baseline_atr})
        volatility = realized_volatility(base['close'], 20)
        volatility_threshold = rolling_quantile(volatility.shift(1), 100, 0.9)
        current_volatility = self._number(volatility.iloc[-1])
        quantile_threshold = self._number(volatility_threshold.iloc[-1])
        if current_volatility is not None and quantile_threshold is not None and quantile_threshold > 0 and current_volatility > quantile_threshold:
            volatility_ratio = current_volatility / quantile_threshold
            direction = self._event_direction(Direction.NEUTRAL, consensus, higher_conflict)
            add_alert('realized_volatility_quantile', '已实现波动率突破滚动分位', f'20根已实现波动率超过历史90%分位（{volatility_ratio:.2f} 倍）', 50.0 + (volatility_ratio - 1.0) * 50.0, direction, current_volatility, quantile_threshold, 121, {'quantile': 0.9, 'lookback': 100, 'volatility_ratio': volatility_ratio})
        bandwidth = bollinger_bandwidth(base['close'], 20)
        squeeze_threshold = rolling_quantile(bandwidth.shift(1), 100, 0.2)
        current_width = self._number(bandwidth.iloc[-1])
        previous_width = self._number(bandwidth.iloc[-2]) if len(base) > 1 else None
        squeeze_level = self._number(squeeze_threshold.iloc[-1])
        if current_width is not None and previous_width is not None and squeeze_level is not None and previous_width > 0 and previous_width <= squeeze_level and current_width > previous_width * 1.2:
            expansion = current_width / previous_width
            direction = self._event_direction(Direction.NEUTRAL, consensus, higher_conflict)
            add_alert('bollinger_expansion', '布林带收窄后扩张', f'带宽由 {previous_width:.6f} 扩至 {current_width:.6f}', 55.0 + (expansion - 1.2) * 40.0, direction, current_width, previous_width * 1.2, 121, {'previous_bandwidth': previous_width, 'squeeze_quantile': 0.2, 'squeeze_threshold': squeeze_level, 'expansion_ratio': expansion, 'expansion_threshold': 1.2})
        volume_scores = volume_zscore(base['volume'], 50)
        current_zscore = self._number(volume_scores.iloc[-1])
        if current_zscore is not None and current_zscore > 3.0:
            direction = self._event_direction(Direction.NEUTRAL, consensus, higher_conflict)
            add_alert('volume_zscore', '成交量异常放大', f'15m 成交量 z-score 为 {current_zscore:.2f}', 55.0 + (current_zscore - 3.0) * 10.0, direction, current_zscore, 3.0, 50, {'volume': self._number(current['volume']), 'window': 50})
        previous_high = base['high'].shift(1).rolling(20, min_periods=20).max().iloc[-1]
        previous_low = base['low'].shift(1).rolling(20, min_periods=20).min().iloc[-1]
        close_price = self._number(current['close'])
        upper = self._number(previous_high)
        lower = self._number(previous_low)
        if close_price is not None and upper is not None and lower is not None:
            breakout = Direction.NEUTRAL
            broken_level = None
            if close_price > upper and upper > 0:
                breakout = Direction.LONG
                broken_level = upper
            elif close_price < lower and lower > 0:
                breakout = Direction.SHORT
                broken_level = lower
            if breakout != Direction.NEUTRAL and broken_level is not None:
                distance = abs(close_price - broken_level) / broken_level
                direction = self._event_direction(breakout, consensus, higher_conflict)
                add_alert('range_breakout_20', '20根区间突破', f'收盘价 {close_price:g} 突破前20根区间{'上沿' if breakout == Direction.LONG else '下沿'} {broken_level:g}', 60.0 + min(30.0, distance * 500.0), direction, close_price, broken_level, 21, {'upper_threshold': upper, 'lower_threshold': lower, 'breakout_direction': breakout.value, 'lookback': 20})
        if base_trend is not None and len(higher_trends) == 2:
            resonance_direction = base_trend['direction']
            if resonance_direction != Direction.NEUTRAL:
                if all((trend['direction'] == resonance_direction for trend in higher_trends.values())):
                    auxiliary_direction = Direction.NEUTRAL
                    if auxiliary is not None:
                        auxiliary_direction = Direction(auxiliary['direction'])
                    if auxiliary_direction != Direction.NEUTRAL and auxiliary_direction != resonance_direction:
                        auxiliary_direction = Direction.NEUTRAL
                    else:
                        ema20 = self._number(current['ema20'])
                        score = 60.0
                        if auxiliary_direction == resonance_direction:
                            score += 10.0
                        if close_price is not None and ema20 is not None:
                            if resonance_direction == Direction.LONG and close_price > ema20:
                                score += 5.0
                            if resonance_direction == Direction.SHORT and close_price < ema20:
                                score += 5.0
                        add_alert('mtf_resonance', '多周期趋势共振', f'4h、1h、15m EMA20/60 同向{Direction(resonance_direction).label}', score, Direction(resonance_direction), {'4h': higher_trends['4h'], '1h': higher_trends['1h'], '15m': base_trend}, '4h/1h/15m EMA20 与 EMA60 同向', 60, {'auxiliary_5m_direction': auxiliary_direction.value})
        return self._apply_cooldown(candidates)

    @staticmethod
    def _visible_base(frame: 'pd.DataFrame', event_time: 'int | None', provisional: 'bool') -> 'pd.DataFrame':
        closed = frame['closed'].fillna(False).astype(bool)
        if event_time is not None:
            closed &= frame['close_time'] <= int(event_time)
        visible = closed.copy()
        if provisional:
            forming = ~frame['closed'].fillna(False).astype(bool)
            if event_time is not None:
                forming &= frame['open_time'] <= int(event_time)
            visible |= forming
        return frame.loc[visible].copy(deep=True)

    @staticmethod
    def _closed_visible(frame: 'pd.DataFrame', base_close_time: 'int', event_time: 'int | None') -> 'pd.DataFrame':
        visible = frame['closed'].fillna(False).astype(bool)
        visible &= frame['close_time'] <= base_close_time
        if event_time is not None:
            visible &= frame['close_time'] <= int(event_time)
        return frame.loc[visible].copy(deep=True)

    @staticmethod
    def _number(value: 'Any') -> 'float | None':
        try:
            number = float(value)
        except (TypeError, ValueError):
            pass
        else:
            if np.isfinite(number):
                return number

    @classmethod
    def _trend(cls, ema20: 'Any', ema60: 'Any') -> 'dict[str, Any] | None':
        fast = cls._number(ema20)
        slow = cls._number(ema60)
        if fast is None or slow is None:
            return
        direction = Direction.NEUTRAL
        if fast > slow:
            direction = Direction.LONG
        elif fast < slow:
            direction = Direction.SHORT
        return {'ema20': fast, 'ema60': slow, 'direction': direction.value}

    @staticmethod
    def _higher_consensus(trends: 'dict[str, dict[str, Any]]') -> 'tuple[Direction, bool]':
        directions = [Direction(trend['direction']) for trend in trends.values()]
        non_neutral = {direction for direction in directions if direction != Direction.NEUTRAL}
        conflict = len(non_neutral) > 1
        if conflict or not non_neutral:
            return Direction.NEUTRAL, conflict
        consensus = next(iter(non_neutral))
        if len(directions) == 2:
            if any((direction == Direction.NEUTRAL for direction in directions)):
                return Direction.NEUTRAL, False
        return consensus, False

    @staticmethod
    def _event_direction(trigger: 'Direction', consensus: 'Direction', higher_conflict: 'bool') -> 'Direction':
        if higher_conflict:
            return Direction.NEUTRAL
        if trigger != Direction.NEUTRAL:
            if consensus != Direction.NEUTRAL and consensus != trigger:
                return Direction.NEUTRAL
            return trigger
        return consensus

    def _auxiliary_5m(self, frame: 'pd.DataFrame | None', base_close_time: 'int', event_time: 'int | None') -> 'dict[str, Any] | None':
        if frame is None:
            return
        visible = self._closed_visible(frame, base_close_time, event_time)
        if visible.empty:
            return
        trend = self._trend(ema(visible['close'], 20).iloc[-1], ema(visible['close'], 60).iloc[-1])
        return {'close_time': int(visible['close_time'].iloc[-1]), 'direction': (trend or {'direction': Direction.NEUTRAL.value})['direction'], 'ema20': (trend or {}).get('ema20'), 'ema60': (trend or {}).get('ema60')}

    @staticmethod
    def _severity(score: 'float') -> 'Severity':
        if score >= 85:
            return Severity.EXTREME
        if score >= 65:
            return Severity.HIGH
        if score >= 45:
            return Severity.MEDIUM
        return Severity.LOW

    def _apply_cooldown(self, candidates: 'list[Alert]') -> 'list[Alert]':
        emitted = []
        cooldown_ms = self.cooldown_minutes * 60000
        for alert in candidates:
            previous = self._cooldowns.get(alert.dedupe_key)
            if previous is not None:
                previous_time, previous_severity = previous
                within_cooldown = alert.created_at - previous_time < cooldown_ms
                if within_cooldown:
                    if alert.severity <= previous_severity:
                        continue
            self._cooldowns[alert.dedupe_key] = alert.created_at, alert.severity
            emitted.append(alert)
        return emitted


__all__ = ['AlertEngine']
