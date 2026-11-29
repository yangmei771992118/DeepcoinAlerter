import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from app.ui.aitrade_widget import AitradeWidget


class ChannelToggleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widget = AitradeWidget(channels_enabled=False)

    def tearDown(self):
        self.widget.deleteLater()

    def test_default_off_hides_chart_and_checkbox(self):
        self.assertFalse(self.widget.channel_check.isChecked())
        self.assertFalse(self.widget.chart._channels_enabled)

    def test_channel_line_hidden_by_default(self):
        self.assertTrue(self.widget.channel_label.isHidden())

    def test_toggle_emits_and_updates_chart(self):
        received = []
        self.widget.channels_enabled_changed.connect(received.append)
        self.widget.channel_check.setChecked(True)
        self.assertEqual(received, [True])
        self.assertTrue(self.widget.chart._channels_enabled)
        self.widget.channel_check.setChecked(False)
        self.assertEqual(received, [True, False])
        self.assertFalse(self.widget.chart._channels_enabled)


if __name__ == '__main__':
    unittest.main()
