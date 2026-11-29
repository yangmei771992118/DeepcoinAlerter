'''市场情报后台：Gate 永续杠杆/爆仓、宏观事件日历与加密新闻。

只读取公开接口，不发送账号、令牌或下单请求；任一数据源失败只影响该区块，
不会阻塞行情主功能。数据仅作背景参考，跨交易所价格与爆仓数据不代表爱交易。
'''
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree

import httpx
from PySide6.QtCore import QThread, Signal

from app.core.models import now_ms

DEFAULT_GATE_BASE = 'https://api.gateio.ws/api/v4'
DEFAULT_CALENDAR_URL = 'https://nfs.faireconomy.media/ff_calendar_thisweek.json'
DEFAULT_NEWS_SOURCES = (
    'https://api.jinse.com.cn/noah/v2/lives?limit=20&reading=false&source=web&flag=up&id=0&category=0',
    'https://web-api.odaily.news/newsflash/page?page=1&size=20',
    'https://rsshub.app/theblockbeats/newsflash',
)
LEGACY_DEFAULT_NEWS_URL = 'https://cointelegraph.com/rss'
DEFAULT_NEWS_URL = ','.join(DEFAULT_NEWS_SOURCES)
_CALENDAR_CACHE_SECONDS = 3600.0
_NEWS_CACHE_SECONDS = 600.0
_CALENDAR_RETRY_SECONDS = 3600.0
_NEWS_RETRY_SECONDS = 300.0
_MAX_EVENTS = 30
_MAX_NEWS = 20

_COUNTRY_LABELS = {
    'USD': '美国', 'US': '美国', 'EUR': '欧元区', 'EMU': '欧元区', 'CNY': '中国', 'CN': '中国',
    'JPY': '日本', 'JP': '日本', 'GBP': '英国', 'GB': '英国', 'AUD': '澳大利亚', 'AU': '澳大利亚',
    'NZD': '新西兰', 'NZ': '新西兰', 'CAD': '加拿大', 'CA': '加拿大', 'CHF': '瑞士', 'CH': '瑞士',
    'HKD': '中国香港', 'HK': '中国香港', 'SGD': '新加坡', 'SG': '新加坡', 'KRW': '韩国', 'KR': '韩国',
    'INR': '印度', 'IN': '印度', 'BRL': '巴西', 'BR': '巴西', 'MXN': '墨西哥', 'MX': '墨西哥',
    'ZAR': '南非', 'ZA': '南非', 'RUB': '俄罗斯', 'RU': '俄罗斯', 'ALL': '全部',
}
_IMPACT_LABELS = {'High': '高', 'Medium': '中', 'Low': '低', 'Holiday': '假期', 'Non-Economic': '非经济'}
_CALENDAR_TRANSLATIONS = {
    'average hourly earnings m/m': '平均时薪月率',
    'non-farm employment change': '非农就业人数变化',
    'non-farm payrolls': '非农就业人数',
    'unemployment rate': '失业率',
    'initial jobless claims': '初请失业金人数',
    'continuing jobless claims': '续请失业金人数',
    'adp non-farm employment change': 'ADP 非农就业人数变化',
    'jolts job openings': 'JOLTS 职位空缺',
    'cpi m/m': '消费者物价指数月率',
    'cpi y/y': '消费者物价指数年率',
    'core cpi m/m': '核心消费者物价指数月率',
    'core cpi y/y': '核心消费者物价指数年率',
    'ppi m/m': '生产者物价指数月率',
    'core ppi m/m': '核心生产者物价指数月率',
    'core pce price index m/m': '核心 PCE 物价指数月率',
    'pce price index m/m': 'PCE 物价指数月率',
    'retail sales m/m': '零售销售月率',
    'core retail sales m/m': '核心零售销售月率',
    'personal spending m/m': '个人支出月率',
    'personal income m/m': '个人收入月率',
    'cb consumer confidence': '谘商会消费者信心指数',
    'prelim uom consumer sentiment': '密歇根大学消费者信心指数初值',
    'federal funds rate': '联邦基金利率',
    'fomc statement': '美联储利率决议声明',
    'fomc economic projections': '美联储经济预测',
    'fomc press conference': '美联储新闻发布会',
    'ecb main refinancing rate': '欧洲央行主要再融资利率',
    'ecb monetary policy statement': '欧洲央行货币政策声明',
    'ecb press conference': '欧洲央行新闻发布会',
    'boe official bank rate': '英国央行官方银行利率',
    'boj policy rate': '日本央行政策利率',
    'boj monetary policy statement': '日本央行货币政策声明',
    'rba cash rate': '澳洲联储现金利率',
    'rbnz official cash rate': '新西兰联储官方现金利率',
    'boc overnight rate': '加拿大央行隔夜利率',
    'snb policy rate': '瑞士央行政策利率',
    'gdp q/q': '国内生产总值季率',
    'prelim gdp q/q': '国内生产总值季率初值',
    'advance gdp q/q': '国内生产总值季率初值',
    'ism manufacturing pmi': 'ISM 制造业采购经理人指数',
    'ism services pmi': 'ISM 服务业采购经理人指数',
    'manufacturing pmi': '制造业采购经理人指数',
    'services pmi': '服务业采购经理人指数',
    'composite pmi': '综合采购经理人指数',
    'durable goods orders m/m': '耐用品订单月率',
    'core durable goods orders m/m': '核心耐用品订单月率',
    'industrial production m/m': '工业产出月率',
    'industrial production y/y': '工业产出年率',
    'building permits': '营建许可',
    'housing starts': '新屋开工',
    'existing home sales': '成屋销售',
    'new home sales': '新屋销售',
    'trade balance': '贸易帐',
    'current account': '经常帐',
    'crude oil inventories': '原油库存',
    'natural gas storage': '天然气库存',
}
_CALENDAR_CATEGORY_RULES = (
    ('央行', ('fomc', 'federal funds', 'fed chair', 'ecb', 'boe', 'boj', 'rba', 'rbnz', 'boc', 'snb', 'interest rate', 'monetary policy', 'press conference', 'speaks', 'testifies')),
    ('就业', ('non-farm', 'payroll', 'employment', 'unemployment', 'jobless', 'jolts', 'wage', 'earnings', 'adp')),
    ('通胀', ('cpi', 'ppi', 'pce', 'inflation', 'price index', 'producer price')),
    ('消费', ('retail sales', 'consumer', 'personal spending')),
    ('房地产', ('housing', 'home sales', 'building permits', 'mortgage')),
    ('制造业', ('manufacturing', 'durable goods', 'industrial production', 'factory orders')),
    ('经济增长', ('gdp', 'gross domestic', 'economic growth')),
    ('贸易', ('trade balance', 'current account', 'imports', 'exports')),
    ('能源', ('crude oil', 'natural gas', 'inventories')),
    ('景气指数', ('pmi', 'purchasing managers')),
    ('财政', ('treasury', 'budget', 'debt')),
)


