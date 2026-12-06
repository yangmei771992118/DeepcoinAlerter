'''基于爱交易历史 K 线的预判回测：逐根滚动，只用当时可见的已收盘数据。'''
from __future__ import annotations
import math
from dataclasses import dataclass, field

from PySide6.QtCore import QThread, Signal

from app.core.models import Direction
from app.integration.aitrade_client import AITRADE_TIMEFRAMES, AitradeClient, candles_to_frame
from app.integration.predictor import analyze

CONTEXT_TIMEFRAMES = ('1h', '4h', '1d')
HORIZON_BARS = 4


def _effective_threshold(atr_pct: 'float | None') -> 'float':
    if atr_pct is None:
        return 0.1
    try:
        value = float(atr_pct)
    except (TypeError, ValueError):
        return 0.1
    if not math.isfinite(value) or value <= 0:
        return 0.1
    return max(0.1, min(2.0, value * 100.0 * 0.25))


@dataclass
class BacktestResult:
    symbol: str
    timeframe: str
    bars: int
    signals: int = 0
    settled: int = 0
    hits: int = 0
    misses: int = 0
    pending: int = 0
    effective_hits: int = 0
    long: 'dict[str, int]' = field(default_factory=lambda: {'signals': 0, 'settled': 0, 'hits': 0})
    short: 'dict[str, int]' = field(default_factory=lambda: {'signals': 0, 'settled': 0, 'hits': 0})


class AitradeBacktestWorker(QThread):
    progress = Signal(int, str)
    finished_with = Signal(object)
    error_occurred = Signal(str)

    def __init__(self, symbol: 'str', timeframe: 'str', limit: 'int' = 400, parent=None) -> 'None':
        super().__init__(parent)
        self.symbol = symbol.strip()
        self.timeframe = timeframe
        self.limit = max(80, min(400, int(limit)))

    def _load_frames(self) -> 'dict':
        client = AitradeClient('')
        frames = {}
        try:
            timeframes = [self.timeframe] + [item for item in CONTEXT_TIMEFRAMES if item != self.timeframe]
            for item in timeframes:
                candles = client.candles_until_last(self.symbol, item, self.limit)
                if len(candles) < 2:
                    if item == self.timeframe:
                        raise ValueError(f'{item} 历史 K 线不足')
                    continue
                frames[item] = candles_to_frame(candles[:-1], AITRADE_TIMEFRAMES[item])
        finally:
            client.close()
        return frames

    def run(self) -> 'None':
        try:
            frames = self._load_frames()
            primary = frames.get(self.timeframe)
            if primary is None or len(primary) < 80:
                raise ValueError('可用的已收盘 K 线不足 80 根，无法回测')
            period_ms = int(AITRADE_TIMEFRAMES[self.timeframe]) * 1000
            result = BacktestResult(self.symbol, self.timeframe, len(primary))
            signals = []
            last_direction = None
            total = len(primary) - 80
            for index in range(80, len(primary)):
                if self.isInterruptionRequested():
                    return
                primary_slice = primary.iloc[:index + 1]
                close_time = int(primary_slice.iloc[-1]['close_time'])
                step_frames = {self.timeframe: primary_slice}
                for item, frame in frames.items():
                    if item == self.timeframe:
                        continue
                    sliced = frame[frame['close_time'] <= close_time]
                    if len(sliced) >= 30:
                        step_frames[item] = sliced
                prediction = analyze(self.symbol, step_frames, self.timeframe)
                if prediction is not None:
                    direction = prediction.direction
                    if getattr(prediction, 'tentative', False):
                        last_direction = None
                    elif direction == Direction.NEUTRAL:
                        last_direction = None
                    elif direction != last_direction:
                        signal = {
                            'direction': direction,
                            'bar_time': int(prediction.bar_time),
                            'price': float(prediction.price),
                            'atr_pct': float(prediction.atr_pct),
                            'stop_loss': float(prediction.stop_loss),
                            'take_profit': float(prediction.take_profit),
                        }
                        signals.append(signal)
                        result.signals += 1
                        result.long['signals'] += 1 if direction == Direction.LONG else 0
                        result.short['signals'] += 1 if direction == Direction.SHORT else 0
                        last_direction = direction
                if index % 20 == 0:
                    percent = int((index - 80) / max(1, total) * 100)
                    self.progress.emit(percent, f'已回测 {index + 1}/{len(primary)} 根')

            bars = {int(row['open_time']): {'high': float(row['high']), 'low': float(row['low']), 'close': float(row['close'])} for _, row in primary.iterrows()}
            bar_keys = sorted(bars)
            for signal in signals:
                due = signal['bar_time'] + HORIZON_BARS * period_ms
                bar = bars.get(due)
                settle_open = due
                if bar is None:
                    later = [key for key in bar_keys if key >= due]
                    if later:
                        settle_open = later[0]
                        bar = bars[settle_open]
                if bar is None or settle_open - due > 20 * period_ms:
                    result.pending += 1
                    continue
                result.settled += 1
                direction = signal['direction']
                entry = float(signal['price'])
                stop = float(signal.get('stop_loss') or 0.0)
                take = float(signal.get('take_profit') or 0.0)
                bar_time = int(signal['bar_time'])
                outcome_price = float(bar['close'])
                hit = False
                path_resolved = False
                # 有止损止盈时按持有期路径判定：先触止损记未中、先触止盈记命中，
                # 同一根内止损优先（保守）；无价位的旧/非确认信号回退收盘价口径。
                if entry > 0 and stop > 0 and take > 0:
                    held = [key for key in bar_keys if bar_time < key <= due]
                    for key in held:
                        hb = bars[key]
                        high, low = float(hb['high']), float(hb['low'])
                        if direction == Direction.LONG:
                            if low <= stop:
                                hit = False; path_resolved = True; outcome_price = stop; break
                            if high >= take:
                                hit = True; path_resolved = True; outcome_price = take; break
                        else:
                            if high >= stop:
                                hit = False; path_resolved = True; outcome_price = stop; break
                            if low <= take:
                                hit = True; path_resolved = True; outcome_price = take; break
                if not path_resolved:
                    close = float(bar['close'])
                    hit = close > entry if direction == Direction.LONG else close < entry
                    outcome_price = close
                side = result.long if direction == Direction.LONG else result.short
                side['settled'] += 1
                if hit:
                    result.hits += 1
                    side['hits'] += 1
                    if abs(outcome_price / entry - 1.0) * 100 >= _effective_threshold(signal['atr_pct']):
                        result.effective_hits += 1
                else:
                    result.misses += 1
            self.progress.emit(100, '回测完成')
            self.finished_with.emit(result)
        except Exception as exc:
            self.error_occurred.emit(str(exc))
