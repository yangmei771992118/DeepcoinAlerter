'''爱交易 WebSocket 实时行情：盘口、成交与最新价。

协议来自爱交易网页端（maxwell RPC）：
  · 通过 https://api.aijiaoyi.xyz/$pick-frontends 获取 WS 前端节点；
  · 连接 wss://<节点>/$ws；
  · 帧 = varint 消息类型 + protobuf 负载；请求类型 39，响应 40；
  · 请求体字段：path(1) / payload(2, JSON 字符串) / ref(15)。

本模块只做公开行情读取，不下单、不发送账号信息。
'''
from __future__ import annotations
import asyncio
import json
import threading
import time
from typing import Any

import httpx
import websockets
from PySide6.QtCore import QThread, Signal

from app.core.models import now_ms

_DISCOVERY_URL = 'https://api.aijiaoyi.xyz/$pick-frontends'
_FALLBACK_ENDPOINTS = ('jx003.aijiaoyi.xyz:11443', 'jx004.aijiaoyi.xyz:11445', 'jx001.aijiaoyi.xyz:11441')
_DISCOVERY_TTL = 3600.0
_FLOW_WINDOW_MS = 10000
_MAX_LEVELS = 20
_MAX_FRAME = 8 * 1024 * 1024


def _varint(value: 'int') -> 'bytes':
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _field_bytes(number: 'int', data: 'bytes') -> 'bytes':
    return _varint(number << 3 | 2) + _varint(len(data)) + data


def _field_varint(number: 'int', value: 'int') -> 'bytes':
    return _varint(number << 3) + _varint(value)


def _read_varint(data: 'bytes', pos: 'int') -> 'tuple[int, int]':
    shift = 0
    value = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def _parse_fields(data: 'bytes') -> 'list[tuple[int, Any]]':
    pos = 0
    result = []
    while pos < len(data):
        key, pos = _read_varint(data, pos)
        number = key >> 3
        wire = key & 7
        if wire == 2:
            length, pos = _read_varint(data, pos)
            result.append((number, data[pos:pos + length]))
            pos += length
        elif wire == 0:
            value, pos = _read_varint(data, pos)
            result.append((number, value))
        elif wire == 5:
            pos += 4
        elif wire == 1:
            pos += 8
        else:
            break
    return result


def _decode_frame(data: 'bytes') -> 'tuple[int, list[tuple[int, Any]]]':
    msg_type, pos = _read_varint(data, 0)
    return msg_type, _parse_fields(data[pos:])


def _encode_request(ref: 'int', path: 'str', payload: 'dict') -> 'bytes':
    body = _field_bytes(1, path.encode()) + _field_bytes(2, json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()) + _field_varint(15, ref)
    return _varint(39) + body


def _encode_ping_rep(ref: 'int') -> 'bytes':
    return _varint(2) + (_field_varint(15, ref) if ref else b'')


def _float(value) -> 'float':
    try:
        result = float(value)
    except (TypeError, ValueError):
        return 0.0
    return result if result == result and abs(result) != float('inf') else 0.0


