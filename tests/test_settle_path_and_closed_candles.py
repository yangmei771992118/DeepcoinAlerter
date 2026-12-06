import unittest
from unittest.mock import MagicMock

from app.integration.worker import AitradeWorker, _closed_candles


def _candle(ts: int, price: float) -> dict:
    return {'ts': ts, 'open': price, 'high': price, 'low': price, 'close': price}


class ClosedCandlesFeedCheckTests(unittest.TestCase):
    def test_default_drops_last_bar_without_clock(self):
        items = [(100, _candle(100, 10)), (200, _candle(200, 11)), (300, _candle(300, 12))]
        self.assertEqual([c['ts'] for c in _closed_candles(items)], [100, 200])

    def test_empty_returns_empty(self):
        self.assertEqual(_closed_candles([]), [])
        self.assertEqual(_closed_candles([], 300_000, 1_000_000), [])

    def test_keeps_last_bar_when_feed_omitted_unclosed_bar(self):
        period_ms = 300_000  # 5m
        ts0 = 1_000_000_000  # 秒
        items = [(ts0, _candle(ts0, 10)), (ts0 + 300, _candle(ts0 + 300, 11))]
        now_ms_value = (ts0 + 300) * 1000 + period_ms  # 最后一根已收盘，feed 未给未收盘线
        result = _closed_candles(items, period_ms, now_ms_value)
        self.assertEqual([c['ts'] for c in result], [ts0, ts0 + 300])

    def test_drops_last_bar_when_still_forming(self):
        period_ms = 300_000
        ts0 = 1_000_000_000
        items = [(ts0, _candle(ts0, 10)), (ts0 + 300, _candle(ts0 + 300, 11))]
        now_ms_value = (ts0 + 300) * 1000 + period_ms - 1  # 最后一根尚未收盘
        result = _closed_candles(items, period_ms, now_ms_value)
        self.assertEqual([c['ts'] for c in result], [ts0])


class SettlePathTests(unittest.TestCase):
    PERIOD_MS = 900_000  # 15m

    def _worker(self) -> AitradeWorker:
        worker = AitradeWorker.__new__(AitradeWorker)
        worker.store = MagicMock()
        worker.error_occurred = MagicMock()
        worker._pending = {}
        return worker

    @staticmethod
    def _bars(rows):
        return {ot: {'high': h, 'low': l, 'close': c} for ot, h, l, c in rows}

    def test_stop_loss_touched_first_counts_as_miss(self):
        worker = self._worker()
        bar_time = 10_000_000
        due = bar_time + 4 * self.PERIOD_MS
        worker._pending['X'] = [{
            'id': 1, 'direction': 'long', 'price': 100.0, 'bar_time': bar_time,
            'due_bar_time': due, 'stop_loss': 99.0, 'take_profit': 103.0, 'atr_pct': 0.01,
        }]
        bars = self._bars([
            (bar_time + 1 * self.PERIOD_MS, 100.5, 98.5, 100.2),  # 先触止损
            (bar_time + 2 * self.PERIOD_MS, 102, 100, 101),
            (bar_time + 3 * self.PERIOD_MS, 104, 102, 103),
            (due, 106, 105, 105.5),  # 到期收 105.5，但已止损
        ])
        worker._settle('X', bars, self.PERIOD_MS)
        args = worker.store.settle_aitrade_event.call_args.args
        self.assertEqual(args[1], 'miss')
        self.assertAlmostEqual(args[2], 99.0)
        self.assertEqual(args[3], 0)

    def test_take_profit_touched_counts_as_hit_and_effective(self):
        worker = self._worker()
        bar_time = 10_000_000
        due = bar_time + 4 * self.PERIOD_MS
        worker._pending['X'] = [{
            'id': 2, 'direction': 'long', 'price': 100.0, 'bar_time': bar_time,
            'due_bar_time': due, 'stop_loss': 98.0, 'take_profit': 103.0, 'atr_pct': 0.01,
        }]
        bars = self._bars([
            (bar_time + 1 * self.PERIOD_MS, 103.5, 99.5, 103.2),  # 先触止盈
            (due, 97, 96, 96.5),  # 到期大跌，但已止盈
        ])
        worker._settle('X', bars, self.PERIOD_MS)
        args = worker.store.settle_aitrade_event.call_args.args
        self.assertEqual(args[1], 'hit')
        self.assertEqual(args[3], 1)

    def test_short_stop_loss_touched_counts_as_miss(self):
        worker = self._worker()
        bar_time = 10_000_000
        due = bar_time + 4 * self.PERIOD_MS
        worker._pending['X'] = [{
            'id': 3, 'direction': 'short', 'price': 100.0, 'bar_time': bar_time,
            'due_bar_time': due, 'stop_loss': 101.5, 'take_profit': 96.0, 'atr_pct': 0.01,
        }]
        bars = self._bars([
            (bar_time + 1 * self.PERIOD_MS, 102.0, 99.0, 101.8),  # 先触止损(high>=101.5)
            (due, 90, 89, 89.5),
        ])
        worker._settle('X', bars, self.PERIOD_MS)
        args = worker.store.settle_aitrade_event.call_args.args
        self.assertEqual(args[1], 'miss')

    def test_fallback_to_close_when_levels_missing(self):
        worker = self._worker()
        bar_time = 10_000_000
        due = bar_time + 4 * self.PERIOD_MS
        worker._pending['X'] = [{
            'id': 4, 'direction': 'long', 'price': 100.0, 'bar_time': bar_time,
            'due_bar_time': due, 'stop_loss': 0.0, 'take_profit': 0.0, 'atr_pct': 0.01,
        }]
        bars = self._bars([(due, 102, 101, 101.5)])
        worker._settle('X', bars, self.PERIOD_MS)
        args = worker.store.settle_aitrade_event.call_args.args
        self.assertEqual(args[1], 'hit')


if __name__ == '__main__':
    unittest.main()
