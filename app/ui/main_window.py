from __future__ import annotations
from datetime import UTC, datetime
from pathlib import Path
import json
import pandas as pd
from PySide6.QtCore import QProcess, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices, QIcon
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea, QSpinBox, QSplitter, QSystemTrayIcon, QTabWidget, QTextEdit, QVBoxLayout, QWidget)
from app import __version__
from app.analysis.atr_channels import normalize_params
from app.analysis.indicators import atr, ema
from app.analysis.mtf import candles_to_frame
from app.config import AppConfig
from app.core.models import (Alert, Candle, Direction, Severity, TIMEFRAME_MS, now_ms)
from app.data.store import SQLiteStore
from app.integration import autostart
from app.integration.aitrade_client import DEFAULT_SYMBOLS
from app.integration.aitrade_stream import AitradeStreamWorker
from app.integration.market_context import DEFAULT_CALENDAR_URL, DEFAULT_GATE_BASE, MarketContextWorker, normalize_news_setting
from app.integration.updater import DEFAULT_UPDATE_SOURCE, UpdateWorker, releases_page_url
from app.integration.worker import AitradeWorker
from app.paper.broker import PaperBroker, PaperTradingError
from app.ui.aitrade_widget import AitradeWidget
from app.ui.aitrade_history import AitradeHistoryWidget
from app.ui.aitrade_health import AitradeHealthWidget
from app.ui.aitrade_backtest import AitradeBacktestWidget
from app.ui.volatility_widget import VolatilityWidget
from app.ui.market_intel import MarketIntelWidget
from app.ui.alerts_widget import AlertsWidget, format_time
from app.ui.backtest_widget import BacktestWidget
from app.ui.chart import MarketChart
from app.ui.paper_widget import PaperWidget
from app.ui.sound import play_alert
from app.ui.workers import BacktestWorker, MarketDataWorker


class ChartPopupWindow(QWidget):
    '''独立最大化的 K 线查看窗口，数据由主窗口实时同步。'''

    def __init__(self, parent=None) -> 'None':
        super().__init__(parent, Qt.Window)
        self.setWindowTitle('K线走势 · 放大查看 - 爱交易行情预判')
        self.resize(1280, 800)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.reset_view_button = QPushButton('复位视图')
        self.reset_view_button.setToolTip('放大或拖动过图表后，点这里恢复自动缩放并跟随最新行情')
        self.reset_view_button.clicked.connect(self._on_reset_view)
        bar.addWidget(self.reset_view_button)
        bar.addStretch(1)
        hint = QLabel('滚轮缩放 · 拖拽平移 · 复位视图恢复全量')
        hint.setObjectName('muted')
        bar.addWidget(hint)
        layout.addLayout(bar)
        self.chart = MarketChart()
        layout.addWidget(self.chart)

    def _on_reset_view(self) -> 'None':
        self.chart.reset_view()


