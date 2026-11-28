"""Turn raw Apify dataset items into Ad objects."""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone

from .models import Ad, MediaRef

log = logging.getLogger(__name__)

PLATFORM_MAP = {
    "FACEBOOK": "Facebook",
    "INSTAGRAM": "Instagram",
    "MESSENGER": "Messenger",
    "WHATSAPP": "WhatsApp",
    "THREADS": "Threads",
    "AUDIENCE_NETWORK": "Audience Network",
}

REQUIRED_FIELDS = ("adArchiveId", "pageName")


class SchemaError(RuntimeError):
    """The actor's output no longer looks like what this code expects."""


def _clean(s: str | None) -> str | None:
    if s is None:
        return None
    s = str(s).strip()
    return s or None


def parse_date(v) -> date | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc).date()
    s = str(v).strip()
    if s.isdigit():
        return datetime.fromtimestamp(int(s), tz=timezone.utc).date()
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        log.warning("Unparseable startDate %r", v)
        return None


def _format(item: dict, images: list[str], videos: list[str]) -> str:
    df = (item.get("displayFormat") or "").upper()
    if videos:
        return "Video"
    if df in ("CAROUSEL", "MULTI_IMAGES", "DPA") or len(images) > 1:
        return "Carousel" if len(images) > 1 else "Image"
    return "Image"


def _platforms(raw: list | None) -> list[str]:
    out = []
    for p in raw or []:
        mapped = PLATFORM_MAP.get(str(p).upper())
        if mapped:
            if mapped not in out:
                out.append(mapped)
        else:
            log.info("Unknown platform %r dropped", p)
    return out


def normalize_item(item: dict) -> Ad | None:
    missing = [f for f in REQUIRED_FIELDS if not item.get(f)]
    if missing:
        raise SchemaError(f"Apify item missing {missing}: keys={sorted(item)[:20]}")

    ad_id = str(item["adArchiveId"])
    body = (item.get("bodyText") or "").strip()
    images = [u for u in (item.get("imageUrls") or []) if u]
    videos = [u for u in (item.get("videoUrls") or []) if u]
    posters = [u for u in (item.get("videoPreviewUrls") or []) if u]

    media: list[MediaRef] = []
    if videos:
        if posters:
            media.append(MediaRef("poster", posters[0]))
        media.append(MediaRef("video", videos[0]))
    else:
        media.extend(MediaRef(f"image{i}", u) for i, u in enumerate(images, 1))

    if not body and not media:
        return None

    return Ad(
        ad_id=ad_id,
        page_id=_clean(item.get("pageId")),
        page_name=item["pageName"].strip(),
        page_url=_clean(item.get("pageUrl")),
        page_categories=[c for c in (item.get("pageCategories") or []) if c],
        headline=_clean(item.get("title")),
        body=body,
        cta=_clean(item.get("ctaText")),
        landing_url=_clean(item.get("linkUrl")),
        library_url=_clean(item.get("adLibraryUrl")) or f"https://www.facebook.com/ads/library/?id={ad_id}",
        started=parse_date(item.get("startDate")),
        format=_format(item, images, videos),
        platforms=_platforms(item.get("platforms")),
        media=media,
        collation_id=_clean(item.get("collationId")),
        collation_count=int(item.get("collationCount") or 1),
    )


def normalize_items(items: list[dict]) -> list[Ad]:
    if items and all(not i.get("adArchiveId") for i in items[:20]):
        raise SchemaError("No adArchiveId in the first items; the actor output format may have changed")
    ads, seen = [], set()
    for item in items:
        if not item.get("adArchiveId"):
            continue
        ad = normalize_item(item)
        if ad and ad.ad_id not in seen:
            seen.add(ad.ad_id)
            ads.append(ad)
    return ads
