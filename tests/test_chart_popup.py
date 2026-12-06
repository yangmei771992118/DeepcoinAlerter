import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

from app.ui.chart import MarketChart
from app.ui.main_window import ChartPopupWindow


def _frame(rows: 'int' = 60) -> 'pd.DataFrame':
    start = 1_700_000_000_000
    data = []
    for index in range(rows):
        price = 100.0 + index * 0.1
        data.append({
            'open_time': start + index * 300_000,
            'open': price,
            'high': price + 0.4,
            'low': price - 0.4,
            'close': price + 0.2,
            'volume': 10.0 + index,
        })
    return pd.DataFrame(data)


class ChartPopupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_popup_creates_a_renderable_market_chart(self):
        popup = ChartPopupWindow()
        try:
            self.assertIsInstance(popup.chart, MarketChart)
            popup.show()
            QApplication.processEvents()
            popup.chart.update_market(_frame(), 300)
            QApplication.processEvents()
            self.assertIsNotNone(popup.chart._last_render)
        finally:
            popup.close()

    def test_double_clicked_signal_can_be_connected_and_emitted(self):
        chart = MarketChart()
        received = []
        chart.double_clicked.connect(lambda: received.append(1))
        chart.double_clicked.emit()
        self.assertEqual(len(received), 1)

    def test_last_render_syncs_from_main_to_popup_chart(self):
        main = MarketChart()
        main.update_market(_frame(), 900)
        args = main._last_render
        self.assertIsNotNone(args)
        popup = ChartPopupWindow()
        try:
            # 等价于 MainWindow._sync_popup_chart 里的同步动作
            popup.chart.update_market(*args)
            self.assertEqual(popup.chart._last_render[1], 900)
            self.assertEqual(len(popup.chart._last_render[0]), len(main._last_render[0]))
        finally:
            popup.close()

    def test_reset_view_button_restores_auto_range(self):
        popup = ChartPopupWindow()
        try:
            popup.show()
            popup.chart.update_market(_frame(), 300)
            QApplication.processEvents()
            # 模拟用户已手动缩放/平移过
            popup.chart._manual_view = True
            self.assertTrue(popup.chart._manual_view)
            # 点击放大窗口里的「复位视图」按钮
            popup.reset_view_button.click()
            QApplication.processEvents()
            self.assertFalse(popup.chart._manual_view)
        finally:
            popup.close()

    def test_resource_path_resolves_inside_project_dir(self):
        from main import resource_path
        icon = resource_path('assets/app_icon.svg')
        self.assertTrue(icon.exists(), f"图标未找到: {icon}")
        # 修复前 parent.parent 会错误解析到项目上一级（桌面根）
        self.assertIn('爱交易行情预判', str(icon))

    def test_popup_is_top_level_window_with_parent(self):
        # 主窗口真实调用路径是 ChartPopupWindow(self) 带 parent；必须仍是独立顶层窗口
        parent = QWidget()
        popup = ChartPopupWindow(parent)
        try:
            popup.showMaximized()
            QApplication.processEvents()
            self.assertTrue(popup.isWindow(), "带 parent 也必须是顶层窗口（否则 showMaximized 不会弹出独立窗口）")
            self.assertEqual(popup.windowType(), Qt.Window)
            self.assertTrue(popup.isMaximized())
        finally:
            popup.close()
            parent.close()


if __name__ == '__main__':
    unittest.main()
