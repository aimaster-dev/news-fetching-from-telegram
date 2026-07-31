"""Main PyQt window: three-pane dark News Desk UI."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from urllib.parse import urlparse

from PyQt6.QtCore import QDate, QSize, Qt, QThread, QTimer, QUrl
from PyQt6.QtGui import QAction, QCloseEvent, QColor, QDesktopServices, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMenuBar,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyle,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from docx import Document

from newsdesk import config
from newsdesk import db as dbmod
from newsdesk.db import (
    NewsFilter,
    NewsRow,
    init_schema,
    insert_messages,
    list_messages,
    mark_all_seen,
    mark_seen_many,
    mark_unseen_many,
    migrate_jsonl,
    unseen_count,
)
from newsdesk.fetch_worker import FetchWorker
from newsdesk.ui.settings_dialog import SettingsDialog
from newsdesk.ui.styles import APP_STYLESHEET

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("News Desk")
        self.setMinimumSize(QSize(1200, 720))
        self.resize(1400, 860)
        self.setStyleSheet(APP_STYLESHEET)

        self._conn = sqlite3.connect(str(config.DB_PATH), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        init_schema(self._conn)
        dbmod.bootstrap_channels_and_poll_state(self._conn)

        self._filter_mode = NewsFilter.ALL
        self._channel_filter: str | None = None
        self._rows: list[NewsRow] = []
        self._current_row: NewsRow | None = None
        self._current_link: str = ""
        self._session_new_count = 0
        self._worker_status = "Starting…"

        self._build_menu_bar()
        self._build_ui()
        self._setup_tray()
        self._worker_stopped = False

        imported = self._maybe_migrate_jsonl()
        if imported:
            self._worker_status = f"Imported {imported} messages from JSONL"
            self._update_sidebar_status()

        self._thread = QThread(self)
        self._worker = FetchWorker()
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.new_batch.connect(self._on_new_batch)
        self._worker.enrichment_done.connect(self._schedule_reload)
        self._worker.status.connect(self._on_worker_status)
        self._worker.fatal_error.connect(self._on_fatal_error)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(config.UI_REFRESH_MS)
        self._debounce.timeout.connect(self._reload_all)

        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(250)
        self._search_debounce.timeout.connect(self._reload_list)

        self._reload_channels()
        self._reload_list()
        self._update_window_title()
        self._thread.start()

    # ── layout ──────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(1)
        root.addWidget(splitter)

        splitter.addWidget(self._build_sidebar())
        splitter.addWidget(self._build_center())
        splitter.addWidget(self._build_detail())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 2)
        splitter.setSizes([260, 640, 420])

    def _build_sidebar(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("sidebarPanel")
        panel.setMinimumWidth(220)
        panel.setMaximumWidth(340)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 12, 12, 0)
        layout.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("Channels")
        title.setObjectName("panelTitle")
        header.addWidget(title)
        header.addStretch(1)
        self._btn_add_channel = QPushButton("+")
        self._btn_add_channel.setObjectName("addChannelBtn")
        self._btn_add_channel.setToolTip("Add channel")
        self._btn_add_channel.clicked.connect(self._add_channel)
        header.addWidget(self._btn_add_channel)
        layout.addLayout(header)

        self._channel_list = QListWidget()
        self._channel_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._channel_list.customContextMenuRequested.connect(self._channel_context_menu)
        self._channel_list.itemClicked.connect(self._on_channel_clicked)
        layout.addWidget(self._channel_list, 1)

        footer = QFrame()
        footer.setObjectName("sidebarFooter")
        fl = QVBoxLayout(footer)
        fl.setContentsMargins(8, 10, 8, 12)
        fl.setSpacing(4)
        status_row = QHBoxLayout()
        self._status_dot = QLabel("●")
        self._status_dot.setObjectName("statusDot")
        status_row.addWidget(self._status_dot)
        self._fetch_lbl = QLabel("Fetching: 0 channels")
        self._fetch_lbl.setObjectName("mutedLabel")
        status_row.addWidget(self._fetch_lbl, 1)
        fl.addLayout(status_row)
        self._new_lbl = QLabel("New messages: 0")
        self._new_lbl.setObjectName("mutedLabel")
        fl.addWidget(self._new_lbl)
        self._worker_lbl = QLabel("Starting…")
        self._worker_lbl.setObjectName("mutedLabel")
        self._worker_lbl.setWordWrap(True)
        fl.addWidget(self._worker_lbl)
        layout.addWidget(footer)
        return panel

    def _build_center(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("centerPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 12, 12, 8)
        layout.setSpacing(10)

        filters = QFrame()
        filters.setObjectName("filterBar")
        fl = QHBoxLayout(filters)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(8)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Search messages...")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._on_search_changed)
        self._search.returnPressed.connect(self._reload_list)
        fl.addWidget(self._search, 2)

        self._channel_combo = QComboBox()
        self._channel_combo.setMinimumWidth(140)
        self._channel_combo.addItem("All Channels", None)
        self._channel_combo.currentIndexChanged.connect(self._on_channel_filter_changed)
        fl.addWidget(self._channel_combo)

        self._status_combo = QComboBox()
        self._status_combo.setMinimumWidth(120)
        self._status_combo.addItem("All Status", NewsFilter.ALL)
        self._status_combo.addItem("Unread", NewsFilter.UNSEEN)
        self._status_combo.addItem("Read", NewsFilter.SEEN)
        self._status_combo.addItem("Favorites", NewsFilter.FAVORITES)
        self._status_combo.currentIndexChanged.connect(self._on_status_filter_changed)
        fl.addWidget(self._status_combo)

        self._from_dt = QDateEdit()
        self._from_dt.setCalendarPopup(True)
        self._from_dt.setDisplayFormat("yyyy-MM-dd")
        self._from_dt.setDate(QDate.currentDate().addYears(-1))
        self._from_dt.setSpecialValueText("Any")
        fl.addWidget(self._from_dt)

        to_lbl = QLabel("to")
        to_lbl.setObjectName("mutedLabel")
        fl.addWidget(to_lbl)

        self._to_dt = QDateEdit()
        self._to_dt.setCalendarPopup(True)
        self._to_dt.setDisplayFormat("yyyy-MM-dd")
        self._to_dt.setDate(QDate.currentDate())
        fl.addWidget(self._to_dt)

        self._date_filter_on = False

        btn_search = QPushButton("🔍 Search")
        btn_search.setObjectName("primaryButton")
        btn_search.clicked.connect(self._apply_search)
        fl.addWidget(btn_search)

        btn_clear_dates = QPushButton("Clear dates")
        btn_clear_dates.setToolTip("Ignore date range and show all dates")
        btn_clear_dates.clicked.connect(self._clear_date_filter)
        fl.addWidget(btn_clear_dates)

        layout.addWidget(filters)

        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["Title / Message", "Channel", "Date", "Status"])
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        self._table.setShowGrid(False)
        self._table.setWordWrap(False)

        hdr = self._table.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemSelectionChanged.connect(self._on_table_selection_changed)
        layout.addWidget(self._table, 1)

        actions = QFrame()
        actions.setObjectName("actionBar")
        al = QHBoxLayout(actions)
        al.setContentsMargins(0, 4, 0, 0)
        al.setSpacing(8)

        for text, slot in (
            ("Mark Read", self._mark_selected_read),
            ("Mark Unread", self._mark_selected_unread),
            ("★ Add Favorite", self._add_selected_favorites),
            ("🗑 Delete", self._delete_selected_news),
            ("📄 Export to Word", self._export_selected_to_docx),
        ):
            btn = QPushButton(text)
            btn.clicked.connect(slot)
            al.addWidget(btn)

        al.addStretch(1)
        self._total_lbl = QLabel("Total: 0 messages")
        self._total_lbl.setObjectName("mutedLabel")
        al.addWidget(self._total_lbl)
        layout.addWidget(actions)
        return panel

    def _build_detail(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("detailPanel")
        panel.setMinimumWidth(300)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        self._detail_title = QLabel("Select a message")
        self._detail_title.setWordWrap(True)
        self._detail_title.setObjectName("panelTitle")
        self._detail_title.setStyleSheet("font-size: 18px; font-weight: 700;")
        layout.addWidget(self._detail_title)

        self._detail_meta = QLabel("")
        self._detail_meta.setObjectName("mutedLabel")
        self._detail_meta.setWordWrap(True)
        layout.addWidget(self._detail_meta)

        self._detail_link = QLabel("")
        self._detail_link.setTextFormat(Qt.TextFormat.RichText)
        self._detail_link.setOpenExternalLinks(True)
        self._detail_link.setWordWrap(True)
        layout.addWidget(self._detail_link)

        self._detail = QTextBrowser()
        self._detail.setOpenExternalLinks(True)
        layout.addWidget(self._detail, 1)

        link_row = QHBoxLayout()
        self._btn_open_link = QPushButton("Open Link")
        self._btn_open_link.setObjectName("primaryButton")
        self._btn_open_link.clicked.connect(self._open_current_link)
        self._btn_open_link.setEnabled(False)
        self._btn_copy_link = QPushButton("Copy Link")
        self._btn_copy_link.clicked.connect(self._copy_current_link)
        self._btn_copy_link.setEnabled(False)
        link_row.addWidget(self._btn_open_link)
        link_row.addWidget(self._btn_copy_link)
        link_row.addStretch(1)
        layout.addLayout(link_row)
        return panel

    # ── channels sidebar ────────────────────────────────────────────────────

    def _reload_channels(self) -> None:
        counts = dbmod.unseen_counts_by_channel(self._conn)
        channels = dbmod.list_channels(self._conn)

        prev_key = None
        cur = self._channel_list.currentItem()
        if cur:
            prev_key = cur.data(Qt.ItemDataRole.UserRole)

        self._channel_list.clear()
        for ch in channels:
            unread = counts.get(ch.channel_key, 0)
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, ch.channel_key)
            item.setData(Qt.ItemDataRole.UserRole + 1, ch.display_username)
            item.setSizeHint(QSize(0, 36))
            self._channel_list.addItem(item)

            row = QWidget()
            hl = QHBoxLayout(row)
            hl.setContentsMargins(6, 2, 8, 2)
            hl.setSpacing(8)
            cb = QCheckBox()
            cb.setChecked(ch.enabled)
            cb.stateChanged.connect(
                lambda state, key=ch.channel_key: self._toggle_channel(
                    key, state == Qt.CheckState.Checked.value
                )
            )
            name = QLabel(ch.display_username.lstrip("@"))
            name.setStyleSheet(
                "color: #ffffff; font-weight: 600;" if unread else "color: #9aa3b2;"
            )
            hl.addWidget(cb)
            hl.addWidget(name, 1)
            if unread:
                badge = QLabel(str(unread))
                badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
                badge.setMinimumWidth(28)
                badge.setStyleSheet(
                    "background-color: #2d6cdf; color: white; border-radius: 10px;"
                    "padding: 2px 8px; font-size: 11px; font-weight: 700;"
                )
                hl.addWidget(badge)
            self._channel_list.setItemWidget(item, row)
            if prev_key and ch.channel_key == prev_key:
                self._channel_list.setCurrentItem(item)

        self._channel_combo.blockSignals(True)
        current = self._channel_combo.currentData()
        self._channel_combo.clear()
        self._channel_combo.addItem("All Channels", None)
        for ch in channels:
            self._channel_combo.addItem(ch.display_username, ch.channel_key)
        idx = 0
        if current:
            for i in range(self._channel_combo.count()):
                if self._channel_combo.itemData(i) == current:
                    idx = i
                    break
        self._channel_combo.setCurrentIndex(idx)
        self._channel_combo.blockSignals(False)

        enabled_n = sum(1 for ch in channels if ch.enabled)
        self._fetch_lbl.setText(f"Fetching: {enabled_n} channels")
        self._update_sidebar_status()

    def _toggle_channel(self, channel_key: str, enabled: bool) -> None:
        dbmod.set_channel_enabled(self._conn, channel_key, enabled)
        self._reload_channels()

    def _update_sidebar_status(self) -> None:
        self._new_lbl.setText(f"New messages: {self._session_new_count}")
        self._worker_lbl.setText(self._worker_status)

    def _on_channel_clicked(self, item: QListWidgetItem) -> None:
        ck = item.data(Qt.ItemDataRole.UserRole)
        if not ck:
            return
        for i in range(self._channel_combo.count()):
            if self._channel_combo.itemData(i) == ck:
                self._channel_combo.setCurrentIndex(i)
                break

    def _channel_context_menu(self, pos) -> None:
        item = self._channel_list.itemAt(pos)
        if not item:
            return
        menu = QMenu(self)
        act_remove = menu.addAction("Remove channel…")
        chosen = menu.exec(self._channel_list.mapToGlobal(pos))
        if chosen == act_remove:
            self._remove_channel(item)

    def _add_channel(self) -> None:
        text, ok = QInputDialog.getText(
            self,
            "Add channel",
            "Public channel username (e.g. @channelname):",
        )
        if not ok or not text.strip():
            return
        ok2, err = dbmod.add_channel(self._conn, text.strip())
        if not ok2:
            QMessageBox.warning(self, "News Desk", err or "Could not add channel")
            return
        self._reload_channels()

    def _remove_channel(self, item: QListWidgetItem) -> None:
        ck = item.data(Qt.ItemDataRole.UserRole)
        name = item.data(Qt.ItemDataRole.UserRole + 1) or item.text()
        if not ck:
            return
        r = QMessageBox.question(
            self,
            "Remove channel",
            f"Remove {name} and delete all its messages?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if r != QMessageBox.StandardButton.Yes:
            return
        dbmod.remove_channel(self._conn, str(ck))
        if self._channel_filter == ck:
            self._channel_filter = None
        self._reload_channels()
        self._reload_list()

    # ── filters / list ──────────────────────────────────────────────────────

    def _on_search_changed(self, _text: str) -> None:
        self._search_debounce.start()

    def _on_status_filter_changed(self, _index: int) -> None:
        data = self._status_combo.currentData()
        if data is not None:
            self._filter_mode = data
        self._reload_list()

    def _on_channel_filter_changed(self, _index: int) -> None:
        self._channel_filter = self._channel_combo.currentData()
        self._reload_list()

    def _apply_search(self) -> None:
        self._date_filter_on = True
        self._reload_list()

    def _clear_date_filter(self) -> None:
        self._date_filter_on = False
        self._reload_list()

    def _date_filter_bounds_utc(self) -> tuple[str | None, str | None]:
        if not self._date_filter_on:
            return None, None
        start = datetime(
            self._from_dt.date().year(),
            self._from_dt.date().month(),
            self._from_dt.date().day(),
            tzinfo=timezone.utc,
        )
        end = datetime(
            self._to_dt.date().year(),
            self._to_dt.date().month(),
            self._to_dt.date().day(),
            23,
            59,
            59,
            tzinfo=timezone.utc,
        )
        if end < start:
            start, end = end, start
        return start.isoformat(), end.isoformat()

    def _reload_all(self) -> None:
        self._reload_channels()
        self._reload_list()

    def _reload_list(self) -> None:
        start_utc, end_utc = self._date_filter_bounds_utc()
        query = self._search.text().strip()
        rows = list_messages(
            self._conn,
            self._filter_mode,
            limit=config.LIST_PAGE_SIZE,
            start_utc=start_utc,
            end_utc=end_utc,
            query=query,
            channel_key=self._channel_filter,
        )
        self._rows = rows

        selected_keys = {
            (r.channel_key, r.message_id)
            for r in self._selected_rows()
        }

        self._table.blockSignals(True)
        self._table.setRowCount(0)
        self._table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            preview = (row.text or "").replace("\n", " ").strip()
            if len(preview) > 100:
                preview = preview[:100] + "…"
            if row.is_favorite:
                preview = "★ " + preview

            title_item = QTableWidgetItem(preview or "(empty)")
            ch_item = QTableWidgetItem(row.channel_label.lstrip("@"))
            date_item = QTableWidgetItem(_format_date(row.date_utc))
            status_item = QTableWidgetItem("Unread" if not row.is_seen else "Read")

            if not row.is_seen:
                bold = QFont()
                bold.setBold(True)
                title_item.setFont(bold)
                status_item.setForeground(QColor("#ffffff"))
            else:
                status_item.setForeground(QColor("#8b95a8"))
                title_item.setForeground(QColor("#c5cad3"))

            for item in (title_item, ch_item, date_item, status_item):
                item.setData(Qt.ItemDataRole.UserRole, i)

            self._table.setItem(i, 0, title_item)
            self._table.setItem(i, 1, ch_item)
            self._table.setItem(i, 2, date_item)
            self._table.setItem(i, 3, status_item)

            if (row.channel_key, row.message_id) in selected_keys:
                self._table.selectRow(i)

        self._table.blockSignals(False)
        self._total_lbl.setText(f"Total: {len(rows)} messages")
        self._update_window_title()

        if not self._table.selectedItems() and rows:
            self._show_detail(None)
        elif self._table.selectedItems():
            self._on_table_selection_changed()

    def _on_table_selection_changed(self) -> None:
        rows = self._selected_rows()
        if len(rows) == 1:
            self._show_detail(rows[0])
        elif not rows:
            self._show_detail(None)

    def _show_detail(self, row: NewsRow | None) -> None:
        self._current_row = row
        if not row:
            self._detail_title.setText("Select a message")
            self._detail_meta.setText("")
            self._detail_link.setText("")
            self._detail.clear()
            self._current_link = ""
            self._btn_open_link.setEnabled(False)
            self._btn_copy_link.setEnabled(False)
            return

        title = _headline_from_row(row)
        self._detail_title.setText(title)
        self._detail_meta.setText(
            f"{row.channel_label.lstrip('@')}  ·  {_format_date(row.date_utc)}"
        )
        link = _primary_link(row)
        self._current_link = link
        if link:
            self._detail_link.setText(
                f'Link: <a href="{_html_escape(link)}" style="color:#4c8dff">{_html_escape(link)}</a>'
            )
            self._btn_open_link.setEnabled(True)
            self._btn_copy_link.setEnabled(True)
        else:
            self._detail_link.setText("")
            self._btn_open_link.setEnabled(False)
            self._btn_copy_link.setEnabled(False)
        self._detail.setHtml(_build_detail_html(row))

    def _open_current_link(self) -> None:
        if self._current_link:
            QDesktopServices.openUrl(QUrl(self._current_link))

    def _copy_current_link(self) -> None:
        if not self._current_link:
            return
        QApplication.clipboard().setText(self._current_link)
        self._worker_status = "Link copied"
        self._update_sidebar_status()

    # ── selection helpers ───────────────────────────────────────────────────

    def _selected_rows(self) -> list[NewsRow]:
        indexes = sorted({item.row() for item in self._table.selectedItems()})
        out: list[NewsRow] = []
        for i in indexes:
            if 0 <= i < len(self._rows):
                out.append(self._rows[i])
        return out

    def _selected_pairs(self) -> list[tuple[str, int]]:
        return [(r.channel_key, r.message_id) for r in self._selected_rows()]

    # ── actions ─────────────────────────────────────────────────────────────

    def _export_selected_to_docx(self) -> None:
        rows = self._selected_rows()
        if not rows:
            QMessageBox.information(self, "News Desk", "Select one or more messages to export.")
            return
        default_name = f"news-export-{datetime.now().strftime('%Y%m%d-%H%M%S')}.docx"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export selected news",
            str(config.ROOT / default_name),
            "Word Document (*.docx)",
        )
        if not path:
            return
        if not path.lower().endswith(".docx"):
            path += ".docx"

        doc = Document()
        doc.add_heading("News export", level=1)
        doc.add_paragraph(f"Exported at {datetime.now(timezone.utc).isoformat()}")
        doc.add_paragraph(f"Items: {len(rows)}")

        for idx, row in enumerate(rows, start=1):
            doc.add_heading(f"{idx}. {row.channel_label}", level=2)
            doc.add_paragraph(f"Date: {row.date_utc}")
            doc.add_paragraph(f"Message ID: {row.message_id}")
            if row.is_favorite and row.favorite_note.strip():
                p = doc.add_paragraph()
                p.add_run("Favorite note: ").bold = True
                p.add_run(row.favorite_note)
            doc.add_paragraph("Telegram text:")
            doc.add_paragraph(_simplify_telegram_text(row.text))
            fetched = _flatten_link_fetches_for_doc(row.link_fetches)
            if fetched:
                doc.add_paragraph("Fetched from links/media:")
                doc.add_paragraph(fetched)

        doc.save(path)
        QMessageBox.information(self, "News Desk", f"Exported {len(rows)} item(s) to:\n{path}")

    def _mark_selected_read(self) -> None:
        pairs = self._selected_pairs()
        if not pairs:
            QMessageBox.information(self, "News Desk", "Select one or more messages.")
            return
        mark_seen_many(self._conn, pairs)
        self._reload_all()

    def _mark_selected_unread(self) -> None:
        pairs = self._selected_pairs()
        if not pairs:
            QMessageBox.information(self, "News Desk", "Select one or more messages.")
            return
        mark_unseen_many(self._conn, pairs)
        self._reload_all()

    def _add_selected_favorites(self) -> None:
        pairs = self._selected_pairs()
        if not pairs:
            QMessageBox.information(self, "News Desk", "Select one or more messages.")
            return
        note, ok = QInputDialog.getMultiLineText(
            self,
            "Favorites",
            "Optional note (applied to all selected items; leave empty to skip):",
            "",
        )
        if not ok:
            return
        dbmod.add_favorites_many(self._conn, pairs, note.strip())
        self._reload_list()
        self._on_table_selection_changed()

    def _remove_selected_favorites(self) -> None:
        pairs = self._selected_pairs()
        if not pairs:
            QMessageBox.information(self, "News Desk", "Select one or more messages.")
            return
        dbmod.remove_favorites_many(self._conn, pairs)
        self._reload_list()

    def _edit_favorite_note(self) -> None:
        pairs = self._selected_pairs()
        if len(pairs) != 1:
            QMessageBox.information(
                self,
                "News Desk",
                "Select exactly one message to edit its favorite note.",
            )
            return
        row = self._selected_rows()[0]
        if not row.is_favorite:
            QMessageBox.information(self, "News Desk", "That message is not in favorites.")
            return
        note, ok = QInputDialog.getMultiLineText(
            self,
            "Favorite note",
            "Note:",
            row.favorite_note,
        )
        if not ok:
            return
        dbmod.update_favorite_note(self._conn, pairs[0][0], pairs[0][1], note)
        self._reload_list()
        self._on_table_selection_changed()

    def _mark_all_read(self) -> None:
        mark_all_seen(self._conn)
        self._reload_all()

    def _delete_selected_news(self) -> None:
        pairs = self._selected_pairs()
        if not pairs:
            QMessageBox.information(self, "News Desk", "Select one or more messages.")
            return
        n = len(pairs)
        r = QMessageBox.question(
            self,
            "Delete messages",
            f"Remove {n} item(s) from the database?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if r != QMessageBox.StandardButton.Yes:
            return
        dbmod.delete_messages_many(self._conn, pairs)
        self._show_detail(None)
        self._reload_all()

    def _clear_all_news(self) -> None:
        r = QMessageBox.warning(
            self,
            "Clear all messages",
            "Delete every stored news item and read-state? This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if r != QMessageBox.StandardButton.Yes:
            return
        dbmod.delete_all_messages(self._conn)
        self._show_detail(None)
        self._reload_all()

    # ── worker / tray / menus ───────────────────────────────────────────────

    def _maybe_migrate_jsonl(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()
        n = int(row["c"]) if row else 0
        if n == 0:
            return migrate_jsonl(self._conn, config.RECORDS_JSONL_PATH)
        return 0

    def _setup_tray(self) -> None:
        self._tray = QSystemTrayIcon(self)
        icon = self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        self._tray.setIcon(icon)
        self._tray.setToolTip("News Desk")

        tray_menu = QMenu()
        act_show = QAction("Show", self)
        act_show.triggered.connect(self.showNormal)
        act_show.triggered.connect(self.raise_)
        act_show.triggered.connect(self.activateWindow)
        tray_menu.addAction(act_show)
        tray_menu.addSeparator()
        act_quit = QAction("Quit", self)
        act_quit.triggered.connect(QApplication.instance().quit)
        tray_menu.addAction(act_quit)
        self._tray.setContextMenu(tray_menu)
        self._tray.activated.connect(self._tray_activated)
        self._tray.show()

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def _schedule_reload(self) -> None:
        self._debounce.start()

    def _on_worker_status(self, text: str) -> None:
        self._worker_status = text
        self._update_sidebar_status()

    def _on_new_batch(self, records: list) -> None:
        inserted = insert_messages(self._conn, records)
        self._session_new_count += len(inserted)
        self._schedule_reload()
        self._update_sidebar_status()
        self._update_window_title()
        if not inserted:
            return
        if not self.isActiveWindow() or not self.isVisible():
            n = len(inserted)
            self._tray.showMessage(
                "News Desk",
                f"{n} new post{'s' if n != 1 else ''}",
                QSystemTrayIcon.MessageIcon.Information,
                8000,
            )
            QApplication.beep()

    def _build_menu_bar(self) -> None:
        bar = QMenuBar(self)
        self.setMenuBar(bar)

        m_ch = bar.addMenu("&Channels")
        act_add = QAction("&Add channel…", self)
        act_add.triggered.connect(self._add_channel)
        m_ch.addAction(act_add)

        m_tools = bar.addMenu("&Tools")
        act_pref = QAction("&Preferences…", self)
        act_pref.triggered.connect(self._open_settings_dialog)
        m_tools.addAction(act_pref)
        act_refresh = QAction("&Refresh", self)
        act_refresh.triggered.connect(self._reload_all)
        m_tools.addAction(act_refresh)

        m_news = bar.addMenu("&News")
        act_all = QAction("Mark &all unseen read", self)
        act_all.triggered.connect(self._mark_all_read)
        m_news.addAction(act_all)
        act_note = QAction("Edit &favorite note…", self)
        act_note.triggered.connect(self._edit_favorite_note)
        m_news.addAction(act_note)
        act_rm_fav = QAction("Remove from &favorites", self)
        act_rm_fav.triggered.connect(self._remove_selected_favorites)
        m_news.addAction(act_rm_fav)
        act_export = QAction("&Export selected to Word…", self)
        act_export.triggered.connect(self._export_selected_to_docx)
        m_news.addAction(act_export)
        m_news.addSeparator()
        act_del = QAction("&Delete selected…", self)
        act_del.triggered.connect(self._delete_selected_news)
        m_news.addAction(act_del)
        act_clear = QAction("&Clear all messages…", self)
        act_clear.triggered.connect(self._clear_all_news)
        m_news.addAction(act_clear)

    def _open_settings_dialog(self) -> None:
        dlg = SettingsDialog(self._conn, self)
        dlg.exec()

    def _on_fatal_error(self, message: str) -> None:
        QMessageBox.critical(self, "News Desk", message)
        self._worker_status = "Stopped — error"
        self._status_dot.setStyleSheet("color: #e35d6a;")
        self._update_sidebar_status()

    def _update_window_title(self) -> None:
        u = unseen_count(self._conn)
        self.setWindowTitle(f"News Desk — {u} unseen")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._tray.isVisible():
            hide = QMessageBox.question(
                self,
                "News Desk",
                "Minimize to system tray instead of quitting?",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No
                | QMessageBox.StandardButton.Cancel,
            )
            if hide == QMessageBox.StandardButton.Yes:
                event.ignore()
                self.hide()
                self._tray.showMessage(
                    "News Desk",
                    "Still polling in the background.",
                    QSystemTrayIcon.MessageIcon.Information,
                    3000,
                )
                return
            if hide == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
            if hide == QMessageBox.StandardButton.No:
                self._shutdown_worker()
                QApplication.instance().quit()
                event.accept()
                return
        self._shutdown_worker()
        event.accept()

    def _shutdown_worker(self) -> None:
        if self._worker_stopped:
            return
        self._worker_stopped = True
        self._worker.stop()
        self._thread.quit()
        self._thread.wait(8000)
        self._conn.close()


def _html_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _format_date(date_utc: str) -> str:
    if not date_utc:
        return ""
    try:
        dt = datetime.fromisoformat(date_utc.replace("Z", "+00:00"))
        return dt.strftime("%b %d, %Y %H:%M")
    except ValueError:
        return date_utc[:19].replace("T", " ")


def _headline_from_row(row: NewsRow) -> str:
    try:
        blocks = json.loads(row.link_fetches or "[]")
    except json.JSONDecodeError:
        blocks = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") != "image":
            title = (block.get("title") or "").strip()
            if title:
                return title
    text = (row.text or "").strip()
    if not text:
        return f"{row.channel_label} · #{row.message_id}"
    first = text.split("\n", 1)[0].strip()
    return first[:160] + ("…" if len(first) > 160 else "")


def _primary_link(row: NewsRow) -> str:
    try:
        blocks = json.loads(row.link_fetches or "[]")
    except json.JSONDecodeError:
        blocks = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "image":
            continue
        url = str(block.get("url") or "").strip()
        if url.startswith("http"):
            return url
    for m in _URL_RE.finditer(row.text or ""):
        url = m.group(0).rstrip(".,);]")
        path = urlparse(url).path.lower()
        if any(path.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".gif", ".webp")):
            continue
        return url
    return ""


def _simplify_telegram_text(text: str) -> str:
    return re.sub(
        r"\[\[Media\]\]\([^\s)]+\)",
        "[Photo — see below]",
        text or "",
        flags=re.IGNORECASE,
    )


def _build_detail_html(row: NewsRow) -> str:
    body = _simplify_telegram_text(row.text)
    parts: list[str] = []
    if row.is_favorite:
        parts.append(
            "<div style='background:#2a2418;padding:10px;border-radius:6px;margin-bottom:12px;"
            "border:1px solid #5a4a20'>"
            "<strong style='color:#f0c14b'>★ Favorite</strong>"
        )
        if (row.favorite_note or "").strip():
            parts.append(
                '<pre style="margin:8px 0 0;white-space:pre-wrap;font-family:Segoe UI,sans-serif;'
                'color:#e8eaed">'
                f"{_html_escape(row.favorite_note)}</pre>"
            )
        parts.append("</div>")
    parts.append(
        "<pre style='white-space:pre-wrap;font-family:Segoe UI,sans-serif;color:#e8eaed;"
        "margin:0'>"
        f"{_html_escape(body)}</pre>"
    )
    try:
        blocks: list = json.loads(row.link_fetches or "[]")
    except json.JSONDecodeError:
        blocks = []
    if not blocks:
        return "".join(parts)
    parts.append("<hr style='border-color:#2a2f3a'>")
    for block in blocks:
        if not isinstance(block, dict):
            continue
        btype = block.get("type") or "article"
        url = str(block.get("url") or "")

        if btype == "image":
            lp = str(block.get("local_path") or "").strip()
            err = (block.get("error") or "").strip()
            parts.append(
                "<div style='margin:12px 0;padding:8px;background:#1e222a;border-radius:6px'>"
            )
            if lp:
                abs_p = (config.ROOT / lp).resolve()
                if abs_p.is_file():
                    uri = abs_p.as_uri().replace("&", "&amp;")
                    parts.append(
                        f'<img src="{uri}" style="max-width:100%;height:auto;border-radius:6px" alt=""/>'
                    )
                else:
                    parts.append(
                        f'<p style="color:#e35d6a">Missing file: {_html_escape(lp)}</p>'
                    )
            elif err:
                parts.append(f'<p style="color:#e35d6a">{_html_escape(err)}</p>')
            if url:
                parts.append(
                    f'<div style="color:#6b7280;font-size:10px;word-break:break-all;margin-top:6px">'
                    f"{_html_escape(url)}</div>"
                )
            parts.append("</div>")
            continue

        title = (block.get("title") or "").strip()
        art_body = (block.get("text") or "").strip()
        err = (block.get("error") or "").strip()
        head = _html_escape(title) if title else _html_escape(url)
        parts.append(
            "<div style='margin:12px 0;padding:8px;background:#1e222a;border-radius:6px'>"
        )
        parts.append(f"<div style='font-weight:600;color:#fff'>{head}</div>")
        if url:
            parts.append(
                f"<div style='color:#8b95a8;font-size:11px;word-break:break-all'>"
                f"{_html_escape(url)}</div>"
            )
        if art_body:
            parts.append(
                "<pre style='white-space:pre-wrap;font-family:Segoe UI,sans-serif;"
                "margin:8px 0 0;color:#e8eaed'>"
                f"{_html_escape(art_body)}</pre>"
            )
        elif err:
            parts.append(
                f"<p style='color:#e35d6a;margin:8px 0 0'>{_html_escape(err)}</p>"
            )
        parts.append("</div>")
    return "".join(parts)


def _flatten_link_fetches_for_doc(link_fetches: str) -> str:
    try:
        blocks: list = json.loads(link_fetches or "[]")
    except json.JSONDecodeError:
        return ""
    out: list[str] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "article")
        if btype == "image":
            lp = str(block.get("local_path") or "").strip()
            if lp:
                out.append(f"[Image] local: {lp}")
            else:
                err = str(block.get("error") or "").strip()
                if err:
                    out.append(f"[Image] error: {err}")
            continue
        title = str(block.get("title") or "").strip()
        url = str(block.get("url") or "").strip()
        text = str(block.get("text") or "").strip()
        err = str(block.get("error") or "").strip()
        head = title or url
        if head:
            out.append(head)
        if text:
            out.append(text)
        elif err:
            out.append(f"error: {err}")
        out.append("-" * 32)
    return "\n".join(out).strip("-\n ")
