from __future__ import annotations
import json
from datetime import UTC, datetime
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget)
from app.core.models import Alert

def format_time(timestamp: 'int') -> 'str':
    return datetime.fromtimestamp(timestamp / 1000, UTC).astimezone().strftime('%Y-%m-%d %H:%M:%S')

class AlertsWidget(QWidget):
    acknowledge_requested = Signal(int)
    def __init__(self, parent=None) -> 'None':
        super().__init__(parent)
        self._rows = {}
        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        title = QLabel('预警记录与触发依据')
        title.setObjectName('sectionTitle')
        header.addWidget(title)
        header.addStretch()
        acknowledge = QPushButton('标记已读')
        acknowledge.clicked.connect(self._acknowledge_selected)
        header.addWidget(acknowledge)
        layout.addLayout(header)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(['时间', '品种', '周期', '等级', '方向', '评分', '规则'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._show_selected)
        splitter.addWidget(self.table)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText('选择一条预警查看指标、阈值和K线依据')
        splitter.addWidget(self.details)
        splitter.setSizes([780, 380])
        layout.addWidget(splitter)

    def add_alerts(self, alerts: 'list[Alert]') -> 'None':
        for alert in alerts:
            if alert.id is None:
                continue
            if alert.id in self._rows:
                row = self.table.findItems(str(alert.id), Qt.MatchFlag.MatchExactly)
                if row:
                    self.table.removeRow(self.table.row(row[0]))
            self._rows[alert.id] = alert
            position = self.table.rowCount()
            self.table.insertRow(position)
            hidden = QTableWidgetItem(str(alert.id))
            self.table.setItem(position, 0, QTableWidgetItem(format_time(alert.event_time)))
            self.table.item(position, 0).setData(Qt.ItemDataRole.UserRole, alert.id)
            values = [alert.inst_id, alert.timeframe, alert.severity.label, alert.direction.label, f'{alert.score:.0f}', alert.rule]
            for column, value in enumerate(values, start=1):
                item = QTableWidgetItem(value)
                if column == 3:
                    item.setForeground(Qt.GlobalColor.red if alert.severity.value >= 3 else Qt.GlobalColor.yellow)
                self.table.setItem(position, column, item)
            if not alert.provisional:
                continue
            self.table.item(position, 6).setText(f'{alert.rule}（试探）')
            continue
        self.table.sortItems(0, Qt.SortOrder.DescendingOrder)

    def clear_alerts(self) -> 'None':
        self._rows.clear()
        self.table.setRowCount(0)
        self.details.clear()

    def _selected_alert(self) -> 'Alert | None':
        row = self.table.currentRow()
        if row < 0:
            return
        item = self.table.item(row, 0)
        if item is None:
            return
        alert_id = item.data(Qt.ItemDataRole.UserRole)
        return self._rows.get(alert_id)

    def _show_selected(self) -> 'None':
        alert = self._selected_alert()
        if alert is None:
            return
        evidence = json.dumps(alert.evidence, ensure_ascii=False, indent=2, default=str)
        self.details.setPlainText(f'{alert.title}\n\n时间：{format_time(alert.event_time)}\n品种：{alert.inst_id}\n周期：{alert.timeframe}\n风险：{alert.severity.label}\n方向：{alert.direction.label}\n评分：{alert.score:.1f}/100\n状态：{'未收盘·试探' if alert.provisional else '已收盘确认'}\n\n{alert.message}\n\n触发依据：\n{evidence}\n\n说明：波动预警不代表收益承诺；方向不明时不应据此开仓。')

    def _acknowledge_selected(self) -> 'None':
        alert = self._selected_alert()
        if alert is None or alert.id is None:
            QMessageBox.information(self, '预警', '请先选择一条预警')
            return
        self.acknowledge_requested.emit(alert.id)


