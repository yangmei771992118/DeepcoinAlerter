'''基于爱交易 K 线的可解释走势预判。

v0.9：命中率优先。只有当价格“突破近 20 根高点/低点后回踩不破（做多）/反抽不过（做空）”
在已收盘 K 线上得到确认时，才输出方向；确认前一律观望。只使用公开 OHLCV 数据，不构成投资建议。
'''
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
import math
import numpy as np
import pandas as pd
from app.analysis.indicators import atr, bollinger_bandwidth, ema, rolling_quantile, volume_zscore
from app.core.formatting import format_price, round_percent
from app.core.models import Direction

_TIMEFRAME_WEIGHTS: 'dict[str, float]' = {'5m': 0.6, '15m': 1.0, '30m': 1.2, '1h': 1.5, '4h': 1.9, '1d': 2.3}
_TIMEFRAME_ORDER = ('1d', '4h', '1h', '30m', '15m', '5m')
_HIGHER_TIMEFRAMES = ('1h', '4h', '1d')
_TIMEFRAME_CHAIN = ('5m', '15m', '30m', '1h', '4h', '1d')


def _higher_timeframes(primary: 'str') -> 'tuple[str, ...]':
    '''返回真正高于主周期的可用周期；1d 没有更高周期。'''
    if primary not in _TIMEFRAME_CHAIN:
        return _HIGHER_TIMEFRAMES
    start = _TIMEFRAME_CHAIN.index(primary) + 1
    return tuple(item for item in _TIMEFRAME_CHAIN[start:] if item in _HIGHER_TIMEFRAMES)
_BREAKOUT_LOOKBACK = 20
_BREAKOUT_MAX_WAIT = 6
_BREAKOUT_BUFFER_ATR = 0.1
_RETEST_TOLERANCE_ATR = 0.25
_RETEST_WICK_ATR = 0.15
_FAIL_ATR = 0.5
_TIMEFRAME_SECONDS = {'5m': 300, '15m': 900, '30m': 1800, '1h': 3600, '4h': 14400, '1d': 86400}


def confidence_text(value: 'float') -> 'str':
    number = round_percent(value)
    return '震荡/方向不明' if 45.0 <= number <= 55.0 else f'{number:.1f}%'


def wilson_interval(hits: 'int', total: 'int', z: 'float' = 1.96) -> 'tuple[float | None, float | None]':
    if total <= 0:
        return (None, None)
    proportion = hits / total
    denominator = 1 + z * z / total
    center = (proportion + z * z / (2 * total)) / denominator
    margin = z * ((proportion * (1 - proportion) / total + z * z / (4 * total * total)) ** 0.5) / denominator
    return (max(0.0, center - margin), min(1.0, center + margin))


def _max_wait_for(timeframe: 'str') -> 'int':
    '''确认窗口约 1.5 小时，按周期换算成根数，限制在 3~12 根。'''
    seconds = _TIMEFRAME_SECONDS.get(timeframe, 900)
    return max(3, min(12, round(5400 / seconds)))


def _round_level_step(price: 'float', atr_value: 'float') -> 'float':
    target = max(2.0 * atr_value, price * 0.001)
    if target <= 0:
        return max(price * 0.001, 1e-8)
    magnitude = 10 ** math.floor(math.log10(target))
    fraction = target / magnitude
    nice = 1.0 if fraction <= 1.0 else 2.5 if fraction <= 2.5 else 5.0 if fraction <= 5.0 else 10.0
    return magnitude * nice


def estimate_key_levels(frame: 'pd.DataFrame', price: 'float', atr_value: 'float') -> 'dict':
    '''根据已收盘 K 线生成候选支撑/阻力；固定提前量需另行回测，不在此声明。'''
    if frame is None or frame.empty or price <= 0:
        return {'support': 0.0, 'resistance': 0.0}
    atr_value = max(float(atr_value), price * 1e-6)
    buffer_size = 0.15 * atr_value
    recent = frame.tail(3).dropna(subset=['high', 'low'])
    resistance_candidates = []
    support_candidates = []
    if not recent.empty:
        resistance_candidates.append(float(recent['high'].max()) + buffer_size)
        support_candidates.append(float(recent['low'].min()) - buffer_size)

    dated_rows = []
    for row in frame.itertuples(index=False):
        try:
            moment = datetime.fromtimestamp(float(row.open_time) / 1000.0).astimezone()
        except (TypeError, ValueError, OSError, OverflowError):
            continue
        dated_rows.append((moment.date(), float(row.high), float(row.low)))
    previous_high = previous_low = None
    if dated_rows:
        last_day = dated_rows[-1][0]
        earlier_days = [day for day, _high, _low in dated_rows if day < last_day]
        if earlier_days:
            previous_day = max(earlier_days)
            rows = [(high, low) for day, high, low in dated_rows if day == previous_day]
            previous_high = max(high for high, _low in rows)
            previous_low = min(low for _high, low in rows)
    if previous_high is not None and math.isfinite(previous_high):
        resistance_candidates.append(previous_high)
    if previous_low is not None and math.isfinite(previous_low):
        support_candidates.append(previous_low)

    step = _round_level_step(price, atr_value)
    resistance_candidates.append((math.floor(price / step) + 1) * step)
    support_candidates.append((math.ceil(price / step) - 1) * step)
    resistance_candidates = [value for value in resistance_candidates if math.isfinite(value) and value > price + 0.05 * atr_value]
    support_candidates = [value for value in support_candidates if math.isfinite(value) and 0 < value < price - 0.05 * atr_value]
    resistance = min(resistance_candidates) if resistance_candidates else price + 2.5 * atr_value
    support = max(support_candidates) if support_candidates else max(price - 2.5 * atr_value, price * 0.001)
    return {'support': support, 'resistance': resistance}