def country_label(value) -> 'str':
    raw = str(value or '').strip()
    return _COUNTRY_LABELS.get(raw.upper(), raw)


def impact_label(value) -> 'str':
    raw = str(value or '').strip()
    return _IMPACT_LABELS.get(raw, _IMPACT_LABELS.get(raw.title(), raw))


def calendar_title_label(value) -> 'str':
    '''使用离线词库翻译常见事件；未命中时保留英文原名并给出中文类别。'''
    title = ' '.join(str(value or '').split())
    key = title.lower()
    if not title:
        return ''
    if re.search(r'[\u4e00-\u9fff]', title):
        return title
    translated = _CALENDAR_TRANSLATIONS.get(key)
    if translated:
        return translated
    for category, keywords in _CALENDAR_CATEGORY_RULES:
        if any(keyword in key for keyword in keywords):
            return f'{category}｜{title}'
    return f'宏观事件｜{title}'


def source_label(value) -> 'str':
    raw = str(value or '').strip()
    lowered = raw.lower()
    if 'cointelegraph' in lowered:
        return 'Cointelegraph（英文兜底）'
    if 'blockbeats' in lowered:
        return '律动 BlockBeats'
    if 'odaily' in lowered:
        return 'Odaily星球日报'
    if 'jinse' in lowered or '金色' in raw:
        return '金色财经'
    return '订阅源' if not raw or raw.upper() == 'RSS' else raw


def normalize_news_setting(value) -> 'str':
    raw = str(value or '').strip()
    return DEFAULT_NEWS_URL if not raw or raw == LEGACY_DEFAULT_NEWS_URL else raw


def _news_urls(value) -> 'list[str]':
    raw = normalize_news_setting(value)
    urls = [item.strip() for item in re.split(r'[,;\n]+', raw) if item.strip()]
    if raw == DEFAULT_NEWS_URL:
        urls.append(LEGACY_DEFAULT_NEWS_URL)
    return list(dict.fromkeys(urls))


