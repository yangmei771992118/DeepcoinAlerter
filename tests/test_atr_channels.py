import math
import unittest
import numpy as np
import pandas as pd
from app.analysis.atr_channels import (
    CHANNEL_PARAM_DEFAULTS, CHANNEL_LEVELS, compute_channels, levels_from_params,
    normalize_params, wilder_atr,
)


def reference(frame, touch_atr=0.2, rearm_atr=0.6, resonance_count=2, resonance_window=2):
    '''按「带价格」脚本逐行直译的参考实现，用于交叉核对。'''
    candles = frame.reset_index(drop=True)
    size = len(candles)
    groups = []
    for _name, period, multiplier in CHANNEL_LEVELS:
        groups.append({
            'n': period, 'm': multiplier, 'count': 0, 'sum': 0.0, 'atr': math.nan,
            'lower': math.nan, 'upper': math.nan, 'direction': 1,
            'up': [], 'dn': [], 'lower_list': [], 'upper_list': [],
            'buy': [], 'sell': [], 'alertSup': [], 'alertRes': [],
            'supArmed': True, 'resArmed': True, 'flipDir': 0, 'flipIndex': -1, 'flipped': [],
            'dirs': [],
        })
    touch = max(0.01, touch_atr)
    rearm = max(touch, rearm_atr)
    needed = max(2, int(round(resonance_count)))
    window = max(0, int(round(resonance_window)))
    res_sup = []
    res_res = []
    res_bull = []
    res_bear = []
    res_sup_price = []
    res_res_price = []
    previous_close = math.nan
    for index in range(size):
        row = candles.iloc[index]
        high = float(row['high'])
        low = float(row['low'])
        close_value = float(row['close'])
        if math.isfinite(previous_close):
            tr = max(high - low, abs(high - previous_close), abs(low - previous_close))
        else:
            tr = high - low
        for group in groups:
            group['count'] += 1
            if group['count'] <= group['n']:
                group['sum'] += tr
                if group['count'] == group['n']:
                    group['atr'] = group['sum'] / group['n']
            else:
                group['atr'] = (group['atr'] * (group['n'] - 1) + tr) / group['n']
            lower = (high + low) / 2 - group['m'] * group['atr']
            upper = (high + low) / 2 + group['m'] * group['atr']
            prev_lower = group['lower'] if math.isfinite(group['lower']) else lower
            prev_upper = group['upper'] if math.isfinite(group['upper']) else upper
            if previous_close > prev_lower:
                lower = max(lower, prev_lower)
            if previous_close < prev_upper:
                upper = min(upper, prev_upper)
            previous_direction = group['direction']
            direction = previous_direction
            if previous_direction == -1 and close_value > prev_upper:
                direction = 1
            elif previous_direction == 1 and close_value < prev_lower:
                direction = -1
            group['up'].append(lower)
            group['dn'].append(upper)
            group['lower_list'].append(lower)
            group['upper_list'].append(upper)
            group['buy'].append(1 if direction == 1 and previous_direction == -1 else 0)
            group['sell'].append(1 if direction == -1 and previous_direction == 1 else 0)
            group['lower'] = lower
            group['upper'] = upper
            group['direction'] = direction
            group['flipped'].append(direction != previous_direction)
            if direction != previous_direction:
                group['flipDir'] = direction
                group['flipIndex'] = index
            group['dirs'].append(direction)
        bull_count = sum(1 for group in groups if group['direction'] == 1)
        bear_count = len(groups) - bull_count
        sup_any = 0
        res_any = 0
        res_sup_flag = 0
        res_res_flag = 0
        sup_price = math.nan
        res_price = math.nan
        for group in groups:
            sup = 0
            res = 0
            if index > 0 and math.isfinite(group['atr']):
                tolerance = touch * group['atr']
                distance = rearm * group['atr']
                if group['direction'] == 1:
                    if close_value >= group['lower'] and low <= group['lower'] + tolerance:
                        if group['supArmed']:
                            sup = 1
                            group['supArmed'] = False
                    elif low > group['lower'] + distance:
                        group['supArmed'] = True
                if group['direction'] == -1:
                    if close_value <= group['upper'] and high >= group['upper'] - tolerance:
                        if group['resArmed']:
                            res = 1
                            group['resArmed'] = False
                    elif high < group['upper'] - distance:
                        group['resArmed'] = True
                if group['flipped'][index]:
                    group['supArmed'] = True
                    group['resArmed'] = True
            group['alertSup'].append(sup)
            group['alertRes'].append(res)
            sup_any = max(sup_any, sup)
            res_any = max(res_any, res)
            if sup and bull_count >= needed:
                res_sup_flag = 1
                if not math.isfinite(sup_price):
                    sup_price = group['lower']
            if res and bear_count >= needed:
                res_res_flag = 1
                if not math.isfinite(res_price):
                    res_price = group['upper']
        flipped_now = any(group['flipped'][index] for group in groups)
        recent_bull = sum(1 for group in groups
                          if group['flipDir'] == 1 and group['flipIndex'] >= 0 and index - group['flipIndex'] <= window)
        recent_bear = sum(1 for group in groups
                          if group['flipDir'] == -1 and group['flipIndex'] >= 0 and index - group['flipIndex'] <= window)
        res_bull.append(1 if flipped_now and recent_bull >= needed and bull_count >= needed else 0)
        res_bear.append(1 if flipped_now and recent_bear >= needed and bear_count >= needed else 0)
        res_sup.append(res_sup_flag)
        res_res.append(res_res_flag)
        res_sup_price.append(sup_price)
        res_res_price.append(res_price)
        previous_close = close_value
    return {
        'groups': groups,
        'res_sup': res_sup, 'res_res': res_res,
        'res_sup_price': res_sup_price, 'res_res_price': res_res_price,
        'res_bull': res_bull, 'res_bear': res_bear,
    }


