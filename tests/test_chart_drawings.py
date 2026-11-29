import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pandas as pd
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.data.store import SQLiteStore
from app.ui.chart import MarketChart


def _frame(rows: 'int' = 60) -> 'pd.DataFrame':
    start = 1_700_000_000_000
    data = []
    for index in range(rows):
        open_time = start + index * 300_000
        price = 100.0 + index * 0.1
        data.append({
            'open_time': open_time,
            'open': price,
            'high': price + 0.4,
            'low': price - 0.4,
            'close': price + 0.2,
            'volume': 10.0 + index,
        })
    return pd.DataFrame(data)


class ChartDrawingStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SQLiteStore(Path(self.temp.name) / 'drawings_test.db')

    def test_drawing_roundtrip_and_scope_isolation(self):
        first = self.store.save_chart_drawing('BINANCE:ETHUSDT', '15m', 'horizontal', {'price': 3120.5})
        second = self.store.save_chart_drawing('BINANCE:ETHUSDT', '15m', 'trend', {'t1': 1.0, 'p1': 2.0, 't2': 3.0, 'p2': 4.0})
        other_scope = self.store.save_chart_drawing('BINANCE:ETHUSDT', '1h', 'rect', {'t1': 1.0, 'p1': 2.0, 't2': 3.0, 'p2': 4.0})
        self.assertGreater(first, 0)
        self.assertGreater(second, 0)
        self.assertGreater(other_scope, 0)

        items = self.store.chart_drawings('BINANCE:ETHUSDT', '15m')
        self.assertEqual([item['id'] for item in items], [first, second])
        self.assertEqual(items[0]['kind'], 'horizontal')
        self.assertEqual(items[0]['payload']['price'], 3120.5)
        self.assertEqual(len(self.store.chart_drawings('BINANCE:ETHUSDT', '1h')), 1)
        self.assertEqual(self.store.chart_drawings('BINANCE:BTCUSDT', '15m'), [])

    def test_delete_and_clear(self):
        first = self.store.save_chart_drawing('BINANCE:ETHUSDT', '15m', 'horizontal', {'price': 3000.0})
        self.store.save_chart_drawing('BINANCE:ETHUSDT', '15m', 'trend', {'t1': 1.0, 'p1': 2.0, 't2': 3.0, 'p2': 4.0})
        self.assertTrue(self.store.delete_chart_drawing(first))
        self.assertFalse(self.store.delete_chart_drawing(first))
        remaining = self.store.chart_drawings('BINANCE:ETHUSDT', '15m')
        self.assertEqual(len(remaining), 1)
        self.assertEqual(self.store.clear_chart_drawings('BINANCE:ETHUSDT', '15m'), 1)
        self.assertEqual(self.store.chart_drawings('BINANCE:ETHUSDT', '15m'), [])

    def test_update_payload(self):
        drawing_id = self.store.save_chart_drawing('BINANCE:ETHUSDT', '15m', 'horizontal', {'price': 3000.0})
        self.assertTrue(self.store.update_chart_drawing(drawing_id, {'price': 3010.0}))
        self.assertEqual(self.store.chart_drawings('BINANCE:ETHUSDT', '15m')[0]['payload']['price'], 3010.0)
        self.assertFalse(self.store.update_chart_drawing(99999, {'price': 1.0}))

    def test_broken_payload_is_skipped(self):
        with self.store._connection() as connection:
            connection.execute(
                'INSERT INTO chart_drawings (symbol, timeframe, kind, payload, created_at) VALUES (?, ?, ?, ?, ?)',
                ('BINANCE:ETHUSDT', '15m', 'trend', 'not-json', 1),
            )
        self.assertEqual(self.store.chart_drawings('BINANCE:ETHUSDT', '15m'), [])


class ChartDrawingRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.chart = MarketChart()
        self.chart.resize(800, 600)
        self.chart.show()
        QApplication.processEvents()
        self.chart.update_market(_frame(), 300)
        QApplication.processEvents()

    def test_draw_mode_toggle_sets_cursor(self):
        self.chart.set_draw_mode('trend')
        self.assertEqual(self.chart._draw_mode, 'trend')
        self.chart.set_draw_mode('unknown')
        self.assertIsNone(self.chart._draw_mode)

    def test_drawings_are_rendered_and_hit_testable(self):
        items = [
            {'id': 1, 'kind': 'horizontal', 'payload': {'price': 105.0}},
            {'id': 2, 'kind': 'trend', 'payload': {'t1': 1_700_000_000.0, 'p1': 100.0, 't2': 1_700_006_000.0, 'p2': 106.0}},
            {'id': 3, 'kind': 'rect', 'payload': {'t1': 1_700_001_000.0, 'p1': 101.0, 't2': 1_700_004_000.0, 'p2': 103.0}},
        ]
        self.chart.set_drawings(items)
        self.assertEqual(len(self.chart._drawing_items), 3)
        view_box = self.chart.price_plot.vb
        line_point = view_box.mapViewToScene(QPointF(1_700_002_000.0, 105.0))
        self.assertEqual(self.chart._hit_test(line_point), 1)
        self.assertIsNone(self.chart._hit_test(view_box.mapViewToScene(QPointF(1_700_002_000.0, 120.0))))

    def test_render_survives_market_refresh(self):
        self.chart.set_drawings([{'id': 9, 'kind': 'rect', 'payload': {'t1': 1_700_001_000.0, 'p1': 101.0, 't2': 1_700_004_000.0, 'p2': 103.0}}])
        self.chart.update_market(_frame(), 300)
        self.assertEqual(len(self.chart._drawing_items), 1)
        self.assertEqual(len(self.chart._rect_items), 1)

    def test_invalid_payload_does_not_raise(self):
        self.chart.set_drawings([{'id': 1, 'kind': 'trend', 'payload': {}}, {'id': 2, 'kind': 'rect', 'payload': 'oops'}])
        self.assertEqual(len(self.chart._drawing_items), 0)

    def test_mouse_drag_creates_trend_drawing(self):
        events = []
        self.chart.drawing_created.connect(lambda kind, payload: events.append((kind, payload)))
        self.chart.set_draw_mode('trend')
        start = self._viewport_point(1_700_001_000.0, 102.0)
        end = self._viewport_point(1_700_004_000.0, 104.0)
        QTest.mousePress(self.chart.viewport(), Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(self.chart.viewport(), end)
        QTest.mouseRelease(self.chart.viewport(), Qt.MouseButton.LeftButton, pos=end)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], 'trend')
        self.assertGreater(events[0][1]['t2'], events[0][1]['t1'])

    def test_mouse_click_creates_horizontal_line(self):
        events = []
        self.chart.drawing_created.connect(lambda kind, payload: events.append((kind, payload)))
        self.chart.set_snap_enabled(False)
        self.chart.set_draw_mode('horizontal')
        QTest.mouseClick(self.chart.viewport(), Qt.MouseButton.LeftButton, pos=self._viewport_point(1_700_002_000.0, 103.0))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], 'horizontal')
        self.assertAlmostEqual(events[0][1]['price'], 103.0, delta=1.0)

    def test_mouse_click_snaps_to_candle_price(self):
        events = []
        self.chart.drawing_created.connect(lambda kind, payload: events.append((kind, payload)))
        self.chart.set_draw_mode('horizontal')
        QTest.mouseClick(self.chart.viewport(), Qt.MouseButton.LeftButton, pos=self._viewport_point(1_700_002_000.0, 103.1))
        self.assertEqual(len(events), 1)
        frame = _frame()
        allowed = set()
        for _, row in frame.iterrows():
            allowed.update({round(float(row['open']), 6), round(float(row['high']), 6), round(float(row['low']), 6), round(float(row['close']), 6)})
        self.assertIn(round(events[0][1]['price'], 6), allowed)

    def test_dragging_horizontal_line_updates_payload(self):
        self.chart.set_snap_enabled(False)
        self.chart.set_drawings([{'id': 7, 'kind': 'horizontal', 'payload': {'price': 105.0}}])
        updated = []
        self.chart.drawing_updated.connect(lambda drawing_id, payload: updated.append((drawing_id, payload)))
        start = self._viewport_point(1_700_002_000.0, 105.0)
        end = self._viewport_point(1_700_002_000.0, 106.5)
        QTest.mousePress(self.chart.viewport(), Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(self.chart.viewport(), end)
        QTest.mouseRelease(self.chart.viewport(), Qt.MouseButton.LeftButton, pos=end)
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0][0], 7)
        self.assertAlmostEqual(updated[0][1]['price'], 106.5, delta=0.2)

    def test_dragging_trend_endpoint_updates_payload(self):
        self.chart.set_snap_enabled(False)
        self.chart.set_drawings([{'id': 3, 'kind': 'trend', 'payload': {'t1': 1_700_001_000.0, 'p1': 101.0, 't2': 1_700_004_000.0, 'p2': 104.0}}])
        updated = []
        self.chart.drawing_updated.connect(lambda drawing_id, payload: updated.append((drawing_id, payload)))
        start = self._viewport_point(1_700_004_000.0, 104.0)
        end = self._viewport_point(1_700_005_000.0, 105.0)
        QTest.mousePress(self.chart.viewport(), Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(self.chart.viewport(), end)
        QTest.mouseRelease(self.chart.viewport(), Qt.MouseButton.LeftButton, pos=end)
        self.assertEqual(len(updated), 1)
        payload = updated[0][1]
        self.assertAlmostEqual(payload['p1'], 101.0, delta=0.01)
        self.assertAlmostEqual(payload['p2'], 105.0, delta=0.3)

    def test_hidden_drawings_are_not_interactive(self):
        self.chart.set_drawings([{'id': 5, 'kind': 'horizontal', 'payload': {'price': 105.0}}])
        self.chart.set_drawings_visible(False)
        self.assertFalse(self.chart._drawing_items[0].isVisible())
        self.assertIsNone(self.chart._edit_target(self.chart.price_plot.vb.mapViewToScene(QPointF(1_700_002_000.0, 105.0))))

    def test_manual_zoom_survives_refresh_until_reset(self):
        self.chart.price_plot.vb.setXRange(1_700_001_000.0, 1_700_002_000.0, padding=0.0)
        self.chart._on_manual_view()
        before = self.chart.price_plot.vb.viewRange()[0]
        self.chart.update_market(_frame(), 300)
        QApplication.processEvents()
        after = self.chart.price_plot.vb.viewRange()[0]
        self.assertAlmostEqual(after[0], before[0], delta=5.0)
        self.assertAlmostEqual(after[1], before[1], delta=5.0)
        self.chart.reset_view()
        self.chart.update_market(_frame(), 300)
        QApplication.processEvents()
        reset_range = self.chart.price_plot.vb.viewRange()[0]
        self.assertGreater(reset_range[1] - reset_range[0], (before[1] - before[0]) * 2)

    def _viewport_point(self, timestamp: 'float', price: 'float') -> 'QPoint':
        scene_point = self.chart.price_plot.vb.mapViewToScene(QPointF(timestamp, price))
        return self.chart.mapFromScene(scene_point)


if __name__ == '__main__':
    unittest.main()
