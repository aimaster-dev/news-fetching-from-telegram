"""
CLI MVP: poll channels and append to channel_messages.jsonl (same logic as the GUI).

For the full app with seen/unseen and tray alerts:  python -m newsdesk
"""

from __future__ import annotations

import asyncio

from newsdesk.telegram_poll import run_poll_loop


def main() -> None:
    asyncio.run(run_poll_loop())


if __name__ == "__main__":
    main()
