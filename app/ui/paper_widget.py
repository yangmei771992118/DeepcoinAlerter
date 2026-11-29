from __future__ import annotations
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QCheckBox, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QComboBox, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
from app.core.models import SUPPORTED_INSTRUMENTS
from app.paper.broker import PaperBroker
from app.ui.alerts_widget import format_time

class PaperWidget(QWidget):
    manual_order_requested = Signal(dict)
    close_requested = Signal(str)
    kill_requested = Signal()
    reset_requested = Signal()
    auto_changed = Signal(bool)
    def __init__(self, parent=None) -> 'None':
        super().__init__(parent)
        layout = QVBoxLayout(self)
        title = QLabel('本地模拟盘（与真实账户隔离）')
        title.setObjectName('sectionTitle')
        layout.addWidget(title)
        warning = QLabel('此页面只生成模拟订单，不读取 API Key，不会向 Deepcoin 发送真实订单。')
        warning.setObjectName('muted')
        layout.addWidget(warning)
        metrics = QGridLayout()
        self.metric_values = {}
        for index, name in enumerate(['总权益', '已实现余额', '保证金占用', '当日盈亏', '风控状态']):
            metrics.addWidget(QLabel(name), 0, index)
            value = QLabel('—')
            value.setObjectName('metricValue')
            metrics.addWidget(value, 1, index)
            self.metric_values[name] = value
        layout.addLayout(metrics)
        controls = QHBoxLayout()
        self.symbol = QComboBox()
        self.symbol.addItems(SUPPORTED_INSTRUMENTS)
        self.leverage = QSpinBox()
        self.leverage.setRange(1, 10)
        self.leverage.setValue(5)
        self.leverage.setSuffix(' x')
        self.buy = QPushButton('模拟买入做多')
        self.buy.setObjectName('buy')
        self.sell = QPushButton('模拟卖出做空')
        self.sell.setObjectName('sell')
        self.close = QPushButton('平掉当前品种')
        self.auto = QCheckBox('按高评分定向预警自动模拟')
        self.kill = QPushButton('一键停止新开仓')
        self.kill.setObjectName('danger')
        self.reset = QPushButton('人工复位')
        controls.addWidget(self.symbol)
        controls.addWidget(self.leverage)
        controls.addWidget(self.buy)
        controls.addWidget(self.sell)
        controls.addWidget(self.close)
        controls.addWidget(self.auto)
        controls.addStretch()
        controls.addWidget(self.kill)
        controls.addWidget(self.reset)
        layout.addLayout(controls)
        self.buy.clicked.connect((lambda: self._manual('long')))
        self.sell.clicked.connect((lambda: self._manual('short')))
        self.close.clicked.connect((lambda: self.close_requested.emit(self.symbol.currentText())))
        self.kill.clicked.connect(self.kill_requested.emit)
        self.reset.clicked.connect(self.reset_requested.emit)
        self.auto.toggled.connect(self.auto_changed.emit)
        layout.addWidget(QLabel('当前持仓'))
        self.positions = QTableWidget(0, 9)
        self.positions.setHorizontalHeaderLabels(['品种', '方向', '数量', '开仓价', '杠杆', '保证金', '止损', '止盈', '浮动盈亏'])
        self.positions.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.positions)
        layout.addWidget(QLabel('最近模拟订单'))
        self.orders = QTableWidget(0, 8)
        self.orders.setHorizontalHeaderLabels(['时间', '品种', '方向', '数量', '成交价', '只减仓', '原因', '客户端ID'])
        self.orders.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.orders)

    def _manual(self, direction: 'str') -> 'None':
        self.manual_order_requested.emit({'inst_id': self.symbol.currentText(), 'direction': direction, 'leverage': self.leverage.value()})

    def show_broker(self, broker: 'PaperBroker', marks: 'dict[str, float]') -> 'None':
        values = {'总权益': f'{broker.equity(marks):,.2f} USDT', '已实现余额': f'{broker.balance:,.2f} USDT', '保证金占用': f'{broker.used_margin():,.2f} USDT', '当日盈亏': f'{broker.state.realized_pnl:,.2f} USDT', '风控状态': broker.state.reason or '正常'}
        for name, value in values.items():
            self.metric_values[name].setText(value)
        self.positions.setRowCount(len(broker.positions))
        for row, position in enumerate(broker.positions.values()):
            mark = marks.get(position.inst_id, position.entry_price)
            cells = [position.inst_id, '多' if position.side == 'long' else '空', f'{position.size:.8f}', f'{position.entry_price:.6f}', f'{position.leverage:g}x', f'{position.margin:.2f}', f'{position.stop_loss:.6f}' if position.stop_loss else '—', f'{position.take_profit:.6f}' if position.take_profit else '—', f'{position.unrealized_pnl(mark):.2f}']
            for column, value in enumerate(cells):
                self.positions.setItem(row, column, QTableWidgetItem(value))
            continue
        orders = list(reversed(broker.orders[-100:]))
        self.orders.setRowCount(len(orders))
        for row, order in enumerate(orders):
            cells = [format_time(order.created_at), order.inst_id, '买入' if order.side == 'buy' else '卖出', f'{order.size:.8f}', f'{order.filled_price:.6f}' if order.filled_price else '—', '是' if order.reduce_only else '否', order.reason, order.client_id]
            for column, value in enumerate(cells):
                self.orders.setItem(row, column, QTableWidgetItem(value))

    def show_error(self, message: 'str') -> 'None':
        QMessageBox.warning(self, '模拟盘', message)


