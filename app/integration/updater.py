'''检查新版本并自动下载安装包（更新清单支持 http/https 或本地文件路径）。

清单格式：
{
  "version": "0.12.0",
  "url": "https://example.com/DeepcoinAlerter-Setup-0.12.0.exe",
  "sha256": "可选的安装包校验值",
  "notes": "更新说明"
}
'''
from __future__ import annotations
import hashlib
import json
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from PySide6.QtCore import QThread, Signal

# 默认更新源：填 GitHub 仓库（owner/repo）后，所有安装包无需手动配置即可检查更新。
DEFAULT_UPDATE_SOURCE = 'yangmei771992118/DeepcoinAlerter'


def releases_page_url(source: 'str') -> 'str':
    '''根据更新源推导 GitHub Releases 页面地址；非 GitHub 源返回空串。'''
    repository = _github_repo(str(source or '').strip())
    if repository is None:
        return ''
    owner, name = repository
    return f'https://github.com/{owner}/{name}/releases'


def _request_with_retry(method: 'str', url: 'str', *, retries: 'int' = 3, base_delay: 'float' = 1.5, **kwargs):
    '''对连接/超时类错误重试；HTTP 状态码错误（4xx/5xx）不重试，直接返回 response 交给调用方判断。'''
    last_exc: 'httpx.RequestError | None' = None
    for attempt in range(retries):
        try:
            return httpx.request(method, url, **kwargs)
        except httpx.RequestError as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(base_delay * (attempt + 1))
    assert last_exc is not None
    raise last_exc


class UpdateError(RuntimeError):
    pass


def version_tuple(text: 'str') -> 'tuple[int, ...]':
    numbers = re.findall(r'\d+', str(text or ''))
    if not numbers:
        return (0,)
    return tuple(int(item) for item in numbers[:4])


def parse_manifest(data: 'dict') -> 'dict':
    version = str(data.get('version') or '').strip().lstrip('vV')
    if not version:
        raise UpdateError('更新清单缺少 version')
    url = str(data.get('url') or data.get('download_url') or '').strip()
    if not url:
        raise UpdateError('更新清单缺少安装包下载地址')
    return {'version': version, 'url': url, 'sha256': str(data.get('sha256') or '').strip().lower(), 'notes': str(data.get('notes') or data.get('description') or '')}


def _github_repo(source: 'str') -> 'tuple[str, str] | None':
    '''识别 GitHub 仓库写法：owner/repo 或 https://github.com/owner/repo。'''
    text = str(source or '').strip().rstrip('/\\')
    if not text:
        return None
    lower = text.lower()
    if lower.endswith(('.json', '.yaml', '.yml')):
        return None
    if lower.startswith('github.com/'):
        parts = text.split('/')
        if len(parts) >= 3:
            return parts[1], parts[2].removesuffix('.git')
        return None
    if text.startswith('http://') or text.startswith('https://'):
        parsed = urlparse(text)
        if 'github.com' not in parsed.netloc.lower():
            return None
        parts = [part for part in parsed.path.split('/') if part]
        if len(parts) < 2:
            return None
        return parts[0], parts[1].removesuffix('.git')
    if re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', text):
        try:
            if Path(text).exists():
                return None
        except OSError:
            pass
        owner, repo = text.split('/', 1)
        return owner, repo
    return None


def _github_release(source: 'tuple[str, str]') -> 'dict':
    '''读取 GitHub 最新 Release，取其中的 .exe 安装包作为更新源。'''
    owner, repo = source
    response = _request_with_retry(
        'GET',
        f'https://api.github.com/repos/{owner}/{repo}/releases/latest',
        timeout=12.0,
        follow_redirects=True,
        headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'DeepcoinAlerter'},
    )
    if response.status_code == 404:
        raise UpdateError('GitHub 仓库或 Release 不存在（请确认仓库公开且已发布 Release）')
    if response.status_code == 403:
        raise UpdateError('GitHub API 访问受限，请稍后再试')
    response.raise_for_status()
    data = response.json()
    version = str(data.get('tag_name') or data.get('name') or '').strip().lstrip('vV')
    if not version:
        raise UpdateError('GitHub Release 缺少版本号（tag_name）')
    assets = data.get('assets') or []
    executables = [item for item in assets if str(item.get('name') or '').lower().endswith('.exe')]
    if not executables:
        raise UpdateError(f'最新 Release {version} 没有上传 .exe 安装包')
    chosen = next((item for item in executables if 'setup' in str(item.get('name') or '').lower()), executables[0])
    digest = str(chosen.get('digest') or '')
    sha256 = digest.split(':', 1)[1] if digest.startswith('sha256:') else ''
    return {'version': version, 'url': str(chosen.get('browser_download_url') or ''), 'sha256': sha256.lower(), 'notes': str(data.get('body') or '')}


