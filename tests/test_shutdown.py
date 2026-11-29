import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.ui.main_window import MainWindow, _wait_qthread_stop
from app.ui.voice import VoiceService
from app.ui.workers import MarketDataWorker


class FakeWorker:
    def __init__(self, has_stop=True):
        self.running = True
        self.stop = Mock() if has_stop else None
        self.requestInterruption = Mock()
        self.terminate = Mock()
        self.wait = Mock(side_effect=self._wait)

    def isRunning(self):
        return self.running

    def _wait(self, _timeout=None):
        self.running = False
        return True


class ShutdownTests(unittest.TestCase):
    def test_true_exit_stops_everything_once(self):
        workers = [FakeWorker(has_stop=index not in (0, 5)) for index in range(6)]
        window = SimpleNamespace(
            _force_quit=True,
            _shutdown_done=False,
            _closing=False,
            refresh_timer=SimpleNamespace(stop=Mock()),
            backtest_worker=workers[0],
            market_worker=workers[1],
            aitrade_worker=workers[2],
            aitrade_stream=workers[3],
            market_context_worker=workers[4],
            _update_worker=workers[5],
            aitrade_widget=SimpleNamespace(shutdown=Mock()),
            aitrade_backtest=SimpleNamespace(shutdown=Mock()),
            tray=SimpleNamespace(hide=Mock(), isVisible=Mock(return_value=True)),
        )
        event = SimpleNamespace(accept=Mock(), ignore=Mock())

        MainWindow.closeEvent(window, event)
        MainWindow.closeEvent(window, event)

        for index, worker in enumerate(workers):
            if index in (0, 5):
                worker.requestInterruption.assert_called_once_with()
            else:
                worker.stop.assert_called_once_with()
            worker.wait.assert_called_once()
            worker.terminate.assert_not_called()
        window.refresh_timer.stop.assert_called_once_with()
        window.aitrade_widget.shutdown.assert_called_once_with()
        window.aitrade_backtest.shutdown.assert_called_once_with()
        window.tray.hide.assert_called_once_with()
        self.assertTrue(window._shutdown_done)
        self.assertEqual(event.accept.call_count, 2)
        event.ignore.assert_not_called()

    def test_normal_close_still_hides_to_tray(self):
        window = SimpleNamespace(
            _force_quit=False,
            tray=SimpleNamespace(
                isVisible=Mock(return_value=True),
                showMessage=Mock(),
            ),
            hide=Mock(),
        )
        event = SimpleNamespace(accept=Mock(), ignore=Mock())
        MainWindow.closeEvent(window, event)
        window.hide.assert_called_once_with()
        window.tray.showMessage.assert_called_once()
        event.ignore.assert_called_once_with()
        event.accept.assert_not_called()

    def test_thread_terminate_is_only_final_fallback_and_is_joined(self):
        worker = FakeWorker()
        worker.wait = Mock(side_effect=[False, True])
        _wait_qthread_stop(worker, 25)
        worker.terminate.assert_called_once_with()
        self.assertEqual(worker.wait.call_args_list[0].args, (25,))
        self.assertEqual(worker.wait.call_args_list[1].args, ())

    def test_voice_shutdown_is_idempotent_and_rejects_new_speech(self):
        service = VoiceService()
        process = Mock()
        process.poll.return_value = None
        service._process = process

        service.shutdown()
        service.shutdown()

        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=2)
        self.assertFalse(service._stopping is False)
        self.assertFalse(service.speak('不应继续播报'))
        self.assertFalse(service._thread.is_alive())

    @patch('app.data.rest_client.DeepcoinRestClient')
    def test_market_client_closes_even_when_worker_fails(self, client_class):
        client = client_class.return_value
        config = SimpleNamespace(rest_base_url='', request_timeout_seconds=1)
        worker = MarketDataWorker(config, store=None)
        with patch.object(worker, '_run', side_effect=RuntimeError('test failure')):
            with self.assertRaisesRegex(RuntimeError, 'test failure'):
                worker.run()
        client.close.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
