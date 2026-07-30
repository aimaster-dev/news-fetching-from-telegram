"""Async Telethon polling — uses SQLite for channel list and poll cursors."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Callable
from datetime import timezone

from telethon import TelegramClient
from telethon.errors import (
    ChannelInvalidError,
    ChannelPrivateError,
    FloodWaitError,
    RPCError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)
from telethon.tl.custom import Message

from newsdesk import config
from newsdesk import db as dbmod


def append_jsonl_records(records: list[dict]) -> None:
    if not records:
        return
    path = config.RECORDS_JSONL_PATH
    with path.open("a", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _message_dt_utc(msg: Message) -> str:
    if msg.date is None:
        return ""
    dt = msg.date
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat()


def _record(channel_key: str, username_label: str, msg: Message) -> dict:
    return {
        "channel": username_label,
        "channel_key": channel_key,
        "message_id": msg.id,
        "date_utc": _message_dt_utc(msg),
        "text": msg.text or "",
        "link_fetches": "[]",
    }


def create_client() -> TelegramClient:
    if not config.API_ID or not config.API_HASH:
        raise RuntimeError(
            "Set TELEGRAM_API_ID and TELEGRAM_API_HASH in .env (my.telegram.org/apps)."
        )
    return TelegramClient(config.SESSION_PATH, int(config.API_ID), config.API_HASH)


async def seed_channel_if_needed(
    client: TelegramClient, username: str, state: dict[str, int]
) -> list[dict]:
    key = username.lstrip("@")
    if state.get(key, 0) != 0:
        return []

    entity = await client.get_entity(username)
    records: list[dict] = []

    backfill = config.INITIAL_BACKFILL_LIMIT
    if backfill is not None and backfill <= 0:
        msgs = await client.get_messages(entity, limit=1)
        state[key] = msgs[0].id if msgs else 0
        return records

    # None => Telethon fetches the full channel history (no hard cap).
    collected: list[Message] = []
    async for msg in client.iter_messages(entity, limit=backfill):
        if msg.text:
            collected.append(msg)

    collected.sort(key=lambda m: m.id)
    for msg in collected:
        records.append(_record(key, username, msg))

    if collected:
        state[key] = max(m.id for m in collected)
    else:
        top = await client.get_messages(entity, limit=1)
        state[key] = top[0].id if top else 0
    return records


async def poll_channel(
    client: TelegramClient, username: str, state: dict[str, int]
) -> list[dict]:
    key = username.lstrip("@")
    out: list[dict] = []
    seed = await seed_channel_if_needed(client, username, state)
    out.extend(seed)

    last_id = state.get(key, 0)
    if last_id == 0:
        return out

    entity = await client.get_entity(username)
    new_messages: list[Message] = []
    async for msg in client.iter_messages(entity, min_id=last_id):
        if msg.text:
            new_messages.append(msg)

    if not new_messages:
        return out

    for msg in sorted(new_messages, key=lambda m: m.id):
        out.append(_record(key, username, msg))

    state[key] = max(m.id for m in new_messages)
    return out


async def poll_all_channels(
    client: TelegramClient,
    state: dict[str, int],
    usernames: list[str],
    *,
    enrich: bool = True,
) -> list[dict]:
    all_records: list[dict] = []
    for username in usernames:
        try:
            batch = await poll_channel(client, username, state)
            all_records.extend(batch)
        except FloodWaitError as e:
            # Avoid stalling the whole app on one channel throttling.
            wait_for = max(1, min(int(getattr(e, "seconds", 1)), 60))
            await asyncio.sleep(wait_for)
            continue
        except RPCError:
            # Any Telegram RPC failure on one channel should not block others.
            continue
        except (
            ChannelPrivateError,
            ChannelInvalidError,
            UsernameInvalidError,
            UsernameNotOccupiedError,
        ):
            continue
        except Exception:
            # Last-resort guard: keep polling other channels.
            continue
    if enrich and (config.FETCH_LINK_CONTENT or config.FETCH_MEDIA_IMAGES) and all_records:
        from newsdesk.url_fetch import enrich_records_link_fetches

        await enrich_records_link_fetches(all_records)
    else:
        for r in all_records:
            r.setdefault("link_fetches", "[]")
    return all_records


async def run_poll_loop(
    *,
    on_batch: Callable[[list[dict]], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    """CLI: poll using SQLite channels and cursors."""
    conn = sqlite3.connect(str(config.DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    dbmod.init_schema(conn)
    dbmod.bootstrap_channels_and_poll_state(conn)

    client = create_client()
    await client.start()
    try:
        while True:
            if should_stop and should_stop():
                break
            usernames = dbmod.list_enabled_channel_usernames(conn)
            state = dbmod.load_poll_state_for_subscriptions(conn)
            records = await poll_all_channels(client, state, usernames)
            if records:
                append_jsonl_records(records)
                if on_batch:
                    on_batch(records)
            dbmod.save_poll_state(conn, state)
            interval = dbmod.get_poll_interval_sec(conn)
            for _ in range(interval):
                if should_stop and should_stop():
                    break
                await asyncio.sleep(1)
    finally:
        await client.disconnect()
        conn.close()
