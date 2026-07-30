"""App preferences stored in SQLite (poll interval)."""

from __future__ import annotations

import sqlite3

from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QMessageBox,
    QSpinBox,
    QVBoxLayout,
)

from newsdesk import db as dbmod


class SettingsDialog(QDialog):
    def __init__(self, conn: sqlite3.Connection, parent=None) -> None:
        super().__init__(parent)
        self._conn = conn
        self.setWindowTitle("Preferences")
        self.setMinimumWidth(360)

        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "Shorter intervals feel more “real-time” but use more bandwidth "
                "and may hit Telegram limits if too aggressive."
            )
        )

        form = QFormLayout()
        self._spin = QSpinBox()
        self._spin.setRange(10, 600)
        self._spin.setSuffix(" s")
        self._spin.setValue(dbmod.get_poll_interval_sec(self._conn))
        form.addRow("Poll interval:", self._spin)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _save(self) -> None:
        sec = self._spin.value()
        dbmod.set_setting(self._conn, "poll_interval_sec", str(sec))
        QMessageBox.information(
            self,
            "Preferences",
            f"Poll interval set to {sec}s. The background worker will use it on the next cycle.",
        )
        self.accept()
