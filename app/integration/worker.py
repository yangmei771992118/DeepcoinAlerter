'''爱交易多品种行情轮询线程：先拉历史，再增量更新，输出预判与大幅波动预警。

预判方向翻转会写入本地记录，并按 4 根主周期 K 线后自动结算命中/未中；
波动预警支持每品种独立窗口/阈值、ATR 自适应、免打扰时段与冷却。
'''
from __future__ import annotations
import math
import time
from collections import deque
from datetime import datetime
import pandas as pd
from PySide6.QtCore import QThread, Signal
from app.analysis.atr_channels import compute_channels, levels_from_params, normalize_params
from app.core.formatting import format_price
from app.core.models import Direction, now_ms
from app.integration.aitrade_client import AITRADE_TIMEFRAMES, AitradeClient, candles_to_frame
from app.integration.predictor import FORECAST_HORIZONS, LONG_FORECAST_HORIZONS, analyze, confidence_text, empirical_forecast, forecast_direction_weak, squeeze_state, touch_probabilities, volatility_outlook, wilson_interval

CONTEXT_TIMEFRAMES = ('1h', '4h', '1d')
_FULL_REFRESH_SECONDS = 60.0
_MAX_BARS = 900
_PREDICT_HORIZON_BARS = 4
_SETTLE_MAX_LATE_BARS = 20
_EFFECTIVE_HIT_PCT = 0.1
_EFFECTIVE_ATR_MULT = 0.25
_EFFECTIVE_MAX_PCT = 2.0
_PROXIMITY_ATR = 0.6
_PROXIMITY_MIN_PCT = 0.0015
_PROXIMITY_PROB = 0.55
_PROXIMITY_COOLDOWN = 600.0
_SQUEEZE_COOLDOWN = 1800.0
_VOLUME_COOLDOWN = 900.0
_HEALTH_CACHE_SECONDS = 60.0
_DRIFT_SETTLED_MIN = 60
_STREAM_FAST_SECONDS = 2.0
_INCREMENTAL_MIN_SECONDS = 4.0
_5M_INCREMENTAL_MIN_SECONDS = 15.0
_TICK_MAX_AGE_MS = 5000
_TICK_MAX_DEVIATION = 0.05
_FORECAST_CACHE_BARS = 4000
_ALERT_RATE_WINDOW = 60.0


def _effective_threshold_pct(event: 'dict') -> 'float':
    '''有效命中阈值：至少 0.1%，高波动品种按 0.25×信号 ATR 自适应。'''
    atr = event.get('atr_pct')
    if atr is None:
        return _EFFECTIVE_HIT_PCT
    try:
        value = float(atr)
    except (TypeError, ValueError):
        return _EFFECTIVE_HIT_PCT
    if not math.isfinite(value) or value <= 0:
        return _EFFECTIVE_HIT_PCT
    return max(_EFFECTIVE_HIT_PCT, min(_EFFECTIVE_MAX_PCT, value * 100.0 * _EFFECTIVE_ATR_MULT))


def _valid_candle(candle: 'dict', reference_close: 'float | None' = None) -> 'bool':
    '''过滤 0/负值、高低价矛盾等脏数据；增量数据再检查相对最新价是否异常跳变。'''
    try:
        ts = int(candle['ts'])
        open_price = float(candle['open'])
        high = float(candle['high'])
        low = float(candle['low'])
        close = float(candle['close'])
    except (KeyError, TypeError, ValueError):
        return False
    if ts <= 0 or min(open_price, high, low, close) <= 0:
        return False
    if not all(math.isfinite(item) for item in (open_price, high, low, close)):
        return False
    if high < max(open_price, close) or low > min(open_price, close):
        return False
    if reference_close and reference_close > 0:
        ratio = close / reference_close
        if ratio > 5.0 or ratio < 0.2:
            return False
    return True


def _closed_candles(items: 'list[tuple[int, dict]]', period_ms: 'int | None' = None, now_ms_value: 'int | None' = None) -> 'list[dict]':
    '''出现下一根 K 线后，上一根才算已收盘。

    默认始终排除最新一根（不依赖本地时钟，假设 feed 最后一根为未收盘线）。
    当传入 period_ms 与当前毫秒时间戳时，会校验最后一根是否已收盘：若 feed
    未返回未收盘线（最后一根 close_time 已过），则不再丢弃它，避免少算一根
    已收盘 K 线，从而减少预判与通道的延迟。
    '''
    if not items:
        return []
    candles = [candle for _, candle in items]
    if period_ms is not None and now_ms_value is not None:
        last_close_ms = int(items[-1][0]) * 1000 + int(period_ms)
        if last_close_ms <= now_ms_value:
            return candles
    if len(candles) < 2:
        return []
    return candles[:-1]


class _SymbolState:

    __slots__ = ('raw', 'raw5m', 'last_alert', 'last_full', 'last_incremental', 'last_alert_direction', 'last_alert_magnitude', 'last_forecast_bar', 'early_times', 'squeeze_active', 'channel_bar_time', 'last_5m_incremental')

    def __init__(self, timeframes: 'list[str]') -> 'None':
        self.raw: 'dict[str, dict[int, dict]]' = {item: {} for item in timeframes}
        self.raw5m: 'dict[int, dict]' = {}
        self.last_alert = 0.0
        self.last_full = 0.0
        self.last_incremental = 0.0
        self.last_alert_direction = ''
        self.last_alert_magnitude = 0.0
        self.last_forecast_bar = 0
        self.early_times: 'dict[str, float]' = {}
        self.squeeze_active = False
        self.channel_bar_time = 0
        self.last_5m_incremental = 0.0


def _minutes_of_day(text: 'str') -> 'int | None':
    try:
        hour, minute = str(text).strip().split(':')[:2]
        return int(hour) * 60 + int(minute)
    except (ValueError, AttributeError):
        return None


