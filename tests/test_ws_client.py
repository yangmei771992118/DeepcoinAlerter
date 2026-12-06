"""PublicWebSocketClient 重连行为回归测试（Bug 3）。"""
from __future__ import annotations
import asyncio
import unittest
from unittest.mock import patch

from app.data.ws_client import PublicWebSocketClient


class FakeWS:
    '''可控的假 WebSocket：前 N 次连接失败，之后成功；可在投递若干条后断开。'''

    def __init__(self, fail_before_success: int = 0, messages=None, close_after: int | None = None):
        self.fail_before_success = fail_before_success
        self.messages = list(messages or [])
        self.close_after = close_after
        self.connect_calls = 0
        self.delivered = 0

    async def __aenter__(self):
        self.connect_calls += 1
        if self.connect_calls <= self.fail_before_success:
            raise ConnectionError('simulated connect failure')
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.close_after is not None and self.delivered >= self.close_after:
            raise StopAsyncIteration
        if self.messages:
            self.delivered += 1
            return self.messages.pop(0)
        await asyncio.sleep(0)
        return '{"tick":1}'

    async def send(self, *args, **kwargs):
        pass

    async def close(self):
        pass


class TestPublicWebSocketClient(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.states: list[str] = []
        self.messages: list = []

    def _make_client(self, url: str = 'ws://example/x', **kw):
        defaults = dict(reconnect_initial_seconds=0.01, reconnect_max_seconds=0.05)
        defaults.update(kw)
        return PublicWebSocketClient(
            url, {'op': 'sub'},
            on_message=lambda m: self.messages.append(m),
            on_state=lambda s: self.states.append(s),
            **defaults,
        )

    def _start_patched(self, client, fake):
        '''启动 patch 并创建 run 任务；patch 通过 addCleanup 在测试结束后停止。'''
        patcher = patch('app.data.ws_client.websockets.connect', lambda *a, **k: fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return asyncio.create_task(client.run())

    async def test_reconnects_after_failure(self):
        """首次连接失败后应重试并最终连上（Bug 3 核心）。"""
        fake = FakeWS(fail_before_success=1)
        client = self._make_client()
        task = self._start_patched(client, fake)
        try:
            for _ in range(300):
                if fake.connect_calls >= 2 and 'connected' in self.states:
                    break
                await asyncio.sleep(0.01)
            self.assertIn('reconnecting', self.states)
            self.assertGreaterEqual(fake.connect_calls, 2)
            self.assertTrue(self.messages, '重连成功后应能收到消息')
            self.assertIsNone(client.last_error)
        finally:
            await client.stop()
            await task
        self.assertEqual(self.states[-1], 'stopped')

    async def test_stop_terminates_loop_cleanly(self):
        """stop() 应能打断重连循环，不挂起、不残留任务。"""
        fake = FakeWS(fail_before_success=0)
        client = self._make_client()
        task = self._start_patched(client, fake)
        try:
            for _ in range(300):
                if 'connected' in self.states:
                    break
                await asyncio.sleep(0.01)
        finally:
            await client.stop()
            await task
        self.assertTrue(task.done())
        self.assertEqual(self.states[-1], 'stopped')

    async def test_disabled_url_returns_without_connecting(self):
        """url 为空时直接 emit disabled 并返回，不尝试连接。"""
        fake = FakeWS(fail_before_success=0)
        client = self._make_client(url='')
        task = self._start_patched(client, fake)
        await task
        self.assertEqual(self.states, ['disabled'])
        self.assertEqual(fake.connect_calls, 0)

    async def test_start_raises_if_already_running(self):
        fake = FakeWS(fail_before_success=0)
        client = self._make_client()
        patcher = patch('app.data.ws_client.websockets.connect', lambda *a, **k: fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        task = client.start()
        try:
            for _ in range(300):
                if 'connected' in self.states:
                    break
                await asyncio.sleep(0.01)
            with self.assertRaises(RuntimeError):
                client.start()
        finally:
            await client.stop()
            await task

    async def test_backoff_doubles_and_caps(self):
        """退避延迟应翻倍且不超过 reconnect_max_seconds。"""
        fake = FakeWS(fail_before_success=100)
        delays: list[float] = []
        client = self._make_client(reconnect_initial_seconds=0.01, reconnect_max_seconds=0.04)

        async def fake_wait(delay):
            delays.append(delay)
            if len(delays) >= 4:
                client._stop_event.set()

        patcher = patch('app.data.ws_client.websockets.connect', lambda *a, **k: fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch.object(client, '_wait_before_reconnect', fake_wait):
            await client.run()
        self.assertEqual(delays[:4], [0.01, 0.02, 0.04, 0.04])
        self.assertEqual(self.states[-1], 'stopped')


if __name__ == '__main__':
    unittest.main()
