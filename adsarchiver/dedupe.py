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


def _keys(ad: Ad) -> list[str]:
    """Any two ads sharing one of these keys are versions of the same ad."""
    keys = [f"h:{ad.creative_hash}"]
    if ad.collation_id:
        keys.append(f"c:{ad.collation_id}")         # Meta's own grouping of versions
    headline = _norm(ad.headline)
    if len(headline) >= 12:                          # same advertiser + same distinctive headline
        keys.append(f"t:{_norm(ad.page_name)}|{headline}")
    return keys


def _version_count(members: list[Ad]) -> int:
    by_cid: dict[str, int] = {}
    loose = 0
    for m in members:
        if m.collation_id:
            by_cid[m.collation_id] = max(by_cid.get(m.collation_id, 0), m.collation_count,
                                         sum(x.collation_id == m.collation_id for x in members))
        else:
            loose += max(1, m.collation_count)
    return max(len(members), sum(by_cid.values()) + loose)


def collapse_versions(ads: list[Ad], enabled: bool = True) -> tuple[list[Ad], int]:
    """Return one representative per group and how many ads were folded into others."""
    for ad in ads:
        ad.creative_hash = creative_hash(ad.page_name, ad.body)
        ad.versions = max(1, ad.collation_count)
    if not enabled:
        return ads, 0

    # Union-find over shared keys
    parent = list(range(len(ads)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first_with: dict[str, int] = {}
    for i, ad in enumerate(ads):
        for k in _keys(ad):
            if k in first_with:
                parent[find(i)] = find(first_with[k])
            else:
                first_with[k] = i

    groups: "OrderedDict[int, list[Ad]]" = OrderedDict()
    for i, ad in enumerate(ads):
        groups.setdefault(find(i), []).append(ad)

    reps, folded = [], 0
    for members in groups.values():
        members.sort(key=lambda a: (a.started or date.max, a.ad_id))
        rep = members[0]
        rep.other_versions = [m.ad_id for m in members[1:]]
        rep.versions = _version_count(members)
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
