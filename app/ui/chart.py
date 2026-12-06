import math
from datetime import UTC, datetime
import math
import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPicture
from PySide6.QtWidgets import QCheckBox, QGraphicsRectItem, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget
from pyqtgraph import GraphicsObject
from app.analysis.atr_channels import compute_channels, levels_from_params, normalize_params
from app.analysis.indicators import atr, ema
from app.core.formatting import format_price
from app.core.models import Alert, Direction

pg.setConfigOptions(antialias=True, background='#0b1220', foreground='#94a3b8')

_UP_COLOR = '#22c55e'
_DOWN_COLOR = '#ef4444'
_UP_BORDER = '#15803d'
_DOWN_BORDER = '#b91c1c'
_MUTED_COLOR = '#94a3b8'
_GRID_COLOR = '#1e293b'
_CROSS_COLOR = QColor(148, 163, 184, 170)
_LABEL_BG = QColor(30, 41, 59, 238)
_LABEL_BORDER = QColor(71, 85, 105)
_CARD_BG = QColor(15, 23, 42, 232)
_CARD_BORDER = QColor(51, 65, 85)
_ACCENT = '#3b82f6'
_DRAW_COLOR = '#eab308'
_DRAW_MODES = ('trend', 'horizontal', 'rect')
_CHANNEL_FILL_KEYS = {'激进': 'fill1', '保守': 'fill2', '大级别': 'fill3'}


def _segment_distance(point: 'QPointF', start: 'QPointF', end: 'QPointF') -> 'float':
    '''点到线段的最短距离，用于判断是否点击到趋势线。'''
    dx = end.x() - start.x()
    dy = end.y() - start.y()
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-9:
        return math.hypot(point.x() - start.x(), point.y() - start.y())
    t = ((point.x() - start.x()) * dx + (point.y() - start.y()) * dy) / length_sq
    t = max(0.0, min(1.0, t))
    return math.hypot(point.x() - (start.x() + t * dx), point.y() - (start.y() + t * dy))


# Unix 秒级时间戳的合法显示区间（年 2000 ~ 年 2100）。
_TS_MIN = 946684800.0   # 兼容历史回测数据
_TS_MAX = 4102444800.0  # 覆盖预测锥等近未来投影


def _format_ts(value, fmt: str) -> str:
    '''把 Unix 秒级时间戳格式化为本地时间字符串；越界/非法值返回空串。

    Windows 下 datetime.fromtimestamp 对超出平台合法范围的值会抛
    OSError [Errno 22]（例如毫秒未转秒、空帧生成的越界 tick、联动轴
    异常范围）。在 paintEvent / 悬停里抛出会打断整个绘制流程并弹错误框，
    这里统一降级为空标签，保证图表不崩。合法时间戳行为不变。'''
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ''
    if not math.isfinite(v) or v < _TS_MIN or v > _TS_MAX:
        return ''
    try:
        return datetime.fromtimestamp(v, UTC).astimezone().strftime(fmt)
    except (OSError, ValueError, OverflowError):
        return ''


class TimeAxis(pg.AxisItem):
    def tickStrings(self, values, scale, spacing):
        fmt = '%m-%d\n%H:%M' if spacing > 20000 else '%H:%M'
        return [_format_ts(v, fmt) for v in values]


class CandlestickItem(GraphicsObject):
    def __init__(self, frame: 'pd.DataFrame', seconds_per_bar: 'int') -> 'None':
        super().__init__()
        self.frame = frame
        self.seconds_per_bar = seconds_per_bar
        self.picture = QPicture()
        self._last_px_bucket = None
        # 先按主图默认密度生成一版；paint 时会根据实际像素宽度自适应重绘
        self._generate(12.0)

    @staticmethod
    def _bar_style(px_per_bar: 'float') -> 'tuple[float, float, float]':
        '''根据每根 K 线的像素宽度返回 (实体占比, 边框像素, 影线像素)。

        K 线越少越宽（放大查看 / 滚轮放大）时实体收窄、线条变细，避免粗笨；
        K 线密集（主图默认）时保持偏宽，保证可辨识度。'''
        px = max(float(px_per_bar), 1.0)
        t = min(1.0, max(0.0, (px - 4.0) / 28.0))  # 4px→0（密集），32px→1（放大）
        body_ratio = 0.70 - 0.28 * t              # 0.70 → 0.42
        edge_w = max(0.5, 1.4 - 0.9 * t)          # 1.4 → 0.5
        wick_w = max(0.3, 1.0 - 0.6 * t)          # 1.0 → 0.4
        return body_ratio, edge_w, wick_w

    def _generate(self, px_per_bar: 'float' = 12.0) -> 'None':
        body_ratio, edge_w, wick_w = self._bar_style(px_per_bar)
        self.picture = QPicture()
        painter = QPainter(self.picture)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        width = self.seconds_per_bar * body_ratio
        for row in self.frame.itertuples(index=False):
            timestamp = float(row.open_time) / 1000
            up = row.close >= row.open
            body = QColor(_UP_COLOR) if up else QColor(_DOWN_COLOR)
            edge = QColor(_UP_BORDER) if up else QColor(_DOWN_BORDER)
            # 影线：深色细笔，cosmetic 保证线宽不随视图缩放变粗
            wick_pen = pg.mkPen(edge, width=wick_w)
            wick_pen.setCosmetic(True)
            painter.setPen(wick_pen)
            painter.drawLine(QPointF(timestamp, float(row.low)), QPointF(timestamp, float(row.high)))
            # 实体：深色边框 + 实心填充，传统看盘观感
            edge_pen = pg.mkPen(edge, width=edge_w)
            edge_pen.setCosmetic(True)
            painter.setPen(edge_pen)
            painter.setBrush(pg.mkBrush(body))
            top = max(float(row.open), float(row.close))
            bottom = min(float(row.open), float(row.close))
            minimum = max((float(row.high) - float(row.low)) * 0.08, float(row.close) * 1e-7, 1e-9)
            height = max(top - bottom, minimum)
            center = (top + bottom) / 2.0
            painter.drawRect(QRectF(timestamp - width / 2, center - height / 2, width, height))
        painter.end()

    def paint(self, painter, *args) -> 'None':
        # 按当前每根 K 线的像素宽度自适应粗细：视图缩放/平移导致像素宽度变化时才重绘缓存
        try:
            m11 = painter.worldTransform().m11()
        except Exception:
            m11 = 0.0
        px = abs(self.seconds_per_bar * m11) if m11 else 0.0
        bucket = round(px)
        if bucket != self._last_px_bucket:
            self._last_px_bucket = bucket
            self._generate(px if px > 0 else 12.0)
        self.picture.play(painter)

    def boundingRect(self):
        if self.frame.empty:
            return QRectF()
        times = self.frame['open_time'].to_numpy(dtype=float) / 1000
        low = float(self.frame['low'].min())
        high = float(self.frame['high'].max())
        return QRectF(times.min(), low, max(1.0, times.max() - times.min() + self.seconds_per_bar), max(1e-9, high - low))


