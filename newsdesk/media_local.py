"""Download image URLs from message text to local disk (paths referenced from link_fetches JSON)."""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from newsdesk import config

_IMAGE_EXT = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"})


def is_likely_image_url(url: str) -> bool:
    try:
        path = urlparse(url).path.lower()
    except ValueError:
        return False
    if any(path.endswith(e) for e in _IMAGE_EXT):
        return True
    return "/image" in path or path.endswith("/photo")


def _suffix_for_content_type(ct: str | None) -> str:
    if not ct:
        return ".bin"
    ct = ct.split(";")[0].strip().lower()
    if ct == "image/jpeg":
        return ".jpg"
    if ct == "image/png":
        return ".png"
    if ct == "image/gif":
        return ".gif"
    if ct == "image/webp":
        return ".webp"
    if ct == "image/bmp":
        return ".bmp"
    ext = mimetypes.guess_extension(ct, strict=False)
    return ext if ext else ".bin"


def download_image_sync(
    url: str,
    channel_key: str,
    message_id: int,
    slot: int,
) -> dict[str, Any]:
    """Save under data/message_media/{channel_key}/{message_id}_{slot}.ext; return link_fetches block."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        ),
        "Accept": "image/*,*/*;q=0.8",
    }
    base = config.MEDIA_CACHE_DIR / channel_key.replace("/", "_")
    base.mkdir(parents=True, exist_ok=True)

    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=config.HTTP_TIMEOUT_SEC,
            headers=headers,
        ) as client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                ct = resp.headers.get("content-type")
                total = 0
                chunks: list[bytes] = []
                for chunk in resp.iter_bytes():
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > config.HTTP_MAX_IMAGE_BYTES:
                        return {
                            "type": "image",
                            "url": url,
                            "local_path": "",
                            "error": "Image larger than configured limit",
                        }
                    chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            return {"type": "image", "url": url, "local_path": "", "error": "Empty response"}

        path_url = urlparse(url).path.lower()
        ext = next((e for e in _IMAGE_EXT if path_url.endswith(e)), None)
        if ext is None:
            ext = _suffix_for_content_type(ct)
            if ext == ".bin" and ct and not ct.lower().startswith("image/"):
                return {
                    "type": "image",
                    "url": url,
                    "local_path": "",
                    "error": "Not an image (Content-Type)",
                }

        fname = f"{message_id}_{slot:02d}{ext}"
        dest = base / fname
        dest.write_bytes(data)
    except Exception as exc:  # noqa: BLE001
        return {
            "type": "image",
            "url": url,
            "local_path": "",
            "error": str(exc)[:400],
        }

    try:
        rel = dest.relative_to(config.ROOT)
        rel_s = rel.as_posix()
    except ValueError:
        rel_s = str(dest)

    return {"type": "image", "url": url, "local_path": rel_s, "error": ""}
