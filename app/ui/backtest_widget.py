from __future__ import annotations
import math
import pyqtgraph as pg
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QComboBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
from app.backtest.engine import BacktestResult
from app.core.models import SUPPORTED_INSTRUMENTS
from app.ui.alerts_widget import format_time
from app.ui.chart import TimeAxis

class BacktestWidget(QWidget):
    run_requested = Signal(dict)
    def __init__(self, parent=None) -> 'None':
        super().__init__(parent)
        layout = QVBoxLayout(self)
        title = QLabel('历史回测（保守成交假设）')
        title.setObjectName('sectionTitle')
        layout.addWidget(title)
        controls = QGroupBox('参数')
        form = QFormLayout(controls)
        self.symbol = QComboBox()
        self.symbol.addItems(SUPPORTED_INSTRUMENTS)
        self.equity = QDoubleSpinBox()
        self.equity.setRange(100, 100000000)
        self.equity.setValue(10000)
        self.equity.setDecimals(2)
        self.leverage = QSpinBox()
        self.leverage.setRange(1, 10)
        self.leverage.setValue(5)
        self.fee = QDoubleSpinBox()
        self.fee.setRange(0, 0.02)
        self.fee.setValue(0.0006)
        self.fee.setDecimals(5)
        self.fee.setSingleStep(0.0001)
        self.slippage = QDoubleSpinBox()
        self.slippage.setRange(0, 100)
        self.slippage.setValue(2)
        self.slippage.setSuffix(' bps')
        self.funding = QDoubleSpinBox()
        self.funding.setRange(-0.1, 0.1)
        self.funding.setDecimals(5)
        self.funding.setValue(0)
        self.holding = QSpinBox()
        self.holding.setRange(1, 96)
        self.holding.setValue(16)
        self.holding.setSuffix(' 根15m K线')
        self.run_button = QPushButton('运行回测')
        self.run_button.setObjectName('primary')
        self.run_button.clicked.connect(self._run)
        form.addRow('品种', self.symbol)
        form.addRow('初始权益', self.equity)
        form.addRow('杠杆', self.leverage)
        form.addRow('单边手续费率', self.fee)
        form.addRow('单边滑点', self.slippage)
        form.addRow('每8小时资金费率假设', self.funding)
        form.addRow('最长持仓', self.holding)
        form.addRow(self.run_button)
        layout.addWidget(controls)
        self.summary = QGridLayout()
        self.summary_values = {}
        for index, name in enumerate(['初始权益', '最终权益', '净收益', '交易次数', '胜率', '盈亏比', '最大回撤', '最大连续亏损']):
            name_label = QLabel(name)
            name_label.setObjectName('metricName')
            value_label = QLabel('—')
            value_label.setObjectName('metricValue')
            column = index % 4
            row = index // 4 * 2
            self.summary.addWidget(name_label, row, column)
            self.summary.addWidget(value_label, row + 1, column)
            self.summary_values[name] = value_label
        layout.addLayout(self.summary)
        self.equity_plot = pg.PlotWidget(axisItems={'bottom': TimeAxis(orientation='bottom')})
        self.equity_plot.setBackground('#111c31')
        self.equity_plot.showGrid(x=True, y=True, alpha=0.15)
        self.equity_plot.setLabel('left', '权益')
        self.equity_plot.setMinimumHeight(180)
        layout.addWidget(self.equity_plot)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(['方向', '规则', '入场时间', '入场价', '退出时间', '退出价', '净盈亏', '退出原因'])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table)
        self.assumptions = QLabel('')
        self.assumptions.setWordWrap(True)
        self.assumptions.setObjectName('muted')
        layout.addWidget(self.assumptions)

    def _run(self) -> 'None':
        self.run_requested.emit({'inst_id': self.symbol.currentText(), 'initial_equity': self.equity.value(), 'leverage': self.leverage.value(), 'fee_rate': self.fee.value(), 'slippage_bps': self.slippage.value(), 'funding_rate_per_8h': self.funding.value(), 'max_holding_bars': self.holding.value()})

    def set_running(self, running: 'bool') -> 'None':
        self.run_button.setDisabled(running)
        if running:
            self.run_button.setText('回测运行中…')
            return
        self.run_button.setText('运行回测')

    def show_result(self, result: 'BacktestResult') -> 'None':
        for name, value in result.summary().items():
            if name not in self.summary_values:
                continue
            if name in {'胜率', '最大回撤'}:
                text = f'{value:.2%}'
            elif name == '盈亏比':
                text = '—' if value is None else '∞' if math.isinf(value) else f'{value:.2f}'
            elif isinstance(value, float):
                text = f'{value:,.2f}'
            else:
                text = str(value)
            self.summary_values[name].setText(text)
        self.equity_plot.clear()
        if result.equity_curve:
            self.equity_plot.plot([timestamp / 1000 for timestamp, _ in result.equity_curve], [equity for _, equity in result.equity_curve], pen=pg.mkPen('#38bdf8', width=2))
        self.table.setRowCount(len(result.trades))
        for row, trade in enumerate(result.trades):
            values = ['多' if trade.side == 'long' else '空', trade.rule, format_time(trade.entry_time), f'{trade.entry_price:.6f}', format_time(trade.exit_time), f'{trade.exit_price:.6f}', f'{trade.net_pnl:.2f}', trade.exit_reason]
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        self.assumptions.setText('回测假设：' + '；'.join(result.assumptions) + '。历史结果不代表未来表现。')


# WARNING: Decompyle incomplete
