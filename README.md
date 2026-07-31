# News Desk

Desktop news reader that polls Telegram channels in the background, stores posts in SQLite, and presents them in a PyQt6 UI with search, filters, favorites, link enrichment, and Word export.

## Purpose

Telegram channels are a fast news source, but reading many of them in the Telegram app is noisy and hard to archive. **News Desk** turns subscribed public channels into a local news desk:

- Continuously polls enabled channels for new posts
- On first subscribe, backfills **all available text history** from that channel
- Stores messages locally (SQLite) so you can search, filter, favorite, and export offline
- Optionally fetches linked article text and downloads media images in the background
- Alerts via system tray when new posts arrive while the window is in the background

## Features

- Multi-channel subscription management (add / remove / enable / disable)
- Unseen / seen / favorites filters
- Date-range filter and full-text search (message text, channel label, enriched link content)
- Multi-select actions: mark read/unread, favorites, delete, export selected items to `.docx`
- Background Telethon polling with per-channel error isolation (one bad channel does not stop the rest)
- Optional HTTP enrichment for URLs and images found in posts

## Architecture

```text
┌─────────────────────────────────────────────────────────────────┐
│                         PyQt6 UI (main thread)                  │
│  MainWindow · ChannelsDialog · SettingsDialog · System tray     │
│  list / detail / search / filters / export                      │
└───────────────────────────────┬─────────────────────────────────┘
                                │ signals / DB reads
                                ▼
┌─────────────────────────────────────────────────────────────────┐
│                    FetchWorker (QThread)                        │
│  asyncio event loop · Telethon client · poll loop               │
│  emits: new_batch, enrichment_done, status, fatal_error         │
└───────────────┬─────────────────────────────┬───────────────────┘
                │                             │
                ▼                             ▼
┌───────────────────────────┐   ┌─────────────────────────────────┐
│     telegram_poll.py      │   │  url_fetch.py + media_local.py  │
│  seed / poll channels     │   │  HTML article extract + images  │
│  update poll cursors      │   │  runs after insert (async)      │
└───────────────┬───────────┘   └────────────────┬────────────────┘
                │                                │
                ▼                                ▼
┌─────────────────────────────────────────────────────────────────┐
│                         SQLite (data/newsdesk.db)               │
│  channels · channel_poll_state · messages · seen · favorites    │
│  settings                                                       │
└─────────────────────────────────────────────────────────────────┘
                │
                ▼
┌─────────────────────────────────────────────────────────────────┐
│  Optional files: channel_messages.jsonl · data/message_media/   │
└─────────────────────────────────────────────────────────────────┘
```

### Runtime data flow

```mermaid
flowchart LR
  TG[Telegram channels] -->|Telethon MTProto| POLL[telegram_poll]
  POLL -->|new records| FW[FetchWorker]
  FW -->|new_batch signal| UI[MainWindow]
  UI -->|insert_messages| DB[(SQLite)]
  FW -->|enrich queue| ENR[url_fetch / media_local]
  ENR -->|update link_fetches| DB
  UI -->|list_messages / search / filters| DB
```

### Package layout

```text
newsdesk/
  __main__.py          # App entry: python -m newsdesk
  config.py            # Paths, poll/backfill settings, enrichment knobs
  db.py                # SQLite schema + CRUD (channels, messages, seen, favorites)
  telegram_poll.py     # Telethon seed + incremental poll
  fetch_worker.py      # QThread worker wrapping the async poll loop
  url_fetch.py         # Extract URLs, fetch HTML article bodies
  media_local.py       # Download image URLs to local cache
  ui/
    main_window.py     # Feed list, detail pane, toolbar, tray
    channels_dialog.py # Manage subscriptions
    settings_dialog.py # Poll interval preference
data/
  newsdesk.db          # Created at runtime
  news_fetch_session*  # Telethon session files
  message_media/       # Downloaded images
```

## How fetching works

1. **Subscribe** a channel → poll cursor starts at `0`.
2. **Seed (first poll)** → walks channel history with Telethon `iter_messages` and stores every text post (`INITIAL_BACKFILL_LIMIT = None` means no cap).
3. **Cursor** → `channel_poll_state.last_message_id` becomes the highest seen message id.
4. **Incremental poll** → only messages with `id > last_message_id` are fetched on later cycles.
5. **Enrichment** (optional) → after insert, background HTTP work fills `messages.link_fetches` and may save images under `data/message_media/`.

