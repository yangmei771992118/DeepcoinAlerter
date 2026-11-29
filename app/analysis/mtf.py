from __future__ import annotations
from collections.abc import Iterable, Mapping
from typing import Any
import pandas as pd
from app.core.models import Candle, TIMEFRAME_MS
_FRAME_COLUMNS = ['inst_id', 'timeframe', 'open_time', 'open', 'high', 'low', 'close', 'volume', 'quote_volume', 'closed', 'close_time']
_REQUIRED_COLUMNS = ('open_time', 'open', 'high', 'low', 'close', 'volume')

def _infer_timeframe(frame: 'pd.DataFrame', timeframe: 'str | None'=None) -> 'str | None':
    if timeframe is not None:
        if timeframe not in TIMEFRAME_MS:
            raise ValueError(f'不支持的周期: {timeframe}')
        return timeframe
    if 'timeframe' in frame and not frame.empty:
        values = set(frame['timeframe'].dropna().astype(str))
        if len(values) == 1:
            candidate = next(iter(values))
            if candidate in TIMEFRAME_MS:
                return candidate
    if 'open_time' in frame and len(frame) > 1:
        times = pd.to_numeric(frame['open_time'], errors='coerce').dropna().drop_duplicates().sort_values()
        differences = times.diff().dropna()
        if not differences.empty:
            interval = int(differences.median())
            for candidate, milliseconds in TIMEFRAME_MS.items():
                if milliseconds != interval:
                    continue
                return candidate

def _with_close_time(frame: 'pd.DataFrame', timeframe: 'str | None'=None) -> 'pd.DataFrame':
    result = frame.copy(deep=True)
    inferred = _infer_timeframe(result, timeframe)
    if 'close_time' not in result:
        if inferred is None:
            return result
        result['close_time'] = pd.to_numeric(result['open_time'], errors='coerce') + TIMEFRAME_MS[inferred]
    elif inferred is not None:
        calculated = pd.to_numeric(result['open_time'], errors='coerce') + TIMEFRAME_MS[inferred]
        result['close_time'] = pd.to_numeric(result['close_time'], errors='coerce').fillna(calculated)
    if 'closed' not in result:
        result['closed'] = True
    return result

def candles_to_frame(candles: 'Iterable[Candle] | pd.DataFrame', timeframe: 'str | None'=None) -> 'pd.DataFrame':
    '''转换为按 open_time 升序的独立 DataFrame，并去除重复开盘时间。'''

    if isinstance(candles, pd.DataFrame):
        missing = [column for column in _REQUIRED_COLUMNS if column not in candles]
        if missing:
            raise ValueError(f'K线缺少字段: {', '.join(missing)}')
        frame = _with_close_time(candles, timeframe)
    else:
        records = [{'inst_id': candle.inst_id, 'timeframe': candle.timeframe, 'open_time': candle.open_time, 'open': candle.open, 'high': candle.high, 'low': candle.low, 'close': candle.close, 'volume': candle.volume, 'quote_volume': candle.quote_volume, 'closed': candle.closed, 'close_time': candle.close_time} for candle in candles]
        frame = pd.DataFrame.from_records(records, columns=_FRAME_COLUMNS)
        if timeframe is not None:
            frame = _with_close_time(frame, timeframe)
    frame = frame.copy(deep=True)
    if frame.empty:
        for column in _REQUIRED_COLUMNS:
            if column not in frame:
                frame[column] = pd.Series(dtype=float)
        return frame
    frame['open_time'] = pd.to_numeric(frame['open_time'], errors='raise').astype('int64')
    if 'close_time' in frame:
        frame['close_time'] = pd.to_numeric(frame['close_time'], errors='raise').astype('int64')
    return frame.sort_values('open_time', kind='stable').drop_duplicates(subset='open_time', keep='last').reset_index(drop=True)

def latest_closed(candles: 'Iterable[Candle] | pd.DataFrame', event_time: 'int | None'=None, timeframe: 'str | None'=None) -> 'pd.Series | None':
    '''返回截至 event_time 最新已收盘 K 线；没有则返回 None。'''

    frame = candles_to_frame(candles, timeframe)
    if frame.empty:
        return
    eligible = frame['closed'].fillna(False).astype(bool)
    if event_time is not None and 'close_time' in frame:
        eligible &= frame['close_time'] <= int(event_time)
    closed = frame.loc[eligible]
    if closed.empty:
        return
    return closed.iloc[-1].copy()