def _book_metrics(inner: 'dict') -> 'dict':
    buys = inner.get('buys') or {}
    sells = inner.get('sells') or {}
    bid_levels = sorted(((_float(price), _float(size)) for price, size in buys.items()), key=lambda item: -item[0])[:_MAX_LEVELS]
    ask_levels = sorted(((_float(price), _float(size)) for price, size in sells.items()), key=lambda item: item[0])[:_MAX_LEVELS]
    bid_levels = [item for item in bid_levels if item[0] > 0]
    ask_levels = [item for item in ask_levels if item[0] > 0]
    best_bid = bid_levels[0][0] if bid_levels else 0.0
    best_ask = ask_levels[0][0] if ask_levels else 0.0
    bid_volume = sum(size for _, size in bid_levels)
    ask_volume = sum(size for _, size in ask_levels)
    total = bid_volume + ask_volume
    imbalance = (bid_volume - ask_volume) / total if total > 0 else 0.0
    mid = (best_bid + best_ask) / 2.0 if best_bid > 0 and best_ask > 0 else best_bid or best_ask
    spread_bps = (best_ask - best_bid) / mid * 10000.0 if mid > 0 and best_ask >= best_bid > 0 else 0.0
    bid_wall = max(bid_levels, key=lambda item: item[1]) if bid_levels else (0.0, 0.0)
    ask_wall = max(ask_levels, key=lambda item: item[1]) if ask_levels else (0.0, 0.0)
    return {'bid': best_bid, 'ask': best_ask, 'mid': mid, 'bid_volume': bid_volume, 'ask_volume': ask_volume, 'imbalance': imbalance, 'spread_bps': spread_bps, 'bid_wall_price': bid_wall[0], 'bid_wall_size': bid_wall[1], 'ask_wall_price': ask_wall[0], 'ask_wall_size': ask_wall[1], 'levels': len(bid_levels) + len(ask_levels)}


def _websocket_url(endpoint: 'str') -> 'str':
    '''兼容发现接口返回的 http/https 节点：优先走加密 WS，显式 http 才降级 ws。'''
    text = str(endpoint).strip()
    if text.startswith('wss://') or text.startswith('ws://'):
        return text if text.endswith('/$ws') else text.rstrip('/') + '/$ws'
    if text.startswith('https://'):
        return 'wss://' + text[len('https://'):].rstrip('/') + '/$ws'
    if text.startswith('http://'):
        host = text[len('http://'):].rstrip('/')
        if not host.endswith(':$ws') and '/$ws' not in host:
            host += '/$ws'
        return 'ws://' + host
    if ':' not in text.split('/')[0]:
        text += ':443'
    return f'wss://{text}/$ws'


