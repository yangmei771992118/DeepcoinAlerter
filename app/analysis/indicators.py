from __future__ import annotations
from typing import overload
import numpy as np
import pandas as pd

def _series(values: 'pd.Series', name: 'str | None'=None) -> 'pd.Series':
    result = pd.to_numeric(values, errors='coerce').astype(float).copy()
    result = result.replace([np.inf, -np.inf], np.nan)
    result.name = name or values.name
    return result

def ema(values: 'pd.Series', span: 'int'=20, min_periods: 'int | None'=None) -> 'pd.Series':
    '''指数移动平均；默认至少观察 ``span`` 个值后才输出。'''

    if span < 1:
        raise ValueError('span 必须大于等于 1')
    periods = span if min_periods is None else min_periods
    if periods < 1 or periods > span:
        raise ValueError('min_periods 必须在 1 和 span 之间')
    return _series(values).ewm(span=span, adjust=False, min_periods=periods).mean()

@overload
def atr(data: 'pd.DataFrame', period: 'int'=14) -> 'pd.Series':
    pass

@overload
def atr(high: 'pd.Series', low: 'pd.Series', close: 'pd.Series', period: 'int'=14) -> 'pd.Series':
    pass

def atr(data: 'pd.DataFrame | pd.Series', low: 'pd.Series | int | None'=None, close: 'pd.Series | None'=None, period: 'int'=14) -> 'pd.Series':
    '''Wilder ATR，以首个 ``period`` 个 TR 的算术平均作为种子。'''

    if isinstance(data, pd.DataFrame):
        if isinstance(low, int) and close is None:
            period = low
        elif low is not None or close is not None:
            raise TypeError('DataFrame 形式只接受 atr(data, period=14)')
        high_values = _series(data['high'], 'high')
        low_values = _series(data['low'], 'low')
        close_values = _series(data['close'], 'close')
    else:
        if not isinstance(low, pd.Series) or close is None:
            raise TypeError('Series 形式应使用 atr(high, low, close, period=14)')
        high_values = _series(data, 'high')
        low_values = _series(low, 'low')
        close_values = _series(close, 'close')
    if period < 1:
        raise ValueError('period 必须大于等于 1')
    if not (high_values.index.equals(low_values.index) and high_values.index.equals(close_values.index)):
        raise ValueError('high、low、close 的索引必须一致')
    previous_close = close_values.shift(1)
    true_range = pd.concat([high_values - low_values, (high_values - previous_close).abs(), (low_values - previous_close).abs()], axis=1).max(axis=1)
    true_range = true_range.where(true_range.notna() & np.isfinite(true_range))
    result = pd.Series(np.nan, index=true_range.index, dtype=float, name='atr')
    if len(true_range) < period or true_range.iloc[:period].isna().any():
        return result
    seed = float(true_range.iloc[:period].mean())
    result.iloc[period - 1] = seed
    previous_atr = seed
    for position in range(period, len(true_range)):
        current_tr = true_range.iloc[position]
        if not np.isfinite(current_tr):
            previous_atr = np.nan
        elif np.isfinite(previous_atr):
            previous_atr = ((period - 1) * previous_atr + float(current_tr)) / period
        else:
            previous_atr = np.nan
        result.iloc[position] = previous_atr
    return result.replace([np.inf, -np.inf], np.nan)

def realized_volatility(close: 'pd.Series', window: 'int'=20, annualization: 'float'=1.0) -> 'pd.Series':
    '''由对数收益率计算的滚动已实现波动率，默认不做年化。'''

    if window < 2:
        raise ValueError('window 必须大于等于 2')
    if not np.isfinite(annualization) or annualization <= 0:
        raise ValueError('annualization 必须为有限正数')
    prices = _series(close, 'close').where((lambda item: item > 0))
    log_returns = np.log(prices).diff().replace([np.inf, -np.inf], np.nan)
    result = log_returns.rolling(window=window, min_periods=window).std(ddof=1)
    return (result * np.sqrt(annualization)).replace([np.inf, -np.inf], np.nan)

def volume_zscore(volume: 'pd.Series', window: 'int'=50) -> 'pd.Series':
    '''滚动成交量 z-score，标准差采用样本标准差（ddof=1）。'''

    if window < 2:
        raise ValueError('window 必须大于等于 2')
    values = _series(volume, 'volume')
    mean = values.rolling(window=window, min_periods=window).mean()
    std = values.rolling(window=window, min_periods=window).std(ddof=1)
    result = (values - mean) / std.where(std > 0)
    return result.replace([np.inf, -np.inf], np.nan)

def bollinger_bandwidth(close: 'pd.Series', window: 'int'=20, num_std: 'float'=2.0) -> 'pd.Series':
    '''布林带宽占中轨比例：``(上轨 - 下轨) / |中轨|``。'''

    if window < 2:
        raise ValueError('window 必须大于等于 2')
    if not np.isfinite(num_std) or num_std <= 0:
        raise ValueError('num_std 必须为有限正数')
    values = _series(close, 'close')
    middle = values.rolling(window=window, min_periods=window).mean()
    std = values.rolling(window=window, min_periods=window).std(ddof=1)
    width = 2.0 * num_std * std
    result = width / middle.abs().where(middle.abs() > 0)
    return result.replace([np.inf, -np.inf], np.nan)

def rolling_quantile(values: 'pd.Series', window: 'int'=100, quantile: 'float'=0.9) -> 'pd.Series':
    '''只使用当前及历史样本的滚动分位数。'''

    if window < 1:
        raise ValueError('window 必须大于等于 1')
    if not 0 <= quantile <= 1:
        raise ValueError('quantile 必须位于 [0, 1]')
    result = _series(values).rolling(window=window, min_periods=window).quantile(quantile)
    return result.replace([np.inf, -np.inf], np.nan)

__all__ = ['atr', 'bollinger_bandwidth', 'ema', 'realized_volatility', 'rolling_quantile', 'volume_zscore']
