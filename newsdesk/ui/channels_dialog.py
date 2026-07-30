"""Manage subscribed Telegram channels (SQLite-backed)."""

from __future__ import annotations

import sqlite3

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from newsdesk import db as dbmod


class ChannelsDialog(QDialog):
    def __init__(self, conn: sqlite3.Connection, parent=None) -> None:
        super().__init__(parent)
        self._conn = conn
        self.setWindowTitle("Subscriptions")
        self.setMinimumWidth(420)
        self.setMinimumHeight(360)

        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "Checked channels are polled. Changes apply on the next poll cycle.\n"
                "Removing a channel deletes its stored messages from this app."
            )
        )

        self._list = QListWidget()
        self._list.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self._list)

        row = QHBoxLayout()
        self._btn_add = QPushButton("Add channel…")
        self._btn_add.clicked.connect(self._add)
        self._btn_remove = QPushButton("Remove selected")
        self._btn_remove.clicked.connect(self._remove)
        row.addWidget(self._btn_add)
        row.addWidget(self._btn_remove)
        layout.addLayout(row)

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

        self._reload()

    def _reload(self) -> None:
        self._list.blockSignals(True)
        self._list.clear()
        for ch in dbmod.list_channels(self._conn):
            item = QListWidgetItem(ch.display_username)
            item.setFlags(
                item.flags()
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
            )
            item.setCheckState(
                Qt.CheckState.Checked if ch.enabled else Qt.CheckState.Unchecked
            )
            item.setData(Qt.ItemDataRole.UserRole, ch.channel_key)
            self._list.addItem(item)
        self._list.blockSignals(False)

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        ck = item.data(Qt.ItemDataRole.UserRole)
        if not ck:
            return
        en = item.checkState() == Qt.CheckState.Checked
        dbmod.set_channel_enabled(self._conn, str(ck), en)

    def _add(self) -> None:
        text, ok = QInputDialog.getText(
            self,
            "Add channel",
            "Public channel username (e.g. @channelname or channelname):",
        )
        if not ok or not text.strip():
            return
        ok2, err = dbmod.add_channel(self._conn, text.strip())
        if not ok2:
            QMessageBox.warning(self, "Subscriptions", err or "Could not add channel")
            return
        self._reload()

    def _remove(self) -> None:
        item = self._list.currentItem()
        if not item:
            return
        ck = item.data(Qt.ItemDataRole.UserRole)
        if not ck:
            return
        name = item.text()
        r = QMessageBox.question(
            self,
            "Remove channel",
            f"Remove {name} and delete all its messages from the database?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if r != QMessageBox.StandardButton.Yes:
            return
        dbmod.remove_channel(self._conn, str(ck))
        self._reload()