def rsi(close: 'pd.Series', period: 'int' = 14) -> 'pd.Series':
    values = pd.to_numeric(close, errors='coerce').astype(float)
    delta = values.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    average_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    average_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    relative = average_gain / average_loss.replace(0, np.nan)
    result = 100 - 100 / (1 + relative)
    flat = (average_gain <= 0) & (average_loss <= 0)
    result = result.where(average_loss > 0, 100.0)
    result = result.where(average_gain > 0, 0.0)
    result = result.where(~flat, 50.0)
    return result.fillna(50.0)


@dataclass(slots=True)
class TimeframeRead:
    timeframe: 'str'
    bars: 'int'
    close: 'float'
    ema_fast: 'float'
    ema_slow: 'float'
    trend: 'int'
    rsi: 'float'
    atr: 'float'
    atr_pct: 'float'
    bandwidth_percentile: 'float | None'
    volume_z: 'float | None'
    breakout: 'int'
    change_pct: 'float'

    @property
    def structure_label(self) -> 'str':
        if self.trend > 0:
            return '多头排列'
        if self.trend < 0:
            return '空头排列'
        return '均线纠缠'


@dataclass(slots=True)
class Prediction:
    symbol: 'str'
    timeframe: 'str'
    direction: 'Direction'
    score: 'float'
    confidence: 'float'
    price: 'float'
    atr: 'float'
    atr_pct: 'float'
    support: 'float'
    resistance: 'float'
    target_low: 'float'
    target_high: 'float'
    stance: 'str' = '观望'
    advice: 'list[str]' = field(default_factory=list)
    stop_loss: 'float' = 0.0
    take_profit: 'float' = 0.0
    invalid_level: 'float' = 0.0
    reads: 'list[TimeframeRead]' = field(default_factory=list)
    reasons: 'list[str]' = field(default_factory=list)
    warnings: 'list[str]' = field(default_factory=list)
    bar_time: 'int' = 0
    regime: 'str' = 'wait'
    location: 'str' = 'middle'
    strength: 'str' = 'weak'
    raw_confidence: 'float' = 0.0
    calibrated: 'bool' = False
    bucket_samples: 'int' = 0
    bucket_hits: 'int' = 0
    confidence_interval_low: 'float' = 0.0
    confidence_interval_high: 'float' = 0.0
    tentative: 'bool' = False
    watch_high: 'float' = 0.0
    watch_low: 'float' = 0.0
    estimated_support: 'float' = 0.0
    estimated_resistance: 'float' = 0.0
    estimated_support_status: 'str' = 'missing'
    estimated_resistance_status: 'str' = 'missing'

    @property
    def headline(self) -> 'str':
        return f'{self.direction.label} · 置信度 {confidence_text(self.confidence)}'


_FORECAST_MIN_BARS = 60
_FORECAST_WARMUP = 60
_FORECAST_GROUP_MIN = 40
_FORECAST_POOL_MIN = 40
_FORECAST_VOL_WINDOW = 120
_FORECAST_Q_LOW = 0.05
_FORECAST_Q_HIGH = 0.95
_FORECAST_DIRECTION_MIN = 0.6
_FORECAST_RANGE_ONLY = (1440,)


def forecast_direction_weak(prob_up: 'float', range_only: 'bool' = False) -> 'bool':
    '''方向概率不足 60% 或该周期只做区间参考时，视为弱方向。'''
    if range_only:
        return True
    try:
        prob = max(0.0, min(1.0, float(prob_up)))
    except (TypeError, ValueError):
        return True
    return max(prob, 1.0 - prob) < _FORECAST_DIRECTION_MIN
_SQUEEZE_WINDOW = 120
_SQUEEZE_BARS = 6
_SQUEEZE_THRESHOLD = 0.2


def _forecast_meta(timeframe: 'str', status: 'str', note: 'str', samples: 'int', condition: 'str') -> 'dict':
    return {'_meta': {'source': timeframe, 'status': status, 'note': note, 'samples': int(samples), 'condition': condition}}


def _forecast_context(frame: 'pd.DataFrame') -> 'tuple[dict | None, str]':
    '''经验分布/触及概率共用的形态上下文：均线方向 × ATR 分位。'''
    if frame is None or len(frame) < _FORECAST_MIN_BARS:
        return None, f'已收盘 K 线不足 {_FORECAST_MIN_BARS} 根'
    frame = frame.reset_index(drop=True)
    close = pd.to_numeric(frame['close'], errors='coerce').astype(float)
    close_array = close.to_numpy(dtype=float)
    if not np.all(np.isfinite(close_array)) or np.any(close_array <= 0):
        return None, '价格数据含无效值'
    last_price = float(close_array[-1])
    if not math.isfinite(last_price) or last_price <= 0:
        return None, '最新价异常'
    atr_array = pd.to_numeric(atr(frame), errors='coerce').to_numpy(dtype=float)
    atr_pct = atr_array / close_array
    percentile = pd.Series(atr_pct).rolling(_FORECAST_VOL_WINDOW, min_periods=60).rank(pct=True).to_numpy(dtype=float)
    current_atr_pct = float(atr_pct[-1]) if math.isfinite(atr_pct[-1]) else 0.0
    current_percentile = float(percentile[-1]) if math.isfinite(percentile[-1]) else -1.0
    if current_atr_pct <= 0 or current_percentile < 0:
        return None, '波动率样本不足'
    fast = ema(close, 20).to_numpy(dtype=float)
    slow = ema(close, 60).to_numpy(dtype=float)
    with np.errstate(invalid='ignore'):
        trend = np.where((close_array > fast) & (fast > slow), 1, np.where((close_array < fast) & (fast < slow), -1, 0))
    vol_bucket = np.where(percentile < 0.34, 0, np.where(percentile < 0.67, 1, 2))
    current_trend = int(trend[-1])
    current_vol = int(vol_bucket[-1])
    trend_label = '多头排列' if current_trend > 0 else '空头排列' if current_trend < 0 else '均线纠缠'
    vol_label = ('低', '中', '高')[max(0, min(2, current_vol))]
    high_array = pd.to_numeric(frame['high'], errors='coerce').to_numpy(dtype=float)
    low_array = pd.to_numeric(frame['low'], errors='coerce').to_numpy(dtype=float)
    if not np.all(np.isfinite(high_array)) or not np.all(np.isfinite(low_array)):
        return None, '高低价数据含无效值'
    return {'close': close_array, 'high': high_array, 'low': low_array, 'atr_pct': atr_pct, 'percentile': percentile, 'trend': trend, 'vol_bucket': vol_bucket, 'current_trend': current_trend, 'current_vol': current_vol, 'current_atr_pct': current_atr_pct, 'current_percentile': current_percentile, 'last_price': last_price, 'condition': f'{trend_label} · {vol_label}波动'}, ''


