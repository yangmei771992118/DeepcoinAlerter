import os
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pandas as pd
from PySide6.QtWidgets import QApplication

from app.integration import worker as worker_module
from app.integration.worker import AitradeWorker, _SymbolState


def _frame(rows: int = 80) -> 'pd.DataFrame':
    start = 1_700_000_000_000
    data = []
    for index in range(rows):
        price = 3000.0 + index * 0.5
        data.append({'open_time': start + index * 900_000, 'open': price, 'high': price + 1.0,
                     'low': price - 1.0, 'close': price + 0.2, 'volume': 10.0})
    return pd.DataFrame(data)


def _channels(size: int, support: bool = True) -> 'dict':
    flag = np.zeros(size, dtype=bool)
    price = np.full(size, np.nan)
    if support:
        flag[-1] = True
        price[-1] = 2990.0
    empty = np.zeros(size, dtype=bool)
    return {
        'length': size,
        'levels': [
            {'name': '激进', 'direction': np.ones(size, dtype=int),
             'lower': np.full(size, 2990.0), 'upper': np.full(size, 3010.0)},
            {'name': '保守', 'direction': np.ones(size, dtype=int),
             'lower': np.full(size, 2980.0), 'upper': np.full(size, 3020.0)},
            {'name': '大级别', 'direction': np.ones(size, dtype=int),
             'lower': np.full(size, 2970.0), 'upper': np.full(size, 3030.0)},
        ],
        'resonance': {'support': flag, 'support_price': price, 'resistance': empty,
                      'resistance_price': np.full(size, np.nan), 'bull': empty, 'bear': empty},
    }


class ChannelAlertTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.worker = AitradeWorker('token', ['BINANCE:ETHUSDT'], '15m')
        self.state = _SymbolState(['15m'])
        self.frame = _frame()

    def tearDown(self):
        self.worker.deleteLater()

    def test_default_sound_category_enabled(self):
        self.assertTrue(self.worker.sound_categories.get('channel'))

    def test_first_cycle_seeds_without_alert(self):
        with mock.patch.object(worker_module, 'compute_channels', return_value=_channels(len(self.frame))):
            self.assertIsNone(self.worker._channel_alert(self.state, 'BINANCE:ETHUSDT', self.frame))

    def test_resonance_support_alert_once_per_bar(self):
        seeded = self.frame.iloc[:-1]
        with mock.patch.object(worker_module, 'compute_channels', return_value=_channels(len(seeded))):
            self.worker._channel_alert(self.state, 'BINANCE:ETHUSDT', seeded)
        with mock.patch.object(worker_module, 'compute_channels', return_value=_channels(len(self.frame))):
            payload = self.worker._channel_alert(self.state, 'BINANCE:ETHUSDT', self.frame)
            self.assertIsNotNone(payload)
            self.assertEqual(payload['category'], 'channel')
            self.assertEqual(payload['direction'], 'up')
            self.assertTrue(payload['sound'])
            self.assertIn('共振支撑', payload['title'])
            self.assertIn('不构成入场信号', payload['message'])
            self.assertIsNone(self.worker._channel_alert(self.state, 'BINANCE:ETHUSDT', self.frame))

    def test_channel_sound_can_be_muted(self):
        self.worker.set_sound_categories({'channel': False})
        seeded = self.frame.iloc[:-1]
        with mock.patch.object(worker_module, 'compute_channels', return_value=_channels(len(seeded))):
            self.worker._channel_alert(self.state, 'BINANCE:ETHUSDT', seeded)
        with mock.patch.object(worker_module, 'compute_channels', return_value=_channels(len(self.frame))):
            payload = self.worker._channel_alert(self.state, 'BINANCE:ETHUSDT', self.frame)
            self.assertIsNotNone(payload)
            self.assertFalse(payload['sound'])

    def test_channel_summary_uses_active_side(self):
        data = _channels(len(self.frame))
        data['levels'][1]['direction'] = -np.ones(len(self.frame), dtype=int)
        with mock.patch.object(worker_module, 'compute_channels', return_value=data):
            summary = self.worker._channel_summary(self.frame)
        self.assertEqual(summary[0], {'name': '激进', 'direction': 'up', 'price': 2990.0})
        self.assertEqual(summary[1], {'name': '保守', 'direction': 'down', 'price': 3020.0})
        self.assertEqual(summary[2]['price'], 2970.0)

    def test_channel_summary_skips_short_frames(self):
        with mock.patch.object(worker_module, 'compute_channels') as mocked:
            self.assertEqual(self.worker._channel_summary(self.frame.iloc[:30]), [])
        mocked.assert_not_called()

    def test_channels_disabled_skips_alert_and_summary(self):
        self.worker.set_channels_enabled(False)
        with mock.patch.object(worker_module, 'compute_channels') as mocked:
            self.assertIsNone(self.worker._channel_alert(self.state, 'BINANCE:ETHUSDT', self.frame))
            self.assertEqual(self.worker._channel_summary(self.frame), [])
        mocked.assert_not_called()
        self.worker.set_channels_enabled(True)
        with mock.patch.object(worker_module, 'compute_channels', return_value=_channels(len(self.frame))):
            self.assertTrue(self.worker._channel_summary(self.frame))

    def test_channels_disabled_from_constructor(self):
        worker = AitradeWorker('token', ['BINANCE:ETHUSDT'], '15m', channels_enabled=False)
        self.assertFalse(worker.channels_enabled)
        worker.deleteLater()

    def test_reenable_seeds_baseline_again(self):
        seeded = self.frame.iloc[:-1]
        with mock.patch.object(worker_module, 'compute_channels', return_value=_channels(len(seeded))):
            self.worker._channel_alert(self.state, 'BINANCE:ETHUSDT', seeded)
        self.worker.set_channels_enabled(False)
        with mock.patch.object(worker_module, 'compute_channels', return_value=_channels(len(self.frame))):
            self.assertIsNone(self.worker._channel_alert(self.state, 'BINANCE:ETHUSDT', self.frame))
        self.worker.set_channels_enabled(True)
        with mock.patch.object(worker_module, 'compute_channels', return_value=_channels(len(self.frame))):
            self.assertIsNone(self.worker._channel_alert(self.state, 'BINANCE:ETHUSDT', self.frame))

    def test_channel_params_flow_into_compute(self):
        with mock.patch.object(worker_module, 'compute_channels', return_value=_channels(len(self.frame))) as mocked:
            self.worker.set_channel_params({'n1': 30, 'm1': 3.0, 'touch': 0.3, 'count': 3,
                                            'rearm': 1.2, 'window': 5})
            self.worker._channel_summary(self.frame)
        kwargs = mocked.call_args.kwargs
        self.assertAlmostEqual(kwargs['touch_atr'], 0.3)
        self.assertAlmostEqual(kwargs['rearm_atr'], 1.2)
        self.assertEqual(kwargs['resonance_count'], 3)
        self.assertEqual(kwargs['resonance_window'], 5)
        self.assertEqual(kwargs['levels'][0], ('激进', 30, 3.0))


if __name__ == '__main__':
    unittest.main()
