'''市场情报页：Gate 永续杠杆/爆仓、宏观事件日历与加密新闻。'''
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from app.core.formatting import format_price
from app.integration.market_context import calendar_title_label, country_label, impact_label, source_label

_GATE_HEADERS = ['品种', '标记价', '资金费率', '未平仓(美元)', '15分钟未平仓变化', '15分钟 多爆/空爆', '60分钟 多爆/空爆', '多空比']
_CALENDAR_HEADERS = ['时间', '国家', '事件', '重要性', '预期', '前值']
_NEWS_HEADERS = ['时间', '标题', '来源']


def _compact_usd(value: 'float') -> 'str':
    if value >= 1e8:
        return f'{value / 1e8:.2f}亿'
    if value >= 1e4:
        return f'{value / 1e4:.1f}万'
    return f'{value:.0f}'


def _symbol_name(symbol: 'str') -> 'str':
    return str(symbol).split(':')[-1] if ':' in str(symbol) else str(symbol)


class MarketIntelWidget(QWidget):
    '''展示外部背景数据；数据缺失或网络失败时只影响本页。'''

    def __init__(self, parent=None) -> 'None':
        super().__init__(parent)
        layout = QVBoxLayout(self)
        title = QLabel('市场情报')
        title.setObjectName('sectionTitle')
        layout.addWidget(title)
        note = QLabel(
            '数据来源：Gate 永续公开接口（资金费率、未平仓、爆仓）、ForexFactory 宏观日历；新闻默认聚合金色财经、Odaily星球日报与律动 BlockBeats，英文源仅作兜底。'
            '日历使用内置离线中英词库，未命中时显示中文类别和英文原名；这些数据只作背景参考，不代表爱交易行情，也不保证方向。'
        )
        note.setObjectName('muted')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.updated_label = QLabel('等待市场情报…')
        self.updated_label.setObjectName('muted')
        layout.addWidget(self.updated_label)
        self.tabs = QTabWidget()
        self.gate_table = self._make_table(_GATE_HEADERS, stretch=False)
        self.tabs.addTab(self.gate_table, '杠杆与爆仓')
        self.calendar_table = self._make_table(_CALENDAR_HEADERS, stretch=True)
        self.tabs.addTab(self.calendar_table, '事件日历')
        self.news_table = self._make_table(_NEWS_HEADERS, stretch=True)
        self.news_table.cellDoubleClicked.connect(self._open_news)
        self.tabs.addTab(self.news_table, '新闻')
        layout.addWidget(self.tabs)
        self.error_label = QLabel('')
        self.error_label.setObjectName('muted')
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)

    @staticmethod
    def _make_table(headers: 'list[str]', stretch: 'bool') -> 'QTableWidget':
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        mode = QHeaderView.ResizeMode.Stretch if stretch else QHeaderView.ResizeMode.ResizeToContents
        table.horizontalHeader().setSectionResizeMode(mode)
        if stretch:
            table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        return table

    def clear(self) -> 'None':
        self.gate_table.setRowCount(0)
        self.calendar_table.setRowCount(0)
        self.news_table.setRowCount(0)
        self.updated_label.setText('等待市场情报…')
        self.error_label.setText('')

    def update_context(self, payload: 'dict') -> 'None':
        payload = payload or {}
        updated_at = int(payload.get('updated_at') or 0)
        if updated_at > 0:
            moment = datetime.fromtimestamp(updated_at / 1000.0)
            self.updated_label.setText(f"更新于 {moment.strftime('%H:%M:%S')} · 资金费率/爆仓为 Gate 永续参考")
        self._fill_gate(payload.get('gate') or [])
        self._fill_calendar(payload.get('calendar') or [])
        self._fill_news(payload.get('news') or [])
        errors = payload.get('errors') or []
        if errors:
            message = '；'.join(str(item) for item in errors[:3])
            if len(errors) > 3:
                message += f'；另 {len(errors) - 3} 项失败'
            self.error_label.setText('部分数据获取失败：' + message)
        else:
            self.error_label.setText('')

    def _fill_gate(self, rows: 'list[dict]') -> 'None':
        self.gate_table.setRowCount(len(rows))
        for row_index, item in enumerate(rows):
            funding = float(item.get('funding_rate') or 0.0) * 100.0
            interval = float(item.get('funding_interval_hours') or 8.0)
            oi_change = float(item.get('oi_change_15m_pct') or 0.0) * 100.0
            values = [
                _symbol_name(item.get('symbol') or ''),
                format_price(float(item.get('mark_price') or 0.0)),
                f'{funding:+.4f}% / {interval:.0f}小时',
                _compact_usd(float(item.get('open_interest_usd') or 0.0)),
                f'{oi_change:+.1f}%',
                f"多 {_compact_usd(float(item.get('long_liq_15m_usd') or 0.0))} / 空 {_compact_usd(float(item.get('short_liq_15m_usd') or 0.0))}",
                f"多 {_compact_usd(float(item.get('long_liq_60m_usd') or 0.0))} / 空 {_compact_usd(float(item.get('short_liq_60m_usd') or 0.0))}",
                f"{float(item.get('long_short_ratio') or 0.0):.2f}",
            ]
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if column == 2 and funding != 0:
                    cell.setForeground(QColor('#ef4444' if funding > 0 else '#22c55e'))
                elif column == 4 and oi_change != 0:
                    cell.setForeground(QColor('#f59e0b' if oi_change > 0 else '#22c55e'))
                self.gate_table.setItem(row_index, column, cell)

    def _fill_calendar(self, rows: 'list[dict]') -> 'None':
        self.calendar_table.setRowCount(len(rows))
        for row_index, item in enumerate(rows):
            impact = impact_label(item.get('impact'))
            values = [
                str(item.get('time') or ''),
                country_label(item.get('country')),
                calendar_title_label(item.get('title')),
                impact,
                str(item.get('forecast') or ''),
                str(item.get('previous') or ''),
            ]
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if column == 3:
                    cell.setForeground(QColor('#ef4444' if impact == '高' else '#f59e0b'))
                self.calendar_table.setItem(row_index, column, cell)

    def _fill_news(self, rows: 'list[dict]') -> 'None':
        self.news_table.setRowCount(len(rows))
        for row_index, item in enumerate(rows):
            title = str(item.get('title') or '')
            link = str(item.get('link') or '')
            values = [str(item.get('time') or ''), title, source_label(item.get('source'))]
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if column == 1 and link:
                    cell.setToolTip(link + '\n双击打开')
                    cell.setData(Qt.ItemDataRole.UserRole, link)
                self.news_table.setItem(row_index, column, cell)

    def _open_news(self, row: 'int', _column: 'int') -> 'None':
        cell = self.news_table.item(row, 1)
        if cell is None:
            return
        link = str(cell.data(Qt.ItemDataRole.UserRole) or '')
        if link:
            QDesktopServices.openUrl(QUrl(link))