def make_frame(count=420, seed=7):
    rng = np.random.default_rng(seed)
    price = 3400.0
    rows = []
    for index in range(count):
        open_price = price
        close_price = open_price + rng.normal(0, 7)
        high = max(open_price, close_price) + abs(rng.normal(0, 4))
        low = min(open_price, close_price) - abs(rng.normal(0, 4))
        rows.append({'open_time': 1795900000000 + index * 900000,
                     'open': open_price, 'high': high, 'low': low, 'close': close_price,
                     'volume': abs(rng.normal(120, 40))})
        price = close_price
    return pd.DataFrame(rows)


def make_trending_frame(count=420):
    '''每 20 根切换一次 ±3% 方向，制造足够多的三档通道翻转，覆盖共振路径。'''
    price = 100.0
    rows = []
    for index in range(count):
        sign = 1.0 if (index // 20) % 2 == 0 else -1.0
        open_price = price
        close_price = open_price * (1.0 + sign * 0.03)
        high = max(open_price, close_price) * 1.005
        low = min(open_price, close_price) * 0.995
        rows.append({'open_time': 1795900000000 + index * 900000,
                     'open': open_price, 'high': high, 'low': low, 'close': close_price,
                     'volume': 100.0})
        price = close_price
    return pd.DataFrame(rows)


class AtrChannelsTest(unittest.TestCase):
    def setUp(self):
        self.frame = make_frame()
        self.result = compute_channels(self.frame)
        self.expected = reference(self.frame)

    def test_matches_reference_lines_and_directions(self):
        for group, expected_group in zip(self.result['levels'], self.expected['groups']):
            np.testing.assert_allclose(group['lower'], expected_group['lower_list'], equal_nan=True)
            np.testing.assert_allclose(group['upper'], expected_group['upper_list'], equal_nan=True)
            np.testing.assert_array_equal(group['direction'], expected_group['dirs'])
            np.testing.assert_array_equal(group['buy'], np.array(expected_group['buy'], dtype=bool))
            np.testing.assert_array_equal(group['sell'], np.array(expected_group['sell'], dtype=bool))

    def test_matches_reference_alerts_and_resonance(self):
        for group, expected_group in zip(self.result['levels'], self.expected['groups']):
            np.testing.assert_array_equal(group['alert_support'], np.array(expected_group['alertSup'], dtype=bool))
            np.testing.assert_array_equal(group['alert_resistance'], np.array(expected_group['alertRes'], dtype=bool))
        resonance = self.result['resonance']
        for key, expected_key in (('support', 'res_sup'), ('resistance', 'res_res'),
                                  ('bull', 'res_bull'), ('bear', 'res_bear')):
            np.testing.assert_array_equal(resonance[key], np.array(self.expected[expected_key], dtype=bool))
        np.testing.assert_allclose(resonance['support_price'], self.expected['res_sup_price'], equal_nan=True)
        np.testing.assert_allclose(resonance['resistance_price'], self.expected['res_res_price'], equal_nan=True)

    def test_direction_only_flips_on_close_break(self):
        for group in self.result['levels']:
            lower = group['lower']
            upper = group['upper']
            direction = group['direction']
            close = self.frame['close'].to_numpy(dtype=float)
            for index in range(1, len(close)):
                if not np.isfinite(upper[index - 1]) or not np.isfinite(lower[index - 1]):
                    continue
                if direction[index - 1] == 1 and close[index] >= lower[index - 1]:
                    self.assertEqual(direction[index], 1)
                if direction[index - 1] == -1 and close[index] <= upper[index - 1]:
                    self.assertEqual(direction[index], -1)

    def test_no_lookahead_prefix_is_stable(self):
        prefix = self.frame.iloc[:300].copy()
        shorter = compute_channels(prefix)
        for full_group, short_group in zip(self.result['levels'], shorter['levels']):
            np.testing.assert_allclose(full_group['lower'][:300], short_group['lower'], equal_nan=True)
            np.testing.assert_array_equal(full_group['direction'][:300], short_group['direction'])

    def test_wilder_atr_seed(self):
        values = wilder_atr(np.arange(1.0, 11.0), 3)
        self.assertTrue(np.isnan(values[1]))
        self.assertAlmostEqual(values[2], 2.0)
        self.assertAlmostEqual(values[3], (2.0 * 2 + 4.0) / 3)

    def test_resonance_matches_reference_on_flipping_frame(self):
        # 构造强趋势帧让三档通道真实翻转，确保共振路径被覆盖；
        # compute_channels 必须与内联参考实现逐值一致（防止未来翻转泄漏）。
        frame = make_trending_frame()
        result = compute_channels(frame, resonance_window=3)
        expected = reference(frame, resonance_window=3)
        total_flips = sum(int(np.count_nonzero(group['flipped'])) for group in result['levels'])
        self.assertGreater(total_flips, 0, '测试数据未产生任何翻转，共振断言为空')
        resonance = result['resonance']
        for key, expected_key in (('support', 'res_sup'), ('resistance', 'res_res'),
                                  ('bull', 'res_bull'), ('bear', 'res_bear')):
            np.testing.assert_array_equal(
                resonance[key], np.array(expected[expected_key], dtype=bool),
                err_msg=f'resonance {key} 与参考实现不一致')

    def test_resonance_is_prefix_stable(self):
        # 共振判定不得依赖未来数据：前缀结果应与完整结果的前缀段逐位一致。
        full = compute_channels(self.frame, resonance_window=3)
        prefix = compute_channels(self.frame.iloc[:300].copy(), resonance_window=3)
        for key in ('support', 'resistance', 'bull', 'bear'):
            np.testing.assert_array_equal(
                full['resonance'][key][:300], prefix['resonance'][key],
                err_msg=f'resonance {key} 前缀不稳定（存在未来数据泄漏）')


class ChannelParamsTest(unittest.TestCase):
    def test_defaults_are_normalized_unchanged(self):
        self.assertEqual(normalize_params(), dict(CHANNEL_PARAM_DEFAULTS))
        self.assertEqual(normalize_params(None), dict(CHANNEL_PARAM_DEFAULTS))

    def test_invalid_values_are_clamped(self):
        params = normalize_params({'n1': 0, 'm1': -3, 'n2': 12.6, 'count': 9, 'touch': 0, 'n3': 'bad',
                                   'rearm': -1, 'window': -3})
        self.assertEqual(params['n1'], 2)
        self.assertEqual(params['m1'], 0.01)
        self.assertEqual(params['n2'], 13)
        self.assertEqual(params['n3'], CHANNEL_PARAM_DEFAULTS['n3'])
        self.assertEqual(params['count'], 3)
        self.assertEqual(params['touch'], 0.01)
        self.assertEqual(params['rearm'], 0.01)
        self.assertEqual(params['window'], 0)

    def test_levels_from_params_maps_three_groups(self):
        levels = levels_from_params(normalize_params({'n1': 30, 'm1': 3.0, 'n2': 90, 'm2': 9.0, 'n3': 300, 'm3': 30.0}))
        self.assertEqual(levels, (('激进', 30, 3.0), ('保守', 90, 9.0), ('大级别', 300, 30.0)))

    def test_fill_flags_normalized_as_bool(self):
        defaults = normalize_params()
        self.assertTrue(defaults['fill1'])
        self.assertFalse(defaults['fill2'])
        self.assertFalse(defaults['fill3'])
        params = normalize_params({'fill1': False, 'fill2': 'true', 'fill3': 1})
        self.assertFalse(params['fill1'])
        self.assertTrue(params['fill2'])
        self.assertTrue(params['fill3'])

    def test_custom_levels_change_channel_geometry(self):
        frame = make_frame()
        default = compute_channels(frame)
        custom = compute_channels(frame, levels=levels_from_params(normalize_params({'n1': 20, 'm1': 3.0})))
        self.assertEqual([group['period'] for group in custom['levels']], [20, 120, 240])
        self.assertFalse(np.allclose(default['levels'][0]['upper'][-1], custom['levels'][0]['upper'][-1]))


if __name__ == '__main__':
    unittest.main()
