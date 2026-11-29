'''Windows 开机自启（写入 HKCU Run 键，无需管理员权限）。'''
from __future__ import annotations
import logging
import sys
from pathlib import Path

_RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
_NAME = 'DeepcoinAlerter'


def _command() -> 'str | None':
    if getattr(sys, 'frozen', False):
        return f'"{Path(sys.executable).resolve()}"'
    return None


def is_enabled() -> 'bool':
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, _NAME)
            return bool(value)
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_enabled(enabled: 'bool') -> 'bool':
    command = _command()
    if command is None:
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, _NAME, 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(key, _NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        logging.getLogger('app').warning('写入开机自启失败')
        return False
