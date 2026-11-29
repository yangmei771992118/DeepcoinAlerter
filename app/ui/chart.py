from __future__ import annotations
import math
from datetime import UTC, datetime
import numpy as np
import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QPainter, QPicture)
from pyqtgraph import GraphicsObject
from app.analysis.indicators import atr, ema
from app.core.formatting import format_price
from app.core.models import Alert, Direction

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
        width = self.seconds_per_bar * 0.65
        for row in self.frame.itertuples(index=False):
            timestamp = float(row.open_time) / 1000
            up = row.close >= row.open
            color = QColor('#22c55e') if up else QColor('#ef4444')
            painter.setPen(pg.mkPen(color, width=1))
            painter.drawLine(QPointF(timestamp, float(row.low)), QPointF(timestamp, float(row.high)))
            painter.setBrush(pg.mkBrush(color))
            top = max(float(row.open), float(row.close))
            bottom = min(float(row.open), float(row.close))
            height = max(top - bottom, 1e-9)
            painter.drawRect(QRectF(timestamp - width / 2, bottom, width, height))
            continue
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


class MarketChart(pg.GraphicsLayoutWidget):
    def __init__(self, parent=None) -> 'None':
        super().__init__(parent)
        self.setBackground('#0f172a')
        axis = TimeAxis(orientation='bottom')
        self.price_plot = self.addPlot(row=0, col=0, axisItems={'bottom': axis})
        self.price_plot.showGrid(x=True, y=True, alpha=0.15)
        self.price_plot.getAxis('left').setPen('#94a3b8')
        self.price_plot.getAxis('bottom').setPen('#94a3b8')
        self.volume_plot = self.addPlot(row=1, col=0)
        self.volume_plot.showGrid(x=True, y=True, alpha=0.12)
        self.volume_plot.setMaximumHeight(130)
        self.volume_plot.setXLink(self.price_plot)
        self._candles = None
        self._volume = None
        self._ema20 = None
        self._ema60 = None
        self._atr_line = None
        self._alert_items = []
        self._hover_frame = None
        self._hover_times = None
        self._hover_tip = pg.TextItem('', anchor=(0.5, 1.0), color='#e2e8f0')
        self._hover_tip.textItem.setFont(QFont('Microsoft YaHei UI', 9))
        self._hover_tip.setZValue(50)
        self._hover_vline = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen('#94a3b8', width=1, style=Qt.PenStyle.DashLine))
        self._hover_hline = pg.InfiniteLine(angle=0, movable=False, pen=pg.mkPen('#94a3b8', width=1, style=Qt.PenStyle.DashLine))
        self.scene().sigMouseMoved.connect(self._on_hover)
        self.price_plot.setLabel('left', '价格 (USDT)')
        self.volume_plot.setLabel('left', '成交量')

    def update_market(self, frame: 'pd.DataFrame', timeframe_seconds: 'int', alerts: 'list[Alert] | None'=None, projections: 'dict | None'=None, last_price: 'float | None'=None) -> 'None':
        self.price_plot.clear()
        self.volume_plot.clear()
        self._alert_items.clear()
        self._hover_frame = None
        self._hover_times = None
        if frame.empty:
            self.price_plot.setTitle('暂无行情数据')
            return
        visible = frame.tail(220).copy()
        self._hover_frame = visible
        self.price_plot.setTitle('')
        self._candles = CandlestickItem(visible, timeframe_seconds)
        self.price_plot.addItem(self._candles)
        times = visible['open_time'].to_numpy(dtype=float) / 1000
        self._ema20 = self.price_plot.plot(times, ema(visible['close'], 20).to_numpy(), pen=pg.mkPen('#38bdf8', width=1.3), name='EMA20')
        self._ema60 = self.price_plot.plot(times, ema(visible['close'], 60).to_numpy(), pen=pg.mkPen('#f59e0b', width=1.3), name='EMA60')
        colors = ['#22c55e' if close >= open_ else '#ef4444' for open_, close in zip(visible['open'], visible['close'])]
        volume = pg.BarGraphItem(x=times, height=visible['volume'].to_numpy(dtype=float), width=timeframe_seconds * 0.65, brushes=[pg.mkBrush(color) for color in colors], pens=[pg.mkPen(None)] * len(colors))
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
                spots.append({'pos': (matches[-1] / 1000, float(candle.high) * 1.002), 'brush': pg.mkBrush('#3b82f6' if alert.direction == Direction.LONG else '#f97316'), 'symbol': 't1' if alert.direction == Direction.LONG else 't', 'size': 13, 'data': alert.title})
                continue
            if spots:
                scatter = pg.ScatterPlotItem(spots=spots, hoverable=True, tip=(lambda spot: str(spot.data())))
                self.price_plot.addItem(scatter)
                self._alert_items.append(scatter)
        self._draw_forecast(visible, projections, last_price)
        self.price_plot.enableAutoRange(axis='xy', enable=True)
        self.volume_plot.enableAutoRange(axis='xy', enable=True)
        self.price_plot.addItem(self._hover_vline, ignoreBounds=True)
        self.price_plot.addItem(self._hover_hline, ignoreBounds=True)
        self.price_plot.addItem(self._hover_tip, ignoreBounds=True)
        self._hide_hover()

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
        upper = pg.PlotCurveItem(xs, highs, pen=pg.mkPen('#38bdf8', width=1, style=Qt.PenStyle.DotLine))
        lower = pg.PlotCurveItem(xs, lows, pen=pg.mkPen('#38bdf8', width=1, style=Qt.PenStyle.DotLine))
        self.price_plot.addItem(upper)
        self.price_plot.addItem(lower)
        self.price_plot.addItem(pg.FillBetweenItem(upper, lower, brush=pg.mkBrush(56, 189, 248, 40)))
        self.price_plot.plot(xs, median, pen=pg.mkPen('#7dd3fc', width=2, style=Qt.PenStyle.DashLine))
        label = pg.TextItem('预测锥 90%', anchor=(1.0, 1.0), color='#7dd3fc')
        label.setPos(xs[-1], highs[-1])
        self.price_plot.addItem(label)

    def _hide_hover(self) -> 'None':
        self._hover_vline.hide()
        self._hover_hline.hide()
        self._hover_tip.hide()

    def _on_hover(self, pos: 'QPointF') -> 'None':
        '''鼠标悬停在 K 线区域时显示十字线与该根 K 线的开高低收、涨跌幅、成交量。'''
        frame = self._hover_frame
        if frame is None or frame.empty:
            return
        if not self.price_plot.sceneBoundingRect().contains(pos):
            self._hide_hover()
            return
        if self._hover_times is None:
            self._hover_times = frame['open_time'].to_numpy(dtype=float) / 1000.0
        times = self._hover_times
        point = self.price_plot.vb.mapSceneToView(pos)
        index = int(np.searchsorted(times, point.x()))
        index = max(0, min(len(times) - 1, index))
        if index > 0 and abs(times[index - 1] - point.x()) < abs(times[index] - point.x()):
            index -= 1
        row = frame.iloc[index]
        stamp = datetime.fromtimestamp(float(times[index]), UTC).astimezone().strftime('%m-%d %H:%M')
        open_price = float(row['open'])
        high = float(row['high'])
        low = float(row['low'])
        close = float(row['close'])
        change = (close / open_price - 1.0) * 100 if open_price else 0.0
        volume = float(row['volume']) if 'volume' in row.index else 0.0
        color = '#22c55e' if close >= open_price else '#ef4444'
        self._hover_tip.setText(f'{stamp}\n开 {format_price(open_price)}  高 {format_price(high)}\n低 {format_price(low)}  收 {format_price(close)}\n涨跌 {change:+.2f}%  量 {volume:,.0f}')
        self._hover_tip.setColor(color)
        self._hover_tip.setPos(float(times[index]), high)
        self._hover_tip.show()
        self._hover_vline.setPos(float(times[index]))
        self._hover_hline.setPos(point.y())
        self._hover_vline.show()
        self._hover_hline.show()

    def leaveEvent(self, event) -> 'None':
        self._hide_hover()
        super().leaveEvent(event)

    @staticmethod
    def latest_atr(frame: 'pd.DataFrame') -> 'float':
        values = atr(frame).dropna()
        if not values.empty:
            return float(values.iloc[-1])
        return 0.0


