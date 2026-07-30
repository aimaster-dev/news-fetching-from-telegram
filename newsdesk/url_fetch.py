"""Extract readable text from URLs and/or download images to local disk."""

from __future__ import annotations

import asyncio
import html as html_module
import json
import re
from typing import Any

import httpx
import trafilatura
from urllib.parse import urlparse

from newsdesk import config
from newsdesk.media_local import download_image_sync, is_likely_image_url

_URL_RE = re.compile(r"https?://[^\s\]\)>\'\"]+", re.IGNORECASE)

_SKIP_NETLOCS = frozenset(
    {
        "t.me",
        "telegram.me",
        "telegram.dog",
    }
)


def extract_urls(text: str, *, max_urls: int | None = None) -> list[str]:
    limit = max_urls if max_urls is not None else config.MAX_URLS_SCAN_PER_MESSAGE
    seen: set[str] = set()
    out: list[str] = []
    for m in _URL_RE.finditer(text or ""):
        u = m.group(0).rstrip(".,;)")
        if u in seen:
            continue
        try:
            host = urlparse(u).netloc.lower()
            if host.startswith("www."):
                host = host[4:]
        except ValueError:
            continue
        if host in _SKIP_NETLOCS:
            continue
        seen.add(u)
        out.append(u)
        if len(out) >= limit:
            break
    return out


def _fetch_article_sync(url: str) -> dict[str, Any]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=config.HTTP_TIMEOUT_SEC,
            headers=headers,
        ) as client:
            enc = "utf-8"
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                enc = resp.encoding or "utf-8"
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_bytes():
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > config.HTTP_MAX_BYTES:
                        break
                    chunks.append(chunk)
            raw = b"".join(chunks)
            html = raw.decode(enc, errors="replace")
    except Exception as exc:  # noqa: BLE001
        return {
            "type": "article",
            "url": url,
            "error": str(exc)[:400],
            "text": "",
            "title": "",
        }

    try:
        text = trafilatura.extract(
            html,
            url=url,
            include_comments=False,
            include_tables=True,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "type": "article",
            "url": url,
            "error": f"extract: {exc}"[:400],
            "text": "",
            "title": "",
        }

    text = (text or "").strip()
    title = ""
    mt = re.search(r"<title[^>]*>([^<]{1,300})</title>", html, re.I | re.DOTALL)
    if mt:
        title = html_module.unescape(re.sub(r"\s+", " ", mt.group(1)).strip())

    if not text:
        return {
            "type": "article",
            "url": url,
            "error": "No article body extracted (page may be paywalled or non-HTML).",
            "text": "",
            "title": title,
        }

    cap = 120_000
    if len(text) > cap:
        text = text[:cap] + "…"
    return {"type": "article", "url": url, "error": "", "text": text, "title": title}


async def enrich_record_link_fetches(record: dict[str, Any]) -> None:
    """Mutate record: set link_fetches JSON (articles + image blocks with local_path)."""
    fetch_art = config.FETCH_LINK_CONTENT
    fetch_img = config.FETCH_MEDIA_IMAGES
    if not fetch_art and not fetch_img:
        record.setdefault("link_fetches", "[]")
        return

    urls = extract_urls(record.get("text") or "", max_urls=config.MAX_URLS_SCAN_PER_MESSAGE)
    if not urls:
        record["link_fetches"] = "[]"
        return

    ck = str(record["channel_key"])
    mid = int(record["message_id"])
    sem = asyncio.Semaphore(config.URL_FETCH_CONCURRENCY)

    planned: list[tuple[str, str, int | None]] = []
    img_slot = 0
    n_art = 0
    for u in urls:
        if is_likely_image_url(u) and fetch_img and img_slot < config.MAX_IMAGE_DOWNLOADS_PER_MESSAGE:
            planned.append(("image", u, img_slot))
            img_slot += 1
        elif not is_likely_image_url(u) and fetch_art and n_art < config.MAX_URLS_PER_MESSAGE:
            planned.append(("article", u, None))
            n_art += 1

    async def run_one(kind: str, u: str, slot: int | None) -> dict[str, Any]:
        async with sem:
            if kind == "image" and slot is not None:
                return await asyncio.to_thread(
                    download_image_sync, u, ck, mid, slot
                )
            return await asyncio.to_thread(_fetch_article_sync, u)

    parts = await asyncio.gather(
        *[run_one(k, u, s) for k, u, s in planned],
        return_exceptions=True,
    )
    out: list[dict[str, Any]] = []
    for p in parts:
        if isinstance(p, Exception):
            out.append({"type": "article", "url": "", "error": str(p)[:200], "text": ""})
        else:
            out.append(p)

    record["link_fetches"] = json.dumps(out, ensure_ascii=False)


async def enrich_records_link_fetches(records: list[dict[str, Any]]) -> None:
    if not records:
        return
    sem = asyncio.Semaphore(config.ENRICH_MESSAGE_CONCURRENCY)

    async def one(r: dict[str, Any]) -> None:
        async with sem:
            try:
                await enrich_record_link_fetches(r)
            except Exception:
                r.setdefault("link_fetches", "[]")

    await asyncio.gather(*[one(r) for r in records], return_exceptions=True)
