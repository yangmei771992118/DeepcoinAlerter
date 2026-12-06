'''爱交易多品种实时行情 + 走势预判 + 大幅波动声音预警面板。'''
from __future__ import annotations
from datetime import datetime
from html import escape as _escape_html
from PySide6.QtCore import QTime, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLayout, QLineEdit, QListWidget, QPushButton, QScrollArea, QSpinBox, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QTextEdit, QTimeEdit, QVBoxLayout, QWidget)
from app.core.formatting import format_price, price_decimals, round_percent
from app.core.models import Direction, now_ms
from app.integration.aitrade_client import AITRADE_TIMEFRAMES, DEFAULT_SYMBOLS
from app.integration.predictor import Prediction, confidence_text
from app.integration.token_finder import TokenFinderWorker
from app.ui.chart import ChartPopupWindow, MarketChart
from app.ui.sound import play_alert
from app.ui.voice import shutdown_voice, speak, voice_available

_DIRECTION_COLORS = {Direction.LONG: '#22c55e', Direction.SHORT: '#ef4444', Direction.NEUTRAL: '#94a3b8'}
_TENTATIVE_COLOR = '#f59e0b'


def _direction_text(prediction) -> 'str':
    if prediction.direction == Direction.NEUTRAL:
        return '震荡'
    if getattr(prediction, 'tentative', False):
        return f'{prediction.direction.label}观察'
    return prediction.direction.label


def _direction_color(prediction) -> 'str':
    if prediction.direction == Direction.NEUTRAL:
        return _DIRECTION_COLORS[Direction.NEUTRAL]
    if getattr(prediction, 'tentative', False):
        return _TENTATIVE_COLOR
    return _DIRECTION_COLORS[prediction.direction]


def _direction_uncertain(prob_up: 'float') -> 'bool':
    percent = round_percent(prob_up, from_fraction=True)
    return 45.0 <= percent <= 55.0


def _channel_summary_text(items) -> 'str':
    '''把三档通道摘要拼成卡片一行，非法价格直接跳过。'''
    parts = []
    for item in items or []:
        try:
            price = float(item.get('price') or 0.0)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue
        side = '支撑' if item.get('direction') == 'up' else '压力'
        parts.append(f"{item.get('name', '')}{side} {format_price(price)}")
    return ' ｜ '.join(parts)


def _channel_summary_html(items) -> 'str':
    '''把三档通道摘要拼成带红绿分色的 HTML 片段，非法价格直接跳过。'''
    parts = []
    for item in items or []:
        try:
            price = float(item.get('price') or 0.0)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue
        up = item.get('direction') == 'up'
        side = '支撑' if up else '压力'
        color = '#22c55e' if up else '#ef4444'
        parts.append(f"<span style=\"color:{color}\">{item.get('name', '')}{side} {format_price(price)}</span>")
    return ' ｜ '.join(parts)


def _confidence_tooltip(prediction) -> 'str':
    if prediction.calibrated:
        text = f'规则分 {prediction.raw_confidence:.1f}% → 历史校准 {prediction.confidence:.1f}%'
    else:
        text = f'规则置信度 {prediction.confidence:.1f}%；样本达到 30 条后才启用历史校准'
    text += f'\n同形态已结算样本 {prediction.bucket_samples} 条，有效命中 {prediction.bucket_hits} 条'
    if prediction.bucket_samples > 0 and prediction.confidence_interval_high > 0:
        text += f'\n95% 命中率误差范围 {prediction.confidence_interval_low:.1f}%–{prediction.confidence_interval_high:.1f}%（Wilson 区间，仅含抽样误差）'
    else:
        text += '\n误差范围：样本不足，暂不可估计'
    return text


def _estimated_level_state(value: 'float', status: 'str', side: 'str', live_price: 'float | None') -> 'str':
    value = float(value or 0.0)
    if value <= 0:
        return 'missing'
    if status == 'confirmed':
        return 'confirmed'
    price = float(live_price or 0.0)
    if price > 0 and ((side == 'support' and price <= value) or (side == 'resistance' and price >= value)):
        return 'crossed'
    return 'pending'


def _estimated_level_text(value: 'float', state: 'str') -> 'str':
    if state == 'missing':
        return '—'
    if state == 'confirmed':
        return '已转正式位'
    text = format_price(value)
    return f'{text}（已穿越）' if state == 'crossed' else text


def _level_value_html(text: 'str', side: 'str', estimated: 'bool' = False, state: 'str' = 'pending') -> 'str':
    if state == 'crossed':
        color = '#fbbf24'
    elif state == 'missing':
        color = '#94a3b8'
    elif side == 'support':
        color = '#86efac' if estimated else '#22c55e'
    else:
        color = '#fca5a5' if estimated else '#ef4444'
    weight = 600 if estimated else 700
    return f"<span style='color:{color};font-weight:{weight}'>{_escape_html(str(text))}</span>"


def _direction_card_html(prediction, projections: 'dict | None', model_health: 'dict | None' = None) -> 'str':
    '''方向卡片：第一行大字给方向，第二行给“什么价位会发生什么”和 10 分钟方向概率。'''
    text = _direction_text(prediction)
    color = _direction_color(prediction)
    reference = float(prediction.price or 0.0)

    def _distance(level: 'float') -> 'str':
        if reference <= 0 or not level:
            return ''
        return f'（{(float(level) / reference - 1.0) * 100:+.2f}%）'

    if prediction.direction == Direction.NEUTRAL or getattr(prediction, 'tentative', False):
        condition = f'上破 {format_price(prediction.watch_high)} 转多{_distance(prediction.watch_high)} · 下破 {format_price(prediction.watch_low)} 转空{_distance(prediction.watch_low)}'
    elif prediction.direction == Direction.LONG:
        level = prediction.invalid_level or prediction.watch_low
        condition = f'跌破 {format_price(level)} 转空{_distance(level)}'
    else:
        level = prediction.invalid_level or prediction.watch_high
        condition = f'站上 {format_price(level)} 转多{_distance(level)}'
    item = (projections or {}).get(10)
    if isinstance(item, dict) and item.get('status') == 'ok':
        prob = float(item.get('prob_up') or 0)
        if item.get('range_only'):
            probability = '方向不确定'
        elif item.get('weak_direction'):
            probability = '10分钟震荡/方向不明' if _direction_uncertain(prob) else '10分钟震荡'
        elif prob >= 0.5:
            probability = f'{round_percent(prob, from_fraction=True):.1f}%涨'
        else:
            probability = f'{round_percent(1.0 - prob, from_fraction=True):.1f}%跌'
        if 10 in ((model_health or {}).get('degraded') or []):
            probability += '(漂移)'
        condition = probability + ' · ' + condition
    return f"<span style='font-size:21px;font-weight:700;color:{color}'>{text}</span><br/><span style='font-size:11px;color:#94a3b8'>{condition}</span>"
_TIMEFRAME_SECONDS = {'5m': 300, '15m': 900, '30m': 1800, '1h': 3600, '4h': 14400, '1d': 86400}
_REGIME_LABELS = {'trend': '趋势', 'range': '震荡', 'wait': '等待确认'}
_LOCATION_LABELS = {'support': '支撑附近', 'resistance': '阻力附近', 'breakout_up': '向上突破', 'breakout_down': '向下跌破', 'middle': '区间中间'}
_STRENGTH_LABELS = {'strong': '强', 'mid': '中', 'weak': '弱'}
_DEFAULT_SYMBOLS_TEXT = ','.join(DEFAULT_SYMBOLS[:2])
_COL_SYMBOL, _COL_PRICE, _COL_CONFIRM, _COL_DIRECTION, _COL_CONFIDENCE, _COL_THRESHOLD, _COL_F5, _COL_F10, _COL_F15, _COL_F30, _COL_F60, _COL_F180, _COL_F360, _COL_F1440, _COL_STRUCTURE, _COL_DATA = range(16)
_FORECAST_HORIZONS = (5, 10, 15, 30, 60, 180, 360, 1440)
_COL_FORECAST = {5: _COL_F5, 10: _COL_F10, 15: _COL_F15, 30: _COL_F30, 60: _COL_F60, 180: _COL_F180, 360: _COL_F360, 1440: _COL_F1440}
_TABLE_HEADERS = ['品种', '最新价', '确认价', '预判', '置信度', '阈值', '5分钟', '10分钟', '15分钟', '30分钟', '1小时', '3小时', '6小时', '24小时', '结构', '数据']
_FORECAST_CELL_COLOR = '#8fa6c7'
_COIN_NAMES = {'BTC': '比特币', 'ETH': '以太坊', 'SOL': '索拉纳', 'BNB': '币安币', 'XRP': '瑞波币', 'DOGE': '狗狗币', 'ADA': '艾达币', 'AVAX': '雪崩', 'LINK': '链环', 'TRX': '波场', 'LTC': '莱特币'}


def _horizon_label(minutes: 'int') -> 'str':
    if minutes >= 60:
        hours = minutes / 60.0
        return f'{hours:.0f} 小时' if hours == int(hours) else f'{hours:.1f} 小时'
    return f'{minutes} 分钟'