FORECAST_HORIZONS: 'tuple[int, ...]' = (5, 10, 15, 30, 60, 180, 360, 1440)
LONG_FORECAST_HORIZONS: 'tuple[int, ...]' = (30, 60, 180, 360, 1440)
VOLATILITY_HORIZONS: 'tuple[int, ...]' = (15, 30, 60)
VOLATILITY_THRESHOLDS: 'tuple[float, ...]' = (0.005, 0.01, 0.02)


def empirical_forecast(frame: 'pd.DataFrame', timeframe: 'str' = '5m', anchor: 'float | None' = None, horizons: 'tuple[int, ...]' = FORECAST_HORIZONS) -> 'dict':
    '''用历史“同样形态”的收益分布，预测 5 分钟到 24 小时后的中位价、90% 区间与上涨概率。

    形态 = 均线方向（多头/空头/纠缠）× 当前 ATR 占价的历史分位（低/中/高波动）。
    每个周期统计已收盘 K 线在同样形态下、向前 N 分钟的实际收益：
      · 中位收益 → 预测价（比线性外推更抗极端值）
      · 5%/95% 分位 → 90% 概率区间
      · 收益 > 0 的比例 → 上涨概率
    24 小时方向在历史检验中没有稳定优势，界面只给区间、不展示方向概率；
    方向概率低于 60% 时标记为弱方向，界面按“震荡”展示。
    样本不足时退回全样本并标注；已收盘 K 线不足或数据异常时明确返回“暂不预测”。
    '''
    context, reason = _forecast_context(frame)
    if context is None:
        return _forecast_meta(timeframe, 'insufficient', f'{reason}，暂不预测', 0, '')
    close_array = context['close']
    percentile = context['percentile']
    trend = context['trend']
    vol_bucket = context['vol_bucket']
    current_trend = context['current_trend']
    current_vol = context['current_vol']
    base = context['last_price']
    if anchor is not None:
        try:
            candidate = float(anchor)
            if math.isfinite(candidate) and candidate > 0:
                base = candidate
        except (TypeError, ValueError):
            pass
    period_minutes = _TIMEFRAME_SECONDS.get(timeframe, 300) / 60.0
    total_bars = len(close_array)
    result: 'dict' = {}
    any_ok = False
    pooled_samples = 0
    for minutes in horizons:
        ratio = float(minutes) / period_minutes
        bars = int(round(ratio))
        if bars < 1 or not math.isclose(ratio, bars, rel_tol=0.0, abs_tol=1e-9):
            result[int(minutes)] = {'status': 'insufficient', 'reason': f'{timeframe} K 线无法精确对齐 {minutes} 分钟预测，需要更低周期数据'}
            continue
        limit = total_bars - bars
        if limit <= _FORECAST_WARMUP + 5:
            result[int(minutes)] = {'status': 'insufficient', 'reason': f'向前 {minutes} 分钟的历史样本不足'}
            continue
        indices = np.arange(_FORECAST_WARMUP, limit)
        indices = indices[np.isfinite(percentile[indices])]
        if indices.size < _FORECAST_POOL_MIN:
            result[int(minutes)] = {'status': 'insufficient', 'reason': f'向前 {minutes} 分钟的历史样本不足'}
            continue
        returns = close_array[indices + bars] / close_array[indices] - 1.0
        try:
            atr_series = np.asarray(context.get('atr_pct'), dtype=float)
        except (TypeError, ValueError):
            atr_series = None
        if atr_series is None or atr_series.size != close_array.size:
            atr_series = np.ones_like(close_array)
        valid = np.isfinite(returns) & np.isfinite(atr_series[indices]) & (atr_series[indices] > 0)
        returns = returns[valid]
        scale = np.asarray(atr_series[indices][valid], dtype=float)
        indices = indices[valid]
        if returns.size < _FORECAST_POOL_MIN:
            result[int(minutes)] = {'status': 'insufficient', 'reason': f'向前 {minutes} 分钟的收益样本异常'}
            continue
        # 波动率归一化：把历史收益换算成“每单位 ATR”的标准化收益，
        # 再用当前 ATR 还原目标价与区间宽度，避免不同波动环境下区间过宽或过窄。
        normalized = returns / scale
        same = (trend[indices] == current_trend) & (vol_bucket[indices] == current_vol)
        group = normalized[same]
        pooled_samples = max(pooled_samples, int(returns.size))
        if group.size >= _FORECAST_GROUP_MIN:
            sample = group
            raw_sample = returns[same]
            source = 'group'
            used = int(group.size)
        elif returns.size >= _FORECAST_POOL_MIN:
            sample = normalized
            raw_sample = returns
            source = 'pooled'
            used = int(returns.size)
        else:
            result[int(minutes)] = {'status': 'insufficient', 'reason': '同样形态样本不足'}
            continue
        unit = float(context.get('current_atr_pct') or 0.0)
        if not math.isfinite(unit) or unit <= 0:
            unit = 1.0
        median = float(np.median(sample)) * unit
        q_low = float(np.quantile(sample, _FORECAST_Q_LOW)) * unit
        q_high = float(np.quantile(sample, _FORECAST_Q_HIGH)) * unit
        price = base * (1.0 + median)
        low = max(0.0, base * (1.0 + q_low))
        high = base * (1.0 + q_high)
        prob_up = float(np.mean(raw_sample > 0))
        weak_direction = max(prob_up, 1.0 - prob_up) < _FORECAST_DIRECTION_MIN
        range_only = int(minutes) in _FORECAST_RANGE_ONLY
        any_ok = True
        result[int(minutes)] = {'status': 'ok', 'price': price, 'low': low, 'high': high, 'change_pct': median, 'low_pct': q_low, 'high_pct': q_high, 'median_pct': median, 'prob_up': prob_up, 'weak_direction': weak_direction, 'range_only': range_only, 'direction_uncertain': bool(range_only or weak_direction), 'samples': used, 'source': source, 'anchor': base, 'vol_normalized': True}
    meta = _forecast_meta(timeframe, 'ok' if any_ok else 'insufficient', '' if any_ok else '可用样本不足，暂不预测', pooled_samples, context['condition'])
    if not any_ok:
        return meta
    meta['_meta']['atr_pct'] = context['current_atr_pct']
    meta['_meta']['vol_percentile'] = context['current_percentile']
    meta['_meta']['trend'] = current_trend
    meta['_meta']['vol_bucket'] = current_vol
    meta['_meta']['vol_normalized'] = True
    result.update(meta)
    return result


