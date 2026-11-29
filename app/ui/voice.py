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
        self._process_lock = threading.Lock()
        self._process: 'subprocess.Popen | None' = None
        self._stopping = False
        self._thread = threading.Thread(target=self._loop, daemon=True, name='voice')
        self._thread.start()

    def _run(self, script: 'str', text: 'str | None' = None, timeout: 'float' = 20.0) -> 'int':
        if sys.platform != 'win32':
            return 2
        env = dict(os.environ)
        if text is not None:
            env['DCA_VOICE_TEXT'] = text
        try:
            process = subprocess.Popen(
                ['powershell.exe', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden', '-Command', script],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=_CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError):
            return 3
        with self._process_lock:
            if self._stopping:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                return 3
            self._process = process
        try:
            process.communicate(timeout=timeout)
            return int(process.returncode)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            return 3
        except (OSError, subprocess.SubprocessError):
            if process.poll() is None:
                process.kill()
            return 3
        finally:
            with self._process_lock:
                if self._process is process:
                    self._process = None

    def available(self) -> 'bool':
        with self._lock:
            if self._available is None:
                self._available = self._run(_PROBE, timeout=8.0) == 0
            return self._available

    def speak(self, text: 'str') -> 'bool':
        if not text:
            return False
        with self._process_lock:
            if self._stopping:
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
        with self._process_lock:
            if self._stopping:
                return
            self._stopping = True
            process = self._process
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self._queue.put(None)
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=3)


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
