"""Dark theme stylesheet matching the News Desk mockup."""

APP_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #1a1d23;
    color: #e8eaed;
    font-family: "Segoe UI", "Helvetica Neue", sans-serif;
    font-size: 13px;
}
QMenuBar {
    background-color: #14161b;
    color: #e8eaed;
    border-bottom: 1px solid #2a2f3a;
    padding: 2px;
}
QMenuBar::item:selected { background-color: #2a3140; }
QMenu {
    background-color: #1e222a;
    color: #e8eaed;
    border: 1px solid #2a2f3a;
}
QMenu::item:selected { background-color: #2d6cdf; }
QSplitter::handle {
    background-color: #2a2f3a;
    width: 1px;
}
QScrollBar:vertical {
    background: #1a1d23;
    width: 10px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #3a4150;
    border-radius: 4px;
    min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal {
    background: #1a1d23;
    height: 10px;
}
QScrollBar::handle:horizontal {
    background: #3a4150;
    border-radius: 4px;
    min-width: 24px;
}
QLineEdit, QComboBox, QDateEdit, QDateTimeEdit {
    background-color: #12141a;
    color: #e8eaed;
    border: 1px solid #323846;
    border-radius: 6px;
    padding: 6px 10px;
    min-height: 18px;
}
QLineEdit:focus, QComboBox:focus, QDateEdit:focus {
    border: 1px solid #2d6cdf;
}
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background-color: #1e222a;
    color: #e8eaed;
    selection-background-color: #2d6cdf;
    border: 1px solid #323846;
}
QPushButton {
    background-color: #252a34;
    color: #e8eaed;
    border: 1px solid #3a4150;
    border-radius: 6px;
    padding: 7px 14px;
}
QPushButton:hover { background-color: #303848; }
QPushButton:pressed { background-color: #1c2028; }
QPushButton#primaryButton {
    background-color: #2d6cdf;
    border: 1px solid #2d6cdf;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#primaryButton:hover { background-color: #3b7aef; }
QPushButton#addChannelBtn {
    background-color: #2d6cdf;
    border: none;
    color: #ffffff;
    font-size: 18px;
    font-weight: 700;
    border-radius: 6px;
    min-width: 32px;
    max-width: 32px;
    min-height: 28px;
    max-height: 28px;
    padding: 0;
}
QPushButton#addChannelBtn:hover { background-color: #3b7aef; }
QTableWidget {
    background-color: #1a1d23;
    alternate-background-color: #1e222a;
    gridline-color: transparent;
    border: none;
    selection-background-color: #2d6cdf;
    selection-color: #ffffff;
}
QTableWidget::item { padding: 8px 10px; border-bottom: 1px solid #252a34; }
QHeaderView::section {
    background-color: #14161b;
    color: #9aa3b2;
    border: none;
    border-bottom: 1px solid #2a2f3a;
    padding: 8px 10px;
    font-weight: 600;
}
QListWidget {
    background-color: #14161b;
    border: none;
    outline: none;
}
QListWidget::item {
    padding: 8px 6px;
    border-radius: 6px;
    margin: 1px 4px;
}
QListWidget::item:selected { background-color: #252a34; }
QListWidget::item:hover { background-color: #1e222a; }
QCheckBox { spacing: 8px; color: #e8eaed; }
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 3px;
    border: 1px solid #4a5568;
    background: #12141a;
}
QCheckBox::indicator:checked {
    background-color: #2d6cdf;
    border-color: #2d6cdf;
}
QTextBrowser {
    background-color: #1a1d23;
    color: #e8eaed;
    border: none;
    padding: 8px;
}
QLabel#panelTitle {
    font-size: 15px;
    font-weight: 700;
    color: #ffffff;
}
QLabel#mutedLabel { color: #8b95a8; }
QLabel#statusDot {
    color: #3dd68c;
    font-size: 14px;
}
QFrame#sidebarPanel, QFrame#detailPanel {
    background-color: #14161b;
    border: none;
}
QFrame#centerPanel {
    background-color: #1a1d23;
    border: none;
}
QFrame#filterBar, QFrame#actionBar {
    background-color: #1a1d23;
    border: none;
}
QFrame#sidebarFooter {
    background-color: #101218;
    border-top: 1px solid #2a2f3a;
}
QToolTip {
    background-color: #1e222a;
    color: #e8eaed;
    border: 1px solid #323846;
}
"""