class AitradeWorker(QThread):
    snapshot_ready = Signal(object)
    volatility_alert = Signal(object)
    health_changed = Signal(bool, str)
    error_occurred = Signal(str)

    def __init__(self, token: 'str', symbols: 'list[str]', timeframe: 'str' = '15m', poll_seconds: 'float' = 5.0, history_limit: 'int' = 400, move_threshold_pct: 'float' = 1.0, move_window_minutes: 'float' = 5.0, cooldown_seconds: 'float' = 120.0, store=None, symbol_configs: 'dict | None' = None, quiet_range: 'tuple[str, str] | None' = None, min_confidence: 'float' = 50.0, sound_enabled: 'bool' = True, stream=None, sound_categories: 'dict | None' = None, max_alerts_per_minute: 'int' = 8, parent=None, channel_params: 'dict | None' = None, channels_enabled: 'bool' = True) -> 'None':
        super().__init__(parent)
        self.token = token
        self.symbols = list(dict.fromkeys(item.strip() for item in symbols if item.strip()))
        self.timeframe = timeframe
        self.poll_seconds = max(2.0, float(poll_seconds))
        self.history_limit = max(80, int(history_limit))
        self.move_threshold_pct = max(0.05, float(move_threshold_pct))
        self.move_window_seconds = max(30.0, float(move_window_minutes) * 60.0)
        self.cooldown_seconds = max(10.0, float(cooldown_seconds))
        self.store = store
        self.symbol_configs = dict(symbol_configs or {})
        self.quiet_range = quiet_range
        self.min_confidence = max(0.0, min(100.0, float(min_confidence)))
        self.sound_enabled = bool(sound_enabled)
        self.stream = stream
        self.sound_categories = {key: bool(value) for key, value in (sound_categories or {'volatility': True, 'proximity': True, 'squeeze': True, 'volume': False, 'channel': True}).items()}
        self.channel_params = normalize_params(channel_params)
        self.channels_enabled = bool(channels_enabled)
        self.max_alerts_per_minute = max(1, int(max_alerts_per_minute))
        self._last_direction: 'dict[str, Direction]' = {}
        self._pending: 'dict[str, list[dict]]' = {}
        self._forecast_pending: 'list[dict]' = []
        self._health_cache: 'dict[str, tuple[float, dict]]' = {}
        self._calibration_cache: 'dict[tuple, tuple]' = {}
        self._probability_cache: 'tuple[float, dict]' = (0.0, {})
        self._alert_times: 'deque[float]' = deque()
        self._running = True

    def stop(self) -> 'None':
        self._running = False
        self.requestInterruption()

    def set_sound_enabled(self, enabled: 'bool') -> 'None':
        self.sound_enabled = bool(enabled)

    def set_sound_categories(self, values: 'dict') -> 'None':
        for key, value in dict(values or {}).items():
            self.sound_categories[str(key)] = bool(value)

    def set_channel_params(self, values: 'dict') -> 'None':
        self.channel_params = normalize_params(values)

    def set_channels_enabled(self, enabled: 'bool') -> 'None':
        '''关闭 ATR 通道显示时，后台也不再生成本类警报。'''
        self.channels_enabled = bool(enabled)

    def set_alert_rate_limit(self, value: 'int') -> 'None':
        self.max_alerts_per_minute = max(1, int(value))

    def set_min_confidence(self, value: 'float') -> 'None':
        self.min_confidence = max(0.0, min(100.0, float(value)))

    def set_default_move(self, window_minutes: 'float', threshold_pct: 'float', cooldown_seconds: 'float') -> 'None':
        self.move_window_seconds = max(30.0, float(window_minutes) * 60.0)
        self.move_threshold_pct = max(0.05, float(threshold_pct))
        self.cooldown_seconds = max(10.0, float(cooldown_seconds))

    def set_symbol_configs(self, configs: 'dict') -> 'None':
        self.symbol_configs = dict(configs or {})

    def set_quiet(self, quiet_range: 'tuple[str, str] | None') -> 'None':
        self.quiet_range = quiet_range

    def _config(self, symbol: 'str') -> 'dict':
        config = self.symbol_configs.get(symbol)
        return config if isinstance(config, dict) else {}

    def _load_cached_5m(self, symbol: 'str') -> 'dict[int, dict]':
        '''读取本地 5m K 线缓存，用于把经验分布样本拉长到 24 小时级别。'''
        if self.store is None:
            return {}
        try:
            candles = self.store.load_raw_candles(symbol, '5m', _FORECAST_CACHE_BARS)
        except Exception as exc:
            self.error_occurred.emit(f'{symbol}: 读取 5m 缓存失败 {exc}')
            return {}
        return {int(candle['ts']): candle for candle in candles if _valid_candle(candle)}

    def _save_cached_5m(self, symbol: 'str', candles: 'list[dict]') -> 'None':
        if self.store is None or not candles:
            return
        try:
            self.store.upsert_raw_candles(symbol, '5m', [candle for candle in candles if _valid_candle(candle)])
        except Exception as exc:
            self.error_occurred.emit(f'{symbol}: 写入 5m 缓存失败 {exc}')

    def _sound_enabled_for(self, symbol: 'str', category: 'str' = 'volatility') -> 'bool':
        '''全局声音开关优先；再看该品类开关与单品种静音。'''
        return self.sound_enabled and bool(self.sound_categories.get(category, True)) and bool(self._config(symbol).get('sound', True))

    def _effective_window_minutes(self, requested_minutes: 'float') -> 'float':
        '''统计窗口不能小于当前 K 线周期，否则“近 N 分钟”会实际覆盖整根 K 线。'''
        period_minutes = float(AITRADE_TIMEFRAMES[self.timeframe]) / 60.0
        return max(1.0, float(requested_minutes), period_minutes)

    def _effective_threshold_pct(self, configured_pct: 'float', atr_pct: 'float', window_minutes: 'float', adaptive: 'bool') -> 'float':
        if not adaptive:
            return max(0.2, float(configured_pct))
        bar_seconds = float(AITRADE_TIMEFRAMES[self.timeframe])
        bars = max(1e-6, float(window_minutes) * 60.0 / bar_seconds)
        expected_pct = max(0.0, float(atr_pct)) * 100.0 * math.sqrt(bars)
        return max(0.2, min(10.0, max(float(configured_pct), expected_pct * 1.5)))

    def _in_quiet_hours(self) -> 'bool':
        if not self.quiet_range:
            return False
        start = _minutes_of_day(self.quiet_range[0])
        end = _minutes_of_day(self.quiet_range[1])
        if start is None or end is None or start == end:
            return False
        current = datetime.now()
        now = current.hour * 60 + current.minute
        if start < end:
            return start <= now < end
        return now >= start or now < end

    def _model_health(self, symbol: 'str') -> 'dict':
        '''每 60 秒读取一次该品种的模型体检结果，找出误差明显上升的预测周期。'''
        if self.store is None:
            return {}
        now = time.monotonic()
        cached_time, cached = self._health_cache.get(symbol, (0.0, {}))
        if cached_time and now - cached_time < _HEALTH_CACHE_SECONDS:
            return cached
        degraded: 'dict[int, dict]' = {}
        try:
            health = self.store.forecast_health(7, symbol=symbol)
            for horizon, summary in (health.get('horizons') or {}).items():
                settled = int(summary.get('settled') or 0)
                recent = float(summary.get('recent_mae') or 0.0)
                previous = float(summary.get('previous_mae') or 0.0)
                if settled >= _DRIFT_SETTLED_MIN and previous > 0 and recent > previous * 1.15 + 0.02:
                    degraded[int(horizon)] = {'recent': recent, 'previous': previous}
        except Exception as exc:
            self.error_occurred.emit(f'读取模型体检数据失败：{exc}')
            degraded = cached
        self._health_cache[symbol] = (now, degraded)
        return degraded

    @staticmethod
    def _refresh_direction(item: 'dict') -> 'None':
        '''概率被校准或漂移收缩后，重新标记弱方向，避免界面继续显示旧标签。'''
        range_only = bool(item.get('range_only'))
        weak = forecast_direction_weak(item.get('prob_up'), range_only)
        item['weak_direction'] = weak
        item['direction_uncertain'] = bool(range_only or weak)

    def _apply_degradation(self, projections: 'dict', symbol: 'str') -> 'dict':
        '''漂移周期把上涨概率向 50% 收缩，并在预测单元格标注，避免模型失效还给强提示。'''
        degraded = self._model_health(symbol)
        if not degraded:
            return {'degraded': [], 'note': ''}
        for horizon in degraded:
            item = projections.get(horizon)
            if isinstance(item, dict) and item.get('status') == 'ok':
                prob = float(item.get('prob_up') or 0.5)
                item['prob_up'] = max(0.05, min(0.95, 0.5 + (prob - 0.5) * 0.5))
                item['degraded'] = True
                self._refresh_direction(item)
        return {'degraded': sorted(degraded), 'note': '近期误差上升，概率已向 50% 收缩'}

    def _probability_curve(self) -> 'dict':
        '''每 5 分钟读取一次“预测概率分桶 → 实际上涨比例”的校准曲线。'''
        if self.store is None:
            return {}
        now = time.monotonic()
        cached_time, cached = self._probability_cache
        if cached_time and now - cached_time < 300.0:
            return cached
        curve: 'dict[tuple[int, int], float]' = {}
        try:
            for row in self.store.probability_calibration(14):
                if int(row.get('samples') or 0) >= 30:
                    curve[(int(row['horizon_minutes']), int(row['bucket']))] = float(row['actual'])
        except Exception as exc:
            self.error_occurred.emit(f'读取概率校准数据失败：{exc}')
            curve = cached
        self._probability_cache = (now, curve)
        return curve

    def _apply_probability_calibration(self, projections: 'dict') -> 'None':
        '''样本充足时，用分桶实际命中率替换原始上涨概率，并保留原值供体检页核对。'''
        curve = self._probability_curve()
        if not curve:
            return
        for horizon, item in projections.items():
            if not isinstance(horizon, int) or not isinstance(item, dict) or item.get('status') != 'ok':
                continue
            prob = max(0.0, min(1.0, float(item.get('prob_up') or 0.5)))
            actual = curve.get((horizon, min(9, max(0, int(prob * 10)))))
            if actual is None:
                continue
            item['prob_raw'] = prob
            item['prob_up'] = max(0.05, min(0.95, 0.5 + (actual - 0.5) * 0.9))
            item['prob_calibrated'] = True
            self._refresh_direction(item)

    def _latency_payload(self, display_frame, tick: 'dict') -> 'dict':
        result = {'bar_age_ms': 0, 'tick_age_ms': 0}
        if display_frame is not None and not display_frame.empty:
            result['bar_age_ms'] = max(0, now_ms() - int(display_frame.iloc[-1]['open_time']))
        if tick.get('price') and tick.get('ts'):
            result['tick_age_ms'] = max(0, now_ms() - int(tick['ts']))
        return result

    @staticmethod
    def _latency_text(latency: 'dict | None') -> 'str':
        if not latency:
            return ''
        bar_age = float(latency.get('bar_age_ms') or 0.0)
        tick_age = float(latency.get('tick_age_ms') or 0.0)
        text = f'；最新K线开盘至今 {bar_age / 1000:.0f}s'
        if tick_age:
            text += f' / 盘口延迟 {tick_age / 1000:.1f}s'
        return text

    def _alert_allowed(self) -> 'bool':
        '''全局每分钟提醒条数上限，超出部分只写入记录、不弹提示。'''
        now = time.monotonic()
        while self._alert_times and now - self._alert_times[0] > _ALERT_RATE_WINDOW:
            self._alert_times.popleft()
        return len(self._alert_times) < self.max_alerts_per_minute

    def _channel_alert(self, state: '_SymbolState', symbol: 'str', frame, latency: 'dict | None' = None) -> 'dict | None':
        '''三档 ATR 通道：仅在多级共振或共振翻转时提醒，且每根已收盘 K 线最多一次。'''
        if not self.channels_enabled:
            state.channel_bar_time = 0
            return None
        if frame is None or len(frame) < 60:
            return None
        last_bar = int(frame['open_time'].iloc[-1])
        if state.channel_bar_time <= 0:
            state.channel_bar_time = last_bar
            return None
        if last_bar <= state.channel_bar_time:
            return None
        state.channel_bar_time = last_bar
        data = compute_channels(frame, touch_atr=self.channel_params['touch'],
                                rearm_atr=self.channel_params['rearm'],
                                resonance_count=self.channel_params['count'],
                                resonance_window=self.channel_params['window'],
                                levels=levels_from_params(self.channel_params))
        levels = data.get('levels') or []
        resonance = data.get('resonance') or {}
        if not levels or not resonance:
            return None
        index = int(data['length']) - 1
        short = symbol.split(':')[-1]
        price = float(frame['close'].iloc[-1])
        bull_names = [group['name'] for group in levels if group['direction'][index] == 1]
        bear_names = [group['name'] for group in levels if group['direction'][index] == -1]
        common = {'symbol': symbol, 'timeframe': self.timeframe, 'price': price, 'category': 'channel',
                  'window_minutes': 0, 'start_price': price, 'change_pct': 0.0, 'abs_change': 0.0,
                  'threshold_pct': 0.0, 'actionable': True, 'quiet': self._in_quiet_hours(),
                  'sound': self._sound_enabled_for(symbol, 'channel'), 'latency': dict(latency or {})}
        note = '；仅基于已收盘K线，不构成入场信号'
        if resonance['bull'][index]:
            return {**common, 'direction': 'up', 'title': f'{short} ATR共振翻多',
                    'message': f"{short} ATR通道共振翻多：{len(bull_names)} 档同向（{'/'.join(bull_names) or '—'}），关注回踩 {format_price(price)} 附近的确认{note}"}
        if resonance['bear'][index]:
            return {**common, 'direction': 'down', 'title': f'{short} ATR共振翻空',
                    'message': f"{short} ATR通道共振翻空：{len(bear_names)} 档同向（{'/'.join(bear_names) or '—'}），反抽不过再顺势观察{note}"}
        if resonance['support'][index]:
            level_price = float(resonance['support_price'][index])
            return {**common, 'direction': 'up', 'title': f'{short} ATR共振支撑 {format_price(level_price)}',
                    'message': f"{short} 多级共振支撑：{len(bull_names)} 档同向（{'/'.join(bull_names)}），最低触及 {format_price(level_price)} 且收盘未跌破{note}"}
        if resonance['resistance'][index]:
            level_price = float(resonance['resistance_price'][index])
            return {**common, 'direction': 'down', 'title': f'{short} ATR共振压力 {format_price(level_price)}',
                    'message': f"{short} 多级共振压力：{len(bear_names)} 档同向（{'/'.join(bear_names)}），最高触及 {format_price(level_price)} 且收盘未突破{note}"}
        return None

    def _channel_summary(self, frame) -> 'list[dict]':
        '''卡片用摘要：三档通道当前有效防线与方向。'''
        if not self.channels_enabled:
            return []
        if frame is None or len(frame) < 60:
            return []
        data = compute_channels(frame, touch_atr=self.channel_params['touch'],
                                rearm_atr=self.channel_params['rearm'],
                                resonance_count=self.channel_params['count'],
                                resonance_window=self.channel_params['window'],
                                levels=levels_from_params(self.channel_params))
        levels = data.get('levels') or []
        if not levels:
            return []
        index = int(data['length']) - 1
        summary = []
        for group in levels:
            bullish = int(group['direction'][index]) == 1
            price = float(group['lower'][index] if bullish else group['upper'][index])
            if not math.isfinite(price):
                continue
            summary.append({'name': group['name'], 'direction': 'up' if bullish else 'down', 'price': price})
        return summary

    def _early_watch(self, state: '_SymbolState', symbol: 'str', prediction, analysis_frame, forecast_frame, live_price: 'float', orderbook: 'dict | None' = None, latency: 'dict | None' = None) -> 'tuple[dict, dict | None]':
        '''提前预警：临近关键位 > 波动压缩 > 量价异常；同一轮只发一条。'''
        now = time.monotonic()

        def ready(key: 'str', cooldown: 'float') -> 'bool':
            return now - state.early_times.get(key, 0.0) >= cooldown

        atr_pct = float(getattr(prediction, 'atr_pct', 0.0) or 0.0)
        if live_price <= 0:
            return {}, None
        up_dist = float(prediction.resistance) / live_price - 1.0
        down_dist = 1.0 - float(prediction.support) / live_price
        near_gap = max(_PROXIMITY_MIN_PCT, atr_pct * _PROXIMITY_ATR)
        near_up = 0.0 <= up_dist <= near_gap
        near_down = 0.0 <= down_dist <= near_gap
        squeeze = squeeze_state(analysis_frame)
        touch = {}
        if (near_up or near_down or squeeze.get('squeezed')) and forecast_frame is not None and len(forecast_frame) >= 60:
            touch = touch_probabilities(forecast_frame, max(0.0, up_dist), max(0.0, down_dist), '5m', 10)
        proximity = {'up_distance': up_dist, 'down_distance': down_dist, 'near_up': near_up, 'near_down': near_down, 'gap_atr': _PROXIMITY_ATR, 'touch': touch, 'squeeze': squeeze}
        short = symbol.split(':')[-1]
        book = orderbook or {}
        book_ready = bool(book.get('price')) and now_ms() - int(book.get('ts') or 0) <= _TICK_MAX_AGE_MS
        streak = int(book.get('imbalance_streak') or 0)
        # 盘口失衡连续 2 次同向才计入，幅度取最近 3 次均值，减少单次抖动误判。
        book_imbalance = float(book.get('imbalance_avg') or 0.0) if book_ready and streak >= 2 else 0.0
        flow_imbalance = float(book.get('flow_imbalance') or 0.0) if book_ready else 0.0
        book_bias = max(-1.0, min(1.0, book_imbalance * 0.5 + flow_imbalance * 0.5)) if book_ready else 0.0
        up_prob = float(touch.get('up_prob') or 0.0) if touch.get('status') == 'ok' else 0.0
        down_prob = float(touch.get('down_prob') or 0.0) if touch.get('status') == 'ok' else 0.0
        up_score = max(0.0, min(1.0, up_prob + book_bias * 0.06))
        down_score = max(0.0, min(1.0, down_prob - book_bias * 0.06))
        proximity['book'] = {'bid': float(book.get('bid') or 0.0), 'ask': float(book.get('ask') or 0.0), 'imbalance': book_imbalance, 'imbalance_streak': streak, 'flow_imbalance': flow_imbalance, 'spread_bps': float(book.get('spread_bps') or 0.0), 'bid_volume': float(book.get('bid_volume') or 0.0), 'ask_volume': float(book.get('ask_volume') or 0.0)} if book_ready else {}

        def book_note(up_side: 'bool') -> 'str':
            if not book_ready:
                return ''
            if up_side and book_bias > 0.1:
                return f'；盘口偏多（失衡 {book_bias:+.0%}，连续 {streak} 次）'
            if up_side and book_bias < -0.1:
                return f'；盘口偏空（失衡 {book_bias:+.0%}），突破需谨慎'
            if not up_side and book_bias < -0.1:
                return f'；盘口偏空（失衡 {book_bias:+.0%}，连续 {streak} 次）'
            if not up_side and book_bias > 0.1:
                return f'；盘口偏多（失衡 {book_bias:+.0%}），跌破需谨慎'
            return ''
        latency_note = self._latency_text(latency)
        common = {'symbol': symbol, 'timeframe': self.timeframe, 'price': live_price, 'atr_pct': atr_pct, 'sound': self._sound_enabled_for(symbol, 'proximity'), 'actionable': True, 'quiet': self._in_quiet_hours(), 'latency': dict(latency or {})}
        if touch.get('status') == 'ok' and near_up and up_score >= _PROXIMITY_PROB and ready('proximity:up', _PROXIMITY_COOLDOWN):
            state.early_times['proximity:up'] = now
            return proximity, {**common, 'category': 'proximity', 'window_minutes': 10, 'direction': 'up', 'start_price': float(prediction.resistance), 'abs_change': abs(float(prediction.resistance) - live_price), 'change_pct': up_dist, 'threshold_pct': up_dist * 100, 'title': f'{short} 临近阻力 {format_price(prediction.resistance)}', 'message': f'{short} 临近阻力 {format_price(prediction.resistance)}（距现价 {up_dist:.2%}，约 {up_dist / atr_pct:.2f} ATR），未来10分钟触及概率 {up_prob:.0%}{book_note(True)}{latency_note}；上破后等回踩确认再顺势参与'}
        if touch.get('status') == 'ok' and near_down and down_score >= _PROXIMITY_PROB and ready('proximity:down', _PROXIMITY_COOLDOWN):
            state.early_times['proximity:down'] = now
            return proximity, {**common, 'category': 'proximity', 'window_minutes': 10, 'direction': 'down', 'start_price': float(prediction.support), 'abs_change': abs(live_price - float(prediction.support)), 'change_pct': -down_dist, 'threshold_pct': down_dist * 100, 'title': f'{short} 临近支撑 {format_price(prediction.support)}', 'message': f'{short} 临近支撑 {format_price(prediction.support)}（距现价 {down_dist:.2%}，约 {down_dist / atr_pct:.2f} ATR），未来10分钟触及概率 {down_prob:.0%}{book_note(False)}{latency_note}；跌破后等反抽不过再顺势参与'}
        if not squeeze.get('squeezed'):
            state.squeeze_active = False
        elif not state.squeeze_active and ready('squeeze', _SQUEEZE_COOLDOWN):
            state.squeeze_active = True
            state.early_times['squeeze'] = now
            direction = 'up' if up_score >= down_score else 'down'
            probability_note = f'，10分钟触及阻力/支撑概率 {up_prob:.0%}/{down_prob:.0%}' if touch.get('status') == 'ok' else ''
            return proximity, {**common, 'category': 'squeeze', 'sound': self._sound_enabled_for(symbol, 'squeeze'), 'window_minutes': 15, 'direction': direction, 'start_price': live_price, 'abs_change': 0.0, 'change_pct': 0.0, 'threshold_pct': 0.0, 'title': f'{short} 波动压缩，可能扩张', 'message': f"{short} 波动压缩：布林带宽处于近120根最低 {float(squeeze.get('percentile') or 0):.0%} 分位，连续 {int(squeeze.get('bars') or 0)} 根{probability_note}{latency_note}；压缩后方向未定，等突破方向确认再参与"}
        read = next((item for item in (getattr(prediction, 'reads', []) or []) if item.timeframe == prediction.timeframe), None)
        if read is not None and read.volume_z is not None and analysis_frame is not None and len(analysis_frame) >= 4:
            volume_z = float(read.volume_z)
            closes = pd.to_numeric(analysis_frame['close'], errors='coerce').tail(4).to_numpy(dtype=float)
            change3 = float(closes[-1] / closes[0] - 1.0) if closes[0] > 0 else 0.0
            volume_alert = None
            if read.breakout == 1 and volume_z < -0.5:
                volume_alert = ('volume:up', 'up', f'{short} 缩量创新高（量能 z={volume_z:+.1f}），上涨动能不足，警惕假突破')
            elif read.breakout == -1 and volume_z < -0.5:
                volume_alert = ('volume:down', 'down', f'{short} 缩量创新低（量能 z={volume_z:+.1f}），下跌动能不足，警惕假破位')
            elif volume_z >= 2.0 and abs(change3) < atr_pct * 0.2:
                direction = 'up' if change3 >= 0 else 'down'
                volume_alert = (f'volume:stall:{direction}', direction, f'{short} 放量滞{"涨" if direction == "up" else "跌"}（量能 z={volume_z:+.1f}，近3根仅 {change3:+.2%}），多空分歧加大')
            if volume_alert is not None and ready(volume_alert[0], _VOLUME_COOLDOWN):
                state.early_times[volume_alert[0]] = now
                return proximity, {**common, 'category': 'volume', 'window_minutes': 15, 'direction': volume_alert[1], 'start_price': live_price, 'abs_change': abs(change3) * live_price, 'change_pct': change3, 'threshold_pct': 0.0, 'actionable': False, 'sound': False, 'title': f'{short} 量价异常', 'message': volume_alert[2] + latency_note + '；仅记录，不响铃'}
        return proximity, None

    def _window_move(self, display_frame, price: 'float', window_seconds: 'float') -> 'dict':
        '''表格/阈值列用的实时窗口涨跌读数：从窗口极值到现价的最大变动。'''
        if display_frame is None or display_frame.empty:
            return {}
        window = display_frame[display_frame['close_time'] > now_ms() - int(max(30.0, window_seconds) * 1000)]
        if window.empty:
            return {}
        high = float(window['high'].max())
        low = float(window['low'].min())
        high = max(high, price)
        low = min(low, price)
        if high <= 0 or low <= 0:
            return {}
        up = price / low - 1.0
        down = price / high - 1.0
        if up >= -down:
            pct = up
            start = low
            direction = 'up'
        else:
            pct = down
            start = high
            direction = 'down'
        return {'pct': pct, 'start_price': start, 'price': price, 'abs_change': abs(price - start), 'direction': direction}

    def _check_move(self, state: '_SymbolState', symbol: 'str', price: 'float', atr_pct: 'float', window_minutes: 'float', threshold_pct: 'float', sound: 'bool', display_frame, requested_minutes: 'float | None' = None, actionable: 'bool' = False, latency: 'dict | None' = None) -> 'dict | None':
        '''用窗口内 K 线的最高/最低价计算最大波动，避免轮询采样漏掉插针。

        只把“方向已确认”或“幅度明显超过触发线（1.5 倍）”的波动当作可执行提醒；
        其余仍记录为观察。冷却结束后若同方向且幅度没有继续放大 20%，不重复提醒。
        '''
        now = time.monotonic()
        if now - state.last_alert < self.cooldown_seconds:
            return None
        window_seconds = max(30.0, float(window_minutes) * 60.0)
        if display_frame is None or display_frame.empty:
            return None
        window_start = now_ms() - int(window_seconds * 1000)
        window = display_frame[display_frame['close_time'] > window_start]
        if window.empty:
            return None
        high = float(window['high'].max())
        low = float(window['low'].min())
        high = max(high, price)
        low = min(low, price)
        if high <= 0 or low <= 0:
            return None
        up = price / low - 1.0
        down = price / high - 1.0
        magnitude = max(up, -down)
        if magnitude * 100 < threshold_pct:
            return None
        direction_key = 'up' if up >= -down else 'down'
        if state.last_alert_direction == direction_key and magnitude < state.last_alert_magnitude * 1.2:
            return None
        state.last_alert = now
        state.last_alert_direction = direction_key
        state.last_alert_magnitude = magnitude
        minutes = max(1, round(window_seconds / 60))
        if direction_key == 'up':
            change = up
            direction = '上涨'
            start_price = low
            basis = f'自窗口低点 {format_price(low)}'
        else:
            change = down
            direction = '下跌'
            start_price = high
            basis = f'自窗口高点 {format_price(high)}'
        abs_change = abs(price - start_price)
        executable = bool(actionable) or magnitude * 100 >= threshold_pct * 1.5
        short_name = symbol.split(':')[-1]
        note = f'（受周期限制，按 {self.timeframe} K 线统计）' if requested_minutes and window_minutes > float(requested_minutes) + 1e-9 else ''
        return {'symbol': symbol, 'timeframe': self.timeframe, 'window_minutes': minutes, 'change_pct': change, 'price': price, 'start_price': start_price, 'abs_change': abs_change, 'atr_pct': atr_pct, 'threshold_pct': threshold_pct, 'sound': sound and executable, 'actionable': executable, 'quiet': self._in_quiet_hours(), 'direction': direction_key, 'latency': dict(latency or {}), 'title': f'{short_name} 近{minutes}分钟{direction} {abs(change):.2%}', 'message': f'{short_name} 近 {minutes} 分钟{direction} {abs(change):.2%}（变动 {format_price(abs_change)}，{format_price(start_price)} → {format_price(price)}）{note}；{basis}，窗口低 {format_price(low)} / 高 {format_price(high)}，触发线 {threshold_pct:.2f}%，{self.timeframe} ATR {atr_pct:.2%}' + self._latency_text(latency) + ('' if executable else '，方向未确认·仅观察')}

    def _record_prediction(self, symbol: 'str', prediction, period_ms: 'int') -> 'None':
        if getattr(prediction, 'tentative', False):
            self._last_direction[symbol] = None
            return
        direction = prediction.direction
        if direction == Direction.NEUTRAL:
            self._last_direction[symbol] = None
            return
        if self._last_direction.get(symbol) == direction:
            return
        if self.store is None:
            return
        bar_time = int(prediction.bar_time)
        if now_ms() - (bar_time + int(period_ms)) > int(period_ms) + 5000:
            prediction.warnings.append('行情数据已停滞，本次信号只展示、不记录')
            self._last_direction[symbol] = None
            return
        observed = prediction.confidence < self.min_confidence
        event = {'symbol': symbol, 'timeframe': self.timeframe, 'kind': 'predict', 'direction': direction.value, 'confidence': float(prediction.confidence), 'price': float(prediction.price), 'atr_pct': float(prediction.atr_pct), 'bar_time': bar_time, 'due_bar_time': bar_time + _PREDICT_HORIZON_BARS * int(period_ms), 'stance': prediction.stance, 'message': f'{direction.label} · 置信度 {confidence_text(prediction.confidence)} · {prediction.stance}' + ('（低置信观察）' if observed else ''), 'regime': prediction.regime, 'strength': prediction.strength, 'location': prediction.location, 'stop_loss': float(prediction.stop_loss), 'take_profit': float(prediction.take_profit), 'invalid_level': float(prediction.invalid_level), 'notified': 0 if observed else 1, 'created_at': now_ms()}
        try:
            event['id'] = self.store.save_aitrade_event(event)
        except Exception as exc:
            self.error_occurred.emit(f'{symbol}: 预判记录写入失败 {exc}')
            return
        self._last_direction[symbol] = direction
        self._pending.setdefault(symbol, []).append(event)

    def _settle(self, symbol: 'str', bars: 'dict[int, dict]', period_ms: 'int') -> 'None':
        '''按到期 K 线结算；若信号记录了止损/止盈，则优先按持有期路径判定。

        路径判定：从信号 bar 之后到到期 bar，逐根检查 high/low——先触止损（含失效位）
        记未中、先触止盈记命中；同一根内止损优先（保守，与回测假设一致）。未触发任何
        价位时，回退到期收盘价判定。止损/止盈缺失（旧数据或非突破确认信号）时完全沿用
        收盘价口径，保证历史统计与校准数据平滑过渡。
        '''
        items = self._pending.get(symbol)
        if not items or not bars:
            return
        keys = sorted(bars)
        remaining = []
        period = int(period_ms)
        for item in items:
            due = item.get('due_bar_time')
            if not due:
                remaining.append(item)
                continue
            target = int(due)
            bar = bars.get(target)
            settle_open = target
            if bar is None:
                later = [key for key in keys if key >= target]
                if later:
                    settle_open = later[0]
                    bar = bars[settle_open]
            if bar is None:
                remaining.append(item)
                continue
            direction = str(item.get('direction'))
            entry = float(item.get('price') or 0.0)
            stop = float(item.get('stop_loss') or 0.0)
            take = float(item.get('take_profit') or 0.0)
            bar_time = int(item.get('bar_time') or 0)
            outcome_price = float(bar['close'])
            hit = False
            path_resolved = False
            if entry > 0 and stop > 0 and take > 0 and bar_time > 0:
                held = [key for key in keys if bar_time < key <= target]
                for key in held:
                    hb = bars[key]
                    high = float(hb['high'])
                    low = float(hb['low'])
                    if direction == 'long':
                        if low <= stop:
                            hit = False
                            path_resolved = True
                            outcome_price = stop
                            break
                        if high >= take:
                            hit = True
                            path_resolved = True
                            outcome_price = take
                            break
                    elif direction == 'short':
                        if high >= stop:
                            hit = False
                            path_resolved = True
                            outcome_price = stop
                            break
                        if low <= take:
                            hit = True
                            path_resolved = True
                            outcome_price = take
                            break
            if not path_resolved:
                close = float(bar['close'])
                hit = close > entry if direction == 'long' else close < entry if direction == 'short' else False
                outcome_price = close
            late = settle_open - target
            outcome = 'void' if late > _SETTLE_MAX_LATE_BARS * period else 'hit' if hit else 'miss'
            effective = 0
            if outcome == 'hit' and entry > 0:
                effective = 1 if abs(outcome_price / entry - 1.0) * 100 >= _effective_threshold_pct(item) else 0
            if self.store is not None and item.get('id') is not None:
                try:
                    self.store.settle_aitrade_event(int(item['id']), outcome, outcome_price, effective)
                except Exception as exc:
                    self.error_occurred.emit(f'{symbol}: 预判结算写入失败 {exc}')
                    remaining.append(item)
        self._pending[symbol] = remaining

    def _record_forecast(self, state: '_SymbolState', symbol: 'str', projections: 'dict', forecast_items: 'list[tuple[int, float]]') -> 'None':
        '''每根已收盘 5m K 线最多记录一次；created_at 表示锚点收盘时间。'''
        if self.store is None or not forecast_items:
            return
        meta = projections.get('_meta') or {}
        if meta.get('status') != 'ok':
            return
        anchor_time = int(forecast_items[-1][0])
        anchor = float(forecast_items[-1][1])
        if anchor_time <= 0 or anchor <= 0 or state.last_forecast_bar >= anchor_time:
            return
        trend_value = meta.get('trend')
        vol_value = meta.get('vol_bucket')
        atr_value = meta.get('atr_pct')
        rows = []
        for minutes, item in projections.items():
            if not isinstance(minutes, int) or not isinstance(item, dict) or item.get('status') != 'ok':
                continue
            source_anchor = float(item.get('anchor') or 0.0)
            if source_anchor <= 0:
                continue
            ratio = anchor / source_anchor
            predicted = float(item['price']) * ratio
            low = float(item['low']) * ratio
            high = float(item['high']) * ratio
            if predicted <= 0 or low <= 0 or high <= 0:
                continue
            rows.append({'symbol': symbol, 'source_timeframe': str(item.get('fallback_timeframe') or meta.get('source') or self.timeframe), 'horizon_minutes': int(minutes), 'anchor': anchor, 'predicted': predicted, 'low': low, 'high': high, 'prob_up': float(item.get('prob_up') or 0.0), 'samples': int(item.get('samples') or 0), 'created_at': anchor_time, 'due_at': anchor_time + int(minutes) * 60000, 'trend': trend_value, 'vol_bucket': vol_value, 'atr_pct': atr_value})
        if not rows:
            return
        state.last_forecast_bar = anchor_time
        for row in rows:
            try:
                sample_id = self.store.save_forecast_sample(row)
                if not sample_id:
                    continue
                row['id'] = sample_id
                self._forecast_pending.append(row)
            except Exception as exc:
                self.error_occurred.emit(f'{symbol}: 预测样本写入失败 {exc}')

    def _settle_forecasts(self, symbol: 'str', closed_items: 'list[tuple[int, float]]') -> 'None':
        '''新样本只在目标收盘时刻精确结算；旧的非对齐待结算样本保留原口径。'''
        if self.store is None or not self._forecast_pending or not closed_items:
            return
        pending = [row for row in self._forecast_pending if row.get('symbol') == symbol]
        if not pending:
            return
        closes = {int(close_time): float(close) for close_time, close in closed_items}
        latest_time = max(closes)
        remaining = []
        for row in pending:
            due = int(row.get('due_at') or 0)
            aligned = due > 0 and due % 300000 == 0
            actual = closes.get(due) if aligned else None
            actual_time = due if actual is not None else 0
            if not aligned:
                for close_time, close in closed_items:
                    if close_time >= due:
                        actual = close
                        actual_time = int(close_time)
                        break
            if actual is None:
                if aligned and latest_time - due > 1800000:
                    try:
                        self.store.drop_forecast_sample(int(row['id']))
                    except Exception:
                        remaining.append(row)
                else:
                    remaining.append(row)
                continue
            if actual_time - due > 1800000:
                try:
                    self.store.drop_forecast_sample(int(row['id']))
                except Exception:
                    remaining.append(row)
                continue
            predicted = float(row.get('predicted') or 0.0)
            anchor = float(row.get('anchor') or 0.0)
            if predicted <= 0 or anchor <= 0:
                continue
            error_pct = abs(actual / predicted - 1.0) * 100.0
            if predicted > anchor:
                direction_hit = 1 if actual > anchor else 0
            elif predicted < anchor:
                direction_hit = 1 if actual < anchor else 0
            else:
                direction_hit = 0
            try:
                self.store.settle_forecast_sample(int(row['id']), actual, error_pct, direction_hit)
            except Exception as exc:
                self.error_occurred.emit(f'{symbol}: 预测结算写入失败 {exc}')
                remaining.append(row)
                continue
        settled_ids = {int(row['id']) for row in pending if row not in remaining}
        self._forecast_pending = [row for row in self._forecast_pending if int(row.get('id') or 0) not in settled_ids]

    def _calibrate(self, prediction) -> 'None':
        '''样本足够时用同形态历史命中率替换规则置信度，不足时标注“校准中”。'''
        prediction.raw_confidence = float(prediction.confidence)
        if prediction.direction == Direction.NEUTRAL or self.store is None:
            return
        key = (self.timeframe, prediction.direction.value, prediction.regime, prediction.strength)
        now = time.monotonic()
        cached = self._calibration_cache.get(key)
        if cached and now - cached[0] < 60.0:
            settled, hits = cached[1], cached[2]
        else:
            try:
                stats = self.store.aitrade_bucket_stats(*key)
            except Exception as exc:
                self.error_occurred.emit(f'读取置信度校准样本失败：{exc}')
                return
            settled, hits = int(stats['settled']), int(stats['hits'])
            self._calibration_cache[key] = (now, settled, hits)
        prediction.bucket_samples = settled
        prediction.bucket_hits = hits
        interval_low, interval_high = wilson_interval(hits, settled)
        prediction.confidence_interval_low = float(interval_low * 100.0) if interval_low is not None else 0.0
        prediction.confidence_interval_high = float(interval_high * 100.0) if interval_high is not None else 0.0
        if settled >= 30:
            calibrated = (hits + 5.0) / (settled + 10.0) * 100.0
            prediction.confidence = max(20.0, min(92.0, calibrated))
            prediction.calibrated = True
            position_note = '≤30% 可用资金' if prediction.confidence >= 70 else '≤20% 可用资金' if prediction.confidence >= 55 else '≤10% 可用资金'
            for index, line in enumerate(prediction.advice):
                if line.startswith('仓位：'):
                    prediction.advice[index] = f'仓位：置信度 {confidence_text(prediction.confidence)}（已按历史校准），建议占用 {position_note}，杠杆 ≤3x'
                    break
            prediction.reasons.append(f'置信度校准：同形态历史有效命中 {hits}/{settled}，贝叶斯平滑后约 {calibrated:.1f}%')
        else:
            prediction.reasons.append(f'置信度校准中：同形态已结算样本 {settled}/30，暂用规则分')

    def _load_state(self) -> 'None':
        if self.store is None:
            return
        try:
            for row in self.store.pending_aitrade_events():
                if str(row['symbol']) in self.symbols:
                    self._pending.setdefault(str(row['symbol']), []).append(row)
            self._forecast_pending = [row for row in self.store.pending_forecast_samples(limit=3000) if str(row.get('symbol')) in self.symbols]
            for symbol in self.symbols:
                since_ms = now_ms() - 2 * int(AITRADE_TIMEFRAMES[self.timeframe]) * 1000
                direction = self.store.last_aitrade_direction(symbol, self.timeframe, since_ms=since_ms)
                if direction in ('long', 'short'):
                    self._last_direction[symbol] = Direction(direction)
        except Exception as exc:
            self.error_occurred.emit(f'读取历史预判失败：{exc}')

    def run(self) -> 'None':
        client = AitradeClient(self.token)
        timeframes = [self.timeframe] + [item for item in CONTEXT_TIMEFRAMES if item != self.timeframe]
        states = {symbol: _SymbolState(timeframes) for symbol in self.symbols}
        period_ms = int(AITRADE_TIMEFRAMES[self.timeframe]) * 1000
        self._load_state()
        try:
            while self._running and not self.isInterruptionRequested():
                cycle = time.monotonic()
                stream_fresh = self.stream is not None and self.stream.is_fresh()
                results = {}
                alerts = []
                errors = []
                for symbol in self.symbols:
                    if not self._running:
                        break
                    state = states[symbol]
                    try:
                        need_full = any((not state.raw[item] for item in timeframes)) or (cycle - state.last_full) > _FULL_REFRESH_SECONDS
                        if need_full:
                            for item in timeframes:
                                if item == '5m' and not state.raw[item]:
                                    cache = self._load_cached_5m(symbol)
                                    for key, value in cache.items():
                                        state.raw[item][key] = value
                                candles = client.candles_until_last(symbol, item, self.history_limit)
                                for candle in candles:
                                    if _valid_candle(candle):
                                        state.raw[item][int(candle['ts'])] = candle
                                if item == '5m':
                                    self._save_cached_5m(symbol, candles)
                            if self.timeframe != '5m':
                                try:
                                    if not state.raw5m:
                                        state.raw5m.update(self._load_cached_5m(symbol))
                                    cached5m = client.candles_until_last(symbol, '5m', self.history_limit)
                                    for candle in cached5m:
                                        if _valid_candle(candle):
                                            state.raw5m[int(candle['ts'])] = candle
                                    state.raw5m = dict(sorted(state.raw5m.items())[-_FORECAST_CACHE_BARS:])
                                    self._save_cached_5m(symbol, cached5m)
                                except Exception:
                                    pass
                            state.last_full = cycle
                            state.last_incremental = cycle
                        else:
                            if stream_fresh and cycle - state.last_incremental < _INCREMENTAL_MIN_SECONDS:
                                pass
                            else:
                                newest = max(state.raw[self.timeframe]) if state.raw[self.timeframe] else 0
                                reference = float(state.raw[self.timeframe][newest]['close']) if newest else None
                                candles = client.candles_since(symbol, self.timeframe, max(0, newest - 1), 300)
                                for candle in candles:
                                    if _valid_candle(candle, reference):
                                        state.raw[self.timeframe][int(candle['ts'])] = candle
                                        reference = float(candle['close'])
                                state.last_incremental = cycle
                                # 非 5m 主周期时，经验分布预测依赖 raw5m；增量分支同步刷新 5m，
                                # 避免等下一次全量（最长 _FULL_REFRESH_SECONDS=60s）才更新预测
                                # 区间、上涨概率与临近位触及概率。节流 15s，5m K 线 5 分钟才收盘。
                                if self.timeframe != '5m' and state.raw5m and cycle - state.last_5m_incremental >= _5M_INCREMENTAL_MIN_SECONDS:
                                    try:
                                        newest5 = max(state.raw5m)
                                        candles5 = client.candles_since(symbol, '5m', max(0, newest5 - 1), 300)
                                        for candle in candles5:
                                            if _valid_candle(candle):
                                                state.raw5m[int(candle['ts'])] = candle
                                        state.raw5m = dict(sorted(state.raw5m.items())[-_FORECAST_CACHE_BARS:])
                                    except Exception:
                                        pass
                                    state.last_5m_incremental = cycle
                        frames = {}
                        analysis_frames = {}
                        closed_closes = {}
                        closed_bars = {}
                        for item in timeframes:
                            items = sorted(state.raw[item].items())[-_MAX_BARS:]
                            state.raw[item] = dict(items)
                            frames[item] = candles_to_frame([candle for _, candle in items], AITRADE_TIMEFRAMES[item])
                            closed = _closed_candles(items, AITRADE_TIMEFRAMES[item] * 1000, now_ms())
                            analysis_frames[item] = candles_to_frame(closed, AITRADE_TIMEFRAMES[item])
                            if item == self.timeframe:
                                closed_closes = {int(candle['ts']) * 1000: float(candle['close']) for candle in closed}
                                closed_bars = {int(candle['ts']) * 1000: {'high': float(candle['high']), 'low': float(candle['low']), 'close': float(candle['close'])} for candle in closed}
                        prediction = analyze(symbol, analysis_frames, self.timeframe)
                        if prediction is None:
                            errors.append(f'{symbol}: 已收盘 K 线不足')
                            continue
                        self._calibrate(prediction)
                        config = self._config(symbol)
                        requested_minutes = float(config.get('window_minutes') or self.move_window_seconds / 60.0)
                        window_minutes = self._effective_window_minutes(requested_minutes)
                        sound = self._sound_enabled_for(symbol, 'volatility')
                        adaptive = bool(config.get('adaptive', True))
                        threshold_pct = self._effective_threshold_pct(float(config.get('threshold_pct') or self.move_threshold_pct), float(prediction.atr_pct), window_minutes, adaptive)
                        primary_display = frames.get(self.timeframe)
                        kline_price = float(primary_display.iloc[-1]['close']) if primary_display is not None and not primary_display.empty else float(prediction.price)
                        live_price = kline_price
                        tick = {}
                        tick_rejected = False
                        if self.stream is not None:
                            tick = self.stream.state(symbol)
                            tick_price = float(tick.get('price') or 0.0)
                            tick_ts = int(tick.get('ts') or 0)
                            if tick_price > 0 and now_ms() - tick_ts <= _TICK_MAX_AGE_MS:
                                reference = kline_price if kline_price > 0 else float(prediction.price)
                                # 盘口推送价与已收盘 K 线偏离超过 5% 视为异常，本轮丢弃，避免脏数据触发假预警。
                                if reference <= 0 or abs(tick_price / reference - 1.0) <= _TICK_MAX_DEVIATION:
                                    live_price = tick_price
                                else:
                                    tick_rejected = True
                                    tick = {}
                        public_tick = {key: value for key, value in tick.items() if key != 'flows'} if tick else {}
                        if tick_rejected:
                            public_tick['rejected'] = True
                        latency = self._latency_payload(primary_display, tick)
                        last_bar_time = int(primary_display.iloc[-1]['open_time']) if primary_display is not None and not primary_display.empty else 0
                        projection_frame = None
                        projection_timeframe = '5m'
                        closed5 = []
                        if self.timeframe == '5m':
                            projection_frame = analysis_frames.get('5m')
                        else:
                            items5 = sorted(state.raw5m.items())[-_FORECAST_CACHE_BARS:]
                            closed5 = _closed_candles(items5, AITRADE_TIMEFRAMES['5m'] * 1000, now_ms())
                            if len(closed5) >= 60:
                                projection_frame = candles_to_frame(closed5, AITRADE_TIMEFRAMES['5m'])
                        projections = {}
                        if projection_frame is not None and len(projection_frame) >= 60:
                            projections = empirical_forecast(projection_frame, projection_timeframe, live_price, FORECAST_HORIZONS)
                        else:
                            projections = {'_meta': {'source': '5m', 'status': 'insufficient', 'note': '5m 已收盘 K 线不足 60 根，暂不预测', 'samples': 0, 'condition': ''}}
                        # 24 小时级别样本可能不足：用主周期已收盘 K 线补齐缺失的长周期预测，并标注来源。
                        primary_closed = analysis_frames.get(self.timeframe)
                        if primary_closed is not None and len(primary_closed) >= 60:
                            primary_minutes = int(AITRADE_TIMEFRAMES[self.timeframe] / 60)
                            missing = [horizon for horizon in LONG_FORECAST_HORIZONS if (projections.get(horizon) or {}).get('status') != 'ok' and horizon % primary_minutes == 0]
                            if missing:
                                fallback = empirical_forecast(primary_closed, self.timeframe, live_price, tuple(missing))
                                merged = []
                                for horizon in missing:
                                    item = fallback.get(horizon)
                                    if isinstance(item, dict) and item.get('status') == 'ok':
                                        item['fallback_timeframe'] = self.timeframe
                                        projections[horizon] = item
                                        merged.append(horizon)
                                if merged:
                                    meta = projections.setdefault('_meta', {})
                                    meta['status'] = 'ok'
                                    note = f'长周期样本不足，{self.timeframe} 聚合补充'
                                    meta['note'] = (str(meta.get('note') or '') + '；' + note).strip('；')
                                    meta['long_fallback'] = self.timeframe
                        self._apply_probability_calibration(projections)
                        model_health = self._apply_degradation(projections, symbol)
                        early_frame = projection_frame if projection_frame is not None else analysis_frames.get(self.timeframe)
                        proximity, early_alert = self._early_watch(state, symbol, prediction, analysis_frames.get(self.timeframe), early_frame, live_price, tick, latency)
                        channel_alert = self._channel_alert(state, symbol, analysis_frames.get(self.timeframe), latency)
                        forecast_items = []
                        if closed5:
                            forecast_items = [(int(candle['ts']) * 1000 + AITRADE_TIMEFRAMES['5m'] * 1000, float(candle['close'])) for candle in closed5]
                        elif self.timeframe == '5m' and closed_closes:
                            forecast_items = sorted((int(ts) + period_ms, float(close)) for ts, close in closed_closes.items())
                        current_move = self._window_move(primary_display, live_price, window_minutes * 60.0)
                        outlook_frame = projection_frame if projection_frame is not None else analysis_frames.get(self.timeframe)
                        outlook_timeframe = projection_timeframe if projection_frame is not None else self.timeframe
                        if outlook_frame is not None and len(outlook_frame) >= 60:
                            volatility_view = volatility_outlook(outlook_frame, outlook_timeframe)
                        else:
                            volatility_view = {'_meta': {'status': 'insufficient', 'note': 'K 线不足，暂不估计波动', 'samples': 0, 'condition': ''}}
                        results[symbol] = {'frames': frames, 'prediction': prediction, 'last_price': live_price, 'projections': projections, 'volatility_outlook': volatility_view, 'proximity': proximity, 'model_health': model_health, 'tick': public_tick, 'stream': {'enabled': self.stream is not None, 'fresh': stream_fresh}, 'latency': latency, 'signal_bar_time': int(prediction.bar_time), 'last_bar_time': last_bar_time, 'received_at': now_ms(), 'volatility': {'window_minutes': window_minutes, 'threshold_pct': threshold_pct, 'adaptive': adaptive, 'sound': sound, 'current_move': current_move}, 'channel_summary': self._channel_summary(analysis_frames.get(self.timeframe))}
                        self._record_prediction(symbol, prediction, period_ms)
                        self._settle(symbol, closed_bars, period_ms)
                        self._record_forecast(state, symbol, projections, forecast_items)
                        self._settle_forecasts(symbol, forecast_items)
                        confirmed = prediction.direction != Direction.NEUTRAL and not getattr(prediction, 'tentative', False)
                        alert = self._check_move(state, symbol, live_price, float(prediction.atr_pct), window_minutes, threshold_pct, sound, primary_display, requested_minutes, confirmed, latency)
                        if early_alert is not None:
                            alerts.append(early_alert)
                            if self.store is not None:
                                try:
                                    self.store.save_aitrade_event({'symbol': symbol, 'timeframe': self.timeframe, 'kind': 'volatility', 'direction': early_alert['direction'], 'price': early_alert['price'], 'change_pct': early_alert['change_pct'], 'window_minutes': early_alert['window_minutes'], 'message': early_alert['message'], 'bar_time': int(prediction.bar_time), 'created_at': now_ms()})
                                except Exception as exc:
                                    self.error_occurred.emit(f'{symbol}: 提前预警记录写入失败 {exc}')
                        if channel_alert is not None:
                            alerts.append(channel_alert)
                            if self.store is not None:
                                try:
                                    self.store.save_aitrade_event({'symbol': symbol, 'timeframe': self.timeframe, 'kind': 'channel', 'direction': channel_alert['direction'], 'price': channel_alert['price'], 'change_pct': 0.0, 'window_minutes': 0, 'message': channel_alert['message'], 'bar_time': int(prediction.bar_time), 'created_at': now_ms()})
                                except Exception as exc:
                                    self.error_occurred.emit(f'{symbol}: 通道预警记录写入失败 {exc}')
                        if alert is not None:
                            alerts.append(alert)
                            if self.store is not None:
                                try:
                                    self.store.save_aitrade_event({'symbol': symbol, 'timeframe': self.timeframe, 'kind': 'volatility', 'direction': alert['direction'], 'price': alert['price'], 'change_pct': alert['change_pct'], 'window_minutes': alert['window_minutes'], 'message': alert['message'], 'bar_time': int(prediction.bar_time), 'created_at': now_ms()})
                                except Exception as exc:
                                    self.error_occurred.emit(f'{symbol}: 波动记录写入失败 {exc}')
                    except Exception as exc:
                        errors.append(f'{symbol}: {exc}')
                        self.error_occurred.emit(f'{symbol}: {exc}')
                if alerts:
                    allowed = []
                    for item in alerts:
                        if not self._alert_allowed():
                            continue
                        self._alert_times.append(time.monotonic())
                        allowed.append(item)
                    alerts = allowed
                if alerts:
                    if len(alerts) == 1:
                        self.volatility_alert.emit(alerts[0])
                    else:
                        self.volatility_alert.emit({'title': f'{len(alerts)} 个品种同时预警', 'message': '；'.join(item['message'] for item in alerts), 'items': alerts, 'sound': any(item['sound'] for item in alerts), 'quiet': all(item['quiet'] for item in alerts), 'merged': True})
                elapsed = time.monotonic() - cycle
                if results:
                    self.snapshot_ready.emit(results)
                    suffix = '；部分品种失败' if errors else ''
                    mode = 'WS实时' if stream_fresh else 'REST轮询'
                    self.health_changed.emit(True, f'爱交易行情已连接（{mode}）· {len(results)}/{len(self.symbols)} 个品种 · {self.timeframe} · 本轮 {elapsed:.1f}s{suffix}')
                else:
                    self.health_changed.emit(False, '；'.join(errors[:2]) or '暂无可用行情')
                loop_seconds = min(self.poll_seconds, _STREAM_FAST_SECONDS) if stream_fresh else self.poll_seconds
                remaining = max(0.5, loop_seconds - elapsed)
                deadline = time.monotonic() + remaining
                while self._running and time.monotonic() < deadline:
                    self.msleep(200)
        finally:
            client.close()