> **Note:** Channels already seeded keep their existing cursor. Full history backfill applies when a channel is first added (cursor `0`). Removing and re-adding a channel will seed again from scratch.

## Requirements

- Python 3.10+
- Telegram API credentials from [my.telegram.org/apps](https://my.telegram.org/apps)
- A Telegram account that can access the channels you subscribe to (public channels, or private ones your account can join)

## Setup

### 1. Clone and create a virtualenv

```bash
cd news_fetching_from_telegram
python -m venv telenv

# Windows
telenv\Scripts\activate

# macOS / Linux
source telenv/bin/activate
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure `.env`

Create a `.env` file in the project root:

```env
TELEGRAM_API_ID=12345678
TELEGRAM_API_HASH=your_api_hash_here
```

### 4. First login (Telethon session)

On first run, Telethon will ask for your phone number and login code in the terminal (and 2FA password if enabled). The session is saved under `data/news_fetch_session*`.

## How to run

```bash
# Activate venv first, then:
python -m newsdesk
```

The desktop window opens and the background worker starts polling immediately.

### Useful UI actions

The main window is a three-pane dark desk: **Channels** (left), **message table + filters** (center), **detail preview** (right).

| Action | Where |
|--------|--------|
| Add channel | Blue **+** in the Channels sidebar (or **Channels → Add channel…**) |
| Enable / disable polling | Checkbox next to a channel |
| Remove channel | Right-click channel → Remove |
| Filter by channel | Click a channel, or use **All Channels** combo |
| Search / status / date range | Top filter bar → **Search** (use **Clear dates** to ignore the range) |
| Mark read / favorite / delete / export | Bottom action bar |
| Open or copy article link | Detail pane buttons |
| Change poll interval | **Tools → Preferences…** |
| Keep running in tray | Close window → choose minimize to tray |

## Configuration knobs

Defined in `newsdesk/config.py`:

| Setting | Default | Meaning |
|---------|---------|---------|
| `INITIAL_BACKFILL_LIMIT` | `None` | `None` = fetch full text history on first seed; `0` = cursor only; `N` = last N posts |
| `LIST_PAGE_SIZE` | `None` | `None` = show all matching rows in the list; set an int to cap UI rows |
| `POLL_INTERVAL_SEC` | `30` | Default poll interval (overridable in Preferences) |
| `FETCH_LINK_CONTENT` | `True` | Fetch and extract linked article text |
| `FETCH_MEDIA_IMAGES` | `True` | Download image URLs locally |
| `MAX_URLS_PER_MESSAGE` | `4` | Cap on article URLs enriched per message |
| `MAX_IMAGE_DOWNLOADS_PER_MESSAGE` | `15` | Cap on images downloaded per message |

## Data storage

| Path | Purpose |
|------|---------|
| `data/newsdesk.db` | Primary database |
| `data/news_fetch_session*` | Telethon login session |
| `data/message_media/` | Cached images |
| `channel_messages.jsonl` | Optional JSONL append log of polled records |
| `channel_poll_state.json` | Legacy poll file (imported once if DB is empty) |

## Practical limits (Telegram / network)

Removing the app’s backfill and list caps does **not** remove Telegram’s own constraints:

- **FloodWait / rate limits** — heavy history pulls on many busy channels may be throttled
- **Private / invalid channels** — skipped without stopping other channels
- **Network / HTTP timeouts** — link and image enrichment can fail per URL; the post itself is still saved
- **Very large histories** — full backfill can take a long time and grow the SQLite file; that is expected when `INITIAL_BACKFILL_LIMIT` is `None`

## Troubleshooting

| Symptom | What to check |
|---------|----------------|
| App won’t start / `No module named 'PyQt6'` | Activate the venv and run `pip install -r requirements.txt` |
| “Set TELEGRAM_API_ID…” | Create `.env` with valid API id/hash |
| Login prompt every time | Session files missing/corrupt under `data/` |
| Feed stuck on old dates | Confirm status bar shows “Connected — polling…”, channels are enabled, Date filter is off |
| Missing older history on an old channel | Cursor already advanced; remove & re-add the channel to reseed, or set cursor to `0` in DB |

## License / notes

Personal / research tooling around the Telegram Client API. Respect channel terms and Telegram’s ToS; do not use for spam or unauthorized access to private content.
