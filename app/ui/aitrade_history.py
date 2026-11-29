'''爱交易预判/波动记录：筛选、命中率统计与 CSV 导出。'''
from __future__ import annotations
import csv
import math
from datetime import datetime
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from app.core.formatting import format_price
from app.data.store import SQLiteStore
from app.integration.predictor import confidence_text

_KIND_LABELS = {'predict': '预判', 'volatility': '波动', 'channel': '通道'}
_DIRECTION_LABELS = {'long': '多', 'short': '空', 'up': '涨', 'down': '跌'}
_OUTCOME_LABELS = {'hit': '命中', 'miss': '未中', 'void': '作废', None: '待结算'}
_OUTCOME_COLORS = {'hit': '#22c55e', 'miss': '#ef4444', 'void': '#94a3b8'}
_HEADERS = ['时间', '品种', '周期', '类型', '方向', '置信度', '价格', '幅度/窗口', '状态', '结算价', '说明']
_CSV_HEADERS = ['时间(本地, UTC±)', '品种', '周期', '类型', '方向', '置信度(%)', '价格', '涨跌幅(%)', '窗口(分钟)', '状态', '结算价', '有效性', '说明']
_CAL_HEADERS = ['周期', '方向', '行情结构', '规则档位', '已结算', '有效命中', '弱命中', '未中', '作废', '待结算', '有效命中率', '95% 区间', '状态']
_REGIME_LABELS = {'trend': '趋势', 'range': '震荡', 'wait': '等待确认'}
_STRENGTH_LABELS = {'strong': '强', 'mid': '中', 'weak': '弱'}


