import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.data.store import SQLiteStore
from app.integration.worker import AitradeWorker, _SymbolState


class ForecastSamplingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SQLiteStore(Path(self.temp.name) / 'forecast_test.db')
        self.symbol = 'BINANCE:TESTUSDT'
        self.anchor_time = 1_700_001_000_000
        self.worker = self._new_worker()
        self.state = _SymbolState(['15m'])

    def _new_worker(self):
        return AitradeWorker(
            token='', symbols=[self.symbol, 'BINANCE:OTHERUSDT'], timeframe='15m',
            store=self.store, sound_enabled=False,
        )

    def _projections(self, horizons=(5, 10)):
        result = {'_meta': {'status': 'ok', 'source': '5m'}}
        for minutes in horizons:
            result[minutes] = {
                'status': 'ok', 'anchor': 100.0, 'price': 110.0,
                'low': 90.0, 'high': 120.0, 'prob_up': 0.6, 'samples': 50,
            }
        return result

    def _record(self, horizons=(5, 10)):
        self.worker._record_forecast(
            self.state, self.symbol, self._projections(horizons),
            [(self.anchor_time - 300000, 199.0), (self.anchor_time, 200.0)],
        )

    def _rows(self):
        connection = sqlite3.connect(self.store.database_path)
        connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute('SELECT * FROM forecast_samples ORDER BY horizon_minutes, symbol').fetchall()
            return [dict(row) for row in rows]
        finally:
            connection.close()

    def test_anchor_scaling_due_and_per_bar_deduplication(self):
        self.assertEqual(self.anchor_time % 300000, 0)
        self._record()
        rows = self._rows()
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(row['created_at'], self.anchor_time)
            self.assertEqual(row['due_at'], self.anchor_time + row['horizon_minutes'] * 60000)
            self.assertEqual(row['anchor'], 200.0)
            self.assertEqual(row['predicted'], 220.0)
            self.assertEqual(row['low'], 180.0)
            self.assertEqual(row['high'], 240.0)
        self.assertEqual(self.state.last_forecast_bar, self.anchor_time)
        self._record()
        self.assertEqual(len(self._rows()), 2)
        self.assertEqual(len(self.worker._forecast_pending), 2)

    def test_records_market_regime_fields(self):
        projections = self._projections((5,))
        projections['_meta'].update({'trend': 1, 'vol_bucket': 2, 'atr_pct': 0.0123})
        self.worker._record_forecast(
            self.state, self.symbol, projections, [(self.anchor_time, 200.0)],
        )
        row = self._rows()[0]
        self.assertEqual(row['trend'], 1)
        self.assertEqual(row['vol_bucket'], 2)
        self.assertAlmostEqual(row['atr_pct'], 0.0123)

    def test_database_unique_key_deduplicates_across_worker_instances(self):
        self._record(horizons=(5,))
        restarted = self._new_worker()
        restarted_state = _SymbolState(['15m'])
        restarted._record_forecast(
            restarted_state, self.symbol, self._projections((5,)), [(self.anchor_time, 200.0)],
        )
        self.assertEqual(len(self._rows()), 1)
        self.assertEqual(restarted._forecast_pending, [])

        restarted._record_forecast(
            restarted_state, 'BINANCE:OTHERUSDT', self._projections((5,)),
            [(self.anchor_time + 300000, 200.0)],
        )
        self.assertEqual(len(self._rows()), 2)

    def test_new_sample_waits_for_exact_due_close_then_settles(self):
        self._record(horizons=(5,))
        due = self.anchor_time + 300000
        self.worker._settle_forecasts(self.symbol, [(self.anchor_time, 200.0)])
        self.assertEqual(len(self.store.pending_forecast_samples(self.symbol)), 1)
        self.assertEqual(len(self.worker._forecast_pending), 1)

        self.worker._settle_forecasts(self.symbol, [(due, 205.0)])
        self.assertEqual(self.worker._forecast_pending, [])
        row = self._rows()[0]
        self.assertEqual(row['actual'], 205.0)
        self.assertEqual(row['direction_hit'], 1)
        self.assertAlmostEqual(row['abs_error_pct'], abs(205.0 / 220.0 - 1.0) * 100.0)

    def test_aligned_sample_with_missing_target_is_dropped_after_timeout(self):
        self._record(horizons=(5,))
        due = self.anchor_time + 300000
        self.worker._settle_forecasts(self.symbol, [(due + 6 * 300000, 250.0)])
        self.assertEqual(len(self._rows()), 1)
        self.assertEqual(len(self.worker._forecast_pending), 1)
        self.worker._settle_forecasts(self.symbol, [(due + 7 * 300000, 250.0)])
        self.assertEqual(self._rows(), [])
        self.assertEqual(self.worker._forecast_pending, [])

    def test_legacy_unaligned_sample_uses_next_closed_candle(self):
        sample_id = self.store.save_forecast_sample({
            'symbol': self.symbol, 'source_timeframe': '5m', 'horizon_minutes': 5,
            'anchor': 100.0, 'predicted': 110.0, 'low': 90.0, 'high': 120.0,
            'created_at': 1000, 'due_at': 1500,
        })
        row = self.store.pending_forecast_samples(self.symbol)[0]
        self.assertEqual(row['id'], sample_id)
        self.worker._forecast_pending = [row]
        self.worker._settle_forecasts(self.symbol, [(1000, 100.0), (2000, 102.0)])
        row = self._rows()[0]
        self.assertEqual(row['actual'], 102.0)
        self.assertEqual(row['direction_hit'], 1)
        self.assertEqual(self.worker._forecast_pending, [])


if __name__ == '__main__':
    unittest.main()
