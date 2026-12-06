from __future__ import annotations
import numpy as np
import pandas as pd

# (名称, ATR 周期, ATR 倍数)，对应原指标的「激进 / 保守 / 大级别」三档
CHANNEL_LEVELS = (('激进', 60, 6.0), ('保守', 120, 12.0), ('大级别', 240, 24.0))


def _columns(frame: 'pd.DataFrame') -> 'tuple[np.ndarray, np.ndarray, np.ndarray]':
    high = pd.to_numeric(frame['high'], errors='coerce').to_numpy(dtype=float)
    low = pd.to_numeric(frame['low'], errors='coerce').to_numpy(dtype=float)
    close = pd.to_numeric(frame['close'], errors='coerce').to_numpy(dtype=float)
    return high, low, close


def true_range(high: 'np.ndarray', low: 'np.ndarray', close: 'np.ndarray') -> 'np.ndarray':
    '''与接口脚本一致：首根用高低差，之后取三者最大。'''
    previous_close = np.concatenate(([np.nan], close[:-1]))
    span = high - low
    with np.errstate(invalid='ignore'):
        result = np.fmax(span, np.fmax(np.abs(high - previous_close), np.abs(low - previous_close)))
    result[0] = span[0]
    return result


def wilder_atr(tr: 'np.ndarray', period: 'int') -> 'np.ndarray':
    '''前 period 根为算术平均种子，其后为 Wilder 平滑；不足 period 根时为 NaN。'''
    size = len(tr)
    result = np.full(size, np.nan, dtype=float)
    if period < 1 or size < period:
        return result
    seed = float(np.mean(tr[:period]))
    result[period - 1] = seed
    current = seed
    for index in range(period, size):
        current = ((period - 1) * current + tr[index]) / period
        result[index] = current
    return result


def compute_channels(frame: 'pd.DataFrame', touch_atr: 'float' = 0.2, rearm_atr: 'float' = 0.6,
                     resonance_count: 'int' = 2, resonance_window: 'int' = 2,
                     levels: 'tuple' = CHANNEL_LEVELS) -> 'dict':
    '''复刻「带价格」脚本的三档 ATR 通道、方向翻转与支撑压力共振警报。

    所有序列与 ``frame`` 等长；未经确认的位置以 NaN 表示。
    '''
    if frame is None or len(frame) == 0:
        return {'length': 0, 'levels': [], 'resonance': {}}
    high, low, close = _columns(frame)
    size = len(frame)
    tr = true_range(high, low, close)
    touch = max(0.01, float(touch_atr))
    rearm = max(touch, float(rearm_atr))
    needed = max(2, int(round(resonance_count)))
    window = max(0, int(round(resonance_window)))
    previous_close = np.concatenate(([np.nan], close[:-1]))
    mid = (high + low) / 2.0

    groups = []
    for name, period, multiplier in levels:
        atr_values = wilder_atr(tr, int(period))
        lower = np.full(size, np.nan)
        upper = np.full(size, np.nan)
        direction = np.zeros(size, dtype=int)
        buy = np.zeros(size, dtype=bool)
        sell = np.zeros(size, dtype=bool)
        alert_support = np.zeros(size, dtype=bool)
        alert_resistance = np.zeros(size, dtype=bool)
        current_direction = 1
        previous_lower = np.nan
        previous_upper = np.nan
        support_armed = True
        resistance_armed = True
        flip_direction = 0
        flip_index = -1
        flipped = np.zeros(size, dtype=bool)
        # 每根 bar 截止时最近一次翻转的方向与位置，供共振判定按 bar 读取，
        # 避免拿全序列最后一次翻转的标量泄漏未来数据。
        flip_direction_arr = np.zeros(size, dtype=int)
        flip_index_arr = np.full(size, -1, dtype=int)
        for index in range(size):
            atr_value = atr_values[index]
            if not np.isfinite(atr_value):
                direction[index] = current_direction
                flip_direction_arr[index] = flip_direction
                flip_index_arr[index] = flip_index
                continue
            band_lower = mid[index] - float(multiplier) * atr_value
            band_upper = mid[index] + float(multiplier) * atr_value
            if np.isfinite(previous_lower) and previous_close[index] > previous_lower:
                band_lower = max(band_lower, previous_lower)
            if np.isfinite(previous_upper) and previous_close[index] < previous_upper:
                band_upper = min(band_upper, previous_upper)
            previous_direction = current_direction
            if previous_direction == -1 and close[index] > previous_upper:
                current_direction = 1
            elif previous_direction == 1 and close[index] < previous_lower:
                current_direction = -1
            lower[index] = band_lower
            upper[index] = band_upper
            direction[index] = current_direction
            buy[index] = current_direction == 1 and previous_direction == -1
            sell[index] = current_direction == -1 and previous_direction == 1
            is_flipped = current_direction != previous_direction
            flipped[index] = is_flipped
            if is_flipped:
                flip_direction = current_direction
                flip_index = index
            if index > 0:
                tolerance = touch * atr_value
                distance = rearm * atr_value
                if current_direction == 1:
                    if close[index] >= band_lower and low[index] <= band_lower + tolerance:
                        if support_armed:
                            alert_support[index] = True
                            support_armed = False
                    elif low[index] > band_lower + distance:
                        support_armed = True
                if current_direction == -1:
                    if close[index] <= band_upper and high[index] >= band_upper - tolerance:
                        if resistance_armed:
                            alert_resistance[index] = True
                            resistance_armed = False
                    elif high[index] < band_upper - distance:
                        resistance_armed = True
                if is_flipped:
                    support_armed = True
                    resistance_armed = True
            flip_direction_arr[index] = flip_direction
            flip_index_arr[index] = flip_index
            previous_lower = band_lower
            previous_upper = band_upper
        up_line = np.where(direction == 1, lower, np.nan)
        dn_line = np.where(direction == -1, upper, np.nan)
        groups.append({
            'name': name,
            'period': int(period),
            'multiplier': float(multiplier),
            'lower': lower,
            'upper': upper,
            'up_line': up_line,
            'dn_line': dn_line,
            'direction': direction,
            'buy': buy,
            'sell': sell,
            'alert_support': alert_support,
            'alert_resistance': alert_resistance,
            'flipped': flipped,
            'flip_direction_arr': flip_direction_arr,
            'flip_index_arr': flip_index_arr,
        })

    directions = np.vstack([group['direction'] for group in groups])
    bull_count = np.sum(directions == 1, axis=0)
    bear_count = len(groups) - bull_count

    res_support = np.zeros(size, dtype=bool)
    res_resistance = np.zeros(size, dtype=bool)
    res_bull = np.zeros(size, dtype=bool)
    res_bear = np.zeros(size, dtype=bool)
    res_support_price = np.full(size, np.nan)
    res_resistance_price = np.full(size, np.nan)
    for index in range(size):
        for group in groups:
            if group['alert_support'][index] and bull_count[index] >= needed:
                res_support[index] = True
                if not np.isfinite(res_support_price[index]):
                    res_support_price[index] = group['lower'][index]
            if group['alert_resistance'][index] and bear_count[index] >= needed:
                res_resistance[index] = True
                if not np.isfinite(res_resistance_price[index]):
                    res_resistance_price[index] = group['upper'][index]
        flipped_now = any(group['flipped'][index] for group in groups)
        recent_bull = sum(1 for group in groups
                          if group['flip_direction_arr'][index] == 1 and group['flip_index_arr'][index] >= 0
                          and index - group['flip_index_arr'][index] <= window)
        recent_bear = sum(1 for group in groups
                          if group['flip_direction_arr'][index] == -1 and group['flip_index_arr'][index] >= 0
                          and index - group['flip_index_arr'][index] <= window)
        res_bull[index] = bool(flipped_now and recent_bull >= needed and bull_count[index] >= needed)
        res_bear[index] = bool(flipped_now and recent_bear >= needed and bear_count[index] >= needed)

    return {
        'length': size,
        'levels': groups,
        'resonance': {
            'support': res_support,
            'support_price': res_support_price,
            'resistance': res_resistance,
            'resistance_price': res_resistance_price,
            'bull': res_bull,
            'bear': res_bear,
        },
    }


