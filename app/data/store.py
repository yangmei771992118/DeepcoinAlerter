from __future__ import annotations
import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from app.core.models import (Alert, Candle, Direction, PaperOrder, PaperPosition, RiskState, Severity, now_ms)
_SCHEMA = '\nCREATE TABLE IF NOT EXISTS candles (\n    inst_id TEXT NOT NULL,\n    timeframe TEXT NOT NULL,\n    open_time INTEGER NOT NULL,\n    open REAL NOT NULL,\n    high REAL NOT NULL,\n    low REAL NOT NULL,\n    close REAL NOT NULL,\n    volume REAL NOT NULL,\n    quote_volume REAL NOT NULL,\n    closed INTEGER NOT NULL,\n    PRIMARY KEY (inst_id, timeframe, open_time)\n);\n\nCREATE TABLE IF NOT EXISTS alerts (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    inst_id TEXT NOT NULL,\n    timeframe TEXT NOT NULL,\n    event_time INTEGER NOT NULL,\n    created_at INTEGER NOT NULL,\n    rule TEXT NOT NULL,\n    severity INTEGER NOT NULL,\n    direction TEXT NOT NULL,\n    score REAL NOT NULL,\n    title TEXT NOT NULL,\n    message TEXT NOT NULL,\n    evidence_json TEXT NOT NULL,\n    provisional INTEGER NOT NULL,\n    acknowledged INTEGER NOT NULL DEFAULT 0\n);\n\nCREATE TABLE IF NOT EXISTS paper_orders (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    inst_id TEXT NOT NULL,\n    side TEXT NOT NULL,\n    size REAL NOT NULL,\n    created_at INTEGER NOT NULL,\n    client_id TEXT NOT NULL UNIQUE,\n    order_type TEXT NOT NULL,\n    price REAL,\n    reduce_only INTEGER NOT NULL,\n    status TEXT NOT NULL,\n    filled_price REAL,\n    filled_at INTEGER,\n    reason TEXT NOT NULL\n);\n\nCREATE TABLE IF NOT EXISTS paper_positions (\n    inst_id TEXT PRIMARY KEY,\n    side TEXT NOT NULL,\n    size REAL NOT NULL,\n    entry_price REAL NOT NULL,\n    opened_at INTEGER NOT NULL,\n    leverage REAL NOT NULL,\n    stop_loss REAL,\n    take_profit REAL,\n    margin REAL NOT NULL\n);\n\nCREATE TABLE IF NOT EXISTS risk_state (\n    day TEXT PRIMARY KEY,\n    starting_equity REAL NOT NULL,\n    realized_pnl REAL NOT NULL,\n    open_disabled INTEGER NOT NULL,\n    reduce_only INTEGER NOT NULL,\n    kill_switch INTEGER NOT NULL,\n    reason TEXT NOT NULL\n);\n\nCREATE TABLE IF NOT EXISTS settings (\n    key TEXT PRIMARY KEY,\n    value TEXT NOT NULL\n);\n\nCREATE INDEX IF NOT EXISTS idx_candles_series_time\n    ON candles (inst_id, timeframe, open_time);\nCREATE INDEX IF NOT EXISTS idx_alerts_created_at ON alerts (created_at, id);\nCREATE INDEX IF NOT EXISTS idx_orders_created_at ON paper_orders (created_at, id);\n'

_AITRADE_SCHEMA = '''
CREATE TABLE IF NOT EXISTS aitrade_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    kind TEXT NOT NULL,
    direction TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0,
    price REAL NOT NULL,
    atr_pct REAL,
    change_pct REAL,
    window_minutes REAL,
    stance TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    bar_time INTEGER NOT NULL DEFAULT 0,
    due_bar_time INTEGER,
    outcome TEXT,
    outcome_price REAL,
    regime TEXT,
    strength TEXT,
    location TEXT,
    stop_loss REAL NOT NULL DEFAULT 0,
    take_profit REAL NOT NULL DEFAULT 0,
    invalid_level REAL NOT NULL DEFAULT 0,
    effective INTEGER NOT NULL DEFAULT 0,
    notified INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_aitrade_events_created
    ON aitrade_events (created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_aitrade_events_symbol
    ON aitrade_events (symbol, timeframe, created_at DESC);

CREATE TABLE IF NOT EXISTS forecast_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    source_timeframe TEXT NOT NULL DEFAULT '5m',
    horizon_minutes INTEGER NOT NULL,
    anchor REAL NOT NULL,
    predicted REAL NOT NULL,
    low REAL NOT NULL,
    high REAL NOT NULL,
    prob_up REAL NOT NULL DEFAULT 0,
    samples INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    due_at INTEGER NOT NULL,
    actual REAL,
    abs_error_pct REAL,
    direction_hit INTEGER,
    trend INTEGER,
    vol_bucket INTEGER,
    atr_pct REAL
);

CREATE INDEX IF NOT EXISTS idx_forecast_samples_created
    ON forecast_samples (created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_forecast_samples_pending
    ON forecast_samples (symbol, actual);
CREATE UNIQUE INDEX IF NOT EXISTS idx_forecast_samples_anchor
    ON forecast_samples (symbol, horizon_minutes, created_at);

CREATE TABLE IF NOT EXISTS chart_drawings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chart_drawings_scope
    ON chart_drawings (symbol, timeframe, id);
'''


