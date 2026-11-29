import tempfile
import unittest
from pathlib import Path

from app.core.models import now_ms
from app.data.store import SQLiteStore


class RegimeHealthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SQLiteStore(Path(self.temp.name) / 'regime_test.db')
        self.symbol = 'BINANCE:TESTUSDT'

    def _add(self, index: 'int', trend, vol_bucket, hit: 'int', covered: 'bool', atr_pct=None):
        anchor = 100.0
        predicted = 101.0
        low = 99.0 if covered else 102.5
        high = 103.0
        actual = 100.5 if covered else 103.5
        sample_id = self.store.save_forecast_sample({
            'symbol': self.symbol,
            'source_timeframe': '5m',
            'horizon_minutes': 15,
            'anchor': anchor,
            'predicted': predicted,
            'low': low,
            'high': high,
            'prob_up': 0.6,
            'samples': 50,
            'created_at': now_ms() - index * 300000,
            'due_at': now_ms() - index * 300000 + 15 * 60000,
            'trend': trend,
            'vol_bucket': vol_bucket,
            'atr_pct': atr_pct,
        })
        self.assertGreater(sample_id, 0)
        self.store.settle_forecast_sample(sample_id, actual, abs(actual - predicted) / predicted * 100.0, hit)

    def test_regimes_are_grouped_and_marked(self):
        for index in range(25):
            self._add(index, 1, 1, 1, True)
        for index in range(25, 30):
            self._add(index, -1, 0, 0, False)
        for index in range(30, 33):
            self._add(index, None, None, 1, True)

        health = self.store.forecast_health(7, symbol=self.symbol)
        summary = health['horizons'][15]
        self.assertEqual(summary['settled'], 33)
        regimes = {item['label']: item for item in summary['regimes']}
        self.assertEqual(set(regimes), {'多头·中波动', '空头·低波动'})
        bullish = regimes['多头·中波动']
        self.assertEqual(bullish['settled'], 25)
        self.assertTrue(bullish['sufficient'])
        self.assertAlmostEqual(bullish['dir_rate'], 1.0)
        self.assertAlmostEqual(bullish['coverage'], 1.0)
        bearish = regimes['空头·低波动']
        self.assertEqual(bearish['settled'], 5)
        self.assertFalse(bearish['sufficient'])
        self.assertAlmostEqual(bearish['dir_rate'], 0.0)
        self.assertAlmostEqual(bearish['coverage'], 0.0)

    def test_samples_without_regime_are_excluded_from_strata(self):
        for index in range(25):
            self._add(index, None, None, 1, True)
        summary = self.store.forecast_health(7, symbol=self.symbol)['horizons'][15]
        self.assertEqual(summary['settled'], 25)
        self.assertEqual(summary['regimes'], [])


if __name__ == '__main__':
    unittest.main()