def resample_candles(candles: 'Iterable[Candle] | pd.DataFrame', timeframe: 'str', event_time: 'int | None'=None) -> 'pd.DataFrame':
    '''按 UTC 右闭右标重采样，仅保留输入完整且全部已收盘的目标 K 线。'''

    if timeframe not in TIMEFRAME_MS:
        raise ValueError(f'不支持的周期: {timeframe}')
    source = candles_to_frame(candles)
    empty = pd.DataFrame(columns=_FRAME_COLUMNS)
    if source.empty:
        return empty
    source_timeframe = _infer_timeframe(source)
    if source_timeframe is None:
        raise ValueError('无法确定源 K 线周期，请提供 timeframe 字段或 close_time')
    source_ms = TIMEFRAME_MS[source_timeframe]
    target_ms = TIMEFRAME_MS[timeframe]
    if target_ms < source_ms or target_ms % source_ms:
        raise ValueError('目标周期必须是源周期的整数倍')
    if 'close_time' not in source:
        raise ValueError('重采样需要 close_time 或可推断的源周期')
    visible = source['closed'].fillna(False).astype(bool)
    if event_time is not None:
        visible &= source['close_time'] <= int(event_time)
    source = source.loc[visible].copy()
    if source.empty:
        return empty
    timestamp = pd.to_datetime(source['close_time'].astype('int64'), unit='ms', utc=True)
    source.index = pd.DatetimeIndex(timestamp, name='close_timestamp')
    rule = f'{target_ms // 60000}min'
    grouped = source.resample(rule, closed='right', label='right', origin='epoch')
    aggregated = grouped.agg(open=('open', 'first'), high=('high', 'max'), low=('low', 'min'), close=('close', 'last'), volume=('volume', 'sum'), source_count=('open_time', 'size'), first_source_open=('open_time', 'first'), last_source_close=('close_time', 'last'))
    if 'quote_volume' in source:
        aggregated['quote_volume'] = grouped['quote_volume'].sum()
    else:
        aggregated['quote_volume'] = 0.0
    if 'inst_id' in source:
        aggregated['inst_id'] = grouped['inst_id'].first()
    aggregated = aggregated.dropna(subset=['open', 'high', 'low', 'close'])
    if aggregated.empty:
        return empty
    close_times = (aggregated.index.astype('datetime64[ns, UTC]').asi8 // 1000000).astype('int64')
    aggregated['close_time'] = close_times
    aggregated['open_time'] = close_times - target_ms
    expected_count = target_ms // source_ms
    complete = (aggregated['source_count'] == expected_count) & (aggregated['first_source_open'] == aggregated['open_time']) & (aggregated['last_source_close'] == aggregated['close_time'])
    aggregated = aggregated.loc[complete].copy()
    if aggregated.empty:
        return empty
    aggregated['timeframe'] = timeframe
    aggregated['closed'] = True
    output = aggregated.reset_index(drop=True)
    ordered = [column for column in _FRAME_COLUMNS if column in output]
    return candles_to_frame(output[ordered], timeframe)

def align_higher_timeframes(base: 'Iterable[Candle] | pd.DataFrame', higher: 'Iterable[Candle] | pd.DataFrame | Mapping[str, Iterable[Candle] | pd.DataFrame]') -> 'pd.DataFrame | dict[str, pd.DataFrame]':
    '''向后对齐高周期数据，只允许 higher.close_time <= base.close_time。'''

    if isinstance(higher, Mapping):
        return {timeframe: align_higher_timeframes(base, frame) for timeframe, frame in higher.items()}
    base_frame = candles_to_frame(base)
    higher_frame = candles_to_frame(higher)
    if 'close_time' not in base_frame or 'close_time' not in higher_frame:
        raise ValueError('周期对齐需要 base 和 higher 的 close_time')
    base_frame = base_frame.copy(deep=True)
    higher_frame = higher_frame.loc[higher_frame['closed'].fillna(False).astype(bool)].copy()
    higher_frame = higher_frame.sort_values('close_time', kind='stable').drop_duplicates(subset='close_time', keep='last').reset_index(drop=True)
    renamed = higher_frame.rename(columns={column: f'higher_{column}' for column in higher_frame.columns})
    for frame, key in (base_frame, 'close_time'), (renamed, 'higher_close_time'):
        frame[key] = pd.to_numeric(frame[key], errors='raise').astype('int64')
    aligned = pd.merge_asof(base_frame.sort_values('close_time', kind='stable').reset_index(drop=True), renamed, left_on='close_time', right_on='higher_close_time', direction='backward', allow_exact_matches=True)
    return aligned.sort_values(['open_time', 'close_time'], kind='stable').reset_index(drop=True)

__all__ = ['align_higher_timeframes', 'candles_to_frame', 'latest_closed', 'resample_candles']
