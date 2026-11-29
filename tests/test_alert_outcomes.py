import tempfile
import unittest
from pathlib import Path

from app.core.models import now_ms
from app.data.store import SQLiteStore


class AlertOutcomesChannelTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SQLiteStore(Path(self.temp.name) / 'alert_outcomes.db')
        self.symbol = 'BINANCE:TESTUSDT'

    def _seed_candles(self, close: 'float') -> 'int':
        start = int(now_ms() // 1000) - 7200
        start -= start % 300
        candles = []
        for index in range(13):
            candles.append({'ts': start + index * 300, 'open': close, 'high': close + 1.0,
                            'low': close - 1.0, 'close': close})
        self.store.upsert_raw_candles(self.symbol, '5m', candles)
        return start

    def _save_event(self, direction: 'str', price: 'float', created_at: 'int') -> 'None':
        self.store.save_aitrade_event({
            'symbol': self.symbol, 'timeframe': '15m', 'kind': 'channel', 'direction': direction,
            'price': price, 'message': f'TESTUSDT ATR通道共振 {"支撑" if direction == "up" else "压力"}',
            'created_at': created_at,
        })

    def test_channel_events_grouped_as_channel_category(self):
        start = self._seed_candles(101.0)
        self._save_event('up', 100.0, start * 1000)
        self._save_event('down', 102.0, start * 1000)
        rows = self.store.alert_outcomes(1, symbol=self.symbol)
        grouped = {(row['category'], row['direction']): row for row in rows}
        up = grouped[('channel', 'up')]
        self.assertEqual(up['samples'], 1)
        self.assertAlmostEqual(up['horizons']['15']['hit_rate'], 1.0)
        down = grouped[('channel', 'down')]
        self.assertEqual(down['samples'], 1)
        self.assertAlmostEqual(down['horizons']['15']['hit_rate'], 1.0)

    def test_channel_miss_counts_as_zero_hit(self):
        start = self._seed_candles(99.0)
        self._save_event('up', 100.0, start * 1000)
        rows = self.store.alert_outcomes(1, symbol=self.symbol)
        up = [row for row in rows if row['category'] == 'channel' and row['direction'] == 'up'][0]
        self.assertAlmostEqual(up['horizons']['15']['hit_rate'], 0.0)


if __name__ == '__main__':
    unittest.main()
