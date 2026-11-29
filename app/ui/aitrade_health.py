'''模型体检：各周期经验分布预测的误差、方向命中率、区间覆盖率、漂移与概率校准。'''
from __future__ import annotations
from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from app.data.store import SQLiteStore

_HEADERS = ['预测周期', '已结算', '平均绝对误差', '方向命中率', '90% 区间覆盖', '平均偏差', '近 50 条误差', '漂移判断']
_CAL_HEADERS = ['预测周期', '预测上涨概率', '实际上涨比例', '样本数', '校准判断']
_EFFECT_HEADERS = ['预警类型', '方向', '样本', '15m延续', '30m延续', '60m延续', '15m MFE', '15m MAE', '60m MFE', '60m MAE']
_STRATA_HEADERS = ['预测周期', '市场状态', '已结算', '方向命中率', '90% 区间覆盖', '平均绝对误差', '判断']
_DAYS = {'近 1 天': 1, '近 7 天': 7, '近 30 天': 30}
_HORIZON_ORDER = (5, 10, 15, 30, 60, 180, 360, 1440)


def _horizon_label(minutes: 'int') -> 'str':
    if minutes >= 60:
        hours = minutes / 60.0
        return f'{hours:.0f} 小时' if hours == int(hours) else f'{hours:.1f} 小时'
    return f'{minutes} 分钟'


