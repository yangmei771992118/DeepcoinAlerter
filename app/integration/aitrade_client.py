'''爱交易（aijiaoyi）公共行情接口客户端。

接口来自抓包（HAR）：
  GET /market/candle/get_until_last/v3  拉最近 N 根
  GET /market/candle/get_since/v2       从 ts 开始增量拉取
  GET /market/candle/get_until/v2       拉 ts 之前的历史
返回结构：{"error": {"code": 0, "desc": "成功"}, "payload": {"candles": [...]}}
'''
from __future__ import annotations
import httpx
import pandas as pd

DEFAULT_BASE_URL = 'http://rest-api.aijiaoyi.xyz'
DEFAULT_TOKEN = ''
AITRADE_TIMEFRAMES: 'dict[str, int]' = {'5m': 300, '15m': 900, '30m': 1800, '1h': 3600, '4h': 14400, '1d': 86400}
DEFAULT_SYMBOLS = ('BINANCE:ETHUSDT', 'BINANCE:BTCUSDT', 'BINANCE:SOLUSDT', 'BINANCE:BNBUSDT')

_FRAME_COLUMNS = ['open_time', 'open', 'high', 'low', 'close', 'volume', 'quote_volume', 'close_time', 'closed']


class AitradeError(RuntimeError):
    pass


class AitradeClient:

    def __init__(self, token: 'str', base_url: 'str' = DEFAULT_BASE_URL, timeout: 'float' = 5.0) -> 'None':
        self.token = token.strip()
        self.base_url = base_url.rstrip('/')
        self._timeout = float(timeout)
        self._headers = {'Accept': 'application/json', 'User-Agent': 'DeepcoinAlerter/0.2'}
        self._base_urls = [self.base_url]
        secure = self.base_url.replace('http://', 'https://', 1) if self.base_url.startswith('http://') else self.base_url
        if secure.rstrip('/') not in self._base_urls:
            self._base_urls.append(secure.rstrip('/'))

    def close(self) -> 'None':
        return None

    def _request(self, path: 'str', params: 'dict') -> 'tuple[list[dict], dict]':
        payload_params = dict(params)
        payload_params['token'] = self.token
        last_error: 'Exception | None' = None
        for base in list(self._base_urls):
            try:
                response = httpx.get(f'{base}{path}', params=payload_params, timeout=self._timeout, headers=self._headers)
                response.raise_for_status()
                data = response.json()
            except httpx.HTTPError as exc:
                # HTTP 节点不可用时自动切换到备用节点（如 http → https）。
                last_error = exc
                continue
            except ValueError as exc:
                raise AitradeError('爱交易接口返回了非 JSON 数据，请检查令牌是否有效') from exc
            if base != self._base_urls[0]:
                self._base_urls.remove(base)
                self._base_urls.insert(0, base)
            self.base_url = base
            error = data.get('error') or {}
            candles = self._extract(data.get('payload'))
            code = error.get('code')
            if code not in (0, None) and not candles:
                raise AitradeError(f"爱交易接口错误 {code}：{error.get('desc', '未知错误')}")
            return candles, error
        raise AitradeError(f'爱交易接口请求失败：{last_error}') from last_error

    @staticmethod
    def _extract(payload) -> 'list[dict]':
        if isinstance(payload, dict):
            items = payload.get('candles') or []
        elif isinstance(payload, list):
            items = payload
        else:
            items = []
        return [item for item in items if isinstance(item, dict) and 'ts' in item]

    def candles_until_last(self, symbol: 'str', timeframe: 'str', limit: 'int' = 400) -> 'list[dict]':
        return self._request('/market/candle/get_until_last/v3', {'symbol': symbol, 'timeframe': timeframe, 'price_adjusting_type': 'none', 'vol_adjusting_type': 'none', 'limit': int(limit)})[0]

    def candles_since(self, symbol: 'str', timeframe: 'str', ts: 'int', limit: 'int' = 300) -> 'list[dict]':
        return self._request('/market/candle/get_since/v2', {'symbol': symbol, 'timeframe': timeframe, 'price_adjusting_type': 'none', 'vol_adjusting_type': 'none', 'ts': int(ts), 'limit': int(limit)})[0]

    def candles_until(self, symbol: 'str', timeframe: 'str', ts: 'int', limit: 'int' = 1000) -> 'list[dict]':
        return self._request('/market/candle/get_until/v2', {'symbol': symbol, 'timeframe': timeframe, 'price_adjusting_type': 'none', 'vol_adjusting_type': 'none', 'ts': int(ts), 'limit': int(limit)})[0]


def candles_to_frame(candles: 'list[dict]', timeframe_seconds: 'int' = 900) -> 'pd.DataFrame':
    '''把爱交易的 candle 列表转成图表/指标可用的 DataFrame（open_time 为毫秒）。'''
    if not candles:
        return pd.DataFrame(columns=_FRAME_COLUMNS)
    frame = pd.DataFrame(candles)
    for column in ('ts', 'open', 'high', 'low', 'close', 'vol', 'amt'):
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors='coerce')
    frame = frame.dropna(subset=['ts', 'open', 'high', 'low', 'close'])
    if frame.empty:
        return pd.DataFrame(columns=_FRAME_COLUMNS)
    frame['open_time'] = frame['ts'].astype('int64') * 1000
    frame['volume'] = frame['vol'] if 'vol' in frame.columns else 0.0
    frame['quote_volume'] = frame['amt'] if 'amt' in frame.columns else 0.0
    frame['volume'] = pd.to_numeric(frame['volume'], errors='coerce').fillna(0.0)
    frame['quote_volume'] = pd.to_numeric(frame['quote_volume'], errors='coerce').fillna(0.0)
    frame = frame.drop_duplicates(subset='open_time', keep='last').sort_values('open_time').reset_index(drop=True)
    frame['close_time'] = frame['open_time'] + int(timeframe_seconds) * 1000
    frame['closed'] = True
    return frame[_FRAME_COLUMNS]
