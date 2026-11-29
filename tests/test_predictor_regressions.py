import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from app.core.models import Direction
from app.integration import predictor


def _forecast_context(size=220):
    close = np.linspace(100.0, 160.0, size)
    return {
        'close': close,
        'percentile': np.zeros(size),
        'trend': np.ones(size, dtype=int),
        'vol_bucket': np.ones(size, dtype=int),
        'current_trend': 1,
        'current_vol': 1,
        'last_price': float(close[-1]),
        'current_atr_pct': 0.02,
        'current_percentile': 0.5,
        'condition': '测试形态',
    }


class EmpiricalForecastAlignmentTests(unittest.TestCase):
    @patch.object(predictor, '_forecast_context')
    def test_higher_timeframe_accepts_only_exact_integer_bars(self, context_mock):
        context_mock.return_value = (_forecast_context(), '')
        result = predictor.empirical_forecast(
            pd.DataFrame(),
            timeframe='4h',
            anchor=160.0,
            horizons=(30, 60, 180, 240, 360, 480, 1440),
        )
        for minutes in (240, 480, 1440):
            self.assertEqual(result[minutes]['status'], 'ok', minutes)
        for minutes in (30, 60, 180, 360):
            self.assertEqual(result[minutes]['status'], 'insufficient', minutes)
            self.assertIn('无法精确对齐', result[minutes]['reason'])


class VolatilityNormalizedForecastTests(unittest.TestCase):
    @staticmethod
    def _frame(spike: 'bool') -> 'pd.DataFrame':
        rng = np.random.default_rng(7)
        steps = rng.normal(0.0, 0.3, 400)
        rows = []
        price = 100.0
        for index in range(400):
            open_price = price
            close = price + float(steps[index])
            high = max(open_price, close) + 0.15
            low = min(open_price, close) - 0.15
            if spike and index == 399:
                high = close + 6.0
                low = close - 6.0
            rows.append({
                'open_time': 1_700_000_000_000 + index * 300_000,
                'open': open_price, 'high': high, 'low': low, 'close': close, 'volume': 1.0,
            })
            price = close
        return pd.DataFrame(rows)

    def test_interval_width_follows_current_volatility(self):
        calm = predictor.empirical_forecast(self._frame(False), '5m', None, (15,))[15]
        spiked = predictor.empirical_forecast(self._frame(True), '5m', None, (15,))[15]
        self.assertEqual(calm['status'], 'ok')
        self.assertEqual(spiked['status'], 'ok')
        self.assertTrue(calm.get('vol_normalized'))
        calm_width = calm['high'] - calm['low']
        spiked_width = spiked['high'] - spiked['low']
        self.assertGreater(calm_width, 0)
        self.assertGreater(spiked_width, calm_width * 1.5)


class EstimatedLevelPromotionTests(unittest.TestCase):
    def _analyze(self, direction, estimated_support, estimated_resistance):
        sign = 1 if direction == 'long' else -1
        frame = pd.DataFrame({
            'open_time': np.arange(21, dtype=np.int64) * 86400000,
            'low': np.linspace(90.0, 94.0, 21),
            'high': np.linspace(104.0, 108.0, 21),
        })
        read = SimpleNamespace(
            timeframe='1d', trend=sign, rsi=60.0 if sign > 0 else 40.0,
            close=101.0 if sign > 0 else 99.0, atr=2.0, atr_pct=0.02,
            volume_z=0.0, bandwidth_percentile=0.5,
        )
        setup = {
            'direction': direction, 'level': 100.0,
            'retest_extreme': 99.0 if sign > 0 else 101.0,
            'bars_since': 1, 'distance_atr': 0.2, 'retest_depth_atr': 0.2,
        }
        with (
            patch.object(predictor, '_read_timeframe', return_value=read),
            patch.object(predictor, '_detect_breakout_retest', return_value=setup),
            patch.object(predictor, 'estimate_key_levels', return_value={
                'support': estimated_support, 'resistance': estimated_resistance,
            }),
        ):
            return predictor.analyze('TEST', {'1d': frame}, primary='1d')

    def test_long_promotes_original_estimate_within_005_atr(self):
        result = self._analyze('long', 100.05, 110.0)
        self.assertEqual(result.direction, Direction.LONG)
        self.assertEqual(result.support, 100.05)
        self.assertEqual(result.estimated_support_status, 'confirmed')
        self.assertEqual(result.estimated_resistance_status, 'pending')

    def test_short_promotes_original_estimate_within_005_atr(self):
        result = self._analyze('short', 90.0, 100.05)
        self.assertEqual(result.direction, Direction.SHORT)
        self.assertEqual(result.resistance, 100.05)
        self.assertEqual(result.estimated_resistance_status, 'confirmed')
        self.assertEqual(result.estimated_support_status, 'pending')

    def test_estimate_outside_tolerance_stays_pending(self):
        result = self._analyze('long', 100.2, 110.0)
        self.assertEqual(result.support, 100.0)
        self.assertEqual(result.estimated_support_status, 'pending')


if __name__ == '__main__':
    unittest.main()
