'''声音提示：优先播放随包分发的提示音，失败时退回系统提示音。'''
from __future__ import annotations
import logging
import sys
from pathlib import Path


def asset_path(name: 'str') -> 'Path':
    if getattr(sys, 'frozen', False):
        base = Path(getattr(sys, '_MEIPASS', Path(sys.executable).resolve().parent))
    else:
        base = Path(__file__).resolve().parents[2]
    return base / 'assets' / name


def play_alert() -> 'None':
    try:
        import winsound
    except ImportError:
        return
    path = asset_path('alert.wav')
    try:
        if path.is_file():
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
        else:
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
    except RuntimeError:
        logging.getLogger('app').warning('播放提示音失败')