CHANNEL_PARAM_DEFAULTS = {
    'n1': 60, 'm1': 6.0,
    'n2': 120, 'm2': 12.0,
    'n3': 240, 'm3': 24.0,
    'touch': 0.2, 'rearm': 0.6, 'count': 2, 'window': 2,
    'fill1': True, 'fill2': False, 'fill3': False,
}


def normalize_params(values: 'dict | None' = None) -> 'dict':
    '''把设置项归一化为可用的通道参数：周期取正整数，倍数与容差取正数，共振档数取 2–3，填充开关取布尔。'''
    merged = dict(CHANNEL_PARAM_DEFAULTS)
    for key, fallback in CHANNEL_PARAM_DEFAULTS.items():
        raw = (values or {}).get(key, fallback)
        if key.startswith('fill'):
            if isinstance(raw, str):
                merged[key] = raw.strip().lower() in ('1', 'true', 'yes', 'on')
            else:
                merged[key] = bool(raw)
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if not np.isfinite(value):
            continue
        if key.startswith('n'):
            merged[key] = max(2, int(round(value)))
        elif key == 'count':
            merged[key] = min(3, max(2, int(round(value))))
        elif key == 'window':
            merged[key] = max(0, int(round(value)))
        else:
            merged[key] = max(0.01, value)
    return merged


def levels_from_params(params: 'dict') -> 'tuple':
    '''由参数生成 compute_channels 需要的 (名称, 周期, 倍数) 序列。'''
    return (('激进', int(params['n1']), float(params['m1'])),
            ('保守', int(params['n2']), float(params['m2'])),
            ('大级别', int(params['n3']), float(params['m3'])))


__all__ = ['CHANNEL_LEVELS', 'CHANNEL_PARAM_DEFAULTS', 'compute_channels', 'levels_from_params', 'normalize_params', 'true_range', 'wilder_atr']
