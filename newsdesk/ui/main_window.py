"""Main PyQt window: feed list, detail pane, seen/unseen, tray alerts."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

from PyQt6.QtCore import QDateTime, QSize, Qt, QThread, QTimer
from PyQt6.QtGui import QAction, QCloseEvent, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QFileDialog,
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
    QTextBrowser,
    QToolBar,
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
from newsdesk.ui.channels_dialog import ChannelsDialog
from newsdesk.ui.settings_dialog import SettingsDialog


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("News desk")
        self.setMinimumSize(QSize(960, 640))
        self.resize(1100, 720)

        self._conn = sqlite3.connect(str(config.DB_PATH), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        init_schema(self._conn)
        dbmod.bootstrap_channels_and_poll_state(self._conn)

        self._filter_mode = NewsFilter.ALL
        self._rows_by_item: dict[int, NewsRow] = {}

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        toolbar = QToolBar()
        toolbar.setMovable(False)
        self._status_lbl = QLabel("Starting…")
        toolbar.addWidget(self._status_lbl)
        imported = self._maybe_migrate_jsonl()
        if imported:
            self._status_lbl.setText(f"Imported {imported} messages from JSONL")
        toolbar.addSeparator()

        self._filter_combo = QComboBox()
        self._filter_combo.addItem("All messages", NewsFilter.ALL)
        self._filter_combo.addItem("Unseen only", NewsFilter.UNSEEN)
        self._filter_combo.addItem("Seen only", NewsFilter.SEEN)
        self._filter_combo.addItem("Favorites only", NewsFilter.FAVORITES)
        self._filter_combo.currentIndexChanged.connect(self._on_filter_changed)
        toolbar.addWidget(QLabel("Show:"))
        toolbar.addWidget(self._filter_combo)
        toolbar.addSeparator()

        self._date_filter_enabled = QCheckBox("Date filter")
        self._date_filter_enabled.toggled.connect(self._on_date_filter_toggled)
        toolbar.addWidget(self._date_filter_enabled)

        self._from_dt = QDateTimeEdit()
        self._from_dt.setCalendarPopup(True)
        self._from_dt.setDisplayFormat("yyyy-MM-dd HH:mm")
        self._from_dt.setDateTime(QDateTime.currentDateTimeUtc().addDays(-1))
        self._from_dt.setEnabled(False)
        self._from_dt.dateTimeChanged.connect(self._on_date_filter_changed)
        toolbar.addWidget(QLabel("From:"))
        toolbar.addWidget(self._from_dt)

        self._to_dt = QDateTimeEdit()
        self._to_dt.setCalendarPopup(True)
        self._to_dt.setDisplayFormat("yyyy-MM-dd HH:mm")
        self._to_dt.setDateTime(QDateTime.currentDateTimeUtc())
        self._to_dt.setEnabled(False)
        self._to_dt.dateTimeChanged.connect(self._on_date_filter_changed)
        toolbar.addWidget(QLabel("To:"))
        toolbar.addWidget(self._to_dt)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Search articles…")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._on_search_changed)
        self._search.returnPressed.connect(self._reload_list)
        toolbar.addSeparator()
        toolbar.addWidget(QLabel("Search:"))
        toolbar.addWidget(self._search)

        btn_read = QPushButton("Mark selected read")
        btn_read.clicked.connect(self._mark_selected_read)
        toolbar.addWidget(btn_read)

        btn_unread = QPushButton("Mark selected unread")
        btn_unread.clicked.connect(self._mark_selected_unread)
        toolbar.addWidget(btn_unread)

        btn_all = QPushButton("Mark all unseen read")
        btn_all.clicked.connect(self._mark_all_read)
        toolbar.addWidget(btn_all)

        btn_refresh = QPushButton("Refresh list")
        btn_refresh.clicked.connect(self._reload_list)
        toolbar.addWidget(btn_refresh)

        btn_fav_add = QPushButton("Add to favorites")
        btn_fav_add.clicked.connect(self._add_selected_favorites)
        toolbar.addWidget(btn_fav_add)

        btn_fav_rm = QPushButton("Remove favorites")
        btn_fav_rm.clicked.connect(self._remove_selected_favorites)
        toolbar.addWidget(btn_fav_rm)

        btn_del = QPushButton("Delete selected news")
        btn_del.clicked.connect(self._delete_selected_news)
        toolbar.addWidget(btn_del)

        layout.addWidget(toolbar)

        self._build_menu_bar()

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._list = QListWidget()
        self._list.setFont(QFont("Segoe UI", 10))
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._list.currentItemChanged.connect(self._on_row_selected)
        self._detail = QTextBrowser()
        self._detail.setFont(QFont("Segoe UI", 11))
        self._detail.setOpenExternalLinks(True)
        splitter.addWidget(self._list)
        splitter.addWidget(self._detail)
        splitter.setSizes([420, 680])
        layout.addWidget(splitter)

        self._setup_tray()
        self._worker_stopped = False

        self._thread = QThread(self)
        self._worker = FetchWorker()
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.new_batch.connect(self._on_new_batch)
        self._worker.enrichment_done.connect(self._schedule_reload)
        self._worker.status.connect(self._status_lbl.setText)
        self._worker.fatal_error.connect(self._on_fatal_error)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(config.UI_REFRESH_MS)
        self._debounce.timeout.connect(self._reload_list)

        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(250)
        self._search_debounce.timeout.connect(self._reload_list)

        self._reload_list()
        self._update_window_title()
        self._thread.start()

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
        self._tray.setToolTip("News desk")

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

    def _on_filter_changed(self, _index: int) -> None:
        data = self._filter_combo.currentData()
        if data is not None:
            self._filter_mode = data
        self._reload_list()

    def _on_date_filter_toggled(self, enabled: bool) -> None:
        self._from_dt.setEnabled(enabled)
        self._to_dt.setEnabled(enabled)
        self._reload_list()

    def _on_date_filter_changed(self, _dt: QDateTime) -> None:
        if self._date_filter_enabled.isChecked():
            self._reload_list()

    def _date_filter_bounds_utc(self) -> tuple[str | None, str | None]:
        if not self._date_filter_enabled.isChecked():
            return None, None
        start = self._from_dt.dateTime().toUTC().toPyDateTime().replace(tzinfo=timezone.utc)
        end = self._to_dt.dateTime().toUTC().toPyDateTime().replace(tzinfo=timezone.utc)
        if end < start:
            start, end = end, start
        return start.isoformat(), end.isoformat()

    def _on_search_changed(self, _text: str) -> None:
        self._search_debounce.start()

    def _reload_list(self) -> None:
        self._list.blockSignals(True)
        self._list.clear()
        self._rows_by_item.clear()
        start_utc, end_utc = self._date_filter_bounds_utc()
        query = self._search.text().strip() if hasattr(self, "_search") else ""
        rows = list_messages(
            self._conn,
            self._filter_mode,
            limit=config.LIST_PAGE_SIZE,
            start_utc=start_utc,
            end_utc=end_utc,
            query=query,
        )
        for row in rows:
            title = row.channel_label
            preview = (row.text or "").replace("\n", " ").strip()
            if len(preview) > 120:
                preview = preview[:120] + "…"
            fav = "★ " if row.is_favorite else ""
            seen = "✓ " if row.is_seen else "● "
            item_text = f"{fav}{seen}{title}\n{row.date_utc}\n{preview}"
            item = QListWidgetItem(item_text)
            item.setData(Qt.ItemDataRole.UserRole, (row.channel_key, row.message_id))
            if not row.is_seen:
                f = item.font()
                f.setBold(True)
                item.setFont(f)
            self._list.addItem(item)
            self._rows_by_item[id(item)] = row
        self._list.blockSignals(False)
        self._update_window_title()

    def _schedule_reload(self) -> None:
        self._debounce.start()

    def _on_row_selected(self, current: QListWidgetItem | None, _prev: Any) -> None:
        if not current:
            self._detail.clear()
            return
        row = self._rows_by_item.get(id(current))
        if not row:
            return
        self._detail.setHtml(_build_detail_html(row))

    def _selected_pairs(self) -> list[tuple[str, int]]:
        pairs: list[tuple[str, int]] = []
        for item in self._list.selectedItems():
            data = item.data(Qt.ItemDataRole.UserRole)
            if data:
                ck, mid = data
                pairs.append((str(ck), int(mid)))
        return pairs

    def _selected_rows(self) -> list[NewsRow]:
        rows: list[NewsRow] = []
        for item in self._list.selectedItems():
            row = self._rows_by_item.get(id(item))
            if row:
                rows.append(row)
        return rows

    def _export_selected_to_docx(self) -> None:
        rows = self._selected_rows()
        if not rows:
            QMessageBox.information(self, "News desk", "Select one or more messages to export.")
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
        QMessageBox.information(self, "News desk", f"Exported {len(rows)} item(s) to:\n{path}")

    def _mark_selected_read(self) -> None:
        pairs = self._selected_pairs()
        if not pairs:
            QMessageBox.information(self, "News desk", "Select one or more messages (Ctrl/Shift+click).")
            return
        mark_seen_many(self._conn, pairs)
        self._reload_list()

    def _mark_selected_unread(self) -> None:
        pairs = self._selected_pairs()
        if not pairs:
            QMessageBox.information(self, "News desk", "Select one or more messages (Ctrl/Shift+click).")
            return
        mark_unseen_many(self._conn, pairs)
        self._reload_list()

    def _add_selected_favorites(self) -> None:
        pairs = self._selected_pairs()
        if not pairs:
            QMessageBox.information(self, "News desk", "Select one or more messages.")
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
        cur = self._list.currentItem()
        if cur:
            self._on_row_selected(cur, None)

    def _remove_selected_favorites(self) -> None:
        pairs = self._selected_pairs()
        if not pairs:
            QMessageBox.information(self, "News desk", "Select one or more messages.")
            return
        dbmod.remove_favorites_many(self._conn, pairs)
        self._reload_list()

    def _edit_favorite_note(self) -> None:
        pairs = self._selected_pairs()
        if len(pairs) != 1:
            QMessageBox.information(
                self,
                "News desk",
                "Select exactly one message to edit its favorite note.",
            )
            return
        item = self._list.currentItem()
        row = self._rows_by_item.get(id(item)) if item else None
        if not row or not row.is_favorite:
            QMessageBox.information(self, "News desk", "That message is not in favorites.")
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
        if item:
            self._on_row_selected(item, None)

    def _mark_all_read(self) -> None:
        mark_all_seen(self._conn)
        self._reload_list()

    def _on_new_batch(self, records: list) -> None:
        inserted = insert_messages(self._conn, records)
        self._schedule_reload()
        self._update_window_title()
        if not inserted:
            return
        app = QApplication.instance()
        if app is None:
            return
        if not self.isActiveWindow() or not self.isVisible():
            n = len(inserted)
            self._tray.showMessage(
                "News desk",
                f"{n} new post{'s' if n != 1 else ''}",
                QSystemTrayIcon.MessageIcon.Information,
                8000,
            )
            QApplication.beep()

    def _build_menu_bar(self) -> None:
        bar = QMenuBar(self)
        self.setMenuBar(bar)

        m_ch = bar.addMenu("&Channels")
        act_sub = QAction("Manage &subscriptions…", self)
        act_sub.triggered.connect(self._open_channels_dialog)
        m_ch.addAction(act_sub)

        m_tools = bar.addMenu("&Tools")
        act_pref = QAction("&Preferences…", self)
        act_pref.triggered.connect(self._open_settings_dialog)
        m_tools.addAction(act_pref)

        m_news = bar.addMenu("&News")
        act_note = QAction("Edit &favorite note…", self)
        act_note.triggered.connect(self._edit_favorite_note)
        m_news.addAction(act_note)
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

    def _open_channels_dialog(self) -> None:
        dlg = ChannelsDialog(self._conn, self)
        dlg.exec()

    def _open_settings_dialog(self) -> None:
        dlg = SettingsDialog(self._conn, self)
        dlg.exec()

    def _delete_selected_news(self) -> None:
        pairs = self._selected_pairs()
        if not pairs:
            QMessageBox.information(self, "News desk", "Select one or more messages.")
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
        self._detail.clear()
        self._reload_list()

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
        self._detail.clear()
        self._reload_list()
        self._update_window_title()

    def _on_fatal_error(self, message: str) -> None:
        QMessageBox.critical(self, "News desk", message)
        self._status_lbl.setText("Stopped — error")

    def _update_window_title(self) -> None:
        u = unseen_count(self._conn)
        self.setWindowTitle(f"News desk — {u} unseen")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._tray.isVisible():
            hide = QMessageBox.question(
                self,
                "News desk",
                "Minimize to system tray instead of quitting?",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No
                | QMessageBox.StandardButton.Cancel,
            )
            if hide == QMessageBox.StandardButton.Yes:
                event.ignore()
                self.hide()
                self._tray.showMessage(
                    "News desk",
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


def _simplify_telegram_text(text: str) -> str:
    """Replace [[Media]](url) markers with a short label (images shown below)."""
    return re.sub(
        r"\[\[Media\]\]\([^\s)]+\)",
        "[Photo — see below]",
        text or "",
        flags=re.IGNORECASE,
    )


def _build_detail_html(row: NewsRow) -> str:
    body = _simplify_telegram_text(row.text)
    parts: list[str] = [
        f"<h3 style='margin:0'>{_html_escape(row.channel_label)}</h3>",
        f"<p style='color:#666;font-size:12px'>{_html_escape(row.date_utc)} · id {row.message_id}</p>",
    ]
    if row.is_favorite:
        parts.append(
            "<div style='background:#fff8e1;padding:10px;border-radius:6px;margin-bottom:12px;"
            "border:1px solid #f0e0b0'>"
            "<strong>★ Favorite</strong>"
        )
        if (row.favorite_note or "").strip():
            parts.append(
                '<pre style="margin:8px 0 0;white-space:pre-wrap;font-family:Segoe UI,sans-serif">'
                f"{_html_escape(row.favorite_note)}</pre>"
            )
        parts.append("</div>")
    parts.extend(
        [
            "<h4 style='margin:16px 0 6px'>Telegram text</h4>",
            "<pre style='white-space:pre-wrap;font-family:Segoe UI,sans-serif'>"
            f"{_html_escape(body)}</pre>",
        ]
    )
    try:
        blocks: list = json.loads(row.link_fetches or "[]")
    except json.JSONDecodeError:
        blocks = []
    if not blocks:
        return "".join(parts)
    parts.append("<hr><h4 style='margin:16px 0 6px'>Media &amp; fetched links</h4>")
    for block in blocks:
        if not isinstance(block, dict):
            continue
        btype = block.get("type") or "article"
        url = str(block.get("url") or "")

        if btype == "image":
            lp = str(block.get("local_path") or "").strip()
            err = (block.get("error") or "").strip()
            parts.append("<div style='margin:12px 0;padding:8px;background:#f5f5f5;border-radius:6px'>")
            if lp:
                abs_p = (config.ROOT / lp).resolve()
                if abs_p.is_file():
                    uri = abs_p.as_uri().replace("&", "&amp;")
                    parts.append(
                        f'<p style="margin:0 0 6px;color:#666;font-size:12px">Saved locally</p>'
                        f'<img src="{uri}" style="max-width:100%;height:auto;border-radius:4px" alt=""/>'
                    )
                else:
                    parts.append(
                        f'<p style="color:#a32020">Missing file: {_html_escape(lp)}</p>'
                    )
            elif err:
                parts.append(f'<p style="color:#a32020">{_html_escape(err)}</p>')
            if url:
                parts.append(
                    f'<div style="color:#999;font-size:10px;word-break:break-all;margin-top:6px">'
                    f"{_html_escape(url)}</div>"
                )
            parts.append("</div>")
            continue

        title = (block.get("title") or "").strip()
        body = (block.get("text") or "").strip()
        err = (block.get("error") or "").strip()
        head = _html_escape(title) if title else _html_escape(url)
        parts.append(f"<div style='margin:12px 0;padding:8px;background:#f5f5f5;border-radius:6px'>")
        parts.append(f"<div style='font-weight:600'>{head}</div>")
        if url:
            parts.append(
                f"<div style='color:#666;font-size:11px;word-break:break-all'>{_html_escape(url)}</div>"
            )
        if body:
            parts.append(
                "<pre style='white-space:pre-wrap;font-family:Segoe UI,sans-serif;margin:8px 0 0'>"
                f"{_html_escape(body)}</pre>"
            )
        elif err:
            parts.append(
                f"<p style='color:#a32020;margin:8px 0 0'>{_html_escape(err)}</p>"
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