class SQLiteStore:
    def __init__(self, database_path: 'str | Path') -> 'None':
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.executescript(_SCHEMA)
            connection.executescript(_AITRADE_SCHEMA)
            columns = {str(row['name']) for row in connection.execute('PRAGMA table_info(aitrade_events)').fetchall()}
            for name, column_type in (('regime', 'TEXT'), ('strength', 'TEXT'), ('location', 'TEXT'), ('atr_pct', 'REAL')):
                if name not in columns:
                    connection.execute(f'ALTER TABLE aitrade_events ADD COLUMN {name} {column_type}')
            if 'effective' not in columns:
                connection.execute('ALTER TABLE aitrade_events ADD COLUMN effective INTEGER NOT NULL DEFAULT 0')
                connection.execute("UPDATE aitrade_events SET effective=-1 WHERE outcome='hit'")
            if 'notified' not in columns:
                connection.execute('ALTER TABLE aitrade_events ADD COLUMN notified INTEGER NOT NULL DEFAULT 1')
            for name, column_type in (('stop_loss', 'REAL'), ('take_profit', 'REAL'), ('invalid_level', 'REAL')):
                if name not in columns:
                    connection.execute(f'ALTER TABLE aitrade_events ADD COLUMN {name} {column_type} NOT NULL DEFAULT 0')
            sample_columns = {str(row['name']) for row in connection.execute('PRAGMA table_info(forecast_samples)').fetchall()}
            for name, column_type in (('trend', 'INTEGER'), ('vol_bucket', 'INTEGER'), ('atr_pct', 'REAL')):
                if name not in sample_columns:
                    connection.execute(f'ALTER TABLE forecast_samples ADD COLUMN {name} {column_type}')
            migrated = connection.execute("SELECT value FROM settings WHERE key='aitrade_effective_legacy_v1'").fetchone()
            if migrated is None:
                connection.execute("UPDATE aitrade_events SET effective=-1 WHERE outcome='hit' AND effective=0")
                connection.execute("INSERT INTO settings (key, value) VALUES ('aitrade_effective_legacy_v1', '1') ON CONFLICT (key) DO UPDATE SET value=excluded.value")
            cutoff_row = connection.execute("SELECT value FROM settings WHERE key='aitrade_effective_cutoff'").fetchone()
            if cutoff_row is None:
                self._effective_cutoff = now_ms()
                connection.execute("INSERT INTO settings (key, value) VALUES ('aitrade_effective_cutoff', ?)", (str(self._effective_cutoff),))
            else:
                try:
                    self._effective_cutoff = int(cutoff_row['value'])
                except (TypeError, ValueError):
                    self._effective_cutoff = now_ms()

    @contextmanager
    def _connection(self) -> 'Iterator[sqlite3.Connection]':
        connection = sqlite3.connect(self.database_path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('PRAGMA busy_timeout=10000')
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def upsert_candles(self, candles: 'Iterable[Candle]') -> 'int':
        rows = [(item.inst_id, item.timeframe, item.open_time, item.open, item.high, item.low, item.close, item.volume, item.quote_volume, int(item.closed)) for item in candles]
        if not rows:
            return 0
        with self._connection() as connection:
            connection.executemany('\n                INSERT INTO candles (\n                    inst_id, timeframe, open_time, open, high, low, close,\n                    volume, quote_volume, closed\n                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)\n                ON CONFLICT (inst_id, timeframe, open_time) DO UPDATE SET\n                    open=excluded.open,\n                    high=excluded.high,\n                    low=excluded.low,\n                    close=excluded.close,\n                    volume=excluded.volume,\n                    quote_volume=excluded.quote_volume,\n                    closed=excluded.closed\n                ', rows)
        return len(rows)

    def load_candles(self, inst_id: 'str', timeframe: 'str', limit: 'int | None'=1000, *, since: 'int | None'=None, before: 'int | None'=None) -> 'list[Candle]':
        if limit is not None and limit <= 0:
            raise ValueError('limit 必须大于零或为 None')
        conditions = ['inst_id=?', 'timeframe=?']
        parameters = [inst_id, timeframe]
        if since is not None:
            conditions.append('open_time>=?')
            parameters.append(since)
        if before is not None:
            conditions.append('open_time<?')
            parameters.append(before)
        where = ' AND '.join(conditions)
        if limit is None:
            sql = f'SELECT * FROM candles WHERE {where} ORDER BY open_time ASC'
        else:
            sql = f'SELECT * FROM (SELECT * FROM candles WHERE {where} ORDER BY open_time DESC LIMIT ?) ORDER BY open_time ASC'
            parameters.append(limit)
        with self._connection() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [Candle(inst_id=row['inst_id'], timeframe=row['timeframe'], open_time=row['open_time'], open=row['open'], high=row['high'], low=row['low'], close=row['close'], volume=row['volume'], quote_volume=row['quote_volume'], closed=bool(row['closed'])) for row in rows]

    def save_alert(self, alert: 'Alert') -> 'int':
        evidence_json = json.dumps(alert.evidence, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        values = alert.inst_id, alert.timeframe, alert.event_time, alert.created_at, alert.rule, int(alert.severity), alert.direction.value, alert.score, alert.title, alert.message, evidence_json, int(alert.provisional), int(alert.acknowledged)
        with self._connection() as connection:
            if alert.id is None:
                cursor = connection.execute('\n                    INSERT INTO alerts (\n                        inst_id, timeframe, event_time, created_at, rule, severity,\n                        direction, score, title, message, evidence_json, provisional,\n                        acknowledged\n                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)\n                    ', values)
                alert.id = int(cursor.lastrowid)
            else:
                connection.execute('\n                    INSERT INTO alerts (\n                        id, inst_id, timeframe, event_time, created_at, rule, severity,\n                        direction, score, title, message, evidence_json, provisional,\n                        acknowledged\n                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)\n                    ON CONFLICT (id) DO UPDATE SET\n                        inst_id=excluded.inst_id,\n                        timeframe=excluded.timeframe,\n                        event_time=excluded.event_time,\n                        created_at=excluded.created_at,\n                        rule=excluded.rule,\n                        severity=excluded.severity,\n                        direction=excluded.direction,\n                        score=excluded.score,\n                        title=excluded.title,\n                        message=excluded.message,\n                        evidence_json=excluded.evidence_json,\n                        provisional=excluded.provisional,\n                        acknowledged=excluded.acknowledged\n                    ', (alert.id, *values))
        return alert.id

    @staticmethod
    def _alert_from_row(row: 'sqlite3.Row') -> 'Alert':
        evidence = json.loads(row['evidence_json'])
        if not isinstance(evidence, dict):
            raise ValueError('Alert evidence_json 必须包含 JSON 对象')
        return Alert(id=row['id'], inst_id=row['inst_id'], timeframe=row['timeframe'], event_time=row['event_time'], created_at=row['created_at'], rule=row['rule'], severity=Severity(row['severity']), direction=Direction(row['direction']), score=row['score'], title=row['title'], message=row['message'], evidence=evidence, provisional=bool(row['provisional']), acknowledged=bool(row['acknowledged']))

    def load_alerts(self, inst_id: 'str | None'=None, limit: 'int | None'=200, *, unacknowledged_only: 'bool'=False) -> 'list[Alert]':
        if limit is not None and limit <= 0:
            raise ValueError('limit 必须大于零或为 None')
        conditions = []
        parameters = []
        if inst_id is not None:
            conditions.append('inst_id=?')
            parameters.append(inst_id)
        if unacknowledged_only:
            conditions.append('acknowledged=0')
        where = f'WHERE {' AND '.join(conditions)}' if conditions else ''
        sql = f'SELECT * FROM alerts {where} ORDER BY created_at DESC, id DESC'
        if limit is not None:
            sql += ' LIMIT ?'
            parameters.append(limit)
        with self._connection() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [self._alert_from_row(row) for row in rows]

    def acknowledge_alert(self, alert_id: 'int') -> 'bool':
        with self._connection() as connection:
            cursor = connection.execute('UPDATE alerts SET acknowledged=1 WHERE id=?', (alert_id,))
        return cursor.rowcount > 0

    def save_order(self, order: 'PaperOrder') -> 'int':
        values = order.inst_id, order.side, order.size, order.created_at, order.client_id, order.order_type, order.price, int(order.reduce_only), order.status, order.filled_price, order.filled_at, order.reason
        with self._connection() as connection:
            connection.execute('\n                INSERT INTO paper_orders (\n                    inst_id, side, size, created_at, client_id, order_type, price,\n                    reduce_only, status, filled_price, filled_at, reason\n                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)\n                ON CONFLICT (client_id) DO UPDATE SET\n                    inst_id=excluded.inst_id,\n                    side=excluded.side,\n                    size=excluded.size,\n                    created_at=excluded.created_at,\n                    order_type=excluded.order_type,\n                    price=excluded.price,\n                    reduce_only=excluded.reduce_only,\n                    status=excluded.status,\n                    filled_price=excluded.filled_price,\n                    filled_at=excluded.filled_at,\n                    reason=excluded.reason\n                ', values)
            row = connection.execute('SELECT id FROM paper_orders WHERE client_id=?', (order.client_id,)).fetchone()
        if row is None:
            raise RuntimeError('模拟订单保存后无法读取 ID')
        order.id = int(row['id'])
        return order.id

    def load_orders(self, limit: 'int | None'=200, *, inst_id: 'str | None'=None, status: 'str | None'=None) -> 'list[PaperOrder]':
        if limit is not None and limit <= 0:
            raise ValueError('limit 必须大于零或为 None')
        conditions = []
        parameters = []
        if inst_id is not None:
            conditions.append('inst_id=?')
            parameters.append(inst_id)
        if status is not None:
            conditions.append('status=?')
            parameters.append(status)
        where = f'WHERE {' AND '.join(conditions)}' if conditions else ''
        sql = f'SELECT * FROM paper_orders {where} ORDER BY created_at DESC, id DESC'
        if limit is not None:
            sql += ' LIMIT ?'
            parameters.append(limit)
        with self._connection() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [PaperOrder(id=row['id'], inst_id=row['inst_id'], side=row['side'], size=row['size'], created_at=row['created_at'], client_id=row['client_id'], order_type=row['order_type'], price=row['price'], reduce_only=bool(row['reduce_only']), status=row['status'], filled_price=row['filled_price'], filled_at=row['filled_at'], reason=row['reason']) for row in rows]

    def save_position(self, position: 'PaperPosition') -> 'None':
        with self._connection() as connection:
            connection.execute('\n                INSERT INTO paper_positions (\n                    inst_id, side, size, entry_price, opened_at, leverage,\n                    stop_loss, take_profit, margin\n                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)\n                ON CONFLICT (inst_id) DO UPDATE SET\n                    side=excluded.side,\n                    size=excluded.size,\n                    entry_price=excluded.entry_price,\n                    opened_at=excluded.opened_at,\n                    leverage=excluded.leverage,\n                    stop_loss=excluded.stop_loss,\n                    take_profit=excluded.take_profit,\n                    margin=excluded.margin\n                ', (position.inst_id, position.side, position.size, position.entry_price, position.opened_at, position.leverage, position.stop_loss, position.take_profit, position.margin))

    def load_positions(self) -> 'list[PaperPosition]':
        with self._connection() as connection:
            rows = connection.execute('SELECT * FROM paper_positions ORDER BY inst_id ASC').fetchall()
        return [PaperPosition(inst_id=row['inst_id'], side=row['side'], size=row['size'], entry_price=row['entry_price'], opened_at=row['opened_at'], leverage=row['leverage'], stop_loss=row['stop_loss'], take_profit=row['take_profit'], margin=row['margin']) for row in rows]

    def delete_position(self, inst_id: 'str') -> 'bool':
        with self._connection() as connection:
            cursor = connection.execute('DELETE FROM paper_positions WHERE inst_id=?', (inst_id,))
        return cursor.rowcount > 0

    def save_risk_state(self, state: 'RiskState') -> 'None':
        with self._connection() as connection:
            connection.execute('\n                INSERT INTO risk_state (\n                    day, starting_equity, realized_pnl, open_disabled,\n                    reduce_only, kill_switch, reason\n                ) VALUES (?, ?, ?, ?, ?, ?, ?)\n                ON CONFLICT (day) DO UPDATE SET\n                    starting_equity=excluded.starting_equity,\n                    realized_pnl=excluded.realized_pnl,\n                    open_disabled=excluded.open_disabled,\n                    reduce_only=excluded.reduce_only,\n                    kill_switch=excluded.kill_switch,\n                    reason=excluded.reason\n                ', (state.day, state.starting_equity, state.realized_pnl, int(state.open_disabled), int(state.reduce_only), int(state.kill_switch), state.reason))

    def load_risk_state(self, day: 'str | None'=None) -> 'RiskState | None':
        if day is None:
            sql = 'SELECT * FROM risk_state ORDER BY day DESC LIMIT 1'
            parameters = ()
        else:
            sql = 'SELECT * FROM risk_state WHERE day=?'
            parameters = (day,)
        with self._connection() as connection:
            row = connection.execute(sql, parameters).fetchone()
        if row is None:
            return
        return RiskState(day=row['day'], starting_equity=row['starting_equity'], realized_pnl=row['realized_pnl'], open_disabled=bool(row['open_disabled']), reduce_only=bool(row['reduce_only']), kill_switch=bool(row['kill_switch']), reason=row['reason'])

    def get_setting(self, key: 'str', default: 'str | None'=None) -> 'str | None':
        with self._connection() as connection:
            row = connection.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        if row is None:
            return default
        return str(row['value'])

    def set_setting(self, key: 'str', value: 'Any') -> 'None':
        with self._connection() as connection:
            connection.execute('\n                INSERT INTO settings (key, value) VALUES (?, ?)\n                ON CONFLICT (key) DO UPDATE SET value=excluded.value\n                ', (key, str(value)))

    def settings_snapshot(self) -> 'dict[str, str]':
        with self._connection() as connection:
            rows = connection.execute('SELECT key, value FROM settings ORDER BY key ASC').fetchall()
        return {str(row['key']): str(row['value']) for row in rows}

    def import_settings(self, values: 'dict') -> 'int':
        rows = [(str(key), str(value)) for key, value in values.items() if isinstance(key, str)]
        if not rows:
            return 0
        with self._connection() as connection:
            connection.executemany(
                '\n                INSERT INTO settings (key, value) VALUES (?, ?)\n                ON CONFLICT (key) DO UPDATE SET value=excluded.value\n                ',
                rows,
            )
        return len(rows)

    def upsert_raw_candles(self, inst_id: 'str', timeframe: 'str', candles: 'list[dict]') -> 'int':
        '''把爱交易原始 K 线（ts 为秒）写入本地缓存，用于扩大经验分布样本。'''
        rows = []
        for candle in candles:
            try:
                rows.append((inst_id, timeframe, int(candle['ts']), float(candle['open']), float(candle['high']), float(candle['low']), float(candle['close']), float(candle.get('vol') or 0.0), float(candle.get('amt') or 0.0), 1))
            except (KeyError, TypeError, ValueError):
                continue
        if not rows:
            return 0
        with self._connection() as connection:
            connection.executemany(
                '\n                INSERT INTO candles (\n                    inst_id, timeframe, open_time, open, high, low, close,\n                    volume, quote_volume, closed\n                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)\n                ON CONFLICT (inst_id, timeframe, open_time) DO UPDATE SET\n                    open=excluded.open, high=excluded.high, low=excluded.low,\n                    close=excluded.close, volume=excluded.volume,\n                    quote_volume=excluded.quote_volume\n                ',
                rows,
            )
        return len(rows)

    def load_raw_candles(self, inst_id: 'str', timeframe: 'str', limit: 'int' = 4000) -> 'list[dict]':
        with self._connection() as connection:
            rows = connection.execute(
                '\n                SELECT open_time, open, high, low, close, volume, quote_volume FROM (\n                    SELECT * FROM candles WHERE inst_id=? AND timeframe=?\n                    ORDER BY open_time DESC LIMIT ?\n                ) ORDER BY open_time ASC\n                ',
                (inst_id, timeframe, max(1, int(limit))),
            ).fetchall()
        return [{'ts': int(row['open_time']), 'open': float(row['open']), 'high': float(row['high']), 'low': float(row['low']), 'close': float(row['close']), 'vol': float(row['volume']), 'amt': float(row['quote_volume'])} for row in rows]

    def save_aitrade_event(self, event: 'dict[str, Any]') -> 'int':
        values = (
            event['symbol'],
            event['timeframe'],
            event['kind'],
            event['direction'],
            float(event.get('confidence') or 0.0),
            float(event['price']),
            None if event.get('atr_pct') is None else float(event['atr_pct']),
            None if event.get('change_pct') is None else float(event['change_pct']),
            None if event.get('window_minutes') is None else float(event['window_minutes']),
            str(event.get('stance') or ''),
            str(event.get('message') or ''),
            int(event.get('bar_time') or 0),
            None if event.get('due_bar_time') is None else int(event['due_bar_time']),
            event.get('outcome'),
            None if event.get('outcome_price') is None else float(event['outcome_price']),
            event.get('regime'),
            event.get('strength'),
            event.get('location'),
            float(event.get('stop_loss') or 0.0),
            float(event.get('take_profit') or 0.0),
            float(event.get('invalid_level') or 0.0),
            int(event.get('effective') or 0),
            int(event.get('notified', 1)),
            int(event.get('created_at') or now_ms()),
        )
        with self._connection() as connection:
            cursor = connection.execute(
                '\n                INSERT INTO aitrade_events (\n                    symbol, timeframe, kind, direction, confidence, price, atr_pct,\n                    change_pct, window_minutes, stance, message, bar_time,\n                    due_bar_time, outcome, outcome_price, regime, strength,\n                    location, stop_loss, take_profit, invalid_level, effective, notified, created_at\n                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)\n                ',
                values,
            )
            return int(cursor.lastrowid)

    def pending_aitrade_events(self, symbol: 'str | None' = None) -> 'list[dict[str, Any]]':
        conditions = ["kind='predict'", 'outcome IS NULL']
        parameters: 'list[Any]' = []
        if symbol is not None:
            conditions.append('symbol=?')
            parameters.append(symbol)
        sql = f"SELECT * FROM aitrade_events WHERE {' AND '.join(conditions)} ORDER BY id ASC"
        with self._connection() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [dict(row) for row in rows]

    def settle_aitrade_event(self, event_id: 'int', outcome: 'str', outcome_price: 'float', effective: 'int' = 0) -> 'bool':
        with self._connection() as connection:
            cursor = connection.execute(
                'UPDATE aitrade_events SET outcome=?, outcome_price=?, effective=? WHERE id=? AND outcome IS NULL',
                (outcome, float(outcome_price), int(effective), int(event_id)),
            )
        return cursor.rowcount > 0

    def load_aitrade_events(self, symbol: 'str | None' = None, kind: 'str | None' = None, outcome: 'str | None' = None, limit: 'int | None' = 1000, notified: 'bool | None' = None) -> 'list[dict[str, Any]]':
        conditions = []
        parameters: 'list[Any]' = []
        if symbol:
            conditions.append('symbol=?')
            parameters.append(symbol)
        if kind:
            conditions.append('kind=?')
            parameters.append(kind)
        if outcome == 'settled':
            conditions.append("outcome IN ('hit', 'miss')")
        elif outcome == 'pending':
            conditions.append('outcome IS NULL')
            conditions.append("kind='predict'")
        elif outcome:
            conditions.append('outcome=?')
            parameters.append(outcome)
        if notified is True:
            conditions.append('notified=1')
        elif notified is False:
            conditions.append('notified=0')
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ''
        sql = f'SELECT * FROM aitrade_events {where} ORDER BY created_at DESC, id DESC'
        if limit is not None:
            sql += ' LIMIT ?'
            parameters.append(int(limit))
        with self._connection() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [dict(row) for row in rows]

    def aitrade_stats(self, symbol: 'str | None' = None, kind: 'str | None' = None, notified: 'bool | None' = None, outcome: 'str | None' = None) -> 'dict[str, int | float]':
        conditions = []
        parameters: 'list[Any]' = []
        if symbol:
            conditions.append('symbol=?')
            parameters.append(symbol)
        if kind:
            conditions.append('kind=?')
            parameters.append(kind)
        if notified is True:
            conditions.append('notified=1')
        elif notified is False:
            conditions.append('notified=0')
        if outcome == 'settled':
            conditions.append("outcome IN ('hit', 'miss')")
        elif outcome == 'pending':
            conditions.append('outcome IS NULL')
            conditions.append("kind='predict'")
        elif outcome:
            conditions.append('outcome=?')
            parameters.append(outcome)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ''
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT kind, outcome, effective, COUNT(*) AS amount, COALESCE(SUM(CASE WHEN created_at>=? THEN 1 ELSE 0 END), 0) AS fresh_amount FROM aitrade_events {where} GROUP BY kind, outcome, effective",
                [self._effective_cutoff, *parameters],
            ).fetchall()
        total = settled = hit = miss = void = volatility = effective_hits = effective_known = 0
        for row in rows:
            amount = int(row['amount'])
            if row['kind'] == 'volatility':
                volatility += amount
                continue
            total += amount
            if row['outcome'] in ('hit', 'miss'):
                settled += amount
                effective = int(row['effective'] if row['effective'] is not None else 0)
                fresh = int(row['fresh_amount'] or 0)
                if effective >= 0:
                    effective_known += fresh
                if row['outcome'] == 'hit':
                    hit += amount
                    if effective == 1:
                        effective_hits += fresh
                else:
                    miss += amount
            elif row['outcome'] == 'void':
                void += amount
        return {
            'total': total,
            'settled': settled,
            'hit': hit,
            'miss': miss,
            'void': void,
            'effective_hits': effective_hits,
            'effective_known': effective_known,
            'volatility': volatility,
            'hit_rate': (hit / settled) if settled else 0.0,
            'effective_hit_rate': (effective_hits / effective_known) if effective_known else 0.0,
        }

    def aitrade_symbols(self) -> 'list[str]':
        with self._connection() as connection:
            rows = connection.execute('SELECT DISTINCT symbol FROM aitrade_events ORDER BY symbol ASC').fetchall()
        return [str(row['symbol']) for row in rows]

    def last_aitrade_direction(self, symbol: 'str', timeframe: 'str', since_ms: 'int | None' = None) -> 'str | None':
        conditions = ["kind='predict'", 'symbol=?', 'timeframe=?', "COALESCE(outcome, '') != 'void'"]
        parameters: 'list[Any]' = [symbol, timeframe]
        if since_ms is not None:
            conditions.append('created_at>=?')
            parameters.append(int(since_ms))
        with self._connection() as connection:
            row = connection.execute(
                f"SELECT direction FROM aitrade_events WHERE {' AND '.join(conditions)} ORDER BY id DESC LIMIT 1",
                parameters,
            ).fetchone()
        return None if row is None else str(row['direction'])

    def aitrade_bucket_stats(self, timeframe: 'str', direction: 'str', regime: 'str', strength: 'str') -> 'dict[str, int]':
        with self._connection() as connection:
            row = connection.execute(
                "\n                SELECT COALESCE(SUM(CASE WHEN effective>=0 THEN 1 ELSE 0 END), 0) AS settled,\n                       COALESCE(SUM(CASE WHEN outcome='hit' AND effective=1 THEN 1 ELSE 0 END), 0) AS hits\n                FROM aitrade_events\n                WHERE kind='predict' AND timeframe=? AND direction=? AND regime=? AND strength=?\n                  AND created_at>=? AND outcome IN ('hit', 'miss')\n                ",
                (timeframe, direction, regime, strength, self._effective_cutoff),
            ).fetchone()
        return {'settled': int(row['settled'] or 0), 'hits': int(row['hits'] or 0)}

    def aitrade_calibration(self, timeframe: 'str | None' = None) -> 'list[dict[str, Any]]':
        conditions = ["kind='predict'", 'regime IS NOT NULL', 'strength IS NOT NULL', 'created_at>=?']
        parameters: 'list[Any]' = [self._effective_cutoff]
        if timeframe:
            conditions.append('timeframe=?')
            parameters.append(timeframe)
        sql = f"\n            SELECT timeframe, direction, regime, strength,\n                   COUNT(*) AS total,\n                   SUM(CASE WHEN outcome IN ('hit', 'miss') AND effective>=0 THEN 1 ELSE 0 END) AS settled,\n                   COALESCE(SUM(CASE WHEN outcome='hit' AND effective=1 THEN 1 ELSE 0 END), 0) AS hits,\n                   COALESCE(SUM(CASE WHEN outcome='hit' AND effective=0 THEN 1 ELSE 0 END), 0) AS weak,\n                   COALESCE(SUM(CASE WHEN outcome='miss' AND effective>=0 THEN 1 ELSE 0 END), 0) AS misses,\n                   COALESCE(SUM(CASE WHEN outcome='void' THEN 1 ELSE 0 END), 0) AS voids,\n                   COALESCE(SUM(CASE WHEN outcome IS NULL THEN 1 ELSE 0 END), 0) AS pending\n            FROM aitrade_events\n            WHERE {' AND '.join(conditions)}\n            GROUP BY timeframe, direction, regime, strength\n            ORDER BY timeframe ASC, direction ASC, settled DESC\n        "
        with self._connection() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [dict(row) for row in rows]

    def save_forecast_sample(self, sample: 'dict[str, Any]') -> 'int':
        '''保存锚定预测；新样本的 created_at 为 5m 收盘时间，重复锚点返回 0。'''
        values = (
            str(sample['symbol']),
            str(sample.get('source_timeframe') or '5m'),
            int(sample['horizon_minutes']),
            float(sample['anchor']),
            float(sample['predicted']),
            float(sample.get('low') or sample['predicted']),
            float(sample.get('high') or sample['predicted']),
            float(sample.get('prob_up') or 0.0),
            int(sample.get('samples') or 0),
            int(sample.get('created_at') or now_ms()),
            int(sample['due_at']),
            None if sample.get('trend') is None else int(sample['trend']),
            None if sample.get('vol_bucket') is None else int(sample['vol_bucket']),
            None if sample.get('atr_pct') is None else float(sample['atr_pct']),
        )
        with self._connection() as connection:
            cursor = connection.execute(
                '\n                INSERT INTO forecast_samples (\n                    symbol, source_timeframe, horizon_minutes, anchor, predicted,\n                    low, high, prob_up, samples, created_at, due_at,\n                    trend, vol_bucket, atr_pct\n                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)\n                ON CONFLICT(symbol, horizon_minutes, created_at) DO NOTHING\n                ',
                values,
            )
            if cursor.rowcount == 0:
                return 0
            return int(cursor.lastrowid)

    def pending_forecast_samples(self, symbol: 'str | None' = None, limit: 'int' = 2000) -> 'list[dict[str, Any]]':
        conditions = ['actual IS NULL']
        parameters: 'list[Any]' = []
        if symbol:
            conditions.append('symbol=?')
            parameters.append(symbol)
        sql = f"SELECT * FROM forecast_samples WHERE {' AND '.join(conditions)} ORDER BY id ASC LIMIT ?"
        parameters.append(max(1, int(limit)))
        with self._connection() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [dict(row) for row in rows]

    def settle_forecast_sample(self, sample_id: 'int', actual: 'float', abs_error_pct: 'float', direction_hit: 'int') -> 'bool':
        with self._connection() as connection:
            cursor = connection.execute(
                'UPDATE forecast_samples SET actual=?, abs_error_pct=?, direction_hit=? WHERE id=? AND actual IS NULL',
                (float(actual), float(abs_error_pct), int(direction_hit), int(sample_id)),
            )
        return cursor.rowcount > 0

    def drop_forecast_sample(self, sample_id: 'int') -> 'bool':
        '''丢弃无法按时结算的样本（例如程序关闭导致错过到期窗口），避免污染误差统计。'''
        with self._connection() as connection:
            cursor = connection.execute('DELETE FROM forecast_samples WHERE id=? AND actual IS NULL', (int(sample_id),))
        return cursor.rowcount > 0

    def save_chart_drawing(self, symbol: 'str', timeframe: 'str', kind: 'str', payload: 'dict[str, Any]') -> 'int':
        '''保存图表划线；坐标使用图表数据坐标，按品种与周期隔离。'''
        with self._connection() as connection:
            cursor = connection.execute(
                'INSERT INTO chart_drawings (symbol, timeframe, kind, payload, created_at) VALUES (?, ?, ?, ?, ?)',
                (str(symbol), str(timeframe), str(kind), json.dumps(payload, ensure_ascii=False), now_ms()),
            )
            return int(cursor.lastrowid)

    def chart_drawings(self, symbol: 'str', timeframe: 'str') -> 'list[dict[str, Any]]':
        with self._connection() as connection:
            rows = connection.execute(
                'SELECT id, kind, payload, created_at FROM chart_drawings WHERE symbol=? AND timeframe=? ORDER BY id ASC',
                (str(symbol), str(timeframe)),
            ).fetchall()
        result: 'list[dict[str, Any]]' = []
        for row in rows:
            try:
                payload = json.loads(row['payload'])
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            result.append({'id': int(row['id']), 'kind': str(row['kind']), 'payload': payload, 'created_at': int(row['created_at'])})
        return result

    def update_chart_drawing(self, drawing_id: 'int', payload: 'dict[str, Any]') -> 'bool':
        with self._connection() as connection:
            cursor = connection.execute(
                'UPDATE chart_drawings SET payload=? WHERE id=?',
                (json.dumps(payload, ensure_ascii=False), int(drawing_id)),
            )
        return cursor.rowcount > 0

    def delete_chart_drawing(self, drawing_id: 'int') -> 'bool':
        with self._connection() as connection:
            cursor = connection.execute('DELETE FROM chart_drawings WHERE id=?', (int(drawing_id),))
        return cursor.rowcount > 0

    def clear_chart_drawings(self, symbol: 'str', timeframe: 'str') -> 'int':
        with self._connection() as connection:
            cursor = connection.execute('DELETE FROM chart_drawings WHERE symbol=? AND timeframe=?', (str(symbol), str(timeframe)))
        return int(cursor.rowcount)

    def _alert_category(self, message: 'str') -> 'str':
        text = str(message or '')
        if '临近' in text:
            return 'proximity'
        if '压缩' in text:
            return 'squeeze'
        if '量价' in text:
            return 'volume'
        return 'volatility'

    def alert_outcomes(self, days: 'int' = 7, symbol: 'str | None' = None, limit: 'int' = 1000) -> 'list[dict[str, Any]]':
        '''统计波动/提前预警与 ATR 通道共振后 15/30/60 分钟的延续率与平均最大有利/不利波动。

        用预警时的价格作为基准，读取预警后 1 小时内的 5 分钟本地 K 线；
        统计 kind='volatility' 且方向为 up/down 的预警（按消息前缀区分临近/压缩/量价），
        以及 kind='channel' 的 ATR 通道共振事件（单独归为 channel 类）。
        '''
        cutoff = now_ms() - max(1, int(days)) * 86400000
        conditions = ["kind IN ('volatility', 'channel')", "direction IN ('up', 'down')", 'created_at>=?']
        parameters: 'list[Any]' = [cutoff]
        if symbol:
            conditions.append('symbol=?')
            parameters.append(symbol)
        sql = f"SELECT id, symbol, kind, direction, price, message, created_at FROM aitrade_events WHERE {' AND '.join(conditions)} ORDER BY id DESC LIMIT ?"
        parameters.append(max(50, min(5000, int(limit))))
        with self._connection() as connection:
            events = connection.execute(sql, parameters).fetchall()
            groups: 'dict[tuple[str, str], list[dict[int, dict[str, float]]]]' = {}
            for event in events:
                entry = float(event['price'] or 0.0)
                if entry <= 0:
                    continue
                start = int(event['created_at'] // 1000)
                candles = connection.execute(
                    "SELECT open_time, high, low, close FROM candles WHERE inst_id=? AND timeframe='5m' AND open_time>=? AND open_time<=? ORDER BY open_time",
                    (event['symbol'], start, start + 3600),
                ).fetchall()
                if not candles:
                    continue
                direction = str(event['direction']).lower()
                category = 'channel' if str(event['kind']) == 'channel' else self._alert_category(event['message'])
                outcomes: 'dict[int, dict[str, float]]' = {}
                for minutes in (15, 30, 60):
                    target = start + minutes * 60
                    # 选收盘时间最接近目标时刻的 5m K 线，避免把“15 分钟”实际算成 20 分钟。
                    future = min(candles, key=lambda item: abs(int(item['open_time']) + 300 - target))
                    path = [item for item in candles if int(item['open_time']) <= int(future['open_time'])]
                    if not path:
                        continue
                    close = float(future['close'])
                    if direction == 'up':
                        mfe = max(float(item['high']) for item in path) / entry - 1.0
                        mae = min(float(item['low']) for item in path) / entry - 1.0
                        hit = close > entry
                    else:
                        mfe = 1.0 - min(float(item['low']) for item in path) / entry
                        mae = 1.0 - max(float(item['high']) for item in path) / entry
                        hit = close < entry
                    outcomes[minutes] = {'hit': 1.0 if hit else 0.0, 'mfe': mfe, 'mae': mae}
                if outcomes:
                    groups.setdefault((category, direction), []).append(outcomes)
        results: 'list[dict[str, Any]]' = []
        for (category, direction), items in sorted(groups.items()):
            summary: 'dict[str, Any]' = {'category': category, 'direction': direction, 'samples': len(items), 'horizons': {}}
            for minutes in (15, 30, 60):
                values = [item[minutes] for item in items if minutes in item]
                if not values:
                    summary['horizons'][str(minutes)] = {'samples': 0}
                    continue
                count = len(values)
                summary['horizons'][str(minutes)] = {
                    'samples': count,
                    'hit_rate': sum(value['hit'] for value in values) / count,
                    'mfe': sum(value['mfe'] for value in values) / count,
                    'mae': sum(value['mae'] for value in values) / count,
                }
            results.append(summary)
        return results

    def forecast_health(self, days: 'int' = 7, recent: 'int' = 50, symbol: 'str | None' = None) -> 'dict[str, Any]':
        '''按预测周期统计平均绝对误差、方向命中率、90% 区间覆盖率与近期漂移（可按品种过滤）。'''
        cutoff = now_ms() - max(1, int(days)) * 86400000
        conditions = ['actual IS NOT NULL', 'created_at>=?']
        parameters: 'list[Any]' = [cutoff]
        if symbol:
            conditions.append('symbol=?')
            parameters.append(symbol)
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT horizon_minutes, anchor, predicted, low, high, actual, abs_error_pct, direction_hit, trend, vol_bucket FROM forecast_samples WHERE {' AND '.join(conditions)} ORDER BY id DESC LIMIT 20000",
                parameters,
            ).fetchall()
        grouped: 'dict[int, list[sqlite3.Row]]' = {}
        for row in rows:
            grouped.setdefault(int(row['horizon_minutes']), []).append(row)

        def _summary(items: 'list[sqlite3.Row]') -> 'dict[str, float | int]':
            if not items:
                return {'settled': 0}
            errors = [float(item['abs_error_pct'] or 0.0) for item in items]
            directional = [item for item in items if item['direction_hit'] is not None]
            hits = sum(1 for item in directional if int(item['direction_hit']) == 1)
            covered = sum(1 for item in items if float(item['low'] or 0.0) <= float(item['actual']) <= float(item['high'] or 0.0))
            bias = sum((float(item['actual']) / float(item['predicted']) - 1.0) * 100.0 for item in items if float(item['predicted']) > 0)
            return {'settled': len(items), 'mae': sum(errors) / len(errors), 'bias': bias / len(items), 'dir_rate': (hits / len(directional)) if directional else 0.0, 'coverage': covered / len(items)}

        result: 'dict[str, Any]' = {'total': len(rows), 'horizons': {}}
        stratum_min = 20
        trend_labels = {1: '多头', 0: '纠缠', -1: '空头'}
        vol_labels = {0: '低波动', 1: '中波动', 2: '高波动'}
        for horizon, items in sorted(grouped.items()):
            summary = _summary(items)
            recent_items = items[:recent]
            previous_items = items[recent:recent * 2]
            summary['recent_mae'] = _summary(recent_items).get('mae', 0.0)
            summary['previous_mae'] = _summary(previous_items).get('mae', 0.0)
            summary['recent_settled'] = len(recent_items)
            buckets: 'dict[tuple[int, int], list]' = {}
            for item in items:
                trend_value = item['trend']
                vol_value = item['vol_bucket']
                if trend_value is None or vol_value is None:
                    continue
                buckets.setdefault((int(trend_value), int(vol_value)), []).append(item)
            strata = []
            for (trend_value, vol_value), bucket_items in sorted(buckets.items()):
                bucket_summary = _summary(bucket_items)
                settled = int(bucket_summary.get('settled') or 0)
                strata.append({
                    'trend': trend_value,
                    'vol_bucket': vol_value,
                    'label': f"{trend_labels.get(trend_value, '未知')}·{vol_labels.get(vol_value, '未知')}",
                    'settled': settled,
                    'dir_rate': float(bucket_summary.get('dir_rate') or 0.0),
                    'coverage': float(bucket_summary.get('coverage') or 0.0),
                    'mae': float(bucket_summary.get('mae') or 0.0),
                    'sufficient': settled >= stratum_min,
                })
            summary['regimes'] = strata
            result['horizons'][horizon] = summary
        return result

    def forecast_symbols(self) -> 'list[str]':
        with self._connection() as connection:
            rows = connection.execute('SELECT DISTINCT symbol FROM forecast_samples ORDER BY symbol ASC').fetchall()
        return [str(row['symbol']) for row in rows]

    def probability_calibration(self, days: 'int' = 14, symbol: 'str | None' = None) -> 'list[dict[str, Any]]':
        '''按“预测上涨概率分桶”统计实际上涨比例，用于概率校准曲线。'''
        cutoff = now_ms() - max(1, int(days)) * 86400000
        conditions = ['actual IS NOT NULL', 'created_at>=?']
        parameters: 'list[Any]' = [cutoff]
        if symbol:
            conditions.append('symbol=?')
            parameters.append(symbol)
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT horizon_minutes, anchor, prob_up, actual FROM forecast_samples WHERE {' AND '.join(conditions)} LIMIT 50000",
                parameters,
            ).fetchall()
        buckets: 'dict[tuple[int, int], list[float]]' = {}
        for row in rows:
            anchor = float(row['anchor'] or 0.0)
            actual = float(row['actual'] or 0.0)
            if anchor <= 0:
                continue
            prob = max(0.0, min(1.0, float(row['prob_up'] or 0.5)))
            index = min(9, max(0, int(prob * 10)))
            item = buckets.setdefault((int(row['horizon_minutes']), index), [0, 0.0, 0.0])
            item[0] += 1
            item[1] += prob
            item[2] += 1.0 if actual > anchor else 0.0
        result = []
        for (horizon, index), (samples, prob_sum, up_sum) in sorted(buckets.items()):
            result.append({'horizon_minutes': horizon, 'bucket': index, 'samples': samples, 'predicted': prob_sum / samples, 'actual': up_sum / samples})
        return result

    def prune_forecast_samples(self, days: 'int') -> 'int':
        cutoff = now_ms() - max(1, int(days)) * 86400000
        with self._connection() as connection:
            cursor = connection.execute('DELETE FROM forecast_samples WHERE created_at < ?', (cutoff,))
        return cursor.rowcount

    def prune_aitrade_events(self, days: 'int') -> 'int':
        cutoff = now_ms() - max(1, int(days)) * 86400000
        with self._connection() as connection:
            cursor = connection.execute('DELETE FROM aitrade_events WHERE created_at < ?', (cutoff,))
        return cursor.rowcount


Store = SQLiteStore
