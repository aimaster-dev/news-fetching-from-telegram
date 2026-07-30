"""Run the desktop app: python -m newsdesk"""

from __future__ import annotations

import sys

from PyQt6.QtWidgets import QApplication

from newsdesk.ui.main_window import MainWindow


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("News desk")
    app.setOrganizationName("Newsdesk")
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)

    win = MainWindow()
    app.aboutToQuit.connect(win._shutdown_worker)
    win.show()
    raise SystemExit(app.exec())


if __name__ == "__main__":
    main()
