import os
import math
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from app.ui.chart import TimeAxis, _format_ts, _TS_MIN, _TS_MAX


class FormatTsTests(unittest.TestCase):
    def test_valid_timestamp_returns_label(self):
        label = _format_ts(1_700_000_000.0, '%H:%M')
        self.assertTrue(label)

    def test_out_of_range_values_do_not_raise(self):
        # 毫秒级时间戳未除 1000、负数、超大值、NaN/inf、非数值：
        # 旧实现会在这里抛 OSError [Errno 22] 打断 paintEvent。
        bad = [
            1_700_000_000_000.0,   # 毫秒当秒用（典型触发器）
            -1_700_000_000_000.0,  # 越界负数
            1e20,                  # 远超平台合法范围
            float('nan'),
            float('inf'),
            float('-inf'),
            None,
            'not-a-number',
            _TS_MIN - 1.0,
            _TS_MAX + 1.0,
        ]
        for value in bad:
            with self.subTest(value=value):
                self.assertEqual(_format_ts(value, '%H:%M'), '')

    def test_inf_and_nan_are_not_finite(self):
        self.assertFalse(math.isfinite(float('nan')))
        self.assertFalse(math.isfinite(float('inf')))


class TimeAxisTickStringsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.axis = TimeAxis(orientation='bottom')

    def test_tick_strings_survive_out_of_range_values(self):
        values = [1_700_000_000_000.0, -1e18, float('nan'), 1_700_000_000.0]
        labels = self.axis.tickStrings(values, 1.0, 900.0)
        self.assertEqual(len(labels), len(values))
        # 越界项降级为空串，合法项仍有标签
        self.assertEqual(labels[0], '')
        self.assertEqual(labels[1], '')
        self.assertEqual(labels[2], '')
        self.assertTrue(labels[3])

    def test_tick_strings_all_valid(self):
        values = [1_700_000_000.0 + i * 900.0 for i in range(5)]
        labels = self.axis.tickStrings(values, 1.0, 900.0)
        self.assertEqual(len(labels), 5)
        self.assertTrue(all(labels))


if __name__ == '__main__':
    unittest.main()
