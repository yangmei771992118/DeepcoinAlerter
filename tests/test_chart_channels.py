import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6.QtWidgets import QApplication

from app.ui.chart import MarketChart


def _frame(rows: int = 400) -> 'pd.DataFrame':
    rng = np.random.default_rng(11)
    price = 3400.0
    data = []
    for index in range(rows):
        open_price = price
        close_price = open_price + rng.normal(0, 6)
        data.append({
            'open_time': 1_700_000_000_000 + index * 300_000,
            'open': open_price,
            'high': max(open_price, close_price) + abs(rng.normal(0, 3)),
            'low': min(open_price, close_price) - abs(rng.normal(0, 3)),
            'close': close_price,
            'volume': abs(rng.normal(100, 20)),
        })
        price = close_price
    return pd.DataFrame(data)


class ChartChannelsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.chart = MarketChart()
        self.chart.resize(900, 600)
        self.channel_names = lambda: [item.name() for item in self.chart.price_plot.listDataItems() if item.name()]
        self.fill_items = lambda: [item for item in self.chart.price_plot.items if isinstance(item, pg.FillBetweenItem)]

    def test_channels_drawn_and_can_be_disabled(self):
        self.assertTrue(self.chart._channels_enabled)
        self.chart.update_market(_frame(), 300)
        names = self.channel_names()
        self.assertTrue(any(name in ('激进支撑', '激进压力') for name in names))
        self.assertTrue(any(name in ('保守支撑', '保守压力') for name in names))
        self.chart.set_channels_enabled(False)
        remaining = self.channel_names()
        self.assertFalse(any('激进' in name for name in remaining))
        self.assertFalse(any('保守' in name for name in remaining))
        self.chart.set_channels_enabled(True)
        self.assertTrue(any('激进' in name for name in self.channel_names()))

    def test_short_frame_without_level_three_does_not_fail(self):
        self.chart.update_market(_frame(120), 300)
        names = self.channel_names()
        self.assertFalse(any('大级别' in name for name in names))

    def test_aggressive_trend_fill_band_drawn_and_removed(self):
        self.chart.update_market(_frame(), 300)
        fills = self.fill_items()
        self.assertTrue(fills)
        colors = [fill.brush().color() for fill in fills]
        self.assertTrue(all(0.05 <= color.alphaF() <= 0.15 for color in colors))
        self.assertTrue(any(color.green() == 184 and color.red() == 0 for color in colors))
        self.chart.set_channels_enabled(False)
        self.assertEqual(self.fill_items(), [])

    def test_fill_toggles_follow_channel_params(self):
        self.chart.set_channel_params({'fill1': False, 'fill2': False, 'fill3': False})
        self.chart.update_market(_frame(), 300)
        self.assertEqual(self.fill_items(), [])
        self.chart.set_channel_params({'fill2': True})
        self.assertTrue(self.fill_items())
        self.chart.set_channel_params({'fill2': False, 'fill1': True})
        self.assertTrue(self.fill_items())


if __name__ == '__main__':
    unittest.main()
