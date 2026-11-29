from __future__ import annotations
import time
from datetime import UTC, datetime
import pandas as pd
from PySide6.QtCore import QThread, Signal
from app.alerts.engine import AlertEngine
from app.analysis.mtf import candles_to_frame
from app.backtest.engine import BacktestEngine
from app.config import AppConfig
from app.core.models import TIMEFRAME_MS

class MarketDataWorker(QThread):
    snapshot_ready = Signal(str, object)
    tickers_ready = Signal(object)
    alerts_ready = Signal(list)
    health_changed = Signal(bool, str)
    error_occurred = Signal(str)
    def __init__(self, config: 'AppConfig', store, parent=None) -> 'None':
        super().__init__(parent)
        self.config = config
        self.store = store
        self._running = True
        self._healthy = None

    def stop(self) -> 'None':
        self._running = False
        self.requestInterruption()

    def _emit_health(self, healthy: 'bool', message: 'str') -> 'None':
        if healthy != self._healthy or not healthy:
            self.health_changed.emit(healthy, message)
            self._healthy = healthy

    def run(self) -> 'None':
        from app.data.rest_client import DeepcoinRestClient
        client = DeepcoinRestClient(base_url=self.config.rest_base_url, timeout=self.config.request_timeout_seconds)
        try:
            self._run(client)
        finally:
            close = getattr(client, 'close', None)
            if callable(close):
                close()

    def _run(self, client) -> 'None':
        engine = AlertEngine(cooldown_minutes=self.config.alert_cooldown_minutes)
        while self._running and not self.isInterruptionRequested():
            cycle_started = time.monotonic()
            any_success = False
            errors = []
            tickers = []
            for inst_id in self.config.instruments:
                if not self._running:
                    break
                try:
                    frames = {}
                    for timeframe in self.config.timeframes:
                        candles = client.get_candles(inst_id, timeframe, self.config.history_limit)
                        self.store.upsert_candles(candles)
                        frames[timeframe] = candles_to_frame(candles)
                    alerts = engine.evaluate(inst_id, frames)
                    for alert in alerts:
                        saved_id = self.store.save_alert(alert)
                        if alert.id is None:
                            alert.id = saved_id
                    self.snapshot_ready.emit(inst_id, frames)
                    if alerts:
                        self.alerts_ready.emit(alerts)
                    any_success = True
                except Exception as exc:
                    errors.append(f'{inst_id}: {exc}')
                    self.error_occurred.emit(errors[-1])
                try:
                    underlying = inst_id.removesuffix('-SWAP')
                    tickers.extend(client.get_tickers(underlying))
                except Exception as exc:
                    errors.append(f'{inst_id} ticker: {exc}')
                continue
            if tickers:
                self.tickers_ready.emit(tickers)
            if any_success:
                suffix = '；部分品种失败' if errors else ''
                self._emit_health(True, f'官方公共 REST 已连接{suffix}')
            else:
                self._emit_health(False, '；'.join(errors) or '行情不可用')
            elapsed = time.monotonic() - cycle_started
            remaining = max(0.2, self.config.rest_poll_seconds - elapsed)
            deadline = time.monotonic() + remaining
            while self._running and time.monotonic() < deadline:
                self.msleep(200)


class BacktestWorker(QThread):
    result_ready = Signal(object)
    failed = Signal(str)
    def __init__(self, store, config: 'AppConfig', parameters: 'dict', parent=None) -> 'None':
        super().__init__(parent)
        self.store = store
        self.config = config
        self.parameters = parameters

    def run(self) -> 'None':
        try:
            inst_id = self.parameters['inst_id']
            frames = {}
            for timeframe in self.config.timeframes:
                candles = self.store.load_candles(inst_id, timeframe, self.config.max_candles_per_series)
                frames[timeframe] = candles_to_frame(candles)
            if len(frames.get('15m', [])) < 80:
                raise RuntimeError('本地15m历史K线不足80根，请先连接行情或等待数据积累')
            engine = BacktestEngine(initial_equity=self.parameters['initial_equity'], fee_rate=self.parameters['fee_rate'], slippage_bps=self.parameters['slippage_bps'], funding_rate_per_8h=self.parameters['funding_rate_per_8h'], leverage=self.parameters['leverage'], max_holding_bars=self.parameters['max_holding_bars'])
            self.result_ready.emit(engine.run(inst_id, frames))
            return
        except Exception as exc:
            self.failed.emit(str(exc))


