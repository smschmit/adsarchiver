"""Education filter and relevance tags. Plain rules, no AI."""
from __future__ import annotations

from dataclasses import dataclass

from .config import FilterConfig
from .models import Ad


@dataclass
class FilterResult:
    keep: bool
    reason: str


def _text(ad: Ad) -> str:
    return "\n".join(x for x in (ad.page_name, ad.headline, ad.body) if x)


def _any(patterns, text: str) -> bool:
    return any(p.search(text) for p in patterns)


def classify(ad: Ad, f: FilterConfig) -> FilterResult:
    name = ad.page_name.strip().lower()
    cats = {c.strip().lower() for c in ad.page_categories}
    text = _text(ad)

    if name in f.blocklist_pages:
        return FilterResult(False, "blocklist")
    if name in f.allowlist_pages:
        return FilterResult(True, "allowlist")
    if _any(f.excluded_page_patterns, ad.page_name):
        return FilterResult(False, "excluded page name")
    excluded_cat = bool(cats & f.excluded_categories)
    if excluded_cat and not cats & f.education_categories:
        return FilterResult(False, "excluded category")
    if _any(f.excluded_text_patterns, text):
        return FilterResult(False, "excluded text")
    # A gym that also lists "School" must prove it's education in the ad text itself.
    if cats & f.education_categories and not excluded_cat:
        return FilterResult(True, "education category")
    if _any(f.education_text_patterns, text):
        return FilterResult(True, "education text")
    return FilterResult(False, "unrecognized")


def tag(ad: Ad, f: FilterConfig) -> list[str]:
    text = _text(ad)
    return [name for name, pats in f.tags.items() if _any(pats, text)]


def apply_filters(ads: list[Ad], f: FilterConfig) -> tuple[list[Ad], list[Ad], list[str]]:
    """Returns (kept, dropped, unrecognized page names)."""
    kept, dropped, unrecognized = [], [], []
    for ad in ads:
        r = classify(ad, f)
        if r.keep:
            ad.tags = tag(ad, f)
            kept.append(ad)
        else:
            dropped.append(ad)
            if r.reason == "unrecognized" and ad.page_name not in unrecognized:
                unrecognized.append(ad.page_name)
    return kept, dropped, unrecognized


def apply_blocklist(ads: list[Ad], f: FilterConfig) -> tuple[list[Ad], list[Ad]]:
    """For accounts chosen by name (competitors, watchlists): keep everything except blocklisted pages."""
    kept, dropped = [], []
    for ad in ads:
        if ad.page_name.strip().lower() in f.blocklist_pages:
            dropped.append(ad)
        else:
            ad.tags = tag(ad, f)
            kept.append(ad)
    return kept, dropped
