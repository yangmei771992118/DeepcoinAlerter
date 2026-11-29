import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QTableWidgetItem

from app.core.formatting import round_percent
from app.integration.predictor import confidence_text
from app.integration.worker import AitradeWorker
from app.ui.aitrade_widget import (
    AitradeWidget, _channel_summary_html, _channel_summary_text, _direction_uncertain, _estimated_level_state, _level_value_html,
)


class ProbabilityDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_half_up_rounding_and_uncertain_boundaries(self):
        self.assertEqual(round_percent(0.4495, from_fraction=True), 45.0)
        self.assertEqual(round_percent(0.5501, from_fraction=True), 55.0)
        self.assertEqual(round_percent(0.5505, from_fraction=True), 55.1)
        self.assertTrue(_direction_uncertain(0.4495))
        self.assertTrue(_direction_uncertain(0.5501))
        self.assertFalse(_direction_uncertain(0.4494))
        self.assertFalse(_direction_uncertain(0.5505))
        self.assertEqual(confidence_text(44.95), '震荡/方向不明')
        self.assertEqual(confidence_text(55.01), '震荡/方向不明')
        self.assertEqual(confidence_text(44.94), '44.9%')
        self.assertEqual(confidence_text(55.05), '55.1%')

    def test_forecast_cell_uses_the_same_rounded_boundary(self):
        for probability in (0.4495, 0.5501):
            with self.subTest(probability=probability):
                item = QTableWidgetItem()
                AitradeWidget._fill_forecast_cell(None, item, 5, {
                    'status': 'ok', 'price': 100.0, 'low': 90.0, 'high': 110.0,
                    'anchor': 100.0, 'prob_up': probability,
                    'weak_direction': True, 'samples': 40,
                })
                self.assertEqual(item.text().splitlines()[1], '震荡/方向不明')
                self.assertIn('45.0%–55.0%', item.toolTip())


class LevelAndLatencyTextTests(unittest.TestCase):
    def test_estimated_level_states(self):
        self.assertEqual(_estimated_level_state(0.0, 'missing', 'support', 100.0), 'missing')
        self.assertEqual(_estimated_level_state(95.0, 'pending', 'support', 100.0), 'pending')
        self.assertEqual(_estimated_level_state(95.0, 'pending', 'support', 95.0), 'crossed')
        self.assertEqual(_estimated_level_state(105.0, 'pending', 'resistance', 105.0), 'crossed')
        self.assertEqual(_estimated_level_state(95.0, 'confirmed', 'support', 90.0), 'confirmed')

    def test_support_resistance_and_crossed_colors(self):
        self.assertIn('color:#22c55e', _level_value_html('100', 'support'))
        self.assertIn('color:#ef4444', _level_value_html('110', 'resistance'))
        self.assertIn('color:#86efac', _level_value_html('95', 'support', estimated=True))
        self.assertIn('color:#fca5a5', _level_value_html('120', 'resistance', estimated=True))
        self.assertIn('color:#fbbf24', _level_value_html('95', 'support', estimated=True, state='crossed'))

    def test_latency_text_distinguishes_bar_age_from_tick_delay(self):
        text = AitradeWorker._latency_text({'bar_age_ms': 60000, 'tick_age_ms': 1250})
        self.assertEqual(text, '；最新K线开盘至今 60s / 盘口延迟 1.2s')
        self.assertNotIn('数据延迟', text)

    def test_channel_summary_card_text(self):
        items = [
            {'name': '激进', 'direction': 'up', 'price': 3312.5},
            {'name': '保守', 'direction': 'down', 'price': 3399.0},
            {'name': '大级别', 'direction': 'up', 'price': 0.0},
            {'name': '无效', 'direction': 'up', 'price': None},
        ]
        self.assertEqual(_channel_summary_text(items), '激进支撑 3,312.50 ｜ 保守压力 3,399.00')
        self.assertEqual(_channel_summary_text([]), '')
        self.assertEqual(_channel_summary_text(None), '')

    def test_channel_summary_html_colors_by_direction(self):
        items = [
            {'name': '激进', 'direction': 'up', 'price': 3312.5},
            {'name': '保守', 'direction': 'down', 'price': 3399.0},
        ]
        text = _channel_summary_html(items)
        self.assertIn('color:#22c55e', text)
        self.assertIn('color:#ef4444', text)
        self.assertIn('激进支撑', text)
        self.assertEqual(_channel_summary_html([]), '')
        self.assertEqual(_channel_summary_html(None), '')


if __name__ == '__main__':
    unittest.main()