def _short_horizon(minutes: 'int') -> 'str':
    if minutes >= 60:
        return f'{minutes // 60}时'
    return f'{minutes}分'


def _speak_name(symbol: 'str') -> 'str':
    base = str(symbol).split(':')[-1].upper()
    for key, name in _COIN_NAMES.items():
        if base.startswith(key):
            return name
    return base


def _alert_voice_text(item: 'dict') -> 'str':
    '''把预警转成“方向明确”的播报文本，例如“以太坊，近 5 分钟上涨 1.2%”。'''
    category = item.get('category')
    direction = item.get('direction')
    name = _speak_name(item.get('symbol') or '')
    if category == 'volume':
        return ''
    if category == 'proximity':
        level = '阻力' if direction == 'up' else '支撑'
        return f'{name}，接近{level}，注意{"上涨" if direction == "up" else "下跌"}方向'
    if category == 'squeeze':
        return f'{name}，波动压缩，注意即将选择上涨或下跌方向'
    if category == 'channel':
        return f'{name}，ATR通道多级共振，注意{"上涨" if direction == "up" else "下跌"}方向'
    change = abs(float(item.get('change_pct') or 0.0)) * 100.0
    verb = '上涨' if direction == 'up' else '下跌'
    try:
        minutes = int(round(float(item.get('window_minutes') or 0)))
    except (TypeError, ValueError):
        minutes = 0
    if minutes <= 0:
        return f'{name}，{verb}{change:.1f}%'
    return f'{name}，近{minutes}分钟{verb}{change:.1f}%'


def _compact_amount(value: 'float') -> 'str':
    if value >= 1e6:
        return f'{value / 1e6:.1f}M'
    if value >= 1e3:
        return f'{value / 1e3:.1f}K'
    return f'{value:.1f}'


def _forecast_price(value: 'float') -> 'str':
    '''预测价比常规价格多显示 2 位小数，方便核对短时微小变动（最多 8 位）。'''
    return format_price(value, min(8, price_decimals(value) + 2))


def _forecast_delta(value: 'float', anchor: 'float') -> 'str':
    digits = min(8, price_decimals(anchor) + 2)
    return f'{value:+,.{digits}f}'


class Card(QFrame):
    def __init__(self, name: 'str', parent=None, value_name: 'str' = '') -> 'None':
        super().__init__(parent)
        self.setObjectName('metricCard')
        layout = QVBoxLayout(self)
        label = QLabel(name)
        label.setObjectName('metricName')
        self.value = QLabel('—')
        self.value.setObjectName(value_name or 'metricValue')
        self.value.setWordWrap(True)
        layout.addWidget(label)
        layout.addWidget(self.value)


class SymbolConfigDialog(QDialog):
    '''单个品种的涨跌幅提醒阈值 / 统计窗口 / 声音开关。'''

    def __init__(self, symbol: 'str', config: 'dict', defaults: 'dict', parent=None) -> 'None':
        super().__init__(parent)
        self.setWindowTitle(f'品种设置 · {symbol}')
        self.setMinimumWidth(380)
        self._defaults = dict(defaults)
        layout = QVBoxLayout(self)
        note = QLabel('仅影响该品种的波动预警；预判记录与命中率统计不受影响。')
        note.setObjectName('muted')
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.window_spin = QDoubleSpinBox()
        self.window_spin.setRange(1, 60)
        self.window_spin.setDecimals(0)
        self.window_spin.setSuffix(' 分钟')
        self.window_spin.setValue(float(config.get('window_minutes') or defaults['window_minutes']))
        self.threshold_spin = QDoubleSpinBox()
        self.threshold_spin.setRange(0.2, 10.0)
        self.threshold_spin.setSingleStep(0.1)
        self.threshold_spin.setDecimals(2)
        self.threshold_spin.setSuffix(' %')
        self.threshold_spin.setToolTip('统计窗口内该品种涨跌幅达到这个数值就提醒；只影响本品种。')
        self.threshold_spin.setValue(float(config.get('threshold_pct') or defaults['threshold_pct']))
        self.adaptive_check = QCheckBox('按 ATR 自适应抬高触发线')
        self.adaptive_check.setChecked(bool(config.get('adaptive', True)))
        self.adaptive_check.setToolTip('开启后取“你设置的阈值”和“ATR 推算值×1.5”中较大的一个，波动大的品种自动减少误报。')
        self.sound_check = QCheckBox('该品种播放声音预警')
        self.sound_check.setChecked(bool(config.get('sound', True)))
        reset = QPushButton('恢复默认')
        reset.clicked.connect(self._restore_defaults)
        form.addRow('涨跌幅统计窗口', self.window_spin)
        form.addRow('涨跌幅提醒阈值', self.threshold_spin)
        form.addRow('自适应', self.adaptive_check)
        form.addRow('声音', self.sound_check)
        form.addRow(reset)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _restore_defaults(self) -> 'None':
        self.window_spin.setValue(float(self._defaults['window_minutes']))
        self.threshold_spin.setValue(float(self._defaults['threshold_pct']))
        self.adaptive_check.setChecked(True)
        self.sound_check.setChecked(bool(self._defaults.get('sound', True)))

    def result_config(self) -> 'dict':
        return {'window_minutes': float(self.window_spin.value()), 'threshold_pct': float(self.threshold_spin.value()), 'adaptive': self.adaptive_check.isChecked(), 'sound': self.sound_check.isChecked()}