def volatility_outlook(frame: 'pd.DataFrame', timeframe: 'str' = '5m', horizons: 'tuple[int, ...]' = VOLATILITY_HORIZONS, thresholds: 'tuple[float, ...]' = VOLATILITY_THRESHOLDS) -> 'dict':
    '''估计未来 N 分钟内出现指定幅度波动的概率与典型幅度，不预测方向。

    与方向预测共用“均线方向 × 波动分位”的形态分组，统计同样形态下
    向前 N 分钟绝对收益的分布：达到各阈值的比例，以及 50%/80%/90% 分位幅度。
    '''
    context, reason = _forecast_context(frame)
    if context is None:
        return {'_meta': {'status': 'insufficient', 'note': f'{reason}，暂不估计波动', 'samples': 0, 'condition': ''}}
    close = context['close']
    percentile = context['percentile']
    trend = context['trend']
    vol_bucket = context['vol_bucket']
    current_trend = context['current_trend']
    current_vol = context['current_vol']
    period_minutes = _TIMEFRAME_SECONDS.get(timeframe, 300) / 60.0
    total = len(close)
    result: 'dict' = {}
    any_ok = False
    pooled_samples = 0
    for minutes in horizons:
        ratio = float(minutes) / period_minutes
        bars = int(round(ratio))
        if bars < 1 or not math.isclose(ratio, bars, rel_tol=0.0, abs_tol=1e-9):
            result[int(minutes)] = {'status': 'insufficient', 'reason': f'{timeframe} K 线无法精确对齐 {minutes} 分钟预测，需要更低周期数据'}
            continue
        limit = total - bars
        if limit <= _FORECAST_WARMUP + 5:
            result[int(minutes)] = {'status': 'insufficient', 'reason': f'向前 {minutes} 分钟样本不足'}
            continue
        indices = np.arange(_FORECAST_WARMUP, limit)
        indices = indices[np.isfinite(percentile[indices])]
        if indices.size < _FORECAST_POOL_MIN:
            result[int(minutes)] = {'status': 'insufficient', 'reason': f'向前 {minutes} 分钟样本不足'}
            continue
        returns = close[indices + bars] / close[indices] - 1.0
        valid = np.isfinite(returns)
        returns = returns[valid]
        indices = indices[valid]
        if returns.size < _FORECAST_POOL_MIN:
            result[int(minutes)] = {'status': 'insufficient', 'reason': f'向前 {minutes} 分钟收益样本异常'}
            continue
        absolute = np.abs(returns)
        same = (trend[indices] == current_trend) & (vol_bucket[indices] == current_vol)
        group = absolute[same]
        pooled_samples = max(pooled_samples, int(absolute.size))
        if group.size >= _FORECAST_GROUP_MIN:
            sample = group
            source = 'group'
        elif absolute.size >= _FORECAST_POOL_MIN:
            sample = absolute
            source = 'pooled'
        else:
            result[int(minutes)] = {'status': 'insufficient', 'reason': '同样形态样本不足'}
            continue
        levels = [{'threshold': float(threshold), 'prob': float(np.mean(sample >= float(threshold)))} for threshold in thresholds]
        p50, p80, p90 = (float(value) for value in np.quantile(sample, [0.5, 0.8, 0.9]))
        result[int(minutes)] = {'status': 'ok', 'levels': levels, 'p50': p50, 'p80': p80, 'p90': p90, 'samples': int(sample.size), 'source': source}
        any_ok = True
    meta = {'_meta': {'status': 'ok' if any_ok else 'insufficient', 'note': '' if any_ok else '可用样本不足，暂不估计波动', 'samples': pooled_samples, 'condition': context['condition']}}
    if any_ok:
        meta['_meta']['atr_pct'] = context['current_atr_pct']
        meta['_meta']['vol_percentile'] = context['current_percentile']
        meta['_meta']['trend'] = current_trend
    result.update(meta)
    return result


