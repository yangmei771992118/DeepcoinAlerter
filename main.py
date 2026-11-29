from __future__ import annotations
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from PySide6.QtCore import QLockFile
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox
from app import __version__
from app.config import load_config
from app.ui.main_window import MainWindow
from app.ui.style import APP_QSS

def resource_path(relative: 'str') -> 'Path':
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent.parent))
    return base / relative

def configure_logging(data_dir: 'Path') -> 'None':
    log_dir = data_dir / 'logs'
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / 'app.log', maxBytes=1000000, backupCount=3, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s'))
    logging.basicConfig(level=logging.INFO, handlers=[handler])

def main() -> 'int':
    if os.name == 'nt':
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('DeepcoinAlerter.Desktop.0.1')
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName('爱交易行情预判')
    app.setApplicationVersion(__version__)
    app.setOrganizationName('LocalAnalytics')
    app.setStyle('Fusion')
    app.setStyleSheet(APP_QSS)
    icon = QIcon(str(resource_path('assets/app_icon.svg')))
    app.setWindowIcon(icon)
    config = load_config()
    config.data_dir.mkdir(parents=True, exist_ok=True)
    configure_logging(config.data_dir)
    lock = QLockFile(str(config.data_dir / 'app.lock'))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        QMessageBox.information(None, '已经运行', '爱交易行情预判已在运行，请勿重复打开。')
        return 0
    app._single_instance_lock = lock
    def handle_exception(exc_type, exc_value, exc_traceback) -> 'None':
        logging.getLogger('app').critical('未处理异常', exc_info=(exc_type, exc_value, exc_traceback))
        QMessageBox.critical(None, '应用错误', f'发生未处理错误：{exc_value}\n详细日志已写入本地数据目录。')

    sys.excepthook = handle_exception
    window = MainWindow(config, icon)
    window.show()
    return app.exec()

if __name__ == '__main__':
    raise SystemExit(main())
