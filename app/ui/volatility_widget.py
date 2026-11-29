'''大波动概率面板：按品种展示 15/30/60 分钟出现指定幅度波动的历史概率。'''
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

_HEADERS = ['品种', '周期', '≥0.5%', '≥1%', '≥2%', 'P50', 'P80', 'P90', '样本', '来源']
_HORIZONS = (15, 30, 60)


def _symbol_name(symbol: 'str') -> 'str':
    return str(symbol).split(':')[-1] if ':' in str(symbol) else str(symbol)


def _source_label(source: 'str') -> 'str':
    if source == 'group':
        return '同形态'
    if source == 'pooled':
        return '全样本'
    return '—'


def _prob_color(probability: 'float') -> 'str':
    if probability >= 0.3:
        return '#f59e0b'
    if probability >= 0.15:
        return '#7dd3fc'
    return '#94a3b8'


class VolatilityWidget(QWidget):
    '''把各品种的波动幅度概率与典型幅度整理成可横向对比的表格。'''

    def __init__(self, parent=None) -> 'None':
        super().__init__(parent)
        layout = QVBoxLayout(self)
        title = QLabel('大波动概率')
        title.setObjectName('sectionTitle')
        layout.addWidget(title)
        note = QLabel(
            '统计逻辑：用 5 分钟已收盘 K 线，按“均线方向 × 波动高低”找历史同形态样本，'
            '计算未来 15/30/60 分钟内绝对涨跌幅达到 0.5%/1%/2% 的比例。'
            'P50/P80/P90 是同形态下典型波动幅度。概率和幅度都不是方向预测，也不是保证；'
            '样本不足时显示“—”。'
        )
        note.setObjectName('muted')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(self.table)
        self.status_label = QLabel('等待行情数据…')
        self.status_label.setObjectName('muted')
        layout.addWidget(self.status_label)

    def clear(self) -> 'None':
        self.table.setRowCount(0)
        self.status_label.setText('等待行情数据…')

    def update_snapshot(self, results: 'dict') -> 'None':
        rows: 'list[list[str]]' = []
        colors: 'list[tuple[int, str]]' = []
        conditions: 'set[str]' = set()
        for symbol in sorted(results or {}):
            payload = results.get(symbol) or {}
            outlook = payload.get('volatility_outlook') or {}
            meta = outlook.get('_meta') or {}
            condition = str(meta.get('condition') or '')
            if condition:
                conditions.add(condition)
            for horizon in _HORIZONS:
                item = outlook.get(horizon) or {}
                if not isinstance(item, dict) or item.get('status') != 'ok':
                    rows.append([_symbol_name(symbol), f'{horizon}分钟', '—', '—', '—', '—', '—', '—', '0', '—'])
                    continue
                levels = {round(float(level.get('threshold') or 0.0) * 100.0, 1): float(level.get('prob') or 0.0) for level in item.get('levels') or []}
                row_index = len(rows)
                rows.append([
                    _symbol_name(symbol),
                    f'{horizon}分钟',
                    f'{levels.get(0.5, 0.0):.0%}',
                    f'{levels.get(1.0, 0.0):.0%}',
                    f'{levels.get(2.0, 0.0):.0%}',
                    f"{float(item.get('p50') or 0.0) * 100.0:.2f}%",
                    f"{float(item.get('p80') or 0.0) * 100.0:.2f}%",
                    f"{float(item.get('p90') or 0.0) * 100.0:.2f}%",
                    str(int(item.get('samples') or 0)),
                    _source_label(str(item.get('source') or '')),
                ])
                for column, key in ((2, 0.5), (3, 1.0), (4, 2.0)):
                    colors.append((row_index * len(_HEADERS) + column, _prob_color(levels.get(key, 0.0))))
        self.table.setRowCount(len(rows))
        for row_index, values in enumerate(rows):
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                self.table.setItem(row_index, column, item)
        for position, color in colors:
            row_index, column = divmod(position, len(_HEADERS))
            cell = self.table.item(row_index, column)
            if cell is not None:
                cell.setForeground(QColor(color))
        if conditions:
            self.status_label.setText('当前形态：' + '；'.join(sorted(conditions)))
        elif rows:
            self.status_label.setText('概率来自历史同形态统计；样本越少，波动越大。')
        else:
            self.status_label.setText('暂无可用的 5 分钟 K 线，等待行情积累…')