HELP_TEXT = '''一、快速开始
1. 打开「实时分析」页，点“启动爱交易”按钮（或从开始菜单启动爱交易并登录）。
2. 令牌为可选项：点“自动获取”会尝试从爱交易本地数据里提取；不填也能接收公共行情。若要手动抓：爱交易按 F12 → Network → 点一个 rest-api.aijiaoyi.xyz 请求 → 复制 URL 里 token= 后的值。
3. 自选品种写 BINANCE:ETHUSDT,BINANCE:BTCUSDT 这种格式（逗号分隔，最多建议 8 个），选择周期与轮询间隔，确认“WS 实时”已勾选，点“开始接收”。
4. 表格会逐行出现各品种的预判；点某一行可切换下方图表、多周期结构与操作建议。

二、声音预警与降噪
· 勾选“声音预警”后，任一品种在统计窗口内涨跌幅超过触发线，会写入记录；其中方向已确认或幅度明显放大的才播放提示音 + 托盘弹窗（详见下方降噪规则）。
· 统计窗口小于当前 K 线周期时（例如 15m 周期设 5 分钟），实际按一个完整周期统计，并在提示文字中标注，避免“近 5 分钟”实际覆盖 15 分钟。
· 每品种独立设置：双击表格任意一行，可单独设置该品种的统计窗口、触发阈值、是否自适应、是否静音；设置保存在本机。
· 自适应：开启后触发线取“你设置的阈值”和“ATR 推算值×1.5”中较大的一个，波动大的品种自动减少误报，表格阈值列带 * 表示自适应。
· 最低置信度：低于该值的确认信号仍会记录并参与校准，但不在实时日志提示，减少噪音。
· 免打扰：在设定时段内仍记录、仍列出，但不响铃、不弹托盘通知。
· 声音预警只对“可执行”的波动播放：方向已确认，或幅度超过触发线 1.5 倍；方向未确认但幅度较大的仍会记录为“波动·观察”，不响铃。冷却结束后同方向若幅度没有继续放大 20%，不再重复提醒。
· 多个品种在同一轮同时波动时，会合并成一条提醒，只响一次；提醒文字包含绝对变动值、起点价与现价。
· 点“测试声音”可先确认音量；提示音文件在安装目录 _internal/assets/alert.wav。
· “语音播报”：勾选后波动预警会先响提示音再播报，内容明确带方向与幅度（如“以太坊，近 5 分钟上涨 1.2%”）；临近关键位会播报“接近阻力/支撑，注意上涨/下跌方向”；方向确认（偏多/偏空且达到最低置信度）时播报“看涨/看跌 + 置信度”，不重复。没有中文语音时只响提示音。点“测试语音”可试听。
· 提示音分类：在「设置」页可分别开关大幅波动、临近关键位、波动压缩、量价异常四类提示音；另可设置全局每分钟提醒条数上限，超出部分只写入记录、不弹提示。提醒文字末尾会附“最新K线开盘至今/盘口延迟”读数。
· 提前预警不等涨跌幅达标：价格进入阻力/支撑 0.6 ATR（至少 0.15%）内且未来 10 分钟触及概率 ≥55% 时提示「临近」；布林带宽连续 6 根处于近 120 根最低 20% 时提示「压缩」；缩量新高/新低、放量滞涨提示「量价·观察」（只记录、不响铃）。同类预警冷却：临近 10 分钟、压缩 30 分钟、量价 15 分钟。
· 模型漂移降级：模型体检发现某周期近 50 条误差比更早样本上升超过 15%（且已结算 ≥60 条）时，该周期预测概率自动向 50% 收缩，预测单元格标注「漂」，误差回落后自动恢复。

三、预警记录与命中率
· 「预警记录」页汇总方向信号与波动预警；可按品种、类型、是否已结算、提醒/低置信观察筛选，并导出 CSV（Excel 可直接打开，价格、涨跌幅、窗口均为原始数值）。“只看未结算”只针对预判记录，波动记录没有结算状态。
· 方向只在“突破近 20 根高点/低点 → 回踩不破（做多）/反抽不过（做空）”确认后给出；确认窗口约 1.5 小时，按周期换算为 3–12 根 K 线。回踩影线最多允许越过突破位 0.15 ATR，收盘跌破 0.5 ATR 则确认失败。
· “预判”列：偏多/偏空为已确认；“偏多观察/偏空观察”为未确认倾向（多周期得分与主周期 RSI 同向时给出，置信度不超过 50%，不写记录、不参与命中率）；“震荡”为多周期分歧。悬停“预判”单元格可看触发确认所需的突破/跌破价位。
· 高周期过滤按真实更高层级判断，不把主周期自己算进去：15m/30m 要求 1h/4h/1d 中至少 2 个可用，1h 要求 4h/1d 两个可用；4h 只有 1d 一个参考，反向则放弃；1d 没有更高周期，仅按当前周期结构给出并提示。更高周期有两个以上反向时放弃该信号（命中率优先）。
· 预判只使用已收盘 K 线；在 4 根当前周期 K 线后，按到期那根 K 线的收盘价结算：做多时收盘高于预判价为命中，做空时收盘低于预判价为命中；超过 20 根仍未结算记为“作废”，不计入命中率。
· “方向命中”只看涨跌方向；“有效命中”要求到期涨跌幅达到 max(0.1%, 0.25×信号 ATR)，高波动品种阈值自动提高，避免微小波动把命中率抬高。两者在统计栏分开显示。升级前的旧记录没有幅度数据，标记为“命中(旧记录)”，不计入有效命中率。
· 低于“最低置信度”的确认信号仍会记录并参与命中率统计与置信度校准，只是不在实时日志中提示；记录页可单独筛选“仅看提醒”或“仅看低置信观察”。
· 「置信度校准」标签页展示各形态的已结算、待结算样本与有效命中率；同周期、同方向、同结构、同规则档位的样本满 30 条后，置信度自动改用历史有效命中率（阈值按信号 ATR 自适应，贝叶斯平滑），未满时标注“校准中”。升级前的旧记录按迁移时间点整批排除，不参与有效命中率和校准。“95% 区间”用于提示当前样本量下命中率的波动范围。
· 「模型体检」页每 5 分钟记录一次 5 分钟到 24 小时的预测，到期后用第一根已收盘 5m K 线的收盘价结算，可切换品种查看各自的平均绝对误差、方向命中率、90% 区间覆盖率与平均偏差；近 50 条误差明显高于更早样本时提示“变差”，样本少于 30 条不做稳定性判断。「概率校准」页把预测上涨概率分桶，对比实际到期上涨比例，样本满 30 条后实时预测概率会自动向实际比例校准。
· 命中率只统计已结算的预判，历史命中不代表未来表现。
· 记录默认保留 30 天，可在「设置」页修改，启动时自动清理过期数据。

四、数据与实时性
· K 线仍来自爱交易公共 REST（默认 5 秒、最小 2 秒），用于形态、预测与 ATR；表格“数据”列显示最后一根 K 线的本地时间。
· 勾选“WS 实时”（默认开启）后，另接爱交易 WebSocket 前端节点：约每 1 秒更新最新价、50 档盘口和主动成交；预警线程在有 WS 时约每 2 秒检查一次，K 线增量最多 4 秒拉一次，因此预警比纯 REST 快约 2–3 倍。
· WS 断开会自动退回 REST 轮询，并在顶部“WS：”状态和状态栏提示；WS 只读公开行情，不发送账号、令牌或下单请求。
· 盘口指标包括买一/卖一、价差（bp）、买卖盘占比、10 秒主动买卖额；盘口失衡需连续 2 次同向才参与判断、幅度取最近 3 次均值，减少抖动误报，并在临近预警中用失衡对触及概率做 ±6% 修正；WS 推送价与已收盘 K 线偏差超过 5% 时本轮丢弃并标注，避免脏数据触发假预警。
· REST 节点（http/https、连接失败）会自动回退重试；WS 节点也兼容发现接口返回的 http/https 地址。
· 表格“数据”列带“· WS”表示本轮用了 WebSocket 最新价；超过 3 倍刷新间隔（至少 15 秒）没有成功接收数据，或超过 2 个周期没有新 K 线，都会标“停滞”并置灰。
· 价格按品种价格量级自动选择小数位；表格“最新价”为实时价，“确认价”为方向确认所用已收盘 K 线的收盘价，两者不要混用。
· 表格“5分钟 / 10分钟 / 15分钟 / 30分钟 / 1小时 / 3小时 / 6小时 / 24小时”八列改用 5m 已收盘 K 线的经验分布预测：统计历史上“同样形态”（均线方向 × 波动高低）下、向前 N 分钟的真实收益，取中位数作为预测价，取 5%/95% 分位作为 90% 概率区间，并给出一位小数的方向概率。每格两行：上面是预测中位价，下面是方向概率；45%–55% 显示“震荡/方向不明”，其余不足 60% 的弱概率显示“震荡”，24 小时只显示 90% 区间，不提供中位价或方向概率，不把弱概率当方向信号。鼠标悬停可看区间、样本量与来源。长周期样本不足时用主周期聚合补齐，并标注来源。
· 本地会缓存 5m K 线（SQLite），运行时间越长，30 分钟到 24 小时的预测样本越充足；同形态样本少于 40 条时自动退回全样本并标注；已收盘 K 线不足 60 根、波动率样本不足或数据异常时，预测列明确显示“暂不预测”，不会用线性外推硬填。
· 走势图右侧会画出预测锥：虚线为中位价路径，浅蓝带为 90% 概率区间，延伸到 60 分钟后；更长的 3/6/24 小时预测见表格与右栏，其中 24 小时只作区间参考。
· 方向卡片第一行是大字方向，第二行给出“什么价位会发生什么”（上破/下破/跌破/站上）和 10 分钟方向概率；45%–55% 显示“10分钟震荡/方向不明”，其余不足 60% 时显示“10分钟震荡”，确认后显示失效价位。置信度保留一位小数，45%–55% 同样显示“震荡/方向不明”；悬停可查看同形态样本数、有效命中数与 95% 命中率误差范围，30 条样本校准门槛保持不变。
· 右栏「关键位与目标区间」会显示距阻力/支撑的百分比、未来 10 分钟触及概率、波动压缩状态；模型漂移时提示哪些周期概率已收缩。正式位与预估位分开展示：预估位综合最近 3 根摆动高低点、前一日高低、0.15 ATR 缓冲和整数关口，只作候选参考，不承诺固定提前时间；待确认时为灰色虚线，实时价穿越后为黄色虚线并标“已穿越”；只有预估值与确认结构位在 0.05 ATR 内一致时才转为正式位。
· 表格“阈值”列两行：上面是当前触发线（* 表示按 ATR 自适应），下面是统计窗口内的实时涨跌幅，方便判断离触发还有多远。
· 最新价卡片与表格“最新价”是唯一视觉主角：表格最新价为 13pt 加粗并带强调底色；两者都按最近一次价格变化实时变绿（上涨 ↑）或变红（下跌 ↓），数据停滞时转灰。选中行使用半透明高亮，不会盖住最新价底色。预测列使用低饱和蓝灰，避免抢视觉。
· 右栏「预警详情与建议」会根据最近一条预警或当前临近/压缩/涨跌幅状态，给出可执行建议（追不追、止损参考、仓位），并显示最新 K 线开盘至今时长与盘口延迟。
· 预测价多显示 2 位小数，方便核对短时微小变动；所有预测只作短时参考，不是承诺价。
· 「波动概率」页用同样形态的历史绝对收益，给出未来 15/30/60 分钟出现 ≥0.5%/1%/2% 波动的概率，以及 P50/P80/P90 典型幅度；它回答“可能有多大波动”，不回答方向，也不是保证。
· 「市场情报」页接入 Gate 永续公开数据（资金费率、未平仓、15/60 分钟多空爆仓）、ForexFactory 宏观日历和中文加密新闻（默认金色财经、Odaily星球日报、律动 BlockBeats，英文源仅作全部中文源失败时的兜底）。国家、重要性和常见事件使用离线中文词库，未命中的日历事件显示“中文类别｜英文原名”，不调用在线翻译。数据来自其他交易所或媒体，只作背景参考；任一接口失败只影响该页，不影响行情与预警。宏观日历支持 http(s) 或本地 JSON 路径，本地 JSON 为数组，字段 title/country/date/impact/forecast/previous；日历接口限流时可改用本地文件。
· 「模型体检 → 预警效果」统计大幅波动、临近、压缩、量价预警后 15/30/60 分钟的延续率与平均最大有利/不利波动（MFE/MAE）；只统计预警后 1 小时内有 5 分钟 K 线缓存的样本，样本会随运行时间积累。
· 鼠标移到走势图 K 线上会显示十字线和该根的开高低收、涨跌幅、成交量；移出图表自动隐藏。
· 只有出现下一根 K 线，上一根才视为已收盘；预判、结算和指标都只使用已收盘 K 线。
· 波动预警按统计窗口内 K 线的最高/最低价计算最大波动，不再依赖轮询采样点；0/负值、NaN、高低价矛盾或异常跳变的脏数据会被丢弃。
· 声音、最低置信度、统计窗口、触发阈值、冷却、免打扰和品种预警设置在运行中修改立即生效；轮询间隔、周期、自选品种、WS 开关需停止后重新开始接收（输入框悬停有提示）。
· 令牌安全：接口为 HTTP，令牌会明文发送并以明文保存在本机；公共 K 线不需要令牌，建议留空，尤其不要在公共网络填写。

五、历史回测
· 「历史回测」页用爱交易历史 K 线逐根回放“突破后回踩确认”规则，只用当时已收盘的数据，不引入未来 K 线。
· 选择品种、周期和样本根数（最多 400 根）后点“开始回测”，会显示信号数、方向命中率、有效命中率，以及多空分开的命中情况。
· 回测样本受爱交易历史数据长度限制；信号较少时命中率波动很大，结果用于检验规则参数，不代表未来收益。

六、托盘常驻、开机自启与单实例
· 关闭主窗口会隐藏到右下角托盘继续运行，双击托盘图标恢复；右键托盘菜单可开始/停止接收或退出。
· 设置页勾选“开机自启”后，登录 Windows 会自动运行本程序。
· 同一时间只允许运行一个实例，重复双击只会提示，不会出现两份声音。
· 检查更新：在「设置」页填 GitHub 仓库（如 yourname/DeepcoinAlerter），程序读取最新 Release 里的 .exe 安装包；也可填 update.json 的 http(s) 地址或本地/共享路径。勾选“启动时自动检查并下载更新”后，发现新版本会自动下载并询问是否立即安装。发布时只需新建 Release、上传安装包，无需手动维护清单（也可手写 update.json 精确控制 sha256 与说明）。更新失败不会影响行情主功能。
· 配置导入导出：「设置」页可把品种、阈值、声音分类、免打扰时段、更新地址等导出为 JSON（不含令牌），换电脑后导入并重启即可恢复。

七、常见问题
· 提示“接口错误 22061000”：爱交易会员权限不足，换个周期或减少历史根数。
· 提示令牌无效或返回非 JSON：token 过期，重新按第 1 步抓一次并粘贴；也可以直接留空用公共行情。
· 某个品种一直无数据：确认代码格式为 交易所:交易对（如 BINANCE:ETHUSDT）。
· 图表为空但表格有数据：切换周期或等待 1~2 个刷新周期补齐历史。
· 杀毒软件提示风险：本程序用 PyInstaller 打包，部分杀软会对未签名程序误报；可将安装目录加入信任。安装包不包含任何个人令牌或账号信息，可放心转发。

八、风险提示
预判与建议由可解释的历史统计规则生成，不构成投资建议，也不保证收益。真实下单请自行判断并控制仓位。
'''


class MetricCard(QFrame):
    def __init__(self, name: 'str', parent=None) -> 'None':
        super().__init__(parent)
        self.setObjectName('metricCard')
        layout = QVBoxLayout(self)
        label = QLabel(name)
        label.setObjectName('metricName')
        self.value = QLabel('—')
        self.value.setObjectName('metricValue')
        layout.addWidget(label)
        layout.addWidget(self.value)


def _request_qthread_stop(worker) -> 'None':
    if worker is None or not worker.isRunning():
        return
    stop = getattr(worker, 'stop', None)
    if callable(stop):
        stop()
    else:
        worker.requestInterruption()


def _wait_qthread_stop(worker, timeout: 'int') -> 'None':
    if worker is None or not worker.isRunning():
        return
    if not worker.wait(timeout):
        worker.terminate()
        worker.wait()


def _stop_qthread(worker, timeout: 'int') -> 'None':
    _request_qthread_stop(worker)
    _wait_qthread_stop(worker, timeout)


