"""Collapse duplicate ad versions and skip ads already in Notion."""
from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from datetime import date

from .models import Ad

_ws = re.compile(r"\s+")


def _norm(s: str | None) -> str:
    return _ws.sub(" ", (s or "").strip().lower())


def creative_hash(page_name: str, body: str) -> str:
    h = hashlib.sha1(f"{_norm(page_name)}|{_norm(body)}".encode()).hexdigest()
    return h[:16]


def _group_key(ad: Ad) -> str:
    # Meta's own collationId groups versions of one ad; fall back to advertiser + text.
    if ad.collation_id:
        return f"c:{ad.collation_id}"
    return f"h:{ad.creative_hash}"


def collapse_versions(ads: list[Ad], enabled: bool = True) -> tuple[list[Ad], int]:
    """Return one representative per group and how many ads were folded into others."""
    for ad in ads:
        ad.creative_hash = creative_hash(ad.page_name, ad.body)
        ad.versions = max(1, ad.collation_count)
    if not enabled:
        return ads, 0

    # Two passes: first by collationId/hash, then merge groups sharing a creative hash.
    groups: "OrderedDict[str, list[Ad]]" = OrderedDict()
    for ad in ads:
        groups.setdefault(_group_key(ad), []).append(ad)
    by_hash: "OrderedDict[str, list[Ad]]" = OrderedDict()
    for members in groups.values():
        h = members[0].creative_hash
        by_hash.setdefault(h, []).extend(members)

    reps, folded = [], 0
    for members in by_hash.values():
        members.sort(key=lambda a: (a.started or date.max, a.ad_id))
        rep = members[0]
        rep.other_versions = [m.ad_id for m in members[1:]]
        rep.versions = max(len(members), max(m.collation_count for m in members))
        # Union of tags across versions (versions can differ slightly in headline)
        for m in members[1:]:
            for t in m.tags:
                if t not in rep.tags:
                    rep.tags.append(t)
        folded += len(members) - 1
        reps.append(rep)
    return reps, folded


def drop_existing(ads: list[Ad], existing_ids: set[str], existing_hashes: set[str]) -> tuple[list[Ad], int]:
    fresh, skipped = [], 0
    for ad in ads:
        if ad.creative_hash in existing_hashes or any(i in existing_ids for i in ad.all_ids):
            skipped += 1
        else:
            fresh.append(ad)
    return fresh, skipped
