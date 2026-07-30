"""Background Telethon polling on a QThread (reads channels & interval from SQLite)."""

from __future__ import annotations

import asyncio
import sqlite3
import threading

from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot

from newsdesk import config
from newsdesk import db as dbmod
from newsdesk.telegram_poll import (
    append_jsonl_records,
    create_client,
    poll_all_channels,
)


class FetchWorker(QObject):
    """Runs asyncio Telethon loop; emits new posts immediately, enriches links/media in parallel."""

    new_batch = pyqtSignal(list)
    enrichment_done = pyqtSignal()
    status = pyqtSignal(str)
    fatal_error = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self._stop = threading.Event()

    @pyqtSlot()
    def run(self) -> None:
        self._stop.clear()
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._async_main())
        except Exception as exc:  # noqa: BLE001 — surface to UI
            self.fatal_error.emit(str(exc))
        finally:
            loop.close()

    async def _async_main(self) -> None:
        conn = sqlite3.connect(str(config.DB_PATH), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            dbmod.init_schema(conn)
            dbmod.bootstrap_channels_and_poll_state(conn)
            client = create_client()
            await client.start()
        except Exception as exc:  # noqa: BLE001
            self.fatal_error.emit(str(exc))
            conn.close()
            return

        enrich_queue: asyncio.Queue = asyncio.Queue()

        async def enrich_consumer() -> None:
            while True:
                batch = await enrich_queue.get()
                if batch is None:
                    break
                try:
                    self.status.emit("Fetching links & media (background)…")
                    from newsdesk.url_fetch import enrich_records_link_fetches

                    await enrich_records_link_fetches(batch)
                    c2 = sqlite3.connect(str(config.DB_PATH), check_same_thread=False)
                    c2.row_factory = sqlite3.Row
                    try:
                        dbmod.init_schema(c2)
                        dbmod.update_messages_link_fetches_batch(c2, batch)
                    finally:
                        c2.close()
                except Exception as exc:  # noqa: BLE001
                    self.status.emit(f"Enrich error: {exc}")
                finally:
                    self.enrichment_done.emit()

        consumer_task = asyncio.create_task(enrich_consumer())
        self.status.emit("Connected — polling…")
        try:
            while not self._stop.is_set():
                try:
                    usernames = dbmod.list_enabled_channel_usernames(conn)
                    state = dbmod.load_poll_state_for_subscriptions(conn)
                    # Fast path: Telethon only — do not block next poll on HTTP enrichment.
                    records = await poll_all_channels(
                        client, state, usernames, enrich=False
                    )
                    if records:
                        append_jsonl_records(records)
                        dbmod.save_poll_state(conn, state)
                        self.new_batch.emit(records)
                        if config.FETCH_LINK_CONTENT or config.FETCH_MEDIA_IMAGES:
                            await enrich_queue.put([dict(r) for r in records])
                    else:
                        dbmod.save_poll_state(conn, state)
                    self.status.emit("Connected — polling…")
                except Exception as exc:  # noqa: BLE001
                    self.status.emit(f"Poll error: {exc}")

                interval = dbmod.get_poll_interval_sec(conn)
                for _ in range(interval):
                    if self._stop.is_set():
                        break
                    await asyncio.sleep(1)
        finally:
            await enrich_queue.put(None)
            await consumer_task
            await client.disconnect()
            conn.close()
            self.status.emit("Disconnected")

    @pyqtSlot()
    def stop(self) -> None:
        self._stop.set()
