'''从爱交易（Tauri/WebView2）本地存储中尽力提取 token。

说明：
· 爱交易的公共 K 线接口并不校验 token，空令牌也能取行情，所以本功能只是“锦上添花”。
· 实现方式：在爱交易数据目录的 WebView2 Local Storage（leveldb）里，取紧挨着 token 关键字的
  32 位十六进制串；同时兼容 UTF-8 与 UTF-16LE 两种存储编码。
· 服务端无法区分真假 token，因此不做“验证通过”的承诺，只提示找到疑似令牌。
'''
from __future__ import annotations
import os
import re
from pathlib import Path
from PySide6.QtCore import QThread, Signal

TOKEN_PATTERN = re.compile(r'[0-9a-f]{32}', re.IGNORECASE)
_NEAR_TOKEN = re.compile(r'token[^0-9a-zA-Z]{0,120}([0-9a-f]{32})', re.IGNORECASE)
_MAX_FILE_BYTES = 32 * 1024 * 1024


def _roots() -> 'list[Path]':
    result = []
    for name in ('APPDATA', 'LOCALAPPDATA'):
        value = os.getenv(name)
        if value:
            result.append(Path(value))
    return result


def _storage_dirs() -> 'list[Path]':
    unique = []
    seen = set()
    for root in _roots():
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            name = entry.name.lower()
            if 'jiaoyi' not in name and 'landbridge' not in name:
                continue
            try:
                paths = list(entry.rglob('leveldb'))
            except OSError:
                continue
            for path in paths:
                if 'local storage' in str(path).lower() and str(path) not in seen:
                    seen.add(str(path))
                    unique.append(path)
    return unique


def _candidate_files() -> 'list[Path]':
    files = []
    for leveldb in _storage_dirs():
        try:
            items = [item for item in leveldb.iterdir() if item.is_file()]
        except OSError:
            continue
        items.sort(key=lambda item: item.stat().st_mtime, reverse=True)
        files.extend(items[:20])
    return files


def _decode_views(data: 'bytes') -> 'list[str]':
    views = [data.decode('utf-8', errors='ignore')]
    views.append(data.decode('utf-16-le', errors='ignore'))
    return views


def candidates() -> 'list[str]':
    '''返回疑似 token，优先靠近 token 关键字的。'''
    ranked = []
    seen = set()
    for path in _candidate_files():
        try:
            if path.stat().st_size > _MAX_FILE_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        for text in _decode_views(data):
            for match in _NEAR_TOKEN.finditer(text):
                token = match.group(1).lower()
                if token not in seen:
                    seen.add(token)
                    ranked.append(token)
    return ranked


def fallback_candidates() -> 'list[str]':
    '''兜底：不依赖关键字，直接收集 32 位十六进制串（最后才用）。'''
    ranked = []
    seen = set()
    for path in _candidate_files():
        try:
            if path.stat().st_size > _MAX_FILE_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        for text in _decode_views(data):
            for match in TOKEN_PATTERN.finditer(text):
                token = match.group(0).lower()
                if token not in seen:
                    seen.add(token)
                    ranked.append(token)
    return ranked


def find_token() -> 'tuple[str | None, str]':
    if not _storage_dirs():
        return None, '未找到爱交易本地数据：不填令牌也可接收公共行情；如需令牌请先登录爱交易后再点一次'
    items = candidates()
    if items:
        return items[0], '已从爱交易本地存储提取到疑似令牌，可直接开始接收'
    items = fallback_candidates()
    if items:
        return items[0], '未定位到令牌字段，已取本地存储中的一个 32 位串，若异常请手动填写'
    return None, '未在爱交易本地数据中找到令牌：不填也能接收公共行情'


class TokenFinderWorker(QThread):
    finished_with = Signal(object, str)

    def run(self) -> 'None':
        try:
            token, message = find_token()
        except Exception as exc:
            token, message = None, f'自动获取令牌失败：{exc}'
        self.finished_with.emit(token, message)
