from __future__ import annotations
from typing import Any
import httpx
from app.core.models import (API_BARS, Candle, Instrument, Ticker, now_ms)

class APIError(RuntimeError):
    '''Deepcoin 返回的传输、响应结构或业务错误。'''

    def __init__(self, message: 'str', *, code: 'Any'=None, msg: 'str | None'=None, status_code: 'int | None'=None) -> 'None':
        super().__init__(message)
        self.code = code
        self.msg = msg
        self.status_code = status_code


class DeepcoinRestClient:
    BASE_URL = 'https://api.deepcoin.com'
    def __init__(self, base_url: 'str'=BASE_URL, timeout: 'float'=20.0, client: 'httpx.Client | None'=None) -> 'None':
        self.base_url = base_url.rstrip('/')
        self._client = client or httpx.Client(base_url=self.base_url, timeout=timeout)
        self._owns_client = client is None

    def close(self) -> 'None':
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> 'DeepcoinRestClient':
        return self

    def __exit__(self, *_args: 'object') -> 'None':
        self.close()

    def _get_data(self, path: 'str', params: 'dict[str, Any] | None'=None) -> 'Any':
        url = f'{self.base_url}{path}'
        try:
            response = self._client.get(url, params=params)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            raise APIError(f'Deepcoin HTTP 请求失败: {status}', status_code=status) from exc
        except httpx.HTTPError as exc:
            raise APIError(f'Deepcoin 网络请求失败: {exc}') from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise APIError('Deepcoin 响应不是有效 JSON') from exc
        if not isinstance(payload, dict):
            raise APIError('Deepcoin 响应外层必须是对象')
        if 'code' not in payload:
            raise APIError('Deepcoin 响应缺少 code 字段')
        code = payload['code']
        message = payload.get('msg') or ''
        successful = isinstance(code, int) and not isinstance(code, bool) and code == 0 or code == '0'
        if not successful:
            raise APIError(f'Deepcoin API 错误 code={code!r}: {message or '未提供错误信息'}', code=code, msg=str(message))
        if 'data' not in payload:
            raise APIError('Deepcoin 成功响应缺少 data 字段', code=code, msg=str(message))
        return payload['data']

    @staticmethod
    def _list_data(data: 'Any', endpoint: 'str') -> 'list[Any]':
        if not isinstance(data, list):
            raise APIError(f'Deepcoin {endpoint} 的 data 必须是数组')
        return data

    @staticmethod
    def _object_data(item: 'Any', endpoint: 'str') -> 'dict[str, Any]':
        if not isinstance(item, dict):
            raise APIError(f'Deepcoin {endpoint} 返回了无效记录')
        return item

    @staticmethod
    def _float_field(item: 'dict[str, Any]', *names: 'str', default: 'float | None'=None) -> 'float':
        value = None
        for name in names:
            if name not in item:
                continue
            if item[name] in (None, ''):
                continue
            value = item[name]
            break
        if value is None:
            if default is not None:
                return default
            raise APIError(f'Deepcoin 记录缺少数值字段: {'/'.join(names)}')
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise APIError(f'Deepcoin 字段 {'/'.join(names)} 不是有效数值') from exc

    @staticmethod
    def _int_field(item: 'dict[str, Any]', *names: 'str', default: 'int | None'=None) -> 'int':
        value = None
        for name in names:
            if name not in item:
                continue
            if item[name] in (None, ''):
                continue
            value = item[name]
            break
        if value is None:
            if default is not None:
                return default
            raise APIError(f'Deepcoin 记录缺少整数字段: {'/'.join(names)}')
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise APIError(f'Deepcoin 字段 {'/'.join(names)} 不是有效整数') from exc

    def get_instruments(self, inst_type: 'str'='SWAP') -> 'list[Instrument]':
        data = self._list_data(self._get_data('/deepcoin/market/instruments', {'instType': inst_type}), 'instruments')
        instruments = []
        for raw in data:
            item = self._object_data(raw, 'instruments')
            inst_id = item.get('instId')
            if not isinstance(inst_id, str) or not inst_id:
                raise APIError('Deepcoin instruments 记录缺少 instId')
            instruments.append(Instrument(inst_id=inst_id, tick_size=self._float_field(item, 'tickSz', 'tickSize', default=0.0), lot_size=self._float_field(item, 'lotSz', 'lotSize', default=0.0), min_size=self._float_field(item, 'minSz', 'minSize', default=0.0), contract_value=self._float_field(item, 'ctVal', 'contractValue', default=1.0), contract_value_currency=str(item.get('ctValCcy', item.get('contractValueCurrency', '')) or ''), state=str(item.get('state', '') or '')))
        return instruments

    def get_candles(self, inst_id: 'str', timeframe: 'str', limit: 'int'=300, after: 'int | None'=None, *, now: 'int | None'=None) -> 'list[Candle]':
        if timeframe not in API_BARS:
            raise ValueError(f'不支持的周期: {timeframe}')
        if limit <= 0:
            raise ValueError('limit 必须大于零')
        params = {'instId': inst_id, 'bar': API_BARS[timeframe], 'limit': limit}
        if after is not None:
            params['after'] = after
        data = self._list_data(self._get_data('/deepcoin/market/candles', params), 'candles')
        current_time = now_ms() if now is None else now
        candles = []
        for raw in data:
            if not isinstance(raw, (list, tuple)) or len(raw) < 7:
                raise APIError('Deepcoin candles 记录必须为 [ts,o,h,l,c,vol,volCcy]')
            try:
                candle = Candle(inst_id=inst_id, timeframe=timeframe, open_time=int(raw[0]), open=float(raw[1]), high=float(raw[2]), low=float(raw[3]), close=float(raw[4]), volume=float(raw[5]), quote_volume=float(raw[6]))
            except (TypeError, ValueError) as exc:
                raise APIError(f'Deepcoin candles 记录无法解析: {raw!r}') from exc
            object.__setattr__(candle, 'closed', candle.close_time <= current_time)
            candles.append(candle)
        candles.sort(key=(lambda item: item.open_time))
        return candles

    def get_candle_history(self, inst_id: 'str', timeframe: 'str', limit: 'int'=300, after: 'int | None'=None, *, page_size: 'int'=300, max_pages: 'int'=100, now: 'int | None'=None) -> 'list[Candle]':
        '''使用 after 向历史分页；游标不前进、重复或达到页数上限时停止。'''

        if limit <= 0 or page_size <= 0 or max_pages <= 0:
            raise ValueError('limit、page_size 和 max_pages 必须大于零')
        timestamp = now_ms() if now is None else now
        cursor = after
        visited_cursors = set()
        collected = {}
        for _ in range(max_pages):
            if cursor is not None:
                if cursor in visited_cursors:
                    break
                visited_cursors.add(cursor)
            page = self.get_candles(inst_id, timeframe, after=cursor, limit=page_size, now=timestamp)
            if not page:
                break
            for candle in page:
                collected[candle.open_time] = candle
            if len(collected) >= limit or len(page) < page_size:
                break
            oldest = page[0].open_time
            if cursor is not None and oldest >= cursor:
                break
            cursor = oldest
        return sorted(collected.values(), key=(lambda item: item.open_time))[-limit:]

    def get_tickers(self, uly: 'str'='BTC-USDT', inst_type: 'str'='SWAP') -> 'list[Ticker]':
        data = self._get_data('/deepcoin/market/tickers', {'instType': inst_type, 'uly': uly})
        records = data if isinstance(data, list) else [data]
        tickers = []
        for raw in records:
            item = self._object_data(raw, 'tickers')
            inst_id = item.get('instId')
            if not isinstance(inst_id, str) or not inst_id:
                raise APIError('Deepcoin tickers 记录缺少 instId')
            tickers.append(Ticker(inst_id=inst_id, last=self._float_field(item, 'last', 'lastPx'), bid=self._float_field(item, 'bidPx', 'bid', default=0.0), ask=self._float_field(item, 'askPx', 'ask', default=0.0), timestamp=self._int_field(item, 'ts', 'timestamp', default=0), high_24h=self._float_field(item, 'high24h', default=0.0), low_24h=self._float_field(item, 'low24h', default=0.0), volume_24h=self._float_field(item, 'vol24h', default=0.0), quote_volume_24h=self._float_field(item, 'volCcy24h', default=0.0)))
        return tickers

    def get_ticker(self, inst_id: 'str') -> 'Ticker':
        uly = inst_id[:-len('-SWAP')] if inst_id.endswith('-SWAP') else inst_id
        tickers = self.get_tickers(uly=uly)
        for ticker in tickers:
            if ticker.inst_id != inst_id:
                continue
            return ticker
        if len(tickers) == 1:
            return tickers[0]
        raise APIError(f'Deepcoin tickers 未返回 {inst_id}')

    def get_order_book(self, inst_id: 'str', size: 'int | None'=None) -> 'Any':
        params = {'instId': inst_id}
        if size is not None:
            params['sz'] = size
        return self._get_data('/deepcoin/market/books', params)

    def get_current_funding_rate(self) -> 'Any':
        return self._get_data('/deepcoin/trade/fund-rate/current-funding-rate', {'instType': 'SwapU'})

    def get_funding_rate_history(self, inst_type: 'str'='SwapU') -> 'Any':
        return self._get_data('/deepcoin/trade/funding-rate', {'instType': inst_type})

    def get_open_interest_volume(self, inst_id: 'str') -> 'Any':
        return self._get_data('/deepcoin/market/open-interest-volume', {'instId': inst_id})

    fetch_instruments = get_instruments
    fetch_candles = get_candles
    fetch_tickers = get_tickers
    get_books = get_order_book
    fetch_order_book = get_order_book
    get_funding_rate = get_funding_rate_history
    get_candles_history = get_candle_history

