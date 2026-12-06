from __future__ import annotations
import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable
from typing import Any
import websockets
MessageCallback = Callable[[Any], Awaitable[None] | None]
StateCallback = Callable[[str], Awaitable[None] | None]

class PublicWebSocketClient:
    '''通用公共行情 WebSocket；不假设任何交易所订阅或消息协议。'''

    ''
    ''
    def __init__(self, url: 'str | None', subscribe_payload: 'Any', on_message: 'MessageCallback | None'=None, on_state: 'StateCallback | None'=None, *, heartbeat_seconds: 'float'=20.0, heartbeat_timeout_seconds: 'float'=10.0, reconnect_initial_seconds: 'float'=1.0, reconnect_max_seconds: 'float'=60.0) -> 'None':
        if reconnect_initial_seconds <= 0 or reconnect_max_seconds < reconnect_initial_seconds:
            raise ValueError('重连退避时间配置无效')
        self.url = (url or '').strip()
        self.subscribe_payload = subscribe_payload
        self.on_message = on_message
        self.on_state = on_state
        self.heartbeat_seconds = heartbeat_seconds
        self.heartbeat_timeout_seconds = heartbeat_timeout_seconds
        self.reconnect_initial_seconds = reconnect_initial_seconds
        self.reconnect_max_seconds = reconnect_max_seconds
        self.last_error = None
        self._websocket = None
        self._stop_event = asyncio.Event()
        self._task = None

    @property
    def enabled(self) -> 'bool':
        return bool(self.url)

    @property
    def connected(self) -> 'bool':
        return self._websocket is not None

    async def _emit_state(self, state: 'str') -> 'None':
        if self.on_state is None:
            return
        result = self.on_state(state)
        if inspect.isawaitable(result):
            await result

    async def _emit_message(self, message: 'Any') -> 'None':
        if self.on_message is None:
            return
        result = self.on_message(message)
        if inspect.isawaitable(result):
            await result

    async def _wait_before_reconnect(self, delay: 'float') -> 'None':
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
        except TimeoutError:
            return

    async def run(self) -> 'None':
        self._stop_event.clear()
        if not self.enabled:
            await self._emit_state('disabled')
            return
        delay = self.reconnect_initial_seconds
        first_attempt = True
        while not self._stop_event.is_set():
            await self._emit_state('connecting' if first_attempt else 'reconnecting')
            first_attempt = False
            try:
                async with websockets.connect(self.url, ping_interval=self.heartbeat_seconds, ping_timeout=self.heartbeat_timeout_seconds) as websocket:
                    self._websocket = websocket
                    self.last_error = None
                    delay = self.reconnect_initial_seconds
                    await self._emit_state('connected')
                    if self.subscribe_payload is not None:
                        await websocket.send(json.dumps(self.subscribe_payload, ensure_ascii=False, separators=(',', ':')))
                    async for raw_message in websocket:
                        if self._stop_event.is_set():
                            break
                        if isinstance(raw_message, bytes):
                            raw_message = raw_message.decode('utf-8')
                        message = json.loads(raw_message)
                        await self._emit_message(message)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = exc
            finally:
                self._websocket = None
            if self._stop_event.is_set():
                break
            await self._wait_before_reconnect(delay)
            delay = min(delay * 2, self.reconnect_max_seconds)
        await self._emit_state('stopped')

    def start(self) -> 'asyncio.Task[None]':
        if self._task is not None and not self._task.done():
            raise RuntimeError('WebSocket 客户端已经启动')
        self._task = asyncio.create_task(self.run())
        return self._task

    async def send_json(self, payload: 'Any') -> 'None':
        if self._websocket is None:
            raise RuntimeError('WebSocket 尚未连接')
        await self._websocket.send(json.dumps(payload, ensure_ascii=False, separators=(',', ':')))

    async def stop(self) -> 'None':
        self._stop_event.set()
        websocket = self._websocket
        if websocket is not None:
            await websocket.close()
        task = self._task
        if task is not None:
            if task is not asyncio.current_task():
                await task