class MainWindow(QMainWindow):
    def __init__(self, config: 'AppConfig', icon: 'QIcon | None'=None) -> 'None':
        super().__init__()
        self.config = config
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        self.store = SQLiteStore(self.config.database_path)
        self.broker = PaperBroker(store=self.store, starting_equity=self.config.starting_equity, fee_rate=self.config.taker_fee_rate, slippage_bps=self.config.slippage_bps, funding_rate_per_8h=self.config.funding_rate_per_8h)
        self.frames = {}
        self.marks = {}
        self.mark_timestamps = {}
        self.alerts = []
        self.market_worker = None
        self.backtest_worker = None
        self.aitrade_worker = None
        self.aitrade_stream = None
        self.market_context_worker = None
        self._aitrade_healthy = False
        self._update_worker = None
        self._update_manual = False
        self._force_quit = False
        self._closing = False
        self._shutdown_done = False
        self._chart_popup = None
        self.setWindowTitle('爱交易行情预判')
        self.setMinimumSize(1180, 760)
        self.resize(1480, 920)
        if icon is not None:
            self.setWindowIcon(icon)
        self._build_ui()
        self._load_saved_state()
        self.tray = QSystemTrayIcon(icon or self.style().standardIcon(self.style().StandardPixmap.SP_ComputerIcon), self)
        self.tray.setToolTip('爱交易行情预判')
        tray_menu = QMenu(self)
        show_action = QAction('显示主界面', self)
        show_action.triggered.connect(self._show_from_tray)
        start_action = QAction('开始接收爱交易', self)
        start_action.triggered.connect((lambda: self._start_aitrade(self.aitrade_widget.params())))
        stop_action = QAction('停止接收爱交易', self)
        stop_action.triggered.connect(self._stop_aitrade)
        quit_action = QAction('退出', self)
        quit_action.triggered.connect(self._quit_app)
        tray_menu.addAction(show_action)
        tray_menu.addAction(start_action)
        tray_menu.addAction(stop_action)
        tray_menu.addSeparator()
        tray_menu.addAction(quit_action)
        self.tray.setContextMenu(tray_menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.show()
        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self._refresh_clock)
        self.refresh_timer.start(1000)
        if (self.store.get_setting('first_run_done') or '0') != '1':
            QTimer.singleShot(600, self._show_first_run)
        if (self.store.get_setting('aitrade_auto_update') or '1') == '1':
            QTimer.singleShot(6000, lambda: self._check_update(False))

    def _show_first_run(self) -> 'None':
        self.store.set_setting('first_run_done', '1')
        QMessageBox.information(self, '首次使用', '欢迎使用爱交易行情预判：\n\n1. 不填令牌也能接收爱交易公共行情，令牌只是可选项。\n2. 在「实时分析」页填好品种（如 BINANCE:ETHUSDT），点“开始接收”即可。\n3. 双击品种表格的任意一行，可单独设置该品种的波动阈值或静音。\n4. 关闭窗口会隐藏到托盘继续监控；重复打开只会提示，不会出现两份声音。\n5. 若杀毒软件提示风险，属于 PyInstaller 未签名程序的常见误报，可加入信任；安装包不含任何个人令牌，可放心转发。\n\n更多细节见「使用说明」页。')

    def _build_ui(self) -> 'None':
        central = QWidget()
        root = QVBoxLayout(central)
        toolbar = QFrame()
        toolbar.setObjectName('toolbar')
        bar = QHBoxLayout(toolbar)
        title = QLabel('爱交易行情预判')
        title.setObjectName('appTitle')
        bar.addWidget(title)
        bar.addSpacing(18)
        self.symbol_combo = QComboBox()
        self.symbol_combo.addItems(self.config.instruments)
        self.timeframe_combo = QComboBox()
        self.timeframe_combo.addItems(self.config.timeframes)
        self.timeframe_combo.setCurrentText('15m')
        self.connect_button = QPushButton('连接公共行情')
        self.connect_button.setObjectName('primary')
        self.disconnect_button = QPushButton('断开')
        self.disconnect_button.setDisabled(True)
        self.connection_label = QLabel('未连接')
        self.connection_label.setObjectName('muted')
        self.aitrade_button = QPushButton('启动爱交易')
        self.aitrade_button.setToolTip('启动同目录下的 爱交易.exe')
        bar.addWidget(self.aitrade_button)
        bar.addStretch()
        mode = QLabel('仅保留爱交易行情与预判')
        mode.setObjectName('muted')
        bar.addWidget(mode)
        root.addWidget(toolbar)
        self.connect_button.clicked.connect(self.start_market_data)
        self.disconnect_button.clicked.connect(self.stop_market_data)
        self.aitrade_button.clicked.connect(self._launch_aitrade)
        self.symbol_combo.currentTextChanged.connect(self._selection_changed)
        self.timeframe_combo.currentTextChanged.connect(self._selection_changed)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._create_live_tab(), '实时分析')
        self.aitrade_widget = AitradeWidget(token=self.store.get_setting('aitrade_token') or '', symbols=self.store.get_setting('aitrade_symbols') or ','.join(DEFAULT_SYMBOLS[:2]), poll_seconds=float(self.store.get_setting('aitrade_poll') or 5), timeframe=self.store.get_setting('aitrade_timeframe') or '15m', sound_enabled=(self.store.get_setting('aitrade_sound') or '1') == '1', move_threshold_pct=float(self.store.get_setting('aitrade_move_pct') or 1.0), move_window_minutes=float(self.store.get_setting('aitrade_move_window') or 5), cooldown_seconds=float(self.store.get_setting('aitrade_cooldown') or 120), symbol_configs=self._load_symbol_configs(), quiet_enabled=(self.store.get_setting('aitrade_quiet_enabled') or '0') == '1', quiet_start=self.store.get_setting('aitrade_quiet_start') or '23:00', quiet_end=self.store.get_setting('aitrade_quiet_end') or '07:00', min_confidence=float(self.store.get_setting('aitrade_min_confidence') or 55), voice_enabled=(self.store.get_setting('aitrade_voice') or '1') == '1', ws_enabled=(self.store.get_setting('aitrade_ws') or '1') == '1', channels_enabled=(self.store.get_setting('aitrade_channels_enabled') or '1') == '1', store=self.store)
        self.aitrade_widget.start_requested.connect(self._start_aitrade)
        self.aitrade_widget.stop_requested.connect(self._stop_aitrade)
        self.aitrade_widget.configs_changed.connect(self._save_symbol_configs)
        self.aitrade_widget.sound_check.toggled.connect(self._on_sound_toggled)
        self.aitrade_widget.voice_check.toggled.connect(self._on_voice_toggled)
        self.aitrade_widget.conf_spin.valueChanged.connect(self._on_min_confidence_changed)
        self.aitrade_widget.window_spin.valueChanged.connect(self._on_move_config_changed)
        self.aitrade_widget.threshold_spin.valueChanged.connect(self._on_move_config_changed)
        self.aitrade_widget.cooldown_spin.valueChanged.connect(self._on_move_config_changed)
        self.aitrade_widget.quiet_check.toggled.connect(self._on_quiet_changed)
        self.aitrade_widget.quiet_start.timeChanged.connect(self._on_quiet_changed)
        self.aitrade_widget.quiet_end.timeChanged.connect(self._on_quiet_changed)
        self.aitrade_widget.channels_enabled_changed.connect(self._on_channels_enabled_changed)
        self.aitrade_widget.set_channel_params(self._channel_params())
        self.tabs.addTab(self.aitrade_widget, '实时分析')
        self.aitrade_history = AitradeHistoryWidget(self.store)
        self.tabs.addTab(self.aitrade_history, '预警记录')
        self.aitrade_health = AitradeHealthWidget(self.store)
        self.tabs.addTab(self.aitrade_health, '模型体检')
        self.alerts_widget = AlertsWidget()
        self.alerts_widget.acknowledge_requested.connect(self._acknowledge_alert)
        self.tabs.addTab(self.alerts_widget, '预警记录')
        self.backtest_widget = BacktestWidget()
        self.backtest_widget.run_requested.connect(self._run_backtest)
        self.tabs.addTab(self.backtest_widget, '历史回测')
        self.paper_widget = PaperWidget()
        self.paper_widget.manual_order_requested.connect(self._manual_order)
        self.paper_widget.close_requested.connect(self._close_position)
        self.paper_widget.kill_requested.connect(self._kill_switch)
        self.paper_widget.reset_requested.connect(self._reset_kill_switch)
        self.paper_widget.auto_changed.connect(self._auto_changed)
        self.tabs.addTab(self.paper_widget, '模拟盘')
        self.aitrade_backtest = AitradeBacktestWidget(default_symbol=(self.aitrade_widget.symbols_edit.text().split(',')[0].strip() or 'BINANCE:ETHUSDT'), default_timeframe=self.aitrade_widget.timeframe_combo.currentText())
        self.tabs.addTab(self.aitrade_backtest, '历史回测')
        self.volatility_widget = VolatilityWidget()
        self.tabs.addTab(self.volatility_widget, '波动概率')
        self.market_intel = MarketIntelWidget()
        self.tabs.addTab(self.market_intel, '市场情报')
        self.tabs.addTab(self._create_settings_tab(), '设置')
        self.tabs.addTab(self._create_help_tab(), '使用说明')
        self.tabs.setTabVisible(0, False)
        self.tabs.setTabVisible(4, False)
        self.tabs.setTabVisible(5, False)
        self.tabs.setTabVisible(6, False)
        self.tabs.setCurrentWidget(self.aitrade_widget)
        root.addWidget(self.tabs)
        self.setCentralWidget(central)
        self.statusBar().showMessage('准备就绪 · 数据源：爱交易公共行情')

    def _create_live_tab(self) -> 'QWidget':
        tab = QWidget()
        layout = QVBoxLayout(tab)
        cards = QGridLayout()
        self.price_card = MetricCard('最新价')
        self.trend_card = MetricCard('多周期趋势')
        self.atr_card = MetricCard('15m ATR / 价格')
        self.risk_card = MetricCard('最新波动预警')
        self.delay_card = MetricCard('数据状态')
        for index, card in enumerate([self.price_card, self.trend_card, self.atr_card, self.risk_card, self.delay_card]):
            cards.addWidget(card, 0, index)
        layout.addLayout(cards)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        chart_box = QWidget()
        chart_layout = QVBoxLayout(chart_box)
        chart_layout.setContentsMargins(0, 0, 0, 0)
        chart_bar = QHBoxLayout()
        self.popup_chart_btn = QPushButton('放大查看 ↗')
        self.popup_chart_btn.clicked.connect(self._toggle_chart_popup)
        chart_bar.addWidget(self.popup_chart_btn)
        chart_bar.addStretch(1)
        hint = QLabel('滚轮缩放 · 拖拽平移 · 双击图表放大')
        hint.setObjectName('muted')
        chart_bar.addWidget(hint)
        chart_layout.addLayout(chart_bar)
        self.chart = MarketChart()
        self.chart.double_clicked.connect(self._toggle_chart_popup)
        chart_layout.addWidget(self.chart)
        splitter.addWidget(chart_box)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        analysis_title = QLabel('当前分析')
        analysis_title.setObjectName('sectionTitle')
        right_layout.addWidget(analysis_title)
        self.analysis_label = QLabel('连接公共行情后显示多周期趋势、波动风险和预警依据。')
        self.analysis_label.setWordWrap(True)
        self.analysis_label.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.analysis_label.setMinimumWidth(280)
        right_layout.addWidget(self.analysis_label)
        right_layout.addWidget(QLabel('最近预警'))
        self.recent_alerts = QListWidget()
        self.recent_alerts.itemDoubleClicked.connect((lambda _: self.tabs.setCurrentWidget(self.alerts_widget)))
        right_layout.addWidget(self.recent_alerts)
        note = QLabel('提示：大波动不等于确定方向；“方向不明”不会触发模拟自动开仓。')
        note.setObjectName('muted')
        note.setWordWrap(True)
        right_layout.addWidget(note)
        splitter.addWidget(right)
        splitter.setSizes([900, 330])
        layout.addWidget(splitter)
        return tab

    def _create_settings_tab(self) -> 'QWidget':
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        group = QGroupBox('本地数据与启动')
        form = QFormLayout(group)
        self.rest_url = QLineEdit(self.config.rest_base_url)
        self.rest_url.setReadOnly(True)
        self.poll_seconds = QDoubleSpinBox()
        self.poll_seconds.setRange(5, 300)
        self.poll_seconds.setValue(self.config.rest_poll_seconds)
        self.poll_seconds.setSuffix(' 秒')
        self.cooldown = QSpinBox()
        self.cooldown.setRange(1, 240)
        self.cooldown.setValue(self.config.alert_cooldown_minutes)
        self.cooldown.setSuffix(' 分钟')
        self.history = QSpinBox()
        self.history.setRange(100, 300)
        self.history.setValue(self.config.history_limit)
        self.history.setSuffix(' 根/周期')
        self.retention = QSpinBox()
        self.retention.setRange(7, 365)
        self.retention.setValue(30)
        self.retention.setSuffix(' 天')
        self.data_path = QLineEdit(str(self.config.data_dir))
        self.data_path.setReadOnly(True)
        self.autostart_check = QCheckBox('登录 Windows 后自动启动')
        self.autostart_check.setChecked(autostart.is_enabled())
        self.autostart_check.toggled.connect(self._autostart_changed)
        save = QPushButton('保存设置')
        save.clicked.connect(self._save_settings)
        # Deepcoin 行情入口已隐藏，保留控件对象以兼容既有设置读写




        form.addRow('预判记录保留', self.retention)
        form.addRow('本地数据目录', self.data_path)
        form.addRow('开机自启', self.autostart_check)
        form.addRow(save)
        layout.addWidget(group)
        sound_group = QGroupBox('提示音分类与频率上限')
        sound_form = QFormLayout(sound_group)
        try:
            saved_categories = json.loads(self.store.get_setting('aitrade_sound_categories') or '{}')
        except ValueError:
            saved_categories = {}
        defaults = {'volatility': True, 'proximity': True, 'squeeze': True, 'volume': False, 'channel': True}
        labels = {'volatility': '大幅波动', 'proximity': '临近关键位', 'squeeze': '波动压缩', 'volume': '量价异常', 'channel': 'ATR共振'}
        self.sound_category_checks = {}
        category_row = QHBoxLayout()
        for key, label in labels.items():
            check = QCheckBox(label)
            check.setChecked(bool(saved_categories.get(key, defaults[key])))
            check.toggled.connect(self._on_sound_category_changed)
            self.sound_category_checks[key] = check
            category_row.addWidget(check)
        category_row.addStretch()
        category_holder = QWidget()
        category_holder.setLayout(category_row)
        self.alert_rate_spin = QSpinBox()
        self.alert_rate_spin.setRange(1, 30)
        self.alert_rate_spin.setValue(int(self.store.get_setting('aitrade_alert_rate') or 8))
        self.alert_rate_spin.setSuffix(' 条/分钟')
        self.alert_rate_spin.setToolTip('所有品种合计每分钟最多弹出的提醒条数；超出部分仍写入记录，但不再弹出。')
        self.alert_rate_spin.valueChanged.connect(self._on_alert_rate_changed)
        sound_form.addRow('提示音分类', category_holder)
        sound_form.addRow('全局提醒上限', self.alert_rate_spin)
        layout.addWidget(sound_group)
        channel_group = QGroupBox('ATR通道参数（改动后立即生效）')
        channel_form = QFormLayout(channel_group)
        channel_values = self._channel_params()
        self.channel_spins = {}
        channel_specs = (
            ('激进', 'n1', 'm1', 10, 600, 1.0, 12.0),
            ('保守', 'n2', 'm2', 20, 900, 2.0, 24.0),
            ('大级别', 'n3', 'm3', 40, 1440, 3.0, 48.0),
        )
        for label, nkey, mkey, nmin, nmax, mmin, mmax in channel_specs:
            nspin = QSpinBox()
            nspin.setRange(nmin, nmax)
            nspin.setSingleStep(10)
            nspin.setSuffix(' 根')
            nspin.setValue(int(channel_values[nkey]))
            mspin = QDoubleSpinBox()
            mspin.setRange(mmin, mmax)
            mspin.setSingleStep(0.5)
            mspin.setDecimals(1)
            mspin.setSuffix(' ×ATR')
            mspin.setValue(float(channel_values[mkey]))
            nspin.valueChanged.connect(self._on_channel_params_changed)
            mspin.valueChanged.connect(self._on_channel_params_changed)
            self.channel_spins[nkey] = nspin
            self.channel_spins[mkey] = mspin
            row = QHBoxLayout()
            row.addWidget(nspin)
            row.addWidget(QLabel('周期 × 倍数'))
            row.addWidget(mspin)
            row.addStretch()
            holder = QWidget()
            holder.setLayout(row)
            channel_form.addRow(f'{label}通道', holder)
        self.channel_fill_checks = {}
        fill_row = QHBoxLayout()
        for key, label in (('fill1', '激进填充'), ('fill2', '保守填充'), ('fill3', '大级别填充')):
            check = QCheckBox(label)
            check.setChecked(bool(channel_values.get(key, key == 'fill1')))
            check.setToolTip('在净中值与通道线之间画半透明趋势带，与原脚本的 fill 开关一致。')
            check.toggled.connect(self._on_channel_params_changed)
            self.channel_fill_checks[key] = check
            fill_row.addWidget(check)
        fill_row.addStretch()
        fill_holder = QWidget()
        fill_holder.setLayout(fill_row)
        channel_form.addRow('趋势填充', fill_holder)
        self.channel_touch_spin = QDoubleSpinBox()
        self.channel_touch_spin.setRange(0.05, 1.0)
        self.channel_touch_spin.setSingleStep(0.05)
        self.channel_touch_spin.setDecimals(2)
        self.channel_touch_spin.setSuffix(' ×ATR')
        self.channel_touch_spin.setValue(float(channel_values['touch']))
        self.channel_touch_spin.setToolTip('价格进入防线多少 ATR 以内算触碰；缩小时只标注更贴边的触碰。')
        self.channel_touch_spin.valueChanged.connect(self._on_channel_params_changed)
        self.channel_rearm_spin = QDoubleSpinBox()
        self.channel_rearm_spin.setRange(0.05, 5.0)
        self.channel_rearm_spin.setSingleStep(0.05)
        self.channel_rearm_spin.setDecimals(2)
        self.channel_rearm_spin.setSuffix(' ×ATR')
        self.channel_rearm_spin.setValue(float(channel_values['rearm']))
        self.channel_rearm_spin.setToolTip('价格离开防线超过该距离后才重新布防，避免横盘贴线反复报警；需不小于触碰容差。')
        self.channel_rearm_spin.valueChanged.connect(self._on_channel_params_changed)
        self.channel_window_spin = QSpinBox()
        self.channel_window_spin.setRange(0, 20)
        self.channel_window_spin.setSuffix(' 根')
        self.channel_window_spin.setValue(int(channel_values['window']))
        self.channel_window_spin.setToolTip('多档翻多/翻空在该窗口内先后出现也算共振；0 表示必须在同一根 K 线内。')
        self.channel_window_spin.valueChanged.connect(self._on_channel_params_changed)
        self.channel_count_spin = QSpinBox()
        self.channel_count_spin.setRange(2, 3)
        self.channel_count_spin.setSuffix(' 档')
        self.channel_count_spin.setValue(int(channel_values['count']))
        self.channel_count_spin.setToolTip('多少档通道同时给出同向信号才算共振；2 档更容易触发，3 档更保守。')
        self.channel_count_spin.valueChanged.connect(self._on_channel_params_changed)
        channel_form.addRow('触碰容差', self.channel_touch_spin)
        channel_form.addRow('重置距离', self.channel_rearm_spin)
        channel_form.addRow('共振档数', self.channel_count_spin)
        channel_form.addRow('共振窗口', self.channel_window_spin)
        channel_hint = QLabel('三档通道用 Wilder ATR 生成，通道只沿有利方向收缩（棘轮）；只有共振支撑/压力或共振翻多/翻空才响铃，单档触碰只画图。节奏偏快可缩短周期或降低倍数，偏稳则相反。')
        channel_hint.setObjectName('muted')
        channel_hint.setWordWrap(True)
        channel_form.addRow(channel_hint)
        layout.addWidget(channel_group)
        context_group = QGroupBox('市场情报（外部参考）')
        context_form = QFormLayout(context_group)
        self.context_enabled = QCheckBox('启用 Gate 永续杠杆/爆仓、宏观日历与新闻')
        self.context_enabled.setChecked((self.store.get_setting('context_enabled') or '1') == '1')
        self.context_refresh = QSpinBox()
        self.context_refresh.setRange(30, 600)
        try:
            refresh_value = int(self.store.get_setting('context_refresh') or 60)
        except ValueError:
            refresh_value = 60
        self.context_refresh.setValue(max(30, min(600, refresh_value)))
        self.context_refresh.setSuffix(' 秒')
        self.calendar_url_edit = QLineEdit(self.store.get_setting('context_calendar_url') or DEFAULT_CALENDAR_URL)
        self.calendar_url_edit.setToolTip('可填 http(s) 地址，或本地 JSON 文件路径；接口限流时可改成本地文件。')
        self.news_url_edit = QLineEdit(normalize_news_setting(self.store.get_setting('context_news_url')))
        self.news_url_edit.setToolTip('多个新闻源用逗号分隔；默认依次聚合三个中文加密源，全部失败时才使用英文兜底。')
        self.gate_base_edit = QLineEdit(self.store.get_setting('context_gate_base') or DEFAULT_GATE_BASE)
        context_hint = QLabel('数据来自 Gate 永续、ForexFactory 与中文加密媒体，只作背景参考；任一接口失败只影响「市场情报」页，不影响行情与预警。日历接口限流时，可把本地 JSON 路径填到“宏观日历”。')
        context_hint.setObjectName('muted')
        context_hint.setWordWrap(True)
        context_form.addRow(self.context_enabled)
        context_form.addRow('刷新间隔', self.context_refresh)
        context_form.addRow('宏观日历', self.calendar_url_edit)
        context_form.addRow('新闻源（逗号分隔）', self.news_url_edit)
        context_form.addRow('Gate 接口', self.gate_base_edit)
        context_form.addRow(context_hint)
        layout.addWidget(context_group)
        config_group = QGroupBox('配置导入 / 导出')
        config_row = QHBoxLayout(config_group)
        export_button = QPushButton('导出配置')
        export_button.clicked.connect(self._export_config)
        import_button = QPushButton('导入配置')
        import_button.clicked.connect(self._import_config)
        config_hint = QLabel('导出为 JSON（含品种、阈值、声音、免打扰、更新地址等设置，不含令牌）。')
        config_hint.setObjectName('muted')
        config_hint.setWordWrap(True)
        config_row.addWidget(export_button)
        config_row.addWidget(import_button)
        config_row.addWidget(config_hint)
        config_row.addStretch()
        layout.addWidget(config_group)
        update_group = QGroupBox('版本与自动更新')
        update_form = QFormLayout(update_group)
        self.version_label = QLabel(f'当前版本 {__version__}')
        self.update_url_edit = QLineEdit(self.store.get_setting('update_url') or DEFAULT_UPDATE_SOURCE)
        self.update_url_edit.setPlaceholderText('owner/repo 或 https://github.com/owner/repo，也支持 update.json')
        self.update_url_edit.setToolTip('填 GitHub 仓库（如 yourname/DeepcoinAlerter），程序会读取最新 Release 里的 .exe；\n也可以填 update.json 的 http(s) 地址或本地/共享路径。\nGitHub 方式无需手动维护 update.json，只要发 Release 并上传安装包。')
        self.auto_update_check = QCheckBox('启动时自动检查并下载更新')
        self.auto_update_check.setChecked((self.store.get_setting('aitrade_auto_update') or '1') == '1')
        self.auto_update_check.toggled.connect((lambda enabled: self.store.set_setting('aitrade_auto_update', '1' if enabled else '0')))
        self.update_url_edit.editingFinished.connect((lambda: self.store.set_setting('update_url', self.update_url_edit.text().strip())))
        self.update_status_label = QLabel('未检查')
        self.update_status_label.setObjectName('muted')
        self.update_status_label.setWordWrap(True)
        self.check_update_button = QPushButton('检查更新')
        self.check_update_button.clicked.connect((lambda: self._check_update(True)))
        update_row = QHBoxLayout()
        update_row.addWidget(self.check_update_button)
        update_row.addWidget(self.update_status_label)
        update_row.addStretch()
        update_holder = QWidget()
        update_holder.setLayout(update_row)
        update_form.addRow('当前版本', self.version_label)
        update_form.addRow('更新源', self.update_url_edit)
        update_form.addRow(self.auto_update_check)
        update_form.addRow(update_holder)
        layout.addWidget(update_group)
        info = QLabel('当前版本使用爱交易数据，提供实时分析、预警记录与历史回测。\n爱交易数据：令牌可选，留空也能接收公共行情；令牌只保存在本机数据库。\n声音预警：大幅波动超过触发线时播放提示音并弹托盘通知；阈值与统计窗口可在「实时分析」页调整，双击品种行可按品种单独覆盖或静音。\n降噪：支持最低置信度过滤、免打扰时段，以及多品种同时波动合并为一条提醒。\n预警记录：只使用已收盘 K 线，方向确认与波动事件会落库；「预警记录」页可查看命中率、置信度校准并导出 CSV；记录超过保留天数后启动时自动清理。\n真实交易：未开放。本软件不收集 APIKey、SecretKey、Passphrase，不读取浏览器 Cookie。\n预警模型：可解释规则，不承诺预测收益；命中率仅统计已结算的预判，历史表现不代表未来。')
        info.setObjectName('muted')
        info.setWordWrap(True)
        layout.addWidget(info)
        layout.addStretch()
        scroll.setWidget(inner)
        outer.addWidget(scroll)
        return tab

    def _launch_aitrade(self) -> 'None':
        from app.integration.launcher import launch_aitrade

        ok, message = launch_aitrade()
        self.statusBar().showMessage(message, 6000)
        if not ok:
            QMessageBox.warning(self, '爱交易', message)

    def _start_aitrade(self, parameters: 'dict') -> 'None':
        if self.aitrade_worker is not None and self.aitrade_worker.isRunning():
            return
        token = parameters.get('token', '').strip()
        symbols = parameters.get('symbols') or []
        if not symbols:
            self.aitrade_widget.show_error('请至少填写一个品种，如 BINANCE:ETHUSDT')
            return
        if token:
            self.statusBar().showMessage('提示：令牌会通过 HTTP 明文发送并保存在本机，公共行情建议留空', 8000)
        symbol_configs = parameters.get('symbol_configs') or {}
        ws_enabled = bool(parameters.get('ws_enabled', True))
        quiet_enabled = bool(parameters.get('quiet_enabled'))
        quiet_start = parameters.get('quiet_start') or '23:00'
        quiet_end = parameters.get('quiet_end') or '07:00'
        sound_categories = self._sound_categories()
        channel_params = self._channel_params()
        channels_enabled = self.aitrade_widget.channel_check.isChecked()
        max_alerts = int(self.alert_rate_spin.value())
        for key, value in (('aitrade_token', token), ('aitrade_symbols', ','.join(symbols)), ('aitrade_timeframe', parameters['timeframe']), ('aitrade_poll', str(parameters['poll_seconds'])), ('aitrade_sound', '1' if parameters.get('sound_enabled') else '0'), ('aitrade_voice', '1' if parameters.get('voice_enabled') else '0'), ('aitrade_move_pct', str(parameters.get('move_threshold_pct', 1.0))), ('aitrade_move_window', str(parameters.get('move_window_minutes', 5.0))), ('aitrade_cooldown', str(parameters.get('cooldown_seconds', 120.0))), ('aitrade_symbol_configs', json.dumps(symbol_configs, ensure_ascii=False)), ('aitrade_quiet_enabled', '1' if quiet_enabled else '0'), ('aitrade_quiet_start', quiet_start), ('aitrade_quiet_end', quiet_end), ('aitrade_min_confidence', str(parameters.get('min_confidence', 55.0))), ('aitrade_ws', '1' if ws_enabled else '0'), ('aitrade_sound_categories', json.dumps(sound_categories, ensure_ascii=False)), ('aitrade_alert_rate', str(max_alerts)), ('aitrade_channels_enabled', '1' if channels_enabled else '0')):
            self.store.set_setting(key, value)
        self._stop_aitrade_stream()
        if ws_enabled:
            self.aitrade_stream = AitradeStreamWorker(symbols, interval=1.0, parent=self)
            self.aitrade_stream.health_changed.connect(self._on_stream_health)
            self.aitrade_widget.set_stream_status(False, '连接中…')
            self.aitrade_stream.start()
        worker = AitradeWorker(token=token, symbols=symbols, timeframe=parameters['timeframe'], poll_seconds=parameters['poll_seconds'], move_threshold_pct=parameters.get('move_threshold_pct', 1.0), move_window_minutes=parameters.get('move_window_minutes', 5.0), cooldown_seconds=parameters.get('cooldown_seconds', 120.0), store=self.store, symbol_configs=symbol_configs, quiet_range=(quiet_start, quiet_end) if quiet_enabled else None, min_confidence=float(parameters.get('min_confidence', 55.0)), sound_enabled=bool(parameters.get('sound_enabled', True)), stream=self.aitrade_stream if ws_enabled else None, sound_categories=sound_categories, max_alerts_per_minute=max_alerts, channel_params=channel_params, channels_enabled=channels_enabled, parent=self)
        worker.snapshot_ready.connect(self.aitrade_widget.show_snapshot)
        worker.snapshot_ready.connect(self.volatility_widget.update_snapshot)
        worker.volatility_alert.connect(self._on_aitrade_volatility)
        worker.health_changed.connect(self._on_aitrade_health)
        worker.error_occurred.connect(self.aitrade_widget.show_error)
        worker.finished.connect((lambda: self.aitrade_widget.set_running(False)))
        self.aitrade_worker = worker
        self.aitrade_widget.set_channel_params(channel_params)
        self.aitrade_widget.set_running(True)
        self.aitrade_widget.set_stale(False)
        worker.start()
        self._start_market_context(symbols)

    def _stop_aitrade(self) -> 'None':
        worker = self.aitrade_worker
        _stop_qthread(worker, 7000)
        self._stop_aitrade_stream()
        self._stop_market_context()
        self.aitrade_widget.set_running(False)
        self.aitrade_widget.set_stale(True)
        self.volatility_widget.clear()
        self.market_intel.clear()

    def _start_market_context(self, symbols: 'list[str]') -> 'None':
        self._stop_market_context()
        if (self.store.get_setting('context_enabled') or '1') != '1':
            self.market_intel.clear()
            self.market_intel.updated_label.setText('市场情报已关闭（可在设置页开启）')
            return
        if not symbols:
            return
        try:
            refresh_seconds = int(self.store.get_setting('context_refresh') or 60)
        except ValueError:
            refresh_seconds = 60
        worker = MarketContextWorker(
            symbols,
            gate_base=self.store.get_setting('context_gate_base') or DEFAULT_GATE_BASE,
            calendar_url=self.store.get_setting('context_calendar_url') or DEFAULT_CALENDAR_URL,
            news_url=normalize_news_setting(self.store.get_setting('context_news_url')),
            refresh_seconds=refresh_seconds,
            cache_path=self.config.data_dir / 'market_context_cache.json',
            parent=self,
        )
        worker.context_ready.connect(self.market_intel.update_context)
        self.market_context_worker = worker
        self.market_intel.updated_label.setText('正在获取市场情报…')
        worker.start()

    def _stop_market_context(self) -> 'None':
        worker = self.market_context_worker
        self.market_context_worker = None
        _stop_qthread(worker, 3000)

    def _stop_aitrade_stream(self) -> 'None':
        stream = self.aitrade_stream
        self.aitrade_stream = None
        _stop_qthread(stream, 6000)

    def _on_stream_health(self, healthy: 'bool', message: 'str') -> 'None':
        self.aitrade_widget.set_stream_status(healthy, message)
        self._aitrade_healthy = False
        if self.tabs.currentWidget() is self.aitrade_history:
            self.aitrade_history.refresh()

    def _on_aitrade_volatility(self, info: 'dict') -> 'None':
        self.aitrade_widget.show_volatility_alert(info)
        items = info.get('items') or [info]
        actionable = any(item.get('actionable', True) for item in items)
        if not info.get('quiet') and actionable:
            self.tray.showMessage(info.get('title', '爱交易波动预警'), info.get('message', ''), QSystemTrayIcon.MessageIcon.Warning, 8000)
        self.statusBar().showMessage(info.get('message', ''), 8000)
        if self.tabs.currentWidget() is self.aitrade_history:
            self.aitrade_history.refresh()

    def _on_aitrade_health(self, healthy: 'bool', message: 'str') -> 'None':
        if healthy:
            was_healthy = self._aitrade_healthy
            self._aitrade_healthy = True
            self.aitrade_widget.set_stale(False)
            self.aitrade_widget.status_label.setText(message)
            if not was_healthy:
                self.statusBar().showMessage(message, 4000)
            return
        self.aitrade_widget.show_error(message)
        self.aitrade_widget.set_stale(True)
        if self._aitrade_healthy:
            self.tray.showMessage('爱交易行情断开', message or '行情连接中断，正在自动重试', QSystemTrayIcon.MessageIcon.Warning, 8000)
        self._aitrade_healthy = False

    def _show_from_tray(self) -> 'None':
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _tray_activated(self, reason) -> 'None':
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._show_from_tray()

    def _quit_app(self) -> 'None':
        self._force_quit = True
        self.close()

    def _autostart_changed(self, enabled: 'bool') -> 'None':
        if autostart.set_enabled(enabled):
            return
        self.autostart_check.blockSignals(True)
        self.autostart_check.setChecked(False)
        self.autostart_check.blockSignals(False)
        QMessageBox.information(self, '开机自启', '源码运行模式不写开机自启，请使用安装版。')

    def _create_help_tab(self) -> 'QWidget':
        tab = QWidget()
        layout = QVBoxLayout(tab)
        view = QTextEdit()
        view.setReadOnly(True)
        view.setPlainText(HELP_TEXT)
        layout.addWidget(view)
        return tab

    def _load_saved_state(self) -> 'None':
        poll = self.store.get_setting('poll_seconds')
        cooldown = self.store.get_setting('alert_cooldown_minutes')
        auto = self.store.get_setting('paper_auto')
        history = self.store.get_setting('history_limit')
        if history:
            self.history.setValue(int(history))
            self.config.history_limit = int(history)
        retention = self.store.get_setting('aitrade_retention_days')
        if retention:
            self.retention.setValue(int(retention))
        try:
            self.store.prune_aitrade_events(self.retention.value())
            self.store.prune_forecast_samples(self.retention.value())
        except Exception:
            pass
        if poll:
            self.poll_seconds.setValue(float(poll))
            self.config.rest_poll_seconds = float(poll)
        if cooldown:
            self.cooldown.setValue(int(cooldown))
            self.config.alert_cooldown_minutes = int(cooldown)
        self.paper_widget.auto.setChecked(auto == '1')
        for inst_id in self.config.instruments:
            self.frames[inst_id] = {timeframe: candles_to_frame(self.store.load_candles(inst_id, timeframe, self.config.history_limit)) for timeframe in self.config.timeframes}
        saved = self.store.load_alerts(limit=200)
        self.alerts = list(saved)
        self.alerts_widget.add_alerts(saved)
        self._update_recent_alerts()
        self._update_paper()
        self._update_live_view()

    def _save_settings(self) -> 'None':
        self.config.rest_poll_seconds = self.poll_seconds.value()
        self.config.alert_cooldown_minutes = self.cooldown.value()
        self.config.history_limit = self.history.value()
        self.store.set_setting('poll_seconds', str(self.config.rest_poll_seconds))
        self.store.set_setting('alert_cooldown_minutes', str(self.config.alert_cooldown_minutes))
        self.store.set_setting('history_limit', str(self.config.history_limit))
        self.store.set_setting('aitrade_retention_days', str(self.retention.value()))
        self.store.set_setting('update_url', self.update_url_edit.text().strip())
        self.store.set_setting('aitrade_auto_update', '1' if self.auto_update_check.isChecked() else '0')
        self.store.set_setting('context_enabled', '1' if self.context_enabled.isChecked() else '0')
        self.store.set_setting('context_refresh', str(self.context_refresh.value()))
        self.store.set_setting('context_calendar_url', self.calendar_url_edit.text().strip())
        self.store.set_setting('context_news_url', self.news_url_edit.text().strip())
        self.store.set_setting('context_gate_base', self.gate_base_edit.text().strip())
        self.store.set_setting('aitrade_channel_params', json.dumps(self._channel_params_from_controls(), ensure_ascii=False))
        if self.aitrade_worker is not None and self.aitrade_worker.isRunning():
            self._start_market_context(self.aitrade_worker.symbols)
        try:
            self.store.prune_aitrade_events(self.retention.value())
            self.store.prune_forecast_samples(self.retention.value())
        except Exception:
            pass
        self.statusBar().showMessage('设置已保存', 6000)

    def _load_symbol_configs(self) -> 'dict':
        raw = self.store.get_setting('aitrade_symbol_configs') or ''
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def _save_symbol_configs(self, configs: 'dict') -> 'None':
        self.store.set_setting('aitrade_symbol_configs', json.dumps(configs, ensure_ascii=False))
        worker = self.aitrade_worker
        if worker is not None:
            worker.set_symbol_configs(configs)

    def _on_sound_toggled(self, enabled: 'bool') -> 'None':
        try:
            self.store.set_setting('aitrade_sound', '1' if enabled else '0')
        except Exception:
            pass
        worker = self.aitrade_worker
        if worker is not None:
            worker.set_sound_enabled(enabled)

    def _on_voice_toggled(self, enabled: 'bool') -> 'None':
        try:
            self.store.set_setting('aitrade_voice', '1' if enabled else '0')
        except Exception:
            pass

    def _on_min_confidence_changed(self, value: 'float') -> 'None':
        self.store.set_setting('aitrade_min_confidence', str(value))
        worker = self.aitrade_worker
        if worker is not None:
            worker.set_min_confidence(value)

    def _on_move_config_changed(self, *_args) -> 'None':
        widget = self.aitrade_widget
        self.store.set_setting('aitrade_move_window', str(widget.window_spin.value()))
        self.store.set_setting('aitrade_move_pct', str(widget.threshold_spin.value()))
        self.store.set_setting('aitrade_cooldown', str(float(widget.cooldown_spin.value())))
        worker = self.aitrade_worker
        if worker is not None:
            worker.set_default_move(widget.window_spin.value(), widget.threshold_spin.value(), float(widget.cooldown_spin.value()))

    def _on_quiet_changed(self, *_args) -> 'None':
        widget = self.aitrade_widget
        enabled = widget.quiet_check.isChecked()
        start = widget.quiet_start.time().toString('HH:mm')
        end = widget.quiet_end.time().toString('HH:mm')
        self.store.set_setting('aitrade_quiet_enabled', '1' if enabled else '0')
        self.store.set_setting('aitrade_quiet_start', start)
        self.store.set_setting('aitrade_quiet_end', end)
        worker = self.aitrade_worker
        if worker is None:
            return
        worker.set_quiet((start, end) if enabled else None)

    def _sound_categories(self) -> 'dict':
        return {key: check.isChecked() for key, check in self.sound_category_checks.items()}

    def _on_sound_category_changed(self, *_args) -> 'None':
        categories = self._sound_categories()
        self.store.set_setting('aitrade_sound_categories', json.dumps(categories, ensure_ascii=False))
        worker = self.aitrade_worker
        if worker is not None:
            worker.set_sound_categories(categories)

    def _channel_params(self) -> 'dict':
        raw = self.store.get_setting('aitrade_channel_params') or ''
        values = None
        if raw:
            try:
                values = json.loads(raw)
            except ValueError:
                values = None
        return normalize_params(values)

    def _channel_params_from_controls(self) -> 'dict':
        values = {key: spin.value() for key, spin in self.channel_spins.items()}
        values['touch'] = self.channel_touch_spin.value()
        values['rearm'] = self.channel_rearm_spin.value()
        values['count'] = self.channel_count_spin.value()
        values['window'] = self.channel_window_spin.value()
        values.update({key: check.isChecked() for key, check in self.channel_fill_checks.items()})
        return normalize_params(values)

    def _on_channel_params_changed(self, *_args) -> 'None':
        values = self._channel_params_from_controls()
        self.store.set_setting('aitrade_channel_params', json.dumps(values, ensure_ascii=False))
        self.aitrade_widget.set_channel_params(values)
        worker = self.aitrade_worker
        if worker is not None:
            worker.set_channel_params(values)

    def _on_channels_enabled_changed(self, enabled: 'bool') -> 'None':
        self.store.set_setting('aitrade_channels_enabled', '1' if enabled else '0')
        worker = self.aitrade_worker
        if worker is not None:
            worker.set_channels_enabled(bool(enabled))

    def _on_alert_rate_changed(self, value: 'int') -> 'None':
        self.store.set_setting('aitrade_alert_rate', str(int(value)))
        worker = self.aitrade_worker
        if worker is not None:
            worker.set_alert_rate_limit(int(value))

    def _export_config(self) -> 'None':
        default = f"爱交易行情预判配置_{datetime.now().strftime('%Y%m%d_%H%M')}.json"
        path, _selected = QFileDialog.getSaveFileName(self, '导出配置', default, 'JSON 文件 (*.json)')
        if not path:
            return
        try:
            snapshot = self.store.settings_snapshot()
            snapshot.pop('aitrade_token', None)
            payload = {'app': 'DeepcoinAlerter', 'version': __version__, 'exported_at': datetime.now().astimezone().isoformat(timespec='seconds'), 'settings': snapshot}
            Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as exc:
            QMessageBox.warning(self, '导出配置', f'写入失败：{exc}')
            return
        QMessageBox.information(self, '导出配置', f'已导出 {len(snapshot)} 项设置（不含令牌）。\n导入后重启程序生效。')

    def _import_config(self) -> 'None':
        path, _selected = QFileDialog.getOpenFileName(self, '导入配置', '', 'JSON 文件 (*.json)')
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, '导入配置', f'读取失败：{exc}')
            return
        settings = data.get('settings') if isinstance(data, dict) else None
        if not isinstance(settings, dict):
            QMessageBox.warning(self, '导入配置', '文件格式不正确：缺少 settings 对象。')
            return
        settings = {key: value for key, value in settings.items() if key != 'aitrade_token'}
        try:
            count = self.store.import_settings(settings)
        except Exception as exc:
            QMessageBox.warning(self, '导入配置', f'导入失败：{exc}')
            return
        QMessageBox.information(self, '导入配置', f'已导入 {count} 项设置。\n请重启程序后生效。')

    def _check_update(self, manual: 'bool') -> 'None':
        if self._update_worker is not None and self._update_worker.isRunning():
            if manual:
                QMessageBox.information(self, '检查更新', '正在检查或下载更新，请稍候。')
            return
        source = self.update_url_edit.text().strip() or (self.store.get_setting('update_url') or '').strip() or DEFAULT_UPDATE_SOURCE
        if not source:
            if manual:
                QMessageBox.information(self, '检查更新', '尚未配置更新源。\n请到「设置」页填写 GitHub 仓库（如 yourname/DeepcoinAlerter）或 update.json 地址。')
            return
        self._update_manual = manual
        self.store.set_setting('update_url', source)
        self.update_status_label.setText('正在检查更新…')
        self.check_update_button.setDisabled(True)
        worker = UpdateWorker(source, __version__, self.config.data_dir / 'updates', self)
        worker.up_to_date.connect(self._update_up_to_date)
        worker.ready.connect(self._update_ready)
        worker.failed.connect(self._update_failed)
        worker.progress.connect(self._update_progress)
        worker.finished.connect(self._update_finished)
        self._update_worker = worker
        worker.start()

    def _update_progress(self, percent: 'int', message: 'str') -> 'None':
        self.update_status_label.setText(message)

    def _update_finished(self) -> 'None':
        worker = self._update_worker
        self._update_worker = None
        self.check_update_button.setDisabled(False)
        if worker is not None:
            worker.deleteLater()

    def _update_up_to_date(self, version: 'str') -> 'None':
        self.update_status_label.setText(f'已是最新版本（{__version__}）')
        if self._update_manual:
            QMessageBox.information(self, '检查更新', f'当前已是最新版本：{__version__}')

    def _update_ready(self, info: 'dict') -> 'None':
        version = str(info.get('version') or '')
        path = str(info.get('path') or '')
        self.update_status_label.setText(f'发现新版本 {version}，已下载完成')
        self.tray.showMessage('发现新版本', f'新版本 {version} 已下载，可立即安装。', QSystemTrayIcon.MessageIcon.Information, 8000)
        notes = str(info.get('notes') or '').strip()
        text = f'发现新版本 {version}（当前 {__version__}）。\n\n安装包已下载到：\n{path}'
        if notes:
            text += f'\n\n更新说明：\n{notes[:500]}'
        text += '\n\n是否立即安装？安装程序会关闭本程序并覆盖升级。'
        answer = QMessageBox.question(self, '检查更新', text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes)
        if answer == QMessageBox.StandardButton.Yes:
            self._install_update(path)

    @staticmethod
    def _friendly_update_error(message: 'str') -> 'str':
        text = str(message or '')
        lower = text.lower()
        is_network = (
            '网络请求失败' in text
            or '连接' in text
            or 'server disconnected' in lower
            or 'timed out' in lower
            or 'timeout' in lower
            or 'connection' in lower
            or 'reset by peer' in lower
            or 'eof' in lower
        )
        if is_network:
            return ('检查更新失败：无法访问 GitHub 更新源，通常是网络不稳定导致。\n\n'
                    '你可以：\n'
                    '· 点「重试」再试一次\n'
                    '· 若使用代理/VPN，请确认它已开启且能访问 GitHub\n'
                    '· 点「前往 GitHub 下载」手动获取最新安装包')
        return text

    def _update_failed(self, message: 'str') -> 'None':
        self.update_status_label.setText('检查更新失败，请重试或手动下载')
        if self._update_manual:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle('检查更新')
            box.setText(self._friendly_update_error(message))
            retry_btn = box.addButton('重试', QMessageBox.ButtonRole.AcceptRole)
            source = self.update_url_edit.text().strip() or (self.store.get_setting('update_url') or '').strip() or DEFAULT_UPDATE_SOURCE
            page_url = releases_page_url(source)
            manual_btn = box.addButton('前往 GitHub 下载', QMessageBox.ButtonRole.ActionRole) if page_url else None
            box.addButton('关闭', QMessageBox.ButtonRole.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is retry_btn:
                self._check_update(True)
            elif clicked is manual_btn and page_url:
                QDesktopServices.openUrl(QUrl(page_url))

    def _install_update(self, path: 'str') -> 'None':
        if not Path(path).is_file():
            QMessageBox.warning(self, '安装更新', '安装包不存在，请重新检查更新。')
            return
        if QProcess.startDetached(path, []):
            self.statusBar().showMessage('已启动安装程序，程序即将退出…', 6000)
            QTimer.singleShot(900, self._quit_app)
            return
        QMessageBox.warning(self, '安装更新', '无法启动安装程序，请手动运行下载的安装包。')

    def start_market_data(self) -> 'None':
        if self.market_worker is not None and self.market_worker.isRunning():
            return
        self._save_settings()
        self.market_worker = MarketDataWorker(self.config, self.store, self)
        self.market_worker.snapshot_ready.connect(self._on_snapshot)
        self.market_worker.tickers_ready.connect(self._on_tickers)
        self.market_worker.alerts_ready.connect(self._on_alerts)
        self.market_worker.health_changed.connect(self._on_health)
        self.market_worker.error_occurred.connect((lambda message: self.statusBar().showMessage(message, 8000)))
        self.market_worker.finished.connect(self._market_stopped)
        self.market_worker.start()
        self.connect_button.setDisabled(True)
        self.disconnect_button.setDisabled(False)
        self.connection_label.setText('正在连接官方公共行情…')

    def stop_market_data(self) -> 'None':
        worker = self.market_worker
        if worker is not None and worker.isRunning():
            worker.stop()
            self.disconnect_button.setDisabled(True)
            self.connection_label.setText('正在安全停止…')
            self.statusBar().showMessage('等待当前网络请求结束后停止', 5000)
            return
        self._market_stopped()

    def _market_stopped(self) -> 'None':
        self.market_worker = None
        self.connect_button.setDisabled(False)
        self.disconnect_button.setDisabled(True)
        self.connection_label.setText('已断开')
        self.connection_label.setObjectName('muted')
        self.connection_label.style().unpolish(self.connection_label)
        self.connection_label.style().polish(self.connection_label)
        self.broker.set_market_health(False)
        self._update_paper()

    def _on_health(self, healthy: 'bool', message: 'str') -> 'None':
        self.connection_label.setText(message)
        self.connection_label.setObjectName('healthy' if healthy else 'unhealthy')
        self.connection_label.style().unpolish(self.connection_label)
        self.connection_label.style().polish(self.connection_label)
        self.delay_card.value.setText('正常' if healthy else '异常')
        self.broker.set_market_health(healthy)
        self._update_paper()

    def _on_snapshot(self, inst_id: 'str', frames: 'dict[str, pd.DataFrame]') -> 'None':
        self.frames[inst_id] = frames
        frame = frames.get('15m')
        if frame is not None and not frame.empty:
            self.marks[inst_id] = float(frame.iloc[-1]['close'])
            self.mark_timestamps[inst_id] = now_ms()
            self._process_latest_candle(inst_id, frames.get('5m'))
        if inst_id == self.symbol_combo.currentText():
            self._update_live_view()

    def _on_tickers(self, tickers: 'list') -> 'None':
        for ticker in tickers:
            self.marks[ticker.inst_id] = ticker.last
            self.mark_timestamps[ticker.inst_id] = now_ms()
        self._update_live_view()
        self._update_paper()

    def _on_alerts(self, alerts: 'list[Alert]') -> 'None':
        self.alerts.extend(alerts)
        self.alerts_widget.add_alerts(alerts)
        self._update_recent_alerts()
        if self.paper_widget.auto.isChecked():
            for alert in alerts:
                self._auto_paper_alert(alert)
        for alert in alerts:
            if alert.severity >= Severity.HIGH:
                play_alert()
                self.tray.showMessage(alert.title, f'{alert.inst_id} · {alert.direction.label} · {alert.message}', QSystemTrayIcon.MessageIcon.Warning, 8000)
        self._update_live_view()

    def _auto_paper_alert(self, alert: 'Alert') -> 'None':
        frames = self.frames.get(alert.inst_id, {})
        frame = frames.get('15m')
        if frame is None or frame.empty:
            return
        price = self._fresh_price(alert.inst_id)
        if price is None:
            return
        current_atr = MarketChart.latest_atr(frame)
        try:
            self.broker.trade_from_alert(alert, price, current_atr, self.paper_widget.leverage.value())
        except PaperTradingError as exc:
            self.statusBar().showMessage(f'模拟自动开仓被拒绝：{exc}', 5000)
        self._update_paper()

    def _process_latest_candle(self, inst_id: 'str', frame: 'pd.DataFrame | None') -> 'None':
        if frame is None or frame.empty or inst_id not in self.broker.positions:
            return
        closed_frame = frame[frame['closed'].fillna(False).astype(bool)] if 'closed' in frame.columns else frame
        if closed_frame.empty:
            return
        row = closed_frame.iloc[-1]
        open_time = int(row['open_time'])
        close_time = int(row.get('close_time', open_time + TIMEFRAME_MS['5m']))
        if close_time <= self.broker.positions[inst_id].opened_at:
            return
        candle = Candle(inst_id=inst_id, timeframe='5m', open_time=open_time, open=float(row['open']), high=float(row['high']), low=float(row['low']), close=float(row['close']), volume=float(row['volume']), closed=True)
        try:
            self.broker.process_candle(candle)
            self.broker.apply_funding(inst_id, close_time, candle.close)
            return
        except PaperTradingError as exc:
            self.statusBar().showMessage(str(exc), 5000)

    def _selection_changed(self, *_args) -> 'None':
        self._update_live_view()

    def _toggle_chart_popup(self) -> 'None':
        if self._chart_popup is not None and self._chart_popup.isVisible():
            self._chart_popup.raise_()
            self._chart_popup.activateWindow()
            return
        self._chart_popup = ChartPopupWindow(self)
        self._chart_popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._chart_popup.destroyed.connect(self._on_popup_destroyed)
        self._chart_popup.showMaximized()
        self._sync_popup_chart()

    def _on_popup_destroyed(self, *_args) -> 'None':
        self._chart_popup = None

    def _sync_popup_chart(self) -> 'None':
        popup = self._chart_popup
        if popup is None or not popup.isVisible():
            return
        args = self.chart._last_render
        if not args:
            return
        popup.chart.update_market(*args)

    def _update_live_view(self) -> 'None':
        inst_id = self.symbol_combo.currentText()
        timeframe = self.timeframe_combo.currentText()
        frames = self.frames.get(inst_id, {})
        frame = frames.get(timeframe, pd.DataFrame())
        related = [alert for alert in self.alerts if alert.inst_id == inst_id if alert.timeframe == timeframe]
        self.chart.update_market(frame, TIMEFRAME_MS[timeframe] // 1000, related[-100:])
        price = self._fresh_price(inst_id)
        self.price_card.value.setText(f'{price:,.4f}' if price else '—')
        base = frames.get('15m', pd.DataFrame())
        if not base.empty:
            latest_atr = MarketChart.latest_atr(base)
            latest_close = float(base.iloc[-1]['close'])
            self.atr_card.value.setText(f'{latest_atr:.4f} / {latest_atr / latest_close:.2%}' if latest_close else '—')
        self.trend_card.value.setText(self._trend_text(frames))
        latest = next((alert for alert in reversed(self.alerts) if alert.inst_id == inst_id), None)
        self.risk_card.value.setText(f'{latest.severity.label} · {latest.direction.label}' if latest else '暂无')
        if price and not base.empty:
            last_ts = int(base.iloc[-1]['open_time'])
            delay = max(0, now_ms() - last_ts)
            self.delay_card.value.setText(f'最新K线开盘至今 {delay / 1000:.0f}s')
        self._update_analysis_text(inst_id, frames, latest)
        self._sync_popup_chart()

    def _trend_text(self, frames: 'dict[str, pd.DataFrame]') -> 'str':
        directions = []
        for timeframe in ('4h', '1h', '15m'):
            frame = frames.get(timeframe, pd.DataFrame())
            if len(frame) < 60:
                return '数据积累中'
            fast = ema(frame['close'], 20).iloc[-1]
            slow = ema(frame['close'], 60).iloc[-1]
            close = float(frame.iloc[-1]['close'])
            directions.append(1 if close > fast > slow else -1 if close < fast < slow else 0)
        if all((value > 0 for value in directions)):
            return '多周期偏多'
        if all((value < 0 for value in directions)):
            return '多周期偏空'
        return '趋势混合'

    def _update_analysis_text(self, inst_id: 'str', frames: 'dict[str, pd.DataFrame]', latest: 'Alert | None') -> 'None':
        base = frames.get('15m', pd.DataFrame())
        if base.empty:
            return
        current_atr = MarketChart.latest_atr(base)
        lines = [f'品种：{inst_id}', f'多周期结构：{self._trend_text(frames)}', f'15m ATR(14)：{current_atr:.6f}', '主信号周期：15m；4h/1h 用于趋势过滤，5m 用于辅助确认。']
        if latest:
            lines.extend(['', f'最近预警：{latest.title}', f'等级/方向：{latest.severity.label} / {latest.direction.label}', f'时间：{format_time(latest.event_time)}', latest.message])
        self.analysis_label.setText('\n'.join(lines))

    def _update_recent_alerts(self) -> 'None':
        self.recent_alerts.clear()
        for alert in reversed(self.alerts[-12:]):
            self.recent_alerts.addItem(f'{format_time(alert.event_time)[5:16]}  {alert.inst_id.split('-')[0]}  {alert.severity.label}  {alert.direction.label}  {alert.score:.0f}')

    def _acknowledge_alert(self, alert_id: 'int') -> 'None':
        self.store.acknowledge_alert(alert_id)
        self.statusBar().showMessage('预警已标记为已读', 3000)

    def _run_backtest(self, parameters: 'dict') -> 'None':
        if self.backtest_worker is not None and self.backtest_worker.isRunning():
            return
        self.backtest_widget.set_running(True)
        self.backtest_worker = BacktestWorker(self.store, self.config, parameters, self)
        self.backtest_worker.result_ready.connect(self._backtest_finished)
        self.backtest_worker.failed.connect(self._backtest_failed)
        self.backtest_worker.start()

    def _backtest_finished(self, result) -> 'None':
        self.backtest_widget.show_result(result)
        self.backtest_widget.set_running(False)
        self.statusBar().showMessage('回测完成；历史结果不代表未来表现', 5000)

    def _backtest_failed(self, message: 'str') -> 'None':
        self.backtest_widget.set_running(False)
        QMessageBox.warning(self, '回测', message)

    def _fresh_price(self, inst_id: 'str') -> 'float | None':
        price = self.marks.get(inst_id)
        timestamp = self.mark_timestamps.get(inst_id, 0)
        max_age = max(60000, int(self.config.rest_poll_seconds * 4000))
        if price is None or now_ms() - timestamp > max_age:
            return
        return price

    def _manual_order(self, parameters: 'dict') -> 'None':
        inst_id = parameters['inst_id']
        frames = self.frames.get(inst_id, {})
        base = frames.get('15m', pd.DataFrame())
        price = self._fresh_price(inst_id)
        if base.empty or price is None:
            self.paper_widget.show_error('请先连接行情并取得该品种最新价格')
            return
        try:
            self.broker.open_position(inst_id=inst_id, direction=Direction(parameters['direction']), reference_price=price, atr=MarketChart.latest_atr(base), timestamp=now_ms(), leverage=parameters['leverage'])
        except PaperTradingError as exc:
            self.paper_widget.show_error(str(exc))
        self._update_paper()

    def _close_position(self, inst_id: 'str') -> 'None':
        price = self._fresh_price(inst_id)
        if price is None:
            self.paper_widget.show_error('没有可用于模拟平仓的最新价格')
            return
        try:
            self.broker.close_position(inst_id, price, now_ms())
        except PaperTradingError as exc:
            self.paper_widget.show_error(str(exc))
        self._update_paper()

    def _kill_switch(self) -> 'None':
        self.broker.activate_kill_switch()
        self._update_paper()
        self.statusBar().showMessage('已停止所有新开模拟仓；已有持仓仍可手动平仓', 6000)

    def _reset_kill_switch(self) -> 'None':
        self.broker.reset_kill_switch()
        self._update_paper()

    def _auto_changed(self, enabled: 'bool') -> 'None':
        if enabled:
            self.store.set_setting('paper_auto', '1')
            return
        self.store.set_setting('paper_auto', '0')

    def _update_paper(self) -> 'None':
        self.paper_widget.show_broker(self.broker, self.marks)

    def _refresh_clock(self) -> 'None':
        if self.market_worker is not None:
            if self.market_worker.isRunning():
                now = datetime.now(UTC).astimezone().strftime('%H:%M:%S')
                self.statusBar().showMessage(f'本地时间 {now} · 公共行情 · 模拟盘，无真实订单')

    def closeEvent(self, event: 'QCloseEvent') -> 'None':
        if not self._force_quit and self.tray.isVisible():
            event.ignore()
            self.hide()
            self.tray.showMessage('仍在后台运行', '双击托盘图标恢复窗口；右键菜单可退出程序', QSystemTrayIcon.MessageIcon.Information, 4000)
            return
        if self._shutdown_done:
            event.accept()
            return
        self._closing = True
        self.refresh_timer.stop()
        workers = (
            (self.backtest_worker, 3000),
            (self.market_worker, 7000),
            (self.aitrade_worker, 7000),
            (self.aitrade_stream, 6000),
            (self.market_context_worker, 3000),
            (self._update_worker, 1000),
        )
        for worker, _timeout in workers:
            _request_qthread_stop(worker)
        for worker, timeout in workers:
            _wait_qthread_stop(worker, timeout)
        self.aitrade_stream = None
        self.market_context_worker = None
        self.aitrade_widget.shutdown()
        self.aitrade_backtest.shutdown()
        self._shutdown_done = True
        self.tray.hide()
        event.accept()


# WARNING: Decompyle incomplete