class AitradeHealthWidget(QWidget):
    '''每根 5m 收盘锚定预测，按目标收盘时刻精确结算并展示误差、校准与漂移。'''

    def __init__(self, store: 'SQLiteStore', parent=None) -> 'None':
        super().__init__(parent)
        self.store = store
        self._build_ui()
        self._timer = QTimer(self)
        self._timer.setInterval(60000)
        self._timer.timeout.connect(self.refresh)

    def _build_ui(self) -> 'None':
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.days_combo = QComboBox()
        self.days_combo.addItems(tuple(_DAYS))
        self.days_combo.setCurrentText('近 7 天')
        self.symbol_combo = QComboBox()
        self.symbol_combo.addItem('全部品种')
        self.symbol_combo.setMinimumWidth(170)
        refresh = QPushButton('刷新')
        refresh.setObjectName('primary')
        self.summary_label = QLabel('暂无预测样本')
        self.summary_label.setObjectName('sectionTitle')
        bar.addWidget(QLabel('统计范围'))
        bar.addWidget(self.days_combo)
        bar.addWidget(QLabel('品种'))
        bar.addWidget(self.symbol_combo)
        bar.addWidget(refresh)
        bar.addWidget(self.summary_label)
        bar.addStretch()
        layout.addLayout(bar)
        note = QLabel('体检方式：新版样本在每根已收盘 5m K 线最多记录一次，以该 K 线收盘价和收盘时间为锚点，并只在目标时刻完全一致的已收盘 K 线上结算；缺少精确目标 K 线的样本不参与误差统计。旧版已结算样本保留作历史参考。平均绝对误差越接近 0 越好；90% 区间覆盖应接近 90%；近 50 条误差明显高于更早样本时提示“变差”，样本少于 30 条时不做稳定性判断。长周期相邻样本仍可能重叠，样本数不等于独立样本数。概率校准按预测上涨概率分桶，对比实际上涨比例；样本满 30 条后才自动校准。24 小时方向不具稳定优势，只作区间参考。预测区间已按当前波动率（ATR）归一化：高波动时区间自动放宽，低波动时收窄，避免不同波动环境下区间过宽或过窄。「预警效果」表同时统计 ATR 通道共振事件：以事件价为基准，用 5 分钟 K 线计算 15/30/60 分钟方向命中与平均有利/不利波动。')
        note.setObjectName('muted')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.tabs = QTabWidget()
        health_page = QWidget()
        health_layout = QVBoxLayout(health_page)
        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        health_layout.addWidget(self.table)
        self.tabs.addTab(health_page, '周期体检')
        calibration_page = QWidget()
        calibration_layout = QVBoxLayout(calibration_page)
        calibration_note = QLabel('概率校准：把预测的“上涨概率”按 10% 一档分桶，统计该桶实际到期上涨的比例。理想情况下两列接近；实际比例明显低于预测说明模型过度看涨，高于预测说明过度看跌。校准只使用真实到期数据，不用浮动价。')
        calibration_note.setObjectName('muted')
        calibration_note.setWordWrap(True)
        calibration_layout.addWidget(calibration_note)
        self.calibration_table = QTableWidget(0, len(_CAL_HEADERS))
        self.calibration_table.setHorizontalHeaderLabels(_CAL_HEADERS)
        self.calibration_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.calibration_table.verticalHeader().setVisible(False)
        self.calibration_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        calibration_layout.addWidget(self.calibration_table)
        self.tabs.addTab(calibration_page, '概率校准')
        effect_page = QWidget()
        effect_layout = QVBoxLayout(effect_page)
        effect_note = QLabel('预警效果：统计大幅波动、临近关键位、波动压缩、量价异常预警后 15/30/60 分钟的延续率与平均最大有利/不利波动（MFE/MAE）。延续率=到期价格仍朝预警方向的比例；只统计预警后 1 小时内有 5 分钟 K 线缓存的样本，数据不足的样本会自动跳过。')
        effect_note.setObjectName('muted')
        effect_note.setWordWrap(True)
        effect_layout.addWidget(effect_note)
        self.effect_table = QTableWidget(0, len(_EFFECT_HEADERS))
        self.effect_table.setHorizontalHeaderLabels(_EFFECT_HEADERS)
        self.effect_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.effect_table.verticalHeader().setVisible(False)
        self.effect_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.effect_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        effect_layout.addWidget(self.effect_table)
        self.tabs.addTab(effect_page, '预警效果')
        strata_page = QWidget()
        strata_layout = QVBoxLayout(strata_page)
        strata_note = QLabel('市场状态分层：按预测发出时的均线方向（多头/空头/纠缠）与波动分位（低/中/高）分组，分别统计方向命中率与 90% 区间覆盖。这样可以看模型在哪种行情下有效、在哪种行情下失效。单组已结算样本少于 20 条时只显示“样本不足”，不给结论；旧版样本没有记录市场状态，不参与分层。')
        strata_note.setObjectName('muted')
        strata_note.setWordWrap(True)
        strata_layout.addWidget(strata_note)
        self.strata_table = QTableWidget(0, len(_STRATA_HEADERS))
        self.strata_table.setHorizontalHeaderLabels(_STRATA_HEADERS)
        self.strata_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.strata_table.verticalHeader().setVisible(False)
        self.strata_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.strata_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        strata_layout.addWidget(self.strata_table)
        self.tabs.addTab(strata_page, '市场状态分层')
        layout.addWidget(self.tabs)
        hint = QLabel('预测只说明“同样形态下历史收益的分布”，不代表这次一定发生；误差统计只使用真实到期数据，不会用浮动价凑结果。')
        hint.setObjectName('muted')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        refresh.clicked.connect(self.refresh)
        self.days_combo.currentIndexChanged.connect((lambda _index: self.refresh()))
        self.symbol_combo.currentIndexChanged.connect((lambda _index: self.refresh()))

    def showEvent(self, event) -> 'None':
        super().showEvent(event)
        self._timer.start()
        self.refresh()

    def hideEvent(self, event) -> 'None':
        self._timer.stop()
        super().hideEvent(event)

    def _refresh_symbols(self) -> 'None':
        try:
            symbols = self.store.forecast_symbols()
        except Exception:
            symbols = []
        options = ['全部品种'] + symbols
        if [self.symbol_combo.itemText(index) for index in range(self.symbol_combo.count())] == options:
            return
        current = self.symbol_combo.currentText()
        self.symbol_combo.blockSignals(True)
        self.symbol_combo.clear()
        self.symbol_combo.addItems(options)
        if current in options:
            self.symbol_combo.setCurrentText(current)
        self.symbol_combo.blockSignals(False)

    def refresh(self) -> 'None':
        self._refresh_symbols()
        days = _DAYS.get(self.days_combo.currentText(), 7)
        symbol = self.symbol_combo.currentText()
        symbol_filter = None if symbol in ('', '全部品种') else symbol
        try:
            health = self.store.forecast_health(days, symbol=symbol_filter)
        except Exception as exc:
            self.summary_label.setText(f'读取预测样本失败：{exc}')
            self.table.setRowCount(0)
            self.calibration_table.setRowCount(0)
            self._refresh_alert_effects(days, symbol_filter)
            return
        horizons = health.get('horizons') or {}
        total = int(health.get('total') or 0)
        scope = f'{symbol_filter} · ' if symbol_filter else ''
        if not total:
            self.summary_label.setText(f'近 {days} 天{scope}暂无已结算预测样本')
        else:
            self.summary_label.setText(f'近 {days} 天{scope}已结算 {total} 条预测样本')
        order = list(_HORIZON_ORDER) + sorted(minutes for minutes in horizons if minutes not in _HORIZON_ORDER)
        self.table.setRowCount(len(order))
        for row, minutes in enumerate(order):
            summary = horizons.get(minutes) or {}
            settled = int(summary.get('settled') or 0)
            if not settled:
                values = [_horizon_label(minutes), '0', '—', '—', '—', '—', '—', '等待样本']
                colors = [None] * len(values)
            else:
                mae = float(summary.get('mae') or 0.0)
                coverage = float(summary.get('coverage') or 0.0)
                dir_rate = float(summary.get('dir_rate') or 0.0)
                bias = float(summary.get('bias') or 0.0)
                recent_mae = float(summary.get('recent_mae') or 0.0)
                previous_mae = float(summary.get('previous_mae') or 0.0)
                drift = self._drift_text(settled, recent_mae, previous_mae)
                values = [_horizon_label(minutes), str(settled), f'{mae:.3f}%', f'{dir_rate:.1%}', f'{coverage:.0%}', f'{bias:+.3f}%', f'{recent_mae:.3f}%', drift[0]]
                colors = [None, None, '#e2e8f0', '#22c55e' if dir_rate >= 0.55 else '#ef4444' if dir_rate < 0.45 else '#e2e8f0', '#f59e0b' if coverage < 0.6 or coverage > 0.95 else '#22c55e', '#94a3b8', '#e2e8f0', drift[1]]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                if column in (3, 4, 7) and colors[column]:
                    item.setForeground(QColor(colors[column]))
                self.table.setItem(row, column, item)
        self._refresh_calibration(days, symbol_filter)
        self._refresh_strata(order, horizons)
        self._refresh_alert_effects(days, symbol_filter)

    def _refresh_strata(self, order: 'list[int]', horizons: 'dict') -> 'None':
        rows: 'list[tuple[int, dict]]' = []
        for minutes in order:
            summary = horizons.get(minutes) or {}
            for regime in summary.get('regimes') or []:
                rows.append((minutes, regime))
        self.strata_table.setRowCount(len(rows))
        if not rows:
            self.strata_table.setRowCount(1)
            cell = QTableWidgetItem('暂无可分层的样本（需要新版样本并记录市场状态）')
            cell.setForeground(QColor('#94a3b8'))
            self.strata_table.setItem(0, 0, cell)
            for column in range(1, len(_STRATA_HEADERS)):
                self.strata_table.setItem(0, column, QTableWidgetItem(''))
            return
        for index, (minutes, regime) in enumerate(rows):
            settled = int(regime.get('settled') or 0)
            sufficient = bool(regime.get('sufficient'))
            if not sufficient:
                values = [_horizon_label(minutes), str(regime.get('label') or '未知'), str(settled), '—', '—', '—', '样本不足']
                colors = {6: '#94a3b8'}
            else:
                dir_rate = float(regime.get('dir_rate') or 0.0)
                coverage = float(regime.get('coverage') or 0.0)
                mae = float(regime.get('mae') or 0.0)
                if dir_rate >= 0.55:
                    direction_text, direction_color = '方向有效', '#22c55e'
                elif dir_rate < 0.45:
                    direction_text, direction_color = '方向偏弱', '#ef4444'
                else:
                    direction_text, direction_color = '方向中性', '#e2e8f0'
                if coverage < 0.75:
                    coverage_text = '区间偏窄'
                elif coverage > 0.97:
                    coverage_text = '区间过宽'
                else:
                    coverage_text = '区间合理'
                values = [_horizon_label(minutes), str(regime.get('label') or '未知'), str(settled), f'{dir_rate:.1%}', f'{coverage:.0%}', f'{mae:.3f}%', f'{direction_text} · {coverage_text}']
                colors = {
                    3: '#22c55e' if dir_rate >= 0.55 else '#ef4444' if dir_rate < 0.45 else '#e2e8f0',
                    4: '#22c55e' if 0.75 <= coverage <= 0.97 else '#f59e0b',
                    6: direction_color,
                }
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                color = colors.get(column)
                if color:
                    cell.setForeground(QColor(color))
                self.strata_table.setItem(index, column, cell)

    def _refresh_alert_effects(self, days: 'int', symbol: 'str | None') -> 'None':
        try:
            rows = self.store.alert_outcomes(days, symbol=symbol)
        except Exception:
            self.effect_table.setRowCount(0)
            return
        category_labels = {'volatility': '大幅波动', 'proximity': '临近关键位', 'squeeze': '波动压缩', 'volume': '量价异常', 'channel': 'ATR通道共振'}
        direction_labels = {'up': '上涨', 'down': '下跌'}
        self.effect_table.setRowCount(len(rows))
        for row_index, item in enumerate(rows):
            horizons = item.get('horizons') or {}

            def _hit(minutes: 'int') -> 'str':
                summary = horizons.get(str(minutes)) or {}
                if not int(summary.get('samples') or 0):
                    return '—'
                return f"{float(summary.get('hit_rate') or 0.0):.1%}"

            def _move(minutes: 'int', key: 'str') -> 'str':
                summary = horizons.get(str(minutes)) or {}
                if not int(summary.get('samples') or 0):
                    return '—'
                return f"{float(summary.get(key) or 0.0) * 100.0:+.2f}%"

            values = [
                category_labels.get(str(item.get('category')), str(item.get('category'))),
                direction_labels.get(str(item.get('direction')), str(item.get('direction'))),
                str(int(item.get('samples') or 0)),
                _hit(15), _hit(30), _hit(60),
                _move(15, 'mfe'), _move(15, 'mae'),
                _move(60, 'mfe'), _move(60, 'mae'),
            ]
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if column in (3, 4, 5) and text != '—':
                    rate = float(text.rstrip('%')) / 100.0
                    cell.setForeground(QColor('#22c55e' if rate >= 0.55 else '#ef4444' if rate < 0.45 else '#e2e8f0'))
                elif column in (6, 8) and text != '—':
                    cell.setForeground(QColor('#22c55e'))
                elif column in (7, 9) and text != '—':
                    cell.setForeground(QColor('#ef4444'))
                self.effect_table.setItem(row_index, column, cell)

    def _refresh_calibration(self, days: 'int', symbol: 'str | None') -> 'None':
        try:
            rows = self.store.probability_calibration(days, symbol=symbol)
        except Exception:
            self.calibration_table.setRowCount(0)
            return
        selected = [row for row in rows if int(row.get('samples') or 0) >= 10]
        self.calibration_table.setRowCount(len(selected))
        for row, item in enumerate(selected):
            samples = int(item.get('samples') or 0)
            predicted = float(item.get('predicted') or 0.0)
            actual = float(item.get('actual') or 0.0)
            gap = actual - predicted
            if samples < 30:
                status, color = '样本不足', '#94a3b8'
            elif gap >= 0.1:
                status, color = '实际偏涨（模型偏空）', '#22c55e'
            elif gap <= -0.1:
                status, color = '实际偏跌（模型偏多）', '#ef4444'
            else:
                status, color = '校准良好', '#22c55e'
            values = [_horizon_label(int(item.get('horizon_minutes') or 0)), f'{predicted:.0%}', f'{actual:.0%}', str(samples), status]
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if column == 4:
                    cell.setForeground(QColor(color))
                self.calibration_table.setItem(row, column, cell)

    @staticmethod
    def _drift_text(settled: 'int', recent_mae: 'float', previous_mae: 'float') -> 'tuple[str, str]':
        if settled < 30:
            return '样本不足', '#94a3b8'
        if previous_mae <= 0:
            return '积累中', '#94a3b8'
        if recent_mae > previous_mae * 1.15 + 0.02:
            return '变差（近期误差上升）', '#ef4444'
        if recent_mae < previous_mae * 0.85 - 0.02:
            return '改善', '#22c55e'
        return '稳定', '#22c55e'
