"""Paths and runtime configuration."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

load_dotenv(ROOT / ".env")

API_ID = os.getenv("TELEGRAM_API_ID")
API_HASH = os.getenv("TELEGRAM_API_HASH")

# Used only when the database has no channels yet and no legacy poll JSON exists.
DEFAULT_CHANNEL_USERNAMES: tuple[str, ...] = (
    "@ForexNewsNavigator_Official",
    "@helloartificialintelligence",
    "@real_DonaldJTrump",
    "@Ateobreaking",
    "@xinhua_news_agency_en",
    "@LebUpdate",
)

POLL_STATE_PATH = ROOT / "channel_poll_state.json"
RECORDS_JSONL_PATH = ROOT / "channel_messages.jsonl"
DB_PATH = DATA_DIR / "newsdesk.db"
SESSION_PATH = str(DATA_DIR / "news_fetch_session")

POLL_INTERVAL_SEC = 30
# First poll for a new channel: how many recent text posts to store once (newest first).
# None = fetch all available history. 0 = only remember latest id (no backlog).
# Positive int = that many most-recent text posts.
INITIAL_BACKFILL_LIMIT: int | None = None

UI_REFRESH_MS = 400
# Max rows shown in the feed list. None = no LIMIT (show all matching rows).
LIST_PAGE_SIZE: int | None = None

# Fetch HTML from URLs in message text and store extracted article body (not raw links only).
FETCH_LINK_CONTENT = True
# Download image URLs (e.g. .jpg in [[Media]](url)) to local files — not stored in SQLite.
FETCH_MEDIA_IMAGES = True
MAX_URLS_PER_MESSAGE = 4
MAX_IMAGE_DOWNLOADS_PER_MESSAGE = 15
MAX_URLS_SCAN_PER_MESSAGE = 40
URL_FETCH_CONCURRENCY = 3
# How many messages to enrich (HTTP) at once — higher = faster backlog drain, more load.
ENRICH_MESSAGE_CONCURRENCY = 4
HTTP_MAX_BYTES = 2_000_000
HTTP_MAX_IMAGE_BYTES = 25_000_000
HTTP_TIMEOUT_SEC = 20.0

MEDIA_CACHE_DIR = DATA_DIR / "message_media"
MEDIA_CACHE_DIR.mkdir(parents=True, exist_ok=True)