class AitradeStreamWorker(QThread):
    '''独立线程维护爱交易 WS 连接，按秒轮询盘口/成交/最新价，供预警线程读取。'''

    health_changed = Signal(bool, str)

    def __init__(self, symbols: 'list[str]', interval: 'float' = 1.0, parent=None) -> 'None':
        super().__init__(parent)
        self.symbols = list(dict.fromkeys(item.strip() for item in symbols if item.strip()))
        self.interval = max(0.5, min(5.0, float(interval)))
        self._states: 'dict[str, dict]' = {}
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._connected = False
        self._last_message = 0
        self._endpoint = ''
        self._endpoints: 'list[str]' = []
        self._endpoints_at = 0.0
        self._last_error = ''

    def stop(self) -> 'None':
        self._stop_event.set()
        self.requestInterruption()

    def state(self, symbol: 'str') -> 'dict':
        with self._lock:
            return dict(self._states.get(symbol) or {})

    def snapshot(self) -> 'dict':
        with self._lock:
            return {key: dict(value) for key, value in self._states.items()}

    def is_fresh(self, max_age_ms: 'int' = 3500) -> 'bool':
        with self._lock:
            return bool(self._connected and self._last_message and now_ms() - self._last_message <= max_age_ms)

    def run(self) -> 'None':
        try:
            asyncio.run(self._main())
        except Exception as exc:
            self._last_error = str(exc)
            self.health_changed.emit(False, f'WS 行情异常：{exc}')
        finally:
            with self._lock:
                self._connected = False
            self.health_changed.emit(False, 'WS 行情已停止')

    def _emit(self, healthy: 'bool', message: 'str') -> 'None':
        with self._lock:
            self._connected = healthy and bool(self._last_message)
        self.health_changed.emit(healthy, message)

    async def _main(self) -> 'None':
        backoff = 1.0
        while not self._stop_event.is_set():
            endpoints = self._discover()
            session_error = ''
            for endpoint in endpoints:
                if self._stop_event.is_set():
                    break
                try:
                    await self._session(endpoint)
                    backoff = 1.0
                except Exception as exc:
                    session_error = str(exc)
                    self._last_error = session_error
                    self._emit(False, f'WS 连接失败，切换节点：{session_error}')
                if self._stop_event.is_set():
                    break
            if self._stop_event.is_set():
                break
            self._emit(False, f'WS 暂不可用，{backoff:.0f} 秒后重连' + (f'（{session_error}）' if session_error else ''))
            await self._sleep(backoff)
            backoff = min(30.0, backoff * 2.0)

    def _discover(self) -> 'list[str]':
        now = time.monotonic()
        if self._endpoints and now - self._endpoints_at < _DISCOVERY_TTL:
            return list(self._endpoints)
        endpoints: 'list[str]' = []
        try:
            response = httpx.get(_DISCOVERY_URL, timeout=8.0)
            response.raise_for_status()
            data = response.json()
            for item in data.get('endpoints') or []:
                text = str(item).strip()
                if not text:
                    continue
                host = text.split('://')[-1].split('/')[0]
                if ':' not in host:
                    text = text.rstrip('/') + ':443'
                if text not in endpoints:
                    endpoints.append(text)
        except Exception as exc:
            self._last_error = f'节点发现失败：{exc}'
        for item in _FALLBACK_ENDPOINTS:
            if item not in endpoints:
                endpoints.append(item)
        if endpoints:
            self._endpoints = endpoints
            self._endpoints_at = now
        return endpoints

    async def _session(self, endpoint: 'str') -> 'None':
        url = _websocket_url(endpoint)
        async with websockets.connect(url, open_timeout=10.0, close_timeout=5.0, ping_interval=20.0, ping_timeout=15.0, max_size=_MAX_FRAME) as websocket:
            self._endpoint = endpoint
            with self._lock:
                self._last_message = now_ms()
            self._emit(True, f'WS 实时已连接 · {endpoint}')
            ref = 0
            tick = 0
            while not self._stop_event.is_set():
                start = time.monotonic()
                try:
                    ref += 1
                    summaries = await self._rpc(websocket, ref, '/v4/market/summary/get_summaries_by_symbols', {'symbols': self.symbols})
                    self._apply_summaries(summaries)
                    for symbol in self.symbols:
                        if self._stop_event.is_set():
                            break
                        ref += 1
                        book = await self._rpc(websocket, ref, '/v3/market/orderbook/get_orderbook', {'symbol': symbol})
                        self._apply_book(symbol, book)
                    if tick % 2 == 0:
                        for symbol in self.symbols:
                            if self._stop_event.is_set():
                                break
                            ref += 1
                            trades = await self._rpc(websocket, ref, '/v3/market/latest_trades/get_latest_trades', {'symbol': symbol})
                            self._apply_trades(symbol, trades)
                    tick += 1
                    with self._lock:
                        self._last_message = now_ms()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._last_error = str(exc)
                    raise
                elapsed = time.monotonic() - start
                await self._sleep(max(0.05, self.interval - elapsed))

    async def _rpc(self, websocket, ref: 'int', path: 'str', params: 'dict', timeout: 'float' = 5.0) -> 'Any':
        await websocket.send(_encode_request(ref, path, params))
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f'{path} 超时')
            raw = await asyncio.wait_for(websocket.recv(), timeout=remaining)
            if isinstance(raw, str):
                raw = raw.encode()
            msg_type, fields = _decode_frame(raw)
            if msg_type == 1:
                ping_ref = next((value for number, value in fields if number == 15), 0)
                await websocket.send(_encode_ping_rep(int(ping_ref)))
                continue
            if msg_type in (29, 30, 31, 32, 33, 34):
                error_ref = next((value for number, value in fields if number == 15), None)
                if error_ref == ref:
                    raise RuntimeError(f'WS 服务返回错误帧（类型 {msg_type}）')
                continue
            if msg_type == 2:
                continue
            if msg_type != 40:
                continue
            response_ref = next((value for number, value in fields if number == 15), None)
            if response_ref != ref:
                continue
            payload = next((value for number, value in fields if number == 1), b'')
            if not isinstance(payload, (bytes, bytearray)):
                raise RuntimeError('WS 响应格式异常')
            data = json.loads(payload.decode('utf-8'))
            error = data.get('error') or {}
            code = error.get('code')
            if code not in (0, None):
                raise RuntimeError(f"Aitrade WS 错误 {code}: {error.get('desc', '')}")
            return data.get('payload')

    def _apply_summaries(self, payload: 'Any') -> 'None':
        if not isinstance(payload, dict):
            return
        for symbol, item in payload.items():
            if not isinstance(item, dict):
                continue
            price = _float(item.get('price'))
            if price <= 0:
                continue
            self._update(symbol, price=price, change_pct=_float(item.get('change_perc')) / 100.0)

    def _apply_book(self, symbol: 'str', payload: 'Any') -> 'None':
        if not isinstance(payload, dict):
            return
        inner = payload.get('payload') if isinstance(payload.get('payload'), dict) else payload
        metrics = _book_metrics(inner)
        if metrics['mid'] <= 0:
            return
        previous = self.state(symbol)
        history = list(previous.get('imbalance_history') or [])[-2:]
        history.append(metrics['imbalance'])
        # 3 次均值 + 连续 2 次同向，抑制单次盘口抖动造成的假信号。
        metrics['imbalance_avg'] = sum(history) / len(history)
        metrics['imbalance_history'] = history
        sign = 1 if metrics['imbalance'] > 0.05 else -1 if metrics['imbalance'] < -0.05 else 0
        previous_imbalance = float(previous.get('imbalance') or 0.0)
        previous_sign = 1 if previous_imbalance > 0.05 else -1 if previous_imbalance < -0.05 else 0
        body = int(previous.get('imbalance_streak') or 0)
        metrics['imbalance_streak'] = body + 1 if sign and sign == previous_sign else (1 if sign else 0)
        metrics['book_ts'] = int(payload.get('updateId') or now_ms())
        self._update(symbol, **metrics)

    def _apply_trades(self, symbol: 'str', payload: 'Any') -> 'None':
        if not isinstance(payload, list):
            return
        state = self.state(symbol)
        last_id = int(state.get('last_trade_id') or 0)
        flows = list(state.get('flows') or [])
        max_id = last_id
        for item in payload:
            if not isinstance(item, dict):
                continue
            try:
                update_id = int(item.get('updateId') or 0)
            except (TypeError, ValueError):
                update_id = 0
            inner = item.get('payload') or {}
            if update_id <= last_id:
                continue
            max_id = max(max_id, update_id)
            price = _float(inner.get('price'))
            amount = _float(inner.get('amount'))
            if price <= 0 or amount <= 0:
                continue
            side = str(inner.get('direction') or '').lower()
            flows.append((now_ms(), price * amount, 'buy' if side == 'buy' else 'sell'))
        cutoff = now_ms() - _FLOW_WINDOW_MS
        flows = [item for item in flows if item[0] >= cutoff]
        buy_flow = sum(item[1] for item in flows if item[2] == 'buy')
        sell_flow = sum(item[1] for item in flows if item[2] == 'sell')
        total = buy_flow + sell_flow
        self._update(symbol, last_trade_id=max_id, flows=flows[-500:], buy_flow=buy_flow, sell_flow=sell_flow, flow_imbalance=(buy_flow - sell_flow) / total if total > 0 else 0.0)

    def _update(self, symbol: 'str', **fields) -> 'None':
        with self._lock:
            state = self._states.setdefault(symbol, {})
            state.update(fields)
            state['ts'] = now_ms()
            state['source'] = 'ws'

    async def _sleep(self, seconds: 'float') -> 'None':
        deadline = asyncio.get_running_loop().time() + max(0.0, seconds)
        while not self._stop_event.is_set() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(min(0.2, deadline - asyncio.get_running_loop().time()))
