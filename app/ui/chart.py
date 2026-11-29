import math
from datetime import UTC, datetime
import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPicture
from PySide6.QtWidgets import QWidget
from pyqtgraph import GraphicsObject
from app.analysis.indicators import atr, ema
from app.core.formatting import format_price
from app.core.models import Alert, Direction

pg.setConfigOptions(antialias=True, background='#0b1220', foreground='#94a3b8')

_UP_COLOR = '#22c55e'
_DOWN_COLOR = '#ef4444'
_MUTED_COLOR = '#94a3b8'
_GRID_COLOR = '#1e293b'
_CROSS_COLOR = QColor(148, 163, 184, 170)
_LABEL_BG = QColor(30, 41, 59, 238)
_LABEL_BORDER = QColor(71, 85, 105)
_CARD_BG = QColor(15, 23, 42, 232)
_CARD_BORDER = QColor(51, 65, 85)
_ACCENT = '#3b82f6'


class TimeAxis(pg.AxisItem):
    def tickStrings(self, values, scale, spacing):
        result = []
        for value in values:
            if not math.isfinite(value):
                result.append('')
                continue
            dt = datetime.fromtimestamp(value, UTC).astimezone()
            result.append(dt.strftime('%m-%d\n%H:%M') if spacing > 20000 else dt.strftime('%H:%M'))
        return result


class CandlestickItem(GraphicsObject):
    def __init__(self, frame: 'pd.DataFrame', seconds_per_bar: 'int') -> 'None':
        super().__init__()
        self.frame = frame
        self.seconds_per_bar = seconds_per_bar
        self.picture = QPicture()
        self._generate()

    def _generate(self) -> 'None':
        self.picture = QPicture()
        painter = QPainter(self.picture)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        width = self.seconds_per_bar * 0.62
        for row in self.frame.itertuples(index=False):
            timestamp = float(row.open_time) / 1000
            up = row.close >= row.open
            color = QColor(_UP_COLOR) if up else QColor(_DOWN_COLOR)
            painter.setPen(pg.mkPen(color, width=1))
            painter.drawLine(QPointF(timestamp, float(row.low)), QPointF(timestamp, float(row.high)))
            painter.setBrush(pg.mkBrush(color))
            top = max(float(row.open), float(row.close))
            bottom = min(float(row.open), float(row.close))
            minimum = max((float(row.high) - float(row.low)) * 0.05, float(row.close) * 1e-7, 1e-9)
            height = max(top - bottom, minimum)
            center = (top + bottom) / 2.0
            painter.drawRect(QRectF(timestamp - width / 2, center - height / 2, width, height))
        painter.end()

    def paint(self, painter, *args) -> 'None':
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

    @property
    def hover_state(self) -> 'dict | None':
        return self._hover_state

    def update_market(self, frame: 'pd.DataFrame', timeframe_seconds: 'int', alerts: 'list[Alert] | None'=None, projections: 'dict | None'=None, last_price: 'float | None'=None, levels: 'dict | None'=None) -> 'None':
        was_hovering = self._hover_state is not None
        hover_time = self._hover_state.get('time') if was_hovering else None
        self.price_plot.clear()
        self.volume_plot.clear()
        self._alert_items.clear()
        self._hover_frame = None
        self._hover_times = None
        self.seconds_per_bar = max(1, int(timeframe_seconds))
        if frame.empty:
            self.price_plot.setTitle('暂无行情数据', color=_MUTED_COLOR, size='11pt')
            self._hide_hover()
            return
        visible = frame.tail(220).copy()
        self._hover_frame = visible
        self._hover_times = visible['open_time'].to_numpy(dtype=float) / 1000.0
        self.price_plot.setTitle('')
        self._candles = CandlestickItem(visible, timeframe_seconds)
        self.price_plot.addItem(self._candles)
        times = self._hover_times
        ema20 = self.price_plot.plot(times, ema(visible['close'], 20).to_numpy(), pen=pg.mkPen('#38bdf8', width=1.1), name='EMA20')
        ema60 = self.price_plot.plot(times, ema(visible['close'], 60).to_numpy(), pen=pg.mkPen('#f59e0b', width=1.1), name='EMA60')
        ema20.setZValue(5)
        ema60.setZValue(5)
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
        if not was_hovering:
            self.price_plot.enableAutoRange(axis='xy', enable=True)
            self.volume_plot.enableAutoRange(axis='xy', enable=True)
        self.price_plot.addItem(self._hover_vline, ignoreBounds=True)
        self.price_plot.addItem(self._hover_hline, ignoreBounds=True)
        if was_hovering and hover_time is not None:
            self._restore_hover(hover_time)
        else:
            self._hide_hover()
        self._overlay.raise_()
        self._overlay.update()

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
        stamp = datetime.fromtimestamp(float(self._hover_times[index]), UTC).astimezone().strftime('%m-%d %H:%M')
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
