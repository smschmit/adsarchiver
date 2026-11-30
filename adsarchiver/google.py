"""Turn Google Ads Transparency Center items (silva95gustavo/google-ads-scraper) into Ad objects."""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from urllib.parse import parse_qs, urlparse

from .dedupe import creative_hash
from .models import Ad, MediaRef
from .normalize import SchemaError, parse_date
from .ocr_clean import clean_ocr_text, fix_encoding

log = logging.getLogger(__name__)

FORMAT_MAP = {"TEXT": "Text", "IMAGE": "Image", "VIDEO": "Video"}
MAX_IMAGES = 4
ACTIVE_WITHIN_DAYS = 7          # "Active" in Status at Capture = shown in the week before the run
_dynamic = re.compile(r"<\s*dynamically generated[^>]*>", re.I)
_entity = re.compile(r"&(amp|#39|quot|lt|gt);")
_ENTITIES = {"amp": "&", "#39": "'", "quot": '"', "lt": "<", "gt": ">"}


def site_domain(url: str | None) -> str | None:
    """'https://www.Example.com/path' -> 'example.com'."""
    if not url:
        return None
    u = urlparse(url if "://" in url else f"https://{url}")
    host = u.netloc.lower().split("@")[-1].split(":")[0].removeprefix("www.")
    return host or None


def _clean(s: str | None) -> str | None:
    if not s:
        return None
    s = fix_encoding(_entity.sub(lambda m: _ENTITIES[m.group(1)], str(s)))
    s = _dynamic.sub("", s).strip()
    return s or None


def _landing(url: str | None) -> str | None:
    if not url or "<" in url or "dynamically" in url:
        return None
    return url if "://" in url else f"https://{url}"


def domain_of_item(item: dict) -> str | None:
    q = parse_qs(urlparse(item.get("startUrl") or "").query)
    return site_domain((q.get("domain") or [None])[0])


def normalize_google_item(item: dict, org_by_domain: dict[str, tuple[str, str]], run_date: date) -> Ad | None:
    """org_by_domain maps a site domain to (Organizations page id, org name)."""
    cid = item.get("creativeId")
    adv = (item.get("advertiserName") or "").strip()
    if not cid or not adv:
        raise SchemaError(f"Google item missing creativeId/advertiserName: keys={sorted(item)[:20]}")

    variations = item.get("variations") or []
    heads, descs, images, clicks, videos = [], [], [], [], []
    for v in variations:
        for key, out in (("headline", heads), ("description", descs), ("body", descs),
                         ("imageUrl", images), ("clickUrl", clicks), ("videoUrl", videos)):
            val = _clean(v.get(key)) if key in ("headline", "description", "body") else v.get(key)
            if val and val not in out:
                out.append(val)

    preview = item.get("previewUrl")
    yt = [u for u in videos if "youtube.com/watch" in u or "youtu.be/" in u]
    mp4 = [u for u in videos if "googlevideo.com" in u]
    media: list[MediaRef] = []
    if mp4 or yt:
        # The googlevideo.com links are signed for the scraper's own IP, so only the poster is copied.
        if preview and not preview.startswith("data:"):
            media.append(MediaRef("poster", preview))
    else:
        if preview and not preview.startswith("data:") and preview not in images:
            images.insert(0, preview)
        media.extend(MediaRef(f"image{i}", u) for i, u in enumerate(
            [u for u in images if not u.startswith("data:")][:MAX_IMAGES], 1))

    headline = heads[0] if heads else None
    domain = domain_of_item(item)
    org_id, org_name = org_by_domain.get(domain or "", (None, None))
    # Text read out of ad images (OCR) carries logos, arrows and icons; see ocr_clean for what goes.
    body = clean_ocr_text("\n".join(descs), org_name, adv, domain=domain) or ""
    last = parse_date(item.get("lastShown"))

    notes = [f"Google Ads Transparency (US). Advertiser account: {adv}"]
    if last:
        notes.append(f"Last shown {last.isoformat()}")
    if yt:
        notes.append(f"Video: {yt[0]}")
    elif mp4:
        notes.append("Video: watch it from the Ad Library URL")
    if not (headline or body):
        notes.append("No text found in the creative; see Media")

    ad = Ad(
        ad_id=str(cid),
        page_id=item.get("advertiserId"),
        page_name=org_name or adv,
        page_url=None,
        page_categories=[],
        headline=headline,
        body=body,
        cta=None,
        landing_url=_landing(clicks[0] if clicks else None),
        library_url=item.get("adLibraryUrl") or f"https://adstransparency.google.com/creative/{cid}",
        started=parse_date(item.get("firstShown")),
        format=FORMAT_MAP.get(str(item.get("format") or "").upper(), "Text"),
        platforms=["YouTube"] if videos else ["Google"],
        media=media,
        source="google",
        org_page_id=org_id,
        status="Active" if last is None or last >= run_date - timedelta(days=ACTIVE_WITHIN_DAYS) else "Inactive",
        notes=notes,
    )
    ad.versions = max(1, len(variations))
    # Same fingerprint as the Nov 30 manual Google backfill: advertiser account + headline + body,
    # or the creative ID when the ad has no text at all.
    ad.creative_hash = creative_hash(adv, f"{headline or ''} {body}".strip() or ad.ad_id)
    return ad


def normalize_google_items(items: list[dict], org_by_domain: dict[str, tuple[str, str]], run_date: date) -> list[Ad]:
    ads, seen = [], set()
    for item in items:
        if not item.get("creativeId"):
            continue
        ad = normalize_google_item(item, org_by_domain, run_date)
        if ad and ad.ad_id not in seen:
            seen.add(ad.ad_id)
            ads.append(ad)
    return ads


def is_google_items(items: list[dict]) -> bool:
    return bool(items) and any("creativeId" in i for i in items[:20])