class AitradeHistoryWidget(QWidget):

    def __init__(self, store: 'SQLiteStore', parent=None) -> 'None':
        super().__init__(parent)
        self.store = store
        self._rows: 'list[dict]' = []
        self._build_ui()

    def _build_ui(self) -> 'None':
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        record = QWidget()
        record_layout = QVBoxLayout(record)
        bar = QHBoxLayout()
        self.symbol_combo = QComboBox()
        self.symbol_combo.setMinimumWidth(190)
        self.kind_combo = QComboBox()
        self.kind_combo.addItems(['全部类型', '仅预判', '仅波动', '仅通道'])
        self.status_combo = QComboBox()
        self.status_combo.addItems(['全部状态', '只看已结算', '只看未结算'])
        self.notify_combo = QComboBox()
        self.notify_combo.addItems(['全部信号', '仅看提醒', '仅看低置信观察'])
        refresh = QPushButton('刷新')
        export = QPushButton('导出 CSV')
        export.setObjectName('primary')
        self.stats_label = QLabel('暂无记录')
        self.stats_label.setObjectName('sectionTitle')
        bar.addWidget(QLabel('品种'))
        bar.addWidget(self.symbol_combo)
        bar.addWidget(self.kind_combo)
        bar.addWidget(self.status_combo)
        bar.addWidget(self.notify_combo)
        bar.addWidget(refresh)
        bar.addWidget(export)
        bar.addStretch()
        record_layout.addLayout(bar)
        record_layout.addWidget(self.stats_label)
        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        record_layout.addWidget(self.table)
        self.tabs.addTab(record, '记录明细')
        calibration = QWidget()
        calibration_layout = QVBoxLayout(calibration)
        note = QLabel('置信度校准：同周期、同方向、同行情结构、同规则档位（规则分档）的预判，已结算满 30 条后，用历史“有效命中率”（到期幅度 ≥ max(0.1%, 0.25×信号 ATR)）替换规则分（贝叶斯平滑，避免小样本出现 100%）。未满 30 条时显示“校准中”。升级前的旧记录按迁移时间点整批排除，不参与有效命中率和校准。“95% 区间”用于提示当前样本量下命中率的波动范围。')
        note.setObjectName('muted')
        note.setWordWrap(True)
        calibration_layout.addWidget(note)
        self.calibration_table = QTableWidget(0, len(_CAL_HEADERS))
        self.calibration_table.setHorizontalHeaderLabels(_CAL_HEADERS)
        self.calibration_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.calibration_table.verticalHeader().setVisible(False)
        self.calibration_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        calibration_layout.addWidget(self.calibration_table)
        self.tabs.addTab(calibration, '置信度校准')
        layout.addWidget(self.tabs)
        refresh.clicked.connect(self.refresh)
        export.clicked.connect(self._export_csv)
        self.symbol_combo.currentIndexChanged.connect((lambda _index: self.refresh()))
        self.kind_combo.currentIndexChanged.connect((lambda _index: self.refresh()))
        self.status_combo.currentIndexChanged.connect((lambda _index: self.refresh()))
        self.notify_combo.currentIndexChanged.connect((lambda _index: self.refresh()))

    def showEvent(self, event) -> 'None':
        super().showEvent(event)
        self.refresh()

    def _refresh_symbols(self) -> 'None':
        current = self.symbol_combo.currentText()
        symbols = self.store.aitrade_symbols()
        options = ['全部品种'] + symbols
        if [self.symbol_combo.itemText(index) for index in range(self.symbol_combo.count())] == options:
            return
        self.symbol_combo.blockSignals(True)
        self.symbol_combo.clear()
        self.symbol_combo.addItems(options)
        if current in options:
            self.symbol_combo.setCurrentText(current)
        self.symbol_combo.blockSignals(False)

    def refresh(self) -> 'None':
        self._refresh_symbols()
        symbol = self.symbol_combo.currentText()
        symbol_filter = None if symbol in ('', '全部品种') else symbol
        kind_filter = {'仅预判': 'predict', '仅波动': 'volatility', '仅通道': 'channel'}.get(self.kind_combo.currentText())
        outcome_filter = {'只看已结算': 'settled', '只看未结算': 'pending'}.get(self.status_combo.currentText())
        notify_filter = {'仅看提醒': True, '仅看低置信观察': False}.get(self.notify_combo.currentText())
        try:
            self._rows = self.store.load_aitrade_events(symbol=symbol_filter, kind=kind_filter, outcome=outcome_filter, limit=1000, notified=notify_filter)
            stats = self.store.aitrade_stats(symbol=symbol_filter, kind=kind_filter, notified=notify_filter, outcome=outcome_filter)
        except Exception as exc:
            self._rows = []
            self.stats_label.setText(f'读取记录失败：{exc}')
            self.table.setRowCount(0)
            self._refresh_calibration()
            return
        rate = f"{stats['hit_rate']:.1%}" if stats['settled'] else '—'
        effective_rate = f"{stats.get('effective_hit_rate', 0):.1%}" if stats.get('effective_known') else '—'
        self.stats_label.setText(f"预判 {stats['total']} 条 · 已结算 {stats['settled']} · 方向命中 {stats['hit']}（{rate}）· 有效命中 {stats.get('effective_hits', 0)}（{effective_rate}，按信号 ATR 自适应，可判定 {stats.get('effective_known', 0)} 条）· 作废 {stats.get('void', 0)} · 波动预警 {stats['volatility']} 次")
        self.table.setRowCount(len(self._rows))
        for row, event in enumerate(self._rows):
            kind = str(event.get('kind'))
            outcome = event.get('outcome')
            status_text = self._status_text(event)
            values = [
                self._format_time(event.get('created_at') or 0),
                str(event.get('symbol') or ''),
                str(event.get('timeframe') or ''),
                _KIND_LABELS.get(kind, kind),
                _DIRECTION_LABELS.get(str(event.get('direction')), str(event.get('direction') or '')),
                confidence_text(float(event.get('confidence') or 0)) if kind == 'predict' else '—',
                self._format_price(event.get('price')),
                self._format_change(event),
                status_text,
                self._format_price(event.get('outcome_price')) if kind == 'predict' else '—',
                str(event.get('message') or ''),
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                if column == 8 and outcome in _OUTCOME_COLORS:
                    if outcome == 'hit':
                        effective = int(event.get('effective') if event.get('effective') is not None else 0)
                        item.setForeground(QColor('#22c55e' if effective == 1 else '#eab308' if effective == 0 else '#94a3b8'))
                    else:
                        item.setForeground(QColor(_OUTCOME_COLORS[outcome]))
                self.table.setItem(row, column, item)
        self._refresh_calibration()

    def _refresh_calibration(self) -> 'None':
        try:
            rows = self.store.aitrade_calibration()
        except Exception:
            self.calibration_table.setRowCount(0)
            return
        self.calibration_table.setRowCount(len(rows))
        for row, item in enumerate(rows):
            settled = int(item.get('settled') or 0)
            hits = int(item.get('hits') or 0)
            weak = int(item.get('weak') or 0)
            misses = int(item.get('misses') or 0)
            voids = int(item.get('voids') or 0)
            pending = int(item.get('pending') or 0)
            rate = f'{hits / settled:.1%}' if settled else '—'
            low, high = self._wilson(hits, settled)
            interval = f'{low:.1%}–{high:.1%}' if low is not None else '—'
            status = '已校准' if settled >= 30 else f'校准中 {settled}/30'
            values = [str(item.get('timeframe') or ''), _DIRECTION_LABELS.get(str(item.get('direction')), str(item.get('direction') or '')), _REGIME_LABELS.get(str(item.get('regime')), str(item.get('regime') or '')), _STRENGTH_LABELS.get(str(item.get('strength')), str(item.get('strength') or '')), str(settled), str(hits), str(weak), str(misses), str(voids), str(pending), rate, interval, status]
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if column == 10 and settled:
                    cell.setForeground(QColor('#22c55e' if hits / settled >= 0.5 else '#ef4444'))
                self.calibration_table.setItem(row, column, cell)

    @staticmethod
    def _wilson(hits: 'int', total: 'int', z: 'float' = 1.96) -> 'tuple[float | None, float | None]':
        if total <= 0:
            return (None, None)
        proportion = hits / total
        denominator = 1 + z * z / total
        center = (proportion + z * z / (2 * total)) / denominator
        margin = z * ((proportion * (1 - proportion) / total + z * z / (4 * total * total)) ** 0.5) / denominator
        return (max(0.0, center - margin), min(1.0, center + margin))

    @staticmethod
    def _status_text(event: 'dict') -> 'str':
        if event.get('kind') != 'predict':
            return '—'
        outcome = event.get('outcome')
        if outcome == 'hit':
            effective = int(event.get('effective') if event.get('effective') is not None else 0)
            return '命中' if effective == 1 else '命中(弱)' if effective == 0 else '命中(旧记录)'
        return _OUTCOME_LABELS.get(outcome, '—')

    @staticmethod
    def _effective_label(event: 'dict') -> 'str':
        if event.get('kind') != 'predict' or event.get('outcome') != 'hit':
            return ''
        effective = int(event.get('effective') if event.get('effective') is not None else 0)
        return '有效' if effective == 1 else '弱' if effective == 0 else '旧记录未标记'

    @staticmethod
    def _format_csv_time(timestamp: 'int | float') -> 'str':
        if not timestamp:
            return ''
        try:
            return datetime.fromtimestamp(float(timestamp) / 1000.0).astimezone().strftime('%Y-%m-%d %H:%M:%S %z')
        except (OSError, OverflowError, ValueError):
            return ''

    @staticmethod
    def _csv_number(value, digits: 'int | None' = None):
        if value is None:
            return ''
        try:
            number = float(value)
        except (TypeError, ValueError):
            return ''
        if not math.isfinite(number):
            return ''
        return round(number, digits) if digits is not None else number

    @staticmethod
    def _csv_percent(value):
        if value is None:
            return ''
        try:
            number = float(value)
        except (TypeError, ValueError):
            return ''
        if not math.isfinite(number):
            return ''
        return round(number * 100.0, 4)

    @staticmethod
    def _format_time(timestamp: 'int | float') -> 'str':
        if not timestamp:
            return '—'
        return datetime.fromtimestamp(float(timestamp) / 1000.0).strftime('%m-%d %H:%M:%S')

    @staticmethod
    def _format_price(value) -> 'str':
        return format_price(value)

    @staticmethod
    def _format_change(event: 'dict') -> 'str':
        if event.get('change_pct') is None:
            return '—'
        window = event.get('window_minutes')
        suffix = f" / {float(window):.0f}分" if window else ''
        return f"{float(event['change_pct']):+.2%}{suffix}"

    def _export_csv(self) -> 'None':
        if not self._rows:
            QMessageBox.information(self, '导出 CSV', '当前筛选条件下没有可导出的记录。')
            return
        default = f"爱交易记录_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        path, _selected = QFileDialog.getSaveFileName(self, '导出爱交易记录', default, 'CSV 文件 (*.csv)')
        if not path:
            return
        try:
            with open(path, 'w', encoding='utf-8-sig', newline='') as handle:
                writer = csv.writer(handle)
                writer.writerow(_CSV_HEADERS)
                for event in self._rows:
                    kind = str(event.get('kind'))
                    confidence = event.get('confidence')
                    change = event.get('change_pct')
                    window = event.get('window_minutes')
                    outcome_price = event.get('outcome_price')
                    writer.writerow([
                        self._format_csv_time(event.get('created_at') or 0),
                        str(event.get('symbol') or ''),
                        str(event.get('timeframe') or ''),
                        _KIND_LABELS.get(kind, kind),
                        _DIRECTION_LABELS.get(str(event.get('direction')), str(event.get('direction') or '')),
                        self._csv_number(confidence) if kind == 'predict' else '',
                        self._csv_number(event.get('price')),
                        self._csv_percent(change),
                        self._csv_number(window),
                        self._status_text(event),
                        self._csv_number(outcome_price) if kind == 'predict' else '',
                        self._effective_label(event),
                        str(event.get('message') or ''),
                    ])
        except OSError as exc:
            QMessageBox.warning(self, '导出 CSV', f'写入失败：{exc}')
            return
        QMessageBox.information(self, '导出 CSV', f'已导出 {len(self._rows)} 条记录：\n{path}')