def _read_manifest(source: 'str') -> 'dict':
    text = source.strip()
    repository = _github_repo(text)
    if repository is not None:
        return _github_release(repository)
    if text.startswith('http://') or text.startswith('https://'):
        response = _request_with_retry('GET', text, timeout=12.0, follow_redirects=True)
        response.raise_for_status()
        raw = response.text
    else:
        path = Path(text)
        if not path.is_file():
            raise UpdateError(f'更新清单不存在：{text}')
        raw = path.read_text(encoding='utf-8')
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise UpdateError('更新清单不是有效 JSON') from exc
    if not isinstance(data, dict):
        raise UpdateError('更新清单格式不正确')
    return parse_manifest(data)


def _download(url: 'str', target: 'Path', progress) -> 'None':
    target.parent.mkdir(parents=True, exist_ok=True)
    if not url.startswith(('http://', 'https://')):
        source = Path(url)
        if not source.is_file():
            raise UpdateError(f'安装包不存在：{url}')
        target.write_bytes(source.read_bytes())
        size = target.stat().st_size
        progress(100, size, size)
        return
    temporary = target.with_suffix(target.suffix + '.part')
    last_exc: 'Exception | None' = None
    for attempt in range(3):
        try:
            with httpx.stream('GET', url, timeout=60.0, follow_redirects=True) as response:
                response.raise_for_status()
                total = int(response.headers.get('content-length') or 0)
                received = 0
                with temporary.open('wb') as handle:
                    for chunk in response.iter_bytes(65536):
                        if not chunk:
                            continue
                        handle.write(chunk)
                        received += len(chunk)
                        if total > 0:
                            progress(min(100, int(received * 100 / total)), received, total)
            temporary.replace(target)
            return
        except httpx.RequestError as exc:
            last_exc = exc
            if temporary.exists():
                temporary.unlink(missing_ok=True)
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def _sha256(path: 'Path') -> 'str':
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


class UpdateWorker(QThread):
    '''检查更新；发现新版本时自动下载，全部在后台线程完成。'''

    up_to_date = Signal(str)
    ready = Signal(object)
    failed = Signal(str)
    progress = Signal(int, str)

    def __init__(self, source: 'str', current_version: 'str', download_dir: 'Path', parent=None) -> 'None':
        super().__init__(parent)
        self.source = source
        self.current_version = current_version
        self.download_dir = Path(download_dir)

    def run(self) -> 'None':
        try:
            info = _read_manifest(self.source)
            if version_tuple(info['version']) <= version_tuple(self.current_version):
                self.up_to_date.emit(info['version'])
                return
            url = info['url']
            name = Path(urlparse(url).path).name or f"DeepcoinAlerter-Setup-{info['version']}.exe"
            if not name.lower().endswith('.exe'):
                name += '.exe'
            target = self.download_dir / name
            self.progress.emit(0, '开始下载更新…')
            _download(url, target, lambda percent, received, total: self.progress.emit(percent, f'下载更新 {percent}%'))
            if info['sha256']:
                actual = _sha256(target)
                if actual != info['sha256']:
                    target.unlink(missing_ok=True)
                    raise UpdateError('安装包校验失败，已删除下载文件')
            info['path'] = str(target)
            self.ready.emit(info)
        except UpdateError as exc:
            self.failed.emit(str(exc))
        except httpx.HTTPError as exc:
            self.failed.emit(f'网络请求失败：{exc}')
        except OSError as exc:
            self.failed.emit(f'文件写入失败：{exc}')
        except Exception as exc:
            self.failed.emit(f'检查更新失败：{exc}')
