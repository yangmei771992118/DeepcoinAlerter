'''历史回测页：用爱交易历史 K 线滚动回放突破回踩预判。'''
from __future__ import annotations
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit, QProgressBar, QPushButton, QSpinBox, QTextEdit, QVBoxLayout, QWidget)

from app.integration.aitrade_backtest import AitradeBacktestWorker
from app.integration.aitrade_client import AITRADE_TIMEFRAMES


class AitradeBacktestWidget(QWidget):
    def __init__(self, default_symbol: 'str' = 'BINANCE:ETHUSDT', default_timeframe: 'str' = '15m', parent=None) -> 'None':
        super().__init__(parent)
        self._worker = None
        root = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.symbol_edit = QLineEdit(default_symbol)
        self.symbol_edit.setMinimumWidth(260)
        self.symbol_edit.setPlaceholderText('如 BINANCE:ETHUSDT')
        self.timeframe_combo = QComboBox()
        self.timeframe_combo.addItems(tuple(AITRADE_TIMEFRAMES))
        self.timeframe_combo.setCurrentText(default_timeframe)
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(100, 400)
        self.limit_spin.setValue(400)
        self.limit_spin.setSuffix(' 根')
        self.run_button = QPushButton('开始回测')
        self.run_button.setObjectName('primary')
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setMaximumWidth(260)
        bar.addWidget(QLabel('品种'))
        bar.addWidget(self.symbol_edit)
        bar.addWidget(QLabel('周期'))
        bar.addWidget(self.timeframe_combo)
        bar.addWidget(QLabel('样本'))
        bar.addWidget(self.limit_spin)
        bar.addWidget(self.run_button)
        bar.addWidget(self.progress)
        bar.addStretch()
        root.addLayout(bar)
        self.status_label = QLabel('回测只使用历史已收盘 K 线，逐根滚动，不使用未来数据。')
        self.status_label.setObjectName('muted')
        root.addWidget(self.status_label)
        self.result_view = QTextEdit()
        self.result_view.setReadOnly(True)
        self.result_view.setPlaceholderText('选择品种和周期后点“开始回测”。')
        root.addWidget(self.result_view)
        self.run_button.clicked.connect(self._run)

    def _run(self) -> 'None':
        if self._worker is not None and self._worker.isRunning():
            return
        symbol = self.symbol_edit.text().strip().upper()
        if not symbol:
            self.status_label.setText('请先填写品种')
            return
        self.run_button.setDisabled(True)
        self.symbol_edit.setDisabled(True)
        self.timeframe_combo.setDisabled(True)
        self.limit_spin.setDisabled(True)
        self.progress.setValue(0)
        self.result_view.clear()
        self.status_label.setText('回测中：正在拉取历史 K 线并逐根回放…')
        worker = AitradeBacktestWorker(symbol, self.timeframe_combo.currentText(), self.limit_spin.value())
        worker.progress.connect(self._on_progress)
        worker.finished_with.connect(self._on_finished)
        worker.error_occurred.connect(self._on_error)
        worker.finished.connect(self._on_done)
        self._worker = worker
        worker.start()

    def _on_progress(self, percent: 'int', message: 'str') -> 'None':
        self.progress.setValue(max(0, min(100, percent)))
        self.status_label.setText(message)

    def _on_finished(self, result) -> 'None':
        hit_rate = result.hits / result.settled * 100 if result.settled else 0.0
        effective_rate = result.effective_hits / result.settled * 100 if result.settled else 0.0
        long_rate = result.long['hits'] / result.long['settled'] * 100 if result.long['settled'] else 0.0
        short_rate = result.short['hits'] / result.short['settled'] * 100 if result.short['settled'] else 0.0
        self.result_view.setPlainText(
            f"品种：{result.symbol}\n"
            f"周期：{result.timeframe}\n"
            f"样本：{result.bars} 根已收盘 K 线\n"
            f"信号：{result.signals} 个（多头 {result.long['signals']} / 空头 {result.short['signals']}）\n"
            f"已结算：{result.settled} 个；待结算：{result.pending} 个\n"
            f"有效命中：{result.effective_hits}/{result.settled}（{effective_rate:.1f}%，阈值按信号 ATR，与置信度校准同口径·主参考）\n"
            f"方向命中：{result.hits}/{result.settled}（{hit_rate:.1f}%，收盘价口径含微涨·辅参考）\n"
            f"多头命中：{result.long['hits']}/{result.long['settled']}（{long_rate:.1f}%）\n"
            f"空头命中：{result.short['hits']}/{result.short['settled']}（{short_rate:.1f}%）\n"
            f"未中：{result.misses} 个\n\n"
            f"说明：回测按“突破后回踩确认”规则逐根滚动，只有当时已收盘的 K 线可见；"
            f"命中判定含止损/止盈路径（持有期先触止损记未中、先触止盈记命中，同一根内止损优先）；"
            f"结果用于检验规则参数，不代表未来收益。\n"
        )
        self.status_label.setText('回测完成')

    def _on_error(self, message: 'str') -> 'None':
        self.result_view.setPlainText(f'回测失败：{message}')
        self.status_label.setText('回测失败')

    def _on_done(self) -> 'None':
        self.run_button.setDisabled(False)
        self.symbol_edit.setDisabled(False)
        self.timeframe_combo.setDisabled(False)
        self.limit_spin.setDisabled(False)

    def shutdown(self) -> 'None':
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.requestInterruption()
            if not worker.wait(3000):
                worker.terminate()
                worker.wait()
        self._worker = None
