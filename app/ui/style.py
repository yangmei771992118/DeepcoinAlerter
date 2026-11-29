APP_QSS = """
QWidget {
    background: #0f172a;
    color: #e2e8f0;
    font-family: 'Microsoft YaHei UI', 'Segoe UI';
    font-size: 13px;
}
QMainWindow::separator {
    background: #1e293b;
    width: 1px;
    height: 1px;
}
QFrame#toolbar, QFrame#metricCard {
    background: #111c31;
    border: 1px solid #223047;
    border-radius: 10px;
}
QFrame#metricCard:hover {
    border-color: #3b82f6;
}
QLabel#appTitle {
    font-size: 19px;
    font-weight: 700;
    color: #f8fafc;
}
QLabel#sectionTitle {
    font-size: 15px;
    font-weight: 600;
    color: #f1f5f9;
    padding: 4px 0;
}
QLabel#metricName {
    color: #94a3b8;
    font-size: 11px;
}
QLabel#metricValue {
    color: #f8fafc;
    font-size: 20px;
    font-weight: 700;
}
QLabel#priceValue {
    color: #f8fafc;
    font-size: 27px;
    font-weight: 700;
}
QLabel#muted {
    color: #94a3b8;
    font-size: 11px;
}
QLabel#healthy {
    color: #4ade80;
    font-weight: 600;
}
QLabel#unhealthy {
    color: #f87171;
    font-weight: 600;
}
QPushButton {
    background: #1b2a41;
    border: 1px solid #2f4668;
    border-radius: 6px;
    padding: 6px 12px;
    min-height: 20px;
}
QPushButton:hover {
    background: #243b5a;
    border-color: #3b82f6;
}
QPushButton:pressed {
    background: #0f172a;
}
QPushButton:disabled {
    color: #64748b;
    background: #172033;
    border-color: #1e293b;
}
QPushButton#primary {
    background: #2563eb;
    border-color: #3b82f6;
    color: white;
    font-weight: 600;
}
QPushButton#primary:hover {
    background: #1d4ed8;
}
QPushButton#buy {
    background: #166534;
    border-color: #22c55e;
    color: white;
}
QPushButton#sell {
    background: #991b1b;
    border-color: #ef4444;
    color: white;
}
QPushButton#danger {
    background: #7f1d1d;
    border: 1px solid #dc2626;
    color: #fecaca;
    font-weight: 700;
}
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {
    background: #0f1a2c;
    border: 1px solid #2f4668;
    border-radius: 6px;
    padding: 6px 8px;
    selection-background-color: #2563eb;
}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus {
    border-color: #3b82f6;
}
QComboBox::drop-down {
    border: 0;
    width: 24px;
}
QComboBox QAbstractItemView {
    background: #111c31;
    border: 1px solid #2f4668;
    selection-background-color: #2563eb;
    outline: 0;
}
QTabWidget::pane {
    border: 1px solid #223047;
    border-radius: 8px;
    top: -1px;
    background: #0f172a;
}
QTabBar::tab {
    background: transparent;
    color: #94a3b8;
    padding: 9px 16px;
    border: 0;
    border-bottom: 2px solid transparent;
    margin-right: 2px;
}
QTabBar::tab:hover {
    color: #e2e8f0;
    background: #16233a;
}
QTabBar::tab:selected {
    color: #f8fafc;
    border-bottom: 2px solid #3b82f6;
    background: #16233a;
}
QTableWidget, QTreeWidget, QTextEdit, QListWidget {
    background: #0f1a2c;
    alternate-background-color: #122036;
    border: 1px solid #223047;
    border-radius: 8px;
    gridline-color: #1e293b;
    selection-background-color: #1d3455;
    selection-color: #f8fafc;
}
QTableWidget::item {
    padding: 5px 7px;
}
QTableWidget::item:selected {
    background: #1d3455;
    color: #f8fafc;
}
QHeaderView::section {
    background: #101d31;
    color: #94a3b8;
    border: 0;
    border-right: 1px solid #223047;
    border-bottom: 1px solid #223047;
    padding: 8px 7px;
    font-weight: 600;
}
QTableCornerButton::section {
    background: #101d31;
    border: 0;
}
QGroupBox {
    border: 1px solid #223047;
    border-radius: 8px;
    margin-top: 10px;
    padding: 12px 10px 8px 10px;
    font-weight: 600;
    color: #cbd5e1;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 4px;
    color: #94a3b8;
}
QProgressBar {
    background: #0f1a2c;
    border: 1px solid #2f4668;
    border-radius: 5px;
    text-align: center;
}
QProgressBar::chunk {
    background: #2563eb;
    border-radius: 4px;
}
QCheckBox {
    spacing: 8px;
    color: #cbd5e1;
}
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #2f4668;
    min-height: 28px;
    border-radius: 5px;
}
QScrollBar::handle:vertical:hover {
    background: #3b82f6;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 2px;
}
QScrollBar::handle:horizontal {
    background: #2f4668;
    min-width: 28px;
    border-radius: 5px;
}
QScrollBar::handle:horizontal:hover {
    background: #3b82f6;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}
QSplitter::handle {
    background: #1e293b;
}
QStatusBar {
    background: #0b1220;
    color: #94a3b8;
    border-top: 1px solid #1e293b;
}
QToolTip {
    background: #1e293b;
    color: #f8fafc;
    border: 1px solid #3b82f6;
    padding: 6px;
    border-radius: 4px;
}
QMenu {
    background: #111c31;
    border: 1px solid #2f4668;
    padding: 4px;
}
QMenu::item {
    padding: 6px 18px;
    border-radius: 4px;
}
QMenu::item:selected {
    background: #2563eb;
    color: white;
}
"""