class ChartOverlay(QWidget):
    '''覆盖在图表上的轴标签与 OHLC 卡片；不接收鼠标事件，避免干扰 pyqtgraph。'''

    def __init__(self, chart: 'MarketChart', parent=None) -> 'None':
        super().__init__(parent)
        self.chart = chart
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet('background: transparent;')
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _map_point(self, scene_point: 'QPointF'):  # noqa: ANN202
        return self.chart.mapFromScene(scene_point)

    def _map_rect(self, scene_rect: 'QRectF') -> 'QRect':
        top_left = self.chart.mapFromScene(scene_rect.topLeft())
        bottom_right = self.chart.mapFromScene(scene_rect.bottomRight())
        return QRect(top_left, bottom_right)

    def paintEvent(self, event) -> 'None':
        state = self.chart.hover_state
        if not state:
            return
        plot_rect = self._map_rect(self.chart.price_plot.vb.sceneBoundingRect())
        if plot_rect.width() < 30 or plot_rect.height() < 30:
            return
        point = self._map_point(self.chart.price_plot.vb.mapViewToScene(QPointF(state['time'], state['price'])))
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)

        seconds = max(1, int(self.chart.seconds_per_bar))
        left = self._map_point(self.chart.price_plot.vb.mapViewToScene(QPointF(state['time'] - seconds * 0.36, state['price']))).x()
        right = self._map_point(self.chart.price_plot.vb.mapViewToScene(QPointF(state['time'] + seconds * 0.36, state['price']))).x()
        if right > left:
            painter.fillRect(QRectF(left, plot_rect.top(), right - left, plot_rect.height()), QColor(59, 130, 246, 16))
        volume_rect = self._map_rect(self.chart.volume_plot.vb.sceneBoundingRect())
        if volume_rect.top() >= plot_rect.bottom():
            painter.setPen(QPen(_CROSS_COLOR, 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(point.x(), plot_rect.bottom()), QPointF(point.x(), volume_rect.bottom()))

        self._draw_time_label(painter, state['stamp'], point.x())
        self._draw_price_label(painter, format_price(state['price']), plot_rect, point.y())
        self._draw_card(painter, state, plot_rect)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#e2e8f0'))
        painter.drawEllipse(point, 2.4, 2.4)
        painter.end()

    def _draw_time_label(self, painter: 'QPainter', text: 'str', center_x: 'int') -> 'None':
        font = QFont('Microsoft YaHei UI', 8)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(text) + 14
        height = 19
        x = min(max(int(center_x - width / 2), 4), max(4, self.width() - width - 4))
        y = max(2, self.height() - height - 3)
        rect = QRectF(x, y, width, height)
        painter.setPen(QPen(_LABEL_BORDER, 1))
        painter.setBrush(_LABEL_BG)
        painter.drawRoundedRect(rect, 4, 4)
        painter.setPen(QColor('#f8fafc'))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_price_label(self, painter: 'QPainter', text: 'str', plot_rect: 'QRect', center_y: 'int') -> 'None':
        font = QFont('Consolas', 9)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(text) + 16
        height = 19
        x = plot_rect.right() + 4
        if x + width > self.width() - 2:
            x = max(plot_rect.left() + 4, plot_rect.right() - width - 4)
        y = min(max(int(center_y - height / 2), plot_rect.top() + 2), max(plot_rect.top() + 2, plot_rect.bottom() - height - 2))
        rect = QRectF(x, y, width, height)
        painter.setPen(QPen(_LABEL_BORDER, 1))
        painter.setBrush(_LABEL_BG)
        painter.drawRoundedRect(rect, 4, 4)
        painter.setPen(QColor('#f8fafc'))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_card(self, painter: 'QPainter', state: 'dict', plot_rect: 'QRect') -> 'None':
        font = QFont('Microsoft YaHei UI', 9)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        lines = [
            f"开 {format_price(state['open'])}   高 {format_price(state['high'])}",
            f"低 {format_price(state['low'])}   收 {format_price(state['close'])}",
            f"量 {state['volume']:,.0f}",
        ]
        width = max(205, max(metrics.horizontalAdvance(line) for line in lines) + 22)
        width = min(width, max(150, plot_rect.width() - 16))
        height = 22 + len(lines) * 16 + 8
        x = plot_rect.left() + 8
        y = plot_rect.top() + 8
        rect = QRectF(x, y, width, height)
        painter.setPen(QPen(_CARD_BORDER, 1))
        painter.setBrush(_CARD_BG)
        painter.drawRoundedRect(rect, 7, 7)
        painter.setPen(QColor('#94a3b8'))
        painter.drawText(QRectF(x + 10, y + 4, width - 20, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, state['stamp'])
        change_text = f"{state['change']:+.2f}%"
        painter.setPen(QColor(state['color']))
        painter.drawText(QRectF(x + 10, y + 4, width - 20, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, change_text)
        painter.setPen(QColor('#e2e8f0'))
        for index, line in enumerate(lines):
            painter.drawText(QRectF(x + 10, y + 22 + index * 16, width - 20, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, line)


class MarketChart(pg.GraphicsLayoutWidget):
    drawing_created = Signal(str, dict)
    drawing_updated = Signal(int, dict)
    drawing_removed = Signal(int)
    double_clicked = Signal()

    def __init__(self, parent=None) -> 'None':
        super().__init__(parent)
        self.setBackground('#0b1220')
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        axis = TimeAxis(orientation='bottom')
        axis.setStyle(tickFont=QFont('Microsoft YaHei UI', 8), tickTextOffset=4)
        self.price_plot = self.addPlot(row=0, col=0, axisItems={'bottom': axis})
        self.price_plot.showGrid(x=True, y=True, alpha=0.08)
        self.price_plot.hideAxis('left')
        self.price_plot.hideAxis('bottom')
        self.price_plot.showAxis('right')
        self.price_plot.getAxis('right').setPen(pg.mkPen('#334155'))
        self.price_plot.getAxis('right').setTextPen(_MUTED_COLOR)
        self.price_plot.getAxis('right').setStyle(tickFont=QFont('Microsoft YaHei UI', 8), tickTextOffset=4)
        self.price_plot.getAxis('right').setWidth(60)
        self.price_plot.setLabel('right', '价格 (USDT)')
        self.price_plot.setMenuEnabled(False)
        volume_axis = TimeAxis(orientation='bottom')
        volume_axis.setStyle(tickFont=QFont('Microsoft YaHei UI', 8), tickTextOffset=4)
        self.volume_plot = self.addPlot(row=1, col=0, axisItems={'bottom': volume_axis})
        self.volume_plot.showGrid(x=False, y=True, alpha=0.05)
        self.volume_plot.setMaximumHeight(105)
        self.volume_plot.setXLink(self.price_plot)
        self.volume_plot.showAxis('bottom')
        self.volume_plot.getAxis('bottom').setPen(pg.mkPen('#334155'))
        self.volume_plot.getAxis('bottom').setTextPen(QColor('#64748b'))
        self.volume_plot.getAxis('left').setPen(pg.mkPen('#334155'))
        self.volume_plot.getAxis('left').setTextPen(QColor('#64748b'))
        self.volume_plot.getAxis('left').setStyle(tickFont=QFont('Microsoft YaHei UI', 8))
        self.volume_plot.setLabel('left', '量')
        self._candles = None
        self._volume = None
        self._ema20 = None
        self._ema60 = None
        self._atr_line = None
        self._alert_items = []
        self._hover_frame = None
        self._hover_times = None
        self._hover_state: 'dict | None' = None
        self.seconds_per_bar = 300
        self._hover_vline = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen(_CROSS_COLOR, width=1, style=Qt.PenStyle.DashLine))
        self._hover_hline = pg.InfiniteLine(angle=0, movable=False, pen=pg.mkPen(_CROSS_COLOR, width=1, style=Qt.PenStyle.DashLine))
        self._overlay = ChartOverlay(self, self.viewport())
        self._overlay.setGeometry(self.viewport().rect())
        self._overlay.show()
        self._overlay.raise_()
        self.scene().sigMouseMoved.connect(self._on_hover)
        self._draw_mode: 'str | None' = None
        self._drawings: 'list[dict]' = []
        self._drawing_items: 'list' = []
        self._rect_items: 'list[QGraphicsRectItem]' = []
        self._drag_start: 'tuple[float, float] | None' = None
        self._drag_kind: 'str | None' = None
        self._drag_preview = None
        self._snap_enabled = True
        self._draw_visible = True
        self._edit_drawing: 'dict | None' = None
        self._edit_part: 'str | None' = None
        self._edit_origin: 'tuple[float, float] | None' = None
        self._edit_payload: 'dict | None' = None
        self.scene().installEventFilter(self)
        self.price_plot.vb.sigRangeChanged.connect(self._sync_rect_items)
        self._manual_view = False
        self.price_plot.vb.sigRangeChangedManually.connect(self._on_manual_view)
        self._channels_enabled = True
        self._channel_params = normalize_params()
        self._last_render: 'tuple | None' = None

    def mouseDoubleClickEvent(self, event) -> 'None':
        super().mouseDoubleClickEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()

    @property
    def hover_state(self) -> 'dict | None':
        return self._hover_state

    def update_market(self, frame: 'pd.DataFrame', timeframe_seconds: 'int', alerts: 'list[Alert] | None'=None, projections: 'dict | None'=None, last_price: 'float | None'=None, levels: 'dict | None'=None) -> 'None':
        self._last_render = (frame, timeframe_seconds, alerts, projections, last_price, levels)
        was_hovering = self._hover_state is not None
        hover_time = self._hover_state.get('time') if was_hovering else None
        self._clear_drawing_items()
        self.price_plot.clear()
        self.volume_plot.clear()
        self._alert_items.clear()
        self._drag_preview = None
        self._drag_start = None
        self._edit_drawing = None
        self._edit_part = None
        self._edit_origin = None
        self._edit_payload = None
        self._hover_frame = None
        self._hover_times = None
        self.seconds_per_bar = max(1, int(timeframe_seconds))
        if frame.empty:
            self.price_plot.setTitle('暂无行情数据', color=_MUTED_COLOR, size='11pt')
            self._hide_hover()
            return
        visible = frame.tail(180).copy()
        self._hover_frame = visible
        self._hover_times = visible['open_time'].to_numpy(dtype=float) / 1000.0
        self.price_plot.setTitle('')
        self._candles = CandlestickItem(visible, timeframe_seconds)
        self.price_plot.addItem(self._candles)
        times = self._hover_times
        ema20 = self.price_plot.plot(times, ema(visible['close'], 20).to_numpy(), pen=pg.mkPen('#38bdf8', width=1.0), name='EMA20')
        ema60 = self.price_plot.plot(times, ema(visible['close'], 60).to_numpy(), pen=pg.mkPen('#f59e0b', width=1.0), name='EMA60')
        ema20.setZValue(-2)
        ema60.setZValue(-2)
        if self._channels_enabled:
            self._draw_atr_channels(frame, visible)
        colors = [_UP_COLOR if close >= open_ else _DOWN_COLOR for open_, close in zip(visible['open'], visible['close'])]
        volume = pg.BarGraphItem(x=times, height=visible['volume'].to_numpy(dtype=float), width=timeframe_seconds * 0.62, brushes=[pg.mkBrush(color) for color in colors], pens=[pg.mkPen(None)] * len(colors))
        self.volume_plot.addItem(volume)
        if alerts:
            by_time = {}
            for alert in alerts:
                if alert.direction != Direction.NEUTRAL:
                    by_time.setdefault(alert.event_time, alert)
            rows = visible.set_index('open_time')
            spots = []
            for event_time, alert in by_time.items():
                matches = [timestamp for timestamp in rows.index if abs(timestamp + timeframe_seconds * 1000 - event_time) < timeframe_seconds * 1000]
                if not matches:
                    continue
                candle = rows.loc[matches[-1]]
                if isinstance(candle, pd.DataFrame):
                    candle = candle.iloc[-1]
                spots.append({'pos': (matches[-1] / 1000, float(candle.high) * 1.002), 'brush': pg.mkBrush('#3b82f6' if alert.direction == Direction.LONG else '#f97316'), 'symbol': 't1' if alert.direction == Direction.LONG else 't', 'size': 11, 'data': alert.title})
            if spots:
                scatter = pg.ScatterPlotItem(spots=spots, hoverable=True, tip=(lambda spot: str(spot.data())))
                self.price_plot.addItem(scatter)
                self._alert_items.append(scatter)
        self._draw_key_levels(visible, levels)
        self._draw_forecast(visible, projections, last_price)
        self._draw_last_price(visible, last_price)
        if not was_hovering and not self._manual_view:
            self.price_plot.enableAutoRange(axis='xy', enable=True)
            self.volume_plot.enableAutoRange(axis='xy', enable=True)
        self.price_plot.addItem(self._hover_vline, ignoreBounds=True)
        self.price_plot.addItem(self._hover_hline, ignoreBounds=True)
        if was_hovering and hover_time is not None:
            self._restore_hover(hover_time)
        else:
            self._hide_hover()
        self._render_drawings()
        self._overlay.raise_()
        self._overlay.update()

    # ---------- 划线工具 ----------
    def set_draw_mode(self, mode: 'str | None') -> 'None':
        self._draw_mode = mode if mode in _DRAW_MODES else None
        self.setCursor(Qt.CursorShape.CrossCursor if self._draw_mode else Qt.CursorShape.ArrowCursor)

    def set_drawings(self, items: 'list[dict] | None') -> 'None':
        self._drawings = [dict(item) for item in (items or []) if isinstance(item, dict)]
        self._clear_drawing_items()
        self._render_drawings()

    def set_snap_enabled(self, enabled: 'bool') -> 'None':
        self._snap_enabled = bool(enabled)

    def _on_manual_view(self, *_args) -> 'None':
        '''用户手动缩放或平移后，停止自动跟随，避免刷新时把视图拉回默认范围。'''
        self._manual_view = True

    def reset_view(self) -> 'None':
        '''恢复自动缩放，重新跟随最新行情。'''
        self._manual_view = False
        self.price_plot.enableAutoRange(axis='xy', enable=True)
        self.volume_plot.enableAutoRange(axis='xy', enable=True)

    def set_channels_enabled(self, enabled: 'bool') -> 'None':
        '''切换 ATR 通道显示，切换后用上一帧立即重绘。'''
        enabled = bool(enabled)
        if enabled == self._channels_enabled:
            return
        self._channels_enabled = enabled
        if self._last_render is not None:
            self.update_market(*self._last_render)

    def set_channel_params(self, values: 'dict') -> 'None':
        '''更新 ATR 通道参数并立即重绘。'''
        self._channel_params = normalize_params(values)
        if self._channels_enabled and self._last_render is not None:
            self.update_market(*self._last_render)

    def _add_channel_text(self, x: 'float', y: 'float', text: 'str', color: 'str', above: 'bool' = True) -> 'None':
        anchor = (0.5, 1.05) if above else (0.5, -0.05)
        item = pg.TextItem(text, color=color, anchor=anchor)
        item.setFont(QFont('Microsoft YaHei UI', 8))
        item.setPos(x, y)
        item.setZValue(7)
        self.price_plot.addItem(item, ignoreBounds=True)

    def _add_channel_end_label(self, x: 'float', y: 'float', text: 'str', color: 'str') -> 'None':
        '''线尾价格标签靠右对齐并加半透明底，避免被右轴裁掉或与K线糊在一起。'''
        item = pg.TextItem(text, color=color, anchor=(1.0, 0.5), fill=pg.mkBrush(11, 18, 32, 205))
        item.setFont(QFont('Microsoft YaHei UI', 8))
        item.setPos(x, y)
        item.setZValue(7)
        self.price_plot.addItem(item, ignoreBounds=True)

    def _draw_channel_fill(self, times: 'np.ndarray', mid: 'np.ndarray', band: 'np.ndarray',
                           mask: 'np.ndarray', color: 'str') -> 'None':
        '''在净中值与通道线之间画半透明趋势带，只填充方向有效的连续段。'''
        valid = np.asarray(mask, dtype=bool) & np.isfinite(mid) & np.isfinite(band)
        size = len(valid)
        if size < 2 or not valid.any():
            return
        brush_color = QColor(color)
        brush_color.setAlphaF(0.10)
        brush = pg.mkBrush(brush_color)
        index = 0
        while index < size:
            if not valid[index]:
                index += 1
                continue
            start = index
            while index + 1 < size and valid[index + 1]:
                index += 1
            end = index
            index += 1
            if end == start:
                continue
            x = times[start:end + 1]
            top = pg.PlotDataItem(x, mid[start:end + 1], pen=pg.mkPen(None))
            bottom = pg.PlotDataItem(x, band[start:end + 1], pen=pg.mkPen(None))
            fill = pg.FillBetweenItem(top, bottom, brush=brush)
            fill.setZValue(0.5)
            self.price_plot.addItem(top, ignoreBounds=True)
            self.price_plot.addItem(bottom, ignoreBounds=True)
            self.price_plot.addItem(fill, ignoreBounds=True)

    def _draw_atr_channels(self, frame: 'pd.DataFrame', visible: 'pd.DataFrame') -> 'None':
        '''绘制三档 ATR 通道、趋势填充、翻转标记与多级共振提示。'''
        data = compute_channels(frame, touch_atr=self._channel_params['touch'],
                                rearm_atr=self._channel_params['rearm'],
                                resonance_count=self._channel_params['count'],
                                resonance_window=self._channel_params['window'],
                                levels=levels_from_params(self._channel_params))
        groups = data.get('levels') or []
        times = self._hover_times
        visible_count = len(visible)
        if times is None or visible_count == 0:
            return
        offset = max(0, len(frame) - visible_count)
        closes = pd.to_numeric(frame['close'], errors='coerce').to_numpy(dtype=float)
        window = slice(offset, offset + visible_count)
        closes_visible = closes[window]
        opens_visible = pd.to_numeric(frame['open'], errors='coerce').to_numpy(dtype=float)[window]
        highs_visible = pd.to_numeric(frame['high'], errors='coerce').to_numpy(dtype=float)[window]
        lows_visible = pd.to_numeric(frame['low'], errors='coerce').to_numpy(dtype=float)[window]
        midpoint = (opens_visible + highs_visible + lows_visible + closes_visible) / 4.0
        fill_flags = {name: bool(self._channel_params.get(key, False)) for name, key in _CHANNEL_FILL_KEYS.items()}
        for group in groups:
            name = group['name']
            if fill_flags.get(name):
                direction = group['direction'][window]
                self._draw_channel_fill(times, midpoint, group['lower'][window], direction == 1, '#00B883')
                self._draw_channel_fill(times, midpoint, group['upper'][window], direction == -1, '#E84A54')
            up = group['up_line'][window]
            dn = group['dn_line'][window]
            if np.isfinite(up).any():
                line = self.price_plot.plot(times, up, pen=pg.mkPen('#00B883', width=2), name=f'{name}支撑')
                line.setZValue(1.5)
            if np.isfinite(dn).any():
                line = self.price_plot.plot(times, dn, pen=pg.mkPen('#E84A54', width=2), name=f'{name}压力')
                line.setZValue(1.5)
            for position in np.flatnonzero(group['buy'][offset:offset + visible_count]):
                price = group['lower'][offset + position]
                if np.isfinite(price):
                    self._add_channel_text(float(times[position]), float(price), f'{name}多', '#00B883', above=True)
            for position in np.flatnonzero(group['sell'][offset:offset + visible_count]):
                price = group['upper'][offset + position]
                if np.isfinite(price):
                    self._add_channel_text(float(times[position]), float(price), f'{name}空', '#E84A54', above=False)
            last = offset + visible_count - 1
            if group['direction'][last] == 1 and np.isfinite(group['lower'][last]):
                text = f'{name}支撑  {format_price(float(group["lower"][last]))}'
                self._add_channel_end_label(float(times[-1]), float(group['lower'][last]), text, '#00B883')
            elif group['direction'][last] == -1 and np.isfinite(group['upper'][last]):
                text = f'{name}压力  {format_price(float(group["upper"][last]))}'
                self._add_channel_end_label(float(times[-1]), float(group['upper'][last]), text, '#E84A54')
        resonance = data.get('resonance') or {}
        marks = (
            ('support', '共振支撑', '#00B883', True),
            ('resistance', '共振压力', '#E84A54', False),
        )
        for key, text, color, above in marks:
            flags = resonance.get(key)
            prices = resonance.get(f'{key}_price')
            if flags is None or prices is None:
                continue
            for position in np.flatnonzero(flags[offset:offset + visible_count]):
                price = prices[offset + position]
                if np.isfinite(price):
                    self._add_channel_text(float(times[position]), float(price), text, color, above=above)
        for key, text, color, above in (('bull', '共振翻多', '#00B883', True), ('bear', '共振翻空', '#E84A54', False)):
            flags = resonance.get(key)
            if flags is None:
                continue
            for position in np.flatnonzero(flags[offset:offset + visible_count]):
                price = closes[offset + position]
                if np.isfinite(price):
                    self._add_channel_text(float(times[position]), float(price), text, color, above=above)

    def set_drawings_visible(self, visible: 'bool') -> 'None':
        self._draw_visible = bool(visible)
        for item in self._drawing_items:
            item.setVisible(self._draw_visible)

    def _snap_point(self, x: 'float', y: 'float') -> 'tuple[float, float]':
        '''吸附到最近一根 K 线的时间，以及该 K 线的开高低收中最接近的价格。'''
        if not self._snap_enabled or self._hover_frame is None or self._hover_times is None:
            return (x, y)
        times = self._hover_times
        if len(times) == 0:
            return (x, y)
        index = int(np.searchsorted(times, x))
        candidates = [position for position in (index - 1, index) if 0 <= position < len(times)]
        if not candidates:
            return (x, y)
        best = min(candidates, key=lambda position: abs(float(times[position]) - x))
        row = self._hover_frame.iloc[best]
        prices = [float(row['open']), float(row['high']), float(row['low']), float(row['close'])]
        return (float(times[best]), min(prices, key=lambda price: abs(price - y)))

    def _edit_target(self, scene_pos: 'QPointF') -> 'tuple[dict, str] | None':
        '''判断鼠标是否落在已有划线上：返回 (划线, 部位)，部位为 p1/p2/body。'''
        if not self._draw_visible:
            return None
        view_box = self.price_plot.vb
        for drawing in reversed(self._drawings):
            drawing_id = drawing.get('id')
            payload = drawing.get('payload')
            if drawing_id is None or not isinstance(payload, dict):
                continue
            kind = drawing.get('kind')
            try:
                if kind == 'horizontal':
                    price = float(payload.get('price') or 0.0)
                    if price <= 0:
                        continue
                    if abs(scene_pos.y() - view_box.mapViewToScene(QPointF(0.0, price)).y()) <= 6:
                        return (drawing, 'body')
                elif kind in ('trend', 'rect'):
                    first = view_box.mapViewToScene(QPointF(float(payload.get('t1')), float(payload.get('p1'))))
                    second = view_box.mapViewToScene(QPointF(float(payload.get('t2')), float(payload.get('p2'))))
                    for part, anchor in (('p1', first), ('p2', second)):
                        if math.hypot(scene_pos.x() - anchor.x(), scene_pos.y() - anchor.y()) <= 8:
                            return (drawing, part)
                    if kind == 'trend':
                        if _segment_distance(scene_pos, first, second) <= 6:
                            return (drawing, 'body')
                    elif QRectF(first, second).normalized().adjusted(-4.0, -4.0, 4.0, 4.0).contains(scene_pos):
                        return (drawing, 'body')
            except (TypeError, ValueError):
                continue
        return None

    def _apply_edit(self, point: 'tuple[float, float]') -> 'None':
        if self._edit_drawing is None or self._edit_payload is None or self._edit_origin is None:
            return
        x, y = self._snap_point(point[0], point[1])
        payload = dict(self._edit_payload)
        kind = str(self._edit_drawing.get('kind') or '')
        try:
            if self._edit_part == 'p1':
                payload['t1'] = float(x)
                payload['p1'] = float(y)
            elif self._edit_part == 'p2':
                payload['t2'] = float(x)
                payload['p2'] = float(y)
            else:
                offset_x = float(x) - self._edit_origin[0]
                offset_y = float(y) - self._edit_origin[1]
                if kind == 'horizontal':
                    payload['price'] = float(self._edit_payload.get('price') or 0.0) + offset_y
                else:
                    payload['t1'] = float(self._edit_payload.get('t1') or 0.0) + offset_x
                    payload['p1'] = float(self._edit_payload.get('p1') or 0.0) + offset_y
                    payload['t2'] = float(self._edit_payload.get('t2') or 0.0) + offset_x
                    payload['p2'] = float(self._edit_payload.get('p2') or 0.0) + offset_y
        except (TypeError, ValueError):
            return
        self._edit_drawing['payload'] = payload
        self._render_drawings()

    def _clear_drawing_items(self) -> 'None':
        for item in self._drawing_items:
            try:
                if isinstance(item, QGraphicsRectItem):
                    self.price_plot.vb.removeItem(item)
                else:
                    self.price_plot.removeItem(item)
            except Exception:
                pass
        self._drawing_items = []
        self._rect_items = []

    def _render_drawings(self) -> 'None':
        self._clear_drawing_items()
        if not self._drawings or self._hover_frame is None:
            return
        for drawing in self._drawings:
            self._render_drawing(drawing)
        if not self._draw_visible:
            for item in self._drawing_items:
                item.setVisible(False)

    def _render_drawing(self, drawing: 'dict') -> 'None':
        kind = str(drawing.get('kind') or '')
        payload = drawing.get('payload')
        if not isinstance(payload, dict):
            return
        try:
            if kind == 'horizontal':
                price = float(payload.get('price') or 0.0)
                if price <= 0:
                    return
                line = pg.InfiniteLine(pos=price, angle=0, movable=False, pen=pg.mkPen(_DRAW_COLOR, width=1.2, style=Qt.PenStyle.DashDotLine))
                line.setZValue(6)
                line.setToolTip('划线：水平线（右键可删除）')
                self.price_plot.addItem(line, ignoreBounds=True)
                self._drawing_items.append(line)
                return
            raw = [payload.get('t1'), payload.get('p1'), payload.get('t2'), payload.get('p2')]
            if any(value is None for value in raw):
                return
            t1, p1, t2, p2 = (float(value) for value in raw)
            if kind == 'trend':
                curve = pg.PlotDataItem([t1, t2], [p1, p2], pen=pg.mkPen(_DRAW_COLOR, width=1.4))
                curve.setZValue(6)
                curve.setToolTip('划线：趋势线（右键可删除）')
                self.price_plot.addItem(curve, ignoreBounds=True)
                self._drawing_items.append(curve)
                return
            if kind == 'rect':
                rect = QGraphicsRectItem(QRectF(QPointF(min(t1, t2), min(p1, p2)), QPointF(max(t1, t2), max(p1, p2))))
                rect.setPen(QPen(QColor(_DRAW_COLOR), 1.2, Qt.PenStyle.DashLine))
                fill = QColor(_DRAW_COLOR)
                fill.setAlpha(28)
                rect.setBrush(fill)
                rect.setZValue(4)
                rect.setToolTip('划线：矩形区间（右键可删除）')
                self.price_plot.vb.addItem(rect, ignoreBounds=True)
                rect.setTransform(self.price_plot.vb.childTransform())
                self._drawing_items.append(rect)
                self._rect_items.append(rect)
        except (TypeError, ValueError):
            return

    def _sync_rect_items(self, *_args) -> 'None':
        if not self._rect_items:
            return
        transform = self.price_plot.vb.childTransform()
        for rect in self._rect_items:
            rect.setTransform(transform)

    def _view_point(self, scene_pos: 'QPointF') -> 'tuple[float, float] | None':
        view_box = self.price_plot.vb
        if not view_box.sceneBoundingRect().contains(scene_pos):
            return None
        point = view_box.mapSceneToView(scene_pos)
        return (float(point.x()), float(point.y()))

    def _drag_distance(self, start: 'tuple[float, float]', end: 'tuple[float, float]') -> 'float':
        view_box = self.price_plot.vb
        first = view_box.mapViewToScene(QPointF(start[0], start[1]))
        second = view_box.mapViewToScene(QPointF(end[0], end[1]))
        return math.hypot(second.x() - first.x(), second.y() - first.y())

    def _update_preview(self, point: 'tuple[float, float]') -> 'None':
        if self._drag_start is None:
            return
        x1, y1 = self._drag_start
        x2, y2 = point
        if self._drag_kind == 'rect':
            xs = [x1, x2, x2, x1, x1]
            ys = [y1, y1, y2, y2, y1]
        else:
            xs = [x1, x2]
            ys = [y1, y2]
        if self._drag_preview is None:
            self._drag_preview = pg.PlotDataItem(pen=pg.mkPen(_DRAW_COLOR, width=1.2, style=Qt.PenStyle.DashLine))
            self._drag_preview.setZValue(7)
            self.price_plot.addItem(self._drag_preview, ignoreBounds=True)
        self._drag_preview.setData(xs, ys)

    def _clear_preview(self) -> 'None':
        if self._drag_preview is not None:
            try:
                self.price_plot.removeItem(self._drag_preview)
            except Exception:
                pass
            self._drag_preview = None

    def _hit_test(self, scene_pos: 'QPointF') -> 'int | None':
        view_box = self.price_plot.vb
        for drawing in reversed(self._drawings):
            drawing_id = drawing.get('id')
            if drawing_id is None:
                continue
            kind = str(drawing.get('kind') or '')
            payload = drawing.get('payload')
            if not isinstance(payload, dict):
                continue
            try:
                if kind == 'horizontal':
                    price = float(payload.get('price') or 0.0)
                    if price <= 0:
                        continue
                    if abs(scene_pos.y() - view_box.mapViewToScene(QPointF(0.0, price)).y()) <= 6:
                        return int(drawing_id)
                elif kind in ('trend', 'rect'):
                    first = view_box.mapViewToScene(QPointF(float(payload.get('t1')), float(payload.get('p1'))))
                    second = view_box.mapViewToScene(QPointF(float(payload.get('t2')), float(payload.get('p2'))))
                    if kind == 'trend':
                        if _segment_distance(scene_pos, first, second) <= 6:
                            return int(drawing_id)
                    elif QRectF(first, second).normalized().adjusted(-4.0, -4.0, 4.0, 4.0).contains(scene_pos):
                        return int(drawing_id)
            except (TypeError, ValueError):
                continue
        return None

    def eventFilter(self, watched, event) -> 'bool':
        if watched is not self.scene():
            return super().eventFilter(watched, event)
        event_type = event.type()
        if event_type == QEvent.Type.GraphicsSceneMousePress:
            if event.button() == Qt.MouseButton.RightButton:
                drawing_id = self._hit_test(event.scenePos())
                if drawing_id is not None:
                    self.drawing_removed.emit(int(drawing_id))
                    return True
                return super().eventFilter(watched, event)
            if event.button() != Qt.MouseButton.LeftButton:
                return super().eventFilter(watched, event)
            point = self._view_point(event.scenePos())
            if point is None:
                return False
            if self._draw_mode is None:
                target = self._edit_target(event.scenePos())
                if target is None:
                    return super().eventFilter(watched, event)
                drawing, part = target
                self._edit_drawing = drawing
                self._edit_part = part
                self._edit_origin = point
                self._edit_payload = dict(drawing.get('payload') or {})
                return True
            if self._draw_mode == 'horizontal':
                snapped = self._snap_point(point[0], point[1])
                self.drawing_created.emit('horizontal', {'price': float(snapped[1])})
                return True
            self._drag_start = self._snap_point(point[0], point[1])
            self._drag_kind = self._draw_mode
            self._update_preview(self._drag_start)
            return True
        if event_type == QEvent.Type.GraphicsSceneMouseMove and self._edit_drawing is not None:
            point = self._view_point(event.scenePos())
            if point is not None:
                self._apply_edit(point)
            return True
        if event_type == QEvent.Type.GraphicsSceneMouseMove and self._drag_start is not None:
            point = self._view_point(event.scenePos())
            if point is not None:
                self._update_preview(self._snap_point(point[0], point[1]))
            return True
        if event_type == QEvent.Type.GraphicsSceneMouseRelease and self._edit_drawing is not None:
            drawing = self._edit_drawing
            drawing_id = drawing.get('id')
            payload = dict(drawing.get('payload') or {})
            self._edit_drawing = None
            self._edit_part = None
            self._edit_origin = None
            self._edit_payload = None
            if drawing_id is not None:
                self.drawing_updated.emit(int(drawing_id), payload)
            return True
        if event_type == QEvent.Type.GraphicsSceneMouseRelease and self._drag_start is not None:
            start = self._drag_start
            kind = self._drag_kind
            self._drag_start = None
            self._drag_kind = None
            self._clear_preview()
            point = self._view_point(event.scenePos())
            if point is not None:
                point = self._snap_point(point[0], point[1])
            if point is not None and self._drag_distance(start, point) >= 8:
                payload = {'t1': float(start[0]), 'p1': float(start[1]), 't2': float(point[0]), 'p2': float(point[1])}
                self.drawing_created.emit('rect' if kind == 'rect' else 'trend', payload)
            return True
        return super().eventFilter(watched, event)

    def _draw_key_levels(self, visible: 'pd.DataFrame', levels: 'dict | None') -> 'None':
        if not levels or visible.empty:
            return
        last_time = float(visible['open_time'].iloc[-1]) / 1000.0
        definitions = (
            ('support', '支撑', _UP_COLOR, Qt.PenStyle.SolidLine, False, ''),
            ('resistance', '阻力', _DOWN_COLOR, Qt.PenStyle.SolidLine, False, ''),
            ('estimated_support', '预估支撑', _MUTED_COLOR, Qt.PenStyle.DashLine, True, 'estimated_support_status'),
            ('estimated_resistance', '预估阻力', _MUTED_COLOR, Qt.PenStyle.DashLine, True, 'estimated_resistance_status'),
        )
        for key, name, color, style, estimated, status_key in definitions:
            try:
                value = float(levels.get(key) or 0.0)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(value) or value <= 0:
                continue
            state = str(levels.get(status_key) or 'pending') if estimated else ''
            if state == 'confirmed':
                continue
            if state == 'crossed':
                name += '·已穿越'
                color = '#fbbf24'
            pen = pg.mkPen(QColor(color), width=1, style=style)
            line = pg.InfiniteLine(pos=value, angle=0, movable=False, pen=pen)
            line.setZValue(4 if estimated else 3)
            if estimated:
                note = '；实时价已穿越，等待重新估算' if state == 'crossed' else '；候选参考位，待确认，不承诺固定提前时间'
            else:
                note = '；当前正式关键位，不单独代表方向已确认'
            line.setToolTip(f'{name} {format_price(value)}{note}')
            self.price_plot.addItem(line, ignoreBounds=True)
            label = pg.TextItem(name, anchor=(1.0, 0.0 if '阻力' in name else 1.0), color=color)
            label.setFont(QFont('Microsoft YaHei UI', 8))
            label.setPos(last_time, value)
            label.setZValue(7)
            self.price_plot.addItem(label, ignoreBounds=True)

    def _draw_last_price(self, visible: 'pd.DataFrame', last_price: 'float | None') -> 'None':
        try:
            price = float(last_price) if last_price else float(visible['close'].iloc[-1])
        except (TypeError, ValueError):
            return
        if not math.isfinite(price) or price <= 0:
            return
        last_row = visible.iloc[-1]
        color = _UP_COLOR if float(last_row['close']) >= float(last_row['open']) else _DOWN_COLOR
        line = pg.InfiniteLine(pos=price, angle=0, movable=False, pen=pg.mkPen(QColor(color), width=1, style=Qt.PenStyle.DotLine))
        line.setZValue(6)
        self.price_plot.addItem(line, ignoreBounds=True)

    def _draw_forecast(self, visible: 'pd.DataFrame', projections: 'dict | None', last_price: 'float | None') -> 'None':
        '''在最后一根 K 线右侧画出 5/10/15/30/60 分钟的预测锥：中位线 + 90% 概率区间。'''
        if not projections or visible.empty:
            return
        meta = projections.get('_meta') or {}
        if meta.get('status') != 'ok':
            return
        last_time = float(visible['open_time'].iloc[-1]) / 1000.0
        try:
            base = float(last_price) if last_price else float(visible['close'].iloc[-1])
        except (TypeError, ValueError):
            base = float(visible['close'].iloc[-1])
        if not math.isfinite(base) or base <= 0:
            return
        xs = [last_time]
        median = [base]
        lows = [base]
        highs = [base]
        for minutes in (5, 10, 15, 30, 60):
            item = projections.get(minutes)
            if not isinstance(item, dict) or item.get('status') != 'ok':
                continue
            price = float(item.get('price') or 0.0)
            low = float(item.get('low') or 0.0)
            high = float(item.get('high') or 0.0)
            if price <= 0 or low <= 0 or high <= 0:
                continue
            xs.append(last_time + minutes * 60.0)
            median.append(price)
            lows.append(low)
            highs.append(high)
        if len(xs) < 2:
            return
        upper = pg.PlotCurveItem(xs, highs, pen=pg.mkPen(QColor(56, 189, 248, 170), width=1, style=Qt.PenStyle.DotLine))
        lower = pg.PlotCurveItem(xs, lows, pen=pg.mkPen(QColor(56, 189, 248, 170), width=1, style=Qt.PenStyle.DotLine))
        self.price_plot.addItem(upper)
        self.price_plot.addItem(lower)
        self.price_plot.addItem(pg.FillBetweenItem(upper, lower, brush=pg.mkBrush(56, 189, 248, 24)))
        self.price_plot.plot(xs, median, pen=pg.mkPen('#38bdf8', width=1.5, style=Qt.PenStyle.DashLine))
        label = pg.TextItem('预测锥 90%', anchor=(1.0, 1.1), color='#7dd3fc')
        label.setFont(QFont('Microsoft YaHei UI', 8))
        label.setPos(xs[-1], highs[-1])
        self.price_plot.addItem(label)

    def _hover_row(self, index: 'int') -> 'dict':
        frame = self._hover_frame
        row = frame.iloc[index]
        stamp = _format_ts(self._hover_times[index], '%m-%d %H:%M')
        open_price = float(row['open'])
        high = float(row['high'])
        low = float(row['low'])
        close = float(row['close'])
        change = (close / open_price - 1.0) * 100 if open_price else 0.0
        volume = float(row['volume']) if 'volume' in row.index else 0.0
        return {'time': float(self._hover_times[index]), 'stamp': stamp, 'open': open_price, 'high': high, 'low': low, 'close': close, 'change': change, 'volume': volume, 'color': _UP_COLOR if close >= open_price else _DOWN_COLOR}

    def _restore_hover(self, time_value: 'float') -> 'None':
        frame = self._hover_frame
        times = self._hover_times
        if frame is None or times is None or len(times) == 0:
            self._hide_hover()
            return
        index = int(np.searchsorted(times, time_value))
        index = max(0, min(len(times) - 1, index))
        if index > 0 and abs(times[index - 1] - time_value) < abs(times[index] - time_value):
            index -= 1
        state = self._hover_row(index)
        current_price = float(self._hover_state.get('price')) if self._hover_state else float(state['close'])
        low, high = self.price_plot.vb.viewRange()[1]
        current_price = min(max(current_price, low), high)
        state['price'] = current_price
        self._hover_state = state
        self._hover_vline.setPos(state['time'])
        self._hover_hline.setPos(current_price)
        self._hover_vline.show()
        self._hover_hline.show()
        self._overlay.update()

    def _hide_hover(self) -> 'None':
        was_active = self._hover_state is not None
        self._hover_state = None
        for line in (self._hover_vline, self._hover_hline):
            try:
                line.hide()
            except RuntimeError:
                # 窗口关闭时底层 C++ 对象可能已被销毁，忽略即可。
                pass
        if was_active:
            try:
                # 仅当用户未手动缩放/平移过时才恢复自动跟随；
                # 若用户已调整视图（_manual_view=True），悬停结束不得把视图复位，
                # 否则会出现“放大后还没看明白就被拉回”的问题。复位请点“复位视图”按钮。
                if not self._manual_view:
                    self.price_plot.enableAutoRange(axis='xy', enable=True)
                    self.volume_plot.enableAutoRange(axis='xy', enable=True)
                    self.price_plot.autoRange(padding=0.02)
                    self.volume_plot.autoRange(padding=0.04)
            except RuntimeError:
                pass
        if hasattr(self, '_overlay'):
            try:
                self._overlay.update()
            except RuntimeError:
                pass

    def _on_hover(self, pos: 'QPointF') -> 'None':
        '''鼠标悬停：十字线吸附 K 线，底部显示时间，右侧显示价格，左上角显示 OHLC。'''
        frame = self._hover_frame
        if frame is None or frame.empty:
            return
        if not self.price_plot.vb.sceneBoundingRect().contains(pos):
            self._hide_hover()
            return
        if self._hover_state is None:
            self.price_plot.vb.disableAutoRange()
            self.volume_plot.vb.disableAutoRange()
        point = self.price_plot.vb.mapSceneToView(pos)
        low, high = self.price_plot.vb.viewRange()[1]
        price = min(max(float(point.y()), low), high)
        times = self._hover_times
        index = int(np.searchsorted(times, point.x()))
        index = max(0, min(len(times) - 1, index))
        if index > 0 and abs(times[index - 1] - point.x()) < abs(times[index] - point.x()):
            index -= 1
        state = self._hover_row(index)
        state['price'] = price
        self._hover_state = state
        self._hover_vline.setPos(state['time'])
        self._hover_hline.setPos(price)
        self._hover_vline.show()
        self._hover_hline.show()
        self._overlay.update()

    def resizeEvent(self, event) -> 'None':
        super().resizeEvent(event)
        if hasattr(self, '_overlay'):
            self._overlay.setGeometry(self.viewport().rect())
            self._overlay.raise_()

    def leaveEvent(self, event) -> 'None':
        self._hide_hover()
        super().leaveEvent(event)

    def hideEvent(self, event) -> 'None':
        # 切换标签页时清理悬停，避免图表在后台一直锁定自动范围。
        self._hide_hover()
        super().hideEvent(event)

    @staticmethod
    def latest_atr(frame: 'pd.DataFrame') -> 'float':
        values = atr(frame).dropna()
        if not values.empty:
            return float(values.iloc[-1])
        return 0.0


class ChartPopupWindow(QWidget):
    '''独立最大化的 K 线查看窗口，数据由主图实时同步（复用主图的 _last_render 缓存）。

    工具栏状态（ATR 通道 / 吸附 / 隐藏划线）以主图为单一来源：用户在此切换会
    发射信号，主图收到后切换自身状态，再通过 sync_state 同步回本窗口，避免双源。
    画线工具仅作用于本窗口（临时查看，不写入主图存储）。
    '''

    channel_toggled = Signal(bool)
    snap_toggled = Signal(bool)
    drawings_hidden_toggled = Signal(bool)

    def __init__(self, parent=None) -> 'None':
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle('K线走势 · 放大查看 - 爱交易行情预判')
        self.resize(1280, 800)
        self._draw_buttons: 'dict[str, QPushButton]' = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        bar = QHBoxLayout()
        bar.setContentsMargins(6, 4, 6, 4)
        draw_title = QLabel('划线')
        draw_title.setObjectName('muted')
        bar.addWidget(draw_title)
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
            bar.addWidget(button)
        clear_btn = QPushButton('清除本图')
        clear_btn.setToolTip('删除本窗口的全部划线（不影响主图保存的划线）')
        clear_btn.clicked.connect(self._clear_drawings)
        bar.addWidget(clear_btn)
        self.reset_view_button = QPushButton('复位视图')
        self.reset_view_button.setToolTip('放大或拖动过图表后，点这里恢复自动缩放并跟随最新行情')
        self.reset_view_button.clicked.connect(self._on_reset_view)
        bar.addWidget(self.reset_view_button)
        self.snap_check = QCheckBox('吸附K线')
        self.snap_check.setChecked(True)
        self.snap_check.setToolTip('画线和拖动时自动吸附到最近 K 线的时间与开高低收')
        self.snap_check.toggled.connect(self._on_snap_toggled)
        bar.addWidget(self.snap_check)
        self.hide_check = QCheckBox('隐藏划线')
        self.hide_check.setToolTip('临时隐藏全部划线')
        self.hide_check.toggled.connect(self._on_hide_toggled)
        bar.addWidget(self.hide_check)
        self.channel_check = QCheckBox('ATR通道')
        self.channel_check.setToolTip('显示激进/保守/大级别三档 ATR 通道')
        self.channel_check.toggled.connect(self._on_channel_toggled)
        bar.addWidget(self.channel_check)
        bar.addStretch(1)
        hint = QLabel('滚轮缩放 · 拖拽平移 · 关闭返回主界面')
        hint.setObjectName('muted')
        bar.addWidget(hint)
        layout.addLayout(bar)

        self.chart = MarketChart()
        layout.addWidget(self.chart)

    # ---------- 画线（仅本窗口临时生效） ----------
    def _toggle_draw_mode(self, mode: 'str', checked: 'bool') -> 'None':
        for key, button in self._draw_buttons.items():
            if key != mode:
                button.setChecked(False)
        if checked and self.hide_check.isChecked():
            self.hide_check.setChecked(False)
        self.chart.set_draw_mode(mode if checked else None)

    def _clear_drawings(self) -> 'None':
        self.chart.set_drawings([])

    def _on_reset_view(self) -> 'None':
        self.chart.reset_view()

    # ---------- 状态切换：发射信号交由主图决定，避免状态双源 ----------
    def _on_channel_toggled(self, checked: 'bool') -> 'None':
        self.channel_toggled.emit(checked)

    def _on_snap_toggled(self, checked: 'bool') -> 'None':
        self.snap_toggled.emit(checked)

    def _on_hide_toggled(self, checked: 'bool') -> 'None':
        self.drawings_hidden_toggled.emit(checked)

    def sync_state(self, channels_enabled: 'bool', snap_enabled: 'bool', drawings_hidden: 'bool') -> 'None':
        '''主图状态变化后同步本窗口复选框（静默，不发射信号，避免循环）。'''
        for check, value in (
            (self.channel_check, channels_enabled),
            (self.snap_check, snap_enabled),
            (self.hide_check, drawings_hidden),
        ):
            if check.isChecked() != bool(value):
                check.blockSignals(True)
                check.setChecked(bool(value))
                check.blockSignals(False)
        self.chart.set_channels_enabled(channels_enabled)
        self.chart.set_snap_enabled(snap_enabled)
        self.chart.set_drawings_visible(not drawings_hidden)
