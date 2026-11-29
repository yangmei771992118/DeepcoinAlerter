from __future__ import annotations
import subprocess
import sys
from pathlib import Path

EXE_NAME = '爱交易.exe'


def app_root() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def find_aitrade_exe() -> Path | None:
    root = app_root()
    for candidate in (root / EXE_NAME, root / 'aitrade' / EXE_NAME, root / 'tools' / EXE_NAME):
        if candidate.is_file():
            return candidate
    return None


def launch_aitrade() -> tuple[bool, str]:
    exe = find_aitrade_exe()
    if exe is None:
        return False, f'未找到 {EXE_NAME}，请确认它与本程序安装在同一目录'
    try:
        subprocess.Popen([str(exe)], cwd=str(exe.parent), close_fds=True)
    except OSError as exc:
        return False, f'启动爱交易失败：{exc}'
    return True, '已启动爱交易'