def _float(value, default: 'float' = 0.0) -> 'float':
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _contract_of(symbol: 'str') -> 'str | None':
    raw = str(symbol).split(':')[-1].upper()
    if raw.endswith('USDT') and len(raw) > 4:
        return f'{raw[:-4]}_USDT'
    return None


def _parse_time(text: 'str') -> 'datetime | None':
    try:
        value = datetime.fromisoformat(str(text).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    if value.tzinfo is None:
        value = value.astimezone()
    return value.astimezone()


def _timestamp_ms(value) -> 'int':
    if value is None:
        return now_ms()
    try:
        number = float(value)
        if number > 1e12:
            return int(number)
        if number > 1e9:
            return int(number * 1000)
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        moment = _parse_time(text)
    if moment is None:
        return now_ms()
    return int(moment.timestamp() * 1000)


def _news_entry(title, link, source, timestamp) -> 'dict | None':
    title = str(title or '').strip()
    if not title:
        return None
    moment_ms = _timestamp_ms(timestamp)
    return {
        'timestamp': moment_ms,
        'time': datetime.fromtimestamp(moment_ms / 1000.0).astimezone().strftime('%m-%d %H:%M'),
        'title': title,
        'link': str(link or '').strip(),
        'source': source_label(source),
    }


def _parse_jinse(data: 'dict') -> 'list[dict]':
    news = []
    for group in data.get('list') or []:
        for item in (group or {}).get('lives') or []:
            entry = _news_entry(
                item.get('content_prefix') or item.get('content'),
                f"https://www.jinse.com.cn/lives/{item.get('id')}.html",
                '金色财经',
                item.get('created_at'),
            )
            if entry:
                news.append(entry)
    return news


def _parse_odaily(data: 'dict') -> 'list[dict]':
    news = []
    for item in ((data.get('data') or {}).get('list') or []):
        entry = _news_entry(
            item.get('title'),
            f"https://www.odaily.news/newsflash/{item.get('id')}",
            'Odaily星球日报',
            item.get('publishTimestamp'),
        )
        if entry:
            news.append(entry)
    return news


def _parse_rss(content: 'bytes', url: 'str') -> 'list[dict]':
    root = ElementTree.fromstring(content)
    channel = root.find('channel')
    raw_source = str(channel.findtext('title') or 'RSS') if channel is not None else 'RSS'
    source = '律动 BlockBeats' if 'theblockbeats' in url else source_label(raw_source)
    news = []
    for item in root.findall('.//item'):
        entry = _news_entry(item.findtext('title'), item.findtext('link'), source, item.findtext('pubDate'))
        if entry:
            news.append(entry)
    return news


def _fetch_news(client: 'httpx.Client', url: 'str') -> 'list[dict]':
    response = client.get(url)
    response.raise_for_status()
    if 'api.jinse.com.cn' in url:
        return _parse_jinse(response.json())
    if 'web-api.odaily.news' in url:
        return _parse_odaily(response.json())
    return _parse_rss(response.content, url)


def _error_message(label: 'str', exc: 'Exception') -> 'str':
    if isinstance(exc, httpx.HTTPStatusError):
        return f'{label}：接口返回 {exc.response.status_code}'
    if isinstance(exc, httpx.TimeoutException):
        return f'{label}：请求超时'
    return f'{label}：{exc}'


class MarketContextWorker(QThread):
    context_ready = Signal(object)

    def __init__(self, symbols: 'list[str]', gate_base: 'str' = DEFAULT_GATE_BASE, calendar_url: 'str' = DEFAULT_CALENDAR_URL, news_url: 'str' = DEFAULT_NEWS_URL, refresh_seconds: 'int' = 60, cache_path: 'str | Path | None' = None, parent=None) -> 'None':
        super().__init__(parent)
        self.symbols = list(dict.fromkeys(str(item).strip() for item in symbols if str(item).strip()))
        self.gate_base = (gate_base or DEFAULT_GATE_BASE).rstrip('/')
        self.calendar_url = calendar_url or DEFAULT_CALENDAR_URL
        self.news_urls = _news_urls(news_url)
        self.refresh_seconds = max(30, min(600, int(refresh_seconds)))
        self.cache_path = Path(cache_path) if cache_path else None
        self._running = True
        self._calendar_cache: 'tuple[float, list]' = (0.0, [])
        self._news_cache: 'tuple[float, list]' = (0.0, [])
        self._calendar_retry_at = 0.0
        self._news_retry_at = 0.0
        self._calendar_saved_at = 0
        self._news_saved_at = 0
        self._disk_calendar: 'list[dict]' = []
        self._disk_news: 'list[dict]' = []
        self._load_disk_cache()

    def stop(self) -> 'None':
        self._running = False
        self.requestInterruption()

    def run(self) -> 'None':
        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36', 'Accept': 'application/json, text/plain, */*, application/rss+xml'}
        with httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=True, headers=headers) as client:
            while self._running and not self.isInterruptionRequested():
                payload = {'gate': [], 'calendar': [], 'news': [], 'errors': [], 'updated_at': now_ms()}
                self._load_gate(client, payload)
                self._load_calendar(client, payload)
                self._load_news(client, payload)
                self.context_ready.emit(payload)
                for _ in range(self.refresh_seconds * 2):
                    if not self._running or self.isInterruptionRequested():
                        break
                    self.msleep(500)

    def _load_disk_cache(self) -> 'None':
        if self.cache_path is None or not self.cache_path.exists():
            return
        try:
            data = json.loads(self.cache_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        calendar = data.get('calendar')
        news = data.get('news')
        self._disk_calendar = calendar if isinstance(calendar, list) else []
        self._disk_news = news if isinstance(news, list) else []
        try:
            self._calendar_saved_at = int(data.get('calendar_saved_at') or 0)
            self._news_saved_at = int(data.get('news_saved_at') or 0)
        except (TypeError, ValueError):
            # 缓存文件被手工改坏时忽略时间戳，按“无缓存”处理，不影响情报线程启动。
            self._calendar_saved_at = 0
            self._news_saved_at = 0
        now_value = now_ms()
        if self._disk_calendar and self._calendar_saved_at > 0:
            age = max(0.0, (now_value - self._calendar_saved_at) / 1000.0)
            if age < _CALENDAR_CACHE_SECONDS:
                self._calendar_cache = (time.monotonic() - age, self._disk_calendar)
        if self._disk_news and self._news_saved_at > 0:
            age = max(0.0, (now_value - self._news_saved_at) / 1000.0)
            if age < _NEWS_CACHE_SECONDS:
                self._news_cache = (time.monotonic() - age, self._disk_news)

    def _save_disk_cache(self) -> 'None':
        if self.cache_path is None:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                'calendar': self._disk_calendar,
                'calendar_saved_at': self._calendar_saved_at,
                'news': self._disk_news,
                'news_saved_at': self._news_saved_at,
            }
            self.cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        except OSError:
            pass

    def _load_gate(self, client: 'httpx.Client', payload: 'dict') -> 'None':
        for symbol in self.symbols:
            contract = _contract_of(symbol)
            if not contract:
                continue
            try:
                contract_response = client.get(f'{self.gate_base}/futures/usdt/contracts/{contract}')
                contract_response.raise_for_status()
                info = contract_response.json()
                stats_response = client.get(
                    f'{self.gate_base}/futures/usdt/contract_stats',
                    params={'contract': contract, 'interval': '5m', 'limit': 13},
                )
                stats_response.raise_for_status()
                stats = stats_response.json()
                if not isinstance(stats, list):
                    stats = []
                latest = stats[-1] if stats else {}
                long_15 = sum(_float(item.get('long_liq_usd')) for item in stats[-3:])
                short_15 = sum(_float(item.get('short_liq_usd')) for item in stats[-3:])
                long_60 = sum(_float(item.get('long_liq_usd')) for item in stats[-12:])
                short_60 = sum(_float(item.get('short_liq_usd')) for item in stats[-12:])
                open_interest = _float(latest.get('open_interest_usd') or info.get('open_interest_usd'))
                previous = stats[-4] if len(stats) >= 4 else None
                oi_change = 0.0
                if previous is not None:
                    base = _float(previous.get('open_interest_usd'))
                    if base > 0:
                        oi_change = open_interest / base - 1.0
                funding_interval = _float(info.get('funding_interval'), 28800.0) / 3600.0
                payload['gate'].append({
                    'symbol': symbol,
                    'contract': contract,
                    'mark_price': _float(info.get('mark_price') or latest.get('mark_price')),
                    'funding_rate': _float(info.get('funding_rate')),
                    'funding_interval_hours': funding_interval if funding_interval > 0 else 8.0,
                    'open_interest_usd': open_interest,
                    'oi_change_15m_pct': oi_change,
                    'long_liq_15m_usd': long_15,
                    'short_liq_15m_usd': short_15,
                    'long_liq_60m_usd': long_60,
                    'short_liq_60m_usd': short_60,
                    'long_short_ratio': _float(latest.get('lsr_taker')),
                })
            except Exception as exc:
                payload['errors'].append(_error_message(f'{symbol} 杠杆数据', exc))

    def _load_calendar(self, client: 'httpx.Client', payload: 'dict') -> 'None':
        cached_time, cached = self._calendar_cache
        now = time.monotonic()
        if now < self._calendar_retry_at:
            payload['calendar'] = cached or self._disk_calendar
            return
        if now - cached_time < _CALENDAR_CACHE_SECONDS and cached:
            payload['calendar'] = cached
            return
        try:
            if self.calendar_url.lower().startswith(('http://', 'https://')):
                urls = [self.calendar_url]
                if self.calendar_url.startswith('https://nfs.faireconomy.media/'):
                    urls.append('http://' + self.calendar_url[len('https://'):])
                last_error = None
                data = None
                for url in urls:
                    try:
                        response = client.get(url)
                        response.raise_for_status()
                        data = response.json()
                        break
                    except Exception as exc:
                        last_error = exc
                if data is None and last_error is not None:
                    raise last_error
            else:
                data = json.loads(Path(self.calendar_url.replace('file:///', '')).read_text(encoding='utf-8'))
            if not isinstance(data, list):
                data = []
            now_dt = datetime.now().astimezone()
            start = now_dt - timedelta(hours=1)
            end = now_dt + timedelta(days=3)
            events = []
            for item in data:
                impact = str(item.get('impact') or '')
                if impact not in ('High', 'Medium'):
                    continue
                moment = _parse_time(str(item.get('date') or ''))
                if moment is None or not (start <= moment <= end):
                    continue
                events.append({
                    'timestamp': int(moment.timestamp() * 1000),
                    'time': moment.strftime('%m-%d %H:%M'),
                    'country': country_label(item.get('country')),
                    'title': calendar_title_label(item.get('title')),
                    'impact': impact_label(impact),
                    'forecast': str(item.get('forecast') or ''),
                    'previous': str(item.get('previous') or ''),
                })
            events.sort(key=lambda event: event['timestamp'])
            events = events[:_MAX_EVENTS]
            self._calendar_cache = (now, events)
            self._disk_calendar = events
            self._calendar_saved_at = now_ms()
            self._save_disk_cache()
            payload['calendar'] = events
        except Exception as exc:
            self._calendar_retry_at = now + _CALENDAR_RETRY_SECONDS
            fallback = cached or self._disk_calendar
            payload['calendar'] = fallback
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
                message = '事件日历：接口限流' + ('，使用上次缓存' if fallback else '') + '，约 1 小时后重试；可在设置中改用本地 JSON'
            else:
                message = _error_message('事件日历', exc)
                if fallback:
                    message += '（使用上次缓存）'
            payload['errors'].append(message)

    def _load_news(self, client: 'httpx.Client', payload: 'dict') -> 'None':
        cached_time, cached = self._news_cache
        now = time.monotonic()
        if now < self._news_retry_at:
            payload['news'] = cached or self._disk_news
            return
        if now - cached_time < _NEWS_CACHE_SECONDS and cached:
            payload['news'] = cached
            return
        primary_urls = [url for url in self.news_urls if url != LEGACY_DEFAULT_NEWS_URL]
        fallback_urls = [url for url in self.news_urls if url == LEGACY_DEFAULT_NEWS_URL]
        if not primary_urls:
            primary_urls, fallback_urls = fallback_urls, []
        news = []
        errors = []
        for url in primary_urls:
            try:
                news.extend(_fetch_news(client, url))
            except Exception as exc:
                errors.append(_error_message(source_label(url), exc))
        # 英文源只在默认中文源全部不可用时请求，避免英文新闻抢占中文内容。
        if not news:
            for url in fallback_urls:
                try:
                    news.extend(_fetch_news(client, url))
                except Exception as exc:
                    errors.append(_error_message(source_label(url), exc))
        if news:
            unique = {}
            for entry in sorted(news, key=lambda item: item['timestamp'], reverse=True):
                unique.setdefault(str(entry.get('link') or entry.get('title')), entry)
            news = sorted(unique.values(), key=lambda item: item['timestamp'], reverse=True)[:_MAX_NEWS]
            self._news_cache = (now, news)
            self._disk_news = news
            self._news_saved_at = now_ms()
            self._save_disk_cache()
            payload['news'] = news
            return
        self._news_retry_at = now + _NEWS_RETRY_SECONDS
        fallback = cached or self._disk_news
        payload['news'] = fallback
        message = '；'.join(errors) if errors else '新闻：暂无可用内容'
        if fallback:
            message += '（使用上次缓存）'
        payload['errors'].append(message)
