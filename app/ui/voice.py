'''Windows 离线语音播报：使用系统自带 SAPI，不联网。'''
from __future__ import annotations
import os
import queue
import subprocess
import sys
import threading

_CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

_PROBE = '''
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$zh = @($s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'zh*' })
if ($zh.Count -eq 0) { exit 2 }
exit 0
'''

_SPEAK = '''
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$zh = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'zh*' } | Select-Object -First 1
if (-not $zh) { exit 2 }
$s.SelectVoice($zh.VoiceInfo.Name)
$s.Rate = 0
$s.Volume = 100
$s.Speak($env:DCA_VOICE_TEXT)
'''


class VoiceService:
    def __init__(self) -> 'None':
        self._queue: 'queue.Queue[str | None]' = queue.Queue()
        self._available: 'bool | None' = None
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._loop, daemon=True, name='voice')
        self._thread.start()

    def _run(self, script: 'str', text: 'str | None' = None, timeout: 'float' = 20.0) -> 'int':
        if sys.platform != 'win32':
            return 2
        env = dict(os.environ)
        if text is not None:
            env['DCA_VOICE_TEXT'] = text
        try:
            result = subprocess.run(
                ['powershell.exe', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden', '-Command', script],
                env=env,
                capture_output=True,
                timeout=timeout,
                creationflags=_CREATE_NO_WINDOW,
            )
            return int(result.returncode)
        except (OSError, subprocess.SubprocessError):
            return 3

    def available(self) -> 'bool':
        with self._lock:
            if self._available is None:
                self._available = self._run(_PROBE, timeout=8.0) == 0
            return self._available

    def speak(self, text: 'str') -> 'bool':
        if not text:
            return False
        if self._queue.qsize() > 3:
            return False
        self._queue.put(text)
        return True

    def _loop(self) -> 'None':
        while True:
            text = self._queue.get()
            if text is None:
                return
            if not self.available():
                continue
            self._run(_SPEAK, text=text)

    def shutdown(self) -> 'None':
        self._queue.put(None)


_service: 'VoiceService | None' = None


def voice() -> 'VoiceService':
    global _service
    if _service is None:
        _service = VoiceService()
    return _service


def speak(text: 'str') -> 'bool':
    return voice().speak(text)


def voice_available() -> 'bool':
    return voice().available()


def shutdown_voice() -> 'None':
    if _service is not None:
        _service.shutdown()