def touch_probabilities(frame: 'pd.DataFrame', up_distance_pct: 'float', down_distance_pct: 'float', timeframe: 'str' = '5m', horizon_minutes: 'int' = 10) -> 'dict':
    '''统计同样形态下，未来 N 根 K 线内最高/最低价触及给定距离的频率。

    用于“临近关键位”预警：距离用当前价到阻力/支撑的百分比，历史样本用未来 N 根的
    最大上冲/下探幅度去比较，避免把不同价位的绝对距离混在一起。
    '''
    context, reason = _forecast_context(frame)
    if context is None:
        return {'status': 'insufficient', 'reason': reason}
    close_array = context['close']
    high_array = context['high']
    low_array = context['low']
    period_minutes = _TIMEFRAME_SECONDS.get(timeframe, 300) / 60.0
    bars = max(1, int(round(float(horizon_minutes) / period_minutes)))
    total_bars = len(close_array)
    limit = total_bars - bars
    if limit <= _FORECAST_WARMUP + 5:
        return {'status': 'insufficient', 'reason': f'向前 {horizon_minutes} 分钟的历史样本不足'}
    future_high = pd.Series(high_array).rolling(bars).max().shift(-bars).to_numpy(dtype=float)
    future_low = pd.Series(low_array).rolling(bars).min().shift(-bars).to_numpy(dtype=float)
    indices = np.arange(_FORECAST_WARMUP, limit)
    indices = indices[np.isfinite(context['percentile'][indices])]
    if indices.size < _FORECAST_POOL_MIN:
        return {'status': 'insufficient', 'reason': '可用历史样本不足'}
    up_returns = future_high[indices] / close_array[indices] - 1.0
    down_returns = 1.0 - future_low[indices] / close_array[indices]
    valid = np.isfinite(up_returns) & np.isfinite(down_returns)
    indices = indices[valid]
    up_returns = up_returns[valid]
    down_returns = down_returns[valid]
    if indices.size < _FORECAST_POOL_MIN:
        return {'status': 'insufficient', 'reason': '可用历史样本不足'}
    same = (context['trend'][indices] == context['current_trend']) & (context['vol_bucket'][indices] == context['current_vol'])
    if int(same.sum()) >= _FORECAST_GROUP_MIN:
        selected = same
        source = 'group'
    else:
        selected = np.ones(indices.shape, dtype=bool)
        source = 'pooled'
    sample_up = up_returns[selected]
    sample_down = down_returns[selected]
    up_target = max(0.0, float(up_distance_pct))
    down_target = max(0.0, float(down_distance_pct))
    return {'status': 'ok', 'up_prob': float(np.mean(sample_up >= up_target)), 'down_prob': float(np.mean(sample_down >= down_target)), 'samples': int(selected.sum()), 'source': source, 'horizon_minutes': int(horizon_minutes), 'up_distance_pct': up_target, 'down_distance_pct': down_target}


def squeeze_state(frame: 'pd.DataFrame') -> 'dict':
    '''布林带宽连续多根处于历史低分位时，视为波动压缩，提示可能扩张。'''
    if frame is None or len(frame) < 90:
        return {'squeezed': False, 'reason': 'K 线不足'}
    close = pd.to_numeric(frame['close'], errors='coerce').astype(float)
    if close.isna().any():
        return {'squeezed': False, 'reason': '价格数据含无效值'}
    bandwidth = bollinger_bandwidth(close, 20)
    percentile = bandwidth.rolling(_SQUEEZE_WINDOW, min_periods=60).rank(pct=True)
    recent = percentile.tail(_SQUEEZE_BARS).dropna()
    if len(recent) < _SQUEEZE_BARS:
        return {'squeezed': False, 'reason': '带宽样本不足'}
    count = int((recent <= _SQUEEZE_THRESHOLD).sum())
    return {'squeezed': count >= _SQUEEZE_BARS, 'percentile': float(recent.iloc[-1]), 'bars': count, 'threshold': _SQUEEZE_THRESHOLD}


