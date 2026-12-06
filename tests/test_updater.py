import os
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import httpx
from PySide6.QtWidgets import QApplication

from app.integration import updater


class ReleasesPageUrlTests(unittest.TestCase):
    def test_github_source_returns_releases_url(self):
        self.assertEqual(
            updater.releases_page_url('yangmei771992118/DeepcoinAlerter'),
            'https://github.com/yangmei771992118/DeepcoinAlerter/releases',
        )

    def test_github_source_with_whitespace_is_stripped(self):
        self.assertEqual(
            updater.releases_page_url('  owner/repo  '),
            'https://github.com/owner/repo/releases',
        )

    def test_http_manifest_returns_empty(self):
        self.assertEqual(updater.releases_page_url('https://example.com/update.json'), '')

    def test_empty_source_returns_empty(self):
        self.assertEqual(updater.releases_page_url(''), '')


class RequestRetryTests(unittest.TestCase):
    def test_success_does_not_retry(self):
        with mock.patch.object(updater.httpx, 'request', return_value=mock.Mock(status_code=200)) as mocked:
            updater._request_with_retry('GET', 'http://example.com', retries=3, base_delay=0)
        self.assertEqual(mocked.call_count, 1)

    def test_retries_on_connect_error_then_succeeds(self):
        call_count = {'n': 0}
        ok = mock.Mock(status_code=200)

        def side_effect(*_args, **_kwargs):
            call_count['n'] += 1
            if call_count['n'] < 3:
                raise httpx.ConnectError('boom')
            return ok

        with mock.patch.object(updater.httpx, 'request', side_effect=side_effect) as mocked:
            result = updater._request_with_retry('GET', 'http://example.com', retries=3, base_delay=0)
        self.assertIs(result, ok)
        self.assertEqual(mocked.call_count, 3)

    def test_exhausts_retries_and_raises(self):
        with mock.patch.object(updater.httpx, 'request', side_effect=httpx.ConnectError('boom')) as mocked:
            with self.assertRaises(httpx.ConnectError):
                updater._request_with_retry('GET', 'http://example.com', retries=3, base_delay=0)
        self.assertEqual(mocked.call_count, 3)

    def test_does_not_retry_http_status_error(self):
        exc = httpx.HTTPStatusError('not found', request=mock.Mock(), response=mock.Mock())
        with mock.patch.object(updater.httpx, 'request', side_effect=exc) as mocked:
            with self.assertRaises(httpx.HTTPStatusError):
                updater._request_with_retry('GET', 'http://example.com', retries=3, base_delay=0)
        self.assertEqual(mocked.call_count, 1)


class FriendlyErrorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:
            QApplication([])

    def test_network_error_gets_friendly_message(self):
        from app.ui.main_window import MainWindow
        message = '网络请求失败：Server disconnected without sending a response.'
        result = MainWindow._friendly_update_error(message)
        self.assertIn('无法访问 GitHub 更新源', result)
        self.assertIn('重试', result)
        self.assertIn('前往 GitHub 下载', result)

    def test_timeout_error_gets_friendly_message(self):
        from app.ui.main_window import MainWindow
        result = MainWindow._friendly_update_error('Read timed out')
        self.assertIn('无法访问 GitHub 更新源', result)

    def test_non_network_error_passes_through(self):
        from app.ui.main_window import MainWindow
        message = '更新清单不存在：C:\\missing\\update.json'
        self.assertEqual(MainWindow._friendly_update_error(message), message)


if __name__ == '__main__':
    unittest.main()
