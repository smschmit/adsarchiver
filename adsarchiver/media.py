"""Download ad media and work out what it really is."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

import requests

from .http import request
from .models import Ad

log = logging.getLogger(__name__)

SIGNATURES = [
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"GIF8", "image/gif", "gif"),
]


@dataclass
class LocalFile:
    role: str
    path: Path
    filename: str
    content_type: str
    size: int


def sniff(head: bytes) -> tuple[str, str] | None:
    for sig, ctype, ext in SIGNATURES:
        if head.startswith(sig):
            return ctype, ext
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", "webp"
    if head[4:8] == b"ftyp":
        return "video/mp4", "mp4"
    return None


def slug(s: str, max_len: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return (s or "advertiser")[:max_len].rstrip("-")


def download_ad_media(ad: Ad, dest: Path, session: requests.Session, max_bytes: int) -> tuple[list[LocalFile], list[str]]:
    """Download every media file for one ad. Returns (files, failure notes)."""
    dest.mkdir(parents=True, exist_ok=True)
    files, failures = [], []
    for ref in ad.media:
        stem = f"{slug(ad.page_name)}_{ad.ad_id}_{ref.role}"
        tmp = dest / f"{stem}.part"
        try:
            r = request(session, "GET", ref.url, stream=True, timeout=120, attempts=3)
            size, too_big = 0, False
            with tmp.open("wb") as fh:
                for chunk in r.iter_content(1 << 16):
                    size += len(chunk)
                    if size > max_bytes:
                        too_big = True
                        break
                    fh.write(chunk)
            r.close()
            if too_big:
                tmp.unlink(missing_ok=True)
                failures.append(f"{ref.role}: over {max_bytes >> 20} MiB, skipped")
                continue
            head = tmp.open("rb").read(16)
            kind = sniff(head)
            if not kind:
                tmp.unlink(missing_ok=True)
                failures.append(f"{ref.role}: unrecognized file type")
                continue
            ctype, ext = kind
            final = dest / f"{stem}.{ext}"
            tmp.rename(final)
            files.append(LocalFile(ref.role, final, final.name, ctype, size))
        except Exception as e:
            tmp.unlink(missing_ok=True)
            failures.append(f"{ref.role}: download failed ({type(e).__name__})")
            log.warning("Media download failed for %s %s: %s", ad.ad_id, ref.role, type(e).__name__)
    return files, failures