def _read_timeframe(timeframe: 'str', frame: 'pd.DataFrame') -> 'TimeframeRead | None':
    if frame is None or len(frame) < 30:
        return None
    close = pd.to_numeric(frame['close'], errors='coerce')
    fast = ema(close, 20).iloc[-1]
    slow = ema(close, 60).iloc[-1] if len(frame) >= 60 else ema(close, min(60, max(21, len(frame) // 2))).iloc[-1]
    if not (math.isfinite(float(fast)) and math.isfinite(float(slow))):
        return None
    last = float(close.iloc[-1])
    trend = 0
    if last > fast > slow:
        trend = 1
    elif last < fast < slow:
        trend = -1
    atr_series = atr(frame).dropna()
    current_atr = float(atr_series.iloc[-1]) if not atr_series.empty else 0.0
    atr_pct = current_atr / last if last else 0.0
    bandwidth = bollinger_bandwidth(close, 20).dropna()
    percentile = None
    if len(bandwidth) >= 60:
        history = rolling_quantile(bandwidth, window=60, quantile=0.5).dropna()
        if not history.empty:
            recent = float(bandwidth.iloc[-1])
            percentile = float((bandwidth.tail(60) <= recent).mean())
    volume_series = volume_zscore(frame['volume'], 50).dropna() if 'volume' in frame else pd.Series(dtype=float)
    volume_z = float(volume_series.iloc[-1]) if not volume_series.empty else None
    window = frame.tail(21)
    breakout = 0
    if len(window) >= 21:
        prior_high = float(window['high'].iloc[:-1].max())
        prior_low = float(window['low'].iloc[:-1].min())
        if last > prior_high:
            breakout = 1
        elif last < prior_low:
            breakout = -1
    first_close = float(close.iloc[-11]) if len(close) >= 11 else float(close.iloc[0])
    change_pct = (last / first_close - 1) if first_close else 0.0
    return TimeframeRead(timeframe=timeframe, bars=len(frame), close=last, ema_fast=float(fast), ema_slow=float(slow), trend=trend, rsi=float(rsi(close).iloc[-1]), atr=current_atr, atr_pct=atr_pct, bandwidth_percentile=percentile, volume_z=volume_z, breakout=breakout, change_pct=change_pct)


def _detect_breakout_retest(frame: 'pd.DataFrame', atr_value: 'float', max_wait: 'int' = _BREAKOUT_MAX_WAIT) -> 'dict | None':
    '''在已收盘 K 线上寻找最近一次“突破 → 回踩不破”的确认结构。

    做多：突破近 20 根高点后，回踩触及突破位附近但未有效跌破，最后一根收盘仍站稳突破位。
    做空：跌破近 20 根低点后，反抽触及跌破位附近但未有效站回，最后一根收盘仍压在跌破位下方。
    只接受确认窗口内的突破（约 1.5 小时，按周期换算 3–12 根），避免用过期结构给方向。
    '''
    if frame is None or len(frame) < _BREAKOUT_LOOKBACK + 3 or atr_value <= 0:
        return None
    n = len(frame)
    last = n - 1
    last_close = float(frame['close'].iloc[last])
    best = None
    start = max(_BREAKOUT_LOOKBACK, n - 1 - max_wait)
    for index in range(start, n - 1):
        prior = frame.iloc[index - _BREAKOUT_LOOKBACK:index]
        if prior.empty:
            continue
        level_high = float(prior['high'].max())
        level_low = float(prior['low'].min())
        bar = frame.iloc[index]
        post = frame.iloc[index + 1:last + 1]
        if post.empty:
            continue
        candidate = None
        if float(bar['close']) >= level_high + _BREAKOUT_BUFFER_ATR * atr_value:
            if (post['close'] < level_high - _FAIL_ATR * atr_value).any():
                continue
            retest_low = float(post['low'].min())
            if retest_low > level_high + _RETEST_TOLERANCE_ATR * atr_value:
                continue
            if retest_low < level_high - _RETEST_WICK_ATR * atr_value:
                continue
            if last_close <= level_high + _BREAKOUT_BUFFER_ATR * 0.5 * atr_value:
                continue
            candidate = {'direction': 'long', 'level': level_high, 'breakout_index': index, 'breakout_close': float(bar['close']), 'retest_extreme': retest_low, 'bars_since': last - index, 'distance_atr': (float(bar['close']) - level_high) / atr_value, 'retest_depth_atr': (level_high - retest_low) / atr_value}
        elif float(bar['close']) <= level_low - _BREAKOUT_BUFFER_ATR * atr_value:
            if (post['close'] > level_low + _FAIL_ATR * atr_value).any():
                continue
            retest_high = float(post['high'].max())
            if retest_high < level_low - _RETEST_TOLERANCE_ATR * atr_value:
                continue
            if retest_high > level_low + _RETEST_WICK_ATR * atr_value:
                continue
            if last_close >= level_low - _BREAKOUT_BUFFER_ATR * 0.5 * atr_value:
                continue
            candidate = {'direction': 'short', 'level': level_low, 'breakout_index': index, 'breakout_close': float(bar['close']), 'retest_extreme': retest_high, 'bars_since': last - index, 'distance_atr': (level_low - float(bar['close'])) / atr_value, 'retest_depth_atr': (retest_high - level_low) / atr_value}
        if candidate is not None and (best is None or index > best['breakout_index']):
            best = candidate
    return best


def analyze(symbol: 'str', frames: 'dict[str, pd.DataFrame]', primary: 'str' = '15m') -> 'Prediction | None':
    reads: 'list[TimeframeRead]' = []
    for timeframe in _TIMEFRAME_ORDER:
        frame = frames.get(timeframe)
        read = _read_timeframe(timeframe, frame) if frame is not None else None
        if read is not None:
            reads.append(read)
    primary_read = next((read for read in reads if read.timeframe == primary), None)
    if primary_read is None or not reads:
        return None
    total_weight = 0.0
    score = 0.0
    for read in reads:
        weight = _TIMEFRAME_WEIGHTS.get(read.timeframe, 1.0)
        momentum = max(-1.0, min(1.0, (read.rsi - 50.0) / 25.0))
        score += weight * (0.65 * read.trend + 0.35 * momentum)
        total_weight += weight
    score = score / total_weight if total_weight else 0.0
    primary_frame = frames[primary]
    price = primary_read.close
    current_atr = primary_read.atr
    if current_atr <= 0:
        current_atr = price * 0.005
    swing = primary_frame.tail(60)
    support = float(swing['low'].min()) if len(swing) else price
    resistance = float(swing['high'].max()) if len(swing) else price
    near = primary_frame.tail(20)
    if len(near):
        support = max(support, float(near['low'].min()))
        resistance = min(resistance, float(near['high'].max()))
    higher_names = _higher_timeframes(primary)
    higher_reads = [read for read in reads if read.timeframe in higher_names]
    higher_label = '、'.join(higher_names) if higher_names else '更高周期'
    reasons: 'list[str]' = []
    warnings: 'list[str]' = []
    bullish = [read.timeframe for read in reads if read.trend > 0]
    bearish = [read.timeframe for read in reads if read.trend < 0]
    if bullish:
        reasons.append('多头排列周期：' + '、'.join(bullish))
    if bearish:
        reasons.append('空头排列周期：' + '、'.join(bearish))
    reasons.append(f'{primary} RSI(14) = {primary_read.rsi:.1f}，ATR 占价格 {primary_read.atr_pct:.2%}')
    if primary_read.volume_z is None:
        warnings.append('量能数据缺失或样本不足，量能因子未参与本次判断')
    reasons.append(f'多周期加权得分 {score:+.2f}（已确认方向由突破回踩结构决定，未确认时仅作倾向参考）')
    setup = _detect_breakout_retest(primary_frame, current_atr, _max_wait_for(primary))
    direction = Direction.NEUTRAL
    regime = 'wait'
    location = 'middle'
    confidence = 30.0
    stance = '等待突破回踩确认'
    advice: 'list[str]' = []
    stop_loss = 0.0
    take_profit = 0.0
    invalid_level = 0.0
    tentative = False
    watch_high = 0.0
    watch_low = 0.0
    estimated = estimate_key_levels(primary_frame, price, current_atr)
    estimated_support = float(estimated['support'])
    estimated_resistance = float(estimated['resistance'])
    estimated_support_status = 'pending' if estimated_support > 0 else 'missing'
    estimated_resistance_status = 'pending' if estimated_resistance > 0 else 'missing'
    if setup is None:
        window = primary_frame.iloc[:-1].tail(_BREAKOUT_LOOKBACK)
        watch_high = float(window['high'].max()) if len(window) else resistance
        watch_low = float(window['low'].min()) if len(window) else support
        support = min(support, watch_low)
        resistance = max(resistance, watch_high)
        if primary_read.bandwidth_percentile is not None and primary_read.bandwidth_percentile <= 0.3:
            regime = 'range'
        reasons.append(f'当前没有“突破后回踩不破”的确认结构；观察区间 {format_price(watch_low)} ~ {format_price(watch_high)}')
        warnings.append('确认结构出现前不产生方向信号，避免在震荡或追高时被扫')
        advice.append(f'等待 {primary} 收盘突破 {format_price(watch_high)} 后回踩不破，或跌破 {format_price(watch_low)} 后反抽不过，再顺势参与')
        advice.append('确认前不追单；区间中间不产生方向信号')
        advice.append('已有持仓按原止损计划执行，不要因为浮亏扛单')
        if abs(score) >= 0.18:
            bias = 1 if score > 0 else -1
            aligned_higher = sum((1 for read in higher_reads if read.trend == bias))
            if primary_read.trend == bias or (bias > 0 and primary_read.rsi >= 55) or (bias < 0 and primary_read.rsi <= 45) or aligned_higher >= 2:
                direction = Direction.LONG if bias > 0 else Direction.SHORT
                tentative = True
                confidence = max(32.0, min(50.0, 32.0 + abs(score) * 30.0))
                stance = '未确认 · 顺势偏多' if bias > 0 else '未确认 · 顺势偏空'
                reasons.append(f'确认结构未出现，但多周期加权得分 {score:+.2f}、主周期 RSI {primary_read.rsi:.1f}、高周期同向 {aligned_higher} 个，给出未确认倾向')
                warnings.append('该倾向未经突破回踩确认，只作观察，不写入记录、不参与命中率')
                advice.append(f'确认条件：{primary} 收盘突破 {format_price(watch_high)} 后回踩不破转多；跌破 {format_price(watch_low)} 后反抽不过转空')
    else:
        sign = 1 if setup['direction'] == 'long' else -1
        direction = Direction.LONG if sign > 0 else Direction.SHORT
        aligned = sum((1 for read in higher_reads if read.trend == sign))
        opposed = sum((1 for read in higher_reads if read.trend == -sign))
        window = primary_frame.iloc[:-1].tail(_BREAKOUT_LOOKBACK)
        watch_high = float(window['high'].max()) if len(window) else resistance
        watch_low = float(window['low'].min()) if len(window) else support
        if len(higher_reads) < min(2, len(higher_names)):
            direction = Direction.NEUTRAL
            reasons.append(f'{higher_label} 可用周期不足（{len(higher_reads)}/{min(2, len(higher_names))}），无法验证高周期共振与逆势过滤，按命中率优先原则放弃本次信号')
            warnings.append('高周期数据不足时不出方向，等待更多周期数据')
            advice.append(f'等待 {primary} 收盘突破 {format_price(watch_high)} 后回踩不破，或跌破 {format_price(watch_low)} 后反抽不过，再顺势参与')
            advice.append('高周期数据不足时不做方向性重仓')
        elif opposed >= 2:
            direction = Direction.NEUTRAL
            reasons.append(f'{higher_label} 有两个以上周期与确认方向相反，按命中率优先原则放弃本次信号')
            warnings.append('逆势确认信号已过滤，等待同向结构')
            advice.append(f'等待 {primary} 收盘突破 {format_price(watch_high)} 后回踩不破，或跌破 {format_price(watch_low)} 后反抽不过，再顺势参与')
            advice.append('高周期未同向时不做方向性重仓')
        elif len(higher_reads) == 1 and opposed == 1:
            direction = Direction.NEUTRAL
            reasons.append(f'唯一的更高周期 {higher_reads[0].timeframe} 与确认方向相反，按命中率优先原则放弃本次信号')
            warnings.append('仅有 1 个更高周期可参考且方向相反，本次不参与')
            advice.append(f'等待 {primary} 收盘突破 {format_price(watch_high)} 后回踩不破，或跌破 {format_price(watch_low)} 后反抽不过，再顺势参与')
            advice.append('更高周期反向时不做方向性重仓')
        else:
            regime = 'trend'
            location = 'breakout_up' if sign > 0 else 'breakout_down'
            if not higher_names:
                warnings.append(f'{primary} 为最高周期，没有更高周期可参考，本信号仅按当前周期结构给出')
            elif len(higher_reads) == 1:
                warnings.append(f'仅有 {higher_reads[0].timeframe} 一个更高周期可参考，过滤能力有限')
            level = float(setup['level'])
            retest = float(setup['retest_extreme'])
            confidence = 55.0 + min(10.0, 5.0 * aligned) - 8.0 * opposed
            confidence += min(8.0, float(setup['distance_atr']) * 8.0)
            if float(setup['retest_depth_atr']) <= 0.5:
                confidence += 5.0
            elif float(setup['retest_depth_atr']) > 1.0:
                confidence -= 5.0
            if primary_read.volume_z is not None and abs(primary_read.volume_z) >= 1.5:
                confidence += 3.0
            if sign > 0 and primary_read.rsi > 78:
                confidence -= 5.0
            if sign < 0 and primary_read.rsi < 22:
                confidence -= 5.0
            confidence = max(40.0, min(90.0, confidence))
            position_note = '≤30% 可用资金' if confidence >= 70 else '≤20% 可用资金' if confidence >= 55 else '≤10% 可用资金'
            if sign > 0:
                if estimated_support > 0 and abs(estimated_support - level) <= 0.05 * current_atr:
                    level = estimated_support
                    estimated_support_status = 'confirmed'
                support = level
                resistance = max(resistance, price + 1.5 * current_atr)
                stop_loss = min(retest, level - 0.6 * current_atr)
                take_profit = max(resistance, price + 1.8 * current_atr)
                invalid_level = level - 0.6 * current_atr
                stance = '突破回踩确认 · 顺势做多'
                advice.append(f'入场：确认 K 线收盘 {format_price(price)}，回踩不破 {format_price(level)} 可分批；跌破回踩低点 {format_price(retest)} 暂停')
                advice.append(f'止损：{format_price(stop_loss)}（距现价 {(price - stop_loss) / price:.2%}），触发后不补仓、不加仓')
                advice.append(f'目标：{format_price(take_profit)}（距现价 {(take_profit - price) / price:.2%}），到位先减半仓，剩余用移动止损跟')
                advice.append(f'仓位：置信度 {confidence_text(confidence)}，建议占用 {position_note}，杠杆 ≤3x')
                advice.append(f'失效条件：{primary} 收盘跌破 {format_price(invalid_level)}，本次偏多预判作废')
            else:
                if estimated_resistance > 0 and abs(estimated_resistance - level) <= 0.05 * current_atr:
                    level = estimated_resistance
                    estimated_resistance_status = 'confirmed'
                resistance = level
                support = min(support, price - 1.5 * current_atr)
                stop_loss = max(retest, level + 0.6 * current_atr)
                take_profit = min(support, price - 1.8 * current_atr)
                invalid_level = level + 0.6 * current_atr
                stance = '突破回踩确认 · 顺势做空'
                advice.append(f'入场：确认 K 线收盘 {format_price(price)}，反抽不过 {format_price(level)} 可分批；站回反抽高点 {format_price(retest)} 暂停')
                advice.append(f'止损：{format_price(stop_loss)}（距现价 {(stop_loss - price) / price:.2%}），触发后不补仓、不加仓')
                advice.append(f'目标：{format_price(take_profit)}（距现价 {(price - take_profit) / price:.2%}），到位先减半仓，剩余用移动止损跟')
                advice.append(f'仓位：置信度 {confidence_text(confidence)}，建议占用 {position_note}，杠杆 ≤3x')
                advice.append(f'失效条件：{primary} 收盘站上 {format_price(invalid_level)}，本次偏空预判作废')
            reasons.append(f"近 {setup['bars_since']} 根 K 线突破/跌破 {format_price(level)}，回踩极值 {format_price(retest)} 未失效，最后一根收盘 {format_price(price)} 仍站在确认方向一侧")
            if aligned:
                reasons.append(f"高周期同向：{aligned} 个（{'、'.join(higher_names)}）")
            elif opposed:
                warnings.append('有 1 个高周期与确认方向相反，建议降低仓位')
    strength = 'strong' if confidence >= 70 else 'weak' if confidence < 55 else 'mid'
    warnings.append('预判基于历史统计规则，不保证未来走势，请自行控制仓位')
    bar_time = int(primary_frame['open_time'].iloc[-1])
    return Prediction(symbol=symbol, timeframe=primary, direction=direction, score=score, confidence=confidence, price=price, atr=current_atr, atr_pct=primary_read.atr_pct, support=support, resistance=resistance, target_low=price - 1.5 * current_atr, target_high=price + 1.5 * current_atr, stance=stance, advice=advice, stop_loss=stop_loss, take_profit=take_profit, invalid_level=invalid_level, reads=reads, reasons=reasons, warnings=warnings, bar_time=bar_time, regime=regime, location=location, strength=strength, raw_confidence=confidence, tentative=tentative, watch_high=watch_high, watch_low=watch_low, estimated_support=estimated_support, estimated_resistance=estimated_resistance, estimated_support_status=estimated_support_status, estimated_resistance_status=estimated_resistance_status)