class AitradeWidget(QWidget):
    start_requested = Signal(dict)
    stop_requested = Signal()
    configs_changed = Signal(dict)
    channels_enabled_changed = Signal(bool)

    def __init__(self, token: 'str' = '', symbols: 'str' = _DEFAULT_SYMBOLS_TEXT, poll_seconds: 'float' = 5.0, timeframe: 'str' = '15m', sound_enabled: 'bool' = True, move_threshold_pct: 'float' = 1.0, move_window_minutes: 'float' = 5.0, cooldown_seconds: 'float' = 120.0, symbol_configs: 'dict | None' = None, quiet_enabled: 'bool' = False, quiet_start: 'str' = '23:00', quiet_end: 'str' = '07:00', min_confidence: 'float' = 55.0, voice_enabled: 'bool' = True, ws_enabled: 'bool' = True, channels_enabled: 'bool' = True, store=None, parent=None) -> 'None':
        super().__init__(parent)
        self.store = store
        self._drawing_key: 'tuple[str, str] | None' = None
        self._draw_buttons = {}
        self._last_direction = {}
        self._snapshot = {}
        self._rows = {}
        self._prev_price = {}
        self._price_colors = {}
        self._last_alerts = {}
        self._current = ''
        self._running = False
        self._stale = False
        self._chart_popup = None
        self._symbol_configs = dict(symbol_configs or {})
        self._freshness_timer = QTimer(self)
        self._freshness_timer.setInterval(1000)
        self._freshness_timer.timeout.connect(self._refresh_freshness)
        self._freshness_timer.start()
        self._build_ui(token, symbols, poll_seconds, timeframe, sound_enabled, move_threshold_pct, move_window_minutes, cooldown_seconds, quiet_enabled, quiet_start, quiet_end, min_confidence, voice_enabled, ws_enabled, channels_enabled)
        self._draw_shortcut = QShortcut(QKeySequence('Ctrl+H'), self)
        self._draw_shortcut.activated.connect(self._shortcut_toggle_drawings)

    def _build_ui(self, token: 'str', symbols: 'str', poll_seconds: 'float', timeframe: 'str', sound_enabled: 'bool', move_threshold_pct: 'float', move_window_minutes: 'float', cooldown_seconds: 'float', quiet_enabled: 'bool', quiet_start: 'str', quiet_end: 'str', min_confidence: 'float', voice_enabled: 'bool', ws_enabled: 'bool', channels_enabled: 'bool') -> 'None':
        root = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.symbols_edit = QLineEdit(symbols)
        self.symbols_edit.setMinimumWidth(320)
        self.symbols_edit.setPlaceholderText('自选品种，逗号分隔，如 BINANCE:ETHUSDT,BINANCE:BTCUSDT')
        self.symbols_edit.setToolTip('修改品种后需停止并重新开始接收')
        self.timeframe_combo = QComboBox()
        self.timeframe_combo.addItems(tuple(AITRADE_TIMEFRAMES))
        self.timeframe_combo.setCurrentText(timeframe)
        self.timeframe_combo.setToolTip('修改周期后需停止并重新开始接收')
        self.token_edit = QLineEdit(token)
        self.token_edit.setMinimumWidth(210)
        self.token_edit.setPlaceholderText('可选令牌（明文传输，公共行情建议留空）')
        self.token_edit.setToolTip('令牌会通过 HTTP 明文发送并以明文保存在本机；公共 K 线不需要令牌，建议留空。')
        self.token_button = QPushButton('自动获取')
        self.token_button.setToolTip('从爱交易本地登录数据中自动提取并验证 token')
        self._token_worker = None
        self.poll_spin = QDoubleSpinBox()
        self.poll_spin.setRange(2, 120)
        self.poll_spin.setValue(poll_seconds)
        self.poll_spin.setSuffix(' 秒')
        self.poll_spin.setToolTip('修改轮询间隔后需停止并重新开始接收')
        self.start_button = QPushButton('开始接收')
        self.start_button.setObjectName('primary')
        self.stop_button = QPushButton('停止')
        self.stop_button.setDisabled(True)
        self.status_label = QLabel('未连接')
        self.status_label.setObjectName('muted')
        self.feed_label = QLabel('WS：未启用' if not ws_enabled else 'WS：等待连接')
        self.feed_label.setObjectName('muted')
        self.feed_label.setToolTip('WebSocket 实时盘口：连接后会把最新价、买卖盘和主动成交并入预警；断开时自动退回 REST 轮询。')
        bar.addWidget(QLabel('自选品种'))
        bar.addWidget(self.symbols_edit)
        bar.addWidget(QLabel('周期'))
        bar.addWidget(self.timeframe_combo)
        bar.addWidget(QLabel('令牌（可选）'))
        bar.addWidget(self.token_edit)
        bar.addWidget(self.token_button)
        bar.addWidget(QLabel('轮询'))
        bar.addWidget(self.poll_spin)
        bar.addWidget(self.start_button)
        bar.addWidget(self.stop_button)
        bar.addWidget(self.status_label)
        bar.addWidget(self.feed_label)
        bar.addStretch()
        root.addLayout(bar)
        alert_bar = QHBoxLayout()
        self.ws_check = QCheckBox('WS 实时')
        self.ws_check.setChecked(ws_enabled)
        self.ws_check.setToolTip('开启后使用爱交易 WebSocket 推送的最新价、盘口与主动成交，预警间隔可降到约 2 秒；断线自动退回 REST 轮询。修改后需重新开始。')
        self.sound_check = QCheckBox('声音预警')
        self.sound_check.setChecked(sound_enabled)
        self.voice_check = QCheckBox('语音播报')
        self.voice_check.setChecked(voice_enabled)
        self.voice_check.setToolTip('用 Windows 离线语音播报品种和涨跌幅；没有中文语音时只播放提示音。')
        self.window_spin = QDoubleSpinBox()
        self.window_spin.setRange(1, 60)
        self.window_spin.setValue(move_window_minutes)
        self.window_spin.setSuffix(' 分钟')
        self.threshold_spin = QDoubleSpinBox()
        self.threshold_spin.setRange(0.2, 10.0)
        self.threshold_spin.setSingleStep(0.1)
        self.threshold_spin.setDecimals(1)
        self.threshold_spin.setValue(move_threshold_pct)
        self.threshold_spin.setSuffix(' %')
        self.threshold_spin.setToolTip('统计窗口内涨跌幅达到该数值就提醒（默认全局）；双击品种行可按品种单独设置。')
        self.cooldown_spin = QSpinBox()
        self.cooldown_spin.setRange(30, 600)
        self.cooldown_spin.setSingleStep(30)
        self.cooldown_spin.setValue(int(cooldown_seconds))
        self.cooldown_spin.setSuffix(' 秒')
        self.test_button = QPushButton('测试声音')
        self.voice_button = QPushButton('测试语音')
        self.vol_label = QLabel('波动监控：等待行情')
        self.vol_label.setObjectName('muted')
        alert_bar.addWidget(self.ws_check)
        alert_bar.addWidget(self.sound_check)
        alert_bar.addWidget(self.voice_check)
        alert_bar.addWidget(QLabel('涨跌幅统计窗口'))
        alert_bar.addWidget(self.window_spin)
        alert_bar.addWidget(QLabel('涨跌幅 ≥'))
        alert_bar.addWidget(self.threshold_spin)
        alert_bar.addWidget(QLabel('冷却'))
        alert_bar.addWidget(self.cooldown_spin)
        alert_bar.addWidget(self.test_button)
        alert_bar.addWidget(self.voice_button)
        alert_bar.addWidget(self.vol_label)
        alert_bar.addStretch()
        root.addLayout(alert_bar)
        noise_bar = QHBoxLayout()
        self.quiet_check = QCheckBox('免打扰')
        self.quiet_check.setChecked(quiet_enabled)
        self.quiet_check.setToolTip('免打扰时段内仍会记录预警，但不播放声音、不弹托盘通知。')
        self.quiet_start = QTimeEdit()
        self.quiet_start.setDisplayFormat('HH:mm')
        self.quiet_start.setTime(QTime.fromString(quiet_start, 'HH:mm') if QTime.fromString(quiet_start, 'HH:mm').isValid() else QTime(23, 0))
        self.quiet_end = QTimeEdit()
        self.quiet_end.setDisplayFormat('HH:mm')
        self.quiet_end.setTime(QTime.fromString(quiet_end, 'HH:mm') if QTime.fromString(quiet_end, 'HH:mm').isValid() else QTime(7, 0))
        self.conf_spin = QDoubleSpinBox()
        self.conf_spin.setRange(0, 95)
        self.conf_spin.setSingleStep(5)
        self.conf_spin.setDecimals(0)
        self.conf_spin.setValue(min_confidence)
        self.conf_spin.setSuffix(' %')
        self.conf_spin.setToolTip('低于该值的确认信号仍会记录并参与命中率统计，但不在实时日志中提示，避免弱信号刷屏。')
        config_hint = QLabel('提示：双击下方表格任意一行，可单独设置该品种的统计窗口、阈值与静音。')
        config_hint.setObjectName('muted')
        noise_bar.addWidget(self.quiet_check)
        noise_bar.addWidget(self.quiet_start)
        noise_bar.addWidget(QLabel('至'))
        noise_bar.addWidget(self.quiet_end)
        noise_bar.addWidget(QLabel('最低置信度'))
        noise_bar.addWidget(self.conf_spin)
        noise_bar.addWidget(config_hint)
        noise_bar.addStretch()
        root.addLayout(noise_bar)
        cards = QGridLayout()
        self.price_card = Card('最新价', value_name='priceValue')
        self.direction_card = Card('预判方向')
        self.confidence_card = Card('置信度')
        self.atr_card = Card('ATR / 价格')
        self.levels_card = Card('关键支撑 / 阻力')
        for index, card in enumerate([self.price_card, self.direction_card, self.confidence_card, self.atr_card, self.levels_card]):
            cards.addWidget(card, 0, index)
        root.addLayout(cards)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        self.table = QTableWidget(0, len(_TABLE_HEADERS))
        self.table.setHorizontalHeaderLabels(_TABLE_HEADERS)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        for column, width in ((_COL_SYMBOL, 92), (_COL_PRICE, 96), (_COL_CONFIRM, 80), (_COL_DIRECTION, 60), (_COL_CONFIDENCE, 96), (_COL_THRESHOLD, 100), (_COL_F5, 84), (_COL_F10, 84), (_COL_F15, 84), (_COL_F30, 84), (_COL_F60, 84), (_COL_F180, 84), (_COL_F360, 84), (_COL_F1440, 84), (_COL_STRUCTURE, 58), (_COL_DATA, 62)):
            self.table.setColumnWidth(column, width)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(46)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setMinimumHeight(160)
        self.table.setMaximumHeight(240)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.cellDoubleClicked.connect(self._configure_symbol)
        left_layout.addWidget(self.table)
        self.chart = MarketChart()
        self.chart.double_clicked.connect(self._toggle_chart_popup)
        self.chart.drawing_created.connect(self._drawing_created)
        self.chart.drawing_updated.connect(self._drawing_updated)
        self.chart.drawing_removed.connect(self._drawing_removed)
        draw_bar = QHBoxLayout()
        draw_bar.setContentsMargins(0, 0, 0, 0)
        draw_title = QLabel('划线')
        draw_title.setObjectName('muted')
        draw_bar.addWidget(draw_title)
        for mode, text, tip in (
            ('trend', '趋势线', '按住左键拖动，画出两点连线'),
            ('horizontal', '水平线', '在图表上单击，放置一条水平线'),
            ('rect', '矩形', '按住左键拖动，框出区间'),
        ):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setToolTip(tip)
            button.clicked.connect(lambda checked, current=mode: self._toggle_draw_mode(current, checked))
            self._draw_buttons[mode] = button
            draw_bar.addWidget(button)
        clear_button = QPushButton('清除本图')
        clear_button.setToolTip('删除当前品种与周期的全部划线')
        clear_button.clicked.connect(self._clear_drawings)
        draw_bar.addWidget(clear_button)
        self.reset_view_button = QPushButton('复位视图')
        self.reset_view_button.setToolTip('放大或拖动过图表后，点这里恢复自动缩放并跟随最新行情')
        self.reset_view_button.clicked.connect(self.chart.reset_view)
        draw_bar.addWidget(self.reset_view_button)
        self.snap_check = QCheckBox('吸附K线')
        self.snap_check.setChecked(True)
        self.snap_check.setToolTip('画线和拖动时自动吸附到最近 K 线的时间与开高低收')
        self.snap_check.toggled.connect(self.chart.set_snap_enabled)
        self.snap_check.toggled.connect(lambda _: self._sync_popup_chart())
        draw_bar.addWidget(self.snap_check)
        self.hide_check = QCheckBox('隐藏划线')
        self.hide_check.setToolTip('临时隐藏全部划线，不影响保存（快捷键 Ctrl+H）')
        self.hide_check.toggled.connect(self._toggle_drawings_visible)
        self.hide_check.toggled.connect(lambda _: self._sync_popup_chart())
        draw_bar.addWidget(self.hide_check)
        self.channel_check = QCheckBox('ATR通道')
        self.channel_check.setChecked(bool(channels_enabled))
        self.channel_check.setToolTip('显示激进/保守/大级别三档 ATR 通道；关闭后图上隐藏，同时暂停通道共振警报')
        self.channel_check.toggled.connect(self.chart.set_channels_enabled)
        self.channel_check.toggled.connect(self.channels_enabled_changed.emit)
        self.channel_check.toggled.connect(lambda _: self._sync_popup_chart())
        if not channels_enabled:
            self.chart.set_channels_enabled(False)
        draw_bar.addWidget(self.channel_check)
        self.popup_chart_btn = QPushButton('放大查看 ↗')
        self.popup_chart_btn.setToolTip('在独立最大化窗口中查看大图，数据与主图实时同步；双击图表也可放大')
        self.popup_chart_btn.clicked.connect(self._toggle_chart_popup)
        draw_bar.addWidget(self.popup_chart_btn)
        draw_hint = QLabel('左键绘制，按住线条或端点可拖动，右键点击线条可删除；双击图表可放大')
        draw_hint.setObjectName('muted')
        draw_bar.addWidget(draw_hint)
        draw_bar.addStretch()
        left_layout.addLayout(draw_bar)
        self.chart.setMinimumHeight(340)
        left_layout.addWidget(self.chart)
        splitter.addWidget(left)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        alert_title = QLabel('预警详情与建议')
        alert_title.setObjectName('sectionTitle')
        right_layout.addWidget(alert_title)
        self.alert_advice_label = QLabel('暂无触发的预警；保持观望，等待突破回踩确认。')
        self.alert_advice_label.setWordWrap(True)
        self.alert_advice_label.setTextFormat(Qt.TextFormat.RichText)
        self.alert_advice_label.setMinimumHeight(84)
        right_layout.addWidget(self.alert_advice_label)
        structure_title = QLabel('多周期结构')
        structure_title.setObjectName('sectionTitle')
        right_layout.addWidget(structure_title)
        self.structure_label = QLabel('连接后显示各周期均线与 RSI 状态。')
        self.structure_label.setWordWrap(True)
        self.structure_label.setMinimumHeight(60)
        right_layout.addWidget(self.structure_label)
        levels_title = QLabel('关键位与目标区间')
        levels_title.setObjectName('sectionTitle')
        right_layout.addWidget(levels_title)
        self.levels_label = QLabel('—')
        self.levels_label.setWordWrap(True)
        self.levels_label.setMinimumHeight(46)
        right_layout.addWidget(self.levels_label)
        self.channel_label = QLabel('')
        self.channel_label.setTextFormat(Qt.TextFormat.RichText)
        self.channel_label.setWordWrap(True)
        self.channel_label.setMinimumHeight(18)
        self.channel_label.setVisible(False)
        right_layout.addWidget(self.channel_label)
        self.stance_label = QLabel('等待预判')
        self.stance_label.setObjectName('sectionTitle')
        self.stance_label.setWordWrap(True)
        self.stance_label.setMinimumHeight(56)
        right_layout.addWidget(self.stance_label)
        self.detail_tabs = QTabWidget()
        self.advice_view = QTextEdit()
        self.advice_view.setReadOnly(True)
        self.advice_view.setPlaceholderText('连接并产生预判后，操作建议与风险提示将显示在此。')
        self.reasons_view = QTextEdit()
        self.reasons_view.setReadOnly(True)
        self.reasons_view.setPlaceholderText('连接并产生预判后，预判依据与得分将显示在此。')
        self.signal_log = QListWidget()
        self.detail_tabs.addTab(self.advice_view, '操作建议')
        self.detail_tabs.addTab(self.reasons_view, '预判依据')
        self.detail_tabs.addTab(self.signal_log, '预判/波动记录')
        self.detail_tabs.setMinimumHeight(230)
        right_layout.addWidget(self.detail_tabs)
        self.right_scroll = QScrollArea()
        self.right_scroll.setWidgetResizable(True)
        self.right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.right_scroll.setWidget(right)
        splitter.addWidget(self.right_scroll)
        splitter.setSizes([980, 340])
        root.addWidget(splitter)
        self.start_button.clicked.connect((lambda: self.start_requested.emit(self.params())))
        self.stop_button.clicked.connect(self.stop_requested.emit)
        self.token_button.clicked.connect(self._auto_token)
        self.test_button.clicked.connect(play_alert)
        self.voice_button.clicked.connect(self._test_voice)

    def _auto_token(self) -> 'None':
        if self._token_worker is not None and self._token_worker.isRunning():
            return
        self.token_button.setDisabled(True)
        self.status_label.setText('正在从爱交易本地数据中查找令牌…')
        worker = TokenFinderWorker(self)
        worker.finished_with.connect(self._token_finished)
        worker.finished.connect((lambda: self.token_button.setDisabled(False)))
        worker.finished.connect((lambda current=worker: self._token_worker_done(current)))
        self._token_worker = worker
        worker.start()

    def _token_worker_done(self, worker) -> 'None':
        if self._token_worker is worker:
            self._token_worker = None
        worker.deleteLater()

    def _token_finished(self, token, message: 'str') -> 'None':
        if token:
            self.token_edit.setText(token)
        self.status_label.setText(message)

    def _test_voice(self) -> 'None':
        if not self.voice_check.isChecked():
            self.status_label.setText('请先勾选“语音播报”')
            return
        if not voice_available():
            self.status_label.setText('系统未安装中文语音，将只播放提示音')
            play_alert()
            return
        speak('来行情了，语音提醒测试')
        self.status_label.setText('语音测试已发送')

    def _default_config(self) -> 'dict':
        return {'window_minutes': float(self.window_spin.value()), 'threshold_pct': float(self.threshold_spin.value()), 'adaptive': True, 'sound': self.sound_check.isChecked()}

    def _config_for(self, symbol: 'str') -> 'dict':
        config = self._default_config()
        config.update(self._symbol_configs.get(symbol) or {})
        return config

    def params(self) -> 'dict':
        symbols = [item.strip() for item in self.symbols_edit.text().replace('，', ',').split(',') if item.strip()]
        return {'token': self.token_edit.text().strip(), 'symbols': symbols, 'timeframe': self.timeframe_combo.currentText(), 'poll_seconds': self.poll_spin.value(), 'sound_enabled': self.sound_check.isChecked(), 'voice_enabled': self.voice_check.isChecked(), 'move_threshold_pct': self.threshold_spin.value(), 'move_window_minutes': self.window_spin.value(), 'cooldown_seconds': float(self.cooldown_spin.value()), 'symbol_configs': dict(self._symbol_configs), 'quiet_enabled': self.quiet_check.isChecked(), 'quiet_start': self.quiet_start.time().toString('HH:mm'), 'quiet_end': self.quiet_end.time().toString('HH:mm'), 'min_confidence': float(self.conf_spin.value()), 'ws_enabled': self.ws_check.isChecked()}

    def set_running(self, running: 'bool') -> 'None':
        self._running = running
        self.start_button.setDisabled(running)
        self.stop_button.setDisabled(not running)
        for widget in (self.symbols_edit, self.timeframe_combo, self.poll_spin, self.ws_check):
            widget.setDisabled(running)
        if running:
            self.table.setRowCount(0)
            self._rows.clear()
            self._snapshot.clear()
            self._last_direction.clear()
            self._prev_price.clear()
            self._price_colors.clear()
            self._current = ''
            self.feed_label.setText('WS：等待连接' if self.ws_check.isChecked() else 'WS：未启用')
        else:
            self.status_label.setText('未连接')
            self.feed_label.setText('WS：已停止' if self.ws_check.isChecked() else 'WS：未启用')

    def set_stream_status(self, healthy: 'bool', message: 'str') -> 'None':
        text = message or ('WS 实时已连接' if healthy else 'WS 连接中断')
        self.feed_label.setText(text if text.startswith('WS') else f'WS：{text}')
        self.feed_label.setToolTip(text)

    def shutdown(self) -> 'None':
        self._freshness_timer.stop()
        worker = self._token_worker
        if worker is not None and worker.isRunning():
            worker.requestInterruption()
            worker.quit()
            if not worker.wait(3000):
                worker.terminate()
                worker.wait()
        self._token_worker = None
        shutdown_voice()

    def show_error(self, message: 'str') -> 'None':
        self.status_label.setText(message)

    def _threshold_text(self, symbol: 'str') -> 'str':
        config = self._config_for(symbol)
        payload = self._snapshot.get(symbol) or {}
        volatility = payload.get('volatility') or {}
        value = float(volatility.get('threshold_pct') or config['threshold_pct'])
        adaptive = bool(volatility.get('adaptive', config.get('adaptive', True)))
        line = f'{value:.2f}%' + (' *' if adaptive else '')
        if not config.get('sound', True):
            line += ' 静'
        move = volatility.get('current_move') or {}
        if move:
            pct = float(move.get('pct') or 0.0) * 100
            arrow = '↑' if pct >= 0 else '↓'
            return f'{line}\n当前 {pct:+.2f}%{arrow}'
        return f'{line}\n当前 —'

    def _configure_symbol(self, row: 'int', _column: 'int') -> 'None':
        item = self.table.item(row, _COL_SYMBOL)
        if item is None:
            return
        symbol = item.data(Qt.ItemDataRole.UserRole) or item.text()
        dialog = SymbolConfigDialog(symbol, self._symbol_configs.get(symbol) or {}, self._default_config(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._symbol_configs[symbol] = dialog.result_config()
        self.table.item(row, _COL_THRESHOLD).setText(self._threshold_text(symbol))
        self.table.item(row, _COL_THRESHOLD).setToolTip('带 * 表示按 ATR 自适应；显示“静”表示该品种不播放声音。双击本行可修改。')
        self.configs_changed.emit(dict(self._symbol_configs))
        self.status_label.setText(f'{symbol} 预警设置已保存' + ('；已立即生效' if self._running else ''))

    def show_volatility_alert(self, info: 'dict') -> 'None':
        items = info.get('items') or [info]
        stamp = datetime.now().strftime('%H:%M:%S')
        for item in items:
            symbol = item.get('symbol')
            if symbol:
                item = dict(item)
                item['_seen'] = stamp
                self._last_alerts[symbol] = item
        if self.sound_check.isChecked() and info.get('sound', True) and not info.get('quiet'):
            play_alert()
            if self.voice_check.isChecked():
                texts = [text for text in (_alert_voice_text(item) for item in items) if text]
                if texts:
                    speak(('预警，' + '；'.join(texts[:2])) if len(texts) > 1 else texts[0])
        self.vol_label.setText(f"预警：{info.get('message', '')}{'（免打扰，仅记录）' if info.get('quiet') else ''}")
        for item in reversed(items):
            category = item.get('category')
            prefix = {'proximity': '【临近】', 'squeeze': '【压缩】', 'volume': '【量价·观察】', 'channel': '【通道】'}.get(category, '【波动】')
            if item.get('quiet'):
                prefix = prefix.replace('】', '·免打扰】')
            elif not item.get('actionable', True) and category != 'volume':
                prefix = prefix.replace('】', '·观察】')
            self.signal_log.insertItem(0, f"{stamp}  {prefix}{item.get('message', '')}")
        while self.signal_log.count() > 80:
            self.signal_log.takeItem(self.signal_log.count() - 1)
        if self._current in self._last_alerts:
            self._refresh_alert_panel(self._current)

    def _append_log(self, text: 'str') -> 'None':
        stamp = datetime.now().strftime('%H:%M:%S')
        self.signal_log.insertItem(0, f'{stamp}  {text}')
        while self.signal_log.count() > 80:
            self.signal_log.takeItem(self.signal_log.count() - 1)

    def show_snapshot(self, results: 'dict') -> 'None':
        for symbol, payload in results.items():
            self._snapshot[symbol] = payload
            prediction = payload['prediction']
            row = self._rows.get(symbol)
            if row is None:
                row = self.table.rowCount()
                self.table.insertRow(row)
                self._rows[symbol] = row
                for column in range(len(_TABLE_HEADERS)):
                    item = QTableWidgetItem('')
                    numeric = column in tuple(_COL_FORECAST.values()) + (_COL_PRICE, _COL_CONFIRM, _COL_THRESHOLD, _COL_CONFIDENCE)
                    if numeric:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
                    elif column in (_COL_DIRECTION, _COL_STRUCTURE):
                        item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter)
                    else:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                    if column == _COL_PRICE:
                        font = QFont('Consolas', 13)
                        font.setBold(True)
                        item.setFont(font)
                        item.setBackground(QColor('#162b46'))
                    elif column in (_COL_DIRECTION, _COL_CONFIDENCE):
                        font = item.font()
                        font.setBold(True)
                        item.setFont(font)
                    elif column == _COL_SYMBOL:
                        font = QFont('Microsoft YaHei UI', 10)
                        font.setBold(True)
                        item.setFont(font)
                    elif column in tuple(_COL_FORECAST.values()):
                        item.setFont(QFont('Consolas', 9))
                    elif column in (_COL_CONFIRM, _COL_THRESHOLD):
                        item.setFont(QFont('Consolas', 10))
                    self.table.setItem(row, column, item)
            symbol_item = self.table.item(row, _COL_SYMBOL)
            symbol_item.setText(symbol.split(':')[-1] if ':' in symbol else symbol)
            symbol_item.setData(Qt.ItemDataRole.UserRole, symbol)
            symbol_item.setToolTip(symbol)
            live_price = payload.get('last_price')
            display_price = float(live_price) if live_price else prediction.price
            self.table.item(row, _COL_PRICE).setText(format_price(display_price))
            previous = self._prev_price.get(symbol)
            previous_color = self._price_colors.get(symbol)
            if previous is not None and display_price != previous:
                color = '#22c55e' if display_price > previous else '#ef4444'
            elif previous_color:
                # 价格暂时没变时保留上一次涨跌颜色，避免颜色来回闪成白色。
                color = previous_color
            else:
                color = '#f8fafc'
            self._prev_price[symbol] = display_price
            self._price_colors[symbol] = color
            self.table.item(row, _COL_PRICE).setForeground(QColor(color))
            self.table.item(row, _COL_PRICE).setToolTip(f'实时价 {format_price(display_price)}；方向确认价（已收盘）{format_price(prediction.price)}')
            confirm_item = self.table.item(row, _COL_CONFIRM)
            if prediction.direction == Direction.NEUTRAL or getattr(prediction, 'tentative', False):
                confirm_item.setText('—')
                confirm_item.setToolTip('当前没有已确认方向，暂无方向确认价')
            else:
                confirm_item.setText(format_price(prediction.price))
                confirm_item.setToolTip(f'方向确认价：确认 K 线收盘 {format_price(prediction.price)}')
            projections = payload.get('projections') or {}
            for minutes, column in _COL_FORECAST.items():
                self._fill_forecast_cell(self.table.item(row, column), minutes, projections.get(minutes))
            self.table.item(row, _COL_DIRECTION).setText(_direction_text(prediction))
            self.table.item(row, _COL_DIRECTION).setForeground(QColor(_direction_color(prediction)))
            if getattr(prediction, 'tentative', False):
                tip = f"未确认倾向；等待 {prediction.timeframe} 收盘突破 {format_price(prediction.watch_high)} 后回踩不破（转多），或跌破 {format_price(prediction.watch_low)} 后反抽不过（转空）再确认"
            elif prediction.direction == Direction.NEUTRAL:
                tip = f"多周期分歧、暂无方向；观察区间 {format_price(prediction.watch_low)} ~ {format_price(prediction.watch_high)}"
            else:
                tip = '突破回踩已确认，方向信号成立'
            self.table.item(row, _COL_DIRECTION).setToolTip(tip)
            self.table.item(row, _COL_CONFIDENCE).setText(confidence_text(prediction.confidence))
            self.table.item(row, _COL_CONFIDENCE).setToolTip(_confidence_tooltip(prediction))
            self.table.item(row, _COL_THRESHOLD).setText(self._threshold_text(symbol))
            self.table.item(row, _COL_THRESHOLD).setToolTip('带 * 表示按 ATR 自适应；显示“静”表示该品种不播放声音。双击本行可修改。')
            bullish = sum(1 for item in prediction.reads if item.trend > 0)
            bearish = sum(1 for item in prediction.reads if item.trend < 0)
            self.table.item(row, _COL_STRUCTURE).setText(f'多{bullish}/空{bearish}')
            self._apply_row_state(symbol, row)
            direction = prediction.direction
            if direction == Direction.NEUTRAL:
                self._last_direction[symbol] = None
            elif getattr(prediction, 'tentative', False):
                pass
            elif direction != self._last_direction.get(symbol):
                self._last_direction[symbol] = direction
                if prediction.confidence >= self.conf_spin.value():
                    label = '偏多' if direction == Direction.LONG else '偏空'
                    self._append_log(f'【预判】{symbol.split(":")[-1]} {label} 置信 {confidence_text(prediction.confidence)} 价格 {format_price(prediction.price)} {prediction.stance}')
                    if self.voice_check.isChecked():
                        speak(f"{_speak_name(symbol)}方向确认，看{'涨' if direction == Direction.LONG else '跌'}，置信度 {prediction.confidence:.1f}%")
        for symbol in self._rows:
            if symbol not in results:
                payload = self._snapshot.get(symbol)
                if payload is not None:
                    payload['stale'] = True
                    self._apply_row_state(symbol)
        if not self._current and self._snapshot:
            self._current = next(iter(self._snapshot))
            self.table.selectRow(self._rows[self._current])
        elif self._current in self._snapshot:
            self._render(self._current)

    def _selection_changed(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        row = rows[0].row()
        symbol = self.table.item(row, _COL_SYMBOL).data(Qt.ItemDataRole.UserRole) or self.table.item(row, _COL_SYMBOL).text()
        if symbol and symbol in self._snapshot:
            self._current = symbol
            self._render(symbol)

    def _bar_time_text(self, timestamp, timeframe: 'str | None' = None) -> 'str':
        if not timestamp:
            return '—'
        moment = datetime.fromtimestamp(float(timestamp) / 1000.0)
        if (timeframe or self.timeframe_combo.currentText()) == '1d':
            return moment.strftime('%m-%d')
        return moment.strftime('%H:%M')

    def _refresh_freshness(self) -> 'None':
        if not self._rows:
            return
        for symbol, row in self._rows.items():
            self._apply_row_state(symbol, row)

    def _apply_row_state(self, symbol: 'str', row: 'int | None' = None) -> None:
        row = self._rows.get(symbol) if row is None else row
        payload = self._snapshot.get(symbol) or {}
        if row is None:
            return
        stale = bool(payload.get('stale')) or self._stale
        received = int(payload.get('received_at') or 0)
        if received and now_ms() - received > max(15000, int(self.poll_spin.value() * 3000)):
            stale = True
        prediction = payload.get('prediction')
        timeframe = getattr(prediction, 'timeframe', '') or self.timeframe_combo.currentText()
        period_ms = _TIMEFRAME_SECONDS.get(timeframe, 900) * 1000
        last_bar = int(payload.get('last_bar_time') or 0)
        if last_bar and now_ms() - last_bar > 2 * period_ms:
            stale = True
        price_item = self.table.item(row, _COL_PRICE)
        if price_item is not None:
            if stale:
                price_item.setForeground(QColor('#94a3b8'))
            else:
                price_item.setForeground(QColor(self._price_colors.get(symbol, '#f8fafc')))
        projections = payload.get('projections') or {}
        for minutes, column in _COL_FORECAST.items():
            item = self.table.item(row, column)
            if item is None:
                continue
            if stale:
                item.setForeground(QColor('#64748b'))
            else:
                self._fill_forecast_cell(item, minutes, projections.get(minutes))
        data_item = self.table.item(row, _COL_DATA)
        if data_item is None:
            return
        last_bar = payload.get('last_bar_time') or 0
        signal_bar = payload.get('signal_bar_time') or 0
        stream = payload.get('stream') or {}
        tick = payload.get('tick') or {}
        text = self._bar_time_text(last_bar, timeframe) + (' · WS' if stream.get('fresh') else '') + (' · 停滞' if stale else '')
        data_item.setText(text)
        full_last = datetime.fromtimestamp(float(last_bar) / 1000.0).strftime('%Y-%m-%d %H:%M') if last_bar else '—'
        full_signal = datetime.fromtimestamp(float(signal_bar) / 1000.0).strftime('%Y-%m-%d %H:%M') if signal_bar else '—'
        tick_note = ''
        if tick.get('price'):
            tick_ts = int(tick.get('ts') or 0)
            age = max(0.0, (now_ms() - tick_ts) / 1000.0) if tick_ts else 0.0
            tick_note = f'\nWS 最新价：{format_price(float(tick.get("price")))}（{age:.1f} 秒前）'
        data_item.setToolTip(f'最后一根 K 线：{full_last}\n确认 K 线：{full_signal}\n状态：{"数据停滞或连接中断" if stale else "正常更新"}{tick_note}')
        data_item.setForeground(QColor('#ef4444') if stale else QColor('#94a3b8'))

    def _fill_forecast_cell(self, item: 'QTableWidgetItem | None', minutes: 'int', data: 'dict | None') -> None:
        if item is None:
            return
        if not data or data.get('status') != 'ok':
            reason = (data or {}).get('reason') or '样本不足或环境不适合，暂不预测'
            item.setText('—\n暂不预测')
            item.setForeground(QColor('#64748b'))
            item.setToolTip(f'{_horizon_label(minutes)}：{reason}')
            return
        price = float(data.get('price') or 0.0)
        if price <= 0:
            item.setText('—\n暂不预测')
            item.setForeground(QColor('#64748b'))
            item.setToolTip('价格数据异常，暂不预测')
            return
        prob = float(data.get('prob_up') or 0.0)
        range_only = bool(data.get('range_only'))
        weak = bool(data.get('weak_direction'))
        low = float(data.get('low') or 0.0)
        high = float(data.get('high') or 0.0)
        anchor = float(data.get('anchor') or price)
        source = '同形态样本' if data.get('source') == 'group' else '全样本（同形态样本不足）'
        degraded = bool(data.get('degraded'))
        drift_note = '\n模型漂移：近50条误差明显上升，概率已向 50% 收缩' if degraded else ''
        if degraded:
            color = '#d6a15f'
        elif range_only or weak:
            color = '#94a3b8'
        else:
            color = _FORECAST_CELL_COLOR
        item.setForeground(QColor(color))
        if range_only:
            item.setText(f'{_forecast_price(low)}\n~ {_forecast_price(high)}')
            item.setToolTip(f"{_horizon_label(minutes)}后 90% 概率区间 {_forecast_price(low)} ~ {_forecast_price(high)}\n24小时只给区间，不提供中位价或方向概率 · {source} {int(data.get('samples') or 0)} 条{drift_note}\n经验分布预测，不是承诺价")
            return
        if weak and _direction_uncertain(prob):
            second = '震荡/方向不明'
        elif weak:
            second = '震荡'
        elif prob >= 0.5:
            second = f'{round_percent(prob, from_fraction=True):.1f}%↑'
        else:
            second = f'{round_percent(1.0 - prob, from_fraction=True):.1f}%↓'
        if degraded:
            second += '·漂'
        item.setText(f'{_forecast_price(price)}\n{second}')
        if _direction_uncertain(prob):
            probability_note = '上涨概率处于 45.0%–55.0%，震荡/方向不明'
        elif weak:
            probability_note = f'方向概率 {round_percent(prob, from_fraction=True):.1f}%，不足 60%，按震荡对待'
        else:
            probability_note = f'上涨概率 {round_percent(prob, from_fraction=True):.1f}%'
        item.setToolTip(f"{_horizon_label(minutes)}后预测中位价 {_forecast_price(price)}\n较现价 {_forecast_delta(price - anchor, anchor)}\n90% 概率区间 {_forecast_price(low)} ~ {_forecast_price(high)}\n{probability_note} · {source} {int(data.get('samples') or 0)} 条{drift_note}\n经验分布预测，不是承诺价")

    def set_stale(self, stale: 'bool') -> 'None':
        self._stale = stale
        for symbol, row in self._rows.items():
            self._apply_row_state(symbol, row)

    def set_channel_params(self, values: 'dict') -> 'None':
        '''同步 ATR 通道参数到图表，变化后立即重绘。'''
        self.chart.set_channel_params(values)

    @staticmethod
    def _category_advice(item: 'dict') -> 'str':
        category = item.get('category')
        direction = item.get('direction')
        if category == 'proximity':
            if direction == 'up':
                return '不追多；等突破并回踩不破再顺势，或受阻回落再考虑做空，止损放阻力上方 0.3 ATR。'
            return '不追空；等跌破并反抽不过再顺势，或支撑企稳再考虑做多，止损放支撑下方 0.3 ATR。'
        if category == 'squeeze':
            return '方向未定，等突破后回踩/反抽确认再介入；区间中间不开仓，仓位减半。'
        if category == 'volume':
            return '量价背离，不追单；等量能恢复或结构确认后再参与。'
        try:
            change = abs(float(item.get('change_pct') or 0.0)) * 100.0
        except (TypeError, ValueError):
            change = 0.0
        if direction == 'up':
            return f'已上涨 {change:.2f}%；顺势单只在回踩不破时补，跌破起涨点先减仓。'
        return f'已下跌 {change:.2f}%；不抄底，等止跌并站回关键位再考虑，反弹不过高点先减仓。'

    def _alert_panel_html(self, symbol: 'str', payload: 'dict') -> 'str':
        '''把最近预警、临近/压缩状态和实时涨跌整理成可执行建议。'''
        lines: 'list[str]' = []
        prediction = payload.get('prediction')
        proximity = payload.get('proximity') or {}
        volatility = payload.get('volatility') or {}
        last = self._last_alerts.get(symbol)
        touch = proximity.get('touch') or {}
        if last:
            message = str(last.get('message') or '').split('；最新K线开盘至今')[0]
            if len(message) > 150:
                message = message[:150] + '…'
            lines.append(f"<b>最近预警</b> {last.get('_seen') or ''}<br/>{_escape_html(message)}")
            advice = self._category_advice(last)
            if advice:
                lines.append('<b style="color:#fbbf24">建议：</b>' + advice)
        elif proximity.get('near_up'):
            lines.append(f"价格接近阻力 {format_price(prediction.resistance)}，未来10分钟触及概率 {float(touch.get('up_prob') or 0):.0%}")
            lines.append('<b style="color:#fbbf24">建议：</b>不追多；等突破并回踩不破再顺势，或受阻回落再考虑做空，止损放阻力上方 0.3 ATR。')
        elif proximity.get('near_down'):
            lines.append(f"价格接近支撑 {format_price(prediction.support)}，未来10分钟触及概率 {float(touch.get('down_prob') or 0):.0%}")
            lines.append('<b style="color:#fbbf24">建议：</b>不追空；等跌破并反抽不过再顺势，或支撑企稳再考虑做多，止损放支撑下方 0.3 ATR。')
        squeeze = proximity.get('squeeze') or {}
        if squeeze.get('squeezed') and not (last and last.get('category') == 'squeeze'):
            lines.append(f"波动压缩：布林带宽处于近120根最低 {float(squeeze.get('percentile') or 0):.0%} 分位，连续 {int(squeeze.get('bars') or 0)} 根")
            lines.append('<b style="color:#fbbf24">建议：</b>等突破方向确认后回踩/反抽介入，不在区间中间开仓，仓位减半。')
        move = volatility.get('current_move') or {}
        threshold = float(volatility.get('threshold_pct') or 0.0)
        if move:
            pct = float(move.get('pct') or 0.0) * 100.0
            if threshold > 0 and abs(pct) >= threshold * 0.8:
                verb = '上涨' if pct >= 0 else '下跌'
                lines.append(f"当前 {int(volatility.get('window_minutes') or 0)} 分钟{verb} {abs(pct):.2f}%，触发线 {threshold:.2f}%")
                if pct >= 0:
                    lines.append('<b style="color:#fbbf24">建议：</b>已接近/触发上涨提醒；方向确认可顺势但别追高，回踩不破再补，跌破起涨点减仓。')
                else:
                    lines.append('<b style="color:#fbbf24">建议：</b>已接近/触发下跌提醒；不抄底，等止跌站回关键位再考虑，反弹不过高点减仓。')
        degraded = (payload.get('model_health') or {}).get('degraded') or []
        if degraded:
            lines.append('模型提示：' + '、'.join(_horizon_label(int(item)) for item in degraded) + '近期误差上升，概率已向 50% 收缩。')
        if not lines:
            lines.append(f'当前预判：{_direction_text(prediction)}。暂无触发的预警；保持观望，等待突破回踩确认。')
        latency = payload.get('latency') or {}
        bar_age = float(latency.get('bar_age_ms') or 0.0) / 1000.0
        tick_age = float(latency.get('tick_age_ms') or 0.0) / 1000.0
        data_note = f'最新K线开盘至今 {bar_age:.0f}s' + (f' / 盘口延迟 {tick_age:.1f}s' if tick_age else '')
        lines.append(f'<span style="color:#94a3b8">{data_note}；经验统计预判，不构成投资建议</span>')
        return '<br/>'.join(lines)

    def _refresh_alert_panel(self, symbol: 'str') -> 'None':
        payload = self._snapshot.get(symbol)
        if not payload:
            return
        self.alert_advice_label.setText(self._alert_panel_html(symbol, payload))
        proximity = payload.get('proximity') or {}
        volatility = payload.get('volatility') or {}
        move = volatility.get('current_move') or {}
        threshold = float(volatility.get('threshold_pct') or 0.0)
        urgent = symbol in self._last_alerts or bool(proximity.get('near_up') or proximity.get('near_down') or (proximity.get('squeeze') or {}).get('squeezed')) or (move and threshold > 0 and abs(float(move.get('pct') or 0.0) * 100.0) >= threshold * 0.8)
        self.alert_advice_label.setStyleSheet('color: #fbbf24;' if urgent else 'color: #cbd5e1;')

    def _drawing_scope(self) -> 'tuple[str, str] | None':
        payload = self._snapshot.get(self._current) or {}
        prediction = payload.get('prediction')
        if prediction is None:
            return None
        return (str(prediction.symbol), str(prediction.timeframe))

    def _toggle_draw_mode(self, mode: 'str', checked: 'bool') -> 'None':
        for key, button in self._draw_buttons.items():
            if key != mode:
                button.setChecked(False)
        if checked and self.hide_check.isChecked():
            self.hide_check.setChecked(False)
        self.chart.set_draw_mode(mode if checked else None)

    def _toggle_drawings_visible(self, checked: 'bool') -> 'None':
        self.chart.set_drawings_visible(not checked)

    def _shortcut_toggle_drawings(self) -> 'None':
        self.hide_check.setChecked(not self.hide_check.isChecked())

    def _drawing_updated(self, drawing_id: 'int', payload: 'dict') -> 'None':
        if self.store is None or not drawing_id:
            return
        self.store.update_chart_drawing(int(drawing_id), payload)
        self._reload_drawings()

    def _drawing_created(self, kind: 'str', payload: 'dict') -> 'None':
        scope = self._drawing_scope()
        if self.store is None or scope is None:
            return
        self.store.save_chart_drawing(scope[0], scope[1], kind, payload)
        self._reload_drawings()

    def _drawing_removed(self, drawing_id: 'int') -> 'None':
        if self.store is None or not drawing_id:
            return
        self.store.delete_chart_drawing(int(drawing_id))
        self._reload_drawings()

    def _reload_drawings(self) -> 'None':
        scope = self._drawing_scope()
        if self.store is None or scope is None:
            self.chart.set_drawings([])
            return
        self.chart.set_drawings(self.store.chart_drawings(scope[0], scope[1]))

    def _clear_drawings(self) -> 'None':
        scope = self._drawing_scope()
        if self.store is None or scope is None:
            return
        self.store.clear_chart_drawings(scope[0], scope[1])
        self.chart.set_drawings([])

    def _toggle_chart_popup(self) -> 'None':
        if self._chart_popup is not None and self._chart_popup.isVisible():
            self._chart_popup.raise_()
            self._chart_popup.activateWindow()
            return
        self._chart_popup = ChartPopupWindow(self)
        # 放大窗口的状态切换交由主图统一处理，保证状态单一来源
        self._chart_popup.channel_toggled.connect(lambda on: self.channel_check.setChecked(on))
        self._chart_popup.snap_toggled.connect(lambda on: self.snap_check.setChecked(on))
        self._chart_popup.drawings_hidden_toggled.connect(lambda hidden: self.hide_check.setChecked(hidden))
        self._chart_popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._chart_popup.destroyed.connect(self._on_popup_destroyed)
        # 打开即同步主图当前状态（不依赖行情数据是否已渲染）
        self._chart_popup.sync_state(self.chart._channels_enabled, self.chart._snap_enabled, self.hide_check.isChecked())
        self._chart_popup.showMaximized()
        self._sync_popup_chart()

    def _on_popup_destroyed(self, *_args) -> 'None':
        self._chart_popup = None

    def _sync_popup_chart(self) -> 'None':
        popup = self._chart_popup
        # 仅以引用是否存在判断：popup 销毁时 _on_popup_destroyed 会把引用置 None。
        # 不依赖 isVisible()，避免在离屏/最小化等状态下误跳过同步。
        if popup is None:
            return
        # 状态同步不依赖行情数据，先执行；数据仅在已渲染时刷新图表
        popup.sync_state(self.chart._channels_enabled, self.chart._snap_enabled, self.hide_check.isChecked())
        args = self.chart._last_render
        if not args:
            return
        popup.chart.update_market(*args)

    def _render(self, symbol: 'str') -> 'None':
        payload = self._snapshot.get(symbol)
        if not payload:
            return
        prediction: 'Prediction' = payload['prediction']
        frames = payload['frames']
        frame = frames.get(prediction.timeframe)
        projections = payload.get('projections') or {}
        model_health = payload.get('model_health') or {}
        proximity = payload.get('proximity') or {}
        tick = payload.get('tick') or {}
        live_price = payload.get('last_price')
        display_price = float(live_price) if live_price else prediction.price
        estimated_support_state = _estimated_level_state(prediction.estimated_support, prediction.estimated_support_status, 'support', display_price)
        estimated_resistance_state = _estimated_level_state(prediction.estimated_resistance, prediction.estimated_resistance_status, 'resistance', display_price)
        estimated_support_text = _estimated_level_text(prediction.estimated_support, estimated_support_state)
        estimated_resistance_text = _estimated_level_text(prediction.estimated_resistance, estimated_resistance_state)
        if frame is not None and not frame.empty:
            self.chart.update_market(
                frame,
                AITRADE_TIMEFRAMES[prediction.timeframe],
                None,
                projections,
                display_price,
                levels={
                    'support': prediction.support,
                    'resistance': prediction.resistance,
                    'estimated_support': prediction.estimated_support,
                    'estimated_resistance': prediction.estimated_resistance,
                    'estimated_support_status': estimated_support_state,
                    'estimated_resistance_status': estimated_resistance_state,
                },
            )
            self._sync_popup_chart()
        drawing_scope = (str(prediction.symbol), str(prediction.timeframe))
        if drawing_scope != self._drawing_key:
            self._drawing_key = drawing_scope
            self.chart.reset_view()
            self._reload_drawings()
        price_color = self._price_colors.get(symbol, '#f8fafc')
        if payload.get('stale') or self._stale:
            price_color = '#94a3b8'
        arrow = ' ↑' if price_color == '#22c55e' else ' ↓' if price_color == '#ef4444' else ''
        self.price_card.value.setText(f'{format_price(display_price)}{arrow}')
        self.price_card.value.setStyleSheet(f'color: {price_color};')
        self.price_card.value.setToolTip(f'实时价；上涨绿、下跌红；方向确认价（已收盘 K 线）{format_price(prediction.price)}')
        self.direction_card.value.setText(_direction_card_html(prediction, projections, model_health))
        self.direction_card.value.setStyleSheet('')
        if getattr(prediction, 'tentative', False):
            self.direction_card.value.setToolTip(f'未确认倾向；等待 {prediction.timeframe} 收盘突破 {format_price(prediction.watch_high)} 后回踩不破（转多），或跌破 {format_price(prediction.watch_low)} 后反抽不过（转空）再确认')
        elif prediction.direction == Direction.NEUTRAL:
            self.direction_card.value.setToolTip(f'多周期分歧、暂无方向；观察区间 {format_price(prediction.watch_low)} ~ {format_price(prediction.watch_high)}')
        else:
            self.direction_card.value.setToolTip('突破回踩已确认，方向信号成立')
        self.confidence_card.value.setText(confidence_text(prediction.confidence))
        self.confidence_card.value.setToolTip(_confidence_tooltip(prediction))
        self.atr_card.value.setText(f'{format_price(prediction.atr)} / {prediction.atr_pct:.2%}')
        formal_support = _level_value_html(format_price(prediction.support), 'support')
        formal_resistance = _level_value_html(format_price(prediction.resistance), 'resistance')
        estimated_support = _level_value_html(estimated_support_text, 'support', estimated=True, state=estimated_support_state)
        estimated_resistance = _level_value_html(estimated_resistance_text, 'resistance', estimated=True, state=estimated_resistance_state)
        self.levels_card.value.setTextFormat(Qt.TextFormat.RichText)
        self.levels_card.value.setText(f'正式：{formal_support} / {formal_resistance}<br/>预估：{estimated_support} / {estimated_resistance}')
        status_labels = {'pending': '待确认', 'crossed': '实时价已穿越', 'confirmed': '已转正式位', 'missing': '暂无'}
        self.levels_card.value.setToolTip(f'正式位：支撑 {format_price(prediction.support)} ｜ 阻力 {format_price(prediction.resistance)}\n预估位：支撑 {estimated_support_text}（{status_labels[estimated_support_state]}）｜ 阻力 {estimated_resistance_text}（{status_labels[estimated_resistance_state]}）\n预估综合近3根摆动点、前一日高低、0.15 ATR缓冲与整数关口，只是候选参考，不承诺固定提前时间。实时价穿越会单独标记；只有预估值与已确认结构位在0.05 ATR内一致，才将原预估值转为正式位。')
        lines = []
        for read in prediction.reads:
            arrow = '▲' if read.trend > 0 else '▼' if read.trend < 0 else '—'
            lines.append(f'{read.timeframe:>3s}  {arrow} {read.structure_label}   RSI {read.rsi:.1f}   ATR {read.atr_pct:.2%}   近10根 {read.change_pct:+.2%}')
        self.structure_label.setText('\n'.join(lines))
        self.structure_label.setMinimumHeight(max(60, 20 * len(lines)))
        calibration = f'校准样本 {prediction.bucket_samples}（已校准）' if prediction.calibrated else f'校准样本 {prediction.bucket_samples}/30'
        self.stance_label.setText(f'{symbol} 建议：{prediction.stance}\n行情结构：{_REGIME_LABELS.get(prediction.regime, prediction.regime)} ｜ 位置：{_LOCATION_LABELS.get(prediction.location, prediction.location)} ｜ 规则档位：{_STRENGTH_LABELS.get(prediction.strength, prediction.strength)} ｜ {calibration}')
        self.stance_label.setStyleSheet(f'color: {_direction_color(prediction)};')
        advice_lines = [f'{index}. {item}' for index, item in enumerate(prediction.advice, start=1)]
        advice_lines.extend(['', '风险提示：'] + [f'· {item}' for item in prediction.warnings])
        self.advice_view.setPlainText('\n'.join(advice_lines))
        self.reasons_view.setPlainText('\n'.join(f'· {item}' for item in prediction.reasons + ['', f'预判得分 {prediction.score:+.3f}']))
        forecast_lines = []
        for minutes in _FORECAST_HORIZONS:
            item = projections.get(minutes)
            if isinstance(item, dict) and item.get('status') == 'ok':
                fallback = item.get('fallback_timeframe')
                suffix = '*' if fallback else ''
                price = float(item.get('price') or 0)
                prob = float(item.get('prob_up') or 0)
                if item.get('range_only'):
                    low = float(item.get('low') or 0)
                    high = float(item.get('high') or 0)
                    forecast_lines.append(f"{_short_horizon(minutes)} {format_price(low)}~{format_price(high)}{suffix}（方向不确定）")
                elif item.get('weak_direction') and _direction_uncertain(prob):
                    forecast_lines.append(f"{_short_horizon(minutes)} {format_price(price)}{suffix}（震荡/方向不明）")
                elif item.get('weak_direction'):
                    forecast_lines.append(f"{_short_horizon(minutes)} {format_price(price)}{suffix}（震荡）")
                else:
                    label = '涨' if prob >= 0.5 else '跌'
                    shown = prob if prob >= 0.5 else 1.0 - prob
                    shown_percent = round_percent(shown, from_fraction=True)
                    forecast_lines.append(f"{_short_horizon(minutes)} {format_price(price)}{suffix}（{shown_percent:.1f}%{label}）")
        meta = projections.get('_meta') or {}
        if forecast_lines:
            chunks = [' ｜ '.join(forecast_lines[index:index + 4]) for index in range(0, len(forecast_lines), 4)]
            forecast_text = '预测（经验分布 + 90% 区间，* 为主周期聚合）：\n' + '\n'.join(chunks)
        else:
            forecast_text = '预测：' + (str(meta.get('note') or '等待样本'))
        watch_lines = [
            f'正式位：支撑 {format_price(prediction.support)} ｜ 阻力 {format_price(prediction.resistance)}',
            f"预估位：支撑 {estimated_support_text}（{status_labels[estimated_support_state]}）｜ 阻力 {estimated_resistance_text}（{status_labels[estimated_resistance_state]}）",
            f'预期波动区间（±1.5 ATR）：{format_price(prediction.target_low)} ~ {format_price(prediction.target_high)}',
        ]
        channel_html = _channel_summary_html(payload.get('channel_summary'))
        self.channel_label.setVisible(bool(channel_html))
        self.channel_label.setText('ATR通道：' + channel_html if channel_html else '')
        watch_lines.append(forecast_text)
        touch = proximity.get('touch') or {}
        if touch.get('status') == 'ok':
            up_dist = float(proximity.get('up_distance') or 0.0)
            down_dist = float(proximity.get('down_distance') or 0.0)
            watch_lines.append(f"临近监测：距阻力 {up_dist:.2%}（10分钟触及 {float(touch.get('up_prob') or 0):.0%}）｜ 距支撑 {down_dist:.2%}（触及 {float(touch.get('down_prob') or 0):.0%}）")
        squeeze = proximity.get('squeeze') or {}
        if squeeze.get('squeezed'):
            watch_lines.append(f"波动压缩：带宽处于近120根最低 {float(squeeze.get('percentile') or 0):.0%} 分位，连续 {int(squeeze.get('bars') or 0)} 根，注意扩张")
        book = proximity.get('book') or {}
        if tick.get('price') and book.get('bid') and book.get('ask'):
            bid_volume = float(book.get('bid_volume') or 0.0)
            ask_volume = float(book.get('ask_volume') or 0.0)
            total_volume = bid_volume + ask_volume
            share = bid_volume / total_volume if total_volume > 0 else 0.5
            watch_lines.append(f"盘口：买一 {format_price(float(book['bid']))} / 卖一 {format_price(float(book['ask']))} · 价差 {float(book.get('spread_bps') or 0):.2f}bp · 买盘占比 {share:.0%} · 失衡连续 {int(book.get('imbalance_streak') or 0)} 次")
            tick_ts = int(tick.get('ts') or 0)
            age = max(0.0, (now_ms() - tick_ts) / 1000.0) if tick_ts else 0.0
            watch_lines.append(f"WS 实时 {format_price(float(tick.get('price')))}（{age:.1f}s）· 10秒主动买 {_compact_amount(float(tick.get('buy_flow') or 0))} / 卖 {_compact_amount(float(tick.get('sell_flow') or 0))}")
        degraded = model_health.get('degraded') or []
        if degraded:
            watch_lines.append('模型提示：' + '、'.join(_horizon_label(int(item)) for item in degraded) + '近期误差上升，概率已向 50% 收缩')
        self.levels_label.setText('\n'.join(watch_lines))
        self.levels_label.setMinimumHeight(80 + 18 * max(0, len(watch_lines) - 3))
        self._refresh_alert_panel(symbol)
        self.status_label.setText(f'{symbol} · {prediction.timeframe} · 共 {len(self._snapshot)} 个品种')
